"""Application settings with loading and saving."""

from dataclasses import asdict, dataclass, field, fields

from seizucutter.config.store import ConfigDamagedError, read_json, write_json
from seizucutter.machine.profile import get_profile

SETTINGS_FILE = "settings.json"
# Range of the maintenance height for models without a machine profile; otherwise the profile decides
MAINTENANCE_Z_MIN = 200.0
MAINTENANCE_Z_MAX = 250.0
TRAVEL_LIFT_MAX = 20.0
LIMIT_MARGIN_MAX = 20.0


@dataclass
class PrinterSettings:
    host: str = ""
    serial: str = ""
    access_code: str = field(default="", repr=False)
    model: str = "P1"


@dataclass
class AppSettings:
    printer: PrinterSettings = field(default_factory=PrinterSettings)
    language: str = "de"
    maintenance_z: float = 200.0
    travel_lift: float = 3.0
    limit_margin: float = 2.0
    knife_below_nozzle: float = 40.0
    spring_travel: float = 10.0
    spring_reserve: float = 2.0
    # Keep the printer awake with a small movement (jobs/keepawake.py), off by default
    keep_awake: bool = False
    cert_fingerprint: str | None = None
    # Own hard limits X/Y (left, front, right, back), None: values of the machine profile (01.12.2026)
    hard_xy: list[float] | None = None
    # Own hard Z limit and park position, None: values of the machine profile (04.12.2026)
    hard_z: float | None = None
    park_xy: list[float] | None = None
    # Hardware test done on this printer and moves released by the user (04.12.2026)
    hardware_released: bool = False


def _known(cls, data: dict) -> dict:
    """Filters out unknown keys."""
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in data.items() if k in names}


def load_settings() -> AppSettings:
    """Loads the settings, without a file the defaults are returned."""
    data = dict(read_json(SETTINGS_FILE, {}))
    printer = PrinterSettings(**_known(PrinterSettings, data.pop("printer", {})))
    return AppSettings(printer=printer, **_known(AppSettings, data))


def maintenance_range(model: str, hard_z: float | None = None) -> tuple[float, float]:
    """Allowed maintenance height of the model: from maintenance_z_min of the profile to the hard Z limit.

    hard_z: own hard Z limit of the printer profile, None: the one of the machine profile.
    """
    try:
        profile = get_profile(model)
    except ValueError:
        return MAINTENANCE_Z_MIN, MAINTENANCE_Z_MAX if hard_z is None else hard_z
    return profile.maintenance_z_min, profile.hard.z_max if hard_z is None else hard_z


def check_settings(s: AppSettings) -> None:
    """Checks the machine and safety values, raises ValueError."""
    low, high = maintenance_range(s.printer.model, s.hard_z)
    if not low <= s.maintenance_z <= high:
        raise ValueError(f"maintenance_z must be between {low} and {high}")
    if s.knife_below_nozzle <= 0:
        raise ValueError("knife_below_nozzle must be greater than 0")
    if not 0 < s.spring_reserve < s.spring_travel:
        raise ValueError("spring_reserve must be greater than 0 and less than spring_travel")
    # Travel height above contact, otherwise the knife drags between the contours (R60).
    if not 0 < s.travel_lift <= TRAVEL_LIFT_MAX:
        raise ValueError("settings.invalid")
    # A negative margin would push the soft limit beyond the stop that was approached.
    if not 0 <= s.limit_margin <= LIMIT_MARGIN_MAX:
        raise ValueError("settings.invalid")


def save_settings(s: AppSettings) -> None:
    """Checks and saves the settings."""
    check_settings(s)
    write_json(SETTINGS_FILE, asdict(s))


@dataclass
class AppConfig:
    """Application-wide values: language, active printer profile, last used profile per model (03.12.2026)."""

    language: str = "de"
    active_printer: str | None = None
    last_printer: dict[str, str] = field(default_factory=dict)


def load_app_config() -> AppConfig:
    """Reads language, active_printer and last_printer, everything else is ignored."""
    data = read_json(SETTINGS_FILE, {})
    if not isinstance(data, dict):
        raise ConfigDamagedError(SETTINGS_FILE, "object expected")
    language = data.get("language", "de")
    active = data.get("active_printer")
    if not isinstance(language, str) or not (active is None or isinstance(active, str)):
        raise ConfigDamagedError(SETTINGS_FILE, "wrong type")
    last = data.get("last_printer", {})
    if not isinstance(last, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in last.items()):
        raise ConfigDamagedError(SETTINGS_FILE, "wrong type")
    return AppConfig(language=language, active_printer=active, last_printer=dict(last))


def save_app_config(c: AppConfig) -> None:
    data = {"language": c.language, "active_printer": c.active_printer}
    if c.last_printer:
        data["last_printer"] = dict(c.last_printer)
    write_json(SETTINGS_FILE, data)


def masked_access_code(code: str) -> str:
    """One asterisk per character."""
    return "*" * len(code)
