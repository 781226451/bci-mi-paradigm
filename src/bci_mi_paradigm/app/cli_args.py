"""Command-line definition, generated from the parameter declarations.

Subcommands:

``run`` (the default)
    resolve defaults → ``--config`` → ``--device-config`` → flags, then run.
``replay FILE``
    run again from a ``session-config.toml``; only host and archive settings
    (ports, screen, subject, output directory ...) may be overridden.
``export --to DIR``
    resolve like ``run`` (or split ``--from FILE``) and write
    ``experiment.toml``, ``devices.toml`` and ``session-config.toml``.
``preview PNG``
    render one representative frame.

Every configuration field becomes ``--field-name`` (booleans get
``--field-name/--no-field-name``); every device parameter becomes
``--<family>-<device>-<parameter>`` (``--input-joystick-port``,
``--reward-serial-baud``) and is written to that device's section whether or
not the device is selected.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from .. import __version__
from ..core.config_io import (
    SessionDocument,
    bootstrap_fields,
    check_complete,
    device_file_layer,
    experiment_file_layer,
    snapshot_layer,
)
from ..core.config_resolve import (
    ALL_SCOPES,
    CLI,
    DEFAULT,
    REPLAY,
    REPLAY_OVERRIDE,
    Layer,
    ReplayRef,
    ResolvedConfig,
    replace_sources,
    resolve,
)
from ..core.devices import DeviceFamilies
from ..core.paradigm import Paradigm
from ..core.params import ARCHIVE, HOST, Param, config_params, device_families_of
from ..paradigms import DEFAULT_PARADIGM, canonical_paradigm_name, paradigm_names

COMMANDS = ("run", "replay", "export", "preview")
DEFAULT_COMMAND = "run"
REPLAY_CLASSES = frozenset({HOST, ARCHIVE})
ORIGIN = "command line"

DESCRIPTION = """\
BCI MI: a PsychoPy framework for BCI experimental paradigms.

By default `run` opens a local web control panel: enter the parameters, press
启动实验, and watch the session live in the browser.  Use --run-now to start
immediately, or --no-dashboard to run without the panel.
"""


def _epilog(prog: str) -> str:
    return f"""\
examples:
  uv run {prog}                                   # open the panel, set params, start
  uv run {prog} run --run-now --input demo --auto-exit
  uv run {prog} run --no-dashboard --input mouse
  uv run {prog} run --input joystick --input-joystick-port COM4
  uv run {prog} run --config EXP.toml --device-config DEVICES.toml
  uv run {prog} replay data/sub-01/ses-X/session-config.toml --reward-serial-port COM5
  uv run {prog} export --config EXP.toml --to exported/
  uv run {prog} preview preview.png

