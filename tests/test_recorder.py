from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from bci_mi_paradigm.core.clicks import DiscardedClick, UnresolvedClick
from bci_mi_paradigm.paradigms.web_grid.geometry import Cell, Layout
from bci_mi_paradigm.paradigms.web_grid.reporting import Reporter, trial_row
from bci_mi_paradigm.paradigms.web_grid.session import SessionEngine, TrialResult
from bci_mi_paradigm.paradigms.web_grid.settings import TRIAL_FIELDS
from bci_mi_paradigm.recording.recorder import SessionRecorder, startup_stage
from conftest import make_config


def make_recorder(tmp_path: Path, **kwargs: object) -> SessionRecorder:
    config = make_config(subject="sub-01", session="test", output_dir=str(tmp_path / "data"))
    return SessionRecorder(
        config,
        directory=tmp_path / "data" / "sub-01" / "ses-test",
        session_id="test",
        trial_fields=TRIAL_FIELDS,
        **kwargs,  # type: ignore[arg-type]
    )


def _events(recorder: SessionRecorder) -> list[dict[str, str]]:
    with recorder.events_path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_recorder_writes_events_trials_and_summary(tmp_path: Path) -> None:
    with make_recorder(
        tmp_path, config_file="session-config.toml", config_sha256="abc"
    ) as recorder:
        assert recorder.dir.name == "ses-test"
        assert not (recorder.dir / "config.json").exists()
        recorder.event("trial_start", 1.0, cell=Cell(1, 2), target_index=1, x=0.1, y=-0.2)
        trial = TrialResult(
            index=1,
            cell=Cell(1, 2),
            required_button=1,
            onset=1.0,
            offset=2.5,
            outcome="hit",
            reason="click",
            correct=True,
            rt=1.5,
            misclicks=0,
            button=1,
            path_px=100.0,
            straight_px=90.0,
            path_efficiency=0.9,
            dwell=False,
        )
        recorder.trial(trial_row(trial))
        recorder.write_summary({"hits": 1, "bps": 2.0})
        summary_path = recorder.summary_path

    events = _events(recorder)
    assert events[0]["event"] == "trial_start"
    assert events[0]["trial"] == "1" and float(events[0]["time_s"]) == 1.0
    assert events[0]["cell"] == "r2c3"
    assert events[0]["session_id"] == "test"
    with (recorder.dir / "trials.csv").open(encoding="utf-8-sig", newline="") as handle:
        trials = list(csv.DictReader(handle))
    assert trials[0]["outcome"] == "hit"
    assert trials[0]["path_efficiency"] == "0.900000"

    data = json.loads(summary_path.read_text(encoding="utf-8"))
    assert data["results"]["bps"] == 2.0
    # The summary refers to the snapshot instead of embedding the values.
    assert "config" not in data
    assert data["config_file"] == "session-config.toml"
    assert data["config_sha256"] == "abc"


def test_duplicate_trial_is_rejected_within_a_block(tmp_path: Path) -> None:
    with make_recorder(tmp_path) as recorder:
        recorder.trial({"trial_index": 1})
        with pytest.raises(ValueError, match="duplicate trial"):
            recorder.trial({"trial_index": 1})
        recorder.block = 2
        recorder.trial({"trial_index": 1})
        assert recorder.trials_written == 2
    with recorder.trials_path.open(encoding="utf-8-sig", newline="") as file:
        assert [row["block"] for row in csv.DictReader(file)] == ["1", "2"]


def test_invalid_summary_does_not_replace_the_last_valid_file(tmp_path: Path) -> None:
    with make_recorder(tmp_path) as recorder:
        path = recorder.write_summary({"hits": 1})
        before = path.read_bytes()
        with pytest.raises(ValueError):
            recorder.write_summary({"hits": float("nan")})
        assert path.read_bytes() == before
        assert list(recorder.dir.glob("summary.json*")) == [path]


