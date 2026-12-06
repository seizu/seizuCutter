"""Machine profiles. All limits and park_xy in nozzle coordinates.

The P1 values come from the hardware test on the P1S (08.11. and 15.11.2026) and
are confirmed by the user (task 26, R84). On 01.12.2026 the user set the hard
limits left and front to X 48 and Y 40 and the default offset to X -26.6 Y -35.3.
The X1 values are not measured yet; since 03.12.2026 the defaults of the P1 apply there
(user decision), the hardware test on the X1 is still pending.
A1 and A1 mini (04.12.2026): placeholders until the hardware test, the A1 series gets its own
cutter attachment. The A1 has the values of the P1, the A1 mini the same margins on its
180 mm bed. On the A1 series the head moves in Z, Z still means the distance nozzle to bed.
"""
import math
from dataclasses import dataclass, replace
from typing import Literal

from seizucutter.geometry.model import Point


@dataclass(frozen=True)
class HardLimits:
    """Hard limits, fixed in the profile."""

    x_min: float
    x_max: float
    y_min: float
    y_max: float
    z_max: float


@dataclass(frozen=True)
class SoftLimits:
    """Soft limits, adjustable by the user."""

    left: float
    front: float
    right: float
    back: float


@dataclass(frozen=True)
class MachineProfile:
    model: str
    bed: tuple[float, float]
    hard: HardLimits
    bed_travel_max: float
    default_soft: SoftLimits
    home_sequence: tuple[str, ...]
    home_position: tuple[float, float, float] | None
    park_xy: Point
    # Head after every regular job end (bed centre, user decision 29.11.2026). Emergency stop and
    # "Free the knife and park" still move to park_xy.
    job_end_xy: Point
    # Default for knife minus nozzle, measured on the P1S on 15.11.2026 (X1 not measured, same value)
    default_knife_offset: Point
    project_url_template: str
    hardware_test_pending: bool
    # Seconds without a status report during a job after which the connection counts as lost
    report_timeout: float
    # Default and lowest allowed maintenance height; the highest is hard.z_max (04.12.2026)
    maintenance_z_default: float = 200.0
    maintenance_z_min: float = 200.0


_PROFILES: dict[str, MachineProfile] = {
    "P1": MachineProfile(
        model="P1",
        bed=(256.0, 256.0),
        hard=HardLimits(48, 253, 40, 253, 250),
        bed_travel_max=256.0,
        default_soft=SoftLimits(50, 42, 251, 251),   # 2 mm inside the hard limits (04.12.2026)
        home_sequence=("G28",),
        home_position=None,
        park_xy=(240, 240),
        job_end_xy=(128, 128),
        default_knife_offset=(-26.6, -35.3),
        project_url_template="ftp:///{name}",
        hardware_test_pending=False,
        # Report interval measured up to 4.0 s (mini job 15.11.2026), limit at twice that
        report_timeout=8.0,
    ),
    # Not measured: defaults of the P1 (03.12.2026), moves on the real printer locked until the hardware test.
    "X1": MachineProfile(
        model="X1",
        bed=(256.0, 256.0),
        hard=HardLimits(48, 253, 40, 253, 250),
        bed_travel_max=256.0,
        default_soft=SoftLimits(50, 42, 251, 251),   # 2 mm inside the hard limits (04.12.2026)
        home_sequence=("G28",),
        home_position=None,
        park_xy=(240, 240),
        job_end_xy=(128, 128),
        default_knife_offset=(-26.6, -35.3),
        project_url_template="ftp:///{name}",
        hardware_test_pending=True,
        report_timeout=8.0,
    ),
    # Not measured: defaults of the P1 (04.12.2026), moves on the real printer locked until the hardware test.
    "A1": MachineProfile(
        model="A1",
        bed=(256.0, 256.0),
        hard=HardLimits(48, 253, 40, 253, 250),
        bed_travel_max=256.0,
        default_soft=SoftLimits(50, 42, 251, 251),
        home_sequence=("G28",),
        home_position=None,
        park_xy=(240, 240),
        job_end_xy=(128, 128),
        default_knife_offset=(-26.6, -35.3),
        project_url_template="ftp:///{name}",
        hardware_test_pending=True,
        report_timeout=8.0,
    ),
    # Not measured: bed 180 x 180 x 180 mm with the margins of the P1 (04.12.2026). Maintenance height 150,
    # allowed 120 to 180, so "Free the knife" moves up at most 30 mm without a reference.
    "A1M": MachineProfile(
        model="A1M",
        bed=(180.0, 180.0),
        hard=HardLimits(48, 177, 40, 177, 180),
        bed_travel_max=180.0,
        default_soft=SoftLimits(50, 42, 175, 175),
        home_sequence=("G28",),
        home_position=None,
        park_xy=(165, 165),
        job_end_xy=(90, 90),
        default_knife_offset=(-26.6, -35.3),
        project_url_template="ftp:///{name}",
        hardware_test_pending=True,
        report_timeout=8.0,
        maintenance_z_default=150.0,
        maintenance_z_min=120.0,
    ),
}

