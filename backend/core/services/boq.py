"""Bill of quantities: derivation, totals, adjustments and traceable links."""
from __future__ import annotations

import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.utils import timezone

from core.models import (
    BOQItem,
    BOQSection,
    Entity,
    MONEY,
    Project,
    QUANTITY,
    QuantityAdjustment,
    counted_entities_q,
)
from core.services import history


class LinkConflict(Exception):
    """An occurrence is already linked to a different bill row."""


class InvalidBillValue(Exception):
    """A caller supplied an unusable quantity, rate or reason."""


class BillIntegrityConflict(Exception):
    """An operation would leave the bill in an invalid state (409)."""


def money_str(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


def quantity_str(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.3f}"


# Field limits mirror the model: DecimalField(max_digits=16, decimal_places=...).
MAX_DIGITS = 16
MONEY_PLACES = 2
QUANTITY_PLACES = 3


def parse_decimal(
    raw,
    field: str,
    *,
    places: int = QUANTITY_PLACES,
    allow_negative: bool = True,
) -> Decimal | None:
    """Parse user input into a finite Decimal that fits the database column.

    Rejects NaN/Infinity, values with more decimal places than the column
    stores (rather than silently rounding), values too large for the column and,
    optionally, negatives. Negative zero is normalised to zero.
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise InvalidBillValue(f"{field} must be a number.")
    if isinstance(raw, str):
        raw = raw.strip().replace(",", "")
        if raw == "":
            return None
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise InvalidBillValue(f"{field} must be a number.")
    if not value.is_finite():
        raise InvalidBillValue(f"{field} must be a finite number.")
    if value.is_zero():
        value = Decimal("0")
    exponent = value.normalize().as_tuple().exponent
    if isinstance(exponent, int) and -exponent > places:
        raise InvalidBillValue(f"{field} can have at most {places} decimal places.")
    if abs(value) >= Decimal(10) ** (MAX_DIGITS - places):
        raise InvalidBillValue(f"{field} is too large.")
    if not allow_negative and value < 0:
        raise InvalidBillValue(f"{field} cannot be negative.")
    return value


def parse_rate(raw) -> Decimal | None:
    return parse_decimal(raw, "Rate", places=MONEY_PLACES, allow_negative=False)


def parse_adjustment(raw) -> Decimal:
    return parse_decimal(raw, "Quantity adjustment") or Decimal("0")


def parse_override(raw) -> Decimal | None:
    return parse_decimal(raw, "Override quantity", allow_negative=False)


def negative_quantity_conflicts(item_ids) -> list[str]:
    """Explain bill rows whose derived quantity would be negative.

    Uses :attr:`BOQItem.raw_derived_quantity` so the defensive clamp in
    ``derived_quantity`` cannot hide an inconsistent adjustment.
    """
    ids = [value for value in item_ids if value]
    if not ids:
        return []
    reasons: list[str] = []
    for item in annotated_items(BOQItem.objects.filter(id__in=ids)).order_by(
        "section__sort_order", "sort_order", "code", "id"
    ):
        raw = item.raw_derived_quantity
        if raw < 0:
            label = item.code or str(item.id)[:8]
            reasons.append(
                f"Bill row {label} would have a negative quantity ({raw.normalize()}: "
                + (
                    f"{item.linked_count} counted occurrence(s)"
                    if item.quantity_type == BOQItem.QuantityType.COUNT
                    else f"{(raw - item.quantity_adjustment).normalize()} {item.unit} measured"
                )
                + f" with an adjustment of {item.quantity_adjustment}). Reduce the negative adjustment first."
            )
    return reasons


def assert_items_non_negative(item_ids, exc_factory=InvalidBillValue) -> None:
    reasons = negative_quantity_conflicts(item_ids)
    if reasons:
        raise exc_factory(" ".join(reasons))


def invalidate_items(item_ids, *, force: bool = False) -> list[str]:
    """Invalidate verification on affected rows; returns rows actually cleared."""
    cleared: list[str] = []
    for item in annotated_items(BOQItem.objects.filter(id__in=[v for v in item_ids if v])):
        if force and item.verified_at is not None:
            item.verified_at = None
            item.verified_quantity = None
            item.save(update_fields=["verified_at", "verified_quantity", "updated_at"])
            cleared.append(str(item.id))
        elif item.invalidate_verification():
            cleared.append(str(item.id))
    return cleared


def adjustment_payload(adj: QuantityAdjustment) -> dict:
    return {
        "id": str(adj.id),
        "kind": adj.kind,
        "previous_value": quantity_str(adj.previous_value),
        "new_value": quantity_str(adj.new_value),
        "reason": adj.reason,
        "created_at": adj.created_at.isoformat(),
    }


_VERIFIED = Entity.Verification.VERIFIED
_UNVERIFIED = Entity.Verification.UNVERIFIED
_REJECTED = Entity.Verification.REJECTED


def count_annotations(prefix: str = "entities") -> dict:
    """Filtered counts for annotating a BOQItem queryset in one query.

    ``linked_total`` counts eligible occurrences under
    :func:`counted_entities_q`; confirmed/pending split that same eligible set
    by verification. Rejected links are listed separately as evidence.
    """
    counted = counted_entities_q(f"{prefix}__")
    excluded = ~Q(**{f"{prefix}__verification": _REJECTED}) & ~counted
    return {
        "linked_total": Count(prefix, filter=counted),
        "confirmed_total": Count(
            prefix, filter=counted & Q(**{f"{prefix}__verification": _VERIFIED})
        ),
        "pending_total": Count(
            prefix, filter=counted & Q(**{f"{prefix}__verification": _UNVERIFIED})
        ),
        "rejected_total": Count(prefix, filter=Q(**{f"{prefix}__verification": _REJECTED})),
        "excluded_total": Count(prefix, filter=excluded),
    }


def annotated_items(queryset=None):
    """BOQItem queryset annotated with linked/confirmed/pending/rejected counts."""
    queryset = BOQItem.objects.all() if queryset is None else queryset
    return queryset.annotate(**count_annotations())


def verification_counts(item: BOQItem) -> dict[str, int]:
    """Confirmed, pending and rejected link counts (annotated or one query)."""
    data = item.__dict__
    if all(key in data for key in ("confirmed_total", "pending_total", "rejected_total")):
        return {
            "confirmed": data["confirmed_total"],
            "pending": data["pending_total"],
            "rejected": data["rejected_total"],
        }
    counted = counted_entities_q("")
    totals = item.entities.aggregate(
        confirmed=Count("id", filter=counted & Q(verification=_VERIFIED)),
        pending=Count("id", filter=counted & Q(verification=_UNVERIFIED)),
        rejected=Count("id", filter=Q(verification=_REJECTED)),
    )
    return {key: totals[key] or 0 for key in ("confirmed", "pending", "rejected")}


def item_payload(item: BOQItem) -> dict:
    counts = verification_counts(item)
    excluded_count = item.__dict__.get("excluded_total")
    if excluded_count is None:
        excluded_count = item.entities.filter(
            ~Q(verification=_REJECTED) & ~counted_entities_q("")
        ).count()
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
        "origin": item.origin,
        "group_key": item.group_key,
        "description_source": item.description_source,
        "flags": list(item.flags or []),
        "confirmed_count": counts["confirmed"],
        "pending_count": counts["pending"],
        "rejected_count": counts["rejected"],
        "excluded_count": excluded_count,
        **typed_fields(item, counts),
    }


def typed_fields(item: BOQItem, counts: dict | None = None) -> dict:
    """Day 5 typed-quantity fields (count rows report the legacy path)."""
    from core.measurement.units import display_unit

    measured = item.contributing_measurements() if item.is_measured else []
    statuses: dict[str, int] = {}
    for measurement in measured:
        statuses[measurement.status] = statuses.get(measurement.status, 0) + 1
    pending = sum(1 for m in measured if m.net is None)
    return {
        "quantity_type": item.quantity_type,
        "quantity_path": "measured" if item.is_measured else ("manual" if item.quantity_type == "manual" else "count"),
        "display_unit": display_unit(item.unit),
        "row_kind": item.row_kind,
        "excluded": item.excluded,
        "manual_quantity": quantity_str(item.manual_quantity),
        "manual_source": item.manual_source,
        "spec": item.spec or {},
        "rounding": item.rounding or {},
        "measurement_count": len(measured),
        "measurement_statuses": statuses,
        "pending_measurements": pending,
        "quantity_incomplete": pending > 0 or (item.is_measured and not measured) or not item.quantity_available,
        "quantity_available": item.quantity_available,
        "review_status": review_status(item, counts or {}, measured),
    }


def review_status(item: BOQItem, counts: dict, measured: list) -> str:
    """One of the eight Day 5 review statuses for a bill row."""
    if item.excluded:
        return "excluded"
    if item.row_kind != BOQItem.RowKind.ITEM:
        return "verified"
    if item.is_measured:
        if measured and all(m.status == "superseded" for m in measured):
            return "superseded"
        if not measured or any(m.net is None for m in measured):
            return "pending_measurement"
        if any(m.status == "conflicting_evidence" for m in measured):
            return "conflicting_evidence"
        if item.override_quantity is not None or item.quantity_adjustment != 0:
            return "manually_adjusted"
        if item.verification_state == "verified" and all(m.status == "verified" for m in measured):
            return "verified"
        if any(m.status == "manually_adjusted" for m in measured):
            return "manually_adjusted"
        return "pending_verification"
    if item.quantity_type == BOQItem.QuantityType.MANUAL:
        if item.manual_quantity is None:
            return "pending_measurement"
        return "verified" if item.verification_state == "verified" else "manually_adjusted"
    if "conflicting_specification" in (item.flags or []):
        return "conflicting_evidence"
    if item.override_quantity is not None or item.quantity_adjustment != 0:
        return "manually_adjusted" if item.verification_state != "verified" else "verified"
    if item.verification_state == "verified" and not counts.get("pending"):
        return "verified"
    if item.origin == BOQItem.Origin.GENERATED and counts.get("pending"):
        return "automatically_extracted"
    return "pending_verification"


def section_payload(section: BOQSection) -> dict:
    items = list(section.items.all())
    priced = [item for item in items if item.is_priced_row]
    amounts = [item.amount for item in priced]
    subtotal = sum((a for a in amounts if a is not None), Decimal("0"))
    payloads = [item_payload(item) for item in items]
    return {
        "id": str(section.id),
        "code": section.code,
        "title": section.title,
        "sort_order": section.sort_order,
        "generated_category": section.generated_category,
        "items": payloads,
        "subtotal": money_str(subtotal),
        "incomplete": any(a is None for a in amounts),
        "quantity_incomplete": any(p.get("quantity_incomplete") for p in payloads if p.get("row_kind") == "item" and not p.get("excluded")),
    }


def project_boq(project: Project) -> dict:
    items = (
        annotated_items()
        .prefetch_related("adjustments", "measurements")
        .order_by("sort_order", "created_at")
    )
    sections = project.sections.prefetch_related(Prefetch("items", queryset=items)).order_by(
        "sort_order", "created_at"
    )
    payloads = [section_payload(section) for section in sections]
    _attach_references(payloads)
    total = sum(
        (Decimal(section["subtotal"]) for section in payloads), Decimal("0")
    )
    item_count = sum(len(section["items"]) for section in payloads)
    schedule_discrepancies = {}
    try:
        from core.services import schedules as _schedules

        schedule_discrepancies = _schedules.project_discrepancy_summary(project)
    except Exception:
        schedule_discrepancies = {}
    return {
        "sections": payloads,
        "total": money_str(total),
        "pricing": pricing_summary(payloads),
        "item_count": item_count,
        "incomplete": any(section["incomplete"] for section in payloads),
        "quantity_incomplete": any(section.get("quantity_incomplete") for section in payloads),
        "currency": project.currency,
        "schedule_discrepancies": schedule_discrepancies,
    }


def pricing_summary(section_payloads: list[dict]) -> dict:
    """How complete the pricing is, so a partial sum is never shown as a priced bill.

    A *priceable* row is an item row that is not excluded. A blank rate is
    *missing*; a zero rate is a legitimate price (0.00) and is not missing.
    A row whose quantity is still pending is counted separately: its amount
    is not in the sum even when it has a rate. The sum is a ``Total`` only
    when nothing is missing or pending; otherwise it is a ``Priced subtotal``.
    """
    priceable = [
        item
        for section in section_payloads
        for item in section["items"]
        if item.get("row_kind", "item") == "item" and not item.get("excluded")
    ]
    missing = [item for item in priceable if item["rate"] is None]
    pending = [item for item in priceable if not item.get("quantity_available", True)]
    zero = [item for item in priceable if item["rate"] is not None and Decimal(item["rate"]) == 0]
    complete = not missing and not pending
    return {
        "priceable_count": len(priceable),
        "priced_count": len(priceable) - len(missing),
        "missing_rate_count": len(missing),
        "missing_rate_items": [{"id": item["id"], "code": item["code"]} for item in missing[:50]],
        "zero_rate_count": len(zero),
        "pending_quantity_count": len(pending),
        "priced_item_ids": [item["id"] for item in priceable if item["rate"] is not None],
        "complete": complete,
        "total_label": "Total" if complete else "Priced subtotal",
    }


PRICING_MODES = ("priced", "quantity_only")


def pricing_export_blockers(project: Project, pricing: str) -> list[str]:
    """Reviewed priced issue needs a rate on every priced row (0.00 counts as priced).

    A quantity-only issue (``pricing="quantity_only"``) is allowed with blank
    rates because it is explicitly marked as not priced.
    """
    if pricing == "quantity_only":
        return []
    summary = project_boq(project)["pricing"]
    if not summary["missing_rate_count"]:
        return []
    codes = ", ".join(row["code"] or row["id"][:8] for row in summary["missing_rate_items"][:10])
    more = summary["missing_rate_count"] - min(10, len(summary["missing_rate_items"]))
    return [
        f"{summary['missing_rate_count']} priced row(s) are without a rate ({codes}{f' and {more} more' if more > 0 else ''}). "
        "Enter the rates (0.00 is a valid rate) or issue the bill as quantity-only."
    ]


EMPTY_REFERENCES = {"texts": [], "review": 0, "missing": 0, "generated": 0}


def attach_item_references(payload: dict) -> dict:
    """Attach one row's grid reference summary (display only; never a quantity)."""
    from grids.references import item_summaries  # grids depends on core, not the reverse

    summaries = item_summaries([payload["id"]]) if payload.get("id") else {}
    payload["references"] = summaries.get(payload.get("id"), dict(EMPTY_REFERENCES))
    return payload


def _attach_references(sections: list[dict]) -> None:
    """Add each row's grid reference summary (display only; never a quantity)."""
    from grids.references import item_summaries  # grids depends on core, not the reverse

    ids = [item["id"] for section in sections for item in section["items"]]
    summaries = item_summaries(ids) if ids else {}
    for section in sections:
        for item in section["items"]:
            item["references"] = summaries.get(item["id"], dict(EMPTY_REFERENCES))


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
    """Update editable bill fields, recording one undoable snapshot.

    All input is validated before anything is written. Fields whose value does
    not actually change are ignored, so a no-op save leaves the undo stack and
    audit trail untouched. A changed adjustment or override writes an audit row
    and invalidates any prior verification.
    """
    # ---- validate everything first -------------------------------------
    new_rate = parse_rate(rate) if rate is not ... else ...
    new_adjustment = parse_adjustment(quantity_adjustment) if quantity_adjustment is not ... else ...
    new_override = parse_override(override_quantity) if override_quantity is not ... else ...
    if unit is not None and not unit.strip():
        raise InvalidBillValue("A unit is required (for example No.).")

    adjustment_changes = new_adjustment is not ... and new_adjustment != item.quantity_adjustment
    override_changes = new_override is not ... and new_override != item.override_quantity

    if adjustment_changes:
        if item.quantity_type == BOQItem.QuantityType.COUNT:
            linked = item.linked_count
            if Decimal(linked) + new_adjustment < 0:
                raise InvalidBillValue(
                    f"The adjustment would make the quantity negative ({linked} linked)."
                )
        else:
            base = item.raw_derived_quantity - item.quantity_adjustment
            if base + new_adjustment < 0:
                raise InvalidBillValue(
                    f"The adjustment would make the quantity negative ({base.normalize()} {item.unit} measured)."
                )

    effective_override_reason = ""
    if override_changes and new_override is not None:
        effective_override_reason = (
            (override_reason if override_reason is not None else "") or reason or item.override_reason or ""
        ).strip()
        if not effective_override_reason:
            raise InvalidBillValue("A reason is required when overriding a quantity.")

    # ---- apply --------------------------------------------------------
    before = history.item_snapshot(item)
    if code is not None:
        item.code = code.strip()
    if description is not None:
        item.description = description.strip()
        # Any user edit of the description owns it: regeneration never rewrites it.
        item.description_source = BOQItem.DescriptionSource.USER
    if unit is not None:
        item.unit = unit.strip()
    if sort_order is not None:
        item.sort_order = sort_order
    if new_rate is not ...:
        item.rate = new_rate
    if adjustment_reason is not None:
        item.adjustment_reason = adjustment_reason.strip()

    quantity_changed = False
    if adjustment_changes:
        QuantityAdjustment.objects.create(
            item=item,
            kind=QuantityAdjustment.Kind.ADJUSTMENT,
            previous_value=item.quantity_adjustment,
            new_value=new_adjustment,
            reason=(item.adjustment_reason or reason or "").strip(),
        )
        item.quantity_adjustment = new_adjustment
        quantity_changed = True

    if override_changes:
        QuantityAdjustment.objects.create(
            item=item,
            kind=QuantityAdjustment.Kind.OVERRIDE,
            previous_value=item.override_quantity,
            new_value=new_override,
            reason=effective_override_reason if new_override is not None else (reason or "Override removed").strip(),
        )
        item.override_quantity = new_override
        item.override_reason = effective_override_reason if new_override is not None else ""
        quantity_changed = True
    elif override_reason is not None and item.override_quantity is not None and override_reason.strip():
        item.override_reason = override_reason.strip()

    if override_changes and "override_scope_changed" in (item.flags or []):
        # An explicit override edit is the reviewer's fresh decision.
        item.flags = [flag for flag in item.flags if flag != "override_scope_changed"]

    after = history.item_snapshot(item)
    if after == before:
        return item
    item.save()
    if quantity_changed:
        item.invalidate_verification()
    history.record(
        item.section.project,
        "bill.update",
        item_before=before,
        item_after=history.item_snapshot(item),
    )
    return item


def parse_entity_ids(entity_ids) -> list[str]:
    """Validate and de-duplicate occurrence IDs from a request body."""
    if not isinstance(entity_ids, (list, tuple)):
        raise InvalidBillValue("entity_ids must be a list of occurrence IDs.")
    cleaned: list[str] = []
    for raw in entity_ids:
        try:
            value = str(uuid.UUID(str(raw)))
        except (ValueError, TypeError, AttributeError):
            raise InvalidBillValue(f"{raw!r} is not a valid occurrence ID.")
        if value not in cleaned:
            cleaned.append(value)
    return cleaned


@transaction.atomic
def link_entities(item: BOQItem, entity_ids: list[str]) -> tuple[list[Entity], list[Entity]]:
    """Link occurrences to a bill row, rejecting occurrences counted elsewhere.

    Rows are locked for the duration of the check so two concurrent requests
    cannot both claim the same occurrence (on databases that support it).
    """
    project = item.section.project
    ids = parse_entity_ids(entity_ids)
    entities = list(
        Entity.objects.select_for_update()
        .filter(id__in=ids, sheet__drawing__project=project)
        .order_by("id")
    )
    found = {str(entity.id) for entity in entities}
    missing = [eid for eid in ids if eid not in found]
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
    for entity in to_link:
        before = history.entity_snapshot(entity)
        entity.boq_item = item
        entity.boq_assignment = Entity.BoqAssignment.MANUAL
        entity.save(update_fields=["boq_item", "boq_assignment", "updated_at"])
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


@transaction.atomic
def unlink_entities(item: BOQItem, entity_ids: list[str]) -> list[Entity]:
    project = item.section.project
    entities = list(Entity.objects.filter(id__in=parse_entity_ids(entity_ids), boq_item=item))
    for entity in entities:
        before = history.entity_snapshot(entity)
        entity.boq_item = None
        entity.boq_assignment = Entity.BoqAssignment.NONE
        entity.save(update_fields=["boq_item", "boq_assignment", "updated_at"])
        history.record(
            project,
            "bill.unlink",
            entity_before=before,
            entity_after=history.entity_snapshot(entity),
        )
    if entities:
        assert_items_non_negative([item.id], BillIntegrityConflict)
        item.invalidate_verification()
    return entities


def verify_item(item: BOQItem) -> BOQItem:
    item.verify()
    return item


def _projected_effective(item: BOQItem, entities: list, sheet_id, new_value: bool) -> Decimal:
    """Effective quantity if ``sheet_id`` had counts_toward_quantities=new_value."""
    linked = 0
    for entity in entities:
        if entity.verification == _REJECTED or entity.duplicate_of_id is not None:
            continue
        counts = new_value if entity.sheet_id == sheet_id else entity.sheet.counts_toward_quantities
        if counts:
            linked += 1
    if item.override_quantity is not None:
        return item.override_quantity.quantize(QUANTITY)
    raw = (Decimal(linked) + item.quantity_adjustment).quantize(QUANTITY)
    return max(Decimal("0.000"), raw)


def sheet_scope_preview(sheet, new_value: bool) -> dict:
    """Affected bill rows and their before/after quantities for a scope toggle."""
    from core.models import is_counted_entity

    sheet_entity_items = list(
        Entity.objects.filter(sheet=sheet, boq_item__isnull=False)
        .values_list("boq_item_id", flat=True)
        .distinct()
    )
    item_ids = sorted({value for value in sheet_entity_items if value})
    # All linked occurrences of the affected rows (not only those on this
    # sheet) are needed to project the quantity after the scope change.
    entities = list(
        Entity.objects.filter(boq_item_id__in=item_ids)
        .select_related("sheet", "boq_item__section")
        .order_by("id")
    )
    items = {
        item.id: item
        for item in annotated_items(BOQItem.objects.filter(id__in=item_ids)).select_related(
            "section"
        )
    }
    entities_by_item: dict = {}
    for entity in entities:
        entities_by_item.setdefault(entity.boq_item_id, []).append(entity)
    rows: list[dict] = []
    for item_id in sorted(item_ids, key=lambda value: (items[value].section.sort_order, items[value].sort_order, str(value))):
        item = items[item_id]
        before_effective = item.effective_quantity
        after_effective = _projected_effective(item, entities_by_item[item_id], sheet.id, new_value)
        before_amount = (
            (item.rate * before_effective).quantize(MONEY, rounding=ROUND_HALF_UP)
            if item.rate is not None
            else None
        )
        after_amount = (
            (item.rate * after_effective).quantize(MONEY, rounding=ROUND_HALF_UP)
            if item.rate is not None
            else None
        )
        counted_before = sum(
            1 for entity in entities_by_item[item_id] if is_counted_entity(entity)
        )
        counted_after = sum(
            1
            for entity in entities_by_item[item_id]
            if entity.verification != _REJECTED
            and entity.duplicate_of_id is None
            and (new_value if entity.sheet_id == sheet.id else entity.sheet.counts_toward_quantities)
        )
        rows.append(
            {
                "item_id": str(item.id),
                "code": item.code,
                "description": item.description,
                "unit": item.unit,
                "linked_before": counted_before,
                "linked_after": counted_after,
                "effective_before": quantity_str(before_effective),
                "effective_after": quantity_str(after_effective),
                "amount_before": money_str(before_amount),
                "amount_after": money_str(after_amount),
                "amount_delta": money_str(after_amount - before_amount)
                if before_amount is not None and after_amount is not None
                else None,
                "overridden": item.override_quantity is not None,
                "will_invalidate_verification": item.verified_at is not None,
                "negative": after_effective < 0,
            }
        )
    return {
        "sheet_id": str(sheet.id),
        "sheet_label": sheet.display_name,
        "current": sheet.counts_toward_quantities,
        "proposed": bool(new_value),
        "affected_item_ids": [row["item_id"] for row in rows],
        "items": rows,
    }


def item_summary(item: BOQItem) -> dict:
    """Sheet-by-sheet breakdown used by the bill selection panel.

    Only counted occurrences appear in the per-sheet counts; rejected and
    excluded-sheet links stay visible as evidence and are listed separately.
    """
    from core.models import is_counted_entity

    entities = (
        item.entities.select_related("sheet__drawing", "entity_type")
        .order_by("sheet__drawing__created_at", "sheet__page_number", "created_at")
    )
    counts: dict[str, dict] = {}
    rejected_ids: list[str] = []
    excluded_ids: list[str] = []
    for entity in entities:
        if entity.verification == _REJECTED:
            rejected_ids.append(str(entity.id))
            continue
        if not is_counted_entity(entity):
            excluded_ids.append(str(entity.id))
            continue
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
        "rejected_count": len(rejected_ids),
        "rejected_entity_ids": rejected_ids,
        "excluded_count": len(excluded_ids),
        "excluded_entity_ids": excluded_ids,
        "last_updated": timezone.now().isoformat(),
    }
