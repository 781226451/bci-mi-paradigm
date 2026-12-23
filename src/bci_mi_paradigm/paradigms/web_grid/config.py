"""Configuration of the web-grid target-selection paradigm."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from ...core.config import BaseConfig
from ...core.params import CONDITION, DEVICE, EXPERIMENT, HOST, NON_BLANK, Form, param

_LSL = "LSL 行为流"


@dataclass(frozen=True)
class WebGridConfig(BaseConfig):
    """Grid geometry, trial count and selection rule of the web-grid task."""

    lsl_state: bool = param(
        False, scope=DEVICE, replay=HOST,
        form=Form(f"发布 {_LSL}", _LSL, hint="每帧发送状态、光标和事件"),
        help="publish the Web Grid LSL behavior stream on each display flip",
    )
    lsl_state_stream: str = param(
        "BcimiFrame", scope=DEVICE, replay=HOST, pattern=NON_BLANK,
        form=Form("逐帧行为流名称", _LSL), help="LSL frame stream name",
    )
    # Flip-driven streams have no configurable polling interval.
    lsl_state_rate: ClassVar[float] = 0.0

    rows: int = param(
        12, scope=EXPERIMENT, replay=CONDITION, min=2, max=40,
        form=Form("Grid 行数"), help="grid rows",
    )
    cols: int = param(
        12, scope=EXPERIMENT, replay=CONDITION, min=2, max=40,
        form=Form("Grid 列数"), help="grid columns",
    )
    trials: int = param(
        40, scope=EXPERIMENT, replay=CONDITION, min=1, max=10000,
        form=Form("每个 Block 的 Trial 数"), help="trials (targets) per block",
    )
    selection: str = param(
        "click", scope=EXPERIMENT, replay=CONDITION, choices=("click", "dwell"),
        form=Form("选择方式"), help="selection channel",
    )
    clamp_cursor_to_grid: bool = param(
        False, scope=EXPERIMENT, replay=CONDITION,
        form=Form("光标限制在 Grid 内", hint="开启后光标停在网格外沿，不进入四周空白区"),
        help="keep the cursor inside the grid board",
    )
    dwell_time: float = param(
        1.0, scope=EXPERIMENT, replay=CONDITION, min=0.01, max=10,
        form=Form("停留时长 (s)", hint="仅 dwell 模式", step=0.01),
        help="dwell duration in seconds",
    )
    trial_timeout: float = param(
        15.0, scope=EXPERIMENT, replay=CONDITION, min=0, max=600,
        form=Form("单 Trial 超时 (s)", hint="0 = 关闭", step=1),
        help="per-target timeout in seconds (0 disables)",
    )
    iti: float = param(
        0.0, scope=EXPERIMENT, replay=CONDITION, min=0, max=60,
        form=Form("Trial 间休息 (s)", hint="0 = 无", step=0.5),
        help="inter-trial rest after a trial: empty grid, no target",
    )

    title = "BCI Web-Grid"
    structured_events = True

    def validate_relations(self) -> None:
        super().validate_relations()
        if (
            self.selection == "dwell"
            and self.trial_timeout > 0
            and self.trial_timeout <= self.dwell_time
        ):
            raise ValueError("trial_timeout must exceed dwell_time")

    # ------------------------------------------------------------------
    @property
    def n_cells(self) -> int:
        return self.rows * self.cols

    @property
    def total_trials(self) -> int:
        return self.blocks * self.trials
