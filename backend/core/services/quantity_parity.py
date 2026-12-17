"""Day 5 migration readiness: legacy count path vs the typed quantity path.

For count rows the typed path must reproduce the legacy computation exactly
(counted links + adjustment, or override; amount = rate x quantity rounded
half-up to 0.01). Measured and manual rows have no legacy equivalent and are
reported separately. Read-only.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from core.models import MONEY, QUANTITY, BOQItem, Project
from core.services.boq import annotated_items


def _legacy(item: BOQItem) -> tuple[Decimal, Decimal | None]:
    if item.override_quantity is not None:
        quantity = item.override_quantity.quantize(QUANTITY)
    else:
        quantity = max(Decimal("0.000"), (Decimal(item.linked_count) + item.quantity_adjustment).quantize(QUANTITY))
    amount = (item.rate * quantity).quantize(MONEY, rounding=ROUND_HALF_UP) if item.rate is not None else None
    return quantity, amount


def report(project: Project) -> dict:
    rows = []
    legacy_total = typed_total = Decimal("0.00")
    mismatches = 0
    by_type: dict[str, int] = {}
    measured_total = Decimal("0.00")
    items = annotated_items(BOQItem.objects.filter(section__project=project)).prefetch_related("measurements").order_by(
        "section__sort_order", "sort_order", "created_at"
    )
    for item in items:
        by_type[item.quantity_type] = by_type.get(item.quantity_type, 0) + 1
        typed_quantity = item.effective_quantity
        typed_amount = item.amount
        if item.quantity_type == BOQItem.QuantityType.COUNT:
            legacy_quantity, legacy_amount = _legacy(item)
            if not item.is_priced_row:
                legacy_amount = None
            match = legacy_quantity == typed_quantity and legacy_amount == typed_amount
            mismatches += 0 if match else 1
            legacy_total += legacy_amount or Decimal("0")
            typed_total += typed_amount or Decimal("0")
            rows.append({
                "item_id": str(item.id), "code": item.code, "quantity_type": item.quantity_type,
                "legacy_quantity": f"{legacy_quantity:.3f}", "typed_quantity": f"{typed_quantity:.3f}",
                "legacy_amount": f"{legacy_amount:.2f}" if legacy_amount is not None else None,
                "typed_amount": f"{typed_amount:.2f}" if typed_amount is not None else None,
                "match": match,
            })
        else:
            measured_total += typed_amount or Decimal("0")
            rows.append({
                "item_id": str(item.id), "code": item.code, "quantity_type": item.quantity_type,
                "typed_quantity": f"{typed_quantity:.3f}", "typed_amount": f"{typed_amount:.2f}" if typed_amount is not None else None,
                "match": None,
            })
    return {
        "project_id": str(project.id),
        "count_rows_match": mismatches == 0,
        "mismatches": mismatches,
        "legacy_count_total": f"{legacy_total:.2f}",
        "typed_count_total": f"{typed_total:.2f}",
        "typed_measured_and_manual_total": f"{measured_total:.2f}",
        "rows_by_quantity_type": by_type,
        "rows": rows,
    }
