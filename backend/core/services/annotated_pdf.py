"""Annotated drawing PDF: identifiable markers for elements referenced by the bill.

Each referenced construction element gets a rectangle (or polyline for walls)
annotation and a short free-text label carrying its bill item code and a
stable id prefix, so the drawing stays useful outside the application.
Only pages that carry referenced elements are included. The original drawing
file is never modified; a new PDF is written.

Coordinates are normalised against the unrotated page in PDF user space
(origin bottom-left), offset by the page's media box origin.
"""
from __future__ import annotations

import io

from pypdf import PdfReader, PdfWriter
from pypdf.annotations import FreeText, PolyLine, Rectangle

from core.models import Entity, Measurement, MeasurementAdjustment, Project, is_counted_entity

COLOURS = {"count": "1d4ed8", "measurement": "047857", "deduction": "b91c1c"}


def _box(page, bbox):
    box = page.mediabox
    x0, y0 = float(box.left), float(box.bottom)
    w, h = float(box.width), float(box.height)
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
            offsets: dict[str, int] = {}
            for marker in page_markers[page_number]:
                colour = COLOURS[marker["kind"]]
                if "wall" in marker:
                    wall = marker["wall"]
                    box = page.mediabox
                    pts = [(float(box.left) + p[0] * float(box.width), float(box.bottom) + p[1] * float(box.height)) for p in wall.points or []]
                    if len(pts) < 2:
                        continue
                    annotation = PolyLine(vertices=pts)
                    annotation[NameKey("/C")] = _rgb(colour)
                    writer.add_annotation(page_number=index, annotation=annotation)
                    anchor = pts[0]
                    rect = [anchor[0], anchor[1], anchor[0] + 150, anchor[1] + 12]
                else:
                    rect = _entity_box(page, marker["entity"])
                    if rect is None:
                        continue
                    annotation = Rectangle(rect=rect)
                    annotation[NameKey("/C")] = _rgb(colour)
                    writer.add_annotation(page_number=index, annotation=annotation)
                key = f"{round(rect[0])}:{round(rect[1])}"
                shift = offsets.get(key, 0)
                offsets[key] = shift + 1
                label_rect = [rect[0], rect[3] + 1 + shift * 9, rect[0] + 170, rect[3] + 10 + shift * 9]
                text = FreeText(text=marker["label"][:80], rect=label_rect, font_size="6pt", font_color=colour, border_color=colour,
                                background_color="ffffff")
                writer.add_annotation(page_number=index, annotation=text)
            pages += 1
    if pages == 0:
        writer.add_blank_page(width=595, height=842)
        writer.add_annotation(page_number=0, annotation=FreeText(
            text="No referenced construction elements to annotate.", rect=[50, 780, 450, 800], font_size="10pt"))
    writer.add_metadata({"/Title": f"{project.name} — annotated drawings", "/Producer": "Grandee"})
    out = io.BytesIO()
    writer.write(out)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in project.name)[:40] or "project"
    return out.getvalue(), f"{safe}-annotated.pdf"


def _rgb(hex_colour: str):
    from pypdf.generic import ArrayObject, FloatObject

    return ArrayObject([FloatObject(int(hex_colour[i:i + 2], 16) / 255) for i in (0, 2, 4)])


def NameKey(name: str):
    from pypdf.generic import NameObject

    return NameObject(name)
