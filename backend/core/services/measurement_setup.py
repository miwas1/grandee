"""Day 5 measurement setup: wall classification, junctions and room boundaries.

All physical values here are user-confirmed. Thickness is never derived from
line spacing; a derived room boundary needs a confirmed calibration *and*
the confirmed thickness of every adjoining wall, otherwise derivation is
refused with the list of what is missing.
"""
from __future__ import annotations

import math
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core.measurement import junctions as junction_lib
from core.measurement import rooms
from core.measurement.units import format_decimal
from core.models import (
    Measurement,
    OpeningHost,
    Project,
    RoomBoundary,
    RoomPlanVersion,
    RoomTopologyRun,
    Sheet,
    WallJunction,
    WallRun,
)
from core.services import measurement_service as ms
from core.services import measurement_sources as sources
from core.services.measurement_service import MeasurementServiceError

POSITIONS = ("internal", "external", "")
SIDES = ("internal", "external", "")


def _dec(value, name, *, positive=True):
    return ms._parse_decimal(value, name, positive=positive)


def wall_payload(wall: WallRun) -> dict:
    length = sources.wall_value(wall, "length")
    height = sources.wall_value(wall, "height")
    thickness = sources.wall_value(wall, "thickness")
    return {
        "id": str(wall.id),
        "reference": wall.reference,
        "sheet_id": str(wall.sheet_id),
        "points": wall.points,
        "status": wall.status,
        "length": {"value": ms._d(length["value"]), "status": length["status"]},
        "height": {"value": ms._d(height["value"]), "status": height["status"]},
        "thickness": {"value": ms._d(thickness["value"]), "status": thickness["status"]},
        "thickness_confirmed": wall.thickness_confirmed,
        "position": wall.position,
        "material": wall.material,
        "material_confirmed": wall.material_confirmed,
        "wall_type": wall.wall_type,
        "specification": wall.specification,
        "height_segments": wall.height_segments or [],
        "face_a_side": wall.face_a_side,
        "face_b_side": wall.face_b_side,
        "superseded": bool((wall.metadata or {}).get("superseded_by_split")),
        "measurements": [
            ms.measurement_payload(m, detail=False) for m in wall.measurements.exclude(status=Measurement.Status.SUPERSEDED)
        ],
    }


def _junction_measurements(wall: WallRun) -> list[str]:
    ids = []
    for junction in ms.wall_junction_rows(wall):
        ids += ms.measurements_for_source("junction", junction.id)
        for member in junction.members or []:
            ids += ms.measurements_for_source("wall_run", member.get("wall_id"))
    return ids


