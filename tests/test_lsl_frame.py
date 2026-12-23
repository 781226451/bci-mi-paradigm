"""Exercise Web Grid scoring, session boundaries and LSL frame publication."""

import csv
import json
import threading
from unittest.mock import Mock

import pytest

from bci_mi_paradigm.core.monitor import NullMonitor
from bci_mi_paradigm.paradigms.web_grid import runner as grid
from bci_mi_paradigm.recording import recorder
from bci_mi_paradigm.recording.lsl_frame import LslFramePublisher
from conftest import begin_run, current_view, make_resolved, make_station
from test_session_coordinator import DelayedReward, scoring_frame


def scoring_app(outlet, *, trials=1, blocks=1):
    resolved = make_resolved(
        "web_grid", trials=trials, blocks=blocks, selection="click", seed=7,
        lsl_state=True, reward="test", reward_magnitude=50.,
    )
    outlet.consumers.return_value = 0
    publisher = LslFramePublisher(
        {"session": {"run_id": "test"}}, lambda: 0.,
        # The panel snapshot can still contain the target from the scoring trial.
        snapshot=lambda: {"state": {"target": {"index": 1}}, "progress": {}, "metrics": {}},
        outlet_factory=lambda *args, **kwargs: outlet,
    )
    backend = DelayedReward()
    app = scoring_frame("web_grid", resolved, NullMonitor(), None, publisher, backend)
    app._publish_frames = True
    app.state = "run"
    app.win.flip.return_value = 1.22
    app.input.cursor_px = app.engine.target.centre_px
    return app, publisher, backend


@pytest.mark.parametrize(("trials", "blocks", "phase"), [(2, 1, "iti"), (1, 2, "rest"), (1, 1, "done")])
def test_trial_end_reaches_outlet_before_reward(trials, blocks, phase):
    outlet = Mock()
    app, publisher, backend = scoring_app(outlet, trials=trials, blocks=blocks)
    reward = app.session.reward_trial

    def check_reward(now, trial, *, block):
        assert publisher.sent == 1
        assert app.win.flip.call_count == 1
        stamp, frame = outlet.push.call_args.args
        assert stamp == 1.22 + publisher.offset_s
        assert frame["state"]["phase"] == phase
        assert frame["state"]["target"] is None
        event, = frame["events"]
        assert event["event"] == "trial_end" and event["time_s"] == now == 1.2
        assert event["trial"] == trial.index and event["cell"] == trial.cell.label
        assert frame["cursor_samples"] == [(now + publisher.offset_s, *app.input.cursor_px)]
        return reward(now, trial, block=block)

    app.session.reward_trial = check_reward
    with publisher:
        app.run()
    assert backend.requests == 1
    outlet.push.assert_called_once()


def test_reward_failure_cannot_lose_final_trial_end():
    outlet = Mock()
    app, publisher, _ = scoring_app(outlet)
    app.session.reward_trial = Mock(side_effect=OSError("reward journal failed"))
    with publisher, pytest.raises(OSError, match="reward journal failed"):
        app.run()
    assert app.summary["status"] == "failed"
    assert app.summary["lsl_frame"]["sent"] == 1
    outlet.push.assert_called_once()
    assert outlet.push.call_args.args[1]["events"][0]["event"] == "trial_end"


def test_failed_trial_end_push_prevents_reward():
    outlet = Mock()
    outlet.push.side_effect = OSError("outlet failed")
    app, publisher, backend = scoring_app(outlet)
    publisher._error_sink = app.session.errors.handler.queue
    with pytest.raises(RuntimeError, match="outlet failed"), publisher:
        app.run()
    assert backend.requests == 0
    assert app.summary["hits"] == 1 and app.summary["status"] == "failed"
    assert "outlet failed" in app.summary["lsl_frame"]["error"]
    assert app.summary["errors"]["total"] == 1
    fault = app.summary["errors"]["stop_cause"]
    assert (fault["frame_index"], fault["block"], fault["trial"]) == (0, 1, 1)


