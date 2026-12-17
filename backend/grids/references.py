"""Entity-to-grid references: computation, review flags, history and versions.

Rules
-----
* Entity geometry is only read, never snapped or rewritten.
* One :class:`GridReference` per (entity, grid system) the entity lies in.
  When it lies in none, the nearest system's ``outside`` reference is kept.
* The *primary* reference prefers, in order: inside the grid, an original
  grid that is confirmed, an original grid that is proposed, a generated
  reference grid, and finally an original grid classified as unusable.
* Display strings are generated from the stored axis relationships and the
  axes' *current* labels. A copy of the text at computation time is kept in
  ``detail['display']`` only so superseded references can be shown later.
* After a grid change every reference on the sheet is recomputed. A changed
  relationship is flagged for review (unless it returns to the accepted one)
  and the superseded text is written to :class:`GridReferenceHistory`.
  Quantities are never touched: bill rows count linked entities only.
"""
from __future__ import annotations

import hashlib
import json
import math

from django.db import transaction
from django.db.models import Max

from core.models import BOQItem, Entity, EntityType, Project, Sheet

from .detection.assignment import (
    AxisLine,
    Family,
    SystemGeometry,
    assign_point,
    assign_polygon,
    assign_polyline,
    describe,
)
from .models import (
    GridAxis,
    GridCoverage,
    GridReference,
    GridReferenceHistory,
    GridSystem,
    GridVersion,
    IssuedReference,
    ReferenceIssue,
)

SOURCE_TEXT = {
    "original": "Original grid",
    "generated": "Generated reference grid",
    "none": "No grid reference",
}


# ---------------------------------------------------------------------------
# Geometry adapters
# ---------------------------------------------------------------------------
def _frame(sheet: Sheet) -> tuple[float, float]:
    return max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)


def _circular_mean_deg(angles: list[float], weights: list[float] | None = None) -> float:
    """Mean of undirected angles in [0, 180) using doubled-angle vectors."""
    if not angles:
        return 0.0
    use_weights = weights if weights is not None and len(weights) == len(angles) else [1.0] * len(angles)
    x = sum(w * math.cos(math.radians(2.0 * a)) for a, w in zip(angles, use_weights))
    y = sum(w * math.sin(math.radians(2.0 * a)) for a, w in zip(angles, use_weights))
    if abs(x) < 1e-12 and abs(y) < 1e-12:
        return angles[0] % 180.0
    return (math.degrees(math.atan2(y, x)) / 2.0) % 180.0


def system_geometry(system: GridSystem, axes: list[GridAxis], sheet: Sheet) -> SystemGeometry | None:
    width, height = _frame(sheet)
    live = [a for a in axes if a.verification != GridAxis.Verification.REJECTED]
    by_family: dict[int, list[GridAxis]] = {}
    for axis in live:
        by_family.setdefault(axis.family, []).append(axis)
    families = []
    for index in sorted(by_family, key=lambda k: (-len(by_family[k]), k))[:2]:
        rows = sorted(by_family[index], key=lambda a: (a.sort_order, str(a.id)))
        lines = [
            AxisLine(str(a.id), a.display_label, a.x0 * width, a.y0 * height, a.x1 * width, a.y1 * height, a.is_generated)
            for a in rows
        ]
        families.append(
            (
                index,
                Family(
                    lines,
                    angle=_circular_mean_deg(
                        [line.angle for line in lines],
                        [max(line.length, 1e-9) for line in lines],
                    ),
                ),
            )
        )
    families.sort(key=lambda pair: pair[0])  # keep the layout's order (letters first)
    if not families or sum(len(f.axes) for _, f in families) < 2:
        return None
    return SystemGeometry(str(system.id), [f for _, f in families], generated=system.is_generated)


def entity_shape(entity: Entity, sheet: Sheet) -> tuple[str, list[tuple[float, float]]] | None:
    width, height = _frame(sheet)
    category = entity.entity_type.category
    points = [(float(p[0]) * width, float(p[1]) * height) for p in (entity.points or []) if len(p) == 2]
    if category == EntityType.Category.AREA and len(points) >= 3:
        return "polygon", points
    if len(points) >= 2:
        return "linear", points
    if entity.x is None or entity.y is None:
        return None
    return "point", [(entity.x * width, entity.y * height)]


