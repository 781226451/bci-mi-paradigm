"""Use the same frame times for the two dwell scoring engines."""

import pytest

from conftest import make_config
from bci_mi_paradigm.core.protocols import CursorClick
from bci_mi_paradigm.paradigms.center_out import session as center
from bci_mi_paradigm.paradigms.center_out.config import CenterOutConfig
from bci_mi_paradigm.paradigms.center_out.geometry import Field
from bci_mi_paradigm.paradigms.web_grid import session as grid
from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.paradigms.web_grid.geometry import Layout
from bci_mi_paradigm.reward.policy import PerHitPolicy

both_paradigms = pytest.mark.parametrize("name", ["web_grid", "center_out"])
BLOCK_START = 10.0
ACTIVE = BLOCK_START + 0.125  # The trial and block clocks have different origins.


def start_trial(name, *, timeout=0.5, dwell=0.2, selection="dwell", trials=3, **options):
    config = make_config(
        name, selection=selection, dwell_time=dwell, trial_timeout=timeout,
        trials=trials, seed=7, **options,
    )
    if name == "web_grid":
        assert isinstance(config, WebGridConfig)
        layout = Layout.create(800, 600, config.rows, config.cols)
        engine = grid.SessionEngine(config, layout)
        target = engine.begin(BLOCK_START)
        engine.retime_onset(ACTIVE)
        away = next(cell for cell in engine.layout.iter_cells() if cell != target.cell)
        return engine, target.centre_px, engine.layout.centre_px(away)

    assert isinstance(config, CenterOutConfig)
    field = Field.create(800, 600, config.target_count)
    engine = center.SessionEngine(config, field)
    target = engine.begin(BLOCK_START)
    assert engine.update(BLOCK_START + 0.1, 0.0, 0.0).armed
    engine.retime_armed(ACTIVE)
    return engine, target.target.centre_px, (0.0, 0.0)


@pytest.mark.parametrize("name, options, reason", [
    ("web_grid", {}, "trial_timeout"),
    ("center_out", {"max_seconds": 0}, "trial_timeout"),
    ("center_out", {"timeout": 0, "max_seconds": 0.625}, "session_limit"),
    ("center_out", {"timeout": 0.51, "max_seconds": 0.625}, "session_limit"),
    ("center_out", {"max_seconds": 0.635}, "trial_timeout"),
    ("center_out", {"max_seconds": 0.625}, "trial_timeout"),  # Equal deadlines.
])
@pytest.mark.parametrize("frame", [0.512, 0.560])
def test_late_dwell_cannot_score_or_trigger_reward(name, options, reason, frame):
    engine, target, away = start_trial(name, **options)
    # First on-target frame at 320 ms. At most 180 ms count before the cutoff.
    for ms in range(16, 512, 16):
        pos = away if ms <= 304 else target
        assert engine.update(ACTIVE + ms / 1000, *pos).trial is None
    result = engine.update(ACTIVE + frame, *target)
    assert result.trial.outcome == "timeout" and result.trial.reason == reason
    assert result.trial.offset == ACTIVE + 0.5
    assert not result.trial.correct and not result.trial.dwell and not result.clicks
    assert engine.stats.hits == 0 and engine.stats.timeouts == 1
    assert PerHitPolicy().on_trial(result.trial, block=1, config=engine.config) is None


@both_paradigms
@pytest.mark.parametrize("entered, frame", [
    (0.29, 0.52),  # Threshold reached before the deadline, observed on a late frame.
    (0.30, 0.52),  # Threshold reached exactly at the deadline.
    (0.30, 0.50),  # The observation itself lands on the deadline.
])
def test_in_time_dwell_still_scores(name, entered, frame):
    engine, target, away = start_trial(name)
    engine.update(ACTIVE + 0.25, *away)
    assert engine.update(ACTIVE + entered, *target).trial is None
    assert engine.update(ACTIVE + 0.45, *target).trial is None
    result = engine.update(ACTIVE + frame, *target)
    assert result.trial.correct and result.trial.reason == "dwell"
    assert result.trial.rt == pytest.approx(entered + 0.2)
    assert result.trial.offset == result.clicks[-1].time
    assert result.trial.offset <= ACTIVE + 0.5
    assert engine.stats.hits == 1 and engine.stats.timeouts == 0


@pytest.mark.parametrize("name, options", [
    ("web_grid", {"trials": 1}),
    ("center_out", {"timeout": 0, "max_seconds": 0.625}),
])
@pytest.mark.parametrize("frame", [0.52, 0.65])
def test_late_frame_closes_block_after_a_valid_dwell(name, options, frame):
    engine, target, _ = start_trial(name, **options)
    engine.update(ACTIVE + 0.29, *target)
    # Even a long stall leaves the same 210 ms of eligible time before the deadline.
    result = engine.update(ACTIVE + frame, *target)
    assert result.trial.correct and result.trial.rt == pytest.approx(0.49)
    assert engine.session_end == result.trial.offset
    assert engine.advance(ACTIVE + 1.0) is None


@both_paradigms
def test_first_observation_after_deadline_cannot_start_dwell(name):
    engine, target, away = start_trial(name, dwell=0.1)
    engine.update(ACTIVE + 0.35, *away)
    result = engine.update(ACTIVE + 0.52, *target)
    assert result.trial.reason == "trial_timeout" and not result.clicks


@both_paradigms
def test_dwell_without_limits_preserves_frame_cap_and_reset(name):
    engine, target, away = start_trial(name, timeout=0, dwell=0.4)
    assert engine.update(ACTIVE + 0.01, *target).trial is None
    assert engine.update(ACTIVE + 1.0, *target).trial is None
    assert engine.dwell_progress == pytest.approx(0.25 / 0.4)
    engine.update(ACTIVE + 1.1, *away)
    assert engine.dwell_progress == 0
    assert engine.update(ACTIVE + 1.3, *target).trial is None
    assert engine.dwell_progress == 0
    assert engine.update(ACTIVE + 1.51, *target).trial is None
    assert engine.update(ACTIVE + 1.72, *target).trial.correct


@both_paradigms
def test_entry_frame_does_not_credit_time_before_the_first_observation(name):
    engine, target, away = start_trial(name)
    engine.update(ACTIVE + 0.26, *away)
    engine.update(ACTIVE + 0.301, *target)
    result = engine.update(ACTIVE + 0.50, *target)
    assert result.trial.reason == "trial_timeout"


@both_paradigms
def test_dwell_precedes_a_later_physical_press_in_the_same_frame(name):
    engine, target, away = start_trial(name)
    engine.update(ACTIVE + 0.26, *target)
    engine.update(ACTIVE + 0.44, *target)
    press = CursorClick(ACTIVE + 0.48, 1, *away)
    result = engine.update(ACTIVE + 0.52, *target, [press])
    assert result.trial.offset == pytest.approx(ACTIVE + 0.46)
    assert [event.time for event in result.clicks] == [result.trial.offset]
    assert [click.reason for click in result.discarded_clicks] == ["outside_trial_window"]


@both_paradigms
def test_click_at_deadline_still_counts_when_read_late(name):
    engine, target, away = start_trial(name, selection="click")
    press = CursorClick(ACTIVE + 0.5, 1, *target)
    result = engine.update(ACTIVE + 0.52, *away, [press])
    assert result.trial.correct and result.trial.offset == press.timestamp
