"""The only reporting interface required by a worker."""

from typing import Protocol

from .models import ErrorEvent


class ErrorSink(Protocol):
    def report(self, event: ErrorEvent) -> bool:
        """Return whether this session accepted the event."""
        ...
