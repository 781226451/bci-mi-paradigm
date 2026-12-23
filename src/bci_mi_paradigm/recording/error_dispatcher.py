"""Execute error decisions on the experiment thread, including during startup."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from loguru import logger

from ..core.monitor import SessionMonitor
from ..errors import ErrorDecision, ErrorEvent, ErrorHandler, ReportedError
from .recorder import SessionRecorder


class ErrorDispatcher:
    def __init__(
        self, handler: ErrorHandler, recorder: SessionRecorder | None, monitor: SessionMonitor,
    ) -> None:
        self.handler = handler
        self.recorder = recorder
        self.monitor = monitor

    def handle(self, event: ErrorEvent) -> None:
        decision = self.handler.handle(event)
        if decision is not None:
            self._apply(event, decision)

    def drain(self, limit: int | None = None) -> None:
        while limit is None or limit > 0:
            item = self.handler.next_pending()
            if item is None:
                return
            pending, decision = item
            if decision is not None:
                self._apply(pending.event, decision)
            self.handler.acknowledge(pending)
            if limit is not None:
                limit -= 1

    def check(self) -> None:
        """Bound normal work per frame. Stop before the next device operation."""
        if self.handler.queue.pending_count:
            self.drain(limit=8)
        if self.handler.stop_cause is not None:
            raise ReportedError(self.handler.stop_cause)

    def seal(self) -> ErrorEvent | None:
        """Drain exactly up to a successful atomic outcome boundary."""
        while not self.handler.queue.try_seal():
            self.drain()
        return self.handler.stop_cause

    def close(self) -> None:
        self.handler.queue.close()
        self.drain()

    def notify(self, send: Callable[..., None], *args: Any, **kwargs: Any) -> None:
        """Isolate optional telemetry from the mandatory run-control protocol."""
        if "monitor" in self.handler.failed_outputs:
            return
        try:
            send(*args, **kwargs)
        except Exception as exc:
            self.handle(ErrorEvent(
                source="monitor", code="update_failed", message=f"{type(exc).__name__}: {exc}",
                time_s=self.recorder.now() if self.recorder else time.monotonic(),
            ))

    def _output(self, channel: str, event: ErrorEvent, write: Callable[[], Any]) -> None:
        if channel in self.handler.failed_outputs:
            return
        try:
            write()
        except Exception as exc:
            # A failed channel is removed before this new decision is applied.
            self.handle(ErrorEvent(
                source=channel, code="output_failed", message=f"{type(exc).__name__}: {exc}",
                time_s=event.time_s, block=event.block, trial=event.trial, reason=event.error_id,
            ))

    def record(self, event: ErrorEvent, write: Callable[[], Any]) -> None:
        self._output("recorder", event, write)

    def _publish_summary(self) -> None:
        summary = self.handler.summary()
        report = getattr(self.monitor, "report_errors", None)
        if callable(report):
            report(summary)
        else:
            self.monitor.update(metrics={"errors": summary})

    def _apply(self, event: ErrorEvent, decision: ErrorDecision) -> None:
        recorder = self.recorder
        if decision.record_event and recorder is not None and not recorder.finalized:
            self.record(event, lambda: recorder.record_error(event))
        if decision.notify_monitor:
            self._output("monitor", event, self._publish_summary)
        if decision.log_runtime:
            self._output("runtime_log", event, lambda: logger.log(
                event.severity.name, "{}.{} [{}] {}", event.source, event.code, event.error_id, event.message,
            ))
