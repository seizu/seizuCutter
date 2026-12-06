"""Printer profiles: storage in printers.json, migration of old files, file names per profile."""

import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields

from seizucutter.config.calibration import calibration_file_for_model, default_calibration, save_calibration
from seizucutter.config.settings import (
    SETTINGS_FILE,
    AppConfig,
    AppSettings,
    PrinterSettings,
    check_settings,
    load_settings,
    masked_access_code,
    save_app_config,
)
from seizucutter.config.store import ConfigDamagedError, config_dir, finite_number, read_json, write_json
from seizucutter.machine.profile import MODELS, check_hard_xy, check_hard_z, check_park_xy, get_profile, hard_xy, with_hard_xy

log = logging.getLogger(__name__)

PRINTERS_FILE = "printers.json"
# Named like the profiles in the folders X and P since 03.12.2026
DEFAULT_PRINTER_NAME = "Profil 1"
LEGACY_STATE_FILE = "state.json"

_ID_PATTERN = re.compile(r"^[0-9a-f]{8}$")
_MODELS = MODELS
_TEXT_FIELDS = ("id", "name", "host", "serial", "access_code", "model")
_NUMBER_FIELDS = (
    "maintenance_z", "travel_lift", "limit_margin", "knife_below_nozzle", "spring_travel", "spring_reserve",
)
# Form fields that apply to the running session immediately and only reach printers.json
# with "Save" (03.12.2026). Model and connection apply only after saving.
LIVE_FIELDS = (*_NUMBER_FIELDS, "keep_awake", "hard_xy", "hard_z", "park_xy", "hardware_released")
_MISSING = object()


@dataclass
class PrinterProfile:
    id: str
    name: str
    host: str = ""
    serial: str = ""
    access_code: str = field(default="", repr=False)
    model: str = "P1"
    maintenance_z: float = 200.0
    travel_lift: float = 3.0
    limit_margin: float = 2.0
    knife_below_nozzle: float = 40.0
    spring_travel: float = 10.0
    spring_reserve: float = 2.0
    keep_awake: bool = False
    cert_fingerprint: str | None = None
    # Own hard limits X/Y (left, front, right, back), None: values of the machine profile (01.12.2026)
    hard_xy: list[float] | None = None
    # Own hard Z limit and park position, None: values of the machine profile (04.12.2026)
    hard_z: float | None = None
    park_xy: list[float] | None = None
    # Hardware test done on this printer, moves released by the user (04.12.2026). Only matters
    # for models whose machine profile is locked (hardware_test_pending).
    hardware_released: bool = False


def new_printer_id() -> str:
    return secrets.token_hex(4)


def calibration_file(printer_id: str) -> str:
    return f"calibration_{printer_id}.json"


def state_file(printer_id: str) -> str:
    return f"state_{printer_id}.json"


def default_printer(name: str = DEFAULT_PRINTER_NAME) -> PrinterProfile:
    return PrinterProfile(id=new_printer_id(), name=name)


def new_printer(printer_id: str, name: str, model: str) -> PrinterProfile:
    """New profile of the model with its default maintenance height (A1 mini: 150, 04.12.2026)."""
    return PrinterProfile(id=printer_id, name=name, model=model,
                          maintenance_z=get_profile(model).maintenance_z_default)


def free_profile_name(printers: list[PrinterProfile], model: str,
                      name_for: Callable[[int], str] = lambda n: f"Profil {n}") -> str:
    """First free name name_for(n) in the folder of the model, by default "Profil N"."""
    taken = {p.name.strip() for p in printers if p.model == model}
    n = 1
    while name_for(n) in taken:
        n += 1
    return name_for(n)


def to_app_settings(p: PrinterProfile, language: str) -> AppSettings:
    return AppSettings(
        printer=PrinterSettings(host=p.host, serial=p.serial, access_code=p.access_code, model=p.model),
        language=language,
        maintenance_z=p.maintenance_z,
        travel_lift=p.travel_lift,
        limit_margin=p.limit_margin,
        knife_below_nozzle=p.knife_below_nozzle,
        spring_travel=p.spring_travel,
        spring_reserve=p.spring_reserve,
        keep_awake=p.keep_awake,
        cert_fingerprint=p.cert_fingerprint,
        hard_xy=None if p.hard_xy is None else list(p.hard_xy),
        hard_z=p.hard_z,
        park_xy=None if p.park_xy is None else list(p.park_xy),
        hardware_released=p.hardware_released,
    )


def from_app_settings(s: AppSettings, printer_id: str, name: str) -> PrinterProfile:
    return PrinterProfile(
        id=printer_id,
        name=name,
        host=s.printer.host,
        serial=s.printer.serial,
        access_code=s.printer.access_code,
        model=s.printer.model,
        maintenance_z=s.maintenance_z,
        travel_lift=s.travel_lift,
        limit_margin=s.limit_margin,
        knife_below_nozzle=s.knife_below_nozzle,
        spring_travel=s.spring_travel,
        spring_reserve=s.spring_reserve,
        keep_awake=s.keep_awake,
        cert_fingerprint=s.cert_fingerprint,
        hard_xy=None if s.hard_xy is None else list(s.hard_xy),
        hard_z=s.hard_z,
        park_xy=None if s.park_xy is None else list(s.park_xy),
        hardware_released=s.hardware_released,
    )


