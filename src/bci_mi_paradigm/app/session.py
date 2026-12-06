"""Start one session: lock the configuration, open the LSL stream, then run.

The order is fixed and shared by the command line and the web panel:

**1. lock** (:func:`lock_session`)

   a. refuse to start when ``require_clean_git`` is set and the worktree is
      dirty (no session directory is created);
   b. allocate the session directory and ID (``ses-X``, ``ses-X-2`` ...; the
      ID always equals the directory name);
   c. atomically write ``session-config.toml``;
   d. write ``code_version.json``, attach ``session.log`` and open the CSV
      files; event ``session_locked``.

**2. streams** - after ``monitor.wait_step("streams")``: the monitor opens
   the LSL state stream (the panel does, when ``lsl_state`` is set); event
   ``streams_opened``.  With the panel, any failure while creating it fails
   the run here (event ``startup_failed``, stage ``lsl_state``): a run that
   asked for the stream never goes on without it.  Without the panel
   (``--no-dashboard``, or the command-line fallback when it cannot start)
   nothing publishes the state stream; ``lsl_state`` then only logs a warning.

**3. paradigm** - after ``monitor.wait_step("paradigm")``: event
   ``paradigm_entered``, then the paradigm opens the window, input and reward
   backend (``window_opened`` / ``startup_failed`` events) and runs.

The web panel holds the session at each wait until the experimenter allows
the step, unless there is nothing to confirm: step 2 passes at once when the
run has no state stream (``lsl_state`` off), and both pass at once for a
``--run-now`` start; without a panel they always pass at once.  Aborting at a
wait still closes the session properly (``summary.json`` with
``aborted_before``).  Any failure after step 1c leaves the snapshot in place.
"""

from __future__ import annotations

import platform
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from ..core.config import BaseConfig
from ..core.config_io import SESSION_CONFIG_NAME, SESSION_KIND, write_session_config
from ..core.config_resolve import ResolvedConfig
from ..core.monitor import PARADIGM, STREAMS, NullMonitor, SessionMonitor
from ..recording.recorder import SessionRecorder, startup_stage
from ..reward.sink import RewardCatalog, get_reward_catalog, use_reward_catalog
from ..velocity_inputs import input_summary
from .log import add_session_log
from .provenance import collect_code_version, format_code_version, write_code_version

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
        import psychopy

        psychopy_version: str | None = psychopy.__version__
    except Exception:  # noqa: BLE001 - metadata only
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
    sink_id = add_session_log(data_dir)
    recorder: SessionRecorder | None = None
    try:
        recorder = SessionRecorder(
            config,
            directory=data_dir,
            session_id=session_id,
            trial_fields=resolved.paradigm.trial_fields,
            created_utc=created_utc,
            config_file=SESSION_CONFIG_NAME,
            config_sha256=config_sha256,
        )
        # Every event shares the stimulus clock, including those written
        # before the paradigm opens its window (the startup steps).
        recorder.clock = stimulus_clock()
    except BaseException:
        # Close the CSV files the recorder opened (e.g. PsychoPy failed to
        # import): on Windows an open file keeps the session folder locked.
        try:
            if recorder is not None:
                recorder.close()
        finally:
            logger.remove(sink_id)
        raise
    return LockedSession(resolved, session_id, data_dir, recorder, code_version, sink_id)


def _abort_before(locked: LockedSession, step: str) -> dict[str, Any]:
    """Close a session that was aborted at a startup wait."""
    recorder = locked.recorder
    logger.warning("session aborted before the {} step", step)
    recorder.event("aborted_before_paradigm", recorder.now(), detail={"step": step})
    summary: dict[str, Any] = {
        "aborted": True,
        "aborted_before": step,
        "paradigm": locked.resolved.paradigm.name,
        "subject": locked.config.subject,
        "session_id": locked.session_id,
        "data_dir": str(locked.data_dir),
    }
    recorder.write_summary(summary)
    return summary


def start_session(
    resolved: ResolvedConfig,
    monitor: SessionMonitor | None = None,
    *,
    reward_catalog: RewardCatalog | None = None,
) -> dict[str, Any]:
    """Run one session from a resolved configuration and return its summary."""
    config = resolved.config
    paradigm = resolved.paradigm
    monitor = monitor or NullMonitor()

    locked = lock_session(resolved)
    recorder = locked.recorder
    try:
        _log_start(resolved, locked.session_id, locked.data_dir, locked.code_version)
        recorder.event("session_locked", recorder.now(), detail={"session_id": locked.session_id})
        monitor.session_locked(recorder)

        # --- step 2: the LSL state stream ---------------------------------
        if not monitor.wait_step(STREAMS):
            return _abort_before(locked, STREAMS)
        # Fast fail: a stream that cannot be created fails the run here, before
        # the paradigm opens, like a window or device that cannot be opened
        # (``startup_failed`` with stage ``lsl_state``).
        with startup_stage(recorder, "lsl_state"):
            opened = dict(monitor.streams_opened())
        # ``state`` is the stream name, or None when the run has no stream.
        recorder.event("streams_opened", recorder.now(), detail=opened or {"state": None})
        if config.lsl_state and not opened.get("state"):
            logger.warning(
                "lsl_state is set, but no LSL state stream is published: only the "
                "web panel publishes it (this run has no panel)"
            )

        # --- step 3: the paradigm -----------------------------------------
        if not monitor.wait_step(PARADIGM):
            return _abort_before(locked, PARADIGM)
        recorder.event("paradigm_entered", recorder.now())
        with use_reward_catalog(reward_catalog or get_reward_catalog()):
            return paradigm.run(config, recorder, monitor=monitor)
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
