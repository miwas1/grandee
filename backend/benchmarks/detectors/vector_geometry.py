"""Vector primitive extraction for detectors.

Reuses Day 2's pdfminer extraction for straight segments, circles and words,
and adds explicit curve/arc polylines from PDF Bezier operators (``c``, ``v``,
``y``) that the Day 2 line pipeline flattens away. Everything is in PDF points
on the unrotated page; region contexts convert to normalised coordinates.
"""
from __future__ import annotations

import hashlib
import io
import math
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field

from grids.detection.primitives import Circle, PageFrame, Segment, TextItem
from grids.detection.vector import (
    _bezier_points,
    _ctm_scale,
    extract_vector_with_paths,
)

from .geometry import bbox_from_points, bbox_overlaps, fit_circle, point_distance


@dataclass
class CurvePrimitive:
    points: list[tuple[float, float]]
    curve_ops: int = 1
    closed: bool = False
    width: float = 0.0
    source: str = "vector"
    id: int = -1

    @property
    def bbox(self) -> list[float]:
        return bbox_from_points(self.points)

    @property
    def length(self) -> float:
        return sum(
            point_distance(self.points[i - 1], self.points[i])
            for i in range(1, len(self.points))
        )

    @property
    def chord(self) -> float:
        if len(self.points) < 2:
            return 0.0
        return point_distance(self.points[0], self.points[-1])


@dataclass
class PageVectorData:
    frame: PageFrame
    lines: list[Segment] = field(default_factory=list)
    curves: list[CurvePrimitive] = field(default_factory=list)
    circles: list[Circle] = field(default_factory=list)
    texts: list[TextItem] = field(default_factory=list)
    chars: list[TextItem] = field(default_factory=list)
    image_coverage: float = 0.0

    def filter_bbox(self, bbox_pt: list[float], margin_pt: float = 0.0) -> "PageVectorData":
        box = [
            bbox_pt[0] - margin_pt,
            bbox_pt[1] - margin_pt,
            bbox_pt[2] + margin_pt,
            bbox_pt[3] + margin_pt,
        ]

        def line_bbox(line: Segment) -> list[float]:
            return [
                min(line.x0, line.x1),
                min(line.y0, line.y1),
                max(line.x0, line.x1),
                max(line.y0, line.y1),
            ]

        lines = [line for line in self.lines if bbox_overlaps(line_bbox(line), box)]
        curves = [curve for curve in self.curves if bbox_overlaps(curve.bbox, box)]
        circles = [
            circle
            for circle in self.circles
            if bbox_overlaps(
                [
                    circle.cx - circle.r,
                    circle.cy - circle.r,
                    circle.cx + circle.r,
                    circle.cy + circle.r,
                ],
                box,
            )
        ]
        texts = [
            text
            for text in self.texts
            if box[0] <= text.cx <= box[2] and box[1] <= text.cy <= box[3]
        ]
        chars = [
            char
            for char in self.chars
            if box[0] <= char.cx <= box[2] and box[1] <= char.cy <= box[3]
        ]
        return PageVectorData(
            frame=self.frame,
            lines=lines,
            curves=curves,
            circles=circles,
            texts=texts,
            chars=chars,
            image_coverage=self.image_coverage,
        )


