from dataclasses import dataclass


@dataclass
class StartupGate:
    """Confirmation state read and written under the controller lock."""

    allowed: str | None = None
