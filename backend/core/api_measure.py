"""Day 5 API: measurement engine, measured BOQ, review panel and workbook.

Every endpoint except ``/day5/measure/status`` requires
``GRANDEE_ENABLE_MEASURED_BOQ=1``. Mutating endpoints accept ``preview:
true`` where noted: the change runs inside a savepoint, the affected
measurements, bill rows and totals are reported and everything is rolled
back.
"""
from __future__ import annotations

from functools import wraps
from uuid import UUID

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Router
from ninja.errors import HttpError
from pydantic import BaseModel, ConfigDict

from core.models import (
    BOQItem,
    BOQSection,
    Entity,
    Measurement,
    MeasurementAdjustment,
    OpeningHost,
    Project,
    RoomBoundary,
    Sheet,
    WallJunction,
    WallRun,
)
from core.services import measured_boq as mb
from core.services import measurement_service as ms
from core.services import measurement_setup as setup
from core.services.measurement_service import MeasurementServiceError

router = Router(tags=["day5-measure"])


class AnyIn(BaseModel):
    """Free-form JSON body; every field is validated by the service layer."""

    model_config = ConfigDict(extra="allow")


def _data(payload: AnyIn | None) -> dict:
    return payload.model_dump() if payload is not None else {}


def _by(data: dict) -> str:
    return str(data.get("by") or "reviewer")[:120]


def _guard(fn):
    @wraps(fn)
    def wrapper(request, *args, **kwargs):
        try:
            ms.require_enabled()
            return fn(request, *args, **kwargs)
        except MeasurementServiceError as exc:
            raise HttpError(exc.status, str(exc))
        except Exception as exc:  # description AI and boq validation errors
            from core.services.boq import BillIntegrityConflict, InvalidBillValue
            from core.services.description_ai import DescriptionAIUnavailable

            if isinstance(exc, DescriptionAIUnavailable):
                raise HttpError(exc.status, str(exc))
            if isinstance(exc, InvalidBillValue):
                raise HttpError(400, str(exc))
            if isinstance(exc, BillIntegrityConflict):
                raise HttpError(409, str(exc))
            raise

    return wrapper


def _maybe_preview(project, data, action):
    if data.get("preview"):
        return ms.preview(project, action)
    return action()


@router.get("/day5/measure/status")
def measure_status(request):
    return {
        "measured_boq_enabled": ms.measured_boq_enabled(),
        "wall_measurements_enabled": bool(getattr(settings, "GRANDEE_ENABLE_WALL_MEASUREMENTS", False)),
        "typed_links_enabled": bool(getattr(settings, "GRANDEE_ENABLE_TYPED_BOQ_LINKS", False)),
        "ai_descriptions_enabled": bool(getattr(settings, "GRANDEE_ALLOW_CLAUDE_DESCRIPTIONS", False)),
        "units": ["No.", "mm", "m", "mm2", "m2", "m3"],
        "quantity_types": ["count", "length", "area", "volume", "manual"],
        "work_sections": list(mb.WORK_SECTIONS),
        "compliance_note": "Project-defined measurement rules only; not described as BESMM4 compliant.",
    }


