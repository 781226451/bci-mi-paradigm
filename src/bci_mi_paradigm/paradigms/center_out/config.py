"""Configuration of the center-out reaching paradigm."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ...core.config import BaseConfig
from ...core.params import CONDITION, EXPERIMENT, Form, param


@dataclass(frozen=True)
class CenterOutConfig(BaseConfig):
    """Ring geometry, trial count and selection rule of the center-out task."""

    # --- task -------------------------------------------------------------
    target_count: int = param(
        8, scope=EXPERIMENT, replay=CONDITION, min=2, max=16,
        form=Form("外周目标数"), help="peripheral targets on the ring",
    )
    trials: int = param(
        40, scope=EXPERIMENT, replay=CONDITION, min=1, max=10000,
        form=Form("每个 Block 的 Trial 数"), help="trials (reaches) per block",
    )
    max_seconds: float = param(
        300.0, scope=EXPERIMENT, replay=CONDITION, min=0, max=36000,
        form=Form("单 Block 时间上限 (s)", hint="0 = 关闭", step=30),
        help="per-block time limit in seconds (0 = off)",
    )
    selection: str = param(
        "dwell", scope=EXPERIMENT, replay=CONDITION, choices=("dwell", "click"),
        form=Form("选择方式"), help="selection channel",
    )
    dwell_time: float = param(
        0.4, scope=EXPERIMENT, replay=CONDITION, min=0.05, max=10,
        form=Form("停留时长 (s)", hint="仅 dwell 模式", step=0.05),
        help="dwell duration in seconds",
    )
    trial_timeout: float = param(
        20.0, scope=EXPERIMENT, replay=CONDITION, min=0, max=600,
        form=Form("单 Trial 超时 (s)", hint="0 = 关闭", step=1),
        help="per-target timeout after activation in seconds (0 disables)",
    )
    iti: float = param(
        0.5, scope=EXPERIMENT, replay=CONDITION, min=0, max=60,
        form=Form("Trial 间休息 (s)", hint="0 = 无", step=0.1),
        help="inter-trial rest after a trial in seconds",
    )
    auto_recenter: bool = param(
        True, scope=EXPERIMENT, replay=CONDITION,
        form=Form("命中后自动回中", hint="默认开启；选中目标后光标自动跳回中心"),
        help="jump the cursor back to the centre after a hit",
    )

    # --- geometry (normalised to half of the smaller window dimension) ----
    ring_radius: float = param(
        0.6, scope=EXPERIMENT, replay=CONDITION, min=0.1, max=0.95,
        form=Form("目标环半径", hint="相对半屏最小边，1.0 = 半屏", step=0.05),
        help="ring radius relative to half the smaller window side",
    )
    target_radius: float = param(
        0.09, scope=EXPERIMENT, replay=CONDITION, min=0.02, max=0.3,
        form=Form("目标半径", hint="相对半屏最小边", step=0.01),
        help="target radius relative to half the smaller window side",
    )
    start_radius: float = param(
        0.12, scope=EXPERIMENT, replay=CONDITION, min=0.02, max=0.3,
        form=Form("中心起始区半径", hint="光标需先回到中心区，目标才激活", step=0.01),
        help="centre start-zone radius relative to half the smaller side",
    )
    angle_offset_deg: float = param(
        0.0, scope=EXPERIMENT, replay=CONDITION, min=0, max=360,
        form=Form("目标环旋转 (°)", step=5), help="rotate the target ring in degrees",
    )

    title = "Center-Out"

    def validate_relations(self) -> None:
        super().validate_relations()
        if (
            self.selection == "dwell"
            and self.trial_timeout > 0
            and self.trial_timeout <= self.dwell_time
        ):
            raise ValueError("trial_timeout must exceed dwell_time")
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

    # ------------------------------------------------------------------
    @property
    def total_trials(self) -> int:
        return self.blocks * self.trials