def test_ordinary_frame_does_not_wait_for_outlet(monkeypatch):
    outlet = Mock()
    app, publisher, backend = scoring_app(outlet)
    started, release = threading.Event(), threading.Event()

    def blocked_push(*args):
        started.set()
        assert release.wait(5)

    outlet.push.side_effect = blocked_push
    monkeypatch.setattr("bci_mi_paradigm.recording.lsl_cursor.PUSH_TIMEOUT_S", 0.05)
    with publisher:
        try:
            app.input.read.return_value = (*app.input.cursor_px, [])
            app.win.flip.side_effect = [1.12, 1.22]
            app._run_frame(1.1)
            assert started.wait(2)
            app.input.read.return_value = (*app.input.cursor_px, [1])
            with pytest.raises(TimeoutError, match="Timed out sending BcimiFrame sample 2"):
                app._run_frame(1.2)
            assert backend.requests == 0
            assert publisher.statistics()["frame_count"] == 2
        finally:
            release.set()
            app.close()


@pytest.mark.parametrize(("action", "status"), [
    ("escape", "aborted"), ("panel", "aborted"), ("close", "aborted"),
    ("interrupt", "stopped"), ("reward_failure", "failed"), ("complete", "finished"),
])
def test_session_end_on_exit(action, status, tmp_path, request, monkeypatch):
    resolved = make_resolved(
        "web_grid", trials=1, blocks=1, selection="click", seed=7,
        lsl_state=True, reward="test", reward_magnitude=50.,
    )
    station = make_station(base=resolved)
    request.addfinalizer(station.close)
    run_id = begin_run(station, resolved)
    view = current_view(station)
    view.session_locked("test", str(tmp_path))
    outlet = Mock()
    outlet.consumers.return_value = 0
    clock = iter([0., 0.5, 1.4])
    with LslFramePublisher(
        {"session": {"run_id": run_id}}, lambda: next(clock), snapshot=view.lsl_snapshot,
        outlet_factory=lambda *args, **kwargs: outlet,
    ) as publisher:
        assert view.streams_opened(None, publisher) and view.enter()
        app = scoring_frame("web_grid", resolved, view, None, publisher, DelayedReward())
        app.state = "run"
        app._publish_frames = app._pending_target_onset = True
        app.win.flip.side_effect = [1., 1.22]
        app.input.cursor_px = app.engine.target.centre_px
        app._run_frame(.99)
        if action in ("escape", "panel", "close", "interrupt"):
            del app._loop  # Exercise the real stop checks with a simulated display.
            app._exit = False
            app._publish_panel = Mock()
            keys = Mock(return_value=["escape"] if action == "escape" else [])
            monkeypatch.setattr(grid.event, "getKeys", keys)
            if action == "panel":
                station.stop(run_id)
            elif action == "close":
                station.close()
            elif action == "interrupt":
                keys.side_effect = KeyboardInterrupt()
        if action == "reward_failure":
            app.session.reward_trial = Mock(side_effect=OSError("reward journal failed"))
            with pytest.raises(OSError, match="reward journal failed"):
                app.run()
        elif action == "interrupt":
            with pytest.raises(KeyboardInterrupt):
                app.run()
        else:
            app.run()
        assert app.summary["status"] == status
        view.seal("aborted")  # Startup cleanup and end-screen exits cannot send a second end.

    samples = [call.args[1] for call in outlet.push.call_args_list]
    assert samples[0]["kind"] == "session_start"
    assert [s["kind"] for s in samples[1:-1]] == ["frame"] * app.win.flip.call_count
    assert all(not s["final"] for s in samples[:-1])
    end = samples[-1]
    assert end["kind"] == "session_end" and end["final"]
    assert end["frame_count"] == app.win.flip.call_count
    assert end["status"] == status and end["error"] == app.summary["error"]
    assert end["events"][-1] == {"event": "session_end", "time_s": 1.4, "status": status}
    assert end["events"][-2]["event"] == "block_end"
    assert end["metrics"]["reward_dispatched"] == int(action == "complete")
    trials = [e for sample in samples for e in sample["events"] if e["event"] == "trial_end"]
    assert len(trials) == int(action in ("complete", "reward_failure"))
    if status == "finished":
        assert samples[-2]["metrics"]["reward_dispatched"] == 0
    outlet.close.assert_called_once()