def test_discarded_click_logs_original_time_and_block_counts(tmp_path: Path) -> None:
    config = make_config(input="lsl", reward="off")
    layout = Layout.create(800, 600, config.rows, config.cols)
    with make_recorder(tmp_path) as recorder:
        reporter = Reporter(config, layout, recorder=recorder)
        try:
            engine = SessionEngine(config, layout)
            target = engine.begin(1.0)
            presses = [
                UnresolvedClick(0.98, 1, "late_without_position", 1.04, 1.02),
                UnresolvedClick(1.01, 1, "late_without_position", 1.04, 1.02),
            ]
            outcome = engine.update(1.04, *target.centre_px, presses)
            assert not outcome.clicks and outcome.trial is None
            for click in outcome.discarded_clicks:
                reporter.discarded_click(click, target=target)
            gap_press = UnresolvedClick(1.33, 1, "integration_gap", 1.4, 1.04)
            gap_outcome = engine.update(1.4, *target.centre_px, [gap_press])
            assert not gap_outcome.clicks and gap_outcome.trial is None
            reporter.discarded_click(gap_outcome.discarded_clicks[0], target=target)
            reporter.block_end(1.41, 1, engine.summary(1.41), aborted=False)

            discarded, late, gap, summary = _events(recorder)
            assert all(row["event"] == "click_discarded" for row in (discarded, late, gap))
            assert float(discarded["time_s"]) == 1.04
            assert discarded["button"] == "1"
            assert discarded["trial"] == discarded["x_norm"] == discarded["y_norm"] == ""
            detail = json.loads(discarded["detail"])
            assert detail["source"] == "lsl"
            assert detail["reason"] == "outside_trial_window"
            assert detail["occurred_at_s"] == 0.98
            assert detail["read_at_s"] == 1.04 and detail["read_delay_ms"] == 60
            assert detail["last_processed_at_s"] == 1.02
            assert detail["target_at_read"] == target.index and detail["eligible_from_s"] == 1.0
            assert json.loads(late["detail"])["reason"] == "late_without_position"
            assert json.loads(gap["detail"])["reason"] == "integration_gap"
            data = json.loads(summary["detail"])
            assert data["discarded_clicks"] == {
                "outside_trial_window": 1,
                "late_without_position": 1,
                "integration_gap": 1,
            }
            assert data["hits"] == int(summary["misclicks"]) == 0
            assert summary["status"] == "finished"
            assert recorder.discarded_click_counts(2) == {}

            invalid = UnresolvedClick(None, 1, "invalid_timestamp", 1.42, 1.41)
            recorder.block = 2
            reporter.discarded_click(
                DiscardedClick(invalid, "invalid_timestamp", 1.42, None, None),
                target=None,
            )
            assert recorder.discarded_click_counts(2) == {"invalid_timestamp": 1}
            invalid_detail = json.loads(_events(recorder)[-1]["detail"])
            assert invalid_detail["occurred_at_s"] is invalid_detail["read_delay_ms"] is None
        finally:
            reporter.close()


def test_startup_events_record_the_window_and_the_failed_stage(tmp_path: Path) -> None:
    recorder = make_recorder(tmp_path)
    recorder.window_opened(width=1920, height=1080, screen=1, fullscreen=True)
    with pytest.raises(OSError):
        with startup_stage(recorder, "reward"):
            raise OSError("COM9 busy")
    recorder.close()
    events = _events(recorder)
    assert [row["event"] for row in events] == ["window_opened", "startup_failed"]
    assert json.loads(events[0]["detail"]) == {
        "width": 1920, "height": 1080, "screen": 1, "fullscreen": True,
    }
    assert json.loads(events[1]["detail"]) == {"stage": "reward", "error": "OSError: COM9 busy"}


def test_startup_stage_without_recorder_only_reraises() -> None:
    with pytest.raises(ValueError):
        with startup_stage(None, "window"):
            raise ValueError("no display")


def test_closed_recorder_ignores_writes(tmp_path: Path) -> None:
    recorder = make_recorder(tmp_path)
    recorder.close()
    recorder.event("late", 1.0)
    assert recorder.events_path.read_text(encoding="utf-8-sig").count("\n") == 1


class _FakeHandle:
    def __init__(self, screen, fullscreen):
        self.screen = screen
        self.fullscreen = fullscreen


class _FakeWindow:
    def __init__(self, size, handle=None):
        self.size = size
        if handle is not None:
            self.winHandle = handle


def test_window_state_reports_what_the_window_got_not_the_request() -> None:
    from bci_mi_paradigm.presentation.window import window_state

    config = make_config(screen=2, fullscreen=True)
    screens = [object(), object()]
    # Asked for screen 2 fullscreen; got screen 1, windowed.
    got = window_state(_FakeWindow((1280, 800), _FakeHandle(screens[1], False)), config, screens)
    assert got == {"width": 1280, "height": 800, "screen": 1, "fullscreen": False}
    # Without backend details only the size is measured.
    assert window_state(_FakeWindow((640, 480)), config, screens) == {
        "width": 640, "height": 480, "screen": 2, "fullscreen": True,
    }


class _Screen:
    def __init__(self, x: int) -> None:
        self.x, self.y, self.width, self.height = x, 0, 1920, 1080


def test_window_state_matches_screens_by_geometry() -> None:
    from bci_mi_paradigm.presentation.window import window_state

    # A fresh object for the same monitor, as pyglet may return on each query.
    got = window_state(
        _FakeWindow((1920, 1080), _FakeHandle(_Screen(1920), True)),
        make_config(screen=0),
        [_Screen(0), _Screen(1920)],
    )
    assert (got["screen"], got["fullscreen"]) == (1, True)
