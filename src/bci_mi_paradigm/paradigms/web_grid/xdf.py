"""Compatibility imports for the standalone Web Grid XDF tools."""

import sys
from pathlib import Path

# Editable installs expose src/ but may omit the checkout containing tools/.
_root = Path(__file__).resolve().parents[4]
_add_root = (_root / "tools" / "xdf" / "__init__.py").is_file() and str(_root) not in sys.path
if _add_root:
    sys.path.insert(0, str(_root))
try:
    from tools.xdf import Trial, extract_trials, load_trials, state_samples, write_trials_csv
    from tools.xdf.exporter import csv_rows
finally:
    if _add_root:
        sys.path.remove(str(_root))

__all__ = ["Trial", "load_trials", "state_samples", "extract_trials", "write_trials_csv", "csv_rows"]
