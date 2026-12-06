"""STL import with cross section. Units are those of the STL (millimetres)."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import shapely
import trimesh
from shapely.geometry import LineString

from seizucutter.geometry.model import Contour, Motif, Point
from seizucutter.importers import ImportFailed


@dataclass(frozen=True)
class StlModel:
    mesh: trimesh.Trimesh
    z_min: float
    z_max: float


def load_stl(path: Path) -> StlModel:
    """Reads an STL file. Invalid or empty files yield ImportFailed."""
    try:
        mesh = trimesh.load(str(path), file_type="stl", force="mesh")
    except Exception as exc:
        raise ImportFailed("stl.invalid", str(exc)) from exc
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        raise ImportFailed("stl.invalid")
    return StlModel(
        mesh=mesh,
        z_min=float(mesh.bounds[0][2]),
        z_max=float(mesh.bounds[1][2]),
    )


def _ring(coords) -> Contour:
    pts = [(float(x), float(y)) for x, y in coords]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    return Contour(points=tuple(pts), closed=True)


def _cut_height(model: StlModel, z: float) -> float:
    """Cutting height. If z lies on a vertex height (face, bottom, top), the
    section is ambiguous; then the cut is made just beside it (at the maximum below)."""
    if not np.any(np.abs(model.mesh.vertices[:, 2] - z) <= 1e-9):
        return z
    d = min(1e-3, (model.z_max - model.z_min) / 1000.0)
    return z - d if z + d > model.z_max else z + d


def section(model: StlModel, z: float) -> Motif:
    """Cross section at height z. All rings of all polygons as closed contours.

    The section segments come directly from trimesh.intersections and are joined into
    rings with shapely (trimesh.Path needs scipy for that).
    """
    if not (model.z_min <= z <= model.z_max):
        raise ValueError(f"z={z} outside [{model.z_min}, {model.z_max}]")
    z_cut = _cut_height(model, z)
    segments = trimesh.intersections.mesh_plane(
        model.mesh,
        plane_normal=(0.0, 0.0, 1.0),
        plane_origin=(0.0, 0.0, z_cut),
        return_faces=False,
    )
    if len(segments) == 0:
        raise ImportFailed("stl.empty_section")
    # Round to nanometres so that shared edges reliably yield the same nodes.
    xy = np.round(np.asarray(segments)[:, :, :2], 6)
    lines = [LineString(seg) for seg in xy if not np.array_equal(seg[0], seg[1])]
    merged = shapely.line_merge(shapely.union_all(lines))
    parts = getattr(merged, "geoms", [merged])
    if any(part.geom_type != "LineString" or not part.is_ring for part in parts):
        raise ImportFailed("stl.open_contour")
    contours = [_ring(part.coords) for part in parts]
    contours = [c for c in contours if len(c.points) >= 3]
    if not contours:
        raise ImportFailed("stl.empty_section")
    return Motif(contours=tuple(contours))
