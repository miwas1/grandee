"""Annotated drawing PDF: identifiable markers for elements referenced by the bill.

Each referenced construction element gets a rectangle (or polyline for walls)
annotation and a short free-text label carrying its bill item code and a
stable id prefix, so the drawing stays useful outside the application.
Only pages that carry referenced elements are included. The original drawing
file is never modified; a new PDF is written.

Coordinates are normalised against the unrotated page in PDF user space
(origin bottom-left) and offset by the page's CropBox origin, the same box the
viewer and the stored sheet size use.

Every annotation carries its own appearance stream. Viewers built on PDFium
(Chrome, Edge) draw nothing for a free-text annotation without one, so the
labels would otherwise show as empty boxes. Labels are sized to their text and
drawn upright for the page's /Rotate.
"""
from __future__ import annotations

import io
import math

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from core.models import Entity, Measurement, MeasurementAdjustment, Project, is_counted_entity

COLOURS = {"count": "1d4ed8", "measurement": "047857", "deduction": "b91c1c"}

FONT_SIZE = 6.0
LABEL_HEIGHT = 8.0
LABEL_PAD = 1.5
LABEL_GAP = 1.0
LABEL_STEP = 9.0
MARKER_WIDTH = 0.9
WALL_WIDTH = 1.2
PRINT_FLAG = 4


def _frame(page) -> tuple[float, float, float, float]:
    """The CropBox as (left, bottom, width, height) in user space."""
    box = page.cropbox
    left, right = sorted((float(box.left), float(box.right)))
    bottom, top = sorted((float(box.bottom), float(box.top)))
    return left, bottom, right - left, top - bottom


def _box(page, bbox):
    x0, y0, w, h = _frame(page)
    return [x0 + bbox[0] * w, y0 + bbox[1] * h, x0 + bbox[2] * w, y0 + bbox[3] * h]


def _point_box(page, x, y, size=0.008):
    return _box(page, [x - size, y - size, x + size, y + size])


def _entity_box(page, entity: Entity):
    if entity.bbox and len(entity.bbox) == 4:
        return _box(page, [min(entity.bbox[0], entity.bbox[2]), min(entity.bbox[1], entity.bbox[3]),
                           max(entity.bbox[0], entity.bbox[2]), max(entity.bbox[1], entity.bbox[3])])
    if entity.x is not None and entity.y is not None:
        return _point_box(page, entity.x, entity.y)
    return None


def _page_rotation(page) -> int:
    try:
        rotation = int(page.rotation or 0)
    except (TypeError, ValueError):
        return 0
    return rotation % 360 if rotation % 90 == 0 else 0


def _display_axes(rotation: int) -> tuple[tuple[float, float], tuple[float, float]]:
    """User-space unit vectors that read as right and up once the page is rotated."""
    angle = math.radians(rotation)
    right = (round(math.cos(angle)), round(math.sin(angle)))
    up = (-right[1], right[0])
    return right, up


def _num(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".") or "0"


def _rgb_ops(hex_colour: str) -> str:
    return " ".join(_num(int(hex_colour[i:i + 2], 16) / 255) for i in (0, 2, 4))


def _latin(text: str) -> str:
    """Label text limited to what the standard Helvetica encoding can draw."""
    return text.replace("\u2212", "-").encode("cp1252", "replace").decode("cp1252")


def _text_width(text: str, size: float = FONT_SIZE) -> float:
    """Approximate Helvetica advance width, erring wide so text stays inside its box."""
    total = 0.0
    for ch in text:
        if ch in "WM@%":
            total += 0.95
        elif ch.isupper():
            total += 0.73
        elif ch in " .,:;'|!ijl":
            total += 0.30
        elif ch in "-·()[]/ft":
            total += 0.36
        else:
            total += 0.58
    return total * size


