"""Day 5 measurement engine: persisted, traceable, dependency-aware quantities.

Flow for every measurement:

1. its builder collects typed inputs from *confirmed* evidence only (wall-run
   fields, confirmed dimension evidence, opening attributes, verified room
   boundaries, confirmed junctions) or documented manual inputs;
2. the versioned formula is evaluated with Decimal arithmetic and unit
   algebra; a missing input leaves the measurement *pending* (``net=None``);
3. deductions/additions are proposed from confirmed relationships (opening
   hosts, door interruptions) and only *approved* ones change ``net``;
4. rounding is applied once, to ``rounded_net``;
5. a revision is recorded whenever a value or status changes; a change to a
   verified value clears the verification (back to review) while issued
   snapshots stay untouched;
6. dependent measurements are recalculated in dependency order and the
   affected bill rows lose stale verifications.

Nothing in this module calls an AI model or writes a count quantity.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from core.measurement import deductions as deduction_rules
from core.measurement import expressions, formulas, junctions, profile as profile_rules, rooms
from core.measurement.graph import CycleError, DependencyGraph
from core.measurement.rounding import RoundingPolicy
from core.measurement.units import (
    BASE_UNIT,
    Quantity,
    UnitError,
    convert,
    display_unit,
    format_decimal,
    normalise_unit,
    quantity_type_of,
)
from core.models import (
    BOQItem,
    DeductionApproval,
    Entity,
    EntityType,
    Measurement,
    MeasurementAdjustment,
    MeasurementDependency,
    MeasurementInput,
    MeasurementProfile,
    MeasurementRevision,
    MeasurementSnapshot,
    OpeningHost,
    Project,
    RoomBoundary,
    Sheet,
    WallJunction,
    WallRun,
)
from core.services import measurement_sources as sources

ZERO = Decimal("0")
S = Measurement.Status
A = MeasurementAdjustment
WALL_KINDS = ("wall_area", "wall_volume")
ROOM_KINDS = ("room_floor", "room_ceiling", "room_skirting", "room_perimeter")
FACE_WORK_ITEMS = ("internal_plaster", "external_render", "internal_paint", "external_paint")


class MeasurementServiceError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "invalid"):
        super().__init__(message)
        self.status = status
        self.code = code


def measured_boq_enabled() -> bool:
    return bool(getattr(settings, "GRANDEE_ENABLE_MEASURED_BOQ", False))


def require_enabled() -> None:
    if not measured_boq_enabled():
        raise MeasurementServiceError(
            "Feature disabled: set GRANDEE_ENABLE_MEASURED_BOQ=1 to use measured quantities.",
            status=409,
            code="feature_disabled",
        )


def _d(value) -> str | None:
    return format_decimal(value) if value is not None else None


def _parse_decimal(value, name: str, *, allow_none=True, positive=False) -> Decimal | None:
    if value is None or value == "":
        if allow_none:
            return None
        raise MeasurementServiceError(f"{name} is required.")
    try:
        from core.measurement.units import to_decimal

        number = to_decimal(value, name)
    except UnitError as exc:
        raise MeasurementServiceError(str(exc))
    if number < 0 or (positive and number == 0):
        raise MeasurementServiceError(f"{name} must be {'greater than' if positive else 'at least'} zero.")
    if abs(number) >= Decimal("1e12"):
        raise MeasurementServiceError(f"{name} is too large.")
    return number


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------
def active_profile(project: Project) -> MeasurementProfile:
    profile = project.measurement_profiles.filter(is_active=True).order_by("created_at").first()
    if profile is None:
        profile, _ = MeasurementProfile.objects.get_or_create(
            project=project,
            name="Project measurement profile",
            defaults={
                "standard": "project",
                "rules": {},
                "notes": "Project-defined rules (neutral defaults). Not a published standard; review before issue.",
            },
        )
    return profile


def rules_for(profile: MeasurementProfile | None) -> dict:
    if profile is None:
        return profile_rules.default_rules()
    provider = profile_rules.STANDARD_PROVIDERS.get(profile.standard)
    if provider is None:
        raise MeasurementServiceError(f"Unknown measurement standard {profile.standard!r}.")
    base = provider.rules()
    merged = dict(base)
    for work_item, rule in (profile.rules or {}).items():
        merged[work_item] = {**merged.get(work_item, {}), **rule}
    return merged


def profile_payload(profile: MeasurementProfile) -> dict:
    return {
        "id": str(profile.id),
        "name": profile.name,
        "standard": profile.standard,
        "standards": [
            {"key": key, "label": provider.label, "available": provider.available}
            for key, provider in profile_rules.STANDARD_PROVIDERS.items()
        ],
        "version": profile.version,
        "rules": profile.rules or {},
        "effective_rules": rules_for(profile),
        "notes": profile.notes,
        "compliance_note": "Project-defined rules only. Grandee does not claim compliance with BESMM4 or any other standard.",
    }


@transaction.atomic
def update_profile(profile: MeasurementProfile, *, rules=None, name=None, standard=None, notes=None, by: str = "") -> dict:
    if standard is not None:
        if standard not in profile_rules.STANDARD_PROVIDERS:
            raise MeasurementServiceError("Unknown measurement standard.")
        provider = profile_rules.STANDARD_PROVIDERS[standard]
        if not provider.available:
            try:
                provider.rules()
            except profile_rules.ProfileError as exc:
                raise MeasurementServiceError(str(exc), status=409, code="standard_unavailable")
        profile.standard = standard
    if rules is not None:
        try:
            profile.rules = profile_rules.validate_rules(rules)
        except profile_rules.ProfileError as exc:
            raise MeasurementServiceError(str(exc))
    if name is not None and name.strip():
        profile.name = name.strip()[:120]
    if notes is not None:
        profile.notes = notes.strip()[:300]
    profile.version += 1
    profile.save()
    changes = recalculate_many(
        list(profile.measurements.exclude(status=S.SUPERSEDED).values_list("id", flat=True)),
        by=by,
        reason=f"Measurement profile changed to version {profile.version}",
    )
    return {"profile": profile_payload(profile), "changes": changes}


# ---------------------------------------------------------------------------
# Input collection
# ---------------------------------------------------------------------------
@dataclass
class InputRow:
    name: str
    label: str
    quantity_type: str
    unit: str
    value: Decimal | None
    source_kind: str
    source_ref: dict = field(default_factory=dict)
    evidence_ids: list = field(default_factory=list)
    sheet_id: str | None = None
    status: str = "confirmed"
    note: str = ""


@dataclass
class Built:
    formula_id: str
    formula_version: int
    tree: dict
    inputs: list[InputRow]
    explanation: str
    issues: list[dict] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    dependencies: list[tuple[str, str, str]] = field(default_factory=list)  # (kind, id, role)
    measurement_deps: list[str] = field(default_factory=list)


def _row_from_value(name, label, unit, resolved: dict, *, fallback_kind: str, sheet_id=None) -> InputRow:
    source = resolved.get("source") or {}
    kind = {"dimension": "dimension", "wall_run": "wall_run", "attribute": "opening"}.get(source.get("kind"), fallback_kind)
    evidence = [source["dimension_id"]] if source.get("dimension_id") else []
    status = {"confirmed": "confirmed", "missing": "missing", "conflicting": "conflicting"}[resolved["status"]]
    note = ""
    if resolved["status"] == "conflicting":
        note = "Confirmed sources disagree: " + "; ".join(
            f"{c.get('kind')} {format_decimal(c['value'])} m" for c in resolved.get("candidates", [])
        )
    elif resolved["status"] == "missing":
        note = "No confirmed value."
    return InputRow(
        name=name,
        label=label,
        quantity_type=quantity_type_of(unit),
        unit=unit,
        value=resolved["value"],
        source_kind=kind,
        source_ref={k: v for k, v in source.items() if k != "value" and not isinstance(v, Decimal)} if source else {"candidates": [
            {k: (format_decimal(v) if isinstance(v, Decimal) else v) for k, v in c.items()} for c in resolved.get("candidates", [])
        ]},
        evidence_ids=evidence,
        sheet_id=source.get("sheet_id") or sheet_id,
        status=status,
        note=note,
    )


def _wall_highlight(wall_run: WallRun) -> dict:
    return {"kind": "wall", "sheet_id": str(wall_run.sheet_id), "points": wall_run.points, "wall_run_id": str(wall_run.id)}


def wall_junction_rows(wall_run: WallRun) -> list[WallJunction]:
    return [
        j for j in WallJunction.objects.filter(sheet_id=wall_run.sheet_id).exclude(status=WallJunction.Status.REJECTED)
        if any(m.get("wall_id") == str(wall_run.id) for m in (j.members or []))
    ]


def basis_adjustment(wall_run: WallRun, basis_field: str) -> dict:
    """Confirmed junction adjustment (metres) for ``centreline``/``a``/``b``."""
    rows = wall_junction_rows(wall_run)
    confirmed = [j for j in rows if j.status == WallJunction.Status.CONFIRMED]
    unconfirmed = [j for j in rows if j.status == WallJunction.Status.PROPOSED and j.kind != "collinear"]
    member_ids = {m["wall_id"] for j in confirmed for m in j.members}
    walls = {
        str(w.id): {"thickness_m": w.thickness_m, "thickness_confirmed": w.thickness_confirmed}
        for w in WallRun.objects.filter(id__in=list(member_ids) or [wall_run.id])
    }
    walls.setdefault(str(wall_run.id), {"thickness_m": wall_run.thickness_m, "thickness_confirmed": wall_run.thickness_confirmed})
    adj = junctions.adjustments(
        walls,
        [{"key": j.key, "kind": j.kind, "members": j.members, "point_pt": j.point_pt, "through_wall_id": j.through_wall_id} for j in confirmed],
    )[str(wall_run.id)]
    return {
        "value": None if adj["pending"] else adj[basis_field],
        "entries": [e for e in adj["entries"] if e["field"] == basis_field],
        "notes": adj["notes"],
        "pending": adj["pending"],
        "unconfirmed": [{"id": str(j.id), "key": j.key, "kind": j.kind} for j in unconfirmed],
        "confirmed_ids": [str(j.id) for j in confirmed],
    }


def _face_field(measurement: Measurement) -> str:
    if measurement.basis == "centreline":
        return "centreline"
    return measurement.face or "a"


def build_wall(measurement: Measurement) -> Built:
    wall = measurement.wall_run
    if wall is None:
        raise MeasurementServiceError("The wall run for this measurement no longer exists.", status=409)
    basis_field = _face_field(measurement)
    length = sources.wall_value(wall, "length")
    built_inputs = [
        _row_from_value("length", "Confirmed wall length (centreline)", "m", length, fallback_kind="wall_run", sheet_id=str(wall.sheet_id)),
    ]
    adjustment = basis_adjustment(wall, basis_field)
    issues = []
    conflicts = []
    if adjustment["unconfirmed"]:
        issues.append({
            "code": "junction_unconfirmed",
            "blocking": True,
            "message": f"{len(adjustment['unconfirmed'])} detected junction(s) on this wall are not confirmed; corner/T/X overlaps may be double counted until reviewed.",
            "junctions": adjustment["unconfirmed"],
        })
    built_inputs.append(InputRow(
        name="junction_adjustment",
        label=f"Junction adjustment for {'the centreline' if basis_field == 'centreline' else 'face ' + basis_field.upper()}",
        quantity_type="length",
        unit="m",
        value=adjustment["value"],
        source_kind="junction",
        source_ref={"junction_ids": adjustment["confirmed_ids"], "entries": [
            {**e, "amount": format_decimal(e["amount"])} for e in adjustment["entries"]
        ], "notes": adjustment["notes"]},
        sheet_id=str(wall.sheet_id),
        status="derived" if adjustment["value"] is not None else "missing",
        note="; ".join(adjustment["notes"] or ["No confirmed junction adjustment (free ends)."]) if adjustment["value"] is not None else "; ".join(adjustment["pending"]),
    ))
    deps = [("wall_run", str(wall.id), "geometry")] + [("junction", jid, "adjustment") for jid in adjustment["confirmed_ids"]]
    for row in built_inputs:
        if row.status == "conflicting":
            conflicts.append({"code": "conflicting_input", "input": row.name, "message": row.note})
        for eid in row.evidence_ids:
            deps.append(("dimension", eid, row.name))

    # Variable heights (explicit segments only).
    segments = wall.height_segments or []
    if segments and wall.status == WallRun.Status.CONFIRMED:
        tree_args = []
        total_len = ZERO
        for index, seg in enumerate(segments, start=1):
            seg_len = sources._dec(seg.get("length_m"))
            seg_h = sources._dec(seg.get("height_m"))
            total_len += seg_len or ZERO
            built_inputs.append(InputRow(f"segment_{index}_length", f"Segment {index} length", "length", "m", seg_len, "wall_run",
                                         {"wall_run_id": str(wall.id), "field": f"height_segments[{index - 1}].length_m"},
                                         sheet_id=str(wall.sheet_id), status="confirmed" if seg_len is not None else "missing"))
            built_inputs.append(InputRow(f"segment_{index}_height", f"Segment {index} height", "length", "m", seg_h, "wall_run",
                                         {"wall_run_id": str(wall.id), "field": f"height_segments[{index - 1}].height_m"},
                                         sheet_id=str(wall.sheet_id), status="confirmed" if seg_h is not None else "missing"))
            tree_args.append({"op": "mul", "args": [{"op": "input", "name": f"segment_{index}_length"}, {"op": "input", "name": f"segment_{index}_height"}]})
        # Junction adjustments use the height of the segment at that end.
        for k, entry in enumerate(adjustment["entries"], start=1):
            seg_index = 1 if entry["end"] == "start" else len(segments)
            if entry["end"] == "interior":
                seg_index = 1
            built_inputs.append(InputRow(f"junction_{k}", f"Junction adjustment {k} ({entry['end']})", "length", "m", entry["amount"], "junction",
                                         {"junction_key": entry["junction_key"]}, sheet_id=str(wall.sheet_id), status="derived"))
            tree_args.append({"op": "mul", "args": [{"op": "input", "name": f"junction_{k}"}, {"op": "input", "name": f"segment_{seg_index}_height"}]})
        built_inputs = [row for row in built_inputs if row.name not in ("junction_adjustment",)]
        if length["value"] is not None and abs(total_len - length["value"]) > Decimal("0.001"):
            conflicts.append({
                "code": "height_segments_length_mismatch",
                "message": f"Height segments total {format_decimal(total_len)} m but the confirmed wall length is {format_decimal(length['value'])} m.",
            })
        if measurement.kind == "wall_volume":
            thickness = sources.wall_value(wall, "thickness")
            built_inputs.append(_row_from_value("thickness", "Confirmed wall thickness", "m", thickness, fallback_kind="wall_run", sheet_id=str(wall.sheet_id)))
            area_tree = tree_args[0] if len(tree_args) == 1 else {"op": "add", "args": tree_args}
            tree = {"op": "mul", "args": [area_tree, {"op": "input", "name": "thickness"}]}
            fid = "wall.gross_volume_segments"
        else:
            tree = tree_args[0] if len(tree_args) == 1 else {"op": "add", "args": tree_args}
            fid = "wall.gross_area_segments"
        # Segments replace the single length operand (kept above for the check).
        built_inputs = [row for row in built_inputs if row.name != "length"]
        return Built(fid, 1, expressions.validate(tree), built_inputs,
                     "Gross quantity = Σ (segment length × segment height) + junction adjustments × the adjoining segment height"
                     + (" × confirmed thickness." if measurement.kind == "wall_volume" else "."),
                     issues=issues, conflicts=conflicts, dependencies=deps)

    height = sources.wall_value(wall, "height")
    built_inputs.append(_row_from_value("height", "Confirmed wall height", "m", height, fallback_kind="wall_run", sheet_id=str(wall.sheet_id)))
    if measurement.kind == "wall_volume":
        thickness = sources.wall_value(wall, "thickness")
        built_inputs.append(_row_from_value("thickness", "Confirmed wall thickness", "m", thickness, fallback_kind="wall_run", sheet_id=str(wall.sheet_id)))
        formula = formulas.get("wall.gross_volume_adjusted", 1)
    else:
        formula = formulas.get("wall.gross_area_adjusted", 1)
    for row in built_inputs:
        if row.status == "conflicting" and not any(c.get("input") == row.name for c in conflicts):
            conflicts.append({"code": "conflicting_input", "input": row.name, "message": row.note})
        for eid in row.evidence_ids:
            if ("dimension", eid, row.name) not in deps:
                deps.append(("dimension", eid, row.name))
    return Built(formula.id, formula.version, formula.expression, built_inputs, formula.explanation,
                 issues=issues, conflicts=conflicts, dependencies=deps)


def _ring(raw) -> list:
    return rooms.parse_ring(raw)


def _boundary_geometry(boundary: RoomBoundary):
    outer = _ring(boundary.outer)
    holes = [
        rooms.Hole(ring=_ring(h.get("ring")), kind=h.get("kind", "excluded"), skirting=h.get("skirting"), label=h.get("label", ""))
        for h in (boundary.holes or [])
    ]
    return outer, holes


def build_room(measurement: Measurement) -> Built:
    boundary = measurement.room_boundary
    if boundary is None:
        raise MeasurementServiceError("The room boundary for this measurement no longer exists.", status=409)
    sheet_id = str(boundary.sheet_id) if boundary.sheet_id else None
    ref = {"room_boundary_id": str(boundary.id), "source": boundary.source, "version": boundary.version}
    deps = [("room_boundary", str(boundary.id), "boundary")]
    confirmed = boundary.status == RoomBoundary.Status.CONFIRMED
    issues = [] if confirmed else [{
        "code": "boundary_unconfirmed", "blocking": True,
        "message": "The internal room boundary is not confirmed yet.",
    }]
    outer, holes = _boundary_geometry(boundary)
    q = rooms.quantities(outer, holes, [])
    zone_index = measurement.spec.get("zone_index") if isinstance(measurement.spec, dict) else None
    if measurement.kind in ("room_floor", "room_ceiling"):
        if measurement.kind == "room_ceiling" and not boundary.ceiling_confirmed:
            outer_area = None
            holes_area = None
            status = "missing"
            note = "Ceiling geometry is not confirmed for this room."
        else:
            zones = boundary.zones or []
            if zone_index is not None:
                zone = zones[int(zone_index)]
                outer_area = rooms.area(_ring(zone.get("ring")))
                holes_area = ZERO
                note = f"Finish zone {zone.get('label') or zone_index}"
            else:
                outer_area = q.gross_floor_area
                zone_area = sum((rooms.area(_ring(z.get("ring"))) for z in zones), ZERO)
                holes_area = q.holes_area + zone_area
                note = "Whole room" + (" less separately measured finish zones" if zones else "")
            status = "confirmed" if confirmed else "derived"
        rows = [
            InputRow("outer_area", "Area inside the verified internal boundary", "area", "m2", outer_area, "room_boundary", ref, sheet_id=sheet_id,
                     status=status if outer_area is not None else "missing", note=note),
            InputRow("holes_area", "Excluded holes, voids, columns, courtyards" + (" and other finish zones" if (boundary.zones and zone_index is None) else ""),
                     "area", "m2", holes_area, "room_boundary", ref, sheet_id=sheet_id,
                     status=status if holes_area is not None else "missing"),
        ]
        formula = formulas.get("room.polygon_area", 1)
        return Built(formula.id, formula.version, formula.expression, rows, formula.explanation, issues=issues, dependencies=deps)
    # Perimeter / skirting.
    rows = [
        InputRow("outer_perimeter", "Perimeter of the verified internal boundary", "length", "m", q.outer_perimeter, "room_boundary", ref, sheet_id=sheet_id,
                 status="confirmed" if confirmed else "derived"),
        InputRow("hole_perimeter", "Perimeter of holes that take skirting (columns, courtyards)", "length", "m", q.hole_skirting_perimeter,
                 "room_boundary", ref, sheet_id=sheet_id, status="confirmed" if confirmed else "derived"),
    ]
    formula = formulas.get("room.perimeter", 1)
    explanation = formula.explanation
    if measurement.kind == "room_skirting":
        explanation += " Approved door openings and other approved interruptions are deducted; ordinary windows are not deducted."
    return Built(formula.id, formula.version, formula.expression, rows, explanation, issues=issues, dependencies=deps)


def build_custom(measurement: Measurement) -> Built:
    tree = expressions.validate(measurement.expression or {})
    rows = []
    deps = []
    measurement_deps = []
    for inp in measurement.inputs.all():
        if inp.source_kind == MeasurementInput.SourceKind.MEASUREMENT:
            ref_id = (inp.source_ref or {}).get("measurement_id")
            ref = Measurement.objects.filter(id=ref_id, project_id=measurement.project_id).first() if ref_id else None
            if ref is None:
                rows.append(InputRow(inp.name, inp.label, inp.quantity_type, inp.unit, None, "measurement", inp.source_ref, status="missing",
                                     note="The referenced measurement no longer exists."))
                continue
            value = convert(ref.net, ref.unit, inp.unit) if ref.net is not None else None
            rows.append(InputRow(inp.name, inp.label or ref.reference, quantity_type_of(ref.unit), inp.unit, value, "measurement",
                                 {"measurement_id": str(ref.id), "label": ref.reference, "net_unit": ref.unit},
                                 sheet_id=str(ref.sheet_id) if ref.sheet_id else None,
                                 status="derived" if value is not None else "missing",
                                 note="" if value is not None else f"{ref.reference} is pending."))
            measurement_deps.append(str(ref.id))
        else:
            rows.append(InputRow(inp.name, inp.label, inp.quantity_type, inp.unit, inp.value, inp.source_kind, inp.source_ref,
                                 inp.evidence_ids, str(inp.sheet_id) if inp.sheet_id else None,
                                 status=inp.status if inp.value is not None else "missing", note=inp.note))
            for eid in inp.evidence_ids or []:
                deps.append(("dimension", eid, inp.name))
    return Built(measurement.formula_id or "custom.expression", measurement.formula_version or 1, tree, rows,
                 "User-defined formula: " + expressions.to_text(tree), dependencies=deps, measurement_deps=measurement_deps)


BUILDERS = {
    "wall_area": build_wall,
    "wall_volume": build_wall,
    "room_floor": build_room,
    "room_ceiling": build_room,
    "room_skirting": build_room,
    "room_perimeter": build_room,
    "custom": build_custom,
}


# ---------------------------------------------------------------------------
# Adjustment proposals (opening deductions and skirting interruptions)
# ---------------------------------------------------------------------------
def _host_for_occurrence(occurrence_id) -> list[OpeningHost]:
    return list(
        OpeningHost.objects.filter(occurrence_id=occurrence_id)
        .exclude(status=OpeningHost.Status.DETACHED)
        .select_related("wall_run", "opening_entity__entity_type")
        .order_by("created_at", "id")
    )


def _primary_host(occurrence_id) -> OpeningHost | None:
    hosts = _host_for_occurrence(occurrence_id)
    if not hosts:
        return None

    def distance(host):
        nearest = (host.location_evidence or {}).get("nearest_on_wall") or {}
        value = nearest.get("distance_pt")
        return (value if isinstance(value, (int, float)) else 1e9, host.created_at)

    return sorted(hosts, key=distance)[0]


def _opening_dims(host: OpeningHost, cache: dict | None = None) -> tuple[dict, dict]:
    if cache is not None and host.id in cache:
        return cache[host.id]
    entity = host.opening_entity
    snapshot = (host.location_evidence or {}).get("attributes_snapshot") or {}
    dims = sources.opening_values(entity, snapshot)
    if cache is not None:
        cache[host.id] = dims
    return dims


def _invalidate(adj: MeasurementAdjustment, reason: str, *, stale: bool, by: str = "system") -> None:
    before = adjustment_snapshot(adj)
    was_approved = adj.status == A.Status.APPROVED
    adj.status = A.Status.STALE if stale else (A.Status.PROPOSED if adj.status in (A.Status.APPROVED, A.Status.STALE) else adj.status)
    adj.stale_reason = reason[:200]
    if was_approved:
        adj.approved_by = ""
        adj.approved_at = None
    adj.save()
    DeductionApproval.objects.create(adjustment=adj, action="invalidate", by=by, reason=reason[:300], before=before,
                                     after=adjustment_snapshot(adj), evidence_version=adj.evidence_version)


def sync_opening_deductions(measurement: Measurement, rules: dict) -> list[dict]:
    """Propose one deduction per hosted opening applicable to this measurement."""
    wall = measurement.wall_run
    rule = rules.get(measurement.work_item, {})
    issues: list[dict] = []
    if wall is None:
        return issues
    deduct = rule.get("deduct_openings", True)
    threshold = Decimal(str(rule.get("deduction_threshold_m2", "0") or "0"))
    face = measurement.face if measurement.basis != "centreline" else ""
    hosts = list(
        wall.opening_hosts.exclude(status=OpeningHost.Status.DETACHED)
        .select_related("opening_entity__entity_type", "opening_entity__sheet")
        .order_by("created_at", "id")
    )
    seen_keys = set()
    dims_cache: dict = {}
    thickness = sources.wall_value(wall, "thickness")["value"] if measurement.kind == "wall_volume" else None
    for host in hosts:
        faces = host.affects_faces or []
        if face and face not in faces and "both" not in faces:
            continue
        key = deduction_rules.opening_scope_key(host.occurrence_id, face)
        seen_keys.add(key)
        width, height = _opening_dims(host, dims_cache)
        entity = host.opening_entity
        adj = measurement.adjustments.filter(scope_key=key).first()
        dims_manual = bool(adj and (adj.dims_source or {}).get("manual"))
        version = f"{host.evidence_version}|{_d(width['value'])}|{_d(height['value'])}"
        category = host.opening_category or (entity.entity_type.category if entity else "opening")
        label = f"{category.title()} {entity.reference if entity else (host.location_evidence or {}).get('occurrence_reference', '')}".strip()
        primary = _primary_host(host.occurrence_id)
        spans_other = primary is not None and primary.id != host.id and primary.wall_run_id != wall.id
        if adj is None:
            adj = MeasurementAdjustment(
                measurement=measurement,
                kind=A.Kind.DEDUCTION,
                rule="opening",
                scope_key=key,
                occurrence_id=host.occurrence_id,
                position=measurement.adjustments.count(),
            )
        adj.label = label[:200]
        adj.opening_host = host
        adj.wall_run = wall
        adj.face = face
        adj.unit = measurement.unit
        if not dims_manual:
            adj.width = width["value"]
            adj.height = height["value"]
            adj.dims_source = {
                "width": {"status": width["status"], "source": _jsonable(width.get("source"))},
                "height": {"status": height["status"], "source": _jsonable(height.get("source"))},
                "manual": False,
            }
        adj.depth = thickness if measurement.kind == "wall_volume" else None
        # Quantity in the measurement unit.
        try:
            area = deduction_rules.area(adj.width, adj.height, adj.multiplier) if adj.width is not None and adj.height is not None else None
        except deduction_rules.DeductionError:
            area = None
        if measurement.kind == "wall_volume":
            adj.quantity = area * adj.depth if area is not None and adj.depth is not None else None
        else:
            adj.quantity = convert(area, "m2", measurement.unit) if area is not None else None
        previous_version = adj.evidence_version
        host_stale = host.status == OpeningHost.Status.STALE or bool(host.stale_reason) or entity is None
        if adj.pk is None:
            adj.evidence_version = version
            adj.status = A.Status.STALE if host_stale else A.Status.PROPOSED
            adj.stale_reason = host.stale_reason if host_stale else ""
            adj.save()
            DeductionApproval.objects.create(adjustment=adj, action="propose", by="system", reason="Proposed from confirmed opening host",
                                             after=adjustment_snapshot(adj), evidence_version=version)
        else:
            if host_stale and adj.status not in (A.Status.STALE, A.Status.REJECTED, A.Status.EXCLUDED):
                _invalidate(adj, host.stale_reason or "opening_removed", stale=True)
            elif not host_stale and adj.status == A.Status.STALE:
                adj.status = A.Status.PROPOSED
                adj.stale_reason = ""
            elif previous_version and previous_version != version and adj.status == A.Status.APPROVED and not dims_manual:
                adj.evidence_version = version
                adj.save()
                _invalidate(adj, "opening resized or reassigned", stale=False)
            adj.evidence_version = version
            adj.save()
        if not deduct and adj.status in (A.Status.PROPOSED,):
            adj.status = A.Status.EXCLUDED
            adj.reason = "The measurement rule does not deduct openings."
            adj.save()
        if spans_other and adj.status == A.Status.PROPOSED:
            adj.status = A.Status.EXCLUDED
            adj.reason = f"The opening is also hosted by wall {primary.wall_run.reference}; it is deducted once, on its primary host."
            adj.save()
        if area is not None and threshold > 0 and convert(area, "m2", "m2") < threshold and adj.status == A.Status.PROPOSED:
            adj.status = A.Status.EXCLUDED
            adj.reason = f"Below the profile deduction threshold of {format_decimal(threshold)} m²."
            adj.save()
    # Openings no longer hosted keep their history as stale adjustments.
    for adj in measurement.adjustments.filter(rule="opening").exclude(scope_key__in=seen_keys):
        if adj.status not in (A.Status.STALE, A.Status.REJECTED):
            _invalidate(adj, "opening_removed_or_reassigned", stale=True)
    issues.extend(_overlap_issues(measurement, hosts, dims_cache))
    return issues


def _jsonable(value):
    if isinstance(value, Decimal):
        return format_decimal(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _overlap_issues(measurement: Measurement, hosts: list[OpeningHost], dims_cache: dict | None = None) -> list[dict]:
    wall = measurement.wall_run
    length = sources.wall_value(wall, "length")["value"] if wall is not None else None
    boxes = []
    for host in hosts:
        nearest = (host.location_evidence or {}).get("nearest_on_wall") or {}
        fraction = nearest.get("along_fraction")
        width, _height = _opening_dims(host, dims_cache)
        if fraction is None or length is None or width["value"] is None:
            continue
        centre = Decimal(str(fraction)) * length
        half = width["value"] / 2
        entity = host.opening_entity
        sill = sources._dec(((entity.attributes or {}).get("sill_height_m") or {}).get("value")) if entity else None
        head = None
        _w, h = _opening_dims(host, dims_cache)
        if sill is not None and h["value"] is not None:
            head = sill + h["value"]
        boxes.append(deduction_rules.ElevationBox(str(host.occurrence_id), float(centre - half), float(centre + half),
                                                  float(sill) if sill is not None else None, float(head) if head is not None else None))
    pairs = deduction_rules.overlapping(boxes)
    if not pairs:
        return []
    return [{
        "code": "overlapping_openings",
        "blocking": True,
        "conflict": True,
        "message": "Openings overlap on the wall elevation; check their positions and sizes before approving deductions.",
        "pairs": [list(p) for p in pairs],
    }]


def sync_skirting_interruptions(measurement: Measurement, rules: dict) -> list[dict]:
    """Propose door interruptions for skirting from doors hosted on adjacent walls."""
    rule = rules.get("skirting", {})
    boundary = measurement.room_boundary
    if boundary is None or not rule.get("deduct_door_openings", True):
        return []
    wall_ids = set(str(w) for w in (boundary.evidence or {}).get("adjacent_wall_run_ids", []))
    if not wall_ids:
        return []
    hosts = OpeningHost.objects.filter(wall_run_id__in=list(wall_ids)).exclude(status=OpeningHost.Status.DETACHED).select_related(
        "opening_entity__entity_type"
    )
    seen = set()
    for host in hosts:
        if host.opening_category != EntityType.Category.DOOR and not rule.get("deduct_windows", False):
            continue  # ordinary windows never interrupt skirting automatically
        key = f"interruption:{host.occurrence_id}"
        if key in seen:
            continue
        seen.add(key)
        width, _h = _opening_dims(host)
        adj = measurement.adjustments.filter(scope_key=key).first()
        if adj is None:
            adj = MeasurementAdjustment(measurement=measurement, kind=A.Kind.DEDUCTION, rule="door_interruption", scope_key=key,
                                        occurrence_id=host.occurrence_id, unit="m", position=measurement.adjustments.count())
        manual = bool((adj.dims_source or {}).get("manual"))
        adj.opening_host = host
        adj.wall_run = host.wall_run
        entity = host.opening_entity
        adj.label = f"Door {entity.reference if entity else ''}".strip()[:200]
        if not manual:
            adj.width = width["value"]
            adj.dims_source = {"width": {"status": width["status"], "source": _jsonable(width.get("source"))}, "manual": False}
        adj.quantity = adj.width * adj.multiplier if adj.width is not None else None
        version = f"{host.evidence_version}|{_d(width['value'])}"
        stale = host.status == OpeningHost.Status.STALE or entity is None
        if adj.pk is None:
            adj.status = A.Status.STALE if stale else A.Status.PROPOSED
            adj.evidence_version = version
            adj.save()
            DeductionApproval.objects.create(adjustment=adj, action="propose", by="system", reason="Door on an adjoining wall",
                                             after=adjustment_snapshot(adj), evidence_version=version)
        else:
            if stale and adj.status not in (A.Status.STALE, A.Status.REJECTED, A.Status.EXCLUDED):
                _invalidate(adj, host.stale_reason or "opening_removed", stale=True)
            elif adj.evidence_version != version and adj.status == A.Status.APPROVED and not manual:
                adj.evidence_version = version
                adj.save()
                _invalidate(adj, "door resized or reassigned", stale=False)
            adj.evidence_version = version
            adj.save()
    return []


# ---------------------------------------------------------------------------
# Recalculation
# ---------------------------------------------------------------------------
def _measurement_snapshot(m: Measurement) -> dict:
    return {
        "gross": _d(m.gross),
        "deductions": _d(m.deductions),
        "additions": _d(m.additions),
        "net": _d(m.net),
        "projected_net": _d(m.projected_net),
        "rounded_net": _d(m.rounded_net),
        "status": m.status,
        "missing_inputs": list(m.missing_inputs or []),
        "formula": f"{m.formula_id}@{m.formula_version}",
    }


def adjustment_snapshot(adj: MeasurementAdjustment) -> dict:
    return {
        "status": adj.status,
        "width": _d(adj.width),
        "height": _d(adj.height),
        "depth": _d(adj.depth),
        "multiplier": adj.multiplier,
        "quantity": _d(adj.quantity),
        "face": adj.face,
        "manual": bool((adj.dims_source or {}).get("manual")),
    }


def _store_inputs(measurement: Measurement, rows: list[InputRow]) -> None:
    existing = {inp.name: inp for inp in measurement.inputs.all()}
    for inp in existing.values():
        inp._loaded_signature = (inp.label, inp.quantity_type, inp.unit, inp.value, inp.source_kind, inp.source_ref, inp.evidence_ids,
                                 str(inp.sheet_id) if inp.sheet_id else None, inp.status, inp.note, inp.position)
    keep = set()
    for position, row in enumerate(rows):
        keep.add(row.name)
        inp = existing.get(row.name)
        if inp is not None and inp.source_kind == MeasurementInput.SourceKind.MANUAL and measurement.kind != "custom":
            continue  # a documented manual override stays until removed
        if inp is None:
            inp = MeasurementInput(measurement=measurement, name=row.name)
        inp.label = row.label[:200]
        inp.quantity_type = row.quantity_type
        inp.unit = row.unit
        inp.value = row.value
        inp.source_kind = row.source_kind
        inp.source_ref = _jsonable(row.source_ref)
        inp.evidence_ids = row.evidence_ids
        inp.sheet_id = row.sheet_id
        inp.status = row.status
        inp.note = row.note[:300]
        inp.position = position
        signature = (inp.label, inp.quantity_type, inp.unit, inp.value, inp.source_kind, inp.source_ref, inp.evidence_ids,
                     str(inp.sheet_id) if inp.sheet_id else None, inp.status, inp.note, inp.position)
        if inp.pk is not None and getattr(inp, "_loaded_signature", None) == signature:
            continue
        inp.save()
    if measurement.kind != "custom":
        for name, inp in existing.items():
            if name not in keep and inp.source_kind != MeasurementInput.SourceKind.MANUAL:
                inp.delete()


def _env(measurement: Measurement, rows: list[InputRow]) -> dict:
    stored = {inp.name: inp for inp in measurement.inputs.all()}
    env = {}
    for row in rows:
        inp = stored.get(row.name)
        if inp is not None and inp.source_kind == MeasurementInput.SourceKind.MANUAL and measurement.kind != "custom":
            env[row.name] = Quantity(inp.value, inp.unit) if inp.value is not None else None
        else:
            env[row.name] = Quantity(row.value, row.unit) if row.value is not None else None
    return env


def _sync_dependencies(measurement: Measurement, built: Built) -> None:
    wanted = {(kind, str(sid), role) for kind, sid, role in built.dependencies}
    wanted |= {("measurement", mid, "input") for mid in built.measurement_deps}
    current = {(d.source_kind, d.source_id, d.role): d for d in measurement.dependencies.all()}
    for key, dep in current.items():
        if key not in wanted:
            dep.delete()
    for kind, sid, role in wanted:
        if (kind, sid, role) in current:
            continue
        MeasurementDependency.objects.create(
            measurement=measurement,
            depends_on_id=sid if kind == "measurement" else None,
            source_kind=kind,
            source_id=sid,
            role=role,
        )


def _explain(m: Measurement, built: Built, gross, approved_ded, approved_add, net, rows, unit_label) -> str:
    lines = [built.explanation]
    values = ", ".join(
        f"{row.label.lower()} = {format_decimal(row.value)} {display_unit(row.unit)}" if row.value is not None
        else f"{row.label.lower()} = pending ({row.status})"
        for row in rows
    )
    if values:
        lines.append(f"Inputs: {values}.")
    if gross is None:
        lines.append("Result pending: a required input is missing or conflicting, so no quantity is calculated (not zero).")
        return " ".join(lines)
    lines.append(f"Gross = {format_decimal(gross)} {unit_label}.")
    adjustments = list(m.adjustments.all())
    approved = [a for a in adjustments if a.status == A.Status.APPROVED]
    if approved:
        parts = []
        for adj in approved:
            sign = "−" if adj.kind == A.Kind.DEDUCTION else "+"
            dims = ""
            if adj.width is not None and adj.height is not None:
                dims = f" ({format_decimal(adj.width)} × {format_decimal(adj.height)}"
                dims += f" × {format_decimal(adj.depth)}" if adj.depth is not None else ""
                dims += f" × {adj.multiplier}" if adj.multiplier != 1 else ""
                dims += ")"
            elif adj.width is not None:
                dims = f" ({format_decimal(adj.width)} m)"
            parts.append(f"{sign} {adj.label or adj.rule}{dims} = {format_decimal(adj.quantity)} {unit_label}")
        lines.append("Approved adjustments: " + "; ".join(parts) + ".")
    pending = [a for a in adjustments if a.status in (A.Status.PROPOSED, A.Status.STALE)]
    if pending:
        lines.append(f"{len(pending)} adjustment(s) awaiting review are not applied.")
    if net is not None:
        lines.append(
            f"Net = {format_decimal(gross)} − {format_decimal(approved_ded)} + {format_decimal(approved_add)} = {format_decimal(net)} {unit_label}."
        )
    return " ".join(lines)


def _compute_status(m: Measurement, *, missing, conflicts, issues, changed_net: bool, manual: bool) -> str:
    if m.status in (S.EXCLUDED, S.SUPERSEDED):
        return m.status
    if conflicts:
        return S.CONFLICTING
    if missing or m.gross is None:
        return S.PENDING_MEASUREMENT
    open_adjustments = m.adjustments.filter(status__in=[A.Status.PROPOSED, A.Status.STALE]).exists()
    blocking = any(issue.get("blocking") for issue in issues)
    if m.verified_at is not None and not changed_net and not open_adjustments and not blocking and m.verified_net == m.net:
        return S.VERIFIED
    if manual:
        return S.MANUALLY_ADJUSTED
    return S.PENDING_VERIFICATION


def recalculate(measurement: Measurement, *, by: str = "system", reason: str = "", rules: dict | None = None) -> dict:
    """Rebuild inputs, re-evaluate and store one measurement (see module docs)."""
    m = Measurement.objects.select_for_update().get(pk=measurement.pk)
    if m.status == S.SUPERSEDED:
        return {"id": str(m.id), "changed": False, "status": m.status}
    before = _measurement_snapshot(m)
    rules = rules if rules is not None else rules_for(m.profile)
    builder = BUILDERS.get(m.kind)
    if builder is None:
        raise MeasurementServiceError(f"Unknown measurement kind {m.kind}.")
    try:
        built = builder(m)
    except rooms.RoomGeometryError as exc:
        raise MeasurementServiceError(str(exc))
    _store_inputs(m, built.inputs)
    _sync_dependencies(m, built)
    issues = list(built.issues)
    conflicts = list(built.conflicts)
    if m.kind in WALL_KINDS:
        issues += sync_opening_deductions(m, rules)
        if m.work_item == "masonry_unclassified":
            issues.append({"code": "material_unclassified", "blocking": True,
                           "message": "Wall material is not confirmed; this wall is not assumed to be blockwork."})
    elif m.kind == "room_skirting":
        sync_skirting_interruptions(m, rules)
    conflicts += [i for i in issues if i.get("conflict")]
    env = _env(m, built.inputs)
    unit = m.unit
    try:
        result = formulas.evaluate_tree(
            formula_id=built.formula_id, formula_version=built.formula_version, tree=built.tree, unit=unit, inputs=env,
            explanation=built.explanation,
        )
    except expressions.ExpressionError as exc:
        conflicts.append({"code": "incompatible_units", "message": str(exc)})
        result = formulas.MeasurementResult(built.formula_id, built.formula_version, m.quantity_type, unit, "pending", None, steps=[str(exc)])
    gross = result.gross
    if gross is not None and gross < 0:
        conflicts.append({"code": "negative_gross", "message": "The gross quantity is negative; check the inputs and junction adjustments."})
        gross = None
    approved_ded = approved_add = pending_ded = pending_add = ZERO
    manual_adjusted = False
    for adj in m.adjustments.all():
        if adj.quantity is None:
            continue
        q = adj.quantity if adj.unit == unit else convert(adj.quantity, adj.unit, unit)
        if adj.status == A.Status.APPROVED:
            if adj.kind == A.Kind.DEDUCTION:
                approved_ded += q
            else:
                approved_add += q
            if adj.rule == "manual" or (adj.dims_source or {}).get("manual"):
                manual_adjusted = True
        elif adj.status == A.Status.PROPOSED:
            if adj.kind == A.Kind.DEDUCTION:
                pending_ded += q
            else:
                pending_add += q
    net = projected = None
    if gross is not None:
        if approved_ded > gross + approved_add:
            conflicts.append({"code": "deductions_exceed_gross", "message": "Approved deductions exceed the gross quantity plus additions."})
        else:
            net = gross - approved_ded + approved_add
            projected = gross - approved_ded - pending_ded + approved_add + pending_add
            if projected < 0:
                projected = None
    manual_inputs = m.inputs.filter(source_kind=MeasurementInput.SourceKind.MANUAL).exists() and m.kind != "custom"
    policy = RoundingPolicy.from_dict((rules.get(m.work_item) or {}).get("rounding") or m.rounding, unit)
    m.gross = gross
    m.deductions = approved_ded
    m.additions = approved_add
    m.net = net
    m.projected_net = projected
    m.rounded_net = policy.apply(net) if net is not None else None
    m.rounding = policy.as_dict()
    m.formula_id = built.formula_id
    m.formula_version = built.formula_version
    m.missing_inputs = list(result.missing)
    m.issues = issues + [c for c in conflicts if c not in issues]
    m.trace = {"steps": result.steps, "inputs": result.inputs, "tree": built.tree, "formula_text": expressions.to_text(built.tree)}
    m.explanation = _explain(m, built, gross, approved_ded, approved_add, net, built.inputs, display_unit(unit))
    changed_net = before["net"] != _d(net)
    if changed_net and m.verified_at is not None:
        m.verified_at = None
        m.verified_by = ""
        m.verified_net = None
    m.status = _compute_status(m, missing=result.missing, conflicts=conflicts, issues=issues, changed_net=changed_net,
                               manual=manual_inputs or manual_adjusted)
    m.calculated_at = timezone.now()
    after = _measurement_snapshot(m)
    changed = before != after
    if changed:
        m.version += 1
    m.save()
    if changed:
        MeasurementRevision.objects.create(
            measurement=m, version=m.version, action="recalculate", before=before, after=after, reason=reason[:300], by=by[:120]
        )
    if changed_net and m.boq_item_id:
        item = BOQItem.objects.filter(id=m.boq_item_id).first()
        if item is not None:
            item.invalidate_verification()
    return {
        "id": str(m.id),
        "label": m.reference,
        "work_item": m.work_item,
        "changed": changed,
        "before": before,
        "after": after,
        "boq_item_id": str(m.boq_item_id) if m.boq_item_id else None,
    }


def project_graph(project_id) -> DependencyGraph:
    edges = MeasurementDependency.objects.filter(
        measurement__project_id=project_id, depends_on__isnull=False
    ).values_list("measurement_id", "depends_on_id")
    return DependencyGraph((str(a), str(b)) for a, b in edges)


def recalculate_many(ids, *, by: str = "system", reason: str = "") -> list[dict]:
    ids = [str(i) for i in ids]
    if not ids:
        return []
    project_id = Measurement.objects.filter(id=ids[0]).values_list("project_id", flat=True).first()
    graph = project_graph(project_id)
    targets = set(ids) | set(graph.downstream(ids))
    try:
        order = graph.order(targets)
    except CycleError as exc:
        raise MeasurementServiceError(str(exc), status=409, code="circular_dependency")
    changes = []
    with transaction.atomic():
        for mid in order:
            m = Measurement.objects.filter(id=mid).first()
            if m is not None:
                changes.append(recalculate(m, by=by, reason=reason))
    return changes


def measurements_for_source(kind: str, source_id) -> list[str]:
    ids = set(
        str(v) for v in MeasurementDependency.objects.filter(source_kind=kind, source_id=str(source_id)).values_list("measurement_id", flat=True)
    )
    if kind == "wall_run":
        ids |= {str(v) for v in Measurement.objects.filter(wall_run_id=source_id).values_list("id", flat=True)}
    if kind == "room_boundary":
        ids |= {str(v) for v in Measurement.objects.filter(room_boundary_id=source_id).values_list("id", flat=True)}
    if kind == "opening":
        ids |= {str(v) for v in MeasurementAdjustment.objects.filter(occurrence_id=source_id).values_list("measurement_id", flat=True)}
        # Hosted on a wall that has measurements but no adjustment yet (new host).
        wall_ids = OpeningHost.objects.filter(occurrence_id=source_id).values_list("wall_run_id", flat=True)
        ids |= {str(v) for v in Measurement.objects.filter(wall_run_id__in=list(wall_ids)).values_list("id", flat=True)}
    return sorted(ids)


# ---------------------------------------------------------------------------
# Hooks from other services
# ---------------------------------------------------------------------------
def on_occurrence_changed(entity: Entity, reason: str) -> list[dict]:
    """An opening moved, was resized, removed or reassigned."""
    ids = measurements_for_source("opening", entity.id)
    if not ids:
        return []
    return recalculate_many(ids, by="system", reason=f"Opening {entity.reference}: {reason}")


def on_hosts_changed(occurrence_id, reason: str = "opening host changed") -> list[dict]:
    """An opening was hosted, re-hosted, detached or restored on a wall."""
    ids = measurements_for_source("opening", occurrence_id)
    return recalculate_many(ids, by="system", reason=reason) if ids else []


def on_wall_changed(wall_run: WallRun, reason: str) -> list[dict]:
    ids = measurements_for_source("wall_run", wall_run.id)
    return recalculate_many(ids, by="system", reason=f"Wall {wall_run.reference}: {reason}") if ids else []


# ---------------------------------------------------------------------------
# Creating measurements
# ---------------------------------------------------------------------------
def _scope_conflict(project, scope_key: str) -> Measurement | None:
    return Measurement.objects.filter(project=project, scope_key=scope_key).exclude(status=S.SUPERSEDED).first()


def get_or_create_measurement(project, *, scope_key: str, defaults: dict) -> tuple[Measurement, bool]:
    existing = _scope_conflict(project, scope_key)
    if existing is not None:
        return existing, False
    try:
        with transaction.atomic():
            m = Measurement.objects.create(project=project, scope_key=scope_key, **defaults)
    except IntegrityError:
        existing = _scope_conflict(project, scope_key)
        if existing is None:
            raise
        return existing, False
    MeasurementRevision.objects.create(measurement=m, version=1, action="create", after={"scope_key": scope_key}, by="system")
    return m, True


def wall_spec(wall: WallRun) -> dict:
    thickness = sources.wall_value(wall, "thickness")["value"]
    return {
        "material": wall.material if wall.material_confirmed else "",
        "material_confirmed": wall.material_confirmed,
        "thickness_mm": format_decimal(thickness * 1000) if thickness is not None else "",
        "floor": wall.sheet.floor,
        "building": wall.sheet.building,
        "wall_type": wall.wall_type,
        "position": wall.position,
        "specification": wall.specification,
    }


def ensure_wall_measurements(wall: WallRun, *, work_items=None, profile: MeasurementProfile | None = None) -> list[Measurement]:
    """Create (once) and recalculate the measurements a confirmed wall supports.

    Blockwork needs a confirmed material; otherwise the wall becomes an
    ``masonry_unclassified`` review measurement. Face finishes need the face
    sides (internal/external) to be set; every applicable face is measured
    independently and never doubled automatically.
    """
    project = wall.sheet.drawing.project
    profile = profile or active_profile(project)
    rules = rules_for(profile)
    if wall.status != WallRun.Status.CONFIRMED or (wall.metadata or {}).get("superseded_by_split"):
        return []
    wanted = set(work_items) if work_items else {"blockwork", "internal_plaster", "external_render", "internal_paint", "external_paint"}
    spec = wall_spec(wall)
    created: list[Measurement] = []
    base = {"profile": profile, "wall_run": wall, "sheet": wall.sheet, "spec": spec, "origin": Measurement.Origin.GENERATED}
    if "blockwork" in wanted or "wall_volume" in wanted:
        is_block = wall.material_confirmed and "block" in (wall.material or "").lower()
        if wall.material_confirmed and wall.material:
            work_item = "blockwork" if is_block else f"masonry:{wall.material.strip().lower()[:40]}"
        else:
            work_item = "masonry_unclassified"
        for wi, kind, unit, qtype in (("blockwork", "wall_area", "m2", "area"), ("wall_volume", "wall_volume", "m3", "volume")):
            if wi not in wanted:
                continue
            item_name = work_item if wi == "blockwork" else ("wall_volume" if work_item != "masonry_unclassified" else "masonry_unclassified_volume")
            # Reclassification supersedes the previous scope so totals never double.
            for old in Measurement.objects.filter(wall_run=wall, kind=kind, basis="centreline").exclude(status=S.SUPERSEDED).exclude(work_item=item_name):
                supersede(old, reason="Wall material reclassified")
            m, is_new = get_or_create_measurement(project, scope_key=f"wall:{wall.id}:{kind}:{item_name}", defaults={
                **base, "work_item": item_name, "kind": kind, "label": f"{wall.reference} {item_name.replace('_', ' ')}",
                "quantity_type": qtype, "unit": unit, "formula_id": "wall.gross_area_adjusted", "basis": "centreline", "face": "",
            })
            created.append((m, is_new, spec))
    sides = {"a": wall.face_a_side, "b": wall.face_b_side}
    finish_rules = {k: v for k, v in rules.items() if v.get("basis") == "face"}
    for work_item, rule in finish_rules.items():
        if work_item not in wanted and not (work_items is None and work_item not in profile_rules.DEFAULT_RULES):
            continue
        target = rule.get("faces", "internal")
        for face, side in sides.items():
            applies = (
                (target in ("internal", "external") and side == target)
                or target == "both"
                or target == face
            )
            if not applies:
                continue
            m, is_new = get_or_create_measurement(project, scope_key=f"wall:{wall.id}:face:{face}:{work_item}", defaults={
                **base, "work_item": work_item, "kind": "wall_area", "label": f"{wall.reference} face {face.upper()} {work_item.replace('_', ' ')}",
                "quantity_type": "area", "unit": rule.get("unit", "m2"), "formula_id": "wall.gross_area_adjusted", "basis": "face", "face": face,
                "spec": {**spec, "face_side": side},
            })
            created.append((m, is_new, {**spec, "face_side": side}))
    return _finish_ensure(created, rules, "Measurement generated from confirmed wall")


def _finish_ensure(created: list, rules: dict, reason: str) -> list[Measurement]:
    """Calculate new measurements; existing ones are kept current by the change
    hooks, so they only get their grouping specification refreshed."""
    out = []
    for m, is_new, spec in created:
        if not is_new and (m.spec or {}) != spec and m.status != S.SUPERSEDED:
            m.spec = spec
            m.save(update_fields=["spec", "updated_at"])
        if is_new or m.calculated_at is None:
            recalculate(m, reason=reason, rules=rules)
            m = Measurement.objects.get(pk=m.pk)
        out.append(m)
    return out


def supersede(m: Measurement, *, reason: str, by: str = "system") -> None:
    before = _measurement_snapshot(m)
    m.status = S.SUPERSEDED
    m.superseded_reason = reason[:200]
    m.version += 1
    m.save()
    MeasurementRevision.objects.create(measurement=m, version=m.version, action="supersede", before=before,
                                       after=_measurement_snapshot(m), reason=reason[:300], by=by)
    if m.boq_item_id:
        item = BOQItem.objects.filter(id=m.boq_item_id).first()
        if item is not None:
            item.invalidate_verification()


def ensure_room_measurements(boundary: RoomBoundary, *, profile: MeasurementProfile | None = None) -> list[Measurement]:
    project = boundary.project
    profile = profile or active_profile(project)
    rules = rules_for(profile)
    base = {"profile": profile, "room_boundary": boundary, "sheet": boundary.sheet, "origin": Measurement.Origin.GENERATED}
    name = boundary.name or "Room"
    spec_base = {"floor": boundary.floor, "room": name, "building": boundary.sheet.building if boundary.sheet else ""}
    rows = [
        ("floor_finish", "room_floor", "area", "m2", None, {}),
        ("skirting", "room_skirting", "length", "m", None, {}),
        ("room_perimeter", "room_perimeter", "length", "m", None, {}),
    ]
    if boundary.ceiling_confirmed:
        # Ceilings are measured only where the confirmed ceiling geometry permits it.
        rows.insert(1, ("ceiling_finish", "room_ceiling", "area", "m2", None, {}))
    for index, zone in enumerate(boundary.zones or []):
        rows.append(("floor_finish", "room_floor", "area", "m2", index, {"finish": zone.get("finish", ""), "zone": zone.get("label", f"Zone {index + 1}")}))
    created = []
    for work_item, kind, qtype, unit, zone_index, extra in rows:
        scope = f"room:{boundary.id}:{kind}" + (f":zone:{zone_index}" if zone_index is not None else "")
        label = f"{name} {work_item.replace('_', ' ')}" + (f" ({extra.get('zone')})" if zone_index is not None else "")
        room_spec = {**spec_base, **extra, **({"zone_index": zone_index} if zone_index is not None else {})}
        m, is_new = get_or_create_measurement(project, scope_key=scope, defaults={
            **base, "work_item": work_item, "kind": kind, "label": label, "quantity_type": qtype, "unit": unit,
            "formula_id": "room.polygon_area" if qtype == "area" else "room.perimeter", "basis": "boundary",
            "spec": room_spec,
            "include_in_boq": work_item != "room_perimeter",
        })
        created.append((m, is_new, room_spec))
    return _finish_ensure(created, rules, "Measurement generated from verified room boundary")


# ---------------------------------------------------------------------------
# Adjustment actions (approve, reject, modify, exclude, undo, manual, faces)
# ---------------------------------------------------------------------------
def _log(adj: MeasurementAdjustment, action: str, by: str, reason: str, before: dict) -> None:
    DeductionApproval.objects.create(adjustment=adj, action=action, by=by[:120], reason=(reason or "")[:300], before=before,
                                     after=adjustment_snapshot(adj), evidence_version=adj.evidence_version)


def check_version(m: Measurement, data: dict) -> None:
    """Optimistic concurrency: refuse an edit made against an older version."""
    expected = data.get("expected_version")
    if expected is not None and int(expected) != m.version:
        raise MeasurementServiceError(
            f"This measurement changed since it was loaded (now version {m.version}). Reload and retry.",
            status=409, code="stale_version",
        )


def _locked_adjustment(adj_id) -> MeasurementAdjustment:
    adj = MeasurementAdjustment.objects.select_for_update().select_related("measurement").filter(id=adj_id).first()
    if adj is None:
        raise MeasurementServiceError("Adjustment not found.", status=404)
    return adj


@transaction.atomic
def approve_adjustment(adj: MeasurementAdjustment, *, by: str = "", reason: str = "") -> dict:
    adj = _locked_adjustment(adj.id)
    m = adj.measurement
    if adj.status == A.Status.APPROVED:
        return adjustment_payload(adj)
    if adj.status == A.Status.STALE:
        raise MeasurementServiceError(
            f"The source changed ({adj.stale_reason or 'stale'}); re-confirm the opening host before approving.", status=409, code="stale"
        )
    if adj.quantity is None or adj.quantity <= 0:
        raise MeasurementServiceError("This adjustment has no verified dimensions yet.", status=409, code="missing_dimensions")
    if m.gross is None:
        raise MeasurementServiceError("The gross quantity is pending; complete the measurement first.", status=409, code="pending_gross")
    approved = m.adjustments.filter(status=A.Status.APPROVED).exclude(id=adj.id)
    ded = sum((a.quantity or ZERO for a in approved if a.kind == A.Kind.DEDUCTION), ZERO)
    add = sum((a.quantity or ZERO for a in approved if a.kind != A.Kind.DEDUCTION), ZERO)
    if adj.kind == A.Kind.DEDUCTION:
        ded += adj.quantity
    else:
        add += adj.quantity
    try:
        deduction_rules.assert_within_gross(m.gross, ded, add)
    except deduction_rules.DeductionError as exc:
        raise MeasurementServiceError(str(exc), status=409, code=exc.code)
    before = adjustment_snapshot(adj)
    adj.status = A.Status.APPROVED
    adj.approved_by = (by or "reviewer")[:120]
    adj.approved_at = timezone.now()
    adj.stale_reason = ""
    adj.save()
    _log(adj, "approve", by, reason, before)
    recalculate_many([m.id], by=by, reason=f"Approved {adj.label or adj.rule}")
    return adjustment_payload(MeasurementAdjustment.objects.get(pk=adj.pk))


@transaction.atomic
def set_adjustment_status(adj: MeasurementAdjustment, action: str, *, by: str = "", reason: str = "") -> dict:
    adj = _locked_adjustment(adj.id)
    before = adjustment_snapshot(adj)
    if action == "reject":
        adj.status = A.Status.REJECTED
    elif action == "exclude":
        if not reason.strip():
            raise MeasurementServiceError("A reason is required to exclude an opening.")
        adj.status = A.Status.EXCLUDED
        adj.reason = reason.strip()[:300]
    elif action == "undo":
        if adj.status not in (A.Status.APPROVED, A.Status.REJECTED, A.Status.EXCLUDED):
            raise MeasurementServiceError("Only an approved, rejected or excluded adjustment can be undone.", status=409)
        adj.status = A.Status.PROPOSED
    elif action == "restore":
        adj.status = A.Status.PROPOSED
        adj.stale_reason = ""
    else:
        raise MeasurementServiceError("Unknown adjustment action.")
    adj.approved_by = ""
    adj.approved_at = None
    adj.save()
    _log(adj, action, by, reason, before)
    recalculate_many([adj.measurement_id], by=by, reason=f"{action.title()} {adj.label or adj.rule}")
    return adjustment_payload(MeasurementAdjustment.objects.get(pk=adj.pk))


@transaction.atomic
def modify_adjustment(adj: MeasurementAdjustment, data: dict, *, by: str = "", approve: bool = False) -> dict:
    adj = _locked_adjustment(adj.id)
    before = adjustment_snapshot(adj)
    m = adj.measurement
    check_version(m, data)
    width = _parse_decimal(data.get("width"), "width", positive=True) if "width" in data else adj.width
    height = _parse_decimal(data.get("height"), "height", positive=True) if "height" in data else adj.height
    multiplier = data.get("multiplier", adj.multiplier)
    if not isinstance(multiplier, int) or isinstance(multiplier, bool) or multiplier < 1:
        raise MeasurementServiceError("multiplier must be a whole number of at least one.")
    reason = (data.get("reason") or "").strip()
    if not reason:
        raise MeasurementServiceError("A reason is required when modifying deduction dimensions (documented manual source).")
    adj.width, adj.height, adj.multiplier = width, height, multiplier
    if adj.rule in ("door_interruption",) or adj.unit == "m":
        adj.quantity = width * multiplier if width is not None else None
    else:
        area = deduction_rules.area(width, height, multiplier) if width is not None and height is not None else None
        adj.quantity = (area * adj.depth if adj.depth is not None else area) if area is not None else None
        if m.unit != "m3" and adj.quantity is not None:
            adj.quantity = convert(adj.quantity, "m2", m.unit)
    adj.dims_source = {**(adj.dims_source or {}), "manual": True, "manual_reason": reason[:300], "manual_by": by[:120],
                       "manual_at": timezone.now().isoformat()}
    adj.status = A.Status.PROPOSED if adj.status != A.Status.STALE else adj.status
    adj.approved_by = ""
    adj.approved_at = None
    adj.save()
    _log(adj, "modify", by, reason, before)
    recalculate_many([m.id], by=by, reason=f"Modified {adj.label or adj.rule}: {reason}")
    if approve:
        return approve_adjustment(adj, by=by, reason=reason)
    return adjustment_payload(MeasurementAdjustment.objects.get(pk=adj.pk))


@transaction.atomic
def add_adjustment(m: Measurement, data: dict, *, by: str = "") -> dict:
    """Manual deduction/addition or an explicit opening deduction (duplicates refused)."""
    m = Measurement.objects.select_for_update().get(pk=m.pk)
    kind = data.get("kind", "deduction")
    if kind not in (A.Kind.DEDUCTION, A.Kind.ADDITION):
        raise MeasurementServiceError("kind must be deduction or addition.")
    rule = (data.get("rule") or "manual").strip()[:40]
    if rule not in ("manual", "opening", "reveal", "soffit", "jamb", "door_interruption", "additional_surface", "interruption"):
        raise MeasurementServiceError("Unknown adjustment rule.")
    reason = (data.get("reason") or "").strip()
    if not reason:
        raise MeasurementServiceError("A reason (documented source) is required for a manual adjustment.")
    occurrence_id = data.get("occurrence_id")
    face = data.get("face", m.face or "")
    if occurrence_id:
        if not Entity.objects.filter(id=occurrence_id, sheet__drawing__project=m.project).exists():
            raise MeasurementServiceError("The occurrence was not found in this project.", status=404)
        prefix = "interruption" if rule in ("door_interruption", "interruption") else "opening"
        scope_key = (
            f"interruption:{occurrence_id}" if prefix == "interruption" else deduction_rules.opening_scope_key(occurrence_id, face if m.basis != "centreline" else "")
        )
    else:
        scope_key = f"manual:{uuid.uuid4()}"
    try:
        deduction_rules.assert_not_duplicate(m.adjustments.values_list("scope_key", flat=True), scope_key)
    except deduction_rules.DeductionError as exc:
        raise MeasurementServiceError(str(exc), status=409, code=exc.code)
    unit = normalise_unit(data.get("unit") or m.unit)
    if quantity_type_of(unit) != m.quantity_type:
        raise MeasurementServiceError(
            f"Incompatible units: a {display_unit(unit)} adjustment cannot apply to a {display_unit(m.unit)} measurement.", code="incompatible_units"
        )
    width = _parse_decimal(data.get("width"), "width", positive=True)
    height = _parse_decimal(data.get("height"), "height", positive=True)
    quantity = _parse_decimal(data.get("quantity"), "quantity", positive=True)
    multiplier = int(data.get("multiplier") or 1)
    if quantity is None:
        if m.quantity_type == "length" and width is not None:
            quantity = width * multiplier
        elif width is not None and height is not None:
            quantity = convert(deduction_rules.area(width, height, multiplier), "m2", unit) if m.quantity_type == "area" else None
    if quantity is None:
        raise MeasurementServiceError("Give a quantity or the dimensions needed to calculate it.")
    adj = MeasurementAdjustment.objects.create(
        measurement=m, kind=kind, rule=rule, label=(data.get("label") or reason)[:200], occurrence_id=occurrence_id or None,
        face=face if m.basis != "centreline" else "", unit=unit, width=width, height=height, multiplier=multiplier,
        quantity=convert(quantity, unit, m.unit), dims_source={"manual": True, "manual_reason": reason[:300], "manual_by": by[:120]},
        status=A.Status.PROPOSED, scope_key=scope_key, reason=reason[:300], position=m.adjustments.count(),
    )
    _log(adj, "create", by, reason, {})
    if data.get("approve"):
        return approve_adjustment(adj, by=by, reason=reason)
    recalculate_many([m.id], by=by, reason=f"Added {kind} {adj.label}")
    return adjustment_payload(MeasurementAdjustment.objects.get(pk=adj.pk))


@transaction.atomic
def set_opening_faces(host: OpeningHost, faces: list[str], *, by: str = "") -> list[dict]:
    if not faces or any(f not in ("a", "b", "both") for f in faces):
        raise MeasurementServiceError("faces must be a non-empty list of 'a', 'b' or 'both'.")
    host.affects_faces = list(dict.fromkeys(faces))
    host.save(update_fields=["affects_faces", "updated_at"])
    ids = list(Measurement.objects.filter(wall_run_id=host.wall_run_id).exclude(status=S.SUPERSEDED).values_list("id", flat=True))
    return recalculate_many(ids, by=by, reason="Opening faces changed")


# ---------------------------------------------------------------------------
# Inputs, custom measurements and verification
# ---------------------------------------------------------------------------
@transaction.atomic
def set_manual_input(m: Measurement, name: str, data: dict, *, by: str = "") -> list[dict]:
    m = Measurement.objects.select_for_update().get(pk=m.pk)
    check_version(m, data)
    inp = m.inputs.filter(name=name).first()
    if inp is None:
        raise MeasurementServiceError("Unknown input.", status=404)
    if data.get("clear_override"):
        if inp.source_kind != MeasurementInput.SourceKind.MANUAL:
            raise MeasurementServiceError("This input has no manual override to clear.", status=409)
        inp.source_kind = MeasurementInput.SourceKind.DERIVED  # rebuilt from evidence at recalculation
        inp.save()
        return recalculate_many([m.id], by=by, reason=f"Manual override of {name} removed")
    reason = (data.get("note") or data.get("reason") or "").strip()
    if not reason:
        raise MeasurementServiceError("Document the manual source of this value (reason/note is required).")
    unit = normalise_unit(data.get("unit") or inp.unit)
    if quantity_type_of(unit) != inp.quantity_type:
        raise MeasurementServiceError(
            f"Incompatible units: {name} needs a {inp.quantity_type} unit, got {display_unit(unit)}.", code="incompatible_units"
        )
    value = _parse_decimal(data.get("value"), name)
    inp.value = convert(value, unit, inp.unit) if value is not None else None
    inp.source_kind = MeasurementInput.SourceKind.MANUAL
    inp.status = MeasurementInput.Status.MANUAL if value is not None else MeasurementInput.Status.MISSING
    inp.note = reason[:300]
    inp.source_ref = {**(inp.source_ref or {}), "manual_by": by[:120], "manual_at": timezone.now().isoformat()}
    inp.save()
    return recalculate_many([m.id], by=by, reason=f"Manual input {name}: {reason}")


def _validate_custom_inputs(project, raw_inputs) -> list[dict]:
    if not isinstance(raw_inputs, list):
        raise MeasurementServiceError("inputs must be a list.")
    out = []
    for raw in raw_inputs:
        if not isinstance(raw, dict):
            raise MeasurementServiceError("Each input must be an object.")
        try:
            name = expressions._check_name(raw.get("name"))
        except expressions.ExpressionError as exc:
            raise MeasurementServiceError(str(exc))
        if raw.get("measurement_id"):
            ref = Measurement.objects.filter(id=raw["measurement_id"], project=project).first()
            if ref is None:
                raise MeasurementServiceError(f"Input {name}: the referenced measurement does not exist in this project.", status=404)
            out.append({"name": name, "measurement": ref, "unit": normalise_unit(raw.get("unit") or ref.unit), "label": raw.get("label") or ref.reference})
        else:
            try:
                unit = normalise_unit(raw.get("unit") or "")
            except UnitError as exc:
                raise MeasurementServiceError(f"Input {name}: {exc}", code="incompatible_units")
            note = (raw.get("note") or "").strip()
            value = _parse_decimal(raw.get("value"), name)
            if value is not None and not note:
                raise MeasurementServiceError(f"Input {name}: document the manual source (note).")
            out.append({"name": name, "value": value, "unit": unit, "note": note, "label": raw.get("label") or name})
    return out


@transaction.atomic
def create_custom_measurement(project: Project, data: dict, *, by: str = "") -> Measurement:
    label = (data.get("label") or "").strip()
    if not label:
        raise MeasurementServiceError("A label is required.")
    try:
        unit = normalise_unit(data.get("unit") or "")
        tree = expressions.parse_text(data["formula"]) if isinstance(data.get("formula"), str) else expressions.validate(data.get("expression") or {})
    except (UnitError, expressions.ExpressionError, KeyError) as exc:
        raise MeasurementServiceError(str(exc), code="invalid_formula")
    inputs = _validate_custom_inputs(project, data.get("inputs") or [])
    names = {i["name"] for i in inputs}
    missing = [n for n in expressions.input_names(tree) if n not in names]
    if missing:
        raise MeasurementServiceError(f"The formula uses undefined inputs: {', '.join(missing)}.", code="invalid_formula")
    work_item = (data.get("work_item") or "custom").strip()[:60]
    m = Measurement.objects.create(
        project=project, profile=active_profile(project), work_item=work_item, kind="custom", label=label[:200],
        quantity_type=quantity_type_of(unit), unit=unit, formula_id="custom.expression", formula_version=1,
        expression=tree, origin=Measurement.Origin.MANUAL, spec={"floor": data.get("floor", ""), "description": data.get("description", "")},
        scope_key=(data.get("scope_key") or f"custom:{uuid.uuid4()}")[:200],
        description=(data.get("description") or "")[:500],
    )
    _save_custom_inputs(m, inputs)
    _check_custom_graph(m)
    recalculate_many([m.id], by=by, reason="Custom measurement created")
    MeasurementRevision.objects.create(measurement=m, version=m.version, action="create", after={"formula": expressions.to_text(tree)}, by=by)
    return Measurement.objects.get(pk=m.pk)


def _save_custom_inputs(m: Measurement, inputs: list[dict]) -> None:
    m.inputs.all().delete()
    for position, row in enumerate(inputs):
        if "measurement" in row:
            ref = row["measurement"]
            MeasurementInput.objects.create(
                measurement=m, name=row["name"], label=str(row["label"])[:200], quantity_type=quantity_type_of(row["unit"]),
                unit=row["unit"], value=None, source_kind=MeasurementInput.SourceKind.MEASUREMENT,
                source_ref={"measurement_id": str(ref.id)}, status=MeasurementInput.Status.DERIVED, position=position,
            )
            if quantity_type_of(row["unit"]) != ref.quantity_type:
                raise MeasurementServiceError(
                    f"Incompatible units: input {row['name']} ({display_unit(row['unit'])}) cannot take {ref.reference} ({display_unit(ref.unit)}).",
                    code="incompatible_units",
                )
            MeasurementDependency.objects.get_or_create(measurement=m, source_kind="measurement", source_id=str(ref.id), role="input",
                                                        defaults={"depends_on": ref})
        else:
            MeasurementInput.objects.create(
                measurement=m, name=row["name"], label=str(row["label"])[:200], quantity_type=quantity_type_of(row["unit"]),
                unit=row["unit"], value=row["value"], source_kind=MeasurementInput.SourceKind.MANUAL,
                status=MeasurementInput.Status.MANUAL if row["value"] is not None else MeasurementInput.Status.MISSING,
                note=row["note"][:300], position=position,
            )


def _check_custom_graph(m: Measurement) -> None:
    graph = project_graph(m.project_id)
    try:
        graph.order(set(graph.deps) | set(graph.dependents))
    except CycleError as exc:
        raise MeasurementServiceError(f"Circular dependency rejected: {exc}", status=409, code="circular_dependency")


@transaction.atomic
def update_custom_measurement(m: Measurement, data: dict, *, by: str = "") -> Measurement:
    if m.kind != "custom":
        raise MeasurementServiceError("Only user-defined measurements take a formula.", status=409)
    m = Measurement.objects.select_for_update().get(pk=m.pk)
    if "formula" in data or "expression" in data:
        try:
            tree = expressions.parse_text(data["formula"]) if isinstance(data.get("formula"), str) else expressions.validate(data.get("expression") or {})
        except expressions.ExpressionError as exc:
            raise MeasurementServiceError(str(exc), code="invalid_formula")
        m.expression = tree
    if "inputs" in data:
        inputs = _validate_custom_inputs(m.project, data["inputs"])
        m.dependencies.all().delete()
        _save_custom_inputs(m, inputs)
    names = set(m.inputs.values_list("name", flat=True))
    missing = [n for n in expressions.input_names(m.expression) if n not in names]
    if missing:
        raise MeasurementServiceError(f"The formula uses undefined inputs: {', '.join(missing)}.", code="invalid_formula")
    if "label" in data and data["label"].strip():
        m.label = data["label"].strip()[:200]
    m.save()
    _check_custom_graph(m)
    recalculate_many([m.id], by=by, reason="Custom measurement edited")
    return Measurement.objects.get(pk=m.pk)


@transaction.atomic
def verify_measurement(m: Measurement, *, by: str = "") -> Measurement:
    m = Measurement.objects.select_for_update().get(pk=m.pk)
    if m.net is None:
        raise MeasurementServiceError("A pending measurement cannot be verified; complete its inputs first.", status=409, code="pending")
    if m.status == S.CONFLICTING:
        raise MeasurementServiceError("Resolve the conflicting evidence before verifying.", status=409, code="conflicting")
    blockers = [i for i in (m.issues or []) if i.get("blocking")]
    if blockers:
        raise MeasurementServiceError("Resolve before verifying: " + "; ".join(i["message"] for i in blockers), status=409, code="blocked")
    if m.adjustments.filter(status__in=[A.Status.PROPOSED, A.Status.STALE]).exists():
        raise MeasurementServiceError("Approve, reject or exclude every proposed deduction before verifying.", status=409, code="undecided_adjustments")
    before = _measurement_snapshot(m)
    m.verified_at = timezone.now()
    m.verified_by = (by or "reviewer")[:120]
    m.verified_net = m.net
    m.status = S.VERIFIED
    m.version += 1
    m.save()
    MeasurementRevision.objects.create(measurement=m, version=m.version, action="verify", before=before, after=_measurement_snapshot(m), by=by)
    return m


@transaction.atomic
def set_excluded(m: Measurement, excluded: bool, *, by: str = "", reason: str = "") -> dict:
    m = Measurement.objects.select_for_update().get(pk=m.pk)
    if excluded and not reason.strip():
        raise MeasurementServiceError("A reason is required to exclude a measurement.")
    before = _measurement_snapshot(m)
    m.status = S.EXCLUDED if excluded else S.PENDING_VERIFICATION
    m.manual_reason = reason.strip()[:300] if excluded else m.manual_reason
    m.version += 1
    m.save()
    MeasurementRevision.objects.create(measurement=m, version=m.version, action="exclude" if excluded else "include", before=before,
                                       after=_measurement_snapshot(m), reason=reason[:300], by=by)
    if not excluded:
        recalculate(m, by=by, reason="Included again")
    if m.boq_item_id:
        BOQItem.objects.get(id=m.boq_item_id).invalidate_verification()
    return measurement_payload(Measurement.objects.get(pk=m.pk), detail=False)


def issue_snapshots(project: Project, *, label: str, by: str = "", measurement_ids=None, issue_ref: str | None = None) -> dict:
    issue_ref = issue_ref or f"ISSUE-{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    qs = project.measurements.exclude(status=S.SUPERSEDED)
    if measurement_ids is not None:
        qs = qs.filter(id__in=list(measurement_ids))
    created = 0
    for m in qs:
        MeasurementSnapshot.objects.create(
            project=project, measurement=m, measurement_key=str(m.id), version=m.version, label=label[:200], issue_ref=issue_ref,
            payload=measurement_payload(m, detail=True), issued_by=by[:120],
        )
        created += 1
    return {"issue_ref": issue_ref, "snapshots": created}


# ---------------------------------------------------------------------------
# Preview of a change (savepoint rolled back)
# ---------------------------------------------------------------------------
class _Rollback(Exception):
    pass


def preview(project: Project, change) -> dict:
    """Run ``change()`` inside a savepoint, report affected values, roll back."""
    from core.services import boq as boq_service

    before_items = {i["id"]: i for s in boq_service.project_boq(project)["sections"] for i in s["items"]}
    before_m = {str(m.id): _measurement_snapshot(m) for m in project.measurements.all()}
    report = {}
    try:
        with transaction.atomic():
            outcome = change()
            after_items = {i["id"]: i for s in boq_service.project_boq(project)["sections"] for i in s["items"]}
            after_m = {str(m.id): (m, _measurement_snapshot(m)) for m in project.measurements.all()}
            measurements = []
            for mid, (m, snap) in after_m.items():
                old = before_m.get(mid)
                if old != snap:
                    measurements.append({"id": mid, "label": m.reference, "work_item": m.work_item, "before": old, "after": snap,
                                         "boq_item_id": str(m.boq_item_id) if m.boq_item_id else None})
            items = []
            for iid, row in after_items.items():
                old = before_items.get(iid)
                if old is None or old["effective_quantity"] != row["effective_quantity"] or old["amount"] != row["amount"]:
                    items.append({
                        "id": iid, "code": row["code"], "description": row["description"],
                        "quantity_before": old["effective_quantity"] if old else None, "quantity_after": row["effective_quantity"],
                        "amount_before": old["amount"] if old else None, "amount_after": row["amount"],
                    })
            report = {
                "measurements": measurements,
                "items": items,
                "total_before": boq_service.money_str(sum((Decimal(i["amount"]) for i in before_items.values() if i["amount"]), ZERO)),
                "total_after": boq_service.money_str(sum((Decimal(i["amount"]) for i in after_items.values() if i["amount"]), ZERO)),
                "outcome": outcome if isinstance(outcome, (dict, list)) else None,
            }
            raise _Rollback()
    except _Rollback:
        pass
    report["applied"] = False
    return report


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------
def _input_highlight(inp: MeasurementInput, m: Measurement) -> dict | None:
    ref = inp.source_ref or {}
    if inp.source_kind == "dimension" and ref.get("dimension_id"):
        return {"kind": "dimension", "sheet_id": ref.get("sheet_id"), "points": ref.get("points") or [], "bbox": ref.get("text_box") or [],
                "dimension_id": ref.get("dimension_id")}
    if m.wall_run is not None and inp.source_kind in ("wall_run", "junction", "derived"):
        return _wall_highlight(m.wall_run)
    if inp.source_kind == "room_boundary" and m.room_boundary is not None:
        ev = m.room_boundary.evidence or {}
        return {"kind": "room", "sheet_id": str(m.room_boundary.sheet_id) if m.room_boundary.sheet_id else None,
                "polygon": ev.get("centreline_polygon") or [], "room_key": m.room_boundary.room_key}
    if inp.source_kind == "measurement" and ref.get("measurement_id"):
        return {"kind": "measurement", "measurement_id": ref.get("measurement_id")}
    return None


def adjustment_payload(adj: MeasurementAdjustment) -> dict:
    host = adj.opening_host
    entity = host.opening_entity if host is not None else None
    if entity is None and adj.occurrence_id:
        entity = Entity.objects.filter(id=adj.occurrence_id).select_related("entity_type").first()
    return {
        "id": str(adj.id),
        "measurement_id": str(adj.measurement_id),
        "kind": adj.kind,
        "rule": adj.rule,
        "label": adj.label,
        "occurrence_id": str(adj.occurrence_id) if adj.occurrence_id else None,
        "opening_host_id": str(adj.opening_host_id) if adj.opening_host_id else None,
        "wall_run_id": str(adj.wall_run_id) if adj.wall_run_id else None,
        "face": adj.face,
        "unit": adj.unit,
        "width": _d(adj.width),
        "height": _d(adj.height),
        "depth": _d(adj.depth),
        "multiplier": adj.multiplier,
        "quantity": _d(adj.quantity),
        "dims_source": adj.dims_source or {},
        "status": adj.status,
        "scope_key": adj.scope_key,
        "evidence_version": adj.evidence_version,
        "stale_reason": adj.stale_reason,
        "approved_by": adj.approved_by,
        "approved_at": adj.approved_at.isoformat() if adj.approved_at else None,
        "reason": adj.reason,
        "affects_faces": (host.affects_faces if host is not None else []) or [],
        "highlight": (
            {"kind": "opening", "sheet_id": str(entity.sheet_id), "bbox": entity.bbox or [], "x": entity.x, "y": entity.y,
             "occurrence_id": str(entity.id)}
            if entity is not None
            else None
        ),
        "history": [
            {"action": a.action, "by": a.by, "reason": a.reason, "at": a.created_at.isoformat(), "before": a.before, "after": a.after}
            for a in adj.approvals.all()
        ],
    }


def measurement_payload(m: Measurement, *, detail: bool = True) -> dict:
    wall = m.wall_run
    sheet = m.sheet
    grid = ""
    if wall is not None:
        grid = ((wall.location_evidence or {}).get("grid_reference") or {}).get("grid_text", "") if isinstance(
            (wall.location_evidence or {}).get("grid_reference"), dict
        ) else ""
    payload = {
        "id": str(m.id),
        "project_id": str(m.project_id),
        "work_item": m.work_item,
        "kind": m.kind,
        "label": m.label,
        "reference": m.reference,
        "description": m.description,
        "quantity_type": m.quantity_type,
        "unit": m.unit,
        "display_unit": display_unit(m.unit),
        "formula_id": m.formula_id,
        "formula_version": m.formula_version,
        "formula_text": (m.trace or {}).get("formula_text", ""),
        "basis": m.basis,
        "face": m.face,
        "wall_run_id": str(m.wall_run_id) if m.wall_run_id else None,
        "room_boundary_id": str(m.room_boundary_id) if m.room_boundary_id else None,
        "sheet_id": str(m.sheet_id) if m.sheet_id else None,
        "drawing_reference": (f"{sheet.full_label}" if sheet is not None else ""),
        "drawing_revision": sheet.revision if sheet is not None else "",
        "grid_reference": grid,
        "scope_key": m.scope_key,
        "spec": m.spec or {},
        "gross": _d(m.gross),
        "deductions": _d(m.deductions),
        "additions": _d(m.additions),
        "net": _d(m.net),
        "projected_net": _d(m.projected_net),
        "rounded_net": _d(m.rounded_net),
        "rounding": m.rounding or {},
        "status": m.status,
        "missing_inputs": m.missing_inputs or [],
        "issues": m.issues or [],
        "explanation": m.explanation,
        "version": m.version,
        "verified_by": m.verified_by,
        "verified_at": m.verified_at.isoformat() if m.verified_at else None,
        "boq_item_id": str(m.boq_item_id) if m.boq_item_id else None,
        "include_in_boq": m.include_in_boq,
        "origin": m.origin,
        "superseded_reason": m.superseded_reason,
        "updated_at": m.updated_at.isoformat(),
    }
    if not detail:
        return payload
    payload["inputs"] = [
        {
            "id": str(inp.id),
            "name": inp.name,
            "label": inp.label,
            "quantity_type": inp.quantity_type,
            "unit": inp.unit,
            "display_unit": display_unit(inp.unit),
            "value": _d(inp.value),
            "source_kind": inp.source_kind,
            "source_ref": inp.source_ref or {},
            "evidence_ids": inp.evidence_ids or [],
            "sheet_id": str(inp.sheet_id) if inp.sheet_id else None,
            "status": inp.status,
            "note": inp.note,
            "highlight": _input_highlight(inp, m),
        }
        for inp in m.inputs.all()
    ]
    payload["adjustments"] = [adjustment_payload(adj) for adj in m.adjustments.select_related("opening_host__opening_entity").all()]
    payload["trace"] = m.trace or {}
    payload["dependencies"] = [
        {"source_kind": d.source_kind, "source_id": d.source_id, "role": d.role} for d in m.dependencies.all()
    ]
    payload["dependents"] = [
        {"id": str(d.measurement_id), "label": d.measurement.reference, "work_item": d.measurement.work_item}
        for d in m.dependents.select_related("measurement").all()
    ]
    payload["revisions"] = [
        {"version": r.version, "action": r.action, "before": r.before, "after": r.after, "reason": r.reason, "by": r.by,
         "at": r.created_at.isoformat()}
        for r in m.revisions.order_by("-created_at")[:50]
    ]
    payload["snapshots"] = [
        {"id": str(s.id), "version": s.version, "label": s.label, "issue_ref": s.issue_ref, "net": (s.payload or {}).get("net"),
         "status": (s.payload or {}).get("status"), "at": s.created_at.isoformat()}
        for s in m.snapshots.order_by("-created_at")[:20]
    ]
    if wall is not None:
        payload["wall"] = {
            "id": str(wall.id), "reference": wall.reference, "points": wall.points, "sheet_id": str(wall.sheet_id),
            "position": wall.position, "material": wall.material, "material_confirmed": wall.material_confirmed,
            "thickness_m": _d(wall.thickness_m) if wall.thickness_confirmed else None, "thickness_confirmed": wall.thickness_confirmed,
            "face_a_side": wall.face_a_side, "face_b_side": wall.face_b_side,
        }
    return payload
