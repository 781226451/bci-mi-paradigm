from __future__ import annotations

import dataclasses
import random

import pytest

from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.paradigms.web_grid.geometry import Cell, Layout
from bci_mi_paradigm.paradigms.web_grid.session import Phase, SessionEngine


def make_config(**overrides: object) -> WebGridConfig:
    base = WebGridConfig(
        rows=4,
        cols=4,
        trials=3,
        max_seconds=0,
        countdown_seconds=0,
        trial_timeout=10.0,
        seed=1,
    )
    return dataclasses.replace(base, **overrides)


def make_engine(**overrides: object) -> SessionEngine:
    config = make_config(**overrides)
    layout = Layout.create(800, 600, config.rows, config.cols)
    return SessionEngine(config, layout, random.Random(config.seed))


def centre(engine: SessionEngine, cell: Cell | None = None) -> tuple[float, float]:
    target_cell = cell or engine.target.cell  # type: ignore[union-attr]
    return engine.layout.centre_px(target_cell)


def test_hit_finishes_trial_and_scores() -> None:
    engine = make_engine()
    target = engine.begin(0.0)
    x, y = centre(engine)
    outcome = engine.update(0.2, x, y, [1])

    assert outcome.trial is not None
    trial = outcome.trial
    assert trial.outcome == "hit"
    assert trial.correct is True
    assert trial.rt == pytest.approx(0.2)
    assert trial.path_efficiency == pytest.approx(1.0)
    assert engine.phase is Phase.ITI
    assert engine.iti_until == pytest.approx(0.2)
    assert engine.stats.hits == 1
    assert engine.target is not None and engine.target.cell == target.cell


def test_misclick_does_not_end_the_trial() -> None:
    engine = make_engine()
    engine.begin(0.0)
    wrong = next(
        cell for cell in engine.layout.iter_cells() if cell != engine.target.cell
    )
    x, y = centre(engine, wrong)
    outcome = engine.update(0.3, x, y, [1])

    assert outcome.trial is None
    assert len(outcome.clicks) == 1
    assert outcome.clicks[0].correct is False
    assert engine.stats.misclicks == 1
    assert engine.phase is Phase.RUNNING
    assert engine.stats.attempts == 0


def test_only_the_left_button_selects() -> None:
    engine = make_engine()
    engine.begin(0.0)
    target = engine.target
    assert target is not None and target.required_button == 1
    x, y = centre(engine)

    ignored = engine.update(0.2, x, y, [2])
    assert ignored.trial is None
    assert ignored.clicks == []
    assert engine.stats.misclicks == 0
    assert engine.phase is Phase.RUNNING

    outcome = engine.update(0.4, x, y, [1])
    assert outcome.trial is not None
    assert outcome.trial.correct is True
    assert outcome.trial.required_button == 1
    assert outcome.trial.button == 1


def test_timeout_ends_the_trial() -> None:
    engine = make_engine(trial_timeout=1.0)
    engine.begin(0.0)
    x, y = centre(engine)
    outcome = engine.update(1.01, x, y, [])

    assert outcome.trial is not None
    assert outcome.trial.outcome == "timeout"
    assert outcome.trial.reason == "trial_timeout"
    assert engine.stats.timeouts == 1
    assert engine.stats.attempts == 1
    assert engine.phase is Phase.ITI


def test_dwell_selection() -> None:
    engine = make_engine(selection="dwell", dwell_time=0.5, trial_timeout=5.0)
    engine.begin(0.0)
    x, y = centre(engine)

    first = engine.update(0.2, x, y, [])
    assert first.trial is None
    assert engine.dwell_progress == pytest.approx(0.4)

    second = engine.update(0.45, x, y, [])
    assert second.trial is None
    assert engine.dwell_progress == pytest.approx(0.9)

    third = engine.update(0.51, x, y, [])
    assert third.trial is not None
    assert third.trial.outcome == "hit"
    assert third.trial.dwell is True
    assert third.trial.button is None


def test_dwell_resets_when_cursor_leaves_target() -> None:
    engine = make_engine(selection="dwell", dwell_time=0.5, trial_timeout=5.0)
    engine.begin(0.0)
    x, y = centre(engine)
    wrong = next(
        cell for cell in engine.layout.iter_cells() if cell != engine.target.cell
    )
    wx, wy = centre(engine, wrong)

    engine.update(0.2, x, y, [])
    assert engine.dwell_progress == pytest.approx(0.4)
    engine.update(0.3, wx, wy, [])
    assert engine.dwell_progress == 0.0
    engine.update(0.4, x, y, [])
    assert engine.dwell_progress == pytest.approx(0.2)


