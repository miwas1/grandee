"""Benchmark annotation endpoints (mounted on the main Grandee API)."""
from __future__ import annotations

from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from core.models import Drawing, Sheet

from . import detector_service, services
from .models import AnnotationObject, AnnotationRegion, AnnotationSet, DetectionRun

router = Router(tags=["benchmarks"])


class SetIn(Schema):
    version_label: str
    reviewer: str = ""
    notes: str = ""
    origin: str = "human"
    is_ground_truth: bool = False
    document_format: str = ""


class SetPatch(Schema):
    version_label: str | None = None
    reviewer: str | None = None
    notes: str | None = None
    origin: str | None = None
    is_ground_truth: bool | None = None
    status: str | None = None


class ObjectIn(Schema):
    sheet_id: str
    category: str
    geometry_type: str = "bbox"
    bbox: list[float] | None = None
    segment: list[list[float]] | None = None
    tag: str = ""
    ambiguous: bool = False
    source: str = "manual"
    notes: str = ""
    classification_confirmed: bool = False


class ObjectPatch(Schema):
    category: str | None = None
    geometry_type: str | None = None
    bbox: list[float] | None = None
    segment: list[list[float]] | None = None
    tag: str | None = None
    ambiguous: bool | None = None
    classification_confirmed: bool | None = None
    notes: str | None = None


class RegionIn(Schema):
    sheet_id: str
    kind: str = "excluded"
    bbox: list[float]
    label: str = ""
    notes: str = ""
    source: str = "manual"


class PagePatch(Schema):
    status: str
    notes: str | None = None


class ImportIn(Schema):
    payload: dict
    version_label: str = ""
    reviewer: str = ""
    is_ground_truth: bool = False


class DetectorRunIn(Schema):
    detectors: list[str]
    options: dict | None = None
    include_ensemble: bool = False
    ensemble_name: str | None = None


class RunReviewIn(Schema):
    annotation_set_id: str | None = None


class CompareIn(Schema):
    other_set_id: str
    iou_threshold: float = 0.5
    segment_tolerance: float = 0.02
    include_unconfirmed: bool = False
    include_ambiguous: bool = False


def _raise(exc: services.AnnotationServiceError):
    raise HttpError(exc.status if hasattr(exc, "status") else 400, str(exc))


@router.get("/drawings/{drawing_id}/annotation-sets")
def list_sets(request, drawing_id: UUID):
    drawing = get_object_or_404(Drawing, id=drawing_id)
    return [services.set_summary(item) for item in drawing.annotation_sets.all()]


@router.post("/drawings/{drawing_id}/annotation-sets")
def create_set(request, drawing_id: UUID, payload: SetIn):
    drawing = get_object_or_404(Drawing, id=drawing_id)
    try:
        annotation_set = services.create_set(
            drawing,
            version_label=payload.version_label,
            reviewer=payload.reviewer,
            notes=payload.notes,
            origin=payload.origin,
            is_ground_truth=payload.is_ground_truth,
            document_format=payload.document_format,
        )
    except services.AnnotationServiceError as exc:
        _raise(exc)
    return services.set_payload(annotation_set)


@router.post("/drawings/{drawing_id}/annotation-sets/import")
def import_set(request, drawing_id: UUID, payload: ImportIn):
    drawing = get_object_or_404(Drawing, id=drawing_id)
    try:
        annotation_set = services.import_annotation_payload(
            drawing,
            payload.payload,
            version_label=payload.version_label,
            reviewer=payload.reviewer,
            is_ground_truth=payload.is_ground_truth,
        )
    except services.AnnotationServiceError as exc:
        _raise(exc)
    return services.set_payload(annotation_set)


@router.get("/annotation-sets/{set_id}")
def get_set(request, set_id: UUID):
    annotation_set = get_object_or_404(
        AnnotationSet.objects.select_related("drawing__project"), id=set_id
    )
    return services.set_payload(annotation_set)


@router.patch("/annotation-sets/{set_id}")
def update_set(request, set_id: UUID, payload: SetPatch):
    annotation_set = get_object_or_404(AnnotationSet, id=set_id)
    fields = payload.model_dump(exclude_unset=True)
    try:
        annotation_set = services.update_set(annotation_set, **fields)
    except services.AnnotationServiceError as exc:
        _raise(exc)
    return services.set_payload(annotation_set)


@router.delete("/annotation-sets/{set_id}")
def delete_set(request, set_id: UUID):
    annotation_set = get_object_or_404(AnnotationSet, id=set_id)
    annotation_set.delete()
    return {"detail": "Annotation version deleted."}


@router.get("/annotation-sets/{set_id}/export")
def export_set(request, set_id: UUID):
    annotation_set = get_object_or_404(
        AnnotationSet.objects.select_related("drawing__project"), id=set_id
    )
    return services.export_payload(annotation_set)


