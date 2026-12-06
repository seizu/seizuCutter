"""Z heights and safety limits for the cutter (spec 9.3).

Z grows with the distance from bed to blade: a larger Z means that the
bed is lower. The minimum height with cutter prevents the knife from being
driven against the bed.
"""

from seizucutter.config.settings import AppSettings

APPROACH_ABOVE_CONTACT = 10.0
CLEARANCE_NO_CONTACT = 15.0
# Lower limit in the special state "Cutter removed" after the second confirmation:
# the nozzle may come down to just above the bed, for example for the offset measurement.
NO_CUTTER_MIN_Z = 2.0


class SpringExceededError(ValueError):
    """The preload plus infeed exceeds the spring travel."""

    key = "material.spring_exceeded"


def cut_z(
    z_contact: float,
    preload: float,
    z_correction: float,
    k: int,
    z_step_per_pass: float,
) -> float:
    """Cutting height for pass k (0-based)."""
    return z_contact - preload + z_correction - k * z_step_per_pass


def travel_z(z_contact: float, travel_lift: float) -> float:
    """Travel height above the cut."""
    return z_contact + travel_lift


def min_z(settings: AppSettings, z_contact: float | None) -> float:
    """Smallest allowed Z position with cutter.

    Without z_contact knife_below_nozzle plus CLEARANCE_NO_CONTACT applies, with
    z_contact it is z_contact minus the usable spring travel.
    """
    if z_contact is None:
        return settings.knife_below_nozzle + CLEARANCE_NO_CONTACT
    return z_contact - (settings.spring_travel - settings.spring_reserve)


def calibration_min_z(settings: AppSettings) -> float:
    """Lower limit during the Z calibration: knife_below_nozzle minus the usable spring travel.

    A saved z_contact does not count here. If it is wrong (for example saved at the
    approach height without lowering), z_contact minus spring travel would block the
    new measurement above the bed.
    """
    usable_travel = settings.spring_travel - settings.spring_reserve
    return settings.knife_below_nozzle - usable_travel


def approach_z(settings: AppSettings, z_contact: float | None) -> float:
    """Approach height for the Z calibration, never a fixed value."""
    if z_contact is None:
        return settings.knife_below_nozzle + CLEARANCE_NO_CONTACT
    return z_contact + APPROACH_ABOVE_CONTACT


def spring_depth(preload: float, passes: int, z_step_per_pass: float) -> float:
    """Spring depth in the last pass."""
    return preload + (passes - 1) * z_step_per_pass


def check_spring(
    preload: float, passes: int, z_step_per_pass: float, settings: AppSettings
) -> None:
    """Raises SpringExceededError if the spring is compressed too far."""
    depth = spring_depth(preload, passes, z_step_per_pass)
    if depth > settings.spring_travel - settings.spring_reserve:
        raise SpringExceededError(
            f"spring travel exceeded: {depth} mm, allowed are "
            f"{settings.spring_travel - settings.spring_reserve} mm"
        )
