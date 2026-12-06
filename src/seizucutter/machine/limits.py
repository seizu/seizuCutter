"""Limit check in nozzle coordinates (spec 7.1 to 7.3)."""
from dataclasses import dataclass
from typing import Literal

from seizucutter.machine.profile import HardLimits, MachineProfile, SoftLimits


@dataclass(frozen=True)
class Violation:
    """Violated limit. Coordinates without a value are None."""

    x: float | None
    y: float | None
    z: float | None
    reason: Literal["xy", "z_max", "z_min"]


def effective_area(
    profile: MachineProfile, soft: SoftLimits
) -> tuple[float, float, float, float]:
    """Usable area (xmin, ymin, xmax, ymax): the stricter limit in each case.

    Same order as Motif.bounds().
    """
    hard: HardLimits = profile.hard
    return (
        max(hard.x_min, soft.left),
        max(hard.y_min, soft.front),
        min(hard.x_max, soft.right),
        min(hard.y_max, soft.back),
    )


def check_xy(
    x: float, y: float, profile: MachineProfile, soft: SoftLimits
) -> Violation | None:
    """Checks an XY position against the usable area."""
    x_min, y_min, x_max, y_max = effective_area(profile, soft)
    if x < x_min or x > x_max or y < y_min or y > y_max:
        return Violation(x=x, y=y, z=None, reason="xy")
    return None


def check_z(z: float, profile: MachineProfile) -> Violation | None:
    """Checks a Z position against 0 and the hard Z limit.

    The minimum height with cutter is checked by task 12.
    """
    if z < 0:
        return Violation(x=None, y=None, z=z, reason="z_min")
    if z > profile.hard.z_max:
        return Violation(x=None, y=None, z=z, reason="z_max")
    return None


def clamp_soft(soft: SoftLimits, profile: MachineProfile) -> SoftLimits:
    """Clamps soft limits to the hard limits."""
    hard = profile.hard
    return SoftLimits(
        left=max(soft.left, hard.x_min),
        front=max(soft.front, hard.y_min),
        right=min(soft.right, hard.x_max),
        back=min(soft.back, hard.y_max),
    )


def soft_from_jog(
    side: Literal["left", "front"], position: float, margin: float = 2.0
) -> float:
    """Soft limit from the jog position: left/front plus safety margin."""
    return position + margin


def maintenance_height(requested: float, profile: MachineProfile) -> float:
    """Maintenance height, capped at the hard Z limit (spec 7.3)."""
    return min(requested, profile.hard.z_max)
