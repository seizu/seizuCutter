"""G-code generator for the cutting job (spec 12.1)."""

import math
import re
from dataclasses import dataclass, field

from seizucutter.config.materials import MaterialProfile
from seizucutter.gcode.safety import assert_safe
from seizucutter.geometry.model import Point
from seizucutter.machine.offset import to_nozzle
from seizucutter.machine.profile import MachineProfile
from seizucutter.machine.zsafety import cut_z

MIN_GCODE_BYTES = 8192
FANS_OFF = ["M106 P1 S0", "M106 P2 S0", "M106 P3 S0"]
HEATER_OFF = "M104 S0"
LIFT_FEED = 600
PADDING_LINE = "; seizucutter_padding = 0"


@dataclass(frozen=True)
class ToolPath:
    """Fully compensated tool path in knife coordinates.

    lead_ins[i] belongs to contours[i]: swivel arc that is cut only in the first pass
    immediately before the contour (empty or missing: no lead-in).
    surface[i] belongs to contours[i] as well: per point whether the move to it runs on the
    surface of the material (tangential emulation, 05.12.2026). Empty or missing: the whole
    contour at cutting depth. A contour with flags plunges to the surface first and its
    lead-in runs on the surface.
    """

    alignment: list[Point]
    contours: list[list[Point]]
    lead_ins: list[list[Point]] = field(default_factory=list)
    surface: list[list[bool]] = field(default_factory=list)


@dataclass(frozen=True)
class CutSettings:
    maintenance_z: float
    knife_offset: Point


def _n(v: float) -> str:
    """Number with 3 decimals, without negative zero."""
    s = f"{v:.3f}"
    return "0.000" if s == "-0.000" else s


def _feed(v: float) -> str:
    return f"{v:.0f}"


def _comment_value(v: str) -> str:
    """Remove line breaks so that a value never injects a G-code line."""
    return " ".join(str(v).split())


_MOVE_WORD = re.compile(r"([XYZF])(-?\d+(?:\.\d+)?)")
# Assumption for the estimate: Z moves at most about 20 mm/s, even if F is higher.
Z_MAX_FEED = 1200


def _move_seconds(line: str, pos: dict[str, float | None]) -> float:
    """Duration of a G0/G1 from the body in seconds, without acceleration.

    pos holds X, Y, Z and the modal feed rate F and is carried forward. Unknown
    start coordinates (before the first move) count as distance 0.
    """
    if not line.startswith(("G0 ", "G1 ")):
        return 0.0
    words = {k: float(v) for k, v in _MOVE_WORD.findall(line)}
    if "F" in words:
        pos["F"] = words["F"]
    dist2 = 0.0
    z_only = "Z" in words and "X" not in words and "Y" not in words
    for axis in "XYZ":
        if axis in words:
            if pos[axis] is not None:
                dist2 += (words[axis] - pos[axis]) ** 2
            pos[axis] = words[axis]
    feed = pos["F"]
    if z_only and feed:
        feed = min(feed, Z_MAX_FEED)
    return 0.0 if not feed else math.sqrt(dist2) / feed * 60.0


def _with_progress(body: list[str]) -> list[str]:
    """Inserts M73 P<percent> R<remaining minutes> after move commands (01.12.2026).

    The printer reports mc_percent and mc_remaining_time from these commands. The basis is
    the estimated time from distance and feed rate of each move. A line is only added when
    percent or minutes change; 100 % only with the last command of the job.
    """
    pos: dict[str, float | None] = {"X": None, "Y": None, "Z": None, "F": None}
    times = [_move_seconds(line, pos) for line in body]
    total = sum(times)
    if total <= 0:
        return body
    out: list[str] = []
    elapsed = 0.0
    last = (0, math.ceil(total / 60))
    for line, seconds in zip(body, times):
        if line == "M73 P0 R0":
            out.append(f"M73 P0 R{last[1]}")
            continue
        out.append(line)
        if seconds <= 0:
            continue
        elapsed += seconds
        # Rounded so that rounding residues at the end do not produce an "R0" line before the end.
        rest = round(total - elapsed, 6)
        if rest <= 0:
            continue
        now = (min(int(elapsed * 100 / total), 99), math.ceil(rest / 60))
        if now != last:
            out.append(f"M73 P{now[0]} R{now[1]}")
            last = now
    return out


