"""Native PDF geometry and text extraction (no rasterisation).

Uses pdfminer.six's content-stream interpreter with a custom device that keeps
every painted path together with the current transformation matrix and dash
state. That gives us, in unrotated PDF user space:

* straight stroke pieces (``Segment``) with width and dash pattern;
* closed curved sub-paths that look like circles (grid bubbles);
* small closed rectangles/hexagons (rectangular grid labels);
* individual glyphs with their reading direction, grouped into words.

Thin *filled* rectangles are also turned into segments, because many CAD
exporters draw lines as filled slivers.
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass

from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LTChar, LTFigure, LTImage, LTPage
from pdfminer.pdfdocument import PDFDocument
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser
from pdfminer.utils import apply_matrix_pt

from .primitives import Circle, PageFrame, PageGeometry, Segment, TextItem


class PageNotFound(Exception):
    pass


@dataclass
class _Path:
    ctm: tuple
    linewidth: float
    dash: tuple[float, ...]
    stroke: bool
    fill: bool
    ops: list


class _CollectingDevice(PDFPageAggregator):
    """Aggregator that additionally records raw paths with their CTM."""

    def __init__(self, rsrcmgr: PDFResourceManager) -> None:
        super().__init__(rsrcmgr, laparams=None)
        self.paths: list[_Path] = []

    def paint_path(self, gstate, stroke, fill, evenodd, path) -> None:  # noqa: D401
        if not stroke and not fill:
            return
        dash: tuple[float, ...] = ()
        try:
            raw = gstate.dash[0] if gstate.dash else ()
            dash = tuple(float(v) for v in (raw or ()) if float(v) >= 0)
            if dash and not any(dash):
                dash = ()
        except (TypeError, ValueError):
            dash = ()
        self.paths.append(
            _Path(
                ctm=tuple(self.ctm),
                linewidth=float(gstate.linewidth or 0),
                dash=dash,
                stroke=bool(stroke),
                fill=bool(fill),
                ops=list(path),
            )
        )


def _ctm_scale(ctm: tuple) -> float:
    a, b, c, d = ctm[:4]
    return math.sqrt(abs(a * d - b * c)) or 1.0


def _subpaths(ops: list) -> list[list]:
    result: list[list] = []
    current: list = []
    for op in ops:
        if op[0] == "m" and current:
            result.append(current)
            current = []
        current.append(op)
    if current:
        result.append(current)
    return result


def _bezier_points(p0, p1, p2, p3, steps: int = 6):
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1 - t
        yield (
            mt**3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t**3 * p3[0],
            mt**3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t**3 * p3[1],
        )


def _flatten(subpath: list, ctm: tuple, offset: tuple[float, float]):
    """Return (points, straight_edges, curve_count, closed) in PDF space."""

    def tx(x, y):
        px, py = apply_matrix_pt(ctm, (float(x), float(y)))
        return (px + offset[0], py + offset[1])

    points: list[tuple[float, float]] = []
    edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
    curves = 0
    closed = False
    start = None
    current = None
    for op in subpath:
        kind = op[0]
        if kind == "m":
            current = tx(op[1], op[2])
            start = current
            points.append(current)
        elif kind == "l" and current is not None:
            nxt = tx(op[1], op[2])
            edges.append((current, nxt))
            points.append(nxt)
            current = nxt
        elif kind in ("c", "v", "y") and current is not None:
            if kind == "c":
                c1, c2, end = tx(op[1], op[2]), tx(op[3], op[4]), tx(op[5], op[6])
            elif kind == "v":
                c1, c2, end = current, tx(op[1], op[2]), tx(op[3], op[4])
            else:
                c1, c2, end = tx(op[1], op[2]), tx(op[3], op[4]), tx(op[3], op[4])
            points.extend(_bezier_points(current, c1, c2, end))
            curves += 1
            current = end
        elif kind == "h" and current is not None and start is not None:
            if math.hypot(current[0] - start[0], current[1] - start[1]) > 1e-6:
                edges.append((current, start))
            closed = True
            current = start
    if start is not None and current is not None and not closed:
        if len(points) > 2 and math.hypot(current[0] - start[0], current[1] - start[1]) < 0.5:
            closed = True
    return points, edges, curves, closed


def _round_shape(points: list[tuple[float, float]]) -> tuple[float, float, float] | None:
    """Centre and radius when a closed outline is close to a circle."""
    if len(points) < 8:
        return None
    cx = sum(p[0] for p in points) / len(points)
    cy = sum(p[1] for p in points) / len(points)
    radii = [math.hypot(p[0] - cx, p[1] - cy) for p in points]
    mean = sum(radii) / len(radii)
    if mean <= 0:
        return None
    spread = (max(radii) - min(radii)) / mean
    if spread > 0.18:
        return None
    return cx, cy, mean


def _polygon_box(points):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _char_items(layout: LTPage, offset: tuple[float, float]) -> tuple[list[TextItem], float]:
    chars: list[TextItem] = []
    image_area = 0.0

    def walk(node):
        nonlocal image_area
        for child in node:
            if isinstance(child, LTChar):
                a, b = child.matrix[:2]
                angle = math.degrees(math.atan2(b, a)) % 360.0
                text = child.get_text()
                if not text:
                    continue
                cx = (child.x0 + child.x1) / 2 + offset[0]
                cy = (child.y0 + child.y1) / 2 + offset[1]
                # The glyph box is (0, descent)-(adv, descent + fontsize) in
                # text space; recover its true advance and height on the page
                # from the axis-aligned box, whatever the rotation.
                box_w, box_h = abs(child.x1 - child.x0), abs(child.y1 - child.y0)
                advance = abs(child.adv) * math.hypot(a, b)
                cos_t, sin_t = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
                if sin_t > 0.3:
                    height = (box_w - advance * cos_t) / sin_t
                else:
                    height = (box_h - advance * sin_t) / max(cos_t, 1e-6)
                if not math.isfinite(height) or height <= 0:
                    height = max(box_w, box_h)
                chars.append(
                    TextItem(
                        text=text,
                        cx=cx,
                        cy=cy,
                        height=height,
                        width=max(advance, 0.1),
                        angle=angle,
                    )
                )
            elif isinstance(child, LTImage):
                image_area += max(0.0, child.width) * max(0.0, child.height)
            elif isinstance(child, LTFigure):
                walk(child)

    walk(layout)
    return chars, image_area


def group_words(chars: list[TextItem]) -> list[TextItem]:
    """Group glyphs into words using their own reading direction."""
    remaining = [c for c in chars if c.text.strip()]
    words: list[TextItem] = []
    # Bucket by direction so rotated labels group correctly.
    buckets: dict[int, list[TextItem]] = {}
    for char in remaining:
        buckets.setdefault(int(round(char.angle / 5.0)) % 72, []).append(char)
    for bucket in buckets.values():
        angle = sum(c.angle for c in bucket) / len(bucket)
        rad = math.radians(angle)
        ux, uy = math.cos(rad), math.sin(rad)

        def along(item):
            return item.cx * ux + item.cy * uy

        def perp(item):
            return -item.cx * uy + item.cy * ux

        ordered = sorted(bucket, key=lambda item: (round(perp(item) / max(item.height * 0.5, 0.5)), along(item)))
        used = [False] * len(ordered)
        for i, first in enumerate(ordered):
            if used[i]:
                continue
            used[i] = True
            group = [first]
            last = first
            changed = True
            while changed:
                changed = False
                best = None
                best_gap = None
                for j, cand in enumerate(ordered):
                    if used[j]:
                        continue
                    if abs(perp(cand) - perp(last)) > 0.35 * max(last.height, cand.height):
                        continue
                    ratio = max(cand.height, last.height) / max(min(cand.height, last.height), 1e-6)
                    if ratio > 1.6:
                        continue
                    gap = along(cand) - along(last) - (cand.width + last.width) / 2
                    if gap < -0.6 * last.height or gap > 0.35 * max(last.height, cand.height):
                        continue
                    if along(cand) <= along(last):
                        continue
                    if best_gap is None or gap < best_gap:
                        best, best_gap = j, gap
                if best is not None:
                    used[best] = True
                    group.append(ordered[best])
                    last = ordered[best]
                    changed = True
            text = "".join(c.text for c in group)
            cx = sum(c.cx for c in group) / len(group)
            cy = sum(c.cy for c in group) / len(group)
            span = along(group[-1]) - along(group[0]) + (group[0].width + group[-1].width) / 2
            words.append(
                TextItem(
                    text=text,
                    cx=cx,
                    cy=cy,
                    height=max(c.height for c in group),
                    width=max(span, group[0].width),
                    angle=angle % 360.0,
                    source="pdf_text",
                )
            )
    return words


def extract_vector_with_paths(
    pdf_bytes: bytes, page_number: int, min_bubble_pt: float, max_bubble_pt: float
):
    """Extract native geometry and return the raw paths from the same parse.

    Returning the collected paths lets the benchmark curve extractor reuse the
    single pdfminer page interpretation instead of parsing the page twice.
    """
    parser = PDFParser(io.BytesIO(pdf_bytes))
    document = PDFDocument(parser)
    page = None
    for index, candidate in enumerate(PDFPage.create_pages(document), start=1):
        if index == page_number:
            page = candidate
            break
    if page is None:
        raise PageNotFound(f"Page {page_number} does not exist in this PDF.")

    media = [float(v) for v in page.mediabox]
    crop = [float(v) for v in (page.cropbox or page.mediabox)]
    frame = PageFrame(
        x=min(crop[0], crop[2]),
        y=min(crop[1], crop[3]),
        width=abs(crop[2] - crop[0]),
        height=abs(crop[3] - crop[1]),
    )
    # Stored coordinates are against the *unrotated* page; stop pdfminer from
    # applying /Rotate, and undo its MediaBox-origin translation below.
    page.rotate = 0
    offset = (min(media[0], media[2]), min(media[1], media[3]))

    rsrcmgr = PDFResourceManager(caching=True)
    device = _CollectingDevice(rsrcmgr)
    interpreter = PDFPageInterpreter(rsrcmgr, device)
    interpreter.process_page(page)
    layout = device.get_result()

    geometry = PageGeometry(frame=frame)
    r_min, r_max = min_bubble_pt, max_bubble_pt

    for path in device.paths:
        scale = _ctm_scale(path.ctm)
        width = path.linewidth * scale
        dash = tuple(v * scale for v in path.dash)
        for sub in _subpaths(path.ops):
            points, edges, curves, closed = _flatten(sub, path.ctm, offset)
            if not points:
                continue
            x0, y0, x1, y1 = _polygon_box(points)
            w, h = x1 - x0, y1 - y0

            # Round closed outlines -> bubble candidates (stroked or filled).
            if closed and (curves >= 2 or len(edges) >= 8):
                round_shape = _round_shape(points)
                if round_shape and r_min <= round_shape[2] <= r_max:
                    geometry.circles.append(
                        Circle(cx=round_shape[0], cy=round_shape[1], r=round_shape[2], source="vector")
                    )
                    continue

            # Filled thin slivers are lines drawn as polygons.
            if path.fill and not path.stroke and closed and len(edges) in (3, 4) and curves == 0:
                long_side = max(w, h)
                short_side = min(w, h)
                if short_side <= 1.5 and long_side > 6 * max(short_side, 0.1):
                    if w >= h:
                        cy = (y0 + y1) / 2
                        geometry.segments.append(Segment(x0, cy, x1, cy, width=short_side, source="vector"))
                    else:
                        cx = (x0 + x1) / 2
                        geometry.segments.append(Segment(cx, y0, cx, y1, width=short_side, source="vector"))
                    continue
                if not path.stroke:
                    continue

            if not path.stroke:
                continue

            # Small closed rectangles/hexagons -> rectangular label candidates.
            is_box = closed and curves == 0 and len(edges) in (4, 6)
            if is_box and r_min * 1.2 <= max(w, h) / 2 <= r_max and max(w, h) <= 2.6 * max(min(w, h), 1e-6):
                shape = "rectangle" if len(edges) == 4 else "hexagon"
                geometry.circles.append(
                    Circle(
                        cx=(x0 + x1) / 2,
                        cy=(y0 + y1) / 2,
                        r=max(w, h) / 2,
                        shape=shape,
                        source="vector",
                        half_w=w / 2,
                        half_h=h / 2,
                    )
                )

            for (ax, ay), (bx, by) in edges:
                if math.hypot(bx - ax, by - ay) < 0.5:
                    continue
                geometry.segments.append(
                    Segment(ax, ay, bx, by, width=width, dash=dash, source="vector", closed_shape=closed)
                )

    chars, image_area = _char_items(layout, offset)
    geometry.chars = chars
    geometry.texts = group_words(chars)
    page_area = max(frame.width * frame.height, 1.0)
    geometry.image_coverage = min(1.0, image_area / page_area)
    _mark_divided_circles(geometry)
    return geometry, device.paths, layout, frame, offset


def extract_vector(pdf_bytes: bytes, page_number: int, min_bubble_pt: float, max_bubble_pt: float) -> PageGeometry:
    """Extract native geometry and text from one (1-based) page."""
    geometry, _paths, _layout, _frame, _offset = extract_vector_with_paths(
        pdf_bytes, page_number, min_bubble_pt, max_bubble_pt
    )
    return geometry


def _mark_divided_circles(geometry: PageGeometry) -> None:
    """Flag circles crossed by an internal bar (section/detail markers)."""
    for circle in geometry.circles:
        if circle.shape != "circle":
            continue
        for seg in geometry.segments:
            if seg.length < 1.4 * circle.r or seg.length > 2.3 * circle.r:
                continue
            mx, my = seg.midpoint
            if math.hypot(mx - circle.cx, my - circle.cy) < 0.25 * circle.r:
                # A chord through the centre, roughly the diameter.
                circle.divided = True
                break