@transaction.atomic
def classify_wall(wall: WallRun, data: dict, *, by: str = "") -> dict:
    """Record confirmed classification/dimensions and recalculate dependents."""
    ms.require_enabled()
    wall = WallRun.objects.select_for_update().get(pk=wall.pk)
    if wall.status != WallRun.Status.CONFIRMED:
        raise MeasurementServiceError("Confirm the wall run before classifying it.", status=409)
    before = wall_payload(wall)
    if "position" in data:
        if data["position"] not in POSITIONS:
            raise MeasurementServiceError("position must be internal, external or blank.")
        wall.position = data["position"]
    for side_field in ("face_a_side", "face_b_side"):
        if side_field in data:
            if data[side_field] not in SIDES:
                raise MeasurementServiceError(f"{side_field} must be internal, external or blank.")
            setattr(wall, side_field, data[side_field])
    if "material" in data:
        wall.material = (data.get("material") or "").strip()[:80]
    if "material_confirmed" in data:
        wall.material_confirmed = bool(data["material_confirmed"]) and bool(wall.material)
        if data["material_confirmed"] and not wall.material:
            raise MeasurementServiceError("Name the material before confirming it.")
    if "thickness_m" in data:
        thickness = _dec(data["thickness_m"], "thickness_m")
        if thickness is None:
            wall.thickness_confirmed = False
        else:
            if thickness > Decimal("2"):
                raise MeasurementServiceError("A wall thickness above 2 m is not plausible; check the unit (metres).")
            wall.thickness_m = thickness.quantize(Decimal("0.001"))
            wall.thickness_confirmed = bool(data.get("thickness_confirmed", True))
    elif "thickness_confirmed" in data:
        wall.thickness_confirmed = bool(data["thickness_confirmed"])
    if "height_m" in data:
        height = _dec(data["height_m"], "height_m")
        wall.height_m = height.quantize(Decimal("0.001")) if height is not None else None
    if "length_m" in data:
        length = _dec(data["length_m"], "length_m")
        wall.length_m = length.quantize(Decimal("0.001")) if length is not None else None
    if "height_segments" in data:
        segments = data["height_segments"] or []
        if not isinstance(segments, list):
            raise MeasurementServiceError("height_segments must be a list of {length_m, height_m}.")
        cleaned = []
        for seg in segments:
            if not isinstance(seg, dict):
                raise MeasurementServiceError("Each height segment needs length_m and height_m.")
            seg_len = _dec(seg.get("length_m"), "segment length_m")
            seg_h = _dec(seg.get("height_m"), "segment height_m")
            if seg_len is None or seg_h is None:
                raise MeasurementServiceError("Each height segment needs a confirmed length_m and height_m.")
            cleaned.append({"length_m": format_decimal(seg_len), "height_m": format_decimal(seg_h)})
        wall.height_segments = cleaned
    for text_field, limit in (("wall_type", 80), ("specification", 300)):
        if text_field in data:
            setattr(wall, text_field, (data.get(text_field) or "").strip()[:limit])
    if wall.position == "internal" and "face_a_side" not in data and "face_b_side" not in data and not (wall.face_a_side or wall.face_b_side):
        wall.face_a_side = wall.face_b_side = "internal"
    if wall.position == "external" and wall.face_a_side and wall.face_a_side == wall.face_b_side == "external":
        raise MeasurementServiceError("An external wall needs one internal and one external face (or leave a side blank).")
    history = list((wall.metadata or {}).get("classification_history") or [])
    history.append({"at": timezone.now().isoformat(), "by": by[:120], "changes": {k: str(v) for k, v in data.items()}})
    wall.metadata = {**(wall.metadata or {}), "classification_history": history[-50:]}
    wall.save()
    ids = set(ms.measurements_for_source("wall_run", wall.id)) | set(_junction_measurements(wall))
    changes = ms.recalculate_many(sorted(ids), by=by, reason="Wall classification or dimensions changed")
    created = ms.ensure_wall_measurements(wall) if data.get("generate", True) else []
    return {"before": before, "wall": wall_payload(wall), "changes": changes, "measurements": [str(m.id) for m in created]}


# ---------------------------------------------------------------------------
# Junctions
# ---------------------------------------------------------------------------
def _page_points(wall: WallRun) -> list[tuple[float, float]]:
    sheet = wall.sheet
    w, h = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
    return [(float(p[0]) * w, float(p[1]) * h) for p in wall.points or []]


def junction_payload(j: WallJunction) -> dict:
    sheet = j.sheet
    w, h = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
    return {
        "id": str(j.id),
        "key": j.key,
        "kind": j.kind,
        "status": j.status,
        "point": [round(j.point_pt[0] / w, 6), round(j.point_pt[1] / h, 6)] if j.point_pt else None,
        "members": j.members,
        "through_wall_id": j.through_wall_id,
        "confirmed_by": j.confirmed_by,
        "sheet_id": str(j.sheet_id),
    }


