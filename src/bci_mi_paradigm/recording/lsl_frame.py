"""Publish session boundaries and one input/trial record per presentation flip."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from loguru import logger

from ..errors import ErrorSink, ReportedError
from .events import SessionBoundaries
from .lsl import LslFrameOutlet
from .lsl_cursor import LslCursorPublisher

FRAME_SCHEMA = "bcimi.frame/2"


class LslFramePublisher(LslCursorPublisher):
    kind = "frame"

    def __init__(
        self, metadata: Mapping[str, Any], clock: Callable[[], float], *,
        snapshot: Callable[[], dict[str, Any] | None], stream_name: str = "BcimiFrame",
        boundaries: SessionBoundaries | None = None,
        capacity: int = 4096, outlet_factory: Callable[..., Any] = LslFrameOutlet,
        error_sink: ErrorSink | None = None,
    ) -> None:
        self.stream_name = stream_name
        self._boundaries = boundaries or SessionBoundaries(clock)
        self._snapshot = snapshot
        self._points: list[tuple[float, float, float]] = []
        self._events: list[dict[str, Any]] = []
        self._last_timestamp = -math.inf
        self._frame_count = 0
        self._counts: dict[str, Any] = {}
        self._start_sequence: int | None = None
        self._end_sequence: int | None = None
        self._boundary_error: str | None = None
        self._final_stats: dict[str, Any] | None = None
        super().__init__(
            {**metadata, "schema": FRAME_SCHEMA, "state_rate": 0}, clock,
            capacity=capacity, outlet_factory=partial(outlet_factory, stream_name=stream_name),
            error_sink=error_sink,
        )

    @property
    def error(self) -> str | None:
        if self._final_stats is not None:
            return self._final_stats["error"]
        return super().error or self._boundary_error or self._close_error

    def session_event(self, sample: dict[str, Any]) -> None:
        """Queue a boundary without inventing a flip or an input sample."""
        try:
            self._queue_boundary(sample)
        except Exception as exc:
            self._boundary_error = f"{type(exc).__name__}: {exc}"
            if not isinstance(exc, ReportedError):
                code = "session_end_failed" if sample["final"] else "session_start_failed"
                self._report(code, exc, sample=sample)
            raise
        if sample["final"]:
            self._end_sequence = self.enqueued
            self._stop()
        else:
            self._start_sequence = self.enqueued

    def _queue_boundary(self, sample: dict[str, Any]) -> None:
        boundary = self._boundaries.event(final=sample["final"])
        when = boundary["time_s"]
        timestamp = when + self.offset_s
        if not math.isfinite(timestamp) or timestamp < self._last_timestamp:
            raise ValueError(f"Invalid {self.stream_name} session time: {when}")
        sample.pop("last_trial", None)
        # A block can end after the last flip or during an abort. Carry
        # already recorded events forward without synthesizing another frame.
        sample.update(
            schema=FRAME_SCHEMA, kind=boundary["event"], frame_count=self._frame_count,
            events=[*self._events, {**boundary, "status": sample["status"]}], cursor_samples=[],
        )
        self._enqueue((timestamp, sample))
        self._events = []
        self._last_timestamp = timestamp

    def finish_session(self) -> dict[str, Any]:
        """Wait outside the controller lock and freeze the local delivery report."""
        if self._final_stats is not None:
            return self._final_stats
        error = None
        try:
            self._close()
        except TimeoutError as exc:
            error = f"TimeoutError: {exc}"
            if self._error_sink is None:
                logger.error("{}", error)
            else:
                self._report("close_timeout", exc)
        # The worker increments sent only after push returns. A timeout can
        # leave a push in flight, or occur during linger after a successful push.
        with self._condition:
            stats = self.statistics()
            sent = stats["sent"]
            if self._end_sequence is None:
                end_status = "failed"
                error = error or "session_end was not queued"
            elif sent >= self._end_sequence:
                end_status = "sent"
            elif self._failure is not None:
                end_status = "failed"
            else:
                end_status = "unknown"
            stats.update(
                session_start_sent=self._start_sequence is not None and sent >= self._start_sequence,
                session_end_status=end_status,
                error=stats["error"] or error,
            )
        self._final_stats = stats
        return stats

    def __exit__(self, exc_type, exc, tb) -> None:
        # A settled transport error belongs to the report, not a second teardown.
        if self._final_stats is None:
            super().__exit__(exc_type, exc, tb)

    def statistics(self) -> dict[str, Any]:
        return {**super().statistics(), "frame_count": self._frame_count}

    def _submit_point(self, point: tuple[float, float, float]) -> None:
        # Retain sub-frame physical presses, even when the pointer has moved by flip time.
        self._points.append(point)

    def add_event(self, event: dict[str, Any]) -> None:
        self._events.append(event)

    def update_counts(self, metrics: dict[str, Any]) -> None:
        self._counts = dict(metrics)

    def flipped(
        self, when: float, *, block: int, phase: str, cursor: tuple[float, float],
        onset: bool, dwell_progress: float, trials_done: int,
    ) -> None:
        timestamp = when + self.offset_s
        if not math.isfinite(timestamp) or timestamp <= self._last_timestamp:
            raise ValueError(f"Invalid {self.stream_name} flip time: {when}")
        sample = self._snapshot()
        if sample is None:
            raise RuntimeError("Missing session snapshot during frame publication")
        target = sample["state"].get("target") if phase == "run" else None
        if onset and (target is None or not any(e["event"] == "trial_start" for e in self._events)):
            raise RuntimeError("Missing target or trial_start on the onset frame")
        # Panel updates are throttled. Overwrite dynamic fields with this exact flip.
        sample["state"].update(phase=phase, cursor=cursor, target=target, dwell_progress=dwell_progress)
        sample["progress"].update(block=block, trials_done=trials_done)
        sample["metrics"].update(self._counts)
        sample.pop("last_trial", None)
        sample.update(
            schema=FRAME_SCHEMA, kind="frame", frame_index=self._frame_count, flip_s=when,
            cursor_samples=self._points, events=self._events, final=False,
        )
        # Only scoring frames must reach the local outlet before reward handling.
        trial_ended = any(event["event"] == "trial_end" for event in self._events)
        self._enqueue((timestamp, sample))
        self._frame_count += 1
        self._last_timestamp = timestamp
        self._points = []
        self._events = []
        if trial_ended:
            self.flush()
