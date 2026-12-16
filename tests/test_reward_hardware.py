"""Reward hardware parameters, port discovery and the panel self-test."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from conftest import StationHarness, make_config, make_resolved, make_station

from bci_mi_paradigm.app.families import build_device_families, resolve_defaults
from bci_mi_paradigm.core.config_resolve import EXPERIMENT_FILE_SCOPES, Layer, ResolvedConfig
from bci_mi_paradigm.core.params import HOST, ConfigError, Form, Param
from bci_mi_paradigm.core.reward_config import ResolvedRewardConfig
from bci_mi_paradigm.app.station import Station
from bci_mi_paradigm.reward import sink as reward_sink
from bci_mi_paradigm.reward.sink import (
    DeliveryStatus,
    DryRunRewardBackend,
    OffRewardBackend,
    RewardCapabilities,
    build_reward_backend,
    register_backend,
    serial_ports,
)


class FakePort:
    """Stands in for pyserial's Serial."""

    out_waiting = 0

    def __init__(self) -> None:
        self.written: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def wait_for(self, expected: bytes, timeout: float = 2.0) -> list[bytes]:
        """Wait for the backend's writer thread (writes are queued, not sync)."""
        deadline = time.monotonic() + timeout
        while self.written != [expected] and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.written

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reward_sink, "_REGISTRATIONS", reward_sink._REGISTRATIONS.copy())


def resolve_current(*layers: Layer, **overrides: Any) -> ResolvedConfig:
    """Resolve against the current catalog (including test registrations)."""
    families = build_device_families(reward_sink.get_reward_catalog())
    return resolve_defaults("web_grid", overrides, families=families, layers=layers)


def station_for_catalog(**overrides: Any) -> Station:
    """A panel whose device families come from the current catalog."""
    catalog = reward_sink.get_reward_catalog()
    families = build_device_families(catalog)
    base = resolve_defaults("web_grid", overrides, families=families)
    return StationHarness(base=base, families=families, reward_catalog=catalog)


def serial_devices(**params: Any) -> dict[str, Any]:
    return {"reward": {"serial": params}}


# ---------------------------------------------------------------- resolution
@pytest.mark.parametrize("default_magnitude, expected_default", [(2.0, 2.0), (None, 1.0)])
def test_selected_extension_device_supplies_the_magnitude_default(
    isolated_registry: None, default_magnitude: float | None, expected_default: float
) -> None:
    register_backend(
        "pellet_probe",
        RewardCapabilities(
            "pellet_probe", "pellet", 1.0, 5.0, default_magnitude=default_magnitude
        ),
        lambda _cfg, _device, _dir: OffRewardBackend(),
    )
    resolved = resolve_current(reward="pellet_probe")
    assert resolved.config.reward_magnitude == expected_default
    assert resolved.source("reward_magnitude").kind == "device_default"

    experiment = Layer(
        "config", {"reward": "pellet_probe", "reward_magnitude": 3.5},
        "experiment.toml", EXPERIMENT_FILE_SCOPES,
    )
    from_file = resolve_current(experiment)
    assert from_file.config.reward_magnitude == 3.5
    assert from_file.source("reward_magnitude").kind == "config"
    assert resolve_current(experiment, reward_magnitude=4).config.reward_magnitude == 4.0
    with pytest.raises(ConfigError, match=r"outside \[1, 5\] for reward device 'pellet_probe'"):
        resolve_current(experiment, reward_magnitude=50)


@pytest.mark.parametrize(
    ("overrides", "error", "path"),
    [
        ({"reward": "unknown"}, "unknown reward device", "reward"),
        ({"reward_devices": {"serial": {"reward_prt": "COM7"}}}, "unknown parameter", None),
        ({"reward_devices": {"port": "COM7"}}, "unknown reward device 'port'", "reward_devices.port"),
        ({"reward_devices": {"serial": "COM7"}}, "must be a table of parameters", None),
        ({"reward_devices": {"unknown": {}}}, "unknown reward device", "reward_devices.unknown"),
        ({"reward_devices": ["serial"]}, "must be a table of devices", "reward_devices"),
    ],
)
@pytest.mark.parametrize("mode", ["off", "test", "serial"])
def test_reward_sections_are_checked_in_any_mode(
    mode: str, overrides: dict, error: str, path: str | None
) -> None:
    with pytest.raises(ConfigError, match=error) as caught:
        make_config(**{"reward": mode, **overrides})
    if path is not None:
        assert caught.value.path == path


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("pin", 13.9, "must be an integer"),
        ("pin", True, "must be an integer"),
        ("pin", -1, "must be >= 0"),
        ("baud", 115200.9, "must be an integer"),
        ("baud", float("inf"), "must be an integer"),
        ("baud", 12, "must be >= 300"),
        ("port", 123, "must be a string"),
        ("port", None, "must be a string"),
    ],
)
@pytest.mark.parametrize("mode", ["off", "test", "serial"])
def test_invalid_serial_params_are_rejected_in_any_mode(
    mode: str, field: str, value: object, error: str
) -> None:
    with pytest.raises(ConfigError, match=error) as caught:
        make_config(reward=mode, reward_devices={"serial": {field: value}})
    assert caught.value.path == f"reward_devices.serial.{field}"


