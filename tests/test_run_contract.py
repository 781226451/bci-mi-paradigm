"""Exercise the same application lifecycle with different paradigm-owned data."""

from __future__ import annotations

from copy import deepcopy
import csv
from dataclasses import dataclass
import json
import os
from pathlib import Path
import threading

import pytest

from bci_mi_paradigm.app.families import build_device_families
from bci_mi_paradigm.app.run_loop import RunLoop
from bci_mi_paradigm.app.run_state import validate_value
from bci_mi_paradigm.app.session import start_session
from bci_mi_paradigm.app.station import Station
from bci_mi_paradigm.core.config_resolve import Layer, resolve
from bci_mi_paradigm.core.paradigm import ExperimentResult
from bci_mi_paradigm.paradigms import get_paradigm
from bci_mi_paradigm.velocity_inputs.router import InputReader
from conftest import make_resolved


class StrictMonitor:
    """Check every submitted value and retained nested object."""

    def __init__(self, view):
        self.view = view
        self.previous = []

    def __getattr__(self, name):
        return getattr(self.view, name)

    def _check(self, value):
        self.check_retained_values()
        validate_value(value)
        self.previous.append((value, deepcopy(value)))

    def check_retained_values(self):
        assert all(value == original for value, original in self.previous)

    def update(self, **fields):
        self._check({key: dict(value) if value is not None else None for key, value in fields.items()})
        return self.view.update(**fields)

    def add_trial(self, row, **fields):
        self._check((dict(row), {key: dict(value) if value is not None else None for key, value in fields.items()}))
        return self.view.add_trial(row, **fields)

    def set_blocks(self, blocks):
        self._check(list(blocks))
        return self.view.set_blocks(blocks)

    def complete(self, row=None, **fields):
        self._check((dict(row) if row is not None else None, {
            key: dict(value) if isinstance(value, dict) else value for key, value in fields.items()
        }))
        return self.view.complete(row, **fields)


@dataclass
class MinimalParadigm:
    name: str
    entered: threading.Event
    release: threading.Event
    config_class = get_paradigm("web_grid").config_class
    title = "Contract test"
    trial_fields = ("trial_index", "score", "category")

    def progress(self, config):
        return {}

    def describe(self, config):
        return self.name

    def run(self, config, recorder, monitor):
        self.entered.set()
        assert self.release.wait(5)
        if monitor.stop_requested:
            return ExperimentResult(status="aborted")
        if self.name == "timed":
            monitor.update(state={"phase": "holding"}, progress={"elapsed_s": 1, "remaining_s": 2})
            monitor.complete(state={"phase": "resting"})
            return ExperimentResult(duration_s=3)
        row = {"trial_index": 1, "score": 0}
        if self.name == "custom":
            row["category"] = "neutral"
            monitor.update(state={"stimulus": {"color": "green"}})
        recorder.trial(row)
        monitor.complete(row, metrics={"score": 0})
        return ExperimentResult(metrics={"score": 0})


def execute(station):
    def run(resolved, view):
        monitor = StrictMonitor(view)
        result = start_session(resolved, monitor, families=station.families)
        monitor.check_retained_values()
        return result
    return RunLoop(station.controller, run).run_once()


@pytest.mark.parametrize("name", ["timed", "score", "custom"])
def test_minimal_paradigm_collects_its_own_metrics(tmp_path, name, state_outlets):
    ready = threading.Event()
    release = threading.Event()
    release.set()
    paradigm = MinimalParadigm(name, ready, release)
    families = build_device_families()
    resolved = resolve(paradigm, families, [
        Layer("cli", {"output_dir": str(tmp_path), "lsl_state": True}, "test"),
    ])
    station = Station(base=resolved, families=families)
    try:
        run_id = station.start({}, manual=False)["run_id"]
        result = execute(station)
        assert result.status == "finished"
        snapshot = station.snapshot()
        assert snapshot["run_id"] == run_id
        assert snapshot["status"] == "idle"
        assert snapshot["plan"] == snapshot["runs"][0]["plan"] == {}
        assert snapshot["blocks"] == []
        assert snapshot["metrics"] == snapshot["runs"][0]["metrics"]
        directory = Path(snapshot["data_dir"]) / "result"
        summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))["results"]
        assert summary["status"] == "finished" and summary["metrics"] == result.metrics
        with (directory / "events.csv").open(encoding="utf-8-sig", newline="") as file:
            terminal = list(csv.DictReader(file))[-1]
            assert terminal["event"] == "session_end" and terminal["status"] == "finished"
        outlet, = state_outlets
        assert outlet.closed.is_set()
        final = outlet.samples[-1]
        assert final["final"] and final["run_id"] == run_id
        for namespace in ("state", "progress", "metrics"):
            assert final[namespace] == snapshot[namespace]
        if name == "timed":
            assert snapshot["trials"] == []
            assert "last_trial" not in final
            assert snapshot["state"] == {"phase": "resting"}
            assert snapshot["progress"]["remaining_s"] == 2
            assert snapshot["runs"][0]["duration_s"] == 3
        else:
            assert snapshot["trials"][0]["score"] == 0
            assert final["last_trial"] == snapshot["trials"][0]
            assert snapshot["metrics"] == {"score": 0}
            assert json.dumps(snapshot, allow_nan=False)
        filename, contents = station.session_config_file(run_id)
        assert filename == "session-config.toml" and contents
    finally:
        station.close()


