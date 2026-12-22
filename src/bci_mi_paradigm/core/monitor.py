"""The state sink used by paradigm runners."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, Protocol

RunStatus = Literal["finished", "aborted", "failed", "stopped"]

STREAMS = "streams"
PARADIGM = "paradigm"
STEPS = (STREAMS, PARADIGM)


class StreamStatus(Protocol):
    """Read the counters cached by the thread that owns the outlet."""

    @property
    def sent(self) -> int: ...

    @property
    def consumers(self) -> int: ...

    @property
    def error(self) -> str | None: ...


class CursorStreamStatus(StreamStatus, Protocol):
    @property
    def stream_name(self) -> str: ...


class FrameStream(CursorStreamStatus, Protocol):
    """Queue a session boundary without performing I/O under the controller lock."""

    def session_event(self, sample: dict[str, Any]) -> None: ...


class StateStream(StreamStatus, Protocol):
    """The run controller also requests the final state snapshot."""

    def close(self, final: Mapping[str, Any] | None = None) -> None: ...


class SessionMonitor(Protocol):
    """Report JSON values. Replace nested objects instead of editing them after submission."""

    @property
    def stop_requested(self) -> bool: ...

    def update(
        self, *, state: Mapping[str, Any] | None = None,
        progress: Mapping[str, Any] | None = None, metrics: Mapping[str, Any] | None = None,
    ) -> None: ...

    def add_trial(
        self, row: Mapping[str, Any], *, state: Mapping[str, Any] | None = None,
        progress: Mapping[str, Any] | None = None, metrics: Mapping[str, Any] | None = None,
    ) -> None: ...

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None: ...

    def resolve_outcome(self, requested: RunStatus) -> RunStatus: ...

    def complete(
        self, row: Mapping[str, Any] | None = None, *,
        state: Mapping[str, Any] | None = None, progress: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None, status: RunStatus = "finished", error: str | None = None,
    ) -> None: ...


class NullMonitor:
    """Discard updates when a runner is exercised on its own."""

    stop_requested = False

    def update(self, **fields: Any) -> None:
        pass

    def add_trial(self, row: Mapping[str, Any], **fields: Any) -> None:
        pass

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        pass

    def resolve_outcome(self, requested: RunStatus) -> RunStatus:
        return requested

    def complete(self, row: Mapping[str, Any] | None = None, **fields: Any) -> None:
        pass
