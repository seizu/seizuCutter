"""Drag knife compensation, overcut and alignment cut."""
import math
from collections.abc import Sequence

from seizucutter.geometry.model import Point

_MAX_ARC_STEP_DEG = 10.0


class NoRoomForAlignmentCut(Exception):
    """There is no room for the alignment cut next to the motif."""

    key = "job.no_room_alignment"


def clean(points: Sequence[Point], eps: float = 1e-6) -> list[Point]:
    """Removes duplicate points and zero-length segments (the first one stays)."""
    out: list[Point] = []
    for x, y in points:
        p = (float(x), float(y))
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) >= eps:
            out.append(p)
    return out


def add_overcut(points: Sequence[Point], length: float) -> list[Point]:
    """Appends the first length mm again for a closed contour.

    Open contours and length <= 0 stay unchanged.
    """
    pts = [(float(x), float(y)) for x, y in points]
    if length <= 0 or len(pts) < 3 or pts[0] != pts[-1]:
        return pts
    remaining = float(length)
    for a, b in zip(pts, pts[1:]):
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg == 0.0:
            continue
        if seg >= remaining:
            t = remaining / seg
            pts.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            return pts
        pts.append(b)
        remaining -= seg
    return pts


def compensate(points: Sequence[Point], offset: float, corner_angle_deg: float) -> list[Point]:
    """Offsets the path by the drag knife offset and rounds sharp corners with arcs."""
    pts = clean(points)
    if len(pts) < 2:
        return pts
    dirs: list[Point] = []
    for a, b in zip(pts, pts[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy)
        dirs.append((dx / n, dy / n))

    out: list[Point] = [(pts[0][0] + offset * dirs[0][0], pts[0][1] + offset * dirs[0][1])]
    for i, d in enumerate(dirs):
        p = pts[i + 1]
        out.append((p[0] + offset * d[0], p[1] + offset * d[1]))
        if i + 1 >= len(dirs):
            break
        nd = dirs[i + 1]
        w = _turn(d, nd)
        if abs(math.degrees(w)) > corner_angle_deg:
            out.extend(_arc(p, d, w, offset)[1:])
        else:
            out.append((p[0] + offset * nd[0], p[1] + offset * nd[1]))
    return out


def compensate_surface(
    points: Sequence[Point], offset: float, corner_angle_deg: float, corner_overcut: float
) -> tuple[list[Point], list[bool]]:
    """Like compensate, but sharp corners are swivelled on the surface (tangential emulation).

    Returns the holder path and per point whether the move to it runs on the surface (True)
    or at cutting depth (False). At a corner sharper than corner_angle_deg the edge is cut
    corner_overcut past the corner, then on the surface the knife swivels towards the start
    of the next edge, moves there and swivels into the new direction. The next edge starts
    corner_overcut before the corner, so both edges run past the corner. With
    corner_overcut 0 the swivel is the arc of compensate around the corner.
    """
    pts = clean(points)
    if len(pts) < 2:
        return pts, [False] * len(pts)
    dirs = [_unit(a, b) for a, b in zip(pts, pts[1:])]

    def holder(tip: Point, d: Point) -> Point:
        return (tip[0] + offset * d[0], tip[1] + offset * d[1])

    out: list[Point] = [holder(pts[0], dirs[0])]
    flags: list[bool] = [False]
    for i, d in enumerate(dirs):
        p = pts[i + 1]
        if i + 1 >= len(dirs):
            out.append(holder(p, d))
            flags.append(False)
            break
        nd = dirs[i + 1]
        w = _turn(d, nd)
        if abs(math.degrees(w)) <= corner_angle_deg:
            out += [holder(p, d), holder(p, nd)]
            flags += [False, False]
            continue
        o = max(0.0, corner_overcut)
        q1 = (p[0] + o * d[0], p[1] + o * d[1])
        q2 = (p[0] - o * nd[0], p[1] - o * nd[1])
        out.append(holder(q1, d))
        flags.append(False)
        if math.hypot(q2[0] - q1[0], q2[1] - q1[1]) < 1e-9:
            # No overcut or a reversal: swivel around the tip on the spot
            surface = _arc(q1, d, w, offset)[1:]
        else:
            v = _unit(q1, q2)
            surface = _arc(q1, d, _turn(d, v), offset)[1:]
            surface.append(holder(q2, v))
            surface += _arc(q2, v, _turn(v, nd), offset)[1:]
        out += surface
        flags += [True] * len(surface)
    return out, flags


def _turn(d: Point, nd: Point) -> float:
    """Signed angle from d to nd in radians, a reversal is always +180 degrees."""
    w = math.atan2(d[0] * nd[1] - d[1] * nd[0], d[0] * nd[0] + d[1] * nd[1])
    if abs(abs(w) - math.pi) < 1e-9:
        w = math.pi  # 180 degree reversal: direction fixed to +180 degrees
    return w


def _arc(p: Point, d: Point, w: float, offset: float) -> list[Point]:
    """Arc with radius offset around p, rotated by w from direction d, start and end included."""
    a0 = math.atan2(d[1], d[0])
    steps = max(1, math.ceil(abs(math.degrees(w)) / _MAX_ARC_STEP_DEG))
    return [
        (p[0] + offset * math.cos(a0 + w * k / steps), p[1] + offset * math.sin(a0 + w * k / steps))
        for k in range(steps + 1)
    ]


def _unit(a: Point, b: Point) -> Point:
    n = math.hypot(b[0] - a[0], b[1] - a[1])
    return ((b[0] - a[0]) / n, (b[1] - a[1]) / n)


def exit_direction(points: Sequence[Point]) -> Point | None:
    """Unit vector of the last segment with a length, i.e. the knife direction at the end."""
    pts = clean(points)
    if len(pts) < 2:
        return None
    return _unit(pts[-2], pts[-1])


def swivel_arc(
    points: Sequence[Point], blade_dir: Point | None, offset: float, corner_angle_deg: float
) -> list[Point]:
    """Swivel arc before the cut: turns the knife on the spot into the start direction.

    points is the uncompensated path, blade_dir the knife direction from the previous
    cut. The knife plunges at the start point plus offset in blade_dir, where the
    tip stands exactly on the start point with the old orientation. Then the
    holder moves along an arc with radius offset around the start point, as at corners in
    compensate. The last arc point is missing, it is the first point of
    compensate(points, ...). Empty if the swivel is not larger than
    corner_angle_deg or no direction is known.
    """
    pts = clean(points)
    if blade_dir is None or offset <= 0 or len(pts) < 2:
        return []
    w = _turn(blade_dir, _unit(pts[0], pts[1]))
    if abs(math.degrees(w)) <= corner_angle_deg:
        return []
    return _arc(pts[0], blade_dir, w, offset)[:-1]


def alignment_cut(
    area: tuple[float, float, float, float],
    motif_bounds: tuple[float, float, float, float],
    length: float = 5.0,
    gap: float = 3.0,
) -> list[Point]:
    """Line in +X next to the motif: below, left, right, above.

    area and result in knife coordinates.
    """
    ax0, ay0, ax1, ay1 = area
    mx0, my0, mx1, my1 = motif_bounds
    starts = [
        (mx0, my0 - gap),
        (mx0 - gap - length, my0),
        (mx1 + gap, my0),
        (mx0, my1 + gap),
    ]
    for sx, sy in starts:
        ex = sx + length
        if ax0 <= sx and ex <= ax1 and ay0 <= sy <= ay1:
            return [(float(sx), float(sy)), (float(ex), float(sy))]
    raise NoRoomForAlignmentCut("no room for the alignment cut")
