"""The center-out reaching paradigm.

Targets sit on a ring around the centre.  The cursor must return to the centre
start zone before the highlighted target becomes active; the participant then
moves to it and selects it by dwell or click.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ...core.monitor import SessionMonitor
from ...core.paradigm import ExperimentResult
from ...core.config import BaseConfig
from .config import CenterOutConfig
from .settings import FORM_LAYOUT, TRIAL_FIELDS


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
    trial_fields: Sequence[str] = TRIAL_FIELDS
    form_layout = FORM_LAYOUT
    webui_package = "bci_mi_paradigm.paradigms.center_out.webui"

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
        monitor: SessionMonitor,
    ) -> ExperimentResult:
        from .reporting import result_metrics
        from .runner import run_center_out_session

        summary = run_center_out_session(_center_config(config), recorder, monitor=monitor)
        return ExperimentResult(
            aborted=bool(summary.get("aborted", False)), duration_s=summary["duration_s"],
            metrics=result_metrics(summary),
        )

    def preview(self, config: BaseConfig, path: Path) -> Path:
        import dataclasses

        from .runner import CenterOutApp

        preview_config = dataclasses.replace(_center_config(config), fullscreen=False)
        app = CenterOutApp(preview_config, recorder=None)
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
