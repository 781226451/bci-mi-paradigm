"""The center-out reaching paradigm.

Targets sit on a ring around the centre.  The cursor must return to the centre
start zone before the highlighted target becomes active; the participant then
moves to it and selects it by dwell or click.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ...core.config import BaseConfig
from .config import CenterOutConfig
from .settings import (
    CONFIG_FILE_FIELDS,
    DEVICE_FIELDS,
    FIELD_SCOPES,
    FORM_FIELDS,
    FORM_GROUPS,
    TRIAL_FIELDS,
)


class CenterOutParadigm:
    """Paradigm descriptor for the center-out task."""

    name = "center_out"
    title = "Center-Out"
    command = "centerout"
    description = (
        "Targets sit on a ring around the centre. Return the cursor to the "
        "centre circle to activate the highlighted target, then reach it and "
        "select it (dwell or click). Success rate, reaction time and path "
        "efficiency are recorded."
    )
    config_class = CenterOutConfig
    field_scopes = FIELD_SCOPES
    config_fields = CONFIG_FILE_FIELDS
    device_fields = DEVICE_FIELDS
    trial_fields: Sequence[str] = TRIAL_FIELDS
    form_fields: Sequence[Mapping[str, Any]] = FORM_FIELDS
    form_groups: Sequence[str] = FORM_GROUPS
    webui_package = "bci_mi_paradigm.paradigms.center_out.webui"

    # ------------------------------------------------------------------
    # command line
    # ------------------------------------------------------------------
    def add_cli_arguments(self, parser: argparse.ArgumentParser) -> None:
        group = parser.add_argument_group("center-out task")
        group.add_argument(
            "--target-count", type=int, help="peripheral targets on the ring "
            "(default: 8)"
        )
        group.add_argument(
            "--trials",
            dest="trials",
            type=int,
            help="trials (reaches) per block (default: 40)",
        )
        group.add_argument(
            "--selection", choices=("dwell", "click"), help="selection channel"
        )
        group.add_argument(
            "--dwell-time", type=float, metavar="S", help="dwell duration in seconds"
        )
        group.add_argument(
            "--trial-timeout",
            type=float,
            metavar="S",
            help="per-target timeout after activation (0 disables)",
        )
        group.add_argument(
            "--iti",
            type=float,
            metavar="S",
            help="inter-trial rest after a trial (default: 0.5)",
        )
        group.add_argument(
            "--ring-radius",
            type=float,
            help="ring radius relative to half the smaller window side (default 0.6)",
        )
        group.add_argument(
            "--target-radius",
            type=float,
            help="target radius relative to half the smaller window side (default 0.09)",
        )
        group.add_argument(
            "--start-radius",
            type=float,
            help="centre start-zone radius relative to half the smaller side "
            "(default 0.12)",
        )
        group.add_argument(
            "--angle-offset",
            dest="angle_offset_deg",
            type=float,
            metavar="DEG",
            help="rotate the target ring (default 0)",
        )
        group.add_argument(
            "--auto-recenter",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="jump the cursor back to the centre after a hit "
            "(default: keep it on the target)",
        )

    def cli_overrides(self, args: argparse.Namespace) -> Mapping[str, Any]:
        fields = {
            "target_count": "target_count",
            "trials": "trials",
            "selection": "selection",
            "dwell_time": "dwell_time",
            "trial_timeout": "trial_timeout",
            "iti": "iti",
            "ring_radius": "ring_radius",
            "target_radius": "target_radius",
            "start_radius": "start_radius",
            "angle_offset_deg": "angle_offset_deg",
            "auto_recenter": "auto_recenter",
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
        cfg = _center_config(config)
        return {
            "blocks": cfg.blocks,
            "trials_per_block": cfg.trials,
            "target_count": cfg.target_count,
            "ring_radius": cfg.ring_radius,
        }

    def describe(self, config: BaseConfig) -> str:
        cfg = _center_config(config)
        return (
            f"targets={cfg.target_count} blocks={cfg.blocks} "
            f"trials/block={cfg.trials} ring={cfg.ring_radius:g} "
            f"selection={cfg.selection}"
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
        from .runner import run_center_out_session

        return run_center_out_session(
            _center_config(config), recorder, monitor=monitor
        )

    def preview(self, config: BaseConfig, path: Path) -> Path:
        import dataclasses

        from ...recording.markers import NullMarkerSink
        from .runner import CenterOutApp

        preview_config = dataclasses.replace(_center_config(config), fullscreen=False)
        app = CenterOutApp(preview_config, recorder=None, marker_sink=NullMarkerSink())
        try:
            return app.render_preview(path)
        finally:
            app.close()


def _center_config(config: BaseConfig) -> CenterOutConfig:
    if not isinstance(config, CenterOutConfig):
        raise TypeError(
            f"{type(config).__name__} is not a CenterOutConfig; "
            f"use --paradigm {CenterOutParadigm.name}"
        )
    return config


PARADIGM = CenterOutParadigm()

__all__ = ["PARADIGM", "CenterOutParadigm"]
