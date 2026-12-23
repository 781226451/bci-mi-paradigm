"""Serialize all draft, lifecycle and live-state operations."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from ..core.config_resolve import ResolvedConfig
from ..core.control import TrialCursor
from ..core.monitor import STREAMS, STEPS, CursorStreamStatus, RunStatus, StateStream
from ..core.params import plain
from .draft import ConfigDraft
from .startup_gate import StartupGate
from .run_state import RunRequest, RunState, SessionView, validate_value


@dataclass(frozen=True)
class RunOutcome:
    status: str
    error: str | None = None
    duration_s: float | None = None
    metrics: Mapping[str, Any] = field(default_factory=dict)


# Lifecycle (docs/station-refactor.md, 4.1):
#   idle -> pending -> starting -> running
#   starting/running --stop--> stopping
#   starting/running/stopping --seal--> finishing   (outcome sealed, paradigm cleaning up)
#   finishing --stop--> finishing                   (only releases the end screen)
#   any active state --finish--> idle (closed while closing)
#   idle <-> testing (reward self-test), idle --close--> closed
ACTIVE = ("pending", "starting", "running", "stopping", "finishing")
REPORTING = ("running", "stopping")


class RunController:
    def __init__(self, draft: ConfigDraft) -> None:
        self._draft = draft
        self._cond = threading.Condition()
        self._version = 0
        self._status = "idle"
        self._closing = False
        self._run: RunState | None = None  # kept after the run ends: idle shows its outcome
        self._runs: deque[dict[str, Any]] = deque(maxlen=50)
        self._reward_error: str | None = None

    def _bump(self) -> None:
        self._version += 1
        self._cond.notify_all()

    def _active(self, run_id: str) -> RunState | None:
        if self._status in ACTIVE:
            if self._run is not None and self._run.request.run_id == run_id:
                return self._run
        return None

    def _unsealed(self, run_id: str) -> RunState | None:
        """The active run while its outcome is still open (not yet ``finishing``)."""
        return None if self._status == "finishing" else self._active(run_id)

    def _available(self) -> None:
        if self._closing or self._status != "idle":
            raise RuntimeError("已有实验在运行或等待启动，或奖励设备被占用，或应用正在关闭")

    def _open(self) -> None:
        if self._closing:
            raise RuntimeError("应用正在关闭")

    def draft_state(self) -> tuple[ResolvedConfig, int, bool]:
        with self._cond:
            return self._draft.current, self._draft.version, self._status != "idle"

    def replace_draft(self, resolved: ResolvedConfig | None, version: int | None = None) -> None:
        with self._cond:
            self._open()
            if version is not None:
                self._draft.check(version)
            self._draft.replace(self._draft.base if resolved is None else resolved)
            self._bump()

    def submit(self, request: RunRequest, version: int, *, commit_draft: bool) -> None:
        with self._cond:
            self._available()
            self._draft.check(version)
            if commit_draft:
                self._draft.replace(request.resolved)
            self._run = RunState(request)
            self._status = "pending"
            self._bump()

    def acquire(self) -> tuple[RunRequest, SessionView] | None:
        with self._cond:
            self._cond.wait_for(lambda: self._status == "pending" or self._closing)
            if self._closing:
                return None
            run = self._run
            assert run is not None
            self._status = "starting"
            self._bump()
            return run.request, SessionView(self, run)

    def stop(self, run_id: str) -> bool:
        with self._cond:
            run = self._active(run_id)
            if run is None:
                raise RuntimeError("此实验已结束或已切换")
            self._stop_run(run)
            return True

    def _stop_run(self, run: RunState) -> None:
        run.stop.set()
        run.gate.clear()
        if self._status == "pending":
            self._finish(run, RunOutcome("cancelled"))
        elif self._status == "finishing" or run.pending_outcome is not None:
            # The stop decision is fixed. Only release the end screen.
            self._bump()
        else:
            self._status = "stopping"
            self._bump()

    def _can_start(self, run: RunState | None) -> bool:
        return (
            run is not None and self._status == "starting"
            and not self._closing and not run.stop.is_set()
        )

    def session_locked(self, run_id: str, session_id: str, data_dir: str) -> None:
        with self._cond:
            run = self._unsealed(run_id)
            if run is not None:
                run.session_id, run.data_dir = session_id, data_dir
                if self._can_start(run):
                    run.gate.phase = "locked"
                self._bump()

    def wait_step(
        self, run_id: str, step: str, *, checkpoint: Callable[[], None] | None = None,
    ) -> bool:
        if step not in STEPS:
            raise ValueError(f"unknown startup step {step!r}")
        with self._cond:
            run = self._active(run_id)
            if not self._can_start(run):
                return False
            assert run is not None
            if step == STREAMS and not run.request.resolved.config.lsl_state:
                return True
            if not run.request.manual:
                run.gate.allow(step)
                self._bump()
                return True
            if step != STREAMS:
                run.gate.phase = "ready"
            run.gate.wait_for(step)
            self._bump()
        logger.info("run {} waiting for the experimenter: {}", run_id, step)
        while True:
            with self._cond:
                if self._cond.wait_for(
                    lambda: not self._can_start(self._active(run_id)) or run.gate.allowed == step,
                    timeout=0.1 if checkpoint else None,
                ):
                    return self._can_start(self._active(run_id))
            # A worker may fail while the operator is at the startup gate.
            # Never perform error reporting while holding the controller lock.
            if checkpoint:
                checkpoint()

    def advance(self, run_id: str, step: str) -> None:
        with self._cond:
            run = self._active(run_id)
            if not self._can_start(run):
                raise RuntimeError("此实验无法继续启动")
            assert run is not None
            run.gate.confirm(step)
            self._bump()

    def streams_opened(
        self, run_id: str, publisher: StateStream | None, cursor: CursorStreamStatus | None = None,
    ) -> bool:
        with self._cond:
            run = self._active(run_id)
            if run is None or run.gate.streams_open:
                return False
            if not self._can_start(run):
                # A stop may race with outlet creation. Keep the new Web Grid
                # outlet reachable for session_end without releasing the gate.
                if self._status == "stopping" and getattr(cursor, "kind", None) == "frame":
                    run.cursor_status = cursor
                return False
            run.publisher = publisher
            run.cursor_status = cursor
            run.gate.streams_open = True
            run.gate.phase = "ready"
            self._bump()
            return True

    def stream_failed(self, run_id: str, error: str) -> None:
        with self._cond:
            run = self._unsealed(run_id)
            if run is not None:
                run.lsl_error = error
                self._bump()

    def enter(self, run_id: str) -> bool:
        with self._cond:
            run = self._active(run_id)
            if not self._can_start(run):
                return False
            assert run is not None
            run.gate.clear()
            self._status = "running"
            # The recorder can subscribe during the startup gate. Announce
            # entry only once it is released, before any presentation flips.
            if (frames := run.frame_stream) is not None:
                frames.session_event(run.sample(self._status, final=False))
            self._bump()
            return True

    def begin_test(self, version: int) -> None:
        with self._cond:
            self._available()
            self._draft.check(version)
            self._status = "testing"
            self._bump()

    def end_test(self, error: str | None) -> None:
        with self._cond:
            self._reward_error = error
            self._status = "closed" if self._closing else "idle"
            self._bump()

    def report_errors(self, run_id: str, summary: dict[str, Any]) -> None:
        """Publish diagnostics during startup and cleanup without reopening the outcome."""
        validate_value(summary)
        with self._cond:
            run = self._active(run_id)
            if run is not None:
                run.metrics["errors"] = summary
                self._bump()

    def resolve_outcome(self, run_id: str, requested: RunStatus) -> RunStatus:
        """Freeze the stop decision before writing files, without holding the lock for I/O."""
        with self._cond:
            run = self._unsealed(run_id)
            if run is None:
                raise RuntimeError("cannot finalize an inactive run")
            if run.pending_outcome is None:
                run.pending_outcome = (
                    "aborted" if requested == "finished" and run.stop.is_set() else requested
                )
            return run.pending_outcome

    def report(
        self, run_id: str, *, row: Mapping[str, Any] | None = None,
        state: Mapping[str, Any] | None = None, progress: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None, blocks: list[dict[str, Any]] | None = None,
        outcome: RunStatus | None = None, error: str | None = None,
    ) -> None:
        updates = (dict(state or {}), dict(progress or {}), dict(metrics or {}))
        trial = dict(row) if row is not None else None
        if row is not None or blocks is not None or outcome is not None:
            validate_value((trial, blocks, updates))
        with self._cond:
            run = self._active(run_id)
            if run is None or self._status not in REPORTING:
                return
            changed = False
            for target, update in zip((run.state, run.progress, run.metrics), updates):
                if update and any(key not in target or target[key] != value for key, value in update.items()):
                    target.update(update)
                    changed = True
            if trial is not None:
                run.trials.append(trial)
            if blocks is not None:
                run.blocks = list(blocks)
            if outcome is not None:
                # A local write failure may still override a reserved success.
                if outcome == "finished":
                    outcome = run.pending_outcome or ("aborted" if run.stop.is_set() else "finished")
                self._seal(run, outcome, error)
            if changed or trial is not None or blocks is not None or outcome is not None:
                self._bump()

    def _seal(self, run: RunState, outcome: str, error: str | None = None) -> None:
        """Fix the outcome and publish the final sample; the run enters ``finishing``."""
        if run.outcome is not None:
            return
        run.outcome = outcome
        run.error = error
        run.gate.clear()
        self._status = "finishing"
        if run.publisher is not None:
            run.publisher.close(run.sample(outcome, final=True))
        elif (frames := run.frame_stream) is not None:
            # This also covers aborts at the startup gate and exceptions
            # before a runner exists. Never replace an already sealed result.
            try:
                frames.session_event(run.sample(outcome, final=True))
            except Exception as exc:
                run.lsl_error = f"{type(exc).__name__}: {exc}"
                logger.exception("could not queue the LSL session_end event")

    def seal(self, run_id: str, outcome: str, error: str | None) -> None:
        with self._cond:
            run = self._unsealed(run_id)
            if run is not None:
                self._seal(run, outcome, error)
                self._bump()

    def lsl_snapshot(self, run_id: str) -> dict[str, Any] | None:
        with self._cond:
            run = self._unsealed(run_id)
            if run is None or (run.publisher is None and run.cursor_status is None):
                return None
            return run.sample(self._status, final=False)

    def finish(self, run_id: str, outcome: RunOutcome) -> None:
        metrics = dict(outcome.metrics)
        validate_value((metrics, outcome.duration_s))
        with self._cond:
            run = self._active(run_id)
            if run is not None:
                self._finish(run, outcome)

    def _finish(self, run: RunState, outcome: RunOutcome) -> None:
        if run.outcome is None:
            # A stop requested before the outcome was sealed aborts the run; one on the
            # end screen (``finishing``) only released it.
            status = outcome.status
            if status == "finished" and run.stop.is_set():
                status = "aborted"
            self._seal(run, status, outcome.error)
        # The sealed outcome is final, matching the LSL final sample.  An error raised
        # while cleaning up after it is recorded beside the outcome.
        status = run.outcome
        assert status is not None
        errors = [error for error in (run.error, outcome.error) if error]
        run.error = "; ".join(dict.fromkeys(errors)) or None
        self._runs.append({
            "run_id": run.request.run_id, "status": status, "subject": run.request.resolved.config.subject,
            "paradigm": run.request.resolved.paradigm.name, "session_id": run.session_id,
            "data_dir": run.data_dir, "started": run.started, "finished": time.time(),
            "error": run.error, "duration_s": outcome.duration_s,
            "plan": run.request.plan, "metrics": {
                **outcome.metrics, **({"errors": run.metrics["errors"]} if "errors" in run.metrics else {}),
            },
        })
        self._status = "closed" if self._closing else "idle"
        self._bump()

    def session_dir(self, run_id: str) -> str | None:
        with self._cond:
            if self._run is not None and self._run.request.run_id == run_id:
                return self._run.data_dir
            return next((run["data_dir"] for run in self._runs if run["run_id"] == run_id), None)

    def snapshot(self, trials_from: TrialCursor | None = None) -> dict[str, Any]:
        with self._cond:
            run = self._run
            active = self._status in ACTIVE
            config = run.request.resolved.config if active and run else self._draft.current.config
            run_id = run.request.run_id if run else None
            offset = 0
            if run is not None and trials_from is not None and trials_from[0] == run_id:
                offset = min(max(0, trials_from[1]), len(run.trials))
            status = self._status
            startup = run.gate.snapshot() if run else StartupGate(phase="idle").snapshot()
            publisher = run.publisher if run else None
            cursor = run.cursor_status if run else None
            frame = cursor if publisher is None else None
            primary = publisher or frame
            live = bool(primary and active and self._status != "finishing")
            lsl_error = run.lsl_error if run else None
            reward_error = self._reward_error
            snapshot = {
                "version": self._version, "closing": self._closing,
                "status": status, "server_time": time.time(), "run_id": run_id,
                "session_id": run.session_id if run else None,
                "data_dir": run.data_dir if run else None,
                "config": run.request.config if run else None,
                "plan": run.request.plan if run else {},
                "startup": startup,
                "error": run.error if run else None, "outcome": run.outcome if run else None,
                **(run.dynamic() if run else {"state": {}, "progress": {}, "metrics": {}}),
                "trial_offset": offset, "trials": run.trials[offset:] if run else [],
                "blocks": list(run.blocks) if run else [], "runs": list(self._runs),
            }
        snapshot["lsl"] = {
            "enabled": config.lsl_state, "live": live, "running": active,
            "streams_open": active and startup["streams_open"],
            "opening": active and startup["phase"] == "opening" and status == "starting",
            "stream": frame.stream_name if frame else config.lsl_state_stream,
            "rate": 0 if frame else config.lsl_state_rate,
            "sent": primary.sent if primary else 0,
            "consumers": primary.consumers if primary and live else 0,
            "error": lsl_error or (primary.error if primary else None),
            "cursor": {
                "stream": cursor.stream_name,
                "live": live and cursor.error is None,
                "sent": cursor.sent,
                "consumers": cursor.consumers if live and cursor.error is None else 0,
                "error": cursor.error,
            } if cursor is not None and frame is None else None,
        }
        snapshot["reward_device"] = {
            "kind": config.reward, "params": plain(config.device("reward")), "error": reward_error,
        }
        return snapshot

    def wait_for_change(self, version: int, timeout: float) -> int:
        with self._cond:
            self._cond.wait_for(lambda: self._closing or self._version != version, timeout)
            return self._version

    def close(self) -> None:
        with self._cond:
            if self._closing:
                return
            self._closing = True
            if self._status == "idle":
                self._status = "closed"
                self._bump()
            elif self._run is not None and self._status in ACTIVE:
                self._stop_run(self._run)
            else:
                self._bump()

    def wait_closed(self, timeout: float) -> bool:
        with self._cond:
            return self._cond.wait_for(lambda: self._status == "closed", timeout)