def generate_gcode(
    path: ToolPath,
    material: MaterialProfile,
    z_contact: float,
    z_travel: float,
    profile: MachineProfile,
    settings: CutSettings,
    header: dict[str, str],
) -> str:
    """Creates the job G-code and checks it with assert_safe before returning it."""

    leads = list(path.lead_ins) + [[]] * (len(path.contours) - len(path.lead_ins))
    surfaces = list(path.surface) + [[]] * (len(path.contours) - len(path.surface))
    cuts = [(c, lead, flags) for c, lead, flags in zip(path.contours, leads, surfaces) if c]
    contours = [c for c, _, _ in cuts]
    if not path.alignment and not contours:
        raise ValueError("job.empty")

    def xy(p: Point) -> tuple[str, str]:
        nx, ny = to_nozzle(p, settings.knife_offset)
        return _n(nx), _n(ny)

    def cut(points: list[Point], k: int, flags: list[bool] | None = None) -> list[str]:
        z = _n(
            cut_z(z_contact, material.preload, material.z_correction, k,
                  material.z_step_per_pass)
        )
        plunge = _feed(material.plunge_speed)
        if not flags:
            lines = [f"G1 Z{z} F{plunge}"]
            for p in points:
                x, y = xy(p)
                lines.append(f"G1 X{x} Y{y} Z{z} F{_feed(material.cut_speed)}")
            lines.append(f"G1 Z{_n(z_travel)}")
            return lines
        # Surface height relative to the first pass: the same pressure on the tip in every pass.
        zs = _n(cut_z(z_contact, material.preload, material.z_correction, 0,
                      material.z_step_per_pass) + material.swivel_lift)
        on_surface = True
        lines = [f"G1 Z{zs} F{plunge}"]
        for p, f in zip(points, flags):
            if f != on_surface:
                lines.append(f"G1 Z{zs if f else z} F{plunge}")
                on_surface = f
            x, y = xy(p)
            lines.append(f"G1 X{x} Y{y} Z{zs if f else z} F{_feed(material.cut_speed)}")
        lines.append(f"G1 Z{_n(z_travel)}")
        return lines

    travel = _n(z_travel)
    travel_f = _feed(material.travel_speed)
    maint = _n(settings.maintenance_z)
    body = [
        "M73 P0 R0",
        HEATER_OFF,
        *FANS_OFF,
        "G90",
        "G21",
        f"G1 Z{maint} F{LIFT_FEED}",
    ]
    first_cut = path.alignment or (cuts[0][1] + cuts[0][0] if cuts else None)
    if first_cut:
        x, y = xy(first_cut[0])
        body += [f"G0 X{x} Y{y} F{travel_f}", f"G1 Z{travel}"]
    if path.alignment:
        body += cut(path.alignment, 0)
    for contour, lead, surface in cuts:
        for k in range(material.passes):
            points = lead + contour if k == 0 else contour
            flags = None
            if surface:
                flags = ([True] * len(lead) if k == 0 else []) + list(surface)
            x, y = xy(points[0])
            body += [f"G0 X{x} Y{y} F{travel_f}", *cut(points, k, flags)]
    end_x, end_y = profile.job_end_xy
    body += [
        f"G1 Z{travel}",
        f"G0 X{_n(end_x)} Y{_n(end_y)} F{travel_f}",
        f"G1 Z{maint}",
        HEATER_OFF,
        *FANS_OFF,
        "M73 P100 R0",
    ]
    body = _with_progress(body)

    head = ["; HEADER_BLOCK_START"]
    head += [f"; {_comment_value(k)}: {_comment_value(v)}" for k, v in header.items()]
    head += ["; HEADER_BLOCK_END", "", "; CONFIG_BLOCK_START"]
    tail = ["; CONFIG_BLOCK_END", "", "; EXECUTABLE_BLOCK_START", *body,
            "; EXECUTABLE_BLOCK_END"]
    size = sum(len(ln.encode("utf-8")) + 1 for ln in (*head, *tail))
    padding = []
    while size + len(padding) * (len(PADDING_LINE) + 1) < MIN_GCODE_BYTES:
        padding.append(PADDING_LINE)
    gcode = "\n".join([*head, *padding, *tail]) + "\n"
    assert_safe(gcode)
    return gcode
