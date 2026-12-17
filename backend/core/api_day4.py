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

from core.models import ScheduleIssue
from core.models import BOQItem, Entity, HostSuggestionRun, Project, RoomPlanVersion, RoomTopologyRun, ScheduleDiscrepancy, ScheduleExtractionRun, SchedulePair, ScheduleRecord, Sheet, WallRun, WallSuggestionRun
from core.services import host_suggestions
from core.services import measurements
from core.services import room_proposals
from core.services import room_topology
from core.services import schedule_service
from core.services import schedule_issues
from core.services import schedules
from core.services import wall_geometry
from core.services import wall_suggestions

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


class SuggestIn(Schema):
    region: list[float] | None = None
    settings: dict | None = None
    refresh: bool = False


class AcceptIn(Schema):
    label: str = ""
    length_m: Any = None
    height_m: Any = None
    thickness_m: Any = None
    confirmed_by: str = ""


class RejectIn(Schema):
    reason: str = ""


class EditIn(Schema):
    operation: str
    params: dict | None = None


class HostSuggestIn(Schema):
    region: list[float] | None = None
    settings: dict | None = None
    refresh: bool = False


class HostConfirmIn(Schema):
    wall_run_id: Any = None
    candidate_key: str | None = None
    affects_faces: list[str] | None = None
    confirmed_by: str = ""
    override_reason: str = ""
    evidence_version: str | None = None


class HostRejectIn(Schema):
    candidate_key: str | None = None
    wall_run_id: Any = None
    reason: str = ""


class HostDetachIn(Schema):
    reason: str = ""


class RoomSuggestIn(Schema):
    region: list[float] | None = None
    settings: dict | None = None
    refresh: bool = False


class RoomCorrectIn(Schema):
    points: list[Any] = []


class RoomRenameIn(Schema):
    name: str = ""


class RoomReviewIn(Schema):
    status: str = "confirmed"
    reviewed_by: str = ""


class RoomSplitIn(Schema):
    params: dict | None = None


class RoomMergeIn(Schema):
    other_room_id: str = ""


class RoomApproveIn(Schema):
    approved_by: str = ""
    note: str = ""


class ScheduleExtractIn(Schema):
    region: list[float] | None = None
    settings: dict | None = None
    strategy: str = "auto"
    refresh: bool = False


class ScheduleGuidesIn(Schema):
    table_index: int = 0
    row_guides: list[float] | None = None
    column_guides: list[float] | None = None


class ScheduleMappingIn(Schema):
    column_mapping: dict = {}


class SchedulePairIn(Schema):
    schedule_run_id: Any = None
    building: str = ""
    floor_scope: str = ""
    sheet_revision: str = ""
    confirmed: bool = False
    confirmed_by: str = ""
    note: str = ""
    preview_only: bool = False
    schedule_kind: str = "mixed"
    plan_sheet_ids: list[str] | None = None


class SchedulePairConfirmIn(Schema):
    confirmed_by: str = ""


class ScheduleResolveIn(Schema):
    action: str
    entity_id: Any = None
    schedule_record_id: Any = None
    tag: str | None = None
    entity_type_id: Any = None
    source: str | None = None
    note: str = ""
    by: str = "QS"
    qty: Any = None
    qty_raw: Any = None
    width_raw: Any = None
    height_raw: Any = None
    units: str | None = None
    material: str | None = None
    floor_scope: str | None = None
    original_mark: str | None = None


class ScheduleRecordIn(Schema):
    original_mark: str | None = None
    proposed_mark: str | None = None
    mark: str | None = None
    qty: Any = None
    qty_raw: Any = None
    width_raw: Any = None
    width: Any = None
    height_raw: Any = None
    height: Any = None
    units: str | None = None
    material: str | None = None
    description: str | None = None
    floor_scope: str | None = None
    schedule_type: str | None = None
    region: list[float] | None = None
    page_number: Any = None
    sheet_revision: str | None = None
    floor: str | None = None


