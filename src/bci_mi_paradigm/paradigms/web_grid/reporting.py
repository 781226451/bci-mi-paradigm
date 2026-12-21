"""Web Grid event details, trial columns and live panel fields."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from loguru import logger

from ...core.clicks import DiscardedClick
from ...core.monitor import NullMonitor, SessionMonitor
from ...recording.coordinator import SessionCoordinator
from ...recording.recorder import SessionRecorder
from ...reward.sink import RewardBackend
from .config import WebGridConfig
from .geometry import Layout
from .session import ClickEvent, Target, TrialResult
from .settings import TRIAL_FIELDS

if TYPE_CHECKING:
    from ...recording.lsl_cursor import LslCursorPublisher


def result_metrics(summary: dict[str, Any]) -> dict[str, Any]:
    keys = ('attempts', 'hits', 'timeouts', 'misclicks', 'bps')
    return {key: summary[key] for key in keys}


def trial_row(trial: TrialResult) -> dict[str, Any]:
    """The paradigm's ``trials.csv`` columns for one finished trial."""
    return {
        "trial_index": trial.index,
        "target_cell": trial.cell.label,
        "target_row": trial.cell.row + 1,
        "target_col": trial.cell.col + 1,
        "required_button": trial.required_button,
        "onset_s": f"{trial.onset:.6f}",
        "offset_s": f"{trial.offset:.6f}",
        "rt_s": f"{trial.rt:.6f}",
        "outcome": trial.outcome,
        "reason": trial.reason,
        "correct": int(trial.correct),
        "misclicks": trial.misclicks,
        "button": trial.button if trial.button is not None else "",
        "path_px": f"{trial.path_px:.3f}",
        "straight_px": f"{trial.straight_px:.3f}",
        "path_efficiency": (
            f"{trial.path_efficiency:.6f}"
            if trial.path_efficiency is not None
            else ""
        ),
        "dwell": int(trial.dwell),
    }


