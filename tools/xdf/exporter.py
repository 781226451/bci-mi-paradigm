"""Format and export trial records as CSV."""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from pathlib import Path

from .trials import Trial

COLUMNS = (
    "run_id", "session_id", "block", "trial", "cell",
    "start_s", "end_s", "duration_ms", "outcome", "reason",
)


def csv_rows(rows: Iterable[Trial], *, include_misclicks: bool = True) -> Iterator[dict]:
    """Format numeric records with the original command-line export precision."""
    for row in rows:
        formatted = dict(row)
        formatted["start_s"] = f"{row['start_s']:.9f}"
        formatted["end_s"] = f"{row['end_s']:.9f}"
        formatted["duration_ms"] = f"{row['duration_ms']:.3f}"
        if not include_misclicks:
            del formatted["misclicks"]
        yield formatted


def write_trials_csv(
    path: str | Path, rows: Iterable[Trial], *, include_misclicks: bool = True,
) -> None:
    """Write a new CSV file. An existing path raises FileExistsError."""
    columns = (*COLUMNS, "misclicks") if include_misclicks else COLUMNS
    output = Path(path)
    file = output.open("x", encoding="utf-8-sig", newline="")
    try:
        with file:
            writer = csv.DictWriter(file, fieldnames=columns)
            writer.writeheader()
            writer.writerows(csv_rows(rows, include_misclicks=include_misclicks))
    except BaseException:
        output.unlink(missing_ok=True)
        raise
