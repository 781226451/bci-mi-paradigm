from __future__ import annotations

import dataclasses
import random

import pytest

from bci_mi_paradigm.core.protocols import CursorClick
from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.paradigms.web_grid.geometry import Cell, Layout
from bci_mi_paradigm.paradigms.web_grid.session import Phase, SessionEngine


def make_config(**overrides: object) -> WebGridConfig:
    base = WebGridConfig(
        rows=4,
        cols=4,
        trials=3,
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
    if cell is None:
        assert engine.target is not None
        cell = engine.target.cell
    return engine.layout.centre_px(cell)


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


def test_clicks_are_judged_at_their_own_positions_and_times() -> None:
    engine = make_engine(trial_timeout=0.2)
    target = engine.begin(1.0)
    wrong = next(cell for cell in engine.layout.iter_cells() if cell != target.cell)
    wrong_px = centre(engine, wrong)
    target_px = centre(engine, target.cell)
    outcome = engine.update(
        1.25, *wrong_px,
        [CursorClick(1.05, 1, *wrong_px), CursorClick(1.15, 1, *target_px)],
    )

    assert [click.correct for click in outcome.clicks] == [False, True]
    assert [click.cell for click in outcome.clicks] == [wrong, target.cell]
    assert outcome.trial is not None and outcome.trial.correct
    assert outcome.trial.offset == pytest.approx(1.15)
    assert outcome.trial.end_px == target_px
    assert outcome.trial.rt == pytest.approx(0.15)


def test_click_after_deadline_does_not_select_the_target() -> None:
    engine = make_engine(trial_timeout=0.2)
    target = engine.begin(1.0)
    target_px = centre(engine, target.cell)
    outcome = engine.update(1.25, *target_px, [CursorClick(1.21, 1, *target_px)])

    assert outcome.clicks == []
    assert [click.reason for click in outcome.discarded_clicks] == ["outside_trial_window"]
    assert outcome.trial is not None and outcome.trial.outcome == "timeout"


def test_misclick_does_not_end_the_trial() -> None:
    engine = make_engine()
    target = engine.begin(0.0)
    wrong = next(cell for cell in engine.layout.iter_cells() if cell != target.cell)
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
    assert outcome.trial.end_px == (x, y)
    assert engine.stats.timeouts == 1
    assert engine.stats.attempts == 1
    assert engine.phase is Phase.ITI


def test_dwell_selection() -> None:
    engine = make_engine(selection="dwell", dwell_time=0.5, trial_timeout=5.0)
    engine.begin(0.0)
    x, y = centre(engine)

    engine.update(0.0, x, y, [])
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
    target = engine.begin(0.0)
    x, y = centre(engine)
    wrong = next(cell for cell in engine.layout.iter_cells() if cell != target.cell)
    wx, wy = centre(engine, wrong)

    engine.update(0.0, x, y, [])
    engine.update(0.2, x, y, [])
    assert engine.dwell_progress == pytest.approx(0.4)
    engine.update(0.3, wx, wy, [])
    assert engine.dwell_progress == 0.0
    engine.update(0.4, x, y, [])
    assert engine.dwell_progress == 0.0
    engine.update(0.5, x, y, [])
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
    engine = make_engine(trials=1)
    engine.begin(0.0)
    x, y = centre(engine)
    assert engine.update(0.2, x, y, [1]).trial is not None
    summary = engine.summary(0.2)
    assert summary["duration_s"] == pytest.approx(0.2)
    assert summary["bps"] == pytest.approx(
        summary["bits_per_target"] / 0.2
    )


def test_iti_is_not_part_of_bps_duration() -> None:
    engine = make_engine(trials=2, iti=1.0)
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
    first = engine.begin(0.0)
    x, y = first.centre_px
    engine.update(0.2, x, y, [1])
    next_target = engine.advance(0.4)
    assert next_target is not None
    assert engine.phase is Phase.RUNNING
    assert next_target.index == 2
    assert next_target.cell != first.cell


def test_advance_uses_current_pointer_position() -> None:
    engine = make_engine(trials=3)
    engine.begin(0.0)
    x, y = centre(engine)
    engine.update(0.2, x, y, [1])
    next_target = engine.advance(0.4, 123.0, -45.0)
    assert next_target is not None
    assert next_target.start_px == (123.0, -45.0)


def test_trial_without_timeout_stays_active_until_selected() -> None:
    engine = make_engine(trials=1, trial_timeout=0)
    target = engine.begin(0.0)
    assert engine.update(301.0, *target.centre_px).trial is None
    assert engine.phase is Phase.RUNNING
    result = engine.update(302.0, *target.centre_px, [1])
    assert result.trial is not None and result.trial.correct
    assert engine.phase is Phase.DONE
    assert engine.summary(302.0)["wall_duration_s"] == pytest.approx(302.0)


@pytest.mark.parametrize("selection", ["click", "dwell"])
def test_block_counts_trials_even_after_a_long_interval(selection: str) -> None:
    engine = make_engine(trials=2, selection=selection, trial_timeout=0.5, dwell_time=0.2)
    engine.begin(0.0)
    first = engine.update(0.51, 0.0, 0.0)
    assert first.trial is not None and first.trial.reason == "trial_timeout"

    target = engine.advance(301.0)
    assert target is not None and target.index == 2
    if selection == "dwell":
        assert engine.update(301.05, *target.centre_px).trial is None
        second = engine.update(301.26, *target.centre_px)
    else:
        second = engine.update(301.05, *target.centre_px, [1])
    assert second.trial is not None and second.trial.correct
    assert engine.stats.timeouts == engine.stats.hits == 1
    assert engine.session_end == second.trial.offset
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
