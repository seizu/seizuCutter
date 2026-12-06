"""Status model of the printer."""
from dataclasses import dataclass, replace

# A report with these fields counts as complete (like the answer to pushall).
FULL_REPORT_KEYS = ("gcode_state", "mc_percent", "subtask_name")
HOME_FLAG_XYZ = 7          # home_flag bits 0 to 2: X, Y and Z homed


def home_flag_known(home_flag: object) -> bool:
    """home_flag is an integer (not a bool). Otherwise the value is missing."""
    return isinstance(home_flag, int) and not isinstance(home_flag, bool)


def home_flag_complete(home_flag: object) -> bool:
    """Bits 0 to 2 set. If home_flag is missing or not an integer (bool included): incomplete."""
    return home_flag_known(home_flag) and home_flag & HOME_FLAG_XYZ == HOME_FLAG_XYZ


def hms_codes(hms) -> list[str]:
    """HMS entries as the printer display shows them, for example 0300-0600-0001-0005.

    An entry is {"attr": int, "code": int}: attr gives the first two groups, code the last two.
    Entries without both integers are skipped.
    """
    out = []
    for entry in hms:
        if not isinstance(entry, dict):
            continue
        attr, code = entry.get("attr"), entry.get("code")
        if not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 0xFFFFFFFF for v in (attr, code)):
            continue
        out.append(f"{attr >> 16:04X}-{attr & 0xFFFF:04X}-{code >> 16:04X}-{code & 0xFFFF:04X}")
    return out


@dataclass(frozen=True)
class PrinterStatus:
    gcode_state: str = "UNKNOWN"
    percent: int = 0
    # Remaining time in whole minutes from mc_remaining_time (from M73 R in the job G-code). None: never reported.
    remaining_min: int | None = None
    hms: tuple = ()
    sdcard: bool = False
    subtask_name: str = ""
    print_type: str = ""
    # True only if the report merged last was complete (spec 15.3).
    full_report: bool = False
    # Homing: mc_print_sub_stage (1 = running, 0 = finished) and the bit field home_flag.
    sub_stage: int | None = None
    home_flag: int | None = None
    # Counts the reports that contained mc_print_sub_stage.
    sub_stage_reports: int = 0


def merge_report(prev: PrinterStatus, report: dict) -> PrinterStatus:
    """Bambu sends partial reports, missing fields keep their old value."""
    p = report.get("print")
    if not isinstance(p, dict):
        return replace(prev, full_report=False)
    changes = {"full_report": all(key in p for key in FULL_REPORT_KEYS)}
    if "gcode_state" in p:
        changes["gcode_state"] = p["gcode_state"]
    if "mc_percent" in p:
        changes["percent"] = p["mc_percent"]
    if "mc_remaining_time" in p:
        changes["remaining_min"] = p["mc_remaining_time"]
    if "hms" in p:
        changes["hms"] = tuple(p["hms"])
    if "sdcard" in p:
        changes["sdcard"] = p["sdcard"]
    if "subtask_name" in p:
        changes["subtask_name"] = p["subtask_name"]
    if "print_type" in p:
        changes["print_type"] = p["print_type"]
    if "mc_print_sub_stage" in p:
        changes["sub_stage"] = p["mc_print_sub_stage"]
        changes["sub_stage_reports"] = prev.sub_stage_reports + 1
    if "home_flag" in p:
        changes["home_flag"] = p["home_flag"]
    return replace(prev, **changes)
