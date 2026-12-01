from __future__ import annotations

import dataclasses
import tomllib
from pathlib import Path

import pytest

from bci_mi_paradigm.core.config import read_config_table
from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.reward import sink as reward_sink
from bci_mi_paradigm.paradigms.web_grid.settings import (
    BOOTSTRAP_FIELDS,
    CONFIG_FILE_FIELDS,
    DEVICE_FIELDS,
    EXPERIMENT_FIELDS,
    FIELD_SCOPES,
    SCOPE_BOOTSTRAP,
    SCOPE_DEVICE,
    SCOPE_EXPERIMENT,
)


def test_defaults_are_valid() -> None:
    config = WebGridConfig()
    config.validate()
    assert config.rows == 12 and config.cols == 12
    assert config.fullscreen is True
    assert config.joystick_speed_factor == 1.0
    assert config.joystick_invert_x is False
    assert config.joystick_invert_y is False
    assert config.data_dir.parts[-2] == "sub-01"
    assert config.data_dir.name.startswith("ses-")


def test_every_config_field_has_exactly_one_scope() -> None:
    fields = {field.name for field in dataclasses.fields(WebGridConfig)}
    assert set(FIELD_SCOPES) == fields
    assert not (BOOTSTRAP_FIELDS & EXPERIMENT_FIELDS)
    assert not (BOOTSTRAP_FIELDS & DEVICE_FIELDS)
    assert not (EXPERIMENT_FIELDS & DEVICE_FIELDS)
    assert FIELD_SCOPES["dashboard_host"] == SCOPE_BOOTSTRAP
    assert FIELD_SCOPES["rows"] == SCOPE_EXPERIMENT
    assert FIELD_SCOPES["joystick_port"] == SCOPE_DEVICE


def test_theme_defaults_and_validation() -> None:
    assert WebGridConfig().theme == "dark"
    assert WebGridConfig().font == ""
    WebGridConfig(theme="classic").validate()
    with pytest.raises(ValueError, match="theme"):
        WebGridConfig(theme="neon").validate()


def test_default_toml_covers_experiment_and_startup() -> None:
    project_root = Path(__file__).resolve().parents[1]
    data = tomllib.loads(
        (project_root / "configs" / "default.toml").read_text(encoding="utf-8")
    )
    assert set(data) == set(CONFIG_FILE_FIELDS)

    defaults = WebGridConfig()
    for name in CONFIG_FILE_FIELDS:
        expected = getattr(defaults, name)
        if name == "output_dir":
            expected = str(expected)
        assert data[name] == expected, name


def test_device_example_modules_partition_device_fields() -> None:
    configs = Path(__file__).resolve().parents[1] / "configs"
    modules = (
        "velocity_input.example.toml",
        "reward.example.toml",
        "lsl_outputs.example.toml",
    )
    seen: set[str] = set()
    for name in modules:
        data = tomllib.loads((configs / name).read_text(encoding="utf-8"))
        assert not (set(data) & seen), f"{name} overlaps another module"
        seen |= set(data)
    serial_fields = {"reward_port", "reward_baud", "reward_pin"}
    assert seen == set(DEVICE_FIELDS)
    reward = tomllib.loads((configs / "reward.example.toml").read_text(encoding="utf-8"))
    assert set(reward["reward_device_config"]["serial"]) == serial_fields


@pytest.mark.parametrize("mode", ["serial", "test"])
@pytest.mark.parametrize("magnitude", [0, 65536])
def test_direct_toml_load_rejects_out_of_range_builtin_strength(
    tmp_path: Path, mode: str, magnitude: int
) -> None:
    path = tmp_path / "experiment.toml"
    path.write_text(
        f'reward = "{mode}"\nreward_magnitude = {magnitude}\n', encoding="utf-8"
    )
    with pytest.raises(ValueError, match=r"reward_magnitude .* is outside"):
        WebGridConfig.from_toml(path)


def test_reward_device_config_inline_table_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reward_sink, "_REGISTRATIONS", reward_sink._REGISTRATIONS.copy())
    reward_sink.register_backend(
        "pellet",
        reward_sink.RewardCapabilities(
            "pellet", "pellet", 1, 10,
            config_fields=(
                reward_sink.DeviceConfigField("pellet_port", "Port", "serial_port", "COM3"),
                reward_sink.DeviceConfigField("pellet_baud", "Baud", "int", 115200),
                reward_sink.DeviceConfigField("pellet_timeout_ms", "Timeout", "int", 1000),
            ),
        ),
        lambda *_: reward_sink.OffRewardBackend(),
    )
    path = tmp_path / "device.toml"
    config = WebGridConfig(
        reward="pellet",
        reward_unit="pellet",
        reward_magnitude=2,
        reward_device_config={
            "pellet": {
                "pellet_port": "COM5",
                "pellet_baud": 115200,
                "pellet_timeout_ms": 1500,
            },
        },
    )
    config.save_toml(path, role="device")
    table = read_config_table(path, WebGridConfig)
    assert table["reward_device_config"] == config.reward_device_config
    loaded = WebGridConfig.from_dict(
        {**config.to_dict(), **table}, reward_schemas=reward_sink.get_reward_catalog().schemas
    )
    assert loaded.reward_device_config == config.reward_device_config