Every configuration field has a flag; see `{prog} run --help`.
"""


def normalize_argv(argv: Sequence[str]) -> list[str]:
    """Insert the default subcommand when none is given."""
    argv = list(argv)
    if not argv or (argv[0] not in COMMANDS and argv[0] not in ("-h", "--help", "--version")):
        return [DEFAULT_COMMAND, *argv]
    return argv


def flag_name(name: str) -> str:
    return "--" + name.replace("_", "-")


def device_flag(family: str, kind: str, name: str) -> str:
    return f"--{family}-{kind}-{name}".replace("_", "-")


def _default_text(item: Param) -> str:
    default = item.default
    if isinstance(default, bool):
        return "on" if default else "off"
    if default is None:
        return "required"
    if default == "":
        return "empty"
    return str(default)


def _help(item: Param) -> str:
    text = item.help or (item.form.label if item.form else item.name)
    return f"{text} (default: {_default_text(item)})"


def _add_param(group: argparse._ArgumentGroup, item: Param, flag: str, dest: str, choices: Sequence[str] = ()) -> None:
    kwargs: dict[str, Any] = {"dest": dest, "default": None, "help": _help(item)}
    if item.type == "bool":
        kwargs["action"] = argparse.BooleanOptionalAction
    else:
        kwargs["type"] = {"int": int, "float": float}.get(item.type, str)
        options = tuple(choices) or item.choices
        if options:
            kwargs["choices"] = options
        else:
            kwargs["metavar"] = {"int": "N", "float": "X", "path": "PATH"}.get(item.type, "TEXT")
    group.add_argument(flag, **kwargs)


def add_config_arguments(
    parser: argparse.ArgumentParser,
    paradigm: Paradigm,
    families: DeviceFamilies,
    *,
    replay_classes: frozenset[str] | None = None,
) -> None:
    """One flag per configuration field and per device parameter."""
    config_class = paradigm.config_class
    groups: dict[str, argparse._ArgumentGroup] = {}

    def group(title: str) -> argparse._ArgumentGroup:
        if title not in groups:
            groups[title] = parser.add_argument_group(title)
        return groups[title]

    layout = {name: title for title, names in paradigm.form_layout for name in names}
    field_flags = {flag_name(item.name): item.name for item in config_params(config_class)}
    for family_name in device_families_of(config_class):
        for kind, spec in families[family_name].devices.items():
            for item in spec.params:
                flag = device_flag(family_name, kind, item.name)
                if flag in field_flags:
                    raise ValueError(
                        f"{family_name} device parameter {kind}.{item.name} and field "
                        f"{field_flags[flag]!r} both map to {flag}"
                    )
    for item in config_params(config_class):
        if replay_classes is not None and item.replay not in replay_classes:
            continue
        title = (item.form.group if item.form and item.form.group else None) or layout.get(
            item.name
        ) or "其他设置 / other settings"
        choices: Sequence[str] = ()
        if item.family is not None:
            choices = families[item.family].kinds()
        _add_param(group(title), item, flag_name(item.name), f"cfg__{item.name}", choices)
    for family_name in device_families_of(config_class):
        family = families[family_name]
        for kind, spec in family.devices.items():
            for item in spec.params:
                if replay_classes is not None and item.replay not in replay_classes:
                    continue
                _add_param(
                    group(f"{family.label or family.name}: {spec.label or kind}"),
                    item,
                    device_flag(family_name, kind, item.name),
                    f"dev__{family_name}__{kind}__{item.name}",
                )


def _add_logging(parser: argparse.ArgumentParser) -> None:
    dev = parser.add_argument_group("developer")
    dev.add_argument("--debug", action="store_true", help="debug logs and full tracebacks")
    dev.add_argument(
        "--log-file",
        type=Path,
        metavar="FILE",
        help="also write a rotating DEBUG log to FILE "
        "(each session always gets session.log in its data directory)",
    )


def _add_inputs(parser: argparse.ArgumentParser, *, pinned: bool, paradigm: Paradigm) -> None:
    if not pinned:
        parser.add_argument(
            "--paradigm",
            choices=paradigm_names(),
            type=canonical_paradigm_name,
            default=paradigm.name,
            help=f"experiment paradigm (default: {DEFAULT_PARADIGM})",
        )
    parser.add_argument(
        "--config", type=Path, metavar="FILE",
        help="experiment and startup settings (TOML)",
    )
    parser.add_argument(
        "--device-config", type=Path, action="append", metavar="FILE",
        help="device settings (TOML; repeat for several module files)",
    )


def build_parser(
    paradigm: Paradigm,
    families: DeviceFamilies,
    *,
    prog: str = "bcimi",
    pinned: bool = False,
    replay_paradigm: Paradigm | None = None,
) -> argparse.ArgumentParser:
    """The full parser; ``replay`` flags use ``replay_paradigm`` when given."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=f"{DESCRIPTION}\n{paradigm.title}: {paradigm.description}",
        epilog=_epilog(prog),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="{run,replay,export,preview}")

    run = commands.add_parser("run", help="run a session (default)", description=DESCRIPTION)
    _add_inputs(run, pinned=pinned, paradigm=paradigm)
    run.add_argument(
        "--run-now", action="store_true",
        help="start immediately instead of waiting for the panel's 启动实验 button",
    )
    _add_logging(run)
    add_config_arguments(run, paradigm, families)

    replay = commands.add_parser(
        "replay",
        help="run again from a session-config.toml",
        description="Run a session again with the conditions recorded in FILE. "
        "Only host and archive settings may be overridden.",
    )
    replay.add_argument("file", type=Path, metavar="FILE", help="session-config.toml")
    replay.add_argument(
        "--require-same-code", action="store_true",
        help="refuse to start unless the current commit equals the original and is clean",
    )
    replay.add_argument("--run-now", action="store_true", help="start immediately")
    _add_logging(replay)
    add_config_arguments(
        replay, replay_paradigm or paradigm, families, replay_classes=REPLAY_CLASSES
    )

    export = commands.add_parser(
        "export",
        help="write experiment.toml, devices.toml and session-config.toml",
        description="Resolve the configuration (or split --from FILE) and write it to DIR.",
    )
    export.add_argument("--to", type=Path, required=True, metavar="DIR", help="output directory")
    export.add_argument(
        "--from", dest="source_file", type=Path, metavar="FILE",
        help="split this session-config.toml instead of resolving flags",
    )
    _add_inputs(export, pinned=pinned, paradigm=paradigm)
    _add_logging(export)
    add_config_arguments(export, paradigm, families)

    preview = commands.add_parser("preview", help="render one frame to a PNG and exit")
    preview.add_argument("png", type=Path, metavar="PNG", help="output image")
    _add_inputs(preview, pinned=pinned, paradigm=paradigm)
    _add_logging(preview)
    add_config_arguments(preview, paradigm, families)
    return parser


