"""Reward backends: serial / dry-run / off."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
import time
from pathlib import Path

import pytest

from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.reward import sink as reward_sink
from bci_mi_paradigm.reward.policy import RewardDecision
from bci_mi_paradigm.reward.sink import (
    DeliveryStatus,
    DeviceConfigField,
    DryRunRewardBackend,
    OffRewardBackend,
    RewardAudit,
    RewardCapabilities,
    EncodedReward,
    SerialRewardBackend,
    build_reward_backend,
    encode_timed_ttl,
    format_packet,
    register_backend,
    reward_capabilities,
    reward_device_schemas,
    reward_devices,
    reward_form_schemas,
    validate_device_config,
    validate_reward_selection,
)
from bci_mi_paradigm.reward.system import RewardSystem


def test_timed_ttl_encoding() -> None:
    packet = encode_timed_ttl(13, 40)
    assert packet == bytes((0x35, 0x6E, 0x28, 0x00))
    assert format_packet(packet) == "35 6E 28 00"


def test_build_reward_backend_selects_backend(tmp_path: Path) -> None:
    off = build_reward_backend(WebGridConfig(reward="off"), tmp_path)
    assert isinstance(off, OffRewardBackend)
    assert off.active is False

    test = build_reward_backend(WebGridConfig(reward="test"), tmp_path)
    assert isinstance(test, DryRunRewardBackend)
    assert test.capabilities.unit == "pulse_ms"

    with pytest.raises(ValueError, match="unknown reward device"):
        build_reward_backend(WebGridConfig(reward="bogus"), tmp_path)


def test_dry_run_backend_simulates_without_a_transport(tmp_path: Path) -> None:
    backend = build_reward_backend(WebGridConfig(reward="test"), tmp_path)
    reward = backend.encode(50)
    assert reward.transport is None
    assert reward.audit.wire == ""
    assert backend.deliver(reward.transport) is DeliveryStatus.SIMULATED
    backend.close()
    assert not (tmp_path / "reward_out.txt").exists()


def test_backend_validates_unit_range_and_pin() -> None:
    backend = DryRunRewardBackend()
    with pytest.raises(ValueError, match="outside"):
        backend.validate(0)
    with pytest.raises(ValueError, match="outside"):
        backend.validate(65536)
    for bad_pin in (159, 13.9, True):
        with pytest.raises(ValueError, match="reward_pin"):
            SerialRewardBackend("COM7", pin=bad_pin)


def test_serial_backend_drains_timed_ttl_packets_on_close(
    fake_serial: "FakeSerial",
) -> None:
    backend = SerialRewardBackend("COM_TEST", 115200, pin=13)
    for duration in (30, 32):
        command = backend.encode(duration, reward_id=7)
        assert backend.deliver(command.transport) is DeliveryStatus.QUEUED
    fake_serial.release.set()
    backend.close()
    reports = backend.poll()
    assert fake_serial.written == [bytes.fromhex("35 6E 1E 00"), bytes.fromhex("35 6E 20 00")]
    assert fake_serial.closed is True
    assert fake_serial.opened_by is fake_serial.written_by is fake_serial.closed_by
    assert fake_serial.opened_by is not threading.current_thread()
    assert [(r.status, r.reward_id) for r in reports] == [
        (DeliveryStatus.DISPATCHED, 7),
        (DeliveryStatus.DISPATCHED, 7),
    ]
    assert reports[0].latency_ms is not None
    assert reports[0].latency_ms >= 0
    assert reports[0].utc.endswith("+00:00")
    assert backend.dispatched == 2


def test_serial_write_failure_is_reported(fake_serial: "FakeSerial") -> None:
    fake_serial.fail = OSError("wire disconnected")
    backend = SerialRewardBackend("COM_TEST", 115200, pin=13)
    assert backend.deliver(backend.encode(30, reward_id=9).transport) is DeliveryStatus.QUEUED
    fake_serial.release.set()
    deadline = time.time() + 5
    while backend.errors == 0 and time.time() < deadline:
        time.sleep(0.01)
    reports = backend.poll()
    backend.close()
    assert backend.errors == 1
    assert len(reports) == 1
    assert reports[0].status is DeliveryStatus.ERROR
    assert reports[0].reward_id == 9
    assert reports[0].latency_ms is not None
    assert reports[0].utc
    assert "wire disconnected" in (reports[0].error or "")


class FakeSerial:
    """Records what would be written to the Arduino."""

    def __init__(self) -> None:
        self.written: list[bytes] = []
        self.closed = False
        self.out_waiting = 0
        self.release = threading.Event()
        self.started = threading.Event()
        self.fail: Exception | None = None
        self.opened_by: threading.Thread | None = None
        self.written_by: threading.Thread | None = None
        self.closed_by: threading.Thread | None = None

    def write(self, data: bytes) -> int:
        assert not self.closed
        self.written_by = threading.current_thread()
        self.started.set()
        self.release.wait(5)
        if self.fail is not None:
            raise self.fail
        self.written.append(data)
        return len(data)

    def close(self) -> None:
        self.closed_by = threading.current_thread()
        self.closed = True


@pytest.fixture
def fake_serial(monkeypatch: pytest.MonkeyPatch) -> FakeSerial:
    fake = FakeSerial()

    def open_serial(*_args: object) -> FakeSerial:
        fake.opened_by = threading.current_thread()
        return fake

    monkeypatch.setattr(
        "bci_mi_paradigm.reward.sink._open_serial", open_serial
    )
    return fake


def test_serial_open_failure_rejects_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise OSError("port busy")

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", boom)
    with pytest.raises(RuntimeError, match="无法打开奖励串口"):
        build_reward_backend(
            WebGridConfig(reward="serial", reward_pin=13), tmp_path
        )
    assert not (tmp_path / "reward_out.txt").exists()


def test_close_timeout_marks_in_flight_as_error(
    fake_serial: "FakeSerial",
) -> None:
    backend = SerialRewardBackend(
        "COM_TEST", 115200, pin=13, close_timeout=0.05
    )
    try:
        assert backend.deliver(backend.encode(30, reward_id=11).transport) is DeliveryStatus.QUEUED
        assert fake_serial.started.wait(1)
        backend.close()
        reports = backend.poll()
        assert backend.errors == 1
        assert len(reports) == 1
        assert reports[0].status is DeliveryStatus.ERROR
        assert reports[0].reward_id == 11
        assert "close timeout" in (reports[0].error or "")
        assert not fake_serial.closed
        with pytest.raises(OSError, match="already in use"):
            SerialRewardBackend("COM_TEST")
    finally:
        fake_serial.release.set()
        backend.close()
        backend._thread.join(timeout=2)
    assert fake_serial.closed
    assert backend.poll() == []


@pytest.mark.parametrize("aborted", [False, True])
def test_shutdown_settles_claimed_and_queued_rewards_before_write(
    fake_serial: FakeSerial, monkeypatch: pytest.MonkeyPatch, aborted: bool
) -> None:
    claimed = threading.Event()
    resume = threading.Event()
    original_send = SerialRewardBackend._send

    def pause_before_write(backend, port, command):
        claimed.set()
        assert resume.wait(5)
        original_send(backend, port, command)

    monkeypatch.setattr(SerialRewardBackend, "_send", pause_before_write)
    backend = SerialRewardBackend("COM_TEST", close_timeout=0.05)
    reports = []
    system = RewardSystem(WebGridConfig(), backend=backend, delivery_journal=reports.append)
    try:
        system.deliver(1.0, RewardDecision(reason="hit"))
        assert claimed.wait(1)
        system.deliver(2.0, RewardDecision(reason="hit"))
        system.close(aborted=aborted)
        assert system.state().pending == 0
        assert [(report.reward_id, report.status) for report in reports] == [
            (1, DeliveryStatus.DROPPED),
            (2, DeliveryStatus.DROPPED),
        ]
    finally:
        resume.set()
        system.close(aborted=True)
        backend._thread.join(timeout=2)
    assert fake_serial.closed
    assert not fake_serial.started.is_set()
    assert backend.poll() == []


def test_abort_drops_queued_rewards_before_the_active_write_finishes(
    fake_serial: FakeSerial,
) -> None:
    backend = SerialRewardBackend("COM_TEST")
    shutdown = threading.Thread(target=backend.abort)
    try:
        backend.deliver(backend.encode(30, reward_id=1).transport)
        assert fake_serial.started.wait(1)
        backend.deliver(backend.encode(40, reward_id=2).transport)
        shutdown.start()
        dropped = backend._reports.get(timeout=1)
        assert dropped.reward_id == 2
        assert dropped.status == DeliveryStatus.DROPPED
        assert not fake_serial.written
    finally:
        fake_serial.release.set()
        if shutdown.ident is not None:
            shutdown.join(timeout=2)
        backend.abort()
    assert [(report.reward_id, report.status) for report in backend.poll()] == [
        (1, DeliveryStatus.DISPATCHED)
    ]
    assert fake_serial.written == [bytes.fromhex("35 6E 1E 00")]
    assert fake_serial.closed


def test_serial_output_drain_has_a_timeout(fake_serial: FakeSerial) -> None:
    fake_serial.out_waiting = 4
    fake_serial.release.set()
    backend = SerialRewardBackend("COM_TEST", write_timeout=0.02)
    try:
        backend.deliver(backend.encode(30).transport)
    finally:
        backend.close()
    reports = backend.poll()
    assert len(reports) == 1
    assert reports[0].status is DeliveryStatus.ERROR
    assert "did not drain" in (reports[0].error or "")
    assert fake_serial.closed


def test_open_timeout_closes_port_on_worker_when_open_returns(
    fake_serial: FakeSerial, monkeypatch: pytest.MonkeyPatch
) -> None:
    resume = threading.Event()
    owners: list[threading.Thread] = []

    def stalled_open(*_args):
        owners.append(threading.current_thread())
        assert resume.wait(5)
        return fake_serial

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", stalled_open)
    try:
        with pytest.raises(TimeoutError, match="opening reward serial port"):
            SerialRewardBackend("COM_TEST", open_timeout=0.05)
        with pytest.raises(OSError, match="already in use"):
            SerialRewardBackend("COM_TEST")
        assert not fake_serial.closed
    finally:
        resume.set()
        for owner in owners:
            owner.join(timeout=2)
    assert fake_serial.closed


def test_each_session_builds_its_own_serial_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ports = [FakeSerial(), FakeSerial()]
    monkeypatch.setattr(
        "bci_mi_paradigm.reward.sink._open_serial",
        lambda *a, **k: ports.pop(0),
        raising=True,
    )
    config = WebGridConfig(reward="serial", reward_port="COM_TEST")
    first = build_reward_backend(config)
    first.close()
    second = build_reward_backend(config)
    try:
        assert first is not second
        assert isinstance(first, SerialRewardBackend)
        assert isinstance(second, SerialRewardBackend)
    finally:
        second.close()


def test_extension_device_fields_require_valid_boolean_and_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fields = (
        DeviceConfigField("enabled", "Enabled", "bool", True),
        DeviceConfigField("label", "Label", "text", "default"),
    )
    monkeypatch.setattr(
        "bci_mi_paradigm.reward.sink.reward_config_fields", lambda _: fields
    )
    assert validate_device_config("example", {"enabled": "false", "label": "  name  "}) == {
        "enabled": False,
        "label": "  name  ",
    }
    for value in ("tru", 2, None):
        with pytest.raises(ValueError, match="enabled must be a boolean"):
            validate_device_config("example", {"enabled": value})
    for value in (None, 123, ["name"]):
        with pytest.raises(ValueError, match="label must be a string"):
            validate_device_config("example", {"label": value})


def test_reward_form_schemas_are_capability_driven() -> None:
    forms = reward_form_schemas()
    assert forms["serial"]["unit"] == "pulse_ms"
    assert forms["serial"]["magnitude"]["min"] == 1
    assert forms["serial"]["magnitude"]["max"] == 65535
    assert forms["serial"]["magnitude"]["default"] == 50
    assert forms["test"]["unit"] == "pulse_ms"
    validate_reward_selection("serial", "pulse_ms", 50)
    with pytest.raises(ValueError, match="reward_magnitude"):
        validate_reward_selection("serial", "pulse_ms", 65536)
    with pytest.raises(ValueError, match="reward_unit"):
        validate_reward_selection("serial", "pellet", 50)


def test_fixed_magnitude_device_uses_the_only_valid_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reward_sink, "_REGISTRY", dict(reward_sink._REGISTRY))
    register_backend(
        "fixed", RewardCapabilities("fixed", "pellet", 2, 2),
        lambda *_: OffRewardBackend(),
    )
    default = reward_form_schemas()["fixed"]["magnitude"]["default"]
    assert default == 2
    validate_reward_selection("fixed", "pellet", default)


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"default_magnitude": 3}, "default_magnitude"),
        ({"max_magnitude": 1}, "min_magnitude"),
        ({"magnitude_step": 0}, "magnitude_step"),
        (
            {"config_fields": (DeviceConfigField("gain", "Gain", "float", float("nan")),)},
            "gain must be finite",
        ),
    ],
)
def test_invalid_device_registration_preserves_valid_schemas(
    monkeypatch: pytest.MonkeyPatch, changes: dict, error: str
) -> None:
    monkeypatch.setattr(reward_sink, "_REGISTRY", dict(reward_sink._REGISTRY))
    definition = RewardCapabilities("schema_test", "pellet", 2, 2)
    factory = lambda *_: OffRewardBackend()
    register_backend("schema_test", definition, factory)

    with pytest.raises(ValueError, match=error):
        register_backend("schema_test", replace(definition, **changes), factory)
    assert reward_capabilities("schema_test") == definition
    json.dumps(reward_device_schemas(), allow_nan=False)
    json.dumps(reward_form_schemas(), allow_nan=False)


def test_reward_audit_rejects_non_json_payload() -> None:
    with pytest.raises(ValueError, match="JSON-safe"):
        RewardAudit(payload={"bad": object()})  # type: ignore[arg-type]


def test_reward_audit_detaches_and_canonicalises_payload() -> None:
    source = {"sequences": (0, 1)}
    audit = RewardAudit(payload=source)  # type: ignore[arg-type]
    source["sequences"] = (9, 9)
    assert audit.payload == {"sequences": [0, 1]}


def test_registry_can_add_a_new_device() -> None:
    class DummyBackend:
        device_id = "dummy_volume"
        capabilities = RewardCapabilities(
            "dummy_volume",
            "uL",
            0.1,
            100.0,
            async_delivery=True,
            config_fields=(
                DeviceConfigField(
                    "dummy_port", "杩炴帴", "serial_port", "COM1"
                ),
                DeviceConfigField(
                    "dummy_timeout", "瓒呮椂", "int", 100, min=10, max=1000
                ),
            ),
        )
        active = True

        def validate(self, magnitude: float) -> None:
            return None

        def encode(
            self, magnitude: float, *, reward_id: int = 0
        ) -> EncodedReward:
            return EncodedReward(
                transport={"reward_id": reward_id},
                audit=RewardAudit(
                    payload={"volume_ul": float(magnitude)},
                    wire=f"VOL {magnitude:g}",
                    description=f"{magnitude:g} uL",
                    schema="dummy_volume/v1",
                ),
            )

        def deliver(self, transport: object) -> DeliveryStatus:
            return DeliveryStatus.DISPATCHED

        def poll(self) -> list:
            return []

        def close(self) -> None:
            return None

    register_backend(
        "dummy_volume",
        DummyBackend.capabilities,
        lambda _cfg, _device, _dir: DummyBackend(),
    )
    assert "dummy_volume" in reward_devices()
    assert reward_capabilities("dummy_volume").unit == "uL"
    assert reward_device_schemas()["dummy_volume"]["config_fields"][1]["name"] == (
        "dummy_timeout"
    )

    config = WebGridConfig(
        reward="dummy_volume",
        reward_unit="uL",
        reward_magnitude=5.0,
        reward_device_config={"dummy_port": "COM9"},
    )
    normalized = validate_device_config("dummy_volume", config.reward_device_config)
    assert normalized == {"dummy_port": "COM9", "dummy_timeout": 100}
    with pytest.raises(ValueError, match="does not accept"):
        validate_device_config("dummy_volume", {"bogus": 1})
    backend = build_reward_backend(config)
    assert isinstance(backend, DummyBackend)
    assert backend.encode(5.0, reward_id=3).audit.payload == {"volume_ul": 5.0}


def test_off_backend_does_not_encode_or_send() -> None:
    backend = OffRewardBackend()
    command = backend.encode(50)
    assert command.audit.payload == {}
    assert command.transport is None
    assert backend.deliver(command.transport) is DeliveryStatus.DROPPED