def _assign(geometry: SystemGeometry, kind: str, points, diagonal: float):
    if kind == "point":
        return assign_point(geometry, points[0][0], points[0][1], diagonal)
    if kind == "polygon":
        return assign_polygon(geometry, points, diagonal)
    return assign_polyline(geometry, points, diagonal)


# ---------------------------------------------------------------------------
# Serialisation
# ---------------------------------------------------------------------------
def _labels(geometry: SystemGeometry) -> list[list[str]]:
    return [[a.label for a in f.axes] for f in geometry.families]


def _ids(geometry: SystemGeometry) -> list[list[str]]:
    return [[a.id for a in f.axes] for f in geometry.families]


def _detail(assignment, geometry: SystemGeometry, display: str) -> dict:
    ids = _ids(geometry)
    bays = []
    if len(ids) == 2:
        for a, b in assignment.bays:
            bays.append({"a": [ids[0][a], ids[0][a + 1]], "b": [ids[1][b], ids[1][b + 1]]})
    return {
        "family_axes": ids,
        "ranges": [list(r) for r in assignment.ranges],
        "states": assignment.states,
        "aligned": list(assignment.aligned) if assignment.aligned else None,
        "bays": bays,
        "boundary_axes": [ids[f][k] for f, k in assignment.boundary_axes],
        "diagonal": assignment.diagonal,
        "outside": assignment.outside,
        "partly_outside": assignment.partly_outside,
        "endpoints": assignment.endpoints,
        "vertices": assignment.vertices[:50],
        "nearest": [
            {"axis_id": ids[n["family"]][n["axis"]], "distance_pt": n["distance_pt"]} for n in assignment.nearest
        ],
        "generated": geometry.generated,
        "display": display,
    }


def _signature(system_id: str, relation: str, detail: dict, labels_by_id: dict[str, str]) -> str:
    ids = detail["family_axes"]
    ranges = [[ids[f][lo], ids[f][hi]] for f, (lo, hi) in enumerate(detail["ranges"])]
    aligned = ids[detail["aligned"][0]][detail["aligned"][1]] if detail.get("aligned") else None
    involved = sorted({i for r in ranges for i in r} | ({aligned} if aligned else set()) | {i for b in detail["bays"] for i in b["a"] + b["b"]})
    payload = {
        "system": system_id,
        "relation": relation,
        "ranges": ranges,
        "states": detail["states"],
        "aligned": aligned,
        "bays": detail["bays"],
        "flags": [detail["outside"], detail["partly_outside"], detail["diagonal"]],
        "labels": {i: labels_by_id.get(i, "") for i in involved},
    }
    return hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()


class _Assignment:
    """Rebuild just enough of an assignment from a stored reference to describe it."""

    def __init__(self, detail: dict):
        self.ranges = [tuple(r) for r in detail["ranges"]]
        self.states = detail["states"]
        self.aligned = tuple(detail["aligned"]) if detail.get("aligned") else None
        self.outside = detail.get("outside", False)
        self.partly_outside = detail.get("partly_outside", False)
        self.diagonal = detail.get("diagonal", False)


def grid_text(ref: GridReference, labels_by_id: dict[str, str]) -> str:
    """Display text generated from the structured relationship and live labels."""
    detail = ref.detail or {}
    if not detail.get("family_axes"):
        return detail.get("display", "")
    labels = [[labels_by_id.get(i, "?") for i in family] for family in detail["family_axes"]]
    return describe(_Assignment(detail), labels, bool(detail.get("generated")))


def full_text(sheet: Sheet, text: str, entity: Entity | None = None, with_entity: bool = False) -> str:
    parts = [sheet.display_name]
    if with_entity and entity is not None:
        parts.append(f"{EntityType.Category(entity.entity_type.category).label} {entity.reference}")
    elif sheet.floor:
        parts.append(sheet.floor)
    parts.append(text or "No grid reference")
    return " | ".join(parts)


def _label_map(sheet_ids) -> dict[str, str]:
    return {str(a.id): a.display_label for a in GridAxis.objects.filter(sheet_id__in=sheet_ids)}


