"""Reward scheduling — the *when* module.

A policy only decides whether a finished trial earns a reward.  It does not
know the physical magnitude, the device, the wire protocol or the recorder:
those belong to :mod:`bci_mi_paradigm.reward.sink` and
:mod:`bci_mi_paradigm.reward.system`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..core.config import BaseConfig
from ..core.protocols import TrialOutcome


@dataclass(frozen=True, slots=True)
class RewardDecision:
    """One positive scheduling decision.

    ``magnitude`` is an optional override; ``None`` means "use the session's
    configured reward magnitude".  Future adaptive policies can set it without
    touching the backend.
    """

    reason: str
    magnitude: float | None = None


class RewardPolicy(Protocol):
    """Strategy interface for *when* to reward."""

    name: str

    def reset(self) -> None: ...

    def on_trial(
        self, trial: TrialOutcome, *, block: int, config: BaseConfig
    ) -> RewardDecision | None: ...


class NoRewardPolicy:
    """Never reward (behaviour-only sessions)."""

    name = "none"

    def reset(self) -> None:
        return None

    def on_trial(
        self, trial: TrialOutcome, *, block: int, config: BaseConfig
    ) -> RewardDecision | None:
        return None


class PerHitPolicy:
    """Continuous reward: every correct trial pays out (default)."""

    name = "per_hit"

    def reset(self) -> None:
        return None

    def on_trial(
        self, trial: TrialOutcome, *, block: int, config: BaseConfig
    ) -> RewardDecision | None:
        if not trial.correct:
            return None
        return RewardDecision(reason="hit")


class RatioPolicy:
    """Fixed-ratio schedule: pay out every ``reward_ratio``-th hit (FR-n)."""

    name = "ratio"

    def __init__(self) -> None:
        self._hits = 0

    def reset(self) -> None:
        self._hits = 0

    @property
    def hits(self) -> int:
        return self._hits

    def on_trial(
        self, trial: TrialOutcome, *, block: int, config: BaseConfig
    ) -> RewardDecision | None:
        if not trial.correct:
            return None
        ratio = int(config.reward_ratio)  # validated by its declaration (1..100)
        self._hits += 1
        if self._hits % ratio:
            return None
        return RewardDecision(reason=f"hit_fr{ratio}")


POLICIES: dict[str, type[RewardPolicy]] = {
    "per_hit": PerHitPolicy,
    "ratio": RatioPolicy,
    "none": NoRewardPolicy,
}


def build_reward_policy(config: BaseConfig) -> RewardPolicy:
    """Instantiate the schedule named in the configuration."""
    try:
        factory = POLICIES[config.reward_policy]
    except KeyError as exc:
        raise ValueError(f"unknown reward policy: {config.reward_policy!r}") from exc
    return factory()
