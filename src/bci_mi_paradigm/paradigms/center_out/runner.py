"""Session runner: window lifetime, block flow and the render loop.

This module orchestrates; it does not know how to draw a frame
(:mod:`.renderer`), read a device (:class:`~bci_mi_paradigm.velocity_inputs.router.InputReader`),
write data (:mod:`.reporting`) or decide when a trial ends (:mod:`.session`).
"""

from __future__ import annotations

import platform
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psychopy
from loguru import logger
from psychopy import core, event

from ...core.i18n import Strings
from ...core.monitor import NullMonitor, SessionMonitor
from ...presentation.themes import get_theme
from ...presentation.window import PreparedPresentation, create_window, window_state
from ...recording.recorder import startup_stage
from ...velocity_inputs.base import VelocitySourceLost
from ...velocity_inputs.router import InputReader
from .config import CenterOutConfig
from .geometry import Field
from .i18n import STRINGS as CENTER_OUT_STRINGS
from .paradigm import PARADIGM, center_out_field
from .renderer import Renderer
from .reporting import Reporter
from .scoring import SessionStats, merge_stats
from .session import FrameOutcome, Phase, SessionEngine, Target, TrialResult
from .stimuli import Stimuli

if TYPE_CHECKING:
    from ...recording.lsl_cursor import LslCursorPublisher

UI_SCALE_RANGE = (0.65, 2.2)
REFERENCE_SIZE = (1280, 800)
AUTO_EXIT_DELAY_S = 2.5
CENTERING_TIMEOUT_S = 10.0


@dataclass(frozen=True, slots=True)
class CursorGoal:
    """What the demo autopilot should steer towards."""

    centre_px: tuple[float, float]
    required_button: int = 1


