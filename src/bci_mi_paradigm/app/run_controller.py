"""Coordinate requests and retain live data for the run loop."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any
from uuid import uuid4

from loguru import logger

from ..core.config_resolve import ResolvedConfig
from ..core.control import TrialCursor
from ..core.devices import DeviceFamilies
from ..core.monitor import PARADIGM, STEPS, STREAMS
from ..core.params import plain
from ..recording.lsl_state import LslStatePublisher
from ..recording.stream_meta import STATE_SCHEMA, state_metadata, state_source_id
from .draft import ConfigDraft
from .startup_gate import StartupGate


class RunController:
    def __init__(
        self,
        *,
        base: ResolvedConfig,
        families: DeviceFamilies,
        control: bool = True,
        locked: bool = False,
    ) -> None:
        self.paradigm = base.paradigm
        self.families = families
        self.control = control
        self.locked = locked
        self._cond = threading.Condition()
        self._version = 0
        self._closed = False
        self._status = "idle"
        self._config = ConfigDraft(base)
        # Bumped whenever the draft is replaced: a request that resolved over
        # an older draft must not overwrite a newer one.
        self._session: dict[str, Any] = {}
        self._trials: list[dict[str, Any]] = []
        self._blocks: list[dict[str, Any]] = []
        self._pending = False
        self._stop = threading.Event()
        self._current: dict[str, Any] | None = None
        self._runs: list[dict[str, Any]] = []
        self._run_id: str | None = None
        self._lsl_publisher: LslStatePublisher | None = None
        self._lsl_last: LslStatePublisher | None = None  # this run's, for its counts
        self._lsl_error: str | None = None
        self._lsl_counts = {"hits": 0, "timeouts": 0, "misclicks": 0}
        self._reward_error: str | None = None
        # Startup steps of the current run (see core.monitor).
        self._gate = StartupGate()  # the step the experimenter allowed

    @property
    def draft(self) -> ResolvedConfig:
        with self._cond:
            return self._config.current

    def _draft_state(self) -> tuple[ResolvedConfig, int]:
        with self._cond:
            return self._config.current, self._config.version

    def _set_draft(self, resolved: ResolvedConfig) -> None:
        """Replace the draft; the caller holds the lock."""
        self._config.replace(resolved)
        self._bump()

    def _check_draft_version(self, version: int) -> None:
        """The caller holds the lock."""
        self._config.check(version)

    def _queue(self, resolved: ResolvedConfig, source: str, initial: dict[str, Any]) -> str:
        """Queue a run; it becomes the draft at once.  The caller holds the lock.

        Updating the draft here, not when the run loop picks the request up,
        keeps an import made in between from being overwritten later.
        """
        if self._closed or self._status != "idle" or self._pending:
            # A second click before the run loop picks up the first request
            # must not queue a second session.
            raise RuntimeError("已有实验在运行或等待启动，请先中止或等待结束")
        run_id = str(uuid4())
        self._run_id = run_id
        self._pending = True
        self._trials = []
        self._blocks = []
        self._lsl_counts = {"hits": 0, "timeouts": 0, "misclicks": 0}
        self._lsl_last = None
        self._lsl_error = None
        self._session = initial
        self._current = {
            "run_id": run_id, "source": source, "resolved": resolved, "started": time.time(),
        }
        self._stop = threading.Event()
        if not self.locked:
            self._set_draft(resolved)
        self._status = "pending"
        self._bump()
        return run_id

    def stop(self, run_id: str) -> bool:
        with self._cond:
            if not self._owns(run_id):
                raise RuntimeError("此实验已结束或已切换")
            self._stop.set()
            if self._pending:
                self._pending = False
                self._finish_locked(run_id, "cancelled")
            else:
                self._status = "stopping"
                self._session["await"] = self._session["await_since"] = None
                self._gate.allowed = None
                self._bump()
        logger.warning("stop requested for run {}", run_id)
        return True

    def reward_status(self) -> dict[str, Any]:
        with self._cond:
            config = (
                self._current["resolved"].config if self._current is not None else self._config.current.config
            )
            error = self._reward_error
        return {
            "kind": config.reward,
            "params": plain(config.device("reward")),
            "error": error,
        }

    def _open_lsl_state(self) -> None:
        """Open the run's state stream (startup step 2, the session thread).

        Fast fail: any problem raises, and the session fails before the
        paradigm opens - a run that asked for the stream never goes on
        without it.
        """
        with self._cond:
            if self._lsl_publisher is not None or self._current is None:
                return
            run_id = self._current["run_id"]
            config = self._current["resolved"].config
            name, hz = config.lsl_state_stream, config.lsl_state_rate
            session_id = str(self._session.get("session_id") or "")
        publisher: LslStatePublisher | None = None
        owned = False
        try:
            try:
                metadata = state_metadata(
                    self.paradigm, config, self.families, session_id=session_id
                )
                publisher = LslStatePublisher(
                    lambda: self.lsl_snapshot(run_id=run_id),
                    name,
                    hz,
                    metadata=metadata,
                    source_id=state_source_id(session_id),
                )
                publisher.start()
                with self._cond:
                    self._lsl_publisher = publisher
                    owned = True
                    self._lsl_last = publisher
                    self._lsl_error = None
                    self._bump()
            finally:
                if publisher is not None and not owned:
                    # Failed or interrupted (Ctrl+C) before the station took
                    # it over: close it here, and keep it as the run's last
                    # publisher so Station.close() still waits for its outlet.
                    publisher.close()
                    with self._cond:
                        self._lsl_last = publisher
        except Exception as exc:
            # The metadata was checked when the run was requested
            # (_check_stream_metadata); whatever failed here, the run stops.
            logger.error("could not open the LSL state stream: {}", exc)
            with self._cond:
                self._lsl_error = f"{type(exc).__name__}: {exc}"
                self._session["streams_opening"] = False
                self._bump()
            raise RuntimeError(
                f"LSL 状态流创建失败（{type(exc).__name__}: {exc}），本次运行已终止"
            ) from exc
        logger.info("LSL state stream {!r} opened for this run ({} Hz)", name, hz)

    def _close_lsl_state(self, *, final_sample: bool = False) -> None:
        """Ask the run's publisher to close; never waits for liblsl.

        The final sample is taken here, under the lock, so it describes the
        moment of the request; the publisher thread pushes it and closes.

        The close request is made in the same locked section: a sample the
        publisher builds after this one (it needs the lock too) then always
        sees the request and is dropped, so nothing newer than the final
        sample is pushed before it.  ``close()`` only sets an event - it
        never blocks and takes no other lock, so this cannot deadlock.
        """
        with self._cond:
            publisher = self._request_lsl_close(final_sample=final_sample)
        if publisher is not None:
            logger.info("LSL state stream {!r} closing", publisher.stream_name)

    def _request_lsl_close(self, *, final_sample: bool) -> LslStatePublisher | None:
        """Take the final sample and ask the publisher to close; the caller
        holds the lock and logs the returned publisher after releasing it.

        A producer that sets ``phase="done"`` calls this in the same locked
        section, so no periodic sample can be built in between: ``done`` only
        ever goes out in the final sample.
        """
        publisher = self._lsl_publisher
        if publisher is None:
            return None
        self._lsl_publisher = None
        final = self.lsl_snapshot(final=True) if final_sample else None
        publisher.close(final)
        self._bump()
        return publisher

    def lsl_status(self) -> dict[str, Any]:
        with self._cond:
            publisher = self._lsl_publisher
            last = self._lsl_last
            config = (
                self._current["resolved"].config if self._current is not None else self._config.current.config
            )
            return {
                "enabled": publisher is not None if self._current is not None else config.lsl_state,
                "live": publisher is not None,
                "running": self._current is not None,
                # Step 2 of the run has happened (the stream is open, or not wanted).
                "streams_open": bool(self._session.get("streams_open"))
                and self._current is not None,
                # Step 2 was allowed and the stream is being created right now.
                "opening": bool(self._session.get("streams_opening"))
                and self._current is not None,
                "stream": publisher.stream_name if publisher else config.lsl_state_stream,
                "rate": publisher.rate if publisher else config.lsl_state_rate,
                # Counts cached by the publisher thread: no liblsl call here.
                "sent": last.sent if last is not None else 0,
                "consumers": publisher.consumers if publisher else 0,
                "error": self._lsl_error or (publisher.error if publisher else None),
            }

    def _lsl_change_key(self) -> tuple[Any, ...]:
        """What the LSL card shows that the publisher thread changes without
        notifying anyone; the caller holds the lock.

        The SSE streams compare it every LOG_POLL, so the page sees a
        recorder connect while a startup step waits (nothing else changes
        then).  While publishing, the sent count only counts in whole seconds
        of samples - about one message a second, not one per sample; once the
        stream is closed it is exact, for the final count.
        """
        publisher, last = self._lsl_publisher, self._lsl_last
        if last is None:
            return (None,)
        sent = last.sent if publisher is None else last.sent // max(1, int(last.rate))
        return (
            id(last),
            sent,
            publisher.consumers if publisher is not None else 0,
            publisher.error if publisher is not None else None,
        )

    def lsl_snapshot(
        self, *, final: bool = False, run_id: str | None = None
    ) -> dict[str, Any] | None:
        """The JSON document published on the LSL state stream.

        Only what changes during a run is here; the run's fixed facts
        (paradigm, subject, experimental condition) are in
        the stream metadata, see :mod:`.stream_meta`.  ``session_id`` stays so
        a single sample can still be matched to its session.

        With ``run_id`` the snapshot is bound to that run: None once the run
        is over, so a publisher never pushes another run's state.
        """
        with self._cond:
            if run_id is not None and not self._owns(run_id):
                return None
            session = dict(self._session)
            target = session.get("target") or None
            # No wall-clock time in the sample: each LSL sample carries its own
            # timestamp (monotonic, synchronised across machines by recorders).
            return {
                "schema": STATE_SCHEMA,
                "status": {"pending": "idle", "starting": "running", "closed": "idle"}.get(self._status, self._status),  # idle | running | stopping
                "phase": session.get("phase"),
                "session_id": session.get("session_id"),
                "error": session.get("error"),
                "block": session.get("block"),
                "trial": session.get("trials_done"),
                "target": dict(target) if target else None,
                "dwell_progress": session.get("dwell_progress"),
                "elapsed_s": session.get("block_elapsed"),
                "fps": session.get("fps"),
                "hits": self._lsl_counts["hits"],
                "timeouts": self._lsl_counts["timeouts"],
                "misclicks": self._lsl_counts["misclicks"],
                "last_trial": self._trials[-1] if self._trials else None,
                "final": bool(final),
            }

    def _view_locked(self, run_id: str, recorder: Any) -> None:
        """Step 1 done: the run's configuration is frozen and on disk."""
        with self._cond:
            if not self._owns(run_id):
                return
            self._session["data_dir"] = str(getattr(recorder, "dir", ""))
            self._session["session_id"] = getattr(recorder, "session_id", "")
            self._session["phase"] = "locked"
            self._bump()

    def _view_wait(self, run_id: str, step: str) -> bool:
        """Hold the session until the experimenter allows ``step``.

        Passes at once when there is nothing to confirm: no LSL stream to open
        (``streams``), or a run started from the command line (``--run-now``).
        Returns False when the run is aborted (or the panel closes) meanwhile.

        Two locked sections with the log line between them: nothing in the
        panel logs while holding ``self._cond`` (a slow console write would
        stall every thread waiting for the lock).  Nothing is lost in the gap:
        the wait loop checks its condition under the lock before it waits, so
        an ``advance``, a stop or a close that happened meanwhile is seen at
        once.
        """
        if step not in STEPS:
            raise ValueError(f"unknown startup step {step!r}")
        with self._cond:
            if not self._owns(run_id):
                return False
            if self._stop.is_set():
                # Aborted already (e.g. "中止" while step 2 was creating the
                # stream): do not announce a wait that cannot happen - no
                # phase change, no "await", no "waiting for the experimenter".
                return False
            current = self._current
            config = current["resolved"].config
            self._session["phase"] = "locked" if step == STREAMS else "ready"
            if step == STREAMS and not config.lsl_state:
                self._bump()
                return not self._stop.is_set()
            if current["source"] == "cli":
                passed = not self._stop.is_set()
                self._step_allowed(step, passed)
                self._bump()
                return passed
            self._gate.allowed = None
            self._session["await"] = step
            self._session["await_since"] = time.time()
            self._bump()
        logger.info("run #{} waiting for the experimenter: {}", run_id, step)
        with self._cond:
            while not (
                self._gate.allowed == step
                or self._stop.is_set()
                or self._closed
                or not self._owns(run_id)
            ):
                self._cond.wait(0.5)
            passed = self._gate.allowed == step and not self._stop.is_set() and not self._closed and self._owns(run_id)
            if self._owns(run_id):
                self._gate.allowed = None
                self._session["await"] = None
                self._session["await_since"] = None
                self._step_allowed(step, passed)
            self._bump()
        return passed

    def _step_allowed(self, step: str, passed: bool) -> None:
        """Mark what happens next, in the same locked section that clears
        ``await``, so the page never sees a moment in between.  The caller
        holds the lock.

        Step 2 (only waited for when the run wants a state stream): the stream
        is being created - ``streams_opening`` until it is open or failed, so
        the LSL card no longer asks for the click it already got.  Step 3: the
        paradigm only reports its first phase once its window, input and
        reward backend are open, which can take a while (an LSL input waits
        for data); until then the panel and the state stream say ``entering``
        instead of still claiming to be ready.
        """
        if not passed:
            return
        if step == STREAMS:
            self._session["streams_opening"] = True
        elif step == PARADIGM:
            self._session["phase"] = "entering"
            self._status = "running"

    def _view_streams_opened(self, run_id: str) -> dict[str, str | None]:
        """Step 2: open the LSL state stream (when the run has ``lsl_state``)."""
        with self._cond:
            if not self._owns(run_id):
                return {}
            wanted = self._current["resolved"].config.lsl_state
        if wanted:
            self._open_lsl_state()  # raises when the stream cannot be created
        with self._cond:
            if not self._owns(run_id):
                return {}
            self._session["streams_open"] = True
            self._session["streams_opening"] = False
            publisher = self._lsl_publisher
            self._bump()
        return {"state": publisher.stream_name if publisher is not None else None}

    def advance(self, run_id: str, step: str) -> dict[str, Any]:
        """Allow the startup step the running session is waiting for."""
        with self._cond:
            waiting = self._session.get("await") if self._owns(run_id) else None
            if waiting != step or self._stop.is_set() or self._closed or self._gate.allowed is not None:
                expected = {STREAMS: "开启 LSL", PARADIGM: "进入范式"}.get(step, step)
                raise RuntimeError(f"当前不在等待“{expected}”")
            self._gate.allowed = step
            self._bump()
        logger.info("startup step {!r} allowed from the web panel", step)
        return {"ok": True, "step": step}

    def _view_update(self, run_id: str, **fields: Any) -> None:
        closing = None
        with self._cond:
            if not self._owns(run_id):
                return
            changed = False
            for key, value in fields.items():
                if self._session.get(key) != value:
                    self._session[key] = value
                    changed = True
            if changed:
                self._bump()
            # The run is over: stop the LSL state stream right here instead
            # of waiting for the teardown, in this locked section so that no
            # periodic sample shows ``done`` before the final one.
            if fields.get("phase") == "done":
                closing = self._request_lsl_close(final_sample=True)
        if closing is not None:
            logger.info("LSL state stream {!r} closing", closing.stream_name)

    def _view_cursor(self, run_id: str, x_px: float, y_px: float, fps: float | None) -> None:
        with self._cond:
            if not self._owns(run_id):
                return
            self._session["cursor"] = (round(x_px, 1), round(y_px, 1))
            if fps is not None:
                self._session["fps"] = round(fps, 1)
            self._bump()

    def _view_trial(self, run_id: str, row: dict[str, Any], **fields: Any) -> None:
        closing = None
        with self._cond:
            if not self._owns(run_id):
                return
            self._trials.append(row)
            # The live counters use the trial-row convention documented on
            # ``Paradigm.trial_fields`` (outcome/misclicks).
            if row.get("outcome") == "hit":
                self._lsl_counts["hits"] += 1
            else:
                self._lsl_counts["timeouts"] += 1
            self._lsl_counts["misclicks"] += int(row.get("misclicks") or 0)
            self._session.update(fields)
            self._bump()
            # The last result together with the end of the run: the final
            # sample carries it, and nothing shows ``done`` before it.
            if fields.get("phase") == "done":
                closing = self._request_lsl_close(final_sample=True)
        if closing is not None:
            logger.info("LSL state stream {!r} closing", closing.stream_name)

    def _view_blocks(self, run_id: str, blocks: list[dict[str, Any]]) -> None:
        with self._cond:
            if not self._owns(run_id):
                return
            self._blocks = list(blocks)
            self._bump()

    def _owns(self, run_id: str) -> bool:
        return self._current is not None and self._current["run_id"] == run_id

    def _bump(self) -> None:
        self._version += 1
        self._cond.notify_all()

    def _initial_state(self, resolved: ResolvedConfig) -> dict[str, Any]:
        config = resolved.config
        return {
            "phase": "starting", "block": 1, "trials_done": 0,
            "paradigm": self.paradigm.name, "progress": dict(self.paradigm.progress(config)),
            "config": config.to_dict(),
        }

    def acquire(self) -> tuple[ResolvedConfig, str, str] | None:
        with self._cond:
            self._cond.wait_for(lambda: self._pending or self._closed)
            if self._closed:
                return None
            assert self._current is not None
            run_id, resolved, source = (
                self._current["run_id"], self._current["resolved"], self._current["source"],
            )
            self._pending = False
            self._status = "starting"
            self._bump()
        logger.info(
            "run #{} started from the web panel ({}): {}",
            run_id,
            source,
            self.paradigm.describe(resolved.config),
        )
        return resolved, source, run_id

    def finish(
        self,
        run_id: str,
        status: str,
        *,
        summary: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        with self._cond:
            if self._current is None or self._current["run_id"] != run_id:
                return
            self._finish_locked(run_id, status, summary, error)
        logger.info("run #{} {}", run_id, status)
        # The state stream lives only as long as the run.
        self._close_lsl_state(final_sample=True)

    def _finish_locked(
        self, run_id: str, status: str, summary: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        config = self._current["resolved"].config
        record = {
            "run_id": run_id,
            "status": status,
            "subject": config.subject,
            "session_id": self._session.get("session_id", ""),
            "paradigm": self.paradigm.name,
            **self._session["progress"],
            "data_dir": self._session.get("data_dir", ""),
            "started": self._current["started"],
            "finished": time.time(),
            "error": error,
        }
        for key in ("attempts", "hits", "misclicks", "timeouts", "bps", "duration_s"):
            record[key] = (summary or {}).get(key)
        self._runs.append(record)
        self._session["phase"] = "done"
        self._session["aborted"] = status != "finished"
        self._session["run_status"] = status
        self._session["error"] = error
        self._session["target"] = None
        self._session["await"] = None
        self._session["await_since"] = None
        self._session["streams_open"] = False
        self._session["streams_opening"] = False
        self._gate.allowed = None
        self._current = None
        self._status = "closed" if self._closed else "idle"
        self._stop.set()
        self._bump()

    def snapshot(self, trials_from: TrialCursor | None = None) -> dict[str, Any]:
        with self._cond:
            offset = 0
            if trials_from is not None and trials_from[0] == self._run_id:
                offset = min(max(0, trials_from[1]), len(self._trials))
            return self._payload(offset)

    def _payload(self, trials_sent: int) -> dict[str, Any]:
        """Build one message; caller holds the lock."""
        return {
            "run_id": self._run_id,
            "version": self._version,
            "closing": self._closed,
            "server_time": time.time(),
            "status": self._status,
            "control": self.control,
            "locked": self.locked,
            "paradigm": {
                "name": self.paradigm.name,
                "title": self.paradigm.title,
                "description": self.paradigm.description,
            },
            "state": dict(self._session),
            "trial_offset": trials_sent,
            "trials": self._trials[trials_sent:],
            "blocks": list(self._blocks),
            "runs": list(self._runs),
            "lsl": self.lsl_status(),
            "reward_device": self.reward_status(),
        }

    def wait_for_change(self, version: int, timeout: float) -> int:
        with self._cond:
            self._cond.wait_for(lambda: self._closed or self._version != version, timeout)
            return self._version

    def close(self) -> None:
        with self._cond:
            if self._closed:
                return
            self._closed = True
            if self._pending:
                self._pending = False
                assert self._run_id is not None
                self._finish_locked(self._run_id, "cancelled")
            if self._status != "testing":
                self._status = "closed" if self._current is None else "stopping"
            self._stop.set()
            self._bump()
        self._close_lsl_state()
        with self._cond:
            # The current run's publisher, or the one a run that just ended
            # (e.g. on Ctrl+C) asked to close: the process may exit right
            # after, so let it push its final sample and close first.
            last = self._lsl_last
        if last is not None:
            last.join(timeout=2.0)


    def config_state(self) -> tuple[ResolvedConfig, bool]:
        with self._cond:
            return self._config.current, self._status != "idle"

    def reset_draft(self) -> None:
        with self._cond:
            self._require_open()
            self._set_draft(self._config.base)

    def commit_draft(self, resolved: ResolvedConfig, version: int) -> None:
        with self._cond:
            self._require_open()
            self._check_draft_version(version)
            self._set_draft(resolved)

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("应用正在关闭")

    def submit(self, resolved: ResolvedConfig, source: str, version: int) -> str:
        initial = self._initial_state(resolved)
        with self._cond:
            self._check_draft_version(version)
            return self._queue(resolved, source, initial)

    def begin_test(self, version: int) -> None:
        with self._cond:
            self._check_draft_version(version)
            if self._closed or self._status != "idle":
                raise RuntimeError("实验运行中，奖励设备由会话占用，不能自检")
            self._status = "testing"
            self._bump()

    def end_test(self, error: str | None) -> None:
        with self._cond:
            self._reward_error = error
            self._status = "closed" if self._closed else "idle"
            self._bump()

    def wait_for_test(self, timeout: float) -> bool:
        with self._cond:
            return self._cond.wait_for(lambda: self._status != "testing", timeout)

    def session_dir(self, run_id: str) -> str | None:
        with self._cond:
            if self._owns(run_id):
                return self._session.get("data_dir")
            return next((run["data_dir"] for run in self._runs if run["run_id"] == run_id), None)


class SessionView:
    """Per-run monitoring handle handed to the session and the renderer."""

    def __init__(self, controller: RunController, run_id: str) -> None:
        self._controller = controller
        self._stop = controller._stop
        self._run_id = run_id

    @property
    def stop_requested(self) -> bool:
        return self._stop.is_set()

    def session_locked(self, recorder: Any) -> None:
        self._controller._view_locked(self._run_id, recorder)

    def wait_step(self, step: str) -> bool:
        return self._controller._view_wait(self._run_id, step)

    def streams_opened(self) -> dict[str, str | None]:
        return self._controller._view_streams_opened(self._run_id)

    def update(self, **fields: Any) -> None:
        self._controller._view_update(self._run_id, **fields)

    def cursor(self, x_px: float, y_px: float, fps: float | None = None) -> None:
        self._controller._view_cursor(self._run_id, x_px, y_px, fps)

    def add_trial(self, row: dict[str, Any], **fields: Any) -> None:
        self._controller._view_trial(self._run_id, row, **fields)

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        self._controller._view_blocks(self._run_id, blocks)

    def close(self) -> None:
        return None
