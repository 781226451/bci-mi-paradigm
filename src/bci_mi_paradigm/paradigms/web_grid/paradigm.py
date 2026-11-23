"""The web-grid target-selection paradigm.

A grid of cells is shown and one cell is highlighted; the cursor is moved by
the configured input source and the target is selected by a click or by
dwelling.  Hits add a target, misclicks subtract one, and throughput is
reported in bits per second (BPS).
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ...core.config import BaseConfig
from .config import WebGridConfig
from .settings import (
    CONFIG_FILE_FIELDS,
    DEVICE_FIELDS,
    FIELD_SCOPES,
    FORM_FIELDS,
    FORM_GROUPS,
    TRIAL_FIELDS,
)


class WebGridParadigm:
    """Paradigm descriptor for the web-grid task."""

    name = "web_grid"
    title = "BCI Web-Grid"
    command = "webgrid"
    description = (
        "A grid of cells is shown; one cell is highlighted. Move the cursor "
        "onto it and select it (click or dwell). Hits add a target, misclicks "
        "subtract one, and throughput is reported in bits per second (BPS)."
    )
    config_class = WebGridConfig
    field_scopes = FIELD_SCOPES
    config_fields = CONFIG_FILE_FIELDS
    device_fields = DEVICE_FIELDS
    trial_fields: Sequence[str] = TRIAL_FIELDS
    form_fields: Sequence[Mapping[str, Any]] = FORM_FIELDS
    form_groups: Sequence[str] = FORM_GROUPS
    webui_package = "bci_mi_paradigm.paradigms.web_grid.webui"

    # ------------------------------------------------------------------
    # command line
    # ------------------------------------------------------------------
    def add_cli_arguments(self, parser: argparse.ArgumentParser) -> None:
        grid = parser.add_argument_group("grid and task")
        grid.add_argument("--rows", type=int, help="grid rows (default: 12)")
        grid.add_argument("--cols", type=int, help="grid columns (default: 12)")
        grid.add_argument(
            "--trials",
            "--targets",
            dest="targets",
            type=int,
            help="trials (targets) per block (default: 40)",
        )
        grid.add_argument(
            "--selection", choices=("click", "dwell"), help="selection channel"
        )
        grid.add_argument(
            "--clamp-cursor-to-grid",
            dest="clamp_cursor_to_grid",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="keep the cursor inside the grid board (default: off)",
        )
        grid.add_argument(
            "--dwell-time", type=float, metavar="S", help="dwell duration in seconds"
        )
        grid.add_argument(
            "--trial-timeout",
            type=float,
            metavar="S",
            help="per-target timeout (0 disables)",
        )
        grid.add_argument(
            "--iti",
            type=float,
            metavar="S",
            help="inter-trial rest after a trial: empty grid, no target (default: 0)",
        )

    def cli_overrides(self, args: argparse.Namespace) -> Mapping[str, Any]:
        fields = {
            "rows": "rows",
            "cols": "cols",
            "targets": "targets",
            "selection": "selection",
            "clamp_cursor_to_grid": "clamp_cursor_to_grid",
            "dwell_time": "dwell_time",
            "trial_timeout": "trial_timeout",
            "iti": "iti",
        }
        return {
            field: getattr(args, arg_name)
            for arg_name, field in fields.items()
            if getattr(args, arg_name) is not None
        }

    # ------------------------------------------------------------------
    # panel / logging helpers
    # ------------------------------------------------------------------
    def progress(self, config: BaseConfig) -> Mapping[str, Any]:
        cfg = _grid_config(config)
        return {
            "blocks": cfg.blocks,
            "trials_per_block": cfg.targets,
            "rows": cfg.rows,
            "cols": cfg.cols,
        }

    def describe(self, config: BaseConfig) -> str:
        cfg = _grid_config(config)
        return (
            f"grid={cfg.rows}x{cfg.cols} blocks={cfg.blocks} "
            f"trials/block={cfg.targets} selection={cfg.selection}"
        )

    # ------------------------------------------------------------------
    # running
    # ------------------------------------------------------------------
    def run(
        self,
        config: BaseConfig,
        recorder: Any,
        monitor: Any = None,
    ) -> dict[str, Any]:
        from .runner import run_grid_session

        return run_grid_session(_grid_config(config), recorder, monitor=monitor)

    def preview(self, config: BaseConfig, path: Path) -> Path:
        import dataclasses

        from ...recording.markers import NullMarkerSink
        from .runner import WebGridApp

        preview_config = dataclasses.replace(_grid_config(config), fullscreen=False)
        app = WebGridApp(preview_config, recorder=None, marker_sink=NullMarkerSink())
        try:
            return app.render_preview(path)
        finally:
            app.close()


def _grid_config(config: BaseConfig) -> WebGridConfig:
    if not isinstance(config, WebGridConfig):
        raise TypeError(
            f"{type(config).__name__} is not a WebGridConfig; "
            f"use --paradigm {WebGridParadigm.name}"
        )
    return config


PARADIGM = WebGridParadigm()

__all__ = ["PARADIGM", "WebGridParadigm"]
