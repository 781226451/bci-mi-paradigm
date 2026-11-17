"""Structural contracts shared by the layers of the framework.

A *paradigm* owns its geometry, trial logic, scoring and rendering.  The shared
layers (input, recording, reward, panel) must talk to it without importing a
concrete paradigm, so the few objects they exchange are described here as
protocols.  A paradigm implements them structurally; no registration or
subclassing is required.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class Board(Protocol):
    """Pixel geometry of the surface the cursor moves on.

    Input sources convert device units to the board's normalised coordinates
    (``+x`` right, ``+y`` up, ``1.0`` = half a window dimension) and back, so
    they never need to know what a paradigm draws inside it.
    """

    window_w: int
    window_h: int

    def norm_to_px(self, nx: float, ny: float) -> tuple[float, float]: ...

    def px_to_norm(self, x: float, y: float) -> tuple[float, float]: ...

    def clamp_norm(self, nx: float, ny: float) -> tuple[float, float]: ...


@runtime_checkable
class CursorTarget(Protocol):
    """Anything a device may steer the cursor towards (e.g. an autopilot)."""

    centre_px: tuple[float, float]
    required_button: int


@runtime_checkable
class TrialOutcome(Protocol):
    """The part of a finished trial that reward scheduling depends on."""

    index: int
    outcome: str
    correct: bool


@runtime_checkable
class LabelledCell(Protocol):
    """A selectable location a trial refers to (row/column grid or not)."""

    row: int
    col: int
    label: str