@pytest.mark.parametrize("fault", ["none", "enqueue", "push", "close", "disk"])
def test_final_delivery_precedes_local_result(fault, tmp_path, request, monkeypatch):
    resolved = make_resolved(
        "web_grid", trials=1, blocks=1, selection="click", seed=7,
        lsl_state=True, reward="test", reward_magnitude=50.,
    )
    station = make_station(base=resolved)
    request.addfinalizer(station.close)
    run_id = begin_run(station, resolved)
    view = current_view(station)
    view.session_locked("test", str(tmp_path))
    outlet = Mock()
    outlet.consumers.return_value = 0
    order = []

    def push(timestamp, sample):
        order.append(sample["kind"])
        if sample["final"] and fault == "push":
            raise OSError("terminal push failed")

    def close():
        order.append("close")
        if fault == "close":
            raise OSError("outlet close failed")

    outlet.push.side_effect = push
    outlet.close.side_effect = close
    publish = recorder._publish_directory

    def publish_result(stage, target):
        order.append("publish")
        if fault == "disk" and order.count("publish") == 1:
            raise PermissionError("result unavailable")
        publish(stage, target)

    monkeypatch.setattr(recorder, "_publish_directory", publish_result)
    with recorder.SessionRecorder(
        resolved.config, directory=tmp_path, session_id="test", trial_fields=resolved.paradigm.trial_fields,
    ) as rec, LslFramePublisher(
        {"session": {"run_id": run_id}}, lambda: 0., snapshot=view.lsl_snapshot,
        boundaries=rec.boundaries, outlet_factory=lambda *args, **kwargs: outlet,
    ) as publisher:
        rec.clock = lambda: .5
        assert view.streams_opened(None, publisher) and view.enter()
        rec.behavior_event({**rec.boundaries.event(final=False), "status": "running"})
        rec.clock = lambda: 1.4
        if fault == "enqueue":
            enqueue = publisher._enqueue

            def fail_end(point):
                if point[1]["final"]:
                    raise BufferError("terminal queue full")
                enqueue(point)

            monkeypatch.setattr(publisher, "_enqueue", fail_end)
        app = scoring_frame("web_grid", resolved, view, rec, publisher, DelayedReward())
        publisher._error_sink = app.session.errors.handler.queue
        app._publish_frames = True
        app.state = "run"
        app.win.flip.return_value = 1.22
        app.input.cursor_px = app.engine.target.centre_px
        if fault == "disk":
            with pytest.raises(PermissionError, match="result unavailable"):
                app.run()
        else:
            app.run()
        app.close()
        view.seal("aborted")

    expected = ["session_start", "frame"] + ([] if fault == "enqueue" else ["session_end"])
    assert order == [*expected, "close", "publish"] + (["publish"] if fault == "disk" else [])
    result = json.loads(rec.summary_path.read_text(encoding="utf-8"))["results"]
    assert result["status"] == station.snapshot()["outcome"] == "finished"
    assert result["error"] is None and result["attempts"] == result["hits"] == 1
    assert result["errors"]["stop_cause"] is None
    if fault in ("enqueue", "push", "close"):
        assert result["errors"]["total"] == 1
        assert result["errors"]["latest"]["source"] == "lsl"
    stats = result["lsl_frame"]
    assert stats["session_start_sent"] and stats["frame_count"] == 1
    assert stats["enqueued"] == len(expected)
    assert stats["sent"] == len(expected) - int(fault == "push")
    if fault in ("enqueue", "push"):
        assert stats["session_end_status"] == "failed" and "terminal" in stats["error"]
    elif fault == "close":
        assert stats["session_end_status"] == "sent" and "outlet close failed" in stats["error"]
    else:
        assert stats["session_end_status"] == "sent" and stats["error"] is None
    assert station.snapshot()["lsl"]["error"] == stats["error"]
    if fault == "disk":
        assert "result unavailable" in result["publication_error"]
    with rec.events_path.open(encoding="utf-8-sig", newline="") as file:
        end, = [row for row in csv.DictReader(file) if row["event"] == "session_end"]
    assert end["status"] == result["status"] and float(end["time_s"]) == 1.4
    if fault != "enqueue":
        final = outlet.push.call_args.args[1]
        assert final["status"] == "finished" and final["error"] is None
        assert final["metrics"]["reward_dispatched"] == result["reward"]["dispatched"] == 1