def _handle(fn):
    try:
        return fn()
    except (
        measurements.FeatureDisabled,
        measurements.MeasurementError,
        wall_suggestions.SuggestionError,
        host_suggestions.HostSuggestionError,
        room_proposals.RoomProposalError,
        room_topology.RoomTopologyError,
        schedule_service.ScheduleError,
        schedules.SchedulePairError,
        schedule_issues.ScheduleIssueError,
    ) as exc:
        raise HttpError(exc.status, str(exc))


@router.get("/day4/status")
def day4_status(request):
    return {
        "wall_measurements_enabled": measurements.wall_measurements_enabled(),
        "wall_suggestions_enabled": wall_suggestions.suggestions_enabled(),
        "host_suggestions_enabled": host_suggestions.suggestions_enabled(),
        "room_suggestions_enabled": room_proposals.rooms_enabled(),
        "schedule_extraction_enabled": schedule_service.schedules_enabled(),
        "schedule_reconciliation_enabled": schedule_service.schedules_enabled(),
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


# ---------------------------------------------------------------------------
# Stage 4A: user-triggered vector wall suggestions
# ---------------------------------------------------------------------------
@router.post("/sheets/{sheet_id}/wall-suggestions")
def suggest_walls(request, sheet_id: UUID, payload: SuggestIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    return _handle(
        lambda: wall_suggestions.suggest_walls(
            sheet,
            region=payload.region,
            settings=payload.settings,
            refresh=payload.refresh,
        )[1]
    )


@router.get("/wall-suggestions/{run_id}")
def get_wall_suggestions(request, run_id: UUID):
    run = get_object_or_404(
        WallSuggestionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: wall_suggestions.run_payload(run))


@router.post("/wall-suggestions/{run_id}/candidates/{candidate_id}/accept")
def accept_wall_candidate(request, run_id: UUID, candidate_id: str, payload: AcceptIn | None = None):
    run = get_object_or_404(
        WallSuggestionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    data = payload or AcceptIn()
    return _handle(
        lambda: wall_suggestions.accept_candidate(
            run,
            candidate_id,
            label=data.label,
            length_m=data.length_m,
            height_m=data.height_m,
            thickness_m=data.thickness_m,
            confirmed_by=data.confirmed_by,
        )
    )


@router.post("/wall-suggestions/{run_id}/candidates/{candidate_id}/reject")
def reject_wall_candidate(request, run_id: UUID, candidate_id: str, payload: RejectIn | None = None):
    run = get_object_or_404(
        WallSuggestionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    data = payload or RejectIn()
    return _handle(lambda: wall_suggestions.reject_candidate(run, candidate_id, reason=data.reason))


@router.post("/wall-suggestions/{run_id}/candidates/{candidate_id}/edit")
def edit_wall_candidate(request, run_id: UUID, candidate_id: str, payload: EditIn):
    run = get_object_or_404(
        WallSuggestionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(
        lambda: wall_suggestions.edit_candidate(run, candidate_id, payload.operation, payload.params)
    )


@router.post("/wall-suggestions/{run_id}/undo")
def undo_wall_suggestions(request, run_id: UUID):
    run = get_object_or_404(
        WallSuggestionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: wall_suggestions.undo_last_edit(run))


# ---------------------------------------------------------------------------
# Stage 4B: opening host suggestions, confirmation, detach and undo
# ---------------------------------------------------------------------------
@router.post("/sheets/{sheet_id}/host-suggestions")
def suggest_hosts(request, sheet_id: UUID, payload: HostSuggestIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    return _handle(
        lambda: host_suggestions.suggest_hosts(
            sheet,
            region=payload.region,
            settings=payload.settings,
            refresh=payload.refresh,
        )[1]
    )


@router.get("/host-suggestions/{run_id}")
def get_host_suggestions(request, run_id: UUID):
    run = get_object_or_404(
        HostSuggestionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: host_suggestions.run_payload(run))


@router.post("/host-suggestions/{run_id}/openings/{occurrence_id}/confirm")
def confirm_host_suggestion(request, run_id: UUID, occurrence_id: UUID, payload: HostConfirmIn):
    run = get_object_or_404(
        HostSuggestionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(
        lambda: host_suggestions.confirm_host(
            run,
            occurrence_id,
            payload.wall_run_id,
            candidate_key=payload.candidate_key,
            affects_faces=payload.affects_faces,
            confirmed_by=payload.confirmed_by,
            override_reason=payload.override_reason,
            evidence_version=payload.evidence_version,
        )
    )


@router.post("/host-suggestions/{run_id}/openings/{occurrence_id}/reject")
def reject_host_suggestion(request, run_id: UUID, occurrence_id: UUID, payload: HostRejectIn | None = None):
    run = get_object_or_404(
        HostSuggestionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    data = payload or HostRejectIn()
    return _handle(
        lambda: host_suggestions.reject_candidate(
            run,
            occurrence_id,
            candidate_key=data.candidate_key,
            wall_run_id=data.wall_run_id,
            reason=data.reason,
        )
    )


@router.post("/host-suggestions/{run_id}/openings/{occurrence_id}/detach")
def detach_host(request, run_id: UUID, occurrence_id: UUID, payload: HostDetachIn | None = None):
    run = get_object_or_404(
        HostSuggestionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    data = payload or HostDetachIn()
    return _handle(lambda: host_suggestions.detach_host(run, occurrence_id, reason=data.reason))


@router.post("/host-suggestions/{run_id}/undo")
def undo_host_suggestions(request, run_id: UUID):
    run = get_object_or_404(
        HostSuggestionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: host_suggestions.undo_last(run))


# ---------------------------------------------------------------------------
# Stage 4C: editable room topology proposals, review, corrections and versions
# ---------------------------------------------------------------------------
@router.post("/sheets/{sheet_id}/room-proposals")
def suggest_rooms(request, sheet_id: UUID, payload: RoomSuggestIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    return _handle(
        lambda: room_proposals.suggest_rooms(
            sheet,
            region=payload.region,
            settings=payload.settings,
            refresh=payload.refresh,
        )[1]
    )


@router.get("/room-proposals/{run_id}")
def get_room_proposals(request, run_id: UUID):
    run = get_object_or_404(
        RoomTopologyRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: room_proposals.run_payload(run))


@router.post("/room-proposals/{run_id}/rooms/{room_id}/correct")
def correct_room_boundary(request, run_id: UUID, room_id: str, payload: RoomCorrectIn):
    run = get_object_or_404(
        RoomTopologyRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: room_proposals.correct_room(run, room_id, payload.points))


@router.post("/room-proposals/{run_id}/rooms/{room_id}/rename")
def rename_room(request, run_id: UUID, room_id: str, payload: RoomRenameIn):
    run = get_object_or_404(
        RoomTopologyRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: room_proposals.rename_room(run, room_id, payload.name))


@router.post("/room-proposals/{run_id}/rooms/{room_id}/review")
def review_room(request, run_id: UUID, room_id: str, payload: RoomReviewIn):
    run = get_object_or_404(
        RoomTopologyRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(
        lambda: room_proposals.review_room(
            run, room_id, payload.status, reviewed_by=payload.reviewed_by
        )
    )


@router.post("/room-proposals/{run_id}/rooms/{room_id}/split")
def split_room(request, run_id: UUID, room_id: str, payload: RoomSplitIn | None = None):
    run = get_object_or_404(
        RoomTopologyRun.objects.select_related("sheet__drawing"), id=run_id
    )
    data = payload or RoomSplitIn()
    return _handle(lambda: room_proposals.split_room(run, room_id, data.params))


@router.post("/room-proposals/{run_id}/rooms/{room_id}/merge")
def merge_room(request, run_id: UUID, room_id: str, payload: RoomMergeIn):
    run = get_object_or_404(
        RoomTopologyRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: room_proposals.merge_rooms(run, room_id, payload.other_room_id))


@router.post("/room-proposals/{run_id}/undo")
def undo_room_edit(request, run_id: UUID):
    run = get_object_or_404(
        RoomTopologyRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: room_proposals.undo_last(run))


@router.post("/room-proposals/{run_id}/approve")
def approve_room_version(request, run_id: UUID, payload: RoomApproveIn | None = None):
    run = get_object_or_404(
        RoomTopologyRun.objects.select_related("sheet__drawing"), id=run_id
    )
    data = payload or RoomApproveIn()
    return _handle(
        lambda: room_proposals.approve_version(
            run, approved_by=data.approved_by, note=data.note
        )
    )


@router.get("/room-plan-versions/{version_id}")
def get_room_version(request, version_id: UUID):
    version = get_object_or_404(RoomPlanVersion.objects.select_related("sheet"), id=version_id)
    return _handle(lambda: room_proposals.version_payload_for(version))


# ---------------------------------------------------------------------------
# Stage 4D: schedule extraction, guides, corrections and manual records
# ---------------------------------------------------------------------------
@router.post("/sheets/{sheet_id}/schedule-extractions")
def extract_schedule(request, sheet_id: UUID, payload: ScheduleExtractIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    return _handle(
        lambda: schedule_service.extract_schedule(
            sheet,
            region=payload.region,
            settings=payload.settings,
            strategy=payload.strategy,
            refresh=payload.refresh,
        )[1]
    )


@router.get("/schedule-extractions/{run_id}")
def get_schedule_extraction(request, run_id: UUID):
    run = get_object_or_404(
        ScheduleExtractionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: schedule_service.run_payload(run))


@router.patch("/schedule-extractions/{run_id}/guides")
def update_schedule_guides(request, run_id: UUID, payload: ScheduleGuidesIn):
    run = get_object_or_404(
        ScheduleExtractionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(
        lambda: schedule_service.update_guides(
            run,
            table_index=payload.table_index,
            row_guides=payload.row_guides,
            column_guides=payload.column_guides,
        )
    )


@router.patch("/schedule-extractions/{run_id}/mapping")
def update_schedule_mapping(request, run_id: UUID, payload: ScheduleMappingIn):
    run = get_object_or_404(
        ScheduleExtractionRun.objects.select_related("sheet__drawing"), id=run_id
    )
    return _handle(lambda: schedule_service.update_mapping(run, payload.column_mapping))


@router.get("/sheets/{sheet_id}/schedule-records")
def list_schedule_records(request, sheet_id: UUID, run_id: str | None = None):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    return _handle(
        lambda: {
            "sheet_id": str(sheet.id),
            "records": schedule_service.list_records(sheet, run_id=run_id or None),
        }
    )


@router.patch("/schedule-records/{record_id}")
def patch_schedule_record(request, record_id: UUID, payload: ScheduleRecordIn):
    record = get_object_or_404(
        ScheduleRecord.objects.select_related("sheet__drawing", "run"), id=record_id
    )
    data = payload.model_dump(exclude_unset=True)
    return _handle(lambda: schedule_service.patch_record(record, data))


@router.post("/sheets/{sheet_id}/schedule-records")
def create_manual_schedule_record(request, sheet_id: UUID, payload: ScheduleRecordIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing__project"), id=sheet_id)
    data = payload.model_dump(exclude_unset=True)
    return _handle(lambda: schedule_service.create_manual_record(sheet, data))


# ---------------------------------------------------------------------------
# Stage 4E: pair schedules with the plan and reconcile against the editable BOQ
# ---------------------------------------------------------------------------
@router.post("/projects/{project_id}/schedule-pairs")
def create_schedule_pair(request, project_id: UUID, payload: SchedulePairIn):
    project = get_object_or_404(Project, id=project_id)
    run = get_object_or_404(
        ScheduleExtractionRun.objects.select_related("sheet__drawing__project"), id=payload.schedule_run_id
    )

    def action():
        if payload.preview_only:
            return schedules.pairing_preview(
                project,
                run,
                floor_scope=payload.floor_scope,
                sheet_revision=payload.sheet_revision,
                schedule_kind=payload.schedule_kind,
                plan_sheet_ids=payload.plan_sheet_ids,
                building=payload.building,
            )
        pair = schedules.create_pairing(
            project,
            run,
            building=payload.building,
            floor_scope=payload.floor_scope,
            sheet_revision=payload.sheet_revision,
            confirmed=payload.confirmed,
            confirmed_by=payload.confirmed_by,
            note=payload.note,
            schedule_kind=payload.schedule_kind,
            plan_sheet_ids=payload.plan_sheet_ids,
        )
        return schedules.pair_payload(pair)

    return _handle(action)


@router.get("/projects/{project_id}/schedule-extractions")
def list_project_schedule_extractions(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)

    def action():
        schedule_service.require_schedules()
        runs = (
            ScheduleExtractionRun.objects.filter(sheet__drawing__project=project)
            .select_related("sheet")
            .order_by("-updated_at", "-created_at")
        )
        return {
            "project_id": str(project.id),
            "runs": [
                {
                    "run_id": str(run.id),
                    "sheet_id": str(run.sheet_id),
                    "sheet_reference": run.sheet.full_label,
                    "sheet_revision": run.sheet_revision,
                    "floor": run.floor,
                    "strategy": (run.result or {}).get("strategy", run.strategy),
                    "rows": run.records.count(),
                    "updated_at": run.updated_at.isoformat(),
                }
                for run in runs
            ],
        }

    return _handle(action)


@router.get("/projects/{project_id}/schedule-pairs")
def list_schedule_pairs(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return _handle(lambda: {"project_id": str(project.id), "pairs": schedules.list_pairs(project)})


@router.get("/projects/{project_id}/schedule-discrepancies")
def list_project_schedule_discrepancies(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return _handle(lambda: {"project_id": str(project.id), "discrepancies": schedules.list_discrepancies(project)})


@router.get("/schedule-pairs/{pair_id}")
def get_schedule_pair(request, pair_id: UUID):
    pair = get_object_or_404(SchedulePair.objects.select_related("project", "schedule_run__sheet"), id=pair_id)
    return _handle(lambda: schedules.pair_payload(pair))


@router.post("/schedule-pairs/{pair_id}/reconcile")
def reconcile_schedule_pair(request, pair_id: UUID):
    pair = get_object_or_404(SchedulePair.objects.select_related("project", "schedule_run__sheet"), id=pair_id)
    return _handle(lambda: schedules.reconcile_pair(pair))


@router.post("/schedule-pairs/{pair_id}/confirm")
def confirm_schedule_pair(request, pair_id: UUID, payload: SchedulePairConfirmIn | None = None):
    pair = get_object_or_404(SchedulePair.objects.select_related("project", "schedule_run__sheet"), id=pair_id)
    data = payload or SchedulePairConfirmIn()
    return _handle(lambda: schedules.confirm_pairing(pair, confirmed_by=data.confirmed_by))


@router.post("/schedule-discrepancies/{discrepancy_id}/resolve")
def resolve_schedule_discrepancy(request, discrepancy_id: UUID, payload: ScheduleResolveIn):
    row = get_object_or_404(
        ScheduleDiscrepancy.objects.select_related("pair__project", "pair__schedule_run__sheet"), id=discrepancy_id
    )
    fields = payload.model_dump(exclude_unset=True)
    return _handle(
        lambda: schedules.resolve_discrepancy(row, action=payload.action, payload=fields, by=payload.by)
    )


class ScheduleIssueResolveIn(Schema):
    action: str
    note: str = ""
    by: str = "QS"
    schedule_record_id: Any = None
    original_mark: str | None = None
    qty: Any = None
    width_raw: Any = None
    height_raw: Any = None
    units: str | None = None
    material: str | None = None
    description: str | None = None
    floor_scope: str | None = None


class ConfirmFieldsIn(Schema):
    fields: list[str]
    by: str = "QS"


@router.post("/schedule-issues/{issue_id}/resolve")
def resolve_schedule_issue(request, issue_id: UUID, payload: ScheduleIssueResolveIn):
    issue = get_object_or_404(ScheduleIssue.objects.select_related("pair__project", "pair__schedule_run__sheet"), id=issue_id)
    fields = payload.model_dump(exclude_unset=True)
    return _handle(lambda: schedule_issues.resolve_issue(issue, action=payload.action, payload=fields, by=payload.by))


@router.post("/schedule-records/{record_id}/confirm-fields")
def confirm_schedule_fields(request, record_id: UUID, payload: ConfirmFieldsIn):
    record = get_object_or_404(ScheduleRecord.objects.select_related("sheet"), id=record_id)
    return _handle(lambda: schedule_service.confirm_record_fields(record, payload.fields, by=payload.by))