@transaction.atomic
def detect_junctions(sheet: Sheet, *, by: str = "") -> dict:
    ms.require_enabled()
    walls = [
        w for w in WallRun.objects.filter(sheet=sheet, status=WallRun.Status.CONFIRMED)
        if not (w.metadata or {}).get("superseded_by_split")
    ]
    diag = math.hypot(sheet.width_pt or 1.0, sheet.height_pt or 1.0)
    tolerance = max(3.0, diag * 0.002)
    detected = junction_lib.detect([{"id": str(w.id), "points": _page_points(w)} for w in walls], tolerance_pt=tolerance)
    keys = set()
    project = sheet.drawing.project
    for row in detected:
        keys.add(row["key"])
        junction, created = WallJunction.objects.get_or_create(
            sheet=sheet, key=row["key"],
            defaults={"project": project, "kind": row["kind"], "point_pt": row["point_pt"], "members": row["members"]},
        )
        if not created:
            junction.point_pt = row["point_pt"]
            junction.members = row["members"]
            junction.save()
    # Junctions no longer present in the geometry go back to review, never silently.
    for junction in WallJunction.objects.filter(sheet=sheet).exclude(key__in=keys):
        if junction.status == WallJunction.Status.PROPOSED:
            junction.delete()
        elif junction.status == WallJunction.Status.CONFIRMED:
            junction.status = WallJunction.Status.PROPOSED
            junction.confirmed_by = ""
            junction.save()
    ids = set()
    for w in walls:
        ids |= set(ms.measurements_for_source("wall_run", w.id))
    changes = ms.recalculate_many(sorted(ids), by=by, reason="Junctions detected") if ids else []
    return {
        "junctions": [junction_payload(j) for j in WallJunction.objects.filter(sheet=sheet).order_by("kind", "key")],
        "tolerance_pt": round(tolerance, 3),
        "changes": changes,
    }


@transaction.atomic
def review_junction(junction: WallJunction, *, status: str, through_wall_id: str = "", by: str = "") -> dict:
    ms.require_enabled()
    if status not in (WallJunction.Status.CONFIRMED, WallJunction.Status.REJECTED, WallJunction.Status.PROPOSED):
        raise MeasurementServiceError("status must be confirmed, rejected or proposed.")
    if through_wall_id:
        if through_wall_id not in {m.get("wall_id") for m in junction.members or []}:
            raise MeasurementServiceError("The through wall must be one of the junction's walls.")
        junction.through_wall_id = through_wall_id
    junction.status = status
    junction.confirmed_by = by[:120] if status == WallJunction.Status.CONFIRMED else ""
    junction.confirmed_at = timezone.now() if status == WallJunction.Status.CONFIRMED else None
    junction.save()
    ids = set(ms.measurements_for_source("junction", junction.id))
    for member in junction.members or []:
        ids |= set(ms.measurements_for_source("wall_run", member.get("wall_id")))
    changes = ms.recalculate_many(sorted(ids), by=by, reason=f"Junction {junction.kind} {status}")
    return {"junction": junction_payload(junction), "changes": changes}


# ---------------------------------------------------------------------------
# Room boundaries
# ---------------------------------------------------------------------------
def _ring_strings(ring) -> list[list[str]]:
    return [[format_decimal(Decimal(str(x)) if not isinstance(x, Decimal) else x),
             format_decimal(Decimal(str(y)) if not isinstance(y, Decimal) else y)] for x, y in ring]


def _holes(raw) -> list[dict]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise MeasurementServiceError("holes must be a list.")
    out = []
    for hole in raw:
        if not isinstance(hole, dict):
            raise MeasurementServiceError("Each hole needs ring and kind.")
        kind = hole.get("kind", "excluded")
        if kind not in rooms.HOLE_KINDS:
            raise MeasurementServiceError(f"Hole kind must be one of {', '.join(rooms.HOLE_KINDS)}.")
        if hole.get("ring") is None and hole.get("length") is not None:
            # A rectangular obstruction given by size and origin.
            x0 = Decimal(str(hole.get("x", "0")))
            y0 = Decimal(str(hole.get("y", "0")))
            length = _dec(hole.get("length"), "hole length")
            width = _dec(hole.get("width"), "hole width")
            ring = [(x0, y0), (x0 + length, y0), (x0 + length, y0 + width), (x0, y0 + width)]
        else:
            try:
                ring = rooms.parse_ring(hole.get("ring"), "hole")
            except rooms.RoomGeometryError as exc:
                raise MeasurementServiceError(str(exc))
        skirting = hole.get("skirting")
        if skirting is not None and not isinstance(skirting, bool):
            raise MeasurementServiceError("hole skirting must be true or false.")
        out.append({"ring": _ring_strings(ring), "kind": kind, "skirting": skirting, "label": str(hole.get("label", ""))[:120]})
    return out


