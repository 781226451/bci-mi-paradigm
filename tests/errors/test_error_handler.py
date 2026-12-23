from dataclasses import FrozenInstanceError, replace
from itertools import permutations

import pytest

from bci_mi_paradigm.errors import (
    ErrorDecision, ErrorEvent, ErrorHandler, ErrorPolicy, ReportedError, Severity,
)


def failure(source="lsl", code="send_failed", **kwargs):
    return ErrorEvent(source=source, code=code, message="fault", time_s=1.25, **kwargs)


@pytest.mark.parametrize(("source", "code", "stop"), [
    ("lsl", "open_failed", True),
    ("lsl", "send_failed", True),
    ("lsl", "queue_full", True),
    ("lsl", "timeout", True),
    ("input", "input_failed", True),
    ("recorder", "write_failed", True),
    ("reward", "delivery_failed", False),
    ("monitor", "update_failed", False),
    ("runtime_log", "log_failed", False),
    ("new_component", "unrecognized", True),
])
def test_default_policy_and_severity_overrides(source, code, stop):
    policy = ErrorPolicy()
    event = failure(source, code)
    assert policy.should_stop(event) is stop
    assert not policy.should_stop(replace(event, severity=Severity.WARNING))
    assert policy.should_stop(replace(event, severity=Severity.CRITICAL))


def test_reward_policy_is_per_session():
    event = failure("reward", "delivery_failed", reward_id=4)
    normal = ErrorHandler()
    strict = ErrorHandler(ErrorPolicy(stop_on_reward_error=True))
    decision = normal.handle(event)
    assert decision == ErrorDecision(
        stop_session=False, record_event=True, notify_monitor=True, log_runtime=True,
    )
    assert strict.handle(event).stop_session
    with pytest.raises(FrozenInstanceError):
        decision.record_event = False


@pytest.mark.parametrize("worker_first", [True, False])
def test_same_failure_reported_by_worker_and_caller_is_handled_once(worker_first):
    event = failure()
    handler = ErrorHandler()
    assert handler.queue.report(event)
    with pytest.raises(ReportedError) as raised:
        raise ReportedError(event) from OSError("outlet failed")
    forwarded = raised.value.event
    assert forwarded is event
    if not worker_first:
        first = handler.handle(forwarded)
    pending, queued = handler.next_pending()
    handler.acknowledge(pending)
    if worker_first:
        first, second = queued, handler.handle(forwarded)
    else:
        second = queued
    assert first == ErrorDecision(
        stop_session=True, record_event=True, notify_monitor=True, log_runtime=True,
    )
    assert second is None
    assert handler.stop_cause is event
    assert handler.history_size == handler.duplicate_count == 1


def test_repeated_failure_with_new_identity_is_logged_without_restarting_shutdown():
    first, second = failure(), failure()
    handler = ErrorHandler()
    assert first.error_id != second.error_id
    assert handler.handle(first).stop_session
    decision = handler.handle(second)
    assert decision.record_event and not decision.stop_session
    assert handler.stop_cause is first and handler.history_size == 2


def test_severity_upgrade_cannot_be_hidden_by_an_earlier_report():
    handler = ErrorHandler()
    event = failure("reward", "dispatch_failed", severity=Severity.WARNING)
    assert not handler.handle(event).stop_session
    assert not handler.handle(replace(event, severity=Severity.ERROR)).stop_session
    critical = replace(event, severity=Severity.CRITICAL)
    assert handler.handle(critical).stop_session
    assert handler.handle(event) is None
    assert handler.stop_cause is critical
    assert handler.history_size == handler.duplicate_count == 1


def test_recorder_failure_during_lsl_error_reporting_does_not_reenter_recorder():
    handler = ErrorHandler()
    original = failure()
    assert handler.handle(original).record_event
    write_failure = failure("Recorder", "write_failed", error_id=original.error_id)
    assert handler.handle(write_failure) == ErrorDecision(
        stop_session=False, record_event=False, notify_monitor=True, log_runtime=True,
    )
    assert handler.stop_cause is original
    assert not handler.handle(failure("reward", "delivery_failed")).record_event
    assert handler.failed_outputs == {"recorder"}
    assert ErrorHandler().handle(original).record_event


