"""Form layout and trial columns of the web-grid paradigm.

Every field is declared once on :class:`~.config.WebGridConfig`; this module
only says where the paradigm's form groups go and which columns it writes.
"""

from __future__ import annotations

FORM_LAYOUT: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("实验设计", ("blocks", "trials", "rows", "cols", "iti", "block_rest")),
    (
        "任务",
        (
            "selection",
            "clamp_cursor_to_grid",
            "dwell_time",
            "trial_timeout",
            "max_seconds",
            "countdown_seconds",
            "seed",
            "require_clean_git",
        ),
    ),
    ("BPS", ("bps_mode", "bps_cumulative_scope", "bps_rolling_clock", "bps_window_seconds")),
)

TRIAL_FIELDS: tuple[str, ...] = (
    "trial_index",
    "target_cell",
    "target_row",
    "target_col",
    "required_button",
    "onset_s",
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
    "bps",
    "bps_mode",
    "bps_window_seconds",
    "bps_cumulative_scope",
    "bps_rolling_clock",
)

__all__ = ["FORM_LAYOUT", "TRIAL_FIELDS"]
