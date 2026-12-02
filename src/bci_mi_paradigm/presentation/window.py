"""PsychoPy window creation.

Kept apart from the stimuli so that the window (a global, exclusive resource)
is created in exactly one place and can be closed by its owner.
"""

from __future__ import annotations

from typing import Any

from loguru import logger
from psychopy import logging as plog
from psychopy import visual

from ..core.config import BaseConfig
from .themes import get_theme


def create_window(config: BaseConfig) -> visual.Window:
    """Open the experiment window (fullscreen by default)."""
    size = (config.window_width, config.window_height)
    if config.fullscreen:
        try:
            import pyglet

            screens = pyglet.canvas.get_display().get_screens()
            screen = screens[min(max(config.screen, 0), len(screens) - 1)]
            size = (screen.width, screen.height)
        except Exception:  # noqa: BLE001 - backend fallback
            logger.debug("could not query the physical screen size")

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
