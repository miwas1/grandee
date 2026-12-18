"""Django Ninja API for projects, drawings, occurrences, BOQ and exports."""
from __future__ import annotations

import os
from contextlib import nullcontext
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from django.db import transaction
from django.db.models import F, Func, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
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


def _mount_benchmarks() -> None:
    from benchmarks.api import router as benchmarks_router

    api.add_router("/", benchmarks_router)


def _mount_similarity() -> None:
    from similarity.api import router as similarity_router

    api.add_router("/", similarity_router)


def _mount_analysis() -> None:
    # analysis depends on core; core only imports it here, at URL setup.
    from analysis.api import router as analysis_router

    api.add_router("/", analysis_router)


def _mount_ai_review() -> None:
    from analysis.ai_review_api import router as ai_review_router

    api.add_router("/", ai_review_router)


def _mount_takeoff() -> None:
    from core.api_takeoff import router as takeoff_router

    api.add_router("/", takeoff_router)
    # Static takeoff paths (/entities/merge, /entities/bulk) must match before
    # the core /entities/{entity_id} pattern, which otherwise answers 405.
    entry = api._routers.pop()
    api._routers.insert(0, entry)


def _mount_review() -> None:
    from analysis.review_api import router as review_router

    api.add_router("/", review_router)


def _mount_day4() -> None:
    from core.api_day4 import router as day4_router

    api.add_router("/", day4_router)


def _mount_day5() -> None:
    from core.api_day5 import router as day5_router
    from core.api_measure import router as measure_router

    api.add_router("/", day5_router)
    api.add_router("/", measure_router)


def _annotated_sheets(queryset):
    entity_count = (
        Entity.objects.filter(sheet=OuterRef("pk")).order_by().values("sheet")
        .annotate(total=Func(F("pk"), function="COUNT", output_field=IntegerField())).values("total")[:1]
    )
    # Rejected occurrences keep their link as evidence but never count.
    linked_count = (
        Entity.objects.filter(
            sheet=OuterRef("pk"),
            boq_item__isnull=False,
            sheet__counts_toward_quantities=True,
            duplicate_of__isnull=True,
        )
        .exclude(verification=Entity.Verification.REJECTED)
        .order_by().values("sheet")
        .annotate(total=Func(F("pk"), function="COUNT", output_field=IntegerField())).values("total")[:1]
    )
    return queryset.annotate(
        entity_count=Coalesce(Subquery(entity_count), 0),
        linked_count=Coalesce(Subquery(linked_count), 0),
    )


