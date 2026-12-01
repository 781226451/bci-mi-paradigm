"""Entry point: ``bcimi`` (or a paradigm command such as ``webgrid``) runs a session.

The command-line options live in :mod:`.cli_args`; the experiment is run by the
selected paradigm (see :mod:`bci_mi_paradigm.paradigms`).  The generic ``bcimi``
entry resolves ``--paradigm``; a paradigm command (``webgrid``) pins its own
paradigm and keeps the framework dispatch available through ``bcimi``.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loguru import logger

from .. import __version__
from ..core.config import BaseConfig
from ..core.paradigm import Paradigm
from ..paradigms import DEFAULT_PARADIGM, get_paradigm
from ..recording.recorder import SessionRecorder
from ..reward.sink import RewardCatalog, get_reward_catalog, use_reward_catalog
from .cli_args import build_parser, load_config_resolved
from .log import add_session_log, setup_logging
from .provenance import (
    collect_code_version,
    format_code_version,
    write_code_version,
)


def _preselect_paradigm(argv: list[str]) -> Paradigm:
    """Read ``--paradigm`` before the full parser exists.

    Every paradigm registers its own flags, so the parser must be built for the
    selected one; a tiny probe parser gets the name without rejecting the
    paradigm's own options.
    """
    probe = argparse.ArgumentParser(add_help=False)
    probe.add_argument("--paradigm", default=DEFAULT_PARADIGM)
    known, _ = probe.parse_known_args(argv)
    return get_paradigm(known.paradigm)


def _preview(config: BaseConfig, path: Path, paradigm: Paradigm) -> int:
    written = paradigm.preview(config, path)
    logger.info("preview written to {}", written)
    return 0


def _run(
    config: BaseConfig,
    view: Any = None,
    *,
    paradigm: Paradigm | None = None,
    sources: Mapping[str, str] | None = None,
    config_files: Mapping[str, str] | None = None,
    reward_catalog: RewardCatalog | None = None,
) -> dict[str, Any]:
    """Run one session; ``view`` receives live progress for the web panel."""
    import psychopy

    from .runner import run_experiment

    resolved = paradigm or get_paradigm()
    run_sources = getattr(view, "config_sources", None) or sources
    run_files = getattr(view, "config_files", None) or config_files
    code_version = collect_code_version()
    if config.require_clean_git and (
        code_version["dirty"] is not False or code_version["commit"] is None
    ):
        detail = format_code_version(code_version)
        logger.error(
            "refusing to start: require_clean_git is set but the git state is {}",
            detail,
        )
        raise RuntimeError(
            "require_clean_git: the worktree is not a clean git commit "
            f"({detail}); commit or stash the changes first"
        )
    recorder = SessionRecorder(
        config,
        trial_fields=resolved.trial_fields,
        paradigm=resolved.name,
        psychopy_version=psychopy.__version__,
        sources=run_sources,
        config_files=run_files,
    )
    sink_id = add_session_log(recorder.dir)
    logger.info("code version: {}", format_code_version(code_version))
    if code_version["dirty"]:
        logger.warning(
            "git worktree is dirty; only the recorded code.diff/tracked changes "
            "are reproducible from {}",
            code_version["commit_short"] or "the current checkout",
        )
    write_code_version(recorder.dir, code_version)
    try:
        logger.info("paradigm={} ({})", resolved.name, resolved.title)
        logger.info(
            "subject={} session={} {}",
            config.subject,
            recorder.session_id,
            resolved.describe(config),
        )
        logger.info("input={}", config.input)
        logger.info("saving to {}", recorder.dir)
        logger.debug(
            "psychopy {} / config {}", psychopy.__version__, config.to_dict()
        )
        if config.input == "joystick":
            logger.info(
                "joystick input on {} at {} baud (address={}, periodic)",
                config.joystick_port,
                config.joystick_baud,
                config.joystick_address or "universal",
            )
        elif config.input == "lsl":
            logger.info(
                "LSL velocity input: name={!r} type={!r}",
                config.lsl_velocity_stream,
                config.lsl_velocity_type,
            )
        if config.lsl:
            logger.info("LSL marker stream: {}", config.lsl_stream)
        with use_reward_catalog(reward_catalog or get_reward_catalog()):
            return run_experiment(config, recorder, monitor=view, paradigm=resolved)
    finally:
        recorder.close()
        logger.remove(sink_id)


def _serve(
    config: BaseConfig,
    *,
    run_now: bool,
    paradigm: Paradigm,
    sources: dict[str, str] | None = None,
    config_files: dict[str, str] | None = None,
    reward_catalog: RewardCatalog | None = None,
) -> int:
    """Start the web control panel and run whatever the page asks for."""
    from ..panel import start_station

    station = start_station(
        config.dashboard_host,
        config.dashboard_port,
        base_config=config,
        base_sources=sources,
        base_config_files=config_files,
        paradigm=paradigm,
        reward_catalog=reward_catalog,
        control=True,
        open_browser=config.dashboard_open,
    )
    if station is None:
        logger.warning("web panel unavailable; running once from the command line")
        _run(
            config,
            paradigm=paradigm,
            sources=sources,
            config_files=config_files,
            reward_catalog=reward_catalog,
        )
        return 0
    logger.info("open {} and press 启动实验 (Ctrl+C quits)", station.url)
    try:
        if run_now:
            station.request_start(
                config,
                source="cli",
                sources=sources,
                config_files=config_files,
            )
        station.serve(lambda cfg, view: _run(cfg, view, paradigm=paradigm))
    finally:
        station.close()
    return 0


def main(
    argv: list[str] | None = None,
    *,
    paradigm: str | None = None,
    prog: str = "bcimi",
) -> int:
    """Run the command line.

    ``paradigm`` pins the command to one paradigm; the per-paradigm console
    scripts (``webgrid``) pass it, while the framework entry point (``bcimi``)
    leaves it unset and resolves ``--paradigm`` from the arguments.  ``prog`` is
    the name shown in help/version output and in the error messages.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    if paradigm is None:
        try:
            selected = _preselect_paradigm(argv)
        except ValueError as exc:
            logger.error("configuration error: {}", exc)
            return 2
        parser = build_parser(selected, prog=prog)
        args = parser.parse_args(argv)
    else:
        try:
            selected = get_paradigm(paradigm)
        except ValueError as exc:
            logger.error("configuration error: {}", exc)
            return 2
        parser = build_parser(selected, prog=prog)
        args = parser.parse_args(argv)
        if args.paradigm != selected.name:
            parser.error(
                f"{prog} always runs the {selected.name!r} paradigm; "
                f"use `bcimi --paradigm {args.paradigm}` for another one"
            )
    setup_logging(debug=args.debug, log_file=args.log_file)
    logger.debug("{} {} started with argv={}", prog, __version__, argv)
    try:
        resolved = load_config_resolved(args, selected)
        config = resolved.config
    except Exception as exc:  # noqa: BLE001 - report any configuration problem
        logger.error("configuration error: {}", exc)
        return 2
    try:
        if args.screenshot is not None:
            return _preview(config, args.screenshot, selected)
        if not config.dashboard:
            _run(
                config,
                paradigm=selected,
                sources=resolved.sources,
                config_files=resolved.config_files,
                reward_catalog=resolved.reward_catalog,
            )
            return 0
        return _serve(
            config,
            run_now=args.run_now,
            paradigm=selected,
            sources=resolved.sources,
            config_files=resolved.config_files,
            reward_catalog=resolved.reward_catalog,
        )
    except KeyboardInterrupt:
        logger.warning("interrupted")
        return 130
    except Exception as exc:  # noqa: BLE001 - top-level CLI error boundary
        if args.debug:
            logger.exception("error: {}", exc)
        else:
            logger.error("error: {}", exc)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
