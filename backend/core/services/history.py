"""Snapshot-based undo and redo for drawing and bill edits.

Each mutating service writes HistoryEntry rows holding the affected entity,
bill-row and/or section state before and after the change. Undo replays the
"before" snapshots; redo replays the "after" snapshots. The stack is per
project, and any new edit clears the redo branch.

Grouping
--------
Entries recorded inside ``with history.group():`` share a ``group_id`` and
are undone/redone together: undo applies the whole group of the newest live
entry in reverse id order, redo applies the most recently undone group in
forward id order. Entries without a group are single-entry groups.

Create and delete
-----------------
For entities, bill rows and sections, ``before=None`` with ``after`` set is a
creation (undo deletes the row, redo recreates it from ``after``), and
``after=None`` with ``before`` set is a deletion (undo recreates it from
``before``). Services record in natural order: create section, then item,
then link entities; for deletion: unlink entities, then delete the item, then
the section. Applying in reverse/forward id order then keeps parents present
whenever children are restored.
"""
from __future__ import annotations

import contextvars
import uuid
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core.models import BOQItem, BOQSection, Entity, EntityType, HistoryEntry, Project, Sheet


class UndoUnavailable(Exception):
    """Raised when a snapshot refers to rows that no longer exist."""


_current_group: contextvars.ContextVar[uuid.UUID | None] = contextvars.ContextVar(
    "grandee_history_group", default=None
)


@contextmanager
def group():
    """Give every ``record()`` call inside the block one shared ``group_id``.

    Nested ``group()`` blocks join the outermost group, so a service that
    groups its own changes can be called from another grouped service.
    Yields the group UUID.
    """
    existing = _current_group.get()
    if existing is not None:
        yield existing
        return
    token = _current_group.set(uuid.uuid4())
    try:
        yield _current_group.get()
    finally:
        _current_group.reset(token)


def current_group_id() -> uuid.UUID | None:
    return _current_group.get()