def _is_number(v) -> bool:
    return finite_number(v)


def check_printer(p: PrinterProfile) -> None:
    """Checks structure and limits, raises ValueError with an error key."""
    if any(not isinstance(getattr(p, n), str) for n in _TEXT_FIELDS):
        raise ValueError("printer.invalid")
    if not (p.cert_fingerprint is None or isinstance(p.cert_fingerprint, str)):
        raise ValueError("printer.invalid")
    if any(not _is_number(getattr(p, n)) for n in _NUMBER_FIELDS):
        raise ValueError("printer.invalid")
    if not isinstance(p.keep_awake, bool) or not isinstance(p.hardware_released, bool):
        raise ValueError("printer.invalid")
    if not p.name.strip() or not _ID_PATTERN.fullmatch(p.id):
        raise ValueError("printer.invalid")
    if p.model not in _MODELS:
        raise ValueError("settings.invalid_model")
    if p.hard_xy is not None:
        check_hard_xy(get_profile(p.model), p.hard_xy)
    if p.hard_z is not None:
        check_hard_z(get_profile(p.model), p.hard_z)
    if p.park_xy is not None:
        check_park_xy(with_hard_xy(get_profile(p.model), p.hard_xy), p.park_xy)
    check_settings(to_app_settings(p, "de"))


def merge_printer(base: PrinterProfile, d) -> PrinterProfile:
    """Lays values from the form over base (spec 4.2), id and fingerprint never come from d.

    Missing fields come from base. Access code missing, empty or equal to the mask: the one
    from base. The fingerprint stays only with the same host and serial. The maintenance height
    is capped at the hard Z limit of the model. Raises ValueError with an error key, the
    other limits are checked by check_printer.
    """
    if not isinstance(d, dict):
        raise ValueError("printer.invalid")
    name = d.get("name", base.name)
    if not isinstance(name, str):
        raise ValueError("printer.invalid")
    model = d.get("model", base.model)
    if not isinstance(model, str) or model not in _MODELS:
        raise ValueError("settings.invalid_model")
    texts = {n: d.get(n, getattr(base, n)) for n in ("host", "serial")}
    code = d.get("access_code")
    if code is None or code == "" or code == masked_access_code(base.access_code):
        code = base.access_code
    if any(not isinstance(v, str) for v in (*texts.values(), code)):
        raise ValueError("settings.invalid")
    numbers = {n: d.get(n, getattr(base, n)) for n in _NUMBER_FIELDS}
    if any(not _is_number(v) for v in numbers.values()):
        raise ValueError("settings.invalid")
    same_model = model == base.model
    # Own Z limit, park position and release belong to the device; on a model change the defaults apply again.
    hard_z = d.get("hard_z", base.hard_z if same_model else None)
    if hard_z is not None:
        hard_z = check_hard_z(get_profile(model), hard_z)
        if hard_z == get_profile(model).hard.z_max:
            hard_z = None
    if numbers["maintenance_z"] > (get_profile(model).hard.z_max if hard_z is None else hard_z):
        raise ValueError("settings.invalid")
    keep_awake = d.get("keep_awake", base.keep_awake)
    released = d.get("hardware_released", base.hardware_released if same_model else False)
    if not isinstance(keep_awake, bool) or not isinstance(released, bool):
        raise ValueError("settings.invalid")
    # Hard limits: if the value is missing, the old ones stay; on a model change the default of the new model applies.
    # Equal to the default becomes None, then they follow later changes of the machine profile.
    hard = d.get("hard_xy", base.hard_xy if model == base.model else None)
    if hard is not None:
        hard = list(check_hard_xy(get_profile(model), hard))
        if tuple(hard) == hard_xy(get_profile(model)):
            hard = None
    park = d.get("park_xy", base.park_xy if same_model else None)
    if park is not None:
        park = list(check_park_xy(with_hard_xy(get_profile(model), hard), park))
        if tuple(park) == tuple(float(v) for v in get_profile(model).park_xy):
            park = None
    same_printer = (texts["host"], texts["serial"]) == (base.host, base.serial)
    return PrinterProfile(
        id=base.id,
        name=name.strip(),
        model=model,
        access_code=code,
        cert_fingerprint=base.cert_fingerprint if same_printer else None,
        keep_awake=keep_awake,
        hard_xy=hard,
        hard_z=hard_z,
        park_xy=park,
        hardware_released=released,
        **texts,
        **{n: float(v) for n, v in numbers.items()},
    )


def public_printer(p: PrinterProfile) -> dict:
    """Profile for the UI: access code masked, without fingerprint (spec 8)."""
    data = asdict(p)
    data.pop("cert_fingerprint")
    data["access_code"] = masked_access_code(p.access_code)
    return data


