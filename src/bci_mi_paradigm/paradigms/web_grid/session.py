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

from ...core.clicks import DiscardedClick, InputClick, classify_click, discard_inactive_clicks
from ...core.protocols import CursorClick
from ...core.target_block import Phase, TargetBlock
from ...core.timing import resolve_deadline
from .config import WebGridConfig
from .geometry import Cell, Layout, TargetBag
from .scoring import SessionStats

# Only the left button (1) is a selection symbol in this paradigm.
REQUIRED_BUTTON = 1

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


class SessionEngine(TargetBlock[Target, SessionStats]):
    """Drives one block of target-selection trials."""

    def __init__(
        self,
        config: WebGridConfig,
        layout: Layout,
        rng: random.Random | None = None,
        *,
        avoid_first: Cell | None = None,
    ) -> None:
        super().__init__(
            SessionStats(),
            window_size=(layout.window_w, layout.window_h),
            trials=config.trials,
            max_seconds=config.max_seconds,
            iti=config.iti,
            dwell_time=config.dwell_time,
        )
        self.config = config
        self.layout = layout
        self._rng = rng or random.Random()
        self._bag = TargetBag(config.rows, config.cols, self._rng)
        # A new block must not open on the cell the previous block ended on.
        self._last_cell: Cell | None = avoid_first

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def retime_onset(self, now: float) -> None:
        """Set the target onset to the flip that actually displayed it.

        The runner starts the next trial just before drawing the frame; once
        the frame is on screen it calls this method so reaction times and the
        ``target_onset`` event refer to photon onset rather than to draw setup.
        """
        if self.target is not None and self.phase is Phase.RUNNING:
            self.target.onset = now
            self._last_update = now

    def _make_target(self, now: float, start_px: tuple[float, float]) -> Target:
        cell = self._bag.next(avoid=self._last_cell)
        self._last_cell = cell
        centre = self.layout.centre_px(cell)
        return Target(
            index=self.stats.attempts + 1,
            cell=cell,
            required_button=REQUIRED_BUTTON,
            onset=now,
            start_px=start_px,
            centre_px=centre,
        )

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
        deadline = resolve_deadline(
            onset, self.config.trial_timeout, self.session_start, self.config.max_seconds,
        )
        selecting = self.config.selection == "click"
        eligible_until = deadline.at if deadline is not None else None
        dwell_at: float | None = None
        if not selecting:
            cell = self.layout.cell_at_px(x_px, y_px)
            on_target = cell == self.target.cell
            dwell_at = self._dwell.update(now, on_target=on_target, deadline=deadline)
            if dwell_at is not None:
                eligible_until = dwell_at

        for click in clicks:
            event = CursorClick(now, click, x_px, y_px) if isinstance(click, int) else click
            if event.button != REQUIRED_BUTTON:
                continue
            press = classify_click(
                event,
                now,
                eligible_from=onset if outcome.trial is None else None,
                eligible_until=eligible_until if outcome.trial is None else None,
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
        if dwell_at is not None:
            self._track_cursor(dwell_at, x_px, y_px)
            outcome.trial = self._finish(
                dwell_at, "hit", "dwell", button=None, dwell=True, frame_time=now
            )
            outcome.clicks.append(
                ClickEvent(dwell_at, x_px, y_px, None, True, self.target.cell)
            )
        elif deadline is not None and now >= deadline.at:
            offset = now if selecting else max(onset, deadline.at)
            self._track_cursor(offset, x_px, y_px)
            outcome.trial = self._finish(
                offset, "timeout", deadline.reason, button=None, dwell=False, frame_time=now
            )
        else:
            self._track_cursor(now, x_px, y_px)
        return outcome

    def _finish(
        self, now: float, outcome: str, reason: str, *, button: int | None, dwell: bool,
        frame_time: float | None = None,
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
        self._after_trial(now, frame_time)
        return trial

    def summary(self, now: float) -> dict:
        data = self.stats.summary(self._active_s, self.config.n_cells)
        data["session_start"] = self.session_start
        data["session_end"] = self.session_end if self.session_end is not None else now
        data["wall_duration_s"] = self.elapsed(now)
        return data


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(value, high))
