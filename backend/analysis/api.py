"""Analyse Drawings endpoints (mounted on the main Grandee API)."""
from __future__ import annotations

import json
import math
from typing import Any
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from core.models import Project

from . import services
from .models import AnalysisRegion, AnalysisRun
from .services import AnalysisError

router = Router(tags=["analysis"])


class RunIn(Schema):
    # Validated by the service so bad values report 400 with clear messages.
    sheet_ids: Any = None
    regions: Any = None
    categories: Any = None
    detectors: Any = None
    min_score: Any = None
    ai_assisted: Any = None
    auto_apply: Any = None
    generate_boq: Any = None


class ApplyIn(Schema):
    change_ids: list[str] | None = None
    kinds: list[str] | None = None
    generate_boq: bool | None = None


class DismissIn(Schema):
    change_ids: list[str] | None = None


class RegionIn(Schema):
    status: str
    note: str | None = None


def _fail(exc: AnalysisError):
    raise HttpError(exc.status, str(exc))


def _advance_budget(request) -> float:
    raw_body = request.body or b""
    stripped = raw_body.strip()
    # The endpoint takes an optional {budget_s} body; an empty or form-encoded
    # body (as some HTTP clients send for a POST with no payload) means default.
    if not stripped or not stripped.startswith(b"{"):
        return services.DEFAULT_BUDGET_S
    try:
        data = json.loads(stripped.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HttpError(400, "The request body must be JSON.")
    if data is None:
        return services.DEFAULT_BUDGET_S
    if not isinstance(data, dict):
        raise HttpError(400, "The request body must be a JSON object.")
    raw = data.get("budget_s", services.DEFAULT_BUDGET_S)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(float(raw)):
        raise HttpError(400, "budget_s must be a number of seconds.")
    return max(0.0, min(float(raw), services.MAX_BUDGET_S))


# ---------------------------------------------------------------------------
# Options and runs
# ---------------------------------------------------------------------------
@router.get("/projects/{project_id}/analysis/options")
def analysis_options(request, project_id: UUID, sheet_id: str | None = None):
    """Run options. Sheets whose plan regions are still being found come back
    with ``regions_pending``; calling again continues, ``sheet_id`` first."""
    project = get_object_or_404(Project, id=project_id)
    return services.options_payload(project, priority_sheet_id=sheet_id)


@router.post("/projects/{project_id}/analysis/runs")
def start_run(request, project_id: UUID, payload: RunIn):
    project = get_object_or_404(Project, id=project_id)
    try:
        run = services.start_run(project, payload.model_dump())
    except AnalysisError as exc:
        _fail(exc)
    return services.run_payload(run, include_changes=False)


@router.get("/projects/{project_id}/analysis/runs")
def list_runs(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return {"project_id": str(project.id), "runs": services.list_runs(project)}


@router.get("/analysis/runs/{run_id}")
def get_run(
    request,
    run_id: UUID,
    kind: str | None = None,
    status: str | None = None,
    sheet_id: str | None = None,
):
    run = get_object_or_404(
        AnalysisRun.objects.select_related("project", "previous_run"), id=run_id
    )
    try:
        return services.run_detail(run, kind=kind, status=status, sheet_id=sheet_id)
    except AnalysisError as exc:
        _fail(exc)


@router.post("/analysis/runs/{run_id}/advance")
def advance_run(request, run_id: UUID):
    run = get_object_or_404(AnalysisRun.objects.select_related("project"), id=run_id)
    budget = _advance_budget(request)
    try:
        run, affected = services.advance_run(run, budget)
    except AnalysisError as exc:
        _fail(exc)
    return {**services.run_payload(run, include_changes=False), "affected_item_ids": affected}


@router.post("/analysis/runs/{run_id}/cancel")
def cancel_run(request, run_id: UUID):
    run = get_object_or_404(AnalysisRun.objects.select_related("project"), id=run_id)
    run, affected = services.cancel_run(run)
    return {**services.run_payload(run, include_changes=False), "affected_item_ids": affected}


@router.post("/analysis/runs/{run_id}/apply")
def apply_run(request, run_id: UUID, payload: ApplyIn):
    run = get_object_or_404(AnalysisRun.objects.select_related("project"), id=run_id)
    try:
        return services.apply_changes(
            run,
            change_ids=payload.change_ids,
            kinds=payload.kinds,
            generate_boq=payload.generate_boq,
        )
    except AnalysisError as exc:
        _fail(exc)


@router.post("/analysis/runs/{run_id}/dismiss")
def dismiss_run(request, run_id: UUID, payload: DismissIn):
    run = get_object_or_404(AnalysisRun.objects.select_related("project"), id=run_id)
    try:
        return services.dismiss_changes(run, payload.change_ids)
    except AnalysisError as exc:
        _fail(exc)


@router.post("/analysis/regions/{region_id}")
def update_region(request, region_id: UUID, payload: RegionIn):
    region = get_object_or_404(
        AnalysisRegion.objects.select_related("run", "sheet"), id=region_id
    )
    try:
        region = services.update_region(region, payload.status, payload.note)
    except AnalysisError as exc:
        _fail(exc)
    return {**services.region_payload(region), "affected_item_ids": []}
