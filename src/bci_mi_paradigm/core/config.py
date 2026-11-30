"""Shared experiment configuration.

The configuration is deliberately a plain frozen dataclass so that every
setting is explicit, validated once, and easy to serialise next to the data.
Settings can come from a TOML file, the command line, or both (the command
line wins).

This module holds only what every paradigm inherits: session identity, block
flow, display, input devices, markers, reward and the web panel.  A paradigm
subclasses :class:`BaseConfig` with its own design fields (for example the
grid geometry and selection rule of the web-grid paradigm).
"""

from __future__ import annotations

import dataclasses
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

from .settings import (
    CONFIG_FILE_FIELDS,
    DEVICE_FIELDS,
    EXPERIMENT_FIELDS,
    MAX_REWARD_PIN,
    MIN_REWARD_PIN,
    THEMES,
)

_SAFE_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_INPUT_MODES = ("mouse", "demo", "joystick", "lsl")
_LANGUAGES = ("zh", "en")


@dataclass(frozen=True)
class BaseConfig:
    """All paradigm-independent parameters of one experimental session."""

    # --- identity / files -------------------------------------------------
    subject: str = "sub-01"
    session: str = ""  # empty -> local timestamp
    output_dir: Path = field(default_factory=lambda: Path("data"))
    language: str = "zh"
    font: str = ""  # empty -> use the selected theme's font
    theme: str = "dark"  # dark | classic

    # --- block / session flow ---------------------------------------------
    blocks: int = 1  # number of blocks in the session
    block_rest: float = 10.0  # blank rest between blocks, seconds
    max_seconds: float = 300.0  # per-block time limit; 0 disables
    countdown_seconds: float = 2.0
    seed: int = 20261107
    require_clean_git: bool = False  # abort if the worktree is not clean

    # --- input ------------------------------------------------------------
    input: str = "mouse"  # mouse | demo | joystick | lsl
    demo_speed: float = 2.2  # normalised units per second

    # serial hall-effect joystick (input = "joystick")
    joystick_port: str = ""  # e.g. COM4 (Windows) or /dev/ttyUSB0
    joystick_baud: int = 9600
    joystick_address: int = 0  # 0 = universal 9-byte frame; 1..64 = bus mode
    joystick_speed: float = 560.0  # pixels/s at full deflection
    joystick_speed_factor: float = 1.0  # multiplier; 1.0 = joystick_speed
    joystick_stale_after: float = 0.4  # periodic stream watchdog, seconds

    # LSL velocity decoder (input = "lsl")
    lsl_velocity_stream: str = "BcimiVelocity"
    lsl_velocity_type: str = "Velocity"
    # total name+type resolve timeout, seconds
    lsl_velocity_timeout: float = 5.0
    lsl_velocity_stale_after: float = 1.0

    # --- display ----------------------------------------------------------
    fullscreen: bool = True
    window_width: int = 1280
    window_height: int = 800
    screen: int = 0
    hide_cursor: bool = True
    auto_exit: bool = False

    # --- event markers ----------------------------------------------------
    lsl: bool = False
    lsl_stream: str = "BcimiMarkers"

    # --- LSL state stream (started from the web panel) -------------------
    lsl_state: bool = False  # publish the state stream automatically
    lsl_state_stream: str = "BcimiState"
    lsl_state_rate: float = 10.0  # snapshots per second

    # --- reward -----------------------------------------------------------
    # reward selects the device backend (registry in reward/sink.py);
    # reward_policy decides *when*, magnitude/unit describe *how much*.
    # reward_pin is the timed-TTL output pin of the serial pump.
    reward: str = "serial"  # selected reward-device kind
    reward_policy: str = "per_hit"  # per_hit | ratio | none
    reward_ratio: int = 2  # used by the "ratio" policy (FR-n)
    reward_magnitude: float = 50.0  # physical quantity requested per payout
    reward_unit: str = "pulse_ms"  # physical unit of reward_magnitude
    reward_port: str = "COM3"
    reward_baud: int = 115200
    reward_pin: int = 13  # timed-TTL output pin
    reward_device_config: dict[str, Any] = field(default_factory=dict)

    # --- live web dashboard -----------------------------------------------
    dashboard: bool = True
    dashboard_host: str = "127.0.0.1"  # "0.0.0.0" = reachable from the LAN
    dashboard_port: int = 8765
    dashboard_open: bool = True  # open a browser tab automatically

    # --- metadata used by the serialisers and by a paradigm ---------------
    title: ClassVar[str] = "bci-mi-paradigm"
    experiment_fields: ClassVar[frozenset[str]] = EXPERIMENT_FIELDS
    device_fields: ClassVar[frozenset[str]] = DEVICE_FIELDS
    config_fields: ClassVar[frozenset[str]] = CONFIG_FILE_FIELDS

    def __post_init__(self) -> None:
        if isinstance(self.output_dir, str):
            object.__setattr__(self, "output_dir", Path(self.output_dir))

    # ------------------------------------------------------------------
    @classmethod
    def from_toml(cls, path: str | Path) -> BaseConfig:
        """Load a configuration from a flat TOML file.

        Only top-level ``key = value`` pairs are accepted; sections are
        rejected so every file has exactly one shape.  Unknown keys are
        rejected so typos cannot silently change a session.
        """
        return cls.from_dict(read_config_table(path, cls))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BaseConfig:
        """Build and validate a configuration from a flat key/value mapping."""
        config = cls(**dict(data))
        config.validate()
        return config

    # ------------------------------------------------------------------
    def validate(self) -> None:
        """Raise ``ValueError`` when a setting cannot produce a valid run."""
        if not _SAFE_LABEL.match(self.subject):
            raise ValueError("subject must match [A-Za-z0-9][A-Za-z0-9._-]*")
        if self.session and not _SAFE_LABEL.match(self.session):
            raise ValueError("session must match [A-Za-z0-9][A-Za-z0-9._-]*")
        if self.language not in _LANGUAGES:
            raise ValueError(f"language must be one of {_LANGUAGES}")
        if self.font and not self.font.strip():
            raise ValueError("font must not be whitespace")
        if self.theme not in THEMES:
            raise ValueError(f"theme must be one of {THEMES}")
        if not 1 <= self.blocks <= 100:
            raise ValueError("blocks must be between 1 and 100")
        if not 0 <= self.block_rest <= 600:
            raise ValueError("block_rest must be between 0 and 600 s")
        if self.max_seconds < 0:
            raise ValueError("max_seconds must be >= 0")
        if not 0 <= self.countdown_seconds <= 10:
            raise ValueError("countdown_seconds must be between 0 and 10 s")
        if self.input not in _INPUT_MODES:
            raise ValueError(f"input must be one of {_INPUT_MODES}")
        if self.demo_speed <= 0:
            raise ValueError("demo_speed must be > 0")
        if not 300 <= self.joystick_baud <= 2_000_000:
            raise ValueError("joystick_baud must be between 300 and 2000000")
        if not 0 <= self.joystick_address <= 64:
            raise ValueError("joystick_address must be between 0 and 64")
        if self.joystick_speed <= 0:
            raise ValueError("joystick_speed must be > 0")
        if self.joystick_speed_factor <= 0:
            raise ValueError("joystick_speed_factor must be > 0")
        if self.joystick_stale_after <= 0:
            raise ValueError("joystick_stale_after must be > 0")
        if self.input == "joystick" and not self.joystick_port.strip():
            raise ValueError("joystick_port must be set when input = 'joystick'")
        if self.lsl_velocity_timeout <= 0:
            raise ValueError("lsl_velocity_timeout must be > 0")
        if self.lsl_velocity_stale_after <= 0:
            raise ValueError("lsl_velocity_stale_after must be > 0")
        if self.input == "lsl" and not (
            self.lsl_velocity_stream.strip() and self.lsl_velocity_type.strip()
        ):
            raise ValueError(
                "lsl_velocity_stream and lsl_velocity_type must both be set "
                "when input = 'lsl'"
            )
        if self.window_width < 640 or self.window_height < 480:
            raise ValueError("window must be at least 640x480")
        if not self.lsl_stream.strip():
            raise ValueError("lsl_stream must not be empty")
        if not self.lsl_state_stream.strip():
            raise ValueError("lsl_state_stream must not be empty")
        if not 0.5 <= self.lsl_state_rate <= 100:
            raise ValueError("lsl_state_rate must be between 0.5 and 100 Hz")
        if self.lsl_state_stream == self.lsl_stream:
            raise ValueError("lsl_state_stream must differ from lsl_stream")
        if not 0 <= self.dashboard_port <= 65535:
            raise ValueError("dashboard_port must be between 0 and 65535")
        if not self.dashboard_host.strip():
            raise ValueError("dashboard_host must not be empty")
        if not self.reward.strip():
            raise ValueError("reward device must not be empty")
        if self.reward_policy not in ("per_hit", "ratio", "none"):
            raise ValueError("reward_policy must be one of ('per_hit', 'ratio', 'none')")
        if not 1 <= self.reward_ratio <= 100:
            raise ValueError("reward_ratio must be between 1 and 100")
        if self.reward != "off" and self.reward_magnitude <= 0:
            raise ValueError("reward_magnitude must be > 0")
        if not self.reward_unit.strip():
            raise ValueError("reward_unit must not be empty")
        if self.reward == "serial":
            if not self.reward_port.strip():
                raise ValueError("reward_port must not be empty in serial mode")
            if not 300 <= self.reward_baud <= 2_000_000:
                raise ValueError("reward_baud must be between 300 and 2000000")
            if not MIN_REWARD_PIN <= self.reward_pin <= MAX_REWARD_PIN:
                raise ValueError(
                    f"reward_pin must be between {MIN_REWARD_PIN} and {MAX_REWARD_PIN}"
                )
        if not isinstance(self.reward_device_config, Mapping):
            raise ValueError("reward_device_config must be a table")

    # ------------------------------------------------------------------
    @property
    def session_id(self) -> str:
        return self.session or datetime.now().strftime("%Y%m%d-%H%M%S")

    @property
    def data_dir(self) -> Path:
        return self.output_dir / self.subject / f"ses-{self.session_id}"

    def to_dict(self) -> dict[str, Any]:
        data = dataclasses.asdict(self)
        data["output_dir"] = str(self.output_dir)
        return data

    def to_toml(self, *, role: str = "config") -> str:
        """Serialise the configuration as a flat TOML file.

        ``role="config"`` (the default) writes experiment and startup keys and
        can be passed to ``--config``.  ``role="device"`` writes device keys
        for ``--device-config``.  ``role="all"`` writes every field as a
        snapshot; neither CLI flag accepts that file on its own.
        """
        roles: dict[str, frozenset[str] | None] = {
            "config": type(self).config_fields,
            "device": type(self).device_fields,
            "all": None,
        }
        try:
            allowed = roles[role]
        except KeyError:
            raise ValueError(
                f"unknown TOML role {role!r}; use one of {tuple(roles)}"
            ) from None
        data = self.to_dict()
        if allowed is not None:
            data = {
                name: value for name, value in data.items() if name in allowed
            }
        lines = [f"# {type(self).title} configuration ({role})", ""]
        for name, value in data.items():
            lines.append(f"{name} = {_toml_value(value)}")
        return "\n".join(lines) + "\n"

    def save_toml(self, path: str | Path, *, role: str = "config") -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_toml(role=role), encoding="utf-8")
        return path


def read_config_table(
    path: str | Path, config_class: type[BaseConfig] = BaseConfig
) -> dict[str, Any]:
    """Parse a flat TOML configuration table for ``config_class``.

    Nested tables (``[web_grid]``, ``[reward]``, ``[device]`` ...) and unknown
    keys are rejected: a file must use exactly one shape, and every key must
    be a real setting of the selected paradigm.  ``reward_device_config`` is
    the single allowed inline table; it carries private backend settings.
    """
    path = Path(path)
    data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    nested = sorted(
        name
        for name, value in data.items()
        if isinstance(value, Mapping) and name != "reward_device_config"
    )
    if nested:
        labels = ", ".join(f"[{name}]" for name in nested)
        raise ValueError(f"{path}: {labels} tables are not supported; use flat keys")
    known = {field.name for field in dataclasses.fields(config_class)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(
            f"{path}: unknown configuration key(s): {', '.join(unknown)}"
        )
    return data


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, Mapping):
        items = ", ".join(
            f"{key} = {_toml_value(item)}" for key, item in value.items()
        )
        return "{ " + items + " }"
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'
