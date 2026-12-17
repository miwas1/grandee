"""Stage 4E completion: non-count plan/schedule discrepancies.

Count differences stay in :class:`ScheduleDiscrepancy`. This module detects,
for one explicit pairing:

* ``unmatched_plan_entity`` — a plan occurrence in scope with no schedule mark;
* ``missing_schedule_reference`` — a plan mark that the schedule never defines;
* ``conflicting_dimension`` — schedule width/height disagree with plan-side
  dimension evidence associated with the occurrence (or its recorded size);
* ``duplicate_definition`` — one mark defined by several schedule rows;
* ``missing_specification`` — a schedule row without width, height or material;
* ``revision_conflict`` — the plan or schedule sheet exists at another
  revision that still counts toward quantities.

Each issue keeps both sides for a side-by-side review, a fingerprint, and an
append-only event history. Issues that disappear are deactivated, not deleted;
a resolved issue whose sources change is reopened with an ``invalidated``
event. Nothing here creates occurrences or changes bill quantities.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone as _timezone
from decimal import Decimal

from django.db import transaction

from core.models import (
    DimensionAssociation,
    DimensionEvidence,
    Entity,
    Project,
    ScheduleExtractionRun,
    ScheduleIssue,
    SchedulePair,
    ScheduleRecord,
    Sheet,
)
from core.services import dimension_text

Kind = ScheduleIssue.Kind
BLOCKING = {Kind.CONFLICTING_DIMENSION, Kind.DUPLICATE_DEFINITION, Kind.REVISION_CONFLICT}
DIMENSION_ABS_TOL_MM = Decimal("10")
DIMENSION_REL_TOL = Decimal("0.01")


class ScheduleIssueError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now() -> str:
    return datetime.now(_timezone.utc).isoformat()


def _fingerprint(payload) -> str:
    return hashlib.sha1(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def record_dimension_mm(record: ScheduleRecord, field: str) -> Decimal | None:
    """Schedule width/height in mm, or ``None`` when blank or unreadable."""
    raw = (record.width_raw if field == "width" else record.height_raw or "").strip()
    if not raw:
        return None
    units = (record.units or "").strip().lower()
    text = raw
    if units in ("mm", "cm", "m") and raw[-1:].isdigit():
        text = f"{raw}{units}"
    parsed = dimension_text.parse_dimension_text(text)
    if parsed.kind != "dimension" or parsed.value_mm is None:
        return None
    return parsed.value_mm


def _plan_dimensions(entity: Entity) -> dict:
    """Plan-side width/height evidence for one occurrence."""
    out: dict[str, list[dict]] = {"width": [], "height": []}
    associations = DimensionAssociation.objects.filter(
        target_kind__in=["door", "window", "opening"], target_id=str(entity.id)
    ).exclude(status=DimensionAssociation.Status.REJECTED).select_related("dimension")
    for assoc in associations:
        dim = assoc.dimension
        if dim.status in (DimensionEvidence.Status.DELETED, DimensionEvidence.Status.REJECTED) or dim.value_mm is None:
            continue
        source = {
            "dimension_id": str(dim.id),
            "text": dim.original_text,
            "status": dim.status,
            "association_status": assoc.status,
            "source_kind": dim.source_kind,
            "sheet_id": str(dim.sheet_id),
            "highlight_box": dim.text_box or None,
        }
        role = assoc.role or dim.role
        if dim.measurement_kind == DimensionEvidence.MeasurementKind.SIZE_PAIR or role == "size":
            out["width"].append({**source, "value_mm": dim.value_mm})
            if dim.secondary_value_mm is not None:
                out["height"].append({**source, "value_mm": dim.secondary_value_mm})
        elif role in ("width", "opening_width") or dim.measurement_kind == "opening_width":
            out["width"].append({**source, "value_mm": dim.value_mm})
        elif role in ("height", "opening_height") or dim.measurement_kind == "opening_height":
            out["height"].append({**source, "value_mm": dim.value_mm})
    for field in ("width", "height"):
        attr = (entity.attributes or {}).get(field)
        value = attr.get("value") if isinstance(attr, dict) else attr
        if value not in (None, ""):
            parsed = dimension_text.parse_dimension_text(str(value))
            if parsed.kind == "dimension" and parsed.value_mm is not None:
                out[field].append({"attribute": field, "text": str(value), "value_mm": parsed.value_mm, "status": "confirmed" if isinstance(attr, dict) and attr.get("confirmed") else "proposed"})
    return out


def _fmt(value) -> str:
    return format(Decimal(str(value)).normalize(), "f")


def _differs(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) > max(DIMENSION_ABS_TOL_MM, max(abs(a), abs(b)) * DIMENSION_REL_TOL)


def _schedule_row(record: ScheduleRecord) -> dict:
    return {
        "record_id": str(record.id),
        "original_mark": record.original_mark,
        "description": record.description,
        "width_raw": record.width_raw,
        "height_raw": record.height_raw,
        "width_mm": _fmt(record_dimension_mm(record, "width")) if record_dimension_mm(record, "width") is not None else None,
        "height_mm": _fmt(record_dimension_mm(record, "height")) if record_dimension_mm(record, "height") is not None else None,
        "units": record.units,
        "material": record.material,
        "qty": record.qty if record.qty_explicit else None,
        "qty_explicit": record.qty_explicit,
        "floor_scope": record.floor_scope,
        "sheet_revision": record.sheet_revision,
        "row_index": record.row_index,
        "highlight_box": record.row_box or record.table_box or None,
        "sheet_id": str(record.sheet_id),
        "confirmed_fields": sorted((record.confirmed_fields or {}).keys()),
    }


def _plan_row(entity: Entity) -> dict:
    box = entity.bbox or (
        [entity.x - 0.01, entity.y - 0.01, entity.x + 0.01, entity.y + 0.01] if entity.x is not None and entity.y is not None else None
    )
    return {
        "entity_id": str(entity.id),
        "reference": entity.reference,
        "tag": entity.tag,
        "type_code": entity.entity_type.code,
        "category": entity.entity_type.category,
        "sheet_id": str(entity.sheet_id),
        "sheet_reference": entity.sheet.full_label,
        "sheet_revision": entity.sheet.revision,
        "floor": entity.sheet.floor,
        "highlight_box": box,
    }


def detect_issues(pair: SchedulePair, rows: list[dict]) -> list[dict]:
    from core.services import schedules

    plan_entities = schedules._pairing_plan_entities(pair)
    records = schedules._pairing_schedule_records(pair)
    issues: list[dict] = []
    by_key_records: dict[str, list[ScheduleRecord]] = {}
    for record in records:
        key = record.normalised_mark or schedules._normalise_mark(record.original_mark)
        if key:
            by_key_records.setdefault(key, []).append(record)
    by_key_entities: dict[str, list[Entity]] = {}
    for entity in plan_entities:
        key = schedules._entity_mark_key(entity)
        has_mark = bool(key) and any(ch.isdigit() for ch in key)
        if not has_mark:
            issues.append(
                {
                    "kind": Kind.UNMATCHED_PLAN_ENTITY,
                    "subject_key": f"entity:{entity.id}",
                    "mark_key": "",
                    "message": f"{entity.entity_type.name} {entity.reference} has no schedule mark (type {entity.entity_type.code}).",
                    "plan_side": {"occurrences": [_plan_row(entity)]},
                    "schedule_side": {},
                }
            )
            continue
        by_key_entities.setdefault(key, []).append(entity)

    for key, entities in by_key_entities.items():
        if key not in by_key_records:
            issues.append(
                {
                    "kind": Kind.MISSING_SCHEDULE_REFERENCE,
                    "subject_key": f"mark:{key}",
                    "mark_key": key,
                    "message": f"Plan mark {key} ({len(entities)} occurrence(s)) is not defined in the paired schedule.",
                    "plan_side": {"occurrences": [_plan_row(e) for e in entities]},
                    "schedule_side": {"records": []},
                }
            )

    for key, group in by_key_records.items():
        if len(group) > 1:
            signatures = {
                (str(record_dimension_mm(r, "width")), str(record_dimension_mm(r, "height")), r.material.strip().lower(), r.description.strip().lower(), r.floor_scope.strip().lower())
                for r in group
            }
            scopes = {r.floor_scope.strip().lower() for r in group}
            if len(scopes) == len(group) and all(scopes):
                # One row per floor is a per-floor schedule, not a duplicate.
                pass
            else:
                issues.append(
                    {
                        "kind": Kind.DUPLICATE_DEFINITION,
                        "subject_key": f"mark:{key}",
                        "mark_key": key,
                        "message": (
                            f"Mark {key} is defined by {len(group)} schedule rows"
                            + (" with different specifications." if len(signatures) > 1 else " (identical rows; quantities may be double-listed).")
                        ),
                        "plan_side": {"occurrences": [_plan_row(e) for e in by_key_entities.get(key, [])]},
                        "schedule_side": {"records": [_schedule_row(r) for r in group]},
                    }
                )
        for record in group:
            missing = [
                field
                for field, value in (("width", record.width_raw), ("height", record.height_raw), ("material", record.material))
                if not (value or "").strip()
            ]
            if missing:
                issues.append(
                    {
                        "kind": Kind.MISSING_SPECIFICATION,
                        "subject_key": f"record:{record.id}",
                        "mark_key": key,
                        "message": f"Schedule row {record.original_mark or key} has no {', '.join(missing)}; the value stays unknown.",
                        "plan_side": {"occurrences": [_plan_row(e) for e in by_key_entities.get(key, [])]},
                        "schedule_side": {"records": [_schedule_row(record)], "missing_fields": missing},
                    }
                )
        # Conflicting dimensions: schedule vs plan-side evidence per occurrence.
        for entity in by_key_entities.get(key, []):
            plan_dims = _plan_dimensions(entity)
            conflicts = []
            for field in ("width", "height"):
                for record in group:
                    schedule_mm = record_dimension_mm(record, field)
                    if schedule_mm is None:
                        continue
                    for evidence in plan_dims[field]:
                        if _differs(Decimal(str(evidence["value_mm"])), schedule_mm):
                            conflicts.append(
                                {
                                    "field": field,
                                    "schedule_mm": _fmt(schedule_mm),
                                    "plan_mm": _fmt(evidence["value_mm"]),
                                    "record_id": str(record.id),
                                    "plan_evidence": {k: (_fmt(v) if isinstance(v, Decimal) else v) for k, v in evidence.items()},
                                }
                            )
            if conflicts:
                issues.append(
                    {
                        "kind": Kind.CONFLICTING_DIMENSION,
                        "subject_key": f"entity:{entity.id}",
                        "mark_key": key,
                        "message": "; ".join(
                            f"{c['field']} plan {Decimal(c['plan_mm']).normalize()} mm vs schedule {Decimal(c['schedule_mm']).normalize()} mm" for c in conflicts
                        ),
                        "plan_side": {"occurrences": [_plan_row(entity)], "dimensions": conflicts},
                        "schedule_side": {"records": [_schedule_row(r) for r in group]},
                    }
                )

    issues.extend(_revision_conflicts(pair, plan_entities))
    for issue in issues:
        issue["severity"] = "blocking" if issue["kind"] in BLOCKING else "warning"
        issue["fingerprint"] = _fingerprint({"plan": issue["plan_side"], "schedule": issue["schedule_side"], "message": issue["message"]})
    return issues


def _revision_conflicts(pair: SchedulePair, plan_entities: list[Entity]) -> list[dict]:
    issues = []
    plan_sheets = {entity.sheet for entity in plan_entities}
    plan_sheets |= set(pair.plan_sheets.all()) if pair.pk else set()
    for sheet in plan_sheets:
        if not sheet.sheet_number.strip():
            continue
        others = (
            Sheet.objects.filter(drawing__project=pair.project, sheet_number=sheet.sheet_number, counts_toward_quantities=True)
            .exclude(id=sheet.id)
            .exclude(revision=sheet.revision)
        )
        if sheet.building:
            others = others.filter(building=sheet.building)
        others = [other for other in others if (other.floor or "") == (sheet.floor or "")]
        if others:
            issues.append(
                {
                    "kind": Kind.REVISION_CONFLICT,
                    "subject_key": f"plan_sheet:{sheet.id}",
                    "mark_key": "",
                    "message": f"Plan sheet {sheet.sheet_number} is counted at revision {sheet.revision or '(blank)'} and at {', '.join(sorted(o.revision or '(blank)' for o in others))}. Exclude the superseded revision.",
                    "plan_side": {"sheets": [{"id": str(s.id), "reference": s.full_label, "revision": s.revision} for s in [sheet, *others]]},
                    "schedule_side": {"revision": pair.sheet_revision},
                }
            )
    schedule_sheet = pair.schedule_run.sheet
    if schedule_sheet.sheet_number.strip():
        newer = (
            ScheduleExtractionRun.objects.filter(sheet__drawing__project=pair.project, sheet__sheet_number=schedule_sheet.sheet_number)
            .exclude(sheet_revision=pair.sheet_revision)
            .select_related("sheet")
        )
        revisions = sorted({run.sheet_revision or "(blank)" for run in newer})
        if revisions:
            issues.append(
                {
                    "kind": Kind.REVISION_CONFLICT,
                    "subject_key": f"schedule_sheet:{schedule_sheet.sheet_number}",
                    "mark_key": "",
                    "message": f"Schedule {schedule_sheet.sheet_number} was also extracted at revision(s) {', '.join(revisions)}; this pairing uses {pair.sheet_revision}.",
                    "plan_side": {},
                    "schedule_side": {"sheet": schedule_sheet.full_label, "paired_revision": pair.sheet_revision, "other_revisions": revisions},
                }
            )
    return issues


@transaction.atomic
def sync_issues(pair: SchedulePair, rows: list[dict]) -> None:
    detected = {(row["kind"], row["subject_key"]): row for row in detect_issues(pair, rows)}
    existing = {(issue.kind, issue.subject_key): issue for issue in pair.issues.all()}
    for key, row in detected.items():
        issue = existing.get(key)
        if issue is None:
            ScheduleIssue.objects.create(
                pair=pair,
                kind=row["kind"],
                subject_key=row["subject_key"][:160],
                mark_key=row["mark_key"][:120],
                severity=row["severity"],
                message=row["message"][:400],
                plan_side=row["plan_side"],
                schedule_side=row["schedule_side"],
                fingerprint=row["fingerprint"],
                events=[{"at": _now(), "action": "detected", "by": "system", "details": {}}],
            )
            continue
        events = list(issue.events or [])
        if not issue.active:
            events.append({"at": _now(), "action": "detected_again", "by": "system", "details": {}})
            issue.active = True
        if issue.fingerprint != row["fingerprint"] and issue.status != ScheduleIssue.Status.OPEN:
            events.append(
                {
                    "at": _now(),
                    "action": "invalidated",
                    "by": "system",
                    "details": {"reason": "sources_changed", "previous_status": issue.status, "previous_resolution": issue.resolution},
                }
            )
            issue.status = ScheduleIssue.Status.OPEN
            issue.resolution = ""
            issue.stale = True
        elif issue.fingerprint == row["fingerprint"]:
            issue.stale = False
        issue.message = row["message"][:400]
        issue.severity = row["severity"]
        issue.plan_side = row["plan_side"]
        issue.schedule_side = row["schedule_side"]
        issue.fingerprint = row["fingerprint"]
        issue.events = events
        issue.save()
    for key, issue in existing.items():
        if key not in detected and issue.active:
            events = list(issue.events or [])
            events.append({"at": _now(), "action": "no_longer_detected", "by": "system", "details": {}})
            issue.active = False
            issue.events = events
            issue.save(update_fields=["active", "events", "updated_at"])


def issue_payload(issue: ScheduleIssue) -> dict:
    return {
        "id": str(issue.id),
        "pair_id": str(issue.pair_id),
        "kind": issue.kind,
        "subject_key": issue.subject_key,
        "mark_key": issue.mark_key,
        "severity": issue.severity,
        "message": issue.message,
        "plan_side": issue.plan_side or {},
        "schedule_side": issue.schedule_side or {},
        "status": issue.status,
        "resolution": issue.resolution,
        "resolution_note": issue.resolution_note,
        "resolution_by": issue.resolution_by,
        "resolved_at": issue.resolved_at.isoformat() if issue.resolved_at else None,
        "stale": issue.stale,
        "active": issue.active,
        "events": issue.events or [],
    }


RESOLUTIONS = ("accept_plan", "accept_schedule", "correct_schedule", "dismiss", "reopen")


@transaction.atomic
def resolve_issue(issue: ScheduleIssue, *, action: str, payload: dict, by: str = "") -> dict:
    from core.services import schedule_service, schedules

    by = (by or "QS").strip()[:120]
    note = (payload.get("note") or "").strip()[:300]
    if action not in RESOLUTIONS:
        raise ScheduleIssueError(f"Unknown action. Use {', '.join(RESOLUTIONS)}.")
    events = list(issue.events or [])
    if action == "reopen":
        events.append({"at": _now(), "action": "reopen", "by": by, "details": {"note": note, "previous_status": issue.status}})
        issue.status = ScheduleIssue.Status.OPEN
        issue.resolution = ""
        issue.resolution_note = ""
        issue.resolved_at = None
        issue.events = events
        issue.save()
        return schedules.pair_payload(issue.pair)
    if action == "correct_schedule":
        record_id = payload.get("schedule_record_id")
        record = ScheduleRecord.objects.filter(id=record_id, sheet__drawing__project=issue.pair.project).first() if record_id else None
        if record is None:
            raise ScheduleIssueError("Select a schedule record from this pairing.", status=404)
        fields = {k: v for k, v in payload.items() if k in ("original_mark", "qty", "width_raw", "height_raw", "units", "material", "description", "floor_scope")}
        if not fields:
            raise ScheduleIssueError("Correcting the schedule needs at least one field.")
        before = schedule_service.record_payload(record)
        schedule_service.patch_record(record, fields)
        events.append({"at": _now(), "action": "correct_schedule", "by": by, "details": {"record_id": str(record.id), "fields": sorted(fields), "before": {k: before.get(k) for k in ("original_mark", "width_raw", "height_raw", "material", "description", "qty")}, "note": note}})
        issue.events = events
        issue.save(update_fields=["events", "updated_at"])
        schedules.reconcile_pair(issue.pair)
        return schedules.pair_payload(issue.pair)
    if not note:
        raise ScheduleIssueError("This decision needs a note explaining it.")
    events.append({"at": _now(), "action": action, "by": by, "details": {"note": note}})
    issue.status = ScheduleIssue.Status.DISMISSED if action == "dismiss" else ScheduleIssue.Status.RESOLVED
    issue.resolution = action
    issue.resolution_note = note
    issue.resolution_by = by
    issue.resolved_at = datetime.now(_timezone.utc)
    issue.stale = False
    issue.events = events
    issue.save()
    return schedules.pair_payload(issue.pair)


def blocker_reasons(project: Project) -> list[str]:
    rows = list(
        ScheduleIssue.objects.filter(pair__project=project, active=True, status=ScheduleIssue.Status.OPEN, severity="blocking").order_by("kind", "mark_key")
    )
    if not rows:
        return []
    labels = ", ".join(f"{row.get_kind_display()} {row.mark_key or ''}".strip() for row in rows[:5])
    more = f" and {len(rows) - 5} more" if len(rows) > 5 else ""
    return [
        f"{len(rows)} open blocking schedule issue(s) ({labels}{more}). Resolve each in the discrepancy panel (accept plan, accept schedule, correct the schedule or dismiss with a note) before a reviewed export."
    ]


def project_issue_summary(project: Project) -> dict:
    rows = list(ScheduleIssue.objects.filter(pair__project=project, active=True))
    return {
        "issues": len(rows),
        "open": sum(1 for row in rows if row.status == ScheduleIssue.Status.OPEN),
        "open_blocking": sum(1 for row in rows if row.status == ScheduleIssue.Status.OPEN and row.severity == "blocking"),
        "by_kind": {kind: sum(1 for row in rows if row.kind == kind) for kind in Kind.values},
    }