def load_printers() -> list[PrinterProfile]:
    """Loads all profiles, a missing file yields an empty list."""
    data = read_json(PRINTERS_FILE, [])
    if not isinstance(data, list):
        raise ConfigDamagedError(PRINTERS_FILE, "list expected")
    names = {f.name for f in fields(PrinterProfile)}
    printers: list[PrinterProfile] = []
    for i, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise ConfigDamagedError(PRINTERS_FILE, f"entry {i} is not an object")
        if "id" not in entry or "name" not in entry:
            raise ConfigDamagedError(PRINTERS_FILE, f"entry {i}: id or name missing")
        try:
            p = PrinterProfile(**{k: v for k, v in entry.items() if k in names})
            check_printer(p)
        except ValueError as e:
            raise ConfigDamagedError(PRINTERS_FILE, f"entry {i}: {e}") from e
        printers.append(p)
    ids = [p.id for p in printers]
    if len(set(ids)) != len(ids):
        raise ConfigDamagedError(PRINTERS_FILE, "duplicate id")
    # Names are unique per model, each model is a folder of its own (03.12.2026).
    profile_names = [(p.model, p.name.strip()) for p in printers]
    if len(set(profile_names)) != len(profile_names):
        raise ConfigDamagedError(PRINTERS_FILE, "duplicate name")
    return printers


def save_printers(printers: list[PrinterProfile]) -> None:
    """Checks all profiles and writes the whole list atomically."""
    for p in printers:
        check_printer(p)
    if len({p.id for p in printers}) != len(printers):
        raise ValueError("printer.invalid")
    if len({(p.model, p.name.strip()) for p in printers}) != len(printers):
        raise ValueError("printer.name_exists")
    write_json(PRINTERS_FILE, [asdict(p) for p in printers])


def _remove(name: str) -> None:
    (config_dir() / name).unlink(missing_ok=True)


def migrate_legacy(default_name: Callable[[str], str] = lambda language: DEFAULT_PRINTER_NAME) -> bool:
    """Migrates an old settings.json into printer profiles once (spec 3.1).

    default_name(language) gives the name of the new profile for the language of the old file.

    All old files are read first, only then is anything written. The old
    files are removed only after all new ones have been written.
    """
    if (config_dir() / PRINTERS_FILE).exists():
        return False
    raw = read_json(SETTINGS_FILE, None)
    if not isinstance(raw, dict) or "printer" not in raw:
        return False
    try:
        old = load_settings()
        profile = from_app_settings(old, new_printer_id(), default_name(old.language))
        check_printer(profile)
    except (ValueError, TypeError, AttributeError) as e:
        raise ConfigDamagedError(SETTINGS_FILE, f"{type(e).__name__}: {e}") from e

    old_cal = calibration_file_for_model(profile.model)
    cal_data = read_json(old_cal, _MISSING)
    state_data = read_json(LEGACY_STATE_FILE, _MISSING)

    created: list[str] = []
    try:
        if cal_data is not _MISSING:
            write_json(calibration_file(profile.id), cal_data)
            created.append(calibration_file(profile.id))
        if state_data is not _MISSING:
            write_json(state_file(profile.id), state_data)
            created.append(state_file(profile.id))
        save_printers([profile])
        created.append(PRINTERS_FILE)
        save_app_config(AppConfig(language=old.language, active_printer=profile.id))
    except BaseException:
        # If writing fails, the old files stay and no new ones are left behind.
        for name in created:
            try:
                _remove(name)
            except OSError:
                log.warning("%s cannot be removed", name, exc_info=True)
        raise
    # The new files are complete, an error during cleanup does not invalidate the migration.
    old_names = ([old_cal] if cal_data is not _MISSING else []) + ([LEGACY_STATE_FILE] if state_data is not _MISSING else [])
    for name in old_names:
        try:
            _remove(name)
        except OSError:
            log.warning("old file %s cannot be removed", name, exc_info=True)
    return True


def copy_calibration_file(src_id: str, dst_id: str) -> None:
    """Copies the calibration file, nothing happens if the source is missing."""
    data = read_json(calibration_file(src_id), _MISSING)
    if data is not _MISSING:
        write_json(calibration_file(dst_id), data)


def unused_printer_id(printers: list[PrinterProfile]) -> str:
    """New id that none of the profiles has yet."""
    ids = {p.id for p in printers}
    while (printer_id := new_printer_id()) in ids:
        pass
    return printer_id


def reset_calibration(printer_id: str, model: str) -> None:
    """Resets the calibration of the profile to the defaults of the model (model change, spec 4.4)."""
    save_calibration(calibration_file(printer_id), default_calibration(get_profile(model)))


def job_pending(printer_id: str) -> bool:
    """Does state_<id>.json hold a job that is still running? A damaged file raises ConfigDamagedError."""
    name = state_file(printer_id)
    data = read_json(name, {})
    if not isinstance(data, dict):
        raise ConfigDamagedError(name, "object expected")
    return data.get("active_job") is not None


def remove_printer_files(printer_id: str) -> None:
    _remove(calibration_file(printer_id))
    _remove(state_file(printer_id))
