"""Calibration procedures (spec 9): homing assistant, determine limits, Z calibration, X/Y offset.

After each step every procedure returns a CalStep with the text key for
the UI and the allowed buttons. All points a procedure receives from outside
are knife coordinates. Movement only happens via the MotionController, i.e.
always in nozzle coordinates and checked. Before every manual action of the user
the bed is at maintenance height.

Moves to a point never go diagonally into the material: when going down,
XY moves first at the current height, then Z. When going up, Z moves first.

Saving is always done with save_calibration(motion.calibration_file, cal). The
Calibration object passed in is only changed after saving succeeded,
in place, so that the MotionController sees the new values.
"""
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

import seizucutter
from seizucutter.config.calibration import Calibration, save_calibration
from seizucutter.config.materials import MaterialProfile
from seizucutter.config.settings import AppSettings
from seizucutter.gcode.generator import CutSettings, ToolPath, generate_gcode
from seizucutter.gcode.package3mf import job_file_name
from seizucutter.gcode.safety import assert_safe, check_moves
from seizucutter.geometry.dragknife import compensate
from seizucutter.geometry.model import Point
from seizucutter.jobs.motion import (
    DECIMALS,
    Z_FEED,
    JobActiveError,
    MotionController,
    PositionUnknownError,
)
from seizucutter.machine.limits import check_xy, clamp_soft, maintenance_height, soft_from_jog
from seizucutter.machine.offset import to_nozzle
from seizucutter.machine.profile import SoftLimits
from seizucutter.machine.zsafety import (
    APPROACH_ABOVE_CONTACT,
    approach_z,
    check_spring,
    min_z,
    travel_z,
)
from seizucutter.printer.status import PrinterStatus, home_flag_complete

log = logging.getLogger(__name__)

CROSS_HALF = 2.5   # cross lines 5 mm long, P in the middle

# Homing (spec release after homing, 3.1 to 3.3), seconds from sending G28
HOME_SIGNAL_START_S = 10   # mc_print_sub_stage = 1 must have been reported by then
HOME_MAX_S = 240           # after that the homing counts as too long
HOME_FALLBACK_S = 150      # waiting time without signals


class CalibrationStateError(Exception):
    """Step does not match the state of the procedure. `key` is the text key."""

    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


@dataclass(frozen=True)
class CalStep:
    """Next step for the UI: text key, buttons, optional warning."""

    key: str
    actions: tuple[str, ...]
    warning: str | None = None
    remaining: int | None = None   # remaining seconds of a countdown
    locked: bool = False           # Cancel is locked


def _check_no_job(motion: MotionController) -> None:
    if motion.job_active:
        raise JobActiveError("no calibration allowed during a job")


def _store(motion: MotionController, cal: Calibration, **changes) -> None:
    """Saves the changes and only then applies them to cal."""
    save_calibration(motion.calibration_file, replace(cal, **changes))
    for name, value in changes.items():
        setattr(cal, name, value)


def _travel_to(motion: MotionController, nozzle: Point, z: float) -> None:
    """Moves the nozzle to nozzle and the bed to z, never diagonally into the material."""
    position = motion.position
    if position is None:
        raise PositionUnknownError("reference or position unknown")
    if z > position[2]:
        motion.move_to(z=z, feed=Z_FEED)
        motion.move_to(x=nozzle[0], y=nozzle[1])
    else:
        motion.move_to(x=nozzle[0], y=nozzle[1])
        motion.move_to(z=z, feed=Z_FEED)


def _finite_point(point: Point) -> Point:
    """Point from outside as a pair of numbers; NaN or inf would pass every limit check."""
    x, y = float(point[0]), float(point[1])
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ValueError("cal.invalid_point")
    return (x, y)


def _bed_center(motion: MotionController) -> Point:
    return (motion.profile.bed[0] / 2, motion.profile.bed[1] / 2)


def goto_knife_center(motion: MotionController, cal: Calibration) -> bool:
    """Moves the nozzle so that the knife tip is above the bed centre (current height).

    If the target lies outside the hard or soft limits, there is no move
    and the return value is False.
    """
    nx, ny = to_nozzle(_bed_center(motion), cal.knife_offset)
    if check_xy(nx, ny, motion.profile, cal.soft) is not None:
        return False
    motion.move_to(x=nx, y=ny)
    return True


