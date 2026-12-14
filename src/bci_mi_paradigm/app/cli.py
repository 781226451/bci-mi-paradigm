"""Entry point: ``bcimi`` (or a paradigm command such as ``webgrid``).

The options are generated in :mod:`.cli_args`; a session is started by
:func:`.session.start_session`.  The generic ``bcimi`` entry resolves
``--paradigm``; a paradigm command pins its own paradigm.  ``replay`` takes
the paradigm from the snapshot.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
from pathlib import Path

from loguru import logger

from .. import __version__
from ..core.config_io import (
    EXPORT_KIND,
    SessionDocument,
    export_files,
    read_session_config,
)
from ..core.config_resolve import ResolvedConfig
from ..core.devices import DeviceFamilies
from ..core.paradigm import Paradigm
from ..paradigms import get_paradigm
from ..reward.sink import RewardCatalog, get_reward_catalog
from .cli_args import (
    build_parser,
    has_config_flags,
    normalize_argv,
    probe_paradigm,
    probe_replay_file,
    resolve_replay,
    resolve_run,
    resolve_snapshot,
)
from .families import build_device_families
from .log import setup_logging
from .provenance import collect_code_version, format_code_version
from .session import session_metadata, start_session, utc_now


def _select_paradigm(
    argv: list[str], pinned: str | None, families: DeviceFamilies
) -> tuple[Paradigm, Paradigm | None, SessionDocument | None]:
    """The paradigm for the parser and, for ``replay``, the snapshot document."""
    command = argv[0]
    if command == "replay":
        path = probe_replay_file(argv, families)
        if path is None:
            selected = get_paradigm(pinned)
            return selected, selected, None
        document = read_session_config(path)
        recorded = get_paradigm(document.paradigm)
        if pinned is not None and recorded.name != get_paradigm(pinned).name:
            raise ValueError(
                f"{path} records the {recorded.name!r} paradigm; "
                f"use `bcimi replay` or `{recorded.command} replay`"
            )
        return recorded, recorded, document
    if pinned is not None:
        return get_paradigm(pinned), None, None
    if command in ("-h", "--help", "--version"):
        return get_paradigm(None), None, None
    return get_paradigm(probe_paradigm(argv)), None, None


def _check_code(resolved: ResolvedConfig, require_same: bool) -> None:
    ref = resolved.replay_of
    if ref is None:
        return
    original = ref.code.get("commit")
    current = collect_code_version()
    same = original is not None and current.get("commit") == original
    clean = current.get("dirty") is False
    if same and clean:
        return
    message = (
        f"code differs from the original session: original commit {original or 'unknown'}, "
        f"current {format_code_version(current)}"
    )
    if require_same:
        raise RuntimeError(f"--require-same-code: {message}")
    logger.warning(message)


def _export(
    args: argparse.Namespace,
    paradigm: Paradigm,
    families: DeviceFamilies,
    *,
    pinned: bool,
) -> list[Path]:
    if args.source_file is not None:
        if args.config or args.device_config or has_config_flags(args):
            raise ValueError("export --from takes no other configuration inputs")
        document = read_session_config(args.source_file)
        recorded = get_paradigm(document.paradigm)
        if pinned and recorded.name != paradigm.name:
            raise ValueError(
                f"{args.source_file} records the {recorded.name!r} paradigm; "
                f"use `bcimi export` or `{recorded.command} export`"
            )
        # Checked like a replay (no missing or unknown fields); the export is
        # a template, not a replay, so it records no replay_of.
        resolved = dataclasses.replace(
            resolve_snapshot(document, recorded, families), replay_of=None
        )
    else:
        resolved = resolve_run(args, paradigm, families)
    return export_files(resolved, args.to, _export_metadata())


def _export_metadata() -> dict[str, object]:
    return session_metadata(
        session_id=None,
        data_dir=None,
        created_utc=utc_now(),
        code_version=collect_code_version(),
        kind=EXPORT_KIND,
    )


def _serve(
    resolved: ResolvedConfig,
    *,
    run_now: bool,
    families: DeviceFamilies,
    reward_catalog: RewardCatalog,
    locked: bool,
) -> int:
    """Assemble the optional panel and run sessions on the main thread."""
    from ..panel.server import PanelServer, lan_ipv4_addresses
    from .run_loop import RunLoop
    from .station import Station

    config = resolved.config
    station = Station(
        base=resolved, families=families, reward_catalog=reward_catalog,
        locked=locked, export_metadata=_export_metadata,
    )
    panel = None
    loop = RunLoop(
        station.controller,
        lambda run, view: start_session(
            run, view, families=families, reward_catalog=reward_catalog, publish_lsl=panel is not None,
        ),
    )
    try:
        if config.dashboard:
            try:
                panel = PanelServer(
                    station, config.dashboard_host, config.dashboard_port,
                    open_browser=config.dashboard_open,
                )
            except OSError as exc:
                logger.warning("web panel unavailable ({}); running once from the command line", exc)
        if panel is None or run_now:
            station.start({}, manual=False)
        if panel is None:
            loop.run_once()
            return 0

        logger.info("open {} and press 启动实验 (Ctrl+C quits)", panel.url)
        for url in panel.lan_urls:
            logger.info("  reachable from another computer: {}", url)
        if panel.is_wildcard:
            logger.warning("the web panel is reachable from other computers")
        elif panel.is_loopback:
            addresses = lan_ipv4_addresses()
            if addresses:
                logger.info("  add --dashboard-host 0.0.0.0 for LAN access via http://{}:{}/",
                            addresses[0], panel.port)
        loop.serve()
    finally:
        station.close()
        try:
            if panel is not None:
                panel.close()
        finally:
            if not station.controller.wait_closed(timeout=2.0):
                logger.warning("timed out waiting for the station to close")
    return 0


def main(
    argv: list[str] | None = None,
    *,
    paradigm: str | None = None,
    prog: str = "bcimi",
) -> int:
    """Run the command line.

    ``paradigm`` pins the command to one paradigm; the per-paradigm console
    scripts (``webgrid``) pass it, while ``bcimi`` resolves ``--paradigm``.
    """
    argv = normalize_argv(sys.argv[1:] if argv is None else argv)
    reward_catalog = get_reward_catalog()
    families = build_device_families(reward_catalog)
    try:
        selected, replay_paradigm, document = _select_paradigm(argv, paradigm, families)
    except ValueError as exc:
        setup_logging()
        logger.error("configuration error: {}", exc)
        return 2
    parser = build_parser(
        selected, families, prog=prog, pinned=paradigm is not None,
        replay_paradigm=replay_paradigm,
    )
    args = parser.parse_args(argv)
    setup_logging(debug=args.debug, log_file=args.log_file)
    logger.debug("{} {} started with argv={}", prog, __version__, argv)
    if args.command != "replay" and getattr(args, "paradigm", None):
        selected = get_paradigm(args.paradigm)
    try:
        if args.command == "export":
            for path in _export(args, selected, families, pinned=paradigm is not None):
                logger.info("wrote {}", path)
            return 0
        if args.command == "replay":
            resolved = resolve_replay(args, document, selected, families)
            _check_code(resolved, args.require_same_code)
        else:
            resolved = resolve_run(args, selected, families)
    except Exception as exc:  # noqa: BLE001 - report any configuration problem
        if args.debug:
            logger.exception("configuration error: {}", exc)
        else:
            logger.error("configuration error: {}", exc)
        return 2
    try:
        if args.command == "preview":
            written = selected.preview(resolved.config, args.png)
            logger.info("preview written to {}", written)
            return 0
        return _serve(
            resolved,
            run_now=args.run_now,
            families=families,
            reward_catalog=reward_catalog,
            locked=args.command == "replay",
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
