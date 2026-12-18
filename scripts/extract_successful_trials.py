"""Compatibility entry point for the Web Grid XDF command-line exporter."""

from __future__ import annotations

import sys
from collections.abc import Iterable
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.xdf import extract_trials as extract_records
from tools.xdf import state_samples
from tools.xdf.cli import main
from tools.xdf.exporter import csv_rows

__all__ = ["extract_trials", "main", "state_samples"]


def extract_trials(
    samples: Iterable[dict], *, include_failures: bool = False, strict: bool = False,
) -> tuple[list[dict], list[str]]:
    """Keep the formatted rows expected by existing callers of this script."""
    rows, warnings = extract_records(samples, include_failures=include_failures, strict=strict)
    return list(csv_rows(rows, include_misclicks=include_failures)), warnings


if __name__ == "__main__":
    raise SystemExit(main())
