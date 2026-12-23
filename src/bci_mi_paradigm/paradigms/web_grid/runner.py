"""Session runner: window lifetime, block flow and the render loop.

This module orchestrates; it does not know how to draw a frame
(:mod:`bci_mi_paradigm.paradigms.web_grid.renderer`), read a device
(:mod:`bci_mi_paradigm.velocity_inputs.router`), write data
(:mod:`bci_mi_paradigm.paradigms.web_grid.reporting`) or decide when a trial ends
(:mod:`bci_mi_paradigm.paradigms.web_grid.session`).
"""

from __future__ import annotations

import platform
import random
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psychopy
from loguru import logger
from psychopy import core, event

from ...core.i18n import Strings
from ...core.monitor import NullMonitor, RunStatus, SessionMonitor
from ...presentation.themes import get_theme
from ...presentation.window import PreparedPresentation, create_window, window_state
from ...recording.lsl import pylsl
from ...recording.recorder import startup_stage
from ...velocity_inputs.base import VelocitySourceLost
from ...velocity_inputs.router import InputReader
from .config import WebGridConfig
from .geometry import Cell, Layout
from .i18n import STRINGS as WEB_GRID_STRINGS
from .paradigm import PARADIGM, grid_layout
from .renderer import Renderer
from .reporting import Reporter, result_metrics
from .scoring import SessionStats, merge_stats
from .session import FrameOutcome, Phase, SessionEngine, Target, TrialResult
from .stimuli import Stimuli

if TYPE_CHECKING:
    from ...recording.lsl_cursor import LslCursorPublisher

UI_SCALE_RANGE = (0.65, 2.2)
REFERENCE_SIZE = (1280, 800)
AUTO_EXIT_DELAY_S = 2.5
CENTERING_TIMEOUT_S = 10.0


def _sample_lsl_clocks() -> dict[str, float]:
    """Bracket the experiment clock reading with readings of the LSL clock."""
    before = pylsl.local_clock()
    psychopy_s = core.getTime()
    after = pylsl.local_clock()
    return {
        "psychopy_s": psychopy_s,
        "lsl_s": (before + after) / 2,
        "uncertainty_s": (after - before) / 2,
    }


