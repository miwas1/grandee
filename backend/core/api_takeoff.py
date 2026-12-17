"""Takeoff integration endpoints: bill generation, corrections, breakdown,
classification and review (mounted on the main Grandee API).

See docs/day-3-integration.md for the contract.
"""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from ninja import Router, Schema
from ninja.errors import HttpError

from core.models import BOQItem, Entity
from core.services import boq as boq_service
from core.services import entities as entity_service
from core.services import takeoff

router = Router(tags=["takeoff"])


# ---------------------------------------------------------------------------
# Request schemas. Fields are intentionally permissive (``Any``) so the
# services validate them and return 400 rather than a schema-level 422.
# ---------------------------------------------------------------------------
class MergeItemsIn(Schema):
    target_id: Any = None
    source_ids: Any = None


class SplitItemIn(Schema):
    entity_ids: Any = None
    description: Any = None


class ReassignIn(Schema):
    entity_ids: Any = None


class RejectIn(Schema):
    reason: Any = ""


class BulkIn(Schema):
    entity_ids: Any = None
    action: Any = None
    reason: Any = ""


class MergeEntitiesIn(Schema):
    keep_id: Any = None
    absorb_ids: Any = None


class SplitEntityIn(Schema):
    parts: Any = None
    bboxes: Any = None


def _run(fn):
    try:
        return fn()
    except takeoff.InvalidTakeoff as exc:
        raise HttpError(400, str(exc))
    except takeoff.TakeoffConflict as exc:
        raise HttpError(409, str(exc))
    except boq_service.BillIntegrityConflict as exc:
        raise HttpError(409, str(exc))
    except takeoff.TakeoffNotFound as exc:
        raise HttpError(404, str(exc))
    except entity_service.InvalidEntity as exc:
        raise HttpError(400, str(exc))


def _body_dict(request) -> dict:
    raw = request.body
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HttpError(400, "Request body must be valid JSON.")
    if not isinstance(data, dict):
        raise HttpError(400, "Request body must be a JSON object.")
    return data


def _item_payload(item_id):
    item = (
        BOQItem.objects.select_related("section").filter(id=item_id).first()
        if item_id
        else None
    )
    return boq_service.attach_item_references(boq_service.item_payload(item)) if item else None


def _entity_payload(entity_id):
    entity = (
        Entity.objects.select_related("entity_type", "boq_item", "sheet")
        .filter(id=entity_id)
        .first()
        if entity_id
        else None
    )
    return entity_service.entity_payload(entity) if entity else None


# ---------------------------------------------------------------------------
# Bill generation
# ---------------------------------------------------------------------------
@router.post("/projects/{project_id}/boq/generate")
def generate_bill(request, project_id: UUID):
    data = _body_dict(request)
    sheet_ids = data.get("sheet_ids") if data else None
    return _run(lambda: takeoff.generate_bill(project_id, sheet_ids=sheet_ids))


# ---------------------------------------------------------------------------
# Bill item operations
# ---------------------------------------------------------------------------
@router.post("/boq/items/merge")
def merge_items(request, payload: MergeItemsIn | None = None):
    data = payload or MergeItemsIn()

    def action():
        result = takeoff.merge_items(data.target_id, data.source_ids)
        result["item"] = _item_payload(result["target_id"])
        return result

    return _run(action)


@router.post("/boq/items/{item_id}/split")
def split_item(request, item_id: UUID, payload: SplitItemIn | None = None):
    data = payload or SplitItemIn()

    def action():
        result = takeoff.split_item(item_id, data.entity_ids, description=data.description)
        result["item"] = _item_payload(result["item_id"])
        result["new_item"] = _item_payload(result["new_item_id"])
        return result

    return _run(action)


@router.post("/boq/items/{item_id}/reassign")
def reassign_entities(request, item_id: UUID, payload: ReassignIn | None = None):
    data = payload or ReassignIn()

    def action():
        result = takeoff.reassign_entities(data.entity_ids, item_id)
        result["item"] = _item_payload(result["target_id"])
        return result

    return _run(action)


@router.get("/boq/items/{item_id}/breakdown")
def item_breakdown(request, item_id: UUID):
    return _run(lambda: takeoff.breakdown(item_id))


# ---------------------------------------------------------------------------
# Corrections
# ---------------------------------------------------------------------------
@router.post("/entities/{entity_id}/confirm")
def confirm_entity(request, entity_id: UUID):
    return _run(lambda: takeoff.confirm_entities([str(entity_id)]))


@router.post("/entities/{entity_id}/reject")
def reject_entity(request, entity_id: UUID, payload: RejectIn | None = None):
    data = payload or RejectIn()
    return _run(lambda: takeoff.reject_entities([str(entity_id)], reason=data.reason))


@router.post("/entities/{entity_id}/restore")
def restore_entity(request, entity_id: UUID):
    return _run(lambda: takeoff.restore_entities([str(entity_id)]))


@router.post("/entities/bulk")
def bulk_entities(request, payload: BulkIn | None = None):
    data = payload or BulkIn()

    def action():
        if not isinstance(data.action, str):
            raise takeoff.InvalidTakeoff("action must be confirm, reject or restore.")
        action_name = data.action.strip().lower()
        if action_name == "confirm":
            return takeoff.confirm_entities(data.entity_ids)
        if action_name == "reject":
            return takeoff.reject_entities(data.entity_ids, reason=data.reason)
        if action_name == "restore":
            return takeoff.restore_entities(data.entity_ids)
        raise takeoff.InvalidTakeoff("action must be confirm, reject or restore.")

    return _run(action)


@router.post("/entities/merge")
def merge_entities(request, payload: MergeEntitiesIn | None = None):
    data = payload or MergeEntitiesIn()

    def action():
        result = takeoff.merge_entities(data.keep_id, data.absorb_ids)
        result["keep"] = _entity_payload(result["keep_id"])
        return result

    return _run(action)


@router.post("/entities/{entity_id}/split")
def split_entity(request, entity_id: UUID, payload: SplitEntityIn | None = None):
    data = payload or SplitEntityIn()

    def action():
        result = takeoff.split_entity(entity_id, parts=data.parts, bboxes=data.bboxes)
        result["entity"] = _entity_payload(result["entity_id"])
        result["new_entities"] = [_entity_payload(eid) for eid in result["new_entity_ids"]]
        return result

    return _run(action)


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
@router.get("/projects/{project_id}/classification")
def project_classification(request, project_id: UUID, group_by: str | None = None):
    return _run(lambda: takeoff.classification(project_id, group_by=group_by))
