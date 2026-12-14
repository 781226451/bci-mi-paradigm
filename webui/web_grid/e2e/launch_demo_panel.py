"""Launch Web Grid with a synthetic confirmation on the demo instructions screen."""

from bci_mi_paradigm.paradigms.web_grid.cli import main
from bci_mi_paradigm.velocity_inputs.demo import DemoVelocitySource
from bci_mi_paradigm.velocity_inputs.router import InputReader

start_requested = InputReader.start_requested


def confirm_demo_instructions(reader, now, keys):
    if isinstance(reader.source, DemoVelocitySource):
        return start_requested(reader, now, [*keys, "space"])
    return start_requested(reader, now, keys)


if __name__ == "__main__":
    InputReader.start_requested = confirm_demo_instructions
    raise SystemExit(main())
