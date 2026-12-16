"""Django Ninja API for projects, drawings, occurrences, BOQ and exports."""
from __future__ import annotations

import os
from decimal import Decimal
from uuid import UUID

from django.db import transaction
from django.db.models import F, Func, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from ninja import File, Form, NinjaAPI
from ninja.errors import HttpError
from ninja.files import UploadedFile

from core.models import (
    BOQItem,
    BOQSection,
    Drawing,
    Entity,
    EntityType,
    Project,
    QuantityAdjustment,
    Sheet,
)
from core.schemas import (
    DrawingOut,
    EntityIn,
    EntityOut,
    EntityPatch,
    EntityTypeIn,
    EntityTypeOut,
    HistoryStatusOut,
    ItemIn,
    ItemPatch,
    LinkIn,
    MessageOut,
    ProjectIn,
    ProjectOut,
    ProjectPatch,
    SectionIn,
    SectionPatch,
    SheetOut,
    SheetPatch,
)
from core.services import boq as boq_service
from core.services import entities as entity_service
from core.services import history as history_service
from core.services import pdf as pdf_service
from core.services.export import build_workbook

api = NinjaAPI(title="Grandee API", version="0.1.0", urls_namespace="grandee")


def _mount_grids() -> None:
    # Imported here so the grids app can depend on core models without a cycle.
    from grids.api import router as grids_router

    api.add_router("/", grids_router)


def _annotated_sheets(queryset):
    entity_count = (
        Entity.objects.filter(sheet=OuterRef("pk")).order_by().values("sheet")
        .annotate(total=Func(F("pk"), function="COUNT", output_field=IntegerField())).values("total")[:1]
    )
    linked_count = (
        Entity.objects.filter(sheet=OuterRef("pk"), boq_item__isnull=False)
        .order_by().values("sheet")
        .annotate(total=Func(F("pk"), function="COUNT", output_field=IntegerField())).values("total")[:1]
    )
    return queryset.annotate(
        entity_count=Coalesce(Subquery(entity_count), 0),
        linked_count=Coalesce(Subquery(linked_count), 0),
    )


def _annotated_projects(queryset):
    def count(model, path):
        return Coalesce(
            Subquery(
                model.objects.filter(**{path: OuterRef("pk")})
                .order_by().values(path)
                .annotate(total=Func(F("pk"), function="COUNT", output_field=IntegerField())).values("total")[:1]
            ),
            0,
        )

    return queryset.annotate(
        drawing_count=count(Drawing, "project"),
        sheet_count=count(Sheet, "drawing__project"),
        entity_count=count(Entity, "sheet__drawing__project"),
        item_count=count(BOQItem, "section__project"),
    )


def _sheet_payload(sheet: Sheet) -> dict:
    if not hasattr(sheet, "entity_count"):
        sheet = _annotated_sheets(Sheet.objects.filter(pk=sheet.pk)).get()
    return {
        "id": str(sheet.id),
        "drawing_id": str(sheet.drawing_id),
        "page_number": sheet.page_number,
        "sheet_number": sheet.sheet_number,
        "title": sheet.title,
        "revision": sheet.revision,
        "floor": sheet.floor,
        "width_pt": sheet.width_pt,
        "height_pt": sheet.height_pt,
        "rotation": sheet.rotation,
        "display_name": sheet.display_name,
        "full_label": sheet.full_label,
        "entity_count": sheet.entity_count,
        "linked_count": sheet.linked_count,
    }


def _drawing_payload(drawing: Drawing, sheets=None) -> dict:
    if sheets is None:
        sheets = _annotated_sheets(drawing.sheets.all()).order_by("page_number")
    return {
        "id": str(drawing.id),
        "project_id": str(drawing.project_id),
        "title": drawing.title,
        "original_filename": drawing.original_filename,
        "page_count": drawing.page_count,
        "size_bytes": drawing.size_bytes,
        "sha256": drawing.sha256,
        "created_at": drawing.created_at.isoformat(),
        "sheets": [_sheet_payload(sheet) for sheet in sheets],
    }


