"""Faults on the final scoring frame must not erase an already scored trial."""

import csv
import json
import os
from unittest.mock import Mock

import pytest

from conftest import begin_run, current_view, finish_run, make_resolved, make_station
from bci_mi_paradigm.core.monitor import NullMonitor
from bci_mi_paradigm.errors import ReportedError
from bci_mi_paradigm.paradigms.center_out import runner as center
from bci_mi_paradigm.paradigms.web_grid import runner as grid
from bci_mi_paradigm.recording.lsl_cursor import LslCursorPublisher
from bci_mi_paradigm.recording.recorder import SessionRecorder
from bci_mi_paradigm.reward.sink import DeliveryReport, DeliveryStatus, DryRunRewardBackend


class DelayedReward(DryRunRewardBackend):
    """The last request is settled only during shutdown."""

    requests = 0
    ready = False

    def deliver(self, transport):
        self.requests += 1
        return DeliveryStatus.QUEUED

    def close(self):
        self.ready = True

    def poll(self):
        if self.ready and self.requests:
            self.ready = False
            return [DeliveryReport(
                status=DeliveryStatus.DISPATCHED, device_id=self.device_id, reward_id=1,
            )]
        return []


def scoring_frame(name, resolved, view, recorder, cursor, backend):
    """Run the real scoring, reporting and cleanup paths without a display."""
    config = resolved.config
    if name == "web_grid":
        app = object.__new__(grid.WebGridApp)
        geometry = grid.grid_layout(config, 800, 600)
        app.engine = grid.SessionEngine(config, geometry)
        xy = app.engine.begin(1.0).centre_px
        app._pending_target_onset = False
        app._lsl_clock_start = None
        reporter = grid.Reporter
    else:
        app = object.__new__(center.CenterOutApp)
        geometry = center.center_out_field(config, 800, 600)
        app.engine = center.SessionEngine(config, geometry)
        xy = app.engine.begin(1.0).target.centre_px
        assert app.engine.update(1.05, 0.0, 0.0).armed
        app.engine.retime_armed(1.06)
        app._pending_cue = app._pending_armed = False
        reporter = center.Reporter

    app.cfg, app.monitor, app.rec = config, view, recorder
    app.reporter = reporter(config, geometry, recorder, view, reward_backend=backend, cursor_stream=cursor)
    app.session = app.reporter.session
    app.block = 1
    app._block_stats, app._block_results = [], []
    app._block_closed = app._closed = app._owns_window = False
    app.input = Mock()
    app.input.read.return_value = (*xy, [1])
    app.win = Mock()
    app.renderer = Mock()
    app._loop = lambda: app._run_frame(1.2)
    return app


@pytest.mark.parametrize("name", ["web_grid", "center_out"])
@pytest.mark.parametrize("fault", ["queue", "mid_block", "drain", "stop", "none"])
def test_scored_trial_survives_session_failures(tmp_path, name, fault, request):
    resolved = make_resolved(
        name, trials=2 if fault == "mid_block" else 1, blocks=1, selection="click", seed=7,
        lsl_state=True, reward="test", reward_magnitude=50.0,
    )
    station = make_station(base=resolved)
    request.addfinalizer(station.close)
    run_id = begin_run(station, resolved)
    view = current_view(station)
    state = Mock(sent=0, consumers=0, error=None)
    cursor = Mock(stream_name="BcimiCursor", sent=0, consumers=0, error=None)
    cursor.finish.return_value = {"sent": 1, "enqueued": 1}
    cursor.statistics.return_value = {"sent": 0, "enqueued": 1}
    if fault in ("queue", "mid_block"):
        cursor.frame.side_effect = BufferError("queue full")
    elif fault == "drain":
        cursor.finish.side_effect = TimeoutError("drain timeout")
    elif fault == "stop":
        cursor.finish.side_effect = lambda: station.stop(run_id) and {"sent": 1}

    view.session_locked("test", str(tmp_path))
    assert view.streams_opened(state, cursor) and view.enter()
    view.update(state={"phase": "run"})
    backend = DelayedReward()
    with SessionRecorder(
        resolved.config, directory=tmp_path, session_id="test",
        trial_fields=resolved.paradigm.trial_fields,
    ) as rec:
        app = scoring_frame(name, resolved, view, rec, cursor, backend)
        if fault in ("queue", "mid_block", "drain"):
            with pytest.raises((BufferError, TimeoutError), match="queue full|drain timeout"):
                app.run()
        else:
            app.run()
        app.close()
        cursor.finish.assert_called_once()

    with rec.trials_path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 1
    summary = json.loads(rec.summary_path.read_text(encoding="utf-8"))["results"]
    assert summary["hits"] == summary["attempts"] == len(rows)
    assert summary["recording"] == {"trials_written": 1, "trials_complete": True}
    assert summary["blocks_completed"] == int(fault != "mid_block")
    if fault != "mid_block":
        assert summary["blocks"][0]["session_end"] == pytest.approx(1.2)
    status = {"none": "finished", "stop": "aborted"}.get(fault, "failed")
    state.close.assert_called_once()
    final = state.close.call_args.args[0]
    assert summary["status"] == final["status"] == station.snapshot()["outcome"] == status
    assert final["last_trial"]["trial"] == 1 and final["state"]["phase"] == "done"
    assert backend.requests == (0 if fault in ("queue", "mid_block") else 1)
    assert final["metrics"]["reward_dispatched"] == summary["reward"]["dispatched"] == backend.requests
    if status == "failed":
        assert summary["error"] == final["error"]
        assert summary["lsl_cursor"]["error"]
    with rec.events_path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    events = [row["event"] for row in rows]
    if name == "web_grid":
        assert events.count("trial_end") == 1 and rows[events.index("trial_end")]["outcome"] == "hit"
        assert events.count("session_end") == 1 and events[-1] == "session_end"
        assert rows[-1]["status"] == status
    else:
        assert events.count("hit") == 1
        assert events.count("run_failed") == int(status == "failed")
        assert events[-1] == {"finished": "run_end", "aborted": "abort", "failed": "run_failed"}[status]


