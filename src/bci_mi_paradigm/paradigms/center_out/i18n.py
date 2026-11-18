"""Bilingual text specific to the center-out task."""

from __future__ import annotations

STRINGS: dict[str, dict[str, str]] = {
    "zh": {
        "title": "Center-Out",
        "subtitle": "中心—外周到达任务",
        "instr_dwell": "先把光标移回中心圆，目标随即激活。\n移动到高亮目标并停留设定时间即可命中。",
        "instr_click": "先把光标移回中心圆，目标随即激活。\n移动到高亮目标上点击即可命中。",
        "instr_metrics": "记录：命中率、反应时、路径效率",
        "hint_center": "回到中心",
        "hint_reach": "移动到目标",
        "progress": "目标 {current} / {total}",
        "errors": "错误 {errors}",
        "hint": "把光标移到高亮目标",
        "done_title": "本组完成",
    },
    "en": {
        "title": "Center-Out",
        "subtitle": "A center-out reaching task",
        "instr_dwell": "Return the cursor to the centre circle to activate the target.\n"
        "Then move to the highlighted target and hold it to select.",
        "instr_click": "Return the cursor to the centre circle to activate the target.\n"
        "Then move onto the highlighted target and click.",
        "instr_metrics": "Recorded: hit rate, reaction time, path efficiency",
        "hint_center": "Return to centre",
        "hint_reach": "Move to the target",
        "progress": "Target {current} / {total}",
        "errors": "Errors {errors}",
        "hint": "Move onto the highlighted target",
        "done_title": "Block complete",
    },
}

for _lang, _table in STRINGS.items():
    if set(_table) != set(STRINGS["zh"]):
        raise RuntimeError(f"center-out i18n tables differ for {_lang}")

__all__ = ["STRINGS"]
