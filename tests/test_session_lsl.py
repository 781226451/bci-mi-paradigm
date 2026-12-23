"""LSL ownership and final samples through the real session start path."""

from __future__ import annotations

import csv
import json
from functools import partial
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from loguru import logger
import pytest

from bci_mi_paradigm.app import session
from bci_mi_paradigm.app.families import build_device_families
from bci_mi_paradigm.app.run_loop import RunLoop
from bci_mi_paradigm.app.station import Station
from bci_mi_paradigm.core.config_resolve import Layer, resolve
from bci_mi_paradigm.core.paradigm import ExperimentResult
from bci_mi_paradigm.paradigms.web_grid.paradigm import WebGridParadigm
from bci_mi_paradigm.presentation import window
from bci_mi_paradigm.recording import lsl_state
from bci_mi_paradigm.recording.lsl_state import LslStatePublisher
from conftest import RecordingStateOutlet


class ScoreParadigm(WebGridParadigm):
    prepare_presentation = None

    def __init__(self, first_sample, failure=None):
        self.first_sample = first_sample
        self.failure = failure
        self.entered = False

    def run(self, config, recorder, monitor):
        self.entered = True
        monitor.update(state={"prompt": "a"}, progress={"round": 1})
        assert self.first_sample.wait(5)
        if self.failure is not None:
            raise self.failure
        monitor.complete({"trial_index": 1, "score": 0}, metrics={"score": 0})
        return ExperimentResult(metrics={"score": 0})


@pytest.fixture(autouse=True)
def local_session_log(monkeypatch):
    monkeypatch.setattr(session, "add_session_log", lambda _: logger.add(lambda message: None))


def make_app(tmp_path, paradigm):
    families = build_device_families()
    resolved = resolve(
        paradigm, families,
        [Layer("cli", {
            "dashboard": False, "lsl_state": True,
            "output_dir": str(tmp_path), "session": "same-label",
        }, "test")],
    )
    station = Station(base=resolved, families=families)
    loop = RunLoop(station.controller, lambda run, view: session.start_session(run, view, families=families))
    return station, loop


@pytest.mark.parametrize("action", ["cancel_opening", "cancel", "show_failure", "return"])
def test_web_grid_exits_before_first_flip(tmp_path, monkeypatch, action):
    paradigm = WebGridParadigm()
    station, loop = make_app(tmp_path, paradigm)
    win = Mock(size=(1280, 720))
    win.winHandle.fullscreen = False
    monkeypatch.setattr(window, "create_window", lambda config: win)
    monkeypatch.setattr(window, "screen_resolution", lambda screen: (1280, 720))
    outlet = Mock(obj=None)
    outlet.have_consumers.return_value = False
    def open_outlet(info):
        if action == "cancel_opening":
            station.close()
        return outlet

    monkeypatch.setattr("pylsl.StreamOutlet", open_outlet)
    wait_step = station.controller.wait_step

    def wait(run_id, step, **kwargs):
        if step == "paradigm" and action == "cancel":
            station.stop(run_id)
        return wait_step(run_id, step, **kwargs)

    monkeypatch.setattr(station.controller, "wait_step", wait)

    def return_result(config, recorder, *, monitor, **kwargs):
        monitor.complete(metrics={"attempts": 0})
        return ExperimentResult(metrics={"attempts": 0})

    try:
        station.start({}, manual=False)
        if action.startswith("cancel"):
            assert loop.run_once().status == "aborted"
        elif action == "return":
            monkeypatch.setattr(paradigm, "run", return_result)
            assert loop.run_once().status == "finished"
        else:
            win.winHandle.dispatch_events.side_effect = OSError("window unavailable")
            with pytest.raises(OSError, match="window unavailable"):
                loop.run_once()
        samples = [json.loads(call.args[0][0]) for call in outlet.push_sample.call_args_list]
        expected = ["session_end"] if action.startswith("cancel") else ["session_start", "session_end"]
        assert [sample["kind"] for sample in samples] == expected
        end = samples[-1]
        assert end["final"] and end["frame_count"] == 0
        assert end["status"] == {"return": "finished", "show_failure": "failed"}.get(action, "aborted")
        assert end["status"] == station.snapshot()["runs"][-1]["status"]
        result = Path(station.snapshot()["data_dir"]) / "result"
        stats = json.loads((result / "summary.json").read_text(encoding="utf-8"))["results"]["lsl_frame"]
        assert stats["session_start_sent"] is ("session_start" in expected)
        assert stats["session_end_status"] == "sent" and stats["error"] is None
        assert stats["enqueued"] == stats["sent"] == len(expected)
        assert stats["frame_count"] == 0
        with (result / "events.csv").open(encoding="utf-8-sig", newline="") as file:
            local = [row for row in csv.DictReader(file) if row["event"] in ("session_start", "session_end")]
        assert [row["event"] for row in local] == expected
        for row, sample in zip(local, samples, strict=True):
            assert row["status"] == sample["status"]
            assert float(row["time_s"]) == sample["events"][-1]["time_s"]
        win.flip.assert_not_called()
    finally:
        station.close()


