"""Lock a session, open its state stream and run its paradigm."""

import platform
import sys
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from ..core.config import BaseConfig
from ..core.config_io import SESSION_CONFIG_NAME, SESSION_KIND, write_session_config
from ..core.config_resolve import ResolvedConfig
from ..core.devices import DeviceFamilies
from ..core.monitor import PARADIGM, STREAMS, RunStatus
from ..core.paradigm import ExperimentResult
from ..errors import ErrorEvent, ErrorHandler, ErrorPolicy, ReportedError
from ..recording.error_dispatcher import ErrorDispatcher
from ..recording.recorder import SessionRecorder, startup_stage
from ..reward.sink import RewardCatalog, get_reward_catalog, use_reward_catalog
from ..velocity_inputs import input_summary
from .log import add_session_log
from .provenance import collect_code_version, format_code_version, write_code_version
from .run_state import SessionView, validate_value

if TYPE_CHECKING:
    from ..presentation.window import PreparedPresentation, PresentationGeometry
    from ..recording.lsl_frame import LslFramePublisher

    _PreparePresentation = Callable[
        [BaseConfig], AbstractContextManager[PreparedPresentation[PresentationGeometry]]
    ]

_MAX_SUFFIX = 1000


def allocate_session(config: BaseConfig) -> tuple[str, Path]:
    """The session ID and its directory; a suffix is added to both on a clash."""
    base_id = config.session_id
    root = config.output_dir / config.subject
    session_id = base_id
    for index in range(2, _MAX_SUFFIX):
        directory = root / f"ses-{session_id}"
        if not directory.exists():
            return session_id, directory
        session_id = f"{base_id}-{index}"
    raise RuntimeError(f"could not allocate a session directory under {root}")


def code_summary(version: dict[str, Any]) -> dict[str, Any]:
    return {
        "commit": version.get("commit"),
        "branch": version.get("branch"),
        "dirty": version.get("dirty"),
    }


def session_metadata(
    *,
    session_id: str | None,
    data_dir: Path | None,
    created_utc: str,
    code_version: dict[str, Any],
    kind: str = SESSION_KIND,
) -> dict[str, Any]:
    try:
        psychopy_version = package_version("psychopy")
    except (PackageNotFoundError, OSError):
        psychopy_version = None
    return {
        "kind": kind,
        "id": session_id,
        "data_dir": str(data_dir.resolve()) if data_dir is not None else None,
        "created_utc": created_utc,
        "python_version": platform.python_version(),
        "psychopy_version": psychopy_version,
        "platform": platform.platform(),
        "code": code_summary(code_version),
    }


def stimulus_clock() -> Callable[[], float]:
    """The clock of ``events.csv``: PsychoPy's, which the paradigms time stimuli with."""
    from psychopy import core

    return core.getTime


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class LockedSession:
    """Step 1 done: the configuration of this run is frozen and on disk."""

    resolved: ResolvedConfig
    session_id: str
    data_dir: Path
    recorder: SessionRecorder
    code_version: dict[str, Any]
    log_sink: int

    @property
    def config(self) -> BaseConfig:
        return self.resolved.config

    def close(self) -> None:
        try:
            self.recorder.close()
        finally:
            logger.remove(self.log_sink)


