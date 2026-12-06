"""Position tracking and jog in nozzle coordinates (spec 8).

Bambu does not report the head position reliably, so the
MotionController tracks it itself. After homing it only moves absolutely.
Every target is checked before sending: X/Y against hard and soft limits,
Z against the hard Z limit, the maintenance height as upper limit and the
minimum height (spec 7.3). The only relative move is "Free the knife" with an
invalid reference, limited in total by lift_budget.

With the real printer status messages come from the paho thread, jog calls
from the UI. An RLock therefore protects the whole state.

Loss of the reference while idle (hardware test home-flag-watch, 29.11.2026): the P1S
switches off its motors after about 20 minutes without movement and clears the bits X, Y
and Z in home_flag. If one of them drops after it was reported as set once since homing,
reference and position count as unknown. During homing and
during a job the bits are not evaluated for this.

Keeping awake (hardware test motor-hold, 29.11.2026): M84 S0 and M17 do not keep the motors of the P1S
on, a small movement however restarts the time until switch-off. For this the
MotionController remembers the time of the last movement sent (last_move_at), and
keep_awake_nudge moves X by 1 mm there and back without changing that time.
"""
import math
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Literal

from seizucutter.config.calibration import Calibration, calibration_file_for_model
from seizucutter.config.settings import AppSettings
from seizucutter.config.store import ConfigDamagedError, finite_number, read_json, update_json
from seizucutter.machine.limits import Violation, check_xy, check_z, effective_area, maintenance_height
from seizucutter.machine.profile import MachineProfile, SoftLimits
from seizucutter.machine.zsafety import NO_CUTTER_MIN_Z, calibration_min_z, min_z
from seizucutter.printer.interface import PrinterLink
from seizucutter.printer.status import PrinterStatus, home_flag_complete, home_flag_known

STATE_FILE = "state.json"
XY_FEED = 3000
Z_FEED = 600
DECIMALS = 3
KEEP_AWAKE_STEP = 1.0

Position = tuple[float, float, float]


class MotionError(Exception):
    """Base of the MotionController errors. `key` is the text key for the UI."""

    key = "motion.error"


class HardwareTestPendingError(MotionError):
    """The machine profile is not confirmed, no movement is allowed on the real printer."""

    key = "motion.hardware_test_pending"


class CutterNotRemovedError(MotionError):
    """Homing without the confirmation "Cutter removed"."""

    key = "motion.cutter_not_removed"


class NoCutterConfirmRequired(MotionError):
    """Target below the lower limit with cutter in the special state "Cutter removed".

    The move needs the second confirmation (unlock_low_z): if the cutter is mounted
    after all, it pushes the blade into the bed.
    """

    key = "offset.confirm_no_cutter"


class PositionUnknownError(MotionError):
    """Reference or position unknown, a new homing is needed."""

    key = "motion.position_unknown"


class JobActiveError(MotionError):
    """No movement is allowed during a job."""

    key = "motion.job_active"


class CalibrationActiveError(MotionError):
    """Only Z jog is allowed during the Z calibration."""

    key = "motion.calibration_active"


class HomingActiveError(MotionError):
    """Homing is still running, movements are only possible afterwards."""

    key = "motion.homing"


class LiftExhaustedError(MotionError):
    """Without a reference the remainder for relative freeing is used up."""

    key = "motion.lift_exhausted"


class LimitError(MotionError):
    """The target violates a limit and is not sent."""

    key = "motion.limit"

    def __init__(self, violation: Violation):
        super().__init__(f"target outside the limits: {violation}")
        self.violation = violation


def _r(value: float) -> float:
    """Round to the precision sent so that tracked and sent position are equal."""
    return round(float(value), DECIMALS)


def _finite(*values: float | None) -> None:
    """Non-finite targets (NaN, inf) would pass every limit check."""
    for value in values:
        if value is not None and not math.isfinite(value):
            raise ValueError("motion.invalid_target")


