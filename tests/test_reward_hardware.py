"""Reward hardware configuration, port discovery and the panel self-test."""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

import pytest

from bci_mi_paradigm.app.cli_args import (
    build_parser,
    load_config,
)
from bci_mi_paradigm.panel import Station
from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.reward.sink import (
    DeviceConfigField,
    DeliveryStatus,
    OffRewardBackend,
    RewardCapabilities,
    build_reward_backend,
    register_backend,
    serial_ports,
)


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------- reward TOML
def test_device_config_file_overrides_defaults(tmp_path: Path) -> None:
    path = write(
        tmp_path / "reward.toml",
        'reward_port = "COM7"\nreward_baud = 115200\n'
        "reward_pin = 13\n",
    )
    base = WebGridConfig()
    config = load_config(
        build_parser().parse_args(["--device-config", str(path)])
    )
    assert config.reward == base.reward == "serial"
    assert config.reward_port == "COM7"
    assert config.reward_baud == 115200
    assert config.reward_pin == 13
    # Unrelated settings are untouched.
    assert config.rows == base.rows


def test_device_config_rejects_unknown_keys(tmp_path: Path) -> None:
    path = write(tmp_path / "reward.toml", 'reward_prot = "COM1"\n')
    with pytest.raises(ValueError, match="unknown configuration key"):
        load_config(build_parser().parse_args(["--device-config", str(path)]))


def test_reward_keys_belong_in_device_config(tmp_path: Path) -> None:
    path = write(tmp_path / "config.toml", 'reward_port = "COM1"\n')
    with pytest.raises(ValueError, match="belong to device settings"):
        load_config(build_parser().parse_args(["--config", str(path)]))


def test_cli_device_config_and_precedence(tmp_path: Path) -> None:
    path = write(
        tmp_path / "reward.toml",
        'reward_port = "COM5"\n',
    )
    parser = build_parser()
    config = load_config(parser.parse_args(["--device-config", str(path)]))
    assert (config.reward, config.reward_port) == ("serial", "COM5")
    # Command line still wins over the file.
    config = load_config(
        parser.parse_args(["--device-config", str(path), "--reward", "off"])
    )
    assert config.reward == "off"


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ([], ("COM7", 9600, 8)),
        (["--reward-port", "COM9"], ("COM9", 9600, 8)),
        (
            ["--reward-port", "COM9", "--reward-baud", "57600", "--reward-pin", "12"],
            ("COM9", 57600, 12),
        ),
    ],
)
def test_cli_overrides_inline_serial_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list[str],
    expected: tuple[str, int, int],
) -> None:
    path = write(
        tmp_path / "reward.toml",
        'reward_device_config = { reward_port = "COM7", '
        "reward_baud = 9600, reward_pin = 8 }\n",
    )
    config = load_config(
        build_parser().parse_args(["--device-config", str(path), *flags])
    )
    opened: list[tuple[str, int]] = []

    def open_serial(port: str, baud: int, _write_timeout: float) -> FakePort:
        opened.append((port, baud))
        return FakePort()

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    backend = build_reward_backend(config)
    try:
        port, baud, pin = expected
        assert opened == [(port, baud)]
        assert backend.encode(50).audit.payload["pin"] == pin
    finally:
        backend.close()


def test_cli_dry_run_accepts_inline_serial_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = write(
        tmp_path / "reward.toml",
        'reward_device_config = { reward_port = "COM7", '
        "reward_baud = 0, reward_pin = -1 }\n",
    )

    def unexpected_serial(*_args: object) -> None:
        pytest.fail("dry run attempted to open the serial port")

    monkeypatch.setattr(
        "bci_mi_paradigm.reward.sink._open_serial", unexpected_serial
    )
    args = ["--device-config", str(path), "--reward", "test"]
    config = load_config(build_parser().parse_args(args))
    backend = build_reward_backend(config, tmp_path)
    try:
        reward = backend.encode(50)
        assert reward.audit.wire == ""
        assert backend.deliver(reward.transport) is DeliveryStatus.SIMULATED
    finally:
        backend.close()
    assert not (tmp_path / "reward_out.txt").exists()


def test_missing_device_config_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(
            build_parser().parse_args(
                ["--device-config", str(tmp_path / "nope.toml")]
            )
        )


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        (["--reward-magnitude", "50"], ("serial", 50.0)),
        (["--reward", "off"], ("off", 0.0)),
    ],
)
def test_reward_config_validates_after_cli_overrides(
    tmp_path: Path, flags: list[str], expected: tuple[str, float]
) -> None:
    path = write(
        tmp_path / "experiment.toml", 'reward = "serial"\nreward_magnitude = 0\n'
    )
    config = load_config(build_parser().parse_args(["--config", str(path), *flags]))
    assert (config.reward, config.reward_magnitude) == expected


