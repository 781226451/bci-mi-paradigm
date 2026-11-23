"""Session-scoped reward facade.

``RewardSystem`` composes the three reward roles so paradigms never see them
separately:

* a policy decides **whether** a finished trial earns a reward;
* a backend owns the physical unit, range, encoding and transport;
* a journal callback writes the resulting record to the session recorder.

The reward package does not import the recording or panel layers; callers pass
``journal`` and ``on_state`` callbacks.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from loguru import logger

from .policy import RewardDecision, RewardPolicy, build_reward_policy
from .sink import RewardBackend, RewardCommand

StateCallback = Callable[[int, float, int, str], None]
"""``(count, total_magnitude, errors, unit)`` after every attempt."""


@dataclass(frozen=True, slots=True)
class RewardRecord:
    """One reward attempt, successful or not."""

    magnitude: float
    unit: str
    amount: int | None
    duration_ms: int | None
    backend: str
    command: str
    reason: str
    status: str = "ok"  # ok | error
    error: str | None = None

    def as_detail(self) -> dict[str, Any]:
        """Payload used in ``events.csv`` and the live panel."""
        return {
            "magnitude": self.magnitude,
            "unit": self.unit,
            "amount": self.amount,
            "duration_ms": self.duration_ms,
            "backend": self.backend,
            "command": self.command,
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
        on_state: StateCallback | None = None,
        owns_backend: bool = True,
    ) -> None:
        self.config = config
        self.backend = backend
        self.policy = policy or build_reward_policy(config)
        self.journal = journal
        self.on_state = on_state
        self.owns_backend = bool(owns_backend)
        self.unit = backend.unit
        self.count = 0
        self.total = 0.0
        self.errors = 0
        self._closed = False
        if str(config.reward_unit) != backend.unit:
            raise ValueError(
                f"reward_unit {config.reward_unit!r} is not supported by "
                f"backend {backend.name!r} (unit {backend.unit!r})"
            )
        # Fail before the session starts if the configured default is invalid.
        backend.validate(float(config.reward_magnitude))

    # ------------------------------------------------------------------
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
        """Encode and deliver one decision; always returns the audit record."""
        if self._closed:
            raise RuntimeError("reward system is closed")
        if not self.backend.active:
            return None

        magnitude = (
            float(decision.magnitude)
            if decision.magnitude is not None
            else float(self.config.reward_magnitude)
        )
        command: RewardCommand | None = None
        status = "ok"
        error: str | None = None
        try:
            self.backend.validate(magnitude)
            command = self.backend.encode(magnitude)
            self.backend.deliver(command)
        except Exception as exc:  # noqa: BLE001 - reward failure must not end a trial
            status = "error"
            error = f"{type(exc).__name__}: {exc}"
            logger.error("reward delivery failed: {}", error)

        record = RewardRecord(
            magnitude=magnitude,
            unit=self.unit,
            amount=command.amount if command is not None else None,
            duration_ms=command.duration_ms if command is not None else None,
            backend=self.backend.name,
            command=command.text.rstrip("\n") if command is not None else "",
            reason=decision.reason,
            status=status,
            error=error,
        )
        if status == "ok":
            self.count += 1
            self.total += magnitude
        else:
            self.errors += 1

        if self.journal is not None:
            self.journal(record, now=now, trial_index=trial_index)
        if self.on_state is not None:
            self.on_state(self.count, self.total, self.errors, self.unit)
        return record

    def close(self) -> None:
        """Close the backend if this session owns it; safe to call twice."""
        if self._closed:
            return
        self._closed = True
        if self.owns_backend:
            try:
                self.backend.close()
            except Exception:  # noqa: BLE001 - teardown must not fail
                logger.exception("could not close the reward backend")
