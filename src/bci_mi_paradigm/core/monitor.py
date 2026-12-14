"""The state sink used by paradigm runners."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

STREAMS = "streams"
PARADIGM = "paradigm"
STEPS = (STREAMS, PARADIGM)


class SessionMonitor(Protocol):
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

    def complete(
        self, row: Mapping[str, Any] | None = None, *,
        state: Mapping[str, Any] | None = None, progress: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None, aborted: bool = False,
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

    def complete(self, row: Mapping[str, Any] | None = None, **fields: Any) -> None:
        pass
