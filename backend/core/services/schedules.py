"""Deliberately paired plan/schedule reconciliation fixture (isolated, no bill writes).

The service only compares explicitly supplied plan observations and schedule
rows for one explicit pairing/project. It never scans private/ PDFs or matches
unrelated documents by label alone.
"""
from __future__ import annotations

from decimal import Decimal


def _revision_key(row):
    revision = row.get("revision")
    if isinstance(revision, (int, float)) and not isinstance(revision, bool):
        return (1, float(revision))
    if isinstance(revision, str) and revision.strip():
        text = revision.strip()
        try:
            return (1, float(text))
        except ValueError:
            return (2, text)
    return (0, "")


def _is_current(row):
    if "is_current" in row and row["is_current"] is not None:
        return bool(row["is_current"])
    return True


def reconcile_schedule(plan_observations, schedule_rows, *, project_id, pair_id, paired_schedule_documents=None):
    """Reconcile plan totals against paired schedule rows.

    Plan observations are per-floor counts (``floor_key``, ``tag``, ``count``).
    Repeated observations for one floor are deduplicated to the current/latest
    revision, so three repeated floors of 4 give 12 once. Schedule counts are
    summed only from rows explicitly paired to ``pair_id``/``project_id`` (and
    to ``paired_schedule_documents`` when supplied). A blank schedule count is
    ``unknown``, never zero. Other projects' rows are ignored.
    """
    project_id = str(project_id)
    pair_id = str(pair_id)
    paired_docs = set(paired_schedule_documents) if paired_schedule_documents is not None else None

    ignored = []
    floors: dict[tuple[str, str], list[dict]] = {}
    for row in plan_observations or []:
        if str(row.get("project_id")) != project_id or str(row.get("pair_id")) != pair_id:
            ignored.append({"source": "plan", "row": row, "reason": "other_project_or_pair"})
            continue
        tag = str(row.get("tag") or "").strip().upper()
        floor_key = str(row.get("floor_key") or row.get("floor_id") or "").strip()
        if not tag or not floor_key:
            ignored.append({"source": "plan", "row": row, "reason": "missing_tag_or_floor"})
            continue
        try:
            count = int(row.get("count"))
        except (TypeError, ValueError):
            ignored.append({"source": "plan", "row": row, "reason": "invalid_count"})
            continue
        if count < 0:
            ignored.append({"source": "plan", "row": row, "reason": "negative_count"})
            continue
        floors.setdefault((tag, floor_key), []).append(row)

    # Deduplicate repeated observations of one floor/tag by current + latest revision.
    plan_by_tag: dict[str, dict] = {}
    for (tag, floor_key), rows in floors.items():
        eligible = [row for row in rows if _is_current(row)] or rows
        chosen = max(
            eligible,
            key=lambda row: (
                _revision_key(row),
                str(row.get("sheet_id") or ""),
            ),
        )
        entry = plan_by_tag.setdefault(tag, {"tag": tag, "total": 0, "floors": []})
        entry["total"] += int(chosen.get("count") or 0)
        entry["floors"].append(
            {
                "floor_key": floor_key,
                "count": int(chosen.get("count") or 0),
                "sheet_id": chosen.get("sheet_id"),
                "revision": chosen.get("revision"),
                "deduplicated_observations": len(rows),
            }
        )

    schedule_by_tag: dict[str, dict] = {}
    for row in schedule_rows or []:
        if str(row.get("project_id")) != project_id or str(row.get("pair_id")) != pair_id:
            ignored.append({"source": "schedule", "row": row, "reason": "other_project_or_pair"})
            continue
        document_id = row.get("document_id") or row.get("schedule_id") or row.get("drawing_id")
        if paired_docs is not None and str(document_id) not in paired_docs:
            ignored.append({"source": "schedule", "row": row, "reason": "unpaired_document"})
            continue
        tag = str(row.get("tag") or "").strip().upper()
        if not tag:
            ignored.append({"source": "schedule", "row": row, "reason": "missing_tag"})
            continue
        entry = schedule_by_tag.setdefault(tag, {"tag": tag, "total": 0, "blank": False, "rows": 0})
        entry["rows"] += 1
        raw = row.get("count")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            entry["blank"] = True
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            entry["blank"] = True
            continue
        entry["total"] += value

    items = []
    discrepancies = []
    for tag in sorted(plan_by_tag):
        plan = plan_by_tag[tag]
        schedule = schedule_by_tag.get(tag)
        if schedule is None:
            schedule_total = None
            status = "no_schedule"
            delta = None
            discrepancy = None
        elif schedule["blank"]:
            schedule_total = None
            status = "unknown"
            delta = None
            discrepancy = None
        else:
            schedule_total = schedule["total"]
            delta = plan["total"] - schedule_total
            if delta == 0:
                status = "matched"
                discrepancy = None
            else:
                status = "discrepancy"
                discrepancy = {
                    "tag": tag,
                    "plan_total": plan["total"],
                    "schedule_total": schedule_total,
                    "delta": delta,
                    "direction": "plan_higher" if delta > 0 else "schedule_higher",
                    "message": f"{tag}: plan count {plan['total']} differs from schedule count {schedule_total} by {delta:+d}.",
                }
                discrepancies.append(discrepancy)
        items.append(
            {
                "tag": tag,
                "plan_total": plan["total"],
                "floors": plan["floors"],
                "schedule_total": schedule_total,
                "status": status,
                "delta": delta,
                "discrepancy": discrepancy,
            }
        )
    return {
        "project_id": project_id,
        "pair_id": pair_id,
        "items": items,
        "discrepancies": discrepancies,
        "discrepancy_count": len(discrepancies),
        "ignored_rows": ignored,
        "matched_by": "explicit project_id + pair_id" + (" + paired schedule document" if paired_docs is not None else ""),
    }


