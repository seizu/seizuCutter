"""Application window with pywebview. Importing opens nothing, only run() does."""
import json
import logging
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import webview

from seizucutter.ui.bridge import Api, bind_window
from seizucutter.ui.session import Session
from seizucutter.ui.window_place import (
    MIN_SIZE, WindowTracker, load_place, save_place, usable_place, window_options,
)

TITLE = "SeizuCutter"
INDEX = Path(__file__).with_name("web") / "index.html"
# Until the UI (task 22) exists
PLACEHOLDER = '<!doctype html><html lang="de"><meta charset="utf-8"><title>SeizuCutter</title><p>SeizuCutter</p></html>'

log = logging.getLogger(__name__)


def make_push(window, closing: Callable[[], bool] = lambda: False) -> Callable[[str, dict], None]:
    """Event to the UI: window.seizu.onEvent(name, payload).

    Silently discarded after closing: as soon as closing() is true (closing confirmed, before
    destroy) or the window has reported closed. Otherwise pywebview reports an
    ObjectDisposedException on exit after "Cancel job and quit" (E2E finding).
    """
    closed = threading.Event()
    events = getattr(window, "events", None)
    if events is not None and hasattr(events, "closed"):
        events.closed += closed.set

    def push(name: str, payload: dict) -> None:
        if closed.is_set() or closing():
            log.debug("event %s discarded after closing", name)
            return
        try:
            window.evaluate_js(f"window.seizu.onEvent({json.dumps(name)}, {json.dumps(payload)})")
        except Exception:
            log.debug("event %s not reported to the window", name, exc_info=True)

    return push


def install_exception_logging() -> None:
    """Logs unhandled exceptions instead of ending the program.

    With the default sys.excepthook, PyQt (the window on Linux) aborts the whole process when a
    callback raises, for example pywebview 6.2.1 in onFeaturePermissionRequested. A custom hook
    only logs, the window keeps running. Threads get the same treatment.
    """
    def log_exception(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        log.error("unhandled exception", exc_info=(exc_type, exc, tb))

    def log_thread_exception(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread is not None else "?"
        log.error("unhandled exception in thread %s", name,
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = log_exception
    threading.excepthook = log_thread_exception


def run(simulate: bool) -> None:
    """Opens the window and returns when it is closed."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    install_exception_logging()
    if sys.platform.startswith("linux"):
        # pywebview tries GTK first, which needs PyGObject from the system; the Qt packages are
        # installed with SeizuCutter. PYWEBVIEW_GUI set by the user still wins.
        os.environ.setdefault("PYWEBVIEW_GUI", "qt")
    session = Session(simulate=simulate)
    window_push: Callable[[str, dict], None] | None = None

    def push(name: str, payload: dict) -> None:
        if window_push is not None:
            window_push(name, payload)

    api = Api(session, push)
    # Size and position of the last session, only if still visible on a screen
    place = usable_place(load_place(), _screens())
    content = {"url": str(INDEX)} if INDEX.exists() else {"html": PLACEHOLDER}
    window = webview.create_window(TITLE, js_api=api, min_size=MIN_SIZE, **content, **window_options(place))
    tracker = WindowTracker(place)
    tracker.attach(window)
    window_push = make_push(window, api._closing.is_set)
    bind_window(api, window)
    session.start()
    try:
        webview.start()
    finally:
        session.shutdown()
        save_place(tracker.place())


def _screens() -> list:
    """Screens in logical pixels, empty if pywebview cannot tell."""
    try:
        return list(webview.screens)
    except Exception:  # noqa: BLE001 - without screens the stored place is trusted
        log.info("screens not readable", exc_info=True)
        return []
