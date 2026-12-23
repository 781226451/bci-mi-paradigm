"""Bounded, multi-producer inbox with a single acknowledging consumer."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from threading import Lock

from .models import ErrorEvent, Severity
from .policy import ErrorPolicy


@dataclass(frozen=True, slots=True, eq=False)
class PendingError:
    """An identity token for a specific submission, even for repeated events."""

    event: ErrorEvent
    urgent: bool


class ErrorQueue:
    """FIFO per priority. Only report() may run outside the owner thread.

    Producers serialize admission with seal/close and only append on the right.
    The single consumer alone removes items on the left. Once it sees a head,
    no producer can change or remove that head before acknowledgement.
    """

    def __init__(self, policy: ErrorPolicy = ErrorPolicy(), *, capacity: int = 4096) -> None:
        if type(capacity) is not int or capacity < 1:
            raise ValueError("capacity must be a positive integer")
        self._policy = policy
        self._capacity = capacity
        self._admission_lock = Lock()
        self._urgent: deque[PendingError] = deque()
        self._ordinary: deque[PendingError] = deque()
        self._rejected = 0
        self._sealed = False
        self._closed = False

    def report(self, event: ErrorEvent) -> bool:
        """Accept an event or explicitly signal closure or capacity exhaustion."""
        if not isinstance(event, ErrorEvent):
            raise TypeError("expected an ErrorEvent")
        urgent = self._policy.should_stop(event)
        with self._admission_lock:
            if self._closed:
                return False
            if len(self._ordinary) + len(self._urgent) >= self._capacity:
                # One reserved slot per run makes the first loss visible even
                # when no producer can enqueue another diagnostic.
                if not self._rejected:
                    fault = ErrorEvent(
                        source="error_queue", code="queue_full", severity=Severity.CRITICAL,
                        message="Error queue capacity exceeded", time_s=event.time_s,
                        block=event.block, trial=event.trial, frame_index=event.frame_index,
                        reason=f"{event.source}.{event.code}",
                    )
                    self._urgent.append(PendingError(fault, True))
                self._rejected += 1
                return False
            pending = PendingError(event, urgent)
            (self._urgent if urgent else self._ordinary).append(pending)
            return True

    @property
    def rejected_count(self) -> int:
        """Number of capacity rejections, excluding reports after close."""
        return self._rejected

    @property
    def pending_count(self) -> int:
        return len(self._ordinary) + len(self._urgent)

    @property
    def stop_pending(self) -> bool:
        return not self._sealed and bool(self._urgent)

    def peek(self, *, resume: PendingError | None = None) -> PendingError | None:
        """Resume unfinished work, otherwise borrow the highest-priority head."""
        if resume is not None:
            lane = self._urgent if resume.urgent else self._ordinary
            if lane and lane[0] is resume:
                return resume
        # Check the priority lane last so an urgent arrival wins the selection.
        ordinary = self._ordinary[0] if self._ordinary else None
        return self._urgent[0] if self._urgent else ordinary

    def acknowledge(self, pending: PendingError) -> None:
        """Commit a completed delivery, even if a more urgent report arrived."""
        lane = self._urgent if pending.urgent else self._ordinary
        if not lane or lane[0] is not pending:
            raise ValueError("stale or foreign acknowledgement")
        lane.popleft()

    def seal(self) -> None:
        """Atomically separate accepted pre-outcome reports from late diagnostics."""
        if not self.try_seal():
            raise RuntimeError("cannot seal with pending errors")

    def try_seal(self) -> bool:
        """Allow the consumer to drain a report racing with the outcome."""
        with self._admission_lock:
            if not self._sealed and (self._urgent or self._ordinary):
                return False
            self._sealed = True
            return True

    @property
    def sealed(self) -> bool:
        return self._sealed

    def close(self) -> None:
        """Reject future reports. Already accepted reports remain available."""
        with self._admission_lock:
            self._closed = True
