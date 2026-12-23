"""Stateless session error policy."""

from dataclasses import dataclass

from .models import ErrorEvent, Severity


@dataclass(frozen=True, slots=True)
class ErrorPolicy:
    """Unknown failures, including LSL and input failures, stop by default."""

    stop_on_reward_error: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.stop_on_reward_error, bool):
            raise TypeError("stop_on_reward_error must be a bool")

    def should_stop(self, event: ErrorEvent) -> bool:
        if event.severity is Severity.CRITICAL:
            return True
        if event.severity is Severity.WARNING:
            return False
        if event.source == "reward":
            return self.stop_on_reward_error
        return event.source not in {"monitor", "runtime_log"}