def test_to_toml_all_writes_every_field() -> None:
    data = tomllib.loads(WebGridConfig().to_toml(role="all"))
    fields = {field.name for field in dataclasses.fields(WebGridConfig)}
    assert set(data) == fields


def test_to_toml_rejects_unknown_role() -> None:
    with pytest.raises(ValueError, match="unknown TOML role"):
        WebGridConfig().to_toml(role="everything")


def test_toml_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """
        subject = "sub-07"
        rows = 12
        cols = 12
        targets = 80
        max_seconds = 600.0
        input = "demo"
        selection = "dwell"
        dwell_time = 0.8
        trial_timeout = 10.0
        output_dir = "results"
        """,
        encoding="utf-8",
    )
    config = WebGridConfig.from_toml(path)
    assert config.subject == "sub-07"
    assert (config.rows, config.cols) == (12, 12)
    assert config.selection == "dwell"
    assert config.output_dir == Path("results")
    config.validate()


def test_top_level_toml_table_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('subject = "sub-02"\nrows = 4\n', encoding="utf-8")
    config = WebGridConfig.from_toml(path)
    assert config.subject == "sub-02"
    assert config.rows == 4


def test_unknown_toml_key_rejected(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("subject = 'x'\nrow = 4\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown configuration key"):
        WebGridConfig.from_toml(path)


@pytest.mark.parametrize(
    "body",
    [
        "[webgrid]\nrows = 8\n",
        "[reward]\nreward_port = 'COM3'\n",
        "[device]\njoystick_port = 'COM4'\n",
    ],
)
def test_toml_sections_are_rejected(tmp_path: Path, body: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError, match="tables are not supported"):
        WebGridConfig.from_toml(path)


@pytest.mark.parametrize(
    "overrides",
    [
        {"rows": 1},
        {"cols": 60},
        {"targets": 0},
        {"input": "invalid"},
        {"selection": "blink"},
        {"subject": "../escape"},
        {"selection": "dwell", "dwell_time": 0.0},
        {"selection": "dwell", "dwell_time": 2.0, "trial_timeout": 1.0},
        {"window_width": 320},
        {"input": "joystick"},  # port missing
        {"joystick_baud": 0},
        {"joystick_address": 65},
        {"joystick_speed": 0.0},
        {"joystick_speed_factor": 0.0},
        {"joystick_stale_after": 0.0},
        {"lsl_velocity_timeout": 0.0},
        {"lsl_velocity_stale_after": 0.0},
        {"input": "lsl", "lsl_velocity_stream": "", "lsl_velocity_type": ""},
        {"input": "lsl", "lsl_velocity_stream": ""},
        {"input": "lsl", "lsl_velocity_type": ""},
    ],
)
def test_invalid_settings_rejected(overrides: dict) -> None:
    config = dataclasses.replace(WebGridConfig(), **overrides)
    with pytest.raises(ValueError):
        config.validate()


def test_joystick_and_lsl_settings_validate() -> None:
    WebGridConfig(input="joystick", joystick_port="COM4").validate()
    WebGridConfig(
        input="joystick",
        joystick_port="/dev/ttyUSB0",
        joystick_baud=19200,
        joystick_address=3,
        joystick_speed=400.0,
        joystick_speed_factor=0.75,
        joystick_invert_x=True,
        joystick_invert_y=True,
        joystick_stale_after=0.6,
    ).validate()
    WebGridConfig(input="lsl").validate()
    WebGridConfig(
        input="lsl",
        lsl_velocity_stream="DecoderVelocity",
        lsl_velocity_type="Velocity",
        lsl_velocity_timeout=2.0,
        lsl_velocity_stale_after=0.5,
    ).validate()


def test_session_id_uses_explicit_value() -> None:
    config = WebGridConfig(subject="sub-01", session="run-03")
    assert config.session_id == "run-03"
    assert config.data_dir == Path("data") / "sub-01" / "ses-run-03"


def test_shipped_example_config_is_valid() -> None:
    path = Path(__file__).resolve().parents[1] / "configs" / "default.toml"
    config = WebGridConfig.from_toml(path)
    config.validate()
    assert config.rows == 12 and config.cols == 12
    assert config.input == "mouse"
    assert config.fullscreen is True
