"""Calibration data per printer profile (the file name is given by the caller)."""

from dataclasses import dataclass, field
from datetime import datetime

from seizucutter.config.store import ConfigDamagedError, finite_number, read_json, write_json
from seizucutter.geometry.model import Point
from seizucutter.machine.profile import MachineProfile, SoftLimits


@dataclass
class Calibration:
    """z_contact_xy in knife coordinates, knife_offset is knife minus nozzle."""

    soft: SoftLimits
    z_contact: float | None = None
    z_contact_xy: Point | None = None
    z_contact_time: datetime | None = None
    knife_offset: Point = field(default=(0.0, 0.0))


def calibration_file_for_model(model: str) -> str:
    """Old file name per model, only for the migration and as default."""
    return f"calibration_{model}.json"


def _num(v) -> float:
    """Finite number, also for values that do not come from read_json."""
    if not finite_number(v):
        raise ValueError(f"not a finite number: {v!r}")
    return v


def default_calibration(profile: MachineProfile) -> Calibration:
    """New calibration with the defaults of the machine profile."""
    return Calibration(soft=profile.default_soft, knife_offset=profile.default_knife_offset)


def _point(value) -> Point | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"not a pair of numbers: {value!r}")
    return (float(_num(value[0])), float(_num(value[1])))


def _parse(data, profile: MachineProfile) -> Calibration:
    if not isinstance(data, dict):
        raise ValueError("object expected")
    soft = profile.default_soft
    if "soft" in data:
        s = data["soft"]
        if not isinstance(s, dict):
            raise ValueError("soft is not an object")
        soft = SoftLimits(*(_num(s[k]) for k in ("left", "front", "right", "back")))
    z = data.get("z_contact")
    time = data.get("z_contact_time")
    if time is not None and not isinstance(time, str):
        raise ValueError("z_contact_time is not a string")
    offset = _point(data.get("knife_offset"))
    # "soft_pending" of older files (reset limits, 30.11.2026) no longer exists since "Determine limits"
    # (02.12.2026); the key is ignored like any unknown key.
    return Calibration(
        soft=soft,
        z_contact=None if z is None else _num(z),
        z_contact_xy=_point(data.get("z_contact_xy")),
        z_contact_time=datetime.fromisoformat(time) if time else None,
        knife_offset=offset if offset is not None else profile.default_knife_offset,
    )


def load_calibration(file: str, profile: MachineProfile) -> Calibration:
    """Loads the calibration, unknown keys are ignored."""
    name = file
    data = read_json(name, {})
    try:
        return _parse(data, profile)
    except (ValueError, KeyError) as e:
        raise ConfigDamagedError(name, f"{type(e).__name__}: {e}") from e


def save_calibration(file: str, cal: Calibration) -> None:
    write_json(
        file,
        {
            "soft": {
                "left": cal.soft.left,
                "front": cal.soft.front,
                "right": cal.soft.right,
                "back": cal.soft.back,
            },
            "z_contact": cal.z_contact,
            "z_contact_xy": list(cal.z_contact_xy) if cal.z_contact_xy else None,
            "z_contact_time": cal.z_contact_time.isoformat() if cal.z_contact_time else None,
            "knife_offset": list(cal.knife_offset),
        },
    )
