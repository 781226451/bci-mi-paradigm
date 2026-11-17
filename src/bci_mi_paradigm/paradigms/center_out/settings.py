"""Parameter scopes, web-form description and trial columns for center-out.

The shared scopes live in :mod:`bci_mi_paradigm.core.settings`; this module adds
the paradigm's design fields and exposes the merged mappings the CLI and the
panel consume.
"""

from __future__ import annotations

from ...core.settings import (
    BOOTSTRAP_FIELDS,
    DEFAULT_SOURCE,
    DEVICE_FIELDS,
    SCOPE_BOOTSTRAP,
    SCOPE_DEVICE,
    SCOPE_EXPERIMENT,
    SOURCE_CLI,
    SOURCE_CONFIG,
    SOURCE_DEVICE,
    SOURCE_WEBUI,
    THEMES,
)
from ...core.settings import (
    CONFIG_FILE_FIELDS as BASE_CONFIG_FILE_FIELDS,
)
from ...core.settings import (
    EXPERIMENT_FIELDS as BASE_EXPERIMENT_FIELDS,
)
from ...core.settings import (
    FIELD_SCOPES as BASE_FIELD_SCOPES,
)

# Design fields that only exist for a centre-out reaching task.
CENTER_OUT_EXPERIMENT_FIELDS = frozenset(
    {
        "target_count",
        "trials",
        "selection",
        "dwell_time",
        "trial_timeout",
        "iti",
        "ring_radius",
        "target_radius",
        "start_radius",
        "angle_offset_deg",
        "auto_recenter",
    }
)

EXPERIMENT_FIELDS = BASE_EXPERIMENT_FIELDS | CENTER_OUT_EXPERIMENT_FIELDS
FIELD_SCOPES: dict[str, str] = {
    **BASE_FIELD_SCOPES,
    **{name: SCOPE_EXPERIMENT for name in CENTER_OUT_EXPERIMENT_FIELDS},
}
CONFIG_FILE_FIELDS: frozenset[str] = (
    BASE_CONFIG_FILE_FIELDS | CENTER_OUT_EXPERIMENT_FIELDS
)

# ----------------------------------------------------------------------
# Parameter form for the paradigm's own settings
# ----------------------------------------------------------------------
FORM_FIELDS: tuple[dict[str, object], ...] = (
    # --- experiment design ---------------------------------------------
    {"name": "blocks", "label": "Block 数", "type": "int", "min": 1, "max": 100,
     "group": "实验设计"},
    {"name": "trials", "label": "每个 Block 的 Trial 数", "type": "int",
     "min": 1, "max": 10000, "group": "实验设计"},
    {"name": "target_count", "label": "外周目标数", "type": "int", "min": 2,
     "max": 16, "group": "实验设计"},
    {"name": "ring_radius", "label": "目标环半径", "type": "float", "min": 0.1,
     "max": 0.95, "step": 0.05, "group": "实验设计",
     "hint": "相对半屏最小边，1.0 = 半屏"},
    {"name": "target_radius", "label": "目标半径", "type": "float", "min": 0.02,
     "max": 0.3, "step": 0.01, "group": "实验设计",
     "hint": "相对半屏最小边"},
    {"name": "start_radius", "label": "中心起始区半径", "type": "float",
     "min": 0.02, "max": 0.3, "step": 0.01, "group": "实验设计",
     "hint": "光标需先回到中心区，目标才激活"},
    {"name": "block_rest", "label": "Block 间休息 (s)", "type": "float",
     "min": 0, "max": 600, "step": 5, "group": "实验设计"},
    # --- task ------------------------------------------------------------
    {"name": "selection", "label": "选择方式", "type": "choice",
     "options": ["dwell", "click"], "group": "任务"},
    {"name": "dwell_time", "label": "停留时长 (s)", "type": "float", "min": 0.05,
     "max": 10, "step": 0.05, "group": "任务", "hint": "仅 dwell 模式"},
    {"name": "trial_timeout", "label": "单 Trial 超时 (s)", "type": "float",
     "min": 0, "max": 600, "step": 1, "group": "任务", "hint": "0 = 关闭"},
    {"name": "iti", "label": "Trial 间休息 (s)", "type": "float", "min": 0,
     "max": 60, "step": 0.1, "group": "任务", "hint": "0 = 无"},
    {"name": "angle_offset_deg", "label": "目标环旋转 (°)", "type": "float",
     "min": 0, "max": 360, "step": 5, "group": "任务"},
    {"name": "auto_recenter", "label": "命中后自动回中", "type": "bool",
     "group": "任务", "hint": "默认开启；选中目标后光标自动跳回中心"},
    {"name": "max_seconds", "label": "单 Block 时间上限 (s)", "type": "float",
     "min": 0, "max": 36000, "step": 30, "group": "任务", "hint": "0 = 关闭"},
    {"name": "countdown_seconds", "label": "倒计时 (s)", "type": "float",
     "min": 0, "max": 10, "step": 0.5, "group": "任务"},
    {"name": "seed", "label": "随机种子", "type": "int", "min": 0,
     "max": 2147483647, "group": "任务"},
    {"name": "require_clean_git", "label": "要求工作区干净", "type": "bool",
     "group": "任务", "hint": "严格可复现；有未提交修改时拒绝启动"},
)

FORM_GROUPS: tuple[str, ...] = ("实验设计", "任务")

TRIAL_FIELDS: tuple[str, ...] = (
    "trial_index",
    "target_index",
    "target_label",
    "angle_deg",
    "target_x_px",
    "target_y_px",
    "onset_s",
    "armed_s",
    "offset_s",
    "rt_s",
    "outcome",
    "reason",
    "correct",
    "misclicks",
    "button",
    "path_px",
    "straight_px",
    "path_efficiency",
    "dwell",
)

__all__ = [
    "BOOTSTRAP_FIELDS",
    "CENTER_OUT_EXPERIMENT_FIELDS",
    "CONFIG_FILE_FIELDS",
    "DEFAULT_SOURCE",
    "DEVICE_FIELDS",
    "EXPERIMENT_FIELDS",
    "FIELD_SCOPES",
    "FORM_FIELDS",
    "FORM_GROUPS",
    "SCOPE_BOOTSTRAP",
    "SCOPE_DEVICE",
    "SCOPE_EXPERIMENT",
    "SOURCE_CLI",
    "SOURCE_CONFIG",
    "SOURCE_DEVICE",
    "SOURCE_WEBUI",
    "THEMES",
    "TRIAL_FIELDS",
]
