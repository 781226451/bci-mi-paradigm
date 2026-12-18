"""PsychoPy window creation.

Kept apart from the stimuli so that the window (a global, exclusive resource)
is created in exactly one place and can be closed by its owner.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, Protocol, TypeVar

from loguru import logger

from ..core.config import BaseConfig
from .themes import get_theme

if TYPE_CHECKING:
    from psychopy import visual


class PresentationGeometry(Protocol):
    def stream_geometry(self) -> Mapping[str, int | float]:
        """The geometry needed to place the recorded stimuli."""


Geometry = TypeVar("Geometry", bound=PresentationGeometry)


@dataclass(frozen=True)
class PreparedPresentation(Generic[Geometry]):
    window: visual.Window
    state: dict[str, Any]
    geometry: Geometry

    def show(self) -> None:
        """Show the measured window and check that its coordinate space still matches."""
        handle = self.window.winHandle
        handle.set_visible(True)
        handle.dispatch_events()
        width, height = (int(v) for v in self.window.size)
        if (width, height) != (self.state["width"], self.state["height"]):
            raise RuntimeError("实验窗口尺寸在建流后改变，请重新启动实验")


@contextmanager
def prepare_presentation(
    config: BaseConfig, make_geometry: Callable[[int, int], Geometry],
) -> Iterator[PreparedPresentation[Geometry]]:
    """Own the measured window from stream preparation through the end of the run."""
    win = create_window(config)
    try:
        win.winHandle.set_visible(False)
        state = window_state(win, config)
        geometry = make_geometry(state["width"], state["height"])
        yield PreparedPresentation(win, state, geometry)
    finally:
        try:
            win.close()
        except Exception:  # noqa: BLE001 - preserve a failure during startup or the run
            logger.exception("error closing the PsychoPy window")


def screen_resolution(index: int) -> tuple[int, int] | None:
    """Read the selected display's pixel dimensions before opening a window."""
    try:
        from pyglet import canvas

        # PsychoPy tries a separate X screen before indexing the default display.
        if sys.platform.startswith("linux") and index > 0:
            from pyglet.canvas.xlib import NoSuchDisplayException

            try:
                screens = canvas.Display(x_screen=index).get_screens()
            except NoSuchDisplayException:
                screens = canvas.get_display().get_screens()
        else:
            screens = canvas.get_display().get_screens()
        screen = screens[index if 0 <= index < len(screens) else 0]
        # Windows can report screen bounds in DPI-scaled desktop coordinates.
        dimensions = screen.get_mode() if sys.platform == "win32" else screen
        width, height = int(dimensions.width), int(dimensions.height)
        if width > 0 and height > 0:
            return width, height
    except Exception as exc:  # noqa: BLE001 - display backends can be unavailable
        logger.debug("could not query the resolution of screen {}: {}", index, exc)
    return None


def create_window(config: BaseConfig) -> visual.Window:
    """Open the experiment window (fullscreen by default)."""
    from psychopy import logging as plog
    from psychopy import visual

    size = (config.window_width, config.window_height)
    if config.fullscreen:
        try:
            from pyglet import canvas

            screens = canvas.get_display().get_screens()
            screen = screens[min(max(config.screen, 0), len(screens) - 1)]
            size = (screen.width, screen.height)
        except Exception:  # noqa: BLE001 - backend fallback
            logger.debug("could not query the screen bounds for the fullscreen window")

    window = visual.Window(
        size=size,
        fullscr=config.fullscreen,
        screen=config.screen,
        units="pix",
        color=get_theme(config.theme).palette.background,
        allowGUI=False,
        winType="pyglet",
        checkTiming=False,
        title=type(config).title,
    )
    # PsychoPy buffers its own log entries; emit window-setup messages now
    # (routed to loguru by bci_mi_paradigm.app.log) instead of at shutdown.
    plog.flush()
    logger.debug(
        "window opened: size={} fullscreen={}",
        tuple(int(v) for v in window.size),
        config.fullscreen,
    )
    return window


def window_state(win: Any, config: BaseConfig, screens: list[Any] | None = None) -> dict[str, Any]:
    """The window the session actually got: size, screen index and fullscreen.

    The request can differ from the result: the screen index is clamped to
    the monitors present and a fullscreen request may end up windowed.  The
    pyglet window behind ``win`` knows the real state; the request is only
    used when the backend does not expose it.
    """
    width, height = (int(v) for v in win.size)
    handle = getattr(win, "winHandle", None)
    fullscreen = getattr(handle, "fullscreen", None)
    screen_index: int | None = None
    current = getattr(handle, "screen", None)
    if current is not None:
        if screens is None:
            try:
                import pyglet

                screens = list(pyglet.canvas.get_display().get_screens())
            except Exception:  # noqa: BLE001 - backend dependent
                screens = []
        target = _geometry(current)
        for index, candidate in enumerate(screens):
            # pyglet may return new Screen objects on each query: compare geometry.
            if candidate is current or (target is not None and _geometry(candidate) == target):
                screen_index = index
                break
    return {
        "width": width,
        "height": height,
        "screen": config.screen if screen_index is None else screen_index,
        "fullscreen": config.fullscreen if fullscreen is None else bool(fullscreen),
    }


def _geometry(screen: Any) -> tuple[int, int, int, int] | None:
    try:
        return (int(screen.x), int(screen.y), int(screen.width), int(screen.height))
    except (AttributeError, TypeError, ValueError):
        return None
