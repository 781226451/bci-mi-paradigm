"""Configuration scopes for the framework's own, paradigm-independent settings.

The flat runtime object lives in :mod:`bci_mi_paradigm.core.config` (or in a
paradigm's own config subclass); this module only classifies where each shared
setting belongs, so the CLI, the panel and the documentation agree on which
values are session defaults, device settings or startup-only values.

A paradigm extends these sets with its own fields and exposes the merged
mappings; see :mod:`bci_mi_paradigm.paradigms.web_grid.settings`.
"""

from __future__ import annotations

DEFAULT_SOURCE = "default"
SOURCE_CONFIG = "config"
SOURCE_DEVICE = "device"
SOURCE_CLI = "cli"
SOURCE_WEBUI = "webui"

SCOPE_BOOTSTRAP = "bootstrap"
SCOPE_EXPERIMENT = "experiment"
SCOPE_DEVICE = "device"

# Visual themes implemented by the presentation layer.
THEMES = ("dark", "classic")

# Reward delivery modes, physical units and the range understood by the
# current backend family.  New units/backends should extend this contract.
REWARD_MODES = ("serial", "test", "off")
REWARD_UNITS = ("pulse_ms",)
MIN_REWARD_MAGNITUDE = 1.0
MAX_REWARD_MAGNITUDE = 65535.0
MIN_REWARD_PIN = 0
MAX_REWARD_PIN = 158

# Process/network settings: changing these requires restarting the panel.
BOOTSTRAP_FIELDS = frozenset(
    {
        "dashboard",
        "dashboard_host",
        "dashboard_port",
        "dashboard_open",
    }
)

# Experiment-design settings every paradigm inherits: session identity, block
# flow, display and input selection.  Safe to edit in the web panel.
EXPERIMENT_FIELDS = frozenset(
    {
        "subject",
        "session",
        "output_dir",
        "language",
        "font",
        "theme",
        "blocks",
        "block_rest",
        "max_seconds",
        "countdown_seconds",
        "seed",
        "require_clean_git",
        "input",
        "fullscreen",
        "window_width",
        "window_height",
        "screen",
        "hide_cursor",
        "auto_exit",
        "reward",
        "reward_policy",
        "reward_ratio",
        "reward_magnitude",
        "reward_unit",
    }
)

# Hardware/decoder settings: machine-local and usually edited in a device
# dialog rather than in the main form.
DEVICE_FIELDS = frozenset(
    {
        "demo_speed",
        "joystick_port",
        "joystick_baud",
        "joystick_address",
        "joystick_speed",
        "joystick_speed_factor",
        "joystick_stale_after",
        "lsl_velocity_stream",
        "lsl_velocity_type",
        "lsl_velocity_timeout",
        "lsl_velocity_stale_after",
        "lsl",
        "lsl_stream",
        "lsl_state",
        "lsl_state_stream",
        "lsl_state_rate",
        "reward_port",
        "reward_baud",
        "reward_pin",
        "reward_device_config",
    }
)

FIELD_SCOPES: dict[str, str] = {
    **{name: SCOPE_BOOTSTRAP for name in BOOTSTRAP_FIELDS},
    **{name: SCOPE_EXPERIMENT for name in EXPERIMENT_FIELDS},
    **{name: SCOPE_DEVICE for name in DEVICE_FIELDS},
}

# Keys accepted in the main --config file.  Device keys live in the files
# passed with --device-config, one file per module.
CONFIG_FILE_FIELDS: frozenset[str] = EXPERIMENT_FIELDS | BOOTSTRAP_FIELDS
