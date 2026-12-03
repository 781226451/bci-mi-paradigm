"""Web Grid BPS policies, selected once by the experiment configuration.

Every policy scores the net correct selections, ``max(hits - misclicks, 0)``.
``cumulative`` follows Eqn. 2 of Shenoy, Willett, Nuyujukian & Henderson,
Stanford Technical Report #01 (v2.7, 2021), ``log2(N) * net / t`` over active
target time; the report's ``log2(N - 1)`` covers a delete key, which this task
has not.  ``rolling`` divides the net count in a sliding window by the window
length, and ``neuralink`` uses ``log2(N - 1)`` over a 60 s wall-clock window and
keeps the peak of each block.

A block has no BPS until one of its own trials ends; a misclick alone does not
end a trial.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

BPS_MODES = ("rolling", "cumulative", "neuralink")
BPS_CUMULATIVE_SCOPES = ("block", "session")
BPS_ROLLING_CLOCKS = ("active", "active_without_dwell", "wall")
NEURALINK_WINDOW_S = 60.0


@dataclass(frozen=True)
class BpsResult:
    mode: str
    window_seconds: float
    value: float | None
    cumulative_scope: str | None = None
    rolling_clock: str | None = None

    def as_dict(self) -> dict[str, str | float | None]:
        return {
            "bps": self.value,
            "bps_mode": self.mode,
            "bps_window_seconds": self.window_seconds,
            "bps_cumulative_scope": self.cumulative_scope,
            "bps_rolling_clock": self.rolling_clock,
        }


def bits_per_target(n_cells: int) -> float:
    if n_cells < 1:
        raise ValueError("n_cells must be >= 1")
    return math.log2(n_cells)


def _rate(net: int, bits: float, seconds: float) -> float | None:
    return max(net, 0) * bits / seconds if seconds > 0 else None


class BpsPolicy(Protocol):
    bits: float

    def reset_block(self) -> None: ...

    def observe(
        self, active_s: float, wall_s: float, *,
        change: int = 0, trial: bool = False, dwell_s: float = 0.0,
    ) -> BpsResult: ...

    def block_result(self, active_s: float, wall_s: float) -> BpsResult: ...

    def session_result(
        self, blocks: Sequence[BpsResult], active_s: float, net_targets: int,
    ) -> BpsResult: ...


class CumulativeBpsPolicy:
    def __init__(self, n_cells: int, scope: str = "block") -> None:
        self.bits = bits_per_target(n_cells)
        self._scope = scope
        self._offset_s = 0.0
        self._net = 0
        self._has_trial = False
        self._result = BpsResult("cumulative", 0.0, None, cumulative_scope=scope)
        self._last_key: tuple[float, int, bool] | None = None

    def reset_block(self) -> None:
        # The session scope carries time and net count, but not the finished trial.
        self._has_trial = False
        if self._scope == "session":
            # The runner settles the preceding block before resetting its local clock.
            self._offset_s = self._result.window_seconds
        else:
            self._net = 0
            self._result = BpsResult("cumulative", 0.0, None, cumulative_scope=self._scope)
            self._last_key = None

    def observe(
        self, active_s: float, wall_s: float, *,
        change: int = 0, trial: bool = False, dwell_s: float = 0.0,
    ) -> BpsResult:
        self._net += change
        self._has_trial |= trial
        seconds = self._offset_s + active_s
        key = (seconds, self._net, self._has_trial)
        if key != self._last_key:
            self._last_key = key
            value = _rate(self._net, self.bits, seconds) if self._has_trial else None
            self._result = BpsResult("cumulative", seconds, value, cumulative_scope=self._scope)
        return self._result

    def block_result(self, active_s: float, wall_s: float) -> BpsResult:
        return self.observe(active_s, wall_s)

    def session_result(
        self, blocks: Sequence[BpsResult], active_s: float, net_targets: int,
    ) -> BpsResult:
        # Both scopes end at the net count over all active time, including a
        # trailing block in which no trial ended.
        value = (
            _rate(net_targets, self.bits, active_s)
            if any(block.value is not None for block in blocks) else None
        )
        return BpsResult("cumulative", active_s, value, cumulative_scope=self._scope)


class _NetWindow:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.events: deque[tuple[float, int]] = deque()
        self.net = 0

    def update(self, now: float, change: int) -> bool:
        changed = bool(change)
        if change:
            self.events.append((now, change))
            self.net += change
        while self.events and self.events[0][0] <= now - self.seconds:
            _, expired = self.events.popleft()
            self.net -= expired
            changed = True
        return changed


class RollingBpsPolicy:
    def __init__(self, n_cells: int, seconds: float, clock: str = "active") -> None:
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("bps_window_seconds must be finite and greater than zero")
        self.bits = bits_per_target(n_cells)
        self._clock = clock
        self._empty = BpsResult("rolling", seconds, None, rolling_clock=clock)
        self._window = _NetWindow(seconds)
        self._deducted_s = 0.0
        self._result = self._empty

    def reset_block(self) -> None:
        # The wall clock keeps earlier events in its window, not the last sample.
        self._result = self._empty
        if self._clock != "wall":
            self._window = _NetWindow(self._empty.window_seconds)
            self._deducted_s = 0.0

    def observe(
        self, active_s: float, wall_s: float, *,
        change: int = 0, trial: bool = False, dwell_s: float = 0.0,
    ) -> BpsResult:
        if not (change or trial):
            # Do not expire events on provisional active time before a dwell deduction.
            return self._result

        now = wall_s if self._clock == "wall" else active_s
        if self._clock == "active_without_dwell":
            self._deducted_s += dwell_s
            now = max(0.0, active_s - self._deducted_s)
        self._window.update(now, change)
        if trial:
            seconds = self._window.seconds
            self._result = BpsResult(
                "rolling", seconds, _rate(self._window.net, self.bits, seconds),
                rolling_clock=self._clock,
            )
        return self._result

    def block_result(self, active_s: float, wall_s: float) -> BpsResult:
        return self._result

    def session_result(
        self, blocks: Sequence[BpsResult], active_s: float, net_targets: int,
    ) -> BpsResult:
        # The latest sample; a trailing block in which no trial ended has none.
        return next((block for block in reversed(blocks) if block.value is not None), self._empty)


class NeuralinkBpsPolicy:
    def __init__(self, n_cells: int, selection_types: int = 1) -> None:
        self.bits = bits_per_target(n_cells * selection_types - 1)
        self._empty = BpsResult("neuralink", NEURALINK_WINDOW_S, None)
        self.reset_block()

    def reset_block(self) -> None:
        self._window = _NetWindow(NEURALINK_WINDOW_S)
        self._has_trial = False
        self._result = self._empty
        self._peak = self._empty

    def observe(
        self, active_s: float, wall_s: float, *,
        change: int = 0, trial: bool = False, dwell_s: float = 0.0,
    ) -> BpsResult:
        changed = self._window.update(wall_s, change)
        self._has_trial |= trial
        # Misclicks before the first finished trial stay in the window but give no score.
        if self._has_trial and (changed or self._result.value is None):
            value = _rate(self._window.net, self.bits, NEURALINK_WINDOW_S)
            self._result = BpsResult("neuralink", NEURALINK_WINDOW_S, value)
            if value is not None and (self._peak.value is None or value > self._peak.value):
                self._peak = self._result
        return self._result

    def block_result(self, active_s: float, wall_s: float) -> BpsResult:
        self.observe(active_s, wall_s)
        return self._peak

    def session_result(
        self, blocks: Sequence[BpsResult], active_s: float, net_targets: int,
    ) -> BpsResult:
        return max(
            (block for block in blocks if block.value is not None),
            key=lambda block: block.value,
            default=self._empty,
        )


def build_bps_policy(
    mode: str, n_cells: int, window_seconds: float, *,
    cumulative_scope: str = "block", rolling_clock: str = "active",
) -> BpsPolicy:
    if mode == "cumulative":
        return CumulativeBpsPolicy(n_cells, cumulative_scope)
    if mode == "rolling":
        return RollingBpsPolicy(n_cells, window_seconds, rolling_clock)
    if mode == "neuralink":
        # Web Grid accepts a single selection channel in both click and dwell modes.
        return NeuralinkBpsPolicy(n_cells)
    raise ValueError(f"unknown BPS mode: {mode}")
