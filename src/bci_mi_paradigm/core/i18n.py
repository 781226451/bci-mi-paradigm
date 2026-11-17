"""Bilingual catalogue for the text every paradigm shares.

A paradigm adds its own vocabulary (title, instructions, task-specific readouts)
with an extra table passed to :class:`Strings`; see
:mod:`bci_mi_paradigm.paradigms.web_grid.i18n`.  The two tables must not use the
same key for different meanings, so a paradigm's table is merged on top.
"""

from __future__ import annotations

from collections.abc import Mapping

STRINGS: dict[str, dict[str, str]] = {
    "zh": {
        "mode_mouse": "输入：鼠标（用于本地调试）",
        "mode_demo": "输入：演示模式（光标自动移动）",
        "mode_joystick": "输入：串口摇杆（{port}）",
        "mode_lsl": "输入：LSL 速度流（{stream}）",
        "start_hint": "空格 / 点击 开始        Esc 退出",
        "saved": "数据已保存：{path}",
        "exit_hint": "按 空格 退出",
        "aborted": "已中止，部分数据已保存",
        "countdown_go": "开始",
        "get_ready": "准备开始…",
    },
    "en": {
        "mode_mouse": "Input: mouse (local testing)",
        "mode_demo": "Input: demo autopilot",
        "mode_joystick": "Input: serial joystick ({port})",
        "mode_lsl": "Input: LSL velocity stream ({stream})",
        "start_hint": "Space / click to start        Esc to quit",
        "saved": "Data saved to: {path}",
        "exit_hint": "Press space to exit",
        "aborted": "Aborted, partial data saved",
        "countdown_go": "Go",
        "get_ready": "Get ready…",
    },
}

for _lang, _table in STRINGS.items():
    if set(_table) != set(STRINGS["zh"]):
        raise RuntimeError(f"i18n tables differ for {_lang}")


class Strings:
    """Look up a key in the shared table, preferring a paradigm's table."""

    def __init__(
        self,
        language: str,
        extra: Mapping[str, Mapping[str, str]] | None = None,
    ) -> None:
        try:
            table = dict(STRINGS[language])
        except KeyError as exc:  # pragma: no cover - validated earlier
            raise ValueError(f"unknown language {language!r}") from exc
        if extra is not None:
            table.update(extra.get(language, {}))
        self.language = language
        self._table = table

    def __getitem__(self, key: str) -> str:
        return self._table[key]

    def format(self, key: str, **kwargs: object) -> str:
        return self._table[key].format(**kwargs)

    def merged(self, extra: Mapping[str, Mapping[str, str]]) -> Strings:
        """Return a catalogue with another paradigm's table layered on top."""
        return Strings(self.language, extra)