def _decimal_str(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def entity_snapshot(entity: Entity) -> dict:
    return {
        "id": str(entity.id),
        "sheet_id": str(entity.sheet_id),
        "entity_type_id": str(entity.entity_type_id),
        "label": entity.label,
        "x": entity.x,
        "y": entity.y,
        "points": entity.points or [],
        "bbox": entity.bbox or [],
        "notes": entity.notes,
        "source": entity.source,
        "verification": entity.verification,
        "confidence": entity.confidence,
        "boq_item_id": str(entity.boq_item_id) if entity.boq_item_id else None,
        "tag": entity.tag,
        "subtype": entity.subtype,
        "attributes": entity.attributes or {},
        "evidence": entity.evidence or {},
        "latest_evidence": entity.latest_evidence or {},
        "conflict_resolution": entity.conflict_resolution or {},
        "detection_key": entity.detection_key,
        "analysis_run_id": str(entity.analysis_run_id) if entity.analysis_run_id else None,
        "duplicate_of_id": str(entity.duplicate_of_id) if entity.duplicate_of_id else None,
        "rejection_reason": entity.rejection_reason,
        "boq_assignment": entity.boq_assignment,
        "verified_at": _iso(entity.verified_at),
    }


def item_snapshot(item: BOQItem) -> dict:
    return {
        "id": str(item.id),
        "section_id": str(item.section_id),
        "code": item.code,
        "description": item.description,
        "unit": item.unit,
        "rate": _decimal_str(item.rate),
        "quantity_adjustment": _decimal_str(item.quantity_adjustment),
        "adjustment_reason": item.adjustment_reason,
        "override_quantity": _decimal_str(item.override_quantity),
        "override_reason": item.override_reason,
        "verified_at": _iso(item.verified_at),
        "verified_quantity": _decimal_str(item.verified_quantity),
        "sort_order": item.sort_order,
        "origin": item.origin,
        "group_key": item.group_key,
        "description_source": item.description_source,
        "flags": list(item.flags or []),
        # Day 5 typed quantity fields (absent in older snapshots).
        "quantity_type": item.quantity_type,
        "manual_quantity": _decimal_str(item.manual_quantity),
        "manual_source": item.manual_source,
        "row_kind": item.row_kind,
        "excluded": item.excluded,
        "spec": item.spec or {},
        "rounding": item.rounding or {},
        "measurement_ids": sorted(str(v) for v in item.measurements.values_list("id", flat=True)) if item.pk else [],
    }


def section_snapshot(section: BOQSection) -> dict:
    return {
        "id": str(section.id),
        "project_id": str(section.project_id),
        "code": section.code,
        "title": section.title,
        "sort_order": section.sort_order,
        "generated_category": section.generated_category,
    }


def record(
    project: Project,
    action: str,
    *,
    entity_before: dict | None = None,
    entity_after: dict | None = None,
    item_before: dict | None = None,
    item_after: dict | None = None,
    section_before: dict | None = None,
    section_after: dict | None = None,
    group_id: uuid.UUID | str | None = None,
) -> HistoryEntry:
    """Record a reversible change and discard any abandoned redo branch.

    ``group_id`` defaults to the enclosing :func:`group` block, if any.
    """
    entity_id = (entity_before or entity_after or {}).get("id")
    item_id = (item_before or item_after or {}).get("id")
    project.history.filter(undone=True).delete()
    return HistoryEntry.objects.create(
        project=project,
        action=action,
        entity_id=entity_id,
        entity_before=entity_before,
        entity_after=entity_after,
        item_id=item_id,
        item_before=item_before,
        item_after=item_after,
        section_before=section_before,
        section_after=section_after,
        group_id=group_id if group_id is not None else _current_group.get(),
    )


# ---------------------------------------------------------------------------
# Applying snapshots
# ---------------------------------------------------------------------------
def _related_id_or_none(model, value):
    """Keep an optional reference only while its row still exists."""
    if not value:
        return None
    return value if model.objects.filter(id=value).exists() else None


def _apply_entity(snapshot: dict) -> None:
    sheet = Sheet.objects.filter(id=snapshot["sheet_id"]).first()
    entity_type = EntityType.objects.filter(id=snapshot["entity_type_id"]).first()
    if sheet is None or entity_type is None:
        raise UndoUnavailable("The sheet or classification for this change no longer exists.")
    boq_item_id = snapshot.get("boq_item_id")
    if boq_item_id and not BOQItem.objects.filter(id=boq_item_id).exists():
        raise UndoUnavailable("The bill row for this change no longer exists.")
    # Resolved lazily so core never imports the analysis app.
    run_model = Entity._meta.get_field("analysis_run").related_model
    Entity.objects.update_or_create(
        id=snapshot["id"],
        defaults={
            "sheet": sheet,
            "entity_type": entity_type,
            "label": snapshot.get("label", ""),
            "x": snapshot.get("x"),
            "y": snapshot.get("y"),
            "points": snapshot.get("points") or [],
            "bbox": snapshot.get("bbox") or [],
            "notes": snapshot.get("notes", ""),
            "source": snapshot.get("source", Entity.Source.MANUAL),
            "verification": snapshot.get("verification", Entity.Verification.UNVERIFIED),
            "confidence": snapshot.get("confidence"),
            "boq_item_id": boq_item_id,
            "tag": snapshot.get("tag", ""),
            "subtype": snapshot.get("subtype", ""),
            "attributes": snapshot.get("attributes") or {},
            "evidence": snapshot.get("evidence") or {},
            "latest_evidence": snapshot.get("latest_evidence") or {},
            "conflict_resolution": snapshot.get("conflict_resolution") or {},
            "detection_key": snapshot.get("detection_key", ""),
            "analysis_run_id": _related_id_or_none(run_model, snapshot.get("analysis_run_id")),
            "duplicate_of_id": _related_id_or_none(Entity, snapshot.get("duplicate_of_id")),
            "rejection_reason": snapshot.get("rejection_reason", ""),
            "boq_assignment": snapshot.get("boq_assignment", ""),
            "verified_at": _parse_dt(snapshot.get("verified_at")),
        },
    )


def _optional_decimal(snapshot: dict, key: str) -> Decimal | None:
    value = snapshot.get(key)
    return Decimal(value) if value is not None else None


def _apply_item(snapshot: dict, *, allow_create: bool) -> None:
    item = BOQItem.objects.filter(id=snapshot["id"]).first()
    if item is None:
        if not allow_create:
            raise UndoUnavailable("The bill row for this change no longer exists.")
        if not BOQSection.objects.filter(id=snapshot.get("section_id")).exists():
            raise UndoUnavailable("The bill section for this change no longer exists.")
        item = BOQItem(id=snapshot["id"], section_id=snapshot["section_id"])
    elif snapshot.get("section_id") and str(item.section_id) != str(snapshot["section_id"]):
        if not BOQSection.objects.filter(id=snapshot["section_id"]).exists():
            raise UndoUnavailable("The bill section for this change no longer exists.")
        item.section_id = snapshot["section_id"]
    item.code = snapshot.get("code", item.code)
    item.description = snapshot.get("description", item.description)
    item.unit = snapshot.get("unit", item.unit)
    item.rate = _optional_decimal(snapshot, "rate")
    item.quantity_adjustment = Decimal(snapshot.get("quantity_adjustment") or "0")
    item.adjustment_reason = snapshot.get("adjustment_reason", "")
    item.override_quantity = _optional_decimal(snapshot, "override_quantity")
    item.override_reason = snapshot.get("override_reason", "")
    item.verified_quantity = _optional_decimal(snapshot, "verified_quantity")
    item.verified_at = _parse_dt(snapshot.get("verified_at"))
    item.sort_order = snapshot.get("sort_order", item.sort_order)
    item.origin = snapshot.get("origin", item.origin)
    item.group_key = snapshot.get("group_key", item.group_key)
    item.description_source = snapshot.get("description_source", item.description_source)
    item.flags = list(snapshot.get("flags", item.flags) or [])
    if "quantity_type" in snapshot:
        item.quantity_type = snapshot.get("quantity_type") or BOQItem.QuantityType.COUNT
        item.manual_quantity = _optional_decimal(snapshot, "manual_quantity")
        item.manual_source = snapshot.get("manual_source", "")
        item.row_kind = snapshot.get("row_kind") or BOQItem.RowKind.ITEM
        item.excluded = bool(snapshot.get("excluded", False))
        item.spec = snapshot.get("spec") or {}
        item.rounding = snapshot.get("rounding") or {}
    item.save()
    if "measurement_ids" in snapshot:
        from core.models import Measurement

        ids = list(snapshot.get("measurement_ids") or [])
        Measurement.objects.filter(id__in=ids).update(boq_item=item)
        Measurement.objects.filter(boq_item=item).exclude(id__in=ids).update(boq_item=None)


def _apply_section(snapshot: dict, *, allow_create: bool) -> None:
    section = BOQSection.objects.filter(id=snapshot["id"]).first()
    if section is None:
        if not allow_create:
            raise UndoUnavailable("The bill section for this change no longer exists.")
        if not Project.objects.filter(id=snapshot.get("project_id")).exists():
            raise UndoUnavailable("The project for this change no longer exists.")
        section = BOQSection(id=snapshot["id"], project_id=snapshot["project_id"])
    section.code = snapshot.get("code", section.code)
    section.title = snapshot.get("title", section.title)
    section.sort_order = snapshot.get("sort_order", section.sort_order)
    section.generated_category = snapshot.get("generated_category", section.generated_category)
    section.save()


def _apply_entry(entry: HistoryEntry, *, forward: bool) -> set[str]:
    """Apply one entry's ``after`` (forward) or ``before`` state.

    Upserts run parent first (section, item, entity); deletions run child
    first (entity, item, section). Returns bill row ids whose counts moved.
    """
    def pick(before, after):
        return (after, before) if forward else (before, after)

    section_target, section_other = pick(entry.section_before, entry.section_after)
    item_target, item_other = pick(entry.item_before, entry.item_after)
    entity_target, entity_other = pick(entry.entity_before, entry.entity_after)

    if section_target is not None:
        _apply_section(section_target, allow_create=section_other is None)
    if item_target is not None:
        _apply_item(item_target, allow_create=item_other is None)
    if entity_target is not None:
        _apply_entity(entity_target)

    if entity_target is None and entity_other is not None:
        Entity.objects.filter(id=entity_other["id"]).delete()
    if item_target is None and item_other is not None:
        BOQItem.objects.filter(id=item_other["id"]).delete()
    if section_target is None and section_other is not None:
        BOQSection.objects.filter(id=section_other["id"]).delete()

    ids: set[str] = set()
    if entry.item_id:
        ids.add(str(entry.item_id))
    for snapshot in (entry.entity_before, entry.entity_after):
        if snapshot and snapshot.get("boq_item_id"):
            ids.add(str(snapshot["boq_item_id"]))
    return ids


def _assert_affected_non_negative(item_ids) -> None:
    from core.services import boq as boq_service

    reasons = boq_service.negative_quantity_conflicts(item_ids)
    if reasons:
        raise UndoUnavailable(
            "Undo/redo refused because it would leave a negative bill quantity. " + " ".join(reasons)
        )


def invalidate_items(item_ids) -> None:
    """Clear verification on bill rows whose effective count has moved."""
    for item in BOQItem.objects.filter(id__in=list(item_ids)):
        item.invalidate_verification()


def _group_entries(project: Project, entry: HistoryEntry, *, undone: bool) -> list[HistoryEntry]:
    if entry.group_id is None:
        return [entry]
    return list(
        project.history.select_for_update().filter(group_id=entry.group_id, undone=undone)
    )


@transaction.atomic
def undo(project: Project) -> HistoryEntry | None:
    """Undo the whole group of the newest live entry. Returns that entry."""
    entry = (
        project.history.select_for_update()
        .filter(undone=False)
        .order_by("-id")
        .first()
    )
    if entry is None:
        return None
    entries = sorted(_group_entries(project, entry, undone=False), key=lambda e: e.id, reverse=True)
    affected: set[str] = set()
    for item in entries:
        affected |= _apply_entry(item, forward=False)
    _assert_affected_non_negative(affected)
    invalidate_items(affected)
    now = timezone.now()
    project.history.filter(id__in=[e.id for e in entries]).update(undone=True, undone_at=now)
    entry.undone = True
    entry.undone_at = now
    return entry


@transaction.atomic
def redo(project: Project) -> HistoryEntry | None:
    """Redo the most recently undone group. Returns its newest entry."""
    entry = (
        project.history.select_for_update()
        .filter(undone=True)
        .order_by("-undone_at", "-id")
        .first()
    )
    if entry is None:
        return None
    entries = sorted(_group_entries(project, entry, undone=True), key=lambda e: e.id)
    affected: set[str] = set()
    for item in entries:
        affected |= _apply_entry(item, forward=True)
    _assert_affected_non_negative(affected)
    invalidate_items(affected)
    project.history.filter(id__in=[e.id for e in entries]).update(undone=False, undone_at=None)
    entry.undone = False
    entry.undone_at = None
    return entry


def status(project: Project) -> dict:
    return {
        "undo_available": project.history.filter(undone=False).exists(),
        "redo_available": project.history.filter(undone=True).exists(),
        "last_action": (
            project.history.order_by("-id").values_list("action", flat=True).first()
        ),
    }


# ---------------------------------------------------------------------------
# Discarding stale snapshots
# ---------------------------------------------------------------------------
def _delete_with_groups(project: Project, entry_ids: list[int]) -> int:
    """Delete entries and every other entry of their groups (no half undo)."""
    if not entry_ids:
        return 0
    group_ids = set(
        project.history.filter(id__in=entry_ids, group_id__isnull=False).values_list("group_id", flat=True)
    )
    stale = set(entry_ids)
    if group_ids:
        stale |= set(project.history.filter(group_id__in=group_ids).values_list("id", flat=True))
    return project.history.filter(id__in=stale).delete()[0]


def discard_for_entities(project: Project, entity_ids: list[str]) -> int:
    """Drop snapshots that refer to occurrences that no longer exist."""
    ids = {str(entity_id) for entity_id in entity_ids}
    if not ids:
        return 0
    entry_ids = list(project.history.filter(entity_id__in=ids).values_list("id", flat=True))
    return _delete_with_groups(project, entry_ids)


def discard_for_items(project: Project, item_ids: list[str]) -> int:
    """Drop snapshots that mention a deleted bill row (or section) anywhere."""
    ids = {str(item_id) for item_id in item_ids}
    if not ids:
        return 0
    stale: list[int] = []
    for entry in project.history.all().only(
        "id",
        "item_id",
        "item_before",
        "item_after",
        "entity_before",
        "entity_after",
        "section_before",
        "section_after",
    ):
        if entry.item_id and str(entry.item_id) in ids:
            stale.append(entry.id)
            continue
        blobs = (
            entry.entity_before,
            entry.entity_after,
            entry.item_before,
            entry.item_after,
            entry.section_before,
            entry.section_after,
        )
        for blob in blobs:
            if blob and any(str(value) in ids for value in _walk_values(blob)):
                stale.append(entry.id)
                break
    return _delete_with_groups(project, stale)


def discard_for_sections(project: Project, section_ids: list[str]) -> int:
    """Drop snapshots that mention a deleted section anywhere in their state."""
    return discard_for_items(project, section_ids)


def _walk_values(blob):
    if isinstance(blob, dict):
        for value in blob.values():
            yield from _walk_values(value)
    elif isinstance(blob, (list, tuple)):
        for value in blob:
            yield from _walk_values(value)
    elif blob is not None:
        yield str(blob)
