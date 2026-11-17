"""Bilingual text specific to the web-grid task."""

from __future__ import annotations

STRINGS: dict[str, dict[str, str]] = {
    "zh": {
        "title": "BCI Web-Grid",
        "subtitle": "脑机接口网格目标选择范式",
        "instr_click": "把光标移动到蓝色目标格上，然后点击。",
        "instr_dwell": "把光标移动到蓝色目标格上并停留。\n停留时间达到设定值即命中。",
        "instr_formula": "得分 = 每分钟净命中数 × log2(网格数)",
        "progress": "目标 {current} / {total}",
        "score": "得分 {bps:.2f} BPS",
        "errors": "错误 {errors}",
        "meta_grid": "{rows}×{cols}   ·   NTPM {ntpm:.1f}",
        "hint_click": "点击蓝色目标",
        "hint_dwell": "停留在蓝色目标 {dwell:.1f} 秒",
        "done_title": "本组完成",
        "done_stats": "命中 {hits}   ·   错误 {errors}   ·   超时 {timeouts}\n"
        "正确率 {accuracy:.0%}   ·   平均用时 {rt}\n"
        "净命中/分钟 {ntpm:.1f}   ·   得分 {bps:.2f} BPS",
        "score_zero": "得分 0.00 BPS",
    },
    "en": {
        "title": "BCI Web-Grid",
        "subtitle": "A grid target-selection paradigm for brain-computer interfaces",
        "instr_click": "Move the cursor onto a blue target cell, then click.",
        "instr_dwell": "Move the cursor onto a blue target cell and hold it there.\n"
        "The target is selected after the dwell time.",
        "instr_formula": "Score = net targets per minute × log2(grid cells)",
        "progress": "Target {current} / {total}",
        "score": "{bps:.2f} BPS",
        "errors": "Errors {errors}",
        "meta_grid": "{rows}×{cols}   ·   NTPM {ntpm:.1f}",
        "hint_click": "Click the blue target",
        "hint_dwell": "Hold on the blue target for {dwell:.1f} s",
        "done_title": "Block complete",
        "done_stats": "Hits {hits}   ·   Errors {errors}   ·   Timeouts {timeouts}\n"
        "Accuracy {accuracy:.0%}   ·   Mean time {rt}\n"
        "Net targets/min {ntpm:.1f}   ·   Score {bps:.2f} BPS",
        "score_zero": "Score 0.00 BPS",
    },
}

for _lang, _table in STRINGS.items():
    if set(_table) != set(STRINGS["zh"]):
        raise RuntimeError(f"web-grid i18n tables differ for {_lang}")

__all__ = ["STRINGS"]
