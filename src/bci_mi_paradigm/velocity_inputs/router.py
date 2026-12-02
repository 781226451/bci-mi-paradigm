"""Input facade: one strategy plus the cursor integrator.

The runner asks for ``(x, y, clicks)`` once per frame, exactly as before.  This
module owns the selected :class:`~bci_mi_paradigm.velocity_inputs.base.VelocitySource`,
sets the demo target, applies either the returned velocity samples or an
absolute cursor position and exposes the cursor position.  The render loop
therefore never talks to a device or to a concrete strategy.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from loguru import logger

from ..core.config import BaseConfig
from ..core.protocols import Board, CursorTarget
from .base import DeviceContext, VelocityFrame, VelocitySource
from .integrator import VelocityIntegrator
from .registry import build_velocity_options, build_velocity_source

_CENTER_TOLERANCE_PX = 2.0

# Optional pixel clamp applied after every frame (e.g. keep the cursor on the
# web-grid board instead of letting it roam the whole window).
ClampPx = Callable[[float, float], tuple[float, float]]


class InputReader:
    """Cursor position, clicks and source lifecycle for the configured input.

    ``clamp_px`` optionally constrains the cursor after every frame; the
    web-grid runner passes its board clamp so the cursor cannot leave the grid.
    """

    def __init__(
        self,
        win: Any,
        layout: Board,
        config: BaseConfig,
        *,
        source: VelocitySource | None = None,
        clamp_px: ClampPx | None = None,
    ) -> None:
        self.cfg = config
        self.layout = layout
        self._clamp_px = clamp_px
        self.context = DeviceContext(layout=layout, window=win)
        self.source = source or self._build_source(config)
        try:
            self.source.open()
        except BaseException:
            self.source.close()
            raise
        self.integrator = VelocityIntegrator(layout)
        self._initial_synced = False
        logger.info(
            "input source: {} ({}), clicks={}",
            self.source.name,
            self.source.capabilities.category,
            self.source.capabilities.clicks,
        )

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------
    def _build_source(self, config: BaseConfig) -> VelocitySource:
        options = build_velocity_options(config)
        return build_velocity_source(config.input, options=options, context=self.context)

    # ------------------------------------------------------------------
    # cursor / frame API used by the runner
    # ------------------------------------------------------------------
    @property
    def cursor_px(self) -> tuple[float, float]:
        return self.integrator.position_px

    @cursor_px.setter
    def cursor_px(self, value: tuple[float, float]) -> None:
        self.integrator.set_position_px(*value)
        self._clamp_cursor()

    def recenter(self) -> bool:
        """Jump the cursor to the window centre after a successful hit.

        Velocity-only sources are reset through the integrator; absolute
        sources (mouse) also have their OS pointer moved back; the demo
        autopilot resets its internal position.  Returns ``False`` when a
        source could not confirm the move.
        """
        self.integrator.set_position_norm(0.0, 0.0)
        reset = getattr(self.source, "reset_position", None)
        if callable(reset):
            reset()
        center_pointer = getattr(self.source, "center_pointer", None)
        if not callable(center_pointer):
            return True
        try:
            result = center_pointer()
        except Exception as exc:  # noqa: BLE001 - reported, session continues
            logger.warning("could not recentre the cursor: {}", exc)
            return False
        self._initial_synced = True
        return result is not False

    def center_cursor(self, now: float | None = None) -> bool:
        """Put the cursor at the window centre and confirm the source.

        Returns ``False`` when the source could not move the pointer or, when
        ``now`` is given, when the next absolute frame does not report the
        cursor at the centre.  The runner retries before starting the countdown
        instead of silently beginning the session at an offset.
        """
        self.integrator.set_position_norm(0.0, 0.0)
        self._initial_synced = True
        reset = getattr(self.source, "reset_position", None)
        if callable(reset):
            reset()  # the demo autopilot keeps its own position
        center_pointer = getattr(self.source, "center_pointer", None)
        if not callable(center_pointer):
            return True
        try:
            result = center_pointer()
        except Exception as exc:  # noqa: BLE001 - retried by the runner
            logger.debug("cursor centring attempt failed: {}", exc)
            return False
        if result is False:
            return False
        if now is None:
            return True
        try:
            frame = self.source.read(now)
        except Exception as exc:  # noqa: BLE001 - retried by the runner
            logger.debug("could not read the cursor after centring: {}", exc)
            return False
        if frame.position is None:
            return False
        self._apply_frame(frame, now)
        x, y = self.cursor_px
        return abs(x) <= _CENTER_TOLERANCE_PX and abs(y) <= _CENTER_TOLERANCE_PX

    def read(
        self,
        now: float,
        target: CursorTarget | None,
    ) -> tuple[float, float, list[int]]:
        """One frame of cursor movement and button edges."""
        self._set_target(target)
        frame = self.source.read(now)
        self._sync_initial()
        self._apply_frame(frame, now)
        x, y = self.cursor_px
        return x, y, [int(button) for button in frame.clicks]

    def poll_cursor(self, now: float) -> tuple[float, float]:
        """Position only (countdown / rest); clicks are discarded."""
        self._set_target(None)
        frame = self.source.read(now)
        self._sync_initial()
        self._apply_frame(frame, now)
        return self.cursor_px

    def hold_center(self, now: float) -> tuple[float, float]:
        """Keep the cursor at the centre (before a block starts).

        The source is still read every frame, so device queues, the
        integrator clock and button state stay current, but its movement and
        clicks are dropped: the first frame of the block integrates from the
        centre without a catch-up jump.  An absolute pointer (the mouse) that
        moved away is warped back, so the cursor does not jump when the
        block starts.
        """
        self._set_target(None)
        frame = self.source.read(now)
        self._initial_synced = True
        self.integrator.set_position_norm(0.0, 0.0)
        self.integrator.update(VelocityFrame(), now)
        if frame.position is not None:
            x, y = self.layout.norm_to_px(*frame.position)
            if abs(x) > _CENTER_TOLERANCE_PX or abs(y) > _CENTER_TOLERANCE_PX:
                center_pointer = getattr(self.source, "center_pointer", None)
                if callable(center_pointer):
                    try:
                        center_pointer()
                    except Exception as exc:  # noqa: BLE001 - retried next frame
                        logger.debug("could not hold the pointer at the centre: {}", exc)
        return self.cursor_px

    def start_requested(self, now: float, keys: list[str]) -> bool:
        """Any deliberate input on the intro screen starts the session."""
        if "space" in keys or "return" in keys:
            return True
        self._set_target(None)
        frame = self.source.read(now)
        self._sync_initial()
        self._apply_frame(frame, now)
        if frame.clicks:
            return True
        pressed = getattr(self.source, "button_pressed", None)
        return bool(pressed()) if callable(pressed) else False

    def any_pressed(self) -> bool:
        """True while a selection button is held (used on the end screen)."""
        pressed = getattr(self.source, "button_pressed", None)
        return bool(pressed()) if callable(pressed) else False

    def reset_buttons(self) -> None:
        """Forget button edges when a block starts (keep cursor tracking)."""
        resetter = getattr(self.source, "reset_buttons", None)
        if callable(resetter):
            resetter()
        else:
            self.source.reset()

    def restart_autopilot(self) -> None:
        """Re-arm the demo autopilot after a block (no-op for real devices)."""
        self.source.reset()

    def close(self) -> None:
        self.source.close()

    def status(self) -> dict[str, Any]:
        snapshot = self.source.status()
        return {
            "name": snapshot.name,
            "category": snapshot.category,
            "connected": snapshot.connected,
            "device": dict(snapshot.device),
            "frames": snapshot.frames,
            "invalid": snapshot.invalid,
            "dropped": snapshot.dropped,
            "stale": snapshot.stale,
            "error": snapshot.error,
        }

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _apply_frame(self, frame: VelocityFrame, now: float) -> None:
        """Apply one source frame: absolute position or integrated velocity."""
        if frame.position is not None:
            self.integrator.set_position_norm(*frame.position)
        else:
            self.integrator.update(frame, now)
        self._clamp_cursor()

    def _clamp_cursor(self) -> None:
        """Pull the cursor back onto the configured surface after a frame."""
        if self._clamp_px is None:
            return
        x, y = self.integrator.position_px
        clamped = self._clamp_px(x, y)
        if clamped != (x, y):
            self.integrator.set_position_px(*clamped)

    def _set_target(self, target: CursorTarget | None) -> None:
        setter = getattr(self.source, "set_target_norm", None)
        if not callable(setter):
            return
        if target is None:
            setter(None)
        else:
            setter(
                self.layout.px_to_norm(*target.centre_px),
                target.required_button,
            )

    def _sync_initial(self) -> None:
        if self._initial_synced:
            return
        getter = getattr(self.source, "initial_position_norm", None)
        if not callable(getter):
            return
        position = getter()
        if position is None:
            return
        self.integrator.set_position_norm(*position)
        self._initial_synced = True