def lock_session(resolved: ResolvedConfig) -> LockedSession:
    """Step 1: refuse a dirty tree, allocate, write the snapshot, open the files."""
    config = resolved.config
    code_version = collect_code_version()
    if config.require_clean_git and (
        code_version["dirty"] is not False or code_version["commit"] is None
    ):
        detail = format_code_version(code_version)
        logger.error(
            "refusing to start: require_clean_git is set but the git state is {}", detail
        )
        raise RuntimeError(
            "require_clean_git: the worktree is not a clean git commit "
            f"({detail}); commit or stash the changes first"
        )

    session_id, data_dir = allocate_session(config)
    data_dir.mkdir(parents=True, exist_ok=False)
    created_utc = utc_now()
    meta = session_metadata(
        session_id=session_id,
        data_dir=data_dir,
        created_utc=created_utc,
        code_version=code_version,
    )
    config_sha256 = write_session_config(data_dir / SESSION_CONFIG_NAME, resolved, meta)
    write_code_version(data_dir, code_version)
    with ExitStack() as rollback:
        sink_id = add_session_log(data_dir)
        rollback.callback(logger.remove, sink_id)
        recorder = SessionRecorder(
            config,
            directory=data_dir,
            session_id=session_id,
            trial_fields=resolved.paradigm.trial_fields,
            created_utc=created_utc,
            config_file=SESSION_CONFIG_NAME,
            config_sha256=config_sha256,
        )
        rollback.callback(recorder.close)
        # Every event shares the stimulus clock, including those written
        # before the paradigm opens its window (the startup steps).
        recorder.clock = stimulus_clock()
        locked = LockedSession(resolved, session_id, data_dir, recorder, code_version, sink_id)
        rollback.pop_all()  # LockedSession now owns the files and log sink.
        return locked


def _abort_before(locked: LockedSession, step: str, monitor: "_ParadigmMonitor") -> ExperimentResult:
    """Close a session that was aborted at a startup wait."""
    recorder = locked.recorder
    logger.warning("session aborted before the {} step", step)
    recorder.event("aborted_before_paradigm", recorder.now(), detail={"step": step})
    summary: dict[str, Any] = {
        "status": "aborted",
        "aborted_before": step,
        "paradigm": locked.resolved.paradigm.name,
        "subject": locked.config.subject,
        "session_id": locked.session_id,
        "data_dir": str(locked.data_dir),
    }
    monitor.publish_result(summary, metrics={"aborted_before": step})
    return ExperimentResult(status=summary["status"])


class _ParadigmMonitor:
    """Coordinate the final monitor update with stream and journal closure."""

    def __init__(self, view: SessionView, recorder: SessionRecorder) -> None:
        self._view = view
        self._recorder = recorder
        policy = ErrorPolicy(stop_on_reward_error=recorder.config.stop_on_reward_error)
        self.error_dispatcher = ErrorDispatcher(ErrorHandler(policy), recorder, view)
        self.frames: LslFramePublisher | None = None
        self.pending: dict[str, Any] = {}
        self.completed = False
        self._resolved = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._view, name)

    def update(self, **fields: Any) -> None:
        self.error_dispatcher.notify(self._view.update, **fields)

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        self.error_dispatcher.notify(self._view.set_blocks, blocks)

    def add_trial(self, row: dict[str, Any], **fields: Any) -> None:
        self.error_dispatcher.notify(self._view.add_trial, row, **fields)

    def resolve_outcome(self, requested: RunStatus) -> RunStatus:
        outcome = self._view.resolve_outcome(requested)
        self._resolved = True
        return outcome

    def complete(self, row=None, **fields: Any) -> None:
        if self.completed:
            return
        if not self._recorder.finalized and not (self.frames is not None and self._resolved):
            # Simple paradigms can finish before returning their ExperimentResult.
            self.pending = {"row": row, **fields}
            return
        # Web Grid queues session_end here, before publishing the local result.
        self._view.complete(row, **fields)
        self.completed = True

    def release(self, **fields: Any) -> None:
        if not self.completed:
            self._view.complete(**{**self.pending, **fields})
            self.completed = True

    def publish_result(
        self, summary: dict[str, Any], *, now: float | None = None,
        metrics: Mapping[str, Any] | None = None,
    ) -> None:
        """Finish runs that exit before or without a SessionCoordinator."""
        cause = self.error_dispatcher.seal()
        if cause is not None and summary["status"] not in ("failed", "stopped"):
            summary.update(status="failed", error=cause.message)
        if self.frames is not None:
            if self._resolved or self.pending:
                self.release(status=summary["status"], error=summary.get("error"), metrics=metrics)
            else:
                # The controller also accepts seal at a startup gate.
                self._view.seal(summary["status"], summary.get("error"))
            summary["lsl_frame"] = self.frames.finish_session()
        self.error_dispatcher.drain()
        summary["errors"] = self.error_dispatcher.handler.summary()
        self._recorder.publish_result(summary, now=now, metrics=metrics)


