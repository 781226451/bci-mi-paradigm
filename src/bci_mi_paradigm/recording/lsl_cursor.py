"""Deliver ordered cursor samples without doing LSL I/O on the render thread."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol, Self

from loguru import logger

from ..errors import ErrorEvent, ErrorSink, ReportedError, Severity
from .lsl import LslCursorOutlet, pylsl
from .lsl_state import FINAL_LINGER_S, OPEN_TIMEOUT_S

PUSH_TIMEOUT_S = 2.0
CLOSE_TIMEOUT_S = 3.0


class CursorEvent(Protocol):
    button: int | None
    time: float
    x_px: float
    y_px: float


class LslCursorPublisher:
    """One producer (the experiment) and one outlet-owning worker per run."""

    stream_name = "BcimiCursor"
    kind = "cursor"

    def __init__(
        self, metadata: Mapping[str, Any], clock: Callable[[], float], *,
        capacity: int = 4096, outlet_factory: Callable[..., Any] = LslCursorOutlet,
        error_sink: ErrorSink | None = None,
    ) -> None:
        self._clock = clock
        self._error_sink = error_sink
        self._failure_event: ErrorEvent | None = None
        self.source_id = f"bcimi-{self.kind}-{metadata['session']['run_id']}"
        # Map event times, including sub-frame presses, before enqueueing. A
        # single offset preserves intervals and is also stored in the XDF.
        before = pylsl.local_clock()
        event_time = clock()
        self.offset_s = (before + pylsl.local_clock()) / 2 - event_time
        self._factory = outlet_factory
        self._metadata = metadata
        self._queue: deque[tuple[Any, ...]] = deque(maxlen=capacity)
        self._condition = threading.Condition()
        self._opened = threading.Event()
        self._drained = threading.Event()
        self._closing = False
        self._failure: Exception | None = None
        self._close_error: str | None = None
        self._last: tuple[float, float, float] | None = None
        self._worker = threading.Thread(target=self._run, name=f"bcimi-lsl-{self.kind}", daemon=True)
        self.enqueued = 0
        self.sent = 0
        self.consumers = 0

    @property
    def error(self) -> str | None:
        if self._failure is None:
            return None
        return f"{type(self._failure).__name__}: {self._failure}"

    def __enter__(self) -> Self:
        self._worker.start()
        try:
            if not self._opened.wait(OPEN_TIMEOUT_S):
                raise TimeoutError(f"Timed out opening {self.stream_name}")
            self._check()
        except BaseException:
            self._stop()
            raise
        logger.info("LSL {} started (source_id {})", self.stream_name, self.source_id)
        return self

    def _check(self) -> None:
        if self._failure is not None:
            if self._failure_event is not None:
                raise ReportedError(self._failure_event) from self._failure
            raise RuntimeError(f"{self.stream_name} failed: {self._failure}") from self._failure

    def _report(
        self, code: str, exc: Exception, *, severity: Severity = Severity.ERROR,
        sample: Mapping[str, Any] | None = None,
    ) -> ErrorEvent | None:
        if self._error_sink is None:
            return None
        sample = sample or {}
        progress = sample.get("progress") or {}
        # trials_done counts *completed* trials. Use the event on a scoring
        # frame, or the currently visible target on a movement frame.
        target = (sample.get("state") or {}).get("target") or {}
        trial = next((e["trial"] for e in reversed(sample.get("events", ()))
                      if e.get("trial") is not None), target.get("index"))
        event = ErrorEvent(
            source="lsl", code=code, message=f"{self.stream_name} failed: {exc}",
            time_s=self._clock(), device_id=self.stream_name, severity=severity,
            frame_index=sample.get("frame_index"), block=progress.get("block"),
            trial=trial, stage=sample.get("kind", self.kind),
        )
        self._error_sink.report(event)
        return event

    def sample(self, when: float, xy: tuple[float, float]) -> None:
        """Use PsychoPy event time. A flip or press may coincide with a frame."""
        point = (when + self.offset_s, *xy)
        if point == self._last:
            return
        if not all(map(math.isfinite, point)):
            raise ValueError(f"Non-finite {self.stream_name} sample")
        if self._last is not None and point[0] <= self._last[0]:
            raise ValueError(f"Non-increasing {self.stream_name} timestamp: {when}")
        self._submit_point(point)
        self._last = point

    def _submit_point(self, point: tuple[float, float, float]) -> None:
        self._enqueue(point)

    def _enqueue(self, point: tuple[Any, ...]) -> None:
        with self._condition:
            self._check()
            if self._closing:
                raise RuntimeError(f"{self.stream_name} is closing")
            if len(self._queue) == self._queue.maxlen:
                raise BufferError(f"{self.stream_name} queue full: experiment cannot keep up")
            self._queue.append(point)
            self.enqueued += 1
            self._condition.notify()

    def flush(self) -> dict[str, Any]:
        """Wait for the current queue while keeping the outlet available."""
        with self._condition:
            # A dequeued sample can still be inside push_sample, so an
            # empty queue alone is insufficient.
            sequence = self.enqueued
            if not self._condition.wait_for(
                lambda: self.sent >= sequence or self._failure is not None,
                timeout=PUSH_TIMEOUT_S,
            ):
                raise TimeoutError(f"Timed out sending {self.stream_name} sample {sequence}")
            self._check()
            return self.statistics()

    def frame(self, now: float, x: float, y: float, clicks: Iterable[CursorEvent]) -> None:
        # Only physical presses have an independently sampled position. A dwell
        # threshold can fall between frames and must not fabricate a cursor sample.
        for click in clicks:
            if click.button is not None:
                self.sample(click.time, (click.x_px, click.y_px))
        self.sample(now, (x, y))

    def _stop(self) -> None:
        with self._condition:
            self._closing = True
            self._condition.notify()

    def statistics(self) -> dict[str, Any]:
        """Local counters, also available after a failed or timed out drain."""
        return {
            "source_id": self.source_id, "enqueued": self.enqueued, "sent": self.sent,
            "psychopy_to_lsl_offset_s": self.offset_s, "error": self.error,
        }

    def finish(self) -> dict[str, Any]:
        """Flush before publishing the session result so a send failure fails the run."""
        self._stop()
        if not self._drained.wait(2.0):
            raise TimeoutError(f"Timed out draining {self.stream_name}")
        self._check()
        return self.statistics()

    def _close(self) -> None:
        self._stop()
        self._worker.join(timeout=CLOSE_TIMEOUT_S)
        if self._worker.is_alive():
            raise TimeoutError(f"Timed out closing {self.stream_name}")

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self._close()
        except TimeoutError as error:
            if exc_type is None:
                raise
            logger.error("{}", error)
        if exc_type is None:
            self._check()

    def _run(self) -> None:
        outlet = None
        point = None
        try:
            outlet = self._factory(self._metadata, self.offset_s, self.source_id)
            self._opened.set()
            # LabRecorder can subscribe at the startup gate, before the first frame.
            next_poll = 0.0
            while True:
                now = time.monotonic()
                if now >= next_poll:
                    self.consumers = outlet.consumers()
                    next_poll = now + 0.25
                with self._condition:
                    if not self._condition.wait_for(
                        lambda: self._queue or self._closing, timeout=next_poll - now,
                    ):
                        continue
                    if not self._queue:
                        break
                    point = self._queue.popleft()
                outlet.push(*point)
                point = None
                with self._condition:
                    self.sent += 1
                    self._condition.notify_all()
            self._drained.set()
            if self.sent and outlet.consumers():
                time.sleep(FINAL_LINGER_S)
        except Exception as exc:
            sample = point[1] if point and self.kind == "frame" else None
            code = "open_failed" if outlet is None else "send_failed"
            if sample and sample.get("final"):
                code = "session_end_failed"
            self._failure_event = self._report(code, exc, sample=sample)
            with self._condition:
                self._failure = exc
                self._condition.notify_all()
            if self._error_sink is None:
                logger.exception("{} failed after {} samples", self.stream_name, self.sent)
        finally:
            self.consumers = 0
            self._opened.set()
            self._drained.set()
            if outlet is not None:
                try:
                    outlet.close()
                except Exception as exc:
                    self._close_error = f"{type(exc).__name__}: {exc}"
                    if self._error_sink is None:
                        logger.exception("could not close {}", self.stream_name)
                    else:
                        self._report("close_failed", exc, severity=Severity.WARNING)