@pytest.mark.parametrize("name", ["web_grid", "center_out"])
@pytest.mark.parametrize("fault", [
    "summary", "before_row", "partial_row", "after_row", "publish", "publish_always", "both",
])
def test_result_publication_failure(tmp_path, name, fault, monkeypatch, request):
    resolved = make_resolved(
        name, trials=1, blocks=1, selection="click", seed=7, reward="off", lsl_state=True,
    )
    station = make_station(base=resolved)
    request.addfinalizer(station.close)
    run_id = begin_run(station, resolved)
    view = current_view(station)
    state = Mock(sent=0, consumers=0, error=None)
    cursor = Mock(stream_name="BcimiCursor", sent=0, consumers=0, error=None)
    cursor.finish.return_value = {"sent": 1, "enqueued": 1}
    view.session_locked("test", str(tmp_path))
    assert view.streams_opened(state, cursor) and view.enter()
    failure = OSError(f"{fault} injection")
    replace = os.replace
    writerow = csv.DictWriter.writerow
    dump = json.dump
    attempts = []

    def write_event(writer, row):
        if row.get("event") == "run_end" or (row.get("event") == "session_end" and row["status"] == "finished"):
            if fault == "before_row":
                raise failure
            if fault == "partial_row":
                # Simulate a short write leaving an unterminated CSV row.
                with next(tmp_path.glob(".result-*/events.csv")).open("ab") as file:
                    file.write(b'partial,"run_end')
                raise failure
            if fault in ("after_row", "both"):
                writerow(writer, row)
                raise failure
        return writerow(writer, row)

    def write_summary(payload, handle, **kwargs):
        attempts.append(payload["results"]["status"])
        if fault == "summary" and len(attempts) == 1:
            raise failure
        return dump(payload, handle, **kwargs)

    def publish(source, target):
        assert not target.exists()
        if fault == "publish_always" or (fault == "publish" and len(attempts) == 1):
            raise failure
        if fault == "both":
            raise PermissionError("secondary failure")
        return replace(source, target)

    with SessionRecorder(
        resolved.config, directory=tmp_path, session_id="test",
        trial_fields=resolved.paradigm.trial_fields,
    ) as rec:
        app = scoring_frame(name, resolved, view, rec, cursor, None)
        with monkeypatch.context() as patch:
            patch.setattr(csv.DictWriter, "writerow", write_event)
            patch.setattr(json, "dump", write_summary)
            patch.setattr(os, "replace", publish)
            with pytest.raises(OSError) as raised:
                app.run()
        assert raised.value is failure
        app.close()
    assert attempts == ["finished", "failed"]
    error = f"OSError: {failure}"
    finish_run(station, run_id, "failed", error=error)
    history = station.snapshot()["runs"][-1]
    state.close.assert_called_once()
    cursor.finish.assert_called_once()
    final = state.close.call_args.args[0]
    assert history["status"] == final["status"] == app.summary["status"] == "failed"
    assert history["error"] == final["error"] == app.summary["error"] == error
    assert final["last_trial"]["trial"] == 1
    assert app.summary["recording"] == {"trials_written": 1, "trials_complete": True}
    with rec.trials_path.open(encoding="utf-8-sig", newline="") as file:
        trial, = csv.DictReader(file)
        assert trial["outcome"] == "hit"

    assert not list(tmp_path.glob(".result-*"))
    with rec.events_path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    events = [row["event"] for row in rows]
    assert events.count("trial_end" if name == "web_grid" else "hit") == 1 and "run_end" not in events
    if fault in ("publish_always", "both"):
        assert not rec.result_dir.exists()
        assert rec.events_path == tmp_path / "events.inprogress.csv"
        assert events[-1] == "block_end"
    else:
        terminal = "session_end" if name == "web_grid" else "run_failed"
        assert events[-1] == terminal and events.count(terminal) == 1
        if name == "web_grid":
            assert rows[-1]["status"] == "failed" and json.loads(rows[-1]["detail"])["error"] == error
        result = json.loads(rec.summary_path.read_text(encoding="utf-8"))["results"]
        assert result["status"] == "failed" and result["error"] == error
        assert result["hits"] == result["attempts"] == 1