class HomingAssistant:
    """Homing assistant (spec 9.1 and addendum release after homing).

    Finishing is only possible once the printer stands still. For that the assistant waits
    for the signals mc_print_sub_stage and home_flag, falling back to fixed
    waiting times. on_report and on_tick never raise an exception. The user mounts the
    cutter again only in the Z calibration (user decision 30.11.2026).

    No lock of its own: the caller serializes all calls (status callback and tick
    run on the worker of the session).
    """

    def __init__(
        self,
        motion: MotionController,
        status: Callable[[], PrinterStatus],
        connected: Callable[[], bool],
        clock: Callable[[], float] = time.monotonic,
    ):
        self._motion = motion
        self._status = status
        self._connected = connected
        self._clock = clock
        self._state: Literal[
            "idle", "remove", "running", "travel", "wait_signal", "confirm_still"
        ] = "idle"
        self._t0 = 0.0
        self._end = 0.0
        self._base = 0
        self._seen_start = False
        self._slow = False   # 3.3: remaining move after 240 s or an incomplete report, then confirm_still
        self._last: CalStep | None = None

    @property
    def locked(self) -> bool:
        """True while homing is running and cancelling is locked."""
        return self._state in ("running", "travel", "wait_signal")

    def start(self) -> CalStep:
        _check_no_job(self._motion)
        if self._state in ("running", "travel", "wait_signal", "confirm_still"):
            raise CalibrationStateError("cal.homing_running")
        # Starting another procedure ends the Z calibration (spec 9.2).
        self._motion.end_calibration_modes()
        self._state = "idle"
        if self._motion.position is not None:
            self._motion.goto_maintenance()
        self._state = "remove"
        return self._step(CalStep("home.remove_cutter", ("confirm",)))

    def confirm_removed(self) -> CalStep:
        _check_no_job(self._motion)
        if self._state != "remove":
            raise CalibrationStateError("cal.not_active")
        self._motion.home_start(True)
        self._t0 = self._clock()
        # Reports before sending do not count, not even an old value 1.
        self._base = self._status().sub_stage_reports
        self._seen_start = False
        self._slow = False
        self._state = "running"
        return self._step(CalStep("home.running", (), locked=True))

    def on_report(self, status: PrinterStatus) -> CalStep | None:
        """Status report of the printer. Returns a step only on a change."""
        if self._state != "running":
            return None
        if status.sub_stage_reports <= self._base:
            return None
        self._base = status.sub_stage_reports
        if status.sub_stage == 1:
            self._seen_start = True
            return None
        if status.sub_stage == 0 and self._seen_start:
            return self._changed(self._after_signals(home_flag_complete(status.home_flag), self._clock()))
        return None

    def on_tick(self) -> CalStep | None:
        """Tick (about every second). Returns a step only on a change."""
        # A short dropout has already ended the lock in the motion control.
        # In confirm_still the lock still applies, so it is checked there as well.
        waiting = self.locked or self._state == "confirm_still"
        if waiting and (not self._connected() or not self._motion.homing):
            return self._step(self._connection_lost())
        now = self._clock()
        if self._state == "running":
            if not self._seen_start and now - self._t0 >= HOME_SIGNAL_START_S:
                return self._changed(self._after_fallback(now))
            if self._seen_start and now - self._t0 >= HOME_MAX_S:
                return self._changed(self._after_signals(False, now))
        elif self._state == "travel":
            if now >= self._end:
                if self._slow:
                    self._state = "confirm_still"
                    return self._changed(CalStep("home.confirm_still", ("confirm",), warning="home.slow"))
                self._motion.home_settled()
                self._state = "idle"
                return self._changed(CalStep("home.done", ("done",)))
            return self._changed(self._travel_step(now))
        elif self._state == "wait_signal":
            if now >= self._end:
                self._state = "confirm_still"
                return self._changed(CalStep("home.confirm_still", ("confirm",)))
            return self._changed(CalStep("home.wait_signal", (), remaining=self._remaining(now), locked=True))
        return None

    def confirm_still(self) -> CalStep:
        _check_no_job(self._motion)
        if self._state != "confirm_still":
            raise CalibrationStateError("cal.not_active")
        self._motion.home_settled()
        self._state = "idle"
        return self._step(CalStep("home.done", ("done",)))

    def cancel(self) -> None:
        # In locked states this only resets the state, the session rejects the cancel there.
        _check_no_job(self._motion)
        if self._state == "confirm_still":
            # The remaining move has been sent, the lock still applies: reference unknown, lock off.
            self._motion.mark_unknown()
        self._state = "idle"

    def _remaining(self, now: float) -> int:
        return max(0, math.ceil(self._end - now))

    def _step(self, step: CalStep) -> CalStep:
        self._last = step
        return step

    def _changed(self, step: CalStep) -> CalStep | None:
        """The step only if it differs from the one reported last."""
        if step == self._last:
            return None
        return self._step(step)

    def _send_rest(self) -> int | None:
        """Sends the remaining move. If that fails, there is no travel time and None is returned."""
        try:
            return self._motion.home_finish()
        except Exception:
            log.warning("remaining move after homing failed", exc_info=True)
            return None

    def _after_signals(self, complete: bool, now: float) -> CalStep:
        """End of homing reported (complete) or 240 s / missing bits (incomplete)."""
        travel = self._send_rest()
        if travel is None:
            return self._connection_lost()
        # Even if incomplete, wait for the remaining travel time first (3.3), then confirm_still with a hint.
        self._slow = not complete
        self._end = now + travel
        self._state = "travel"
        return self._travel_step(now)

    def _travel_step(self, now: float) -> CalStep:
        warning = "home.slow" if self._slow else None
        return CalStep("home.travel", (), warning=warning, remaining=self._remaining(now), locked=True)

    def _after_fallback(self, now: float) -> CalStep:
        """No signal within 10 s: remaining move at once, then wait until 150 s."""
        if self._send_rest() is None:
            return self._connection_lost()
        self._end = self._t0 + HOME_FALLBACK_S
        self._state = "wait_signal"
        return CalStep("home.wait_signal", (), remaining=self._remaining(now), locked=True)

    def _connection_lost(self) -> CalStep:
        """Position and reference count as unknown, the lock ends (mark_unknown is idempotent)."""
        self._state = "idle"
        self._motion.mark_unknown()
        return CalStep("home.connection_lost", ("done",))


