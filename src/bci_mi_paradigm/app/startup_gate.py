"""Per-run confirmation state. Access is serialized by RunController."""

from dataclasses import dataclass
import time


@dataclass
class StartupGate:
    phase: str = "starting"
    awaiting: str | None = None
    since: float | None = None
    allowed: str | None = None
    streams_open: bool = False

    def wait_for(self, step: str) -> None:
        self.awaiting = step
        self.since = time.time()
        self.allowed = None

    def confirm(self, step: str) -> None:
        if self.awaiting != step or self.allowed is not None:
            label = {"streams": "开启 LSL", "paradigm": "进入范式"}.get(step, step)
            raise RuntimeError(f"当前不在等待“{label}”")
        self.allowed = step

    def clear(self) -> None:
        self.awaiting = self.since = self.allowed = None

    def snapshot(self) -> dict:
        return {
            "phase": self.phase, "await": self.awaiting,
            "await_since": self.since, "streams_open": self.streams_open,
        }
