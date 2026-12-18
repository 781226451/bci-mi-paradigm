"""Read Web Grid trials from LabRecorder XDF or decoded state snapshots.

    from tools.xdf import load_trials, write_trials_csv

    rows, warnings = load_trials("state.xdf", include_failures=True)
    for row in rows:
        print(row["cell"], row["start_s"], row["end_s"])
    write_trials_csv("trials.csv", rows)

Use strict=True or --strict to reject incomplete or inconsistent recordings
before export. The default returns diagnostic messages alongside usable trials.
Times are seconds on the PsychoPy clock. The package uses only the standard
library. To use just the xdf directory in another project, import from xdf.
"""

from .reader import state_samples
from .trials import Trial, extract_trials, load_trials
from .exporter import write_trials_csv

__all__ = ["Trial", "load_trials", "state_samples", "extract_trials", "write_trials_csv"]