def _project_payload(project: Project, include_drawings: bool = False) -> dict:
    if not hasattr(project, "drawing_count"):
        project = _annotated_projects(Project.objects.filter(pk=project.pk)).get()
    payload = {
        "id": str(project.id),
        "name": project.name,
        "client_name": project.client_name,
        "location": project.location,
        "currency": project.currency,
        "created_at": project.created_at.isoformat(),
        "updated_at": project.updated_at.isoformat(),
        "drawings": [],
        "drawing_count": project.drawing_count,
        "sheet_count": project.sheet_count,
        "entity_count": project.entity_count,
        "item_count": project.item_count,
    }
    if include_drawings:
        drawings = list(project.drawings.order_by("created_at"))
        sheets_by_drawing: dict = {drawing.id: [] for drawing in drawings}
        for sheet in _annotated_sheets(
            Sheet.objects.filter(drawing__project=project)
        ).order_by("drawing_id", "page_number"):
            sheets_by_drawing[sheet.drawing_id].append(sheet)
        payload["drawings"] = [
            _drawing_payload(drawing, sheets=sheets_by_drawing[drawing.id])
            for drawing in drawings
        ]
    return payload


# --------------------------------------------------------------------------
# Projects
# --------------------------------------------------------------------------
@api.get("/projects", response=list[ProjectOut])
def list_projects(request):
    projects = _annotated_projects(Project.objects.all()).order_by("-updated_at")
    return [_project_payload(project) for project in projects]


@api.post("/projects", response=ProjectOut)
def create_project(request, payload: ProjectIn):
    name = payload.name.strip()
    if not name:
        raise HttpError(400, "A project name is required.")
    project = Project.objects.create(
        name=name,
        client_name=payload.client_name.strip(),
        location=payload.location.strip(),
        currency=(payload.currency.strip() or "NGN")[:3].upper(),
    )
    return _project_payload(project, include_drawings=True)


