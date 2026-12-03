from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.paradigms.web_grid.geometry import Cell, Layout
from bci_mi_paradigm.paradigms.web_grid.reporting import trial_row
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
        recorder.event("target_onset", 1.0, cell=Cell(1, 2), target_index=1, x=0.1, y=-0.2)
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
    assert events[0]["event"] == "target_onset"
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


@pytest.mark.parametrize(
    ("mode", "window_seconds"), [("cumulative", 2.0), ("rolling", 10.0), ("neuralink", 60.0)]
)
def test_recorder_saves_policy_score_and_actual_denominator(
    tmp_path: Path, mode: str, window_seconds: float
) -> None:
    cfg = WebGridConfig(rows=4, cols=4, trials=1, bps_mode=mode, bps_window_seconds=10.0)
    engine = SessionEngine(cfg, Layout.create(800, 600, 4, 4))
    target = engine.begin(0.0)
    trial = engine.update(2.0, *target.centre_px, [1]).trial
    assert trial is not None and trial.bps_result is engine.live_bps(2.0)

    with make_recorder(tmp_path) as recorder:
        recorder.trial(trial_row(trial))
        recorder.write_summary(engine.summary(2.0))

    with (recorder.dir / "trials.csv").open(encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    results = json.loads(recorder.summary_path.read_text(encoding="utf-8"))["results"]
    assert row["bps_mode"] == results["bps_mode"] == mode
    assert float(row["bps_window_seconds"]) == results["bps_window_seconds"] == window_seconds
    assert float(row["bps"]) == results["bps"] == trial.bps_result.value
    for field in ("bps_cumulative_scope", "bps_rolling_clock"):
        assert row[field] == (results[field] or "")
