"""Advance the cursor and resolve button presses on the same timeline."""

from __future__ import annotations

import math
from collections.abc import Callable
from heapq import merge

from ..core.clicks import InputClick, UnresolvedClick
from ..core.protocols import Board, CursorClick
from .base import ButtonPress, VelocityFrame, VelocitySample

ClampPx = Callable[[float, float], tuple[float, float]]


class VelocityIntegrator:
    """Normalised cursor driven by timed commands or absolute positions."""

    def __init__(
        self, layout: Board, *, max_dt: float = 0.25, clamp_px: ClampPx | None = None
    ) -> None:
        self.layout = layout
        self.max_dt = float(max_dt)
        self._clamp_px = clamp_px
        self.x = 0.0
        self.y = 0.0
        self._last_t: float | None = None
        self._vx = self._vy = 0.0
        self._pending_presses: list[ButtonPress] = []
        self._pending_samples: list[VelocitySample] = []

    # ------------------------------------------------------------------
    def set_position_norm(self, x: float, y: float) -> None:
        self.x = _clamp(float(x))
        self.y = _clamp(float(y))
        if self._clamp_px is not None:
            x_px, y_px = self.position_px
            bounded = self._clamp_px(x_px, y_px)
            if bounded != (x_px, y_px):
                x, y = self.layout.px_to_norm(*bounded)
                self.x = _clamp(x)
                self.y = _clamp(y)

    def set_position_px(self, x: float, y: float) -> None:
        nx, ny = self.layout.px_to_norm(float(x), float(y))
        self.set_position_norm(nx, ny)

    def stop(self, now: float) -> None:
        """Keep the last cursor position and invalidate all pending input."""
        self._vx = self._vy = 0.0
        self._last_t = now
        self._pending_presses.clear()
        self._pending_samples.clear()

    @property
    def position_norm(self) -> tuple[float, float]:
        return self.x, self.y

    @property
    def position_px(self) -> tuple[float, float]:
        return self.layout.norm_to_px(self.x, self.y)

    # ------------------------------------------------------------------
    def update(self, frame: VelocityFrame, now: float) -> list[InputClick]:
        """Advance motion and resolve presses with the original event times."""
        start = now if self._last_t is None else self._last_t
        clicks: list[InputClick] = []
        ready: list[ButtonPress] = []
        pending, self._pending_presses = self._pending_presses, []
        for press in (*pending, *frame.clicks):
            timestamp = press.timestamp
            read_at = now if press.read_at is None else press.read_at
            if timestamp is None or not math.isfinite(timestamp):
                clicks.append(UnresolvedClick(None, press.button, "invalid_timestamp", read_at, start))
            elif timestamp > read_at:
                clicks.append(UnresolvedClick(timestamp, press.button, "invalid_timestamp", read_at, start))
            elif timestamp > now:
                # The device was drained after the runner took the frame timestamp.
                self._pending_presses.append(press)
            elif timestamp < start or (frame.position is not None and timestamp < now):
                clicks.append(UnresolvedClick(timestamp, press.button, "late_without_position", read_at, start))
            elif timestamp > start and now - start > self.max_dt and frame.position is None:
                clicks.append(UnresolvedClick(timestamp, press.button, "integration_gap", read_at, start))
            else:
                ready.append(press)

        if frame.position is not None:
            self.set_position_norm(*frame.position)
            self._vx = self._vy = 0.0
            self._last_t = now
            self._pending_samples.clear()
            for press in ready:
                assert press.timestamp is not None
                clicks.append(CursorClick(press.timestamp, press.button, *self.position_px, press.read_at))
            return sorted(clicks, key=_click_time)

        # Motion retains its catch-up bound. Presses that cross a gap in that
        # trajectory are carried separately for classification and logging.
        self._last_t = max(start, now - self.max_dt)
        pending_samples, self._pending_samples = self._pending_samples, []
        samples = merge(pending_samples, frame.samples, key=_event_time)
        ready.sort(key=_event_time)
        events = merge(samples, ready, key=_event_time)
        for event in events:
            timestamp = _event_time(event)
            if isinstance(event, VelocitySample):
                if timestamp > now:
                    self._pending_samples.append(event)
                    continue
                self._advance(timestamp)
                self._vx, self._vy = event.vx, event.vy
            else:
                self._advance(timestamp)
                clicks.append(CursorClick(timestamp, event.button, *self.position_px, event.read_at))
        self._advance(now)
        return sorted(clicks, key=_click_time)

    def _advance(self, timestamp: float) -> None:
        assert self._last_t is not None
        dt = timestamp - self._last_t
        if dt > 0.0:
            if self._vx or self._vy:
                self.set_position_norm(self.x + self._vx * dt, self.y + self._vy * dt)
            self._last_t = timestamp


def _clamp(value: float) -> float:
    return max(-1.0, min(1.0, value))


def _event_time(event: VelocitySample | ButtonPress) -> float:
    assert event.timestamp is not None
    return event.timestamp


def _click_time(click: InputClick) -> float:
    return -math.inf if click.timestamp is None else click.timestamp
