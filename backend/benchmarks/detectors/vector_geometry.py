"""Vector primitive extraction for detectors.

Reuses Day 2's pdfminer extraction for straight segments, circles and words,
and adds explicit curve/arc polylines from PDF Bezier operators (``c``, ``v``,
``y``) that the Day 2 line pipeline flattens away. Everything is in PDF points
on the unrotated page; region contexts convert to normalised coordinates.
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass, field

from grids.detection.primitives import Circle, PageFrame, Segment, TextItem
from grids.detection.vector import (
    _CollectingDevice,
    _bezier_points,
    _ctm_scale,
    extract_vector,
)

from .geometry import bbox_from_points, bbox_overlaps, point_distance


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


def _extract_curves(pdf_bytes: bytes, page_number: int, frame: PageFrame) -> list[CurvePrimitive]:
    from pdfminer.pdfdocument import PDFDocument
    from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
    from pdfminer.pdfpage import PDFPage
    from pdfminer.pdfparser import PDFParser
    from pdfminer.utils import apply_matrix_pt

    parser = PDFParser(io.BytesIO(pdf_bytes))
    document = PDFDocument(parser)
    page = None
    for index, candidate in enumerate(PDFPage.create_pages(document), start=1):
        if index == page_number:
            page = candidate
            break
    if page is None:
        return []
    media = [float(v) for v in page.mediabox]
    page.rotate = 0
    offset = (min(media[0], media[2]), min(media[1], media[3]))
    rsrcmgr = PDFResourceManager(caching=True)
    device = _CollectingDevice(rsrcmgr)
    interpreter = PDFPageInterpreter(rsrcmgr, device)
    interpreter.process_page(page)

    curves: list[CurvePrimitive] = []
    for path in device.paths:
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
                # Rectangles and other path operators end a curve run.
                flush()
        flush()
    for index, curve in enumerate(curves):
        curve.id = index
    return curves


def extract_page_vector(pdf_bytes: bytes, page_number: int) -> PageVectorData:
    """Extract lines, curves, circles and text from one page."""
    geometry = extract_vector(pdf_bytes, page_number, 2.5, 36.0)
    geometry.number()
    curves = _extract_curves(pdf_bytes, page_number, geometry.frame)
    return PageVectorData(
        frame=geometry.frame,
        lines=geometry.segments,
        curves=curves,
        circles=geometry.circles,
        texts=geometry.texts,
        chars=geometry.chars,
        image_coverage=geometry.image_coverage,
    )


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
