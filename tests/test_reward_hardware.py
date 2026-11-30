"""Reward hardware configuration, port discovery and the panel self-test."""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest

from bci_mi_paradigm.app.cli_args import (
    build_parser,
    load_config,
    load_config_resolved,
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


def test_editing_example_reward_port_sets_the_effective_port(tmp_path: Path) -> None:
    example = Path(__file__).resolve().parents[1] / "configs" / "reward.example.toml"
    template = example.read_text(encoding="utf-8")
    assert template.count('reward_port = "COM3"') == 1
    path = write(tmp_path / "reward.toml", template.replace('reward_port = "COM3"', 'reward_port = "COM7"'))
    config = load_config(build_parser().parse_args(["--device-config", str(path)]))
    assert config.reward_port == "COM7"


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
        'reward_port = ""\nreward_baud = 0\nreward_pin = -1\n'
        'reward_device_config = { reward_port = "COM7", '
        "reward_baud = 9600, reward_pin = 8 }\n",
    )
    direct = WebGridConfig.from_toml(path)
    assert (direct.reward_port, direct.reward_baud, direct.reward_pin) == ("COM7", 9600, 8)

    resolved = load_config_resolved(
        build_parser().parse_args(["--device-config", str(path), *flags])
    )
    config = resolved.config
    assert (config.reward_port, config.reward_baud, config.reward_pin) == expected
    for field, flag in (
        ("reward_port", "--reward-port"),
        ("reward_baud", "--reward-baud"),
        ("reward_pin", "--reward-pin"),
    ):
        assert resolved.config_files.get(field) == (None if flag in flags else str(path))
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


def test_cli_rejects_invalid_effective_serial_port(tmp_path: Path) -> None:
    path = write(
        tmp_path / "reward.toml",
        'reward_port = "COM7"\nreward_device_config = { reward_port = " " }\n',
    )
    parser = build_parser()
    args = ["--device-config", str(path)]
    with pytest.raises(ValueError, match="reward_port must not be empty"):
        load_config(parser.parse_args(args))
    assert load_config(parser.parse_args([*args, "--reward-port", "COM9"])).reward_port == "COM9"


@pytest.mark.parametrize(
    ("field", "raw"),
    [
        ("reward_pin", "13.9"),
        ("reward_pin", "true"),
        ("reward_baud", "115200.9"),
        ("reward_baud", "inf"),
        ("reward_port", "123"),
    ],
)
def test_cli_rejects_invalid_hardware_field(tmp_path: Path, field: str, raw: str) -> None:
    path = write(
        tmp_path / "reward.toml", f"reward_device_config = {{ {field} = {raw} }}\n"
    )
    with pytest.raises(ValueError, match=field):
        load_config(build_parser().parse_args(["--device-config", str(path)]))
    with pytest.raises(ValueError, match=field):
        WebGridConfig.from_toml(path)


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        ("reward_ratio = 2.9", "reward_ratio must be an integer"),
        ("reward_ratio = true", "reward_ratio must be an integer"),
        ("reward = 123", "reward device must be a string"),
    ],
)
def test_cli_rejects_wrong_reward_parameter_types(
    tmp_path: Path, setting: str, message: str
) -> None:
    path = write(tmp_path / "experiment.toml", setting + "\n")
    with pytest.raises(ValueError, match=message):
        load_config(build_parser().parse_args(["--config", str(path)]))


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_cli_rejects_nonfinite_reward_magnitude_when_off(value: str) -> None:
    with pytest.raises(ValueError, match="reward_magnitude must be finite"):
        load_config(build_parser().parse_args(["--reward", "off", f"--reward-magnitude={value}"]))


@pytest.mark.parametrize("toml", ["reward_baud = inf", "reward_device_config = { reward_pin = nan }"])
def test_cli_rejects_nonfinite_standby_reward_config(tmp_path: Path, toml: str) -> None:
    path = write(tmp_path / "reward.toml", toml)
    with pytest.raises(ValueError, match="finite"):
        load_config(build_parser().parse_args(["--reward", "off", "--device-config", str(path)]))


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


@pytest.mark.parametrize("mode", ["test", "off"])
@pytest.mark.parametrize("cli_port", [None, "COM6"])
def test_panel_selects_serial_with_startup_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    cli_port: str | None,
) -> None:
    path = write(
        tmp_path / "reward.toml",
        'reward_device_config = { reward_port = "COM7", '
        "reward_baud = 38400, reward_pin = 8 }\n",
    )
    args = ["--device-config", str(path), "--reward", mode]
    if cli_port is not None:
        args.extend(["--reward-port", cli_port])
    config = load_config(build_parser().parse_args(args))
    open_serial = Mock(side_effect=lambda *_: FakePort())
    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    build_reward_backend(config).close()
    open_serial.assert_not_called()

    expected_port = cli_port or "COM7"
    baseline = {"reward_port": expected_port, "reward_baud": 38400, "reward_pin": 8}
    board = Station("127.0.0.1", 0, base_config=config, open_browser=False)
    try:
        with urllib.request.urlopen(_url(board, "/api/config"), timeout=5) as response:
            form = json.loads(response.read())
        assert form["reward_device_config"] == {}
        assert form["base_reward_device_configs"]["serial"] == baseline

        payload = {"reward": "serial", "reward_device_config": {}}
        status, result = _post(board, "/api/reward/test", payload)
        assert status == 200
        assert result["port"] == expected_port
        assert result["command"] == "35 69 32 00"
        assert open_serial.call_args.args[:2] == (expected_port, 38400)

        payload["reward_device_config"] = {"reward_port": "COM9"}
        status, result = _post(board, "/api/reward/test", payload)
        assert status == 200
        assert result["command"] == "35 69 32 00"
        assert open_serial.call_args.args[:2] == ("COM9", 38400)

        status, result = _post(board, "/api/start", payload)
        assert status == 200
        assert result["config"]["reward_device_config"] == {
            **baseline, "reward_port": "COM9"
        }
    finally:
        board.close()


