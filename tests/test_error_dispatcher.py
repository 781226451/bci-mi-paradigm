from unittest.mock import Mock

import pytest

from conftest import make_config
from bci_mi_paradigm.app.run_state import validate_value
from bci_mi_paradigm.app.session import _ParadigmMonitor
from bci_mi_paradigm.core.monitor import NullMonitor
from bci_mi_paradigm.errors import ErrorEvent, ErrorHandler, ReportedError
from bci_mi_paradigm.recording.coordinator import SessionCoordinator
from bci_mi_paradigm.recording.error_dispatcher import ErrorDispatcher


def failure(source="lsl"):
    return ErrorEvent(source=source, code="failed", message="fault", time_s=1.0)


def test_failures_are_routed_once_even_if_outputs_fail(monkeypatch):
    rec = Mock(finalized=False)
    rec.record_error.side_effect = OSError("disk full")
    monitor = Mock(spec=NullMonitor)
    monitor.update.side_effect = OSError("offline")
    log = Mock(side_effect=RuntimeError("log full"))
    monkeypatch.setattr("bci_mi_paradigm.recording.error_dispatcher.logger.log", log)
    handler = ErrorHandler()
    dispatcher = ErrorDispatcher(handler, rec, monitor)
    first = failure()
    handler.queue.report(first)
    dispatcher.handle(first)
    with pytest.raises(ReportedError) as exc:
        dispatcher.check()
    assert exc.value.event is first
    assert handler.failed_outputs == {"recorder", "monitor", "runtime_log"}
    assert handler.duplicate_count == 1 and handler.queue.pending_count == 0
    rec.record_error.assert_called_once()
    monitor.update.assert_called_once()
    log.assert_called_once()
    validate_value(handler.summary())


def test_preexisting_session_queue_is_shared_and_work_per_frame_is_bounded():
    monitor = _ParadigmMonitor(NullMonitor(), Mock(finalized=False, config=make_config(reward="off")))
    handler = monitor.error_dispatcher.handler
    for _ in range(12):
        handler.queue.report(failure("reward"))
    session = SessionCoordinator(make_config(reward="off"), None, monitor)
    try:
        session.errors.check()
        assert handler.queue.pending_count == 4
        handler.queue.report(failure())
        with pytest.raises(ReportedError):
            session.errors.check()
        assert handler.stop_cause.source == "lsl"
        assert handler.queue.pending_count == 0
        assert handler.summary()["total"] == 13
    finally:
        session.close()


def test_late_error_does_not_change_sealed_result_and_close_rejects_reports():
    dispatcher = ErrorDispatcher(ErrorHandler(), None, NullMonitor())
    handler = dispatcher.handler
    handler.queue.report(failure("reward"))
    assert dispatcher.seal() is None
    assert handler.queue.report(failure("lsl"))
    dispatcher.close()
    assert handler.summary()["total"] == 2
    assert handler.stop_cause is None and not handler.queue.report(failure())


def test_report_racing_with_seal_is_not_lost(monkeypatch):
    handler = ErrorHandler()
    dispatcher = ErrorDispatcher(handler, None, NullMonitor())
    event = failure()
    attempt = handler.queue.try_seal

    def interleave():
        monkeypatch.setattr(handler.queue, "try_seal", attempt)
        handler.queue.report(event)
        return attempt()

    monkeypatch.setattr(handler.queue, "try_seal", interleave)
    assert dispatcher.seal() is event
    assert handler.queue.pending_count == 0


def test_telemetry_failure_disables_only_monitor():
    monitor = Mock()
    monitor.update.side_effect = OSError("monitor unavailable")
    dispatcher = ErrorDispatcher(ErrorHandler(), None, monitor)
    dispatcher.notify(monitor.update, metrics={"a": 1})
    dispatcher.notify(monitor.update, metrics={"a": 2})
    monitor.update.assert_called_once()
    assert dispatcher.handler.failed_outputs == {"monitor"}
    assert dispatcher.seal() is None
