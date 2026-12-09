"""Classify clicks against a trial window and carry discard diagnostics."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from .protocols import CursorClick

PositionFailure = Literal["invalid_timestamp", "late_without_position", "integration_gap"]
DiscardReason = PositionFailure | Literal["outside_trial_window"]


@dataclass(frozen=True, slots=True)
class UnresolvedClick:
    timestamp: float | None
    button: int
    reason: PositionFailure
    read_at: float
    last_processed_at: float


InputClick = CursorClick | UnresolvedClick


@dataclass(frozen=True, slots=True)
class DiscardedClick:
    press: InputClick
    reason: DiscardReason
    decided_at: float
    eligible_from: float | None
    eligible_until: float | None


def classify_click(
    press: InputClick,
    now: float,
    *,
    eligible_from: float | None = None,
    eligible_until: float | None = None,
) -> CursorClick | DiscardedClick:
    """Use acquisition time for the trial window, then check position quality."""
    timestamp = press.timestamp
    if (
        timestamp is None or not math.isfinite(timestamp) or timestamp > now
        or (isinstance(press, UnresolvedClick) and press.reason == "invalid_timestamp")
    ):
        reason = "invalid_timestamp"
    elif (
        eligible_from is None or timestamp < eligible_from
        or (eligible_until is not None and timestamp > eligible_until)
    ):
        reason = "outside_trial_window"
    elif isinstance(press, UnresolvedClick):
        reason = press.reason
    else:
        return press
    return DiscardedClick(press, reason, now, eligible_from, eligible_until)


def discard_inactive_clicks(
    presses: Sequence[InputClick | int], now: float
) -> list[DiscardedClick]:
    discarded: list[DiscardedClick] = []
    for press in presses:
        if isinstance(press, int):
            continue
        result = classify_click(press, now)
        assert isinstance(result, DiscardedClick)
        discarded.append(result)
    return discarded