@pytest.mark.parametrize(
    ("failure", "outcome"),
    [(None, "finished"), (RuntimeError("failed run"), "failed"), (KeyboardInterrupt(), "stopped")],
)
def test_headless_run_publishes_one_final_sample(tmp_path, monkeypatch, failure, outcome):
    import pyglet.canvas

    first_sample = threading.Event()
    outlets = []

    def create(*args, **kwargs):
        outlet = RecordingStateOutlet(*args, **kwargs)
        outlet.first_sample = first_sample
        outlets.append(outlet)
        return outlet

    monkeypatch.setattr(lsl_state, "LslStatePublisher", partial(LslStatePublisher, outlet_factory=create))
    secondary = SimpleNamespace(
        width=1280, height=720, get_mode=lambda: SimpleNamespace(width=2560, height=1440),
    )
    monkeypatch.setattr(window, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        pyglet.canvas, "get_display",
        lambda: SimpleNamespace(get_screens=lambda: [object(), secondary]),
    )
    station, loop = make_app(tmp_path, ScoreParadigm(first_sample, failure))
    try:
        previous = None
        for _ in range(2):
            first_sample.clear()
            run_id = station.start({"values": {"fullscreen": False, "screen": 1}}, manual=False)["run_id"]
            if failure is None:
                assert loop.run_once().status == "finished"
            else:
                with pytest.raises(type(failure)):
                    loop.run_once()
            outlet = outlets[-1]
            samples = outlet.samples
            assert outlet.source_id == f"bcimi-state-{run_id}"
            assert outlet.source_id != previous
            previous = outlet.source_id
            assert outlet.metadata["schema"] == "bcimi.state/3"
            assert outlet.metadata["session"]["run_id"] == run_id
            assert outlet.metadata["screen_resolution"] == {"width_px": 2560, "height_px": 1440}
            assert outlet.closed.is_set()
            assert len(samples) >= 2 and not any(sample["final"] for sample in samples[:-1])
            assert {sample["run_id"] for sample in samples} == {run_id}
            final = samples[-1]
            assert final["final"] is True and final["status"] == outcome
            assert final["state"]["prompt"] == "a"
            assert final["progress"] == {"round": 1}
            assert final["session_id"] == outlet.metadata["session"]["session_id"]
            if failure is None:
                assert final["metrics"] == {"score": 0}
                assert final["last_trial"] == {"trial_index": 1, "score": 0}
            else:
                assert type(failure).__name__ in final["error"]
            assert [run["status"] for run in station.snapshot()["runs"]] == [outcome] * len(outlets)
    finally:
        station.close()


def test_close_during_outlet_creation_rejects_handoff(tmp_path, monkeypatch):
    opening, release = threading.Event(), threading.Event()
    outlets = []

    def create(*args, **kwargs):
        opening.set()
        assert release.wait(5)
        outlets.append(RecordingStateOutlet(*args, **kwargs))
        return outlets[-1]

    monkeypatch.setattr(lsl_state, "LslStatePublisher", partial(LslStatePublisher, outlet_factory=create))
    paradigm = ScoreParadigm(threading.Event())
    station, loop = make_app(tmp_path, paradigm)
    run_id = station.start({}, manual=False)["run_id"]
    task = threading.Thread(target=loop.run_once)
    task.start()
    try:
        assert opening.wait(5)
        assert station.snapshot()["lsl"]["opening"]
        station.close()
        station.close()
        assert station.snapshot()["status"] == "stopping"
        release.set()
        assert station.controller.wait_closed(5)
        assert len(outlets) == 1 and outlets[0].closed.is_set()
        assert outlets[0].samples == []
        assert not paradigm.entered
        snapshot = station.snapshot()
        assert snapshot["run_id"] == run_id and snapshot["runs"][0]["status"] == "aborted"
        with open(f'{snapshot["data_dir"]}/result/events.csv', encoding="utf-8-sig", newline="") as handle:
            assert [row["event"] for row in csv.DictReader(handle)] == [
                "session_locked", "aborted_before_paradigm", "session_end",
            ]
    finally:
        release.set()
        station.close()
        task.join(5)
