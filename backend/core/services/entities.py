"""Manual occurrence marking with stable identifiers and undo support."""
from __future__ import annotations

from contextlib import nullcontext

from django.db import transaction
from django.utils import timezone

from core.models import BOQItem, Entity, EntityType, Sheet
from core.services import history

TAG_MAX = 40
SUBTYPE_MAX = 40
ATTRIBUTE_NAME_MAX = 60
ATTRIBUTE_VALUE_MAX = 300
ATTRIBUTE_SOURCES = ("user", "drawing", "schedule", "detector")
# Known attribute names; other names are accepted and preserved verbatim.
KNOWN_ATTRIBUTES = ("material", "width_mm", "height_mm", "finish", "fire_rating")


class InvalidEntity(Exception):
    """A marker payload is not usable."""


def _check_unit(value: float | None, name: str) -> float | None:
    if value is None:
        return None
    value = float(value)
    if not 0.0 <= value <= 1.0:
        raise InvalidEntity(f"{name} must be between 0 and 1 (normalised page coordinates).")
    return round(value, 6)


def _check_points(points) -> list[list[float]]:
    if not isinstance(points, list):
        raise InvalidEntity("Wall points must be a list of normalised [x, y] pairs.")
    cleaned: list[list[float]] = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise InvalidEntity("Each wall point must be an [x, y] pair.")
        cleaned.append(
            [_check_unit(point[0], "x"), _check_unit(point[1], "y")]  # type: ignore[list-item]
        )
    if len(cleaned) == 1:
        raise InvalidEntity("A wall needs at least two points.")
    return cleaned


def entity_payload(entity: Entity) -> dict:
    item = entity.boq_item
    return {
        "id": str(entity.id),
        "sheet_id": str(entity.sheet_id),
        "entity_type_id": str(entity.entity_type_id),
        "type_code": entity.entity_type.code,
        "type_name": entity.entity_type.name,
        "category": entity.entity_type.category,
        "unit": entity.entity_type.default_unit,
        "label": entity.label,
        "reference": entity.reference,
        "x": entity.x,
        "y": entity.y,
        "points": entity.points or [],
        "bbox": entity.bbox or [],
        "notes": entity.notes,
        "source": entity.source,
        "verification": entity.verification,
        "confidence": entity.confidence,
        "boq_item_id": str(entity.boq_item_id) if entity.boq_item_id else None,
        "boq_item_code": item.code if item else None,
        "boq_item_description": item.description if item else None,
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
        "verified_at": entity.verified_at.isoformat() if entity.verified_at else None,
        "created_at": entity.created_at.isoformat(),
        "updated_at": entity.updated_at.isoformat(),
    }


def _resolve_item(entity_type: EntityType, sheet: Sheet, boq_item_id: str | None) -> BOQItem | None:
    if not boq_item_id:
        return None
    item = BOQItem.objects.filter(
        id=boq_item_id, section__project=sheet.drawing.project
    ).first()
    if item is None:
        raise InvalidEntity("The selected bill row does not belong to this project.")
    return item


def _auto_label(entity_type: EntityType, sheet: Sheet) -> str:
    """Next unused ``CODE-n`` label on this sheet; never reuses a live label."""
    prefix = f"{entity_type.code}-"
    used = Entity.objects.filter(sheet=sheet, label__startswith=prefix).values_list(
        "label", flat=True
    )
    highest = 0
    for label in used:
        suffix = label[len(prefix):]
        if suffix.isdigit():
            highest = max(highest, int(suffix))
    return f"{prefix}{highest + 1}"


def _is_wall(entity_type: EntityType) -> bool:
    """Traced types (wall polylines and area polygons) store points, not x/y."""
    return entity_type.category in (EntityType.Category.WALL, EntityType.Category.AREA)


def _min_points(entity_type: EntityType) -> int:
    return 3 if entity_type.category == EntityType.Category.AREA else 2


def check_bbox(bbox) -> list[float]:
    """Validate a normalised symbol boundary [x0, y0, x1, y1]; empty means none."""
    if bbox in (None, [], ()):
        return []
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        raise InvalidEntity("A symbol boundary needs four normalised coordinates [x0, y0, x1, y1].")
    values = [_check_unit(v, "boundary") for v in bbox]
    x0, y0, x1, y1 = values  # type: ignore[misc]
    if x1 <= x0 or y1 <= y0:
        raise InvalidEntity("A symbol boundary must have positive width and height.")
    return [x0, y0, x1, y1]  # type: ignore[list-item]


