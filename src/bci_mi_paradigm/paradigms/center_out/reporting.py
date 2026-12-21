"""All center-out session output in one place: files and the live panel."""

from __future__ import annotations

from typing import Any

from loguru import logger

from ...core.monitor import NullMonitor, SessionMonitor
from ...core.clicks import DiscardedClick
from ...recording.recorder import SessionRecorder
from ...reward.sink import DeliveryReport, RewardBackend, build_reward_backend
from ...reward.system import RewardRecord, RewardState, RewardSystem
from .config import CenterOutConfig
from .geometry import Field
from .session import ClickEvent, Target, TrialResult


from .scoring import SessionStats


def result_metrics(summary: dict[str, Any]) -> dict[str, Any]:
    keys = ("attempts", "hits", "timeouts", "misclicks", "hit_rate", "mean_rt_s", "mean_path_efficiency")
    return {key: summary[key] for key in keys}


def trial_row(trial: TrialResult) -> dict[str, Any]:
    """The paradigm's ``trials.csv`` columns for one finished trial."""
    return {
        "trial_index": trial.index,
        "target_index": trial.target_index,
        "target_label": trial.target_label,
        "angle_deg": f"{trial.angle_deg:.1f}",
        "target_x_px": f"{trial.target_x_px:.1f}",
        "target_y_px": f"{trial.target_y_px:.1f}",
        "onset_s": f"{trial.onset:.6f}",
        "armed_s": f"{trial.armed:.6f}" if trial.armed is not None else "",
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


def field_payload(field_geometry: Field) -> dict[str, Any]:
    """Geometry the web panel needs to draw the center-out field."""
    field = field_geometry
    return {
        "window_w": field.window_w,
        "window_h": field.window_h,
        "ring_radius_px": field.ring_radius_px,
        "target_radius_px": field.target_radius_px,
        "start_radius_px": field.start_radius_px,
        "targets": [
            {
                "index": target.index,
                "angle_deg": target.angle_deg,
                "x_px": target.centre_px[0],
                "y_px": target.centre_px[1],
                "label": target.label,
            }
            for target in field.targets
        ],
    }


class Reporter:
    """Writes one session's events to every configured output."""

    def __init__(
        self,
        config: CenterOutConfig,
        field_geometry: Field,
        recorder: SessionRecorder | None = None,
        monitor: SessionMonitor | None = None,
        reward_backend: RewardBackend | None = None,
    ) -> None:
        self.cfg = config
        self.field = field_geometry
        self.rec = recorder
        self.monitor = monitor or NullMonitor()
        self._live_stats = SessionStats()
        self._held_trial: dict[str, Any] | None = None
        self._held_state: dict[str, Any] | None = None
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
                metrics={
                    'reward_mode': backend.device_id,
                    'reward_policy': config.reward_policy,
                    'reward_count': 0,
                    'reward_total': 0,
                    'reward_dispatched': 0,
                    'reward_simulated': 0,
                    'reward_unit': backend.capabilities.unit,
                    'reward_errors': 0,
                    'reward_dropped': 0,
                },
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
            state={
                'field': field_payload(self.field),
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
                    "target_count": self.cfg.target_count,
                    "trials_per_block": self.cfg.trials,
                    "ring_radius": self.cfg.ring_radius,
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
                "mean_rt_s": result["mean_rt_s"],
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
    def target_cue(
        self,
        now: float,
        *,
        block: int,
        target: Target,
        cursor_px: tuple[float, float],
    ) -> None:
        x_norm, y_norm = self.field.px_to_norm(*cursor_px)
        ring_target = target.target
        self._event(
            "target_onset",
            now,
            x=x_norm,
            y=y_norm,
            target_index=target.index,
            detail={
                "onset": now,
                "selection": self.cfg.selection,
                "target_index": ring_target.index,
                "target_label": ring_target.label,
                "angle_deg": round(ring_target.angle_deg, 2),
                "target_px": [round(v, 1) for v in ring_target.centre_px],
            },
        )

    def target_armed(self, now: float, *, block: int, target: Target) -> None:
        self._event(
            "target_armed",
            now,
            target_index=target.index,
            detail={
                "block": block,
                "target_index": target.target.index,
                "target_label": target.target.label,
            },
        )

    def recenter(self, now: float) -> None:
        """Record the automatic jump back to the centre after a hit."""
        self._event("recenter", now, detail={"cursor_px": [0.0, 0.0]})

    def discarded_click(self, click: DiscardedClick, *, target: Target | None) -> None:
        if self.rec is not None:
            self.rec.discarded_click(
                click, source=self.cfg.input, target_at_read=target.index if target else None
            )

    def click(self, click: ClickEvent, *, target: Target | None) -> bool:
        """Record one click; return True when it counts as a misclick."""
        x_norm, y_norm = self.field.px_to_norm(click.x_px, click.y_px)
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
            target_index=target.index if target else None,
            detail={
                "correct": click.correct,
                "selection": self.cfg.selection,
                "target_index": click.target_index,
            },
        )
        if self.cfg.selection == "dwell":
            # Clicks are QC data in dwell mode; they are not selections.
            return False
        if click.correct:
            return False
        return True

    def trial(self, trial: TrialResult, *, block: int, next_phase: str = "iti") -> None:
        self._live_stats.add_trial(hit=trial.correct, rt=trial.rt, efficiency=trial.path_efficiency)
        self._live_stats.misclicks += trial.misclicks
        row = {
            "block": block,
            "trial": trial.index,
            "cell": trial.target_label,
            "target": trial.target_label,
            "angle_deg": round(trial.angle_deg, 1),
            "outcome": trial.outcome,
            "reason": trial.reason,
            "rt": round(trial.rt, 4),
            "offset_s": trial.offset,
            "end_position": list(trial.end_px) if trial.end_px is not None else None,
            "misclicks": trial.misclicks,
            "path_efficiency": (
                round(trial.path_efficiency, 4) if trial.path_efficiency is not None else None
            ),
        }
        state: dict[str, Any] = {"phase": next_phase, "target": None, "dwell_progress": 0.0}
        if trial.end_px is not None:
            state["cursor"] = tuple(round(value, 1) for value in trial.end_px)
        if next_phase == "done":
            self._held_trial = row
            self._held_state = state
        else:
            self.monitor.add_trial(
                row,
                state=state,
                progress={"block": block, "trials_done": trial.index},
                metrics=result_metrics(self._live_stats.summary(0.0)),
            )
        logger.info(
            "block {} trial {}/{} {} target={} angle={:.0f}° rt={:.3f}s",
            block,
            trial.index,
            self.cfg.trials,
            trial.outcome,
            trial.target_label,
            trial.angle_deg,
            trial.rt,
        )
        if self.rec is not None:
            self.rec.trial(trial_row(trial))
        self._event(
            "hit" if trial.correct else "timeout",
            trial.offset,
            target_index=trial.index,
            detail={
                "rt": round(trial.rt, 4),
                "misclicks": trial.misclicks,
                "reason": trial.reason,
                "target_label": trial.target_label,
                "angle_deg": round(trial.angle_deg, 1),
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
            metrics={
                'reward_mode': self.reward_system.device_id,
                'reward_count': state.accepted,
                'reward_total': state.total,
                'reward_dispatched': state.dispatched,
                'reward_simulated': state.simulated,
                'reward_errors': state.errors,
                'reward_dropped': state.dropped,
                'reward_unit': state.unit,
            },
        )

    # ------------------------------------------------------------------
    def session_end(
        self, now: float, summary: dict[str, Any], *, aborted: bool, publish_end: bool = True,
    ) -> None:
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
                "mean_rt_s": summary["mean_rt_s"],
            },
        )
        held, self._held_trial = self._held_trial, None
        state, self._held_state = self._held_state, None
        progress = {"block": held["block"], "trials_done": held["trial"]} if held is not None else None
        metrics = {**result_metrics(summary), "duration_s": summary["duration_s"]}
        if publish_end:
            self.monitor.complete(
                held, state=state or {"phase": "done", "target": None, "dwell_progress": 0.0},
                progress=progress, metrics=metrics, status="aborted" if aborted else "finished",
            )
        elif held is not None:
            self.monitor.add_trial(held, state=state, progress=progress, metrics=metrics)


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
