"""Serialize all draft, lifecycle and live-state operations."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loguru import logger

from ..core.config_resolve import ResolvedConfig
from ..core.control import TrialCursor
from ..core.monitor import STREAMS, STEPS
from ..core.params import plain
from .draft import ConfigDraft
from .startup_gate import StartupGate
from .run_state import RunRequest, RunState, SessionView, validate_value

if TYPE_CHECKING:
    from ..recording.lsl_state import LslStatePublisher


@dataclass(frozen=True)
class RunOutcome:
    status: str
    error: str | None = None
    duration_s: float | None = None
    metrics: Mapping[str, Any] = field(default_factory=dict)


class RunController:
    def __init__(self, draft: ConfigDraft) -> None:
        self._draft = draft
        self._cond = threading.Condition()
        self._version = 0
        self._status = "idle"
        self._closing = False
        self._run: RunState | None = None  # retained as a snapshot after finishing
        self._runs: deque[dict[str, Any]] = deque(maxlen=50)
        self._reward_error: str | None = None

    def _bump(self) -> None:
        self._version += 1
        self._cond.notify_all()

    def _active(self, run_id: str) -> RunState | None:
        if self._status in ("pending", "starting", "running", "stopping"):
            if self._run is not None and self._run.request.run_id == run_id:
                return self._run
        return None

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
            if run is None or run.sealed:
                raise RuntimeError("此实验已结束或已切换")
            self._stop_run(run)
            return True

    def _stop_run(self, run: RunState) -> None:
        run.stop.set()
        run.gate.clear()
        if self._status == "pending":
            self._finish(run, RunOutcome("cancelled"))
        else:
            self._status = "stopping"
            self._bump()

    def _can_start(self, run: RunState | None) -> bool:
        return (
            run is not None and self._status == "starting"
            and not self._closing and not run.stop.is_set() and not run.sealed
        )

    def session_locked(self, run_id: str, session_id: str, data_dir: str) -> None:
        with self._cond:
            run = self._active(run_id)
            if run is not None and not run.sealed:
                run.session_id, run.data_dir = session_id, data_dir
                if self._can_start(run):
                    run.gate.phase = "locked"
                self._bump()

    def wait_step(self, run_id: str, step: str) -> bool:
        if step not in STEPS:
            raise ValueError(f"unknown startup step {step!r}")
        with self._cond:
            run = self._active(run_id)
            if not self._can_start(run):
                return False
            assert run is not None
            wants_stream = run.request.resolved.config.lsl_state
            if step == STREAMS and not wants_stream:
                return True
            if step != STREAMS:
                run.gate.phase = "ready"
            if run.request.manual:
                run.gate.wait_for(step)
                self._bump()
        if run.request.manual:
            logger.info("run {} waiting for the experimenter: {}", run_id, step)
        with self._cond:
            if run.request.manual:
                self._cond.wait_for(
                    lambda: not self._can_start(self._active(run_id)) or run.gate.allowed == step
                )
            if not self._can_start(self._active(run_id)):
                return False
            run.gate.clear()
            run.gate.phase = "opening" if step == STREAMS else "entering"
            self._bump()
            return True

    def advance(self, run_id: str, step: str) -> None:
        with self._cond:
            run = self._active(run_id)
            if not self._can_start(run):
                raise RuntimeError("此实验无法继续启动")
            assert run is not None
            run.gate.confirm(step)
            self._bump()

    def streams_opened(self, run_id: str, publisher: LslStatePublisher | None) -> bool:
        with self._cond:
            run = self._active(run_id)
            if not self._can_start(run):
                return False
            assert run is not None
            if run.gate.streams_open:
                return False
            run.publisher = publisher
            run.gate.streams_open = True
            run.gate.phase = "ready"
            self._bump()
            return True

    def stream_failed(self, run_id: str, error: str) -> None:
        with self._cond:
            run = self._active(run_id)
            if run is not None and not run.sealed:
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

    def report(
        self, run_id: str, *, row: Mapping[str, Any] | None = None,
        state: Mapping[str, Any] | None = None, progress: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None, blocks: list[dict[str, Any]] | None = None,
        outcome: str | None = None,
    ) -> None:
        updates = (dict(state or {}), dict(progress or {}), dict(metrics or {}))
        trial = dict(row) if row is not None else None
        if row is not None or blocks is not None or outcome is not None:
            validate_value((trial, blocks, updates))
        with self._cond:
            run = self._active(run_id)
            if run is None or run.sealed or self._status not in ("running", "stopping"):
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
                self._seal(run, "aborted" if run.stop.is_set() else outcome)
            if changed or trial is not None or blocks is not None or outcome is not None:
                self._bump()

    def _seal(self, run: RunState, outcome: str, error: str | None = None) -> None:
        if run.sealed:
            return
        run.sealed = True
        run.outcome = outcome
        run.error = error
        run.gate.clear()
        if run.publisher is not None:
            run.publisher.close(run.sample(outcome, final=True))

    def seal(self, run_id: str, outcome: str, error: str | None) -> None:
        with self._cond:
            run = self._active(run_id)
            if run is not None and not run.sealed:
                self._seal(run, outcome, error)
                self._bump()

    def lsl_snapshot(self, run_id: str) -> dict[str, Any] | None:
        with self._cond:
            run = self._active(run_id)
            if run is None or run.sealed or run.publisher is None:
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
        status = outcome.status
        if status == "finished" and (run.outcome == "aborted" or (run.stop.is_set() and not run.sealed)):
            status = "aborted"
        self._seal(run, status, outcome.error)
        run.outcome, run.error = status, outcome.error
        self._runs.append({
            "run_id": run.request.run_id, "status": status, "subject": run.request.resolved.config.subject,
            "paradigm": run.request.resolved.paradigm.name, "session_id": run.session_id,
            "data_dir": run.data_dir, "started": run.started, "finished": time.time(),
            "error": outcome.error, "duration_s": outcome.duration_s,
            "plan": run.request.plan, "metrics": dict(outcome.metrics),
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
            active = self._status in ("pending", "starting", "running", "stopping")
            config = run.request.resolved.config if active and run else self._draft.current.config
            run_id = run.request.run_id if run else None
            offset = 0
            if run is not None and trials_from is not None and trials_from[0] == run_id:
                offset = min(max(0, trials_from[1]), len(run.trials))
            status = self._status
            startup = run.gate.snapshot() if run else StartupGate(phase="idle").snapshot()
            live = bool(run and run.publisher and not run.sealed)
            publisher = run.publisher if run else None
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
            "stream": config.lsl_state_stream, "rate": config.lsl_state_rate,
            "sent": publisher.sent if publisher else 0,
            "consumers": publisher.consumers if publisher and live else 0,
            "error": lsl_error or (publisher.error if publisher else None),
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
            elif self._run is not None and self._status in ("pending", "starting", "running", "stopping"):
                self._stop_run(self._run)
            else:
                self._bump()

    def wait_closed(self, timeout: float) -> bool:
        with self._cond:
            return self._cond.wait_for(lambda: self._status == "closed", timeout)