# ---------------------------------------------------------------------------
# Effective coverage (overrides change which grid is preferred)
# ---------------------------------------------------------------------------
def _unusable_systems(sheet: Sheet) -> set[str]:
    out: set[str] = set()
    for row in GridCoverage.objects.filter(sheet=sheet):
        if row.effective in (GridCoverage.Classification.UNUSABLE, GridCoverage.Classification.NONE):
            out.update(row.system_ids or [])
    return out


def _rank(system: GridSystem, assignment, unusable: set[str], area: float) -> tuple:
    outside = 2 if assignment.outside else 1 if assignment.partly_outside else 0
    if assignment.outside:
        # Outside every grid: the nearest grid is the useful one.
        distance = min(
            (
                max((p["distance_pt"] for p in vertex if p["state"] in ("before", "after")), default=0.0)
                for vertex in assignment.vertices
            ),
            default=0.0,
        )
        return (outside, distance, 0, area)
    if system.is_generated:
        source = 2
    elif str(system.id) in unusable:
        source = 3
    elif system.status == GridSystem.Status.CONFIRMED:
        source = 0
    else:
        source = 1
    return (outside, 0.0, source, area)


# ---------------------------------------------------------------------------
# Recalculation
# ---------------------------------------------------------------------------
def _live_systems(sheet: Sheet) -> list[tuple[GridSystem, SystemGeometry]]:
    systems = list(GridSystem.objects.filter(sheet=sheet).exclude(status=GridSystem.Status.REJECTED))
    axes_by_system: dict = {}
    for axis in GridAxis.objects.filter(system__in=systems):
        axes_by_system.setdefault(axis.system_id, []).append(axis)
    out = []
    for system in systems:
        geometry = system_geometry(system, axes_by_system.get(system.id, []), sheet)
        if geometry is not None:
            out.append((system, geometry))
    return out


def current_version(sheet: Sheet) -> int:
    return GridVersion.objects.filter(sheet=sheet).aggregate(n=Max("number"))["n"] or 0


def _compute(entity: Entity, sheet: Sheet, systems, unusable: set[str]) -> list[tuple[GridSystem, object, SystemGeometry]]:
    shape = entity_shape(entity, sheet)
    if shape is None or not systems:
        return []
    kind, points = shape
    width, height = _frame(sheet)
    diagonal = math.hypot(width, height)
    results = []
    for system, geometry in systems:
        assignment = _assign(geometry, kind, points, diagonal)
        region = system.region or [0, 0, 1, 1]
        area = max((region[2] - region[0]) * (region[3] - region[1]), 0.0) if len(region) == 4 else 1.0
        results.append((_rank(system, assignment, unusable, area), system, assignment, geometry))
    results.sort(key=lambda row: row[0])
    inside = [r for r in results if not r[2].outside]
    keep = inside or results[:1]
    return [(system, assignment, geometry) for _, system, assignment, geometry in keep]


def _history(ref: GridReference, reason: str, version: int, sheet: Sheet) -> None:
    detail = ref.detail or {}
    GridReferenceHistory.objects.create(
        entity_id=ref.entity_id,
        sheet=sheet,
        system_id=ref.system_id,
        system_source="generated" if detail.get("generated") else "original",
        grid_version=ref.grid_version,
        was_primary=ref.is_primary,
        display=(detail.get("display") or "")[:300],
        data={k: detail.get(k) for k in ("family_axes", "ranges", "states", "aligned", "bays", "outside", "partly_outside", "diagonal")}
        | {"relation": ref.relation, "superseded_in_version": version},
        reason=reason[:300],
    )