def test_early_completion_waits_for_local_result(tmp_path, state_outlets, monkeypatch):
    release = threading.Event()
    release.set()
    paradigm = MinimalParadigm("score", threading.Event(), release)
    families = build_device_families()
    resolved = resolve(paradigm, families, [
        Layer("cli", {"output_dir": str(tmp_path), "lsl_state": True}, "test"),
    ])
    station = Station(base=resolved, families=families)
    replace = os.replace
    attempts = []

    def fail_first_result(source, target):
        if Path(target).name == "result":
            assert station.snapshot()["outcome"] is None
            assert not state_outlets[0].closed.is_set()
            attempts.append(Path(target))
            if len(attempts) == 1:
                raise PermissionError("result unavailable")
        return replace(source, target)

    try:
        monkeypatch.setattr(os, "replace", fail_first_result)
        station.start({}, manual=False)
        with pytest.raises(PermissionError, match="result unavailable"):
            execute(station)
        assert len(attempts) == 2
        result = json.loads((attempts[-1] / "summary.json").read_text(encoding="utf-8"))["results"]
        final = state_outlets[0].samples[-1]
        assert final["final"] and final["last_trial"]["trial_index"] == 1
        assert final["status"] == station.snapshot()["runs"][-1]["status"] == result["status"] == "failed"
    finally:
        station.close()


