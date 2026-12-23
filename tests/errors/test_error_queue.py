from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest

from bci_mi_paradigm.errors import ErrorEvent, ErrorPolicy, ErrorQueue, ErrorSink, Severity


def report(index, *, source="lsl", severity=Severity.ERROR):
    return ErrorEvent(
        source=source, code="send_failed", time_s=float(index), message="fault",
        frame_index=index, error_id=f"{source}-{index}", severity=severity,
    )


def consume(queue, limit=None):
    events = []
    while limit is None or len(events) < limit:
        pending = queue.peek()
        if pending is None:
            break
        events.append(pending.event)
        queue.acknowledge(pending)
    return events


def test_receipts_are_unique_and_foreign_or_stale_acknowledgements_are_rejected():
    queue, other = ErrorQueue(), ErrorQueue()
    sink: ErrorSink = queue
    event = report(1)
    assert queue.peek() is None
    assert sink.report(event) and sink.report(event) and other.report(event)
    first = queue.peek()
    with pytest.raises(ValueError):
        other.acknowledge(first)
    queue.acknowledge(first)
    with pytest.raises(ValueError):
        queue.acknowledge(first)
    assert consume(queue) == consume(other) == [event]


@pytest.mark.parametrize("capacity", [0, -1, True, 2.5])
def test_capacity_must_be_a_positive_integer(capacity):
    with pytest.raises(ValueError):
        ErrorQueue(capacity=capacity)


def test_malformed_report_does_not_poison_queue():
    queue = ErrorQueue()
    with pytest.raises(TypeError):
        queue.report(RuntimeError("fault"))
    assert not queue.stop_pending
    assert queue.pending_count == 0


@pytest.mark.parametrize("severity", [Severity.ERROR, Severity.CRITICAL])
def test_stop_preempts_backlog_and_preserves_fifo_within_each_priority(severity):
    queue = ErrorQueue(capacity=6500)
    ordinary = [report(i, source="reward") for i in range(6400)]
    for event in ordinary:
        assert queue.report(event)
    assert not queue.stop_pending
    urgent = [report(i, severity=severity) for i in (5, 1, 2)]
    for event in urgent:
        assert queue.report(event)
    assert queue.stop_pending
    assert consume(queue, 2) == urgent[:2]
    assert queue.stop_pending
    assert consume(queue, 1) == urgent[2:]
    assert not queue.stop_pending
    assert consume(queue) == ordinary


def test_policy_controls_priority_including_strict_reward_sessions():
    queue = ErrorQueue(ErrorPolicy(stop_on_reward_error=True))
    assert queue.report(report(0, source="reward"))
    assert queue.stop_pending


def test_more_urgent_arrival_does_not_invalidate_an_outstanding_receipt():
    queue = ErrorQueue()
    assert queue.report(report(1, source="reward"))
    previous = queue.peek()
    critical = report(2, severity=Severity.CRITICAL)
    assert queue.report(critical)
    queue.acknowledge(previous)
    assert consume(queue) == [critical]


def test_interruption_before_confirmation_does_not_remove_reports_or_clear_stop_signal():
    queue = ErrorQueue()
    events = [report(1, severity=Severity.CRITICAL), report(2, source="reward")]
    for event in events:
        assert queue.report(event)
    queue.close()
    with pytest.raises(KeyboardInterrupt):
        pending = queue.peek()
        raise KeyboardInterrupt()
    assert queue.peek() is pending and queue.stop_pending
    assert consume(queue) == events
    assert not queue.stop_pending and queue.pending_count == 0


def test_delivery_does_not_wait_for_the_producer_admission_lock():
    queue = ErrorQueue()
    assert queue.report(report(1))
    entered, release = Event(), Event()

    def hold_admission():
        with queue._admission_lock:
            entered.set()
            return release.wait(timeout=5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        holder = pool.submit(hold_admission)
        try:
            assert entered.wait(timeout=5)
            assert queue.stop_pending and not queue.sealed
            assert consume(queue) == [report(1)]
            assert not queue.stop_pending and queue.pending_count == 0
        finally:
            release.set()
        assert holder.result(timeout=5)


def test_overflow_reserves_one_stop_report_and_counts_all_rejections():
    queue = ErrorQueue(capacity=2)
    accepted = [report(i, source="reward") for i in (1, 2)]
    for event in accepted:
        assert queue.report(event)
    for i in range(3, 103):
        assert not queue.report(report(i))
    assert queue.pending_count == 3 and queue.rejected_count == 100
    assert queue.stop_pending
    fault, = consume(queue, 1)
    assert fault.source == "error_queue" and fault.code == "queue_full"
    assert fault.severity is Severity.CRITICAL and fault.time_s == 3 and fault.frame_index == 3
    assert fault.reason == "lsl.send_failed"
    assert consume(queue) == accepted
    assert queue.report(report(103))
    queue.close()
    assert not queue.report(report(104))
    assert queue.rejected_count == 100


def test_close_keeps_accepted_reports_and_isolates_sessions():
    old, new = ErrorQueue(), ErrorQueue()
    event = report(1, severity=Severity.CRITICAL)
    assert old.report(event)
    old.close()
    old.close()
    assert old.stop_pending
    assert not old.report(report(2))
    assert new.peek() is None
    assert consume(old) == [event]
    assert not old.stop_pending and not old.report(event)
    assert new.report(event)
    assert consume(new) == [event]


def test_concurrent_producers_preserve_order_within_one_priority():
    workers, rounds, chunk = 4, 25, 1_000
    queue = ErrorQueue(capacity=workers * rounds * chunk)
    phase = Barrier(workers + 1, timeout=15)

    def produce(worker):
        for batch in range(rounds):
            phase.wait()
            for i in range(batch * chunk, (batch + 1) * chunk):
                assert queue.report(report(i, source=worker))

    received = []
    names = [f"worker-{i}" for i in range(workers)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(produce, name) for name in names]
        for _ in range(rounds):
            phase.wait()
            received.extend(consume(queue, 2_000))
        for future in futures:
            future.result(timeout=15)
    queue.close()
    received.extend(consume(queue))
    assert len(received) == workers * rounds * chunk
    expected = list(range(rounds * chunk))
    for name in names:
        assert [item.frame_index for item in received if item.source == name] == expected
    assert queue.pending_count == queue.rejected_count == 0


def test_close_racing_with_workers_retains_exactly_the_accepted_reports():
    queue = ErrorQueue()
    workers = 8
    ready = Barrier(workers + 1, timeout=10)

    def produce(index):
        before, racing = report(index), report(index + workers)
        assert queue.report(before)
        ready.wait()
        return [before, racing] if queue.report(racing) else [before]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(produce, i) for i in range(workers)]
        ready.wait()
        queue.close()
        final = consume(queue)
        accepted = [event for future in futures for event in future.result(timeout=10)]
    assert len(final) == len(accepted)
    assert set(final) == set(accepted)
    assert queue.peek() is None


def test_seal_racing_with_a_producer_has_one_of_two_consistent_outcomes():
    with ThreadPoolExecutor(max_workers=1) as pool:
        for index in range(40):
            queue = ErrorQueue()
            ready = Barrier(2, timeout=5)
            event = report(index, severity=Severity.CRITICAL)

            def produce():
                ready.wait()
                return queue.report(event)

            future = pool.submit(produce)
            ready.wait()
            try:
                queue.seal()
            except RuntimeError:
                assert not queue.sealed and queue.stop_pending
            else:
                assert queue.sealed and not queue.stop_pending
            assert future.result(timeout=5)
            assert consume(queue) == [event]
            queue.seal()
            assert queue.sealed
