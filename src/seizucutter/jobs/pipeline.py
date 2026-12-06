"""Job pipeline: from the placed motif to the checked .gcode.3mf (spec 11 and 12)."""

import math
from dataclasses import dataclass, replace
from datetime import datetime

import seizucutter
from seizucutter.config.calibration import Calibration
from seizucutter.config.materials import MaterialProfile, check_swivel
from seizucutter.config.settings import AppSettings
from seizucutter.gcode.generator import CutSettings, ToolPath, generate_gcode
from seizucutter.gcode.package3mf import build_3mf, job_file_name
from seizucutter.gcode.safety import assert_safe, check_moves
from seizucutter.geometry.dragknife import (
    add_overcut,
    alignment_cut,
    compensate,
    compensate_surface,
    exit_direction,
    swivel_arc,
)
from seizucutter.geometry.corners import order_parts, split_at_corners
from seizucutter.geometry.model import Motif, Placement, Point
from seizucutter.geometry.ordering import contour_depths, order_contours
from seizucutter.geometry.transform import apply_placement
from seizucutter.machine.limits import Violation, effective_area, maintenance_height
from seizucutter.machine.offset import knife_area
from seizucutter.machine.profile import MachineProfile
from seizucutter.machine.zsafety import check_spring, min_z, travel_z


@dataclass(frozen=True)
class JobArtifact:
    """Result of build_job.

    With violations data and gcode are empty, preview and violations are filled.
    preview is the tool path in knife coordinates, violations are
    in knife coordinates as well (axes without a value stay None).
    """

    file_name: str
    data: bytes
    gcode: str
    preview: ToolPath
    est_seconds: float
    violations: list[Violation]


def _length(points: list[Point]) -> float:
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def estimate_seconds(
    path: ToolPath, material: MaterialProfile, travel_lift: float = 3.0
) -> float:
    """Rough runtime estimate in seconds (distances in mm, speeds in mm/min).

    Model: the alignment cut is cut once, each contour material.passes
    times. Per cut one move with travel_speed from the last position to the
    start of the cut (first cut: no move), cutting the length with
    cut_speed and a plunge by travel_lift with plunge_speed. Acceleration,
    lifting and parking are not taken into account.
    """
    cuts = [(path.alignment, 1)] if path.alignment else []
    cuts += [(c, material.passes) for c in path.contours if c]
    pos: Point | None = None
    minutes = 0.0
    for points, passes in cuts:
        for _ in range(passes):
            if pos is not None:
                minutes += math.dist(pos, points[0]) / material.travel_speed
            minutes += _length(points) / material.cut_speed
            minutes += travel_lift / material.plunge_speed
            pos = points[-1]
    return minutes * 60.0


def _to_knife_violation(v: Violation, knife_offset: Point) -> Violation:
    """Converts X and Y of a violation from nozzle to knife coordinates."""
    dx, dy = knife_offset
    return replace(
        v,
        x=None if v.x is None else v.x + dx,
        y=None if v.y is None else v.y + dy,
    )


def build_job(
    motif: Motif,
    placement: Placement,
    material: MaterialProfile,
    cal: Calibration,
    profile: MachineProfile,
    settings: AppSettings,
    now: datetime,
) -> JobArtifact:
    """Creates the job. The finished path in nozzle coordinates is checked, not the motif."""
    if cal.z_contact is None:
        raise ValueError("job.no_z_calibration")
    check_spring(material.preload, material.passes, material.z_step_per_pass, settings)
    if not any(c.points for c in motif.contours):
        raise ValueError("job.empty")
    if material.corner_mode == "B":
        check_swivel(material)

    placed = apply_placement(motif, placement)
    area = knife_area(effective_area(profile, cal.soft), cal.knife_offset)
    # Mandatory (spec 11): NoRoomForAlignmentCut is not caught.
    line = alignment_cut(area, placed.bounds())
    alignment = compensate(line, material.drag_offset, material.corner_angle_deg)

    contours: list[list[Point]] = []
    lead_ins: list[list[Point]] = []
    surface: list[list[bool]] = []
    # Knife direction when plunging: end of the previous cut, the alignment cut first.
    blade = exit_direction(line)
    pos = line[-1]
    ordered = order_contours(placed.contours, pos, material.corner_angle_deg)
    holes = [d % 2 == 1 for d in contour_depths(ordered)] if material.corner_mode == "C" else []
    for i, c in enumerate(ordered):
        pieces = None
        if material.corner_mode == "C":
            # Corner mode C (05.12.2026): one cut per part between sharp corners, lifted in between.
            parts = split_at_corners(
                c.points, c.closed, material.corner_angle_deg,
                material.corner_extension, material.inner_extension, holes[i],
            )
            if parts:
                pieces = [list(p) for p in order_parts(parts, pos)]
        if pieces is None:
            pts = list(c.points)
            if c.closed:
                pts = add_overcut(pts + [pts[0]], material.overcut)
            pieces = [pts]
        for pts in pieces:
            lead_ins.append(
                swivel_arc(pts, blade, material.drag_offset, material.corner_angle_deg)
            )
            if material.corner_mode == "B":
                cut, flags = compensate_surface(
                    pts, material.drag_offset, material.corner_angle_deg, material.corner_overcut
                )
                contours.append(cut)
                surface.append(flags)
            else:
                contours.append(compensate(pts, material.drag_offset, material.corner_angle_deg))
                surface.append([])
            blade = exit_direction(pts) or blade
            pos = pts[-1]
    path = ToolPath(alignment, contours, lead_ins, surface)

    maintenance = maintenance_height(settings.maintenance_z, profile)
    header = {
        "version": seizucutter.__version__,
        "material": material.name,
        "created": now.isoformat(timespec="seconds"),
    }
    gcode = generate_gcode(
        path,
        material,
        cal.z_contact,
        travel_z(cal.z_contact, settings.travel_lift),
        profile,
        CutSettings(maintenance, cal.knife_offset),
        header,
    )
    assert_safe(gcode)
    found = check_moves(
        gcode, profile, cal.soft, min_z(settings, cal.z_contact), maintenance
    )
    violations = [_to_knife_violation(v, cal.knife_offset) for v in found]
    est = estimate_seconds(path, material, settings.travel_lift)
    name = job_file_name(now)
    if violations:
        return JobArtifact(name, b"", "", path, est, violations)
    return JobArtifact(name, build_3mf(gcode), gcode, path, est, [])