def _curves_from_paths(paths, offset: tuple[float, float]) -> list[CurvePrimitive]:
    from pdfminer.utils import apply_matrix_pt

    curves: list[CurvePrimitive] = []
    for path in paths:
        scale = _ctm_scale(path.ctm)
        width = path.linewidth * scale

        def tx(x, y):
            px, py = apply_matrix_pt(path.ctm, (float(x), float(y)))
            return (px + offset[0], py + offset[1])

        # Walk raw ops so each contiguous run of Bezier operators becomes one
        # curve polyline.
        current = None
        run_points: list[tuple[float, float]] = []
        run_ops = 0
        closed = False

        def flush():
            nonlocal run_points, run_ops, closed
            if run_ops > 0 and len(run_points) >= 3:
                curves.append(
                    CurvePrimitive(
                        points=run_points,
                        curve_ops=run_ops,
                        closed=closed,
                        width=width,
                        source="vector",
                    )
                )
            run_points = []
            run_ops = 0
            closed = False

        for op in path.ops:
            kind = op[0]
            if kind == "m":
                flush()
                current = tx(op[1], op[2])
            elif kind == "l":
                flush()
                if current is not None:
                    current = tx(op[1], op[2])
            elif kind in ("c", "v", "y") and current is not None:
                if kind == "c":
                    c1, c2, end = tx(op[1], op[2]), tx(op[3], op[4]), tx(op[5], op[6])
                elif kind == "v":
                    c1, c2, end = current, tx(op[1], op[2]), tx(op[3], op[4])
                else:
                    c1, c2, end = tx(op[1], op[2]), tx(op[3], op[4]), tx(op[3], op[4])
                if not run_points:
                    run_points.append(current)
                run_points.extend(_bezier_points(current, c1, c2, end, steps=8))
                run_ops += 1
                current = end
            elif kind == "h":
                if run_ops > 0:
                    closed = True
                    flush()
            else:
                flush()
        flush()
    curves = chain_curves(curves)
    for index, curve in enumerate(curves):
        curve.id = index
    return curves


def _unit(vx: float, vy: float) -> tuple[float, float] | None:
    length = math.hypot(vx, vy)
    if length <= 1e-9:
        return None
    return (vx / length, vy / length)


def _tangent(points: list[tuple[float, float]], at_start: bool) -> tuple[float, float] | None:
    if len(points) < 2:
        return None
    if at_start:
        a, b = points[0], points[1]
    else:
        a, b = points[-2], points[-1]
    return _unit(b[0] - a[0], b[1] - a[1])


def _join_curves(
    a: CurvePrimitive,
    b: CurvePrimitive,
    *,
    endpoint_tolerance: float,
    tangent_tolerance_deg: float,
    centre_tolerance_ratio: float,
) -> CurvePrimitive | None:
    """Join two curve runs when endpoints, tangents and circle centres agree."""
    best = None
    for reverse_a in (False, True):
        points_a = list(reversed(a.points)) if reverse_a else list(a.points)
        for reverse_b in (False, True):
            points_b = list(reversed(b.points)) if reverse_b else list(b.points)
            gap = point_distance(points_a[-1], points_b[0])
            if gap > endpoint_tolerance:
                continue
            ta = _tangent(points_a, at_start=False)
            tb = _tangent(points_b, at_start=True)
            tangent_angle = 0.0
            if ta is not None and tb is not None:
                dot = max(-1.0, min(1.0, ta[0] * tb[0] + ta[1] * tb[1]))
                tangent_angle = math.degrees(math.acos(dot))
                if tangent_angle > tangent_tolerance_deg:
                    continue
            fa = fit_circle(points_a) if len(points_a) >= 4 else None
            fb = fit_circle(points_b) if len(points_b) >= 4 else None
            if fa is not None and fb is not None:
                radius = max(fa["radius"], fb["radius"], 1e-9)
                ratio = min(fa["radius"], fb["radius"]) / radius
                centre_gap = point_distance(fa["centre"], fb["centre"])
                if centre_gap > centre_tolerance_ratio * radius or ratio < 0.5:
                    continue
            score = gap + 0.01 * tangent_angle
            if best is None or score < best[0]:
                best = (score, points_a, points_b)
    if best is None:
        return None
    _, points_a, points_b = best
    merged_points = list(points_a)
    if point_distance(points_a[-1], points_b[0]) <= 1e-6:
        merged_points.extend(points_b[1:])
    else:
        merged_points.extend(points_b)
    return CurvePrimitive(
        points=merged_points,
        curve_ops=a.curve_ops + b.curve_ops,
        closed=a.closed or b.closed,
        width=max(a.width, b.width),
        source=a.source,
    )