def _zones(raw) -> list[dict]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise MeasurementServiceError("zones must be a list.")
    out = []
    for zone in raw:
        try:
            ring = rooms.parse_ring(zone.get("ring"), "zone")
        except (rooms.RoomGeometryError, AttributeError) as exc:
            raise MeasurementServiceError(str(exc))
        out.append({"ring": _ring_strings(ring), "label": str(zone.get("label", ""))[:120], "finish": str(zone.get("finish", ""))[:200]})
    return out


def _validate_boundary(outer, holes, zones) -> None:
    try:
        rooms.validate_room(
            [(Decimal(x), Decimal(y)) for x, y in outer],
            [rooms.Hole(ring=[(Decimal(x), Decimal(y)) for x, y in h["ring"]], kind=h["kind"]) for h in holes],
        )
        shell = rooms._shape([(Decimal(x), Decimal(y)) for x, y in outer])
        for zone in zones:
            shape = rooms._shape([(Decimal(x), Decimal(y)) for x, y in zone["ring"]])
            if not shell.buffer(1e-9).contains(shape):
                raise rooms.RoomGeometryError("A finish zone must lie inside the room boundary.")
    except rooms.RoomGeometryError as exc:
        raise MeasurementServiceError(str(exc))


def room_payload(boundary: RoomBoundary) -> dict:
    outer = [(Decimal(x), Decimal(y)) for x, y in boundary.outer] if boundary.outer else []
    quantities = None
    if outer:
        try:
            holes = [rooms.Hole(ring=[(Decimal(x), Decimal(y)) for x, y in h["ring"]], kind=h["kind"], skirting=h.get("skirting"))
                     for h in boundary.holes or []]
            q = rooms.quantities(outer, holes, [])
            quantities = {
                "gross_floor_area_m2": format_decimal(q.gross_floor_area),
                "holes_area_m2": format_decimal(q.holes_area),
                "net_floor_area_m2": format_decimal(q.net_floor_area),
                "perimeter_m": format_decimal(q.outer_perimeter),
                "skirting_perimeter_m": format_decimal(q.skirting_gross),
            }
        except rooms.RoomGeometryError as exc:
            quantities = {"error": str(exc)}
    return {
        "id": str(boundary.id),
        "project_id": str(boundary.project_id),
        "sheet_id": str(boundary.sheet_id) if boundary.sheet_id else None,
        "room_key": boundary.room_key,
        "name": boundary.name,
        "floor": boundary.floor,
        "source": boundary.source,
        "outer": boundary.outer,
        "holes": boundary.holes,
        "zones": boundary.zones,
        "ceiling_confirmed": boundary.ceiling_confirmed,
        "ceiling_height_m": ms._d(boundary.ceiling_height_m),
        "status": boundary.status,
        "evidence": boundary.evidence,
        "version": boundary.version,
        "quantities": quantities,
        "is_centreline_preview": False,
        "measurements": [
            ms.measurement_payload(m, detail=False) for m in boundary.measurements.exclude(status=Measurement.Status.SUPERSEDED)
        ],
        "history": boundary.history[-20:] if boundary.history else [],
    }


