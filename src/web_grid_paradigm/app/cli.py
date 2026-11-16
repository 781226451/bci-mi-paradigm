"""Entry point: ``webgrid`` runs a session, optionally via the web panel.

The command-line options themselves live in :mod:`.cli_args`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loguru import logger

from .. import __version__
from ..core.config import ExperimentConfig
from ..recording.recorder import SessionRecorder
from .cli_args import build_parser, load_config_resolved
from .log import add_session_log, setup_logging
from .provenance import (
    collect_code_version,
    format_code_version,
    write_code_version,
)


def _preview(config: ExperimentConfig, path: Path) -> int:
    from ..recording.markers import NullMarkerSink
    from .runner import WebGridApp

    # A screenshot must not take over the experimenter's screen.
    preview_config = dataclasses.replace(config, fullscreen=False)
    app = WebGridApp(preview_config, recorder=None, marker_sink=NullMarkerSink())
    try:
        written = app.render_preview(path)
    finally:
        app.close()
    logger.info("preview written to {}", written)
    return 0


def _run(
    config: ExperimentConfig,
    view: Any = None,
    *,
    sources: Mapping[str, str] | None = None,
    config_files: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run one session; ``view`` receives live progress for the web panel."""
    import psychopy

    from .runner import run_experiment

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
        logger.info(
            "subject={} session={} grid={}x{} blocks={} trials/block={} "
            "input={} selection={}",
            config.subject,
            recorder.session_id,
            config.rows,
            config.cols,
            config.blocks,
            config.targets,
            config.input,
            config.selection,
        )
        logger.info("saving to {}", recorder.dir)
        logger.debug("psychopy {} / config {}", psychopy.__version__, config.to_dict())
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
        return run_experiment(config, recorder, monitor=view)
    finally:
        recorder.close()
        logger.remove(sink_id)


def _serve(
    config: ExperimentConfig,
    *,
    run_now: bool,
    sources: dict[str, str] | None = None,
    config_files: dict[str, str] | None = None,
) -> int:
    """Start the web control panel and run whatever the page asks for."""
    from ..panel import start_station

    station = start_station(
        config.dashboard_host,
        config.dashboard_port,
        base_config=config,
        base_sources=sources,
        base_config_files=config_files,
        control=True,
        open_browser=config.dashboard_open,
    )
    if station is None:
        logger.warning("web panel unavailable; running once from the command line")
        _run(config, sources=sources, config_files=config_files)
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
        station.serve(lambda cfg, view: _run(cfg, view))
    finally:
        station.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(debug=args.debug, log_file=args.log_file)
    logger.debug("webgrid {} started with argv={}", __version__, argv)
    try:
        resolved = load_config_resolved(args)
        config = resolved.config
    except Exception as exc:  # noqa: BLE001 - report any configuration problem
        logger.error("configuration error: {}", exc)
        return 2
    try:
        if args.screenshot is not None:
            return _preview(config, args.screenshot)
        if not config.dashboard:
            _run(
                config,
                sources=resolved.sources,
                config_files=resolved.config_files,
            )
            return 0
        return _serve(
            config,
            run_now=args.run_now,
            sources=resolved.sources,
            config_files=resolved.config_files,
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
