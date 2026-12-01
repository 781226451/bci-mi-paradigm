"""Parameter form: the single source of truth for the page and validation.

The page renders itself from :func:`form_schema`; submitted values are
converted and validated by :func:`coerce_params` before a run may start.

The form is a composition: the framework contributes the fields every paradigm
shares (session identity, reward, input devices, display, markers) and the
paradigm contributes the entries for its own design settings, in its own
groups.  The paradigm's groups are inserted right after the session block, so
the page reads: session → experiment design → task → reward → input → display →
markers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..core.config import BaseConfig, parse_config_int
from ..core.paradigm import Paradigm
from ..core.reward_config import RewardSchemas, reward_devices, reward_units
from ..reward.sink import get_reward_catalog
from ..core.settings import THEMES
from ..paradigms import get_paradigm

# ----------------------------------------------------------------------
# Framework-owned part of the parameter form
# ----------------------------------------------------------------------
_FORM: tuple[dict[str, Any], ...] = (
    # session
    {"name": "subject", "label": "被试", "type": "text", "group": "会话"},
    {"name": "session", "label": "会话标签", "type": "text", "group": "会话",
     "hint": "留空 = 当前时间戳"},
    {"name": "output_dir", "label": "数据目录", "type": "text", "group": "会话"},
    # input
    {"name": "input", "label": "输入方式", "type": "choice",
     "options": ["mouse", "demo", "joystick", "lsl"], "group": "输入"},
    # Device-specific fields are not shown inline: the "输入设备" card opens a
    # dialog with only the fields marked for the selected mode.
    {"name": "demo_speed", "label": "autopilot 速度", "type": "float", "min": 0.1,
     "max": 20, "step": 0.1, "group": "输入", "dialog": "demo"},
    {"name": "joystick_port", "label": "串口", "type": "text",
     "group": "输入", "dialog": "joystick", "hint": "如 COM4"},
    {"name": "joystick_baud", "label": "波特率", "type": "int", "min": 300,
     "max": 2000000, "group": "输入", "dialog": "joystick"},
    {"name": "joystick_address", "label": "总线地址", "type": "int", "min": 0,
     "max": 64, "group": "输入", "dialog": "joystick",
     "hint": "0 = 通用 9 字节帧；1–64 = 总线模式"},
    {"name": "joystick_speed", "label": "满偏速度 (px/s)", "type": "float",
     "min": 1, "max": 5000, "step": 10, "group": "输入", "dialog": "joystick"},
    {"name": "joystick_speed_factor", "label": "速度系数", "type": "float",
     "min": 0.05, "max": 5, "step": 0.05, "group": "输入",
     "dialog": "joystick",
     "hint": "1.0 = 原始速度；实际速度 = 满偏速度 × 系数"},
    {"name": "joystick_invert_x", "label": "X 轴反向", "type": "bool",
     "group": "输入", "dialog": "joystick", "hint": "左右方向取反"},
    {"name": "joystick_invert_y", "label": "Y 轴反向", "type": "bool",
     "group": "输入", "dialog": "joystick", "hint": "上下方向取反"},
    {"name": "joystick_stale_after", "label": "无帧超时 (s)", "type": "float",
     "min": 0.05, "max": 10, "step": 0.05, "group": "输入",
     "dialog": "joystick", "hint": "定时发送超过该时长无帧则停住光标（默认 0.4s）"},
    {"name": "lsl_velocity_stream", "label": "速度流名称", "type": "text",
     "group": "输入", "dialog": "lsl"},
    {"name": "lsl_velocity_type", "label": "速度流类型", "type": "text",
     "group": "输入", "dialog": "lsl"},
    {"name": "lsl_velocity_timeout", "label": "解析超时 (s)", "type": "float",
     "min": 0.1, "max": 60, "step": 0.5, "group": "输入", "dialog": "lsl"},
    {"name": "lsl_velocity_stale_after", "label": "无样本超时 (s)", "type": "float",
     "min": 0.1, "max": 60, "step": 0.1, "group": "输入", "dialog": "lsl"},
    # display
    {"name": "theme", "label": "视觉主题", "type": "choice",
     "options": list(THEMES), "group": "显示"},
    {"name": "fullscreen", "label": "全屏运行", "type": "bool", "group": "显示"},
    {"name": "window_width", "label": "窗口宽", "type": "int", "min": 640,
     "max": 7680, "group": "显示"},
    {"name": "window_height", "label": "窗口高", "type": "int", "min": 480,
     "max": 4320, "group": "显示"},
    {"name": "auto_exit", "label": "结束后自动关闭", "type": "bool", "group": "显示"},
    # markers / LSL
    {"name": "lsl", "label": "发布 LSL 标记", "type": "bool", "group": "标记"},
    {"name": "lsl_stream", "label": "标记流名称", "type": "text", "group": "标记"},
    # --- reward part 1: the external device -----------------------------
    # Port, baud rate and the timed-TTL pin are protocol details of the
    # device, so they are asked for in the "设备配置…" dialog / device TOML.
    {"name": "reward", "label": "奖励设备", "type": "choice",
     "group": "奖励设备",
     "hint": "选择当前 session 使用的 reward backend"},
    # --- reward part 2: the schedule and magnitude -----------------------
    {"name": "reward_policy", "label": "发放策略", "type": "choice",
     "options": ["per_hit", "ratio", "none"], "group": "奖励策略",
     "hint": "per_hit = 每次命中；ratio = 每 N 次命中；none = 不发"},
    {"name": "reward_ratio", "label": "每 N 次命中 (ratio)", "type": "int",
     "min": 1, "max": 100, "group": "奖励策略"},
    {"name": "reward_magnitude", "label": "奖励强度", "type": "float", "min": 1,
     "max": 65535, "step": 1, "group": "奖励策略",
     "hint": "物理量；单位由奖励设备决定"},
    {"name": "reward_unit", "label": "强度单位", "type": "choice",
     "group": "奖励策略"},
)

# Group order after the paradigm's own groups.
BASE_GROUPS: tuple[str, ...] = ("奖励设备", "奖励策略", "输入", "显示", "标记")

_SESSION_GROUP = "会话"


def _paradigm(paradigm: Paradigm | None = None) -> Paradigm:
    return paradigm or get_paradigm()


def form_schema(
    paradigm: Paradigm | None = None, *, reward_schemas: RewardSchemas | None = None
) -> list[dict[str, Any]]:
    """Field descriptions, in display order, with their group."""
    resolved = _paradigm(paradigm)
    schemas = get_reward_catalog().schemas if reward_schemas is None else reward_schemas
    session = [dict(field) for field in _FORM if field["group"] == _SESSION_GROUP]
    rest = [dict(field) for field in _FORM if field["group"] != _SESSION_GROUP]
    fields = session + [dict(field) for field in resolved.form_fields] + rest
    for field in fields:
        if field["name"] == "reward":
            field["options"] = list(reward_devices(schemas))
        elif field["name"] == "reward_unit":
            field["options"] = list(reward_units(schemas))
    return fields


def form_groups(paradigm: Paradigm | None = None) -> list[str]:
    """Group names in display order."""
    resolved = _paradigm(paradigm)
    return [_SESSION_GROUP, *resolved.form_groups, *BASE_GROUPS]


def fields_by_name(
    paradigm: Paradigm | None = None, *, reward_schemas: RewardSchemas | None = None
) -> dict[str, dict[str, Any]]:
    """Form entries keyed by config field name."""
    return {field["name"]: field for field in form_schema(paradigm, reward_schemas=reward_schemas)}


def coerce_params(
    payload: Mapping[str, Any],
    base: BaseConfig,
    paradigm: Paradigm | None = None,
    *,
    validate: bool = True,
    reward_schemas: RewardSchemas | None = None,
) -> BaseConfig:
    """Layer form values over ``base``, validating unless more fields must be merged."""
    resolved = _paradigm(paradigm)
    schemas = get_reward_catalog().schemas if reward_schemas is None else reward_schemas
    fields = fields_by_name(resolved, reward_schemas=schemas)
    unknown = sorted(set(payload) - set(fields))
    if unknown:
        raise ValueError(f"未知参数: {', '.join(unknown)}")
    values: dict[str, Any] = {}
    for name, raw in payload.items():
        field = fields[name]
        kind = field["type"]
        try:
            if kind == "bool":
                values[name] = bool(raw)
            elif name == "reward_ratio":
                values[name] = parse_config_int(raw, name)
            elif kind == "int":
                values[name] = int(raw)
            elif kind == "float":
                if name == "reward_magnitude" and isinstance(raw, bool):
                    raise ValueError("reward_magnitude must be a number")
                values[name] = float(raw)
            elif kind == "choice":
                if name in ("reward", "reward_policy", "reward_unit") and not isinstance(raw, str):
                    raise ValueError(f"{name} must be a string")
                text = str(raw)
                options: Sequence[str] = field["options"]
                if text not in options:
                    raise ValueError(f"{field['label']} 必须是 {list(options)}")
                values[name] = text
            else:
                values[name] = str(raw).strip()
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{field['label']}: {exc}") from exc
    config = type(base)(**{**base.to_dict(), **values})
    if validate:
        config.validate(reward_schemas=schemas)
    return config
