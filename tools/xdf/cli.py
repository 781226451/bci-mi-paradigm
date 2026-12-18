"""Export Web Grid trial records with python -m tools.xdf.cli."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from xml.etree.ElementTree import ParseError

from .exporter import write_trials_csv
from .trials import load_trials


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export Web Grid trials from XDF. start_s and end_s use the PsychoPy clock."
    )
    parser.add_argument("xdf", type=Path, help="LabRecorder XDF file")
    parser.add_argument(
        "--include-failures", action="store_true",
        help="include completed timeout trials and a misclicks column for all exported trials",
    )
    parser.add_argument(
        "--strict", action="store_true",
        help="fail without writing a CSV if any run is incomplete or inconsistent",
    )
    parser.add_argument("-o", "--output", type=Path,
                        help="new CSV file (default: <xdf name>.successful-trials.csv or .trials.csv)")
    args = parser.parse_args()
    suffix = ".trials.csv" if args.include_failures else ".successful-trials.csv"
    try:
        output = args.output or args.xdf.with_suffix(suffix)
        rows, warnings = load_trials(args.xdf, include_failures=args.include_failures, strict=args.strict)
        write_trials_csv(output, rows, include_misclicks=args.include_failures)
    except (OSError, ValueError, KeyError, TypeError, ParseError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    for warning in warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    kind = "completed" if args.include_failures else "successful"
    print(f"Exported {len(rows)} {kind} trials to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