# Model ids in the order of the folders in the UI
MODELS: tuple[str, ...] = ("X1", "P1", "A1", "A1M")


def get_profile(model: Literal["X1", "P1", "A1", "A1M"]) -> MachineProfile:
    """Returns the machine profile for the model."""
    try:
        return _PROFILES[model]
    except KeyError:
        raise ValueError(f"unknown machine model: {model}") from None


HardXY = tuple[float, float, float, float]

# Default of the soft limits: as far inside the hard limits (04.12.2026, user decision)
# as "Determine limits" would give at the hard edges with the default margin.
SOFT_INSET = 2.0


def inset_soft(left: float, front: float, right: float, back: float) -> SoftLimits:
    """Soft limits SOFT_INSET inside the hard ones; if the area is too narrow for that, the hard ones themselves."""
    if right - left <= 2 * SOFT_INSET or back - front <= 2 * SOFT_INSET:
        return SoftLimits(left, front, right, back)
    return SoftLimits(left + SOFT_INSET, front + SOFT_INSET, right - SOFT_INSET, back - SOFT_INSET)


def hard_xy(profile: MachineProfile) -> HardXY:
    """Hard limits X/Y of the profile as (left, front, right, back)."""
    h = profile.hard
    return (h.x_min, h.y_min, h.x_max, h.y_max)


def check_hard_xy(profile: MachineProfile, values) -> HardXY:
    """Checks own hard limits (left, front, right, back) against the bed of the profile.

    Every value lies between 0 and the bed size, left less than right, front less
    than back. Raises ValueError("settings.hard_invalid").
    """
    if not isinstance(values, (list, tuple)) or len(values) != 4:
        raise ValueError("settings.hard_invalid")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        raise ValueError("settings.hard_invalid")
    left, front, right, back = (float(v) for v in values)
    bed_x, bed_y = profile.bed
    if not (0 <= left < right <= bed_x and 0 <= front < back <= bed_y):
        raise ValueError("settings.hard_invalid")
    return (left, front, right, back)


def check_hard_z(profile: MachineProfile, value) -> float:
    """Own hard Z limit (04.12.2026): from maintenance_z_min up to the bed travel of the model.

    Raises ValueError("settings.hard_z_invalid").
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("settings.hard_z_invalid")
    if not profile.maintenance_z_min <= value <= profile.bed_travel_max:
        raise ValueError("settings.hard_z_invalid")
    return float(value)


def check_park_xy(profile: MachineProfile, values) -> tuple[float, float]:
    """Own park position (04.12.2026): X and Y within the hard limits of profile.

    Raises ValueError("settings.park_invalid").
    """
    if not isinstance(values, (list, tuple)) or len(values) != 2:
        raise ValueError("settings.park_invalid")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        raise ValueError("settings.park_invalid")
    x, y = (float(v) for v in values)
    left, front, right, back = hard_xy(profile)
    if not (left <= x <= right and front <= y <= back):
        raise ValueError("settings.park_invalid")
    return (x, y)


def with_printer_values(profile: MachineProfile, values: HardXY | None, z_max=None, park=None,
                        released: bool = False) -> MachineProfile:
    """Profile with the own values of the printer profile (04.12.2026).

    Hard limits X/Y as in with_hard_xy, the hard Z limit and the park position if set. released: the user
    has done the hardware test on this printer and released it, moves are allowed then.
    """
    result = with_hard_xy(profile, values)
    if z_max is not None:
        result = replace(result, hard=replace(result.hard, z_max=check_hard_z(profile, z_max)))
    if park is not None:
        result = replace(result, park_xy=check_park_xy(result, park))
    if released:
        result = replace(result, hardware_test_pending=False)
    return result


def with_hard_xy(profile: MachineProfile, values: HardXY | None) -> MachineProfile:
    """Profile with the hard limits X/Y from the printer profile (settings, 01.12.2026).

    None: the values of the machine profile. Z and everything else stays. The default of the soft
    limits follows the own hard limits (SOFT_INSET inside).
    """
    if values is None:
        return profile
    left, front, right, back = check_hard_xy(profile, values)
    hard = replace(profile.hard, x_min=left, y_min=front, x_max=right, y_max=back)
    return replace(profile, hard=hard, default_soft=inset_soft(left, front, right, back))