def chain_curves(
    curves: list[CurvePrimitive],
    *,
    endpoint_tolerance: float = 2.5,
    tangent_tolerance_deg: float = 35.0,
    centre_tolerance_ratio: float = 0.25,
) -> list[CurvePrimitive]:
    """Chain adjacent Bezier runs into one arc when their geometry is compatible.

    CAD exports often emit a door swing as two or more separate cubic Bezier
    subpaths. Each run alone covers less than the sweep gate, so they must be
    joined before arc fitting. Reversed directions are supported; endpoints,
    tangents at the joint and fitted circle centres must all be compatible.
    """
    pending = list(curves)
    merged: list[CurvePrimitive] = []
    while pending:
        current = pending.pop(0)
        changed = True
        while changed:
            changed = False
            for index, other in enumerate(pending):
                joined = _join_curves(
                    current,
                    other,
                    endpoint_tolerance=endpoint_tolerance,
                    tangent_tolerance_deg=tangent_tolerance_deg,
                    centre_tolerance_ratio=centre_tolerance_ratio,
                )
                if joined is not None:
                    current = joined
                    pending.pop(index)
                    changed = True
                    break
        merged.append(current)
    return merged


_PAGE_CACHE: "OrderedDict[tuple, PageVectorData]" = OrderedDict()
_PAGE_CACHE_BYTES = 0
_PAGE_CACHE_LOCK = threading.RLock()
PAGE_CACHE_STATS = {"hits": 0, "misses": 0, "evictions": 0}


def _estimate_vector_bytes(data: PageVectorData) -> int:
    total = 256
    total += len(data.lines) * 160
    total += len(data.circles) * 96
    total += sum(len(curve.points) * 32 + 96 for curve in data.curves)
    total += len(data.texts) * 128 + len(data.chars) * 96
    return total


def clear_page_vector_cache() -> None:
    global _PAGE_CACHE_BYTES
    with _PAGE_CACHE_LOCK:
        _PAGE_CACHE.clear()
        _PAGE_CACHE_BYTES = 0


def page_vector_cache_info() -> dict:
    with _PAGE_CACHE_LOCK:
        return {
            "entries": len(_PAGE_CACHE),
            "bytes": _PAGE_CACHE_BYTES,
            "hits": PAGE_CACHE_STATS["hits"],
            "misses": PAGE_CACHE_STATS["misses"],
            "evictions": PAGE_CACHE_STATS["evictions"],
        }


def _pdfium_vector_enabled() -> bool:
    try:
        from django.conf import settings

        return bool(getattr(settings, "GRANDEE_PDFIUM_VECTOR_EXTRACTOR", False))
    except Exception:
        return os.environ.get("GRANDEE_PDFIUM_VECTOR_EXTRACTOR", "0") == "1"


def _cache_limit_bytes() -> int:
    try:
        from django.conf import settings

        return int(getattr(settings, "GRANDEE_VECTOR_CACHE_MAX_BYTES", 64 * 1024 * 1024))
    except Exception:
        return int(os.environ.get("GRANDEE_VECTOR_CACHE_MAX_BYTES", str(64 * 1024 * 1024)))


def _cache_put(key: tuple, data: PageVectorData) -> None:
    global _PAGE_CACHE_BYTES
    size = _estimate_vector_bytes(data)
    limit = max(1, _cache_limit_bytes())
    with _PAGE_CACHE_LOCK:
        if key in _PAGE_CACHE:
            old = _PAGE_CACHE.pop(key)
            _PAGE_CACHE_BYTES -= _estimate_vector_bytes(old)
        _PAGE_CACHE[key] = data
        _PAGE_CACHE_BYTES += size
        while _PAGE_CACHE and (_PAGE_CACHE_BYTES > limit or len(_PAGE_CACHE) > 64):
            _old_key, old_data = _PAGE_CACHE.popitem(last=False)
            _PAGE_CACHE_BYTES -= _estimate_vector_bytes(old_data)
            PAGE_CACHE_STATS["evictions"] += 1


