"""Shared event payloads and their representation in the Web Grid event log."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any


EVENT_FIELDS = (
    "subject", "session_id", "utc", "time_s", "event", "block", "trial",
    "cell", "row", "col", "x_norm", "y_norm", "button", "outcome", "reason",
    "rt", "misclicks", "end_position", "status", "detail",
)


class SessionBoundaries:
    """Capture a boundary once, even when the log and stream consume it separately."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._times: dict[str, float] = {}

    def event(self, *, final: bool) -> dict[str, Any]:
        name = "session_end" if final else "session_start"
        if name not in self._times:
            self._times[name] = self._clock()
        return {"event": name, "time_s": self._times[name]}


def event_row(
    event: Mapping[str, Any], *, subject: str, session_id: str, utc: str,
) -> dict[str, Any]:
    """Keep common fields queryable and encode event-specific metadata as JSON."""
    row: dict[str, Any] = {"subject": subject, "session_id": session_id, "utc": utc}
    detail = {}
    for key, value in event.items():
        if key in EVENT_FIELDS:
            row[key] = value
        else:
            detail[key] = value
    if row.get("end_position") is not None:
        row["end_position"] = json.dumps(row["end_position"], allow_nan=False)
    if detail:
        row["detail"] = detail
    if isinstance(row.get("detail"), dict):
        row["detail"] = json.dumps(row["detail"], ensure_ascii=False, allow_nan=False)
    return row
