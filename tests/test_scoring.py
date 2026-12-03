from __future__ import annotations

import math

import pytest

from bci_mi_paradigm.paradigms.web_grid.bps import (
    CumulativeBpsPolicy,
    NeuralinkBpsPolicy,
    RollingBpsPolicy,
    bits_per_target,
)

from bci_mi_paradigm.paradigms.web_grid.scoring import (
    SessionStats,
    merge_stats,
)


def test_merge_stats_sums_blocks_on_in_block_time() -> None:
    a = SessionStats(hits=3, misclicks=1, durations=[1.0, 2.0, 3.0])
    b = SessionStats(hits=2, timeouts=1, durations=[4.0, 5.0])
    merged = merge_stats([(a, 30.0), (b, 30.0)], n_cells=16)
    assert merged["hits"] == 5
    assert merged["misclicks"] == 1
    assert merged["timeouts"] == 1
    assert merged["attempts"] == 6
    assert merged["duration_s"] == 60.0
    assert merged["ntpm"] == pytest.approx(4.0)  # (5 - 1) per minute
    assert merged["mean_rt_s"] == pytest.approx(3.0)


def test_bits_per_target() -> None:
    assert bits_per_target(64) == pytest.approx(6.0)
    with pytest.raises(ValueError):
        bits_per_target(0)


def test_session_metrics() -> None:
    stats = SessionStats()
    for rt in (1.0, 2.0, 3.0):
        stats.add_trial(hit=True, rt=rt, efficiency=0.8)
    for _ in range(2):
        stats.add_misclick()
    stats.add_trial(hit=False, rt=None, efficiency=None)

    assert stats.attempts == 4
    assert stats.hits == 3
    assert stats.misclicks == 2
    assert stats.timeouts == 1
    assert stats.net_targets == 1
    assert stats.hit_rate == pytest.approx(0.75)
    assert stats.mean_rt == pytest.approx(2.0)
    assert stats.median_rt == pytest.approx(2.0)
    assert stats.mean_path_efficiency == pytest.approx(0.8)
    assert stats.ntpm(120.0) == pytest.approx(0.5)

    summary = stats.summary(120.0, 64)
    assert summary["bits_per_target"] == pytest.approx(6.0)
    assert summary["attempts"] == 4


def test_negative_and_zero_duration() -> None:
    stats = SessionStats(hits=1, misclicks=3)
    assert stats.net_targets == -2
    assert stats.ntpm(60.0) < 0
    # Paper Eqn. 2 clamps the net count at zero: no negative bitrate.
    assert stats.ntpm(0.0) == 0.0


def test_cumulative_bps_uses_net_hits_and_actual_active_time() -> None:
    policy = CumulativeBpsPolicy(16)
    assert policy.observe(0, 0).value is None
    policy.observe(1, 20, change=-1)
    sample = policy.observe(4, 100, change=1, trial=True)
    assert sample.value == 0
    sample = policy.observe(5, 101, change=1, trial=True)
    assert sample.value == pytest.approx(4 / 5)
    assert sample.window_seconds == 5
    assert policy.block_result(5, 101) is sample
    assert policy.session_result([sample, sample], 10, 2).value == pytest.approx(8 / 10)


def test_rolling_counts_errors_by_event_time_and_samples_at_trial_end() -> None:
    policy = RollingBpsPolicy(16, 10)
    assert policy.observe(0, 10).window_seconds == 10
    policy.observe(1, 100, change=-1)
    first = policy.observe(2, 200, change=1, trial=True)
    assert first.value == 0
    second = policy.observe(3, 300, change=1, trial=True)
    assert second.value == pytest.approx(4 / 10)
    assert policy.observe(11, 400) is second
    third = policy.observe(11, 401, trial=True)
    assert third.value == pytest.approx(8 / 10)
    assert policy.observe(13, 500, trial=True).value == 0
    assert policy.session_result([second, third], 20, 10) is third


def test_neuralink_uses_wall_clock_and_saves_peak() -> None:
    policy = NeuralinkBpsPolicy(16)
    policy.observe(1, 1, change=-1)
    first = policy.observe(2, 2, change=1, trial=True)
    assert first.value == 0
    peak = policy.observe(2, 61)
    assert peak.value == pytest.approx(math.log2(15) / 60)
    assert peak.window_seconds == 60
    assert policy.observe(2, 62).value == 0
    assert policy.block_result(2, 63) is peak
    assert policy.session_result([first, peak], 4, 10) is peak


def test_cumulative_session_scope_carries_time_and_misclicks_across_blocks() -> None:
    policy = CumulativeBpsPolicy(16, scope="session")
    policy.observe(1, 1, change=-1)
    policy.observe(2, 2, trial=True)
    first = policy.block_result(3, 3)
    policy.reset_block()
    # The carried score waits for a trial of the new block.
    assert policy.observe(0, 100).value is None

    last = policy.observe(2, 102, change=1, trial=True)
    assert last.window_seconds == 5
    assert last.value == 0
    assert last.cumulative_scope == "session"
    assert policy.session_result([first, last], 5, 0) == last


@pytest.mark.parametrize(("clock", "expected"), [("active", 0), ("wall", 0.4)])
def test_rolling_block_boundary_respects_selected_clock(clock: str, expected: float) -> None:
    policy = RollingBpsPolicy(16, 10, clock=clock)
    policy.observe(1, 1, change=1, trial=True)
    policy.reset_block()
    # The wall clock keeps the earlier hit in its window, but not the earlier sample.
    assert policy.observe(0, 6).value is None
    assert policy.block_result(0, 6).value is None
    assert policy.observe(1, 8, trial=True).value == pytest.approx(expected)
    assert policy.observe(2, 11, trial=True).value == 0


@pytest.mark.parametrize(
    "make_policy",
    [
        lambda: CumulativeBpsPolicy(16),
        lambda: CumulativeBpsPolicy(16, scope="session"),
        lambda: RollingBpsPolicy(16, 10),
        lambda: RollingBpsPolicy(16, 10, clock="wall"),
        lambda: NeuralinkBpsPolicy(16),
    ],
    ids=["cumulative-block", "cumulative-session", "rolling-active", "rolling-wall", "neuralink"],
)
def test_a_block_has_no_bps_until_one_of_its_trials_ends(make_policy) -> None:
    policy = make_policy()
    policy.observe(1, 1, change=1, trial=True)
    first = policy.block_result(2, 2)
    assert first.value is not None

    policy.reset_block()
    policy.observe(1, 3, change=-1)  # a misclick does not end a trial
    assert policy.observe(1.5, 3.5).value is None
    second = policy.block_result(2, 4)
    assert second.value is None and second.mode == first.mode
    # The session still has the first block's score.
    assert policy.session_result([first, second], 4, 0).value is not None


def test_successful_dwell_deduction_keeps_prior_hit_inside_adjusted_window() -> None:
    policy = RollingBpsPolicy(16, 0.5, clock="active_without_dwell")
    policy.observe(0.25, 0.25, change=1, trial=True, dwell_s=0.25)
    assert policy.observe(0.8, 0.8).value == 8
    # The second trial used 0.625 s, but only 0.375 s after the configured deduction.
    second = policy.observe(0.875, 0.875, change=1, trial=True, dwell_s=0.25)
    assert second.value == 16