def _pdf_string(text: str) -> bytes:
    raw = _latin(text).encode("cp1252", "replace")
    return b"(" + raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def _annotation(writer: PdfWriter, subtype: str, rect: list[float], colour: str, content: bytes,
                contents: str = "", resources: DictionaryObject | None = None) -> DictionaryObject:
    stream = DecodedStreamObject()
    stream.set_data(content)
    stream[NameObject("/Type")] = NameObject("/XObject")
    stream[NameObject("/Subtype")] = NameObject("/Form")
    # BBox equals Rect, so the appearance is drawn directly in page coordinates.
    stream[NameObject("/BBox")] = ArrayObject([FloatObject(round(v, 3)) for v in rect])
    if resources is not None:
        stream[NameObject("/Resources")] = resources
    annotation = DictionaryObject()
    annotation[NameObject("/Type")] = NameObject("/Annot")
    annotation[NameObject("/Subtype")] = NameObject(subtype)
    annotation[NameObject("/Rect")] = ArrayObject([FloatObject(round(v, 3)) for v in rect])
    annotation[NameObject("/C")] = _rgb(colour)
    annotation[NameObject("/F")] = NumberObject(PRINT_FLAG)
    if contents:
        annotation[NameObject("/Contents")] = TextStringObject(contents)
    annotation[NameObject("/AP")] = DictionaryObject({NameObject("/N"): writer._add_object(stream)})
    return annotation


def _rect_annotation(writer: PdfWriter, rect: list[float], colour: str, contents: str) -> DictionaryObject:
    pad = MARKER_WIDTH
    outer = [rect[0] - pad, rect[1] - pad, rect[2] + pad, rect[3] + pad]
    ops = (f"q {_rgb_ops(colour)} RG {_num(MARKER_WIDTH)} w "
           f"{_num(rect[0])} {_num(rect[1])} {_num(rect[2] - rect[0])} {_num(rect[3] - rect[1])} re S Q")
    return _annotation(writer, "/Square", outer, colour, ops.encode("ascii"), contents)


def _line_annotation(writer: PdfWriter, pts: list[tuple[float, float]], colour: str, contents: str) -> DictionaryObject:
    pad = WALL_WIDTH
    outer = [min(p[0] for p in pts) - pad, min(p[1] for p in pts) - pad,
             max(p[0] for p in pts) + pad, max(p[1] for p in pts) + pad]
    path = " ".join(f"{_num(x)} {_num(y)} {'m' if i == 0 else 'l'}" for i, (x, y) in enumerate(pts))
    ops = f"q {_rgb_ops(colour)} RG {_num(WALL_WIDTH)} w 1 J 1 j {path} S Q"
    annotation = _annotation(writer, "/PolyLine", outer, colour, ops.encode("ascii"), contents)
    annotation[NameObject("/Vertices")] = ArrayObject([FloatObject(round(v, 3)) for p in pts for v in p])
    return annotation


def _label_annotation(writer: PdfWriter, anchor: tuple[float, float], axes, text: str, colour: str,
                      shift: int, size: float = FONT_SIZE) -> DictionaryObject:
    """A boxed, upright label whose lower-left (as displayed) sits at ``anchor``."""
    right, up = axes
    scale = size / FONT_SIZE
    height = LABEL_HEIGHT * scale
    length = _text_width(_latin(text), size) + 2 * LABEL_PAD
    lift = LABEL_GAP + shift * LABEL_STEP * scale
    origin = (anchor[0] + up[0] * lift, anchor[1] + up[1] * lift)
    corners = [
        origin,
        (origin[0] + right[0] * length, origin[1] + right[1] * length),
        (origin[0] + right[0] * length + up[0] * height, origin[1] + right[1] * length + up[1] * height),
        (origin[0] + up[0] * height, origin[1] + up[1] * height),
    ]
    rect = [min(c[0] for c in corners) - 0.5, min(c[1] for c in corners) - 0.5,
            max(c[0] for c in corners) + 0.5, max(c[1] for c in corners) + 0.5]
    quad = " ".join(f"{_num(x)} {_num(y)} {'m' if i == 0 else 'l'}" for i, (x, y) in enumerate(corners)) + " h"
    lead = 2.0 * scale
    baseline = (origin[0] + right[0] * LABEL_PAD + up[0] * lead, origin[1] + right[1] * LABEL_PAD + up[1] * lead)
    rgb = _rgb_ops(colour)
    ops = (f"q 1 1 1 rg {quad} f {rgb} RG 0.4 w {quad} S "
           f"BT /F1 {_num(size)} Tf {rgb} rg "
           f"{right[0]} {right[1]} {up[0]} {up[1]} {_num(baseline[0])} {_num(baseline[1])} Tm ").encode("ascii")
    ops += _pdf_string(text) + b" Tj ET Q"
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
        NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
    })
    resources = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    annotation = _annotation(writer, "/FreeText", rect, colour, ops, text, resources)
    annotation[NameObject("/DA")] = TextStringObject(f"{rgb} rg /Helv {_num(size)} Tf")
    return annotation


