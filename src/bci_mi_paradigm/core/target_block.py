"""Shared target, cursor and interval bookkeeping for a block of trials."""

import math
from abc import ABC, abstractmethod
from enum import Enum
from typing import Generic, Protocol, TypeVar

from .timing import DwellTimer


class Phase(str, Enum):
    READY = "ready"
    WAIT_CENTER = "wait_center"  # Only tasks with a return-to-centre step use this.
    RUNNING = "running"
    ITI = "iti"
    DONE = "done"


class _BlockStats(Protocol):
    aborted: bool

    @property
    def attempts(self) -> int: ...


TargetT = TypeVar("TargetT")
StatsT = TypeVar("StatsT", bound=_BlockStats)


class TargetBlock(ABC, Generic[TargetT, StatsT]):
    """Own the trial lifecycle while each paradigm chooses and scores its targets."""

    _initial_phase = Phase.RUNNING

    def __init__(
        self,
        stats: StatsT,
        *,
        window_size: tuple[int, int],
        trials: int,
        iti: float,
        dwell_time: float,
        max_seconds: float = 0.0,
    ) -> None:
        self.stats = stats
        self.phase = Phase.READY
        self.target: TargetT | None = None
        self.session_start: float | None = None
        self.session_end: float | None = None
        self.iti_until = 0.0
        self.aborted = False
        self._trials = trials
        self._max_seconds = max_seconds
        self._iti = iti
        self._max_step = 0.5 * math.hypot(*window_size)
        self._current_px = (0.0, 0.0)
        self._path_px = 0.0
        self._dwell = DwellTimer(dwell_time)
        self._trial_misclicks = 0
        self._last_update: float | None = None
        self._active_s = 0.0

    def begin(self, now: float, x_px: float = 0.0, y_px: float = 0.0) -> TargetT:
        if self.phase is not Phase.READY:
            raise RuntimeError("session already started")
        self.session_start = now
        return self._start_target(now, (x_px, y_px))

    @abstractmethod
    def _make_target(self, now: float, start_px: tuple[float, float]) -> TargetT:
        """Draw the next target from the paradigm's bag."""

    def _start_target(self, now: float, start_px: tuple[float, float]) -> TargetT:
        target = self._make_target(now, start_px)
        self.target = target
        self._current_px = start_px
        self._path_px = 0.0
        self._dwell.reset()
        self._trial_misclicks = 0
        self._last_update = now
        self.phase = self._initial_phase
        return target

    def _track_cursor(self, now: float, x_px: float, y_px: float) -> None:
        if self._last_update is not None:
            self._active_s += max(0.0, now - self._last_update)
        position = (x_px, y_px)
        step = math.dist(position, self._current_px)
        # Ignore implausible teleports, for example after a device reset.
        if step <= self._max_step:
            self._path_px += step
        self._current_px = position
        self._last_update = now

    def block_over(self, now: float) -> bool:
        """Return whether the block has reached its trial count or time limit."""
        return self.stats.attempts >= self._trials or (
            self._max_seconds > 0
            and self.session_start is not None
            and now >= self.session_start + self._max_seconds
        )

    def _after_trial(self, offset: float, frame_time: float | None) -> None:
        # Check the block at the observation time, but keep the scored trial offset.
        if self.block_over(offset if frame_time is None else frame_time):
            self._end(offset)
        else:
            self.phase = Phase.ITI
            self.iti_until = offset + self._iti

    def advance(
        self, now: float, x_px: float | None = None, y_px: float | None = None,
    ) -> TargetT | None:
        """Wait out the interval, then start the next target if the block is active."""
        if self.phase is not Phase.ITI or now < self.iti_until:
            return None
        if self.block_over(now):
            self._end(now)
            return None
        position = self._current_px
        if x_px is not None and y_px is not None:
            position = (float(x_px), float(y_px))
        return self._start_target(now, position)

    def _end(self, now: float) -> None:
        self.phase = Phase.DONE
        self.session_end = now

    def abort(self, now: float) -> None:
        if self.phase in (Phase.WAIT_CENTER, Phase.RUNNING) and self._last_update is not None:
            self._active_s += max(0.0, now - self._last_update)
        self.aborted = True
        self.stats.aborted = True
        self._end(now)

    @property
    def dwell_progress(self) -> float:
        if self.phase is not Phase.RUNNING or self._dwell.duration <= 0:
            return 0.0
        return self._dwell.progress

    def elapsed(self, now: float) -> float:
        if self.session_start is None:
            return 0.0
        end = self.session_end if self.session_end is not None else now
        return max(0.0, end - self.session_start)
