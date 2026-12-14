"""All session output in one place: data files and the live monitor.

The runner decides *what* happens; :class:`Reporter` decides what to write
where.  Keeping this at one boundary means the CSV columns and the web panel
payload can never drift apart.
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from ...core.clicks import DiscardedClick
from ...core.monitor import NullMonitor, SessionMonitor
from ...recording.recorder import SessionRecorder
from ...reward.sink import DeliveryReport, RewardBackend, build_reward_backend
from ...reward.system import RewardRecord, RewardState, RewardSystem
from .config import WebGridConfig
from .geometry import Layout
from .session import ClickEvent, Target, TrialResult
from .settings import TRIAL_FIELDS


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
    """Writes one session's events to every configured output."""

    def __init__(
        self,
        config: WebGridConfig,
        layout: Layout,
        recorder: SessionRecorder | None = None,
        monitor: SessionMonitor | None = None,
        reward_backend: RewardBackend | None = None,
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
        # The result of the session's last trial: published with phase=done
        # by session_end, so the final sample carries it.
        self._held_trial: dict[str, Any] | None = None
        backend = reward_backend or build_reward_backend(
            config, recorder.dir if recorder is not None else None
        )
        try:
            self.reward_system = RewardSystem(
                config,
                backend=backend,
                journal=self._reward_record,
                delivery_journal=self._reward_delivery,
                on_state=self._reward_state,
                validate_configured_magnitude=reward_backend is not None,
            )
            self.monitor.update(
                reward_mode=backend.device_id,
                reward_policy=config.reward_policy,
                reward_count=0,
                reward_total=0,
                reward_dispatched=0,
                reward_simulated=0,
                reward_unit=backend.capabilities.unit,
                reward_errors=0,
                reward_dropped=0,
            )
        except BaseException:
            if reward_backend is None:
                try:
                    backend.close()
                except Exception:
                    logger.exception("could not close reward backend after reporter setup failed")
            raise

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
            subject=self.cfg.subject,
            session_id=self.rec.session_id if self.rec else self.cfg.session_id,
            data_dir=str(self.rec.dir) if self.rec else "",
            config=self.cfg.to_dict(),
            grid={
                "rows": self.layout.rows,
                "cols": self.layout.cols,
                "left": self.layout.left,
                "top": self.layout.top,
                "pitch": self.layout.pitch,
                "line": self.layout.line,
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
        :meth:`session_end`, which publishes it with the final sample).
        """
        row = {
            "block": block,
            "trial": trial.index,
            "cell": trial.cell.label,
            "outcome": trial.outcome,
            "reason": trial.reason,
            "rt": round(trial.rt, 4),
            "offset_s": trial.offset,
            "misclicks": trial.misclicks,
            "path_efficiency": (
                round(trial.path_efficiency, 4)
                if trial.path_efficiency is not None
                else None
            ),
        }
        if next_phase == "done":
            self._held_trial = row
        else:
            self.monitor.add_trial(
                row,
                phase=next_phase,
                block=block,
                trials_done=trial.index,
                dwell_progress=0.0,
                block_elapsed=block_elapsed,
                **({} if next_phase == "iti" else {"target": None}),
            )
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

    # ------------------------------------------------------------------
    # reward
    # ------------------------------------------------------------------
    def reward_trial(
        self, now: float, trial: TrialResult, *, block: int
    ) -> RewardRecord | None:
        """Poll pending deliveries, then ask the policy about one trial."""
        self.reward_system.poll()
        record = self.reward_system.on_trial(now, trial, block=block)
        self.reward_system.poll()
        return record

    def _reward_record(
        self,
        record: RewardRecord,
        *,
        now: float,
        trial_index: int | None,
    ) -> None:
        if self.rec is not None:
            self.rec.reward(
                now,
                magnitude=record.magnitude,
                unit=record.unit,
                device_id=record.device_id,
                payload=record.payload,
                wire=record.wire,
                description=record.description,
                payload_schema=record.payload_schema,
                status=record.status,
                error=record.error,
                reason=record.reason,
                trial_index=trial_index,
                reward_id=record.reward_id,
            )
        self._event(
            "reward",
            now,
            target_index=trial_index,
            detail=record.as_detail(),
        )

    def _reward_delivery(self, report: DeliveryReport) -> None:
        if self.rec is not None:
            self.rec.reward_delivery(
                device_id=report.device_id,
                reward_id=report.reward_id,
                status=report.status.value,
                error=report.error,
                latency_ms=report.latency_ms,
                utc=report.utc,
            )

    def _reward_state(self, state: RewardState) -> None:
        self.monitor.update(
            reward_mode=self.reward_system.device_id,
            reward_count=state.accepted,
            reward_total=state.total,
            reward_dispatched=state.dispatched,
            reward_simulated=state.simulated,
            reward_errors=state.errors,
            reward_dropped=state.dropped,
            reward_unit=state.unit,
        )

    # ------------------------------------------------------------------
    def session_end(
        self,
        now: float,
        summary: dict[str, Any],
        *,
        aborted: bool,
        block: int,
        trials_done: int,
        block_elapsed: float | None,
    ) -> None:
        # phase=done tells the web panel that the session is over; it closes
        # the LSL state stream with a final sample in the same step.  It goes
        # first, so the last result is not held back by the reward backend
        # draining its queue or by the files written below, and it carries
        # that result: the final sample is the only one that shows it.
        state = {
            "phase": "done",
            "aborted": bool(aborted),
            "block": block,
            "trials_done": trials_done,
            "target": None,
            "dwell_progress": 0.0,
            "block_elapsed": block_elapsed,
            "session_summary": {
                key: summary[key]
                for key in ("attempts", "hits", "misclicks", "timeouts", "bps", "duration_s")
            },
        }
        held, self._held_trial = self._held_trial, None
        if held is not None:
            self.monitor.add_trial(held, **state)
        else:
            self.monitor.update(**state)
        self.reward_system.close(aborted=aborted)
        summary["reward"] = self.reward_system.state().as_dict()
        if self.rec is not None:
            self.rec.write_summary(summary)
        self._event(
            "abort" if aborted else "run_end",
            now,
            detail={
                "attempts": summary["attempts"],
                "hits": summary["hits"],
                "misclicks": summary["misclicks"],
                "bps": round(summary["bps"], 4),
            },
        )

    def close(self) -> None:
        try:
            self.reward_system.close(aborted=True)
        except Exception:  # noqa: BLE001 - teardown must not fail
            logger.exception("error closing the reward system")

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