def check_tag(value, field: str = "Tag", limit: int = TAG_MAX) -> str:
    """Tags and subtypes are short free text; None clears them."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InvalidEntity(f"{field} must be text.")
    value = value.strip()
    if len(value) > limit:
        raise InvalidEntity(f"{field} can be at most {limit} characters.")
    return value


def check_attributes(raw) -> dict:
    """Validate ``{name: {"value": str, "confirmed": bool, "source": str}}``.

    ``None`` clears all attributes. Unknown attribute names and unknown keys
    inside an attribute are preserved verbatim. ``confirmed`` defaults to
    False and ``source`` to ``user`` when omitted.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise InvalidEntity("Attributes must be an object of {name: {value, confirmed, source}}.")
    cleaned: dict = {}
    for name, spec in raw.items():
        if not isinstance(name, str) or not name.strip():
            raise InvalidEntity("Each attribute needs a name.")
        key = name.strip()
        if len(key) > ATTRIBUTE_NAME_MAX:
            raise InvalidEntity(f"Attribute names can be at most {ATTRIBUTE_NAME_MAX} characters.")
        if not isinstance(spec, dict):
            raise InvalidEntity(f"Attribute {key} must be an object with value, confirmed and source.")
        value = spec.get("value")
        if not isinstance(value, str):
            raise InvalidEntity(f"Attribute {key} needs a text value.")
        if len(value) > ATTRIBUTE_VALUE_MAX:
            raise InvalidEntity(f"Attribute {key} can be at most {ATTRIBUTE_VALUE_MAX} characters.")
        confirmed = spec.get("confirmed", False)
        if not isinstance(confirmed, bool):
            raise InvalidEntity(f"Attribute {key}: confirmed must be true or false.")
        source = spec.get("source", "user")
        if source not in ATTRIBUTE_SOURCES:
            raise InvalidEntity(
                f"Attribute {key}: source must be one of " + ", ".join(ATTRIBUTE_SOURCES) + "."
            )
        cleaned[key] = {**spec, "value": value.strip(), "confirmed": confirmed, "source": source}
    return cleaned


def _check_assignment(value: str) -> str:
    if value not in Entity.BoqAssignment.values:
        raise InvalidEntity("Unknown bill assignment. Use '', 'auto' or 'manual'.")
    return value


def _check_source(source: str) -> str:
    if source not in Entity.Source.values:
        raise InvalidEntity(
            "Unknown source. Use one of: " + ", ".join(Entity.Source.values) + "."
        )
    return source


