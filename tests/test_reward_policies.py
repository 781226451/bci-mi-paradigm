"""Scheduling strategies: per_hit / ratio / none."""

from __future__ import annotations

import dataclasses

import pytest
from conftest import make_config, make_resolved

from bci_mi_paradigm.core.params import ConfigError
from bci_mi_paradigm.paradigms.web_grid.session import Cell, TrialResult
from bci_mi_paradigm.reward.policy import (
    NoRewardPolicy,
    PerHitPolicy,
    RatioPolicy,
    RewardDecision,
    build_reward_policy,
)


def make_trial(
    index: int = 1, *, correct: bool = True, offset: float = 1.0
) -> TrialResult:
    return TrialResult(
        index=index,
        cell=Cell(0, 0),
        required_button=1,
        onset=offset - 0.5,
        offset=offset,
        outcome="hit" if correct else "timeout",
        reason="click",
        correct=correct,
        rt=0.5,
        misclicks=0,
        button=1 if correct else None,
        path_px=10.0,
        straight_px=10.0,
        path_efficiency=1.0,
        dwell=False,
    )


def test_policy_selection() -> None:
    assert isinstance(build_reward_policy(make_config()), PerHitPolicy)
    assert isinstance(
        build_reward_policy(make_config(reward_policy="ratio")), RatioPolicy
    )
    assert isinstance(
        build_reward_policy(make_config(reward_policy="none")), NoRewardPolicy
    )
    # The declaration rejects unknown names; the builder still refuses them.
    bogus = dataclasses.replace(make_config(), reward_policy="bogus")
    with pytest.raises(ValueError, match="unknown reward policy"):
        build_reward_policy(bogus)


def test_per_hit_policy_decides_only_whether_to_reward() -> None:
    config = make_config()
    policy = build_reward_policy(config)
    hit = make_trial()
    miss = make_trial(correct=False)

    decision = policy.on_trial(hit, block=1, config=config)
    assert decision == RewardDecision(reason="hit")
    assert policy.on_trial(miss, block=1, config=config) is None


def test_ratio_policy_pays_every_nth_hit() -> None:
    config = make_config(reward_policy="ratio", reward_ratio=2)
    policy = build_reward_policy(config)
    payouts = [
        policy.on_trial(make_trial(index=i), block=1, config=config)
        for i in range(1, 6)
    ]
    assert [p is not None for p in payouts] == [False, True, False, True, False]
    assert payouts[1].reason == "hit_fr2"
    # Misses do not advance the counter.
    policy.reset()
    policy.on_trial(make_trial(correct=False), block=1, config=config)
    assert policy.on_trial(make_trial(index=1), block=1, config=config) is None
    assert policy.on_trial(make_trial(index=2), block=1, config=config) is not None


def test_none_policy_never_rewards() -> None:
    config = make_config(reward_policy="none")
    policy = build_reward_policy(config)
    assert policy.on_trial(make_trial(), block=1, config=config) is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("reward_policy", "magic"),
        ("reward_ratio", 0),
        ("reward_ratio", 101),
        ("reward_ratio", 2.9),
        ("reward_ratio", True),
        ("reward_ratio", "4"),
    ],
)
def test_policy_settings_are_checked_by_their_declaration(field: str, value: object) -> None:
    with pytest.raises(ConfigError) as caught:
        make_config(**{field: value})
    assert caught.value.path == field


def test_policy_settings_resolve() -> None:
    resolved = make_resolved(reward_policy="ratio", reward_ratio=4, reward_magnitude=80)
    config = resolved.config
    assert (config.reward_policy, config.reward_ratio) == ("ratio", 4)
    assert config.reward_magnitude == 80.0
    assert resolved.source("reward_ratio").kind == "cli"

    defaults = make_resolved()
    assert defaults.config.reward_policy == "per_hit"
    assert defaults.config.reward_ratio == 2
    assert defaults.config.reward_magnitude == 50.0
    assert defaults.source("reward_magnitude").kind == "device_default"
