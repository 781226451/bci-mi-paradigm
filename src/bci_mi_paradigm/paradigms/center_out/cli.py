"""``centerout`` console entry point: the shared CLI pinned to this paradigm."""

from __future__ import annotations

from ...app.cli import main as _main


def main(argv: list[str] | None = None) -> int:
    return _main(argv, paradigm="center_out", prog="centerout")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
