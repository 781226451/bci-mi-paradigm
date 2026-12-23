from dataclasses import FrozenInstanceError, replace

import pytest

from bci_mi_paradigm.errors import ErrorEvent, Severity


def test_event_captures_immutable_source_context():
    message = "设备未响应 🚫\n" + "x" * 10_000
    event = ErrorEvent(
        source=" Reward ", code="reward_failed", time_s=-0.005, message=message,
        severity="error", block=1, trial=2, frame_index=0, reward_id=3,
        stage="dispatch", device_id="serial", reason="timeout",
    )
    assert event.severity is Severity.ERROR
    assert (event.source, event.message, event.time_s) == ("reward", message, -0.005)
    assert (event.stage, event.device_id, event.reason) == ("dispatch", "serial", "timeout")
    with pytest.raises(FrozenInstanceError):
        event.message = "edited"


def test_clock_subclass_is_normalized_without_importing_psychopy():
    class Timestamp(float):
        def __str__(self):
            return "display time"

    event = ErrorEvent(source="lsl", code="timeout", message="", time_s=Timestamp(1.25))
    assert type(event.time_s) is float and event.time_s == 1.25
    with pytest.raises(ValueError):
        replace(event, time_s=Timestamp("nan"))


def test_startup_failure_before_a_trial_needs_no_context():
    event = ErrorEvent(source="lsl", code="open_failed", message="", time_s=0)
    assert event.error_id and event.time_s == 0
    assert event.trial is event.block is event.frame_index is event.reward_id is None


@pytest.mark.parametrize(("field", "bad_value"), [
    ("source", " \t"), ("code", ""), ("error_id", None), ("message", {"mutable": True}),
    ("severity", "unexpected"), ("time_s", float("inf")), ("time_s", float("nan")),
    ("time_s", None), ("time_s", False), ("block", -1), ("trial", 1.5),
    ("reward_id", -1), ("frame_index", True), ("time_s", 10 ** 500),
    ("stage", []), ("device_id", 3), ("reason", {}),
])
def test_invalid_event_is_rejected_at_the_producer(field, bad_value):
    event = ErrorEvent(source="lsl", code="send_failed", message="failure", time_s=1)
    with pytest.raises((TypeError, ValueError)):
        replace(event, **{field: bad_value})
