"""Day 6: auditable specification changes on a linked opening.

When a confirmed size (or tag, subtype, class) changes, an auto-placed
occurrence can move to a different bill row. That move can strand a rate on
the old row and leave the new row unpriced, so the change is previewed first
and any rate carried to the new row needs an explicit decision:

* ``reuse`` — copy the old row's rate (including a legitimate 0.00);
* ``replace`` — enter a new rate for the new row;
* ``leave_unpriced`` — keep the new row's rate blank (it is then counted as
  a missing rate and the bill shows a priced subtotal, never a total).

No decision means no rate is carried. The decision is applied in the same
history group as the occurrence edit, so one undo reverts both, and it is
recorded through the normal bill-row update (its own history snapshot).
"""
from __future__ import annotations

from decimal import Decimal

from core.models import BOQItem, Entity, MeasurementAdjustment
from core.services import boq as boq_service
from core.services import measurement_service as ms

RATE_DECISIONS = ("reuse", "replace", "leave_unpriced")


class InvalidRateDecision(Exception):
    """The rate decision is malformed (400)."""


def parse_rate_decision(raw) -> dict | None:
    """Validate a decision before anything is written."""
    if raw in (None, {}):
        return None
    if not isinstance(raw, dict):
        raise InvalidRateDecision("rate_decision must be an object with a mode.")
    mode = raw.get("mode")
    if mode not in RATE_DECISIONS:
        raise InvalidRateDecision("rate_decision.mode must be reuse, replace or leave_unpriced.")
    decision = {"mode": mode}
    if mode == "replace":
        try:
            rate = boq_service.parse_rate(raw.get("rate"))
        except boq_service.InvalidBillValue as exc:
            raise InvalidRateDecision(str(exc))
        if rate is None:
            raise InvalidRateDecision("Enter the replacement rate (0.00 is a valid rate).")
        decision["rate"] = rate
    return decision


def _row(item: BOQItem | None) -> dict | None:
    if item is None:
        return None
    annotated = boq_service.annotated_items(BOQItem.objects.filter(pk=item.pk)).first()
    return {
        "id": str(item.id),
        "code": item.code,
        "description": item.description,
        "rate": boq_service.money_str(item.rate),
        "count": annotated.linked_count if annotated else 0,
        "quantity": boq_service.quantity_str(annotated.effective_quantity) if annotated else None,
        "amount": boq_service.money_str(annotated.amount) if annotated else None,
    }


def rate_status(rate: str | None) -> str:
    if rate is None:
        return "unpriced"
    return "zero" if Decimal(rate) == 0 else "priced"


def preview(entity: Entity, run_update) -> dict:
    """Run ``run_update()`` (the occurrence edit) in a savepoint and report the effect."""
    project = entity.sheet.drawing.project
    entity = Entity.objects.select_related("boq_item").get(pk=entity.pk)
    old_before = _row(entity.boq_item)
    existing_items = set(str(i) for i in BOQItem.objects.filter(section__project=project).values_list("id", flat=True))
    adjustments_before = {
        str(a.id): a.status for a in MeasurementAdjustment.objects.filter(measurement__project=project)
    }
    info: dict = {}

    def change():
        updated = run_update()
        updated = Entity.objects.select_related("boq_item").get(pk=updated.pk)
        new_row = _row(updated.boq_item)
        info["new_after"] = new_row
        info["new_existed"] = bool(new_row and new_row["id"] in existing_items)
        info["old_after"] = _row(BOQItem.objects.filter(id=old_before["id"]).first()) if old_before else None
        changed = []
        for adj in MeasurementAdjustment.objects.filter(measurement__project=project).select_related("measurement"):
            before = adjustments_before.get(str(adj.id))
            if before == "approved" and adj.status != "approved":
                changed.append({
                    "id": str(adj.id),
                    "label": adj.label or adj.rule,
                    "measurement": adj.measurement.reference,
                    "measurement_id": str(adj.measurement_id),
                    "before": before,
                    "after": adj.status,
                    "quantity": ms._d(adj.quantity),
                    "unit": adj.unit,
                })
        info["invalidated"] = changed
        return None

    report = ms.preview(project, change)
    new_after = info.get("new_after")
    moves = bool(old_before and new_after and old_before["id"] != new_after["id"]) or bool(old_before and not new_after)
    new_before_count = 0
    if new_after and info.get("new_existed"):
        existing = _row(BOQItem.objects.filter(id=new_after["id"]).first())
        new_before_count = existing["count"] if existing else 0
    new_item = None
    if new_after:
        new_item = {
            "id": new_after["id"] if info.get("new_existed") else None,
            "code": new_after["code"] if info.get("new_existed") else None,
            "description": new_after["description"],
            "rate": new_after["rate"],
            "rate_status": rate_status(new_after["rate"]),
            "count_before": new_before_count,
            "count_after": new_after["count"],
        }
    old_item = None
    if old_before:
        old_after = info.get("old_after")
        old_item = {
            **{k: old_before[k] for k in ("id", "code", "description", "rate")},
            "rate_status": rate_status(old_before["rate"]),
            "count_before": old_before["count"],
            "count_after": old_after["count"] if old_after else 0,
            "removed": old_after is None,
        }
    requires = bool(moves and new_item and new_item["rate"] is None)
    return {
        "moves_row": moves,
        "old_item": old_item,
        "new_item": new_item,
        "requires_rate_decision": requires,
        "can_reuse_rate": bool(requires and old_item and old_item["rate"] is not None),
        "invalidated_approvals": info.get("invalidated", []),
        "measurements": report.get("measurements", []),
        "items": report.get("items", []),
        "total_before": report.get("total_before"),
        "total_after": report.get("total_after"),
        "applied": False,
    }


def apply_rate_decision(entity: Entity, previous_item_id, decision: dict | None) -> dict | None:
    """Apply a validated decision after the edit (call inside the same history group)."""
    if not decision:
        return None
    entity = Entity.objects.select_related("boq_item").get(pk=entity.pk)
    target = entity.boq_item
    old = BOQItem.objects.filter(id=previous_item_id).first() if previous_item_id else None
    if target is None or (old is not None and old.id == target.id):
        return {"mode": decision["mode"], "applied": False, "reason": "The occurrence stayed on its bill row."}
    if target.rate is not None:
        return {"mode": decision["mode"], "applied": False, "reason": f"Row {target.code} already has a rate; it was kept."}
    if decision["mode"] == "leave_unpriced":
        return {"mode": "leave_unpriced", "applied": True, "item_id": str(target.id)}
    if decision["mode"] == "reuse":
        if old is None or old.rate is None:
            raise InvalidRateDecision("The previous row has no rate to reuse; enter a replacement rate instead.")
        rate = old.rate
    else:
        rate = decision["rate"]
    boq_service.update_item(target, rate=rate)
    return {"mode": decision["mode"], "applied": True, "item_id": str(target.id), "rate": boq_service.money_str(rate),
            "from_item_id": str(old.id) if old else None}