def probe_paradigm(argv: Sequence[str]) -> str:
    probe = argparse.ArgumentParser(add_help=False)
    probe.add_argument("--paradigm", default=DEFAULT_PARADIGM)
    known, _ = probe.parse_known_args(list(argv)[1:])
    return known.paradigm


def probe_replay_file(argv: Sequence[str], families: DeviceFamilies) -> Path | None:
    """The snapshot path of a ``replay`` command line, before its paradigm is known.

    The probe must know every option that takes a value, or the value after
    ``--reward-serial-port COM5`` would be taken for the path.  The options
    ``replay`` accepts depend on the paradigm, so the probe takes the replay
    options of every registered paradigm.
    """
    from ..paradigms import get_paradigm

    probe = argparse.ArgumentParser(add_help=False, conflict_handler="resolve")
    probe.add_argument("file", nargs="?", type=Path)
    probe.add_argument("--require-same-code", action="store_true")
    probe.add_argument("--run-now", action="store_true")
    _add_logging(probe)
    for name in paradigm_names():
        add_config_arguments(probe, get_paradigm(name), families, replay_classes=REPLAY_CLASSES)
    known, _ = probe.parse_known_args(list(argv)[1:])
    return known.file


# ----------------------------------------------------------------------
# argparse namespace -> layers
# ----------------------------------------------------------------------
def cli_values(args: argparse.Namespace) -> dict[str, Any]:
    """Explicit flags as a layer mapping (device parameters nested)."""
    values: dict[str, Any] = {}
    for dest, value in vars(args).items():
        if value is None:
            continue
        if dest.startswith("cfg__"):
            values[dest[5:]] = value
        elif dest.startswith("dev__"):
            family, kind, name = dest[5:].split("__", 2)
            values.setdefault(f"{family}_devices", {}).setdefault(kind, {})[name] = value
    return values


def has_config_flags(args: argparse.Namespace) -> bool:
    return bool(cli_values(args))


def resolve_run(
    args: argparse.Namespace, paradigm: Paradigm, families: DeviceFamilies
) -> ResolvedConfig:
    """``run`` / ``export`` / ``preview``: defaults → files → flags."""
    layers: list[Layer] = []
    if getattr(args, "config", None):
        layers.append(experiment_file_layer(args.config))
    for path in getattr(args, "device_config", None) or []:
        layers.append(device_file_layer(path))
    values = cli_values(args)
    if values:
        layers.append(Layer(CLI, values, ORIGIN, ALL_SCOPES))
    return resolve(paradigm, families, layers)


def resolve_snapshot(
    document: SessionDocument, paradigm: Paradigm, families: DeviceFamilies
) -> ResolvedConfig:
    """The configuration recorded in a session file, every recorded source ``replay``.

    Start-up settings are not recorded: they come from this invocation
    (flags or defaults), so a snapshot taken with ``--dashboard-host 0.0.0.0``
    does not reopen the panel to the network on replay.
    """
    config_class = paradigm.config_class
    selected: dict[str, tuple[str, ...]] = {}
    for family_name in device_families_of(config_class):
        kind = document.config.get(family_name)
        family = families[family_name]
        if isinstance(kind, str) and kind in family.devices:
            names = tuple(item.name for item in family.devices[kind].params)
            selected[f"{family_name}_devices"] = (kind, *names)
    # Earlier snapshots used the same schema and always continued on a
    # failed reward. Keep the original document hash for provenance.
    if "stop_on_reward_error" not in document.config:
        document = replace(document, config={**document.config, "stop_on_reward_error": False})
    check_complete(config_class, document.config, selected, document.path)
    ref = ReplayRef(
        path=document.path,
        sha256=document.sha256,
        session_id=document.session_id,
        code=dict(document.session.get("code", {})),
    )
    recorded = resolve(paradigm, families, [snapshot_layer(document)], replay_of=ref)
    return replace_sources(recorded, REPLAY, keep=bootstrap_fields(config_class))


def resolve_replay(
    args: argparse.Namespace,
    document: SessionDocument,
    paradigm: Paradigm,
    families: DeviceFamilies,
) -> ResolvedConfig:
    """``replay``: the snapshot, a fresh session label, then allowed overrides."""
    base = resolve_snapshot(document, paradigm, families)
    layers = [Layer(DEFAULT, {"session": ""}, "replay", ALL_SCOPES)]
    values = cli_values(args)
    if values:
        layers.append(
            Layer(REPLAY_OVERRIDE, values, ORIGIN, ALL_SCOPES, replay_classes=REPLAY_CLASSES)
        )
    return resolve(paradigm, families, layers, base=base)
