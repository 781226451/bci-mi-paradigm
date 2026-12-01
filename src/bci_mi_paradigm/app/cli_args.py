"""Command-line definition: options, defaults and config assembly.

The parser is built for one paradigm at a time.  The framework registers the
flags every paradigm shares (session, block flow, input devices, display,
markers, reward, panel); the paradigm adds its own group through
:meth:`~bci_mi_paradigm.core.paradigm.Paradigm.add_cli_arguments`.  The same
hook supplies the flag → config-field mapping, so this module never needs to
know a design field by name.
"""

from __future__ import annotations

import argparse
import dataclasses
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loguru import logger

from .. import __version__
from ..core.config import BaseConfig, read_config_table
from ..core.paradigm import Paradigm
from ..core.settings import (
    DEFAULT_SOURCE,
    SOURCE_CLI,
    SOURCE_CONFIG,
    SOURCE_DEVICE,
    THEMES,
)
from ..paradigms import (
    DEFAULT_PARADIGM,
    canonical_paradigm_name,
    get_paradigm,
    paradigm_names,
)
from ..core.reward_config import (
    SERIAL_CONFIG_FIELDS,
    resolve_reward_config,
    reward_device_configs,
    reward_devices,
    reward_units,
)

from ..reward.sink import RewardCatalog, get_reward_catalog

DESCRIPTION = """\
BCI MI: a PsychoPy framework for BCI experimental paradigms.

By default the command opens a local web control panel: enter the parameters,
press 启动实验, and watch the session live in the browser.  Use --run-now to
start immediately with the command-line parameters, or --no-dashboard to run
without the panel.
"""


def _epilog(prog: str) -> str:
    return f"""\
The session starts as soon as you press 启动实验 in the web panel (or run with
--run-now); add --lsl to publish event markers over LSL.

examples:
  uv run {prog}                          # open the panel, set params, start
  uv run {prog} --run-now --input demo --auto-exit
  uv run {prog} --no-dashboard --input mouse --lsl
  uv run {prog} --input joystick --joystick-port COM4
  uv run {prog} --input lsl --lsl-velocity-stream BcimiVelocity
  uv run {prog} --config PATH.toml --device-config DEVICE.toml
  uv run {prog} --screenshot preview.png

The input sources and the data files are documented in README.md.
"""

# Shared flag → config field mapping (paradigm-independent settings).
_BASE_OVERRIDES: dict[str, str] = {
    "subject": "subject",
    "session": "session",
    "language": "language",
    "font": "font",
    "theme": "theme",
    "output_dir": "output_dir",
    "seed": "seed",
    "blocks": "blocks",
    "block_rest": "block_rest",
    "max_seconds": "max_seconds",
    "countdown_seconds": "countdown_seconds",
    "require_clean_git": "require_clean_git",
    "input": "input",
    "demo_speed": "demo_speed",
    "joystick_port": "joystick_port",
    "joystick_baud": "joystick_baud",
    "joystick_address": "joystick_address",
    "joystick_speed": "joystick_speed",
    "joystick_speed_factor": "joystick_speed_factor",
    "joystick_invert_x": "joystick_invert_x",
    "joystick_invert_y": "joystick_invert_y",
    "joystick_stale_after": "joystick_stale_after",
    "lsl_velocity_stream": "lsl_velocity_stream",
    "lsl_velocity_type": "lsl_velocity_type",
    "lsl_velocity_timeout": "lsl_velocity_timeout",
    "lsl_velocity_stale_after": "lsl_velocity_stale_after",
    "window_width": "window_width",
    "window_height": "window_height",
    "screen": "screen",
    "hide_cursor": "hide_cursor",
    "auto_exit": "auto_exit",
    "lsl": "lsl",
    "lsl_stream": "lsl_stream",
    "lsl_state": "lsl_state",
    "lsl_state_stream": "lsl_state_stream",
    "lsl_state_rate": "lsl_state_rate",
    "reward": "reward",
    "reward_policy": "reward_policy",
    "reward_ratio": "reward_ratio",
    "reward_magnitude": "reward_magnitude",
    "reward_unit": "reward_unit",
    "dashboard_port": "dashboard_port",
    "dashboard_host": "dashboard_host",
    "dashboard": "dashboard",
}