def _parse_version(raw: str):
    value = (raw or "").strip()
    if value.startswith("W/"):
        value = value[2:].strip()
    value = value.strip('"')
    if not value or value == "*":
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise HttpError(400, "updated_at must be an ISO-8601 timestamp.")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _ensure_current(obj, provided, request) -> None:
    """Optimistic concurrency check for PATCH endpoints (409 on a stale copy)."""
    candidates = []
    if provided is not None:
        candidates.append(provided)
    header = request.headers.get("If-Match")
    if header:
        candidates.append(header)
    for raw in candidates:
        expected = _parse_version(raw)
        if expected is None:
            continue
        if expected != obj.updated_at:
            raise HttpError(
                409,
                "This record changed since it was loaded. Reload it and retry "
                f"(current updated_at {obj.updated_at.isoformat()}).",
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
        "building": sheet.building,
        "width_pt": sheet.width_pt,
        "height_pt": sheet.height_pt,
        "rotation": sheet.rotation,
        "display_name": sheet.display_name,
        "full_label": sheet.full_label,
        "entity_count": sheet.entity_count,
        "linked_count": sheet.linked_count,
        "counts_toward_quantities": sheet.counts_toward_quantities,
        "updated_at": sheet.updated_at.isoformat(),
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
        "ai_enabled": bool(project.ai_enabled),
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
    if "ai_enabled" in fields and fields["ai_enabled"] is not None:
        project.ai_enabled = bool(fields["ai_enabled"])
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
    with transaction.atomic():
        drawing.delete()
        try:
            boq_service.assert_items_non_negative(
                affected_items, boq_service.BillIntegrityConflict
            )
        except boq_service.BillIntegrityConflict as exc:
            raise HttpError(409, str(exc))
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
    _ensure_current(sheet, fields.pop("updated_at", None), request)
    if "sheet_number" in fields:
        sheet.sheet_number = (fields["sheet_number"] or "").strip()[:50]
    if "title" in fields:
        sheet.title = (fields["title"] or "").strip()[:200]
    if "revision" in fields:
        sheet.revision = (fields["revision"] or "").strip()[:50]
    if "floor" in fields:
        sheet.floor = (fields["floor"] or "").strip()[:100]
    if "building" in fields:
        sheet.building = (fields["building"] or "").strip()[:120]
    if "rotation" in fields and fields["rotation"] is not None:
        rotation = int(fields["rotation"]) % 360
        if rotation not in (0, 90, 180, 270):
            raise HttpError(400, "Rotation must be 0, 90, 180 or 270 degrees.")
        sheet.rotation = rotation
    affected_ids: list[str] = []
    affected_items: list[dict] = []
    with transaction.atomic():
        if "counts_toward_quantities" in fields:
            if fields["counts_toward_quantities"] is None:
                raise HttpError(400, "counts_toward_quantities must be true or false.")
            new_value = bool(fields["counts_toward_quantities"])
            if new_value != sheet.counts_toward_quantities:
                preview = boq_service.sheet_scope_preview(sheet, new_value)
                affected_ids = list(preview["affected_item_ids"])
                affected_items = preview["items"]
                sheet.counts_toward_quantities = new_value
                sheet.save()
                # Manual overrides are flagged when the scope they relied on moved.
                from core.services import takeoff as takeoff_service

                for row in affected_items:
                    if row["overridden"]:
                        item = BOQItem.objects.filter(id=row["item_id"]).first()
                        if item and "override_scope_changed" not in (item.flags or []):
                            item.flags = [*(item.flags or []), "override_scope_changed"]
                            item.save(update_fields=["flags", "updated_at"])
                try:
                    boq_service.assert_items_non_negative(
                        affected_ids, boq_service.BillIntegrityConflict
                    )
                except boq_service.BillIntegrityConflict as exc:
                    raise HttpError(409, str(exc))
                # Scope changes always invalidate approval, including rows whose
                # manual override keeps the same effective quantity.
                boq_service.invalidate_items(affected_ids, force=True)
                takeoff_service._finalize_items(affected_ids, remove_empty=False)
            else:
                sheet.save()
        else:
            sheet.save()
    payload = _sheet_payload(sheet)
    payload["affected_item_ids"] = affected_ids
    payload["affected_items"] = affected_items
    return payload


@api.get("/sheets/{sheet_id}/scope-preview")
def sheet_scope_preview(request, sheet_id: UUID, counts_toward_quantities: bool):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    return boq_service.sheet_scope_preview(sheet, counts_toward_quantities)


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
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    entity_type = EntityType.objects.filter(id=payload.entity_type_id).first()
    if entity_type is None:
        raise HttpError(400, "Unknown classification.")
    from core.services import takeoff as takeoff_service

    project = sheet.drawing.project
    verification = (
        payload.verification
        if payload.verification is not None
        else Entity.Verification.UNVERIFIED
    )
    # "Add missing entity": once the project has generated sections, a new
    # door/window/opening with no chosen bill row is placed through generation
    # grouping. Otherwise the existing manual (unlinked) behaviour is kept.
    auto_place = (
        not payload.boq_item_id
        and entity_type.category in takeoff_service.GENERATED_CATEGORIES
        and project.sections.filter(
            generated_category__in=takeoff_service.GENERATED_CATEGORIES
        ).exists()
    )
    affected_ids: list[str] = []
    try:
        with (
            history_service.group()
            if (auto_place or payload.boq_item_id)
            else nullcontext()
        ):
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
                verification=verification,
                tag=payload.tag,
                subtype=payload.subtype,
                attributes=payload.attributes,
                bbox=payload.bbox,
                confidence=payload.confidence,
            )
            if auto_place:
                placement = takeoff_service.place_entity(entity)
                affected_ids = list(placement.get("affected_item_ids") or [])
                entity.refresh_from_db()
            elif payload.boq_item_id:
                takeoff_service.refresh_item_flags(payload.boq_item_id)
                affected_ids = [str(payload.boq_item_id)]
    except (entity_service.InvalidEntity, takeoff_service.InvalidTakeoff) as exc:
        raise HttpError(400, str(exc))
    result = entity_service.entity_payload(entity)
    result["affected_item_ids"] = affected_ids
    return result


def _entity_update_kwargs(fields: dict) -> dict:
    entity_type = None
    if fields.get("entity_type_id"):
        entity_type = EntityType.objects.filter(id=fields["entity_type_id"]).first()
        if entity_type is None:
            raise HttpError(400, "Unknown classification.")
    return dict(
        entity_type=entity_type,
        label=fields.get("label") if "label" in fields else None,
        x=fields["x"] if "x" in fields else ...,
        y=fields["y"] if "y" in fields else ...,
        points=fields["points"] if "points" in fields else ...,
        notes=fields.get("notes") if "notes" in fields else None,
        verification=fields.get("verification") if "verification" in fields else None,
        boq_item_id=fields["boq_item_id"] if "boq_item_id" in fields else ...,
        tag=fields["tag"] if "tag" in fields else ...,
        subtype=fields["subtype"] if "subtype" in fields else ...,
        attributes=fields["attributes"] if "attributes" in fields else ...,
        bbox=fields["bbox"] if "bbox" in fields else ...,
    )


