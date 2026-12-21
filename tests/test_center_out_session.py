"""Trial state machine of the center-out task."""

from __future__ import annotations

import math
import random

import pytest

from conftest import make_config
from bci_mi_paradigm.core.protocols import CursorClick
from bci_mi_paradigm.paradigms.center_out.config import CenterOutConfig
from bci_mi_paradigm.paradigms.center_out.geometry import Field
from bci_mi_paradigm.paradigms.center_out.session import Phase, SessionEngine


def make_engine(**overrides: object) -> SessionEngine:
    values: dict[str, object] = {
        "target_count": 4,
        "trials": 3,
        "selection": "dwell",
        "dwell_time": 0.2,
        "trial_timeout": 5.0,
        "iti": 0.1,
        "seed": 7,
    }
    values.update(overrides)
    config = make_config("center_out", **values)
    assert isinstance(config, CenterOutConfig)
    field = Field.create(
        1280,
        800,
        config.target_count,
        ring_radius=config.ring_radius,
        target_radius=config.target_radius,
        start_radius=config.start_radius,
    )
    return SessionEngine(config, field, random.Random(config.seed))


def armed_engine(now: float = 0.0, **overrides: object) -> SessionEngine:
    engine = make_engine(**overrides)
    engine.begin(now, 0.0, 0.0)
    outcome = engine.update(now + 0.1, 0.0, 0.0)
    assert outcome.armed and engine.phase is Phase.RUNNING
    engine.retime_armed(now + 0.11)
    return engine


def test_target_stays_inactive_until_the_cursor_reaches_the_centre() -> None:
    engine = make_engine()
    engine.begin(0.0, 300.0, 0.0)  # outside the start zone
    outcome = engine.update(0.1, 300.0, 0.0)
    assert not outcome.armed
    assert engine.phase is Phase.WAIT_CENTER
    outcome = engine.update(0.2, 0.0, 0.0)
    assert outcome.armed
    assert engine.phase is Phase.RUNNING
    assert engine.target is not None and engine.target.armed == pytest.approx(0.2)


def test_dwell_selects_the_target() -> None:
    engine = armed_engine()
    assert engine.target is not None
    tx, ty = engine.target.target.centre_px
    engine.update(0.2, tx, ty)
    assert engine.update(0.35, tx, ty).trial is None
    outcome = engine.update(0.42, tx, ty)
    assert outcome.trial is not None
    trial = outcome.trial
    assert trial.correct and trial.outcome == "hit" and trial.dwell
    assert trial.reason == "dwell"
    assert trial.end_px == (tx, ty)
    assert trial.target_label == f"T{trial.target_index + 1}"
    assert trial.rt == pytest.approx(0.40 - 0.11)
    assert trial.path_efficiency is not None and 0.0 < trial.path_efficiency <= 1.0
    assert engine.phase is Phase.ITI
    assert engine.stats.hits == 1


def test_dwell_resets_when_the_cursor_leaves_the_target() -> None:
    engine = armed_engine()
    assert engine.target is not None
    tx, ty = engine.target.target.centre_px
    engine.update(0.2, tx, ty)
    engine.update(0.3, tx, ty)
    assert engine.dwell_progress > 0
    engine.update(0.35, 0.0, 0.0)  # back to the centre: dwell restarts
    assert engine.dwell_progress == 0.0
    outcome = engine.update(0.4, tx, ty)
    assert outcome.trial is None


def test_click_mode_selects_and_counts_misclicks() -> None:
    engine = armed_engine(selection="click", dwell_time=0.1)
    assert engine.target is not None
    tx, ty = engine.target.target.centre_px
    engine.update(0.2, 0.0, 0.0)
    assert engine.stats.misclicks == 0
    outcome = engine.update(0.25, 0.0, 0.0, clicks=(1,))
    assert outcome.trial is None
    assert engine.stats.misclicks == 1
    outcome = engine.update(0.3, tx, ty, clicks=(1,))
    assert outcome.trial is not None
    assert outcome.trial.correct and outcome.trial.button == 1
    assert not outcome.trial.dwell


def test_clicks_use_their_own_positions_and_the_armed_time() -> None:
    engine = armed_engine(selection="click")
    assert engine.target is not None
    target_px = engine.target.target.centre_px
    outcome = engine.update(
        0.3, 0.0, 0.0,
        [
            CursorClick(0.105, 1, *target_px),  # received before arming was presented
            CursorClick(0.15, 1, 0.0, 0.0),
            CursorClick(0.25, 1, *target_px),
        ],
    )

    assert [click.correct for click in outcome.clicks] == [False, True]
    assert [click.time for click in outcome.clicks] == [0.15, 0.25]
    assert [click.reason for click in outcome.discarded_clicks] == ["outside_trial_window"]
    assert outcome.trial is not None and outcome.trial.correct
    assert outcome.trial.rt == pytest.approx(0.25 - 0.11)
    assert outcome.trial.end_px == target_px


