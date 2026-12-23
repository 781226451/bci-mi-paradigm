"""Data owned by a single run and its identity-bound producer handle."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from ..core.config_resolve import ResolvedConfig
from ..core.monitor import CursorStreamStatus, FrameStream, RunStatus, StateStream
from ..recording.stream_meta import STATE_SCHEMA
from .startup_gate import StartupGate

if TYPE_CHECKING:
    from .run_controller import RunController


def validate_value(value: Any) -> None:
    """Validate ordinary JSON values, including finite numbers and string keys."""
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) in (tuple, list):
        for item in value:
            validate_value(item)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            validate_value(item)
        return
    raise TypeError(f"invalid monitor value: {type(value).__name__}")


@dataclass(frozen=True)
class RunRequest:
    run_id: str
    resolved: ResolvedConfig
    manual: bool
    config: dict[str, Any]
    plan: dict[str, Any]


@dataclass
class RunState:
    request: RunRequest
    started: float = field(default_factory=time.time)
    stop: threading.Event = field(default_factory=threading.Event)
    gate: StartupGate = field(default_factory=StartupGate)
    session_id: str | None = None
    data_dir: str | None = None
    state: dict[str, Any] = field(default_factory=dict)
    progress: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    trials: list[dict[str, Any]] = field(default_factory=list)
    blocks: list[dict[str, Any]] = field(default_factory=list)
    publisher: StateStream | None = None
    cursor_status: CursorStreamStatus | None = None
    pending_outcome: RunStatus | None = None
    outcome: str | None = None
    error: str | None = None
    lsl_error: str | None = None

    @property
    def frame_stream(self) -> FrameStream | None:
        if getattr(self.cursor_status, "kind", None) == "frame":
            return cast(FrameStream, self.cursor_status)
        return None

    def dynamic(self) -> dict[str, Any]:
        return {
            "state": dict(self.state), "progress": dict(self.progress), "metrics": dict(self.metrics),
        }

    def sample(self, status: str, *, final: bool) -> dict[str, Any]:
        sample = {
            "schema": STATE_SCHEMA, "run_id": self.request.run_id, "session_id": self.session_id,
            "status": status, "error": self.error, "final": final, **self.dynamic(),
        }
        stream_state = getattr(self.request.resolved.paradigm, "stream_state", None)
        if callable(stream_state):
            sample["state"] = stream_state(sample["state"])
        if self.trials:
            sample["last_trial"] = self.trials[-1]
        return sample


class SessionView:
    """A handle whose reads and writes can only affect the associated run."""

    def __init__(self, controller: RunController, run: RunState) -> None:
        self._controller = controller
        self._run_id = run.request.run_id
        self._stop = run.stop

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def stop_requested(self) -> bool:
        return self._stop.is_set()

    def session_locked(self, session_id: str, data_dir: str) -> None:
        self._controller.session_locked(self.run_id, session_id, data_dir)

    def wait_step(self, step: str, *, checkpoint: Callable[[], None] | None = None) -> bool:
        return self._controller.wait_step(self.run_id, step, checkpoint=checkpoint)

    def enter(self) -> bool:
        return self._controller.enter(self.run_id)

    def streams_opened(
        self, publisher: StateStream | None, cursor: CursorStreamStatus | None = None,
    ) -> bool:
        return self._controller.streams_opened(self.run_id, publisher, cursor)

    def stream_failed(self, error: str) -> None:
        self._controller.stream_failed(self.run_id, error)

    def lsl_snapshot(self) -> dict[str, Any] | None:
        return self._controller.lsl_snapshot(self.run_id)

    def update(
        self, *, state: Mapping[str, Any] | None = None,
        progress: Mapping[str, Any] | None = None, metrics: Mapping[str, Any] | None = None,
    ) -> None:
        self._controller.report(self.run_id, state=state, progress=progress, metrics=metrics)

    def add_trial(
        self, row: Mapping[str, Any], *, state: Mapping[str, Any] | None = None,
        progress: Mapping[str, Any] | None = None, metrics: Mapping[str, Any] | None = None,
    ) -> None:
        self._controller.report(self.run_id, row=row, state=state, progress=progress, metrics=metrics)

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        self._controller.report(self.run_id, blocks=blocks)

    def report_errors(self, summary: dict[str, Any]) -> None:
        self._controller.report_errors(self.run_id, summary)

    def resolve_outcome(self, requested: RunStatus) -> RunStatus:
        return self._controller.resolve_outcome(self.run_id, requested)

    def complete(
        self, row: Mapping[str, Any] | None = None, *, state: Mapping[str, Any] | None = None,
        progress: Mapping[str, Any] | None = None, metrics: Mapping[str, Any] | None = None,
        status: RunStatus = "finished", error: str | None = None,
    ) -> None:
        self._controller.report(
            self.run_id, row=row, state=state, progress=progress, metrics=metrics,
            outcome=status, error=error,
        )

    def seal(self, outcome: str, error: str | None = None) -> None:
        self._controller.seal(self.run_id, outcome, error)