def _sync_entity(
    entity: Entity,
    sheet: Sheet,
    systems,
    unusable: set[str],
    labels_by_id: dict[str, str],
    *,
    reason: str,
    grid_change: bool,
    version: int,
) -> dict:
    stats = {"changed": 0, "flagged": 0, "created": 0, "removed": 0}
    existing = {str(r.system_id): r for r in GridReference.objects.filter(entity=entity)}
    old_primary = next((sid for sid, r in existing.items() if r.is_primary), None)
    computed = _compute(entity, sheet, systems, unusable)
    seen = set()
    for index, (system, assignment, geometry) in enumerate(computed):
        sid = str(system.id)
        seen.add(sid)
        display = describe(assignment, _labels(geometry), geometry.generated)
        detail = _detail(assignment, geometry, display)
        signature = _signature(sid, assignment.relation, detail, labels_by_id)
        ids = detail["family_axes"]
        ranges = detail["ranges"]
        fields = {
            "sheet": sheet,
            "is_primary": index == 0,
            "geometry_kind": assignment.geometry_kind,
            "relation": assignment.relation,
            "a_start_id": ids[0][ranges[0][0]],
            "a_end_id": ids[0][ranges[0][1]],
            "b_start_id": ids[1][ranges[1][0]] if len(ids) > 1 else None,
            "b_end_id": ids[1][ranges[1][1]] if len(ids) > 1 else None,
            "aligned_axis_id": ids[detail["aligned"][0]][detail["aligned"][1]] if detail["aligned"] else None,
            "detail": detail,
            "signature": signature,
            "grid_version": version,
        }
        ref = existing.get(sid)
        if ref is None:
            ref = GridReference(entity=entity, system=system, accepted_signature=signature, **fields)
            # A grid change that moves an entity onto a different primary grid needs a look.
            if grid_change and index == 0 and old_primary is not None and old_primary != sid:
                ref.status = GridReference.Status.REVIEW
                ref.review_reason = f"{reason} — now referenced to {system.name or 'another grid'}"[:300]
                stats["flagged"] += 1
            ref.save()
            stats["created"] += 1
            continue
        changed = ref.signature != signature
        primary_changed = ref.is_primary != fields["is_primary"]
        if not changed and not primary_changed:
            if ref.grid_version != version or ref.detail != detail:
                for key, value in fields.items():
                    setattr(ref, key, value)
                ref.save()
            continue
        if changed:
            _history(ref, reason, version, sheet)
            stats["changed"] += 1
        for key, value in fields.items():
            setattr(ref, key, value)
        if grid_change:
            if signature == ref.accepted_signature:
                ref.status = GridReference.Status.CURRENT
                ref.review_reason = ""
            elif changed:
                ref.status = GridReference.Status.REVIEW
                ref.review_reason = reason[:300]
                stats["flagged"] += 1
        else:
            # The surveyor moved or edited the entity: the new reference is theirs.
            ref.accepted_signature = signature
            ref.status = GridReference.Status.CURRENT
            ref.review_reason = ""
        ref.save()
    for sid, ref in existing.items():
        if sid not in seen:
            _history(ref, f"{reason} — reference to this grid removed", version, sheet)
            ref.delete()
            stats["removed"] += 1
    return stats


def recalculate_sheet(sheet: Sheet, reason: str = "Recalculated", *, grid_change: bool = True) -> dict:
    """Recompute every reference on a sheet. Returns change counts."""
    systems = _live_systems(sheet)
    unusable = _unusable_systems(sheet)
    labels = _label_map([sheet.id])
    version = current_version(sheet)
    totals = {"entities": 0, "changed": 0, "flagged": 0, "created": 0, "removed": 0}
    for entity in Entity.objects.filter(sheet=sheet).select_related("entity_type"):
        stats = _sync_entity(entity, sheet, systems, unusable, labels, reason=reason, grid_change=grid_change, version=version)
        totals["entities"] += 1
        for key, value in stats.items():
            totals[key] += value
    return totals


def recalculate_entity(entity: Entity, reason: str = "Marker edited") -> dict:
    sheet = entity.sheet
    return _sync_entity(
        entity,
        sheet,
        _live_systems(sheet),
        _unusable_systems(sheet),
        _label_map([sheet.id]),
        reason=reason,
        grid_change=False,
        version=current_version(sheet),
    )


def _axis_snapshot(axis: GridAxis) -> dict:
    return {
        "id": str(axis.id),
        "system_id": str(axis.system_id),
        "label": axis.display_label if (axis.normalised_label or axis.original_label) else "",
        "source": axis.source,
        "basis": axis.basis,
        "verification": axis.verification,
        "line": [round(axis.x0, 5), round(axis.y0, 5), round(axis.x1, 5), round(axis.y1, 5)],
    }


