"""Reward backends: serial / dry-run / off."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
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


def test_dry_run_backend_records_exact_bytes(tmp_path: Path) -> None:
    backend = build_reward_backend(WebGridConfig(reward="test"), tmp_path)
    backend.deliver(backend.encode(50).transport)
    backend.deliver(backend.encode(20).transport)
    backend.close()
    assert (tmp_path / "reward_out.txt").read_text(encoding="utf-8") == (
        "35 6E 32 00\n35 6E 14 00\n"
    )
    assert backend.dispatched == 2


def test_backend_validates_unit_range_and_pin() -> None:
    backend = DryRunRewardBackend(None, pin=13)
    with pytest.raises(ValueError, match="outside"):
        backend.validate(0)
    with pytest.raises(ValueError, match="outside"):
        backend.validate(65536)
    with pytest.raises(ValueError, match="reward_pin"):
        DryRunRewardBackend(None, pin=159)


def test_serial_backend_writes_timed_ttl_packet(
    fake_serial: "FakeSerial",
) -> None:
    backend = SerialRewardBackend("COM_TEST", 115200, pin=13)
    command = backend.encode(30, reward_id=7)
    assert backend.deliver(command.transport) is DeliveryStatus.QUEUED
    fake_serial.release.set()
    deadline = time.time() + 5
    while not fake_serial.written and time.time() < deadline:
        time.sleep(0.01)
    reports = backend.poll()
    backend.close()
    assert fake_serial.written == [bytes((0x35, 0x6E, 0x1E, 0x00))]
    assert fake_serial.closed is True
    assert [(r.status, r.reward_id) for r in reports] == [
        (DeliveryStatus.DISPATCHED, 7)
    ]
    assert reports[0].latency_ms is not None
    assert reports[0].latency_ms >= 0
    assert reports[0].utc.endswith("+00:00")
    assert backend.dispatched == 1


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
        self.release = threading.Event()
        self.started = threading.Event()
        self.fail: Exception | None = None

    def write(self, data: bytes) -> int:
        self.started.set()
        self.release.wait(5)
        if self.fail is not None:
            raise self.fail
        self.written.append(data)
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_serial(monkeypatch: pytest.MonkeyPatch) -> FakeSerial:
    fake = FakeSerial()
    monkeypatch.setattr(
        "bci_mi_paradigm.reward.sink._open_serial", lambda *a, **k: fake, raising=True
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
    assert backend.deliver(backend.encode(30, reward_id=11).transport) is DeliveryStatus.QUEUED
    assert fake_serial.started.wait(1)
    backend.close()
    reports = backend.poll()
    assert backend.errors == 1
    assert len(reports) == 1
    assert reports[0].status is DeliveryStatus.ERROR
    assert reports[0].reward_id == 11
    assert "close timeout" in (reports[0].error or "")
    fake_serial.release.set()
    time.sleep(0.05)
    assert backend.poll() == []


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
    second = build_reward_backend(config)
    try:
        assert first is not second
        assert isinstance(first, SerialRewardBackend)
        assert isinstance(second, SerialRewardBackend)
    finally:
        first.close()
        second.close()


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

