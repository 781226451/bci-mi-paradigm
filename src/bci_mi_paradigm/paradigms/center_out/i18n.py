"""Bilingual text specific to the center-out task."""

from __future__ import annotations

STRINGS: dict[str, dict[str, str]] = {
    "zh": {
        "title": "Center-Out",
        "subtitle": "中心—外周到达任务",
        "instr_dwell": "先把光标移回中心圆，目标随即激活。\n移动到高亮目标并停留设定时间即可命中。",
        "instr_click": "先把光标移回中心圆，目标随即激活。\n移动到高亮目标上点击即可命中。",
        "instr_formula": "得分 = 每分钟净命中数 × log2(目标数)",
        "hint_center": "回到中心",
        "hint_reach": "移动到目标",
        "progress": "目标 {current} / {total}",
        "score": "得分 {bps:.2f} BPS",
        "errors": "错误 {errors}",
        "hint": "把光标移到高亮目标",
        "done_title": "本组完成",
        "done_stats": "命中 {hits}   ·   错误 {errors}   ·   超时 {timeouts}\n"
        "正确率 {accuracy:.0%}   ·   平均用时 {rt}\n"
        "净命中/分钟 {ntpm:.1f}   ·   得分 {bps:.2f} BPS",
        "score_zero": "得分 0.00 BPS",
    },
    "en": {
        "title": "Center-Out",
        "subtitle": "A center-out reaching task",
        "instr_dwell": "Return the cursor to the centre circle to activate the target.\n"
        "Then move to the highlighted target and hold it to select.",
        "instr_click": "Return the cursor to the centre circle to activate the target.\n"
        "Then move onto the highlighted target and click.",
        "instr_formula": "Score = net targets per minute × log2(target count)",
        "hint_center": "Return to centre",
        "hint_reach": "Move to the target",
        "progress": "Target {current} / {total}",
        "score": "{bps:.2f} BPS",
        "errors": "Errors {errors}",
        "hint": "Move onto the highlighted target",
        "done_title": "Block complete",
        "done_stats": "Hits {hits}   ·   Errors {errors}   ·   Timeouts {timeouts}\n"
        "Accuracy {accuracy:.0%}   ·   Mean time {rt}\n"
        "Net targets/min {ntpm:.1f}   ·   Score {bps:.2f} BPS",
        "score_zero": "Score 0.00 BPS",
    },
}

for _lang, _table in STRINGS.items():
    if set(_table) != set(STRINGS["zh"]):
        raise RuntimeError(f"center-out i18n tables differ for {_lang}")

__all__ = ["STRINGS"]
