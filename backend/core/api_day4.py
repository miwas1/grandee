"""Feature-flagged Day 4 endpoints: wall runs, host openings, draft breakdown,
typed BOQ link backfill/parity/rollback and isolated wall geometry.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from django.conf import settings
from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from core.models import BOQItem, Entity, Project, Sheet, WallRun
from core.services import measurements
from core.services import wall_geometry

router = Router(tags=["day4"])


class WallRunIn(Schema):
    source_entity_id: Any = None
    label: str = ""
    length_m: Any = None
    height_m: Any = None
    thickness_m: Any = None
    confirmed: bool = False
    confirmed_by: str = ""


class ConfirmIn(Schema):
    confirmed_by: str = ""


class HostIn(Schema):
    opening_entity_id: Any = None
    affects_faces: list[str] | None = None


class SplitIn(Schema):
    fraction: float = 0.5


class LinkIn(Schema):
    item_id: Any = None
    occurrence_id: Any = None
    role: str = "count"
    face: str = ""
    scope: str = "sheet"
    wall_run_id: Any = None
    metadata: dict | None = None


class PolygonizeIn(Schema):
    segments: list[Any] = []
    closures: list[Any] = []


def _handle(fn):
    try:
        return fn()
    except measurements.FeatureDisabled as exc:
        raise HttpError(exc.status, str(exc))
    except measurements.MeasurementError as exc:
        raise HttpError(exc.status, str(exc))


@router.get("/day4/status")
def day4_status(request):
    return {
        "wall_measurements_enabled": measurements.wall_measurements_enabled(),
        "typed_boq_links_enabled": measurements.typed_links_enabled(),
        "pdfium_vector_extractor_enabled": bool(
            getattr(settings, "GRANDEE_PDFIUM_VECTOR_EXTRACTOR", False)
        ),
    }


@router.post("/sheets/{sheet_id}/wall-runs")
def create_wall_run(request, sheet_id: UUID, payload: WallRunIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    return _handle(
        lambda: measurements.wall_run_payload(
            measurements.create_wall_run(
                sheet,
                payload.source_entity_id,
                label=payload.label,
                length_m=payload.length_m,
                height_m=payload.height_m,
                thickness_m=payload.thickness_m,
                confirmed=payload.confirmed,
                confirmed_by=payload.confirmed_by,
            )
        )
    )


@router.get("/sheets/{sheet_id}/wall-runs")
def list_wall_runs(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    return _handle(
        lambda: {
            "sheet_id": str(sheet.id),
            "wall_runs": [
                measurements.wall_run_payload(run)
                for run in WallRun.objects.filter(sheet=sheet).select_related("sheet", "source_entity").order_by("created_at", "id")
            ],
        }
    )


@router.get("/wall-runs/{wall_run_id}")
def get_wall_run(request, wall_run_id: UUID):
    run = get_object_or_404(WallRun.objects.select_related("sheet", "source_entity"), id=wall_run_id)
    return _handle(lambda: measurements.wall_run_payload(run))


@router.post("/wall-runs/{wall_run_id}/confirm")
def confirm_wall_run(request, wall_run_id: UUID, payload: ConfirmIn | None = None):
    run = get_object_or_404(WallRun.objects.select_related("sheet", "source_entity"), id=wall_run_id)
    data = payload or ConfirmIn()
    return _handle(
        lambda: measurements.wall_run_payload(
            measurements.confirm_wall_run(run, confirmed_by=data.confirmed_by)
        )
    )


@router.post("/wall-runs/{wall_run_id}/openings")
def host_opening(request, wall_run_id: UUID, payload: HostIn):
    run = get_object_or_404(WallRun.objects.select_related("sheet"), id=wall_run_id)
    return _handle(
        lambda: measurements.opening_host_payload(
            measurements.host_opening(
                run, payload.opening_entity_id, affects_faces=payload.affects_faces
            )
        )
    )


@router.get("/wall-runs/{wall_run_id}/breakdown")
def wall_breakdown(request, wall_run_id: UUID):
    run = get_object_or_404(WallRun.objects.select_related("sheet", "source_entity"), id=wall_run_id)
    return _handle(lambda: measurements.wall_breakdown(run))


@router.post("/wall-runs/{wall_run_id}/split")
def split_wall_run(request, wall_run_id: UUID, payload: SplitIn | None = None):
    run = get_object_or_404(WallRun.objects.select_related("sheet", "source_entity"), id=wall_run_id)
    data = payload or SplitIn()
    return _handle(
        lambda: {
            "parent_id": str(run.id),
            "parts": [
                measurements.wall_run_payload(part)
                for part in measurements.split_wall_run(run, fraction=data.fraction)
            ],
        }
    )


@router.get("/sheets/{sheet_id}/wall-corner-issues")
def wall_corner_issues(request, sheet_id: UUID):
    sheet = get_object_or_404(Sheet, id=sheet_id)
    return _handle(
        lambda: {
            "sheet_id": str(sheet.id),
            "issues": measurements.wall_corner_issues(list(WallRun.objects.filter(sheet=sheet))),
        }
    )


@router.post("/projects/{project_id}/boq-links/backfill")
def backfill_links(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return _handle(lambda: measurements.backfill_typed_links(project))


@router.get("/projects/{project_id}/boq-links/parity")
def link_parity(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return _handle(lambda: measurements.parity_report(project))


@router.post("/projects/{project_id}/boq-links/rollback")
def rollback_links(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return _handle(lambda: measurements.rollback_typed_links(project))


@router.post("/boq-entity-links")
def create_link(request, payload: LinkIn):
    def action():
        item = get_object_or_404(BOQItem.objects.select_related("section"), id=payload.item_id)
        occurrence = get_object_or_404(
            Entity.objects.select_related("sheet__drawing"), id=payload.occurrence_id
        )
        wall_run = None
        if payload.wall_run_id:
            wall_run = get_object_or_404(WallRun, id=payload.wall_run_id)
        link = measurements.link_occurrence(
            item,
            occurrence,
            role=payload.role,
            face=payload.face,
            scope=payload.scope,
            wall_run=wall_run,
            metadata=payload.metadata,
        )
        return measurements.link_payload(link)

    return _handle(action)


@router.post("/wall-geometry/polygonize")
def polygonize(request, payload: PolygonizeIn):
    return _handle(
        lambda: wall_geometry.polygonize_room_topology(payload.segments, closures=payload.closures)
    )