# ---------------------------------------------------------------------------
# Stage 4E: connect schedules to the editable BOQ (explicit pairing + issues)
# ---------------------------------------------------------------------------
import hashlib
import json
import re
from datetime import datetime, timezone as _timezone

from django.db import transaction
from django.db.models import Q as _Q

from core.models import (
    BOQItem,
    Entity,
    EntityType,
    Project,
    ScheduleDiscrepancy,
    ScheduleExtractionRun,
    SchedulePair,
    ScheduleRecord,
    Sheet,
    is_counted_entity,
)
from core.services import schedule_extraction


class SchedulePairError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now() -> str:
    return datetime.now(_timezone.utc).isoformat()


def _scope_tokens(floor_scope: str) -> list[str]:
    return [token.strip().lower() for token in re.split(r"[,;/]", floor_scope or "") if token.strip()]


def _floor_matches(floor_scope: str, floor: str) -> bool:
    tokens = _scope_tokens(floor_scope)
    if not tokens or "all" in tokens or "*" in tokens:
        return True
    value = (floor or "").strip().lower()
    if not value:
        return False
    return value in tokens or any(token and (token in value or value in token) for token in tokens)


def _normalise_mark(raw: str) -> str:
    return schedule_extraction.normalize_mark(str(raw or ""))[1]


def _entity_mark_key(entity: Entity) -> str:
    for value in (entity.tag, entity.entity_type.code, entity.label):
        key = _normalise_mark(value)
        if key:
            return key
    return ""


def _require_pairing_fields(*, building, floor_scope, sheet_revision) -> None:
    if not (building or "").strip():
        raise SchedulePairError("A pairing needs an explicit building.")
    if not (floor_scope or "").strip():
        raise SchedulePairError("A pairing needs an explicit floor scope (one floor or a comma-separated list).")
    if not (sheet_revision or "").strip():
        raise SchedulePairError("A pairing needs an explicit sheet revision.")
    if len(floor_scope) > 200:
        raise SchedulePairError("Floor scope is too long.")


def _pairing_schedule_records(pair: SchedulePair) -> list[ScheduleRecord]:
    records = list(
        ScheduleRecord.objects.filter(run=pair.schedule_run, sheet_revision=pair.sheet_revision).order_by(
            "table_index", "row_index", "created_at", "id"
        )
    )
    kept = []
    for record in records:
        scope = (record.floor_scope or "").strip().lower()
        if not scope or scope in ("all", "project", "building"):
            kept.append(record)
            continue
        if _floor_matches(pair.floor_scope, record.floor_scope):
            kept.append(record)
    return kept


def _pairing_plan_entities(pair: SchedulePair) -> list[Entity]:
    from core.models import Sheet as _SheetModel

    has_buildings = _SheetModel.objects.filter(drawing__project=pair.project).exclude(building="").exists()
    entities = (
        Entity.objects.filter(
            sheet__drawing__project=pair.project,
            sheet__revision=pair.sheet_revision,
            sheet__counts_toward_quantities=True,
            entity_type__category__in=(
                EntityType.Category.DOOR,
                EntityType.Category.WINDOW,
                EntityType.Category.OPENING,
            ),
        )
        .exclude(verification=Entity.Verification.REJECTED)
        .filter(duplicate_of__isnull=True)
        .select_related("entity_type", "sheet", "sheet__drawing", "boq_item")
        .order_by("sheet__floor", "created_at", "id")
    )
    if has_buildings:
        entities = entities.filter(sheet__building=pair.building)
    kind = getattr(pair, "schedule_kind", "mixed") or "mixed"
    if kind in ("door", "window"):
        entities = entities.filter(entity_type__category=kind)
    plan_sheet_ids = _explicit_plan_sheet_ids(pair)
    if plan_sheet_ids:
        entities = entities.filter(sheet_id__in=plan_sheet_ids)
    return [entity for entity in entities if _floor_matches(pair.floor_scope, entity.sheet.floor)]


def _explicit_plan_sheet_ids(pair: SchedulePair) -> list:
    """Explicit plan sheets for the pairing (unsaved previews carry ``_plan_sheet_ids``)."""
    preset = getattr(pair, "_plan_sheet_ids", None)
    if preset is not None:
        return list(preset)
    if pair.pk is None:
        return []
    return list(pair.plan_sheets.values_list("id", flat=True))


SCHEDULE_KINDS = ("door", "window", "mixed")