@api.get("/projects/{project_id}", response=ProjectOut)
def get_project(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return _project_payload(project, include_drawings=True)


@api.patch("/projects/{project_id}", response=ProjectOut)
def update_project(request, project_id: UUID, payload: ProjectPatch):
    project = get_object_or_404(Project, id=project_id)
    fields = payload.model_dump(exclude_unset=True)
    if "name" in fields:
        name = (fields["name"] or "").strip()
        if not name:
            raise HttpError(400, "A project name is required.")
        project.name = name
    for field in ("client_name", "location"):
        if field in fields:
            setattr(project, field, (fields[field] or "").strip())
    if "currency" in fields:
        project.currency = ((fields["currency"] or "NGN").strip() or "NGN")[:3].upper()
    project.save()
    return _project_payload(project, include_drawings=True)


@api.delete("/projects/{project_id}", response=MessageOut)
def delete_project(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    files = [drawing.file.name for drawing in project.drawings.all() if drawing.file]
    project.delete()
    for name in files:
        drawing_storage_delete(name)
    return {"detail": "Project deleted."}


def drawing_storage_delete(name: str) -> None:
    from django.core.files.storage import default_storage

    try:
        if default_storage.exists(name):
            default_storage.delete(name)
    except OSError:
        pass


# --------------------------------------------------------------------------
# Drawings and sheets
# --------------------------------------------------------------------------
@api.post("/projects/{project_id}/drawings", response=DrawingOut)
def upload_drawing(
    request,
    project_id: UUID,
    file: File[UploadedFile],
    title: str = Form(""),
):
    project = get_object_or_404(Project, id=project_id)
    from django.core.exceptions import ValidationError

    try:
        drawing = pdf_service.create_drawing(project, file, title=title)
    except ValidationError as exc:
        raise HttpError(400, " ".join(exc.messages))
    project.save(update_fields=["updated_at"])
    drawing.refresh_from_db()
    return _drawing_payload(drawing)


@api.get("/drawings/{drawing_id}", response=DrawingOut)
def get_drawing(request, drawing_id: UUID):
    drawing = get_object_or_404(Drawing, id=drawing_id)
    return _drawing_payload(drawing)


@api.get("/drawings/{drawing_id}/file")
def drawing_file(request, drawing_id: UUID):
    drawing = get_object_or_404(Drawing, id=drawing_id)
    try:
        path = drawing.file.path
    except (ValueError, NotImplementedError):
        raise HttpError(404, "The stored drawing file is unavailable.")
    if not os.path.exists(path):
        raise HttpError(404, "The stored drawing file is missing.")
    response = FileResponse(open(path, "rb"), content_type="application/pdf")
    safe_name = drawing.original_filename.replace('"', "")
    response["Content-Disposition"] = f'inline; filename="{safe_name}"'
    response["Cache-Control"] = "private, max-age=0, must-revalidate"
    return response


@api.delete("/drawings/{drawing_id}", response=MessageOut)
def delete_drawing(request, drawing_id: UUID):
    drawing = get_object_or_404(Drawing, id=drawing_id)
    project = drawing.project
    file_name = drawing.file.name if drawing.file else ""
    linked = Entity.objects.filter(sheet__drawing=drawing)
    entity_ids = [str(value) for value in linked.values_list("id", flat=True)]
    affected_items = set(
        linked.exclude(boq_item__isnull=True).values_list("boq_item_id", flat=True)
    )
    drawing.delete()
    # Removing evidence changes counts: bill rows must be re-verified.
    history_service.invalidate_items(affected_items)
    if file_name:
        drawing_storage_delete(file_name)
    # Undo snapshots for removed occurrences are no longer applicable.
    history_service.discard_for_entities(project, entity_ids)
    project.history.filter(undone=True).delete()
    return {"detail": "Drawing removed."}


@api.patch("/sheets/{sheet_id}", response=SheetOut)
def update_sheet(request, sheet_id: UUID, payload: SheetPatch):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    fields = payload.model_dump(exclude_unset=True)
    if "sheet_number" in fields:
        sheet.sheet_number = (fields["sheet_number"] or "").strip()[:50]
    if "title" in fields:
        sheet.title = (fields["title"] or "").strip()[:200]
    if "revision" in fields:
        sheet.revision = (fields["revision"] or "").strip()[:50]
    if "floor" in fields:
        sheet.floor = (fields["floor"] or "").strip()[:100]
    if "rotation" in fields and fields["rotation"] is not None:
        rotation = int(fields["rotation"]) % 360
        if rotation not in (0, 90, 180, 270):
            raise HttpError(400, "Rotation must be 0, 90, 180 or 270 degrees.")
        sheet.rotation = rotation
    sheet.save()
    return _sheet_payload(sheet)


# --------------------------------------------------------------------------
# Classifications and occurrences
# --------------------------------------------------------------------------
@api.get("/entity-types", response=list[EntityTypeOut])
def list_entity_types(request):
    return [
        {
            "id": str(entity_type.id),
            "code": entity_type.code,
            "name": entity_type.name,
            "category": entity_type.category,
            "default_unit": entity_type.default_unit,
            "description": entity_type.description,
            "is_system": entity_type.is_system,
        }
        for entity_type in EntityType.objects.all()
    ]


@api.post("/entity-types", response=EntityTypeOut)
def create_entity_type(request, payload: EntityTypeIn):
    code = payload.code.strip().upper()
    if not code:
        raise HttpError(400, "A classification code is required.")
    if EntityType.objects.filter(code__iexact=code).exists():
        raise HttpError(400, f"Classification {code} already exists.")
    if payload.category not in EntityType.Category.values:
        raise HttpError(400, "Unknown category.")
    entity_type = EntityType.objects.create(
        code=code,
        name=payload.name.strip() or code,
        category=payload.category,
        default_unit=payload.default_unit.strip() or "No.",
        description=payload.description.strip(),
    )
    return {
        "id": str(entity_type.id),
        "code": entity_type.code,
        "name": entity_type.name,
        "category": entity_type.category,
        "default_unit": entity_type.default_unit,
        "description": entity_type.description,
        "is_system": entity_type.is_system,
    }


@api.get("/sheets/{sheet_id}/entities", response=list[EntityOut])
def list_sheet_entities(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    entities = sheet.entities.select_related("entity_type", "boq_item").order_by(
        "created_at", "id"
    )
    return [entity_service.entity_payload(entity) for entity in entities]


@api.get("/projects/{project_id}/entities", response=list[EntityOut])
def list_project_entities(
    request, project_id: UUID, item_id: UUID | None = None, sheet_id: UUID | None = None
):
    project = get_object_or_404(Project, id=project_id)
    entities = Entity.objects.select_related("entity_type", "boq_item", "sheet").filter(
        sheet__drawing__project=project
    )
    if item_id:
        entities = entities.filter(boq_item_id=item_id)
    if sheet_id:
        entities = entities.filter(sheet_id=sheet_id)
    return [
        entity_service.entity_payload(entity)
        for entity in entities.order_by("sheet__page_number", "created_at")
    ]


@api.post("/sheets/{sheet_id}/entities", response=EntityOut)
def create_entity(request, sheet_id: UUID, payload: EntityIn):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    entity_type = EntityType.objects.filter(id=payload.entity_type_id).first()
    if entity_type is None:
        raise HttpError(400, "Unknown classification.")
    try:
        entity = entity_service.create_entity(
            sheet,
            entity_type,
            x=payload.x,
            y=payload.y,
            points=payload.points,
            label=payload.label,
            notes=payload.notes,
            boq_item_id=payload.boq_item_id,
            source=payload.source,
        )
    except entity_service.InvalidEntity as exc:
        raise HttpError(400, str(exc))
    return entity_service.entity_payload(entity)


@api.patch("/entities/{entity_id}", response=EntityOut)
def update_entity(request, entity_id: UUID, payload: EntityPatch):
    entity = get_object_or_404(
        Entity.objects.select_related("sheet__drawing__project", "entity_type"), id=entity_id
    )
    fields = payload.model_dump(exclude_unset=True)
    entity_type = None
    if fields.get("entity_type_id"):
        entity_type = EntityType.objects.filter(id=fields["entity_type_id"]).first()
        if entity_type is None:
            raise HttpError(400, "Unknown classification.")
    try:
        updated = entity_service.update_entity(
            entity,
            entity_type=entity_type,
            label=fields.get("label") if "label" in fields else None,
            x=fields["x"] if "x" in fields else ...,
            y=fields["y"] if "y" in fields else ...,
            points=fields["points"] if "points" in fields else ...,
            notes=fields.get("notes") if "notes" in fields else None,
            verification=fields.get("verification") if "verification" in fields else None,
            boq_item_id=fields["boq_item_id"] if "boq_item_id" in fields else ...,
        )
    except entity_service.InvalidEntity as exc:
        raise HttpError(400, str(exc))
    return entity_service.entity_payload(updated)


@api.delete("/entities/{entity_id}", response=MessageOut)
def delete_entity(request, entity_id: UUID):
    entity = get_object_or_404(Entity, id=entity_id)
    entity_service.delete_entity(entity)
    return {"detail": "Occurrence removed. Undo is available."}


# --------------------------------------------------------------------------
# BOQ
# --------------------------------------------------------------------------
@api.get("/projects/{project_id}/boq")
def get_boq(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return boq_service.project_boq(project)


@api.post("/projects/{project_id}/sections")
def create_section(request, project_id: UUID, payload: SectionIn):
    project = get_object_or_404(Project, id=project_id)
    title = payload.title.strip()
    if not title:
        raise HttpError(400, "A section title is required.")
    section = BOQSection.objects.create(
        project=project,
        code=payload.code.strip(),
        title=title,
        sort_order=payload.sort_order,
    )
    return {
        "id": str(section.id),
        "code": section.code,
        "title": section.title,
        "sort_order": section.sort_order,
        "items": [],
        "subtotal": "0.00",
        "incomplete": False,
    }


@api.patch("/sections/{section_id}")
def update_section(request, section_id: UUID, payload: SectionPatch):
    section = get_object_or_404(BOQSection, id=section_id)
    fields = payload.model_dump(exclude_unset=True)
    if "title" in fields:
        title = (fields["title"] or "").strip()
        if not title:
            raise HttpError(400, "A section title is required.")
        section.title = title
    if "code" in fields:
        section.code = (fields["code"] or "").strip()
    if "sort_order" in fields and fields["sort_order"] is not None:
        section.sort_order = fields["sort_order"]
    section.save()
    return {
        "id": str(section.id),
        "code": section.code,
        "title": section.title,
        "sort_order": section.sort_order,
    }


@api.delete("/sections/{section_id}", response=MessageOut)
def delete_section(request, section_id: UUID):
    section = get_object_or_404(BOQSection, id=section_id)
    project = section.project
    item_ids = [str(value) for value in section.items.values_list("id", flat=True)]
    section.delete()
    history_service.discard_for_items(project, item_ids)
    project.history.filter(undone=True).delete()
    return {"detail": "Section and its bill rows removed."}


@api.post("/sections/{section_id}/items")
def create_item(request, section_id: UUID, payload: ItemIn):
    section = get_object_or_404(BOQSection.objects.select_related("project"), id=section_id)
    try:
        rate = boq_service.parse_rate(payload.rate)
        adjustment = boq_service.parse_adjustment(payload.quantity_adjustment)
        override = boq_service.parse_override(payload.override_quantity)
        if adjustment < 0:
            raise boq_service.InvalidBillValue(
                "A new row has no linked markers, so the adjustment cannot be negative."
            )
        if override is not None and not payload.override_reason.strip():
            raise boq_service.InvalidBillValue(
                "A reason is required when overriding a quantity."
            )
    except boq_service.InvalidBillValue as exc:
        raise HttpError(400, str(exc))
    item = BOQItem.objects.create(
        section=section,
        code=payload.code.strip(),
        description=payload.description.strip(),
        unit=payload.unit.strip() or "No.",
        rate=rate,
        quantity_adjustment=adjustment,
        adjustment_reason=payload.adjustment_reason.strip(),
        override_quantity=override,
        override_reason=payload.override_reason.strip() if override is not None else "",
        sort_order=payload.sort_order,
    )
    item.refresh_from_db()
    if adjustment != 0:
        QuantityAdjustment.objects.create(
            item=item,
            kind=QuantityAdjustment.Kind.ADJUSTMENT,
            previous_value=Decimal("0"),
            new_value=adjustment,
            reason=payload.adjustment_reason.strip(),
        )
    if override is not None:
        QuantityAdjustment.objects.create(
            item=item,
            kind=QuantityAdjustment.Kind.OVERRIDE,
            previous_value=None,
            new_value=override,
            reason=payload.override_reason.strip(),
        )
    return boq_service.item_payload(item)


@api.patch("/items/{item_id}")
def update_item(request, item_id: UUID, payload: ItemPatch):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    fields = payload.model_dump(exclude_unset=True)
    kwargs = {}
    for field in (
        "code",
        "description",
        "unit",
        "sort_order",
        "adjustment_reason",
        "override_reason",
        "reason",
    ):
        if field in fields:
            kwargs[field] = fields[field]
    for field in ("rate", "quantity_adjustment", "override_quantity"):
        if field in fields:
            kwargs[field] = fields[field]
    try:
        boq_service.update_item(item, **kwargs)
    except boq_service.InvalidBillValue as exc:
        raise HttpError(400, str(exc))
    return boq_service.item_payload(item)


@api.delete("/items/{item_id}", response=MessageOut)
def delete_item(request, item_id: UUID):
    item = get_object_or_404(BOQItem, id=item_id)
    project = item.section.project
    deleted_id = str(item.id)
    item.delete()
    history_service.discard_for_items(project, [deleted_id])
    project.history.filter(undone=True).delete()
    return {"detail": "Bill row removed. Linked occurrences were kept on the drawing."}


@api.post("/items/{item_id}/links")
def link_entities(request, item_id: UUID, payload: LinkIn):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    try:
        linked, _ = boq_service.link_entities(item, payload.entity_ids)
    except boq_service.InvalidBillValue as exc:
        raise HttpError(400, str(exc))
    except boq_service.LinkConflict as exc:
        raise HttpError(409, str(exc))
    return {
        "detail": f"{len(linked)} occurrence(s) linked.",
        "item": boq_service.item_payload(item),
    }


@api.post("/items/{item_id}/unlink")
def unlink_entities(request, item_id: UUID, payload: LinkIn):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    try:
        removed = boq_service.unlink_entities(item, payload.entity_ids)
    except boq_service.InvalidBillValue as exc:
        raise HttpError(400, str(exc))
    return {
        "detail": f"{len(removed)} occurrence(s) unlinked.",
        "item": boq_service.item_payload(item),
    }


@api.post("/items/{item_id}/verify")
def verify_item(request, item_id: UUID):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    boq_service.verify_item(item)
    return boq_service.item_payload(item)


@api.get("/items/{item_id}/summary")
def item_summary(request, item_id: UUID):
    item = get_object_or_404(BOQItem, id=item_id)
    return boq_service.item_summary(item)


# --------------------------------------------------------------------------
# History and export
# --------------------------------------------------------------------------
@api.get("/projects/{project_id}/history/status", response=HistoryStatusOut)
def history_status(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return history_service.status(project)


@api.post("/projects/{project_id}/history/undo", response=HistoryStatusOut)
def undo(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    try:
        entry = history_service.undo(project)
    except history_service.UndoUnavailable as exc:
        raise HttpError(409, str(exc))
    if entry is None:
        raise HttpError(409, "Nothing to undo.")
    return history_service.status(project)


@api.post("/projects/{project_id}/history/redo", response=HistoryStatusOut)
def redo(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    try:
        entry = history_service.redo(project)
    except history_service.UndoUnavailable as exc:
        raise HttpError(409, str(exc))
    if entry is None:
        raise HttpError(409, "Nothing to redo.")
    return history_service.status(project)


@api.get("/projects/{project_id}/export.xlsx")
def export_workbook(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    content, filename = build_workbook(project)
    response = HttpResponse(
        content,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


_mount_grids()