def build_parser(
    paradigm: Paradigm | None = None, *, prog: str = "bcimi",
    reward_catalog: RewardCatalog | None = None,
) -> argparse.ArgumentParser:
    resolved = paradigm or get_paradigm()
    catalog = reward_catalog or get_reward_catalog()
    parser = argparse.ArgumentParser(
        prog=prog,
        description=f"{DESCRIPTION}\n{resolved.title}: {resolved.description}",
        epilog=_epilog(prog),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.set_defaults(_reward_catalog=catalog)
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument(
        "--paradigm",
        choices=paradigm_names(),
        type=canonical_paradigm_name,
        default=resolved.name,
        help=f"experiment paradigm to run (default: {DEFAULT_PARADIGM})",
    )
    parser.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help="experiment and startup settings (flat TOML)",
    )
    parser.add_argument(
        "--device-config",
        dest="device_config",
        type=Path,
        action="append",
        metavar="FILE",
        help="device settings (flat TOML; repeat for several module files)",
    )
    parser.add_argument(
        "--run-now",
        action="store_true",
        help="start the session immediately with these parameters instead of "
        "waiting for the web panel's 启动实验 button",
    )

    session = parser.add_argument_group("session")
    session.add_argument("--subject", help="subject label (default: sub-01)")
    session.add_argument("--session", help="session label (default: local timestamp)")
    session.add_argument("--language", choices=("zh", "en"), help="UI language")
    session.add_argument("--font", help="override the selected theme's font")
    session.add_argument(
        "--theme",
        choices=THEMES,
        help="visual theme (dark = glowing dark canvas, classic = white canvas)",
    )
    session.add_argument(
        "--output-dir", type=Path, metavar="DIR", help="data root (default: data)"
    )
    session.add_argument("--seed", type=int, help="target-sequence seed")

    flow = parser.add_argument_group("block flow")
    flow.add_argument("--blocks", type=int, help="number of blocks (default: 1)")
    flow.add_argument(
        "--block-rest",
        type=float,
        metavar="S",
        help="blank rest between blocks in seconds (default: 10)",
    )
    flow.add_argument(
        "--max-seconds",
        type=float,
        help="optional per-block time limit (default: 300, 0 = off)",
    )
    flow.add_argument(
        "--countdown-seconds", type=float, metavar="S", help="countdown duration"
    )
    flow.add_argument(
        "--require-clean-git",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="abort if the git worktree has uncommitted or untracked files",
    )

    # The paradigm's own flags (grid geometry, trial count, ...).
    resolved.add_cli_arguments(parser)

    inp = parser.add_argument_group("input")
    inp.add_argument(
        "--input",
        choices=("mouse", "demo", "joystick", "lsl"),
        help="cursor/click source (default: mouse)",
    )
    inp.add_argument(
        "--demo-speed", type=float, help="autopilot speed (normalised units/s)"
    )
    inp.add_argument(
        "--joystick-port",
        help="serial port of the hall-effect joystick (e.g. COM4)",
    )
    inp.add_argument("--joystick-baud", type=int, help="joystick baud rate (9600)")
    inp.add_argument(
        "--joystick-address",
        type=int,
        help="joystick bus address 1-64; 0 = universal 9-byte frame (default: 0)",
    )
    inp.add_argument(
        "--joystick-speed",
        type=float,
        help="joystick full-deflection speed in px/s (default: 560)",
    )
    inp.add_argument(
        "--joystick-speed-factor",
        type=float,
        help="multiplier on the joystick full-deflection speed (default: 1.0)",
    )
    inp.add_argument(
        "--joystick-invert-x",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="reverse the joystick X axis",
    )
    inp.add_argument(
        "--joystick-invert-y",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="reverse the joystick Y axis",
    )
    inp.add_argument(
        "--joystick-stale-after",
        type=float,
        metavar="S",
        help="stop the cursor after S s without joystick frames (default: 0.4)",
    )
    inp.add_argument(
        "--lsl-velocity-stream",
        help="LSL stream name to match (default: BcimiVelocity)",
    )
    inp.add_argument(
        "--lsl-velocity-type",
        help="LSL stream type to match (default: Velocity)",
    )
    inp.add_argument(
        "--lsl-velocity-timeout",
        type=float,
        metavar="S",
        help="total LSL name+type resolve timeout in seconds (default: 5)",
    )
    inp.add_argument(
        "--lsl-velocity-stale-after",
        type=float,
        metavar="S",
        help="mark the LSL stream stale after S s without samples (default: 1)",
    )

    display = parser.add_argument_group("display")
    mode = display.add_mutually_exclusive_group()
    mode.add_argument(
        "--fullscreen",
        action="store_true",
        default=None,
        help="run fullscreen (default)",
    )
    mode.add_argument(
        "--windowed", action="store_true", default=None, help="force a window"
    )
    display.add_argument("--window-width", type=int, help="window width in pixels")
    display.add_argument("--window-height", type=int, help="window height in pixels")
    display.add_argument("--screen", type=int, help="monitor index")
    cursor = display.add_mutually_exclusive_group()
    cursor.add_argument(
        "--show-cursor",
        dest="hide_cursor",
        action="store_false",
        default=None,
        help="show the operating-system cursor",
    )
    cursor.add_argument(
        "--hide-cursor",
        dest="hide_cursor",
        action="store_true",
        default=None,
        help="hide the operating-system cursor (default)",
    )
    auto_exit = display.add_mutually_exclusive_group()
    auto_exit.add_argument(
        "--auto-exit",
        dest="auto_exit",
        action="store_true",
        default=None,
        help="close automatically 2.5 s after the final screen",
    )
    auto_exit.add_argument(
        "--no-auto-exit",
        dest="auto_exit",
        action="store_false",
        default=None,
        help="keep the final screen until the experimenter exits",
    )

    markers = parser.add_argument_group("event markers")
    lsl = markers.add_mutually_exclusive_group()
    lsl.add_argument(
        "--lsl", dest="lsl", action="store_true", default=None,
        help="publish an LSL marker stream",
    )
    lsl.add_argument(
        "--no-lsl",
        dest="lsl",
        action="store_false",
        default=None,
        help="do not publish an LSL marker stream",
    )
    markers.add_argument("--lsl-stream", help="LSL stream name")
    lsl_state = markers.add_mutually_exclusive_group()
    lsl_state.add_argument(
        "--lsl-state",
        dest="lsl_state",
        action="store_true",
        default=None,
        help="start the LSL state stream together with the web panel",
    )
    lsl_state.add_argument(
        "--no-lsl-state",
        dest="lsl_state",
        action="store_false",
        default=None,
        help="do not start the LSL state stream automatically",
    )
    markers.add_argument("--lsl-state-stream", help="LSL state stream name")
    markers.add_argument(
        "--lsl-state-rate", type=float, help="LSL state pushes per second (default 10)"
    )

    reward = parser.add_argument_group("reward")
    reward.add_argument(
        "--reward",
        choices=reward_devices(catalog.schemas),
        help="reward device (default: serial); 'test' logs simulated rewards",
    )
    reward.add_argument("--reward-port", help="serial port (default: COM3)")
    reward.add_argument(
        "--reward-policy",
        choices=("per_hit", "ratio", "none"),
        help="when to reward (default: per_hit): every hit, every N-th hit, "
        "or never",
    )
    reward.add_argument(
        "--reward-ratio", type=int, help="N for the 'ratio' policy (default: 2)"
    )
    reward.add_argument(
        "--reward-magnitude",
        type=float,
        help="physical reward magnitude per payout (default depends on device)",
    )
    reward.add_argument(
        "--reward-unit",
        choices=reward_units(catalog.schemas),
        help="physical unit of --reward-magnitude (default depends on device)",
    )
    reward.add_argument(
        "--reward-baud", type=int, help="serial baud rate (default 115200)"
    )
    reward.add_argument(
        "--reward-pin",
        type=int,
        help="timed-TTL output pin (default 13)",
    )

    dash = parser.add_argument_group("web dashboard")
    dash_mode = dash.add_mutually_exclusive_group()
    dash_mode.add_argument(
        "--dashboard",
        dest="dashboard",
        action="store_true",
        default=None,
        help="start the live web dashboard",
    )
    dash_mode.add_argument(
        "--no-dashboard",
        dest="dashboard",
        action="store_false",
        default=None,
        help="do not start the live web dashboard",
    )
    dash.add_argument(
        "--dashboard-port",
        type=int,
        help="dashboard port (default: 8765; 0 = pick a free port)",
    )
    dash.add_argument(
        "--dashboard-host",
        help="bind address (default: 127.0.0.1; 0.0.0.0 = allow other computers)",
    )
    dash.add_argument(
        "--open-dashboard",
        action="store_true",
        default=None,
        help="open the dashboard in the default browser",
    )
    dash.add_argument(
        "--no-open-dashboard",
        action="store_true",
        default=None,
        help="do not open a browser when the panel starts",
    )

    dev = parser.add_argument_group("developer")
    dev.add_argument(
        "--screenshot",
        type=Path,
        metavar="PNG",
        help="render one trial frame to a PNG and exit (no data are recorded)",
    )
    dev.add_argument(
        "--debug",
        action="store_true",
        help="debug mode: debug logs and full tracebacks",
    )
    dev.add_argument(
        "--log-file",
        type=Path,
        metavar="FILE",
        help="also write a rotating DEBUG log to FILE "
        "(each session always gets session.log in its data directory)",
    )
    return parser