def test_clicking_a_target_with_the_wrong_button_is_an_error() -> None:
    engine = armed_engine(selection="click", dwell_time=0.1)
    assert engine.target is not None
    tx, ty = engine.target.target.centre_px
    outcome = engine.update(0.2, tx, ty, clicks=(2,))
    assert outcome.trial is None
    assert engine.stats.misclicks == 1


def test_trial_timeout_starts_when_the_target_is_armed() -> None:
    engine = armed_engine(selection="click", dwell_time=0.1, trial_timeout=1.0)
    outcome = engine.update(1.2, 0.0, 0.0)
    assert outcome.trial is not None
    assert outcome.trial.outcome == "timeout"
    assert outcome.trial.reason == "trial_timeout"
    assert not outcome.trial.correct


def test_session_limit_ends_the_block() -> None:
    engine = make_engine(selection="click", dwell_time=0.1, max_seconds=0.5)
    engine.begin(0.0, 0.0, 0.0)
    engine.update(0.1, 0.0, 0.0)
    outcome = engine.update(0.6, 0.0, 0.0)
    assert outcome.trial is not None
    assert outcome.trial.reason == "session_limit"
    assert engine.phase is Phase.DONE


def test_returning_to_center_after_block_expiry_does_not_arm_target() -> None:
    engine = make_engine(max_seconds=0.5)
    engine.begin(0.0, 300.0, 0.0)
    result = engine.update(0.52, 0.0, 0.0)
    assert not result.armed
    assert result.trial is not None and result.trial.reason == "session_limit"
    assert result.trial.offset == engine.session_end == 0.5
    assert engine.phase is Phase.DONE


def test_iti_then_next_target_is_different() -> None:
    engine = armed_engine()
    assert engine.target is not None
    first_index = engine.target.target.index
    tx, ty = engine.target.target.centre_px
    engine.update(0.2, tx, ty)
    outcome = engine.update(0.42, tx, ty)
    assert outcome.trial is not None
    assert engine.advance(0.49, 0.0, 0.0) is None  # still resting
    nxt = engine.advance(0.5, 0.0, 0.0)
    assert nxt is not None
    assert engine.phase is Phase.WAIT_CENTER
    assert nxt.target.index != first_index


def test_summary_reports_behaviour_without_bps() -> None:
    engine = armed_engine()
    assert engine.target is not None
    tx, ty = engine.target.target.centre_px
    engine.update(0.2, tx, ty)
    engine.update(0.42, tx, ty)
    summary = engine.summary(0.5)
    assert summary["attempts"] == 1
    assert summary["hits"] == 1
    assert summary["hit_rate"] == 1.0
    assert summary["mean_rt_s"] is not None
    assert summary["ntpm"] > 0
    # The center-out task reports no information transfer.
    assert "bps" not in summary
    assert "bits_per_target" not in summary


def test_abort_marks_the_block_aborted() -> None:
    engine = armed_engine()
    engine.abort(0.4)
    assert engine.phase is Phase.DONE
    assert engine.aborted and engine.stats.aborted


def test_abort_counts_waiting_time_when_the_clock_starts_at_zero() -> None:
    engine = make_engine()
    engine.begin(0.0, 300.0, 0.0)
    engine.abort(0.4)
    summary = engine.summary(1.0)
    assert summary["duration_s"] == pytest.approx(0.4)
    assert summary["wall_duration_s"] == pytest.approx(0.4)
    assert summary["attempts"] == 0


def test_bag_covers_every_target_once_per_cycle() -> None:
    engine = make_engine(target_count=5, trials=5)
    seen: list[int] = []
    engine.begin(0.0, 0.0, 0.0)
    for _ in range(5):
        assert engine.target is not None
        seen.append(engine.target.target.index)
        if engine.phase is Phase.WAIT_CENTER:
            engine.update(0.05, 0.0, 0.0)
        tx, ty = engine.target.target.centre_px
        engine.update(0.1, tx, ty)
        outcome = engine.update(0.4, tx, ty)
        assert outcome.trial is not None
        if engine.phase is not Phase.DONE:
            engine.advance(1.0, 0.0, 0.0)
    assert sorted(seen) == list(range(5))


def test_field_clamps_the_cursor() -> None:
    engine = armed_engine()
    engine.update(0.2, 10**9, -(10**9))
    assert engine._current_px == (640.0, -400.0)  # noqa: SLF001


def test_path_starts_when_the_target_is_armed() -> None:
    engine = make_engine(selection="dwell", dwell_time=0.05)
    # Approach the centre from far away: that movement must not count.
    engine.begin(0.0, 300.0, 0.0)
    engine.update(0.1, 300.0, 0.0)
    armed = engine.update(0.2, 0.0, 0.0)
    assert armed.armed
    assert engine.target is not None
    assert engine._path_px == 0.0  # noqa: SLF001
    tx, ty = engine.target.target.centre_px
    assert engine.update(0.3, tx, ty).trial is None
    outcome = engine.update(0.35, tx, ty)
    assert outcome.trial is not None
    assert outcome.trial.path_px == pytest.approx(
        math.dist((0.0, 0.0), (tx, ty)), rel=1e-6
    )
    assert outcome.trial.path_efficiency == pytest.approx(1.0)