class WebGridApp:
    """Owns the window, stimuli, input devices and the block/trial flow."""

    PUBLISH_INTERVAL = 1 / 30  # live-monitor updates sent at most 30 Hz
    _publish_frames = False

    def __init__(
        self,
        config: WebGridConfig,
        recorder: Any | None = None,
        monitor: SessionMonitor | None = None,
        *,
        presentation: PreparedPresentation[Layout] | None = None,
        cursor_stream: LslCursorPublisher | None = None,
    ) -> None:
        self.cfg = config
        self._publish_frames = getattr(cursor_stream, "kind", None) == "frame"
        self.rec = recorder
        self.monitor = monitor or NullMonitor()
        self.strings = Strings(config.language, WEB_GRID_STRINGS)
        self.theme = get_theme(config.theme)

        self._owns_window = presentation is None
        if presentation is None:
            with startup_stage(recorder, "window"):
                self.win = create_window(config)
                try:
                    width, height = (int(v) for v in self.win.size)
                    self.layout = grid_layout(config, width, height)
                    if recorder is not None:
                        recorder.window_opened(**window_state(self.win, config))
                except BaseException:
                    self.win.close()
                    raise
        else:
            self.win = presentation.window
            self.layout = presentation.geometry
        width, height = self.layout.window_w, self.layout.window_h
        self.ui = max(
            UI_SCALE_RANGE[0],
            min(
                UI_SCALE_RANGE[1],
                min(width / REFERENCE_SIZE[0], height / REFERENCE_SIZE[1]),
            ),
        )

        self.stimuli = Stimuli(
            self.win,
            self.layout,
            self.ui,
            config.font or self.theme.font,
            self.strings,
            self.theme,
        )
        self.stimuli.configure_intro_texts(config)
        self.renderer = Renderer(self.win, self.layout, self.stimuli, self.theme)
        clamp_px = (
            self.layout.clamp_to_board_px if config.clamp_cursor_to_grid else None
        )
        try:
            with startup_stage(recorder, "input"):
                self.input = InputReader(
                    self.win, self.layout, config, clamp_px=clamp_px, clock=core.getTime
                )
        except BaseException:
            self._close_window()
            raise
        try:
            with startup_stage(recorder, "reward"):
                self.reporter = Reporter(
                    config,
                    self.layout,
                    recorder=recorder,
                    monitor=self.monitor,
                    cursor_stream=cursor_stream,
                )
                self.session = self.reporter.session
        except BaseException:
            self.input.close()
            self._close_window()
            raise

        # One engine per block; the shared RNG keeps blocks reproducible but
        # gives each block a different target sequence.
        self._rng = random.Random(config.seed)
        self.block = 1
        self.engine = SessionEngine(config, self.layout, self._rng)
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

        self._pending_target_onset = False
        self._fps = 0.0
        self._next_publish = 0.0
        self.countdown_start = 0.0
        self._cursor_centered = False
        self._centering_started = 0.0
        self._lsl_clock_start = (
            _sample_lsl_clocks()
            if recorder is not None and config.lsl_state and not isinstance(self.monitor, NullMonitor)
            else None
        )

        self.reporter.session_open(
            self._last_frame,
            psychopy_version=psychopy.__version__,
            python_version=platform.python_version(),
        )
        self.monitor.update(
            state={
                'phase': 'intro',
            },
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
                if isinstance(exc, VelocitySourceLost):
                    self.session.input_failed(
                        now, source=exc.source, reason=exc.reason, error=exc.detail,
                        block=self.block, trial=self.engine.target.index if self.engine.target else None,
                    )
                self._finalize(
                    now, status="stopped" if isinstance(exc, KeyboardInterrupt) else "failed", failure=exc,
                )
            except Exception:  # noqa: BLE001  # pragma: no cover - never mask the original error
                logger.exception("could not write the abort summary")
            raise
        finally:
            self._cleanup()

    def render_preview(self, path: str | Path) -> Path:
        """Render one representative trial frame (used for docs/visual QC)."""
        now = float(core.getTime())
        self.state = "run"
        cell = Cell(self.cfg.rows // 2, min(self.cfg.cols - 1, self.cfg.cols // 2 + 1))
        self.engine.target = Target(
            index=15,
            cell=cell,
            required_button=1,
            onset=now - 1.3,
            start_px=(0.0, 0.0),
            centre_px=self.layout.centre_px(cell),
        )
        self.engine.phase = Phase.RUNNING
        centre = self.layout.centre_px(cell)
        self.input.cursor_px = (
            centre[0] - self.layout.cell * 0.45,
            centre[1] - self.layout.cell * 0.1,
        )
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
        return self.session.summary

    # ------------------------------------------------------------------
    # main loop
    # ------------------------------------------------------------------
    def _loop(self) -> None:
        self._last_frame = core.getTime()
        while not self._exit:
            if self.state != "done":
                self.session.check_errors()
            now = float(core.getTime())
            dt = min(0.1, max(0.0, now - self._last_frame))
            self._last_frame = now
            self._publish_panel(now, dt)
            keys = event.getKeys()

            if "escape" in keys or self.monitor.stop_requested:
                self._handle_stop(now, keys)
                break

            if self.state == "intro":
                if self.input.start_requested(now, keys):
                    self._begin_countdown(now)
                else:
                    self.renderer.draw_intro()
                    self._flip()
                    continue

            if self.state == "countdown":
                if not self._cursor_centered:
                    self._center_step(now)
                    continue
                if now - self.countdown_start >= self.cfg.countdown_seconds:
                    self._begin_run(now)
                else:
                    # The cursor stays at the centre until the block starts.
                    xy = self.input.hold_center(now)
                    self.session.cursor(now, xy)
                    self.renderer.draw_countdown(now, xy)
                    self._flip()
                    continue

            if self.state == "rest":
                if now >= self._rest_until:
                    self._next_block(now)
                else:
                    xy = self.input.poll_cursor(now)
                    self.session.cursor(now, xy)
                    self.renderer.draw_rest()
                    self._flip()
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
            self._finalize(now, status="aborted")
        self._exit = True

    def _exit_requested(self, now: float, keys: list[str]) -> bool:
        """Leave the blank end screen after the timeout or an explicit input."""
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
        """Enter the countdown of the current block, starting from the centre.

        Every block, not only the first, begins with the cursor at the window
        centre: the countdown waits until :meth:`_center_step` has confirmed
        the centring.
        """
        self.state = "countdown"
        self._cursor_centered = False
        self._centering_started = now
        self.monitor.update(
            state={
                'phase': 'countdown',
                'target': None,
                'dwell_progress': 0.0,
            },
            progress={
                'block': self.block,
                'trials_done': 0,
                'block_elapsed': None,
            },
            metrics={
                'block_bps': None,
            },
        )
        logger.info(
            "block {}/{}: centring the cursor before the countdown",
            self.block,
            self.cfg.blocks,
        )

    def _center_step(self, now: float) -> None:
        """Show a frame, then try to centre the pointer without starting trials.

        The first window of a process may not have its final full-screen client
        geometry until at least one buffer swap.  Centring before that frame
        can place the OS pointer at the centre of a temporary window, so the
        absolute cursor starts offset.  Draw/flip first, retry, and only start
        the countdown once the source confirms the pointer is centred.  Later
        blocks take the same path, so a block never starts off-centre.
        """
        self.renderer.draw_countdown(now, (0.0, 0.0))
        flip_time = self._flip(cursor=(0.0, 0.0))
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
                "could not centre the cursor before the window was ready: "
                + detail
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
        self._pending_target_onset = True
        self.renderer.reset()
        self.input.reset_buttons()
        self.engine.begin(now, *self.input.cursor_px)
        self._block_closed = False
        logger.info(
            "block {}/{} started: {} trials on a {}x{} grid",
            self.block,
            self.cfg.blocks,
            self.cfg.trials,
            self.cfg.rows,
            self.cfg.cols,
        )
        self.reporter.block_start(now, self.block)

    def _close_block(self, now: float) -> None:
        """Record the current block's results once."""
        if self._block_closed or self.engine.session_start is None:
            return
        self._block_closed = True
        # A cursor error can arrive after the engine scored the last trial.
        aborted = self.engine.phase is not Phase.DONE
        if aborted:
            self.engine.abort(now)
        result = self.engine.summary(now)
        result["block"] = self.block
        self._block_results.append(result)
        self._block_stats.append((self.engine.stats, result["duration_s"]))
        self.monitor.set_blocks(self._block_results)
        logger.info(
            "block {}/{} {}: attempts={} hits={} misclicks={} bps={:.3f}",
            self.block,
            self.cfg.blocks,
            "aborted" if aborted else "finished",
            result["attempts"],
            result["hits"],
            result["misclicks"],
            result["bps"],
        )
        self.reporter.block_end(now, self.block, result, aborted=aborted)

    def _end_block(self, now: float) -> None:
        self._close_block(now)
        if self.block >= self.cfg.blocks:
            self._finalize(now, status="finished")
            return
        self.state = "rest"
        self._rest_until = now + self.cfg.block_rest
        self.monitor.update(
            state={
                'phase': 'rest',
                'target': None,
                'dwell_progress': 0.0,
            },
            progress={
                'block_elapsed': round(self.engine.elapsed(now), 2),
            },
        )
        logger.info("rest {} s before block {}", self.cfg.block_rest, self.block + 1)
        self.reporter.rest_start(now)

    def _next_block(self, now: float) -> None:
        self.block += 1
        previous = self.engine.target.cell if self.engine.target else None
        self.engine = SessionEngine(
            self.cfg, self.layout, self._rng, avoid_first=previous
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
        if self._trial_boundary_reached(now):
            target = self.engine.advance(now, *self.input.cursor_px)
            if target is not None:
                self._pending_target_onset = True

        trial = None
        if self.engine.phase is not Phase.DONE and not self._pending_target_onset:
            x, y, clicks = self.input.read(now, self.engine.target)
            outcome = self.engine.update(now, x, y, clicks)
            self._record_outcome(outcome)
            self.session.frame(now, x, y, outcome.clicks)
            trial = outcome.trial

        # Without a frame stream, preserve the original immediate reward timing.
        if trial is not None and not self._publish_frames:
            self._reward_trial(trial)

        block_done = self.engine.phase is Phase.DONE
        if block_done:
            # The blank transition carries the last trial_end before finalization.
            if self._publish_frames:
                self._flip(phase="done" if self.block >= self.cfg.blocks else "rest")
            else:
                self.win.flip()
        else:
            self.renderer.draw_run(now, self.engine, self.input.cursor_px)
            self._flip(onset=self._pending_target_onset)

        if trial is not None and self._publish_frames:
            self._reward_trial(trial)
        if block_done:
            self._end_block(now)

    def _flip(
        self, *, phase: str | None = None, cursor: tuple[float, float] | None = None,
        onset: bool = False,
    ) -> float:
        flipped = self.win.flip()
        flip_time = float(flipped) if flipped is not None else float(core.getTime())
        if onset:
            self._mark_target_onset(flip_time)
            self._pending_target_onset = False
        if self._publish_frames:
            if phase is None:
                phase = "iti" if self.state == "run" and self.engine.phase is Phase.ITI else self.state
            self.session.flipped(
                flip_time, block=self.block, phase=phase, onset=onset,
                cursor=self.input.cursor_px if cursor is None else cursor,
                dwell_progress=self.engine.dwell_progress if phase == "run" else 0.0,
                trials_done=self.engine.stats.attempts,
            )
        return flip_time

    def _trial_boundary_reached(self, now: float) -> bool:
        engine = self.engine
        return engine.phase is Phase.ITI and now >= engine.iti_until

    def _record_outcome(self, outcome: FrameOutcome) -> None:
        for click in outcome.discarded_clicks:
            self.reporter.discarded_click(click, target=self.engine.target)
        for click in outcome.clicks:
            misclick = self.reporter.click(click, target=self.engine.target)
            if misclick:
                self.renderer.flash_miss(click.cell, click.time)
        if outcome.trial is not None:
            # A finished trial leaves the engine in ITI or, when the block is
            # over, DONE (no ITI follows a block's last trial).  The result is
            # published with the phase that follows, never as still running.
            in_iti = self.engine.phase is Phase.ITI
            if in_iti:
                next_phase = "iti"
            elif self.block < self.cfg.blocks:
                next_phase = "rest"
            else:
                next_phase = "done"
            self.reporter.trial(
                outcome.trial,
                block=self.block,
                next_phase=next_phase,
                block_elapsed=round(self.engine.elapsed(outcome.trial.offset), 2),
            )

    def _reward_trial(self, trial: TrialResult) -> None:
        self.session.reward_trial(trial.offset, trial, block=self.block)
        if self.cfg.iti > 0 and self.engine.phase is Phase.ITI and not self.engine.block_over(trial.offset):
            self._log_iti_start(trial.offset)

    def _log_iti_start(self, now: float) -> None:
        logger.debug(
            "block {} ITI {} s after trial {}",
            self.block,
            self.cfg.iti,
            self.engine.stats.attempts,
        )
        self.reporter.iti_start(now, trial_index=self.engine.stats.attempts)

    def _mark_target_onset(self, flip_time: float) -> None:
        target = self.engine.target
        if target is None:
            return
        self.engine.retime_onset(flip_time)
        self.monitor.update(
            state={
                'phase': 'run',
                'target': {
                    'row': target.cell.row,
                    'col': target.cell.col,
                    'label': target.cell.label,
                    'button': target.required_button,
                    'index': target.index,
                    'onset_s': flip_time,
                    'position': tuple(round(value, 1) for value in target.centre_px),
                },
                'dwell_progress': 0.0,
            },
            progress={
                'block': self.block,
                'trials_done': self.engine.stats.attempts,
                'block_elapsed': round(self.engine.elapsed(flip_time), 2),
            },
        )
        logger.debug(
            "block {} target {} onset cell={} button={} t={:.4f}",
            self.block,
            target.index,
            target.cell.label,
            target.required_button,
            flip_time,
        )
        self.reporter.target_onset(
            flip_time,
            block=self.block,
            target=target,
            cursor_px=self.input.cursor_px,
        )
        self.session.cursor(flip_time, self.input.cursor_px)

    # ------------------------------------------------------------------
    # live monitor
    # ------------------------------------------------------------------
    def _publish_panel(self, now: float, dt: float) -> None:
        """Refresh continuous panel telemetry shared with the LSL snapshots."""
        if dt > 0:
            self._fps = 0.9 * self._fps + 0.1 / dt if self._fps else 1 / dt
        if now < self._next_publish:
            return
        self._next_publish = now + self.PUBLISH_INTERVAL
        engine = self.engine
        block_elapsed = (
            engine.elapsed(now) if engine.session_start is not None else None
        )
        flash_until = self.renderer.cursor_flash_until
        self.monitor.update(
            state={
                "cursor": tuple(round(value, 1) for value in self.input.cursor_px),
                "fps": round(self._fps, 1) if self._fps is not None else None,
                'dwell_progress': round(engine.dwell_progress, 3),
                'flash_until': time.time() + (flash_until - now) if flash_until > now else None,
            },
            progress={
                'block_elapsed': round(block_elapsed, 2) if block_elapsed is not None else None,
            },
            metrics={
                'block_bps': round(engine.summary(now)['bps'], 3) if engine.stats.attempts else None,
            },
        )

    # ------------------------------------------------------------------
    # finalisation
    # ------------------------------------------------------------------
    def _finalize(self, now: float, *, status: RunStatus, failure: BaseException | None = None) -> None:
        if self.session.summary:
            return
        self._close_block(now)
        summary = merge_stats(self._block_stats, self.cfg.n_cells)
        summary.pop("aborted", None)
        if self._lsl_clock_start is not None:
            try:
                summary["lsl_clock_alignment"] = {
                    "start": self._lsl_clock_start, "end": _sample_lsl_clocks(),
                }
            except Exception as exc:
                failure = failure or exc
        summary["trials_per_block"] = self.cfg.trials
        self.session.finalize(
            now, summary, status=status, failure=failure,
            paradigm=PARADIGM.name, blocks=self._block_results,
            software={"python": platform.python_version(), "psychopy": psychopy.__version__},
            progress={
                "block": self.block, "trials_done": self.engine.stats.attempts,
                "block_elapsed": round(self.engine.elapsed(now), 2) if self.engine.session_start is not None else None,
            },
            metrics=result_metrics(summary),
        )
        self._done_at = now
        self.state = "done"
        logger.info(
            "session {}: blocks={}/{} attempts={} hits={} misclicks={} bps={:.3f}",
            summary["status"],
            summary["blocks_completed"],
            self.cfg.blocks,
            summary["attempts"],
            summary["hits"],
            summary["misclicks"],
            summary["bps"],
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


def run_grid_session(
    config: WebGridConfig,
    recorder: Any,
    monitor: SessionMonitor | None = None,
    *,
    presentation: PreparedPresentation[Layout] | None = None,
    cursor_stream: LslCursorPublisher | None = None,
) -> dict[str, Any]:
    """Run one grid session and return its summary."""
    app = WebGridApp(
        config, recorder=recorder, monitor=monitor, presentation=presentation,
        cursor_stream=cursor_stream,
    )
    try:
        app.run()
    finally:
        app.close()
    return app.summary