@pytest.mark.parametrize("name", ["web_grid", "center_out"])
def test_builtin_demo_passes_strict_monitor(tmp_path, monkeypatch, name, state_outlets):
    from functools import partial

    from bci_mi_paradigm.recording import lsl_frame
    from conftest import RecordingStateOutlet

    class FrameOutlet(RecordingStateOutlet):
        def push(self, timestamp, sample):
            when = sample["flip_s"] if sample["kind"] == "frame" else sample["events"][-1]["time_s"]
            assert timestamp == when + self.offset_s
            super().push(sample)

    def create_frame(metadata, offset_s, source_id, *, stream_name):
        outlet = FrameOutlet(stream_name, metadata, source_id=source_id)
        outlet.offset_s = offset_s
        state_outlets.append(outlet)
        return outlet

    monkeypatch.setattr(lsl_frame, "LslFramePublisher", partial(lsl_frame.LslFramePublisher, outlet_factory=create_frame))
    original = InputReader.start_requested
    monkeypatch.setattr(InputReader, "start_requested", lambda self, now, keys: original(self, now, ["space"]))
    resolved = make_resolved(
        name, input="demo", reward="off", fullscreen=False, trials=1, blocks=1,
        countdown_seconds=0, iti=0, auto_exit=True, output_dir=str(tmp_path),
        lsl_state=True,
    )
    station = Station(base=resolved, families=build_device_families())
    try:
        station.start({}, manual=False)
        result = execute(station)
        snapshot = station.snapshot()
        assert result.status == "finished"
        assert len(snapshot["trials"]) == 1
        assert snapshot["trials"][0]["outcome"] == "hit"
        assert snapshot["metrics"]["hits"] == 1
        assert snapshot["runs"][0]["metrics"] == result.metrics
        outlet, = state_outlets
        assert outlet.closed.is_set()
        *periodic, final = outlet.samples
        assert all(not sample["final"] for sample in periodic)
        targets = [sample["state"]["target"] for sample in periodic if sample["state"].get("target")]
        assert targets and all(type(target["index"]) is int for target in targets)
        assert final["final"]
        if name == "web_grid":
            assert final["schema"] == "bcimi.frame/2"
            assert periodic[0]["kind"] == "session_start"
            assert periodic[-1]["state"]["phase"] == "done"
            assert final["kind"] == "session_end" and final["status"] == "finished"
            assert final["frame_count"] == len(periodic) - 1
            summary = Path(snapshot["data_dir"]) / "result" / "summary.json"
            stats = json.loads(summary.read_text(encoding="utf-8"))["results"]["lsl_frame"]
            assert stats["enqueued"] == stats["sent"] == len(outlet.samples)
            assert stats["session_start_sent"] and stats["session_end_status"] == "sent"
            events = [event for frame in outlet.samples for event in frame["events"]]
            assert [event["event"] for event in events] == [
                "session_start", "block_start", "trial_start", "trial_end", "block_end", "session_end",
            ]
            assert final["events"] == events[-2:]
            last = {key: events[3][key] for key in (
                "block", "trial", "cell", "outcome", "reason", "rt", "end_position", "misclicks", "path_efficiency",
                "time_s",
            )}
            last["offset_s"] = last.pop("time_s")
            with (Path(snapshot["data_dir"]) / "result" / "events.csv").open(
                encoding="utf-8-sig", newline="",
            ) as file:
                names = {event["event"] for event in events}
                local = [row for row in csv.DictReader(file) if row["event"] in names]
            assert [row["event"] for row in local] == [event["event"] for event in events]
            for row, event in zip(local, events, strict=True):
                assert float(row["time_s"]) == event["time_s"]
                for key in ("trial", "block", "cell", "outcome", "status", "reason", "misclicks"):
                    assert row[key] == str(event.get(key, ""))
                if "end_position" in event:
                    assert json.loads(row["end_position"]) == event["end_position"]
        else:
            assert all(sample["state"].get("phase") != "done" for sample in periodic)
            assert final["schema"] == "bcimi.state/3"
            last = final["last_trial"]
        assert final["state"]["phase"] == "done"
        assert final["progress"]["trials_done"] == last["trial"] == 1
        assert type(final["metrics"]["hits"]) is int and final["metrics"]["hits"] == 1
        assert last == snapshot["trials"][0]
        directory = Path(snapshot["data_dir"])
        with (directory / "trials.csv").open(encoding="utf-8-sig", newline="") as file:
            trial, = csv.DictReader(file)
        assert trial["outcome"] == last["outcome"]
        summary = json.loads((directory / "result" / "summary.json").read_text(encoding="utf-8"))["results"]
        assert summary["hits"] == final["metrics"]["hits"]
        if name == "center_out":
            assert all(type(target["angle_deg"]) is float for target in targets)
            assert result.metrics["mean_rt_s"] is not None
            assert result.metrics["mean_path_efficiency"] is not None
        else:
            assert all(type(target["row"]) is int for target in targets)
            assert result.metrics["bps"] > 0
    finally:
        station.close()


def test_strict_monitor_rejects_invalid_and_mutated_data():
    from bci_mi_paradigm.core.monitor import NullMonitor

    monitor = StrictMonitor(NullMonitor())
    with pytest.raises(TypeError):
        monitor.update(state={"value": object()})
    nested = [1]
    monitor.update(state={"value": nested})
    nested.append(2)
    with pytest.raises(AssertionError):
        monitor.update(state={"phase": "done"})

def test_duration_only_paradigm_can_be_stopped(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    families = build_device_families()
    resolved = resolve(
        MinimalParadigm("timed", entered, release), families,
        [Layer("cli", {"output_dir": str(tmp_path)}, "test")],
    )
    station = Station(base=resolved, families=families)
    try:
        run_id = station.start({}, manual=False)["run_id"]

        def stop_when_running():
            assert entered.wait(5)
            station.stop(run_id)
            release.set()

        operator = threading.Thread(target=stop_when_running)
        operator.start()
        try:
            assert execute(station).status == "aborted"
            state = station.snapshot()
            assert state["trials"] == state["blocks"] == []
            assert state["runs"][0]["status"] == "aborted"
        finally:
            release.set()
            operator.join(5)
    finally:
        station.close()