def test_panel_distinguishes_simulated_rewards_from_serial_packets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    startup = {"reward_port": "COM7", "reward_baud": 38400, "reward_pin": 8}
    station = Station(
        "127.0.0.1",
        0,
        base_config=WebGridConfig(reward_device_config=startup),
        open_browser=False,
    )
    port = FakePort()
    opened: list[tuple[object, ...]] = []

    def open_serial(*args: object) -> FakePort:
        opened.append(args)
        return port

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    try:
        params = {"reward_magnitude": 257.5}
        serial = station.reward_self_test({**params, "reward": "serial"})
        dry_run = station.reward_self_test({**params, "reward": "test"})
        wire = "35 69 02 01"
        assert serial["command"] == wire
        assert dry_run["command"] == ""
        assert dry_run["status"] == "simulated"
        assert port.wait_for(bytes.fromhex(wire)) == [bytes.fromhex(wire)]

        direct = WebGridConfig(reward="test", reward_device_config=startup)
        session = WebGridConfig.from_dict(station.start({**params, "reward": "test"}))
        assert session.reward_device_config == {}
        for config in (direct, session):
            backend = build_reward_backend(config, tmp_path)
            try:
                assert backend.deliver(backend.encode(257.5).transport) is DeliveryStatus.SIMULATED
            finally:
                backend.close()
        assert not (tmp_path / "reward_out.txt").exists()
        assert len(opened) == 1
    finally:
        station.close()


def test_panel_merges_partial_reward_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    startup = {"reward_port": "COM7", "reward_baud": 38400, "reward_pin": 8}
    station = Station(
        "127.0.0.1",
        0,
        base_config=WebGridConfig(reward_device_config=startup),
        open_browser=False,
    )
    opened: list[tuple[str, int]] = []

    def open_serial(port: str, baud: int, _write_timeout: float) -> FakePort:
        opened.append((port, baud))
        return FakePort()

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    try:
        assert station.reward_status()["port"] == "COM7"
        assert station.reward_status()["baud"] == 38400
        station.connect_reward(port="COM8")
        assert station.disconnect_reward()["port"] == "COM7"
        assert station.reward_self_test({"reward_device_config": {}})["port"] == "COM7"

        payload = {"reward_device_config": {"reward_port": "COM9"}}
        result = station.reward_self_test(payload)
        assert opened == [("COM7", 38400), ("COM9", 38400)]
        assert result["command"] == "35 69 32 00"
        config = station.start(payload)
        effective = {**startup, "reward_port": "COM9"}
        assert config["reward_device_config"] == effective

        station._begin_run(WebGridConfig.from_dict(config), "web")
        assert station.reward_status()["port"] == "COM9"
        form = station.run_config()
        assert form["reward_device_config"] == effective
        assert form["base_reward_device_config"] == startup
    finally:
        station.close()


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


# ---------------------------------------------------------------- self-test
@pytest.fixture
def station(tmp_path: Path):
    board = Station(
        "127.0.0.1", 0, base_config=WebGridConfig(), open_browser=False
    )
    yield board
    board.close()


def _url(station: Station, path: str) -> str:
    return f"http://127.0.0.1:{station.port}{path}"


def test_config_endpoint_exposes_serial_ports(
    station: Station, monkeypatch: pytest.MonkeyPatch
) -> None:
    from serial.tools import list_ports

    class Port:
        device = "COM4"
        description = "Arduino Uno"

    monkeypatch.setattr(list_ports, "comports", lambda: [Port()])
    with urllib.request.urlopen(_url(station, "/api/config"), timeout=5) as response:
        payload = json.loads(response.read())
    assert payload["options"]["reward_port"][0]["device"] == "COM4"
    assert payload["reward_forms"]["serial"]["unit"] == "pulse_ms"
    assert payload["reward_forms"]["serial"]["magnitude"]["max"] == 65535
    serial_fields = payload["reward_forms"]["serial"]["config_fields"]
    assert [field["name"] for field in serial_fields] == [
        "reward_port",
        "reward_baud",
        "reward_pin",
    ]
    assert [field["type"] for field in serial_fields] == [
        "serial_port",
        "int",
        "int",
    ]
    assert serial_fields[1]["default"] == 115200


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


def test_reward_self_test_in_dry_run_mode(station: Station) -> None:
    status, payload = _post(
        station,
        "/api/reward/test",
        {"reward": "test", "reward_magnitude": 40, "reward_unit": "pulse_ms"},
    )
    assert status == 200
    assert payload["backend"] == "test"
    assert payload["command"] == ""
    assert payload["magnitude"] == 40.0
    assert payload["unit"] == "pulse_ms"
    assert payload["status"] == "simulated"


