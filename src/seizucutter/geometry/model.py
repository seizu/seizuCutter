"""Data model for motifs in knife coordinates."""
from dataclasses import dataclass

Point = tuple[float, float]


@dataclass(frozen=True)
class Contour:
    """A contour made of points, optionally closed."""

    points: tuple[Point, ...]
    closed: bool


@dataclass(frozen=True)
class Motif:
    """A motif made of several contours."""

    contours: tuple[Contour, ...]

    def bounds(self) -> tuple[float, float, float, float]:
        """Bounding box as (xmin, ymin, xmax, ymax).

        Raises ValueError if the motif does not contain a single point.
        """
        xs = [x for c in self.contours for x, _ in c.points]
        ys = [y for c in self.contours for _, y in c.points]
        if not xs:
            raise ValueError("empty motif has no bounding box")
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass
class Placement:
    """Placement of a motif.

    x, y is the lower left corner of the bounding box after the
    transformation (knife coordinates).
    """

    x: float = 0.0
    y: float = 0.0
    rotation_deg: float = 0.0
    scale: float = 1.0
    mirror: bool = False
