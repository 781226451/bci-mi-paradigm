"""Reward backends: serial / dry-run / off, and the reward device family."""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from conftest import make_config, make_resolved

from bci_mi_paradigm.app.families import build_device_families, resolve_defaults
from bci_mi_paradigm.core.config_resolve import ResolvedConfig
from bci_mi_paradigm.core.params import CONDITION, EXPERIMENT, HOST, ConfigError, Form, Param
from bci_mi_paradigm.core.reward_config import (
    OFF_CAPABILITIES,
    SERIAL_CAPABILITIES,
    reward_device_spec,
    reward_family,
    validate_reward_magnitude,
)
from bci_mi_paradigm.reward import sink as reward_sink
from bci_mi_paradigm.reward.policy import RewardDecision
from bci_mi_paradigm.reward.sink import (
    DeliveryStatus,
    DryRunRewardBackend,
    EncodedReward,
    OffRewardBackend,
    RewardAudit,
    RewardCapabilities,
    SerialRewardBackend,
    build_reward_backend,
    encode_timed_ttl,
    format_packet,
    get_reward_catalog,
    register_backend,
)
from bci_mi_paradigm.reward.system import RewardSystem


@pytest.fixture
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Registrations made by a test disappear after it."""
    monkeypatch.setattr(reward_sink, "_REGISTRATIONS", reward_sink._REGISTRATIONS.copy())


def resolve_current(**overrides: Any) -> ResolvedConfig:
    """Resolve against the current catalog (including test registrations)."""
    families = build_device_families(reward_sink.get_reward_catalog())
    return resolve_defaults("web_grid", overrides, families=families)


def test_timed_ttl_encoding() -> None:
    packet = encode_timed_ttl(13, 40)
    assert packet == bytes((0x35, 0x6E, 0x28, 0x00))
    assert format_packet(packet) == "35 6E 28 00"


def test_build_reward_backend_selects_backend(tmp_path: Path) -> None:
    off = build_reward_backend(make_config(reward="off"), tmp_path)
    assert isinstance(off, OffRewardBackend)
    assert off.active is False

    test = build_reward_backend(make_config(reward="test"), tmp_path)
    assert isinstance(test, DryRunRewardBackend)
    assert test.capabilities.unit == "pulse_ms"

    with pytest.raises(ValueError, match="unknown reward device"):
        build_reward_backend(replace(make_config(reward="test"), reward="bogus"), tmp_path)


def test_dry_run_backend_simulates_without_a_transport(tmp_path: Path) -> None:
    backend = build_reward_backend(make_config(reward="test"), tmp_path)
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
        with pytest.raises(ValueError, match=r"reward_devices\.serial\.pin"):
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
            make_config(reward_devices={"serial": {"pin": 13}}), tmp_path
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
    system = RewardSystem(make_config(), backend=backend, delivery_journal=reports.append)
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
    config = make_config(reward_devices={"serial": {"port": "COM_TEST"}})
    first = build_reward_backend(config)
    first.close()
    second = build_reward_backend(config)
    try:
        assert first is not second
        assert isinstance(first, SerialRewardBackend)
        assert isinstance(second, SerialRewardBackend)
    finally:
        second.close()


def test_extension_device_params_are_strictly_coerced(isolated_registry: None) -> None:
    params = (
        Param("enabled", "bool", True, HOST),
        Param("label", "str", "default", HOST),
    )
    register_backend(
        "example",
        RewardCapabilities("example", "pulse_ms", 1, 10, params=params),
        lambda *_: OffRewardBackend(),
    )
    config = resolve_current(
        reward="example", reward_devices={"example": {"enabled": False, "label": "  name  "}}
    ).config
    assert dict(config.device("reward")) == {"enabled": False, "label": "  name  "}
    assert dict(resolve_current(reward="example").config.device("reward")) == {
        "enabled": True,
        "label": "default",
    }
    for value in ("false", "tru", 2, None):
        with pytest.raises(ConfigError, match="must be true or false") as caught:
            resolve_current(reward="example", reward_devices={"example": {"enabled": value}})
        assert caught.value.path == "reward_devices.example.enabled"
    for value in (None, 123, ["name"]):
        with pytest.raises(ConfigError, match="must be a string") as caught:
            resolve_current(reward="example", reward_devices={"example": {"label": value}})
        assert caught.value.path == "reward_devices.example.label"


def test_reward_device_spec_exposes_selection_defaults_and_info() -> None:
    spec = reward_device_spec(SERIAL_CAPABILITIES)
    assert spec.kind == "serial"
    assert [item.name for item in spec.params] == ["port", "baud", "pin"]
    assert dict(spec.selection_defaults) == {"reward_magnitude": 50.0}
    assert dict(spec.info) == {
        "unit": "pulse_ms",
        "min_magnitude": 1.0,
        "max_magnitude": 65535.0,
        "magnitude_step": 1.0,
        "default_magnitude": 50.0,
        "active": True,
        "supports_ack": False,
        "async_delivery": True,
    }
    off = reward_device_spec(OFF_CAPABILITIES)
    assert dict(off.selection_defaults) == {"reward_magnitude": 0.0}
    assert off.info["active"] is False

    schema = reward_family().to_schema()
    assert schema["family"] == "reward"
    assert set(schema["devices"]) == {"serial", "test", "off"}
    assert schema["devices"]["serial"]["info"]["unit"] == "pulse_ms"
    assert schema["devices"]["test"]["selection_defaults"] == {"reward_magnitude": 50.0}
    assert reward_sink.get_reward_catalog().family().to_schema() == schema
    json.dumps(schema, allow_nan=False)


def test_validate_reward_magnitude_checks_only_active_devices() -> None:
    assert validate_reward_magnitude(SERIAL_CAPABILITIES, 50) == 50.0
    with pytest.raises(ValueError, match=r"outside \[1, 65535\] for reward device 'serial'"):
        validate_reward_magnitude(SERIAL_CAPABILITIES, 65536)
    assert validate_reward_magnitude(OFF_CAPABILITIES, 50) == 50.0
    for bad in (float("nan"), math.inf, True, "50"):
        with pytest.raises(ValueError, match="reward_magnitude"):
            validate_reward_magnitude(OFF_CAPABILITIES, bad)


def test_magnitude_default_follows_the_selected_device() -> None:
    serial = make_resolved()
    assert serial.config.reward_magnitude == 50.0
    assert serial.source("reward_magnitude").kind == "device_default"
    off = make_resolved(reward="off", reward_magnitude=50)
    assert off.config.reward_magnitude == 50.0
    assert off.source("reward_magnitude").kind == "cli"
    with pytest.raises(
        ConfigError, match=r"outside \[1, 65535\] for reward device 'serial'"
    ) as caught:
        make_config(reward="serial", reward_magnitude=70000)
    assert caught.value.path == "reward_magnitude"


def test_inactive_reward_sections_keep_explicit_params_and_are_checked() -> None:
    resolved = make_resolved(
        reward="test", reward_devices={"serial": {"port": "COM9", "baud": 9600}}
    )
    config = resolved.config
    assert dict(config.reward_devices["serial"]) == {"port": "COM9", "baud": 9600}
    assert dict(config.device("reward")) == {}
    assert resolved.source("reward_devices.serial.baud").kind == "cli"
    assert "reward_devices.serial.pin" not in resolved.sources
    # Defaults of devices that are not selected are not stored.
    assert "serial" not in make_config(reward="test").reward_devices

    for settings, path in (
        ({"pin": 159}, "reward_devices.serial.pin"),
        ({"baud": 0}, "reward_devices.serial.baud"),
        ({"baud": "9600"}, "reward_devices.serial.baud"),
        ({"baud": 9600.0}, "reward_devices.serial.baud"),
        ({"port": 3}, "reward_devices.serial.port"),
        ({"no_such_param": "COM9"}, "reward_devices.serial.no_such_param"),
    ):
        with pytest.raises(ConfigError) as caught:
            make_config(reward="off", reward_devices={"serial": settings})
        assert caught.value.path == path


def test_fixed_magnitude_device_uses_the_only_valid_default(isolated_registry: None) -> None:
    register_backend(
        "fixed", RewardCapabilities("fixed", "pellet", 2, 2),
        lambda *_: OffRewardBackend(),
    )
    spec = reward_sink.get_reward_catalog().family().spec("fixed")
    assert dict(spec.selection_defaults) == {"reward_magnitude": 2}
    resolved = resolve_current(reward="fixed")
    assert resolved.config.reward_magnitude == 2.0
    assert resolved.source("reward_magnitude").kind == "device_default"


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"default_magnitude": 3}, "default_magnitude"),
        ({"max_magnitude": 1}, "min_magnitude"),
        ({"magnitude_step": 0}, "magnitude_step"),
        ({"params": [Param("gain", "float", 1.0, HOST)]}, "params must be a tuple of Param"),
        (
            {"params": (Param("gain", "float", 1.0, CONDITION, scope=EXPERIMENT),)},
            "device scope",
        ),
        ({"params": (Param("gain", "float", 1.0, HOST),) * 2}, "duplicate parameter"),
        (
            {"params": (Param("sub", "str", "off", HOST, family="reward"),)},
            "cannot select a device",
        ),
    ],
)
def test_invalid_device_registration_preserves_valid_schemas(
    isolated_registry: None, changes: dict, error: str
) -> None:
    definition = RewardCapabilities("schema_test", "pellet", 2, 2)
    factory = lambda *_: OffRewardBackend()
    register_backend("schema_test", definition, factory)

    with pytest.raises(ValueError, match=error):
        register_backend("schema_test", replace(definition, **changes), factory)
    assert get_reward_catalog().schemas["schema_test"] == definition
    json.dumps(reward_sink.get_reward_catalog().family().to_schema(), allow_nan=False)


def test_param_rejects_an_invalid_default() -> None:
    with pytest.raises(ConfigError, match="must be finite"):
        Param("gain", "float", float("nan"), HOST)
    with pytest.raises(ConfigError, match=r"must be <= 1\.8"):
        Param("channel", "int", 2, HOST, min=1, max=1.8)


def test_duplicate_backend_registration_preserves_builtin_serial(
    isolated_registry: None,
) -> None:
    original = get_reward_catalog().schemas["serial"]
    with pytest.raises(ValueError, match="serial.*already registered"):
        register_backend(
            "serial", RewardCapabilities("serial", "uL", 1, 5),
            lambda *_: OffRewardBackend(),
        )
    assert get_reward_catalog().schemas["serial"] is original


def test_registration_rejects_invalid_configuration_validators() -> None:
    async def asynchronous_validator(_config):
        pass

    for validator in (object(), asynchronous_validator):
        definition = RewardCapabilities("invalid_validator", "pellet", 1, 5, validate_config=validator)
        with pytest.raises(ValueError, match="validate_config must be a synchronous callable"):
            register_backend("invalid_validator", definition, lambda *_: OffRewardBackend())
        assert "invalid_validator" not in get_reward_catalog().schemas


def test_catalog_only_publishes_complete_registrations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reward_sink, "_REGISTRATIONS", reward_sink._REGISTRATIONS.copy())
    before = reward_sink.get_reward_catalog()
    definition = RewardCapabilities("complete", "pulse_ms", 1, 5)
    with pytest.raises(TypeError, match="factory must be callable"):
        register_backend("complete", definition, None)
    assert "complete" not in get_reward_catalog().schemas
    register_backend("complete", definition, lambda *_: OffRewardBackend())
    current = reward_sink.get_reward_catalog()
    assert "complete" not in before.schemas
    assert current.schemas["complete"] == definition
    with reward_sink.use_reward_catalog(before):
        assert "complete" not in get_reward_catalog().schemas
    assert "complete" in get_reward_catalog().schemas


@pytest.mark.parametrize("fails_at", ["kind", "magnitude"])
def test_catalog_closes_incompatible_backend(
    isolated_registry: None, fails_at: str
) -> None:
    definition = RewardCapabilities("physical", "pulse_ms", 1, 5)
    backend = OffRewardBackend() if fails_at == "kind" else DryRunRewardBackend()
    if fails_at == "magnitude":
        backend.capabilities = definition
        backend.validate = Mock(side_effect=ValueError("hardware magnitude rejected"))
    backend.close = Mock()
    factory = Mock(return_value=backend)
    register_backend("physical", definition, factory)
    # The resolver rejects the magnitude before any backend exists.
    with pytest.raises(ConfigError, match=r"outside \[1, 5\] for reward device 'physical'"):
        resolve_current(reward="physical", reward_magnitude=6)
    factory.assert_not_called()
    config = resolve_current(reward="physical", reward_magnitude=2).config
    error = "backend kind" if fails_at == "kind" else "hardware magnitude rejected"
    with pytest.raises(RuntimeError, match=error):
        build_reward_backend(config)
    factory.assert_called_once_with(config, {}, None)
    backend.close.assert_called_once_with()


def test_rejects_invalid_reward_before_opening_serial(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_serial(*_: object) -> None:
        pytest.fail("invalid config opened the serial port")

    monkeypatch.setattr(reward_sink, "_open_serial", unexpected_serial)
    with pytest.raises(ConfigError, match="reward_magnitude.*outside"):
        make_config(reward_magnitude=0)


def test_catalog_requires_a_resolved_configuration() -> None:
    unresolved = type(make_config())()
    with pytest.raises(RuntimeError, match="resolve"):
        build_reward_backend(unresolved)


def test_serial_factory_receives_the_resolved_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[tuple[object, ...]] = []

    def open_serial(*args: object) -> FakeSerial:
        opened.append(args)
        return FakeSerial()

    monkeypatch.setattr(reward_sink, "_open_serial", open_serial)
    config = make_config(reward_devices={"serial": {"port": "COM_PARAMS", "baud": 9600, "pin": 7}})
    backend = build_reward_backend(config)
    try:
        assert isinstance(backend, SerialRewardBackend)
        assert (backend.port, backend.baud, backend.pin) == ("COM_PARAMS", 9600, 7)
        assert opened[0][:2] == ("COM_PARAMS", 9600)
        assert backend.encode(40).transport.packet == bytes.fromhex("35 68 28 00")
    finally:
        backend.close()


def test_reward_audit_rejects_non_json_payload() -> None:
    with pytest.raises(ValueError, match="JSON-safe"):
        RewardAudit(payload={"bad": object()})  # type: ignore[arg-type]


def test_reward_audit_detaches_and_canonicalises_payload() -> None:
    source = {"sequences": (0, 1)}
    audit = RewardAudit(payload=source)  # type: ignore[arg-type]
    source["sequences"] = (9, 9)
    assert audit.payload == {"sequences": [0, 1]}


def test_registry_can_add_a_new_device(isolated_registry: None) -> None:
    class DummyBackend:
        device_id = "dummy_volume"
        capabilities = RewardCapabilities(
            "dummy_volume",
            "uL",
            0.1,
            100.0,
            async_delivery=True,
            params=(
                Param("dummy_port", "serial_port", "COM1", HOST, form=Form("连接")),
                Param(
                    "dummy_timeout", "int", 100, HOST, min=10, max=1000,
                    form=Form("超时"),
                ),
            ),
        )
        active = True

        def __init__(self, device: dict[str, Any]) -> None:
            self.device = device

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
        lambda _cfg, device, _dir: DummyBackend(device),
    )
    assert "dummy_volume" in get_reward_catalog().schemas
    assert get_reward_catalog().schemas["dummy_volume"].unit == "uL"
    schema = reward_sink.get_reward_catalog().family().to_schema()["devices"]["dummy_volume"]
    assert [item["name"] for item in schema["params"]] == ["dummy_port", "dummy_timeout"]
    assert schema["params"][0]["label"] == "连接"
    assert schema["info"]["unit"] == "uL"

    config = resolve_current(
        reward="dummy_volume",
        reward_magnitude=5.0,
        reward_devices={"dummy_volume": {"dummy_port": "COM9"}},
    ).config
    assert dict(config.device("reward")) == {"dummy_port": "COM9", "dummy_timeout": 100}
    with pytest.raises(ConfigError, match="unknown parameter") as caught:
        resolve_current(reward="dummy_volume", reward_devices={"dummy_volume": {"bogus": 1}})
    assert caught.value.path == "reward_devices.dummy_volume.bogus"
    with pytest.raises(ConfigError, match="must be >= 10"):
        resolve_current(
            reward="dummy_volume", reward_devices={"dummy_volume": {"dummy_timeout": 5}}
        )
    backend = build_reward_backend(config)
    assert isinstance(backend, DummyBackend)
    assert backend.device == {"dummy_port": "COM9", "dummy_timeout": 100}
    assert backend.encode(5.0, reward_id=3).audit.payload == {"volume_ul": 5.0}


def test_off_backend_does_not_encode_or_send() -> None:
    backend = OffRewardBackend()
    command = backend.encode(50)
    assert command.audit.payload == {}
    assert command.transport is None
    assert backend.deliver(command.transport) is DeliveryStatus.DROPPED



def test_builtin_reward_devices_take_their_unit_from_the_settings() -> None:
    from bci_mi_paradigm.core.reward_config import BUILTIN_REWARD_SCHEMAS
    from bci_mi_paradigm.core.settings import REWARD_UNIT

    assert {caps.unit for caps in BUILTIN_REWARD_SCHEMAS.values()} == {REWARD_UNIT}


def test_the_serial_backend_accepts_exactly_the_declared_pin_range() -> None:
    from bci_mi_paradigm.core.reward_config import SERIAL_CAPABILITIES
    from bci_mi_paradigm.core.settings import MAX_REWARD_PIN, MIN_REWARD_PIN
    from bci_mi_paradigm.reward.sink import encode_timed_ttl

    pin = next(item for item in SERIAL_CAPABILITIES.params if item.name == "pin")
    assert (pin.min, pin.max) == (MIN_REWARD_PIN, MAX_REWARD_PIN)
    for value in (MIN_REWARD_PIN, MAX_REWARD_PIN):
        assert encode_timed_ttl(value, 50)[1] == 97 + value
    for value in (MIN_REWARD_PIN - 1, MAX_REWARD_PIN + 1):
        with pytest.raises(ValueError, match="reward_devices.serial.pin"):
            encode_timed_ttl(value, 50)


@pytest.mark.parametrize(
    ("pin", "duration_ms"), [("13", 50), (13, "50"), (13.0, 50), (True, 50), (13, 50.0)]
)
def test_the_serial_encoder_takes_integers_only(pin: object, duration_ms: object) -> None:
    from bci_mi_paradigm.reward.sink import encode_timed_ttl

    with pytest.raises(ValueError, match="must be an integer"):
        encode_timed_ttl(pin, duration_ms)  # type: ignore[arg-type]


def test_the_serial_backend_takes_an_integer_baud_rate() -> None:
    with pytest.raises(ValueError, match="reward_devices.serial.baud must be an integer"):
        SerialRewardBackend("COM_INT_CHECK", "115200")  # type: ignore[arg-type]
