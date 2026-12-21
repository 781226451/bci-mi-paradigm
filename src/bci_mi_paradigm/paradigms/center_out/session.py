"""Trial state machine for the center-out task (no PsychoPy dependency).

Each trial has two steps: the cursor must return to the centre start zone
(``WAIT_CENTER``) before the peripheral target becomes active; then the
participant reaches the target and selects it by dwell or click.  Keeping this
pure makes the paradigm unit-testable and replayable from recorded data.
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
from .config import CenterOutConfig
from .geometry import Field, RingTarget, TargetBag
from .scoring import SessionStats

@dataclass(slots=True)
class Target:
    index: int  # 1-based attempt number
    target: RingTarget
    onset: float  # trial start (target shown, waiting for centre)
    start_px: tuple[float, float]  # cursor where the reach started
    armed: float | None = None  # centre reached: target became active


@dataclass(slots=True)
class ClickEvent:
    time: float
    x_px: float
    y_px: float
    button: int | None
    correct: bool
    target_index: int | None


@dataclass(slots=True)
class TrialResult:
    index: int
    target_index: int
    target_label: str
    angle_deg: float
    target_x_px: float
    target_y_px: float
    onset: float
    armed: float | None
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
    armed: bool = False
    discarded_clicks: list[DiscardedClick] = field(default_factory=list)


class SessionEngine(TargetBlock[Target, SessionStats]):
    """Drives one block of center-out reaches."""

    _initial_phase = Phase.WAIT_CENTER

    def __init__(
        self,
        config: CenterOutConfig,
        field_geometry: Field,
        rng: random.Random | None = None,
        *,
        avoid_first: int | None = None,
    ) -> None:
        super().__init__(
            SessionStats(),
            window_size=(field_geometry.window_w, field_geometry.window_h),
            trials=config.trials,
            max_seconds=config.max_seconds,
            iti=config.iti,
            dwell_time=config.dwell_time,
        )
        self.config = config
        self.field = field_geometry
        self._rng = rng or random.Random()
        self._bag = TargetBag(config.target_count, self._rng)
        # A new block must not open on the target the previous block ended on.
        self._last_target: int | None = avoid_first

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def retime_onset(self, now: float) -> None:
        """Set the cue onset to the flip that actually showed the target."""
        if self.target is not None and self.phase in (
            Phase.WAIT_CENTER,
            Phase.RUNNING,
        ):
            self.target.onset = now
            self._last_update = now

    def retime_armed(self, now: float) -> None:
        """Set the activation time to the flip that actually showed the target."""
        if self.target is not None and self.phase is Phase.RUNNING:
            self.target.armed = now
            self._last_update = now

    def _make_target(self, now: float, start_px: tuple[float, float]) -> Target:
        index = self._bag.next(avoid=self._last_target)
        self._last_target = index
        return Target(
            index=self.stats.attempts + 1,
            target=self.field.target(index),
            onset=now,
            start_px=start_px,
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
        if self.target is None or self.phase not in (Phase.WAIT_CENTER, Phase.RUNNING):
            if self.phase is Phase.ITI:
                outcome.discarded_clicks = discard_inactive_clicks(clicks, now)
            return outcome

        x_px, y_px = self.field.clamp_px(float(x_px), float(y_px))
        armed = self.target.armed
        deadline = resolve_deadline(
            armed, self.config.trial_timeout, self.session_start, self.config.max_seconds,
        )
        if self.phase is Phase.WAIT_CENTER:
            outcome.discarded_clicks = discard_inactive_clicks(clicks, now)
            if deadline is not None and now >= deadline.at:
                offset = max(self.target.onset, deadline.at)
                self._track_cursor(offset, x_px, y_px)
                outcome.trial = self._finish(
                    offset, "timeout", deadline.reason, button=None, dwell=False
                )
                return outcome
            self._track_cursor(now, x_px, y_px)
            if self.field.in_start(x_px, y_px):
                self.phase = Phase.RUNNING
                self.target.armed = now
                self.target.start_px = (x_px, y_px)
                self._dwell.reset()
                # The reach starts here: the return-to-centre movement is not
                # part of the movement path, so efficiency measures the reach.
                self._path_px = 0.0
                outcome.armed = True
            return outcome

        start = self.target.onset if armed is None else armed
        selecting = self.config.selection == "click"
        eligible_until = deadline.at if deadline is not None else None
        dwell_at: float | None = None
        if not selecting:
            hit_target = self.field.target_at(x_px, y_px)
            on_target = hit_target is not None and hit_target.index == self.target.target.index
            dwell_at = self._dwell.update(now, on_target=on_target, deadline=deadline)
            if dwell_at is not None:
                eligible_until = dwell_at

        for click in clicks:
            event = CursorClick(now, click, x_px, y_px) if isinstance(click, int) else click
            press = classify_click(
                event,
                now,
                eligible_from=start if outcome.trial is None else None,
                eligible_until=eligible_until if outcome.trial is None else None,
            )
            if isinstance(press, DiscardedClick):
                outcome.discarded_clicks.append(press)
                continue
            hit_target = self.field.target_at(press.x_px, press.y_px)
            correct = (
                selecting and press.button == 1 and hit_target is not None
                and hit_target.index == self.target.target.index
            )
            outcome.clicks.append(
                ClickEvent(
                    press.timestamp, press.x_px, press.y_px, press.button,
                    correct, self.target.target.index,
                )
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
                ClickEvent(dwell_at, x_px, y_px, None, True, self.target.target.index)
            )
        elif deadline is not None and now >= deadline.at:
            offset = now if selecting else max(start, deadline.at)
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
        armed = target.armed
        rt = max(0.0, now - (armed if armed is not None else target.onset))
        centre = target.target.centre_px
        straight = math.dist(centre, target.start_px)
        efficiency = None
        if straight > 1.0 and self._path_px > 1.0:
            efficiency = min(1.0, straight / self._path_px)
        trial = TrialResult(
            index=target.index,
            target_index=target.target.index,
            target_label=target.target.label,
            angle_deg=target.target.angle_deg,
            target_x_px=centre[0],
            target_y_px=centre[1],
            onset=target.onset,
            armed=armed,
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

    @property
    def waiting_for_center(self) -> bool:
        return self.phase is Phase.WAIT_CENTER

    def summary(self, now: float) -> dict:
        data = self.stats.summary(self._active_s)
        data["session_start"] = self.session_start
        data["session_end"] = self.session_end if self.session_end is not None else now
        data["wall_duration_s"] = self.elapsed(now)
        return data