def test_session_end_timeout_freezes_unconfirmed_delivery(monkeypatch):
    outlet = Mock()
    outlet.consumers.return_value = 0
    started, release = threading.Event(), threading.Event()

    def blocked_push(*args):
        started.set()
        assert release.wait(5)

    outlet.push.side_effect = blocked_push
    monkeypatch.setattr("bci_mi_paradigm.recording.lsl_cursor.CLOSE_TIMEOUT_S", 0.05)
    with LslFramePublisher(
        {"session": {"run_id": "blocked"}}, lambda: 1., snapshot=lambda: None,
        outlet_factory=lambda *args, **kwargs: outlet,
    ) as publisher:
        try:
            publisher.session_event({"final": True, "status": "aborted"})
            assert started.wait(2)
            stats = publisher.finish_session()
            assert stats["session_end_status"] == "unknown" and "TimeoutError" in stats["error"]
            assert stats["sent"] == 0 and stats["enqueued"] == 1
        finally:
            release.set()
            publisher._worker.join(timeout=2)
        assert publisher.sent == 1
        assert publisher.finish_session() == stats
    outlet.push.assert_called_once()


def test_flip_to_lsl_frame_stream(monkeypatch, tmp_path, request):
    resolved = make_resolved("web_grid", trials=1, blocks=1, rows=7, cols=7, selection="click",
                             seed=7, reward="off", lsl_state=True)
    station = make_station(base=resolved)
    request.addfinalizer(station.close)
    run_id = begin_run(station, resolved)
    view = current_view(station)
    view.session_locked("test", str(tmp_path))
    outlet = Mock(obj=None)
    outlet.have_consumers.return_value = False
    create = Mock(return_value=outlet)
    monkeypatch.setattr("pylsl.StreamOutlet", create)
    monkeypatch.setattr("pylsl.local_clock", lambda: 100.)
    metadata = {
        "session": {"paradigm": "web_grid", "session_id": "test", "run_id": run_id},
        "condition": {}, "layout": {"left_px": -403, "top_px": 403, "pitch_px": 115, "line_width_px": 1},
    }
    clock = iter([0., 0.5, 1.3])
    with LslFramePublisher(metadata, lambda: next(clock), snapshot=view.lsl_snapshot) as publisher:
        assert view.streams_opened(None, publisher) and view.enter()
        status = station.snapshot()["lsl"]
        assert status["live"] and status["stream"] == "BcimiFrame" and status["cursor"] is None
        app = scoring_frame("web_grid", resolved, view, None, publisher, None)
        app._publish_frames = app._pending_target_onset = True
        app.state = "run"
        app.win.flip.side_effect = [1.0, 1.12, 1.22]
        app.input.cursor_px = (0., 0.)
        app._run_frame(.99)
        app.input.cursor_px = (1.123456789, 2.)
        app.input.read.return_value = (*app.input.cursor_px, [])
        app._run_frame(1.1)
        app.input.cursor_px = app.engine.target.centre_px
        app.input.read.return_value = (*app.input.cursor_px, [1])
        app._run_frame(1.2)
        assert app.summary["lsl_frame"]["frame_count"] == app.win.flip.call_count == 3
        assert app.summary["lsl_frame"]["sent"] == 5  # Three frames and both boundaries.
        app.close()
    info = create.call_args.args[0]
    assert info.type() == "BciMiFrame" and info.nominal_srate() == 0
    assert info.desc().child_value("schema") == "bcimi.frame/2"
    records = [(call.kwargs["timestamp"], json.loads(call.args[0][0]))
               for call in outlet.push_sample.call_args_list]
    assert [t for t, _ in records] == [100.5, 101., 101.12, 101.22, 101.3]
    start, first, mid, end, final = [row for _, row in records]
    assert start["kind"] == "session_start" and start["status"] == "running"
    assert start["events"] == [{"event": "session_start", "time_s": 0.5, "status": "running"}]
    assert final["kind"] == "session_end" and final["status"] == "finished"
    assert final["events"][-1] == {"event": "session_end", "time_s": 1.3, "status": "finished"}
    assert final["frame_count"] == 3 and final["metrics"]["hits"] == 1
    assert [row["final"] for _, row in records] == [False] * 4 + [True]
    assert [row["frame_index"] for row in (first, mid, end)] == [0, 1, 2]
    assert all("flip_s" not in row and "frame_index" not in row and not row["cursor_samples"]
               for row in (start, final))
    assert first["events"][0]["event"] == "trial_start"
    assert mid["events"] == [] and mid["cursor_samples"] == [[101.1, 1.123456789, 2.]]
    assert not end["final"] and end["events"][0]["event"] == "trial_end"
    assert end["events"][0]["time_s"] == 1.2
    assert end["metrics"]["attempts"] == 1
