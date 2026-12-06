"""Transformation of a motif according to its placement."""
import math

from seizucutter.geometry.model import Contour, Motif, Placement


def apply_placement(motif: Motif, placement: Placement) -> Motif:
    """Mirror, scale, rotate around the centre, then move the lower left corner to (x, y).

    Mirroring is done on the vertical axis through the centre of the
    bounding box.
    """
    xmin, ymin, xmax, ymax = motif.bounds()
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    cos_a = math.cos(math.radians(placement.rotation_deg))
    sin_a = math.sin(math.radians(placement.rotation_deg))

    def transform(point: tuple[float, float]) -> tuple[float, float]:
        dx, dy = point[0] - cx, point[1] - cy
        if placement.mirror:
            dx = -dx
        dx *= placement.scale
        dy *= placement.scale
        return (dx * cos_a - dy * sin_a, dx * sin_a + dy * cos_a)

    moved = Motif(
        tuple(
            Contour(tuple(transform(p) for p in c.points), c.closed)
            for c in motif.contours
        )
    )
    mx, my, _, _ = moved.bounds()
    ox, oy = placement.x - mx, placement.y - my
    return Motif(
        tuple(
            Contour(
                tuple((float(x + ox), float(y + oy)) for x, y in c.points),
                c.closed,
            )
            for c in moved.contours
        )
    )
