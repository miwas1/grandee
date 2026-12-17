"""Confirmed evidence lookups for the measurement engine (read-only).

Every value returned carries its source so the measurement sheet can show
where it came from. A value is only used when it is confirmed: confirmed
dimension evidence associated with the target, a confirmed wall-run field or
a confirmed occurrence attribute. Two confirmed sources that disagree make
the value *conflicting* (``None``) instead of picking one silently.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from core.models import DimensionAssociation, DimensionEvidence, Entity, WallRun

MM = Decimal("1000")
AGREEMENT_M = Decimal("0.0005")

WALL_ROLES = {
    "length": ({"wall_length", "length"}, {"wall_length"}),
    "height": ({"height", "wall_height"}, {"height"}),
    "thickness": ({"wall_thickness", "thickness"}, {"wall_thickness"}),
}
OPENING_ROLES = {
    "width": ({"opening_width", "width"}, {"opening_width"}),
    "height": ({"opening_height", "height"}, {"opening_height"}),
}


def _dec(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _resolve(candidates: list[dict]) -> dict:
    """Pick the agreed value from confirmed candidates or report a conflict."""
    if not candidates:
        return {"value": None, "status": "missing", "source": None, "candidates": []}
    values = [c["value"] for c in candidates]
    if max(values) - min(values) > AGREEMENT_M:
        return {"value": None, "status": "conflicting", "source": None, "candidates": candidates}
    # Prefer dimension evidence (the documented drawing value) over fields.
    best = sorted(candidates, key=lambda c: 0 if c["kind"] == "dimension" else 1)[0]
    return {"value": best["value"], "status": "confirmed", "source": best, "candidates": candidates}


def _dimension_candidates(target_kinds, target_id: str, roles: tuple[set, set]) -> list[dict]:
    role_names, measurement_kinds = roles
    out = []
    associations = (
        DimensionAssociation.objects.filter(
            target_kind__in=list(target_kinds),
            target_id=str(target_id),
            status=DimensionAssociation.Status.CONFIRMED,
            dimension__status=DimensionEvidence.Status.CONFIRMED,
        )
        .select_related("dimension")
        .order_by("created_at", "id")
    )
    for assoc in associations:
        dim = assoc.dimension
        if assoc.role not in role_names and dim.measurement_kind not in measurement_kinds:
            continue
        if dim.value_mm is None:
            continue
        out.append(
            {
                "kind": "dimension",
                "value": dim.value_mm / MM,
                "dimension_id": str(dim.id),
                "association_id": str(assoc.id),
                "sheet_id": str(dim.sheet_id),
                "text": dim.original_text,
                "source_kind": dim.source_kind,
                "points": dim.points or dim.dimension_line or [],
                "text_box": dim.text_box or [],
            }
        )
    return out


def wall_value(wall_run: WallRun, field: str) -> dict:
    """Confirmed wall ``length``, ``height`` or ``thickness`` in metres."""
    candidates = _dimension_candidates({"wall_run", "wall_segment"}, wall_run.id, WALL_ROLES[field])
    confirmed_wall = wall_run.status == WallRun.Status.CONFIRMED
    if field == "length" and confirmed_wall and wall_run.length_m is not None:
        candidates.append({"kind": "wall_run", "value": wall_run.length_m, "field": "length_m", "wall_run_id": str(wall_run.id)})
    elif field == "height" and confirmed_wall and wall_run.height_m is not None and not wall_run.height_segments:
        candidates.append({"kind": "wall_run", "value": wall_run.height_m, "field": "height_m", "wall_run_id": str(wall_run.id)})
    elif field == "thickness" and wall_run.thickness_confirmed and wall_run.thickness_m is not None:
        candidates.append({"kind": "wall_run", "value": wall_run.thickness_m, "field": "thickness_m", "wall_run_id": str(wall_run.id)})
    return _resolve(candidates)


def _attribute_candidate(attributes: dict, names: tuple[str, ...], factor: Decimal) -> list[dict]:
    out = []
    for name in names:
        spec = (attributes or {}).get(name)
        if isinstance(spec, dict) and spec.get("confirmed"):
            value = _dec(spec.get("value"))
            if value is not None and value > 0:
                out.append({"kind": "attribute", "value": value * factor, "attribute": name, "source": spec.get("source", "user")})
    return out


def opening_value(entity: Entity | None, field: str, snapshot_attributes: dict | None = None) -> dict:
    """Confirmed opening ``width`` or ``height`` in metres."""
    if entity is None:
        attributes = snapshot_attributes or {}
        candidates = []
    else:
        attributes = entity.attributes or {}
        category = entity.entity_type.category
        candidates = _dimension_candidates({category, "opening", "door", "window"}, entity.id, OPENING_ROLES[field])
        # A confirmed "900 x 2100" size pair supplies both values.
        for assoc in DimensionAssociation.objects.filter(
            target_kind__in=[category, "opening", "door", "window"],
            target_id=str(entity.id),
            status=DimensionAssociation.Status.CONFIRMED,
            dimension__status=DimensionEvidence.Status.CONFIRMED,
            dimension__measurement_kind=DimensionEvidence.MeasurementKind.SIZE_PAIR,
        ).select_related("dimension"):
            dim = assoc.dimension
            raw = dim.value_mm if field == "width" else dim.secondary_value_mm
            if raw is not None:
                candidates.append(
                    {"kind": "dimension", "value": raw / MM, "dimension_id": str(dim.id), "association_id": str(assoc.id),
                     "sheet_id": str(dim.sheet_id), "text": dim.original_text, "source_kind": dim.source_kind,
                     "points": dim.points or [], "text_box": dim.text_box or []}
                )
    if field == "width":
        candidates += _attribute_candidate(attributes, ("width_m",), Decimal("1"))
        candidates += _attribute_candidate(attributes, ("width_mm",), Decimal("0.001"))
    else:
        candidates += _attribute_candidate(attributes, ("height_m",), Decimal("1"))
        candidates += _attribute_candidate(attributes, ("height_mm",), Decimal("0.001"))
    return _resolve(candidates)


def opening_reveal_depth(entity: Entity | None) -> dict:
    attributes = (entity.attributes if entity is not None else {}) or {}
    candidates = _attribute_candidate(attributes, ("reveal_depth_m",), Decimal("1"))
    candidates += _attribute_candidate(attributes, ("reveal_depth_mm",), Decimal("0.001"))
    return _resolve(candidates)


def opening_values(entity: Entity | None, snapshot_attributes: dict | None = None) -> tuple[dict, dict]:
    """Confirmed opening (width, height) in metres with one association query.

    Same rules as :func:`opening_value` (dimension evidence first, size pairs,
    then confirmed attributes; disagreeing confirmed sources conflict).
    """
    if entity is None:
        attributes = snapshot_attributes or {}
        width_c: list[dict] = []
        height_c: list[dict] = []
    else:
        attributes = entity.attributes or {}
        category = entity.entity_type.category
        width_c, height_c = [], []
        associations = (
            DimensionAssociation.objects.filter(
                target_kind__in=[category, "opening", "door", "window"],
                target_id=str(entity.id),
                status=DimensionAssociation.Status.CONFIRMED,
                dimension__status=DimensionEvidence.Status.CONFIRMED,
            )
            .select_related("dimension")
            .order_by("created_at", "id")
        )
        for assoc in associations:
            dim = assoc.dimension
            base = {"kind": "dimension", "dimension_id": str(dim.id), "association_id": str(assoc.id), "sheet_id": str(dim.sheet_id),
                    "text": dim.original_text, "source_kind": dim.source_kind, "points": dim.points or dim.dimension_line or [],
                    "text_box": dim.text_box or []}
            if dim.measurement_kind == DimensionEvidence.MeasurementKind.SIZE_PAIR:
                if dim.value_mm is not None:
                    width_c.append({**base, "value": dim.value_mm / MM})
                if dim.secondary_value_mm is not None:
                    height_c.append({**base, "value": dim.secondary_value_mm / MM})
                continue
            if dim.value_mm is None:
                continue
            for target, (roles, kinds) in ((width_c, OPENING_ROLES["width"]), (height_c, OPENING_ROLES["height"])):
                if assoc.role in roles or dim.measurement_kind in kinds:
                    target.append({**base, "value": dim.value_mm / MM})
    width_c += _attribute_candidate(attributes, ("width_m",), Decimal("1"))
    width_c += _attribute_candidate(attributes, ("width_mm",), Decimal("0.001"))
    height_c += _attribute_candidate(attributes, ("height_m",), Decimal("1"))
    height_c += _attribute_candidate(attributes, ("height_mm",), Decimal("0.001"))
    return _resolve(width_c), _resolve(height_c)
