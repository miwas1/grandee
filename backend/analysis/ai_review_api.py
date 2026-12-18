"""AI-assisted visual review endpoints (mounted on the main Grandee API).

All endpoints sit behind ``GRANDEE_ENABLE_AI_REVIEW`` (off by default). A run
only produces proposals; a reviewer confirms them through decisions, which go
through the normal entity services and undo history.
"""
from __future__ import annotations

from uuid import UUID

from django.http import FileResponse
from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from core.models import Project, Sheet

from . import ai_review
from .models import AIReviewRun

router = Router(tags=["ai-review"])


class PlanQuery(Schema):
    pass


class RunIn(Schema):
    analysis_run_id: object = None
    mode: object = "verify"
    regions: object = None
    max_tiles: object = None


class DecisionIn(Schema):
    action: object = None
    group_id: object = None
    candidate_id: object = None
    omission_id: object = None
    keep_candidate_id: object = None
    source_group_id: object = None
    target_group_id: object = None
    candidate_ids: object = None
    reason: object = None


def _fail(exc: ai_review.AIReviewError):
    raise HttpError(exc.status, str(exc))


def _load_sheet(project_id: UUID, sheet_id: UUID) -> tuple[Project, Sheet]:
    project = get_object_or_404(Project, id=project_id)
    sheet = get_object_or_404(
        Sheet.objects.select_related("drawing__project"), id=sheet_id
    )
    if sheet.drawing.project_id != project.id:
        raise HttpError(404, "The sheet does not belong to this project.")
    return project, sheet


def _load_analysis_run(project: Project, sheet: Sheet, raw):
    if raw in (None, ""):
        return None
    try:
        run_id = str(UUID(str(raw)))
    except (TypeError, ValueError, AttributeError):
        raise HttpError(400, f"Unknown analysis run: {raw}.")
    run = (
        project.analysis_runs.filter(id=run_id).prefetch_related("regions", "changes").first()
    )
    if run is None:
        raise HttpError(404, "The analysis run does not belong to this project.")
    sheet_ids = (run.config or {}).get("sheet_ids") or []
    if sheet_ids and str(sheet.id) not in {str(value) for value in sheet_ids}:
        raise HttpError(400, "The analysis run did not include this sheet.")
    return run


def _mode(raw) -> str:
    mode = str(raw or "verify").strip().lower()
    if mode not in AIReviewRun.Mode.values:
        raise HttpError(400, "mode must be verify, omissions or both.")
    return mode


def _max_tiles(raw):
    if raw in (None, ""):
        return None
    if isinstance(raw, bool):
        raise HttpError(400, "max_tiles must be a whole number between 1 and 9.")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise HttpError(400, "max_tiles must be a whole number between 1 and 9.")
    if value < 1 or value > 9:
        raise HttpError(400, "max_tiles must be a whole number between 1 and 9.")
    return value


@router.get("/projects/{project_id}/sheets/{sheet_id}/ai-review/plan")
def ai_review_plan(
    request,
    project_id: UUID,
    sheet_id: UUID,
    analysis_run_id: str | None = None,
    mode: str = "verify",
    max_tiles: str | None = None,
):
    project, sheet = _load_sheet(project_id, sheet_id)
    run = _load_analysis_run(project, sheet, analysis_run_id)
    try:
        return ai_review.plan_payload(
            project,
            sheet,
            analysis_run=run,
            mode=_mode(mode),
            max_tiles=_max_tiles(max_tiles),
        )
    except ai_review.AIReviewError as exc:
        _fail(exc)


@router.post("/projects/{project_id}/sheets/{sheet_id}/ai-review/runs")
def ai_review_start(request, project_id: UUID, sheet_id: UUID, payload: RunIn):
    project, sheet = _load_sheet(project_id, sheet_id)
    run = _load_analysis_run(project, sheet, payload.analysis_run_id)
    try:
        review = ai_review.create_run(
            project,
            sheet,
            analysis_run=run,
            mode=_mode(payload.mode),
            raw_regions=payload.regions,
            max_tiles=_max_tiles(payload.max_tiles),
        )
    except ai_review.AIReviewError as exc:
        _fail(exc)
    return ai_review.run_payload(review)


@router.get("/projects/{project_id}/ai-review/runs")
def ai_review_list(request, project_id: UUID, sheet_id: str | None = None):
    project = get_object_or_404(Project, id=project_id)
    sheet = None
    if sheet_id:
        try:
            parsed = str(UUID(str(sheet_id)))
        except (TypeError, ValueError, AttributeError):
            raise HttpError(400, f"Unknown sheet id: {sheet_id}.")
        sheet = Sheet.objects.filter(id=parsed, drawing__project=project).first()
        if sheet is None:
            raise HttpError(404, "The sheet does not belong to this project.")
    return {"project_id": str(project.id), "runs": ai_review.list_runs(project, sheet)}


@router.get("/ai-review/runs/{run_id}")
def ai_review_detail(request, run_id: UUID):
    run = get_object_or_404(
        AIReviewRun.objects.select_related("project", "sheet", "analysis_run"), id=run_id
    )
    return ai_review.run_payload(run)


@router.get("/ai-review/runs/{run_id}/crops/{filename}")
def ai_review_crop(request, run_id: UUID, filename: str):
    run = get_object_or_404(AIReviewRun, id=run_id)
    try:
        path = ai_review.crop_file_path(run, filename)
    except ai_review.AIReviewError as exc:
        _fail(exc)
    return FileResponse(open(path, "rb"), content_type="image/png")


@router.post("/ai-review/runs/{run_id}/decisions")
def ai_review_decide(request, run_id: UUID, payload: DecisionIn):
    run = get_object_or_404(
        AIReviewRun.objects.select_related("project", "sheet", "analysis_run"), id=run_id
    )
    body = payload.model_dump()
    try:
        return ai_review.apply_decision(run, body)
    except ai_review.AIReviewError as exc:
        _fail(exc)


@router.post("/ai-review/runs/{run_id}/decisions/{decision_id}/undo")
def ai_review_undo_decision(request, run_id: UUID, decision_id: UUID):
    run = get_object_or_404(
        AIReviewRun.objects.select_related("project", "sheet", "analysis_run"), id=run_id
    )
    try:
        return ai_review.undo_decision(run, str(decision_id))
    except ai_review.AIReviewError as exc:
        _fail(exc)
