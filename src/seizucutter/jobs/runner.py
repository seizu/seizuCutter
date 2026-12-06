"""Job flow, emergency stop, dead man, connection monitoring and cleanup (spec 13.1, 15.1 to 15.4).

The runner keeps the monitored job in memory (`active_job`). All decisions
are based on this value, `state.json` is only written along for own jobs and
read only in `on_connect`. A foreign SEIZUCUT_ job taken over at start
carries the flag "reference not proven" and is never recorded in `state.json`.

With the real printer status reports come from the paho thread, stop() and start()
from the UI. An RLock protects the state. Waiting (sleep), reconnecting
(connect), deleting files (FTPS) and reporting events (emit) never happen under the
lock: under the lock events and delete jobs are only collected, they are executed
after releasing it (_flush). A receiver may thus start the next
job right away.

Connection monitoring (report_timeout, reconnect) applies from sending
project_file, not only from RUNNING (final review I1): from the printer's view the
job is already running then. It does not apply during the upload (R54). In the acceptance phase (project_file
sent, RUNNING not yet seen) start() waits at most accept_timeout; during
a disconnect and until the judgement afterwards the period does not run, it starts again afterwards.
If it expires while connected, the runner sends stop once and remembers the
job as abandoned: as long as the printer still reports it (PREPARE, RUNNING and any other
state except a final state), movements stay locked (job_active). If it starts after
all (RUNNING with this name), the runner sends stop at once, sets the position unknown
and sends the follow-up M104 S0 after the final state.

When SeizuCutter shuts down (shutdown), start() leaves the acceptance phase without cleanup
(RunnerShutdownError): the record in state_<id>.json and the files on the SD card stay, the
next start judges the job as after "Quit, job keeps running" (spec 15.2).

An emergency stop before acceptance (R55) stays as the flag "stop before acceptance",
without expiry: if project_file has not been sent yet, start() does not start the job
(JobStoppedBeforeStartError, job.aborted). If it has been sent already, the runner sends
stop again as soon as RUNNING is reported.

The follow-up M104 S0 only goes to a printer in a final state, never into a
running foreign print.

There is deliberately no pause and no resume (spec 13.1), not even when closing.
"""
import logging
import threading
import time
from collections.abc import Callable
from typing import Literal

from seizucutter.config.calibration import Calibration
from seizucutter.config.materials import MaterialProfile
from seizucutter.config.settings import AppSettings
from seizucutter.config.store import ConfigDamagedError, read_json, update_json
from seizucutter.gcode.generator import ToolPath
from seizucutter.gcode.package3mf import build_3mf
from seizucutter.jobs.motion import MotionController
from seizucutter.jobs.pipeline import JobArtifact
from seizucutter.machine.limits import maintenance_height
from seizucutter.machine.profile import MachineProfile
from seizucutter.machine.zsafety import SpringExceededError, check_spring
from seizucutter.printer.interface import PrinterLink
from seizucutter.printer.status import PrinterStatus, home_flag_complete, home_flag_known

log = logging.getLogger(__name__)

JOB_PREFIX = "SEIZUCUT_"
JOB_SUFFIX = ".gcode.3mf"
HEATER_OFF = "M104 S0"
# A job has ended if it was RUNNING before and one of these states follows.
END_STATES = ("FINISH", "FAILED", "IDLE")
POLL_SECONDS = 0.1

Verdict = Literal["running", "finished", "stopped", "lost"]


class NotConnectedError(Exception):
    """No connection to the printer, nothing was sent."""

    key = "job.not_connected"


class NoJobError(Exception):
    """No running job, nothing was sent."""

    key = "job.no_job"


class JobNotAcceptedError(Exception):
    """The printer did not start the job within the period (spec 13.1)."""

    key = "job.not_accepted"


class RunnerShutdownError(Exception):
    """SeizuCutter is shutting down while start() waits for acceptance. Nothing cleaned up."""

    key = "job.app_closing"


class JobStoppedBeforeStartError(JobNotAcceptedError):
    """Emergency stop before sending project_file: the job was not started (R55).

    Subclass of JobNotAcceptedError so that callers that only catch that one keep
    working. The event job.aborted has already been reported then.
    """

    key = "job.stopped_before_start"