def _validate_plan_sheets(project: Project, plan_sheet_ids, *, schedule_run: ScheduleExtractionRun, building: str, floor_scope: str, sheet_revision: str) -> list:
    """Explicit plan association: same project, revision, building and floor scope."""
    from core.models import Sheet as _SheetModel

    ids = [str(value) for value in (plan_sheet_ids or []) if str(value).strip()]
    if not ids:
        return []
    sheets = list(_SheetModel.objects.filter(id__in=ids).select_related("drawing"))
    if len(sheets) != len(set(ids)):
        raise SchedulePairError("A plan sheet was not found.", status=404)
    for sheet in sheets:
        if sheet.drawing.project_id != project.id:
            raise SchedulePairError("A plan sheet belongs to a different project; unrelated documents are never paired.", status=400)
        if sheet.id == schedule_run.sheet_id:
            raise SchedulePairError("The schedule sheet cannot also be the plan sheet.", status=400)
        if sheet.revision != sheet_revision:
            raise SchedulePairError(f"Plan sheet {sheet.full_label} is revision {sheet.revision or '(blank)'}, not {sheet_revision}.", status=400)
        if sheet.building and building and sheet.building != building:
            raise SchedulePairError(f"Plan sheet {sheet.full_label} belongs to building {sheet.building}, not {building}.", status=400)
        if sheet.floor and not _floor_matches(floor_scope, sheet.floor):
            raise SchedulePairError(f"Plan sheet {sheet.full_label} ({sheet.floor}) is outside the floor scope.", status=400)
    return sheets


def _grid_rows(entities: list[Entity]) -> dict[str, dict]:
    try:
        from grids.references import references_for_entities

        return {str(row["entity_id"]): row for row in references_for_entities(entities, include_history=False)}
    except Exception:
        return {}


def _plan_sources(entities: list[Entity], grid_rows: dict) -> list[dict]:
    sources = []
    for entity in entities:
        grid = grid_rows.get(str(entity.id)) or {}
        box = entity.bbox or (
            [entity.x - 0.01, entity.y - 0.01, entity.x + 0.01, entity.y + 0.01]
            if entity.x is not None and entity.y is not None
            else None
        )
        sources.append(
            {
                "entity_id": str(entity.id),
                "reference": entity.reference,
                "tag": entity.tag,
                "type_code": entity.entity_type.code,
                "sheet_id": str(entity.sheet_id),
                "sheet_number": entity.sheet.sheet_number,
                "sheet_revision": entity.sheet.revision,
                "floor": entity.sheet.floor,
                "verification": entity.verification,
                "boq_item_id": str(entity.boq_item_id) if entity.boq_item_id else None,
                "grid_reference": grid.get("grid_text", ""),
                "highlight_box": box,
            }
        )
    return sources


def _schedule_sources(records: list[ScheduleRecord]) -> list[dict]:
    return [
        {
            "record_id": str(record.id),
            "original_mark": record.original_mark,
            "normalised_mark": record.normalised_mark or _normalise_mark(record.original_mark),
            "qty": record.qty,
            "qty_explicit": record.qty_explicit,
            "qty_raw": record.qty_raw,
            "schedule_type": record.schedule_type,
            "row_index": record.row_index,
            "table_index": record.table_index,
            "sheet_revision": record.sheet_revision,
            "page_number": record.page_number,
            "floor_scope": record.floor_scope,
            "highlight_box": record.row_box or record.table_box or None,
            "cell_boxes": record.cell_boxes or {},
            "run_id": str(record.run_id) if record.run_id else None,
            "mark_collision": record.mark_collision,
        }
        for record in records
    ]