@transaction.atomic
def grid_changed(sheet: Sheet, action: str, *, user_change: bool = True) -> GridVersion:
    """Number a new grid version, then recompute and flag references."""
    number = current_version(sheet) + 1
    previous = GridVersion.objects.filter(sheet=sheet, number=number - 1).first()
    snapshot = [_axis_snapshot(a) for a in GridAxis.objects.filter(sheet=sheet).order_by("system_id", "family", "sort_order")]
    version = GridVersion.objects.create(sheet=sheet, number=number, action=action[:200], user_change=user_change, snapshot=snapshot)
    stats = recalculate_sheet(sheet, reason=action, grid_change=True)
    version.summary = {"axes": len(snapshot), "references": stats, "changes": _diff(previous.snapshot if previous else [], snapshot)}
    version.save(update_fields=["summary"])
    return version


def _diff(before: list[dict], after: list[dict]) -> dict:
    old = {a["id"]: a for a in before}
    new = {a["id"]: a for a in after}
    moved = [a["label"] or "?" for i, a in new.items() if i in old and old[i]["line"] != a["line"]]
    renamed = [f"{old[i]['label'] or '?'} → {a['label'] or '?'}" for i, a in new.items() if i in old and old[i]["label"] != a["label"]]
    return {
        "added": [a["label"] or "?" for i, a in new.items() if i not in old],
        "removed": [a["label"] or "?" for i, a in old.items() if i not in new],
        "moved": moved,
        "renamed": renamed,
    }


# ---------------------------------------------------------------------------
# Review
# ---------------------------------------------------------------------------
def accept(refs) -> int:
    count = 0
    for ref in refs:
        if ref.status != GridReference.Status.CURRENT or ref.accepted_signature != ref.signature:
            ref.status = GridReference.Status.CURRENT
            ref.review_reason = ""
            ref.accepted_signature = ref.signature
            ref.save(update_fields=["status", "review_reason", "accepted_signature", "computed_at"])
            count += 1
    return count


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------
def _focus_box(entity: Entity) -> list[float]:
    points = [p for p in (entity.points or []) if len(p) == 2]
    if points:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return [min(xs), min(ys), max(xs), max(ys)]
    if entity.x is None or entity.y is None:
        return [0, 0, 1, 1]
    return [entity.x, entity.y, entity.x, entity.y]


def reference_payload(ref: GridReference, labels: dict[str, str], entity: Entity | None = None) -> dict:
    entity = entity or ref.entity
    sheet = ref.sheet
    text = grid_text(ref, labels)
    detail = ref.detail or {}
    axis_ids = sorted({i for family in detail.get("family_axes", []) for i in family})
    involved = [
        i
        for i in (ref.a_start_id, ref.a_end_id, ref.b_start_id, ref.b_end_id, ref.aligned_axis_id)
        if i is not None
    ]
    return {
        "id": str(ref.id),
        "entity_id": str(ref.entity_id),
        "system_id": str(ref.system_id),
        "system_name": ref.system.name,
        "source": "generated" if detail.get("generated") else "original",
        "source_label": SOURCE_TEXT["generated" if detail.get("generated") else "original"],
        "system_status": ref.system.status,
        "is_primary": ref.is_primary,
        "geometry_kind": ref.geometry_kind,
        "relation": ref.relation,
        "grid_text": text,
        "full_text": full_text(sheet, text, entity),
        "entity_text": full_text(sheet, text, entity, with_entity=True),
        "axes": {
            "a_start": str(ref.a_start_id) if ref.a_start_id else None,
            "a_end": str(ref.a_end_id) if ref.a_end_id else None,
            "b_start": str(ref.b_start_id) if ref.b_start_id else None,
            "b_end": str(ref.b_end_id) if ref.b_end_id else None,
            "aligned": str(ref.aligned_axis_id) if ref.aligned_axis_id else None,
        },
        "highlight_axis_ids": sorted({str(i) for i in involved}),
        "system_axis_ids": axis_ids,
        "bays": detail.get("bays", []),
        "outside": detail.get("outside", False),
        "partly_outside": detail.get("partly_outside", False),
        "diagonal": detail.get("diagonal", False),
        "nearest": detail.get("nearest", []),
        "status": ref.status,
        "review_reason": ref.review_reason,
        "grid_version": ref.grid_version,
        "computed_at": ref.computed_at.isoformat(),
    }


