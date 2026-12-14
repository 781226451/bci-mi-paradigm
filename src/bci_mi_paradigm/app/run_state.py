"""Data owned by a single run and its identity-bound producer handle."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..core.config_resolve import ResolvedConfig
from ..recording.stream_meta import STATE_SCHEMA
from .startup_gate import StartupGate

if TYPE_CHECKING:
    from ..recording.lsl_state import LslStatePublisher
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
    publisher: LslStatePublisher | None = None
    sealed: bool = False
    outcome: str | None = None
    error: str | None = None
    lsl_error: str | None = None

    def dynamic(self) -> dict[str, Any]:
        return {
            "state": dict(self.state), "progress": dict(self.progress), "metrics": dict(self.metrics),
        }

    def sample(self, status: str, *, final: bool) -> dict[str, Any]:
        # The current outlet still publishes the phase-4 sample format.
        fields = {**self.state, **self.progress, **self.metrics}
        return {
            "schema": STATE_SCHEMA,
            "status": "running" if status == "starting" else status,
            "phase": self.state.get("phase", self.gate.phase),
            "session_id": self.session_id or "",
            "subject": self.request.resolved.config.subject,
            "paradigm": self.request.resolved.paradigm.name,
            "block": fields.get("block"),
            "trial": fields.get("trials_done"),
            "target": fields.get("target"),
            "cursor": fields.get("cursor"),
            "fps": fields.get("fps"),
            "dwell_progress": fields.get("dwell_progress"),
            "hits": fields.get("hits", 0),
            "timeouts": fields.get("timeouts", 0),
            "misclicks": fields.get("misclicks", 0),
            "last_trial": self.trials[-1] if self.trials else None,
            "final": final,
        }



class SessionView:
    """A handle whose reads and writes can only affect the associated run."""

    def __init__(self, controller: RunController, run: RunState) -> None:
        self._controller = controller
        self.run_id = run.request.run_id
        self._stop = run.stop

    @property
    def stop_requested(self) -> bool:
        return self._stop.is_set()

    def session_locked(self, session_id: str, data_dir: str) -> None:
        self._controller.session_locked(self.run_id, session_id, data_dir)

    def wait_step(self, step: str) -> bool:
        return self._controller.wait_step(self.run_id, step)

    def enter(self) -> bool:
        return self._controller.enter(self.run_id)

    def streams_opened(self, publisher: LslStatePublisher | None) -> bool:
        return self._controller.streams_opened(self.run_id, publisher)

    def stream_failed(self, error: str) -> None:
        self._controller.stream_failed(self.run_id, error)

    def lsl_snapshot(self) -> dict[str, Any] | None:
        return self._controller.lsl_snapshot(self.run_id)

    def update(self, **fields: Any) -> None:
        self._controller.report(self.run_id, **fields)

    def add_trial(self, row: Mapping[str, Any], **fields: Any) -> None:
        self._controller.report(self.run_id, row=row, **fields)

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        self._controller.report(self.run_id, blocks=blocks)

    def complete(self, row: Mapping[str, Any] | None = None, *, aborted: bool = False,
                 **fields: Any) -> None:
        self._controller.report(
            self.run_id, row=row, outcome="aborted" if aborted else "finished", **fields,
        )

    def seal(self, outcome: str, error: str | None = None) -> None:
        self._controller.seal(self.run_id, outcome, error)
