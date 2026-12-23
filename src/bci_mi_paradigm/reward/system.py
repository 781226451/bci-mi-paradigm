"""Session-scoped reward facade.

``RewardSystem`` composes the reward roles so paradigms never see them
separately:

* a policy decides **whether** a finished trial earns a reward;
* a backend owns the physical unit, range, encoding and transport;
* a journal callback writes the attempt to the session recorder.

Delivery is asynchronous for the serial backend, so the system also polls the
backend for ``queued -> dispatched/error/dropped`` reports.  The reward package
does not import the recording or panel layers; callers pass callbacks.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from loguru import logger

from .policy import RewardDecision, RewardPolicy, build_reward_policy
from .sink import (
    DeliveryReport,
    DeliveryStatus,
    EncodedReward,
    JsonValue,
    RewardBackend,
)


@dataclass(frozen=True, slots=True)
class RewardState:
    """Live counters exposed to the panel and session summary."""

    accepted: int
    total: float
    dispatched: int
    dispatched_total: float
    errors: int
    dropped: int
    pending: int
    unit: str
    simulated: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "total": self.total,
            "dispatched": self.dispatched,
            "dispatched_total": self.dispatched_total,
            "simulated": self.simulated,
            "errors": self.errors,
            "dropped": self.dropped,
            "pending": self.pending,
            "unit": self.unit,
        }


StateCallback = Callable[[RewardState], None]
"""Called after every attempt and every asynchronous delivery report."""

DeliveryJournal = Callable[[DeliveryReport], None]
"""Called for each asynchronous backend outcome."""


def log_simulated_reward(
    *, magnitude: float, unit: str, reason: str, trial_index: int | None = None
) -> None:
    logger.info(
        "Simulated reward: trial={}, magnitude={:g} {}, reason={}",
        trial_index if trial_index is not None else "-",
        magnitude,
        unit,
        reason,
    )


@dataclass(frozen=True, slots=True)
class RewardRecord:
    """One reward attempt, successful or not."""

    reward_id: int
    device_id: str
    magnitude: float
    unit: str
    payload: dict[str, JsonValue]
    wire: str
    description: str
    payload_schema: str
    reason: str
    status: str = "queued"  # queued | dispatched | simulated | error | dropped
    error: str | None = None

    def as_detail(self) -> dict[str, Any]:
        """Payload used in ``events.csv`` and the live panel."""
        return {
            "reward_id": self.reward_id,
            "device_id": self.device_id,
            "magnitude": self.magnitude,
            "unit": self.unit,
            "payload": self.payload,
            "wire": self.wire,
            "description": self.description,
            "payload_schema": self.payload_schema,
            "reason": self.reason,
            "status": self.status,
            "error": self.error,
        }


class RewardJournal(Protocol):
    """Callable destination for reward records (implemented by the reporter)."""

    def __call__(
        self,
        record: RewardRecord,
        *,
        now: float,
        trial_index: int | None,
    ) -> None: ...


class RewardSystem:
    """One session's reward pipeline: policy -> backend -> journal."""

    def __init__(
        self,
        config: Any,
        *,
        backend: RewardBackend,
        policy: RewardPolicy | None = None,
        journal: RewardJournal | None = None,
        delivery_journal: DeliveryJournal | None = None,
        on_state: StateCallback | None = None,
        on_fault: Callable[[str, Exception], None] | None = None,
        validate_configured_magnitude: bool = True,
    ) -> None:
        self.config = config
        self.backend = backend
        self.policy = policy or build_reward_policy(config)
        self.journal = journal
        self.delivery_journal = delivery_journal
        self.on_state = on_state
        self.on_fault = on_fault
        self._poll_failed = False
        self.device_id = backend.device_id
        self.capabilities = backend.capabilities
        self.unit = backend.capabilities.unit
        self.accepted = 0
        self.total = 0.0
        self.dispatched = 0
        self.dispatched_total = 0.0
        self.simulated = 0
        self.errors = 0
        self.dropped = 0
        self._next_id = 0
        self._pending: dict[int, float] = {}
        self._closed = False
        if backend.active and validate_configured_magnitude:
            backend.validate(float(config.reward_magnitude))

    # ------------------------------------------------------------------
    def state(self) -> RewardState:
        return RewardState(
            accepted=self.accepted,
            total=self.total,
            dispatched=self.dispatched,
            dispatched_total=self.dispatched_total,
            errors=self.errors,
            dropped=self.dropped,
            pending=len(self._pending),
            unit=self.unit,
            simulated=self.simulated,
        )

    def _notify(self) -> None:
        if self.on_state is not None:
            self.on_state(self.state())

    def on_trial(
        self,
        now: float,
        trial: Any,
        *,
        block: int,
        trial_index: int | None = None,
    ) -> RewardRecord | None:
        """Ask the policy about one finished trial and deliver if due."""
        decision = self.policy.on_trial(trial, block=block, config=self.config)
        if decision is None:
            return None
        return self.deliver(
            now,
            decision,
            trial_index=trial_index if trial_index is not None else trial.index,
        )

    def deliver(
        self,
        now: float,
        decision: RewardDecision,
        *,
        trial_index: int | None = None,
    ) -> RewardRecord | None:
        """Encode and hand one decision to the backend."""
        if self._closed:
            raise RuntimeError("reward system is closed")
        if not self.backend.active:
            return None

        magnitude = (
            float(decision.magnitude)
            if decision.magnitude is not None
            else float(self.config.reward_magnitude)
        )
        self._next_id += 1
        reward_id = self._next_id
        command: EncodedReward | None = None
        error: str | None = None
        status = DeliveryStatus.ERROR
        try:
            self.backend.validate(magnitude)
            command = self.backend.encode(magnitude, reward_id=reward_id)
            status = self.backend.deliver(command.transport)
        except Exception as exc:  # noqa: BLE001 - reward failure must not end a trial
            status = DeliveryStatus.ERROR
            error = f"{type(exc).__name__}: {exc}"
            if self.on_fault is None:
                logger.error("reward delivery failed: {}", error)

        audit = command.audit if command is not None else None
        record = RewardRecord(
            reward_id=reward_id,
            device_id=self.device_id,
            magnitude=magnitude,
            unit=self.unit,
            payload=audit.payload if audit is not None else {},
            wire=audit.wire if audit is not None else "",
            description=audit.description if audit is not None else "",
            payload_schema=audit.schema if audit is not None else "",
            reason=decision.reason,
            status=status.value,
            error=error,
        )
        if status in (
            DeliveryStatus.QUEUED, DeliveryStatus.DISPATCHED, DeliveryStatus.SIMULATED
        ):
            self.accepted += 1
            self.total += magnitude
        if status == DeliveryStatus.DISPATCHED:
            self.dispatched += 1
            self.dispatched_total += magnitude
        elif status == DeliveryStatus.SIMULATED:
            self.simulated += 1
            log_simulated_reward(
                magnitude=magnitude,
                unit=self.unit,
                reason=decision.reason,
                trial_index=trial_index,
            )
        elif status == DeliveryStatus.QUEUED:
            self._pending[reward_id] = magnitude
        elif status == DeliveryStatus.DROPPED:
            self.dropped += 1
        else:
            self.errors += 1

        if self.journal is not None:
            self.journal(record, now=now, trial_index=trial_index)
        self._notify()
        return record

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def poll(self) -> list[DeliveryReport]:
        """Drain asynchronous backend results and update the counters."""
        if self._closed:
            return []
        return self._drain()

    def _drain(self) -> list[DeliveryReport]:
        try:
            reports = self.backend.poll()
        except Exception as exc:
            if self.on_fault is None:
                raise
            if not self._poll_failed:
                self.on_fault("poll_failed", exc)
                self._poll_failed = True
            return []
        self._poll_failed = False
        self._apply_reports(reports)
        return reports

    def _apply_reports(self, reports: list[DeliveryReport]) -> None:
        for report in reports:
            if report.status == DeliveryStatus.QUEUED:
                continue
            magnitude = self._pending.get(report.reward_id)
            if magnitude is None:
                logger.debug(
                    "ignoring stale reward delivery for id {}", report.reward_id
                )
                continue
            if self.delivery_journal is not None:
                self.delivery_journal(report)
            del self._pending[report.reward_id]
            if report.status == DeliveryStatus.DISPATCHED:
                self.dispatched += 1
                self.dispatched_total += magnitude
            elif report.status == DeliveryStatus.ERROR:
                self.errors += 1
                if self.on_fault is None:
                    logger.error("reward {} failed asynchronously: {}",
                                 report.reward_id, report.error or "unknown error")
            elif report.status == DeliveryStatus.DROPPED:
                self.dropped += 1
            elif report.status == DeliveryStatus.SIMULATED:
                self.simulated += 1
        if reports:
            self._notify()

    def close(self, *, aborted: bool = False) -> None:
        """Close the backend and ensure every accepted reward has a final outcome."""
        if self._closed:
            return
        self._closed = True
        try:
            abort = getattr(self.backend, "abort", None) if aborted else None
            if callable(abort):
                abort()
            else:
                self.backend.close()
        except Exception as exc:
            if self.on_fault is None:
                logger.exception("could not close the reward backend")
            else:
                self.on_fault("close_failed", exc)
        try:
            reports = self.backend.poll()
        except Exception as exc:
            if self.on_fault is None:
                logger.exception("could not read final reward reports")
            elif not self._poll_failed:
                self.on_fault("poll_failed", exc)
            reports = []
        self._apply_reports(reports)
        if self._pending:
            utc = datetime.now(UTC).isoformat(timespec="milliseconds")
            self._apply_reports(
                [
                    DeliveryReport(
                        status=DeliveryStatus.ERROR,
                        device_id=self.device_id,
                        error="backend closed without a final report; delivery unknown",
                        utc=utc,
                        reward_id=reward_id,
                    )
                    for reward_id in self._pending
                ]
            )