class CenterOutApp:
    """Owns the window, stimuli, input devices and the block/trial flow."""

    PUBLISH_INTERVAL = 1 / 30  # live-monitor updates sent at most 30 Hz

    def __init__(
        self,
        config: CenterOutConfig,
        recorder: Any | None = None,
        monitor: SessionMonitor | None = None,
        *,
        presentation: PreparedPresentation[Field] | None = None,
        cursor_stream: LslCursorPublisher | None = None,
    ) -> None:
        self.cfg = config
        self.rec = recorder
        self.cursor_stream = cursor_stream
        self.monitor = monitor or NullMonitor()
        self.strings = Strings(config.language, CENTER_OUT_STRINGS)
        self.theme = get_theme(config.theme)

        self._owns_window = presentation is None
        if presentation is None:
            with startup_stage(recorder, "window"):
                self.win = create_window(config)
                try:
                    width, height = (int(v) for v in self.win.size)
                    self.field = center_out_field(config, width, height)
                    if recorder is not None:
                        recorder.window_opened(**window_state(self.win, config))
                except BaseException:
                    self.win.close()
                    raise
        else:
            self.win = presentation.window
            self.field = presentation.geometry
        width, height = self.field.window_w, self.field.window_h
        self.ui = max(
            UI_SCALE_RANGE[0],
            min(
                UI_SCALE_RANGE[1],
                min(width / REFERENCE_SIZE[0], height / REFERENCE_SIZE[1]),
            ),
        )
        self.stimuli = Stimuli(
            self.win,
            self.field,
            self.ui,
            config.font or self.theme.font,
            self.strings,
            self.theme,
        )
        self.stimuli.configure_intro_texts(config)
        self.renderer = Renderer(self.win, self.field, self.stimuli, self.theme)
        try:
            with startup_stage(recorder, "input"):
                self.input = InputReader(self.win, self.field, config, clock=core.getTime)
        except BaseException:
            self._close_window()
            raise
        try:
            with startup_stage(recorder, "reward"):
                self.reporter = Reporter(
                    config,
                    self.field,
                    recorder=recorder,
                    monitor=self.monitor,
                )
        except BaseException:
            self.input.close()
            self._close_window()
            raise

        self._rng = random.Random(config.seed)
        self.block = 1
        self.engine = SessionEngine(config, self.field, self._rng)
        self._block_results: list[dict[str, Any]] = []
        self._block_stats: list[tuple[SessionStats, float]] = []
        self._block_closed = False
        self._rest_until = 0.0
        self._set_recorder_block()

        self.state = "intro"  # intro | countdown | run | rest | done
        self._last_frame = core.getTime()
        self._done_at = 0.0
        self._exit = False
        self._closed = False
        self._finalized = False
        self._summary: dict[str, Any] = {}

        self._pending_cue = False
        self._pending_armed = False
        self._fps = 0.0
        self._next_publish = 0.0
        self.countdown_start = 0.0
        self._cursor_centered = False
        self._centering_started = 0.0

        self.reporter.session_open(
            self._last_frame,
            psychopy_version=psychopy.__version__,
            python_version=platform.python_version(),
        )

    # ------------------------------------------------------------------
    # public entry points
    # ------------------------------------------------------------------
    def run(self) -> None:
        try:
            self._loop()
        except BaseException as exc:
            now = exc.when if isinstance(exc, VelocitySourceLost) else float(core.getTime())
            try:
                if isinstance(exc, VelocitySourceLost) and self.rec is not None:
                    self.rec.input_failed(
                        now, source=exc.source, reason=exc.reason, error=exc.detail
                    )
                self._finalize(now, aborted=True, publish_end=False)
            except Exception:  # noqa: BLE001  # pragma: no cover - never mask the original error
                logger.exception("could not write the abort summary")
            raise
        finally:
            self._cleanup()

    def render_preview(self, path: str | Path) -> Path:
        """Render one representative trial frame (used for docs/visual QC)."""
        now = float(core.getTime())
        self.state = "run"
        index = self.cfg.target_count // 4
        target = Target(
            index=15,
            target=self.field.target(index),
            onset=now - 1.3,
            start_px=(0.0, 0.0),
            armed=now - 1.2,
        )
        self.engine.target = target
        self.engine.phase = Phase.RUNNING
        centre = target.target.centre_px
        self.input.cursor_px = (centre[0] * 0.55, centre[1] * 0.55)
        self.renderer.draw_run(now, self.engine, self.input.cursor_px)
        self.win.flip()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.win.getMovieFrame()
        self.win.saveMovieFrames(str(path))
        return path

    def close(self) -> None:
        self._cleanup()

    @property
    def summary(self) -> dict[str, Any]:
        return dict(self._summary)

    # ------------------------------------------------------------------
    # main loop
    # ------------------------------------------------------------------
    def _loop(self) -> None:
        self._last_frame = core.getTime()
        while not self._exit:
            now = float(core.getTime())
            dt = min(0.1, max(0.0, now - self._last_frame))
            self._last_frame = now
            self._publish(now, dt)
            keys = event.getKeys()

            if "escape" in keys or self.monitor.stop_requested:
                self._handle_stop(now, keys)
                break

            if self.state == "intro":
                if self.input.start_requested(now, keys):
                    self._begin_countdown(now)
                else:
                    self.renderer.draw_intro()
                    self.win.flip()
                    continue

            if self.state == "countdown":
                if not self._cursor_centered:
                    self._center_step(now)
                    continue
                if now - self.countdown_start >= self.cfg.countdown_seconds:
                    self._begin_run(now)
                else:
                    xy = self.input.poll_cursor(now)
                    if self.cursor_stream:
                        self.cursor_stream.sample(now, xy)
                    remaining = self.cfg.countdown_seconds - (
                        now - self.countdown_start
                    )
                    self.renderer.draw_countdown(remaining)
                    self.win.flip()
                    continue

            if self.state == "rest":
                if now >= self._rest_until:
                    self._next_block(now)
                else:
                    xy = self.input.poll_cursor(now)
                    if self.cursor_stream:
                        self.cursor_stream.sample(now, xy)
                    self.renderer.draw_rest()
                    self.win.flip()
                    continue

            if self.state == "run":
                self._run_frame(now)
            elif self.state == "done":
                self.renderer.draw_done()
                self.win.flip()
                if self._exit_requested(now, keys):
                    self._exit = True

    def _handle_stop(self, now: float, keys: list[str]) -> None:
        if self.monitor.stop_requested:
            logger.warning("stop requested from the web panel; ending session")
        else:
            logger.warning("escape pressed during '{}'; ending session", self.state)
        if self.state in ("run", "countdown", "intro", "rest"):
            self._finalize(now, aborted=True)
        self._exit = True

    def _exit_requested(self, now: float, keys: list[str]) -> bool:
        return (
            (self.cfg.auto_exit and now - self._done_at >= AUTO_EXIT_DELAY_S)
            or "space" in keys
            or "return" in keys
            or self.input.end_screen_pressed(now)
        )

    # ------------------------------------------------------------------
    # block flow
    # ------------------------------------------------------------------
    def _begin_countdown(self, now: float) -> None:
        self.state = "countdown"
        if not self._cursor_centered:
            self._centering_started = now
            logger.info(
                "block {}/{}: waiting for the window before centring the cursor",
                self.block,
                self.cfg.blocks,
            )
            return
        self._start_countdown(now)

    def _center_step(self, now: float) -> None:
        self.renderer.draw_countdown(0.0)
        flipped = self.win.flip()
        flip_time = float(flipped) if flipped is not None else None
        if self.input.center_cursor(core.getTime()):
            self._cursor_centered = True
            self._start_countdown(flip_time)
            return
        if core.getTime() - self._centering_started > CENTERING_TIMEOUT_S:
            detail = self.input.status().get("error")
            if not detail:
                x, y = self.input.cursor_px
                detail = f"cursor at ({x:.1f}, {y:.1f})"
            raise RuntimeError(
                "could not centre the cursor before the window was ready: " + detail
            )

    def _start_countdown(self, now: float) -> None:
        self.countdown_start = now
        logger.info(
            "block {}/{}: countdown started ({} s)",
            self.block,
            self.cfg.blocks,
            self.cfg.countdown_seconds,
        )
        if self.block == 1:
            self.reporter.instructions_end(now)
        self.reporter.countdown_start(now)
        if self.cfg.countdown_seconds <= 0:
            self._begin_run(now)

    def _begin_run(self, now: float) -> None:
        self.state = "run"
        self.renderer.reset()
        self.input.reset_buttons()
        self.engine.begin(now, *self.input.cursor_px)
        self._pending_cue = True
        self._pending_armed = False
        self._block_closed = False
        logger.info(
            "block {}/{} started: {} trials, {} targets, ring {:.2f}",
            self.block,
            self.cfg.blocks,
            self.cfg.trials,
            self.cfg.target_count,
            self.cfg.ring_radius,
        )
        self.reporter.run_start(now, self.block)
        self.reporter.block_start(now, self.block)

    def _close_block(self, now: float, *, aborted: bool) -> None:
        if self._block_closed or self.engine.session_start is None:
            return
        self._block_closed = True
        if aborted:
            self.engine.abort(now)
        result = self.engine.summary(now)
        result["block"] = self.block
        self._block_results.append(result)
        self._block_stats.append((self.engine.stats, result["duration_s"]))
        self.monitor.set_blocks(self._block_results)
        logger.info(
            "block {}/{} {}: attempts={} hits={} misclicks={} mean_rt={}",
            self.block,
            self.cfg.blocks,
            "aborted" if aborted else "finished",
            result["attempts"],
            result["hits"],
            result["misclicks"],
            result["mean_rt_s"],
        )
        self.reporter.block_end(now, self.block, result, aborted=aborted)

    def _end_block(self, now: float) -> None:
        self._close_block(now, aborted=False)
        if self.block >= self.cfg.blocks:
            self._finalize(now, aborted=False)
            return
        self.state = "rest"
        self._rest_until = now + self.cfg.block_rest
        logger.info("rest {} s before block {}", self.cfg.block_rest, self.block + 1)
        self.reporter.rest_start(now)

    def _next_block(self, now: float) -> None:
        self.block += 1
        previous = (
            self.engine.target.target.index if self.engine.target else None
        )
        self.engine = SessionEngine(
            self.cfg, self.field, self._rng, avoid_first=previous
        )
        self.input.restart_autopilot()
        self._set_recorder_block()
        self._begin_countdown(now)

    def _set_recorder_block(self) -> None:
        if self.rec is not None:
            self.rec.block = self.block

    # ------------------------------------------------------------------
    # frames
    # ------------------------------------------------------------------
    def _run_frame(self, now: float) -> None:
        if self.engine.phase is Phase.DONE:
            self._end_block(now)
            self.win.flip()
            return

        if self._trial_boundary_reached(now):
            target = self.engine.advance(now, *self.input.cursor_px)
            if self.engine.phase is Phase.DONE:
                self._end_block(now)
                self.win.flip()
                return
            if target is not None:
                self._pending_cue = True
                self._pending_armed = False

        if self.engine.phase in (Phase.WAIT_CENTER, Phase.RUNNING, Phase.ITI):
            goal = None if self.engine.phase is Phase.ITI else self._goal()
            x, y, clicks = self.input.read(now, goal)
            outcome = self.engine.update(now, x, y, clicks)
            if self.cursor_stream:
                self.cursor_stream.frame(now, x, y, outcome.clicks)
            self._handle_outcome(outcome)
            if self.engine.phase is Phase.DONE:
                self._end_block(now)
                self.win.flip()
                return

        self.renderer.draw_run(now, self.engine, self.input.cursor_px)
        flipped = self.win.flip()
        flip_time = float(flipped) if flipped is not None else float(core.getTime())

        if self.cursor_stream and (self._pending_cue or self._pending_armed):
            self.cursor_stream.sample(flip_time, self.input.cursor_px)
        if self._pending_cue:
            self._mark_cue(flip_time)
            self._pending_cue = False
        if self._pending_armed:
            self._mark_armed(flip_time)
            self._pending_armed = False

    def _goal(self) -> CursorGoal:
        assert self.engine.target is not None
        if self.engine.phase is Phase.WAIT_CENTER:
            return CursorGoal((0.0, 0.0))
        return CursorGoal(self.engine.target.target.centre_px)

    def _trial_boundary_reached(self, now: float) -> bool:
        engine = self.engine
        return engine.phase is Phase.ITI and now >= engine.iti_until

    def _handle_outcome(self, outcome: FrameOutcome) -> None:
        for click in outcome.discarded_clicks:
            self.reporter.discarded_click(click, target=self.engine.target)
        for click in outcome.clicks:
            misclick = self.reporter.click(click, target=self.engine.target)
            if misclick:
                self.renderer.flash_miss(click.time)
        if outcome.armed:
            self._pending_armed = True
        if outcome.trial is not None:
            next_phase = "iti"
            if self.engine.phase is Phase.DONE:
                next_phase = "done" if self.block >= self.cfg.blocks else "rest"
            self.reporter.trial(outcome.trial, block=self.block, next_phase=next_phase)
            self._maybe_recenter(outcome.trial)
            self.reporter.reward_trial(
                outcome.trial.offset, outcome.trial, block=self.block
            )
            if (
                self.cfg.iti > 0
                and self.engine.phase is Phase.ITI
                and not self.engine.block_over(outcome.trial.offset)
            ):
                self._log_iti_start(outcome.trial.offset)

    def _maybe_recenter(self, trial: "TrialResult") -> None:
        """Optionally jump the cursor back to the centre after a hit."""
        if not (self.cfg.auto_recenter and trial.correct):
            return
        if self.input.recenter():
            self.reporter.recenter(trial.offset)
        else:
            logger.warning("auto-recenter failed; cursor stays at the target")

    def _log_iti_start(self, now: float) -> None:
        logger.debug(
            "block {} ITI {} s after trial {}",
            self.block,
            self.cfg.iti,
            self.engine.stats.attempts,
        )
        self.reporter.iti_start(now, trial_index=self.engine.stats.attempts)

    def _mark_cue(self, flip_time: float) -> None:
        target = self.engine.target
        if target is None:
            return
        self.engine.retime_onset(flip_time)
        logger.debug(
            "block {} trial {} cue target={} angle={:.1f}",
            self.block,
            target.index,
            target.target.label,
            target.target.angle_deg,
        )
        self.reporter.target_cue(
            flip_time,
            block=self.block,
            target=target,
            cursor_px=self.input.cursor_px,
        )

    def _mark_armed(self, flip_time: float) -> None:
        target = self.engine.target
        if target is None:
            return
        self.engine.retime_armed(flip_time)
        logger.debug(
            "block {} trial {} armed target={}",
            self.block,
            target.index,
            target.target.label,
        )
        self.reporter.target_armed(flip_time, block=self.block, target=target)

    # ------------------------------------------------------------------
    # live monitor
    # ------------------------------------------------------------------
    def _publish(self, now: float, dt: float) -> None:
        if dt > 0:
            self._fps = 0.9 * self._fps + 0.1 / dt if self._fps else 1 / dt
        if now < self._next_publish:
            return
        self._next_publish = now + self.PUBLISH_INTERVAL
        engine = self.engine
        phase = self.state
        if phase == "run":
            if engine.phase is Phase.ITI:
                phase = "iti"
            elif engine.waiting_for_center:
                phase = "wait_center"
        target = engine.target
        target_info = None
        if target is not None and phase in ("run", "iti", "wait_center"):
            x_px, y_px = (round(value, 1) for value in target.target.centre_px)
            target_info = {
                "index": target.index,
                "target_index": target.target.index,
                "label": target.target.label,
                "angle_deg": round(target.target.angle_deg, 1),
                "x_px": x_px,
                "y_px": y_px,
                "position": (x_px, y_px),
                "active": engine.phase is Phase.RUNNING,
            }
        block_elapsed = (
            engine.elapsed(now) if engine.session_start is not None else None
        )
        flash_until = self.renderer.cursor_flash_until
        self.monitor.update(
            state={
                "cursor": tuple(round(value, 1) for value in self.input.cursor_px),
                "fps": round(self._fps, 1) if self._fps is not None else None,
                'phase': phase,
                'target': target_info,
                'dwell_progress': round(engine.dwell_progress, 3),
                'flash_until': time.time() + (flash_until - now) if flash_until > now else None,
            },
            progress={
                'block': self.block,
                'trials_done': engine.stats.attempts,
                'block_elapsed': round(block_elapsed, 2) if block_elapsed is not None else None,
            },
        )

    # ------------------------------------------------------------------
    # finalisation
    # ------------------------------------------------------------------
    def _finalize(self, now: float, aborted: bool, *, publish_end: bool = True) -> None:
        if self._finalized:
            return
        self._finalized = True
        self._close_block(now, aborted=aborted)
        summary = merge_stats(self._block_stats)
        summary.update(
            {
                "blocks_planned": self.cfg.blocks,
                "blocks_completed": sum(
                    1 for block in self._block_results if not block["aborted"]
                ),
                "trials_per_block": self.cfg.trials,
                "blocks": self._block_results,
                "paradigm": PARADIGM.name,
                "subject": self.cfg.subject,
                "session_id": self.rec.session_id if self.rec else self.cfg.session_id,
                "data_dir": str(self.rec.dir) if self.rec else "",
                "software": {
                    "python": platform.python_version(),
                    "psychopy": psychopy.__version__,
                },
            }
        )
        if aborted:
            summary["aborted"] = True
        if self.cursor_stream and publish_end:
            summary["lsl_cursor"] = self.cursor_stream.finish()
        self._summary = summary
        self._done_at = now
        self.state = "done"
        self.reporter.session_end(now, summary, aborted=aborted, publish_end=publish_end)
        logger.info(
            "session {}: blocks={}/{} attempts={} hits={} misclicks={} "
            "mean_rt={}",
            "aborted" if aborted else "finished",
            summary["blocks_completed"],
            self.cfg.blocks,
            summary["attempts"],
            summary["hits"],
            summary["misclicks"],
            summary["mean_rt_s"],
        )
        if self.rec is not None:
            logger.success("saved {}", self.rec.dir)

    def _cleanup(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.input.close()
        self.reporter.close()
        try:
            self.win.setMouseVisible(True)
        except Exception:  # noqa: BLE001 - backend dependent
            logger.debug("could not restore the operating-system cursor")
        try:
            self._close_window()
        except Exception:  # noqa: BLE001  # pragma: no cover
            logger.exception("error closing the PsychoPy window")
        if self.rec is not None:
            self.rec.close()

    def _close_window(self) -> None:
        if self._owns_window:
            self.win.close()


def run_center_out_session(
    config: CenterOutConfig,
    recorder: Any,
    monitor: SessionMonitor | None = None,
    *,
    presentation: PreparedPresentation[Field] | None = None,
    cursor_stream: LslCursorPublisher | None = None,
) -> dict[str, Any]:
    """Run one center-out session and return its summary."""
    app = CenterOutApp(
        config, recorder=recorder, monitor=monitor, presentation=presentation,
        cursor_stream=cursor_stream,
    )
    try:
        app.run()
    finally:
        app.close()
    return app.summary
