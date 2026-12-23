"""Immutable error data shared by producers and the session owner."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite
from uuid import uuid4


class Severity(StrEnum):
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorEvent:
    """Capture time and context at the source. Preserve the ID when forwarding."""

    source: str
    code: str
    message: str
    time_s: float
    severity: Severity = Severity.ERROR
    error_id: str = field(default_factory=lambda: uuid4().hex)
    block: int | None = None
    trial: int | None = None
    frame_index: int | None = None
    reward_id: int | None = None
    stage: str | None = None
    device_id: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        for name in ("source", "code", "error_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        object.__setattr__(self, "source", self.source.strip().lower())
        object.__setattr__(self, "severity", Severity(self.severity))
        for name in ("message", "stage", "device_id", "reason"):
            value = getattr(self, name)
            if value is None and name != "message":
                continue
            if not isinstance(value, str):
                raise TypeError(f"{name} must be a string")
        # PsychoPy's Timestamp is a float subclass with its own display format.
        if isinstance(self.time_s, bool) or not isinstance(self.time_s, (int, float)):
            raise ValueError("time_s must be a finite number")
        try:
            timestamp = float(self.time_s)
        except OverflowError as exc:
            raise ValueError("time_s must be a finite number") from exc
        if not isfinite(timestamp):
            raise ValueError("time_s must be a finite number")
        object.__setattr__(self, "time_s", timestamp)
        for name in ("block", "trial", "frame_index", "reward_id"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError(f"{name} must be a non-negative integer or None")


class ReportedError(RuntimeError):
    """Propagate a worker failure without assigning it another identity."""

    def __init__(self, event: ErrorEvent) -> None:
        super().__init__(event.message)
        self.event = event


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorDecision:
    """Actions for the coordinator to execute once for the handled event."""

    stop_session: bool
    record_event: bool
    notify_monitor: bool
    log_runtime: bool
