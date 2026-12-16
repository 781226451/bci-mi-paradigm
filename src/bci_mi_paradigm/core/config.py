"""Shared experiment configuration.

Every setting is declared once with :func:`~.params.param`: its type comes
from the annotation; scope, replay class, range and form metadata from the
declaration.  The CLI, the web form, file scopes and value checks are all
generated from these declarations (see :mod:`.params`).

This module holds only what every paradigm inherits: session identity, block
flow, display, input selection, the LSL state stream, reward and the web
panel.  A paradigm
subclasses :class:`BaseConfig` with its own design fields.

Device-private parameters (serial ports, joystick speed, ...) are not fields
here: they are declared by the device registrations and stored per device in
``input_devices`` / ``reward_devices``.  Configurations handed to components
are always produced by :func:`~.config_resolve.resolve`, which fills those
sections and validates every value.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

from .params import (
    ARCHIVE,
    BOOTSTRAP,
    CONDITION,
    DEVICE,
    EXPERIMENT,
    HOST,
    NON_BLANK,
    SAFE_LABEL,
    ConfigError,
    Form,
    device_sections,
    device_families_of,
    param,
    plain,
    section_field,
)
from .settings import THEMES


def require_int(value: object, name: str) -> int:
    """``value`` if it is an integer (booleans excluded); nothing is converted."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    return value


def validate_finite_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be finite") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


def normalize_config_text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    text = value.strip()
    if not text:
        raise ValueError(f"{name} must not be empty")
    return text


_SESSION_GROUP = "会话"
_DISPLAY = "显示"
_INPUT = "输入"
_LSL = "LSL 状态流"
_REWARD_DEVICE = "奖励设备"
_REWARD_POLICY = "奖励策略"