def _source_fingerprint(plan_entities, schedule_records) -> str:
    payload = json.dumps(
        {
            "plan": sorted(
                (
                    {
                        "id": str(entity.id),
                        "tag": entity.tag,
                        "type": str(entity.entity_type_id),
                        "verification": entity.verification,
                        "item": str(entity.boq_item_id) if entity.boq_item_id else None,
                    }
                    for entity in plan_entities
                ),
                key=lambda row: row["id"],
            ),
            "schedule": sorted(
                (
                    {
                        "id": str(record.id),
                        "mark": record.original_mark,
                        "qty": record.qty,
                        "qty_explicit": record.qty_explicit,
                    }
                    for record in schedule_records
                ),
                key=lambda row: row["id"],
            ),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _alias_preview(pair: SchedulePair) -> dict:
    types = list(EntityType.objects.filter(category__in=("door", "window", "opening")))
    type_by_key = {}
    for entity_type in types:
        key = _normalise_mark(entity_type.code)
        if key:
            type_by_key.setdefault(key, []).append(entity_type.code)
    records = _pairing_schedule_records(pair)
    aliases = []
    for record in records:
        key = record.normalised_mark or _normalise_mark(record.original_mark)
        if not key:
            continue
        aliases.append(
            {
                "schedule_mark": record.original_mark,
                "normalised_mark": key,
                "entity_type_codes": type_by_key.get(key, []),
                "status": "matched" if key in type_by_key else "unmatched",
            }
        )
    conversions = []
    for record in records:
        units = (record.units or "").strip().lower()
        if units != "mm":
            continue
        for field, raw in (("width", record.width_raw), ("height", record.height_raw)):
            value = schedule_extraction._numeric_value(raw)
            if not value:
                continue
            try:
                number = float(value) / 1000.0
            except ValueError:
                continue
            conversions.append(
                {
                    "record_id": str(record.id),
                    "mark": record.original_mark,
                    "field": field,
                    "from_units": "mm",
                    "to_units": "m",
                    "from_value": value,
                    "to_value": f"{number:.3f}".rstrip("0").rstrip("."),
                }
            )
    return {"aliases": aliases, "unit_conversions": conversions}


def _compute_rows(pair: SchedulePair) -> list[dict]:
    plan_entities = _pairing_plan_entities(pair)
    schedule_records = _pairing_schedule_records(pair)
    grid_rows = _grid_rows(plan_entities)
    plan_by_key: dict[str, list[Entity]] = {}
    for entity in plan_entities:
        key = _entity_mark_key(entity)
        if key:
            plan_by_key.setdefault(key, []).append(entity)
    schedule_by_key: dict[str, list[ScheduleRecord]] = {}
    for record in schedule_records:
        key = record.normalised_mark or _normalise_mark(record.original_mark)
        if key:
            schedule_by_key.setdefault(key, []).append(record)
    rows = []
    for key in sorted(set(plan_by_key) | set(schedule_by_key)):
        entities = plan_by_key.get(key, [])
        records = schedule_by_key.get(key, [])
        plan_count = len(entities)
        explicit = [record for record in records if record.qty_explicit]
        blanks = [record for record in records if not record.qty_explicit]
        if records and explicit:
            schedule_count = sum(int(record.qty or 0) for record in explicit)
        elif records:
            schedule_count = None
        else:
            schedule_count = None
        delta = None
        if schedule_count is not None:
            delta = plan_count - schedule_count
        # Typical-floor multiplier ambiguity: schedule quantity that would
        # equal the per-floor plan count times the number of distinct floors is
        # never silently combined with individual floor plans.
        floors = {entity.sheet.floor for entity in entities}
        scope_overlap = False
        if explicit and len(floors) > 1 and len(explicit) < len(floors):
            schedule_per_row = [int(record.qty or 0) for record in explicit]
            if any(qty * len(floors) == plan_count for qty in schedule_per_row if qty > 0):
                scope_overlap = True
        affected_items = sorted(
            {str(entity.boq_item_id) for entity in entities if entity.boq_item_id}
        )
        rows.append(
            {
                "mark_key": key,
                "schedule_mark": (records[0].original_mark if records else (entities[0].tag or entities[0].entity_type.code if entities else "")),
                "plan_count": plan_count,
                "schedule_count": schedule_count,
                "delta": delta,
                "plan_sources": _plan_sources(entities, grid_rows),
                "schedule_sources": _schedule_sources(records),
                "affected_item_ids": affected_items,
                "scope_overlap": scope_overlap,
                "blank_schedule_rows": len(blanks),
                "fingerprint": _source_fingerprint(entities, records),
            }
        )
    return rows


def _status_for(row: dict, existing: ScheduleDiscrepancy | None) -> str:
    if existing and existing.resolution == ScheduleDiscrepancy.Resolution.GOVERNING_SOURCE and not existing.stale:
        return ScheduleDiscrepancy.Status.RESOLVED
    if row["scope_overlap"]:
        return ScheduleDiscrepancy.Status.AMBIGUOUS
    if not row["schedule_sources"]:
        return ScheduleDiscrepancy.Status.NO_SCHEDULE
    if row["schedule_count"] is None:
        return ScheduleDiscrepancy.Status.UNKNOWN
    if not row["plan_sources"]:
        return ScheduleDiscrepancy.Status.NO_PLAN
    if row["delta"] == 0:
        return ScheduleDiscrepancy.Status.MATCHED
    if existing and existing.resolution == ScheduleDiscrepancy.Resolution.GOVERNING_SOURCE and not existing.stale:
        return ScheduleDiscrepancy.Status.RESOLVED
    return ScheduleDiscrepancy.Status.OPEN


@transaction.atomic
def reconcile_pair(pair: SchedulePair) -> dict:
    rows = _compute_rows(pair)
    existing_by_key = {row.mark_key: row for row in pair.discrepancies.all()}
    for row in rows:
        existing = existing_by_key.get(row["mark_key"])
        if existing is None:
            ScheduleDiscrepancy.objects.create(
                pair=pair,
                mark_key=row["mark_key"],
                schedule_mark=row["schedule_mark"],
                plan_count=row["plan_count"],
                schedule_count=row["schedule_count"],
                delta=row["delta"],
                status=_status_for(row, None),
                source_fingerprint=row["fingerprint"],
                scope_overlap=row["scope_overlap"],
                plan_sources=row["plan_sources"],
                schedule_sources=row["schedule_sources"],
                affected_item_ids=row["affected_item_ids"],
                events=[],
            )
            continue
        events = list(existing.events or [])
        invalidated = False
        if existing.source_fingerprint and existing.source_fingerprint != row["fingerprint"]:
            invalidated = True
            if existing.resolution:
                events.append(
                    {
                        "at": _now(),
                        "action": "invalidated",
                        "by": "system",
                        "details": {
                            "reason": "sources_changed",
                            "previous_resolution": existing.resolution,
                            "previous_fingerprint": existing.source_fingerprint,
                            "new_fingerprint": row["fingerprint"],
                        },
                    }
                )
        existing.plan_count = row["plan_count"]
        existing.schedule_count = row["schedule_count"]
        existing.delta = row["delta"]
        existing.schedule_mark = row["schedule_mark"]
        existing.scope_overlap = row["scope_overlap"]
        existing.plan_sources = row["plan_sources"]
        existing.schedule_sources = row["schedule_sources"]
        existing.affected_item_ids = row["affected_item_ids"]
        existing.source_fingerprint = row["fingerprint"]
        if invalidated and existing.resolution:
            existing.resolution = ""
            existing.resolution_note = ""
            existing.resolution_by = ""
            existing.resolved_at = None
            existing.stale = True
            existing.stale_reason = "sources_changed"
        else:
            existing.stale = False
            existing.stale_reason = ""
        existing.status = _status_for(row, existing)
        existing.events = events
        existing.save()
    from core.services import schedule_issues

    schedule_issues.sync_issues(pair, rows)
    return pair_payload(pair)


def pairing_preview(project: Project, schedule_run: ScheduleExtractionRun, *, floor_scope: str, sheet_revision: str, schedule_kind: str = "mixed", plan_sheet_ids=None, building: str = "") -> dict:
    _require_pairing_fields(building="preview", floor_scope=floor_scope, sheet_revision=sheet_revision)
    if schedule_run.sheet.drawing.project_id != project.id:
        raise SchedulePairError("The schedule belongs to a different project.", status=400)
    if schedule_run.sheet_revision != (sheet_revision or "").strip():
        raise SchedulePairError(
            "The schedule extraction revision does not match the pairing revision.", status=400
        )
    if schedule_kind not in SCHEDULE_KINDS:
        raise SchedulePairError("Schedule kind must be door, window or mixed.")
    sheets = _validate_plan_sheets(project, plan_sheet_ids, schedule_run=schedule_run, building=building, floor_scope=floor_scope, sheet_revision=(sheet_revision or "").strip())
    pair = SchedulePair(
        project=project,
        schedule_run=schedule_run,
        building=building or "preview",
        floor_scope=floor_scope,
        sheet_revision=sheet_revision,
        schedule_kind=schedule_kind,
    )
    pair._plan_sheet_ids = [sheet.id for sheet in sheets]
    preview = _alias_preview(pair)
    rows = _compute_rows(pair)
    preview["counts"] = {
        "schedule_rows": len(_pairing_schedule_records(pair)),
        "plan_occurrences": len(_pairing_plan_entities(pair)),
        "marks": len(rows),
    }
    return preview


@transaction.atomic
def create_pairing(
    project: Project,
    schedule_run: ScheduleExtractionRun,
    *,
    building: str,
    floor_scope: str,
    sheet_revision: str,
    confirmed: bool = False,
    confirmed_by: str = "",
    note: str = "",
    schedule_kind: str = "mixed",
    plan_sheet_ids=None,
) -> SchedulePair:
    _require_pairing_fields(building=building, floor_scope=floor_scope, sheet_revision=sheet_revision)
    if schedule_kind not in SCHEDULE_KINDS:
        raise SchedulePairError("Schedule kind must be door, window or mixed.")
    if schedule_run.sheet.drawing.project_id != project.id:
        raise SchedulePairError("The schedule belongs to a different project.", status=400)
    if schedule_run.sheet_revision != (sheet_revision or "").strip():
        raise SchedulePairError(
            "The schedule extraction revision does not match the pairing revision.", status=400
        )
    building = building.strip()[:120]
    floor_scope = ",".join(token.strip() for token in _scope_tokens(floor_scope))[:200]
    sheet_revision = sheet_revision.strip()[:50]
    # Explicit plan association is validated before any scope conflict.
    plan_sheets = _validate_plan_sheets(project, plan_sheet_ids, schedule_run=schedule_run, building=building, floor_scope=floor_scope, sheet_revision=sheet_revision)
    duplicate = SchedulePair.objects.filter(
        project=project,
        schedule_run=schedule_run,
        building=building,
        floor_scope=floor_scope,
        sheet_revision=sheet_revision,
    ).first()
    if duplicate is not None:
        raise SchedulePairError("This schedule is already paired to that building/floor/revision scope.", status=409)
    others = SchedulePair.objects.filter(
        project=project,
        building=building,
        floor_scope=floor_scope,
        sheet_revision=sheet_revision,
    ).exclude(schedule_run=schedule_run)
    # A door schedule and a window schedule may share a scope; overlapping kinds may not.
    other_run = next(
        (other for other in others if "mixed" in (other.schedule_kind or "mixed", schedule_kind) or (other.schedule_kind or "mixed") == schedule_kind),
        None,
    )
    if other_run is not None:
        raise SchedulePairError(
            "This building/floor/revision scope is already paired to another schedule extraction. "
            "Reconcile against one schedule per scope.",
            status=409,
        )
    pair = SchedulePair.objects.create(
        project=project,
        schedule_run=schedule_run,
        building=building,
        floor_scope=floor_scope,
        sheet_revision=sheet_revision,
        status=SchedulePair.Status.CONFIRMED if confirmed else SchedulePair.Status.PROPOSED,
        confirmed_by=(confirmed_by or "").strip()[:120] if confirmed else "",
        note=(note or "").strip()[:300],
        schedule_kind=schedule_kind,
    )
    if plan_sheets:
        pair.plan_sheets.set(plan_sheets)
    reconcile_pair(pair)
    return pair


def discrepancy_payload(row: ScheduleDiscrepancy) -> dict:
    return {
        "id": str(row.id),
        "pair_id": str(row.pair_id),
        "mark_key": row.mark_key,
        "schedule_mark": row.schedule_mark,
        "plan_count": row.plan_count,
        "schedule_count": row.schedule_count,
        "delta": row.delta,
        "status": row.status,
        "resolution": row.resolution,
        "resolution_note": row.resolution_note,
        "resolution_by": row.resolution_by,
        "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
        "stale": row.stale,
        "stale_reason": row.stale_reason,
        "scope_overlap": row.scope_overlap,
        "plan_sources": row.plan_sources or [],
        "schedule_sources": row.schedule_sources or [],
        "affected_item_ids": row.affected_item_ids or [],
        "events": row.events or [],
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def pair_payload(pair: SchedulePair) -> dict:
    discrepancies = [discrepancy_payload(row) for row in pair.discrepancies.order_by("mark_key", "created_at", "id")]
    material = [row for row in discrepancies if row["delta"] not in (None, 0) or row["scope_overlap"]]
    return {
        "id": str(pair.id),
        "project_id": str(pair.project_id),
        "schedule_run_id": str(pair.schedule_run_id),
        "sheet_id": str(pair.schedule_run.sheet_id),
        "sheet_reference": pair.schedule_run.sheet.full_label,
        "sheet_revision": pair.sheet_revision,
        "building": pair.building,
        "floor_scope": [token for token in _scope_tokens(pair.floor_scope)],
        "status": pair.status,
        "confirmed_by": pair.confirmed_by,
        "note": pair.note,
        "schedule_kind": pair.schedule_kind or "mixed",
        "plan_sheets": [
            {"id": str(sheet.id), "reference": sheet.full_label, "floor": sheet.floor, "building": sheet.building, "revision": sheet.revision}
            for sheet in pair.plan_sheets.order_by("drawing_id", "page_number")
        ],
        "issues": _issue_payloads(pair),
        "preview": _alias_preview(pair),
        "counts": {
            "discrepancies": len(discrepancies),
            "open": sum(1 for row in discrepancies if row["status"] == ScheduleDiscrepancy.Status.OPEN),
            "matched": sum(1 for row in discrepancies if row["status"] == ScheduleDiscrepancy.Status.MATCHED),
            "unknown": sum(1 for row in discrepancies if row["status"] == ScheduleDiscrepancy.Status.UNKNOWN),
            "no_schedule": sum(1 for row in discrepancies if row["status"] == ScheduleDiscrepancy.Status.NO_SCHEDULE),
            "no_plan": sum(1 for row in discrepancies if row["status"] == ScheduleDiscrepancy.Status.NO_PLAN),
            "ambiguous": sum(1 for row in discrepancies if row["status"] == ScheduleDiscrepancy.Status.AMBIGUOUS),
            "resolved": sum(1 for row in discrepancies if row["status"] == ScheduleDiscrepancy.Status.RESOLVED),
            "material": sum(1 for row in material if row["status"] in (ScheduleDiscrepancy.Status.OPEN, ScheduleDiscrepancy.Status.AMBIGUOUS)),
        },
        "discrepancies": discrepancies,
        "created_at": pair.created_at.isoformat(),
        "updated_at": pair.updated_at.isoformat(),
    }


def _issue_payloads(pair: SchedulePair) -> list[dict]:
    from core.services import schedule_issues

    return [schedule_issues.issue_payload(issue) for issue in pair.issues.order_by("kind", "mark_key", "subject_key")]


def list_pairs(project: Project) -> list[dict]:
    return [pair_payload(pair) for pair in project.schedule_pairs.order_by("created_at", "id")]


def list_discrepancies(project: Project) -> list[dict]:
    rows = ScheduleDiscrepancy.objects.filter(pair__project=project).select_related("pair").order_by(
        "pair__created_at", "mark_key", "created_at", "id"
    )
    return [discrepancy_payload(row) for row in rows]


def project_discrepancy_summary(project: Project) -> dict:
    pairs = list(project.schedule_pairs.order_by("created_at", "id"))
    rows = list(ScheduleDiscrepancy.objects.filter(pair__project=project))
    open_material = [
        row
        for row in rows
        if row.status in (ScheduleDiscrepancy.Status.OPEN, ScheduleDiscrepancy.Status.AMBIGUOUS)
        and (row.scope_overlap or (row.delta is not None and row.delta != 0))
    ]
    return {
        "pairs": len(pairs),
        "discrepancies": len(rows),
        "open_material": len(open_material),
        "unknown": sum(1 for row in rows if row.status == ScheduleDiscrepancy.Status.UNKNOWN),
        "marks": sorted({row.mark_key for row in open_material})[:10],
        "issues": _issue_summary(project),
    }


def _issue_summary(project: Project) -> dict:
    from core.services import schedule_issues

    return schedule_issues.project_issue_summary(project)


def reviewed_export_blocker_reasons(project: Project) -> list[str]:
    rows = list(
        ScheduleDiscrepancy.objects.filter(pair__project=project).select_related("pair").order_by(
            "pair__created_at", "mark_key"
        )
    )
    blockers = []
    open_material = [
        row
        for row in rows
        if row.status in (ScheduleDiscrepancy.Status.OPEN, ScheduleDiscrepancy.Status.AMBIGUOUS)
        and (row.scope_overlap or (row.delta is not None and row.delta != 0))
    ]
    if open_material:
        labels = ", ".join(
            f"{row.schedule_mark or row.mark_key} {row.delta:+d} (plan {row.plan_count} vs schedule {row.schedule_count if row.schedule_count is not None else 'unknown'})"
            for row in open_material[:5]
        )
        more = f" and {len(open_material) - 5} more" if len(open_material) > 5 else ""
        blockers.append(
            f"{len(open_material)} unresolved material schedule discrepancy/ies ({labels}{more}). "
            "Resolve them (change mark, add the missing occurrence on the plan, reject a false detection, "
            "correct the schedule transcription or document a governing source) before a reviewed export."
        )
    from core.services import schedule_issues

    blockers.extend(schedule_issues.blocker_reasons(project))
    return blockers


@transaction.atomic
def confirm_pairing(pair: SchedulePair, *, confirmed_by: str = "") -> dict:
    pair.status = SchedulePair.Status.CONFIRMED
    pair.confirmed_by = (confirmed_by or "").strip()[:120]
    pair.save(update_fields=["status", "confirmed_by", "updated_at"])
    return pair_payload(pair)


def _append_event(row: ScheduleDiscrepancy, action: str, by: str, details: dict) -> None:
    events = list(row.events or [])
    events.append({"at": _now(), "action": action, "by": by or "QS", "details": details})
    row.events = events
    row.save(update_fields=["events", "updated_at"])


@transaction.atomic
def resolve_discrepancy(
    row: ScheduleDiscrepancy,
    *,
    action: str,
    payload: dict,
    by: str = "",
) -> dict:
    pair = row.pair
    by = (by or "QS").strip()[:120]
    note = (payload.get("note") or "").strip()[:300]
    if action == "add_missing_occurrence":
        raise SchedulePairError(
            "A schedule value alone cannot create an occurrence. Open the plan, place the missing marker on the "
            "drawing and link it to the bill row; the discrepancy closes on reanalysis.",
            status=409,
        )
    if action == "change_mark":
        entity_id = payload.get("entity_id")
        tag = payload.get("tag")
        entity_type_id = payload.get("entity_type_id")
        if not entity_id or not (tag or entity_type_id):
            raise SchedulePairError("Changing a mark needs an entity id and a new tag or classification.")
        from core.services import entities as entity_service

        entity = Entity.objects.filter(id=entity_id, sheet__drawing__project=pair.project).first()
        if entity is None:
            raise SchedulePairError("The occurrence was not found in this project.", status=404)
        fields = {}
        if tag is not None:
            fields["tag"] = str(tag)
        if entity_type_id is not None:
            fields["entity_type_id"] = str(entity_type_id)
        entity_service.update_entity(entity, **fields)
        invalidate_for_entity(entity)
        reconcile_pair(pair)
        row.refresh_from_db()
        _append_event(
            row,
            "change_mark",
            by,
            {"entity_id": str(entity_id), "fields": fields, "note": note},
        )
        row.resolution = ScheduleDiscrepancy.Resolution.CHANGE_MARK
        row.resolution_note = note
        row.resolution_by = by
        row.resolved_at = datetime.now(_timezone.utc)
        row.stale = False
        row.stale_reason = ""
        row.save(
            update_fields=[
                "resolution",
                "resolution_note",
                "resolution_by",
                "resolved_at",
                "stale",
                "stale_reason",
                "updated_at",
            ]
        )
        return reconcile_pair(pair)
    if action == "reject_false_detection":
        entity_id = payload.get("entity_id")
        if not entity_id:
            raise SchedulePairError("Rejecting a false detection needs an entity id.")
        from core.services import takeoff as takeoff_service

        entity = Entity.objects.filter(id=entity_id, sheet__drawing__project=pair.project).first()
        if entity is None:
            raise SchedulePairError("The occurrence was not found in this project.", status=404)
        takeoff_service.reject_entities([entity.id], reason=note or "false detection rejected in schedule reconciliation")
        invalidate_for_entity(entity)
        reconcile_pair(pair)
        row.refresh_from_db()
        _append_event(row, "reject_false_detection", by, {"entity_id": str(entity_id), "note": note})
        row.resolution = ScheduleDiscrepancy.Resolution.REJECT_FALSE
        row.resolution_note = note
        row.resolution_by = by
        row.resolved_at = datetime.now(_timezone.utc)
        row.stale = False
        row.stale_reason = ""
        row.save(
            update_fields=[
                "resolution",
                "resolution_note",
                "resolution_by",
                "resolved_at",
                "stale",
                "stale_reason",
                "updated_at",
            ]
        )
        return reconcile_pair(pair)
    if action == "correct_transcription":
        record_id = payload.get("schedule_record_id")
        if not record_id:
            raise SchedulePairError("Correcting a transcription needs a schedule record id.")
        from core.services import schedule_service

        record = ScheduleRecord.objects.filter(id=record_id, sheet__drawing__project=pair.project).first()
        if record is None:
            raise SchedulePairError("The schedule record was not found in this project.", status=404)
        fields = {
            key: value
            for key, value in payload.items()
            if key in ("original_mark", "qty", "qty_raw", "width_raw", "height_raw", "units", "material", "floor_scope")
        }
        if not fields:
            raise SchedulePairError("Correcting a transcription needs at least one field.")
        before = schedule_service.record_payload(record)
        schedule_service.patch_record(record, fields)
        invalidate_for_record(record)
        reconcile_pair(pair)
        row.refresh_from_db()
        _append_event(
            row,
            "correct_transcription",
            by,
            {"schedule_record_id": str(record_id), "fields": sorted(fields), "before": before, "note": note},
        )
        row.resolution = ScheduleDiscrepancy.Resolution.CORRECT_TRANSCRIPTION
        row.resolution_note = note
        row.resolution_by = by
        row.resolved_at = datetime.now(_timezone.utc)
        row.stale = False
        row.stale_reason = ""
        row.save(
            update_fields=[
                "resolution",
                "resolution_note",
                "resolution_by",
                "resolved_at",
                "stale",
                "stale_reason",
                "updated_at",
            ]
        )
        return reconcile_pair(pair)
    if action == "governing_source":
        source = (payload.get("source") or "").strip().lower()
        if source not in ("plan", "schedule"):
            raise SchedulePairError("A governing source must be 'plan' or 'schedule'.")
        if not note:
            raise SchedulePairError("Documenting a governing source needs a note.")
        _append_event(row, "governing_source", by, {"source": source, "note": note})
        row.resolution = ScheduleDiscrepancy.Resolution.GOVERNING_SOURCE
        row.resolution_note = f"{source}: {note}"
        row.resolution_by = by
        row.resolved_at = datetime.now(_timezone.utc)
        row.stale = False
        row.stale_reason = ""
        row.save(
            update_fields=[
                "resolution",
                "resolution_note",
                "resolution_by",
                "resolved_at",
                "stale",
                "stale_reason",
                "updated_at",
            ]
        )
        return reconcile_pair(pair)
    if action == "leave_open":
        _append_event(row, "leave_open", by, {"note": note})
        return pair_payload(pair)
    raise SchedulePairError(
        "Unknown resolution action. Use change_mark, add_missing_occurrence, reject_false_detection, "
        "correct_transcription, governing_source or leave_open."
    )


def invalidate_for_entity(entity: Entity) -> int:
    """Mark affected discrepancies stale after an occurrence changes or is deleted."""
    if entity.entity_type.category not in (
        EntityType.Category.DOOR,
        EntityType.Category.WINDOW,
        EntityType.Category.OPENING,
    ):
        return 0
    key = _entity_mark_key(entity)
    rows = ScheduleDiscrepancy.objects.filter(
        mark_key=key,
        pair__project=entity.sheet.drawing.project,
    )
    count = 0
    for row in rows:
        row.stale = True
        row.stale_reason = "plan_occurrence_changed"
        row.resolution = ""
        row.resolution_note = ""
        row.resolution_by = ""
        row.resolved_at = None
        events = list(row.events or [])
        events.append(
            {
                "at": _now(),
                "action": "invalidated",
                "by": "system",
                "details": {"reason": "plan_occurrence_changed", "entity_id": str(entity.id)},
            }
        )
        row.events = events
        row.save(
            update_fields=[
                "stale",
                "stale_reason",
                "resolution",
                "resolution_note",
                "resolution_by",
                "resolved_at",
                "events",
                "updated_at",
            ]
        )
        count += 1
    return count


def invalidate_for_record(record: ScheduleRecord) -> int:
    key = record.normalised_mark or _normalise_mark(record.original_mark)
    if not key or record.run_id is None:
        return 0
    rows = ScheduleDiscrepancy.objects.filter(
        mark_key=key,
        pair__schedule_run_id=record.run_id,
    )
    count = 0
    for row in rows:
        row.stale = True
        row.stale_reason = "schedule_record_changed"
        row.resolution = ""
        row.resolution_note = ""
        row.resolution_by = ""
        row.resolved_at = None
        events = list(row.events or [])
        events.append(
            {
                "at": _now(),
                "action": "invalidated",
                "by": "system",
                "details": {"reason": "schedule_record_changed", "schedule_record_id": str(record.id)},
            }
        )
        row.events = events
        row.save(
            update_fields=[
                "stale",
                "stale_reason",
                "resolution",
                "resolution_note",
                "resolution_by",
                "resolved_at",
                "events",
                "updated_at",
            ]
        )
        count += 1
    return count