def start_session(
    resolved: ResolvedConfig,
    monitor: SessionView,
    *,
    families: DeviceFamilies,
    reward_catalog: RewardCatalog | None = None,
) -> ExperimentResult:
    """Run the locked configuration using the handle acquired for this run."""
    if monitor.stop_requested:
        return ExperimentResult(status="aborted")
    config = resolved.config
    paradigm = resolved.paradigm

    locked = lock_session(resolved)
    recorder = locked.recorder
    run_monitor = _ParadigmMonitor(monitor, recorder)
    error_sink = run_monitor.error_dispatcher.handler.queue
    resources = ExitStack()
    presentation = None
    publisher = None
    cursor = None
    transferred = False
    result = ExperimentResult(status="aborted")
    try:
        _log_start(resolved, locked.session_id, locked.data_dir, locked.code_version)
        recorder.event("session_locked", recorder.now(), detail={"session_id": locked.session_id})
        monitor.session_locked(locked.session_id, str(locked.data_dir))

        if not monitor.wait_step(STREAMS):
            return _abort_before(locked, STREAMS, run_monitor)
        if config.lsl_state:
            from ..presentation.window import screen_resolution
            from ..recording.lsl_cursor import LslCursorPublisher
            from ..recording.lsl_frame import LslFramePublisher
            from ..recording.lsl_state import LslStatePublisher
            from ..recording.stream_meta import state_metadata, state_source_id

            try:
                prepare: _PreparePresentation | None = getattr(paradigm, "prepare_presentation", None)
                if callable(prepare):
                    with startup_stage(recorder, "window"):
                        presentation = resources.enter_context(prepare(config))
                        recorder.window_opened(**presentation.state)
                with startup_stage(recorder, "lsl_state"):
                    metadata = state_metadata(
                        paradigm, config, families, session_id=locked.session_id, run_id=monitor.run_id,
                        screen_resolution=screen_resolution(config.screen),
                        window=presentation.state if presentation is not None else None,
                        layout=presentation.geometry.stream_geometry() if presentation is not None else None,
                    )
                    if presentation is not None and paradigm.name == "web_grid":
                        cursor = resources.enter_context(LslFramePublisher(
                            metadata, recorder.clock, snapshot=monitor.lsl_snapshot,
                            stream_name=config.lsl_state_stream, boundaries=recorder.boundaries,
                            error_sink=error_sink,
                        ))
                        run_monitor.frames = cursor
                    else:
                        publisher = LslStatePublisher(
                            monitor.lsl_snapshot, config.lsl_state_stream, config.lsl_state_rate or BaseConfig.lsl_state_rate,
                            metadata=metadata, source_id=state_source_id(monitor.run_id),
                            error_sink=error_sink, clock=recorder.clock,
                        )
                        publisher.start()
                if presentation is not None and publisher is not None:
                    with startup_stage(recorder, "lsl_cursor"):
                        cursor = resources.enter_context(
                            LslCursorPublisher(metadata, recorder.clock, error_sink=error_sink)
                        )
            except Exception as exc:
                monitor.stream_failed(f"{type(exc).__name__}: {exc}")
                raise
        with startup_stage(recorder, "lsl_state"):
            transferred = monitor.streams_opened(publisher, cursor)
        if not transferred:
            return _abort_before(locked, STREAMS, run_monitor)
        recorder.event("streams_opened", recorder.now(), detail={
            "state": publisher.stream_name if publisher is not None else None,
            **({cursor.kind: cursor.stream_name} if cursor else {}),
        })
        if isinstance(monitor, SessionView) and config.lsl_state:
            allowed = monitor.wait_step(PARADIGM, checkpoint=run_monitor.error_dispatcher.check)
        else:
            allowed = monitor.wait_step(PARADIGM)
        run_monitor.error_dispatcher.check()
        if not allowed or not monitor.enter():
            return _abort_before(locked, PARADIGM, run_monitor)
        if config.structured_events:
            recorder.behavior_event({**recorder.boundaries.event(final=False), "status": "running"})
        run_options: dict[str, Any] = {"monitor": run_monitor}
        if presentation is not None:
            with startup_stage(recorder, "window"):
                presentation.show()
            run_options.update(presentation=presentation, cursor_stream=cursor)
        recorder.event("paradigm_entered", recorder.now())
        with use_reward_catalog(reward_catalog or get_reward_catalog()):
            result = paradigm.run(config, recorder, **run_options)
        validate_value((dict(result.metrics), result.duration_s))
        if not recorder.finalized:
            # A paradigm without a SessionCoordinator can just return its result.
            cause = run_monitor.error_dispatcher.seal()
            if cause is not None:
                raise ReportedError(cause)
            result = replace(result, status=run_monitor.resolve_outcome(result.status))
            run_monitor.publish_result({
                "status": result.status, "duration_s": result.duration_s,
                "paradigm": paradigm.name, "metrics": dict(result.metrics),
                "recording": {"trials_written": recorder.trials_written},
            }, now=recorder.now(), metrics=result.metrics)
        run_monitor.release(metrics=result.metrics, status=result.status)
        return result
    except BaseException as exc:
        outcome = "stopped" if isinstance(exc, KeyboardInterrupt) else "failed"
        error = f"{type(exc).__name__}: {exc}"
        # Never replace the runner's result or retry its failed publication.
        with logger.catch(message="could not write the failure summary"):
            if not recorder.finalized:
                errors = run_monitor.error_dispatcher
                errors.drain()
                if isinstance(exc, Exception) and errors.handler.stop_cause is None:
                    errors.handle(recorder.startup_error or (
                        exc.event if isinstance(exc, ReportedError) else ErrorEvent(
                            source="experiment", code="run_failed", message=error, time_s=recorder.now(),
                        )
                    ))
                run_monitor.publish_result({
                    "status": outcome, "error": error, "paradigm": paradigm.name,
                    "subject": config.subject, "session_id": locked.session_id,
                    "data_dir": str(locked.data_dir),
                    "recording": {"trials_written": recorder.trials_written},
                })
        if run_monitor.pending:
            run_monitor.release(status=outcome, error=error)
        else:
            monitor.seal(outcome, error)
        raise
    finally:
        monitor.seal(result.status)
        try:
            try:
                # Pass the original exception through so an already reported
                # cursor failure cannot replace it during context teardown.
                resources.__exit__(*sys.exc_info())
            finally:
                if publisher is not None:
                    if not transferred:
                        publisher.close()
                    if not publisher.join(timeout=2.0):
                        logger.warning("timed out waiting for the LSL state outlet to close")
        finally:
            try:
                run_monitor.error_dispatcher.close()
            finally:
                locked.close()


def _log_start(
    resolved: ResolvedConfig, session_id: str, data_dir: Path, code_version: dict[str, Any]
) -> None:
    config = resolved.config
    paradigm = resolved.paradigm
    logger.info("code version: {}", format_code_version(code_version))
    if code_version["dirty"]:
        logger.warning(
            "git worktree is dirty; only the recorded code.diff/tracked changes "
            "are reproducible from {}",
            code_version["commit_short"] or "the current checkout",
        )
    if resolved.replay_of is not None:
        logger.info(
            "replaying session {} from {}",
            resolved.replay_of.session_id or "(exported configuration)",
            resolved.replay_of.path,
        )
    logger.info("paradigm={} ({})", paradigm.name, paradigm.title)
    logger.info(
        "subject={} session={} {}", config.subject, session_id, paradigm.describe(config)
    )
    logger.info("{}", input_summary(config))
    logger.info("saving to {}", data_dir)