# ---------------------------------------------------------------- profiles
@router.get("/projects/{project_id}/measurement-profile")
@_guard
def get_profile(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return ms.profile_payload(ms.active_profile(project))


@router.patch("/projects/{project_id}/measurement-profile")
@_guard
def patch_profile(request, project_id: UUID, payload: AnyIn):
    project = get_object_or_404(Project, id=project_id)
    data = _data(payload)
    profile = ms.active_profile(project)
    action = lambda: ms.update_profile(profile, rules=data.get("rules"), name=data.get("name"), standard=data.get("standard"),
                                       notes=data.get("notes"), by=_by(data))
    return _maybe_preview(project, data, action)


# ------------------------------------------------------------------- walls
@router.get("/sheets/{sheet_id}/measure/walls")
@_guard
def list_walls(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    walls = WallRun.objects.filter(sheet=sheet, status=WallRun.Status.CONFIRMED).order_by("created_at")
    return {"walls": [setup.wall_payload(w) for w in walls]}


@router.patch("/wall-runs/{wall_run_id}/classification")
@_guard
def classify_wall(request, wall_run_id: UUID, payload: AnyIn):
    wall = get_object_or_404(WallRun.objects.select_related("sheet__drawing__project"), id=wall_run_id)
    data = _data(payload)
    return _maybe_preview(wall.sheet.drawing.project, data, lambda: setup.classify_wall(wall, data, by=_by(data)))


@router.get("/wall-runs/{wall_run_id}/contributions")
@_guard
def wall_contributions(request, wall_run_id: UUID):
    return mb.contributions_for_wall(get_object_or_404(WallRun, id=wall_run_id))


@router.post("/sheets/{sheet_id}/junctions/detect")
@_guard
def detect_junctions(request, sheet_id: UUID, payload: AnyIn | None = None):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    return setup.detect_junctions(sheet, by=_by(_data(payload)))


@router.get("/sheets/{sheet_id}/junctions")
@_guard
def list_junctions(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    return {"junctions": [setup.junction_payload(j) for j in WallJunction.objects.filter(sheet=sheet).order_by("kind", "key")]}


@router.post("/junctions/{junction_id}/review")
@_guard
def review_junction(request, junction_id: UUID, payload: AnyIn):
    junction = get_object_or_404(WallJunction, id=junction_id)
    data = _data(payload)
    return setup.review_junction(junction, status=data.get("status", ""), through_wall_id=data.get("through_wall_id", ""), by=_by(data))


@router.post("/opening-hosts/{host_id}/faces")
@_guard
def host_faces(request, host_id: UUID, payload: AnyIn):
    host = get_object_or_404(OpeningHost, id=host_id)
    data = _data(payload)
    return {"changes": ms.set_opening_faces(host, data.get("faces") or [], by=_by(data))}


# ------------------------------------------------------------------- rooms
@router.get("/projects/{project_id}/room-boundaries")
@_guard
def list_rooms(request, project_id: UUID):
    return {"rooms": setup.list_rooms(get_object_or_404(Project, id=project_id))}


@router.post("/projects/{project_id}/room-boundaries")
@_guard
def create_room(request, project_id: UUID, payload: AnyIn):
    project = get_object_or_404(Project, id=project_id)
    data = _data(payload)
    return setup.create_room_boundary(project, data, by=_by(data))


@router.post("/sheets/{sheet_id}/room-boundaries/derive")
@_guard
def derive_room(request, sheet_id: UUID, payload: AnyIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    data = _data(payload)
    return setup.derive_room_boundary(sheet, str(data.get("room_key") or ""), by=_by(data), name=data.get("name", ""))


@router.patch("/room-boundaries/{boundary_id}")
@_guard
def patch_room(request, boundary_id: UUID, payload: AnyIn):
    boundary = get_object_or_404(RoomBoundary, id=boundary_id)
    data = _data(payload)
    return _maybe_preview(boundary.project, data, lambda: setup.update_room_boundary(boundary, data, by=_by(data)))


# ------------------------------------------------------------ measurements
@router.get("/projects/{project_id}/measurements")
@_guard
def list_measurements(request, project_id: UUID, work_item: str = "", status: str = "", include_superseded: bool = False):
    project = get_object_or_404(Project, id=project_id)
    qs = project.measurements.select_related("sheet", "wall_run").order_by("work_item", "label", "created_at")
    if not include_superseded:
        qs = qs.exclude(status=Measurement.Status.SUPERSEDED)
    if work_item:
        qs = qs.filter(work_item=work_item)
    if status:
        qs = qs.filter(status=status)
    return {"measurements": [ms.measurement_payload(m, detail=False) for m in qs]}


@router.post("/projects/{project_id}/measurements/build")
@_guard
def build_measurements(request, project_id: UUID, payload: AnyIn | None = None):
    project = get_object_or_404(Project, id=project_id)
    data = _data(payload)
    walls = WallRun.objects.filter(sheet__drawing__project=project, status=WallRun.Status.CONFIRMED)
    if data.get("sheet_ids"):
        walls = walls.filter(sheet_id__in=data["sheet_ids"])
    ids = []
    for wall in walls:
        ids += [str(m.id) for m in ms.ensure_wall_measurements(wall, work_items=data.get("work_items"))]
    for boundary in project.room_boundaries.exclude(status=RoomBoundary.Status.SUPERSEDED):
        ids += [str(m.id) for m in ms.ensure_room_measurements(boundary)]
    return {"measurement_ids": ids}


@router.post("/projects/{project_id}/measurements/custom")
@_guard
def create_custom(request, project_id: UUID, payload: AnyIn):
    project = get_object_or_404(Project, id=project_id)
    data = _data(payload)
    return ms.measurement_payload(ms.create_custom_measurement(project, data, by=_by(data)))


@router.post("/projects/{project_id}/measurements/issue")
@_guard
def issue(request, project_id: UUID, payload: AnyIn):
    project = get_object_or_404(Project, id=project_id)
    data = _data(payload)
    return ms.issue_snapshots(project, label=str(data.get("label") or "Issued measurements"), by=_by(data))


@router.get("/measurements/{measurement_id}")
@_guard
def get_measurement(request, measurement_id: UUID):
    return ms.measurement_payload(get_object_or_404(Measurement, id=measurement_id))


@router.patch("/measurements/{measurement_id}")
@_guard
def patch_measurement(request, measurement_id: UUID, payload: AnyIn):
    m = get_object_or_404(Measurement, id=measurement_id)
    data = _data(payload)
    action = lambda: ms.measurement_payload(ms.update_custom_measurement(m, data, by=_by(data)))
    return _maybe_preview(m.project, data, action)


@router.post("/measurements/{measurement_id}/recalculate")
@_guard
def recalc(request, measurement_id: UUID):
    m = get_object_or_404(Measurement, id=measurement_id)
    return {"changes": ms.recalculate_many([m.id], by="reviewer", reason="Manual recalculation")}


@router.post("/measurements/{measurement_id}/verify")
@_guard
def verify(request, measurement_id: UUID, payload: AnyIn | None = None):
    m = get_object_or_404(Measurement, id=measurement_id)
    return ms.measurement_payload(ms.verify_measurement(m, by=_by(_data(payload))))


@router.post("/measurements/{measurement_id}/exclude")
@_guard
def exclude(request, measurement_id: UUID, payload: AnyIn):
    m = get_object_or_404(Measurement, id=measurement_id)
    data = _data(payload)
    return ms.set_excluded(m, bool(data.get("excluded", True)), by=_by(data), reason=str(data.get("reason") or ""))


@router.patch("/measurements/{measurement_id}/inputs/{name}")
@_guard
def patch_input(request, measurement_id: UUID, name: str, payload: AnyIn):
    m = get_object_or_404(Measurement, id=measurement_id)
    data = _data(payload)
    action = lambda: {"changes": ms.set_manual_input(m, name, data, by=_by(data)),
                      "measurement": ms.measurement_payload(Measurement.objects.get(pk=m.pk))}
    return _maybe_preview(m.project, data, action)


@router.post("/measurements/{measurement_id}/adjustments")
@_guard
def add_adjustment(request, measurement_id: UUID, payload: AnyIn):
    m = get_object_or_404(Measurement, id=measurement_id)
    data = _data(payload)
    return _maybe_preview(m.project, data, lambda: ms.add_adjustment(m, data, by=_by(data)))


@router.post("/adjustments/{adjustment_id}/{action}")
@_guard
def adjustment_action(request, adjustment_id: UUID, action: str, payload: AnyIn | None = None):
    adj = get_object_or_404(MeasurementAdjustment.objects.select_related("measurement__project"), id=adjustment_id)
    data = _data(payload)
    if action == "approve":
        run = lambda: ms.approve_adjustment(adj, by=_by(data), reason=str(data.get("reason") or ""))
    elif action in ("reject", "exclude", "undo", "restore"):
        run = lambda: ms.set_adjustment_status(adj, action, by=_by(data), reason=str(data.get("reason") or ""))
    else:
        raise HttpError(404, "Unknown adjustment action.")
    return _maybe_preview(adj.measurement.project, data, run)


@router.patch("/adjustments/{adjustment_id}")
@_guard
def modify_adjustment(request, adjustment_id: UUID, payload: AnyIn):
    adj = get_object_or_404(MeasurementAdjustment.objects.select_related("measurement__project"), id=adjustment_id)
    data = _data(payload)
    fields = {k: v for k, v in data.items() if k in ("width", "height", "multiplier", "reason", "expected_version")}
    return _maybe_preview(adj.measurement.project, data, lambda: ms.modify_adjustment(adj, fields, by=_by(data), approve=bool(data.get("approve"))))


@router.post("/projects/{project_id}/adjustments/approve-bulk")
@_guard
def approve_adjustments_bulk(request, project_id: UUID, payload: AnyIn | None = None):
    project = get_object_or_404(Project, id=project_id)
    data = _data(payload)
    ids = [str(v) for v in (data.get("adjustment_ids") or [])]
    return _maybe_preview(project, data, lambda: mb.bulk_approve_adjustments(project, ids, by=_by(data)))


@router.post("/projects/{project_id}/measurements/verify-bulk")
@_guard
def verify_measurements_bulk(request, project_id: UUID, payload: AnyIn | None = None):
    project = get_object_or_404(Project, id=project_id)
    data = _data(payload)
    ids = [str(v) for v in (data.get("measurement_ids") or [])]
    return _maybe_preview(project, data, lambda: mb.bulk_verify_measurements(project, ids, by=_by(data)))


@router.post("/projects/{project_id}/items/verify-bulk")
@_guard
def verify_items_bulk(request, project_id: UUID, payload: AnyIn | None = None):
    project = get_object_or_404(Project, id=project_id)
    data = _data(payload)
    ids = [str(v) for v in (data.get("item_ids") or [])]
    return mb.bulk_verify_items(project, ids)


# --------------------------------------------------------------------- BOQ
@router.post("/projects/{project_id}/boq/generate-measured")
@_guard
def generate_boq(request, project_id: UUID, payload: AnyIn | None = None):
    project = get_object_or_404(Project, id=project_id)
    data = _data(payload)
    return mb.generate(project, data, by=_by(data))


@router.get("/items/{item_id}/measurements")
@_guard
def item_measurements(request, item_id: UUID):
    return mb.item_breakdown(get_object_or_404(BOQItem, id=item_id))


@router.patch("/items/{item_id}/typed")
@_guard
def patch_typed(request, item_id: UUID, payload: AnyIn):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    data = _data(payload)
    from core.services import boq as boq_service

    return boq_service.item_payload(mb.update_typed_fields(item, data, by=_by(data)))


@router.post("/items/{item_id}/measurements/attach")
@_guard
def attach(request, item_id: UUID, payload: AnyIn):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    data = _data(payload)
    from core.services import boq as boq_service

    return boq_service.item_payload(mb.attach_measurements(item, list(data.get("measurement_ids") or []), by=_by(data)))


@router.post("/items/{item_id}/measurements/detach")
@_guard
def detach(request, item_id: UUID, payload: AnyIn):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    data = _data(payload)
    from core.services import boq as boq_service

    return boq_service.item_payload(mb.detach_measurements(item, list(data.get("measurement_ids") or []), by=_by(data)))


@router.post("/items/{item_id}/split-measured")
@_guard
def split_measured(request, item_id: UUID, payload: AnyIn):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    data = _data(payload)
    return mb.split_measured_item(item, [str(v) for v in data.get("measurement_ids") or []], by=_by(data))


@router.post("/items/{item_id}/merge-measured")
@_guard
def merge_measured(request, item_id: UUID, payload: AnyIn):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    data = _data(payload)
    return mb.merge_measured_items(item, [str(v) for v in data.get("source_ids") or []], by=_by(data))


@router.post("/sections/{section_id}/rows")
@_guard
def insert_row(request, section_id: UUID, payload: AnyIn):
    section = get_object_or_404(BOQSection.objects.select_related("project"), id=section_id)
    data = _data(payload)
    return mb.insert_row(section, data, by=_by(data))


@router.post("/items/{item_id}/duplicate")
@_guard
def duplicate(request, item_id: UUID):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    return mb.duplicate_row(item)


@router.post("/items/{item_id}/move")
@_guard
def move(request, item_id: UUID, payload: AnyIn):
    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    data = _data(payload)
    return mb.move_row(item, section_id=data.get("section_id"), position=int(data.get("position") or 0))


@router.post("/sections/{section_id}/renumber")
@_guard
def renumber(request, section_id: UUID):
    return mb.renumber_section(get_object_or_404(BOQSection.objects.select_related("project"), id=section_id))


@router.post("/projects/{project_id}/boq/descriptions/regenerate")
@_guard
def regenerate_descriptions(request, project_id: UUID):
    return mb.regenerate_descriptions(get_object_or_404(Project, id=project_id))


@router.post("/items/{item_id}/description/suggest")
@_guard
def suggest_description(request, item_id: UUID, payload: AnyIn | None = None):
    from core.services import description_ai

    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    return description_ai.suggest(item, by=_by(_data(payload)))


@router.post("/items/{item_id}/description/apply")
@_guard
def apply_description(request, item_id: UUID, payload: AnyIn | None = None):
    from core.services import boq as boq_service
    from core.services import description_ai

    item = get_object_or_404(BOQItem.objects.select_related("section__project"), id=item_id)
    return boq_service.item_payload(description_ai.apply(item, by=_by(_data(payload))))


@router.get("/entities/{entity_id}/contributions")
@_guard
def entity_contributions(request, entity_id: UUID):
    entity = get_object_or_404(Entity.objects.select_related("entity_type", "boq_item__section"), id=entity_id)
    return mb.contributions_for_entity(entity)


@router.get("/projects/{project_id}/review-panel")
@_guard
def review_panel(request, project_id: UUID):
    return mb.review_panel(get_object_or_404(Project, id=project_id))


@router.get("/projects/{project_id}/quantity-parity")
@_guard
def quantity_parity(request, project_id: UUID):
    from core.services import quantity_parity as qp

    return qp.report(get_object_or_404(Project, id=project_id))


@router.get("/projects/{project_id}/boq-workbook.xlsx")
@_guard
def boq_workbook(request, project_id: UUID, mode: str = "draft", pricing: str = "priced"):
    from core.services import workbook
    from core.services.boq import PRICING_MODES, pricing_export_blockers

    project = get_object_or_404(Project, id=project_id)
    mode = (mode or "draft").strip().lower()
    if mode not in ("draft", "reviewed"):
        raise HttpError(400, "mode must be 'draft' or 'reviewed'.")
    pricing = (pricing or "priced").strip().lower()
    if pricing not in PRICING_MODES:
        raise HttpError(400, "pricing must be 'priced' or 'quantity_only'.")
    if mode == "reviewed":
        from analysis.review import reviewed_export_blockers

        reasons = reviewed_export_blockers(project) + pricing_export_blockers(project, pricing)
        if reasons:
            from django.http import JsonResponse

            return JsonResponse({"detail": "Reviewed export blocked: " + " ".join(reasons), "reasons": reasons}, status=409)
    data, filename = workbook.build(project, mode=mode, pricing=pricing)
    response = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@router.get("/projects/{project_id}/annotated.pdf")
@_guard
def annotated_pdf(request, project_id: UUID):
    from core.services import annotated_pdf as ap

    project = get_object_or_404(Project, id=project_id)
    data, filename = ap.build(project)
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
