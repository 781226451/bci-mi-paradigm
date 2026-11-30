"""Configuration of the web-grid target-selection paradigm."""

from __future__ import annotations

from dataclasses import dataclass

from ...core.config import BaseConfig
from .settings import (
    CONFIG_FILE_FIELDS,
    DEVICE_FIELDS,
    EXPERIMENT_FIELDS,
    FIELD_SCOPES,
)

_SELECTION_MODES = ("click", "dwell")


@dataclass(frozen=True)
class WebGridConfig(BaseConfig):
    """Grid geometry, trial count and selection rule of the web-grid task."""

    # --- grid / task ------------------------------------------------------
    rows: int = 12
    cols: int = 12
    targets: int = 40  # trials (targets) per block
    selection: str = "click"  # click | dwell
    clamp_cursor_to_grid: bool = False  # keep the cursor inside the grid board
    dwell_time: float = 1.0
    trial_timeout: float = 15.0  # 0 disables the per-target timeout
    iti: float = 0.0  # inter-trial rest (blank grid, no target) after a trial

    title = "BCI Web-Grid"
    experiment_fields = EXPERIMENT_FIELDS
    field_scopes = FIELD_SCOPES
    config_fields = CONFIG_FILE_FIELDS
    device_fields = DEVICE_FIELDS

    def validate_experiment(self) -> None:
        super().validate_experiment()
        if not 2 <= self.rows <= 40:
            raise ValueError("rows must be between 2 and 40")
        if not 2 <= self.cols <= 40:
            raise ValueError("cols must be between 2 and 40")
        if self.targets < 1:
            raise ValueError("targets (trials per block) must be >= 1")
        if self.selection not in _SELECTION_MODES:
            raise ValueError(f"selection must be one of {_SELECTION_MODES}")
        if self.selection == "dwell":
            if self.dwell_time <= 0:
                raise ValueError("dwell_time must be > 0 in dwell mode")
            if self.trial_timeout > 0 and self.trial_timeout <= self.dwell_time:
                raise ValueError("trial_timeout must exceed dwell_time")
        if self.trial_timeout < 0:
            raise ValueError("trial_timeout must be >= 0")
        if not 0 <= self.iti <= 60:
            raise ValueError("iti must be between 0 and 60 s")

    # ------------------------------------------------------------------
    @property
    def n_cells(self) -> int:
        return self.rows * self.cols

    @property
    def total_trials(self) -> int:
        return self.blocks * self.targets