@dataclasses.dataclass(frozen=True)
class ResolvedConfig:
    """A validated configuration plus the source of each field."""

    config: BaseConfig
    paradigm: Paradigm
    reward_catalog: RewardCatalog
    sources: dict[str, str]
    config_files: dict[str, str] = dataclasses.field(default_factory=dict)


def _reject_device_keys_in_config(
    path: str | Path, table: Mapping[str, Any], paradigm: Paradigm
) -> None:
    wrong = sorted(set(table) & paradigm.device_fields)
    if wrong:
        raise ValueError(
            f"{path}: {', '.join(wrong)} belong to device settings; "
            "move them to a --device-config file"
        )


def _reject_config_keys_in_device(
    path: str | Path, table: Mapping[str, Any], paradigm: Paradigm
) -> None:
    wrong = sorted(set(table) - paradigm.device_fields)
    if wrong:
        raise ValueError(
            f"{path}: only device keys are allowed in --device-config; "
            f"move {', '.join(wrong)} to the --config file"
        )


def load_config_resolved(
    args: argparse.Namespace, paradigm: Paradigm | None = None
) -> ResolvedConfig:
    """Load all configuration layers and retain the source of each field."""
    resolved = paradigm or get_paradigm(getattr(args, "paradigm", None))
    catalog = getattr(args, "_reward_catalog", None) or get_reward_catalog()
    sources = {name: DEFAULT_SOURCE for name in resolved.field_scopes}
    config_files: dict[str, str] = {}
    config: BaseConfig = resolved.config_class()

    if args.config:
        table = read_config_table(args.config, resolved.config_class)
        _reject_device_keys_in_config(args.config, table, resolved)
        config = dataclasses.replace(config, **table)
        logger.info(
            "configuration file {}: {} key(s)", args.config, len(table)
        )
        logger.debug("configuration keys: {}", ", ".join(sorted(table)))
        for name in table:
            sources[name] = SOURCE_CONFIG

    owners: dict[str, Path] = {}
    for path in args.device_config or []:
        path = Path(path)
        table = read_config_table(path, resolved.config_class)
        _reject_config_keys_in_device(path, table, resolved)
        overlaps = sorted(set(table) & set(owners))
        if overlaps:
            files = sorted({str(owners[name]) for name in overlaps} | {str(path)})
            raise ValueError(
                f"{' and '.join(files)} both set {', '.join(overlaps)}; "
                "keep each key in exactly one device file"
            )
        for name in table:
            owners[name] = path
            sources[name] = SOURCE_DEVICE
            config_files[name] = str(path)
        config = dataclasses.replace(config, **table)
        logger.info("device configuration {}: {} key(s)", path, len(table))
        logger.debug(
            "device configuration keys {}: {}", path, ", ".join(sorted(table))
        )

    overrides: dict[str, Any] = {
        field: getattr(args, arg_name)
        for arg_name, field in _BASE_OVERRIDES.items()
        if getattr(args, arg_name) is not None
    }
    overrides.update(dict(resolved.cli_overrides(args)))
    if args.fullscreen:
        overrides["fullscreen"] = True
    if args.windowed:
        overrides["fullscreen"] = False
    if args.open_dashboard:
        overrides["dashboard_open"] = True
    if args.no_open_dashboard:
        overrides["dashboard_open"] = False
    for field_name in overrides:
        sources[field_name] = SOURCE_CLI
        config_files.pop(field_name, None)
    config = dataclasses.replace(config, **overrides)
    serial_overrides = {
        name: getattr(args, name)
        for name in SERIAL_CONFIG_FIELDS
        if getattr(args, name) is not None
    }
    sections = reward_device_configs(config, catalog.schemas)
    serial_settings = sections.get("serial", {})
    for name in serial_settings:
        sources[name] = sources["reward_device_config"]
        if "reward_device_config" in config_files:
            config_files[name] = config_files["reward_device_config"]
    if serial_overrides:
        sections["serial"] = {**serial_settings, **serial_overrides}
        config = dataclasses.replace(config, reward_device_config=sections)
        for name in serial_overrides:
            sources[name] = SOURCE_CLI
            config_files.pop(name, None)
        if sources["reward_device_config"] == DEFAULT_SOURCE:
            sources["reward_device_config"] = SOURCE_CLI

    config, _ = resolve_reward_config(
        config,
        explicit_fields={name for name, source in sources.items() if source != DEFAULT_SOURCE},
        schemas=catalog.schemas,
    )
    return ResolvedConfig(
        config=config,
        paradigm=resolved,
        reward_catalog=catalog,
        sources=sources,
        config_files=config_files,
    )


def load_config(
    args: argparse.Namespace, paradigm: Paradigm | None = None
) -> BaseConfig:
    """Return only the resolved configuration (convenience helper)."""
    return load_config_resolved(args, paradigm).config