def test_blank_serial_port_is_rejected_only_when_selected() -> None:
    with pytest.raises(ConfigError, match="must not be empty") as caught:
        make_config(reward_devices={"serial": {"port": ""}})
    assert caught.value.path == "reward_devices.serial.port"
    assert make_config(reward="test", reward_devices={"serial": {"port": ""}}).reward == "test"


def test_whitespace_around_a_serial_port_is_rejected_in_any_mode() -> None:
    for kind in ("serial", "test"):
        with pytest.raises(ConfigError, match="whitespace") as caught:
            make_config(reward=kind, reward_devices={"serial": {"port": " "}})
        assert caught.value.path == "reward_devices.serial.port"


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"reward_magnitude": 50}, ("serial", 50.0)),
        ({"reward": "off"}, ("off", 0.0)),
    ],
)
def test_reward_magnitude_is_checked_after_every_layer(
    overrides: dict, expected: tuple[str, float]
) -> None:
    experiment = Layer(
        "config", {"reward": "serial", "reward_magnitude": 0},
        "experiment.toml", EXPERIMENT_FILE_SCOPES,
    )
    with pytest.raises(ConfigError, match="reward_magnitude"):
        resolve_current(experiment)
    config = resolve_current(experiment, **overrides).config
    assert (config.reward, config.reward_magnitude) == expected


def test_selected_serial_params_reach_the_port(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tuple[str, int]] = []

    def open_serial(port: str, baud: int, _write_timeout: float) -> FakePort:
        opened.append((port, baud))
        return FakePort()

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    config = make_config(reward_devices={"serial": {"port": "COM9", "baud": 57600, "pin": 12}})
    backend = build_reward_backend(config)
    try:
        assert opened == [("COM9", 57600)]
        assert backend.encode(50).audit.payload["pin"] == 12
    finally:
        backend.close()


def test_dry_run_keeps_serial_settings_without_opening_the_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_serial(*_args: object) -> None:
        pytest.fail("dry run attempted to open the serial port")

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", unexpected_serial)
    config = make_config(
        reward="test", reward_devices={"serial": {"port": "COM7", "baud": 9600, "pin": 8}}
    )
    assert dict(config.reward_devices["serial"]) == {"port": "COM7", "baud": 9600, "pin": 8}
    backend = build_reward_backend(config, tmp_path)
    try:
        reward = backend.encode(50)
        assert reward.audit.wire == ""
        assert backend.deliver(reward.transport) is DeliveryStatus.SIMULATED
    finally:
        backend.close()
    assert not (tmp_path / "reward_out.txt").exists()


# ---------------------------------------------------------------- port list
def test_serial_ports_lists_devices(monkeypatch: pytest.MonkeyPatch) -> None:
    class Port:
        def __init__(self, device: str, description: str) -> None:
            self.device = device
            self.description = description

    from serial.tools import list_ports

    monkeypatch.setattr(
        list_ports,
        "comports",
        lambda: [Port("COM3", "USB-SERIAL CH340"), Port("COM9", "")],
    )
    ports = serial_ports()
    assert [p["device"] for p in ports] == ["COM3", "COM9"]
    assert ports[0]["description"] == "USB-SERIAL CH340"


def test_serial_ports_survives_driver_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from serial.tools import list_ports

    def boom() -> list[object]:
        raise OSError("driver exploded")

    monkeypatch.setattr(list_ports, "comports", boom)
    assert serial_ports() == []