@transaction.atomic
def create_entity(
    sheet: Sheet,
    entity_type: EntityType,
    *,
    x: float | None = None,
    y: float | None = None,
    points: list | None = None,
    label: str = "",
    notes: str = "",
    boq_item_id: str | None = None,
    source: str = Entity.Source.MANUAL,
    bbox: list | None = None,
    verification: str = Entity.Verification.UNVERIFIED,
    confidence: float | None = None,
    tag: str = "",
    subtype: str = "",
    attributes: dict | None = None,
    evidence: dict | None = None,
    detection_key: str = "",
    analysis_run_id=None,
    boq_assignment: str | None = None,
) -> Entity:
    project = sheet.drawing.project
    source = _check_source(source)
    cleaned_tag = check_tag(tag)
    cleaned_subtype = check_tag(subtype, "Subtype", SUBTYPE_MAX)
    cleaned_attributes = check_attributes(attributes)
    if evidence is not None and not isinstance(evidence, dict):
        raise InvalidEntity("Evidence must be an object.")
    cleaned_bbox = check_bbox(bbox)
    if verification not in Entity.Verification.values:
        raise InvalidEntity("Unknown verification state.")
    is_wall = _is_wall(entity_type)
    if is_wall:
        cleaned_points = _check_points(points or [])
        if len(cleaned_points) < _min_points(entity_type):
            raise InvalidEntity(
                "Trace at least three points for an area."
                if _min_points(entity_type) == 3
                else "Trace at least two points for a wall."
            )
        cx = round(sum(p[0] for p in cleaned_points) / len(cleaned_points), 6)
        cy = round(sum(p[1] for p in cleaned_points) / len(cleaned_points), 6)
        x_val, y_val = cx, cy
    else:
        x_val = _check_unit(x, "x")
        y_val = _check_unit(y, "y")
        if x_val is None or y_val is None:
            raise InvalidEntity("A marker needs x and y page coordinates.")
        cleaned_points = []

    item = _resolve_item(entity_type, sheet, boq_item_id)
    if boq_assignment is None:
        # A row chosen by the caller is a user placement.
        boq_assignment = Entity.BoqAssignment.MANUAL if item is not None else Entity.BoqAssignment.NONE
    boq_assignment = _check_assignment(boq_assignment if item is not None else Entity.BoqAssignment.NONE)
    entity = Entity.objects.create(
        sheet=sheet,
        entity_type=entity_type,
        label=label.strip() or _auto_label(entity_type, sheet),
        x=x_val,
        y=y_val,
        points=cleaned_points,
        notes=notes.strip(),
        source=source,
        boq_item=item,
        bbox=cleaned_bbox,
        verification=verification,
        confidence=confidence,
        tag=cleaned_tag,
        subtype=cleaned_subtype,
        attributes=cleaned_attributes,
        evidence=evidence or {},
        detection_key=(detection_key or "")[:64],
        analysis_run_id=analysis_run_id,
        boq_assignment=boq_assignment,
        verified_at=timezone.now() if verification == Entity.Verification.VERIFIED else None,
    )
    history.record(
        project,
        "entity.create",
        entity_before=None,
        entity_after=history.entity_snapshot(entity),
    )
    if item is not None:
        item.invalidate_verification()
    return entity