def test_output_warning_does_not_permanently_disable_a_working_channel():
    handler = ErrorHandler()
    warning = failure("recorder", "slow_write", severity=Severity.WARNING)
    assert not handler.handle(warning).record_event
    assert handler.handle(failure()).record_event


@pytest.mark.parametrize("order", list(permutations(("recorder", "monitor", "runtime_log"))))
def test_each_output_failure_removes_one_route_until_no_io_is_possible(order):
    handler = ErrorHandler()
    failed = set()
    for source in order:
        failed.add(source)
        decision = handler.handle(failure(source, "output_failed"))
        assert decision.stop_session is (source == "recorder")
        assert decision.record_event is ("recorder" not in failed)
        assert decision.notify_monitor is ("monitor" not in failed)
        assert decision.log_runtime is ("runtime_log" not in failed)
    assert handler.handle(failure()) == ErrorDecision(
        stop_session=False, record_event=False, notify_monitor=False, log_runtime=False,
    )
    assert handler.history_size == 4


@pytest.mark.parametrize("previous_failure", [False, True])
def test_late_failures_are_visible_without_reopening_the_session(previous_failure):
    handler = ErrorHandler()
    original = failure("input", "input_failed") if previous_failure else None
    if original:
        handler.handle(original)
    handler.seal()
    handler.seal()
    late = handler.handle(failure("lsl", "session_end_failed", severity=Severity.CRITICAL))
    assert not late.stop_session and late.record_event and late.notify_monitor
    local = handler.handle(failure("recorder", "publish_result_failed"))
    assert not local.stop_session and not local.record_event and local.log_runtime
    assert handler.stop_cause is original
    assert handler.history_size == (3 if previous_failure else 2)


@pytest.mark.parametrize("value", ["false", "true", 1, 0, None, []])
def test_reward_stop_setting_must_be_a_real_bool(value):
    with pytest.raises(TypeError):
        ErrorPolicy(stop_on_reward_error=value)


def test_policy_exception_leaves_all_session_state_retryable():
    attempts = []

    class FlakyPolicy(ErrorPolicy):
        def should_stop(self, event):
            attempts.append(event)
            if len(attempts) == 1:
                raise RuntimeError("policy not ready")
            return super().should_stop(event)

    handler = ErrorHandler(FlakyPolicy())
    event = failure("recorder", "write_failed")
    with pytest.raises(RuntimeError, match="policy not ready"):
        handler.handle(event)
    assert handler.stop_cause is None and not handler.failed_outputs
    assert handler.history_size == handler.duplicate_count == 0
    assert handler.handle(event).stop_session
    assert handler.stop_cause is event and handler.failed_outputs == {"recorder"}


def test_output_warnings_do_not_loop_or_permanently_disable_channels():
    handler = ErrorHandler()
    recorder = handler.handle(failure("recorder", "slow", severity=Severity.WARNING))
    monitor = handler.handle(failure("monitor", "slow", severity=Severity.WARNING))
    runtime = handler.handle(failure("runtime_log", "slow", severity=Severity.WARNING))
    assert not recorder.record_event and recorder.notify_monitor and recorder.log_runtime
    assert not monitor.record_event and not monitor.notify_monitor and monitor.log_runtime
    assert not runtime.record_event and not runtime.notify_monitor and not runtime.log_runtime
    assert not handler.failed_outputs and handler.stop_cause is None
    assert handler.handle(failure("reward")).record_event


def test_seal_refuses_pending_or_borrowed_errors_and_accepts_late_diagnostics():
    handler = ErrorHandler()
    original = failure()
    assert handler.queue.report(original)
    with pytest.raises(RuntimeError, match="pending"):
        handler.seal()
    pending, decision = handler.next_pending()
    assert decision.stop_session and handler.stop_cause is original
    with pytest.raises(RuntimeError, match="pending"):
        handler.seal()
    handler.acknowledge(pending)
    handler.seal()
    assert handler.queue.report(failure("lsl", "session_end_failed", severity=Severity.CRITICAL))
    handler.seal()
    assert not handler.queue.stop_pending
    late, decision = handler.next_pending()
    assert not decision.stop_session and decision.record_event
    handler.acknowledge(late)
    assert handler.next_pending() is None and handler.stop_cause is original