@router.post("/annotation-sets/{set_id}/objects")
def create_object(request, set_id: UUID, payload: ObjectIn):
    annotation_set = get_object_or_404(AnnotationSet, id=set_id)
    sheet = get_object_or_404(Sheet, id=payload.sheet_id)
    try:
        obj = services.create_object(
            annotation_set,
            sheet,
            category=payload.category,
            geometry_type=payload.geometry_type,
            bbox=payload.bbox,
            segment=payload.segment,
            tag=payload.tag,
            ambiguous=payload.ambiguous,
            source=payload.source,
            notes=payload.notes,
            classification_confirmed=payload.classification_confirmed,
        )
    except services.AnnotationServiceError as exc:
        _raise(exc)
    return services.object_payload(obj)


@router.patch("/annotation-objects/{object_id}")
def update_object(request, object_id: UUID, payload: ObjectPatch):
    obj = get_object_or_404(
        AnnotationObject.objects.select_related("annotation_set"), id=object_id
    )
    fields = payload.model_dump(exclude_unset=True)
    try:
        obj = services.update_object(obj, **fields)
    except services.AnnotationServiceError as exc:
        _raise(exc)
    return services.object_payload(obj)


@router.delete("/annotation-objects/{object_id}")
def delete_object(request, object_id: UUID):
    obj = get_object_or_404(
        AnnotationObject.objects.select_related("annotation_set"), id=object_id
    )
    try:
        services.delete_object(obj)
    except services.AnnotationServiceError as exc:
        _raise(exc)
    return {"detail": "Annotation object removed."}


@router.post("/annotation-sets/{set_id}/regions")
def create_region(request, set_id: UUID, payload: RegionIn):
    annotation_set = get_object_or_404(AnnotationSet, id=set_id)
    sheet = get_object_or_404(Sheet, id=payload.sheet_id)
    try:
        region = services.create_region(
            annotation_set,
            sheet,
            kind=payload.kind,
            bbox=payload.bbox,
            label=payload.label,
            notes=payload.notes,
            source=payload.source,
        )
    except services.AnnotationServiceError as exc:
        _raise(exc)
    return services.region_payload(region)


@router.delete("/annotation-regions/{region_id}")
def delete_region(request, region_id: UUID):
    region = get_object_or_404(
        AnnotationRegion.objects.select_related("annotation_set"), id=region_id
    )
    try:
        services.delete_region(region)
    except services.AnnotationServiceError as exc:
        _raise(exc)
    return {"detail": "Annotation region removed."}


@router.patch("/annotation-sets/{set_id}/pages/{sheet_id}")
def update_page(request, set_id: UUID, sheet_id: UUID, payload: PagePatch):
    annotation_set = get_object_or_404(AnnotationSet, id=set_id)
    sheet = get_object_or_404(Sheet, id=sheet_id)
    try:
        page = services.set_page_status(annotation_set, sheet, payload.status, payload.notes)
    except services.AnnotationServiceError as exc:
        _raise(exc)
    return {
        "sheet_id": str(sheet.id),
        "status": page.status,
        "notes": page.notes,
        "updated_at": page.updated_at.isoformat(),
    }


@router.post("/annotation-sets/{set_id}/compare")
def compare_sets(request, set_id: UUID, payload: CompareIn):
    reference = get_object_or_404(AnnotationSet, id=set_id)
    candidate = get_object_or_404(AnnotationSet, id=payload.other_set_id)
    try:
        return services.compare_sets(
            reference,
            candidate,
            iou_threshold=payload.iou_threshold,
            segment_tolerance=payload.segment_tolerance,
            include_unconfirmed=payload.include_unconfirmed,
            include_ambiguous=payload.include_ambiguous,
        )
    except services.AnnotationServiceError as exc:
        _raise(exc)


# ---------------------------------------------------------------------------
# Day 3 detector lab (visual debugging)
# ---------------------------------------------------------------------------
@router.get("/sheets/{sheet_id}/detectors")
def sheet_detectors(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    return {
        **detector_service.catalog(),
        "runs": detector_service.list_runs(sheet),
    }


@router.post("/sheets/{sheet_id}/detectors/run")
def run_sheet_detectors(request, sheet_id: UUID, payload: DetectorRunIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    try:
        runs = detector_service.run_sheet_detectors(
            sheet,
            payload.detectors,
            options=payload.options,
            include_ensemble=payload.include_ensemble,
            ensemble_name=payload.ensemble_name,
        )
    except detector_service.DetectorServiceError as exc:
        raise HttpError(400, str(exc))
    return {"runs": runs}


@router.get("/detection-runs/{run_id}")
def get_detection_run(request, run_id: UUID):
    run = get_object_or_404(DetectionRun.objects.select_related("sheet__drawing__project"), id=run_id)
    return detector_service.run_payload(run)


@router.post("/detection-runs/{run_id}/review")
def review_detection_run(request, run_id: UUID, payload: RunReviewIn):
    run = get_object_or_404(DetectionRun.objects.select_related("sheet__drawing__project"), id=run_id)
    try:
        return detector_service.review_run(run, payload.annotation_set_id)
    except detector_service.DetectorServiceError as exc:
        raise HttpError(400, str(exc))


@router.delete("/detection-runs/{run_id}")
def delete_detection_run(request, run_id: UUID):
    run = get_object_or_404(DetectionRun, id=run_id)
    run.delete()
    return {"detail": "Detection run deleted."}