@transaction.atomic
def update_entity(
    entity: Entity,
    *,
    entity_type: EntityType | None = None,
    label: str | None = None,
    x: float | None = ...,
    y: float | None = ...,
    points: list | None = ...,
    notes: str | None = None,
    verification: str | None = None,
    boq_item_id: str | None = ...,
    tag: str | None = ...,
    subtype: str | None = ...,
    attributes: dict | None = ...,
    bbox: list | None = ...,
    boq_assignment: str | None = None,
    rejection_reason: str | None = None,
) -> Entity:
    """Update an occurrence, recording one undoable snapshot.

    ``...`` means "not supplied". Setting ``verification`` to ``verified``
    stamps ``verified_at`` (kept if it was already verified); any other value
    clears it. Changing the bill row marks the link ``manual`` unless
    ``boq_assignment`` is given.
    """
    project = entity.sheet.drawing.project
    before = history.entity_snapshot(entity)
    previous_item_id = entity.boq_item_id
    old_x, old_y = entity.x, entity.y
    changed = False
    from core.services import opening_geometry as _opening_geometry

    _opening_categories = (
        EntityType.Category.DOOR,
        EntityType.Category.WINDOW,
        EntityType.Category.OPENING,
    )
    _was_opening = entity.entity_type.category in _opening_categories
    _before_opening_snapshot = (
        _opening_geometry.opening_geometry_snapshot(entity, entity.sheet) if _was_opening else None
    )

    if entity_type is not None and entity_type.id != entity.entity_type_id:
        if _is_wall(entity_type) != _is_wall(entity.entity_type):
            raise InvalidEntity(
                "A point marker cannot be reclassified as a wall run (or the reverse). "
                "Remove it and trace the correct type."
            )
        if len(entity.points or []) < _min_points(entity_type) and _is_wall(entity_type):
            raise InvalidEntity("An area needs at least three traced points. Trace it again as an area.")
        entity.entity_type = entity_type
        changed = True
    if label is not None:
        new_label = label.strip()
        if not new_label:
            raise InvalidEntity("A marker needs a reference label.")
        entity.label = new_label
        changed = True
    point_marker = not _is_wall(entity.entity_type)
    if x is not ...:
        if x is None and point_marker:
            raise InvalidEntity("A marker needs x and y page coordinates.")
        entity.x = _check_unit(x, "x")
        changed = True
    if y is not ...:
        if y is None and point_marker:
            raise InvalidEntity("A marker needs x and y page coordinates.")
        entity.y = _check_unit(y, "y")
        changed = True
    if points is not ...:
        cleaned = _check_points(points or [])
        if not point_marker and len(cleaned) < _min_points(entity.entity_type):
            raise InvalidEntity(
                "Trace at least three points for an area."
                if _min_points(entity.entity_type) == 3
                else "Trace at least two points for a wall."
            )
        entity.points = cleaned
        if not point_marker and cleaned:
            # Keep the traced shape's centroid in step with its points.
            entity.x = round(sum(p[0] for p in cleaned) / len(cleaned), 6)
            entity.y = round(sum(p[1] for p in cleaned) / len(cleaned), 6)
        changed = True
    if notes is not None:
        entity.notes = notes.strip()
        changed = True
    if tag is not ...:
        entity.tag = check_tag(tag)
        changed = True
    if subtype is not ...:
        entity.subtype = check_tag(subtype, "Subtype", SUBTYPE_MAX)
        changed = True
    if attributes is not ...:
        entity.attributes = check_attributes(attributes)
        changed = True
    if bbox is not ...:
        entity.bbox = check_bbox(bbox)
        changed = True
    elif (
        point_marker
        and entity.bbox
        and len(entity.bbox) == 4
        and old_x is not None
        and old_y is not None
        and entity.x is not None
        and entity.y is not None
        and (entity.x != old_x or entity.y != old_y)
    ):
        # Moving a marker translates its stored symbol boundary by the same
        # delta so marker and bounding geometry stay synchronised.
        dx = entity.x - old_x
        dy = entity.y - old_y
        moved = [
            min(1.0, max(0.0, round(value + delta, 6)))
            for value, delta in (
                (entity.bbox[0], dx),
                (entity.bbox[1], dy),
                (entity.bbox[2], dx),
                (entity.bbox[3], dy),
            )
        ]
        if moved[2] > moved[0] and moved[3] > moved[1]:
            entity.bbox = moved
    if verification is not None:
        if verification not in Entity.Verification.values:
            raise InvalidEntity("Unknown verification state.")
        if verification == Entity.Verification.VERIFIED:
            if entity.verification != Entity.Verification.VERIFIED or entity.verified_at is None:
                entity.verified_at = timezone.now()
        else:
            entity.verified_at = None
        if verification != Entity.Verification.REJECTED:
            entity.rejection_reason = ""
        entity.verification = verification
        changed = True
    if rejection_reason is not None:
        entity.rejection_reason = rejection_reason.strip()[:300]
        changed = True
    if boq_item_id is not ...:
        item = _resolve_item(entity.entity_type, entity.sheet, boq_item_id)
        if (item.id if item else None) != entity.boq_item_id:
            entity.boq_item = item
            entity.boq_assignment = (
                Entity.BoqAssignment.MANUAL if item is not None else Entity.BoqAssignment.NONE
            )
            changed = True
    if boq_assignment is not None:
        entity.boq_assignment = _check_assignment(
            boq_assignment if entity.boq_item_id else Entity.BoqAssignment.NONE
        )
        changed = True

    # An explicit reclassification or confirmation resolves a detection/tag
    # conflict for the current evidence version only.
    from core.services import conflicts as conflict_service

    if entity_type is not None and str(entity_type.id) != before.get("entity_type_id"):
        if conflict_service.record_resolution(entity, "reclassify"):
            changed = True
    if verification == Entity.Verification.VERIFIED and conflict_service.record_resolution(
        entity, "confirm"
    ):
        changed = True

    after = history.entity_snapshot(entity)
    if not changed or after == before:
        return entity
    # A linked occurrence's edit and its bill-row regrouping are one undo step;
    # an unlinked occurrence keeps its single ungrouped history entry.
    linked = bool(entity.boq_item_id or previous_item_id)
    with (history.group() if linked else nullcontext()):
        entity.save()
        _is_opening = entity.entity_type.category in _opening_categories
        if _was_opening or _is_opening:
            _after_opening_snapshot = (
                _opening_geometry.opening_geometry_snapshot(entity, entity.sheet)
                if _is_opening
                else None
            )
            if _after_opening_snapshot != _before_opening_snapshot:
                from core.services import host_suggestions as _host_suggestions

                _location_keys = ("x", "y", "bbox", "points")
                _moved = (
                    _after_opening_snapshot is None
                    or _before_opening_snapshot is None
                    or any(
                        _after_opening_snapshot.get(key) != _before_opening_snapshot.get(key)
                        for key in _location_keys
                    )
                )
                _host_suggestions.invalidate_hosts_for_entity(
                    entity, "opening_moved" if _moved else "opening_geometry_changed"
                )
                from core.services import schedules as _schedules

                _schedules.invalidate_for_entity(entity)
            # Day 5: a moved, resized or reclassified opening recalculates the
            # measurements it contributes to and returns approvals to review.
            _size_keys = ("width_m", "height_m", "width_mm", "height_mm", "sill_height_m", "reveal_depth_m", "reveal_depth_mm")
            _before_sizes = {k: (before.get("attributes") or {}).get(k) for k in _size_keys}
            _after_sizes = {k: (entity.attributes or {}).get(k) for k in _size_keys}
            if _after_opening_snapshot != _before_opening_snapshot or _before_sizes != _after_sizes or _was_opening != _is_opening:
                from core.services import measurement_service as _measurement_service

                _reason = "opening resized" if _before_sizes != _after_sizes else "opening moved or reshaped"
                _measurement_service.on_occurrence_changed(entity, _reason)
        history.record(
            project,
            "entity.update",
            entity_before=before,
            entity_after=history.entity_snapshot(entity),
        )
        if entity.boq_item_id:
            BOQItem.objects.get(id=entity.boq_item_id).invalidate_verification()
        if previous_item_id and previous_item_id != entity.boq_item_id:
            old = BOQItem.objects.filter(id=previous_item_id).first()
            if old:
                old.invalidate_verification()
        changed_fields = {
            key
            for key in (
                "tag",
                "subtype",
                "attributes",
                "entity_type_id",
                "verification",
                "boq_item_id",
                "boq_assignment",
            )
            if before.get(key) != after.get(key)
        }
        hook_result = {}
        if changed_fields:
            # Lazy import: takeoff imports this module's helpers.
            from core.services import takeoff as takeoff_service

            hook_result = takeoff_service.after_entity_change(entity, changed_fields)
            if previous_item_id and previous_item_id != entity.boq_item_id:
                takeoff_service.refresh_item_flags(previous_item_id)
        entity.refresh_from_db()
        # Any linked row is affected by an edit (regrouping, flags, or a move
        # that changes the grid reference shown in the breakdown/export).
        affected: list[str] = []
        for value in (hook_result or {}).get("affected_item_ids") or []:
            text = str(value)
            if text not in affected:
                affected.append(text)
        if previous_item_id:
            previous_text = str(previous_item_id)
            if previous_text not in affected:
                affected.append(previous_text)
        if entity.boq_item_id:
            current_text = str(entity.boq_item_id)
            if current_text not in affected:
                affected.append(current_text)
        if previous_item_id or entity.boq_item_id:
            from core.services import boq as boq_service

            boq_service.assert_items_non_negative(
                affected + [previous_item_id], boq_service.BillIntegrityConflict
            )
        entity._takeoff_affected_item_ids = affected
    return entity


