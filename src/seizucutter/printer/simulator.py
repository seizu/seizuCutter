"""Simulated printer with the same interface as BambuPrinter (spec 13.3).

Time only runs via tick(). Subscribers are called synchronously. The simulator
distinguishes the actual state of the printer from the state the client knows:
during a disconnect a job keeps running, the reports are lost, `status`
keeps the old state until reports arrive again.
"""
import ftplib
import math
from collections.abc import Callable, Sequence
from dataclasses import replace

from seizucutter.printer.ftps import UploadError
from seizucutter.printer.interface import PrinterConnectError, notify_subscribers
from seizucutter.printer.status import FULL_REPORT_KEYS, PrinterStatus, merge_report

JOB_SECONDS = 10
# Homing: seconds until the 1 (running) and until the 0 (finished)
SIM_HOME_SIGNAL_S = 2
SIM_HOME_SECONDS = 6
# home_flag without the bits 0 to 2 (axes X, Y, Z homed)
_HOME_FLAG_BASE = 275857691 & ~7
REPORT_FIELDS = ("gcode_state", "mc_percent", "mc_remaining_time", "subtask_name", "print_type", "hms",
                 "sdcard", "mc_print_sub_stage", "home_flag")
_EPS = 1e-6


class SimulatedPrinter:
    """PrinterLink without hardware. A job runs JOB_SECONDS simulation seconds."""

    def __init__(self):
        self.gcode_lines: list[str] = []
        self.commands: list[str] = []
        self.files: dict[str, bytes] = {}
        # Test helpers
        self.fail_next_start = False
        self.delay_status_reply = False
        # Homing behaviour: "normal", "none" (no signal), "stuck" (stays at 1),
        # "missing_z" (0 arrives, bit 2 missing)
        self.home_signals = "normal"
        # > 0: FINISH after stop() only this many simulation seconds after the stop()
        self.stop_delay = 0.0
        self._printer = PrinterStatus(gcode_state="IDLE", sdcard=True)
        self._status = PrinterStatus(gcode_state="IDLE", sdcard=True)
        self._subscribers: list[Callable[[PrinterStatus], None]] = []
        self._connected = False
        self._reachable = True
        self._job_elapsed: float | None = None
        # Simulation time (in job seconds) at which a delayed stop() yields FINISH
        self._stop_at: float | None = None
        self._status_reply_pending = False
        # Homing clock, independent of the job, only runs via tick()
        self._home_elapsed: float | None = None

    # PrinterLink

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def status(self) -> PrinterStatus:
        return self._status

    def on_status(self, cb: Callable[[PrinterStatus], None]) -> None:
        self._subscribers.append(cb)

    def connect(self) -> None:
        """Like BambuPrinter: an existing connection is closed first (message False, then True)."""
        self._set_connected(False)
        if not self._reachable:
            raise PrinterConnectError("printer.connect_failed")
        self._set_connected(True)

    def close(self) -> None:
        self._set_connected(False)

    def gcode_line(self, lines: Sequence[str]) -> None:
        self._command("gcode_line")
        self.gcode_lines.extend(lines)
        if any(line.lstrip().upper().startswith("G28") for line in lines):
            self._home_elapsed = 0.0

    def request_status(self) -> None:
        self._command("pushall")
        if self.delay_status_reply:
            self._status_reply_pending = True
        else:
            self._send_full_report()

    def start_project(self, file_name: str) -> None:
        self._command("project_file")
        if self.fail_next_start:
            self.fail_next_start = False
            return
        if self._printer.gcode_state == "RUNNING" or self._is_hanging():
            # Running job or a loaded job hanging: project_file is not accepted.
            return
        self._start_job(file_name)

    def stop(self) -> None:
        self._command("stop")
        if self._printer.gcode_state != "RUNNING" or self._stop_at is not None:
            return
        if self.stop_delay > 0:
            self._stop_at = self._job_elapsed + self.stop_delay
        else:
            self._end_job_stopped()

    def upload(self, name: str, data: bytes) -> None:
        if not self._reachable:
            raise UploadError(f"upload of {name} failed: simulated no connection")
        self.files[name] = bytes(data)

    def list_files(self) -> list[str]:
        self._require_reachable()
        return list(self.files)

    def delete_file(self, name: str) -> None:
        self._require_reachable()
        if name not in self.files:
            raise ftplib.error_perm("550 file not found")
        del self.files[name]

    # Simulation time

    def tick(self, seconds: float) -> None:
        """Lets the simulation time run. During RUNNING a report arrives every full second."""
        if self._status_reply_pending:
            self._status_reply_pending = False
            self._send_full_report()
        self._tick_home(seconds)
        if self._job_elapsed is None:
            return
        end = self._job_elapsed + seconds
        while self._job_elapsed is not None:
            next_second = math.floor(self._job_elapsed + _EPS) + 1
            if self._stop_at is not None and self._stop_at <= min(next_second, end) + _EPS:
                self._job_elapsed = self._stop_at
                self._end_job_stopped()
                return
            if next_second > end + _EPS:
                self._job_elapsed = end
                return
            self._job_elapsed = float(next_second)
            self._job_second()

    def _tick_home(self, seconds: float) -> None:
        """Replays homing: the 1 after SIM_HOME_SIGNAL_S, the 0 after SIM_HOME_SECONDS."""
        if self._home_elapsed is None:
            return
        before = self._home_elapsed
        self._home_elapsed = before + seconds
        if self.home_signals == "none":
            self._home_elapsed = None
            return
        if before < SIM_HOME_SIGNAL_S <= self._home_elapsed:
            self._emit(mc_print_sub_stage=1, home_flag=_HOME_FLAG_BASE)
        if before < SIM_HOME_SECONDS <= self._home_elapsed:
            self._home_elapsed = None
            if self.home_signals != "stuck":
                bits = 3 if self.home_signals == "missing_z" else 7
                self._emit(mc_print_sub_stage=0, home_flag=_HOME_FLAG_BASE | bits)

    def _job_second(self) -> None:
        if self._stop_at is not None:
            # The printer halts after stop(), but keeps reporting every second.
            self._emit(gcode_state="RUNNING", mc_percent=self._printer.percent)
            return
        percent = round(self._job_elapsed * 100 / JOB_SECONDS)
        if percent >= 100:
            self._job_elapsed = None
            self._emit(gcode_state="FINISH", mc_percent=100, mc_remaining_time=0)
        else:
            rest = math.ceil((JOB_SECONDS - self._job_elapsed) / 60 - _EPS)
            self._emit(gcode_state="RUNNING", mc_percent=percent, mc_remaining_time=rest)

    # Test helpers

    def drop_connection(self) -> None:
        """Cuts the connection. connect() fails until restore_connection()."""
        self._reachable = False
        self._set_connected(False)

    def restore_connection(self) -> None:
        """Network is back. Connecting happens only with connect()."""
        self._reachable = True

    def restart_printer(self) -> None:
        """Power cycle: IDLE, no job, empty subtask_name, connection cut."""
        self._job_elapsed = None
        self._stop_at = None
        self._set_connected(False)
        # After switching on the reference is missing (P1S, 29.11.2026).
        self._printer = PrinterStatus(gcode_state="IDLE", sdcard=self._printer.sdcard, home_flag=_HOME_FLAG_BASE)

    def idle_timeout(self) -> None:
        """Idle for about 20 minutes: the printer switches off its motors, the bits X, Y, Z drop."""
        self._emit(home_flag=_HOME_FLAG_BASE)

    def set_homed(self) -> None:
        """Bits X, Y, Z set as after homing, without G28 (test helper)."""
        self._emit(home_flag=_HOME_FLAG_BASE | 7)

    def hang_loaded_job(self) -> None:
        """Loaded job that was not started: IDLE with print_type local."""
        self._job_elapsed = None
        self._stop_at = None
        self._emit(gcode_state="IDLE", mc_percent=0, print_type="local")

    def stop_at_display(self) -> None:
        """Stop on the printer display: FINISH below 100, same subtask_name, no MQTT stop."""
        if self._printer.gcode_state != "RUNNING":
            raise RuntimeError("no running job")
        self._end_job_stopped()

    def fail_job(self) -> None:
        self._job_elapsed = None
        self._stop_at = None
        self._emit(gcode_state="FAILED")

    def set_running(self, name: str) -> None:
        """Sets a running job with this subtask_name, without project_file."""
        self._start_job(name)

    def send_partial_report(self, **fields) -> None:
        """Partial report with exactly these fields (keys as in the Bambu report, e.g. mc_percent).

        The report also changes the state of the simulated printer. gcode_state other than
        RUNNING ends a running job for good, later tick() calls do not continue it.
        """
        unknown = set(fields) - set(REPORT_FIELDS)
        if unknown:
            raise ValueError(f"unknown report fields: {sorted(unknown)}, allowed: {REPORT_FIELDS}")
        if all(key in fields for key in FULL_REPORT_KEYS):
            raise ValueError(f"a partial report does not contain all of {FULL_REPORT_KEYS}")
        if fields.get("gcode_state", "RUNNING") != "RUNNING":
            self._job_elapsed = None
            self._stop_at = None
        self._emit(**fields)

    # internal

    def _start_job(self, name: str) -> None:
        self._job_elapsed = 0.0
        self._stop_at = None
        # Like the P1S (01.12.2026): the first report still carries the progress of the last job.
        self._emit(gcode_state="RUNNING", mc_percent=self._printer.percent, subtask_name=name, print_type="local")

    def _end_job_stopped(self) -> None:
        self._job_elapsed = None
        self._stop_at = None
        self._emit(gcode_state="FINISH", mc_percent=self._printer.percent)

    def _is_hanging(self) -> bool:
        return self._printer.gcode_state == "IDLE" and self._printer.print_type == "local"

    def _command(self, name: str) -> None:
        if not self._connected:
            raise PrinterConnectError("printer.not_connected")
        self.commands.append(name)

    def _require_reachable(self) -> None:
        if not self._reachable:
            raise ConnectionError("simulated: no connection")

    def _emit(self, **fields) -> None:
        """The printer changes its state and sends a report with these fields."""
        self._deliver({"print": fields})

    def _send_full_report(self) -> None:
        p = self._printer
        fields = {
            "gcode_state": p.gcode_state, "mc_percent": p.percent, "subtask_name": p.subtask_name,
            "print_type": p.print_type, "hms": list(p.hms), "sdcard": p.sdcard,
        }
        if p.remaining_min is not None:
            fields["mc_remaining_time"] = p.remaining_min
        if p.sub_stage is not None:
            fields["mc_print_sub_stage"] = p.sub_stage
        if p.home_flag is not None:
            fields["home_flag"] = p.home_flag
        self._deliver({"print": fields})

    def _deliver(self, report: dict) -> None:
        self._printer = merge_report(self._printer, report)
        if self._connected:
            self._status = merge_report(self._status, report)
            notify_subscribers(self._subscribers, self._status)

    def _set_connected(self, connected: bool) -> None:
        if connected == self._connected:
            return
        self._connected = connected
        if not connected:
            self._status_reply_pending = False
        self._status = replace(self._status, full_report=False)
        notify_subscribers(self._subscribers, self._status)
