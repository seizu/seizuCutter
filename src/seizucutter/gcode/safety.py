"""Safety check for job G-code (spec 12.2 and 12.3)."""

import re

from seizucutter.machine.limits import Violation, check_xy, check_z, effective_area
from seizucutter.machine.profile import MachineProfile, SoftLimits

_WORD = re.compile(r"([A-Za-z])[ \t]*([-+]?(?:\d+\.?\d*|\.\d+))")
# Strict line grammar (without comment): only words of a letter plus a number, optional
# checksum. The pattern for general whitespace is deliberately not used because it
# accepts control characters (0x0b, 0x0c, 0x85, 0xa0) as whitespace that the firmware does not treat that way.
_GRAMMAR = re.compile(
    r"[ \t]*(?:[A-Za-z][ \t]*[-+]?(?:\d+\.?\d*|\.\d+)[ \t]*)*(?:\*\d+[ \t]*)?"
)
_LINE_SPLIT = re.compile(r"\r\n|\r|\n")
FORBIDDEN_CODES = {"M104", "M109", "M140", "M190", "G28", "G29", "M620", "M621"}
UNSUPPORTED_MOVE_CODES = {"G2", "G3", "G5", "G20", "G91", "G92"}


class UnsafeGcodeError(Exception):
    """A G-code line contains a forbidden command."""

    def __init__(self, line_no: int, line: str):
        super().__init__(f"Verbotener G-Code in Zeile {line_no}: {line.strip()}")
        self.line_no = line_no
        self.line = line


def _lines(gcode: str) -> list[str]:
    """Split lines only at LF and CR, like the firmware (not at VT, FF and the like)."""
    return _LINE_SPLIT.split(gcode)


def _tokenize(line: str) -> list[tuple[str, float]] | None:
    """Words of a line without ;-comment, None if the line does not match the grammar."""
    text = line.split(";")[0]
    if not _GRAMMAR.fullmatch(text):
        return None
    return [(c.upper(), float(n)) for c, n in _WORD.findall(text)]


def _codes(words: list[tuple[str, float]]) -> set[str] | None:
    """G and M commands; None if a command number is not an integer."""
    codes = set()
    for c, v in words:
        if c in "GM":
            if v != int(v):
                return None
            codes.add(f"{c}{int(v)}")
    return codes


def _is_heater_off(words: list[tuple[str, float]]) -> bool:
    """Exactly M104 and a single S with the numeric value 0 (N line number ignored).

    M104 S0, M104 S0.0 and M104 S-0 are allowed (S-0 is numerically 0).
    """
    words = [w for w in words if w[0] != "N"]
    if len(words) != 2:
        return False
    (c1, v1), (c2, v2) = words
    return c1 == "M" and v1 == 104 and c2 == "S" and v2 == 0


def assert_safe(gcode: str) -> None:
    """Raises UnsafeGcodeError at the first forbidden or uncheckable line."""
    for no, line in enumerate(_lines(gcode), start=1):
        words = _tokenize(line)
        if words is None:
            raise UnsafeGcodeError(no, line)
        codes = _codes(words)
        if codes is None:
            raise UnsafeGcodeError(no, line)
        letters = {c for c, _ in words}
        if "E" in letters:
            raise UnsafeGcodeError(no, line)
        if "M104" in codes and not _is_heater_off(words):
            raise UnsafeGcodeError(no, line)
        if codes & (FORBIDDEN_CODES - {"M104"}):
            raise UnsafeGcodeError(no, line)
        if "M400" in codes and "U" in letters:
            raise UnsafeGcodeError(no, line)


def _parse_moves(gcode: str):
    """Yields (x, y, z, has_xy, has_z) with modal targets for each G0/G1 line.

    Only absolute G0/G1 is supported. ValueError for unreadable lines, for
    G2, G3, G5, G20, G91, G92 and for X/Y/Z words without G0/G1.
    """
    x = y = z = None
    for line in _lines(gcode):
        words = _tokenize(line)
        codes = _codes(words) if words is not None else None
        if words is None or codes is None:
            raise ValueError(f"line not readable: {line.strip()}")
        letters = {c for c, _ in words}
        if codes & UNSUPPORTED_MOVE_CODES:
            raise ValueError(f"unsupported command: {line.strip()}")
        if not codes & {"G0", "G1"}:
            if letters & {"X", "Y", "Z"}:
                raise ValueError(f"axis word without G0/G1: {line.strip()}")
            continue
        for c, v in words:
            if c == "X":
                x = v
            elif c == "Y":
                y = v
            elif c == "Z":
                z = v
        yield x, y, z, bool(letters & {"X", "Y"}), "Z" in letters


def moves(gcode: str) -> list[tuple[float | None, float | None, float | None]]:
    """Modal target position (x, y, z) after each G0/G1 line."""
    return [(x, y, z) for x, y, z, _, _ in _parse_moves(gcode)]


def check_moves(
    gcode: str,
    profile: MachineProfile,
    soft: SoftLimits,
    z_floor: float,
    z_ceiling: float,
) -> list[Violation]:
    """Checks all target points against hard and soft limits as well as z_floor and z_ceiling."""
    area = effective_area(profile, soft)
    found: list[Violation] = []
    for x, y, z, has_xy, has_z in _parse_moves(gcode):
        if has_xy and (x is not None or y is not None):
            # A missing axis is replaced by the range limit (always inside).
            v = check_xy(
                area[0] if x is None else x, area[1] if y is None else y, profile, soft
            )
            if v is not None:
                found.append(Violation(x, y, None, "xy"))
        if has_z and z is not None:
            v = check_z(z, profile)
            if v is None and z < z_floor:
                v = Violation(None, None, z, "z_min")
            elif v is None and z > z_ceiling:
                v = Violation(None, None, z, "z_max")
            if v is not None:
                found.append(v)
    return found
