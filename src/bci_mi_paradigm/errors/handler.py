"""Session-local decisions. Only the coordinator thread calls this module."""

from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import asdict

from .models import ErrorDecision, ErrorEvent, Severity
from .policy import ErrorPolicy
from .queue import ErrorQueue, PendingError

_OUTPUTS = frozenset({"recorder", "monitor", "runtime_log"})
_RANK = {Severity.WARNING: 0, Severity.ERROR: 1, Severity.CRITICAL: 2}
# Output warnings may travel only towards the runtime log. Failures permanently
# remove a channel, so they can still use all other working outputs.
_WARNING_EXCLUSIONS = {
    "monitor": {"recorder"},
    "runtime_log": {"recorder", "monitor"},
}


class ErrorHandler:
    """Reduce synchronous and queued reports without calling any output."""

    def __init__(
        self, policy: ErrorPolicy = ErrorPolicy(), *, capacity: int = 4096, history_limit: int = 8192,
    ) -> None:
        if type(history_limit) is not int or history_limit < 1:
            raise ValueError("history_limit must be a positive integer")
        self._policy = policy
        self._queue = ErrorQueue(policy, capacity=capacity)
        self._current: tuple[PendingError, ErrorDecision | None] | None = None
        self._history_limit = history_limit
        self._seen: OrderedDict[tuple[str, str], Severity] = OrderedDict()
        self._failed_outputs: set[str] = set()
        self._stop_cause: ErrorEvent | None = None
        self._duplicates = 0
        self._counts: Counter[Severity] = Counter()
        self._latest: ErrorEvent | None = None

    def summary(self) -> dict[str, object]:
        """Snapshot decisions, counting severity upgrades but not delivery retries."""
        return {
            "total": self._counts.total(),
            "warnings": self._counts[Severity.WARNING],
            "errors": self._counts[Severity.ERROR],
            "critical": self._counts[Severity.CRITICAL],
            "duplicates": self._duplicates,
            "rejected": self._queue.rejected_count,
            "stop_cause": self._snapshot(self._stop_cause),
            "latest": self._snapshot(self._latest),
            "failed_outputs": sorted(self._failed_outputs),
        }

    @staticmethod
    def _snapshot(event: ErrorEvent | None) -> dict[str, object] | None:
        if event is None:
            return None
        return {**asdict(event), "severity": event.severity.value}

    @property
    def queue(self) -> ErrorQueue:
        """Give producers this inbox through the ErrorSink protocol."""
        return self._queue

    @property
    def stop_cause(self) -> ErrorEvent | None:
        """First event that requested a stop, retained through shutdown."""
        return self._stop_cause

    @property
    def failed_outputs(self) -> frozenset[str]:
        return frozenset(self._failed_outputs)

    @property
    def history_size(self) -> int:
        return len(self._seen)

    @property
    def duplicate_count(self) -> int:
        return self._duplicates

    def seal(self) -> None:
        """Require all accepted reports to be acknowledged before committing."""
        self._queue.seal()

    def next_pending(self) -> tuple[PendingError, ErrorDecision | None] | None:
        """Retain the stop decision on retry and skip newly failed outputs."""
        # The queue head is authoritative if cancellation interrupted an ack.
        previous = self._current[0] if self._current else None
        pending = self._queue.peek(resume=previous)
        if pending is None:
            self._current = None
            return None
        if self._current is None or pending is not previous:
            decision = self._plan(pending.event, urgent=pending.urgent)
            # Store the decision before mutating the deduplication history.
            self._current = (pending, decision)
        elif self._current[1] is not None and self._failed_outputs:
            # A synchronous output failure may have occurred during delivery.
            self._current = (pending, self._route(pending.event, self._current[1].stop_session))
        self._commit(pending.event, self._current[1])
        return self._current

    def acknowledge(self, pending: PendingError) -> None:
        if self._current is None or self._current[0] is not pending:
            raise ValueError("no matching delivery")
        self._queue.acknowledge(pending)
        self._current = None

    def handle(self, event: ErrorEvent) -> ErrorDecision | None:
        """Handle a synchronous report on the owner thread."""
        decision = self._plan(event)
        self._commit(event, decision)
        return decision

    def _plan(self, event: ErrorEvent, *, urgent: bool | None = None) -> ErrorDecision | None:
        key = (event.source, event.error_id)
        previous = self._seen.get(key)
        if previous is not None and _RANK[previous] >= _RANK[event.severity]:
            self._seen.move_to_end(key)
            self._duplicates += 1
            return None

        # A policy exception must leave the event eligible for another attempt.
        if urgent is None:
            urgent = self._policy.should_stop(event)
        stop = not self._queue.sealed and self._stop_cause is None and urgent
        return self._route(event, stop)

    def _route(self, event: ErrorEvent, stop: bool) -> ErrorDecision:
        excluded = self._failed_outputs | {event.source}
        if event.severity is Severity.WARNING:
            excluded.update(_WARNING_EXCLUSIONS.get(event.source, ()))
        return ErrorDecision(
            stop_session=stop,
            record_event="recorder" not in excluded,
            notify_monitor="monitor" not in excluded,
            log_runtime="runtime_log" not in excluded,
        )

    def _commit(self, event: ErrorEvent, decision: ErrorDecision | None) -> None:
        """Safe to replay after an interrupted delivery."""
        if decision is None:
            return
        key = (event.source, event.error_id)
        previous = self._seen.get(key)
        if previous is None or _RANK[previous] < _RANK[event.severity]:
            self._seen[key] = event.severity
            self._counts[event.severity] += 1
            self._latest = event
        self._seen.move_to_end(key)
        if len(self._seen) > self._history_limit:
            self._seen.popitem(last=False)
        if event.source in _OUTPUTS and event.severity is not Severity.WARNING:
            self._failed_outputs.add(event.source)
        if decision.stop_session and self._stop_cause is None:
            self._stop_cause = event