class LimitsCalibration:
    """Determine limits (addendum 02.12.2026): soft limits from two corners that were approached.

    Start: bed to maintenance height, then the user moves the nozzle with "Move" to the front left
    corner and applies it, then the back right one. While the procedure runs, only the hard limits
    apply when moving (MotionController.set_limits_mode). The bed may move up meanwhile. Left
    and front lie margin further inside the field than the corner, right and back margin before it.
    Saving happens only with the second corner; on "Cancel" the old limits stay. At the end
    and on cancel the bed moves to maintenance height and then the nozzle to the bed centre.

    States: idle, front_left, back_right.
    """

    def __init__(self, motion: MotionController, cal: Calibration, margin: float):
        self._motion = motion
        self._cal = cal
        self._margin = margin
        self._state: Literal["idle", "front_left", "back_right"] = "idle"
        self._front_left: Point | None = None
        self._epoch: int | None = None

    def start(self) -> CalStep:
        _check_no_job(self._motion)
        if self._motion.position is None:
            raise PositionUnknownError("reference or position unknown")
        self._motion.end_calibration_modes()
        self._state = "idle"
        self._motion.goto_maintenance()
        self._motion.set_limits_mode(True)
        self._epoch = self._motion.position_epoch
        self._state = "front_left"
        return CalStep("limits.front_left", ("finish",))

    def take(self) -> CalStep:
        """Take the current nozzle position as a corner, save after the second corner."""
        _check_no_job(self._motion)
        position = self._motion.position
        if (
            self._state not in ("front_left", "back_right")
            or position is None
            or self._motion.position_epoch != self._epoch
            or not self._motion.limits_mode
        ):
            raise CalibrationStateError("cal.not_active")
        if self._state == "front_left":
            self._front_left = (
                soft_from_jog("left", position[0], self._margin),
                soft_from_jog("front", position[1], self._margin),
            )
            self._state = "back_right"
            return CalStep("limits.back_right", ("finish",))
        left, front = self._front_left
        soft = clamp_soft(SoftLimits(
            left=left,
            front=front,
            right=position[0] - self._margin,
            back=position[1] - self._margin,
        ), self._motion.profile)
        # Corners swapped or too close together: no usable area, the step stays open.
        if soft.left >= soft.right or soft.front >= soft.back:
            raise ValueError("limits.invalid")
        _store(self._motion, self._cal, soft=soft)
        self._state = "idle"
        self._leave()
        return CalStep("limits.done", ("done",))

    def cancel(self) -> None:
        _check_no_job(self._motion)
        moved = self._state != "idle"
        self._state = "idle"
        if moved:
            self._leave()

    def _leave(self) -> None:
        """Mode off, bed to maintenance height, nozzle to the bed centre (answer 7a, 02.12.2026)."""
        self._motion.set_limits_mode(False)
        if self._motion.position is None or self._motion.position_epoch != self._epoch:
            return
        self._motion.goto_maintenance()
        cx, cy = _bed_center(self._motion)
        self._motion.move_to(x=cx, y=cy)