# ---------------------------------------------------------------- panel
@pytest.fixture
def station() -> Iterator[Station]:
    board = make_station()
    yield board
    board.close()


def _url(station: Station, path: str) -> str:
    return f"http://127.0.0.1:{station.panel.port}{path}"


def _get(station: Station, path: str) -> dict:
    with urllib.request.urlopen(_url(station, path), timeout=5) as response:
        return json.loads(response.read())


def _post(station: Station, path: str, payload: dict) -> tuple[int, dict]:
    data = json.dumps(payload).encode()
    request = urllib.request.Request(
        _url(station, path), data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_config_endpoint_exposes_serial_ports_and_reward_devices(
    station: Station, monkeypatch: pytest.MonkeyPatch
) -> None:
    from serial.tools import list_ports

    class Port:
        device = "COM4"
        description = "Arduino Uno"

    monkeypatch.setattr(list_ports, "comports", lambda: [Port()])
    payload = _get(station, "/api/config")
    assert payload["options"]["serial_ports"][0]["device"] == "COM4"
    serial = payload["schema"]["devices"]["reward"]["devices"]["serial"]
    assert serial["info"]["unit"] == "pulse_ms"
    assert serial["info"]["max_magnitude"] == 65535
    assert serial["selection_defaults"] == {"reward_magnitude": 50.0}
    assert [item["name"] for item in serial["params"]] == ["port", "baud", "pin"]
    assert [item["type"] for item in serial["params"]] == ["serial_port", "int", "int"]
    assert serial["params"][1]["default"] == 115200
    # Port, baud rate and pin belong to the device dialog, not the main form.
    names = {
        item["name"] for group in payload["schema"]["groups"] for item in group["fields"]
    }
    assert {"reward", "reward_policy", "reward_ratio", "reward_magnitude"} <= names
    assert names.isdisjoint({"port", "baud", "pin"})


def test_panel_distinguishes_simulated_rewards_from_serial_packets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    startup = {"port": "COM7", "baud": 38400, "pin": 8}
    board = make_station(base=make_resolved(reward_devices={"serial": startup}))
    port = FakePort()
    opened: list[tuple[object, ...]] = []

    def open_serial(*args: object) -> FakePort:
        opened.append(args)
        return port

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    try:
        values = {"reward_magnitude": 257.5}
        serial = board.reward_self_test({"values": {**values, "reward": "serial"}})
        dry_run = board.reward_self_test({"values": {**values, "reward": "test"}})
        wire = "35 69 02 01"
        assert serial["command"] == wire
        assert serial["params"] == startup
        assert dry_run["command"] == ""
        assert dry_run["status"] == "simulated"
        assert port.wait_for(bytes.fromhex(wire)) == [bytes.fromhex(wire)]

        session = board.start({"values": {**values, "reward": "test"}})
        # The serial section was set explicitly at startup, so it is kept.
        assert session["config"]["reward_devices"] == {"serial": startup, "test": {}}
        backend = build_reward_backend(board.resolve_edits({"values": {"reward": "test"}}).config)
        try:
            assert backend.deliver(backend.encode(257.5).transport) is DeliveryStatus.SIMULATED
        finally:
            backend.close()
        assert not (tmp_path / "reward_out.txt").exists()
        assert len(opened) == 1
    finally:
        board.close()


@pytest.mark.parametrize("mode", ["test", "off"])
def test_panel_selects_serial_with_startup_settings(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    startup = {"port": "COM7", "baud": 38400, "pin": 8}
    overrides: dict[str, Any] = {"reward": mode, "reward_devices": {"serial": startup}}
    if mode == "test":
        overrides["reward_magnitude"] = 75
    expected_magnitude = 75 if mode == "test" else 50
    expected_command = f"35 69 {expected_magnitude:02x} 00"
    base = make_resolved(**overrides)
    open_serial = Mock(side_effect=lambda *_: FakePort())
    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    build_reward_backend(base.config).close()
    open_serial.assert_not_called()

    board = make_station(base=base)
    try:
        form = _get(board, "/api/config")
        assert form["devices"]["reward"] == {"serial": startup, mode: {}}
        assert board.snapshot()["reward_device"]["kind"] == mode
        assert board.snapshot()["reward_device"]["params"] == {}

        payload: dict[str, Any] = {"values": {"reward": "serial"}}
        status, result = _post(board, "/api/reward/test", payload)
        assert status == 200, result
        assert result["params"] == startup
        assert result["command"].lower() == expected_command
        assert open_serial.call_args.args[:2] == ("COM7", 38400)

        payload["devices"] = serial_devices(port="COM9")
        status, result = _post(board, "/api/reward/test", payload)
        assert status == 200
        assert result["command"].lower() == expected_command
        assert open_serial.call_args.args[:2] == ("COM9", 38400)

        status, result = _post(board, "/api/start", payload)
        assert status == 200
        assert result["config"]["reward_devices"]["serial"] == {**startup, "port": "COM9"}
        assert result["config"]["reward_magnitude"] == expected_magnitude
    finally:
        board.close()


def test_panel_merges_partial_reward_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    startup = {"port": "COM7", "baud": 38400, "pin": 8}
    board = make_station(base=make_resolved(reward_devices={"serial": startup}))
    opened: list[tuple[str, int]] = []

    def open_serial(port: str, baud: int, _write_timeout: float) -> FakePort:
        opened.append((port, baud))
        return FakePort()

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    try:
        assert board.snapshot()["reward_device"]["params"] == startup
        assert board.reward_self_test({})["params"] == startup

        payload = {"devices": serial_devices(port="COM9")}
        result = board.reward_self_test(payload)
        assert opened == [("COM7", 38400), ("COM9", 38400)]
        assert result["command"] == "35 69 32 00"
        effective = {**startup, "port": "COM9"}
        assert result["params"] == effective
        # The self-test does not change the draft ...
        assert board.snapshot()["reward_device"]["params"] == startup
        # ... a start request does: the queued run becomes the draft.
        assert board.start(payload)["config"]["reward_devices"]["serial"] == effective
        assert board.snapshot()["reward_device"]["params"] == effective
    finally:
        board.close()


def test_panel_uses_extension_device_settings(
    isolated_registry: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    definitions = {
        kind: RewardCapabilities(
            kind, "pellet", 1, 10, default_magnitude=2,
            params=(Param("pellet_port", "serial_port", "COM3", HOST),),
        )
        for kind in ("pellet_primary", "pellet_other")
    }
    opened: list[dict] = []

    def factory(config, settings, directory):
        opened.append(settings)
        backend = DryRunRewardBackend()
        backend.capabilities = definitions[config.reward]
        backend.device_id = config.reward
        return backend

    for kind, definition in definitions.items():
        register_backend(kind, definition, factory)
    board = station_for_catalog(
        reward="off",
        reward_devices={
            "pellet_primary": {"pellet_port": "COM7"},
            "pellet_other": {"pellet_port": "COM8"},
        },
    )
    register_backend(
        "late_device",
        RewardCapabilities("late_device", "pellet", 1, 10),
        lambda *_: OffRewardBackend(),
    )
    try:
        form = _get(board, "/api/config")
        assert form["devices"]["reward"] == {
            "pellet_primary": {"pellet_port": "COM7"},
            "pellet_other": {"pellet_port": "COM8"},
            "off": {},
        }
        assert "late_device" not in form["schema"]["devices"]["reward"]["devices"]

        selected = {"values": {"reward": "pellet_primary"}}
        status, result = _post(board, "/api/reward/test", selected)
        assert status == 200 and result["status"] == "simulated"
        assert opened == [{"pellet_port": "COM7"}]

        status, result = _post(board, "/api/start", selected)
        assert status == 200, result
        run_config = result["config"]
        assert run_config["reward_devices"]["pellet_primary"] == {"pellet_port": "COM7"}
        assert run_config["reward_magnitude"] == 2
    finally:
        board.close()


def test_panel_self_test_skips_inactive_extension(isolated_registry: None) -> None:
    factory = Mock()
    register_backend(
        "inactive", RewardCapabilities("inactive", "pulse_ms", 0, 0, active=False), factory
    )
    board = station_for_catalog()
    try:
        status, result = _post(board, "/api/reward/test", {"values": {"reward": "inactive"}})
        assert status == 200 and result["backend"] == "inactive"
        factory.assert_not_called()
    finally:
        board.close()


def test_readonly_panel_blocks_reward_operations(monkeypatch: pytest.MonkeyPatch) -> None:
    open_serial = Mock(return_value=FakePort())
    log_simulated_reward = Mock()
    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    monkeypatch.setattr(
        "bci_mi_paradigm.reward.self_test.log_simulated_reward", log_simulated_reward
    )
    ports = [{"device": "COM7", "description": "Test device"}]
    monkeypatch.setattr("bci_mi_paradigm.panel.schema.serial_ports", lambda: ports)
    board = make_station(control=False)
    try:
        for path, request in (
            ("/api/reward/test", {"values": {"reward": "serial"}}),
            ("/api/reward/test", {"values": {"reward": "test"}}),
            ("/api/devices/validate", {"devices": serial_devices(port="COM7")}),
        ):
            status, payload = _post(board, path, request)
            assert status == 409
            assert "只读" in payload["error"]

        open_serial.assert_not_called()
        log_simulated_reward.assert_not_called()
        state = _get(board, "/api/state")
        assert state["control"] is False
        assert state["reward_device"]["params"]["port"] == "COM3"
        assert "ports" not in state["reward_device"]
        assert _get(board, "/api/config")["options"]["serial_ports"] == ports
    finally:
        board.close()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("pin", 13.9),
        ("pin", True),
        ("pin", "8"),
        ("baud", 12),
        ("port", None),
        ("port", 123),
    ],
)
def test_panel_rejects_invalid_hardware_before_opening_serial(
    station: Station, monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    open_serial = Mock(return_value=FakePort())
    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    status, result = _post(
        station, "/api/reward/test", {"devices": serial_devices(**{field: value})}
    )
    assert status == 400
    assert result["field"] == f"reward_devices.serial.{field}"
    open_serial.assert_not_called()


def test_panel_rejects_blank_serial_port_before_opening_serial(
    station: Station, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_serial = Mock(return_value=FakePort())
    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    status, result = _post(station, "/api/reward/test", {"devices": serial_devices(port="")})
    assert status == 400
    assert result["field"] == "reward_devices.serial.port"
    assert "must not be empty" in result["error"]
    open_serial.assert_not_called()


def test_panel_json_error_is_valid_json(
    station: Station, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "bci_mi_paradigm.panel.server.config_payload",
        lambda _station, *, read_only=False: {"reward_magnitude": float("nan")},
    )
    with pytest.raises(urllib.error.HTTPError) as failure:
        urllib.request.urlopen(_url(station, "/api/config"), timeout=5)
    with failure.value as response:
        assert response.code == 500
        assert set(json.loads(response.read())) == {"error"}


def test_reward_self_test_in_dry_run_mode(station: Station) -> None:
    status, payload = _post(
        station,
        "/api/reward/test",
        {"values": {"reward": "test", "reward_magnitude": 40}},
    )
    assert status == 200
    assert payload["backend"] == "test"
    assert payload["command"] == ""
    assert payload["magnitude"] == 40.0
    assert payload["unit"] == "pulse_ms"
    assert payload["status"] == "simulated"


def test_reward_self_test_reports_a_closed_port(monkeypatch: pytest.MonkeyPatch) -> None:
    board = make_station(base=make_resolved(reward_devices={"serial": {"port": "COM42"}}))
    try:
        def boom(*_a: object, **_k: object) -> None:
            raise OSError("port busy")

        monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", boom)
        status, payload = _post(board, "/api/reward/test", {"values": {"reward": "serial"}})
        assert status == 400
        assert "COM42" in payload["error"]
        assert "COM42" in (board.snapshot()["reward_device"]["error"] or "")
    finally:
        board.close()


def test_reward_configure_and_self_test(
    station: Station, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = FakePort()
    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", lambda *a, **k: port)

    # The self-test opens a temporary backend, sends, and closes it.
    status, payload = _post(
        station,
        "/api/reward/test",
        {
            "values": {"reward": "serial", "reward_magnitude": 40},
            "devices": serial_devices(port="COM_TEST", baud=115200),
        },
    )
    assert status == 200
    assert payload["params"] == {"port": "COM_TEST", "baud": 115200, "pin": 13}
    assert payload["command"] == "35 6E 28 00"
    assert payload["status"] in {"queued", "dispatched"}
    expected = bytes((0x35, 0x6E, 0x28, 0x00))
    assert port.wait_for(expected) == [expected]
    assert port.closed is True


def test_panel_reward_port_applies_to_the_session(station: Station) -> None:
    config = station.start(
        {
            "values": {"reward": "serial"},
            "devices": serial_devices(port="COM_TEST", baud=115200),
        }
    )
    assert config["config"]["reward_devices"]["serial"] == {
        "port": "COM_TEST",
        "baud": 115200,
        "pin": 13,
    }


@pytest.fixture
def demo_station(isolated_registry: None) -> Iterator[Station]:
    capabilities = RewardCapabilities(
        "demo",
        "pulse_ms",
        0.0,
        5000.0,
        params=(
            Param("demo_port", "str", "COM1", HOST, form=Form("设备口")),
            Param("demo_gain", "int", 2, HOST, min=1, max=9, form=Form("增益")),
            Param("demo_scale", "float", 1.0, HOST, min=0, max=10, form=Form("比例")),
        ),
    )
    register_backend("demo", capabilities, lambda _cfg, _device, _dir: OffRewardBackend())
    board = station_for_catalog()
    try:
        yield board
    finally:
        board.close()


def test_panel_start_carries_device_params(demo_station: Station) -> None:
    station = demo_station
    assert resolve_current(reward="demo", reward_magnitude=0).config.reward_magnitude == 0

    status, payload = _post(
        station, "/api/start",
        {"values": {"reward": "demo"}, "devices": {"reward": {"demo": {"demo_scale": float("nan")}}}},
    )
    assert status == 400
    assert "must be finite" in payload["error"]
    assert payload["field"] == "reward_devices.demo.demo_scale"

    status, payload = _post(
        station,
        "/api/start",
        {
            "values": {"reward": "demo", "reward_magnitude": 0},
            "devices": {"reward": {"demo": {"demo_port": "COM9"}}},
        },
    )
    assert status == 200
    assert payload["config"]["reward_magnitude"] == 0
    assert payload["config"]["reward_devices"]["demo"] == {
        "demo_port": "COM9",
        "demo_gain": 2,
        "demo_scale": 1.0,
    }


def test_panel_validates_device_dialog_without_opening_hardware(
    station: Station, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_serial = Mock()
    monkeypatch.setattr(reward_sink, "_open_serial", open_serial)
    path = "/api/devices/validate"
    status, body = _post(station, path, {
        "values": {"reward": "serial"}, "devices": serial_devices(pin=8.5),
    })
    assert status == 400
    assert body["field"] == "reward_devices.serial.pin"
    assert "must be an integer" in body["error"]
    status, body = _post(station, path, {
        "values": {"reward": "serial"}, "devices": serial_devices(pin=8),
    })
    assert status == 200
    assert body["reward"] == {"kind": "serial", "params": {"port": "COM3", "baud": 115200, "pin": 8}}
    open_serial.assert_not_called()
    assert station.snapshot()["status"] == "idle"
    assert station.draft.config.device("reward")["pin"] == 13


def test_device_rule_checks_effective_parameters_before_opening_hardware(
    isolated_registry: None,
) -> None:
    calls: list[ResolvedRewardConfig] = []

    def validate_config(config: ResolvedRewardConfig) -> None:
        calls.append(config)
        mode = config.device_settings["mode"]
        required_baud = {"legacy": 9600, "fast": 115200}[mode]
        if config.device_settings["baud"] != required_baud:
            raise ValueError(f"{mode} requires baud {required_baud}")
        if mode == "legacy" and config.magnitude > 3:
            raise ValueError("legacy mode supports up to 3 pellets")

    capabilities = RewardCapabilities(
        "validated_pellet", "pellet", 1, 5, default_magnitude=2,
        params=(
            Param("mode", "str", "legacy", HOST, choices=("legacy", "fast")),
            Param("baud", "int", 9600, HOST, min=9600, max=115200),
        ),
        validate_config=validate_config,
    )
    backend = DryRunRewardBackend()
    backend.capabilities = capabilities
    backend.device_id = capabilities.kind
    factory = Mock(return_value=backend)
    register_backend(capabilities.kind, capabilities, factory)
    section = {"validated_pellet": {"baud": 115200}}

    # A device that is not selected is only type-checked.
    resolve_current(reward="off", reward_devices=section)
    assert not calls
    with pytest.raises(ConfigError, match="legacy requires baud 9600") as error:
        resolve_current(reward=capabilities.kind, reward_devices=section)
    assert error.value.path == "reward_devices.validated_pellet"
    assert calls[-1].device_settings == {"mode": "legacy", "baud": 115200}
    assert (calls[-1].unit, calls[-1].magnitude) == ("pellet", 2)
    with pytest.raises(TypeError):
        calls[-1].device_settings["baud"] = 9600  # type: ignore[index]
    factory.assert_not_called()

    board = station_for_catalog(reward="off", reward_devices=section)
    try:
        payload: dict[str, Any] = {
            "values": {"reward": capabilities.kind, "reward_magnitude": 3},
        }
        dialog = "/api/devices/validate"
        for endpoint in (dialog, "/api/start", "/api/reward/test"):
            status, result = _post(board, endpoint, payload)
            assert status == 400
            assert result["field"] == "reward_devices.validated_pellet"
            assert "legacy requires baud 9600" in result["error"]
        fixed = {**payload, "devices": {"reward": {"validated_pellet": {"baud": 9600}}}}
        status, result = _post(
            board, dialog, {**fixed, "values": {**payload["values"], "reward_magnitude": 4}}
        )
        assert status == 400
        assert "legacy mode supports up to 3 pellets" in result["error"]
        checked = len(calls)
        invalid_field = {**fixed, "devices": {"reward": {"validated_pellet": {"baud": 9600.5}}}}
        status, result = _post(board, dialog, invalid_field)
        assert status == 400
        assert result["field"] == "reward_devices.validated_pellet.baud"
        assert len(calls) == checked
        assert board.snapshot()["status"] == "idle"
        factory.assert_not_called()

        status, result = _post(board, dialog, fixed)
        assert status == 200
        assert result["reward"] == {
            "kind": "validated_pellet", "params": {"mode": "legacy", "baud": 9600},
        }
        status, result = _post(board, "/api/reward/test", fixed)
        assert status == 200 and result["status"] == "simulated"
        assert calls[-1].magnitude == 3 and calls[-1].unit == "pellet"
        factory.assert_called_once()
        assert factory.call_args.args[1] == {"mode": "legacy", "baud": 9600}
        factory.reset_mock()
        assert _post(board, "/api/start", fixed)[0] == 200
        # A queued session owns the device: no self-test until it is done.
        assert _post(board, "/api/reward/test", fixed)[0] == 409
        factory.assert_not_called()
    finally:
        board.close()


def test_panel_rejects_unknown_device_param(station: Station) -> None:
    status, payload = _post(
        station,
        "/api/start",
        {"values": {"reward": "test"}, "devices": serial_devices(bogus=1)},
    )
    assert status == 400
    assert "unknown parameter" in payload["error"]
    assert payload["field"] == "reward_devices.serial.bogus"


@pytest.mark.parametrize("ratio", [2.9, True, "2"])
def test_panel_rejects_noninteger_reward_ratio(station: Station, ratio: object) -> None:
    status, result = _post(
        station,
        "/api/start",
        {"values": {"reward": "test", "reward_policy": "ratio", "reward_ratio": ratio}},
    )
    assert status == 400
    assert "must be an integer" in result["error"]
    assert result["field"] == "reward_ratio"


def test_panel_rejects_nonstring_reward_device(station: Station) -> None:
    status, result = _post(station, "/api/start", {"values": {"reward": 123}})
    assert status == 400
    assert "must be a string" in result["error"]
    assert result["field"] == "reward"


def test_panel_rejects_out_of_range_reward_magnitude(station: Station) -> None:
    status, payload = _post(
        station,
        "/api/start",
        {"values": {"reward": "test", "reward_magnitude": 65536}},
    )
    assert status == 400
    assert "outside [1, 65535] for reward device 'test'" in payload["error"]


@pytest.mark.parametrize("magnitude", [0, 50])
def test_panel_off_start_accepts_any_finite_magnitude(station: Station, magnitude: int) -> None:
    status, payload = _post(
        station,
        "/api/start",
        {"values": {"reward": "off", "reward_magnitude": magnitude}},
    )
    assert status == 200
    assert payload["config"]["reward"] == "off"
    assert payload["config"]["reward_magnitude"] == magnitude


def test_reward_self_test_opens_the_configured_port(
    station: Station, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise OSError("no such port")

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", boom)
    status, payload = _post(station, "/api/reward/test", {"values": {"reward": "serial"}})
    assert status == 400
    assert "无法打开奖励串口" in payload["error"]


def test_reward_self_test_with_rewards_off(station: Station) -> None:
    status, payload = _post(station, "/api/reward/test", {"values": {"reward": "off"}})
    assert status == 200
    assert payload["backend"] == "off"
