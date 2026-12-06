"""Application state behind the bridge (spec 4.4, 8, 9, 14, 15).

The session holds the printer profiles with the active profile, its runtime view
self.settings, machine profile, calibration, materials, printer connection,
MotionController, JobRunner, motif with placement, the running calibration procedure and
the camera. Calibration and state belong to the active profile (calibration_<id>.json,
state_<id>.json).

Threads: status reports and events of the runner arrive in the paho thread or in the
timer thread. Nothing is processed there, only put into a queue; exactly one
worker thread works through it and reports to the UI. With inline=True (tests)
processing happens at once in the calling thread. The timer calls tick() every second.
Status reports and ticks reach the homing assistant only via the worker. The
assistant has no lock of its own: _flow_lock serializes these calls with the commands
from outside and with the replacement of the procedure.
Long calls (job start with waiting for acceptance, emergency stop, connecting) never run
under the lock of the session, so that an emergency stop never has to wait.

All points from outside are knife coordinates. The calibration procedures and the
MotionController work with the same Calibration object (self.cal); the procedures
change it in place.
"""
import functools
import logging
import math
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, fields, replace
from datetime import datetime, timedelta
from pathlib import Path

import seizucutter
from seizucutter.camera import CameraError, FfmpegMissingError, MjpegServer, open_camera
from seizucutter.config.calibration import Calibration, default_calibration, load_calibration, save_calibration
from seizucutter.config.materials import (
    DEFAULT_MATERIALS,
    MATERIALS_FILE,
    MaterialProfile,
    SwivelSettingsError,
    check_swivel,
    load_materials,
    material_from_dict,
    save_materials,
)
from seizucutter.config.printers import (
    LIVE_FIELDS,
    PRINTERS_FILE,
    PrinterProfile,
    calibration_file,
    check_printer,
    copy_calibration_file,
    default_printer,
    free_profile_name,
    from_app_settings,
    job_pending,
    load_printers,
    merge_printer,
    migrate_legacy,
    new_printer,
    public_printer,
    remove_printer_files,
    reset_calibration,
    save_printers,
    state_file,
    to_app_settings,
    unused_printer_id,
)
from seizucutter.config.settings import (
    SETTINGS_FILE,
    AppConfig,
    AppSettings,
    load_app_config,
    save_app_config,
)
from seizucutter.config.store import ConfigDamagedError, config_dir
from seizucutter.geometry.model import Motif, Placement, Point
from seizucutter.geometry.transform import apply_placement
from seizucutter.importers import ImportFailed
from seizucutter.importers.stl import StlModel, load_stl, section
from seizucutter.importers.svg import import_svg
from seizucutter.jobs.calibration import (
    CalibrationStateError,
    CalStep,
    CrossCut,
    HomingAssistant,
    OffsetMeasure,
    LimitsCalibration,
    ZCalibration,
    discard_z_calibration,
    set_knife_offset,
)
from seizucutter.jobs.keepawake import KeepAwake
from seizucutter.jobs.motion import JobActiveError, MotionController
from seizucutter.jobs.pipeline import JobArtifact, build_job
from seizucutter.jobs.runner import JobRunner
from seizucutter.machine.limits import clamp_soft, effective_area
from seizucutter.machine.offset import knife_area
from seizucutter.machine.profile import MODELS, MachineProfile, SoftLimits, get_profile, hard_xy, with_printer_values
from seizucutter.remote.access import RemoteAccess
from seizucutter.remote.firewall import firewall_commands, platform_name
from seizucutter.remote.net import local_addresses
from seizucutter.remote.qr import qr_svg
from seizucutter.remote.server import PORT as REMOTE_PORT
from seizucutter.remote.server import RemoteServer
from seizucutter.printer.bambu import BambuPrinter
from seizucutter.printer.interface import PrinterConnectError, PrinterLink
from seizucutter.printer.mqtt_client import PORT as MQTT_PORT
from seizucutter.printer.mqtt_client import CertificateChangedError
from seizucutter.printer.probe import tcp_reachable
from seizucutter.printer.simulator import SimulatedPrinter
from seizucutter.printer.status import PrinterStatus, hms_codes
from seizucutter.ui.keys import error_key
from seizucutter.ui.languages import available_languages, profile_name

log = logging.getLogger(__name__)

TIMER_SECONDS = 1.0
# Without a job pushall every 60 s as long as the reference is valid: only this way the loss of the bits in home_flag
# arrives reliably. In the hardware test home-flag-watch (29.11.2026) this request did not keep the P1S awake.
IDLE_STATUS_TICKS = round(60 / TIMER_SECONDS)
# Keys that the check and storage of the printer profiles report themselves, everything else is settings.invalid.
PRINTER_ERRORS = (
    "printer.invalid", "printer.name_exists", "settings.invalid", "settings.invalid_model", "settings.hard_invalid",
    "settings.hard_z_invalid", "settings.park_invalid",
)
# Fields of the printer profile that change the effective machine profile (04.12.2026)
PROFILE_FIELDS = ("hard_xy", "hard_z", "park_xy", "hardware_released")
FLOW_NAMES = {
    HomingAssistant: "home", ZCalibration: "z", CrossCut: "cross", OffsetMeasure: "offset", LimitsCalibration: "limits",
}


class SessionError(Exception):
    """Error with a text key for the UI, optionally with data (for example all check keys)."""

    def __init__(self, key: str, data: dict | None = None):
        super().__init__(key)
        self.key = key
        self.data = data


def _number(value, key: str = "error.invalid_argument") -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise SessionError(key)
    return float(value)


def _live_value(v):
    """Comparable value of a LIVE_FIELDS field (hard limits as a list, numbers as float)."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (list, tuple)):
        return [float(x) for x in v]
    return float(v)


def _printer_error(exc: ValueError) -> ValueError:
    """Check error of a printer profile as error key (limits: settings.invalid)."""
    key = exc.args[0] if exc.args else None
    return ValueError(key if key in PRINTER_ERRORS else "settings.invalid")


def _points(points) -> list[list[float]]:
    return [[float(x), float(y)] for x, y in points]


def _soft_rect(soft: SoftLimits) -> tuple[float, float, float, float]:
    return (soft.left, soft.front, soft.right, soft.back)


def _step(step: CalStep) -> dict:
    return {
        "key": step.key,
        "actions": list(step.actions),
        "warning": step.warning,
        "remaining": step.remaining,
        "locked": step.locked,
    }


def _z_suspect(cal, motion) -> bool:
    """Z calibration older than the reference: it counts as outdated."""
    reference_time = motion.reference_time
    return (
        cal.z_contact is not None
        and cal.z_contact_time is not None
        and reference_time is not None
        and cal.z_contact_time < reference_time
    )


def _camera_error(server: MjpegServer | None) -> str | None:
    """Camera error as a text key, the text only goes into the log (R60)."""
    failure = None if server is None else server.failure
    if failure is None:
        return None
    if isinstance(failure, FfmpegMissingError):
        return "camera.ffmpeg_missing"
    return "camera.unavailable"


def _check_material(m: MaterialProfile) -> None:
    """Values from the UI: all numbers finite, speeds positive, at least one pass."""
    for f in fields(MaterialProfile):
        value = getattr(m, f.name)
        if isinstance(value, float) and not math.isfinite(value):
            raise SessionError("material.invalid")
    if min(m.cut_speed, m.travel_speed, m.plunge_speed) <= 0 or m.passes < 1:
        raise SessionError("material.invalid")
    if min(m.corner_extension, m.inner_extension) < 0:
        raise SessionError("material.invalid")
    try:
        check_swivel(m)
    except SwivelSettingsError as exc:
        raise SessionError("material.swivel_invalid") from exc


def _not_while_connecting(method):
    """Printer profiles do not change during connect() and vice versa (printer.connecting)."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        if not self._connect_lock.acquire(blocking=False):
            raise SessionError("printer.connecting")
        try:
            return method(self, *args, **kwargs)
        finally:
            self._connect_lock.release()

    return wrapper


