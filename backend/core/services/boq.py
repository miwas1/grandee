"""Bill of quantities: derivation, totals, adjustments and traceable links."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from core.models import BOQItem, BOQSection, Entity, Project, QuantityAdjustment
from core.services import history


class LinkConflict(Exception):
    """An occurrence is already linked to a different bill row."""


class InvalidBillValue(Exception):
    """A caller supplied an unusable quantity, rate or reason."""


def money_str(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


def quantity_str(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.3f}"


def parse_decimal(raw, field: str) -> Decimal | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = raw.strip().replace(",", "")
        if raw == "":
            return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise InvalidBillValue(f"{field} must be a number.")


def adjustment_payload(adj: QuantityAdjustment) -> dict:
    return {
        "id": str(adj.id),
        "kind": adj.kind,
        "previous_value": quantity_str(adj.previous_value),
        "new_value": quantity_str(adj.new_value),
        "reason": adj.reason,
        "created_at": adj.created_at.isoformat(),
    }


def item_payload(item: BOQItem) -> dict:
    return {
        "id": str(item.id),
        "section_id": str(item.section_id),
        "code": item.code,
        "description": item.description,
        "unit": item.unit,
        "rate": money_str(item.rate),
        "quantity_adjustment": quantity_str(item.quantity_adjustment),
        "adjustment_reason": item.adjustment_reason,
        "override_quantity": quantity_str(item.override_quantity),
        "override_reason": item.override_reason,
        "derived_quantity": quantity_str(item.derived_quantity),
        "effective_quantity": quantity_str(item.effective_quantity),
        "amount": money_str(item.amount),
        "linked_count": item.linked_count,
        "verification_state": item.verification_state,
        "verified_at": item.verified_at.isoformat() if item.verified_at else None,
        "verified_quantity": quantity_str(item.verified_quantity),
        "sort_order": item.sort_order,
        "adjustments": [adjustment_payload(a) for a in item.adjustments.all()],
        "updated_at": item.updated_at.isoformat(),
    }


def section_payload(section: BOQSection) -> dict:
    items = list(section.items.all())
    amounts = [item.amount for item in items]
    subtotal = sum((a for a in amounts if a is not None), Decimal("0"))
    return {
        "id": str(section.id),
        "code": section.code,
        "title": section.title,
        "sort_order": section.sort_order,
        "items": [item_payload(item) for item in items],
        "subtotal": money_str(subtotal),
        "incomplete": any(a is None for a in amounts),
    }


def project_boq(project: Project) -> dict:
    sections = (
        project.sections.prefetch_related("items__adjustments", "items__entities")
        .order_by("sort_order", "created_at")
        .all()
    )
    payloads = [section_payload(section) for section in sections]
    total = sum(
        (Decimal(section["subtotal"]) for section in payloads), Decimal("0")
    )
    item_count = sum(len(section["items"]) for section in payloads)
    return {
        "sections": payloads,
        "total": money_str(total),
        "item_count": item_count,
        "incomplete": any(section["incomplete"] for section in payloads),
        "currency": project.currency,
    }


def _record_item_change(item: BOQItem, action: str, before: dict) -> None:
    history.record(
        item.section.project,
        action,
        item_before=before,
        item_after=history.item_snapshot(item),
    )


@transaction.atomic
def update_item(
    item: BOQItem,
    *,
    code: str | None = None,
    description: str | None = None,
    unit: str | None = None,
    rate=...,
    sort_order: int | None = None,
    quantity_adjustment=...,
    adjustment_reason: str | None = None,
    override_quantity=...,
    override_reason: str | None = None,
    reason: str | None = None,
) -> BOQItem:
    """Update editable bill fields, recording an undoable snapshot.

    A changed adjustment or override also writes an audit row and invalidates
    any prior verification.
    """
    before = history.item_snapshot(item)
    changed = False
    quantity_changed = False

    if code is not None:
        item.code = code
        changed = True
    if description is not None:
        item.description = description
        changed = True
    if unit is not None:
        item.unit = unit
        changed = True
    if sort_order is not None:
        item.sort_order = sort_order
        changed = True
    if rate is not ...:
        parsed_rate = parse_decimal(rate, "Rate")
        if parsed_rate is not None and parsed_rate < 0:
            raise InvalidBillValue("Rate cannot be negative.")
        item.rate = parsed_rate
        changed = True

    if adjustment_reason is not None:
        item.adjustment_reason = adjustment_reason.strip()
        changed = True
    if quantity_adjustment is not ...:
        new_adjustment = parse_decimal(quantity_adjustment, "Quantity adjustment") or Decimal("0")
        if new_adjustment != item.quantity_adjustment:
            QuantityAdjustment.objects.create(
                item=item,
                kind=QuantityAdjustment.Kind.ADJUSTMENT,
                previous_value=item.quantity_adjustment,
                new_value=new_adjustment,
                reason=(reason or item.adjustment_reason or "").strip(),
            )
            item.quantity_adjustment = new_adjustment
            changed = True
            quantity_changed = True

    if override_reason is not None:
        item.override_reason = override_reason.strip()
        changed = True
    if override_quantity is not ...:
        new_override = parse_decimal(override_quantity, "Override quantity")
        if new_override is not None and new_override < 0:
            raise InvalidBillValue("Override quantity cannot be negative.")
        if new_override != item.override_quantity:
            effective_reason = (reason or item.override_reason or "").strip()
            if new_override is not None and not effective_reason:
                raise InvalidBillValue(
                    "A reason is required when overriding a quantity."
                )
            QuantityAdjustment.objects.create(
                item=item,
                kind=QuantityAdjustment.Kind.OVERRIDE,
                previous_value=item.override_quantity,
                new_value=new_override,
                reason=effective_reason,
            )
            item.override_quantity = new_override
            if new_override is None:
                item.override_reason = ""
            else:
                item.override_reason = effective_reason
            changed = True
            quantity_changed = True

    if not changed:
        return item
    item.save()
    if quantity_changed:
        item.invalidate_verification()
    _record_item_change(item, "bill.update", before)
    return item


def link_entities(item: BOQItem, entity_ids: list[str]) -> tuple[list[Entity], list[Entity]]:
    """Link occurrences to a bill row, rejecting occurrences counted elsewhere."""
    project = item.section.project
    entities = list(
        Entity.objects.select_related("sheet__drawing__project", "boq_item")
        .filter(id__in=entity_ids, sheet__drawing__project=project)
    )
    found = {str(entity.id) for entity in entities}
    missing = [str(eid) for eid in entity_ids if str(eid) not in found]
    if missing:
        raise InvalidBillValue(f"Unknown occurrence(s) for this project: {', '.join(missing)}")

    conflicts = [
        entity.reference
        for entity in entities
        if entity.boq_item_id and entity.boq_item_id != item.id
    ]
    if conflicts:
        raise LinkConflict(
            "Already linked to another bill row: " + ", ".join(conflicts)
        )

    to_link = [entity for entity in entities if entity.boq_item_id != item.id]
    linked: list[Entity] = []
    with transaction.atomic():
        for entity in to_link:
            before = history.entity_snapshot(entity)
            entity.boq_item = item
            entity.save(update_fields=["boq_item", "updated_at"])
            history.record(
                project,
                "bill.link",
                entity_before=before,
                entity_after=history.entity_snapshot(entity),
            )
            linked.append(entity)
        if linked:
            item.invalidate_verification()
    return linked, entities


def unlink_entities(item: BOQItem, entity_ids: list[str]) -> list[Entity]:
    project = item.section.project
    entities = list(Entity.objects.filter(id__in=entity_ids, boq_item=item))
    with transaction.atomic():
        for entity in entities:
            before = history.entity_snapshot(entity)
            entity.boq_item = None
            entity.save(update_fields=["boq_item", "updated_at"])
            history.record(
                project,
                "bill.unlink",
                entity_before=before,
                entity_after=history.entity_snapshot(entity),
            )
        if entities:
            item.invalidate_verification()
    return entities


def verify_item(item: BOQItem) -> BOQItem:
    item.verify()
    return item


def item_summary(item: BOQItem) -> dict:
    """Sheet-by-sheet breakdown used by the bill selection panel."""
    entities = (
        item.entities.select_related("sheet__drawing", "entity_type")
        .order_by("sheet__drawing__created_at", "sheet__page_number", "created_at")
    )
    counts: dict[str, dict] = {}
    for entity in entities:
        sheet = entity.sheet
        key = str(sheet.id)
        entry = counts.setdefault(
            key,
            {
                "sheet_id": key,
                "sheet_number": sheet.sheet_number,
                "sheet_label": sheet.display_name,
                "sheet_title": sheet.title,
                "revision": sheet.revision,
                "drawing_id": str(sheet.drawing_id),
                "drawing_title": sheet.drawing.title or sheet.drawing.original_filename,
                "page_number": sheet.page_number,
                "count": 0,
                "entity_ids": [],
            },
        )
        entry["count"] += 1
        entry["entity_ids"].append(str(entity.id))
    return {
        "item_id": str(item.id),
        "linked_count": item.linked_count,
        "derived_quantity": quantity_str(item.derived_quantity),
        "effective_quantity": quantity_str(item.effective_quantity),
        "override_quantity": quantity_str(item.override_quantity),
        "sheets": list(counts.values()),
        "last_updated": timezone.now().isoformat(),
    }
