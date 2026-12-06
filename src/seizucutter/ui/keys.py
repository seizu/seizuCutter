"""Error keys that Python passes to the UI, and their mapping to exceptions.

Every key needs a text in de.json and en.json (task 22). The test
tests/ui/test_bridge.py checks that every key from the source code is listed here.
"""
import logging
import re

from seizucutter.camera import CameraError, FfmpegMissingError
from seizucutter.jobs.calibration import CalibrationStateError
from seizucutter.jobs.motion import (
    CalibrationActiveError,
    JobActiveError,
    LiftExhaustedError,
    NoCutterConfirmRequired,
)
from seizucutter.jobs.runner import NoJobError

log = logging.getLogger(__name__)

KEY_PATTERN = re.compile(r"^[a-z_]+(\.[a-z_]+)+$")

# Fixed mapping (R58), takes precedence over the key attribute of the classes.
_FIXED: tuple[tuple[type[BaseException], str], ...] = (
    (JobActiveError, "motion.job_active"),
    (CalibrationActiveError, "motion.calibrating"),
    (LiftExhaustedError, "motion.lift_exhausted"),
    (NoCutterConfirmRequired, "offset.confirm_no_cutter"),
    (NoJobError, "job.not_running"),
    # Camera: the text only goes into the log (R60)
    (FfmpegMissingError, "camera.ffmpeg_missing"),
    (CameraError, "camera.unavailable"),
)


def error_key(exc: BaseException) -> str:
    """Text key for an exception, never a stack trace.

    Order: fixed mapping, then the key attribute (for example
    CalibrationStateError, ConfigDamagedError, LimitError), then the first argument
    of a ValueError in key form ("job.empty"). Everything else is a
    program error: error.internal, with a stack trace in the log.
    """
    for cls, key in _FIXED:
        if isinstance(exc, cls):
            return key
    if isinstance(exc, CalibrationStateError):
        return exc.key
    key = getattr(exc, "key", None)
    if isinstance(key, str) and KEY_PATTERN.match(key):
        return key
    if isinstance(exc, ValueError) and exc.args and isinstance(exc.args[0], str):
        if KEY_PATTERN.match(exc.args[0]):
            return exc.args[0]
    log.error("unexpected error", exc_info=exc)
    return "error.internal"


ERROR_KEYS: frozenset[str] = frozenset({
    "limits.invalid",
    # general
    "error.internal",
    "error.invalid_argument",
    "config.damaged",
    # Settings
    "settings.invalid",
    "settings.invalid_model",
    "settings.hard_invalid",
    "settings.hard_z_invalid",
    "settings.park_invalid",
    "printer.invalid",
    "printer.name_exists",
    "printer.unknown",
    "printer.last",
    "printer.job_pending",
    # Printer and connection
    "printer.not_connected",
    "printer.connect_failed",
    "printer.incomplete",
    "printer.unreachable",
    "printer.mqtt_no_answer",
    "printer.certificate_changed",
    "printer.connecting",
    "printer.disconnect_busy",
    # Import, motif and placement
    "file.no_dialog",
    "import.invalid",
    "import.empty",
    "import.unsupported",
    "stl.invalid",
    "stl.empty_section",
    "stl.open_contour",
    "stl.no_model",
    "stl.height_out_of_range",
    "placement.invalid",
    # Material profiles
    "material.unknown",
    "material.invalid",
    "material.last",
    "material.name_exists",
    "material.spring_exceeded",
    "material.swivel_invalid",
    # Movement
    "motion.job_active",
    "motion.homing",
    "motion.calibrating",
    "motion.lift_exhausted",
    "motion.limit",
    "motion.hardware_test_pending",
    "motion.cutter_not_removed",
    "motion.position_unknown",
    "motion.invalid_target",
    "machine.hardware_test_pending",
    # Calibration
    "cal.not_active",
    "cal.homing_running",
    "cal.guide_complete",
    "cal.no_z_calibration",
    "cal.invalid_point",
    "cal.cross_outside",
    # Knife offset
    "offset.confirm_no_cutter",
    # Job
    "job.confirm_required",
    "job.no_motif",
    "job.empty",
    "job.no_room_alignment",
    "job.violations",
    "job.no_z_calibration",
    "job.cutter_not_confirmed",
    "job.not_connected",
    "job.not_idle",
    "job.not_running",
    "job.loaded_job_blocking",
    "job.hms_errors",
    "job.no_sdcard",
    "job.no_reference",
    "job.not_accepted",
    "job.upload_failed",
    "job.app_closing",
    "job.stopped_before_start",
    "job.status_unknown",
    # Camera
    "camera.simulated",
    "camera.ffmpeg_missing",
    "camera.unavailable",
    "remote.port_busy",
    "remote.needs_printer",
})