def test_readonly_panel_blocks_reward_operations(monkeypatch: pytest.MonkeyPatch) -> None:
    open_serial = Mock(return_value=FakePort())
    log_simulated_reward = Mock()
    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    monkeypatch.setattr(
        "bci_mi_paradigm.panel.state.log_simulated_reward", log_simulated_reward
    )
    ports = [{"device": "COM7", "description": "Test device"}]
    monkeypatch.setattr("bci_mi_paradigm.panel.state.serial_ports", lambda: ports)
    board = Station("127.0.0.1", 0, control=False, open_browser=False)
    try:
        for path, request in (
            ("/api/reward/test", {"reward": "serial"}),
            ("/api/reward/test", {"reward": "test"}),
            ("/api/reward/connect", {"port": "COM7", "baud": 38400}),
            ("/api/reward/disconnect", {}),
        ):
            status, payload = _post(board, path, request)
            assert status == 409
            assert "只读" in payload["error"]

        open_serial.assert_not_called()
        log_simulated_reward.assert_not_called()
        with urllib.request.urlopen(_url(board, "/api/state"), timeout=5) as response:
            state = json.loads(response.read())
        assert state["control"] is False
        assert state["reward_device"]["port"] == board.base_config.reward_port
        assert state["reward_device"]["ports"] == ports
    finally:
        board.close()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("reward_pin", 13.9),
        ("reward_pin", True),
        ("reward_baud", float("inf")),
        ("reward_port", None),
        ("reward_port", 123),
        ("reward_port", " "),
    ],
)
def test_panel_rejects_invalid_hardware_before_opening_serial(
    station: Station, monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    open_serial = Mock(return_value=FakePort())
    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    status, result = _post(
        station, "/api/reward/test", {"reward_device_config": {field: value}}
    )
    assert status == 400
    assert field in result["error"]
    open_serial.assert_not_called()


def test_panel_normalizes_serial_port(
    station: Station, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_serial = Mock(return_value=FakePort())
    monkeypatch.setattr("bci_mi_paradigm.reward.sink._open_serial", open_serial)
    status, result = _post(
        station, "/api/reward/test",
        {"reward_device_config": {"reward_port": " COM7 ", "reward_pin": "8"}},
    )
    assert status == 200
    assert result["port"] == "COM7"
    assert result["command"] == "35 69 32 00"
    assert open_serial.call_args.args[0] == "COM7"


def test_panel_json_error_is_valid_json(
    station: Station, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(station, "config_payload", lambda: {"reward_magnitude": float("nan")})
    with pytest.raises(urllib.error.HTTPError) as failure:
        urllib.request.urlopen(_url(station, "/api/config"), timeout=5)
    with failure.value as response:
        assert response.code == 500
        assert set(json.loads(response.read())) == {"error"}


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

    out_waiting = 0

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
        0.0,
        5000.0,
        config_fields=(
            DeviceConfigField("demo_port", "设备口", "text", "COM1"),
            DeviceConfigField("demo_gain", "增益", "int", 2, min=1, max=9),
            DeviceConfigField("demo_scale", "比例", "float", 1.0, min=0, max=10),
        ),
    )
    register_backend(
        "demo", capabilities, lambda _cfg, _device, _dir: OffRewardBackend()
    )
    config = load_config(build_parser().parse_args(["--reward", "demo", "--reward-magnitude", "0"]))
    assert config.reward_magnitude == 0

    status, payload = _post(
        station, "/api/start",
        {"reward": "demo", "reward_device_config": {"demo_scale": float("nan")}},
    )
    assert status == 400
    assert "demo_scale must be finite" in payload["error"]

    status, payload = _post(
        station,
        "/api/start",
        {
            "reward": "demo",
            "reward_unit": "pulse_ms",
            "reward_magnitude": 0,
            "reward_device_config": {"demo_port": "COM9"},
        },
    )
    assert status == 200
    assert payload["config"]["reward_magnitude"] == 0
    assert payload["config"]["reward_device_config"] == {
        "demo_port": "COM9",
        "demo_gain": 2,
        "demo_scale": 1.0,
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


@pytest.mark.parametrize("ratio", [2.9, True])
def test_panel_rejects_noninteger_reward_ratio(station: Station, ratio: object) -> None:
    status, result = _post(
        station,
        "/api/start",
        {"reward": "test", "reward_policy": "ratio", "reward_ratio": ratio},
    )
    assert status == 400
    assert "reward_ratio must be an integer" in result["error"]


def test_panel_rejects_nonstring_reward_device(station: Station) -> None:
    status, result = _post(station, "/api/start", {"reward": 123})
    assert status == 400
    assert "reward must be a string" in result["error"]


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
