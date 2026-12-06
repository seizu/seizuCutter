"""Size, position and maximized state of the main window: remembered on close, restored at start.

Own file window.json in the configuration directory: a damaged entry never marks the other
settings as damaged, the window then simply opens as before. All values are logical pixels,
as pywebview reports and expects them.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from seizucutter.config.store import ConfigDamagedError, read_json, write_json

log = logging.getLogger(__name__)

WINDOW_FILE = "window.json"
DEFAULT_SIZE = (1280, 860)
MIN_SIZE = (960, 640)
# Part of the title bar that has to lie on a screen, otherwise the stored position is dropped
TITLE_HEIGHT = 30
VISIBLE_WIDTH = 120


@dataclass(frozen=True)
class Bounds:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class WindowPlace:
    bounds: Bounds | None = None
    maximized: bool = False


def _int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def load_place() -> WindowPlace | None:
    """The stored place, None if there is none or it is unusable."""
    try:
        data = read_json(WINDOW_FILE, None)
    except (ConfigDamagedError, OSError):
        log.info("window place not readable, using the default", exc_info=True)
        return None
    if not isinstance(data, dict):
        return None
    maximized = data.get("maximized", False)
    if not isinstance(maximized, bool):
        maximized = False
    values = [_int(data.get(k)) for k in ("x", "y", "width", "height")]
    if any(v is None for v in values):
        return WindowPlace(None, maximized)
    x, y, width, height = values
    if width < MIN_SIZE[0] or height < MIN_SIZE[1]:
        return WindowPlace(None, maximized)
    return WindowPlace(Bounds(x, y, width, height), maximized)


def save_place(place: WindowPlace) -> None:
    """Stores the place; without known bounds only the maximized state. Errors are only logged."""
    data: dict = {"maximized": place.maximized}
    if place.bounds is not None:
        b = place.bounds
        data.update(x=b.x, y=b.y, width=b.width, height=b.height)
    try:
        write_json(WINDOW_FILE, data)
    except OSError:
        log.warning("window place not saved", exc_info=True)


def on_screen(bounds: Bounds, screens) -> bool:
    """True if enough of the title bar lies on one of the screens (objects with x, y, width, height).

    Without any known screen the bounds are trusted.
    """
    if not screens:
        return True
    for s in screens:
        width = min(bounds.x + bounds.width, s.x + s.width) - max(bounds.x, s.x)
        height = min(bounds.y + TITLE_HEIGHT, s.y + s.height) - max(bounds.y, s.y)
        if width >= VISIBLE_WIDTH and height >= TITLE_HEIGHT // 2:
            return True
    return False


def usable_place(place: WindowPlace | None, screens) -> WindowPlace:
    """The place to open with: stored bounds only if they are still visible."""
    if place is None:
        return WindowPlace()
    if place.bounds is not None and not on_screen(place.bounds, screens):
        log.info("stored window position is off screen, using the default")
        return WindowPlace(None, place.maximized)
    return place


def window_options(place: WindowPlace) -> dict:
    """Arguments for webview.create_window: size, position (only if known) and maximized."""
    if place.bounds is None:
        return {"width": DEFAULT_SIZE[0], "height": DEFAULT_SIZE[1], "maximized": place.maximized}
    b = place.bounds
    return {"x": b.x, "y": b.y, "width": b.width, "height": b.height, "maximized": place.maximized}


class WindowTracker:
    """Follows the window events and keeps the bounds of the normal (not maximized) window.

    pywebview (WinForms) reports moved before maximized and minimized, with the position of the
    maximized (-8, -8) or minimized window (-32000, -32000). That last move is taken back
    when the state event follows. Moves and sizes while maximized or minimized are ignored.
    """

    def __init__(self, place: WindowPlace):
        self._bounds = place.bounds
        self._maximized = place.maximized
        self._minimized = False
        self._before_move: Bounds | None = self._bounds

    def attach(self, window) -> None:
        events = window.events

        def shown() -> None:
            # A centered window reports no move: take its bounds once it is visible
            try:
                self.snapshot(window.x, window.y, window.width, window.height)
            except Exception:  # noqa: BLE001 - only a missing window position, nothing to stop for
                log.debug("window bounds not readable", exc_info=True)

        events.shown += shown
        events.moved += self.moved
        events.resized += self.resized
        events.maximized += self.maximized
        events.minimized += self.minimized
        events.restored += self.restored

    @property
    def _normal(self) -> bool:
        return not self._maximized and not self._minimized

    def snapshot(self, x: int, y: int, width: int, height: int) -> None:
        """Bounds read from the window, used only for a normal window of usable size."""
        if self._normal and width >= MIN_SIZE[0] and height >= MIN_SIZE[1]:
            self._bounds = Bounds(x, y, width, height)
            self._before_move = self._bounds

    def moved(self, x: int, y: int) -> None:
        self._before_move = self._bounds
        if self._bounds is None:
            # Size follows with the next resized event or stays unknown
            self._bounds = Bounds(x, y, DEFAULT_SIZE[0], DEFAULT_SIZE[1])
        else:
            self._bounds = Bounds(x, y, self._bounds.width, self._bounds.height)

    def resized(self, width: int, height: int) -> None:
        if not self._normal or width < MIN_SIZE[0] or height < MIN_SIZE[1]:
            return
        if self._bounds is not None:
            self._bounds = Bounds(self._bounds.x, self._bounds.y, width, height)

    def maximized(self) -> None:
        self._bounds = self._before_move
        self._maximized = True
        self._minimized = False

    def minimized(self) -> None:
        self._bounds = self._before_move
        self._minimized = True

    def restored(self) -> None:
        # Restored to the normal window: the preceding move carries its position
        self._maximized = False
        self._minimized = False

    def place(self) -> WindowPlace:
        return WindowPlace(self._bounds, self._maximized)