def entity_context(entity: Entity) -> dict:
    sheet = entity.sheet
    drawing = sheet.drawing
    return {
        "entity_id": str(entity.id),
        "label": entity.reference,
        "type_code": entity.entity_type.code,
        "type_name": entity.entity_type.name,
        "category": entity.entity_type.category,
        "verification": entity.verification,
        "source": entity.source,
        "sheet_id": str(sheet.id),
        "drawing_id": str(drawing.id),
        "drawing_title": drawing.title or drawing.original_filename,
        "drawing_number": sheet.display_name,
        "revision": sheet.revision,
        "floor": sheet.floor,
        "page_number": sheet.page_number,
        "focus_box": _focus_box(entity),
        # Each occurrence counts once; walls and areas are not measured.
        "quantity": "1",
        "unit": entity.entity_type.default_unit,
        "x": entity.x,
        "y": entity.y,
        "points": entity.points or [],
    }


def references_for_entities(entities: list[Entity], include_history: bool = True) -> list[dict]:
    """Every entity with its primary reference, alternatives and history count."""
    if not entities:
        return []
    refs = list(
        GridReference.objects.filter(entity__in=entities).select_related("system", "sheet")
    )
    labels = _label_map({e.sheet_id for e in entities})
    by_entity: dict = {}
    for ref in refs:
        by_entity.setdefault(ref.entity_id, []).append(ref)
    history_counts: dict = {}
    if include_history:
        for row in GridReferenceHistory.objects.filter(entity_id__in=[e.id for e in entities]).values_list("entity_id", flat=True):
            history_counts[row] = history_counts.get(row, 0) + 1
    out = []
    for entity in entities:
        rows = sorted(by_entity.get(entity.id, []), key=lambda r: (not r.is_primary, r.system.sort_order))
        payloads = [reference_payload(r, labels, entity) for r in rows]
        primary = payloads[0] if payloads else None
        context = entity_context(entity)
        out.append(
            {
                **context,
                "primary": primary,
                "alternatives": payloads[1:],
                "grid_text": primary["grid_text"] if primary else "",
                "full_text": primary["full_text"] if primary else full_text(entity.sheet, "", entity),
                "entity_text": primary["entity_text"] if primary else full_text(entity.sheet, "", entity, with_entity=True),
                "reference_source": primary["source"] if primary else "none",
                "status": primary["status"] if primary else "missing",
                "history_count": history_counts.get(entity.id, 0),
            }
        )
    return out


def _entity_order(entity: Entity):
    return (entity.sheet.drawing.created_at, entity.sheet.page_number, entity.entity_type.code, entity.label, entity.created_at)


def item_references(item: BOQItem) -> dict:
    # Rejected occurrences keep their link as evidence but never count.
    entities = sorted(
        item.entities.exclude(verification=Entity.Verification.REJECTED).select_related(
            "sheet__drawing", "entity_type"
        ),
        key=_entity_order,
    )
    rows = references_for_entities(entities)
    return {
        "item_id": str(item.id),
        "code": item.code,
        "description": item.description,
        "unit": item.unit,
        "linked_count": len(rows),
        "effective_quantity": f"{item.effective_quantity:.3f}",
        "review_count": sum(1 for r in rows if r["status"] == "review"),
        "missing_count": sum(1 for r in rows if r["status"] == "missing"),
        "entities": rows,
    }


