"""Ring geometry and target sequencing for the center-out task (no PsychoPy).

Coordinates are PsychoPy pixels: origin at the window centre, ``+x`` to the
right and ``+y`` upwards.  Targets sit evenly on a ring around the centre; the
cursor has to enter the centre start zone before a target becomes active.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Iterator


@dataclass(frozen=True, slots=True)
class RingTarget:
    """One peripheral target on the ring."""

    index: int
    angle_deg: float
    centre_px: tuple[float, float]

    @property
    def label(self) -> str:
        return f"T{self.index + 1}"


@dataclass(frozen=True, slots=True)
class Field:
    """Pixel geometry of the center-out field inside a window."""

    window_w: int
    window_h: int
    target_count: int
    ring_radius_px: float
    target_radius_px: float
    start_radius_px: float
    targets: tuple[RingTarget, ...]

    # ------------------------------------------------------------------
    @classmethod
    def create(
        cls,
        window_w: int,
        window_h: int,
        target_count: int,
        *,
        ring_radius: float = 0.6,
        target_radius: float = 0.09,
        start_radius: float = 0.12,
        angle_offset_deg: float = 0.0,
    ) -> Field:
        if window_w <= 0 or window_h <= 0:
            raise ValueError("window size must be positive")
        if target_count < 2:
            raise ValueError("target_count must be >= 2")
        if not 0.0 < ring_radius <= 1.0:
            raise ValueError("ring_radius must be in (0, 1]")
        if not 0.0 < target_radius < 0.5:
            raise ValueError("target_radius must be in (0, 0.5)")
        if not 0.0 < start_radius < 0.5:
            raise ValueError("start_radius must be in (0, 0.5)")
        if ring_radius <= start_radius + target_radius:
            raise ValueError("the ring must stay outside the start zone")
        if target_radius >= ring_radius * math.sin(math.pi / target_count):
            raise ValueError("targets would overlap on the ring")

        half = min(window_w, window_h) / 2
        ring_px = ring_radius * half
        target_px = target_radius * half
        start_px = start_radius * half
        targets = tuple(
            RingTarget(
                index=index,
                angle_deg=(angle_offset_deg + index * 360.0 / target_count)
                % 360.0,
                centre_px=_polar(ring_px, angle_offset_deg + index * 360.0 / target_count),
            )
            for index in range(target_count)
        )
        return cls(
            window_w=window_w,
            window_h=window_h,
            target_count=target_count,
            ring_radius_px=ring_px,
            target_radius_px=target_px,
            start_radius_px=start_px,
            targets=targets,
        )

    # ------------------------------------------------------------------
    @property
    def min_dim(self) -> int:
        return min(self.window_w, self.window_h)

    @property
    def centre_px(self) -> tuple[float, float]:
        return 0.0, 0.0

    def stream_geometry(self) -> dict[str, int | float]:
        return {
            "ring_radius_px": self.ring_radius_px,
            "target_radius_px": self.target_radius_px,
            "start_radius_px": self.start_radius_px,
        }

    def target(self, index: int) -> RingTarget:
        return self.targets[index]

    # -- coordinate conversions (shared Board protocol) -----------------
    def norm_to_px(self, nx: float, ny: float) -> tuple[float, float]:
        return nx * self.window_w / 2, ny * self.window_h / 2

    def px_to_norm(self, x: float, y: float) -> tuple[float, float]:
        return 2 * x / self.window_w, 2 * y / self.window_h

    def clamp_norm(self, nx: float, ny: float) -> tuple[float, float]:
        return min(1.0, max(-1.0, nx)), min(1.0, max(-1.0, ny))

    def clamp_px(self, x: float, y: float) -> tuple[float, float]:
        half_w, half_h = self.window_w / 2, self.window_h / 2
        return (
            min(half_w, max(-half_w, x)),
            min(half_h, max(-half_h, y)),
        )

    # -- hit testing ----------------------------------------------------
    def in_start(self, x: float, y: float) -> bool:
        return math.hypot(x, y) <= self.start_radius_px

    def target_at(self, x: float, y: float) -> RingTarget | None:
        for target in self.targets:
            tx, ty = target.centre_px
            if math.hypot(x - tx, y - ty) <= self.target_radius_px:
                return target
        return None

    def iter_targets(self) -> Iterator[RingTarget]:
        return iter(self.targets)


def _polar(radius: float, angle_deg: float) -> tuple[float, float]:
    angle = math.radians(angle_deg)
    return radius * math.cos(angle), radius * math.sin(angle)


class TargetBag:
    """Shuffled bag of target indices with no immediate repeats.

    Every target is selected once per bag, which balances spatial coverage over
    short blocks instead of relying on independent random draws.
    """

    def __init__(
        self, target_count: int, rng: random.Random | None = None
    ) -> None:
        if target_count < 2:
            raise ValueError("target_count must be >= 2")
        self.target_count = target_count
        self.rng = rng or random.Random()
        self._bag: list[int] = []
        self._last: int | None = None

    def _refill(self) -> None:
        self._bag = list(range(self.target_count))
        self.rng.shuffle(self._bag)

    def next(self, avoid: int | None = None) -> int:
        if not self._bag:
            self._refill()
            avoid = self._last if avoid is None else avoid
            if avoid is not None and len(self._bag) > 1 and self._bag[-1] == avoid:
                self._bag[-1], self._bag[0] = self._bag[0], self._bag[-1]
        index = self._bag.pop()
        self._last = index
        return index

    def __len__(self) -> int:
        return len(self._bag)
