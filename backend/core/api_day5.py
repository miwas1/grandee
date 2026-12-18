"""Feature-flagged Day 5 endpoints: dimension evidence, measurements,
calibration, associations, chain derivation, snapping, OCR and AI hooks.

No endpoint here writes a bill quantity.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from django.conf import settings
from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from core.models import DimensionAssociation, DimensionEvidence, ScaleCalibration, Sheet
from core.services import dimension_ocr, dimension_service

router = Router(tags=["day5"])


def _handle(fn):
    try:
        return fn()
    except dimension_service.DimensionError as exc:
        raise HttpError(exc.status, str(exc))


def _recalc_dependents(dimension_id) -> list:
    """Day 6: recalculate the measurements a dimension feeds once its evidence changes.

    A confirmed (or rejected/deleted) dimension or association changes the
    source of a wall/opening/room value; the dependent measurements are
    recalculated immediately so the bill never waits for a manual
    "recalculate" call. Nothing happens while the measured BOQ is off.
    """
    from core.services import measurement_service as ms

    if not ms.measured_boq_enabled():
        return []
    dim = DimensionEvidence.objects.filter(id=dimension_id).first()
    if dim is None:
        return []
    ids = set(ms.measurements_for_source("dimension", dim.id))
    for assoc in DimensionAssociation.objects.filter(dimension=dim):
        if assoc.target_kind in ("wall_run", "wall_segment", "wall_face"):
            ids |= set(ms.measurements_for_source("wall_run", assoc.target_id))
        elif assoc.target_kind in ("door", "window", "opening"):
            ids |= set(ms.measurements_for_source("opening", assoc.target_id))
        elif assoc.target_kind == "room":
            ids |= set(ms.measurements_for_source("room_boundary", assoc.target_id))
    if not ids:
        return []
    return ms.recalculate_many(sorted(ids), by="system", reason="Dimension evidence changed")


def _then_recalc(dimension_id, action):
    def run():
        result = action()
        changes = _recalc_dependents(dimension_id)
        if isinstance(result, dict):
            result = {**result, "measurement_changes": changes}
        return result

    return run


def _sheet(sheet_id: UUID) -> Sheet:
    return get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)


def _dim(dimension_id: UUID) -> DimensionEvidence:
    return get_object_or_404(DimensionEvidence.objects.select_related("sheet__drawing__project", "project", "drawing"), id=dimension_id)


def _cal(calibration_id: UUID) -> ScaleCalibration:
    return get_object_or_404(ScaleCalibration.objects.select_related("sheet__drawing"), id=calibration_id)


class ExtractIn(Schema):
    region: list[float] | None = None
    settings: dict | None = None
    convention: str | None = None
    by: str = ""


class MeasurementIn(Schema):
    kind: str
    points: list[Any] | None = None
    value: Any = None
    unit: str | None = None
    measurement_kind: str | None = None
    role: str | None = None
    region: list[float] | None = None
    target: dict | None = None
    snapping: dict | None = None
    by: str = ""


class PatchIn(Schema):
    value: Any = None
    unit: str | None = None
    points: list[Any] | None = None
    role: str | None = None
    reason: str = ""
    by: str = ""


class ByIn(Schema):
    by: str = ""
    reason: str = ""


class SourceIn(Schema):
    kind: str
    value: Any = None
    unit: str | None = None
    schedule_record_id: str | None = None
    field: str | None = None
    reason: str = ""
    details: dict | None = None
    by: str = ""


class AssociationIn(Schema):
    target_kind: str
    target_id: str
    role: str = ""
    status: str = "proposed"
    detail: dict | None = None
    by: str = ""


class AssociationReviewIn(Schema):
    status: str
    by: str = ""


class DeriveIn(Schema):
    overall_id: str
    component_ids: list[str]
    target_id: str | None = None
    by: str = ""


class AutoCalIn(Schema):
    region: list[float] | None = None
    viewport_label: str = ""
    tolerance_pct: Any = None
    by: str = ""


class TwoPointIn(Schema):
    points: list[Any]
    distance: Any = None
    unit: str = "mm"
    region: list[float] | None = None
    viewport_label: str = ""
    tolerance_pct: Any = None
    preview_only: bool = False
    confirm: bool = False
    by: str = ""


class PrintedScaleIn(Schema):
    scale: str
    paper: str | None = None
    region: list[float] | None = None
    viewport_label: str = ""
    tolerance_pct: Any = None
    by: str = ""


class ConfirmCalIn(Schema):
    by: str = ""
    acknowledge_warnings: bool = False
    note: str = ""


class CheckIn(Schema):
    dimension_ids: list[str] | None = None
    manual: list[dict] | None = None
    by: str = ""


class OcrIn(Schema):
    region: list[float]
    force: bool = False


@router.get("/day5/status")
def day5_status(request):
    return {
        "dimensions_enabled": dimension_service.dimensions_enabled(),
        "ai_dimensions_enabled": bool(getattr(settings, "GRANDEE_ALLOW_CLAUDE_DIMENSIONS", False)),
        "ocr": dimension_ocr.engine_status(),
        "default_tolerance_pct": 2.0,
        "live_measured_boq": False,
    }


@router.post("/sheets/{sheet_id}/dimensions/extract")
def extract_dimensions(request, sheet_id: UUID, payload: ExtractIn):
    sheet = _sheet(sheet_id)
    return _handle(lambda: dimension_service.extract_sheet(sheet, region=payload.region, settings_override=payload.settings, convention=payload.convention, by=payload.by))


@router.get("/sheets/{sheet_id}/dimensions")
def list_dimensions(request, sheet_id: UUID, include_deleted: bool = False):
    sheet = _sheet(sheet_id)

    def action():
        dimension_service.require_dimensions()
        return {"sheet_id": str(sheet.id), "dimensions": dimension_service.list_sheet_dimensions(sheet, include_deleted=include_deleted)}

    return _handle(action)


@router.post("/sheets/{sheet_id}/measurements")
def create_measurement(request, sheet_id: UUID, payload: MeasurementIn):
    sheet = _sheet(sheet_id)
    data = payload.model_dump()
    return _handle(lambda: dimension_service.create_measurement(sheet, data, by=payload.by))


@router.get("/dimensions/{dimension_id}")
def get_dimension(request, dimension_id: UUID):
    dim = _dim(dimension_id)

    def action():
        dimension_service.require_dimensions()
        return dimension_service.dimension_payload(dim)

    return _handle(action)


@router.patch("/dimensions/{dimension_id}")
def patch_dimension(request, dimension_id: UUID, payload: PatchIn):
    dim = _dim(dimension_id)
    patch = payload.model_dump(exclude_unset=True)
    return _handle(lambda: dimension_service.update_dimension(dim, patch, by=payload.by, reason=payload.reason))


@router.post("/dimensions/{dimension_id}/confirm")
def confirm_dimension(request, dimension_id: UUID, payload: ByIn | None = None):
    dim = _dim(dimension_id)
    data = payload or ByIn()
    return _handle(_then_recalc(dim.id, lambda: dimension_service.confirm_dimension(dim, by=data.by)))


@router.post("/dimensions/{dimension_id}/reject")
def reject_dimension(request, dimension_id: UUID, payload: ByIn | None = None):
    dim = _dim(dimension_id)
    data = payload or ByIn()
    return _handle(_then_recalc(dim.id, lambda: dimension_service.reject_dimension(dim, by=data.by, reason=data.reason)))


@router.post("/dimensions/{dimension_id}/delete")
def delete_dimension(request, dimension_id: UUID, payload: ByIn | None = None):
    dim = _dim(dimension_id)
    data = payload or ByIn()
    return _handle(_then_recalc(dim.id, lambda: dimension_service.delete_dimension(dim, by=data.by, reason=data.reason)))


@router.post("/dimensions/{dimension_id}/sources")
def replace_source(request, dimension_id: UUID, payload: SourceIn):
    dim = _dim(dimension_id)
    return _handle(_then_recalc(dim.id, lambda: dimension_service.replace_source(dim, payload.model_dump(), by=payload.by)))


@router.post("/dimensions/{dimension_id}/recalculate")
def recalculate_dimension(request, dimension_id: UUID, payload: ByIn | None = None):
    dim = _dim(dimension_id)
    data = payload or ByIn()
    return _handle(lambda: dimension_service.recalculate(dim, by=data.by))


@router.get("/dimensions/{dimension_id}/revisions")
def dimension_revisions(request, dimension_id: UUID):
    dim = _dim(dimension_id)

    def action():
        dimension_service.require_dimensions()
        return {"dimension_id": str(dim.id), "revisions": dimension_service.revisions(dim)}

    return _handle(action)


@router.post("/dimensions/{dimension_id}/associations")
def add_association(request, dimension_id: UUID, payload: AssociationIn):
    dim = _dim(dimension_id)
    return _handle(
        _then_recalc(dim.id, lambda: dimension_service.add_association(
            dim, target_kind=payload.target_kind, target_id=payload.target_id, role=payload.role, by=payload.by, status=payload.status, detail=payload.detail
        ))
    )


@router.post("/dimension-associations/{association_id}/review")
def review_association(request, association_id: UUID, payload: AssociationReviewIn):
    assoc = get_object_or_404(DimensionAssociation, id=association_id)
    return _handle(_then_recalc(assoc.dimension_id, lambda: dimension_service.review_association(assoc, status=payload.status, by=payload.by)))


@router.post("/dimensions/{dimension_id}/ai-interpret")
def ai_interpret(request, dimension_id: UUID, payload: ByIn | None = None):
    dim = _dim(dimension_id)
    data = payload or ByIn()
    return _handle(lambda: dimension_service.ai_interpret(dim, by=data.by))


@router.post("/sheets/{sheet_id}/dimension-chains/derive")
def derive_segment(request, sheet_id: UUID, payload: DeriveIn):
    sheet = _sheet(sheet_id)
    return _handle(lambda: dimension_service.derive_segment(sheet, overall_id=payload.overall_id, component_ids=payload.component_ids, target_id=payload.target_id, by=payload.by))


@router.get("/sheets/{sheet_id}/dimension-graph")
def dimension_graph(request, sheet_id: UUID):
    sheet = _sheet(sheet_id)
    return _handle(lambda: dimension_service.sheet_graph(sheet))


@router.get("/sheets/{sheet_id}/snap-points")
def snap_points(request, sheet_id: UUID, x0: float | None = None, y0: float | None = None, x1: float | None = None, y1: float | None = None):
    sheet = _sheet(sheet_id)
    region = [x0, y0, x1, y1] if None not in (x0, y0, x1, y1) else None
    return _handle(lambda: dimension_service.snap_points(sheet, region=region))


@router.post("/sheets/{sheet_id}/dimension-ocr")
def ocr_region(request, sheet_id: UUID, payload: OcrIn):
    sheet = _sheet(sheet_id)
    return _handle(lambda: dimension_service.ocr_region(sheet, payload.model_dump()))


@router.get("/sheets/{sheet_id}/calibrations")
def list_calibrations(request, sheet_id: UUID):
    sheet = _sheet(sheet_id)

    def action():
        dimension_service.require_dimensions()
        return {"sheet_id": str(sheet.id), "calibrations": dimension_service.list_calibrations(sheet)}

    return _handle(action)


@router.post("/sheets/{sheet_id}/calibrations/auto")
def auto_calibrate(request, sheet_id: UUID, payload: AutoCalIn):
    sheet = _sheet(sheet_id)
    return _handle(lambda: dimension_service.auto_calibrate_sheet(sheet, region=payload.region, viewport_label=payload.viewport_label, tolerance_pct=payload.tolerance_pct, by=payload.by))


@router.post("/sheets/{sheet_id}/calibrations/two-point")
def two_point(request, sheet_id: UUID, payload: TwoPointIn):
    sheet = _sheet(sheet_id)
    data = payload.model_dump()
    if payload.preview_only:
        return _handle(lambda: dimension_service.preview_two_point(sheet, data))
    return _handle(lambda: dimension_service.create_two_point(sheet, data, by=payload.by))


@router.post("/sheets/{sheet_id}/calibrations/printed-scale")
def printed_scale(request, sheet_id: UUID, payload: PrintedScaleIn):
    sheet = _sheet(sheet_id)
    return _handle(lambda: dimension_service.printed_scale_calibration(sheet, payload.model_dump(), by=payload.by))


@router.post("/calibrations/{calibration_id}/confirm")
def confirm_calibration(request, calibration_id: UUID, payload: ConfirmCalIn | None = None):
    cal = _cal(calibration_id)
    data = payload or ConfirmCalIn()
    return _handle(lambda: dimension_service.confirm_calibration(cal, by=data.by, acknowledge_warnings=data.acknowledge_warnings, note=data.note))


@router.post("/calibrations/{calibration_id}/reject")
def reject_calibration(request, calibration_id: UUID, payload: ByIn | None = None):
    cal = _cal(calibration_id)
    data = payload or ByIn()
    return _handle(lambda: dimension_service.reject_calibration(cal, by=data.by, reason=data.reason))


@router.post("/calibrations/{calibration_id}/check")
def check_calibration(request, calibration_id: UUID, payload: CheckIn):
    cal = _cal(calibration_id)
    return _handle(lambda: dimension_service.check_calibration(cal, payload.model_dump(), by=payload.by))
