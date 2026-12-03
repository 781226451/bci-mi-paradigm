"""Configuration of the web-grid target-selection paradigm."""

from __future__ import annotations

from dataclasses import dataclass

from ...core.config import BaseConfig
from ...core.params import CONDITION, EXPERIMENT, HOST, Form, param
from .bps import BPS_CUMULATIVE_SCOPES, BPS_MODES, BPS_ROLLING_CLOCKS


@dataclass(frozen=True)
class WebGridConfig(BaseConfig):
    """Grid geometry, trial count and selection rule of the web-grid task."""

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

    bps_mode: str = param(
        "rolling", scope=EXPERIMENT, replay=HOST,
        choices=BPS_MODES,
        form=Form("模式"), help="BPS calculation for the dashboard and the recorded results",
    )

    bps_cumulative_scope: str = param(
        "block", scope=EXPERIMENT, replay=HOST, choices=BPS_CUMULATIVE_SCOPES,
        form=Form("范围"), help="cumulative BPS scope",
    )
    bps_rolling_clock: str = param(
        "active", scope=EXPERIMENT, replay=HOST, choices=BPS_ROLLING_CLOCKS,
        form=Form("计时"),
        help="rolling BPS time base; active_without_dwell needs dwell selection",
    )
    bps_window_seconds: float = param(
        60.0, scope=EXPERIMENT, replay=HOST,
        form=Form("窗口 (s)", step=0.1), help="rolling BPS window in seconds of the selected clock",
    )

    title = "BCI Web-Grid"

    def validate_relations(self) -> None:
        super().validate_relations()
        if self.bps_mode == "rolling" and self.bps_window_seconds <= 0:
            raise ValueError("bps_window_seconds must be greater than zero")
        if self.selection != "dwell" and self.bps_rolling_clock == "active_without_dwell":
            # Click selection has no dwell period to leave out of the clock.
            raise ValueError("bps_rolling_clock 'active_without_dwell' requires selection 'dwell'")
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
