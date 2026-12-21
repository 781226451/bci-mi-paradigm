"""Deadlines and continuous on-target time shared by the trial engines."""

from __future__ import annotations

import math
from typing import NamedTuple


class Deadline(NamedTuple):
    at: float
    reason: str


def resolve_deadline(
    trial_start: float | None, trial_timeout: float,
    block_start: float | None = None, max_seconds: float = 0.0,
) -> Deadline | None:
    """Use the first enabled limit. The trial wins an exact tie."""
    deadline = None
    if trial_start is not None and trial_timeout > 0:
        deadline = Deadline(trial_start + trial_timeout, "trial_timeout")
    if block_start is not None and max_seconds > 0:
        block_end = block_start + max_seconds
        if deadline is None or block_end < deadline.at:
            return Deadline(block_end, "session_limit")
    return deadline


class DwellTimer:
    """Measure dwell from the first on-target observation, resetting on departure."""

    # A stalled renderer can contribute at most this much time per frame.
    MAX_FRAME_S = 0.25

    def __init__(self, duration: float) -> None:
        self.duration = duration
        self._start = 0.0
        self._last: float | None = None

    def reset(self) -> None:
        self._last = None

    @property
    def progress(self) -> float:
        if self._last is None:
            return 0.0
        return min(1.0, (self._last - self._start) / self.duration)

    def update(self, now: float, *, on_target: bool, deadline: Deadline | None) -> float | None:
        """Return the threshold crossing time if it falls inside the active window."""
        if not on_target:
            self.reset()
            return None
        if self._last is None:
            self._start = self._last = now
            return None

        # Cap only the eligible interval. A late frame cannot take away dwell
        # already earned before the deadline.
        cutoff = min(now, deadline.at) if deadline is not None else now
        self._start += max(0.0, cutoff - self._last - self.MAX_FRAME_S)
        self._last = cutoff
        reached = self._start + self.duration
        # Adding durations to different clock origins can differ by one float step.
        if reached <= math.nextafter(cutoff, math.inf):
            return min(reached, cutoff)
        return None
