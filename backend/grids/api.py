"""Grid endpoints (mounted on the main Grandee API)."""
from __future__ import annotations

from uuid import UUID

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from core.models import BOQItem, Entity, Project, Sheet

from . import planning, references, services
from .detection import ocr
from .detection.config import GridDetectionConfig
from .models import (
    GridAxis,
    GridCoverage,
    GridDetectionRun,
    GridLabel,
    GridReference,
    GridSystem,
    GridVersion,
    ReferenceIssue,
)

router = Router(tags=["grids"])


class DetectIn(Schema):
    config: dict | None = None


class AxisIn(Schema):
    start: list[float]
    end: list[float]
    label: str = ""
    system_id: str | None = None


class AxisPatch(Schema):
    label: str | None = None
    start: list[float] | None = None
    end: list[float] | None = None
    rotate_deg: float | None = None
    translate: list[float] | None = None
    verification: str | None = None
    locked: bool | None = None


class SystemPatch(Schema):
    name: str | None = None


class CoveragePatch(Schema):
    override: str | None = None
    reason: str = ""


class GenerateIn(Schema):
    settings: dict | None = None


class IssueIn(Schema):
    title: str = ""
    note: str = ""


class AcceptIn(Schema):
    reference_ids: list[str] | None = None


def _raise(exc: services.GridError):
    raise HttpError(exc.status, str(exc))


@router.get("/grid-config")
def grid_config(request):
    """Default detection settings and what the local install can do."""
    return {
        "defaults": GridDetectionConfig().to_dict(),
        "effective": services.detection_config().to_dict(),
        "ocr_available": ocr.available(),
        "claude_label_review_authorised": settings.GRANDEE_ALLOW_CLAUDE_LABEL_REVIEW,
        "engine_version": services.ENGINE_VERSION,
    }