class FakePort:
    """Stands in for pyserial's Serial in the panel tests."""

    def __init__(self) -> None:
        self.written: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def wait_for(self, expected: bytes, timeout: float = 2.0) -> list[bytes]:
        """Wait for the sink's writer thread (writes are queued, not sync)."""
        deadline = time.monotonic() + timeout
        while self.written != [expected] and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.written

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def test_reward_self_test_reports_a_closed_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = Station(
        "127.0.0.1",
        0,
        base_config=WebGridConfig(reward="serial", reward_port="COM42"),
        open_browser=False,
    )
    try:
        def boom(*_a: object, **_k: object) -> None:
            raise OSError("port busy")

        monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", boom)
        status, payload = _post(board, "/api/reward/test", {"reward": "serial"})
        assert status == 400
        assert "COM42" in payload["error"]
        assert board.reward_status()["session_owned"] is True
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
            "reward": "serial",
            "reward_magnitude": 40,
            "reward_unit": "pulse_ms",
            "reward_device_config": {
                "reward_port": "COM_TEST",
                "reward_baud": 115200,
            },
        },
    )
    assert status == 200
    assert payload["port"] == "COM_TEST"
    assert payload["command"] == "35 6E 28 00"
    assert payload["status"] in {"queued", "dispatched"}
    expected = bytes((0x35, 0x6E, 0x28, 0x00))
    assert port.wait_for(expected) == [expected]
    assert port.closed is True


def test_panel_reward_port_applies_to_the_session(station: Station) -> None:
    config = station.start(
        {
            "reward": "serial",
            "reward_device_config": {
                "reward_port": "COM_TEST",
                "reward_baud": 115200,
            },
        }
    )
    assert config["reward_device_config"] == {
        "reward_port": "COM_TEST",
        "reward_baud": 115200,
        "reward_pin": 13,
    }


def test_reward_connect_rejects_a_bad_baud_rate(station: Station) -> None:
    status, payload = _post(
        station, "/api/reward/connect", {"port": "COM_TEST", "baud": 12}
    )
    assert status == 400
    assert "波特率" in payload["error"]


def test_panel_start_carries_device_config(station: Station) -> None:
    capabilities = RewardCapabilities(
        "demo",
        "pulse_ms",
        1.0,
        5000.0,
        config_fields=(
            DeviceConfigField("demo_port", "设备口", "text", "COM1"),
            DeviceConfigField("demo_gain", "增益", "int", 2, min=1, max=9),
        ),
    )
    register_backend(
        "demo", capabilities, lambda _cfg, _device, _dir: OffRewardBackend()
    )
    status, payload = _post(
        station,
        "/api/start",
        {
            "reward": "demo",
            "reward_unit": "pulse_ms",
            "reward_magnitude": 5,
            "reward_device_config": {"demo_port": "COM9"},
        },
    )
    assert status == 200
    assert payload["config"]["reward_device_config"] == {
        "demo_port": "COM9",
        "demo_gain": 2,
    }


def test_panel_rejects_unknown_device_config(station: Station) -> None:
    status, payload = _post(
        station,
        "/api/start",
        {
            "reward": "test",
            "reward_device_config": {"bogus": 1},
        },
    )
    assert status == 400
    assert "does not accept" in payload["error"]


def test_panel_rejects_out_of_range_reward_magnitude(station: Station) -> None:
    status, payload = _post(
        station,
        "/api/start",
        {"reward": "test", "reward_magnitude": 65536},
    )
    assert status == 400
    assert "reward_magnitude" in payload["error"]


def test_panel_off_start_accepts_zero_magnitude(station: Station) -> None:
    status, payload = _post(
        station,
        "/api/start",
        {"reward": "off", "reward_magnitude": 0},
    )
    assert status == 200
    assert payload["config"]["reward"] == "off"


def test_reward_self_test_opens_the_configured_port(
    station: Station, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise OSError("no such port")

    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", boom)
    status, payload = _post(station, "/api/reward/test", {"reward": "serial"})
    assert status == 400
    assert "无法打开奖励串口" in payload["error"]


def test_reward_panel_has_no_port_or_baud_fields(station: Station) -> None:
    """Port and baud rate are configured in TOML, not in the web UI."""
    with urllib.request.urlopen(_url(station, "/api/config"), timeout=5) as response:
        payload = json.loads(response.read())
    names = {field["name"] for field in payload["schema"]}
    assert "reward_port" not in names
    assert "reward_baud" not in names
    # The detected ports are still exposed, as read-only information.
    assert "reward_port" in payload["options"]


def test_reward_self_test_with_rewards_off(station: Station) -> None:
    status, payload = _post(station, "/api/reward/test", {"reward": "off"})
    assert status == 200
    assert payload["backend"] == "off"
