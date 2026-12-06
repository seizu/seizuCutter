"""Material profiles with loading and saving."""

from dataclasses import MISSING, asdict, dataclass, fields

from seizucutter.config.settings import AppSettings
from seizucutter.config.store import ConfigDamagedError, finite_number, read_json, write_json
from seizucutter.machine.zsafety import check_spring

MATERIALS_FILE = "materials.json"


@dataclass
class MaterialProfile:
    name: str
    cut_speed: float
    travel_speed: float
    plunge_speed: float
    z_correction: float = 0.0
    preload: float = 1.0
    passes: int = 1
    z_step_per_pass: float = 0.0
    overcut: float = 1.0
    drag_offset: float = 0.25
    corner_angle_deg: float = 30.0
    # How sharp corners (above corner_angle_deg) are cut (05.12.2026):
    # "A" the knife swivels in the material (drag knife arc).
    # "B" tangential emulation: the bed moves down by swivel_lift for the swivel, the tip still
    #     touches the material; both edges run corner_overcut past the corner.
    # "C" the contour is split at every sharp corner, each part is cut on its own with the knife
    #     lifted in between and runs past the corner: corner_extension at outer corners of the
    #     piece, inner_extension at inner corners (0: exactly up to the corner).
    corner_mode: str = "C"
    swivel_lift: float = 0.8
    corner_overcut: float = 0.2
    corner_extension: float = 0.5
    inner_extension: float = 0.5


CORNER_MODES = ("A", "B", "C")


class SwivelSettingsError(ValueError):
    """swivel_lift not in (0, preload] or corner_overcut negative."""

    key = "material.swivel_invalid"


def check_swivel(m: "MaterialProfile") -> None:
    """The tip must stay on the material while swivelling: 0 < swivel_lift <= preload."""
    if not 0 < m.swivel_lift <= m.preload or m.corner_overcut < 0:
        raise SwivelSettingsError(
            f"swivel_lift {m.swivel_lift} must be in (0, {m.preload}], "
            f"corner_overcut {m.corner_overcut} must be >= 0"
        )


# Heat transfer vinyl (HTV) is tested on the P1S (15.11.2026, Heat Transfer Vinyl P095: cut through,
# carrier intact, dimensions correct). The other values are preliminary starting values without a test cut.
DEFAULT_MATERIALS: list[MaterialProfile] = [
    MaterialProfile("Vinyl", 1200, 6000, 300, passes=1),
    MaterialProfile("Flexfolie (HTV)", 1200, 6000, 300, preload=1.0, passes=1),
    MaterialProfile("Papier/Karton", 1200, 6000, 300, passes=2),
    MaterialProfile("Mylar", 1200, 6000, 300, passes=1),
]


SPEED_FIELDS = ("cut_speed", "travel_speed", "plunge_speed")


def _number(v) -> bool:
    """Finite number (no booleans)."""
    return finite_number(v)


def _parse(d) -> MaterialProfile:
    """Builds a profile from a dict, raises ValueError on errors.

    All numbers finite, speeds greater than 0 (otherwise division by 0 in the time estimate).
    """
    if not isinstance(d, dict):
        raise ValueError("profile is not an object")
    known = {f.name: f for f in fields(MaterialProfile)}
    data = {k: v for k, v in d.items() if k in known}
    for f in fields(MaterialProfile):
        required = f.default is MISSING
        if f.name not in data:
            if required:
                raise ValueError(f"field {f.name} missing")
            continue
        v = data[f.name]
        if f.name == "name":
            ok = isinstance(v, str) and v != ""
        elif f.name == "corner_mode":
            ok = v in CORNER_MODES
        elif f.name == "passes":
            ok = isinstance(v, int) and not isinstance(v, bool)
        else:
            ok = _number(v) and (f.name not in SPEED_FIELDS or v > 0)
        if not ok:
            raise ValueError(f"field {f.name} invalid")
    return MaterialProfile(**data)


def material_from_dict(d) -> MaterialProfile:
    """Profile from a dict (for example from the UI), ValueError on errors."""
    return _parse(d)


def load_materials() -> list[MaterialProfile]:
    """Loads the profiles, without a file the default profiles are returned."""
    data = read_json(MATERIALS_FILE, None)
    if data is None:
        return [MaterialProfile(**asdict(m)) for m in DEFAULT_MATERIALS]
    try:
        if not isinstance(data, list):
            raise ValueError("list of profiles expected")
        mats = [_parse(d) for d in data]
        names = [m.name for m in mats]
        if len(set(names)) != len(names):
            raise ValueError("material names are not unique")
    except ValueError as e:
        raise ConfigDamagedError(MATERIALS_FILE, str(e)) from e
    return mats


def save_materials(materials: list[MaterialProfile], settings: AppSettings) -> None:
    """Checks all profiles and saves only afterwards."""
    names = [m.name for m in materials]
    if len(set(names)) != len(names):
        raise ValueError("material names must be unique")
    for m in materials:
        check_spring(m.preload, m.passes, m.z_step_per_pass, settings)
    write_json(MATERIALS_FILE, [asdict(m) for m in materials])