@transaction.atomic
def delete_entity(entity: Entity) -> dict:
    project = entity.sheet.drawing.project
    before = history.entity_snapshot(entity)
    item_id = entity.boq_item_id
    if entity.entity_type.category in (
        EntityType.Category.DOOR,
        EntityType.Category.WINDOW,
        EntityType.Category.OPENING,
    ):
        from core.services import host_suggestions as _host_suggestions
        from core.services import schedules as _schedules

        _host_suggestions.invalidate_hosts_for_entity(entity, "opening_deleted")
        _schedules.invalidate_for_entity(entity)
    _affected_measurements = []
    from core.services import measurement_service as _measurement_service

    _affected_measurements = _measurement_service.measurements_for_source("opening", entity.id)
    _deleted_reference = entity.reference
    entity.delete()
    if _affected_measurements:
        # Deduction history is kept: adjustments become stale, never vanish.
        _measurement_service.recalculate_many(
            _affected_measurements, by="system", reason=f"Opening {_deleted_reference}: opening deleted"
        )
    if item_id:
        from core.services import boq as boq_service

        boq_service.assert_items_non_negative([item_id], boq_service.BillIntegrityConflict)
    history.record(
        project,
        "entity.delete",
        entity_before=before,
        entity_after=None,
    )
    if item_id:
        item = BOQItem.objects.filter(id=item_id).first()
        if item:
            item.invalidate_verification()
    return before