class ZCalibration:
    """Z calibration on the material (spec 9.2), point in knife coordinates.

    The first step is "Cutter mounted" (addendum 30.11.2026), homing no longer asks for it.
    confirm first confirms the cutter, then the material.
    """

    def __init__(
        self,
        motion: MotionController,
        cal: Calibration,
        settings: AppSettings,
        point: Point,
        now: Callable[[], datetime] = datetime.now,
    ):
        self._motion = motion
        self._cal = cal
        self._settings = settings
        self._point = _finite_point(point)
        self._now = now
        self._state: Literal["idle", "mount", "place", "jog"] = "idle"

    def start(self) -> CalStep:
        _check_no_job(self._motion)
        self._motion.end_calibration_modes()
        self._state = "idle"
        self._motion.goto_maintenance()
        self._state = "mount"
        return CalStep("z.mount_cutter", ("confirm",))

    def confirm(self) -> CalStep:
        _check_no_job(self._motion)
        if self._state == "mount":
            self._state = "place"
            return CalStep("z.place_material", ("confirm",))
        if self._state != "place":
            raise CalibrationStateError("cal.not_active")
        nozzle = to_nozzle(self._point, self._cal.knife_offset)
        # Never approach to a fixed value, but via z_contact or knife_below_nozzle.
        _travel_to(self._motion, nozzle, approach_z(self._settings, self._cal.z_contact))
        self._motion.set_calibrating_z(True)
        self._state = "jog"
        return CalStep("z.jog_to_contact", ("finish",))

    def finish(self) -> CalStep:
        _check_no_job(self._motion)
        position = self._motion.position
        if self._state != "jog" or not self._motion.calibrating_z or position is None:
            raise CalibrationStateError("cal.not_active")
        z_contact = position[2]
        _store(
            self._motion,
            self._cal,
            z_contact=z_contact,
            z_contact_xy=self._point,
            z_contact_time=self._now(),
        )
        self._motion.set_calibrating_z(False)
        self._state = "idle"
        self._motion.goto_maintenance()
        goto_knife_center(self._motion, self._cal)
        warning = None
        if z_contact < self._settings.knife_below_nozzle - self._settings.spring_reserve:
            warning = "z.contact_implausible"
        return CalStep("z.done", ("done",), warning=warning)

    def cancel(self) -> None:
        _check_no_job(self._motion)
        self._motion.set_calibrating_z(False)
        active = self._state != "idle"
        self._state = "idle"
        if active and self._motion.position is not None:
            self._motion.goto_maintenance()


def discard_z_calibration(motion: MotionController, cal: Calibration) -> None:
    """Discard the Z calibration, afterwards rule (a) from spec 9.3 applies again."""
    _check_no_job(motion)
    _store(motion, cal, z_contact=None, z_contact_xy=None, z_contact_time=None)