def _adjacent_walls_from_topology(sheet: Sheet | None, room_key: str) -> tuple[list[str], list, dict | None]:
    if sheet is None or not room_key:
        return [], [], None
    for run in RoomTopologyRun.objects.filter(sheet=sheet).order_by("-updated_at"):
        for room in (run.result or {}).get("rooms", []):
            if room.get("room_id") == room_key:
                ids = list(dict.fromkeys(a["wall_run_id"] for a in room.get("wall_face_adjacency", []) if a.get("wall_run_id")))
                return ids, room.get("polygon") or [], room
    for version in RoomPlanVersion.objects.filter(sheet=sheet).order_by("-version_number"):
        for room in version.rooms or []:
            if room.get("room_id") == room_key:
                ids = list(dict.fromkeys(a["wall_run_id"] for a in room.get("wall_face_adjacency", []) if a.get("wall_run_id")))
                return ids, room.get("polygon") or [], room
    return [], [], None


@transaction.atomic
def create_room_boundary(project: Project, data: dict, *, by: str = "") -> dict:
    ms.require_enabled()
    sheet = None
    if data.get("sheet_id"):
        sheet = Sheet.objects.filter(id=data["sheet_id"], drawing__project=project).first()
        if sheet is None:
            raise MeasurementServiceError("Sheet not found in this project.", status=404)
    source = data.get("source") or ("manual_dimensions" if data.get("length") is not None else "manual_polygon")
    if source == RoomBoundary.Source.MANUAL_DIMENSIONS:
        length = _dec(data.get("length"), "length")
        width = _dec(data.get("width"), "width")
        if length is None or width is None:
            raise MeasurementServiceError("Confirmed internal length and width are required.")
        outer = _ring_strings(rooms.rectangle(length, width))
        dims = {"length_m": format_decimal(length), "width_m": format_decimal(width)}
    elif source == RoomBoundary.Source.MANUAL_POLYGON:
        try:
            outer = _ring_strings(rooms.parse_ring(data.get("outer")))
        except rooms.RoomGeometryError as exc:
            raise MeasurementServiceError(str(exc))
        dims = {}
    else:
        raise MeasurementServiceError("Use derive for boundaries derived from wall faces.")
    holes = _holes(data.get("holes"))
    zones = _zones(data.get("zones"))
    _validate_boundary(outer, holes, zones)
    room_key = (data.get("room_key") or "").strip()[:80]
    adjacent, centreline, _room = _adjacent_walls_from_topology(sheet, room_key)
    adjacent = list(dict.fromkeys(list(data.get("adjacent_wall_run_ids") or []) + adjacent))
    if adjacent and WallRun.objects.filter(id__in=adjacent).exclude(sheet__drawing__project=project).exists():
        raise MeasurementServiceError("Adjacent walls must belong to this project.")
    boundary = RoomBoundary.objects.create(
        project=project,
        sheet=sheet,
        room_key=room_key,
        name=(data.get("name") or "").strip()[:200],
        floor=(data.get("floor") or (sheet.floor if sheet else "")).strip()[:100],
        source=source,
        outer=outer,
        holes=holes,
        zones=zones,
        ceiling_confirmed=bool(data.get("ceiling_confirmed", False)),
        ceiling_height_m=_dec(data.get("ceiling_height_m"), "ceiling_height_m"),
        status=RoomBoundary.Status.CONFIRMED if data.get("confirm") else RoomBoundary.Status.PROPOSED,
        confirmed_by=by[:120] if data.get("confirm") else "",
        confirmed_at=timezone.now() if data.get("confirm") else None,
        evidence={
            "dimensions": dims,
            "adjacent_wall_run_ids": adjacent,
            "centreline_polygon": centreline,
            "note": "Internal boundary from confirmed dimensions." if dims else "Manually entered internal boundary.",
        },
        history=[{"action": "create", "by": by[:120], "at": timezone.now().isoformat(), "source": source}],
    )
    ms.ensure_room_measurements(boundary)
    return room_payload(boundary)


