"""Trial state machine for the web-grid task (no PsychoPy dependency).

The runner owns rendering and input; this module owns the experimental logic:
which cell is the target, when it appeared, how long the cursor dwelt on it,
whether a click was correct, and when the session ends.  Keeping this pure
makes the paradigm easy to unit-test and to replay from recorded data.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum

from ...core.clicks import DiscardedClick, InputClick, classify_click, discard_inactive_clicks
from ...core.protocols import CursorClick
from .config import WebGridConfig
from .geometry import Cell, Layout, TargetBag
from .scoring import SessionStats

# Only the left button (1) is a selection symbol in this paradigm.
REQUIRED_BUTTON = 1


class Phase(str, Enum):
    READY = "ready"
    RUNNING = "running"
    ITI = "iti"  # inter-trial interval: no target on screen
    DONE = "done"


@dataclass(slots=True)
class Target:
    index: int  # 1-based attempt number
    cell: Cell
    required_button: int  # 1=left, 2=right, 3=middle
    onset: float
    start_px: tuple[float, float]
    centre_px: tuple[float, float]


@dataclass(slots=True)
class ClickEvent:
    time: float
    x_px: float
    y_px: float
    button: int | None
    correct: bool
    cell: Cell | None


@dataclass(slots=True)
class TrialResult:
    index: int
    cell: Cell
    required_button: int
    onset: float
    offset: float
    outcome: str  # "hit" | "timeout"
    reason: str
    correct: bool
    rt: float
    misclicks: int
    button: int | None
    path_px: float
    straight_px: float
    path_efficiency: float | None
    dwell: bool
    end_px: tuple[float, float] | None = None


@dataclass(slots=True)
class FrameOutcome:
    clicks: list[ClickEvent] = field(default_factory=list)
    trial: TrialResult | None = None
    discarded_clicks: list[DiscardedClick] = field(default_factory=list)


class SessionEngine:
    """Drives one block of target-selection trials."""

    def __init__(
        self,
        config: WebGridConfig,
        layout: Layout,
        rng: random.Random | None = None,
        *,
        avoid_first: Cell | None = None,
    ) -> None:
        self.config = config
        self.layout = layout
        self.stats = SessionStats()
        self.phase = Phase.READY
        self.target: Target | None = None
        self.session_start: float | None = None
        self.session_end: float | None = None
        self.iti_until = 0.0
        self.aborted = False

        self._rng = rng or random.Random()
        self._bag = TargetBag(config.rows, config.cols, self._rng)
        self._prev_px: tuple[float, float] | None = None
        self._current_px: tuple[float, float] = (0.0, 0.0)
        self._path_px = 0.0
        self._dwell_s = 0.0
        self._trial_misclicks = 0
        self._last_update: float | None = None
        self._active_s = 0.0
        # A new block must not open on the cell the previous block ended on.
        self._last_cell: Cell | None = avoid_first

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def begin(self, now: float, x_px: float = 0.0, y_px: float = 0.0) -> Target:
        if self.phase is not Phase.READY:
            raise RuntimeError("session already started")
        self.session_start = now
        self._active_s = 0.0
        self.phase = Phase.RUNNING
        return self._start_target(now, x_px, y_px)

    def retime_onset(self, now: float) -> None:
        """Set the target onset to the flip that actually displayed it.

        The runner starts the next trial just before drawing the frame; once
        the frame is on screen it calls this method so reaction times and the
        ``target_onset`` event refer to photon onset rather than to draw setup.
        """
        if self.target is not None and self.phase is Phase.RUNNING:
            self.target.onset = now
            self._last_update = now

    def _start_target(self, now: float, x_px: float, y_px: float) -> Target:
        cell = self._bag.next(avoid=self._last_cell)
        self._last_cell = cell
        centre = self.layout.centre_px(cell)
        self.target = Target(
            index=self.stats.attempts + 1,
            cell=cell,
            required_button=REQUIRED_BUTTON,
            onset=now,
            start_px=(x_px, y_px),
            centre_px=centre,
        )
        self._prev_px = (x_px, y_px)
        self._current_px = (x_px, y_px)
        self._path_px = 0.0
        self._dwell_s = 0.0
        self._trial_misclicks = 0
        self._last_update = now
        self.phase = Phase.RUNNING
        return self.target

    # ------------------------------------------------------------------
    # per-frame update
    # ------------------------------------------------------------------
    def update(
        self,
        now: float,
        x_px: float,
        y_px: float,
        clicks: Sequence[InputClick | int] = (),
    ) -> FrameOutcome:
        outcome = FrameOutcome()
        if self.phase is not Phase.RUNNING or self.target is None:
            if self.phase is Phase.ITI:
                outcome.discarded_clicks = discard_inactive_clicks(clicks, now)
            return outcome

        x_px = _clamp(x_px, -self.layout.window_w / 2, self.layout.window_w / 2)
        y_px = _clamp(y_px, -self.layout.window_h / 2, self.layout.window_h / 2)
        onset = self.target.onset
        deadline = None
        if self.config.trial_timeout > 0:
            deadline = onset + self.config.trial_timeout
        if self.config.max_seconds > 0 and self.session_start is not None:
            session_deadline = self.session_start + self.config.max_seconds
            deadline = session_deadline if deadline is None else min(deadline, session_deadline)

        selecting = self.config.selection == "click"
        for click in clicks:
            event = CursorClick(now, click, x_px, y_px) if isinstance(click, int) else click
            if event.button != REQUIRED_BUTTON:
                continue
            press = classify_click(
                event,
                now,
                eligible_from=onset if outcome.trial is None else None,
                eligible_until=deadline if outcome.trial is None else None,
            )
            if isinstance(press, DiscardedClick):
                outcome.discarded_clicks.append(press)
                continue
            cell = self.layout.cell_at_px(press.x_px, press.y_px)
            correct = (
                selecting and cell == self.target.cell
                and press.button == self.target.required_button
            )
            outcome.clicks.append(
                ClickEvent(press.timestamp, press.x_px, press.y_px, press.button, correct, cell)
            )
            if selecting:
                self._track_cursor(press.timestamp, press.x_px, press.y_px)
                if correct:
                    outcome.trial = self._finish(
                        press.timestamp, "hit", "click", button=press.button, dwell=False
                    )
                else:
                    self.stats.add_misclick()
                    self._trial_misclicks += 1

        if outcome.trial is not None:
            return outcome
        dt = self._track_cursor(now, x_px, y_px)
        if not selecting:
            cell = self.layout.cell_at_px(x_px, y_px)
            self._dwell_s = self._dwell_s + dt if cell == self.target.cell else 0.0
            if self._dwell_s >= self.config.dwell_time:
                trial = self._finish(now, "hit", "dwell", button=None, dwell=True)
                outcome.trial = trial
                outcome.clicks.append(ClickEvent(now, x_px, y_px, None, True, cell))
                return outcome
        if (
            self.config.trial_timeout > 0
            and now - self.target.onset >= self.config.trial_timeout
        ):
            outcome.trial = self._finish(
                now, "timeout", "trial_timeout", button=None, dwell=False
            )
            return outcome

        if (
            self.config.max_seconds > 0
            and self.session_start is not None
            and now - self.session_start >= self.config.max_seconds
        ):
            outcome.trial = self._finish(
                now, "timeout", "session_limit", button=None, dwell=False
            )
        return outcome

    def _track_cursor(self, now: float, x_px: float, y_px: float) -> float:
        elapsed = 0.0 if self._last_update is None else now - self._last_update
        self._active_s += max(0.0, elapsed)
        if self._prev_px is not None:
            step = math.dist((x_px, y_px), self._prev_px)
            # Ignore implausible teleports (for example a device reset).
            if step <= 0.5 * math.hypot(self.layout.window_w, self.layout.window_h):
                self._path_px += step
        self._prev_px = (x_px, y_px)
        self._current_px = (x_px, y_px)
        self._last_update = now
        return _clamp(elapsed, 0.0, 0.25)

    def _finish(
        self, now: float, outcome: str, reason: str, *, button: int | None, dwell: bool
    ) -> TrialResult:
        assert self.target is not None
        target = self.target
        rt = max(0.0, now - target.onset)
        straight = math.dist(target.centre_px, target.start_px)
        efficiency = None
        if straight > 1.0 and self._path_px > 1.0:
            efficiency = min(1.0, straight / self._path_px)
        trial = TrialResult(
            index=target.index,
            cell=target.cell,
            required_button=target.required_button,
            onset=target.onset,
            offset=now,
            outcome=outcome,
            reason=reason,
            correct=outcome == "hit",
            rt=rt,
            misclicks=self._trial_misclicks,
            button=button,
            path_px=self._path_px,
            straight_px=straight,
            path_efficiency=efficiency,
            dwell=dwell,
            end_px=self._current_px,
        )
        self.stats.add_trial(hit=trial.correct, rt=rt, efficiency=efficiency)
        # Finish the trial and go straight to the optional inter-trial
        # interval (zero means the next target starts on the next frame).
        # The last trial ends the block immediately, so no ITI follows it.
        if self.block_over(now):
            self._end(now)
        else:
            self.phase = Phase.ITI
            self.iti_until = now + self.config.iti
        return trial

    # ------------------------------------------------------------------
    # between trials
    # ------------------------------------------------------------------
    def advance(
        self,
        now: float,
        x_px: float | None = None,
        y_px: float | None = None,
    ) -> Target | None:
        """Move on after a trial: wait out the ITI, then start the next target.

        Sequence between two trials: trial -> ITI (``config.iti`` s, skipped
        when 0) -> next target.  No ITI follows the last trial of a block.
        Returns the new target, or ``None`` while still waiting / when done.
        """
        if self.target is None or self.phase is not Phase.ITI:
            return None
        if now < self.iti_until:
            return None
        if self.block_over(now):
            self._end(now)
            return None
        if x_px is not None and y_px is not None:
            self._current_px = (float(x_px), float(y_px))
        return self._start_target(now, *self._current_px)

    def block_over(self, now: float) -> bool:
        """True when the block has reached its target count or time limit."""
        if (
            self.config.max_seconds > 0
            and self.session_start is not None
            and now - self.session_start >= self.config.max_seconds
        ):
            return True
        return self.stats.attempts >= self.config.trials

    def _end(self, now: float) -> None:
        self.phase = Phase.DONE
        self.session_end = now

    def abort(self, now: float) -> None:
        if self.phase is Phase.RUNNING and self._last_update is not None:
            self._active_s += max(0.0, now - self._last_update)
        self.aborted = True
        self.stats.aborted = True
        self.session_end = now
        self.phase = Phase.DONE

    # ------------------------------------------------------------------
    # read-only helpers for the renderer
    # ------------------------------------------------------------------
    @property
    def dwell_progress(self) -> float:
        if (
            self.phase is not Phase.RUNNING
            or self.config.selection != "dwell"
            or self.config.dwell_time <= 0
        ):
            return 0.0
        return min(1.0, self._dwell_s / self.config.dwell_time)

    def elapsed(self, now: float) -> float:
        if self.session_start is None:
            return 0.0
        end = self.session_end if self.session_end is not None else now
        return max(0.0, end - self.session_start)

    def summary(self, now: float) -> dict:
        data = self.stats.summary(self._active_s, self.config.n_cells)
        data["session_start"] = self.session_start
        data["session_end"] = self.session_end if self.session_end is not None else now
        data["wall_duration_s"] = self.elapsed(now)
        return data


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(value, high))