@dataclass(frozen=True)
class BaseConfig:
    """All paradigm-independent parameters of one experimental session."""

    # --- identity / files -------------------------------------------------
    subject: str = param(
        "sub-01", scope=EXPERIMENT, replay=ARCHIVE, pattern=SAFE_LABEL,
        form=Form("被试", _SESSION_GROUP), help="subject label",
    )
    session: str = param(
        "", scope=EXPERIMENT, replay=ARCHIVE, pattern=f"(?:{SAFE_LABEL})?",
        form=Form("会话标签", _SESSION_GROUP, hint="留空 = 当前时间戳"),
        help="session label (empty: local timestamp)",
    )
    output_dir: Path = param(
        Path("data"), scope=EXPERIMENT, replay=ARCHIVE,
        form=Form("数据目录", _SESSION_GROUP), help="data root directory",
    )
    video_camera_serial: str = param(
        "", scope=DEVICE, replay=HOST, stream=False, pattern=f"(?:{SAFE_LABEL})?",
        form=Form(
            "摄像头序列号", _SESSION_GROUP,
            hint="用于预览或录像；可查询并选择", lookup="camera",
        ),
        help="camera-service serial number for preview or session video",
    )
    record_video: bool = param(
        False, scope=DEVICE, replay=HOST, stream=False,
        form=Form(
            "保存范式视频", _SESSION_GROUP,
            hint="开启后，进入范式时开始录像，结束时保存",
        ),
        help="record the selected camera while the paradigm runs",
    )
    language: str = param(
        "zh", scope=EXPERIMENT, replay=CONDITION, stream=False, choices=("zh", "en"),
        help="UI language",
    )
    font: str = param(
        "", scope=EXPERIMENT, replay=CONDITION, stream=False, pattern=f"(?:{NON_BLANK})?",
        help="override the selected theme's font (empty: theme font)",
    )
    theme: str = param(
        "dark", scope=EXPERIMENT, replay=CONDITION, stream=False, choices=THEMES,
        form=Form("视觉主题", _DISPLAY),
        help="visual theme (dark = glowing dark canvas, classic = white canvas)",
    )

    # --- block / session flow (placed in the form by each paradigm) -------
    blocks: int = param(
        1, scope=EXPERIMENT, replay=CONDITION, min=1, max=100,
        form=Form("Block 数"), help="number of blocks",
    )
    block_rest: float = param(
        10.0, scope=EXPERIMENT, replay=CONDITION, min=0, max=600,
        form=Form("Block 间休息 (s)", step=5),
        help="blank rest between blocks in seconds",
    )
    max_seconds: float = param(
        300.0, scope=EXPERIMENT, replay=CONDITION, min=0, max=36000,
        form=Form("单 Block 时间上限 (s)", hint="0 = 关闭", step=30),
        help="per-block time limit in seconds (0 = off)",
    )
    countdown_seconds: float = param(
        2.0, scope=EXPERIMENT, replay=CONDITION, min=0, max=10,
        form=Form("倒计时 (s)", step=0.5), help="countdown duration in seconds",
    )
    seed: int = param(
        20261107, scope=EXPERIMENT, replay=CONDITION, min=0, max=2147483647,
        form=Form("随机种子"), help="target-sequence seed",
    )
    require_clean_git: bool = param(
        False, scope=EXPERIMENT, replay=HOST,
        form=Form("要求工作区干净", hint="严格可复现；有未提交修改时拒绝启动"),
        help="abort if the git worktree has uncommitted or untracked files",
    )

    # --- input ------------------------------------------------------------
    input: str = param(
        "mouse", scope=EXPERIMENT, replay=CONDITION, family="input",
        form=Form("输入方式", _INPUT), help="cursor/click source",
    )
    input_devices: Mapping[str, Mapping[str, Any]] = device_sections("input")

    # --- display ----------------------------------------------------------
    fullscreen: bool = param(
        True, scope=EXPERIMENT, replay=CONDITION, stream=False,
        form=Form("全屏运行", _DISPLAY), help="run fullscreen",
    )
    window_width: int = param(
        1280, scope=EXPERIMENT, replay=CONDITION, stream=False, min=640, max=7680,
        form=Form("窗口宽", _DISPLAY), help="window width in pixels",
    )
    window_height: int = param(
        800, scope=EXPERIMENT, replay=CONDITION, stream=False, min=480, max=4320,
        form=Form("窗口高", _DISPLAY), help="window height in pixels",
    )
    screen: int = param(
        0, scope=EXPERIMENT, replay=HOST, min=0, max=16, help="monitor index",
    )
    hide_cursor: bool = param(
        True, scope=EXPERIMENT, replay=CONDITION, stream=False,
        help="hide the operating-system cursor",
    )
    auto_exit: bool = param(
        False, scope=EXPERIMENT, replay=HOST,
        form=Form("结束后自动关闭", _DISPLAY),
        help="close automatically 2.5 s after the final screen",
    )

    # --- the LSL state stream ---------------------------------------------
    lsl_state: bool = param(
        False, scope=DEVICE, replay=HOST,
        form=Form("发布 LSL 状态流", _LSL, hint="仅在面板运行实验时发布"),
        help="publish the LSL state stream while a panel session runs",
    )
    lsl_state_stream: str = param(
        "BcimiState", scope=DEVICE, replay=HOST, pattern=NON_BLANK,
        form=Form("状态流名称", _LSL), help="LSL state stream name",
    )
    lsl_state_rate: float = param(
        10.0, scope=DEVICE, replay=HOST, min=0.5, max=100,
        form=Form("状态流频率 (Hz)", _LSL, step=0.5),
        help="LSL state snapshots per second",
    )

    # --- reward -----------------------------------------------------------
    reward: str = param(
        "serial", scope=EXPERIMENT, replay=CONDITION, family="reward",
        form=Form("奖励设备", _REWARD_DEVICE, hint="选择当前 session 使用的奖励设备"),
        help="reward device ('test' logs simulated rewards)",
    )
    reward_policy: str = param(
        "per_hit", scope=EXPERIMENT, replay=CONDITION,
        choices=("per_hit", "ratio", "none"),
        form=Form(
            "发放策略", _REWARD_POLICY,
            hint="per_hit = 每次命中；ratio = 每 N 次命中；none = 不发",
        ),
        help="when to reward: every hit, every N-th hit, or never",
    )
    reward_ratio: int = param(
        2, scope=EXPERIMENT, replay=CONDITION, min=1, max=100,
        form=Form("每 N 次命中 (ratio)", _REWARD_POLICY),
        help="N for the 'ratio' policy",
    )
    # No static range: the selected reward device defines it (and its default).
    reward_magnitude: float = param(
        50.0, scope=EXPERIMENT, replay=CONDITION,
        form=Form("奖励强度", _REWARD_POLICY, hint="物理量；单位与范围由奖励设备决定", step=1),
        help="physical reward magnitude per payout (default depends on the device)",
    )
    reward_devices: Mapping[str, Mapping[str, Any]] = device_sections("reward")

    # --- live web dashboard (process settings) ----------------------------
    dashboard: bool = param(
        True, scope=BOOTSTRAP, replay=HOST, help="start the live web dashboard",
    )
    dashboard_host: str = param(
        "127.0.0.1", scope=BOOTSTRAP, replay=HOST, pattern=NON_BLANK,
        help="dashboard bind address (0.0.0.0 = allow other computers)",
    )
    dashboard_port: int = param(
        8765, scope=BOOTSTRAP, replay=HOST, min=0, max=65535,
        help="dashboard port (0 = pick a free port)",
    )
    dashboard_open: bool = param(
        True, scope=BOOTSTRAP, replay=HOST,
        help="open the dashboard in the default browser",
    )

    title: ClassVar[str] = "bci-mi-paradigm"

    # ------------------------------------------------------------------
    def validate_relations(self) -> None:
        """Cross-field rules; single values are checked by their declaration.

        Paradigms override this for their own rules and call ``super()``.
        """
        if self.record_video and not self.video_camera_serial:
            raise ConfigError(
                "开启「保存范式视频」前需要先选择摄像头",
                path="video_camera_serial",
            )

    # ------------------------------------------------------------------
    def device(self, family: str) -> Mapping[str, Any]:
        """Validated private parameters of the selected device of ``family``."""
        sections = getattr(self, section_field(family))
        kind = getattr(self, family)
        try:
            return sections[kind]
        except KeyError:
            raise RuntimeError(
                f"{family} device {kind!r} has no resolved parameters; build "
                "the configuration with core.config_resolve.resolve()"
            ) from None

    @property
    def session_id(self) -> str:
        """The session label, or the current local timestamp when empty."""
        return self.session or datetime.now().strftime("%Y%m%d-%H%M%S")

    def to_dict(self) -> dict[str, Any]:
        """Plain JSON-compatible values (paths as strings, sections as dicts)."""
        from .params import config_params

        data = {item.name: plain(getattr(self, item.name)) for item in config_params(type(self))}
        for family in device_families_of(type(self)):
            name = section_field(family)
            data[name] = plain(getattr(self, name))
        return data
