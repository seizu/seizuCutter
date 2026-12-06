"""Cutting order: inside before outside, then nearest neighbour."""
import math
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from itertools import accumulate

from shapely.geometry import LineString, Polygon

from seizucutter.geometry.model import Contour, Point

# Evaluation window for the start point of a contour without corners (per side, mm along
# the contour) and tolerance within which candidates count as equally straight.
_FLAT_WINDOW_MM = 2.0
_FLAT_TOLERANCE_DEG = 1.0


def _dist(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _shape(contour: Contour):
    if contour.closed and len(contour.points) >= 3:
        return Polygon(contour.points).buffer(0)
    return LineString(contour.points)


def _depths(contours: Sequence[Contour]) -> list[int]:
    shapes = [_shape(c) for c in contours]
    enclosers = [
        (i, s) for i, (c, s) in enumerate(zip(contours, shapes))
        if c.closed and isinstance(s, Polygon) and not s.is_empty
    ]
    depths = []
    for j, shape in enumerate(shapes):
        depths.append(
            sum(
                1
                for i, poly in enclosers
                if i != j and poly.contains(shape) and not poly.equals(shape)
            )
        )
    return depths


def contour_depths(contours: Sequence[Contour]) -> list[int]:
    """Per contour the number of closed contours around it (odd: a hole of the piece)."""
    return _depths(contours)


def _turns(points: Sequence[Point]) -> list[float]:
    """Change of direction in degrees (absolute) at each point of a closed contour.

    Duplicate points are skipped, a point equal to its predecessor has 0.
    """
    n = len(points)
    result = []
    for i in range(n):
        if n > 1 and points[i] == points[i - 1]:
            result.append(0.0)
            continue
        prev = next_ = None
        for k in range(1, n):
            q = points[(i - k) % n]
            if q != points[i]:
                prev = q
                break
        for k in range(1, n):
            q = points[(i + k) % n]
            if q != points[i]:
                next_ = q
                break
        if prev is None or next_ is None:
            result.append(0.0)
            continue
        a_in = math.atan2(points[i][1] - prev[1], points[i][0] - prev[0])
        a_out = math.atan2(next_[1] - points[i][1], next_[0] - points[i][0])
        turn = abs(math.degrees(a_out - a_in))
        result.append(min(turn, 360.0 - turn))
    return result


def _corner_indices(points: Sequence[Point], angle_deg: float) -> list[int]:
    """Indices of the points with a change of direction greater than angle_deg."""
    return [i for i, t in enumerate(_turns(points)) if t > angle_deg]


def _flat_start(points: Sequence[Point], pos: Point) -> tuple[Point, ...]:
    """Contour without corners: start on the straightest part, among equally straight ones the nearest.

    Candidates are all points and the midpoints of all segments. The score is the
    sum of the changes of direction within _FLAT_WINDOW_MM before and after the
    candidate (along the contour). If the start lies on a segment midpoint, a point
    is inserted there. Returns: points from the start point on.
    """
    pts = list(points)
    n = len(pts)
    turns = _turns(pts)
    seg = [_dist(pts[i], pts[(i + 1) % n]) for i in range(n)]
    total = sum(seg)
    s_vertex = list(accumulate([0.0] + seg[:-1]))

    # Candidates: (arc length, point, index of the segment or point, is midpoint)
    cands = [(s_vertex[i], pts[i], i, False) for i in range(n)]
    cands += [
        (s_vertex[i] + seg[i] / 2, _mid(pts[i], pts[(i + 1) % n]), i, True)
        for i in range(n) if seg[i] > 0.0
    ]
    if total <= 2 * _FLAT_WINDOW_MM:
        scores = [0.0] * len(cands)
    else:
        # Points three times (one lap before, current, one lap after) for closing the ring
        s_ext = [s - total for s in s_vertex] + s_vertex + [s + total for s in s_vertex]
        prefix = [0.0, *accumulate(turns * 3)]
        scores = []
        for s, *_ in cands:
            lo = bisect_left(s_ext, s - _FLAT_WINDOW_MM)
            hi = bisect_right(s_ext, s + _FLAT_WINDOW_MM)
            scores.append(prefix[hi] - prefix[lo])
    limit = min(scores) + _FLAT_TOLERANCE_DEG
    best = min(
        (c for c, sc in zip(cands, scores) if sc <= limit),
        key=lambda c: _dist(pos, c[1]),
    )
    _, point, i, is_mid = best
    if is_mid:
        return (point, *pts[i + 1:], *pts[: i + 1])
    return tuple(pts[i:] + pts[:i])


def _mid(a: Point, b: Point) -> Point:
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


def _start_options(contour: Contour, pos: Point, corner_angle_deg: float):
    """Returns (distance, contour in cutting direction, end position)."""
    pts = contour.points
    if not contour.closed:
        fwd = (_dist(pos, pts[0]), contour, pts[-1])
        rev_c = Contour(tuple(reversed(pts)), False)
        rev = (_dist(pos, pts[-1]), rev_c, pts[0])
        return min(fwd, rev, key=lambda t: t[0])
    corners = _corner_indices(pts, corner_angle_deg)
    if not corners:
        rotated = Contour(_flat_start(pts, pos), True)
        return (_dist(pos, rotated.points[0]), rotated, rotated.points[0])
    best = min(corners, key=lambda i: _dist(pos, pts[i]))
    rotated = Contour(pts[best:] + pts[:best], True)
    return (_dist(pos, pts[best]), rotated, pts[best])


def order_contours(
    contours: Sequence[Contour], start: Point, corner_angle_deg: float = 30.0
) -> list[Contour]:
    """Deepest contours first, per depth nearest neighbour from the current position."""
    contours = [c for c in contours if len(c.points) >= 2]
    depths = _depths(contours)
    result: list[Contour] = []
    pos = start
    for depth in sorted(set(depths), reverse=True):
        remaining = [c for c, d in zip(contours, depths) if d == depth]
        while remaining:
            options = [_start_options(c, pos, corner_angle_deg) for c in remaining]
            k = min(range(len(options)), key=lambda i: options[i][0])
            _, chosen, pos = options[k]
            result.append(chosen)
            del remaining[k]
    return result
