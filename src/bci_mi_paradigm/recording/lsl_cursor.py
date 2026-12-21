"""Deliver ordered cursor samples without doing LSL I/O on the render thread."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol, Self

from loguru import logger

from .lsl import LslCursorOutlet, pylsl
from .lsl_state import FINAL_LINGER_S, OPEN_TIMEOUT_S


class CursorEvent(Protocol):
    button: int | None
    time: float
    x_px: float
    y_px: float


class LslCursorPublisher:
    """One producer (the experiment) and one outlet-owning worker per run."""

    stream_name = "BcimiCursor"

    def __init__(
        self, metadata: Mapping[str, Any], clock: Callable[[], float], *,
        capacity: int = 4096, outlet_factory: Callable[..., Any] = LslCursorOutlet,
    ) -> None:
        self.source_id = f"bcimi-cursor-{metadata['session']['run_id']}"
        # Map event times, including sub-frame presses, before enqueueing. A
        # single offset preserves intervals and is also stored in the XDF.
        before = pylsl.local_clock()
        event_time = clock()
        self.offset_s = (before + pylsl.local_clock()) / 2 - event_time
        self._factory = outlet_factory
        self._metadata = metadata
        self._queue: deque[tuple[float, float, float]] = deque(maxlen=capacity)
        self._condition = threading.Condition()
        self._opened = threading.Event()
        self._drained = threading.Event()
        self._closing = False
        self._failure: Exception | None = None
        self._last: tuple[float, float, float] | None = None
        self._worker = threading.Thread(target=self._run, name="bcimi-lsl-cursor", daemon=True)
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
                raise TimeoutError("Timed out opening BcimiCursor")
            self._check()
        except BaseException:
            self._stop()
            raise
        logger.info("LSL cursor stream started (source_id {})", self.source_id)
        return self

    def _check(self) -> None:
        if self._failure is not None:
            raise RuntimeError(f"BcimiCursor failed: {self._failure}") from self._failure

    def sample(self, when: float, xy: tuple[float, float]) -> None:
        """Use PsychoPy event time. A flip or press may coincide with a frame."""
        point = (when + self.offset_s, *xy)
        if point == self._last:
            return
        if not all(map(math.isfinite, point)):
            raise ValueError("Non-finite BcimiCursor sample")
        if self._last is not None and point[0] <= self._last[0]:
            raise ValueError(f"Non-increasing BcimiCursor timestamp: {when}")
        with self._condition:
            self._check()
            if self._closing:
                raise RuntimeError("BcimiCursor is closing")
            if len(self._queue) == self._queue.maxlen:
                raise BufferError("BcimiCursor queue full: experiment cannot keep up")
            self._queue.append(point)
            self.enqueued += 1
            self._condition.notify()
        self._last = point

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
        """Flush before the final State snapshot so a send failure fails the run."""
        self._stop()
        if not self._drained.wait(2.0):
            raise TimeoutError("Timed out draining BcimiCursor")
        self._check()
        return self.statistics()

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop()
        self._worker.join(timeout=3.0)
        if self._worker.is_alive():
            if exc_type is None:
                raise TimeoutError("Timed out closing BcimiCursor")
            logger.error("Timed out closing BcimiCursor")
        if exc_type is None:
            self._check()

    def _run(self) -> None:
        outlet = None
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
                self.sent += 1
            self._drained.set()
            if self.sent and outlet.consumers():
                time.sleep(FINAL_LINGER_S)
        except Exception as exc:
            self._failure = exc
            logger.exception("BcimiCursor failed after {} samples", self.sent)
        finally:
            self.consumers = 0
            self._opened.set()
            self._drained.set()
            if outlet is not None:
                outlet.close()
