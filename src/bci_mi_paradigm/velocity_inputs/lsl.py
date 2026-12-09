"""LSL control strategy: an external decoder drives the cursor.

The decoder publishes one LSL stream of floats.  The default wire format is
``[timestamp, control_x, control_y]``; an optional fourth channel carries a
button number (0 = released, 1/2/3 = click) so click selection works as well.
Controls are dimensionless in ``[-1, 1]``; values outside that range are
clamped and non-finite values are counted as invalid.  The source converts
them to normalised velocity with ``control / feedback_duration`` (the BCI2000
CursorTask convention): full control crosses half the window in
``feedback_duration`` seconds on both axes. The payload timestamp channel is
informational. The source maps raw inlet timestamps to the runner clock
using an offset established at startup.

Fresh controls are held between samples. A lost or stale stream ends the
current run; a new run opens and calibrates a fresh inlet.

The inlet is injectable (``inlet=...``) so the strategy can be unit-tested
without a running LSL stream. Injected inlets supply timestamps on the
reader's LSL clock (or on the runner clock when no clock is injected).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NoReturn

from loguru import logger

from .base import (
    ButtonPress,
    DeviceContext,
    VelocityCapabilities,
    VelocityFrame,
    VelocitySample,
    VelocitySourceLost,
    VelocitySourceStatus,
    VelocitySourceUnavailable,
)
from ..core.params import CONDITION, HOST, NON_BLANK, Form, Param
from .registry import register_velocity_source


@dataclass(frozen=True, slots=True)
class LslVelocityOptions:
    """Configuration of the LSL control strategy.

    ``stream_name`` and ``stream_type`` must both match; the timeout is the
    total startup budget for the name+type lookup, connection and calibration.
    """

    stream_name: str = "BcimiVelocity"
    stream_type: str = "Control"
    feedback_duration: float = 2.0  # s: full control, center -> window edge
    resolve_timeout: float = 5.0
    stale_after: float = 1.0
    channels: int = 3
    max_samples_per_read: int = 256

    def __post_init__(self) -> None:
        if not self.stream_name.strip() or not self.stream_type.strip():
            raise ValueError("LSL control needs both stream name and type")
        if self.feedback_duration <= 0:
            raise ValueError("feedback_duration must be positive")
        if not math.isfinite(self.resolve_timeout) or self.resolve_timeout <= 0:
            raise ValueError("resolve_timeout must be positive")
        if not math.isfinite(self.stale_after) or self.stale_after <= 0:
            raise ValueError("stale_after must be positive")
        if self.channels < 2:
            raise ValueError("LSL control needs at least control_x/control_y channels")
        if self.max_samples_per_read <= 0:
            raise ValueError("max_samples_per_read must be positive")


def _xpath_literal(value: str) -> str:
    """Quote a stream name/type for an LSL XPath predicate."""
    if "'" not in value:
        return f"'{value}'"
    if '"' not in value:
        return f'"{value}"'
    # Both quote characters: concat single-quoted pieces around "'".
    pieces = [f"'{part}'" for part in value.split("'")]
    return "concat(" + ", \"'\", ".join(pieces) + ")"


def _match_predicate(stream_name: str, stream_type: str) -> str:
    """Predicate that requires both the stream name and the stream type."""
    return (
        f"name={_xpath_literal(stream_name.strip())} and "
        f"type={_xpath_literal(stream_type.strip())}"
    )


def _lsl_options(params: Any, config: Any) -> LslVelocityOptions:
    return LslVelocityOptions(
        stream_name=params["stream"],
        stream_type=params["type"],
        feedback_duration=params["feedback_duration"],
        resolve_timeout=params["timeout"],
        stale_after=params["stale_after"],
    )


@register_velocity_source(
    "lsl",
    params=(
        Param("stream", "str", "BcimiVelocity", HOST, pattern=NON_BLANK,
              form=Form("控制流名称"), help="LSL control stream name to match"),
        Param("type", "str", "Control", HOST, pattern=NON_BLANK,
              form=Form("控制流类型"), help="LSL control stream type to match"),
        Param("feedback_duration", "float", 2.0, CONDITION, min=0.1, max=10,
              form=Form("反馈时长 (s)", hint="满控制量时，光标从中心到屏幕边缘所需时间", step=0.1),
              help="full-control center-to-edge time in seconds"),
        Param("timeout", "float", 5.0, HOST, min=0.1, max=60,
              form=Form("连接与校时超时 (s)", step=0.5),
              help="total budget to find, connect and synchronize the LSL stream"),
        Param("stale_after", "float", 1.0, CONDITION, min=0.1, max=60,
              form=Form("无样本超时 (s)", step=0.1),
              help="stop the run after this many seconds without fresh control samples"),
    ),
    build_options=_lsl_options,
    label="LSL 控制流",
    summary={"zh": "输入：LSL 控制流（{stream}）", "en": "Input: LSL control stream ({stream})"},
)
class LslVelocitySource:
    """Cursor velocity and optional button edges from an LSL control stream."""

    name = "lsl"
    capabilities = VelocityCapabilities(
        category="lsl", continuous=True, absolute=False, clicks=True
    )

    def __init__(
        self,
        *,
        options: LslVelocityOptions | None = None,
        context: DeviceContext | None = None,
        inlet: Any | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.options = options or LslVelocityOptions()
        self.context = context
        self._inlet = inlet
        self._clock = clock
        self._source_offset = 0.0
        self._clock_offset: float | None = None
        self._opened = False
        self._prev_button = 0
        self._last_rx: float | None = None
        self._last_read_now: float | None = None
        self._samples_required_at: float | None = None
        self._latest_sample: VelocitySample | None = None
        self._frames = 0
        self._invalid = 0
        self._error: str | None = None
        self._fault_reason: str | None = None

    # ------------------------------------------------------------------
    def open(self) -> None:
        if self._opened:
            return
        self._source_offset = 0.0
        self._clock_offset = None
        if self._inlet is None:
            try:
                from pylsl import StreamInlet, local_clock, proc_none, resolve_bypred
            except ImportError as exc:  # pragma: no cover - declared dependency
                raise VelocitySourceUnavailable(
                    "pylsl is required for the LSL input strategy"
                ) from exc
            deadline = time.perf_counter() + self.options.resolve_timeout
            infos = resolve_bypred(
                _match_predicate(
                    self.options.stream_name,
                    self.options.stream_type,
                ),
                minimum=1,
                timeout=self.options.resolve_timeout,
            )
            if not infos:
                raise VelocitySourceUnavailable(
                    "no LSL control stream matched "
                    f"name={self.options.stream_name.strip()!r} and "
                    f"type={self.options.stream_type.strip()!r} "
                    f"within {self.options.resolve_timeout:g} s"
                )
            stage = "connection"
            try:
                self._inlet = StreamInlet(
                    infos[0], max_buflen=360, recover=False, processing_flags=proc_none
                )
                self._inlet.open_stream(timeout=max(0.0, deadline - time.perf_counter()))
                stage = "clock calibration"
                self._source_offset = self._inlet.time_correction(
                    timeout=max(0.0, deadline - time.perf_counter())
                )
                if not math.isfinite(self._source_offset):
                    raise ValueError("non-finite clock offset")
            except Exception as exc:
                self.close()
                raise VelocitySourceUnavailable(
                    f"LSL control {stage} failed for {self.options.stream_name!r}: {exc}"
                ) from exc
            self._clock = local_clock
        runner_clock = self.context.clock if self.context is not None else None
        if runner_clock is not None and self._clock is not None:
            before = self._clock()
            runner_time = runner_clock()
            self._clock_offset = runner_time - (before + self._clock()) / 2
        self._opened = True
        self._prev_button = 0
        self._last_rx = None
        self._last_read_now = None
        self._samples_required_at = None
        self._latest_sample = None
        self._error = None
        self._fault_reason = None

    def close(self) -> None:
        inlet, self._inlet = self._inlet, None
        self._opened = False
        self._latest_sample = None
        self._prev_button = 0
        if inlet is not None:
            try:
                inlet.close_stream()
            except Exception as exc:  # noqa: BLE001 - teardown must not fail
                logger.debug("LSL close_stream failed ({}); trying close()", exc)
                try:
                    inlet.close()
                except Exception as exc2:  # noqa: BLE001
                    logger.debug("could not close the LSL inlet: {}", exc2)

    def reset(self) -> None:
        self._prev_button = 0

    def require_samples(self, now: float) -> None:
        """Start the initial-sample deadline when the paradigm starts scoring."""
        if self._samples_required_at is None:
            self._samples_required_at = now

    # ------------------------------------------------------------------
    def read(self, now: float) -> VelocityFrame:
        if not self._opened or self._inlet is None:
            return VelocityFrame()
        if self._fault_reason is not None:
            raise VelocitySourceLost(
                self.name, now, self._fault_reason, self._error or self._fault_reason
            )
        runner_clock = self.context.clock if self.context is not None else None
        if self._clock_offset is None and self._clock is not None:
            self._clock_offset = now - self._clock()
        samples: list[VelocitySample] = []
        clicks: list[ButtonPress] = []
        duration = self.options.feedback_duration
        for _ in range(self.options.max_samples_per_read):
            try:
                sample, stamp = self._inlet.pull_sample(timeout=0.0)
            except Exception as exc:  # noqa: BLE001 - lost stream
                self._fail(now, "read_error", f"{type(exc).__name__}: {exc}", exc)
            if not sample:
                break
            read_at = runner_clock() if runner_clock is not None else now
            parsed = self._parse_sample(sample)
            if parsed is None:
                continue
            control_x, control_y, button = parsed
            # Injected inlets without a clock supply timestamps on the runner clock.
            occurred_at = (
                stamp + self._source_offset + (self._clock_offset or 0.0)
                if stamp and math.isfinite(stamp) else None
            )
            if (
                self._last_rx is None and occurred_at is not None
                and now - occurred_at > self.options.stale_after
            ):
                # Startup can leave samples buffered while the clock is calibrated.
                self._prev_button = max(0, button)
                continue
            if button > 0 and button != self._prev_button:
                clicks.append(
                    ButtonPress(occurred_at, button, read_at if runner_clock is not None else None)
                )
            self._prev_button = max(0, button)
            if occurred_at is None or not math.isfinite(occurred_at) or occurred_at > read_at:
                self._invalid += 1
                continue
            if self._last_rx is not None and occurred_at < self._last_rx:
                continue
            if self._last_rx is not None and occurred_at - self._last_rx > self.options.stale_after:
                self._fail_stale(now)
            velocity = VelocitySample(occurred_at, control_x / duration, control_y / duration)
            samples.append(velocity)
            self._latest_sample = velocity
            self._last_rx = occurred_at

        self._frames += 1
        last_control = self._last_rx if self._last_rx is not None else self._samples_required_at
        if last_control is not None and now - last_control > self.options.stale_after:
            self._fail_stale(now)
        if not samples and self._latest_sample is not None:
            last = self._latest_sample
            samples.append(VelocitySample(max(now, last.timestamp), last.vx, last.vy))
        self._last_read_now = now
        return VelocityFrame(samples=tuple(samples), clicks=tuple(clicks))

    def _fail_stale(self, now: float) -> NoReturn:
        self._fail(now, "stale", f"no fresh control samples for {self.options.stale_after:g} s")

    def _fail(
        self, now: float, reason: str, detail: str, cause: BaseException | None = None
    ) -> NoReturn:
        self._last_read_now = now
        self._fault_reason = reason
        self._error = detail
        self._latest_sample = None
        self._prev_button = 0
        raise VelocitySourceLost(self.name, now, reason, detail) from cause

    def _parse_sample(self, sample: list[float]) -> tuple[float, float, int] | None:
        try:
            # Default layout: [timestamp, control_x, control_y, button?].
            # A two-channel stream without timestamp is accepted as
            # [control_x, control_y].
            if len(sample) >= 3:
                control_x = float(sample[1])
                control_y = float(sample[2])
                button = int(sample[3]) if len(sample) >= 4 else 0
            else:
                control_x = float(sample[0])
                control_y = float(sample[1])
                button = 0
        except (TypeError, ValueError, IndexError, OverflowError):
            self._invalid += 1
            return None
        if not (math.isfinite(control_x) and math.isfinite(control_y)):
            self._invalid += 1
            return None
        control_x = max(-1.0, min(1.0, control_x))
        control_y = max(-1.0, min(1.0, control_y))
        return control_x, control_y, button

    # ------------------------------------------------------------------
    def button_pressed(self) -> bool:
        return self._prev_button > 0

    def status(self) -> VelocitySourceStatus:
        return VelocitySourceStatus(
            name=self.name,
            category=self.capabilities.category,
            connected=self._opened and self._fault_reason != "read_error",
            device={
                "stream": self.options.stream_name,
                "type": self.options.stream_type,
                "channels": str(self.options.channels),
                "feedback_duration": f"{self.options.feedback_duration:g}",
            },
            last_rx=self._last_rx,
            latency_ms=(
                max(0.0, (self._last_read_now - self._last_rx) * 1000.0)
                if self._last_read_now is not None and self._last_rx is not None
                else None
            ),
            frames=self._frames,
            invalid=self._invalid,
            stale=self._fault_reason == "stale",
            error=self._error,
        )