def test_retime_onset_controls_reaction_time() -> None:
    engine = make_engine()
    engine.begin(0.0)
    engine.retime_onset(0.1)
    x, y = centre(engine)
    outcome = engine.update(0.3, x, y, [1])
    assert outcome.trial is not None
    assert outcome.trial.onset == pytest.approx(0.1)
    assert outcome.trial.rt == pytest.approx(0.2)


def test_session_ends_after_target_count() -> None:
    engine = make_engine(trials=1)
    engine.begin(0.0)
    x, y = centre(engine)
    outcome = engine.update(0.2, x, y, [1])
    assert outcome.trial is not None
    assert engine.phase is Phase.DONE
    assert engine.session_end == pytest.approx(0.2)


def test_bps_duration_is_active_target_time() -> None:
    engine = make_engine(trials=1, bps_mode="cumulative")
    engine.begin(0.0)
    x, y = centre(engine)
    assert engine.update(0.2, x, y, [1]).trial is not None
    summary = engine.summary(0.2)
    assert summary["duration_s"] == pytest.approx(0.2)
    assert summary["bps"] == pytest.approx(
        summary["bits_per_target"] / 0.2
    )


def test_iti_is_not_part_of_bps_duration() -> None:
    engine = make_engine(trials=2, iti=1.0, bps_mode="cumulative")
    engine.begin(0.0)
    _hit(engine, 0.5)  # 0.5 s active, then 1 s ITI
    next_target = engine.advance(1.5)
    assert next_target is not None
    _hit(engine, 2.0)  # another 0.5 s active

    summary = engine.summary(2.0)
    assert summary["duration_s"] == pytest.approx(1.0)
    assert summary["wall_duration_s"] == pytest.approx(2.0)
    assert summary["bps"] == pytest.approx(
        2 * summary["bits_per_target"] / 1.0
    )


def test_advance_starts_next_target() -> None:
    engine = make_engine(trials=3)
    engine.begin(0.0)
    x, y = centre(engine)
    first_cell = engine.target.cell
    engine.update(0.2, x, y, [1])
    next_target = engine.advance(0.4)
    assert next_target is not None
    assert engine.phase is Phase.RUNNING
    assert next_target.index == 2
    assert next_target.cell != first_cell


def test_advance_uses_current_pointer_position() -> None:
    engine = make_engine(trials=3)
    engine.begin(0.0)
    x, y = centre(engine)
    engine.update(0.2, x, y, [1])
    next_target = engine.advance(0.4, 123.0, -45.0)
    assert next_target is not None
    assert next_target.start_px == (123.0, -45.0)


def test_session_limit_ends_mid_trial() -> None:
    engine = make_engine(max_seconds=0.5, trial_timeout=0)
    engine.begin(0.0)
    x, y = centre(engine)
    outcome = engine.update(0.6, x, y, [])
    assert outcome.trial is not None
    assert outcome.trial.reason == "session_limit"
    assert engine.advance(0.8) is None
    assert engine.phase is Phase.DONE


def test_abort_marks_summary() -> None:
    engine = make_engine()
    engine.begin(0.0)
    engine.abort(1.0)
    summary = engine.summary(2.0)
    assert engine.phase is Phase.DONE
    assert summary["aborted"] is True
    assert summary["duration_s"] == pytest.approx(1.0)


def test_new_block_does_not_repeat_previous_last_cell() -> None:
    config = WebGridConfig(rows=5, cols=7, trials=2, blocks=2)
    layout = Layout.create(1280, 800, 5, 7)
    for seed in range(200):
        rng = random.Random(seed)
        first = SessionEngine(config, layout, rng)
        last = first.begin(0.0).cell
        second = SessionEngine(config, layout, rng, avoid_first=last)
        assert second.begin(0.0).cell != last


def _hit(engine: SessionEngine, t: float) -> None:
    x, y = centre(engine)
    assert engine.update(t, x, y, [1]).trial is not None


