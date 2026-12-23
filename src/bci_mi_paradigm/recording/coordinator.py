"""Shared trial publication, reward journals and one-shot session finalization."""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, cast

from loguru import logger

from ..core.config import BaseConfig
from ..core.monitor import RunStatus, SessionMonitor
from ..errors import ErrorEvent, ErrorHandler, ErrorPolicy, ReportedError, Severity
from ..reward.sink import DeliveryReport, DeliveryStatus, RewardBackend, build_reward_backend
from ..reward.system import RewardRecord, RewardState, RewardSystem
from .error_dispatcher import ErrorDispatcher
from .recorder import SessionRecorder

if TYPE_CHECKING:
    from .lsl_cursor import CursorEvent, LslCursorPublisher
    from .lsl_frame import LslFramePublisher


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


class SessionCoordinator:
    """One per run. Only the experiment thread records events and settles the run."""

    def __init__(
        self, config: BaseConfig, recorder: SessionRecorder | None, monitor: SessionMonitor,
        *, cursor_stream: LslCursorPublisher | None = None, reward_backend: RewardBackend | None = None,
    ) -> None:
        self.config = config
        self.rec = recorder
        self.monitor = monitor
        # The application provides a session-wide dispatcher before opening
        # streams. Standalone runners also work without the application adapter.
        shared = getattr(monitor, "error_dispatcher", None)
        self._owns_errors = not isinstance(shared, ErrorDispatcher)
        self.errors = shared if not self._owns_errors else ErrorDispatcher(
            ErrorHandler(ErrorPolicy(stop_on_reward_error=config.stop_on_reward_error)), recorder, monitor,
        )
        self._cursor = cursor_stream
        self._frames = (
            cast("LslFramePublisher", cursor_stream) if getattr(cursor_stream, "kind", None) == "frame" else None
        )
        self._stream_key = "lsl_frame" if self._frames is not None else "lsl_cursor"
        self._cursor_error: str | None = None
        self._held_trial: dict[str, Any] | None = None
        self._final_state: dict[str, Any] = {"phase": "done", "target": None, "dwell_progress": 0.0}
        self._summary: dict[str, Any] | None = None
        self._clock = recorder.now if recorder is not None else time.monotonic
        self._reward_context: dict[int, tuple[int | None, int | None]] = {}
        self._reward_block: int | None = None
        self._aborting_rewards = False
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
                on_fault=self._reward_fault,
                validate_configured_magnitude=reward_backend is not None,
            )
            self._reward_state(self.reward_system.state())
        except BaseException:
            if reward_backend is None:
                try:
                    backend.close()
                except Exception:
                    logger.exception("could not close reward backend after reporter setup failed")
            raise

    def publish_event(self, event: dict[str, Any]) -> None:
        """Use the same timestamped event for the journal and the next LSL sample."""
        if self.rec is not None:
            self.rec.behavior_event(event)
        if self._frames is not None:
            self._frames.add_event(event)

    def publish_trial(
        self, row: dict[str, Any], *, state: dict[str, Any],
        progress: dict[str, Any], metrics: dict[str, Any],
    ) -> None:
        """The reporter has already written the trial and its event locally."""
        if self._frames is not None:
            self._frames.update_counts(metrics)
        if state["phase"] == "done":
            # Include the last trial atomically with the final snapshot, even on failure.
            self._held_trial, self._final_state = row, state
        else:
            self.errors.notify(self.errors.monitor.add_trial, row, state=state, progress=progress, metrics=metrics)

    def _stream_failure(self, exc: Exception, when: float) -> None:
        self._cursor_error = self._cursor_error or _describe(exc)
        if isinstance(exc, ReportedError):
            self.errors.handle(exc.event)
            return
        full = isinstance(exc, BufferError)
        self.errors.handle(ErrorEvent(
            source="lsl", code="queue_full" if full else (
                "flush_timeout" if isinstance(exc, TimeoutError) else "send_failed"
            ),
            message=_describe(exc), time_s=when, stage=self._stream_key,
            severity=Severity.CRITICAL if full else Severity.ERROR,
            block=self.rec.block if self.rec is not None else None,
        ))

    def cursor(self, when: float, xy: tuple[float, float]) -> None:
        if self._cursor is not None:
            try:
                self._cursor.sample(when, xy)
            except Exception as exc:
                self._stream_failure(exc, when)
                raise

    def frame(self, now: float, x: float, y: float, clicks: Iterable[CursorEvent]) -> None:
        if self._cursor is not None:
            try:
                self._cursor.frame(now, x, y, clicks)
            except Exception as exc:
                self._stream_failure(exc, now)
                raise

    def flipped(self, when: float, **fields: Any) -> None:
        if self._frames is not None:
            try:
                self._frames.flipped(when, **fields)
            except Exception as exc:
                self._stream_failure(exc, when)
                raise

    def check_errors(self) -> None:
        if self.reward_system.pending:
            self.reward_system.poll()
        self.errors.check()

    def input_failed(
        self, now: float, *, source: str, reason: str, error: str, block: int, trial: int | None,
    ) -> None:
        code = {"stale": "sample_timeout", "read_error": "read_failed",
                "invalid_sample": "invalid_sample"}.get(reason, "source_lost")
        event = ErrorEvent(source="input", code=code, time_s=now, message=error,
                           device_id=source, block=block, trial=trial, reason=reason)
        self.errors.handle(event)
        # Keep the legacy input_failed marker for existing analysis tools.
        recorder = self.rec
        if recorder is not None:
            self.errors.record(event, lambda: recorder.input_failed(
                now, source=source, reason=reason, error=error,
            ))

    def _reward_fault(self, code: str, exc: Exception) -> None:
        self.errors.handle(ErrorEvent(
            source="reward", code=code, message=_describe(exc), time_s=self._clock(),
            device_id=self.reward_system.device_id,
        ))

    def reward_trial(
        self, now: float, trial: Any, *, block: int
    ) -> RewardRecord | None:
        """Poll pending deliveries, then ask the policy about one trial."""
        self.reward_system.poll()
        self.errors.check()
        self._reward_block = block
        try:
            record = self.reward_system.on_trial(now, trial, block=block)
        finally:
            self._reward_block = None
        self.reward_system.poll()
        self.errors.check()
        return record

    def _reward_record(
        self,
        record: RewardRecord,
        *,
        now: float,
        trial_index: int | None,
    ) -> None:
        block = self._reward_block or (self.rec.block if self.rec is not None else None)
        if record.status == DeliveryStatus.QUEUED:
            self._reward_context[record.reward_id] = (block, trial_index)
        elif record.status in (DeliveryStatus.ERROR, DeliveryStatus.DROPPED):
            self._delivery_error(record, now, block, trial_index)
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
            self.rec.event("reward", now, target_index=trial_index, detail=record.as_detail())

    def _delivery_error(
        self, result: RewardRecord | DeliveryReport, when: float,
        block: int | None, trial: int | None,
    ) -> None:
        dropped = result.status == DeliveryStatus.DROPPED
        self.errors.handle(ErrorEvent(
            source="reward", code="delivery_dropped" if dropped else "delivery_failed",
            time_s=when, block=block, trial=trial, reward_id=result.reward_id,
            device_id=result.device_id, message=result.error or (
                "reward dropped" if dropped else "reward delivery failed"
            ),
        ))

    def _reward_delivery(self, report: DeliveryReport) -> None:
        block, trial = self._reward_context.pop(report.reward_id, (None, None))
        # An intentional cancellation during operator abort is not a device fault.
        if report.status == DeliveryStatus.ERROR or (
            report.status == DeliveryStatus.DROPPED and not self._aborting_rewards
        ):
            when = self._clock()
            if report.monotonic_s is not None:
                when -= time.monotonic() - report.monotonic_s
            self._delivery_error(report, when, block, trial)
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
        self.errors.notify(
            self.errors.monitor.update,
            metrics={
                "reward_mode": self.reward_system.device_id,
                "reward_policy": self.config.reward_policy,
                "reward_count": state.accepted,
                "reward_total": state.total,
                "reward_dispatched": state.dispatched,
                "reward_simulated": state.simulated,
                "reward_errors": state.errors,
                "reward_dropped": state.dropped,
                "reward_unit": state.unit,
            },
        )

    def finalize(
        self, now: float, summary: dict[str, Any], *, status: RunStatus,
        paradigm: str, blocks: list[dict[str, Any]], software: dict[str, str],
        progress: dict[str, Any], metrics: dict[str, Any], failure: BaseException | None = None,
    ) -> dict[str, Any]:
        """Persist the local result even if draining the last cursor sample fails."""
        if self._summary is not None:
            return self._summary

        summary.update(
            blocks_planned=self.config.blocks, blocks_completed=sum(not b["aborted"] for b in blocks),
            blocks=blocks, paradigm=paradigm,
            subject=self.config.subject, session_id=self.rec.session_id if self.rec else self.config.session_id,
            data_dir=str(self.rec.dir) if self.rec else "", software=software,
        )
        already_propagating = status in ("failed", "stopped") and failure is not None
        error = failure
        self.errors.drain()
        if isinstance(failure, ReportedError):
            if self.errors.handler.stop_cause is not failure.event:
                self.errors.handle(failure.event)
        elif isinstance(failure, Exception) and self.errors.handler.stop_cause is None:
            self.errors.handle(ErrorEvent(
                source="experiment", code="run_failed", time_s=now, message=_describe(failure),
            ))
        if self._cursor is not None:
            try:
                # Earlier frame failures still affect the experiment outcome.
                # Keep the outlet open for session_end until rewards settle.
                stats = self._frames.flush() if self._frames is not None else self._cursor.finish()
            except Exception as exc:
                self._stream_failure(exc, now)
                error = error or exc
                stats = self._cursor.statistics()
            if self._frames is None:
                summary[self._stream_key] = {**stats, "error": self._cursor_error}

        # Close before taking the final metrics so pending deliveries are included.
        try:
            self.errors.drain()
            abort_rewards = (
                error is not None or status != "finished" or self.monitor.stop_requested
                or self.errors.handler.stop_cause is not None
            )
            self._aborting_rewards = abort_rewards
            self.reward_system.close(aborted=abort_rewards)
        except Exception as exc:
            logger.exception("reward shutdown failed")
            error = error or exc
        summary["reward"] = self.reward_system.state().as_dict()

        if self.rec is not None:
            written = self.rec.trials_written
            complete = written == summary["attempts"]
            summary["recording"] = {"trials_written": written, "trials_complete": complete}
            if not complete:
                message = f"recorded {written} of {summary['attempts']} trials"
                self.errors.handle(ErrorEvent(
                    source="recorder", code="missing_trial", message=message, time_s=now,
                ))
                error = error or RuntimeError(message)
            if self._cursor_error and "recorder" not in self.errors.handler.failed_outputs:
                try:
                    self.rec.event(f"{self._stream_key}_failed", now, detail={"error": self._cursor_error})
                except Exception as exc:
                    logger.exception("could not record the cursor failure")
                    error = error or exc

        stop_cause = self.errors.seal()
        if stop_cause is not None:
            error = error or ReportedError(stop_cause)
        if error is not None:
            status = "stopped" if isinstance(error, KeyboardInterrupt) else "failed"
        status = self.monitor.resolve_outcome(status)
        summary["status"] = status
        summary["error"] = _describe(error) if error else None

        def complete() -> None:
            self.monitor.complete(
                self._held_trial, state=self._final_state, progress=progress,
                metrics={**metrics, "duration_s": summary["duration_s"]}, status=status, error=summary["error"],
            )

        if self._frames is not None:
            # Complete commits the last trial and queues session_end under
            # the controller lock. Wait for the worker only after it returns.
            complete()
            stats = self._frames.finish_session()
            summary["lsl_frame"] = {**stats, "error": stats["error"] or self._cursor_error}

        self.errors.drain()
        summary["errors"] = self.errors.handler.summary()
        self._summary = summary
        if self.rec is not None:
            try:
                self.rec.publish_result(summary, now=now, metrics=metrics)
            except Exception as exc:
                self.errors.handle(ErrorEvent(
                    source="recorder", code="publication_failed", message=_describe(exc), time_s=now,
                ))
                summary["errors"] = self.errors.handler.summary()
                error = error or exc
                if self._frames is not None:
                    summary["publication_error"] = _describe(exc)
                else:
                    status = "failed"
                    summary.update(status=status, error=_describe(error))

        if self._frames is None:
            complete()
        # The runner re-raises its own error. Surface any error first seen here.
        if not already_propagating and error is not None:
            raise error
        return summary

    @property
    def summary(self) -> dict[str, Any]:
        return dict(self._summary or {})

    def close(self) -> None:
        try:
            if self._summary is None:
                self._aborting_rewards = True
                self.reward_system.close(aborted=True)
        except Exception:  # noqa: BLE001 - teardown must not fail
            logger.exception("error closing the reward system")
        finally:
            if self._owns_errors:
                self.errors.close()