@api.patch("/entities/{entity_id}", response=EntityOut)
def update_entity(request, entity_id: UUID, payload: EntityPatch):
    from core.services import history as history_service
    from core.services import spec_change

    entity = get_object_or_404(
        Entity.objects.select_related("sheet__drawing__project", "entity_type"), id=entity_id
    )
    fields = payload.model_dump(exclude_unset=True)
    _ensure_current(entity, fields.pop("updated_at", None), request)
    try:
        decision = spec_change.parse_rate_decision(fields.pop("rate_decision", None))
    except spec_change.InvalidRateDecision as exc:
        raise HttpError(400, str(exc))
    kwargs = _entity_update_kwargs(fields)
    previous_item_id = entity.boq_item_id
    rate_result = None
    try:
        # The edit, its bill regrouping and any rate decision are one undo step.
        # Without a decision the edit keeps its own (possibly ungrouped) history.
        if decision:
            with transaction.atomic(), history_service.group():
                updated = entity_service.update_entity(entity, **kwargs)
                rate_result = spec_change.apply_rate_decision(updated, previous_item_id, decision)
        else:
            updated = entity_service.update_entity(entity, **kwargs)
    except (entity_service.InvalidEntity, spec_change.InvalidRateDecision) as exc:
        raise HttpError(400, str(exc))
    except boq_service.BillIntegrityConflict as exc:
        raise HttpError(409, str(exc))
    result = entity_service.entity_payload(updated)
    affected = list(getattr(updated, "_takeoff_affected_item_ids", []) or [])
    if rate_result and rate_result.get("item_id") and rate_result["item_id"] not in affected:
        affected.append(rate_result["item_id"])
    result["affected_item_ids"] = affected
    return result


@api.post("/entities/{entity_id}/preview-change")
def preview_entity_change(request, entity_id: UUID, payload: EntityPatch):
    """Dry run of an occurrence edit: rows, counts, quantities, approvals and rate status.

    Nothing is saved. Used before a size/class change that may move the
    occurrence to another bill row, so the QS decides the new row's rate.
    """
    from core.services import spec_change

    entity = get_object_or_404(
        Entity.objects.select_related("sheet__drawing__project", "entity_type", "boq_item"), id=entity_id
    )
    fields = payload.model_dump(exclude_unset=True)
    fields.pop("updated_at", None)
    fields.pop("rate_decision", None)
    kwargs = _entity_update_kwargs(fields)
    try:
        return spec_change.preview(entity, lambda: entity_service.update_entity(Entity.objects.get(pk=entity.pk), **kwargs))
    except entity_service.InvalidEntity as exc:
        raise HttpError(400, str(exc))
    except boq_service.BillIntegrityConflict as exc:
        raise HttpError(409, str(exc))


@api.delete("/entities/{entity_id}", response=MessageOut)
def delete_entity(request, entity_id: UUID):
    entity = get_object_or_404(Entity, id=entity_id)
    try:
        entity_service.delete_entity(entity)
    except boq_service.BillIntegrityConflict as exc:
        raise HttpError(409, str(exc))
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
        "generated_category": section.generated_category,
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
        "generated_category": section.generated_category,
    }


@api.delete("/sections/{section_id}", response=MessageOut)
def delete_section(request, section_id: UUID):
    section = get_object_or_404(BOQSection, id=section_id)
    project = section.project
    item_ids = [str(value) for value in section.items.values_list("id", flat=True)]
    section_id_str = str(section.id)
    section.delete()
    history_service.discard_for_items(project, item_ids)
    history_service.discard_for_sections(project, [section_id_str])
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
    _ensure_current(item, fields.pop("updated_at", None), request)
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
    except boq_service.BillIntegrityConflict as exc:
        raise HttpError(409, str(exc))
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
    except boq_service.BillIntegrityConflict as exc:
        raise HttpError(409, str(exc))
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
    except boq_service.BillIntegrityConflict as exc:
        raise HttpError(409, str(exc))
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
def export_workbook(request, project_id: UUID, mode: str = "draft", pricing: str = "priced"):
    project = get_object_or_404(Project, id=project_id)
    mode = (mode or "draft").strip().lower()
    if mode not in ("draft", "reviewed"):
        raise HttpError(400, "mode must be 'draft' or 'reviewed'.")
    pricing = (pricing or "priced").strip().lower()
    if pricing not in boq_service.PRICING_MODES:
        raise HttpError(400, "pricing must be 'priced' or 'quantity_only'.")
    if mode == "reviewed":
        # Imported lazily: core never imports analysis at module level.
        from analysis.review import reviewed_export_blockers

        reasons = reviewed_export_blockers(project) + boq_service.pricing_export_blockers(project, pricing)
        if reasons:
            return JsonResponse(
                {
                    "detail": "Reviewed export refused: " + " ".join(reasons),
                    "reasons": reasons,
                },
                status=409,
            )
    from core.services import measurement_service as _measurement_service

    if _measurement_service.measured_boq_enabled():
        # Day 5: the typed 10-sheet workbook (count, measured and manual paths).
        from core.services import workbook as _workbook

        content, filename = _workbook.build(project, mode=mode, pricing=pricing)
    else:
        content, filename = build_workbook(project, mode=mode, pricing=pricing)
    response = HttpResponse(
        content,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


_mount_grids()
_mount_benchmarks()
_mount_similarity()
_mount_analysis()
_mount_ai_review()
_mount_takeoff()
_mount_review()
_mount_day4()
_mount_day5()
