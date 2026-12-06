"""Corner mode C: split a contour at its sharp corners into parts cut one by one.

Every part runs past the corners at its ends, so the parts cross there and the knife,
which needs a short way to align after plunging, cuts the corner through (test cut
05.12.2026: 0.5 mm past the corner left no tabs, 0.2 mm left small ones).
"""
import math
from collections.abc import Sequence
from dataclasses import dataclass

from seizucutter.geometry.dragknife import clean
from seizucutter.geometry.model import Point

# Kinds of part ends
OUTER = "outer"    # outer corner of the piece, the plunge mark lies in the waste
INNER = "inner"    # inner corner of the piece
CORNER = "corner"  # corner of an open line, no inside known
END = "end"        # end of an open line, not extended


@dataclass(frozen=True)
class Part:
    """Tip path of one part with its extensions, and the kinds of its two ends."""

    points: tuple[Point, ...]
    start: str
    end: str


def _turn(a: Point, b: Point, c: Point) -> float:
    """Signed change of direction at b in degrees, positive to the left."""
    a_in = math.atan2(b[1] - a[1], b[0] - a[0])
    a_out = math.atan2(c[1] - b[1], c[0] - b[0])
    w = math.degrees(a_out - a_in)
    while w > 180.0:
        w -= 360.0
    while w <= -180.0:
        w += 360.0
    return w


def _area(points: Sequence[Point]) -> float:
    """Signed area (shoelace), positive for counter-clockwise."""
    n = len(points)
    return 0.5 * sum(
        points[i][0] * points[(i + 1) % n][1] - points[(i + 1) % n][0] * points[i][1] for i in range(n)
    )


def _unit(a: Point, b: Point) -> Point:
    n = math.hypot(b[0] - a[0], b[1] - a[1])
    return ((b[0] - a[0]) / n, (b[1] - a[1]) / n)


def _extend(points: list[Point], start: float, end: float) -> tuple[Point, ...]:
    """Lengthens the first and the last segment by start and end mm along their direction."""
    pts = list(points)
    if start > 0:
        d = _unit(pts[0], pts[1])
        pts.insert(0, (pts[0][0] - start * d[0], pts[0][1] - start * d[1]))
    if end > 0:
        d = _unit(pts[-2], pts[-1])
        pts.append((pts[-1][0] + end * d[0], pts[-1][1] + end * d[1]))
    return tuple(pts)


def split_at_corners(
    points: Sequence[Point],
    closed: bool,
    corner_angle_deg: float,
    outer_extension: float,
    inner_extension: float,
    hole: bool = False,
) -> list[Part] | None:
    """Parts between the corners sharper than corner_angle_deg, None without such a corner.

    Closed contours: a corner is outer if the piece is convex there. For a hole (hole=True,
    the piece lies outside the contour) inside and outside swap. Open lines: corners are
    extended by outer_extension, the two line ends stay as they are.
    """
    pts = clean(points)
    if closed and len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    n = len(pts)
    if n < 3:
        return None
    ext = {OUTER: outer_extension, INNER: inner_extension, CORNER: outer_extension, END: 0.0}

    if not closed:
        kinds = {
            i: CORNER for i in range(1, n - 1) if abs(_turn(pts[i - 1], pts[i], pts[i + 1])) > corner_angle_deg
        }
        if not kinds:
            return None
        cuts = [0, *sorted(kinds), n - 1]
        kinds[0] = kinds[n - 1] = END
        return [
            Part(_extend(pts[a:b + 1], ext[kinds[a]], ext[kinds[b]]), kinds[a], kinds[b])
            for a, b in zip(cuts, cuts[1:])
        ]

    ccw = _area(pts) > 0
    kinds = {}
    for i in range(n):
        w = _turn(pts[i - 1], pts[i], pts[(i + 1) % n])
        if abs(w) > corner_angle_deg:
            convex = (w > 0) == ccw
            kinds[i] = OUTER if convex != hole else INNER
    if not kinds:
        return None
    corners = sorted(kinds)
    parts = []
    for j, a in enumerate(corners):
        b = corners[(j + 1) % len(corners)]
        span = [pts[(a + k) % n] for k in range((b - a) % n or n)] + [pts[b]]
        parts.append(Part(_extend(span, ext[kinds[a]], ext[kinds[b]]), kinds[a], kinds[b]))
    return parts


def order_parts(parts: Sequence[Part], pos: Point) -> list[tuple[Point, ...]]:
    """Nearest neighbour from pos. A part with exactly one outer end starts there."""
    remaining = list(parts)
    result: list[tuple[Point, ...]] = []
    while remaining:
        options = []
        for k, part in enumerate(remaining):
            fwd, rev = part.points, tuple(reversed(part.points))
            if part.start == OUTER and part.end != OUTER:
                ways = [fwd]
            elif part.end == OUTER and part.start != OUTER:
                ways = [rev]
            else:
                ways = [fwd, rev]
            for way in ways:
                options.append((math.hypot(way[0][0] - pos[0], way[0][1] - pos[1]), k, way))
        _, k, way = min(options, key=lambda o: o[0])
        result.append(way)
        pos = way[-1]
        del remaining[k]
    return result