@router.get("/sheets/{sheet_id}/grids")
def sheet_grids(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    return services.sheet_payload(sheet)


@router.post("/sheets/{sheet_id}/grids/detect")
def detect(request, sheet_id: UUID, payload: DetectIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing"), id=sheet_id)
    try:
        run = services.run_detection(sheet, payload.config)
    except services.GridError as exc:
        _raise(exc)
    data = services.sheet_payload(sheet)
    data["run"] = services.run_payload(run)
    return data


@router.get("/sheets/{sheet_id}/grids/runs")
def detection_runs(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    return [services.run_payload(run) for run in sheet.grid_runs.order_by("-created_at")[:20]]


@router.get("/grid-runs/{run_id}/diagnostics")
def run_diagnostics(request, run_id: UUID):
    run = get_object_or_404(GridDetectionRun, id=run_id)
    return {"run": services.run_payload(run), "diagnostics": run.diagnostics}


@router.post("/sheets/{sheet_id}/grid-axes")
def add_axis(request, sheet_id: UUID, payload: AxisIn):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    try:
        axis = services.create_axis(sheet, payload.start, payload.end, payload.label, payload.system_id)
    except services.GridError as exc:
        _raise(exc)
    return services.axis_payload(axis)


@router.patch("/grid-axes/{axis_id}")
def edit_axis(request, axis_id: UUID, payload: AxisPatch):
    axis = get_object_or_404(GridAxis, id=axis_id)
    fields = payload.model_dump(exclude_unset=True)
    try:
        axis = services.update_axis(axis, **fields)
    except services.GridError as exc:
        _raise(exc)
    return services.axis_payload(axis)


@router.delete("/grid-axes/{axis_id}")
def remove_axis(request, axis_id: UUID):
    axis = get_object_or_404(GridAxis, id=axis_id)
    try:
        services.delete_axis(axis)
    except services.GridError as exc:
        _raise(exc)
    return {"detail": "Axis deleted. Undo is available."}


@router.post("/grid-systems/{system_id}/confirm")
def confirm_system(request, system_id: UUID):
    system = get_object_or_404(GridSystem, id=system_id)
    try:
        services.set_system_status(system, GridSystem.Status.CONFIRMED)
    except services.GridError as exc:
        _raise(exc)
    return services.system_payload(system)


@router.post("/grid-systems/{system_id}/reject")
def reject_system(request, system_id: UUID):
    system = get_object_or_404(GridSystem, id=system_id)
    try:
        services.set_system_status(system, GridSystem.Status.REJECTED)
    except services.GridError as exc:
        _raise(exc)
    return services.system_payload(system)


@router.post("/grid-systems/{system_id}/reopen")
def reopen_system(request, system_id: UUID):
    system = get_object_or_404(GridSystem, id=system_id)
    try:
        services.set_system_status(system, GridSystem.Status.PROPOSED)
    except services.GridError as exc:
        _raise(exc)
    return services.system_payload(system)


@router.patch("/grid-systems/{system_id}")
def edit_system(request, system_id: UUID, payload: SystemPatch):
    system = get_object_or_404(GridSystem, id=system_id)
    if payload.name is not None:
        services.rename_system(system, payload.name)
    return services.system_payload(system)


@router.post("/sheets/{sheet_id}/grids/undo")
def grid_undo(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    try:
        revision = services.undo(sheet)
    except services.GridError as exc:
        _raise(exc)
    data = services.sheet_payload(sheet)
    data["detail"] = f"Undid: {revision.action}"
    return data


@router.post("/sheets/{sheet_id}/grids/redo")
def grid_redo(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    try:
        revision = services.redo(sheet)
    except services.GridError as exc:
        _raise(exc)
    data = services.sheet_payload(sheet)
    data["detail"] = f"Redid: {revision.action}"
    return data


@router.get("/grid-labels/{label_id}/crop.png")
def label_crop(request, label_id: UUID):
    """The drawing around a label, for review (and a future assisted reading)."""
    label = get_object_or_404(GridLabel.objects.select_related("sheet__drawing"), id=label_id)
    try:
        png = services.label_crop_png(label)
    except services.GridError as exc:
        _raise(exc)
    response = HttpResponse(png, content_type="image/png")
    response["Cache-Control"] = "private, max-age=0"
    return response


@router.post("/grid-labels/{label_id}/assist")
def assist_label(request, label_id: UUID):
    """Hook for Claude-assisted reading of an ambiguous label crop.

    Disabled unless ``GRANDEE_ALLOW_CLAUDE_LABEL_REVIEW=1``; even then this
    build ships no model client, so nothing leaves the machine.
    """
    get_object_or_404(GridLabel, id=label_id)
    if not settings.GRANDEE_ALLOW_CLAUDE_LABEL_REVIEW:
        raise HttpError(403, "Assisted label reading is not authorised in this installation.")
    raise HttpError(501, "Assisted label reading is authorised but no reviewer is configured in this build.")



# ---------------------------------------------------------------------------
# Day 2: coverage, reference grids, references, versions and issues
# ---------------------------------------------------------------------------
@router.get("/sheets/{sheet_id}/grid-coverage")
def grid_coverage(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing"), id=sheet_id)
    try:
        return planning.sheet_coverage(sheet)
    except services.GridError as exc:
        _raise(exc)


@router.post("/sheets/{sheet_id}/grid-coverage/assess")
def reassess_coverage(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing"), id=sheet_id)
    try:
        return planning.sheet_coverage(sheet, refresh_profile=True)
    except services.GridError as exc:
        _raise(exc)


@router.patch("/grid-coverage/{coverage_id}")
def override_coverage(request, coverage_id: UUID, payload: CoveragePatch):
    row = get_object_or_404(GridCoverage.objects.select_related("sheet"), id=coverage_id)
    try:
        planning.override_coverage(row, payload.override, payload.reason)
    except services.GridError as exc:
        _raise(exc)
    return planning.coverage_payload(row)


@router.get("/reference-grid-settings")
def reference_grid_settings(request):
    return {"defaults": planning.settings_defaults()}


@router.post("/sheets/{sheet_id}/reference-grids")
def generate_reference_grid(request, sheet_id: UUID, payload: GenerateIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing"), id=sheet_id)
    try:
        created = planning.generate(sheet, payload.settings)
    except services.GridError as exc:
        _raise(exc)
    data = services.sheet_payload(sheet)
    data["generated"] = [str(s.id) for s in created]
    return data


@router.delete("/grid-systems/{system_id}")
def delete_reference_grid(request, system_id: UUID):
    system = get_object_or_404(GridSystem.objects.select_related("sheet"), id=system_id)
    try:
        planning.delete_generated(system)
    except services.GridError as exc:
        _raise(exc)
    return {"detail": "Reference grid deleted. Undo is available."}


@router.get("/sheets/{sheet_id}/references")
def sheet_references(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    entities = list(sheet.entities.select_related("entity_type", "sheet__drawing").order_by("created_at", "id"))
    return {
        "sheet_id": str(sheet.id),
        "grid_version": references.current_version(sheet),
        "entities": references.references_for_entities(entities),
    }


@router.post("/sheets/{sheet_id}/references/recalculate")
def recalculate_references(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    stats = references.recalculate_sheet(sheet, "Recalculated on request", grid_change=True)
    return {"detail": "References recalculated.", "stats": stats}


@router.get("/entities/{entity_id}/references")
def entity_references(request, entity_id: UUID):
    entity = get_object_or_404(Entity.objects.select_related("entity_type", "sheet__drawing"), id=entity_id)
    row = references.references_for_entities([entity])[0]
    row["history"] = references.entity_history(entity.id)
    return row


@router.get("/items/{item_id}/references")
def item_references(request, item_id: UUID):
    item = get_object_or_404(BOQItem, id=item_id)
    return references.item_references(item)


@router.post("/grid-references/{reference_id}/accept")
def accept_reference(request, reference_id: UUID):
    ref = get_object_or_404(GridReference.objects.select_related("system", "sheet", "entity__entity_type"), id=reference_id)
    references.accept([ref])
    ref.refresh_from_db()
    return references.reference_payload(ref, references._label_map([ref.sheet_id]))


@router.post("/items/{item_id}/references/accept")
def accept_item_references(request, item_id: UUID):
    item = get_object_or_404(BOQItem, id=item_id)
    count = references.accept(GridReference.objects.filter(entity__boq_item=item, status=GridReference.Status.REVIEW))
    return {"detail": f"{count} reference{'s' if count != 1 else ''} accepted.", "accepted": count}


@router.get("/sheets/{sheet_id}/grid-versions")
def grid_versions(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    return [references.version_payload(v) for v in GridVersion.objects.filter(sheet=sheet)[:100]]


@router.get("/grid-versions/{version_id}")
def grid_version(request, version_id: int):
    version = get_object_or_404(GridVersion, id=version_id)
    data = references.version_payload(version)
    data["snapshot"] = version.snapshot
    return data


@router.get("/projects/{project_id}/reference-issues")
def reference_issues(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return [references.issue_payload(issue) for issue in project.reference_issues.all()]


@router.post("/projects/{project_id}/reference-issues")
def create_reference_issue(request, project_id: UUID, payload: IssueIn):
    project = get_object_or_404(Project, id=project_id)
    issue = references.issue_references(project, payload.title, payload.note)
    return references.issue_payload(issue, rows=True)


@router.get("/reference-issues/{issue_id}")
def reference_issue(request, issue_id: UUID):
    issue = get_object_or_404(ReferenceIssue, id=issue_id)
    return references.issue_payload(issue, rows=True)