def test_iti_follows_trial_before_next_target() -> None:
    engine = make_engine(iti=1.0)
    first = engine.begin(0.0)
    _hit(engine, 0.5)
    assert engine.phase is Phase.ITI
    assert engine.iti_until == pytest.approx(1.5)
    assert engine.advance(0.6) is None and engine.phase is Phase.ITI
    # Inputs during the ITI do nothing.
    x, y = centre(engine, first.cell)
    assert engine.update(1.0, x, y, [1]).trial is None
    assert engine.advance(1.4) is None and engine.phase is Phase.ITI
    nxt = engine.advance(1.5)
    assert nxt is not None and nxt.index == 2
    assert engine.phase is Phase.RUNNING


def test_no_iti_after_last_trial_and_zero_iti_skips() -> None:
    engine = make_engine(iti=1.0, trials=1)
    engine.begin(0.0)
    _hit(engine, 0.3)
    engine.advance(10.0)
    assert engine.phase is Phase.DONE

    engine = make_engine(iti=0.0)
    engine.begin(0.0)
    _hit(engine, 0.3)
    assert engine.advance(10.0) is not None  # straight to the next target


@pytest.mark.parametrize("mode", ["cumulative", "rolling", "neuralink"])
def test_aborting_before_the_first_trial_ends_records_no_bps(mode: str) -> None:
    engine = make_engine(bps_mode=mode)
    first = engine.begin(0.0)
    wrong = next(cell for cell in engine.layout.iter_cells() if cell != first.cell)
    engine.update(0.5, *centre(engine, wrong), [1])  # a misclick does not end the trial
    engine.abort(1.0)
    summary = engine.summary(1.0)
    assert summary["misclicks"] == 1
    assert summary["bps"] is None and summary["bps_mode"] == mode


def test_rolling_bps_samples_trial_ends_on_active_time() -> None:
    engine = make_engine(bps_mode="rolling", iti=5.0, trial_timeout=60.0)
    first = engine.begin(0.0)
    assert engine.live_bps(0).value is None

    wrong = next(cell for cell in engine.layout.iter_cells() if cell != first.cell)
    engine.update(0.5, *centre(engine, wrong), [1])
    trial = engine.update(1.0, *centre(engine), [1]).trial
    assert trial is not None and trial.bps_result is engine.live_bps(1)
    assert engine.live_bps(1).value == 0
    assert engine.summary(1.0)["bps"] == 0.0

    assert engine.advance(6.0) is not None
    engine.update(8.0, *centre(engine), [1])
    assert engine.live_bps(8).value == pytest.approx(4 / 60)

    assert engine.advance(13.0) is not None
    assert engine.update(72.0, *centre(engine)).trial is None
    assert engine.live_bps(72).value == pytest.approx(4 / 60)

    result = engine.update(73.0, *centre(engine))
    assert result.trial is not None and result.trial.outcome == "timeout"
    # Active time is 63 s. The hit at exactly 3 s falls outside the window.
    assert engine.live_bps(73).value == 0.0
    assert engine.summary(73.0)["duration_s"] == pytest.approx(63.0)
    assert engine.summary(73.0)["bps"] == 0.0
    assert engine.summary(73.0)["bps_window_seconds"] == 60

    next_block = SessionEngine(engine.config, engine.layout, bps_policy=engine.bps_policy)
    next_block.begin(100.0)
    assert next_block.live_bps(100).value is None


def test_rolling_dwell_clock_only_deducts_the_configured_duration_after_a_hit() -> None:
    engine = make_engine(
        selection="dwell", dwell_time=0.25, trial_timeout=0.75,
        bps_mode="rolling", bps_rolling_clock="active_without_dwell", bps_window_seconds=0.75,
    )
    engine.begin(0)
    engine.update(0.125, *centre(engine))
    hit = engine.update(0.25, *centre(engine)).trial
    assert hit is not None and hit.correct
    assert hit.bps_result is not None
    assert hit.bps_result.value == pytest.approx(4 / 0.75)

    assert engine.advance(0.5) is not None
    assert engine.update(0.625, *centre(engine)).trial is None
    wrong = next(cell for cell in engine.layout.iter_cells() if cell != engine.target.cell)
    failure = engine.update(1.25, *centre(engine, wrong)).trial
    assert failure is not None and not failure.correct
    assert failure.bps_result is not None
    # The failed trial used the entire window, so the previous hit expires.
    assert failure.bps_result.value == 0
    assert failure.bps_result.rolling_clock == "active_without_dwell"
