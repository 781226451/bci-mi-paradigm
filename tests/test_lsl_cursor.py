"""Timing, backpressure, and shutdown of the two-channel cursor stream."""

import threading
from unittest.mock import Mock

import pytest

from bci_mi_paradigm.errors import ErrorHandler, ReportedError, Severity
from bci_mi_paradigm.paradigms.web_grid.session import ClickEvent
from bci_mi_paradigm.recording.lsl_state import LslStatePublisher
from bci_mi_paradigm.recording.lsl import LslCursorOutlet, pylsl
from bci_mi_paradigm.recording.lsl_cursor import LslCursorPublisher


META = {
    "session": {"paradigm": "web_grid", "run_id": "test-run", "session_id": "one"},
    "window": {"width_px": 800, "height_px": 600, "origin": "window_center"},
    "layout": {"pitch_px": 75},
}


def test_cursor_outlet_metadata_and_explicit_timestamp(monkeypatch):
    outlet = Mock()
    factory = Mock(return_value=outlet)
    monkeypatch.setattr("pylsl.StreamOutlet", factory)
    stream = LslCursorOutlet(META, 100.0, "bcimi-cursor-test-run")
    info = factory.call_args.args[0]
    assert (info.name(), info.type()) == ("BcimiCursor", "BciMiCursor")
    assert info.source_id() == "bcimi-cursor-test-run"
    assert info.channel_count() == 2 and info.channel_format() == pylsl.cf_double64
    assert info.nominal_srate() == 0
    desc = info.desc()
    assert desc.child("session").child_value("run_id") == "test-run"
    assert desc.child("window").child_value("origin") == "window_center"
    assert desc.child_value("psychopy_to_lsl_offset_s") == "100.0"
    x = desc.child("channels").child("channel")
    assert x.child_value("label") == "x" and x.next_sibling().child_value("label") == "y"
    assert x.child_value("unit") == "px"
    stream.push(101.125, -2.5, 31.25)
    outlet.push_sample.assert_called_once_with([-2.5, 31.25], timestamp=101.125)


def publisher(outlet, **kwargs):
    return LslCursorPublisher(META, lambda: 4.0, outlet_factory=lambda *_: outlet, **kwargs)


def test_cursor_preserves_subframe_presses_and_drains_final_point(monkeypatch):
    times = iter((103.99, 104.01))
    monkeypatch.setattr("pylsl.local_clock", lambda: next(times))
    owner = threading.get_ident()
    outlet = Mock()
    outlet.consumers.return_value = 0
    calls = []

    def send(t, x, y):
        assert threading.get_ident() != owner
        calls.append((t, x, y))

    outlet.push.side_effect = send
    with publisher(outlet) as stream:
        stream.sample(5.0, (0, 0))
        # A sub-frame press and the later end-of-frame position are distinct.
        press = ClickEvent(5.01, 1.125, -3.25, 1, True, None)
        stream.frame(5.02, 2, -4, [press])
        # A dwell timestamp is calculated between frames, without a new position sample.
        stream.frame(5.04, 2, -4, [ClickEvent(5.03, 2, -4, None, True, None)])
        stream.frame(5.06, 4, -5, [])
        assert stream.finish() == {
            "source_id": "bcimi-cursor-test-run", "sent": 5, "enqueued": 5, "error": None,
            "psychopy_to_lsl_offset_s": 100,
        }
    assert calls == [
        (105, 0, 0), (105.01, 1.125, -3.25), (105.02, 2, -4),
        (105.04, 2, -4), (105.06, 4, -5),
    ]
    outlet.close.assert_called_once()


def test_cursor_tracks_subscribers_before_the_first_frame():
    outlet = Mock()
    connected = threading.Event()
    refreshed = threading.Event()
    owner = threading.get_ident()

    def consumers():
        assert threading.get_ident() != owner
        if not connected.is_set():
            connected.set()
            return 1
        refreshed.set()
        return 1

    outlet.consumers.side_effect = consumers
    with publisher(outlet) as stream:
        assert refreshed.wait(2)
        before_close = stream.consumers
        assert stream.sent == 0
    assert before_close == 1
    assert stream.consumers == 0


def test_cursor_full_queue_is_reported_without_overwriting_pending_data():
    started, release = threading.Event(), threading.Event()
    outlet = Mock()
    outlet.consumers.return_value = 0

    def block(*_):
        started.set()
        assert release.wait(5)

    outlet.push.side_effect = block
    with publisher(outlet, capacity=1) as stream:
        try:
            stream.sample(1, (1, 1))
            assert started.wait(5)
            stream.sample(2, (2, 2))
            with pytest.raises(BufferError, match="queue full"):
                stream.sample(3, (3, 3))
        finally:
            release.set()
    assert [c.args[1:] for c in outlet.push.call_args_list] == [(1, 1), (2, 2)]
    outlet.close.assert_called_once()


def test_worker_and_flush_share_one_error_identity():
    handler = ErrorHandler()
    outlet = Mock()
    outlet.consumers.return_value = 0
    outlet.push.side_effect = OSError("broken")
    with pytest.raises(ReportedError) as caught:
        with LslCursorPublisher(META, lambda: 1.25, outlet_factory=lambda *_: outlet,
                                error_sink=handler.queue) as stream:
            stream.sample(1, (1, 1))
            stream.flush()
    pending, decision = handler.next_pending()
    assert pending.event is caught.value.event
    assert pending.event.time_s == 1.25 and pending.event.code == "send_failed"
    assert decision.stop_session and handler.handle(caught.value.event) is None
    handler.acknowledge(pending)
    assert handler.summary()["total"] == 1


def test_state_stream_recovers_from_a_transient_warning(monkeypatch):
    handler = ErrorHandler()
    stream = LslStatePublisher(lambda: {}, "test", 10, error_sink=handler.queue)
    monkeypatch.setattr(stream._closing, "wait", lambda *_: None)
    outlet = Mock(sent=1)
    outlet.push.side_effect = [OSError("temporary"), None]
    stream._tick(outlet)
    pending, decision = handler.next_pending()
    assert pending.event.severity is Severity.WARNING and not decision.stop_session
    stream._tick(outlet)
    assert stream.error is None and stream.sent == 1


def test_cursor_start_failure_reaches_session():
    broken = Mock(side_effect=OSError("no interface"))
    with pytest.raises(RuntimeError, match="no interface"):
        with LslCursorPublisher(META, lambda: 0, outlet_factory=broken):
            pytest.fail("unexpected start")


def test_cursor_last_send_failure_reaches_session():
    outlet = Mock()
    outlet.push.side_effect = OSError("send failed")
    with pytest.raises(RuntimeError, match="send failed"):
        with publisher(outlet) as stream:
            stream.sample(1, (1, 2))
            stream.finish()
    outlet.close.assert_called_once()


def test_cursor_rejects_nonfinite_and_out_of_order_samples():
    outlet = Mock()
    outlet.consumers.return_value = 0
    with publisher(outlet) as stream:
        stream.sample(2, (0, 0))
        with pytest.raises(ValueError, match="Non-finite"):
            stream.sample(3, (0, float("nan")))
        with pytest.raises(ValueError, match="Non-increasing"):
            stream.sample(1, (0, 0))