def extract_page_vector(
    pdf_bytes: bytes,
    page_number: int,
    *,
    cache_key: str | None = None,
    use_cache: bool = True,
) -> PageVectorData:
    """Extract lines, curves, circles and text from one page.

    The pdfminer path parses the page once (lines/circles/text and raw Bezier
    paths come from the same interpretation) and results are held in a bounded
    in-process LRU keyed by document revision + page + extractor path.
    """
    if use_cache:
        key_base = cache_key or hashlib.sha1(pdf_bytes).hexdigest()
        key = (key_base, int(page_number), "pdfium" if _pdfium_vector_enabled() else "pdfminer")
        with _PAGE_CACHE_LOCK:
            cached = _PAGE_CACHE.get(key)
            if cached is not None:
                _PAGE_CACHE.move_to_end(key)
                PAGE_CACHE_STATS["hits"] += 1
                return cached
            PAGE_CACHE_STATS["misses"] += 1
    if _pdfium_vector_enabled():
        data = extract_page_vector_pdfium(pdf_bytes, page_number)
    else:
        geometry, paths, _layout, _frame, offset = extract_vector_with_paths(
            pdf_bytes, page_number, 2.5, 36.0
        )
        geometry.number()
        curves = _curves_from_paths(paths, offset)
        data = PageVectorData(
            frame=geometry.frame,
            lines=geometry.segments,
            curves=curves,
            circles=geometry.circles,
            texts=geometry.texts,
            chars=geometry.chars,
            image_coverage=geometry.image_coverage,
        )
    if use_cache:
        _cache_put(key, data)
    return data


