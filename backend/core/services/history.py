"""Snapshot-based undo and redo for drawing and bill edits.

Each mutating service writes one HistoryEntry holding the affected entity
and/or bill-row state before and after the change. Undo replays the "before"
snapshot; redo replays the "after" snapshot. The stack is per project, and any
new edit clears the redo branch.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core.models import BOQItem, Entity, EntityType, HistoryEntry, Project, Sheet


class UndoUnavailable(Exception):
    """Raised when a snapshot refers to rows that no longer exist."""


def _decimal_str(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def entity_snapshot(entity: Entity) -> dict:
    return {
        "id": str(entity.id),
        "sheet_id": str(entity.sheet_id),
        "entity_type_id": str(entity.entity_type_id),
        "label": entity.label,
        "x": entity.x,
        "y": entity.y,
        "points": entity.points or [],
        "notes": entity.notes,
        "source": entity.source,
        "verification": entity.verification,
        "confidence": entity.confidence,
        "boq_item_id": str(entity.boq_item_id) if entity.boq_item_id else None,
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
        "verified_at": item.verified_at.isoformat() if item.verified_at else None,
        "verified_quantity": _decimal_str(item.verified_quantity),
        "sort_order": item.sort_order,
    }


def record(
    project: Project,
    action: str,
    *,
    entity_before: dict | None = None,
    entity_after: dict | None = None,
    item_before: dict | None = None,
    item_after: dict | None = None,
) -> HistoryEntry:
    """Record a reversible change and discard any abandoned redo branch."""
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
    )


def _apply_entity(snapshot: dict | None) -> None:
    if snapshot is None:
        return
    sheet = Sheet.objects.filter(id=snapshot["sheet_id"]).first()
    entity_type = EntityType.objects.filter(id=snapshot["entity_type_id"]).first()
    if sheet is None or entity_type is None:
        raise UndoUnavailable("The sheet or classification for this change no longer exists.")
    Entity.objects.update_or_create(
        id=snapshot["id"],
        defaults={
            "sheet": sheet,
            "entity_type": entity_type,
            "label": snapshot.get("label", ""),
            "x": snapshot.get("x"),
            "y": snapshot.get("y"),
            "points": snapshot.get("points") or [],
            "notes": snapshot.get("notes", ""),
            "source": snapshot.get("source", Entity.Source.MANUAL),
            "verification": snapshot.get("verification", Entity.Verification.UNVERIFIED),
            "confidence": snapshot.get("confidence"),
            "boq_item_id": snapshot.get("boq_item_id"),
        },
    )


def _apply_item(snapshot: dict | None) -> None:
    if snapshot is None:
        return
    item = BOQItem.objects.filter(id=snapshot["id"]).first()
    if item is None:
        raise UndoUnavailable("The bill row for this change no longer exists.")
    verified_at = snapshot.get("verified_at")
    item.code = snapshot.get("code", item.code)
    item.description = snapshot.get("description", item.description)
    item.unit = snapshot.get("unit", item.unit)
    item.rate = Decimal(snapshot["rate"]) if snapshot.get("rate") is not None else None
    item.quantity_adjustment = Decimal(snapshot.get("quantity_adjustment") or "0")
    item.adjustment_reason = snapshot.get("adjustment_reason", "")
    item.override_quantity = (
        Decimal(snapshot["override_quantity"])
        if snapshot.get("override_quantity") is not None
        else None
    )
    item.override_reason = snapshot.get("override_reason", "")
    item.verified_quantity = (
        Decimal(snapshot["verified_quantity"])
        if snapshot.get("verified_quantity") is not None
        else None
    )
    item.verified_at = datetime.fromisoformat(verified_at) if verified_at else None
    item.sort_order = snapshot.get("sort_order", item.sort_order)
    item.save()


def _affected_item_ids(entry: HistoryEntry) -> set[str]:
    ids: set[str] = set()
    for snapshot in (entry.entity_before, entry.entity_after):
        if snapshot and snapshot.get("boq_item_id"):
            ids.add(str(snapshot["boq_item_id"]))
    return ids


def invalidate_items(item_ids) -> None:
    """Clear verification on bill rows whose effective count has moved."""
    for item in BOQItem.objects.filter(id__in=list(item_ids)):
        item.invalidate_verification()


@transaction.atomic
def undo(project: Project) -> HistoryEntry | None:
    entry = (
        project.history.select_for_update()
        .filter(undone=False)
        .order_by("-id")
        .first()
    )
    if entry is None:
        return None
    _apply_entity(entry.entity_before)
    if entry.entity_id and entry.entity_before is None:
        Entity.objects.filter(id=entry.entity_id).delete()
    _apply_item(entry.item_before)
    invalidate_items(_affected_item_ids(entry))
    entry.undone = True
    entry.undone_at = timezone.now()
    entry.save(update_fields=["undone", "undone_at"])
    return entry


@transaction.atomic
def redo(project: Project) -> HistoryEntry | None:
    entry = (
        project.history.select_for_update()
        .filter(undone=True)
        .order_by("-undone_at", "-id")
        .first()
    )
    if entry is None:
        return None
    _apply_entity(entry.entity_after)
    if entry.entity_id and entry.entity_after is None:
        Entity.objects.filter(id=entry.entity_id).delete()
    _apply_item(entry.item_after)
    invalidate_items(_affected_item_ids(entry))
    entry.undone = False
    entry.undone_at = None
    entry.save(update_fields=["undone", "undone_at"])
    return entry


def status(project: Project) -> dict:
    return {
        "undo_available": project.history.filter(undone=False).exists(),
        "redo_available": project.history.filter(undone=True).exists(),
        "last_action": (
            project.history.order_by("-id").values_list("action", flat=True).first()
        ),
    }


def discard_for_entities(project: Project, entity_ids: list[str]) -> int:
    """Drop snapshots that refer to occurrences that no longer exist."""
    ids = {str(entity_id) for entity_id in entity_ids}
    if not ids:
        return 0
    return project.history.filter(entity_id__in=ids).delete()[0]


def discard_for_items(project: Project, item_ids: list[str]) -> int:
    """Drop snapshots that mention a deleted bill row anywhere in their state."""
    ids = {str(item_id) for item_id in item_ids}
    if not ids:
        return 0
    stale: list[int] = []
    for entry in project.history.all().only(
        "id", "item_id", "item_before", "item_after", "entity_before", "entity_after"
    ):
        if entry.item_id and str(entry.item_id) in ids:
            stale.append(entry.id)
            continue
        blobs = (entry.entity_before, entry.entity_after, entry.item_before, entry.item_after)
        for blob in blobs:
            if blob and any(str(value) in ids for value in _walk_values(blob)):
                stale.append(entry.id)
                break
    if not stale:
        return 0
    return project.history.filter(id__in=stale).delete()[0]


def _walk_values(blob):
    if isinstance(blob, dict):
        for value in blob.values():
            yield from _walk_values(value)
    elif isinstance(blob, (list, tuple)):
        for value in blob:
            yield from _walk_values(value)
    elif blob is not None:
        yield str(blob)
