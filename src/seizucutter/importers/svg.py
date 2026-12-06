"""SVG import with svgelements. Output in millimetres, Y mirrored."""
import io
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from svgelements import (
    SVG,
    Arc,
    Close,
    CubicBezier,
    Line,
    Move,
    Path as SvgPath,
    QuadraticBezier,
    Shape,
    Text,
)

from seizucutter.importers import ImportFailed
from seizucutter.geometry.model import Contour, Motif, Point

PPI = 96.0
MM_PER_PX = 25.4 / PPI
_SVG_NS = "http://www.w3.org/2000/svg"
_NOT_RENDERED = {"symbol", "clipPath", "mask", "marker", "pattern"}
_MAX_STEPS = 10000


@dataclass(frozen=True)
class SvgResult:
    motif: Motif
    warnings: tuple[str, ...]


def _steps(second_deriv_bound: float, tol: float) -> int:
    """Pieces so that the chord deviation stays <= tol (dev <= M / (8 n^2))."""
    if second_deriv_bound <= 0:
        return 1
    n = math.ceil(math.sqrt(second_deriv_bound / (8.0 * tol)))
    return max(1, min(n, _MAX_STEPS))


def _dd(a, b, c) -> float:
    return math.hypot(a.x - 2 * b.x + c.x, a.y - 2 * b.y + c.y)


def _flatten(seg, tol: float) -> list[tuple[float, float]]:
    """Points after the start point up to and including the end point."""
    if isinstance(seg, Line):
        return [(float(seg.end.x), float(seg.end.y))]
    if isinstance(seg, Arc):
        parts = list(seg.as_cubic_curves())
        pts: list[tuple[float, float]] = []
        for p in parts:
            pts.extend(_flatten(p, tol))
        return pts
    if isinstance(seg, QuadraticBezier):
        n = _steps(2 * _dd(seg.start, seg.control, seg.end), tol)
    elif isinstance(seg, CubicBezier):
        n = _steps(6 * max(_dd(seg.start, seg.control1, seg.control2),
                           _dd(seg.control1, seg.control2, seg.end)), tol)
    else:
        return [(float(seg.end.x), float(seg.end.y))]
    out = []
    for i in range(1, n + 1):
        p = seg.point(i / n)
        out.append((float(p.x), float(p.y)))
    return out


def _subpaths(path: SvgPath, tol_px: float) -> list[tuple[list[tuple[float, float]], bool]]:
    result = []
    pts: list[tuple[float, float]] = []
    closed = False

    def flush() -> None:
        nonlocal pts, closed
        if len(pts) >= 2:
            result.append((pts, closed))
        pts, closed = [], False

    for seg in path:
        if isinstance(seg, Move):
            flush()
            if seg.end is not None:
                pts = [(float(seg.end.x), float(seg.end.y))]
        elif isinstance(seg, Close):
            if pts:
                closed = True
                flush()
        else:
            if not pts and seg.start is not None:
                pts = [(float(seg.start.x), float(seg.start.y))]
            pts.extend(_flatten(seg, tol_px))
    flush()
    return result


def _hide_unrendered(root: ET.Element) -> None:
    """Moves containers that are not drawn into a defs so that only <use> renders them."""
    for parent in list(root.iter()):
        for i, child in enumerate(list(parent)):
            if isinstance(child.tag, str) and child.tag.rsplit("}", 1)[-1] in _NOT_RENDERED:
                wrapper = ET.Element(f"{{{_SVG_NS}}}defs")
                parent.remove(child)
                wrapper.append(child)
                parent.insert(i, wrapper)


def _visible(el) -> bool:
    values = el.values
    return (values.get("display") != "none"
            and values.get("visibility") not in ("hidden", "collapse"))


def import_svg(path: Path, tolerance: float = 0.05) -> SvgResult:
    """Reads an SVG file. Every path (even filled-only ones) becomes a cutting line."""
    try:
        for prefix, uri in (("", _SVG_NS), ("xlink", "http://www.w3.org/1999/xlink")):
            ET.register_namespace(prefix, uri)
        tree = ET.parse(str(path))
        _hide_unrendered(tree.getroot())
        buf = io.BytesIO()
        tree.write(buf, encoding="utf-8", xml_declaration=True)
        buf.seek(0)
        svg = SVG.parse(buf, ppi=PPI)
    except Exception as exc:
        raise ImportFailed("import.invalid", str(exc)) from exc
    if not isinstance(svg, SVG):
        # Foreign root (for example <foo/>): svgelements then returns no SVG document.
        raise ImportFailed("import.invalid", f"no SVG root: {type(svg).__name__}")

    tol_px = tolerance / MM_PER_PX
    warnings: list[str] = []
    raw: list[tuple[list[tuple[float, float]], bool]] = []
    try:
        height_px = svg.height if svg.height is not None else 0.0
        for el in svg.elements():
            if isinstance(el, Text):
                if "svg.text_ignored" not in warnings:
                    warnings.append("svg.text_ignored")
            elif isinstance(el, Shape) and _visible(el):
                p = el if isinstance(el, SvgPath) else SvgPath(el)
                raw.extend(_subpaths(p, tol_px))
    except (AttributeError, TypeError) as exc:
        # Unexpected structure of the file, not a program error of the UI (final review M10).
        raise ImportFailed("import.invalid", f"{type(exc).__name__}: {exc}") from exc

    all_y = [y for pts, _ in raw for _, y in pts]
    if not all_y:
        raise ImportFailed("import.empty")
    if not height_px:
        height_px = max(all_y)

    contours = []
    for pts, closed in raw:
        out: list[Point] = [(x * MM_PER_PX, (height_px - y) * MM_PER_PX) for x, y in pts]
        if closed and len(out) > 1 and out[0] == out[-1]:
            out.pop()
        contours.append(Contour(tuple(out), closed))
    return SvgResult(Motif(tuple(contours)), tuple(warnings))
