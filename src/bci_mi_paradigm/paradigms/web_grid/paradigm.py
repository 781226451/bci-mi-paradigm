"""The web-grid target-selection paradigm.

A grid of cells is shown and one cell is highlighted; the cursor is moved by
the configured input source and the target is selected by a click or by
dwelling.  Hits add a target, misclicks subtract one, and throughput is
reported in bits per second (BPS).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.monitor import SessionMonitor
from ...core.paradigm import ExperimentResult
from ...core.config import BaseConfig
from ...presentation.themes import get_theme
from .config import WebGridConfig
from .geometry import Layout
from .session import REQUIRED_BUTTON
from .settings import FORM_LAYOUT, TRIAL_FIELDS

if TYPE_CHECKING:
    from ...recording.lsl_cursor import LslCursorPublisher
    from ...presentation.window import PreparedPresentation

LSL_GRID_INDEX_BASE = 1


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
    trial_fields: Sequence[str] = TRIAL_FIELDS
    form_layout = FORM_LAYOUT
    webui_package = "bci_mi_paradigm.paradigms.web_grid.webui"

    # ------------------------------------------------------------------
    # panel / logging helpers
    # ------------------------------------------------------------------
    def progress(self, config: BaseConfig) -> Mapping[str, Any]:
        cfg = _grid_config(config)
        return {
            "blocks": cfg.blocks,
            "trials_per_block": cfg.trials,
            "rows": cfg.rows,
            "cols": cfg.cols,
        }

    def stream_extras(self, config: BaseConfig) -> Mapping[str, Any]:
        """Derived facts for the LSL state-stream metadata."""
        return {
            "required_button": REQUIRED_BUTTON,
            "grid_index_base": LSL_GRID_INDEX_BASE,
            "event_clock": "psychopy_monotonic",
        }

    def stream_state(self, state: dict[str, Any]) -> dict[str, Any]:
        """Export LSL target indices in the same convention as the grid labels."""
        target = state.get("target")
        if not isinstance(target, dict):
            return state
        row, col = target.get("row"), target.get("col")
        if type(row) is not int or type(col) is not int:
            return state
        return {
            **state,
            "target": {**target, "row": row + LSL_GRID_INDEX_BASE, "col": col + LSL_GRID_INDEX_BASE},
        }

    def describe(self, config: BaseConfig) -> str:
        cfg = _grid_config(config)
        return (
            f"grid={cfg.rows}x{cfg.cols} blocks={cfg.blocks} "
            f"trials/block={cfg.trials} selection={cfg.selection}"
        )

    # ------------------------------------------------------------------
    # running
    # ------------------------------------------------------------------
    def prepare_presentation(
        self, config: BaseConfig,
    ) -> AbstractContextManager[PreparedPresentation[Layout]]:
        from ...presentation.window import prepare_presentation

        cfg = _grid_config(config)
        return prepare_presentation(cfg, lambda width, height: grid_layout(cfg, width, height))

    def run(
        self,
        config: BaseConfig,
        recorder: Any,
        monitor: SessionMonitor,
        *,
        presentation: PreparedPresentation[Layout] | None = None,
        cursor_stream: LslCursorPublisher | None = None,
    ) -> ExperimentResult:
        from .reporting import result_metrics
        from .runner import run_grid_session

        summary = run_grid_session(
            _grid_config(config), recorder, monitor=monitor, presentation=presentation,
            cursor_stream=cursor_stream,
        )
        return ExperimentResult(
            status="aborted" if summary.get("aborted") else "finished",
            duration_s=summary["duration_s"],
            metrics=result_metrics(summary),
        )


    def preview(self, config: BaseConfig, path: Path) -> Path:
        import dataclasses

        from .runner import WebGridApp

        preview_config = dataclasses.replace(_grid_config(config), fullscreen=False)
        app = WebGridApp(preview_config, recorder=None)
        try:
            return app.render_preview(path)
        finally:
            app.close()


def grid_layout(config: WebGridConfig, width: int, height: int) -> Layout:
    theme_layout = get_theme(config.theme).layout
    return Layout.create(
        width, height, config.rows, config.cols,
        margin_fraction=theme_layout.grid_margin,
        line_width_factor=theme_layout.grid_line_width_factor,
    )


def _grid_config(config: BaseConfig) -> WebGridConfig:
    if not isinstance(config, WebGridConfig):
        raise TypeError(
            f"{type(config).__name__} is not a WebGridConfig; "
            f"use --paradigm {WebGridParadigm.name}"
        )
    return config


PARADIGM = WebGridParadigm()

__all__ = ["PARADIGM", "WebGridParadigm"]