class CrossCut:
    """Part 1 of the offset measurement: cut the offset cross (spec 9.4, addendum 01.12.2026).

    The cross is always made with the nozzle exactly above the bed centre P, the old offset does
    not count. After the cut the head stands on the bed centre like after every job, the cutter
    stays mounted. Part 2 (OffsetMeasure) can measure as often as needed afterwards.

    Like the Z calibration the procedure starts at maintenance height with "Cutter mounted" and
    "Material is in place" (addendum 01.12.2026), followed only by the safety notice.

    States: idle, mount (mount the cutter), place (place the material), confirm (confirm the
    cross), cutting (cross job running).
    """

    def __init__(
        self,
        motion: MotionController,
        cal: Calibration,
        settings: AppSettings,
        material: MaterialProfile,
        run_job: Callable[[str, str], None],
        now: Callable[[], datetime] = datetime.now,
    ):
        if cal.z_contact is None:
            raise ValueError("cal.no_z_calibration")
        self._motion = motion
        self._cal = cal
        self._settings = settings
        self._material = material
        self._run_job = run_job
        self._now = now
        self._p = cross_point(motion)
        self._state: Literal["idle", "mount", "place", "confirm", "cutting"] = "idle"

    def start(self) -> CalStep:
        _check_no_job(self._motion)
        self._motion.end_calibration_modes()
        self._state = "idle"
        self._motion.goto_maintenance()
        self._state = "mount"
        return CalStep("cross.mount_cutter", ("confirm",))

    def confirm(self) -> CalStep:
        """Confirms the cutter first, then the material."""
        _check_no_job(self._motion)
        if self._state == "mount":
            self._state = "place"
            return CalStep("cross.place_material", ("confirm",))
        if self._state != "place":
            raise CalibrationStateError("cal.not_active")
        self._state = "confirm"
        return CalStep("cross.confirm_cut", ("confirm",))

    def confirm_cut(self, confirmed_safety: bool) -> CalStep:
        _check_no_job(self._motion)
        if self._state != "confirm":
            raise CalibrationStateError("cal.not_active")
        if not confirmed_safety:
            raise ValueError("job.confirm_required")
        z_contact = self._cal.z_contact
        if z_contact is None:
            raise ValueError("cal.no_z_calibration")
        material = replace(self._material, passes=1)
        check_spring(material.preload, material.passes, material.z_step_per_pass, self._settings)
        px, py = self._p
        offset, corner = material.drag_offset, material.corner_angle_deg
        line_x = compensate([(px - CROSS_HALF, py), (px + CROSS_HALF, py)], offset, corner)
        line_y = compensate([(px, py - CROSS_HALF), (px, py + CROSS_HALF)], offset, corner)
        profile = self._motion.profile
        maint = maintenance_height(self._settings.maintenance_z, profile)
        now = self._now()
        header = {
            "version": seizucutter.__version__,
            "material": material.name,
            "created": now.isoformat(timespec="seconds"),
            "purpose": "offset",
        }
        # P is already a nozzle position: create the cross without offset.
        gcode = generate_gcode(
            ToolPath([], [line_x, line_y]),
            material,
            z_contact,
            travel_z(z_contact, self._settings.travel_lift),
            profile,
            CutSettings(maint, (0.0, 0.0)),
            header,
        )
        assert_safe(gcode)
        if check_moves(gcode, profile, self._cal.soft, min_z(self._settings, z_contact), maint):
            raise ValueError("cal.cross_outside")
        # Set the state first: a job end that is reported while run_job is still running
        # is not lost this way. If run_job fails, "confirm" applies again.
        self._state = "cutting"
        try:
            self._run_job(job_file_name(now), gcode)
        except BaseException:
            self._state = "confirm"
            raise
        return CalStep("cross.cutting", ())

    def on_job_finished(self) -> CalStep:
        """After a regular job end, called only after set_job_active(False). No move of its own."""
        if self._state != "cutting":
            raise CalibrationStateError("cal.not_active")
        self._state = "idle"
        return CalStep("cross.done", ("done",))

    def on_job_aborted(self) -> CalStep:
        """Job cancelled: the procedure ends without moving anything itself."""
        self._state = "idle"
        return CalStep("cross.aborted", ("done",))

    def cancel(self) -> None:
        _check_no_job(self._motion)
        self._state = "idle"


