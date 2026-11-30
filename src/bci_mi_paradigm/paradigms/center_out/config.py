"""Configuration of the center-out reaching paradigm."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ...core.config import BaseConfig
from .settings import (
    CONFIG_FILE_FIELDS,
    DEVICE_FIELDS,
    EXPERIMENT_FIELDS,
    FIELD_SCOPES,
)

_SELECTION_MODES = ("dwell", "click")


@dataclass(frozen=True)
class CenterOutConfig(BaseConfig):
    """Ring geometry, trial count and selection rule of the center-out task."""

    # --- task -------------------------------------------------------------
    target_count: int = 8  # peripheral targets on the ring
    trials: int = 40  # trials per block
    selection: str = "dwell"  # dwell | click
    dwell_time: float = 0.4
    trial_timeout: float = 20.0  # 0 disables the per-target timeout
    iti: float = 0.5  # inter-trial rest after a trial
    auto_recenter: bool = True  # jump the cursor back to the centre after a hit

    # --- geometry (normalised to half of the smaller window dimension) ----
    ring_radius: float = 0.6  # distance from centre to target centres
    target_radius: float = 0.09  # target disc radius
    start_radius: float = 0.12  # centre start zone radius
    angle_offset_deg: float = 0.0  # rotate the whole ring

    title = "Center-Out"
    experiment_fields = EXPERIMENT_FIELDS
    field_scopes = FIELD_SCOPES
    config_fields = CONFIG_FILE_FIELDS
    device_fields = DEVICE_FIELDS

    def validate_experiment(self) -> None:
        super().validate_experiment()
        if not 2 <= self.target_count <= 16:
            raise ValueError("target_count must be between 2 and 16")
        if self.trials < 1:
            raise ValueError("trials must be >= 1")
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
        if not 0.1 <= self.ring_radius <= 0.95:
            raise ValueError("ring_radius must be between 0.1 and 0.95")
        if not 0.02 <= self.target_radius <= 0.3:
            raise ValueError("target_radius must be between 0.02 and 0.3")
        if not 0.02 <= self.start_radius <= 0.3:
            raise ValueError("start_radius must be between 0.02 and 0.3")
        if self.ring_radius <= self.start_radius + self.target_radius:
            raise ValueError(
                "ring_radius must exceed start_radius + target_radius "
                "(the ring must stay outside the start zone)"
            )
        gap = self.ring_radius * math.sin(math.pi / self.target_count)
        if self.target_radius >= gap:
            raise ValueError(
                "target_radius is too large for this target_count; targets "
                "would overlap"
            )
        if not 0 <= self.angle_offset_deg <= 360:
            raise ValueError("angle_offset_deg must be between 0 and 360")

    # ------------------------------------------------------------------
    @property
    def total_trials(self) -> int:
        return self.blocks * self.trials