@transaction.atomic
def derive_room_boundary(sheet: Sheet, room_key: str, *, by: str = "", name: str = "") -> dict:
    """Offset a centreline topology room to internal faces (confirmed inputs only)."""
    ms.require_enabled()
    from core.services import dimension_service

    adjacent, polygon_norm, room = _adjacent_walls_from_topology(sheet, room_key)
    if room is None or len(polygon_norm) < 3:
        raise MeasurementServiceError("That room was not found in the sheet's room proposals.", status=404)
    if room.get("holes"):
        raise MeasurementServiceError("Rooms with holes must be entered as a corrected manual boundary.", status=409)
    calibration, reason = dimension_service.usable_calibration(sheet, polygon_norm)
    if calibration is None:
        raise MeasurementServiceError(f"A confirmed calibration covering this room is required ({reason}).", status=409, code=reason)
    if calibration.anisotropic:
        raise MeasurementServiceError("The calibration is anisotropic (X/Y disagree); derive manually.", status=409)
    w, h = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
    ring_pt = [(float(p[0]) * w, float(p[1]) * h) for p in polygon_norm]
    if ring_pt[0] == ring_pt[-1]:
        ring_pt = ring_pt[:-1]
    walls = {str(wall.id): wall for wall in WallRun.objects.filter(id__in=adjacent)}
    mm_per_pt = (float(calibration.mm_per_pt_x) + float(calibration.mm_per_pt_y)) / 2.0
    offsets = []
    edge_walls = []
    missing = []
    for index in range(len(ring_pt)):
        a, b = ring_pt[index], ring_pt[(index + 1) % len(ring_pt)]
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        best = None
        for wid, wall in walls.items():
            pts = _page_points(wall)
            for k in range(len(pts) - 1):
                _t, _foot, dist = junction_lib._project(mid, pts[k], pts[k + 1])
                if best is None or dist < best[0]:
                    best = (dist, wid)
        if best is None or best[0] > max(6.0, math.hypot(w, h) * 0.004):
            missing.append(f"edge {index + 1}: no adjoining confirmed wall")
            offsets.append(0.0)
            edge_walls.append(None)
            continue
        wall = walls[best[1]]
        thickness = sources.wall_value(wall, "thickness")
        if thickness["value"] is None:
            missing.append(f"edge {index + 1}: confirm the thickness of wall {wall.reference}")
            offsets.append(0.0)
            edge_walls.append(best[1])
            continue
        offsets.append(float(thickness["value"]) * 1000.0 / 2.0 / mm_per_pt)
        edge_walls.append(best[1])
    if missing:
        raise MeasurementServiceError("Cannot derive the internal boundary: " + "; ".join(missing), status=409, code="missing_inputs")
    try:
        inner = rooms.offset_inward(ring_pt, offsets)
    except rooms.RoomGeometryError as exc:
        raise MeasurementServiceError(str(exc), status=409)
    outer = [[format_decimal(Decimal(repr(round(x * mm_per_pt / 1000.0, 6)))), format_decimal(Decimal(repr(round(y * mm_per_pt / 1000.0, 6))))]
             for x, y in inner]
    boundary = RoomBoundary.objects.create(
        project=sheet.drawing.project,
        sheet=sheet,
        room_key=room_key,
        name=(name or room.get("name") or "").strip()[:200],
        floor=sheet.floor,
        source=RoomBoundary.Source.DERIVED_FACES,
        outer=outer,
        status=RoomBoundary.Status.PROPOSED,
        evidence={
            "centreline_polygon": polygon_norm,
            "calibration_id": str(calibration.id),
            "mm_per_pt": format_decimal(Decimal(repr(mm_per_pt))),
            "edge_wall_run_ids": edge_walls,
            "edge_offsets_pt": [round(v, 4) for v in offsets],
            "adjacent_wall_run_ids": adjacent,
            "note": "Centreline topology offset inward by half of each adjoining wall's confirmed thickness under a confirmed calibration.",
        },
        history=[{"action": "derive", "by": by[:120], "at": timezone.now().isoformat()}],
    )
    ms.ensure_room_measurements(boundary)
    return room_payload(boundary)