def extract_page_vector_pdfium(pdf_bytes: bytes, page_number: int) -> PageVectorData:
    """Opt-in pypdfium2 vector extractor path for the F-15 parity/performance trial."""
    import ctypes

    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    from grids.detection.pdfium_guard import PDFIUM_LOCK
    from grids.detection.primitives import Circle, PageFrame, Segment, TextItem

    with PDFIUM_LOCK:
        document = pdfium.PdfDocument(pdf_bytes)
        try:
            page = document[page_number - 1]
            page.set_rotation(0)
            left, bottom, right, top = page.get_cropbox()
            frame = PageFrame(min(left, right), min(bottom, top), abs(right - left), abs(top - bottom))
            media = page.get_mediabox()
            ox, oy = min(media[0], media[2]), min(media[1], media[3])
            textpage = page.get_textpage()
            lines: list[Segment] = []
            curves: list[CurvePrimitive] = []
            circles: list[Circle] = []
            texts: list[TextItem] = []
            image_area = 0.0
            page_area = max(frame.width * frame.height, 1.0)

            def apply_matrix(matrix, x, y):
                return (
                    matrix.a * x + matrix.c * y + matrix.e,
                    matrix.b * x + matrix.d * y + matrix.f,
                )

            def compose(parent, child):
                a = parent.a * child.a + parent.c * child.b
                b = parent.b * child.a + parent.d * child.b
                c = parent.a * child.c + parent.c * child.d
                d = parent.b * child.c + parent.d * child.d
                e = parent.a * child.e + parent.c * child.f + parent.e
                f = parent.b * child.e + parent.d * child.f + parent.f
                return raw.FS_MATRIX(a, b, c, d, e, f)

            def identity():
                return raw.FS_MATRIX(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

            def get_bounds(raw_handle):
                l, b, r, t = raw.FS_FLOAT(), raw.FS_FLOAT(), raw.FS_FLOAT(), raw.FS_FLOAT()
                raw.FPDFPageObj_GetBounds(raw_handle, l, b, r, t)
                return float(l.value), float(b.value), float(r.value), float(t.value)

            def text_of(raw_handle):
                length = int(raw.FPDFTextObj_GetText(raw_handle, textpage.raw, None, 0))
                if length <= 0:
                    return ""
                buffer = (ctypes.c_ushort * length)()
                raw.FPDFTextObj_GetText(raw_handle, textpage.raw, buffer, length)
                return "".join(chr(code) for code in buffer if code).strip()

            def walk_objects(objects, parent_matrix):
                nonlocal image_area
                for obj in objects:
                    handle = getattr(obj, "raw", obj)
                    local = raw.FS_MATRIX()
                    raw.FPDFPageObj_GetMatrix(handle, local)
                    matrix = compose(parent_matrix, local)
                    kind = raw.FPDFPageObj_GetType(handle)
                    if kind == raw.FPDF_PAGEOBJ_FORM:
                        count = raw.FPDFFormObj_CountObjects(handle)
                        children = []
                        for index in range(count):
                            child = raw.FPDFFormObj_GetObject(handle, index)
                            if child:
                                children.append(_RawObjectHandle(child))
                        walk_objects(children, matrix)
                    elif kind == raw.FPDF_PAGEOBJ_PATH:
                        count = raw.FPDFPath_CountSegments(handle)
                        subpath_points: list[tuple[float, float]] = []
                        subpath_curve_points: list[tuple[float, float]] = []
                        curve_start = None
                        curve_ops = 0
                        closed = False
                        pending_bezier: list[tuple[float, float]] = []
                        current = None

                        def flush_curve_run():
                            nonlocal subpath_curve_points, curve_ops, curve_start
                            if curve_ops > 0 and len(subpath_curve_points) >= 3:
                                curves.append(
                                    CurvePrimitive(
                                        points=[curve_start or subpath_points[0], *subpath_curve_points],
                                        curve_ops=curve_ops,
                                        closed=False,
                                        source="vector",
                                    )
                                )
                            subpath_curve_points = []
                            curve_ops = 0
                            curve_start = None

                        def flush_subpath():
                            nonlocal subpath_points, subpath_curve_points, curve_ops, closed, curve_start
                            if len(subpath_points) >= 3:
                                first, last = subpath_points[0], subpath_points[-1]
                                if math.hypot(last[0] - first[0], last[1] - first[1]) <= 0.5:
                                    closed = True
                            if len(subpath_points) >= 2:
                                if closed and len(subpath_points) >= 8:
                                    xs = [p[0] for p in subpath_points]
                                    ys = [p[1] for p in subpath_points]
                                    cx = sum(xs) / len(xs)
                                    cy = sum(ys) / len(ys)
                                    radii = [math.hypot(p[0] - cx, p[1] - cy) for p in subpath_points]
                                    mean = sum(radii) / len(radii)
                                    if (
                                        mean > 0
                                        and (max(radii) - min(radii)) / mean <= 0.18
                                        and 2.5 <= mean <= 36.0
                                    ):
                                        circles.append(Circle(cx=cx, cy=cy, r=mean, source="vector"))
                                        subpath_points = []
                                        subpath_curve_points = []
                                        curve_ops = 0
                                        closed = False
                                        return
                                if closed and curve_ops == 0 and len(subpath_points) in (4, 6):
                                    xs = [p[0] for p in subpath_points]
                                    ys = [p[1] for p in subpath_points]
                                    box_w = max(xs) - min(xs)
                                    box_h = max(ys) - min(ys)
                                    long_side = max(box_w, box_h)
                                    short_side = min(box_w, box_h)
                                    if (
                                        2.5 * 1.2 <= long_side / 2 <= 36.0
                                        and long_side <= 2.6 * max(short_side, 1e-6)
                                    ):
                                        circles.append(
                                            Circle(
                                                cx=(min(xs) + max(xs)) / 2,
                                                cy=(min(ys) + max(ys)) / 2,
                                                r=long_side / 2,
                                                shape="rectangle" if len(subpath_points) == 4 else "hexagon",
                                                source="vector",
                                                half_w=box_w / 2,
                                                half_h=box_h / 2,
                                            )
                                        )
                                        subpath_points = []
                                        subpath_curve_points = []
                                        curve_ops = 0
                                        closed = False
                                        return
                                if curve_ops > 0 and len(subpath_curve_points) >= 3:
                                    curves.append(
                                        CurvePrimitive(
                                            points=[curve_start or subpath_points[0], *subpath_curve_points],
                                            curve_ops=curve_ops,
                                            closed=closed,
                                            source="vector",
                                        )
                                    )
                            subpath_points = []
                            subpath_curve_points = []
                            curve_ops = 0
                            curve_start = None
                            closed = False

                        for index in range(count):
                            seg = raw.FPDFPath_GetPathSegment(handle, index)
                            px, py = raw.FS_FLOAT(), raw.FS_FLOAT()
                            raw.FPDFPathSegment_GetPoint(seg, px, py)
                            gx, gy = apply_matrix(matrix, px.value, py.value)
                            point = (gx - ox, gy - oy)
                            seg_type = raw.FPDFPathSegment_GetType(seg)
                            close = bool(raw.FPDFPathSegment_GetClose(seg))
                            if seg_type == raw.FPDF_SEGMENT_MOVETO:
                                flush_subpath()
                                current = point
                                subpath_points = [point]
                            elif seg_type == raw.FPDF_SEGMENT_LINETO:
                                if current is not None:
                                    if curve_ops > 0:
                                        flush_curve_run()
                                    if math.hypot(point[0] - current[0], point[1] - current[1]) >= 0.5:
                                        lines.append(
                                            Segment(
                                                current[0], current[1], point[0], point[1],
                                                source="vector", closed_shape=closed,
                                            )
                                        )
                                    subpath_points.append(point)
                                    current = point
                            elif seg_type == raw.FPDF_SEGMENT_BEZIERTO:
                                if current is None:
                                    continue
                                pending_bezier.append(point)
                                if len(pending_bezier) == 3:
                                    c1, c2, end = pending_bezier
                                    if not subpath_curve_points:
                                        curve_start = current
                                    pts = list(_bezier_points(current, c1, c2, end, steps=8))
                                    subpath_curve_points.extend(pts)
                                    subpath_points.extend(pts)
                                    curve_ops += 1
                                    current = end
                                    pending_bezier = []
                            if close:
                                closed = True
                                if current is not None and subpath_points and (
                                    math.hypot(current[0] - subpath_points[0][0], current[1] - subpath_points[0][1]) > 0.5
                                ):
                                    lines.append(
                                        Segment(
                                            current[0], current[1], subpath_points[0][0], subpath_points[0][1],
                                            source="vector", closed_shape=True,
                                        )
                                    )
                        flush_subpath()
                    elif kind == raw.FPDF_PAGEOBJ_TEXT:
                        text = text_of(handle)
                        l, b, r, t = get_bounds(handle)
                        # Bounds are already in page space (matrix applied by PDFium).
                        cx_pt, cy_pt = (l + r) / 2, (b + t) / 2
                        size = raw.FS_FLOAT()
                        raw.FPDFTextObj_GetFontSize(handle, size)
                        texts.append(
                            TextItem(
                                text=text,
                                cx=cx_pt - ox,
                                cy=cy_pt - oy,
                                height=float(size.value or max(t - b, 0.0)),
                                width=max(0.0, float(r - l)),
                                source="pdf_text",
                            )
                        )
                    elif kind == raw.FPDF_PAGEOBJ_IMAGE:
                        l, b, r, t = get_bounds(handle)
                        image_area += max(0.0, r - l) * max(0.0, t - b)
            walk_objects(list(page.get_objects(max_depth=1)), identity())
        finally:
            document.close()
    curves = chain_curves(curves)
    for index, curve in enumerate(curves):
        curve.id = index
    for index, line in enumerate(lines):
        line.id = index
    for index, circle in enumerate(circles):
        circle.id = index
    for index, text in enumerate(texts):
        text.id = index
    return PageVectorData(
        frame=frame,
        lines=lines,
        curves=curves,
        circles=circles,
        texts=texts,
        chars=[],
        image_coverage=min(1.0, image_area / page_area),
    )


class _RawObjectHandle:
    def __init__(self, raw_handle):
        self.raw = raw_handle


def line_segment_points(line: Segment) -> list[list[float]]:
    return [[line.x0, line.y0], [line.x1, line.y1]]


def line_angle(line: Segment) -> float:
    return line.angle


def line_length(line: Segment) -> float:
    return line.length


def curve_chord_angle(curve: CurvePrimitive) -> float:
    if len(curve.points) < 2:
        return 0.0
    a, b = curve.points[0], curve.points[-1]
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0


def compare_vector_extractions(
    old: PageVectorData,
    new: PageVectorData,
    *,
    point_tolerance: float = 2.0,
    text_tolerance: float = 4.0,
) -> dict:
    """Compare the old pdfminer path with the opt-in pypdfium2 path.

    Returns a JSON-serialisable report; ``parity`` is true only when frame,
    lines, curves, circles, text and image coverage all agree within tolerance.
    """
    reasons = []
    checks = {}

    def check(name, ok, detail=None):
        checks[name] = {"pass": bool(ok), "detail": detail}
        if not ok:
            reasons.append(f"{name}: {detail}")

    frame_ok = all(
        abs(a - b) <= 0.5
        for a, b in (
            (old.frame.x, new.frame.x),
            (old.frame.y, new.frame.y),
            (old.frame.width, new.frame.width),
            (old.frame.height, new.frame.height),
        )
    )
    check("frame", frame_ok, {"old": old.frame.__dict__, "new": new.frame.__dict__})

    def segment_key(line):
        a = (round(line.x0, 2), round(line.y0, 2))
        b = (round(line.x1, 2), round(line.y1, 2))
        return (min(a, b), max(a, b))

    def close_point(a, b, tol):
        return math.hypot(a[0] - b[0], a[1] - b[1]) <= tol

    old_lines = [segment_key(line) for line in old.lines]
    new_lines = [segment_key(line) for line in new.lines]
    remaining = list(new_lines)
    unmatched = 0
    for a0, a1 in old_lines:
        match_index = None
        for index, (b0, b1) in enumerate(remaining):
            if (close_point(a0, b0, point_tolerance) and close_point(a1, b1, point_tolerance)) or (
                close_point(a0, b1, point_tolerance) and close_point(a1, b0, point_tolerance)
            ):
                match_index = index
                break
        if match_index is None:
            unmatched += 1
        else:
            remaining.pop(match_index)
    line_lengths_old = sum(line.length for line in old.lines)
    line_lengths_new = sum(line.length for line in new.lines)
    length_diff = abs(line_lengths_old - line_lengths_new) / max(line_lengths_old, line_lengths_new, 1e-9)
    check(
        "lines",
        unmatched == 0 and not remaining and length_diff <= 0.05,
        {
            "old_count": len(old.lines),
            "new_count": len(new.lines),
            "unmatched_old": unmatched,
            "unmatched_new": len(remaining),
            "length_diff_ratio": round(length_diff, 5),
        },
    )
    old_curve_length = sum(curve.length for curve in old.curves)
    new_curve_length = sum(curve.length for curve in new.curves)
    curve_diff = abs(old_curve_length - new_curve_length) / max(old_curve_length, new_curve_length, 1e-9)
    check(
        "curves",
        len(old.curves) == len(new.curves) and curve_diff <= 0.08,
        {
            "old_count": len(old.curves),
            "new_count": len(new.curves),
            "length_diff_ratio": round(curve_diff, 5),
        },
    )
    check(
        "circles",
        len(old.circles) == len(new.circles),
        {"old_count": len(old.circles), "new_count": len(new.circles)},
    )
    import re as _re

    def normalize_text(items):
        return "".join(sorted(_re.sub(r"[^a-z0-9]+", "", t.text.lower()) for t in items if t.text.strip()))

    old_text = normalize_text(old.texts)
    new_text = normalize_text(new.texts)
    text_positions_ok = True
    text_detail = {}
    if old_text == new_text and len(old.texts) == len(new.texts):
        for a, b in zip(sorted(old.texts, key=lambda t: t.text), sorted(new.texts, key=lambda t: t.text)):
            if math.hypot(a.cx - b.cx, a.cy - b.cy) > text_tolerance:
                text_positions_ok = False
                text_detail = {"old": [a.cx, a.cy], "new": [b.cx, b.cy]}
                break
    else:
        text_positions_ok = len(old.texts) == len(new.texts)
    check(
        "text",
        old_text == new_text,
        {
            "old_text_chars": len(old_text),
            "new_text_chars": len(new_text),
            "old_items": len(old.texts),
            "new_items": len(new.texts),
            "content_equal": old_text == new_text,
            "positions_ok": text_positions_ok,
            **text_detail,
        },
    )
    coverage_diff = abs(old.image_coverage - new.image_coverage)
    check(
        "image_coverage",
        coverage_diff <= 0.05,
        {"old": round(old.image_coverage, 4), "new": round(new.image_coverage, 4)},
    )
    return {"parity": all(item["pass"] for item in checks.values()), "checks": checks, "reasons": reasons}
