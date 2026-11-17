"""``webgrid`` console entry point: the shared CLI pinned to this paradigm.

``pyproject.toml`` maps the ``webgrid`` script here.  Keeping the entry point
in the paradigm package means a new paradigm ships its own command without
touching the framework's CLI.
"""

from __future__ import annotations

from ...app.cli import main as _main


def main(argv: list[str] | None = None) -> int:
    return _main(argv, paradigm="web_grid", prog="webgrid")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