@pytest.mark.parametrize("name", ["web_grid", "center_out"])
def test_worker_send_error_keeps_trial_and_local_counters(tmp_path, name):
    resolved = make_resolved(
        name, trials=1, blocks=1, selection="click", seed=7,
        lsl_state=True, reward="test", reward_magnitude=50.0,
    )
    outlet = Mock()
    outlet.consumers.return_value = 0
    outlet.push.side_effect = OSError("broken outlet")
    cursor = LslCursorPublisher(
        {"session": {"run_id": "test"}}, lambda: 0.0, outlet_factory=lambda *_: outlet,
    )
    with SessionRecorder(
        resolved.config, directory=tmp_path, session_id="test",
        trial_fields=resolved.paradigm.trial_fields,
    ) as rec:
        app = scoring_frame(name, resolved, NullMonitor(), rec, cursor, DelayedReward())
        with pytest.raises(RuntimeError, match="broken outlet"):
            with cursor:
                app.run()
                pytest.fail("the runner should have surfaced the send failure")
    outlet.close.assert_called_once()
    summary = json.loads(rec.summary_path.read_text(encoding="utf-8"))["results"]
    assert summary["status"] == "failed"
    assert summary["recording"] == {"trials_written": 1, "trials_complete": True}
    stats = summary["lsl_cursor"]
    assert stats["sent"] == 0 and stats["enqueued"] == 1
    assert "broken outlet" in stats["error"]
    with rec.events_path.open(encoding="utf-8-sig", newline="") as file:
        events = [row["event"] for row in csv.DictReader(file)]
    assert events[-2:] == ["lsl_cursor_failed", "session_end" if name == "web_grid" else "run_failed"]


@pytest.mark.parametrize("name", ["web_grid", "center_out"])
@pytest.mark.parametrize("strict", [False, True])
def test_last_reward_failure_is_settled_before_seal(tmp_path, name, strict):
    class ShutdownFailure(DelayedReward):
        def poll(self):
            if super().poll():
                return [DeliveryReport(DeliveryStatus.ERROR, "test", "lost reward", reward_id=1)]
            return []

    resolved = make_resolved(name, trials=1, blocks=1, selection="click", reward="test",
                             stop_on_reward_error=strict)
    with SessionRecorder(resolved.config, directory=tmp_path, session_id="test",
                         trial_fields=resolved.paradigm.trial_fields) as rec:
        app = scoring_frame(name, resolved, NullMonitor(), rec, None, ShutdownFailure())
        if strict:
            with pytest.raises(ReportedError, match="lost reward"):
                app.run()
        else:
            app.run()
    results = json.loads(rec.summary_path.read_text(encoding="utf-8"))["results"]
    assert results["status"] == ("failed" if strict else "finished")
    assert results["errors"]["total"] == results["reward"]["errors"] == 1
    assert results["errors"]["latest"]["trial"] == 1
    assert bool(results["errors"]["stop_cause"]) == strict
    assert results["recording"]["trials_written"] == 1


def test_missing_local_trial_fails_the_run(tmp_path, monkeypatch):
    resolved = make_resolved("web_grid", trials=1, blocks=1, selection="click", seed=7, reward="off")
    with SessionRecorder(
        resolved.config, directory=tmp_path, session_id="test",
        trial_fields=resolved.paradigm.trial_fields,
    ) as rec:
        monkeypatch.setattr(rec, "trial", lambda row: None)
        app = scoring_frame("web_grid", resolved, NullMonitor(), rec, None, None)
        with pytest.raises(RuntimeError, match="recorded 0 of 1 trials"):
            app.run()
    summary = json.loads(rec.summary_path.read_text(encoding="utf-8"))["results"]
    assert summary["status"] == "failed"
    assert summary["recording"] == {"trials_written": 0, "trials_complete": False}