def _label_anchor(rect: list[float], axes) -> tuple[float, float]:
    """The marker corner that is top-left once the page is displayed."""
    right, up = axes
    corners = [(rect[0], rect[1]), (rect[0], rect[3]), (rect[2], rect[1]), (rect[2], rect[3])]
    return max(corners, key=lambda c: (c[0] * up[0] + c[1] * up[1], -(c[0] * right[0] + c[1] * right[1])))


def build(project: Project) -> tuple[bytes, str]:
    markers: dict[str, dict[int, list[dict]]] = {}

    def add(sheet, marker):
        markers.setdefault(str(sheet.drawing_id), {}).setdefault(sheet.page_number, []).append(marker)

    for entity in Entity.objects.filter(sheet__drawing__project=project, boq_item__isnull=False).select_related("sheet", "boq_item", "entity_type"):
        if is_counted_entity(entity):
            add(entity.sheet, {"kind": "count", "entity": entity, "label": f"{entity.boq_item.code} · {entity.reference} · {str(entity.id)[:8]}"})
    for m in Measurement.objects.filter(project=project, boq_item__isnull=False).exclude(status__in=["superseded", "excluded"]).select_related("wall_run__sheet", "boq_item"):
        if m.wall_run is not None:
            add(m.wall_run.sheet, {"kind": "measurement", "wall": m.wall_run,
                                   "label": f"{m.boq_item.code} · {m.wall_run.reference} {('face ' + m.face.upper()) if m.face else ''} · {str(m.id)[:8]}"})
    for adj in MeasurementAdjustment.objects.filter(measurement__project=project, status="approved", occurrence_id__isnull=False).select_related("measurement__boq_item"):
        entity = Entity.objects.filter(id=adj.occurrence_id).select_related("sheet").first()
        if entity is not None and adj.measurement.boq_item is not None:
            add(entity.sheet, {"kind": "deduction", "entity": entity,
                               "label": f"− {adj.measurement.boq_item.code} {adj.measurement.work_item.replace('_', ' ')} · {str(adj.id)[:8]}"})
    writer = PdfWriter()
    pages = 0
    for drawing in project.drawings.order_by("created_at"):
        page_markers = markers.get(str(drawing.id))
        if not page_markers:
            continue
        with drawing.file.open("rb") as handle:
            reader = PdfReader(io.BytesIO(handle.read()))
        for page_number in sorted(page_markers):
            if page_number - 1 >= len(reader.pages):
                continue
            writer.add_page(reader.pages[page_number - 1])
            index = len(writer.pages) - 1
            page = writer.pages[index]
            axes = _display_axes(_page_rotation(page))
            offsets: dict[str, int] = {}
            for marker in page_markers[page_number]:
                colour = COLOURS[marker["kind"]]
                label = marker["label"][:80]
                if "wall" in marker:
                    wall = marker["wall"]
                    x0, y0, w, h = _frame(page)
                    pts = [(x0 + p[0] * w, y0 + p[1] * h) for p in wall.points or []]
                    if len(pts) < 2:
                        continue
                    writer.add_annotation(page_number=index, annotation=_line_annotation(writer, pts, colour, label))
                    anchor = pts[0]
                else:
                    rect = _entity_box(page, marker["entity"])
                    if rect is None:
                        continue
                    writer.add_annotation(page_number=index, annotation=_rect_annotation(writer, rect, colour, label))
                    anchor = _label_anchor(rect, axes)
                key = f"{round(anchor[0])}:{round(anchor[1])}"
                shift = offsets.get(key, 0)
                offsets[key] = shift + 1
                writer.add_annotation(
                    page_number=index,
                    annotation=_label_annotation(writer, anchor, axes, label, colour, shift),
                )
            pages += 1
    if pages == 0:
        writer.add_blank_page(width=595, height=842)
        writer.add_annotation(page_number=0, annotation=_label_annotation(
            writer, (50, 780), _display_axes(0), "No referenced construction elements to annotate.", "111827", 0, size=10.0))
    writer.add_metadata({"/Title": f"{project.name} — annotated drawings", "/Producer": "Grandee"})
    out = io.BytesIO()
    writer.write(out)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in project.name)[:40] or "project"
    return out.getvalue(), f"{safe}-annotated.pdf"


def _rgb(hex_colour: str) -> ArrayObject:
    return ArrayObject([FloatObject(int(hex_colour[i:i + 2], 16) / 255) for i in (0, 2, 4)])
