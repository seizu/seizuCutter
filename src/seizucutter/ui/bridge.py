"""Bridge for JavaScript (window.pywebview.api) and dead man stage 1 (spec 15.2).

pywebview exposes every public method and every public attribute of Api in
JavaScript. All attributes therefore start with _, and there are deliberately
no methods pause, resume or for a bed measurement.

Every method returns {"ok": bool, "data": ..., "error": key | None}. Exceptions become
text keys (error_key), never stack traces in the UI.
"""
import threading
from collections.abc import Callable
from pathlib import Path

import webview

from seizucutter.ui.keys import error_key
from seizucutter.ui.session import Session, SessionError

__all__ = ["Api", "bind_window", "error_key"]

FILE_TYPES = ("Motive (*.svg;*.stl)",)


class Api:
    def __init__(self, session: Session, push: Callable[[str, dict], None]):
        self._session = session
        self._window = None
        self._close_confirmed = False
        # The printer form has changes that only apply with "Save" (model, connection, name).
        self._form_dirty = False
        # Set as soon as the window closes: events to the window are discarded then.
        self._closing = threading.Event()
        session.add_listener(push)
        session.bind_api(self)

    @staticmethod
    def _call(fn: Callable, *args) -> dict:
        try:
            data = fn(*args)
        except Exception as exc:
            data = exc.data if isinstance(exc, SessionError) else None
            return {"ok": False, "data": data, "error": error_key(exc)}
        return {"ok": True, "data": data, "error": None}

    # State, printer profiles, language, connection

    def get_state(self) -> dict:
        return self._call(self._session.get_state)

    def select_printer(self, printer_id) -> dict:
        return self._call(self._session.select_printer, printer_id)

    def save_printer(self, d, copy_calibration=False, as_new=False) -> dict:
        return self._call(self._session.save_printer, d, copy_calibration, as_new)

    def delete_printer(self, printer_id) -> dict:
        return self._call(self._session.delete_printer, printer_id)

    def set_language(self, lang) -> dict:
        return self._call(self._session.set_language, lang)

    def set_keep_awake(self, on) -> dict:
        return self._call(self._session.set_keep_awake, on)

    def apply_printer_setting(self, name, value) -> dict:
        return self._call(self._session.apply_printer_setting, name, value)

    def select_model(self, model) -> dict:
        return self._call(self._session.select_model, model)

    def discard_printer_changes(self) -> dict:
        return self._call(self._session.discard_printer_changes)

    def set_form_dirty(self, on) -> dict:
        """Reports unsaved form fields that only apply with "Save" (for the question on exit)."""
        return self._call(self._set_form_dirty, on)

    def _set_form_dirty(self, on) -> None:
        if not isinstance(on, bool):
            raise SessionError("error.invalid_argument")
        self._form_dirty = on

    def connect(self) -> dict:
        return self._call(self._session.connect)

    def disconnect(self) -> dict:
        return self._call(self._session.disconnect)

    # Motif, material, preview

    def open_file(self) -> dict:
        return self._call(self._open_file)

    def _open_file(self):
        window = self._window
        if window is None:
            raise SessionError("file.no_dialog")
        paths = window.create_file_dialog(webview.FileDialog.OPEN, file_types=FILE_TYPES)
        if not paths:
            return None
        return self._session.load_file(Path(paths[0]))

    def set_stl_height(self, z) -> dict:
        return self._call(self._session.set_stl_height, z)

    def set_placement(self, d) -> dict:
        return self._call(self._session.set_placement, d)

    def select_material(self, name) -> dict:
        return self._call(self._session.select_material, name)

    def save_material(self, d, as_new=False) -> dict:
        return self._call(self._session.save_material, d, as_new)

    def delete_material(self, name) -> dict:
        return self._call(self._session.delete_material, name)

    def preview(self) -> dict:
        return self._call(self._session.preview)

    # Homing and movement

    def home_start(self) -> dict:
        return self._call(self._session.home_start)

    def home_confirm_removed(self) -> dict:
        return self._call(self._session.home_confirm_removed)

    def home_confirm_still(self) -> dict:
        return self._call(self._session.home_confirm_still)

    def jog(self, axis, delta) -> dict:
        return self._call(self._session.jog, axis, delta)

    def lift(self) -> dict:
        """Free the knife."""
        return self._call(self._session.lift)

    def park(self) -> dict:
        """Free the knife and park."""
        return self._call(self._session.park)

    def goto_maintenance(self) -> dict:
        return self._call(self._session.goto_maintenance)

    # Calibration

    def cal_cancel(self) -> dict:
        return self._call(self._session.cal_cancel)

    def cal_ack(self) -> dict:
        return self._call(self._session.cal_ack)

    def guide_start(self) -> dict:
        return self._call(self._session.guide_start)

    def cal_limits_start(self) -> dict:
        return self._call(self._session.cal_limits_start)

    def cal_limits_take(self) -> dict:
        return self._call(self._session.cal_limits_take)

    def cal_z_start(self) -> dict:
        return self._call(self._session.cal_z_start)

    def cal_z_confirm(self) -> dict:
        return self._call(self._session.cal_z_confirm)

    def cal_z_finish(self) -> dict:
        return self._call(self._session.cal_z_finish)

    def cal_z_discard(self) -> dict:
        return self._call(self._session.cal_z_discard)

    def cal_cross_start(self) -> dict:
        return self._call(self._session.cal_cross_start)

    def cal_cross_ready(self) -> dict:
        return self._call(self._session.cal_cross_ready)

    def cal_cross_confirm(self, confirmed_safety) -> dict:
        return self._call(self._session.cal_cross_confirm, confirmed_safety)

    def cal_offset_start(self) -> dict:
        return self._call(self._session.cal_offset_start)

    def cal_offset_confirm_removed(self) -> dict:
        return self._call(self._session.cal_offset_confirm_removed)

    def cal_offset_unlock_z(self) -> dict:
        return self._call(self._session.cal_offset_unlock_z)

    def cal_offset_finish(self) -> dict:
        return self._call(self._session.cal_offset_finish)

    def cal_offset_set(self, x, y) -> dict:
        return self._call(self._session.cal_offset_set, x, y)

    # Job and emergency stop

    def start_job(self, confirmed_safety, confirmed_z, confirmed_cutter) -> dict:
        return self._call(self._session.start_job, confirmed_safety, confirmed_z, confirmed_cutter)

    def stop(self) -> dict:
        """Emergency stop: direct stop, then free the knife and park (spec 15.1)."""
        return self._call(self._session.stop)

    # Debug buttons, only with --simulate (R70)

    def sim_drop_connection(self) -> dict:
        return self._call(self._session.sim_drop_connection)

    def sim_restore_connection(self) -> dict:
        return self._call(self._session.sim_restore_connection)

    # Camera

    def camera_open(self) -> dict:
        return self._call(self._session.camera_open)

    def camera_close(self) -> dict:
        return self._call(self._session.camera_close)

    # Remote control via phone

    def remote_start(self) -> dict:
        return self._call(self._session.remote_start)

    def remote_stop(self) -> dict:
        return self._call(self._session.remote_stop)

    def remote_disconnect(self) -> dict:
        return self._call(self._session.remote_disconnect)

    def remote_status(self, address=None) -> dict:
        return self._call(self._session.remote_status, address)

    # Dead man stage 1 (spec 15.2)

    def confirm_close(self, choice) -> dict:
        """abort: emergency stop, then quit. keep: quit without a command. cancel: nothing."""
        return self._call(self._confirm_close, choice)

    def _confirm_close(self, choice) -> None:
        if choice == "cancel":
            return None
        if choice not in ("abort", "keep"):
            raise SessionError("error.invalid_argument")
        if choice == "abort" and self._session.job_running:
            # Without a connection or if stop fails: error key, the window stays open.
            self._session.abort_for_shutdown()
        self._close_confirmed = True
        self._closing.set()   # before destroy(): no more evaluate_js to the closing window
        if self._window is not None:
            self._window.destroy()
        return None

    def _on_closing(self) -> bool:
        """window.events.closing: if a job is running, closing is cancelled and the user is asked.

        Runs in the GUI thread, therefore close.confirm goes via the worker of the session.
        """
        if self._close_confirmed:
            self._closing.set()
            return True
        if self._session.job_running:
            self._session.post("close.confirm", {"stop_enabled": self._session.runner.stop_enabled})
            return False
        # Unsaved changes to the printer profile: save, discard or cancel (03.12.2026).
        if self._form_dirty or self._session.printer_unsaved():
            self._session.post("close.unsaved", {})
            return False
        self._closing.set()
        return True


def bind_window(api: Api, window) -> None:
    """Connects the bridge to the window: file dialog, closing, dead man."""
    api._window = window
    window.events.closing += api._on_closing
