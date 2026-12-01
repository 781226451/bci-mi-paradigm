"""Form layout and trial columns of the center-out paradigm.

Every field is declared once on :class:`~.config.CenterOutConfig`; this module
only says where the paradigm's form groups go and which columns it writes.
"""

from __future__ import annotations

FORM_LAYOUT: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "实验设计",
        ("blocks", "trials", "target_count", "ring_radius", "target_radius",
         "start_radius", "block_rest"),
    ),
    (
        "任务",
        ("selection", "dwell_time", "trial_timeout", "iti", "angle_offset_deg",
         "auto_recenter", "max_seconds", "countdown_seconds", "seed",
         "require_clean_git"),
    ),
)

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

__all__ = ["FORM_LAYOUT", "TRIAL_FIELDS"]