def test_interrupted_delivery_reuses_the_original_stop_decision_until_confirmed():
    handler = ErrorHandler()
    assert handler.queue.report(failure())
    with pytest.raises(KeyboardInterrupt):
        pending, decision = handler.next_pending()
        raise KeyboardInterrupt()
    retry, retried = handler.next_pending()
    assert retry is pending and retried is decision and retried.stop_session
    assert handler.duplicate_count == 0
    handler.acknowledge(retry)
    with pytest.raises(ValueError):
        handler.acknowledge(pending)
    assert handler.next_pending() is None


def test_retry_after_an_output_failure_never_reenters_the_failed_channel():
    handler = ErrorHandler()
    event = failure()
    assert handler.queue.report(event)
    pending, first = handler.next_pending()
    assert first.record_event and first.stop_session
    handler.handle(failure("recorder", "write_failed"))
    retry, decision = handler.next_pending()
    assert retry is pending and decision.stop_session
    assert not decision.record_event and decision.notify_monitor and decision.log_runtime
    handler.handle(failure("monitor", "notify_failed"))
    retry, decision = handler.next_pending()
    assert not decision.record_event and not decision.notify_monitor and decision.log_runtime
    assert handler.stop_cause is event
    handler.acknowledge(retry)


def test_interrupt_during_state_commit_does_not_hide_the_original_decision(monkeypatch):
    handler = ErrorHandler()
    event = failure("recorder", "write_failed")
    assert handler.queue.report(event)
    commit = handler._commit

    def interrupt_after_commit(*args):
        commit(*args)
        raise KeyboardInterrupt()

    with monkeypatch.context() as patch:
        patch.setattr(handler, "_commit", interrupt_after_commit)
        with pytest.raises(KeyboardInterrupt):
            handler.next_pending()
    pending, decision = handler.next_pending()
    assert pending.event is event and decision.stop_session and not decision.record_event
    assert handler.stop_cause is event and handler.duplicate_count == 0
    handler.acknowledge(pending)


@pytest.mark.parametrize("removed", [False, True])
def test_interrupt_on_either_side_of_acknowledgement(monkeypatch, removed):
    handler = ErrorHandler()
    first, second = failure("reward"), failure()
    assert handler.queue.report(first)
    original, _ = handler.next_pending()
    assert handler.queue.report(second)
    acknowledge = handler.queue.acknowledge

    def interrupt_acknowledgement(pending):
        if removed:
            acknowledge(pending)
        raise KeyboardInterrupt()

    with monkeypatch.context() as patch:
        patch.setattr(handler.queue, "acknowledge", interrupt_acknowledgement)
        with pytest.raises(KeyboardInterrupt):
            handler.acknowledge(original)
    if not removed:
        retry, decision = handler.next_pending()
        assert retry is original and not decision.stop_session
        handler.acknowledge(retry)
    pending, decision = handler.next_pending()
    assert pending.event is second and decision.stop_session
    handler.acknowledge(pending)
    assert handler.next_pending() is None and not handler.queue.stop_pending


def test_first_capacity_rejection_requests_a_stop_without_discarding_accepted_reports():
    handler = ErrorHandler(capacity=1)
    assert handler.queue.report(failure("reward"))
    assert not handler.queue.report(failure())
    pending, decision = handler.next_pending()
    assert decision.stop_session and handler.stop_cause.code == "queue_full"
    handler.acknowledge(pending)
    pending, decision = handler.next_pending()
    assert not decision.stop_session and decision.record_event
    assert pending.event.source == "reward"
    handler.acknowledge(pending)
    assert handler.next_pending() is None


def test_recent_history_is_bounded_and_eviction_cannot_restart_shutdown():
    handler = ErrorHandler(history_limit=2)
    first, second, third = failure(), failure(), failure()
    assert handler.handle(first).stop_session
    handler.handle(second)
    assert handler.handle(first) is None
    handler.handle(third)
    assert handler.history_size == 2
    assert handler.handle(first) is None
    assert not handler.handle(second).stop_session
    assert handler.stop_cause is first
    with pytest.raises(ValueError):
        ErrorHandler(history_limit=0)