class Reporter:
    """Translate engine results into local records and monitor updates."""

    def __init__(
        self,
        config: WebGridConfig,
        layout: Layout,
        recorder: SessionRecorder | None = None,
        monitor: SessionMonitor | None = None,
        reward_backend: RewardBackend | None = None,
        *, cursor_stream: LslCursorPublisher | None = None,
    ) -> None:
        self.cfg = config
        self.layout = layout
        self.rec = recorder
        if recorder is not None:
            missing = sorted(set(TRIAL_FIELDS) - set(recorder.trial_fields))
            if missing:
                raise ValueError(
                    "the session recorder was created without the web-grid trial "
                    f"columns ({', '.join(missing)}); pass "
                    "trial_fields=<paradigm>.trial_fields"
                )
        self.monitor = monitor or NullMonitor()
        self._trial_counts = {"attempts": 0, "hits": 0, "timeouts": 0, "misclicks": 0}
        self.session = SessionCoordinator(
            config, recorder, self.monitor, reward_backend=reward_backend, cursor_stream=cursor_stream,
        )

    # ------------------------------------------------------------------
    # session / block lifecycle
    # ------------------------------------------------------------------
    def session_open(
        self, now: float, *, psychopy_version: str, python_version: str
    ) -> None:
        self._event(
            "session_open",
            now,
            detail={"psychopy": psychopy_version, "python": python_version},
        )
        self.monitor.update(
            state={
                'grid': {
                    "rows": self.layout.rows,
                    "cols": self.layout.cols,
                    "left": self.layout.left,
                    "top": self.layout.top,
                    "pitch": self.layout.pitch,
                    "line": self.layout.line,
                },
            },
        )

    def instructions_end(self, now: float) -> None:
        self._event("instructions_end", now, detail={"skipped": False})

    def countdown_start(self, now: float) -> None:
        self._event("countdown_start", now)

    def run_start(self, now: float, block: int) -> None:
        if block == 1:
            self._event(
                "run_start",
                now,
                detail={
                    "rows": self.cfg.rows,
                    "cols": self.cfg.cols,
                    "blocks": self.cfg.blocks,
                    "trials_per_block": self.cfg.trials,
                    "selection": self.cfg.selection,
                },
            )

    def block_start(self, now: float, block: int) -> None:
        self._event(
            "block_start", now, detail={"block": block, "trials": self.cfg.trials}
        )

    def block_end(
        self, now: float, block: int, result: dict[str, Any], *, aborted: bool
    ) -> None:
        self._event(
            "block_end",
            now,
            detail={
                "block": block,
                "aborted": aborted,
                "attempts": result["attempts"],
                "hits": result["hits"],
                "misclicks": result["misclicks"],
                "bps": round(result["bps"], 4),
                "discarded_clicks": self.rec.discarded_click_counts(block) if self.rec else {},
            },
        )

    def rest_start(self, now: float) -> None:
        self._event("rest_start", now, detail={"seconds": self.cfg.block_rest})

    def iti_start(self, now: float, *, trial_index: int) -> None:
        self._event(
            "iti_start",
            now,
            target_index=trial_index,
            detail={"seconds": self.cfg.iti},
        )

    # ------------------------------------------------------------------
    # trials
    # ------------------------------------------------------------------
    def target_onset(
        self,
        now: float,
        *,
        block: int,
        target: Target,
        cursor_px: tuple[float, float],
    ) -> None:
        x_norm, y_norm = self.layout.px_to_norm(*cursor_px)
        self._event(
            "target_onset",
            now,
            x=x_norm,
            y=y_norm,
            cell=target.cell,
            target_index=target.index,
            detail={
                "onset": now,
                "selection": self.cfg.selection,
                "required_button": target.required_button,
            },
        )

    def discarded_click(self, click: DiscardedClick, *, target: Target | None) -> None:
        if self.rec is not None:
            self.rec.discarded_click(
                click, source=self.cfg.input, target_at_read=target.index if target else None
            )

    def click(self, click: ClickEvent, *, target: Target | None) -> bool:
        """Record one click; return True when it counts as a misclick."""
        x_norm, y_norm = self.layout.px_to_norm(click.x_px, click.y_px)
        if self.cfg.selection == "dwell" and click.correct and click.button is None:
            name = "dwell_select"
        else:
            name = "click"
        self._event(
            name,
            click.time,
            x=x_norm,
            y=y_norm,
            button=click.button,
            cell=click.cell,
            target_index=target.index if target else None,
            detail={
                "correct": click.correct,
                "selection": self.cfg.selection,
                "required_button": target.required_button if target else None,
            },
        )
        logger.debug(
            "{} button={} cell={} correct={}",
            name,
            click.button,
            click.cell.label if click.cell else None,
            click.correct,
        )
        if self.cfg.selection == "dwell":
            # Clicks are only recorded during dwell mode; they do not select.
            return False
        if click.correct:
            return False
        return True

    def trial(
        self, trial: TrialResult, *, block: int, next_phase: str, block_elapsed: float
    ) -> None:
        """Log a finished trial and publish it with the phase that follows.

        ``next_phase`` is ``iti`` (the target stays shown), ``rest`` (the block
        is over) or ``done`` (the session is over: the result is held for
        the coordinator to publish with the final sample).
        """
        self._trial_counts["attempts"] += 1
        self._trial_counts["hits"] += int(trial.outcome == "hit")
        self._trial_counts["timeouts"] += int(trial.outcome == "timeout")
        self._trial_counts["misclicks"] += trial.misclicks
        row = {
            "block": block,
            "trial": trial.index,
            "cell": trial.cell.label,
            "outcome": trial.outcome,
            "reason": trial.reason,
            "rt": round(trial.rt, 4),
            "offset_s": trial.offset,
            "end_position": list(trial.end_px) if trial.end_px is not None else None,
            "misclicks": trial.misclicks,
            "path_efficiency": (
                round(trial.path_efficiency, 4)
                if trial.path_efficiency is not None
                else None
            ),
        }
        state: dict[str, Any] = {"phase": next_phase, "dwell_progress": 0.0}
        if next_phase != "iti":
            state["target"] = None
        if trial.end_px is not None:
            state["cursor"] = tuple(round(value, 1) for value in trial.end_px)

        logger.info(
            "block {} trial {}/{} {} cell={} rt={:.3f}s misclicks={}",
            block,
            trial.index,
            self.cfg.trials,
            trial.outcome,
            trial.cell.label,
            trial.rt,
            trial.misclicks,
        )
        if self.rec is not None:
            self.rec.trial(trial_row(trial))
        self._event(
            "hit" if trial.correct else "timeout",
            trial.offset,
            cell=trial.cell,
            target_index=trial.index,
            detail={
                "rt": round(trial.rt, 4),
                "misclicks": trial.misclicks,
                "reason": trial.reason,
                "required_button": trial.required_button,
                "path_efficiency": (
                    round(trial.path_efficiency, 4)
                    if trial.path_efficiency is not None
                    else None
                ),
            },
        )

        self.session.publish_trial(
            row, state=state,
            progress={"block": block, "trials_done": trial.index, "block_elapsed": block_elapsed},
            metrics=dict(self._trial_counts),
        )

    def close(self) -> None:
        self.session.close()

    # ------------------------------------------------------------------
    def _event(
        self,
        name: str,
        now: float,
        *,
        x: float | None = None,
        y: float | None = None,
        button: int | None = None,
        cell: Any = None,
        target_index: int | None = None,
        detail: dict[str, Any] | str | None = None,
    ) -> None:
        if self.rec is None:
            return
        self.rec.event(
            name,
            now,
            x=x,
            y=y,
            button=button,
            cell=cell,
            target_index=target_index,
            detail=detail,
        )