@transaction.atomic
def update_room_boundary(boundary: RoomBoundary, data: dict, *, by: str = "") -> dict:
    ms.require_enabled()
    boundary = RoomBoundary.objects.select_for_update().get(pk=boundary.pk)
    before = {"outer": boundary.outer, "holes": boundary.holes, "zones": boundary.zones, "status": boundary.status}
    outer = boundary.outer
    if "length" in data or "width" in data:
        length = _dec(data.get("length"), "length")
        width = _dec(data.get("width"), "width")
        if length is None or width is None:
            raise MeasurementServiceError("Both length and width are required.")
        outer = _ring_strings(rooms.rectangle(length, width))
        boundary.source = RoomBoundary.Source.MANUAL_DIMENSIONS
        boundary.evidence = {**(boundary.evidence or {}), "dimensions": {"length_m": format_decimal(length), "width_m": format_decimal(width)}}
    if "outer" in data:
        try:
            outer = _ring_strings(rooms.parse_ring(data["outer"]))
        except rooms.RoomGeometryError as exc:
            raise MeasurementServiceError(str(exc))
        boundary.source = RoomBoundary.Source.MANUAL_POLYGON
    holes = _holes(data["holes"]) if "holes" in data else boundary.holes
    zones = _zones(data["zones"]) if "zones" in data else boundary.zones
    _validate_boundary(outer, holes, zones)
    geometry_changed = (outer, holes, zones) != (boundary.outer, boundary.holes, boundary.zones)
    boundary.outer, boundary.holes, boundary.zones = outer, holes, zones
    for field_name in ("name", "floor"):
        if field_name in data:
            setattr(boundary, field_name, (data.get(field_name) or "").strip()[:200])
    if "ceiling_confirmed" in data:
        boundary.ceiling_confirmed = bool(data["ceiling_confirmed"])
    if "adjacent_wall_run_ids" in data:
        boundary.evidence = {**(boundary.evidence or {}), "adjacent_wall_run_ids": list(data["adjacent_wall_run_ids"] or [])}
    if data.get("reject"):
        # Day 6: a rejected (e.g. wrongly derived) boundary is kept as evidence
        # but superseded, and its measurements are excluded from the bill with
        # the reason, so they never feed floor/ceiling/skirting rows.
        reason = str(data.get("reason") or "Room boundary rejected by the reviewer").strip()[:300]
        boundary.status = RoomBoundary.Status.SUPERSEDED
        boundary.history = list(boundary.history or []) + [{"action": "reject", "by": by[:120], "at": timezone.now().isoformat(), "reason": reason}]
        boundary.save()
        for m in Measurement.objects.filter(room_boundary=boundary).exclude(status__in=[Measurement.Status.SUPERSEDED, Measurement.Status.EXCLUDED]):
            ms.set_excluded(m, True, by=by, reason=reason)
        return {"room": room_payload(boundary), "changes": [], "measurements": []}
    if data.get("confirm"):
        boundary.status = RoomBoundary.Status.CONFIRMED
        boundary.confirmed_by = by[:120]
        boundary.confirmed_at = timezone.now()
    elif geometry_changed:
        boundary.status = RoomBoundary.Status.PROPOSED
    if geometry_changed:
        boundary.version += 1
    boundary.history = list(boundary.history or []) + [{"action": "update", "by": by[:120], "at": timezone.now().isoformat(), "before": before}]
    boundary.save()
    changes = ms.recalculate_many(ms.measurements_for_source("room_boundary", boundary.id), by=by, reason="Room boundary changed")
    created = ms.ensure_room_measurements(boundary)
    return {"room": room_payload(boundary), "changes": changes, "measurements": [str(m.id) for m in created]}


def list_rooms(project: Project) -> list[dict]:
    return [room_payload(b) for b in project.room_boundaries.exclude(status=RoomBoundary.Status.SUPERSEDED).order_by("created_at")]


def host_payloads_for_wall(wall: WallRun) -> list[dict]:
    from core.services.measurements import opening_host_payload

    return [opening_host_payload(h) for h in wall.opening_hosts.exclude(status=OpeningHost.Status.DETACHED)]