def home_travel_seconds(profile: MachineProfile, maint: float) -> int:
    """Estimated duration of the remaining move after G28: diagonal in XY plus Z, rounded up.

    Without a surcharge (until 29.11.2026 with 20 % and 3 s, i.e. 36 s on the P1S): on the P1S the bed
    stood still after about 26 s on 27.11.2026, so the 28 s leave about 2 s in reserve.
    """
    seconds = (math.hypot(profile.bed[0], profile.bed[1]) / XY_FEED + maint / Z_FEED) * 60
    return math.ceil(seconds)


def _c(value: float) -> str:
    return f"{value:.{DECIMALS}f}"


def _f(feed: float) -> str:
    return f"F{round(feed)}"


class MotionController:
    """Tracks the position in nozzle coordinates and sends checked movements."""

    def __init__(
        self,
        link: PrinterLink,
        profile: MachineProfile,
        settings: Callable[[], AppSettings],
        cal: Callable[[], Calibration],
        simulated: bool,
        now: Callable[[], datetime] = datetime.now,
        lift_budget: float | None = None,
        state_file: str = STATE_FILE,
        calibration_file: str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        """lift_budget: start value of the remainder instead of the value from state.json (damaged file, R59).

        It is not saved, only a change of the remainder writes state.json.
        """
        self.profile = profile
        self.state_file = state_file
        self.calibration_file = calibration_file or calibration_file_for_model(profile.model)
        self.simulated = simulated
        self._link = link
        self._settings = settings
        self._cal = cal
        self._now = now
        self._clock = clock
        self._lock = threading.RLock()
        self._position: Position | None = None
        self._homed = False
        self._homing = False
        self._job_active = False
        self._calibrating_z = False
        # Special state "Cutter removed": below min_z only after unlock_low_z, then down to NO_CUTTER_MIN_Z.
        self._cutter_removed = False
        self._low_z_unlocked = False
        # Procedure "Determine limits" (02.12.2026): only the hard limits apply when moving.
        self._limits_mode = False
        self._reference_time: datetime | None = None
        self._position_epoch = 0
        # home_flag: reported once with all three bits since homing, and loss while idle
        self._flag_seen_complete = False
        self._reference_lost_idle = False
        # Time (clock) of the last movement sent or of the last job change, None until then
        self._last_move_at: float | None = None
        with self._lock:
            self._lift_budget = self._load_lift_budget() if lift_budget is None else _r(lift_budget)
            self._maint()
        link.on_status(self._on_status)

    # State

    @property
    def position(self) -> Position | None:
        with self._lock:
            return self._position

    @property
    def homed(self) -> bool:
        with self._lock:
            return self._homed

    @property
    def homing(self) -> bool:
        """True from G28 until home_settled: homing is running, movements are locked."""
        with self._lock:
            return self._homing

    @property
    def job_active(self) -> bool:
        with self._lock:
            return self._job_active

    @property
    def calibrating_z(self) -> bool:
        with self._lock:
            return self._calibrating_z

    @property
    def limits_mode(self) -> bool:
        with self._lock:
            return self._limits_mode

    @property
    def cutter_removed(self) -> bool:
        with self._lock:
            return self._cutter_removed

    @property
    def low_z_unlocked(self) -> bool:
        with self._lock:
            return self._low_z_unlocked

    @property
    def position_epoch(self) -> int:
        """Counter that grows with every break of the position tracking.

        Grows on homing, mark_unknown, restore_reference and job start, not
        on moves. Procedures use it to detect that their position no longer applies.
        """
        with self._lock:
            return self._position_epoch

    @property
    def reference_time(self) -> datetime | None:
        with self._lock:
            return self._reference_time

    @property
    def reference_lost_idle(self) -> bool:
        """The printer discarded the reference while idle (until the next homing)."""
        with self._lock:
            return self._reference_lost_idle

    @property
    def last_move_at(self) -> float | None:
        """Time (clock) of the last movement of SeizuCutter. The keep-awake move does not count."""
        with self._lock:
            return self._last_move_at

    @property
    def lift_budget(self) -> float:
        with self._lock:
            self._maint()
            return self._lift_budget

    @property
    def lift_available(self) -> bool:
        with self._lock:
            return self._homed or self.lift_budget > 0

    # Movements

    def home(self, cutter_removed: bool) -> None:
        """Homing in one go: home_start, home_finish, home_settled (for tests and tools)."""
        with self._lock:
            self.home_start(cutter_removed)
            try:
                self.home_finish()
            except Exception:
                # If the remaining move fails, the reference counts as unknown and the lock ends.
                self.mark_unknown()
                raise
            self.home_settled()

    def home_start(self, cutter_removed: bool) -> None:
        """Sends only G28 and locks movements until home_settled is called (spec 9.1)."""
        with self._lock:
            self._check_may_move()
            if not cutter_removed:
                raise CutterNotRemovedError("homing only after the confirmation 'Cutter removed'")
            # G28 is allowed here: the cutter is removed, the nozzle probes by itself.
            self._position_epoch += 1
            self._link.gcode_line(list(self.profile.home_sequence))
            self._moved()
            self._homing = True
            self._homed = False
            self._position = None
            self._flag_seen_complete = False
            self._reference_lost_idle = False
            self.end_calibration_modes()

    def home_finish(self) -> int:
        """Head to the bed centre and bed to maintenance height. Returns the estimated travel time in seconds."""
        with self._lock:
            if not self._homing:
                raise PositionUnknownError("remaining move only during homing")
            maint = self._maint()
            cx, cy = _r(self.profile.bed[0] / 2), _r(self.profile.bed[1] / 2)
            self._link.gcode_line([
                "G90",
                "G21",
                f"G1 X{_c(cx)} Y{_c(cy)} {_f(XY_FEED)}",
                f"G1 Z{_c(maint)} {_f(Z_FEED)}",
            ])
            self._moved()
            self._homed = True
            self._position = (cx, cy, maint)
            self._reference_time = self._now()
            self._set_lift_budget(self._budget_cap(maint))
            return home_travel_seconds(self.profile, maint)

    def home_settled(self) -> None:
        """Homing has finished, movements are allowed again."""
        with self._lock:
            self._homing = False
            # If the printer already reported the bits during homing, that counts as seen.
            self._flag_seen_complete = self._flag_seen_complete or home_flag_complete(self._link.status.home_flag)

    def move_to(
        self,
        x: float | None = None,
        y: float | None = None,
        z: float | None = None,
        feed: float = XY_FEED,
    ) -> None:
        """Absolute move, missing axes stay at the current position."""
        with self._lock:
            self._check_may_move()
            self._move(x, y, z, feed)

    def jog(self, axis: Literal["x", "y", "z"], delta: float) -> None:
        """Jog step, sent internally as an absolute target position."""
        with self._lock:
            self._check_may_move()
            if axis not in ("x", "y", "z"):
                raise ValueError(f"unknown axis: {axis!r}")
            _finite(delta)
            x, y, z = self._require_position()
            if axis != "z" and self._calibrating_z:
                raise CalibrationActiveError("only Z jog allowed during the Z calibration")
            if axis == "x":
                self._move(x + delta, y, z, XY_FEED)
            elif axis == "y":
                self._move(x, y + delta, z, XY_FEED)
            else:
                self._move(x, y, z + delta, Z_FEED)

    def lift(self, dz: float = 10.0) -> None:
        """Free the knife (spec 8), never above the maintenance height."""
        with self._lock:
            self._check_may_move()
            _finite(dz)
            if _r(dz) <= 0:
                raise ValueError(f"dz must be greater than 0: {dz}")
            maint = self._maint()
            # Moves upwards do not check a minimum height, targets lie at most at maint.
            if self._position is not None:
                x, y, z = self._position
                if z >= maint:
                    return
                target = _r(min(z + dz, maint))
                self._link.gcode_line(["G90", f"G1 Z{_c(target)} {_f(Z_FEED)}"])
                self._moved()
                self._position = (x, y, target)
            elif self._homed:
                self._link.gcode_line(["G90", f"G1 Z{_c(maint)} {_f(Z_FEED)}"])
                self._moved()
            else:
                if self._lift_budget <= 0:
                    raise LiftExhaustedError("without a reference no further freeing of the knife is possible")
                budget = self._lift_budget
                step = _r(min(dz, budget))
                # Save the reduced remainder first, then send: a crash in between
                # never leaves too large a remainder in state.json.
                self._set_lift_budget(budget - step)
                try:
                    self._link.gcode_line(["G91", f"G1 Z{_c(step)} {_f(Z_FEED)}", "G90"])
                except BaseException:
                    self._set_lift_budget(budget)
                    raise
                self._moved()

    def goto_maintenance(self) -> None:
        """Bed to maintenance height, the head stays where it is."""
        with self._lock:
            self._check_may_move()
            self._move(None, None, self._maint(), Z_FEED)

    def recover_after_stop(self) -> None:
        """Free the knife and park (spec 15.1): absolute, no relative step."""
        with self._lock:
            self._check_may_move()
            if not self._homed:
                raise PositionUnknownError("free the knife and park requires a valid reference")
            maint = self._maint()
            px, py = _r(self.profile.park_xy[0]), _r(self.profile.park_xy[1])
            violation = check_xy(px, py, self.profile, self._soft())
            if violation is not None:
                raise LimitError(violation)
            self._link.gcode_line([
                "G90",
                f"G1 Z{_c(maint)} {_f(Z_FEED)}",
                f"G1 X{_c(px)} Y{_c(py)} {_f(XY_FEED)}",
            ])
            self._moved()
            # The moves have been sent: the position is known even if M104 S0 fails.
            self._position = (px, py, maint)
            self.end_calibration_modes()
            self._link.gcode_line(["M104 S0"])

    def keep_awake_target(self) -> float | None:
        """X target of the keep-awake move or None if it is not allowed right now.

        Allowed only with a valid reference and a known position, without job, homing,
        Z calibration and "Cutter removed", with the bed at least at maintenance height.
        First X +1 mm, at the right limit X -1 mm.
        """
        with self._lock:
            try:
                self._check_may_move()
            except MotionError:
                return None
            if not self._homed or self._position is None or self._calibrating_z or self._cutter_removed:
                return None
            x, y, z = self._position
            if z < self._maint():
                return None
            soft = self._soft()
            for target in (_r(x + KEEP_AWAKE_STEP), _r(x - KEEP_AWAKE_STEP)):
                if check_xy(target, y, self.profile, soft) is None:
                    return target
            return None

    def keep_awake_nudge(self) -> bool:
        """Keep-awake move: X by 1 mm there and back, absolute. Changes neither the position nor last_move_at.

        Returns False if the move is not allowed right now (keep_awake_target).
        """
        with self._lock:
            target = self.keep_awake_target()
            if target is None:
                return False
            x = self._position[0]
            self._link.gcode_line(["G90", f"G1 X{_c(target)} {_f(XY_FEED)}", f"G1 X{_c(x)} {_f(XY_FEED)}"])
            return True

    # State changes without sending

    def assume_position(self, pos: Position) -> None:
        """Position after a regular job end (the last moves of the job are absolute)."""
        with self._lock:
            if not self._homed:
                raise PositionUnknownError("position can only be taken with a valid reference")
            self._position = (_r(pos[0]), _r(pos[1]), _r(pos[2]))

    def restore_reference(self) -> None:
        """Reference valid, position unknown (E11 cases, spec 15.3)."""
        with self._lock:
            self._position_epoch += 1
            self._homing = False
            self._homed = True
            self._position = None
            self._reference_lost_idle = False
            self._flag_seen_complete = home_flag_complete(self._link.status.home_flag)
            self.end_calibration_modes()
            self._set_lift_budget(self._budget_cap(self._maint()))

    def adopt_reference(self) -> None:
        """Take over the reference from the printer (bits X, Y, Z set in home_flag), position unknown.

        Like restore_reference, and the reference also counts as new (reference_time): since the last
        Z calibration the cutter may have been removed for a 3D print, so an older
        Z calibration counts as outdated (addendum 29.11.2026).
        """
        with self._lock:
            self.restore_reference()
            self._reference_time = self._now()

    def mark_unknown(self, keep_reference: bool = False) -> None:
        with self._lock:
            self._position_epoch += 1
            self._homing = False
            self._position = None
            self.end_calibration_modes()
            if not keep_reference:
                self._homed = False

    def set_job_active(self, active: bool) -> None:
        with self._lock:
            self._job_active = active
            # A job moves the printer until its end: start and end count as movement.
            self._moved()
            if active:
                self._position_epoch += 1
                self.end_calibration_modes()

    def set_calibrating_z(self, on: bool) -> None:
        """Z calibration on or off. On ends "Cutter removed", the modes are mutually exclusive."""
        with self._lock:
            self._calibrating_z = on
            if on:
                self._cutter_removed = False
                self._low_z_unlocked = False

    def set_cutter_removed(self, on: bool) -> None:
        """Special state "Cutter removed" on or off. The second confirmation always expires.

        On ends the Z calibration, the modes are mutually exclusive.
        """
        with self._lock:
            self._cutter_removed = on
            self._low_z_unlocked = False
            if on:
                self._calibrating_z = False

    def unlock_low_z(self) -> None:
        """Second confirmation: allow moves below min_z down to NO_CUTTER_MIN_Z."""
        with self._lock:
            if not self._cutter_removed:
                raise CutterNotRemovedError("low moves only in the state 'Cutter removed'")
            self._low_z_unlocked = True

    def set_limits_mode(self, on: bool) -> None:
        """Procedure "Determine limits" on or off: only the hard limits apply when moving."""
        with self._lock:
            self._limits_mode = on

    def end_calibration_modes(self) -> None:
        """End Z calibration, "Cutter removed" and "Determine limits", the lower limit with cutter applies again."""
        with self._lock:
            self._calibrating_z = False
            self._cutter_removed = False
            self._low_z_unlocked = False
            self._limits_mode = False

    def _soft(self) -> SoftLimits:
        """Soft limits for the move check; in the procedure "Determine limits" the hard limits."""
        if self._limits_mode:
            h = self.profile.hard
            return SoftLimits(h.x_min, h.y_min, h.x_max, h.y_max)
        return self._cal().soft

    # internal

    def _on_status(self, status: PrinterStatus) -> None:
        """Connection lost outside a job: the printer may have been restarted.

        Also the loss of the reference while idle via home_flag (top of the file).
        """
        with self._lock:
            if not self._link.connected and not self._job_active:
                self.mark_unknown()
                return
            self._watch_home_flag(status.home_flag)

    def _watch_home_flag(self, home_flag: object) -> None:
        if self._homing or self._job_active or not self._homed or not home_flag_known(home_flag):
            return
        if home_flag_complete(home_flag):
            self._flag_seen_complete = True
            return
        if not self._flag_seen_complete:
            return   # old bits from before homing
        # lift_budget stays: since homing it is bed_travel_max - maintenance height, so the knife
        # can still be freed by that much after the loss.
        self.mark_unknown()
        self._reference_lost_idle = True

    def _check_may_move(self) -> None:
        if self._homing:
            raise HomingActiveError("homing is still running")
        if self._job_active:
            raise JobActiveError("no movement allowed during a job")
        if self.profile.hardware_test_pending and not self.simulated:
            raise HardwareTestPendingError(f"hardware test pending for {self.profile.model}")

    def _require_position(self) -> Position:
        if not self._homed or self._position is None:
            raise PositionUnknownError("reference or position unknown")
        return self._position

    def _move(self, x: float | None, y: float | None, z: float | None, feed: float) -> None:
        _finite(x, y, z)
        cx, cy, cz = self._require_position()
        tx = cx if x is None else _r(x)
        ty = cy if y is None else _r(y)
        tz = cz if z is None else _r(z)
        if self._calibrating_z and (tx != cx or ty != cy):
            raise CalibrationActiveError("only Z jog allowed during the Z calibration")
        if feed <= 0:
            raise ValueError(f"feed rate must be greater than 0: {feed}")
        if self._cutter_removed and not self._low_z_unlocked:
            cutter_floor = min_z(self._settings(), self._cal().z_contact)
            if NO_CUTTER_MIN_Z <= tz < cutter_floor:
                raise NoCutterConfirmRequired("move below the lower limit with cutter needs the confirmation")
        violation = check_xy(tx, ty, self.profile, self._soft())
        if violation is not None and tz >= cz and self._toward_area(cx, cy, tx, ty):
            # The head is already outside (for example after "Take as left limit"):
            # Z upwards (bed lower) and steps back into the field are allowed (30.11.2026).
            violation = None
        violation = violation or self._z_violation(tz)
        if violation is not None:
            raise LimitError(violation)
        self._link.gcode_line(["G90", f"G1 X{_c(tx)} Y{_c(ty)} Z{_c(tz)} {_f(feed)}"])
        self._moved()
        self._position = (tx, ty, tz)

    def _moved(self) -> None:
        self._last_move_at = self._clock()

    def _toward_area(self, cx: float, cy: float, tx: float, ty: float) -> bool:
        """Target not further outside the field than the current position, per axis.

        True without an X/Y change or if one axis moves closer to the field and none further out.
        A move along the limit (same distance, different position) does not count.
        """
        x_min, y_min, x_max, y_max = effective_area(self.profile, self._soft())

        def outside(v: float, lo: float, hi: float) -> float:
            return max(lo - v, v - hi, 0.0)

        now = (outside(cx, x_min, x_max), outside(cy, y_min, y_max))
        then = (outside(tx, x_min, x_max), outside(ty, y_min, y_max))
        if (tx, ty) == (cx, cy):
            return True
        if any(b > a for a, b in zip(now, then)):
            return False
        # Every axis that moves must move closer to the field.
        moved = [(a, b) for a, b, c, t in zip(now, then, (cx, cy), (tx, ty)) if c != t]
        return all(b < a for a, b in moved)

    def _z_violation(self, z: float) -> Violation | None:
        """Absolute Z target against the hard Z limit, maintenance height and minimum height."""
        violation = check_z(z, self.profile)
        if violation is not None:
            return violation
        if z > self._maint():
            return Violation(x=None, y=None, z=z, reason="z_max")
        settings = self._settings()
        z_contact = self._cal().z_contact
        if self._cutter_removed and self._low_z_unlocked:
            floor = NO_CUTTER_MIN_Z
        elif self._calibrating_z:
            floor = calibration_min_z(settings)
        else:
            floor = min_z(settings, z_contact)
        if z < floor:
            return Violation(x=None, y=None, z=z, reason="z_min")
        return None

    def _maint(self) -> float:
        """Maintenance height. Keeps lift_budget below bed_travel_max - maintenance height.

        If the maintenance height is raised, the bed can stand higher afterwards, so the remainder
        shrinks at once and permanently. When it is lowered the remainder does not grow, only
        a new reference resets it.
        """
        maint = maintenance_height(self._settings().maintenance_z, self.profile)
        cap = self._budget_cap(maint)
        if self._lift_budget > cap:
            self._set_lift_budget(cap)
        return maint

    def _budget_cap(self, maint: float) -> float:
        return max(0.0, _r(self.profile.bed_travel_max - maint))

    def _set_lift_budget(self, value: float) -> None:
        value = max(0.0, _r(value))
        if value != self._lift_budget:
            # File first: if writing fails, the memory stays unchanged as well.
            update_json(self.state_file, lift_budget=value)
            self._lift_budget = value

    def _load_lift_budget(self) -> float:
        data = read_json(self.state_file, {})
        if not isinstance(data, dict):
            raise ConfigDamagedError(self.state_file, "object expected")
        value = data.get("lift_budget")
        if value is None:
            maint = maintenance_height(self._settings().maintenance_z, self.profile)
            return self._budget_cap(maint)
        if not finite_number(value) or value < 0:
            raise ConfigDamagedError(self.state_file, f"invalid lift_budget: {value!r}")
        return _r(value)