class OffsetMeasure:
    """Part 2 of the offset measurement: move the nozzle above the cross centre (spec 9.4, addendum 01.12.2026).

    Requires a cross cut with CrossCut, the nozzle was above the bed centre P at that time.
    The head moves at maintenance height above P, the user removes the cutter and marks the
    cross centre. Without the cutter the bed may move up to just below the nozzle after the second
    confirmation (special state "Cutter removed"), the nozzle is moved exactly above the point. "Done"
    saves nozzle minus P as offset, the bed moves to maintenance height. The user mounts the
    cutter again afterwards, the Z calibration, the offset cross and the job start ask
    for it, there is no message of its own (01.12.2026).

    States: idle, remove (remove the cutter), jog (move the nozzle above the point).
    """

    def __init__(self, motion: MotionController, cal: Calibration):
        if cal.z_contact is None:
            raise ValueError("cal.no_z_calibration")
        self._motion = motion
        self._cal = cal
        self._p = cross_point(motion)
        self._state: Literal["idle", "remove", "jog"] = "idle"
        self._epoch: int | None = None

    def start(self) -> CalStep:
        _check_no_job(self._motion)
        self._motion.end_calibration_modes()
        self._state = "idle"
        # With the cutter no approach to the bed: first the bed to maintenance height, then the nozzle above P.
        self._motion.goto_maintenance()
        self._motion.move_to(x=self._p[0], y=self._p[1])
        # From here on the position above P only applies until the next break of the position tracking
        # (reconnect, homing, job).
        self._epoch = self._motion.position_epoch
        self._state = "remove"
        return CalStep("offset.remove_cutter", ("confirm",))

    def confirm_removed(self) -> CalStep:
        """Cutter removed: special state on, bed to z_contact + APPROACH_ABOVE_CONTACT."""
        _check_no_job(self._motion)
        if (
            self._state != "remove"
            or self._motion.position is None
            or self._motion.position_epoch != self._epoch
        ):
            raise CalibrationStateError("cal.not_active")
        z_contact = self._cal.z_contact
        if z_contact is None:
            raise ValueError("cal.no_z_calibration")
        self._motion.set_cutter_removed(True)
        try:
            self._motion.move_to(z=z_contact + APPROACH_ABOVE_CONTACT, feed=Z_FEED)
        except BaseException:
            # Without the approach the step stays open, the special state ends.
            self._motion.set_cutter_removed(False)
            raise
        self._state = "jog"
        return CalStep("offset.jog_to_mark", ("finish",))

    def unlock_low_z(self) -> None:
        """Second confirmation "Cutter is removed": bed up to just below the nozzle."""
        _check_no_job(self._motion)
        if self._state != "jog":
            raise CalibrationStateError("cal.not_active")
        self._motion.unlock_low_z()

    def finish(self) -> CalStep:
        _check_no_job(self._motion)
        position = self._motion.position
        # After "Free the knife and park" the mode without cutter has ended, the position is then the park position.
        if (
            self._state != "jog"
            or position is None
            or self._motion.position_epoch != self._epoch
            or not self._motion.cutter_removed
        ):
            raise CalibrationStateError("cal.not_active")
        # Round to the precision sent, + 0.0 avoids a negative zero.
        knife_offset = (
            round(position[0] - self._p[0], DECIMALS) + 0.0,
            round(position[1] - self._p[1], DECIMALS) + 0.0,
        )
        _store(self._motion, self._cal, knife_offset=knife_offset)
        # If the move fails, the offset is saved and the procedure has ended.
        self._state = "idle"
        try:
            self._motion.goto_maintenance()
        finally:
            # From here on the lower limit with cutter applies again, the user mounts it again.
            self._motion.set_cutter_removed(False)
        return CalStep("offset.done", ("done",))

    def cancel(self) -> None:
        _check_no_job(self._motion)
        moved = self._state in ("remove", "jog")
        self._state = "idle"
        if not moved:
            return
        try:
            if self._motion.position is not None:
                self._motion.goto_maintenance()
        finally:
            # The saved offset stays unchanged, the special state always ends.
            self._motion.set_cutter_removed(False)


def cross_point(motion: MotionController) -> Point:
    """Nozzle position of the offset cross: always the bed centre (point selection removed on 29.11.2026)."""
    return _finite_point(_bed_center(motion))


def set_knife_offset(motion: MotionController, cal: Calibration, offset: Point) -> None:
    """Enter the offset by hand (knife minus nozzle)."""
    _check_no_job(motion)
    x, y = float(offset[0]), float(offset[1])
    # NaN would pass every limit check (comparisons with NaN are always false).
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ValueError(f"invalid offset: {offset!r}")
    _store(motion, cal, knife_offset=(x, y))