def item_summaries(item_ids) -> dict[str, dict]:
    """Compact per-row reference summary for the bill grid (one query set)."""
    entities = list(
        Entity.objects.filter(boq_item_id__in=item_ids)
        .exclude(verification=Entity.Verification.REJECTED)
        .select_related("sheet", "entity_type")
    )
    refs = {r.entity_id: r for r in GridReference.objects.filter(entity__in=entities, is_primary=True).select_related("sheet")}
    labels = _label_map({e.sheet_id for e in entities})
    out: dict[str, dict] = {}
    for entity in sorted(entities, key=lambda e: (e.sheet.page_number, e.label)):
        entry = out.setdefault(str(entity.boq_item_id), {"texts": [], "review": 0, "missing": 0, "generated": 0})
        ref = refs.get(entity.id)
        if ref is None:
            entry["missing"] += 1
            continue
        text = f"{entity.sheet.display_name} {grid_text(ref, labels)}"
        if text not in entry["texts"]:
            entry["texts"].append(text)
        if ref.status == GridReference.Status.REVIEW:
            entry["review"] += 1
        if (ref.detail or {}).get("generated"):
            entry["generated"] += 1
    return out


def entity_history(entity_id) -> list[dict]:
    return [
        {
            "id": row.id,
            "display": row.display,
            "system_source": row.system_source,
            "was_primary": row.was_primary,
            "grid_version": row.grid_version,
            "reason": row.reason,
            "superseded_at": row.superseded_at.isoformat(),
        }
        for row in GridReferenceHistory.objects.filter(entity_id=entity_id)[:100]
    ]


def version_payload(version: GridVersion) -> dict:
    return {
        "id": version.id,
        "number": version.number,
        "action": version.action,
        "user_change": version.user_change,
        "summary": version.summary,
        "axis_count": len(version.snapshot or []),
        "created_at": version.created_at.isoformat(),
    }


# ---------------------------------------------------------------------------
# Issues (frozen references)
# ---------------------------------------------------------------------------
@transaction.atomic
def issue_references(project: Project, title: str = "", note: str = "") -> ReferenceIssue:
    number = (ReferenceIssue.objects.filter(project=project).aggregate(n=Max("number"))["n"] or 0) + 1
    issue = ReferenceIssue.objects.create(project=project, number=number, title=title.strip()[:200] or f"Issue {number}", note=note.strip()[:500])
    entities = sorted(
        Entity.objects.filter(sheet__drawing__project=project, boq_item__isnull=False)
        .exclude(verification=Entity.Verification.REJECTED)
        .select_related(
            "sheet__drawing", "entity_type", "boq_item"
        ),
        key=_entity_order,
    )
    versions = {}
    for row in references_for_entities(entities):
        entity = next(e for e in entities if str(e.id) == row["entity_id"])
        sheet_id = entity.sheet_id
        if sheet_id not in versions:
            versions[sheet_id] = current_version(entity.sheet)
        primary = row["primary"]
        IssuedReference.objects.create(
            issue=issue,
            entity_id=entity.id,
            entity_label=entity.reference[:100],
            type_code=entity.entity_type.code,
            item_code=entity.boq_item.code,
            item_description=entity.boq_item.description[:500],
            drawing_title=row["drawing_title"][:200],
            sheet_number=row["drawing_number"][:50],
            revision=row["revision"][:50],
            floor=row["floor"][:100],
            grid_reference=row["grid_text"][:300],
            full_reference=row["full_text"][:500],
            reference_source=row["reference_source"],
            status=row["status"],
            grid_version=versions[sheet_id],
            data={"primary": primary, "x": entity.x, "y": entity.y, "points": entity.points or []},
        )
    return issue


def issue_payload(issue: ReferenceIssue, rows: bool = False) -> dict:
    data = {
        "id": str(issue.id),
        "number": issue.number,
        "title": issue.title,
        "note": issue.note,
        "created_at": issue.created_at.isoformat(),
        "count": issue.rows.count(),
    }
    if rows:
        data["rows"] = [
            {
                "entity_id": str(r.entity_id),
                "entity_label": r.entity_label,
                "type_code": r.type_code,
                "item_code": r.item_code,
                "item_description": r.item_description,
                "drawing_title": r.drawing_title,
                "sheet_number": r.sheet_number,
                "revision": r.revision,
                "floor": r.floor,
                "grid_reference": r.grid_reference,
                "full_reference": r.full_reference,
                "reference_source": r.reference_source,
                "status": r.status,
                "grid_version": r.grid_version,
            }
            for r in issue.rows.all()
        ]
    return data
