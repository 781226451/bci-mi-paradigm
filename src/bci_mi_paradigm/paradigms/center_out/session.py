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
from enum import Enum

from ...core.clicks import DiscardedClick, InputClick, classify_click, discard_inactive_clicks
from ...core.protocols import CursorClick
from .config import CenterOutConfig
from .geometry import Field, RingTarget, TargetBag
from .scoring import SessionStats


class Phase(str, Enum):
    READY = "ready"
    WAIT_CENTER = "wait_center"  # target shown dim: cursor must return to centre
    RUNNING = "running"  # target active: move to it and select
    ITI = "iti"  # inter-trial interval: nothing active
    DONE = "done"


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


class SessionEngine:
    """Drives one block of center-out reaches."""

    def __init__(
        self,
        config: CenterOutConfig,
        field_geometry: Field,
        rng: random.Random | None = None,
        *,
        avoid_first: int | None = None,
    ) -> None:
        self.config = config
        self.field = field_geometry
        self.stats = SessionStats()
        self.phase = Phase.READY
        self.target: Target | None = None
        self.session_start: float | None = None
        self.session_end: float | None = None
        self.iti_until = 0.0
        self.aborted = False

        self._rng = rng or random.Random()
        self._bag = TargetBag(config.target_count, self._rng)
        self._prev_px: tuple[float, float] | None = None
        self._current_px: tuple[float, float] = (0.0, 0.0)
        self._path_px = 0.0
        self._dwell_s = 0.0
        self._trial_misclicks = 0
        self._last_update: float | None = None
        self._active_s = 0.0
        # A new block must not open on the target the previous block ended on.
        self._last_target: int | None = avoid_first

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def begin(self, now: float, x_px: float = 0.0, y_px: float = 0.0) -> Target:
        if self.phase is not Phase.READY:
            raise RuntimeError("session already started")
        self.session_start = now
        self._active_s = 0.0
        self.phase = Phase.WAIT_CENTER
        return self._start_target(now, x_px, y_px)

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

    def _start_target(self, now: float, x_px: float, y_px: float) -> Target:
        index = self._bag.next(avoid=self._last_target)
        self._last_target = index
        self.target = Target(
            index=self.stats.attempts + 1,
            target=self.field.target(index),
            onset=now,
            start_px=(x_px, y_px),
        )
        self._prev_px = (x_px, y_px)
        self._current_px = (x_px, y_px)
        self._path_px = 0.0
        self._dwell_s = 0.0
        self._trial_misclicks = 0
        self._last_update = now
        self.phase = Phase.WAIT_CENTER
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
        if self.target is None or self.phase not in (Phase.WAIT_CENTER, Phase.RUNNING):
            if self.phase is Phase.ITI:
                outcome.discarded_clicks = discard_inactive_clicks(clicks, now)
            return outcome

        x_px, y_px = self.field.clamp_px(float(x_px), float(y_px))
        if self.phase is Phase.WAIT_CENTER:
            outcome.discarded_clicks = discard_inactive_clicks(clicks, now)
            self._track_cursor(now, x_px, y_px)
            if self.field.in_start(x_px, y_px):
                self.phase = Phase.RUNNING
                self.target.armed = now
                self.target.start_px = (x_px, y_px)
                self._dwell_s = 0.0
                # The reach starts here: the return-to-centre movement is not
                # part of the movement path, so efficiency measures the reach.
                self._path_px = 0.0
                self._prev_px = (x_px, y_px)
                outcome.armed = True
            elif self._session_expired(now):
                outcome.trial = self._finish(
                    now, "timeout", "session_limit", button=None, dwell=False
                )
            return outcome

        armed = self.target.armed
        start = self.target.onset if armed is None else armed
        deadline = None
        if self.config.trial_timeout > 0 and armed is not None:
            deadline = armed + self.config.trial_timeout
        if self.config.max_seconds > 0 and self.session_start is not None:
            session_deadline = self.session_start + self.config.max_seconds
            deadline = session_deadline if deadline is None else min(deadline, session_deadline)

        selecting = self.config.selection == "click"
        for click in clicks:
            event = CursorClick(now, click, x_px, y_px) if isinstance(click, int) else click
            press = classify_click(
                event,
                now,
                eligible_from=start if outcome.trial is None else None,
                eligible_until=deadline if outcome.trial is None else None,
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
        dt = self._track_cursor(now, x_px, y_px)
        if not selecting:
            hit_target = self.field.target_at(x_px, y_px)
            on_target = hit_target is not None and hit_target.index == self.target.target.index
            self._dwell_s = self._dwell_s + dt if on_target else 0.0
            if self._dwell_s >= self.config.dwell_time:
                outcome.trial = self._finish(now, "hit", "dwell", button=None, dwell=True)
                outcome.clicks.append(
                    ClickEvent(
                        now, x_px, y_px, None, True, self.target.target.index
                    )
                )
                return outcome

        if (
            self.config.trial_timeout > 0
            and self.target.armed is not None
            and now - self.target.armed >= self.config.trial_timeout
        ):
            outcome.trial = self._finish(
                now, "timeout", "trial_timeout", button=None, dwell=False
            )
            return outcome
        if self._session_expired(now):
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
            if step <= 0.5 * math.hypot(self.field.window_w, self.field.window_h):
                self._path_px += step
        self._prev_px = (x_px, y_px)
        self._current_px = (x_px, y_px)
        self._last_update = now
        return _clamp(elapsed, 0.0, 0.25)

    def _session_expired(self, now: float) -> bool:
        return (
            self.config.max_seconds > 0
            and self.session_start is not None
            and now - self.session_start >= self.config.max_seconds
        )

    def _finish(
        self, now: float, outcome: str, reason: str, *, button: int | None, dwell: bool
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
        """Wait out the ITI, then start the next trial."""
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
        """True when the block has reached its trial count or time limit."""
        if self._session_expired(now):
            return True
        return self.stats.attempts >= self.config.trials

    def _end(self, now: float) -> None:
        self.phase = Phase.DONE
        self.session_end = now

    def abort(self, now: float) -> None:
        if self.phase in (Phase.WAIT_CENTER, Phase.RUNNING) and self._last_update:
            self._active_s += max(0.0, now - self._last_update)
        self.aborted = True
        self.stats.aborted = True
        self.session_end = now
        self.phase = Phase.DONE

    # ------------------------------------------------------------------
    # read-only helpers for the renderer
    # ------------------------------------------------------------------
    @property
    def waiting_for_center(self) -> bool:
        return self.phase is Phase.WAIT_CENTER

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
        data = self.stats.summary(self._active_s)
        data["session_start"] = self.session_start
        data["session_end"] = self.session_end if self.session_end is not None else now
        data["wall_duration_s"] = self.elapsed(now)
        return data


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(value, high))
