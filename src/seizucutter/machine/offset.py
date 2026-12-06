"""Conversion between nozzle and knife coordinates (spec 9.4).

Knife coordinates = nozzle coordinates + knife_offset, where knife_offset
is the difference knife minus nozzle.
"""

from seizucutter.geometry.model import Point


def to_nozzle(p: Point, knife_offset: Point) -> Point:
    """Converts a knife point into a nozzle position."""
    return (p[0] - knife_offset[0], p[1] - knife_offset[1])


def to_knife(p: Point, knife_offset: Point) -> Point:
    """Converts a nozzle position into a knife point."""
    return (p[0] + knife_offset[0], p[1] + knife_offset[1])


def knife_area(
    area: tuple[float, float, float, float], knife_offset: Point
) -> tuple[float, float, float, float]:
    """Shifts an area (xmin, ymin, xmax, ymax) from nozzle coordinates.

    The result is the area in knife coordinates that the knife tip
    may reach.
    """
    xmin, ymin, xmax, ymax = area
    dx, dy = knife_offset
    return (xmin + dx, ymin + dy, xmax + dx, ymax + dy)
