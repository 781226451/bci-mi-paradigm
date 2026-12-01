"""Scheduling strategies: per_hit / ratio / none."""

from __future__ import annotations

import pytest

from bci_mi_paradigm.app.cli_args import build_parser, load_config
from bci_mi_paradigm.panel import form_schema
from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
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
    assert isinstance(build_reward_policy(WebGridConfig()), PerHitPolicy)
    assert isinstance(
        build_reward_policy(WebGridConfig(reward_policy="ratio")), RatioPolicy
    )
    assert isinstance(
        build_reward_policy(WebGridConfig(reward_policy="none")), NoRewardPolicy
    )
    with pytest.raises(ValueError, match="unknown reward policy"):
        build_reward_policy(WebGridConfig(reward_policy="bogus"))


def test_per_hit_policy_decides_only_whether_to_reward() -> None:
    config = WebGridConfig()
    policy = build_reward_policy(config)
    hit = make_trial()
    miss = make_trial(correct=False)

    decision = policy.on_trial(hit, block=1, config=config)
    assert decision == RewardDecision(reason="hit")
    assert policy.on_trial(miss, block=1, config=config) is None


def test_ratio_policy_pays_every_nth_hit() -> None:
    config = WebGridConfig(reward_policy="ratio", reward_ratio=2)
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


@pytest.mark.parametrize("ratio", [2.9, True])
def test_ratio_policy_rejects_noninteger_ratios(ratio: object) -> None:
    config = WebGridConfig(reward_policy="ratio", reward_ratio=ratio)
    with pytest.raises(ValueError, match="reward_ratio must be an integer"):
        config.validate()
    policy = RatioPolicy()
    with pytest.raises(ValueError, match="reward_ratio must be an integer"):
        policy.on_trial(make_trial(), block=1, config=config)
    assert policy.hits == 0


def test_none_policy_never_rewards() -> None:
    config = WebGridConfig(reward_policy="none")
    policy = build_reward_policy(config)
    assert policy.on_trial(make_trial(), block=1, config=config) is None


def test_policy_config_validation_and_cli() -> None:
    with pytest.raises(ValueError, match="reward_policy"):
        WebGridConfig(reward_policy="magic").validate()
    with pytest.raises(ValueError, match="reward_ratio"):
        WebGridConfig(reward_ratio=0).validate()
    with pytest.raises(ValueError, match="reward_magnitude"):
        WebGridConfig(reward_magnitude=0).validate()
    with pytest.raises(ValueError, match="reward_magnitude"):
        load_config(build_parser().parse_args(["--reward", "serial", "--reward-magnitude", "0"]))
    with pytest.raises(ValueError, match="reward_unit"):
        WebGridConfig(reward_unit="").validate()
    WebGridConfig(reward="off", reward_magnitude=0).validate()

    parser = build_parser()
    config = load_config(
        parser.parse_args(
            [
                "--reward-policy",
                "ratio",
                "--reward-ratio",
                "4",
                "--reward-magnitude",
                "80",
                "--reward-unit",
                "pulse_ms",
            ]
        )
    )
    assert (config.reward_policy, config.reward_ratio) == ("ratio", 4)
    assert (config.reward_magnitude, config.reward_unit) == (80.0, "pulse_ms")
    defaults = load_config(parser.parse_args([]))
    assert defaults.reward_policy == "per_hit"
    assert defaults.reward_magnitude == 50.0
    assert defaults.reward_unit == "pulse_ms"

    names = {field["name"] for field in form_schema()}
    assert {
        "reward_policy",
        "reward_ratio",
        "reward_magnitude",
        "reward_unit",
    } <= names