class Session:
    def __init__(
        self,
        simulate: bool,
        *,
        inline: bool = False,
        link_factory: Callable[[AppSettings, MachineProfile], PrinterLink] | None = None,
        camera_factory: Callable[[AppSettings], object] | None = None,
        probe: Callable[[str, int], bool] = tcp_reachable,
        runner_options: dict | None = None,
        now: Callable[[], datetime] = datetime.now,
        connect_wait: float = 5.0,
        remote_port: int = REMOTE_PORT,
        remote_clock: Callable[[], float] = time.monotonic,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.simulate = simulate
        self._inline = inline
        self._link_factory = link_factory or self._default_link
        self._camera_factory = camera_factory or self._default_camera
        self._probe = probe
        self._runner_options = dict(runner_options or {})
        self._now = now
        # Clock for movement times and keeping awake (MotionController, KeepAwake)
        self._clock = clock
        self._connect_wait = connect_wait
        # Remote control: port (tests use 0), clock of the access protection, bridge for the server
        self._remote_port = remote_port
        self._remote_clock = remote_clock
        self._remote: RemoteServer | None = None
        self._remote_lock = threading.Lock()
        self._api = None
        # Languages from the i18n folder, a new language file takes effect after a restart.
        self.languages = available_languages()
        self._lock = threading.RLock()
        self._listeners: list[Callable[[str, dict], None]] = []
        self._queue: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._timer: threading.Thread | None = None
        self._stopping = threading.Event()
        self._full_report = threading.Event()
        self._full_status: PrinterStatus | None = None
        self._connect_lock = threading.Lock()
        self._last_status: tuple[bool, str] | None = None
        # Damaged configuration files: movements, calibration and jobs are locked.
        self.damaged: list[str] = []
        # Failed migration of old files: this file locks printer profiles and language.
        self._legacy_failed: str | None = None
        self.printers: list[PrinterProfile] = []
        self.active_id = ""
        self._load_printers()
        self.materials = self._load(
            MATERIALS_FILE, load_materials, lambda: [replace(m) for m in DEFAULT_MATERIALS]
        )
        self.material_name = self.materials[0].name
        self.motif: Motif | None = None
        self.motif_kind: str | None = None
        self.motif_name: str | None = None
        self.stl: StlModel | None = None
        self.stl_z: float | None = None
        self.placement = Placement()
        self._flow = None
        # Serializes calls to the homing assistant and the replacement of the procedure.
        # Order: first _flow_lock, then _lock, never the other way round.
        self._flow_lock = threading.RLock()
        # Set from the check in start_job until runner.start returns: in this gap
        # the runner does not report the job as active yet, still no procedure and no G28 starts.
        self._job_starting = False
        # Last step and run issued (for the phone).
        self._last_step: dict | None = None
        self._guide = {"active": False, "n": 0, "total": 0}
        self._camera = None
        self._camera_url: str | None = None
        self._build()

    # Setup

    def _load(self, name: str, loader, fallback):
        try:
            return loader()
        except ConfigDamagedError as exc:
            log.error("configuration file damaged: %s", exc)
            self._mark_damaged(name)
            return fallback()

    def _mark_damaged(self, name: str) -> None:
        if name not in self.damaged:
            self.damaged.append(name)

    def _load_printers(self) -> None:
        """Migration, load settings.json and printers.json, determine the active profile (spec 3, 6).

        Damaged printers.json or failed migration: emergency profile only in memory.
        """
        try:
            migrate_legacy(profile_name)
        except (ConfigDamagedError, OSError) as exc:
            log.error("migration of the old settings failed: %s", exc)
            self._legacy_failed = exc.file if isinstance(exc, ConfigDamagedError) else PRINTERS_FILE
            self._mark_damaged(self._legacy_failed)
        config = self._load(SETTINGS_FILE, load_app_config, AppConfig)
        # Last used profile per model (folders X and P, 03.12.2026)
        self._last_printer: dict[str, str] = dict(config.last_printer)
        if self._legacy_failed is not None:
            printers = [default_printer(profile_name(config.language))]
        else:
            printers = self._load(PRINTERS_FILE, load_printers, lambda: [default_printer(profile_name(config.language))])
        if not printers:
            # New installation: create "Profil 1" in the language of the UI. If writing fails, it only exists in memory.
            printers = [default_printer(profile_name(config.language))]
            config.active_printer = printers[0].id
            try:
                save_printers(printers)
                self._save_active(printers[0].id, config.language, printers[0].model)
            except OSError:
                log.error("new printer profile not saved", exc_info=True)
        active = next((p for p in printers if p.id == config.active_printer), printers[0])
        self.printers, self.active_id = printers, active.id
        self.settings = to_app_settings(active, config.language)

    def _default_link(self, settings: AppSettings, profile: MachineProfile) -> PrinterLink:
        if self.simulate:
            return SimulatedPrinter()
        printer_id = self.active_id
        return BambuPrinter(
            settings, profile, on_fingerprint=lambda fingerprint: self._store_fingerprint(printer_id, fingerprint)
        )

    def _default_camera(self, settings: AppSettings):
        if self.simulate:
            raise SessionError("camera.simulated")
        return open_camera(settings)

    def _build(self) -> None:
        """Machine profile, calibration, connection, MotionController and runner for the active printer profile."""
        profile = self._machine_profile()
        cal_file, st_file = calibration_file(self.active_id), state_file(self.active_id)
        cal = self._load(cal_file, lambda: load_calibration(cal_file, profile), lambda: default_calibration(profile))
        link = self._link_factory(self.settings, profile)

        def make_motion(lift_budget: float | None) -> MotionController:
            # The MotionController always reads self.cal, the same object as the calibration procedures.
            return MotionController(
                link, profile, lambda: self.settings, lambda: self.cal, simulated=self.simulate,
                now=self._now, lift_budget=lift_budget, state_file=st_file, calibration_file=cal_file,
                clock=self._clock,
            )

        # Damaged state file (R59): start with remainder 0, i.e. no relative freeing of the knife.
        motion = self._load(st_file, lambda: make_motion(None), lambda: make_motion(0.0))
        runner = JobRunner(
            link, motion, lambda: self.settings, profile, self._on_runner_event, **self._runner_options
        )
        keepawake = KeepAwake(motion, lambda: self.settings.keep_awake, self._clock)
        with self._lock:
            self.profile, self.cal, self.link = profile, cal, link
            self.motion, self.runner, self.keepawake = motion, runner, keepawake
            self._keep_awake_minutes = None
            # Offset cross cut in this session, only for the message on the phone (remote.js).
            self._cross_cut = False
            self._last_status = None
            self._idle_ticks = 0
            self._lost_reported = False
        link.on_status(lambda status: self._on_link_status(link, status))

    @staticmethod
    def _profile_values(source) -> tuple:
        """Values of a printer profile or the settings that change the machine profile (PROFILE_FIELDS)."""
        return tuple(_live_value(getattr(source, name)) for name in PROFILE_FIELDS)

    def _machine_profile(self) -> MachineProfile:
        """Machine profile of the model with the own values of the printer profile (01.12. and 04.12.2026)."""
        s = self.settings
        return with_printer_values(get_profile(s.printer.model), s.hard_xy, s.hard_z, s.park_xy, s.hardware_released)

    def _update_hard_limits(self, persist: bool = True) -> None:
        """Make new hard limits of the active printer effective without a new connection (01.12.2026).

        A soft limit outside the new hard limits is only shortened to them, cutting stays
        possible (answer 6a, 02.12.2026). Soft limits inside stay unchanged. Without persist
        (applied at once, not saved yet, 03.12.2026) the calibration stays unchanged:
        when moving the stricter limit applies anyway, the shortened one is displayed.
        """
        profile = self._machine_profile()
        left, front, right, back = hard_xy(profile)
        cal = self.cal
        soft = cal.soft
        if not left <= soft.left < right:
            soft = replace(soft, left=left)
        if not front <= soft.front < back:
            soft = replace(soft, front=front)
        if not left < soft.right <= right:
            soft = replace(soft, right=right)
        if not front < soft.back <= back:
            soft = replace(soft, back=back)
        if persist and soft != cal.soft:
            save_calibration(self.motion.calibration_file, replace(cal, soft=soft))
            cal.soft = soft
        with self._lock:
            self.profile = profile
            self.motion.profile = profile
            self.runner.set_profile(profile)

    def _rebuild(self, printer: PrinterProfile) -> None:
        """Switch to printer (spec 4.1): cancel the procedure, close camera and connection, rebuild.

        The values of printer only apply after the cancel, which may still move with the old ones.
        """
        self._replace_flow(None, quiet=True)
        self.camera_close()
        self._close_link()
        with self._lock:
            self._apply(printer)
            self.damaged = [name for name in self.damaged if not name.startswith(("calibration_", "state_"))]
        self._build()

    def _apply(self, printer: PrinterProfile) -> None:
        """Set the runtime view in place: BambuPrinter and procedures hold this object."""
        values = to_app_settings(printer, self.settings.language)
        for f in fields(AppSettings):
            setattr(self.settings, f.name, getattr(values, f.name))

    def _close_link(self) -> None:
        try:
            self.link.close()
        except Exception:
            log.warning("connection not closed cleanly", exc_info=True)

    # Threads and events

    def add_listener(self, listener: Callable[[str, dict], None]) -> None:
        self._listeners.append(listener)

    def post(self, name: str, payload: dict) -> None:
        """Reports an event to the UI via the worker (never synchronously in the calling thread)."""
        self._dispatch(lambda: self._push(name, payload))

    def start(self, timer: bool = True) -> None:
        if not self._inline and self._worker is None:
            self._worker = threading.Thread(target=self._work, name="seizucutter-worker", daemon=True)
            self._worker.start()
        if timer and self._timer is None:
            self._timer = threading.Thread(target=self._run_timer, name="seizucutter-timer", daemon=True)
            self._timer.start()

    def shutdown(self) -> None:
        """On exit: no command to the printer, a running job stays recorded in state_<id>.json."""
        self._stopping.set()
        # The server first: running requests of the phone end before the session is torn down.
        self.remote_stop()
        if self._timer is not None:
            self._timer.join(timeout=5)
        # A start_job in the acceptance phase returns without cleaning up (re-review of the final fix).
        self.runner.shutdown()
        self.camera_close()
        self._close_link()
        if self._worker is not None:
            self._queue.put(None)
            self._worker.join(timeout=5)

    def tick(self) -> None:
        """Every second: simulation time (simulator only) and connection monitoring."""
        link, runner = self.link, self.runner
        if self.simulate and isinstance(link, SimulatedPrinter):
            try:
                link.tick(TIMER_SECONDS)
            except Exception:
                log.warning("simulator tick failed", exc_info=True)
        try:
            runner.check_connection()
        except Exception:
            log.warning("connection monitoring failed", exc_info=True)
        self._idle_status(link, runner)
        self._keep_awake(link, self.keepawake)
        # Countdown and waiting times of homing count on the worker.
        self._dispatch(lambda: self._home_event(link, lambda flow: flow.on_tick()))

    def _idle_status(self, link: PrinterLink, runner) -> None:
        """Without a job and with a valid reference: pushall every IDLE_STATUS_TICKS ticks (home_flag)."""
        motion = self.motion
        if not (link.connected and runner.active_job is None and motion.homed and not motion.homing):
            self._idle_ticks = 0
            return
        self._idle_ticks += 1
        if self._idle_ticks < IDLE_STATUS_TICKS:
            return
        self._idle_ticks = 0
        try:
            link.request_status()
        except Exception:
            log.warning("pushall while idle failed", exc_info=True)

    def _keep_awake_left(self, link: PrinterLink, keepawake: KeepAwake) -> int | None:
        """Seconds the printer is kept awake, None without a connection or without keeping awake."""
        return keepawake.remaining_s() if link.connected else None

    def _keep_awake(self, link: PrinterLink, keepawake: KeepAwake) -> None:
        """Send a keep-awake move that is due. If the remaining time in minutes changes, an event for the PC follows."""
        if link.connected:
            try:
                keepawake.tick()
            except Exception:
                log.warning("keeping awake failed", exc_info=True)
        left = self._keep_awake_left(link, keepawake)
        minutes = None if left is None else math.ceil(left / 60)
        if minutes != self._keep_awake_minutes:
            self._keep_awake_minutes = minutes
            self.post("motion.keep_awake", {})

    def _run_timer(self) -> None:
        while not self._stopping.wait(TIMER_SECONDS):
            self.tick()

    def _work(self) -> None:
        while True:
            task = self._queue.get()
            if task is None:
                return
            self._run(task)

    def _dispatch(self, task: Callable[[], None]) -> None:
        if self._inline:
            self._run(task)
        else:
            self._queue.put(task)

    @staticmethod
    def _run(task: Callable[[], None]) -> None:
        try:
            task()
        except Exception:
            log.exception("processing an event failed")

    def publish(self, name: str, payload: dict) -> None:
        """Reports an event to all listeners (also for services outside the session)."""
        self._push(name, payload)

    def _push(self, name: str, payload: dict) -> None:
        for listener in list(self._listeners):
            try:
                listener(name, payload)
            except Exception:
                log.warning("event %s not reported to the UI", name, exc_info=True)

    def _on_link_status(self, link: PrinterLink, status: PrinterStatus) -> None:
        """In the paho thread: only remember and pass on."""
        connected = link.connected
        if link is self.link and connected and status.full_report:
            # Remembered: a later partial report makes link.status incomplete again.
            self._full_status = status
            self._full_report.set()
        self._dispatch(lambda: self._status_changed(link, connected, status.gcode_state))
        self._dispatch(lambda: self._reference_watch(link))
        self._dispatch(lambda: self._home_event(link, lambda flow: flow.on_report(status)))

    def _status_changed(self, link: PrinterLink, connected: bool, gcode_state: str) -> None:
        with self._lock:
            if link is not self.link or self._last_status == (connected, gcode_state):
                return
            self._last_status = (connected, gcode_state)
        self._push("printer.status", {"connected": connected, "gcode_state": gcode_state})

    def _reference_watch(self, link: PrinterLink) -> None:
        """Reports once that the printer discarded the reference while idle (MotionController)."""
        with self._lock:
            if link is not self.link:
                return
            lost = self.motion.reference_lost_idle
            report = lost and not self._lost_reported
            self._lost_reported = lost
        if report:
            self._push("motion.reference_lost", {})

    def _home_event(self, link: PrinterLink, action: Callable[[HomingAssistant], CalStep | None]) -> None:
        """On the worker: report or tick to the running homing assistant.

        The procedure may have changed since queuing, so it is only read here.
        A changed step goes out as cal.step like any other (to the phone as well).
        """
        with self._flow_lock:
            with self._lock:
                flow = self._flow
                current = link is self.link
            if not current or not isinstance(flow, HomingAssistant):
                return
            step = action(flow)
            if step is None:
                return
            result = self._step_result(flow, step)
        if result["key"] == "home.done":
            self._auto_finish("home.done")
            return
        self._push("cal.step", result)

    def _auto_finish(self, info: str) -> dict | None:
        """Acknowledge the end without "OK": homing (30.11.2026) and offset cross (01.12.2026).

        In the run the Z calibration follows homing, its first step
        is returned, otherwise None. The event cal.auto_done shows the message info and
        the next step on the PC.
        """
        try:
            following = self.cal_ack()
        except Exception as exc:
            following = None
            self._push("cal.error", {"error": error_key(exc)})
        self._push("cal.auto_done", {"info": info, "next": following})
        return following

    def _on_runner_event(self, name: str, payload: dict) -> None:
        """In the paho or timer thread: only into the queue."""
        payload = dict(payload)
        self._dispatch(lambda: self._runner_event(name, payload))

    def _runner_event(self, name: str, payload: dict) -> None:
        self._push(name, payload)
        if not payload.get("service"):
            return
        # Only a regular end continues the offset measurement, every cancel ends it without a move.
        if name == "job.finished":
            self._continue_offset(lambda flow: flow.on_job_finished())
        elif name in ("job.aborted", "job.position_unknown"):
            self._continue_offset(lambda flow: flow.on_job_aborted())

    def _continue_offset(self, action: Callable[[CrossCut], CalStep]) -> None:
        with self._lock:
            flow = self._flow
        if not isinstance(flow, CrossCut):
            return
        try:
            step = action(flow)
        except Exception as exc:
            self._push("cal.error", {"error": error_key(exc)})
            return
        result = self._step_result(flow, step)
        if result["key"] == "cross.done":
            with self._lock:
                self._cross_cut = True
            self._auto_finish("cross.done")
            return
        self._push("cal.step", result)

    # State

    @property
    def job_running(self) -> bool:
        return self.runner.active_job is not None

    def get_state(self) -> dict:
        with self._lock:
            settings, cal, profile = self.settings, self.cal, self.profile
            printers = [public_printer(p) for p in self.printers]
            active_id = self.active_id
            motion, runner, link = self.motion, self.runner, self.link
            flow, camera, camera_url = self._flow, self._camera, self._camera_url
            last_step, guide = self._last_step, dict(self._guide)
            motif = self._motif_data(contours=False)
            materials = [asdict(m) for m in self.materials]
            material = self.material_name
            damaged = list(self.damaged)
        position = motion.position
        homed = motion.homed
        homing = motion.homing
        if homed and position is not None:
            position_state = "known"
        elif homed:
            position_state = "xy_unknown"
        else:
            position_state = "unknown"
        suspect = _z_suspect(cal, motion)
        status = link.status
        hard, soft, offset = profile.hard, cal.soft, cal.knife_offset
        return {
            "simulate": self.simulate,
            "version": seizucutter.__version__,
            "languages": [dict(lang) for lang in self.languages],
            "settings": {"language": settings.language},
            "printers": printers,
            # Values of the active printer applied at once and those not saved yet (03.12.2026)
            "printer_live": {n: _live_value(getattr(settings, n)) for n in LIVE_FIELDS},
            "printer_unsaved": self.printer_unsaved(),
            "active_printer": active_id,
            "config_damaged": damaged,
            "profile": {
                "model": profile.model,
                "bed": list(profile.bed),
                "hardware_test_pending": profile.hardware_test_pending,
                "park_xy": list(profile.park_xy),
                "z_max": profile.hard.z_max,
                "hard_xy": list(hard_xy(profile)),
                "hard_xy_custom": settings.hard_xy is not None,
                # Locked by the machine profile of the model, independent of the release (04.12.2026)
                "model_pending": get_profile(settings.printer.model).hardware_test_pending,
            },
            "pending_by_model": {model: get_profile(model).hardware_test_pending for model in MODELS},
            "park_by_model": {model: list(get_profile(model).park_xy) for model in MODELS},
            "bed_travel_by_model": {model: get_profile(model).bed_travel_max for model in MODELS},
            "z_max_by_model": {model: get_profile(model).hard.z_max for model in MODELS},
            "maint_min_by_model": {model: get_profile(model).maintenance_z_min for model in MODELS},
            "maint_default_by_model": {model: get_profile(model).maintenance_z_default for model in MODELS},
            "hard_xy_by_model": {model: list(hard_xy(get_profile(model))) for model in MODELS},
            "bed_by_model": {model: list(get_profile(model).bed) for model in MODELS},
            "connected": link.connected,
            # "Disconnect" is locked while the printer works (05.12.2026), same rule as disconnect()
            "disconnect_busy": runner.active_job is not None or motion.job_active or homing or flow is not None,
            "printer": {
                "gcode_state": status.gcode_state,
                "percent": status.percent,
                "remaining_min": status.remaining_min,
                "hms": list(status.hms),
                "hms_codes": hms_codes(status.hms),
                "sdcard": status.sdcard,
            },
            "position": None if position is None else list(position),
            "position_state": position_state,
            "homed": homed,
            "homing": homing,
            "reference_lost_idle": motion.reference_lost_idle,
            "cross_cut": self._cross_cut,
            "keep_awake_left_s": self._keep_awake_left(link, self.keepawake),
            "lift_available": motion.lift_available,
            "lift_budget": motion.lift_budget,
            "cutter_removed": motion.cutter_removed,
            "job_active": runner.active_job is not None,
            "active_job": runner.active_job,
            "connection_lost": runner.connection_lost,
            "stop_enabled": runner.stop_enabled,
            "reference_unverified": runner.reference_unverified,
            "calibration": {
                # Effective values: shortened after narrower hard limits applied at once (03.12.2026)
                "soft": asdict(clamp_soft(soft, profile)),
                "z_contact": cal.z_contact,
                "z_contact_xy": None if cal.z_contact_xy is None else list(cal.z_contact_xy),
                "z_contact_time": None if cal.z_contact_time is None else cal.z_contact_time.isoformat(),
                "knife_offset": list(offset),
            },
            "z_calibration_suspect": suspect,
            "areas": {
                "hard": list(knife_area((hard.x_min, hard.y_min, hard.x_max, hard.y_max), offset)),
                # Older calibrations may reach further than the hard limit, the effective one is shown.
                "soft": list(knife_area(_soft_rect(clamp_soft(soft, profile)), offset)),
                "allowed": list(knife_area(effective_area(profile, soft), offset)),
            },
            "calibration_flow": FLOW_NAMES.get(type(flow)),
            "calibration_step": None if last_step is None else dict(last_step),
            "guide": guide,
            "missing": {
                # During homing the reference is still missing, even if homed is already true.
                "home": homing or not (homed and position is not None),
                "z": cal.z_contact is None or suspect,
            },
            "materials": materials,
            "material": material,
            "motif": motif,
            "camera": {
                "open": camera is not None,
                "running": camera is not None and camera.running,
                "error": _camera_error(camera),
                "url": camera_url,
            },
        }

    def _require_no_job(self) -> None:
        if self.motion.job_active or self.runner.active_job is not None:
            raise JobActiveError("no movement and no calibration allowed during a job")

    def _require_config(self) -> None:
        if self.damaged:
            raise ConfigDamagedError(self.damaged[0])

    def _guard(self) -> None:
        self._require_no_job()
        self._require_config()

    # Printer profiles (spec printer profiles 4, 5). Writing comes first, then the runtime is changed.

    def _require_printers(self) -> None:
        """Change only with a valid printers.json and after a successful migration (spec 3.1, 6)."""
        if PRINTERS_FILE in self.damaged:
            raise ConfigDamagedError(PRINTERS_FILE)
        if self._legacy_failed is not None:
            raise ConfigDamagedError(self._legacy_failed)

    def _printer(self, printer_id) -> PrinterProfile:
        for p in self.printers:
            if p.id == printer_id:
                return p
        raise SessionError("printer.unknown")

    def _settings_writable(self) -> bool:
        """A damaged settings.json is only replaced if the printer profiles are stored validly in printers.json.
        Otherwise it may contain printer data that has not been migrated yet and stays in place."""
        if SETTINGS_FILE not in self.damaged:
            return True
        return (
            PRINTERS_FILE not in self.damaged
            and self._legacy_failed is None
            and (config_dir() / PRINTERS_FILE).exists()
        )

    def _save_active(self, printer_id: str, language: str | None = None, model: str | None = None) -> None:
        """Language and active profile in settings.json, a replaced damaged file counts as good afterwards.

        Also remembers the profile as the last used one of its model (last_printer).
        """
        if model is None:
            model = next((p.model for p in getattr(self, "printers", []) if p.id == printer_id), None)
        if model is not None:
            self._last_printer[model] = printer_id
        if not self._settings_writable():
            log.warning("settings.json damaged, active printer profile only applies until exit")
            return
        language = self.settings.language if language is None else language
        save_app_config(AppConfig(language=language, active_printer=printer_id, last_printer=dict(self._last_printer)))
        with self._lock:
            if SETTINGS_FILE in self.damaged:
                self.damaged.remove(SETTINGS_FILE)

    @staticmethod
    def _write_printers(printers: list[PrinterProfile]) -> None:
        try:
            save_printers(printers)
        except ValueError as exc:
            raise _printer_error(exc) from exc

    def _restore_printers(self) -> None:
        """After an error behind save_printers: write back the previous list."""
        try:
            save_printers(self.printers)
        except Exception:
            log.error("printers.json not restored", exc_info=True)

    def select_model(self, model) -> dict:
        """Select the folder of a model (X1, P1, A1, A1 mini): the last used profile of this model becomes active.

        If it no longer exists, the first profile of the model; if the folder is empty, "Profil 1" (in the language of the UI) is saved
        with the defaults and becomes active. Returns the active profile.
        """
        self._require_no_job()
        self._require_printers()
        if model not in MODELS:
            raise SessionError("settings.invalid_model")
        with self._lock:
            current = self._printer(self.active_id)
            if current.model == model:
                return public_printer(current)
            same = [p for p in self.printers if p.model == model]
            last = self._last_printer.get(model)
            target = next((p for p in same if p.id == last), same[0] if same else None)
            if target is None:
                language = self.settings.language
                name = free_profile_name(self.printers, model, lambda n: profile_name(language, n))
                target = new_printer(unused_printer_id(self.printers), name, model)
                updated = [*self.printers, target]
                self._write_printers(updated)
                self.printers = updated
        self.select_printer(target.id)
        return public_printer(target)

    @_not_while_connecting
    def select_printer(self, printer_id) -> None:
        """Makes a profile active (spec 4.1). Selecting the active profile again changes nothing."""
        self._require_no_job()
        self._require_printers()
        with self._lock:
            printer = self._printer(printer_id)
            if printer.id == self.active_id:
                if SETTINGS_FILE in self.damaged:
                    self._save_active(printer.id)
                return
            self._save_active(printer.id)
            self.active_id = printer.id
        self._rebuild(printer)

    @_not_while_connecting
    def save_printer(self, d, copy_calibration=False, as_new=False) -> dict:
        """Saves the form according to spec 4.2 to 4.4, returns the profile with a masked access code.

        Without as_new ("Save") the active profile is changed, its name included. With as_new
        ("Save As") a new, active profile is created. A name that another profile
        already has is rejected.
        """
        self._require_no_job()
        self._require_printers()
        if not isinstance(copy_calibration, bool) or not isinstance(as_new, bool):
            raise SessionError("error.invalid_argument")
        with self._lock:
            active = self._printer(self.active_id)
            runtime_hard = self._profile_values(self.settings)
            try:
                candidate = merge_printer(active, d)
                check_printer(candidate)
            except ValueError as exc:
                raise _printer_error(exc) from exc
            others = self.printers if as_new else [p for p in self.printers if p.id != active.id]
            if any(p.name.strip() == candidate.name and p.model == candidate.model for p in others):
                raise ValueError("printer.name_exists")
            if as_new:
                candidate = replace(candidate, id=unused_printer_id(self.printers))
                self._add_printer(active, candidate, copy_calibration)
                rebuild = True
            else:
                rebuild = self._overwrite_printer(active, candidate)
                if SETTINGS_FILE in self.damaged:
                    self._repair_settings()
        if rebuild:
            self._rebuild(candidate)
        new_values = self._profile_values(candidate)
        if new_values != self._profile_values(active) or new_values != runtime_hard:
            # A running procedure planned with the old limits and ends here (already ended after _rebuild).
            # Limits that were already applied at once do not end it a second time.
            if not rebuild and new_values != runtime_hard:
                self._replace_flow(None, quiet=True)
            self._update_hard_limits()
        return public_printer(candidate)

    def apply_printer_setting(self, name, value) -> None:
        """Apply a form field to the running session at once, without saving (03.12.2026).

        Only LIVE_FIELDS; checked as when saving (merge_printer, check_printer). Saving happens only
        with save_printer, a printer change or restart takes the saved values again.
        """
        self._require_no_job()
        if name not in LIVE_FIELDS:
            raise SessionError("error.invalid_argument")
        with self._lock:
            active = self._printer(self.active_id)
            current = from_app_settings(self.settings, active.id, active.name)
            try:
                candidate = merge_printer(current, {name: value})
                check_printer(candidate)
            except ValueError as exc:
                raise _printer_error(exc) from exc
            old_value = getattr(self.settings, name)
            values = to_app_settings(candidate, self.settings.language)
            setattr(self.settings, name, getattr(values, name))
        if name in PROFILE_FIELDS and getattr(candidate, name) != old_value:
            self._replace_flow(None, quiet=True)
            self._update_hard_limits(persist=False)

    def discard_printer_changes(self) -> None:
        """Discard values applied at once but not saved: back to the saved state."""
        self._require_no_job()
        with self._lock:
            saved = self._printer(self.active_id)
            old_values = self._profile_values(self.settings)
            self._apply(saved)
        if self._profile_values(saved) != old_values:
            self._replace_flow(None, quiet=True)
            self._update_hard_limits(persist=False)

    def printer_unsaved(self) -> list[str]:
        """LIVE_FIELDS whose effective value differs from the saved printer profile."""
        with self._lock:
            try:
                saved = self._printer(self.active_id)
            except SessionError:
                return []
            settings = self.settings
            return [n for n in LIVE_FIELDS if _live_value(getattr(settings, n)) != _live_value(getattr(saved, n))]

    def _repair_settings(self) -> None:
        """Rewrite a damaged settings.json, an error doing so does not invalidate the save."""
        try:
            self._save_active(self.active_id)
        except OSError:
            log.warning("settings.json not rewritten", exc_info=True)

    def _overwrite_printer(self, active: PrinterProfile, candidate: PrinterProfile) -> bool:
        """Overwrite the active profile, renaming included. Returns whether a rebuild is needed (model, host, serial)."""
        updated = [candidate if p.id == active.id else p for p in self.printers]
        self._write_printers(updated)
        model_changed = candidate.model != active.model
        if model_changed:
            try:
                reset_calibration(candidate.id, candidate.model)
            except BaseException:
                self._restore_printers()
                raise
        self.printers = updated
        if model_changed or (candidate.host, candidate.serial) != (active.host, active.serial):
            return True
        self._apply(candidate)
        return False

    def _add_printer(self, source: PrinterProfile, copy: PrinterProfile, copy_calibration: bool) -> None:
        """Save As: create a copy and make it active (spec 4.3). The state is never copied."""
        updated = [*self.printers, copy]
        self._write_printers(updated)
        try:
            # Calibration only on request and only for the same model.
            if copy_calibration and copy.model == source.model:
                copy_calibration_file(source.id, copy.id)
            self._save_active(copy.id, model=copy.model)
        except BaseException:
            self._restore_printers()
            try:
                remove_printer_files(copy.id)
            except OSError:
                log.warning("files of the copy not removed", exc_info=True)
            raise
        self.printers, self.active_id = updated, copy.id

    @_not_while_connecting
    def delete_printer(self, printer_id) -> None:
        """Deletes according to spec 4.5. If the profile was active, the first remaining one becomes active."""
        self._require_no_job()
        self._require_printers()
        with self._lock:
            printer = self._printer(printer_id)
            if len(self.printers) == 1:
                raise SessionError("printer.last")
            if job_pending(printer.id):
                raise SessionError("printer.job_pending")
            remaining = [p for p in self.printers if p.id != printer.id]
            self._write_printers(remaining)
            self.printers = remaining
            was_active = printer.id == self.active_id
            # Successor preferably in the same folder (model), otherwise the first remaining profile.
            successor = next((p for p in remaining if p.model == printer.model), remaining[0])
            if was_active:
                self.active_id = successor.id
                try:
                    self._save_active(successor.id)
                except OSError:
                    # On the next start the first profile becomes active anyway (spec 3).
                    log.warning("active printer profile not saved", exc_info=True)
        if was_active:
            self._rebuild(successor)
        try:
            remove_printer_files(printer.id)
        except OSError:
            log.warning("files of the deleted printer profile not removed", exc_info=True)

    def _store_fingerprint(self, printer_id: str, fingerprint: str) -> None:
        """Callback of the connection: fingerprint into its profile. The emergency profile stays in memory."""
        with self._lock:
            self.printers = [
                replace(p, cert_fingerprint=fingerprint) if p.id == printer_id else p for p in self.printers
            ]
            if PRINTERS_FILE not in self.damaged and self._legacy_failed is None:
                save_printers(self.printers)

    def set_keep_awake(self, on) -> None:
        """Checkbox "Keep the printer's motors on": applies at once, only for this session.

        The value is saved only with save_printer. A change or rebuild of the profile resets
        it to the saved value.
        """
        if not isinstance(on, bool):
            raise SessionError("error.invalid_argument")
        with self._lock:
            self.settings.keep_awake = on

    # Language

    def _language_codes(self) -> set[str]:
        return {lang["code"] for lang in self.languages}

    def set_language(self, lang) -> None:
        if lang not in self._language_codes():
            raise SessionError("settings.invalid")
        with self._lock:
            if self._legacy_failed is not None:
                # The old settings.json still contains the printer data.
                raise ConfigDamagedError(self._legacy_failed)
            if not self._settings_writable():
                raise ConfigDamagedError(SETTINGS_FILE)
            self._save_active(self.active_id, lang)
            self.settings.language = lang

    # Connection

    def connect(self) -> None:
        """Connect, wait for a complete report, then judge recorded and running jobs (spec 15.3).

        A second call while one is running is rejected (printer.connecting).
        """
        if not self._connect_lock.acquire(blocking=False):
            raise SessionError("printer.connecting")
        try:
            self._connect()
        finally:
            self._connect_lock.release()

    def _connect(self) -> None:
        if self.runner.active_job is not None:
            raise SessionError("job.not_idle")
        missing = self._missing_connection_fields()
        if missing:
            # No attempt without the data: "unreachable" would point to the network (05.12.2026)
            raise SessionError("printer.incomplete", {"missing": missing})
        link, runner = self.link, self.runner
        try:
            link.connect()
        except CertificateChangedError as exc:
            raise SessionError("printer.certificate_changed", {"fingerprint": exc.fingerprint}) from exc
        except PrinterConnectError as exc:
            if self.simulate:
                raise SessionError("printer.unreachable") from exc
            reachable = self._probe(self.settings.printer.host, MQTT_PORT)
            raise SessionError("printer.mqtt_no_answer" if reachable else "printer.unreachable") from exc
        try:
            self._full_report.clear()
            self._full_status = None
            link.request_status()
            if not self._full_report.wait(self._connect_wait):
                raise SessionError("job.status_unknown")
            runner.on_connect(self._full_status)
        except BaseException:
            # Final review I6: close the connection so that "Connect" appears again and
            # on_connect runs on the next attempt (judge recorded and running jobs).
            self._close_link()
            raise

    def _missing_connection_fields(self) -> list[str]:
        """Empty connection fields of the printer profile in form order, none in the simulator."""
        if self.simulate:
            return []
        p = self.settings.printer
        return [name for name, value in (("host", p.host), ("serial", p.serial), ("access_code", p.access_code))
                if not value.strip()]

    @_not_while_connecting
    def disconnect(self) -> None:
        """Closes the connection on request (05.12.2026); refused while the printer works.

        Reference and position become unknown as after a printer switch: the head may be moved
        at the printer meanwhile. On the next connect a complete home_flag takes the reference
        over again. Camera off, the phone remote control stays on.
        """
        if self._printer_busy():
            raise SessionError("printer.disconnect_busy")
        if not self.link.connected:
            return
        self.camera_close()
        self._close_link()
        self.motion.mark_unknown()
        self.post("printer.disconnected", {})

    def _printer_busy(self) -> bool:
        """Job, homing or a calibration procedure running: no disconnect."""
        with self._lock:
            flow = self._flow
        motion = self.motion
        return self.runner.active_job is not None or motion.job_active or motion.homing or flow is not None

    # Motif and placement

    def load_file(self, path: Path) -> dict:
        suffix = path.suffix.lower()
        warnings: list[str] = []
        stl, z = None, None
        if suffix == ".svg":
            result = import_svg(path)
            motif = result.motif
            warnings.extend(result.warnings)
        elif suffix == ".stl":
            stl = load_stl(path)
            z = (stl.z_min + stl.z_max) / 2
            try:
                motif = section(stl, z)
            except ImportFailed as exc:
                motif = None
                warnings.append(exc.key)
        else:
            raise SessionError("import.unsupported")
        with self._lock:
            self.motif, self.stl, self.stl_z = motif, stl, z
            self.motif_kind = suffix[1:]
            self.motif_name = path.name
            self.placement = self._centered(motif) if motif is not None else Placement()
            return {**self._motif_data(contours=True), "warnings": warnings}

    def set_stl_height(self, z) -> dict:
        z = _number(z)
        with self._lock:
            stl = self.stl
            if stl is None:
                raise SessionError("stl.no_model")
            if not stl.z_min <= z <= stl.z_max:
                raise SessionError("stl.height_out_of_range")
            had_motif = self.motif is not None
            self.stl_z = z
            try:
                motif = section(stl, z)
            except ImportFailed:
                self.motif = None   # empty cross section: message, no motif (spec 5.2)
                raise
            self.motif = motif
            if not had_motif:
                self.placement = self._centered(motif)
            return self._motif_data(contours=True)

    def set_placement(self, d) -> dict:
        if not isinstance(d, dict):
            raise SessionError("placement.invalid")
        with self._lock:
            if self.motif is None:
                raise SessionError("job.no_motif")
            p = self.placement
            mirror = d.get("mirror", p.mirror)
            if not isinstance(mirror, bool):
                raise SessionError("placement.invalid")
            values = {
                name: _number(d.get(name, getattr(p, name)), "placement.invalid")
                for name in ("x", "y", "rotation_deg", "scale")
            }
            if values["scale"] <= 0:
                raise SessionError("placement.invalid")
            self.placement = Placement(mirror=mirror, **values)
            return self._motif_data(contours=True)

    def _centered(self, motif: Motif) -> Placement:
        """Motif centred in the allowed area of the knife tip."""
        xmin, ymin, xmax, ymax = knife_area(effective_area(self.profile, self.cal.soft), self.cal.knife_offset)
        bx0, by0, bx1, by1 = motif.bounds()
        return Placement(x=(xmin + xmax - (bx1 - bx0)) / 2, y=(ymin + ymax - (by1 - by0)) / 2)

    def _placed(self) -> Motif | None:
        if self.motif is None:
            return None
        return apply_placement(self.motif, self.placement)

    def _motif_data(self, contours: bool) -> dict | None:
        """Placed motif in knife coordinates, call under the lock."""
        if self.motif_kind is None:
            return None
        data = {
            "kind": self.motif_kind,
            "name": self.motif_name,
            "placement": asdict(self.placement),
            "stl": None if self.stl is None else {"z_min": self.stl.z_min, "z_max": self.stl.z_max, "z": self.stl_z},
            "bounds": None,
            "size": None,
        }
        placed = self._placed()
        if placed is not None:
            x0, y0, x1, y1 = placed.bounds()
            data["bounds"] = [x0, y0, x1, y1]
            data["size"] = [x1 - x0, y1 - y0]
            if contours:
                data["contours"] = [{"points": _points(c.points), "closed": c.closed} for c in placed.contours]
        elif contours:
            data["contours"] = []
        return data

    # Materials

    def _material(self) -> MaterialProfile:
        with self._lock:
            return next(m for m in self.materials if m.name == self.material_name)

    def select_material(self, name) -> None:
        with self._lock:
            if name not in [m.name for m in self.materials]:
                raise SessionError("material.unknown")
            self.material_name = name

    def save_material(self, d, as_new=False) -> dict:
        """Saves the form, save_materials checks the spring travel.

        Without as_new ("Save") the active profile is changed, its name included. With as_new
        ("Save As") a new profile is created that becomes active. A name that another
        profile already has is rejected.
        """
        self._require_config()
        if not isinstance(as_new, bool):
            raise SessionError("error.invalid_argument")
        try:
            material = material_from_dict(d)
        except ValueError as exc:
            raise SessionError("material.invalid") from exc
        _check_material(material)
        with self._lock:
            names = [m.name for m in self.materials]
            others = names if as_new else [n for n in names if n != self.material_name]
            if material.name in others:
                raise SessionError("material.name_exists")
            updated = list(self.materials)
            if as_new:
                updated.append(material)
            else:
                updated[names.index(self.material_name)] = material
            save_materials(updated, self.settings)
            self.materials = updated
            self.material_name = material.name
        return asdict(material)

    def delete_material(self, name) -> None:
        self._require_config()
        with self._lock:
            if name not in [m.name for m in self.materials]:
                raise SessionError("material.unknown")
            if len(self.materials) == 1:
                raise SessionError("material.last")
            updated = [m for m in self.materials if m.name != name]
            save_materials(updated, self.settings)
            self.materials = updated
            if self.material_name == name:
                self.material_name = updated[0].name

    # Preview and job

    def _artifact(self, provisional_z: bool = False) -> tuple[JobArtifact, MaterialProfile, bool]:
        """Job from motif, placement and material. Also returns whether Z is only assumed.

        provisional_z: without a Z calibration build with z_contact = knife_below_nozzle (only
        preview, R59). Such an artefact is never started.
        """
        with self._lock:
            if self.motif is None:
                raise SessionError("job.no_motif")
            motif, placement, cal = self.motif, replace(self.placement), self.cal
            material = self._material()
        provisional = provisional_z and cal.z_contact is None
        if provisional:
            cal = replace(cal, z_contact=self.settings.knife_below_nozzle)
        art = build_job(motif, placement, material, cal, self.profile, self.settings, self._now())
        return art, material, provisional

    def preview(self) -> dict:
        """Tool path in knife coordinates. Without a Z calibration provisional, without Z violations."""
        art, _, provisional = self._artifact(provisional_z=True)
        violations = art.violations
        if provisional:
            violations = [v for v in violations if v.reason not in ("z_min", "z_max")]
        return {
            "alignment": _points(art.preview.alignment),
            "contours": [_points(c) for c in art.preview.contours],
            # Per contour: swivels on the surface at its corners (corner mode B, 05.12.2026)
            "surface": [bool(s) for s in art.preview.surface],
            "violations": [asdict(v) for v in violations],
            "est_seconds": art.est_seconds,
            "z_provisional": provisional,
        }

    def start_job(self, confirmed_safety, confirmed_z, confirmed_cutter) -> dict:
        if not (confirmed_safety is True and confirmed_z is True and confirmed_cutter is True):
            raise SessionError("job.confirm_required")
        self._require_config()
        art, material, _ = self._artifact()
        runner = self.runner
        # Check and replace together under _flow_lock: otherwise G28 could be sent in between
        # and the job would start behind the homing. runner.start waits, therefore afterwards.
        with self._flow_lock:
            if self._job_starting:
                raise SessionError("job.not_idle")
            keys = runner.preflight(art, self.cal, material, cutter_confirmed=True)
            if keys:
                raise SessionError(keys[0], {"errors": keys})
            self._replace_flow(None, quiet=True)
            self._job_starting = True
        try:
            runner.start(art)
        finally:
            with self._flow_lock:
                self._job_starting = False
        return {"file_name": art.file_name, "est_seconds": art.est_seconds}

    def stop(self) -> None:
        """Emergency stop: without the lock of the session, the return move follows from the runner."""
        self.runner.stop()

    def abort_for_shutdown(self) -> None:
        self.runner.abort_for_shutdown()

    # Debug buttons of the simulator (R70), without simulator error.invalid_argument

    def _simulator(self) -> SimulatedPrinter:
        link = self.link
        if not self.simulate or not isinstance(link, SimulatedPrinter):
            raise SessionError("error.invalid_argument")
        return link

    def sim_drop_connection(self) -> None:
        """Trigger a connection loss in the simulator."""
        self._simulator().drop_connection()

    def sim_restore_connection(self) -> None:
        """Restore the network in the simulator, reconnecting works as after a real loss."""
        self._simulator().restore_connection()

    # Movement

    def jog(self, axis, delta) -> None:
        self._guard()
        if axis not in ("x", "y", "z"):
            raise SessionError("error.invalid_argument")
        self.motion.jog(axis, _number(delta))

    def lift(self) -> None:
        """Free the knife only moves up and stays allowed even with a damaged configuration."""
        self._require_no_job()
        self.motion.lift()

    def park(self) -> None:
        self._guard()
        self.motion.recover_after_stop()

    def goto_maintenance(self) -> None:
        self._guard()
        self.motion.goto_maintenance()

    # Calibration procedures

    def _replace_flow(self, flow, quiet: bool = False) -> None:
        """At most one procedure: the running one is cancelled.

        Without checking homing: printer change and job start (quiet) also end a
        locked assistant silently. Commands of the user check _refuse_while_homing beforehand.
        """
        with self._flow_lock:
            with self._lock:
                old, self._flow = self._flow, flow
                if flow is None:
                    # Without a procedure there is neither an open step nor a run.
                    self._last_step = None
                    self._guide = {"active": False, "n": 0, "total": 0}
            if old is None or old is flow:
                return
            try:
                old.cancel()
            except Exception:
                if not quiet:
                    raise
                log.warning("cancelling the running calibration procedure failed", exc_info=True)

    def _refuse_while_homing(self) -> None:
        """During homing no procedure is replaced or cancelled (spec release 3.6).

        Call under _flow_lock, together with the replacement that follows.
        """
        with self._lock:
            flow = self._flow
        if isinstance(flow, HomingAssistant) and flow.locked:
            raise CalibrationStateError("cal.homing_running")

    def _require_no_job_start(self) -> None:
        """Under _flow_lock: while start_job hands over the job, no procedure and no G28 starts."""
        if self._job_starting:
            raise JobActiveError("the job is being started")

    def _start_flow(self, flow, start: Callable[[], CalStep], keep_guide: bool = False) -> dict:
        with self._flow_lock:
            self._require_no_job_start()
            self._refuse_while_homing()
            # Another procedure started by hand ends the run, only guide_start and cal_ack keep it.
            if not keep_guide:
                with self._lock:
                    self._guide = {"active": False, "n": 0, "total": 0}
            self._replace_flow(flow, quiet=True)
            try:
                step = start()
            except BaseException:
                self._clear_flow(flow)
                raise
            return self._step_result(flow, step)

    def _step_result(self, flow, step: CalStep) -> dict:
        if step.actions == ("done",):
            self._clear_flow(flow)
        result = _step(step)
        with self._lock:
            self._last_step = result
        return result

    def _clear_flow(self, flow) -> None:
        with self._lock:
            if self._flow is flow:
                self._flow = None

    def _current(self, cls):
        with self._lock:
            flow = self._flow
        if not isinstance(flow, cls):
            raise CalibrationStateError("cal.not_active")
        return flow

    def home_start(self, keep_guide: bool = False) -> dict:
        self._guard()
        # Without a connection homing fails for sure, so the assistant does not start.
        link, motion = self.link, self.motion
        if not link.connected:
            raise SessionError("printer.not_connected")
        clock = self._runner_options.get("clock", time.monotonic)
        flow = HomingAssistant(motion, lambda: link.status, lambda: link.connected, clock)
        return self._start_flow(flow, flow.start, keep_guide)

    def _home_step(self, action: Callable[[HomingAssistant], CalStep]) -> dict:
        """Command of the user to the homing assistant, serialized with the worker."""
        self._guard()
        with self._flow_lock:
            self._require_no_job_start()
            flow = self._current(HomingAssistant)
            return self._step_result(flow, action(flow))

    def home_confirm_removed(self) -> dict:
        return self._home_step(lambda flow: flow.confirm_removed())

    def home_confirm_still(self) -> dict | None:
        """Fallback without a signal or when homing takes too long: "Printer stands still".

        Afterwards homing is finished (_auto_finish): the return value is the first step of the
        Z calibration in the run, otherwise None.
        """
        result = self._home_step(lambda flow: flow.confirm_still())
        if result["key"] == "home.done":
            return self._auto_finish("home.done")
        return result

    def cal_cancel(self) -> None:
        self._guard()
        # _replace_flow(None) resets step and run under the lock.
        with self._flow_lock:
            self._refuse_while_homing()
            self._replace_flow(None)

    def missing(self) -> dict:
        """Missing calibrations: reference (homing) and Z contact (missing or outdated)."""
        motion, cal = self.motion, self.cal
        return {
            # During homing the reference is still missing, even if homed is already true.
            "home": motion.homing or not (motion.homed and motion.position is not None),
            "z": cal.z_contact is None or _z_suspect(cal, motion),
        }

    def guide_start(self) -> dict:
        """Calibrate step by step: starts the first missing procedure."""
        self._guard()
        with self._flow_lock:
            # Before every change to the run: a running run stays during homing.
            self._refuse_while_homing()
            m = self.missing()
            if not m["home"] and not m["z"]:
                raise SessionError("cal.guide_complete")
            # Every new homing makes an existing Z calibration outdated, step 2 always follows.
            with self._lock:
                self._guide = {"active": True, "n": 1, "total": 2 if m["home"] else 1}
            try:
                return self.home_start(keep_guide=True) if m["home"] else self.cal_z_start(keep_guide=True)
            except BaseException:
                with self._lock:
                    self._guide = {"active": False, "n": 0, "total": 0}
                raise

    def cal_ack(self) -> dict | None:
        """Confirms a step with the action done (OK), in the run the Z calibration may follow."""
        with self._lock:
            step = self._last_step
            if step is None or step["actions"] != ["done"]:
                return None
            self._last_step = None
            guide = dict(self._guide)
        finished = step["key"].split(".")[0]
        if guide["active"] and finished == "home" and self.link.connected:
            m = self.missing()
            if m["z"] and not m["home"]:
                with self._lock:
                    self._guide["n"] += 1
                    self._guide["total"] = max(self._guide["total"], self._guide["n"])
                try:
                    return self.cal_z_start(keep_guide=True)
                except BaseException:
                    with self._lock:
                        self._guide = {"active": False, "n": 0, "total": 0}
                    raise
        with self._lock:
            self._guide = {"active": False, "n": 0, "total": 0}
        return None

    def cal_limits_start(self) -> dict:
        """Determine limits (02.12.2026): approach two corners and take them."""
        self._guard()
        flow = LimitsCalibration(self.motion, self.cal, self.settings.limit_margin)
        return self._start_flow(flow, flow.start)

    def cal_limits_take(self) -> dict:
        """Take the current nozzle position as a corner (front left, then back right)."""
        self._guard()
        with self._flow_lock:
            self._require_no_job_start()
            flow = self._current(LimitsCalibration)
            return self._step_result(flow, flow.take())

    def cal_z_start(self, keep_guide: bool = False) -> dict:
        """Z calibration always at the default point (point selection removed on 29.11.2026)."""
        self._guard()
        flow = ZCalibration(self.motion, self.cal, self.settings, self._default_z_point(), now=self._now)
        return self._start_flow(flow, flow.start, keep_guide)

    def _default_z_point(self) -> Point:
        """Centre of the placed motif, otherwise bed centre (knife coordinates)."""
        with self._lock:
            placed = self._placed()
        if placed is not None:
            x0, y0, x1, y1 = placed.bounds()
            return ((x0 + x1) / 2, (y0 + y1) / 2)
        return (self.profile.bed[0] / 2, self.profile.bed[1] / 2)

    def cal_z_confirm(self) -> dict:
        self._guard()
        flow = self._current(ZCalibration)
        return self._step_result(flow, flow.confirm())

    def cal_z_finish(self) -> dict:
        self._guard()
        flow = self._current(ZCalibration)
        return self._step_result(flow, flow.finish())

    def cal_z_discard(self) -> None:
        self._guard()
        discard_z_calibration(self.motion, self.cal)

    def cal_cross_start(self) -> dict:
        """Cut the offset cross, always with the nozzle above the bed centre (part 1, 01.12.2026)."""
        self._guard()
        flow = CrossCut(
            self.motion, self.cal, self.settings, self._material(), self.runner.run_service_job,
            now=self._now,
        )
        return self._start_flow(flow, flow.start)

    def cal_cross_ready(self) -> dict:
        """Offset cross: first "Cutter mounted", then "Material is in place" (like cal_z_confirm)."""
        self._guard()
        flow = self._current(CrossCut)
        return self._step_result(flow, flow.confirm())

    def cal_cross_confirm(self, confirmed_safety) -> dict:
        """Starts the cross job; waits for acceptance, therefore without the lock of the session."""
        self._guard()
        flow = self._current(CrossCut)
        step = flow.confirm_cut(confirmed_safety is True)
        return self._step_result(flow, step)

    def cal_offset_start(self) -> dict:
        """Measure the offset at the offset cross (part 2, 01.12.2026). Always allowed, the cross may be from earlier."""
        self._guard()
        flow = OffsetMeasure(self.motion, self.cal)
        return self._start_flow(flow, flow.start)

    def cal_offset_confirm_removed(self) -> dict:
        self._guard()
        flow = self._current(OffsetMeasure)
        return self._step_result(flow, flow.confirm_removed())

    def cal_offset_unlock_z(self) -> None:
        """Second confirmation that the cutter is removed."""
        self._guard()
        self._current(OffsetMeasure).unlock_low_z()

    def cal_offset_finish(self) -> dict:
        self._guard()
        flow = self._current(OffsetMeasure)
        return self._step_result(flow, flow.finish())

    def cal_offset_set(self, x, y) -> None:
        self._guard()
        set_knife_offset(self.motion, self.cal, (_number(x), _number(y)))

    # Camera (spec 14)

    def camera_open(self) -> dict:
        """A new MjpegServer per opening; a running one is reused."""
        with self._lock:
            server, url = self._camera, self._camera_url
        if server is not None and server.running:
            return {"url": url}
        self.camera_close()
        try:
            source = self._camera_factory(self.settings)
        except CameraError as exc:
            log.warning("camera not opened: %s: %s", type(exc).__name__, exc)
            raise
        server = MjpegServer(source)
        url = server.start()
        with self._lock:
            self._camera, self._camera_url = server, url
        return {"url": url}

    def camera_close(self) -> None:
        with self._lock:
            server, self._camera, self._camera_url = self._camera, None, None
        if server is not None:
            server.stop()

    # Remote control (spec section 3)

    def bind_api(self, api) -> None:
        """The bridge through which the server of the remote control executes commands (set by Api.__init__)."""
        self._api = api

    def remote_start(self) -> dict:
        """Switches the remote control on, with a new key. If it is already running, everything stays.

        Switching on only with a connection to the printer. If the connection drops later, the
        remote control stays on, the phone shows the printer state.
        """
        with self._remote_lock:
            # After shutdown() no server may start that nobody stops.
            if self._stopping.is_set():
                raise SessionError("error.internal")
            if self._remote is None:
                if self._api is None:
                    raise SessionError("error.internal")
                if not self.link.connected:
                    raise SessionError("remote.needs_printer")
                server = RemoteServer(self._api, self, RemoteAccess(self._remote_clock), port=self._remote_port)
                try:
                    server.start()
                except OSError:
                    log.warning("remote control: port %d is in use", self._remote_port)
                    raise SessionError("remote.port_busy") from None
                self._remote = server
        self.publish("remote.changed", {})
        return self.remote_status()

    def remote_stop(self) -> None:
        with self._remote_lock:
            server, self._remote = self._remote, None
        if server is not None:
            server.stop()
            self.publish("remote.changed", {})

    def remote_disconnect(self) -> None:
        """Disconnects the phone on the PC: its next command gets 410."""
        server = self._remote
        if server is not None:
            server.access.disconnect()
            self.publish("remote.changed", {})

    def remote_status(self, address: str | None = None) -> dict:
        addresses = local_addresses(self.settings.printer.host)
        chosen = address if address in addresses else addresses[0]
        server = self._remote
        platform = platform_name()
        port = server.port if server is not None else self._remote_port
        status = {"on": server is not None, "addresses": addresses, "address": chosen,
                  "url": "", "qr": "", "connected_since": None,
                  # Help when the phone does not reach the PC: firewall commands for the user, never run
                  "help": {"platform": platform, "port": port,
                           "commands": firewall_commands(platform, port, chosen)}}
        if server is None:
            return status
        url = f"http://{chosen}:{server.port}/r/{server.access.key}/"
        status["url"], status["qr"] = url, qr_svg(url)
        since = server.access.connected_since
        if since is not None:
            # Convert the monotonic time of the slot into wall clock time
            elapsed = max(0.0, self._remote_clock() - since)
            status["connected_since"] = (self._now() - timedelta(seconds=elapsed)).isoformat(timespec="seconds")
        return status