def judge(st: PrinterStatus, active_job: str) -> Verdict:
    """Reference rule (spec 15.3) for the recorded or monitored job.

    Same subtask_name in FINISH: "finished" at 100, otherwise "stopped". FAILED, IDLE,
    empty or different subtask_name: "lost". Any other state with the same
    subtask_name (RUNNING, also PAUSE or PREPARE) counts as running: the printer still has
    the job loaded, so it was not restarted.
    """
    if not st.subtask_name or st.subtask_name != active_job:
        return "lost"
    if st.gcode_state == "FINISH":
        return "finished" if st.percent >= 100 else "stopped"
    if st.gcode_state in ("FAILED", "IDLE"):
        return "lost"
    return "running"


def job_cache_files(file_name: str) -> tuple[str, str]:
    """Cache files the printer creates for a job."""
    stem = file_name.removesuffix(JOB_SUFFIX)
    return (f"/cache/{stem}_plate_1.gcode", f"/cache/1_{stem}.gcode.bbl")


class JobRunner:
    """Starts, monitors and ends jobs on the printer."""

    def __init__(
        self,
        link: PrinterLink,
        motion: MotionController,
        settings: Callable[[], AppSettings],
        profile: MachineProfile,
        emit: Callable[[str, dict], None],
        clock: Callable[[], float] = time.monotonic,
        accept_timeout: float = 30.0,
        report_timeout: float | None = None,
        reconnect_interval: float = 5.0,
        abort_wait: float = 10.0,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._link = link
        self._motion = motion
        self._settings = settings
        self._profile = profile
        self._emit = emit
        self._clock = clock
        self._accept_timeout = accept_timeout
        # Without a value the limit of the machine profile applies.
        self._report_timeout = profile.report_timeout if report_timeout is None else report_timeout
        self._reconnect_interval = reconnect_interval
        self._abort_wait = abort_wait
        self._sleep = sleep
        self._lock = threading.RLock()
        self._job: str | None = None
        self._service = False
        self._unverified = False            # flag "reference not proven"
        self._own_stop_at: float | None = None   # flag "own stop" with time
        self._was_running = False
        self._seen_running: str | None = None    # job for which RUNNING was reported
        self._stop_before_accept = False    # emergency stop before acceptance, does not expire (R55)
        self._project_sent: str | None = None   # job for which project_file was sent
        self._abandoned: str | None = None      # job not accepted whose late start gets stopped
        self._abandoned_service = False
        self._abandoned_hold = False        # movements locked as long as the printer reports it
        self._abandoned_stopped = False     # stop sent after a late start, follow-up pending
        self._shutdown = False              # SeizuCutter is shutting down
        self._accept_since = 0.0            # start of the acceptance period, renewed after each judgement
        self._last_report = clock()
        self._lost = False
        self._awaiting = False              # awaiting_judgement
        self._reconnected = False           # connect() succeeded, first complete report pending
        self._pending: PrinterStatus | None = None
        self._next_connect = 0.0
        self._requested_at = 0.0            # last status request after reconnecting
        # Collected under the lock, executed after releasing it: ("emit", name, payload)
        # or ("delete", file name, None).
        self._outbox: list[tuple[str, str, dict | None]] = []
        link.on_status(self.on_status)

    # State for the UI

    def set_profile(self, profile: MachineProfile) -> None:
        """Machine profile with new hard limits from the settings (01.12.2026), not during a job."""
        self._profile = profile

    @property
    def active_job(self) -> str | None:
        with self._lock:
            return self._job

    @property
    def connection_lost(self) -> bool:
        with self._lock:
            return self._lost

    @property
    def stop_enabled(self) -> bool:
        with self._lock:
            return self._job is not None and not self._lost and self._link.connected

    @property
    def reference_unverified(self) -> bool:
        with self._lock:
            return self._unverified

    # Checks before the job (spec 15.4)

    def preflight(
        self, art: JobArtifact, cal: Calibration, material: MaterialProfile, cutter_confirmed: bool
    ) -> list[str]:
        keys = self._printer_checks()
        if not cutter_confirmed:
            keys.append("job.cutter_not_confirmed")
        if cal.z_contact is None:
            keys.append("job.no_z_calibration")
        try:
            check_spring(material.preload, material.passes, material.z_step_per_pass, self._settings())
        except SpringExceededError:
            keys.append("material.spring_exceeded")
        if art.violations:
            keys.append("job.violations")
        return keys

    def _printer_checks(self) -> list[str]:
        """Printer, profile and reference. Without a connection the status is stale and does not count."""
        keys = []
        if not self._link.connected:
            keys.append("job.not_connected")
        else:
            st = self._link.status
            if st.gcode_state not in END_STATES or self.active_job is not None:
                keys.append("job.not_idle")
            elif st.gcode_state == "IDLE" and st.print_type == "local":
                keys.append("job.loaded_job_blocking")
            if st.hms:
                keys.append("job.hms_errors")
            if not st.sdcard:
                keys.append("job.no_sdcard")
        if self._profile.hardware_test_pending and not self._motion.simulated:
            keys.append("machine.hardware_test_pending")
        if not self._motion.homed:
            keys.append("job.no_reference")
        if self._motion.homing:
            keys.append("motion.homing")
        return keys

    # Job start

    def start(self, art: JobArtifact) -> None:
        self._start(art, service=False)

    def run_service_job(self, file_name: str, gcode: str) -> None:
        """Service job (cross of the offset measurement), same path as start without preview.

        Cutter confirmation, spring travel and limits are checked by the procedure in task 18 itself,
        as is the Z calibration (the runner knows no Calibration).
        """
        keys = self._printer_checks()
        if keys:
            raise ValueError(keys[0])
        art = JobArtifact(file_name, build_3mf(gcode), gcode, ToolPath([], []), 0.0, [])
        self._start(art, service=True)

    def _start(self, art: JobArtifact, service: bool) -> None:
        name = art.file_name
        if art.violations or not art.data:
            raise ValueError("job.violations")
        with self._lock:
            if self._job is not None:
                raise ValueError("job.not_idle")
            # Before upload and start_project (R33): the simulator reports RUNNING already within the call.
            self._begin_monitoring(name, service=service, unverified=False, running=False)
        try:
            update_json(self._motion.state_file, active_job=name)
            self._motion.set_job_active(True)
            self._link.upload(name, art.data)
            with self._lock:
                if self._job != name:
                    raise JobNotAcceptedError(name)   # finished in the meantime: send nothing
                if self._stop_before_accept:
                    raise JobStoppedBeforeStartError(name)   # emergency stop during the upload
                # Before sending: from here on the watchdog applies (I1). If sending fails,
                # _abandon_start cleans up.
                self._project_sent = name
                # The upload time counts neither as time without a report nor towards the acceptance period.
                self._last_report = self._accept_since = self._clock()
            self._link.start_project(name)
            self._await_acceptance(name)
        except RunnerShutdownError:
            raise   # no cleanup: the job stays recorded (spec 15.2)
        except BaseException as exc:
            self._abandon_start(name, stopped=isinstance(exc, JobStoppedBeforeStartError))
            raise

    def _await_acceptance(self, name: str) -> None:
        """Waits for RUNNING. During a disconnect and until the judgement afterwards the period does not run.

        If the job ends in the meantime (judgement after reconnecting), it has already been cleaned up
        and reported: JobNotAcceptedError without further cleanup. If the period expires while
        connected: stop once, then JobNotAcceptedError.
        """
        while True:
            with self._lock:
                if self._seen_running == name:
                    return
                if self._job != name:
                    raise JobNotAcceptedError(name)
                if self._shutdown:
                    raise RunnerShutdownError(name)
                expired = (not (self._lost or self._awaiting)
                           and self._clock() - self._accept_since >= self._accept_timeout)
            if expired:
                self._stop_quietly("stop after the acceptance period expired not sent")
                raise JobNotAcceptedError(name)
            self._sleep(POLL_SECONDS)

    def _abandon_start(self, name: str, stopped: bool) -> None:
        """Not accepted or error on start: reset everything, ignore errors during cleanup.

        If the job has already ended elsewhere (judgement after reconnecting), it was cleaned up
        there; then nothing happens here. stopped: emergency stop before project_file, then
        also report job.aborted. If project_file was sent, the job is remembered as
        abandoned; if the printer still reports it (no final state), movements stay locked.
        """
        with self._lock:
            if self._job == name:
                service = self._service
                sent = self._project_sent == name
                self._clear_job()
                hold = False
                if sent:
                    st = self._link.status
                    hold = st.subtask_name == name and st.gcode_state not in END_STATES
                    self._abandon(name, service, hold)
                if stopped:
                    self._defer_emit("job.aborted", {"service": service})
                if not hold:
                    try:
                        self._motion.set_job_active(False)
                    except Exception:
                        log.warning("set_job_active(False) failed", exc_info=True)
                self._delete_job_files(name)
        self._flush()

    # Emergency stop and dead man

    def stop(self) -> None:
        """Emergency stop (spec 15.1): direct stop, never pause. The return move follows from on_status."""
        with self._lock:
            if self._job is None:
                raise NoJobError()
            if self._lost or not self._link.connected:
                raise NotConnectedError()
            unverified = self._unverified
            stamp = self._clock()
            self._own_stop_at = stamp   # before link.stop() (R32)
            if self._seen_running != self._job:
                # Before acceptance stop has no effect on an idle printer. Also stays set
                # if sending fails: the user does not want this job.
                self._stop_before_accept = True
        try:
            self._link.stop()
        except BaseException:
            with self._lock:
                if self._own_stop_at == stamp:
                    self._own_stop_at = None
            raise
        if unverified:
            with self._lock:
                self._defer_emit("job.reference_unverified", {})
            self._flush()

    def shutdown(self) -> None:
        """When SeizuCutter shuts down: start() stops waiting, no command to the printer."""
        with self._lock:
            self._shutdown = True

    def abort_for_shutdown(self) -> None:
        """Dead man stage 1, "Cancel job and quit": stop, then wait up to abort_wait for the end."""
        with self._lock:
            job = self._job
        self.stop()
        deadline = self._clock() + self._abort_wait
        while True:
            with self._lock:
                if self._job != job:
                    return
            if self._clock() >= deadline:
                return
            self._sleep(POLL_SECONDS)

    # Status reports

    def on_status(self, st: PrinterStatus) -> None:
        try:
            self._on_status(st)
        finally:
            self._flush()

    def _on_status(self, st: PrinterStatus) -> None:
        with self._lock:
            self._last_report = self._clock()
            if self._awaiting:
                # Until check_connection has judged, only the first complete
                # report after the successful connect() counts; everything else is not judged.
                if self._reconnected and st.full_report and self._pending is None:
                    self._pending = st
                return
            job = self._job
            if job is None:
                self._track_abandoned(st)
                return
            if st.gcode_state == "RUNNING":
                self._was_running = True
                self._seen_running = job
                if self._stop_before_accept:
                    self._stop_before_accept = False
                    self._own_stop_at = self._clock()
                    self._outbox.append(("stop", "", None))
                self._defer_emit("job.progress", {"percent": st.percent, "remaining_min": st.remaining_min})
            elif self._was_running and st.gcode_state in END_STATES:
                self._end_monitored(st, job)

    def _abandon(self, name: str | None, service: bool, hold: bool) -> None:
        """Remembers a job that was not accepted whose late start gets stopped (FIX 1)."""
        self._abandoned = name
        self._abandoned_service = service
        self._abandoned_hold = hold
        self._abandoned_stopped = False

    def _track_abandoned(self, st: PrinterStatus) -> None:
        """Reports without a monitored job about the abandoned job (re-review of the final fix).

        If the printer reports it in any state except a final state, movements are
        locked (job_active). RUNNING: stop once, position unknown (the reference stays,
        the printer was not restarted), no return move. Final state after this stop:
        follow-up M104 S0 (spec 13.1), afterwards the job is forgotten. Another job name or none
        only lifts the lock.
        """
        name = self._abandoned
        if name is None:
            return
        if st.subtask_name != name:
            if self._abandoned_stopped:
                self._abandoned = None   # another print: no follow-up into it
            self._release_abandoned_hold()
            return
        if st.gcode_state in END_STATES:
            if self._abandoned_stopped:
                self._heater_off()
                self._abandoned = None
                self._abandoned_stopped = False
            self._release_abandoned_hold()
            return
        if not self._abandoned_hold:
            self._abandoned_hold = True
            self._motion.set_job_active(True)
        if st.gcode_state == "RUNNING" and not self._abandoned_stopped:
            self._abandoned_stopped = True
            self._outbox.append(("stop", "", None))
            self._motion.mark_unknown(keep_reference=True)
            self._defer_emit("job.aborted", {"service": self._abandoned_service})

    def _release_abandoned_hold(self) -> None:
        if self._abandoned_hold:
            self._abandoned_hold = False
            self._motion.set_job_active(False)

    def _end_monitored(self, st: PrinterStatus, job: str) -> None:
        """Job end under running monitoring."""
        verdict = judge(st, job)
        self._end_on_printer(job)
        if self._unverified or verdict == "lost":
            self._motion.mark_unknown()
        elif verdict == "finished":
            self._assume_park()
        elif self._own_stop_fresh():
            self._recover()
        else:
            self._motion.mark_unknown(keep_reference=True)
        self._finish("job.finished" if verdict == "finished" else "job.aborted")

    def _own_stop_fresh(self) -> bool:
        at = self._own_stop_at
        return at is not None and self._clock() - at <= self._abort_wait

    def _assume_park(self) -> None:
        maint = maintenance_height(self._settings().maintenance_z, self._profile)
        px, py = self._profile.job_end_xy
        try:
            self._motion.assume_position((px, py, maint))
        except Exception:
            log.warning("park position cannot be taken, position unknown", exc_info=True)
            self._motion.mark_unknown()

    def _recover(self) -> None:
        """Free the knife and park. Position unknown first: if the move fails, it stays that way."""
        self._motion.mark_unknown(keep_reference=True)
        try:
            self._motion.recover_after_stop()
        except Exception:
            log.warning("free the knife and park after the emergency stop failed", exc_info=True)

    # Connection monitoring (spec 13.1)

    def check_connection(self) -> None:
        """Called every second by the timer of the session."""
        try:
            self._check_connection()
        finally:
            self._flush()

    def _check_connection(self) -> None:
        with self._lock:
            now = self._clock()
            if self._own_stop_at is not None and now - self._own_stop_at > self._abort_wait:
                self._own_stop_at = None
            if self._job is None or self._job not in (self._seen_running, self._project_sent):
                return   # without a job or during the upload: no monitoring (R54, I1)
            if self._pending is not None:
                self._judge_after_reconnect()
                return
            if not self._lost and now - self._last_report < self._report_timeout:
                # Connected. If the complete answer is missing after reconnecting although
                # partial reports arrive: repeat pushall every report_timeout.
                if not self._reconnected or now - self._requested_at < self._report_timeout:
                    return
                self._requested_at = now
                reconnect = False
            else:
                if not self._lost:
                    self._lost = True
                    self._awaiting = True
                    self._reconnected = False
                    self._own_stop_at = None
                    self._next_connect = now
                    self._defer_emit("safety.connection_lost", {})
                if now < self._next_connect:
                    return
                self._next_connect = now + self._reconnect_interval
                reconnect = True
        if reconnect:
            self._flush()   # red banner before the first, possibly long connect()
            if not self._reconnect():
                return
        try:
            self._link.request_status()
        except Exception:
            log.info("pushall after reconnecting failed", exc_info=True)
        with self._lock:
            if self._job is not None and self._pending is not None:
                self._judge_after_reconnect()

    def _reconnect(self) -> bool:
        """connect() without the lock, the callbacks of the printer need it."""
        try:
            self._link.connect()
        except Exception:
            log.info("reconnecting failed", exc_info=True)
            return False
        with self._lock:
            if self._job is None or not self._lost:
                return False
            self._lost = False
            self._reconnected = True
            self._pending = None
            self._last_report = self._requested_at = self._clock()
            self._defer_emit("safety.connection_restored", {})
        return True

    def _judge_after_reconnect(self) -> None:
        """Judges the first complete report after reconnecting, exactly once."""
        st, self._pending = self._pending, None
        self._awaiting = False
        self._reconnected = False
        self._accept_since = self._clock()   # the acceptance period starts again (only effective in the acceptance phase)
        job = self._job
        verdict = judge(st, job)
        if verdict == "running":
            self._was_running = True
            if st.gcode_state == "RUNNING":
                self._seen_running = job   # PREPARE and the like stay acceptance phase
            return
        if verdict == "lost":
            if self._seen_running != job and self._project_sent == job:
                # not accepted yet: a late start gets stopped
                self._abandon(job, self._service, hold=False)
            if st.gcode_state in END_STATES:
                self._heater_off()   # never into a running foreign print
            self._delete_job_files(job)
            self._motion.set_job_active(False)
            self._motion.mark_unknown()
            self._finish("job.position_unknown")
            return
        self._end_on_printer(job)
        self._motion.mark_unknown(keep_reference=not self._unverified)
        self._finish("job.finished" if verdict == "finished" else "job.aborted")

    # Start of SeizuCutter (spec 15.3 "On connect")

    def on_connect(self, status: PrinterStatus | None = None) -> None:
        """After connecting on start, only once the complete answer to pushall is there.

        status: the remembered complete answer. Without a value link.status applies, which
        may already be incomplete again because of a later partial report.
        """
        if not self._link.connected:
            raise NotConnectedError()
        st = self._link.status if status is None else status
        if not st.full_report:
            raise ValueError("job.status_unknown")
        recorded = self._recorded_job()
        names = self._list_files()
        try:
            self._resume_and_adopt(st, recorded, names)
        finally:
            self._flush()

    def _resume_and_adopt(self, st: PrinterStatus, recorded: str | None, names: list[str]) -> None:
        with self._lock:
            live = st.subtask_name if st.subtask_name and st.gcode_state not in END_STATES else None
            self._sweep_files(names, keep=live)
            if recorded is not None:
                self._resume_recorded(st, recorded)
            if self._job is None and live is not None and live.startswith(JOB_PREFIX) and live != recorded:
                # Foreign SEIZUCUT_ job B: monitor, reference not proven, do not record.
                self._begin_monitoring(live, service=False, unverified=True, running=True)
                self._motion.mark_unknown()
                self._motion.set_job_active(True)
            elif recorded is None and live is None and home_flag_complete(st.home_flag):
                # No recorded and no running job, the printer reports X, Y and Z homed
                # (question 2, 29.11.2026): take over the reference and park.
                self._adopt_and_park()

    def _resume_recorded(self, st: PrinterStatus, job: str) -> None:
        verdict = judge(st, job)
        if verdict == "running":
            self._begin_monitoring(job, service=False, unverified=False, running=True)
            self._motion.restore_reference()
            self._motion.set_job_active(True)
            return
        if st.gcode_state in END_STATES:
            self._heater_off()   # never into a running foreign print
        self._delete_job_files(job)
        self._store_active(None)
        if verdict == "lost":
            self._motion.mark_unknown()
            self._defer_emit("job.position_unknown", {"service": False})
            return
        if home_flag_complete(st.home_flag):
            self._adopt_and_park()
        elif home_flag_known(st.home_flag):
            # The printer lost the reference since the job (idle, question 3, 29.11.2026).
            self._motion.mark_unknown()
        else:
            # If home_flag is missing in the report, the previous rule applies: take over the reference, do not park.
            self._motion.restore_reference()
        self._defer_emit("job.finished" if verdict == "finished" else "job.aborted", {"service": False})

    def _adopt_and_park(self) -> None:
        """Take over the reference from the printer and "Free the knife and park" at once (user decision 29.11.2026).

        Only with all three bits in home_flag. If the move fails (for example X1 with the hardware test pending),
        the position stays unknown and there is no message.
        """
        self._motion.adopt_reference()
        try:
            self._motion.recover_after_stop()
        except Exception:
            log.warning("parking after taking over the reference failed", exc_info=True)
            return
        self._defer_emit("motion.reference_adopted", {})

    def _recorded_job(self) -> str | None:
        data = read_json(self._motion.state_file, {})
        if not isinstance(data, dict):
            raise ConfigDamagedError(self._motion.state_file, "object expected")
        job = data.get("active_job")
        if job is not None and not isinstance(job, str):
            raise ConfigDamagedError(self._motion.state_file, f"invalid active_job: {job!r}")
        return job or None

    def _list_files(self) -> list[str]:
        try:
            return self._link.list_files()
        except Exception:
            log.warning("file list not readable, nothing cleaned up", exc_info=True)
            return []

    def _sweep_files(self, names: list[str], keep: str | None) -> None:
        """Deletes all SEIZUCUT_ files that do not belong to the running job, never foreign files."""
        kept = {keep, *job_cache_files(keep)} if keep else set()
        for name in names:
            base = name.rsplit("/", 1)[-1]
            if base.startswith(JOB_PREFIX) and base != keep and name not in kept:
                self._defer_delete(name)

    # shared helpers (under the lock)

    def _begin_monitoring(self, job: str, service: bool, unverified: bool, running: bool) -> None:
        self._job = job
        self._service = service
        self._unverified = unverified
        self._own_stop_at = None
        self._was_running = running
        self._seen_running = job if running else None
        self._stop_before_accept = False
        self._project_sent = None
        self._abandon(None, False, hold=False)   # job_active is set by the caller
        self._reset_watch()

    def _reset_watch(self) -> None:
        self._lost = False
        self._awaiting = False
        self._reconnected = False
        self._pending = None
        self._last_report = self._clock()

    def _end_on_printer(self, job: str) -> None:
        """Follow-up M104 S0 (spec 13.1), clean up files, lift the movement lock."""
        self._heater_off()
        self._delete_job_files(job)
        self._motion.set_job_active(False)

    def _finish(self, event: str) -> None:
        """Clear the job in memory (and for own jobs in state.json), then report.

        Clear first, then report: a receiver may start the next job right afterwards.
        """
        service = self._service
        self._clear_job()
        self._defer_emit(event, {"service": service})

    def _clear_job(self) -> None:
        stored = not self._unverified
        self._job = None
        self._service = False
        self._unverified = False
        self._own_stop_at = None
        self._was_running = False
        self._stop_before_accept = False
        self._project_sent = None
        self._reset_watch()
        if stored:
            self._store_active(None)

    def _store_active(self, job: str | None) -> None:
        try:
            update_json(self._motion.state_file, active_job=job)
        except Exception:
            log.warning("state.json not writable", exc_info=True)

    def _heater_off(self) -> None:
        if not self._link.connected:
            return
        try:
            self._link.gcode_line([HEATER_OFF])
        except Exception:
            log.warning("M104 S0 after job end not sent", exc_info=True)

    def _delete_job_files(self, job: str) -> None:
        for name in (job, *job_cache_files(job)):
            self._defer_delete(name)

    def _defer_emit(self, name: str, payload: dict) -> None:
        self._outbox.append(("emit", name, payload))

    def _defer_delete(self, name: str) -> None:
        self._outbox.append(("delete", name, None))

    def _flush(self) -> None:
        """Executes collected messages, stop and delete jobs in order, without the lock."""
        while True:
            with self._lock:
                if not self._outbox:
                    return
                kind, name, payload = self._outbox.pop(0)
            if kind == "emit":
                self._emit(name, payload)
            elif kind == "stop":
                self._stop_quietly("stop from the queue not sent")
            else:
                self._delete_quietly(name)

    def _stop_quietly(self, message: str) -> None:
        """stop without the lock, only log errors (repetition after an emergency stop before acceptance,
        expiry of the acceptance period, late start of an abandoned job)."""
        try:
            self._link.stop()
        except Exception:
            log.warning(message, exc_info=True)

    def _delete_quietly(self, name: str) -> None:
        try:
            self._link.delete_file(name)
        except Exception:
            log.debug("file %s not deleted", name, exc_info=True)
