"""Stage 4C: editable room topology proposals from confirmed wall geometry.

Extends the existing ``wall_geometry.polygonize_room_topology`` service. All
work happens on derived copies: wall centrelines, wall faces, occurrences and
the bill are never modified. Endpoints are snapped only within local tolerances
when compatible, intersections are noded before ``polygonize_full``, and
eligible opening gaps are closed with temporary non-billable closures. Room
polygons are centreline topology previews; physical floor areas require
verified internal boundaries and measurement inputs later.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import time

from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box as shapely_box
from shapely.ops import nearest_points, split as shapely_split, unary_union

from core.models import Entity, EntityType, WallRun
from core.services import opening_geometry, wall_geometry

DETECTOR_VERSION = "room-topology-1"

DEFAULT_SETTINGS: dict = {
    "version": DETECTOR_VERSION,
    "endpoint_snap_tolerance_pt": 4.0,
    "collinear_tolerance_pt": 1.2,
    "angle_tolerance_deg": 3.0,
    "opening_gap_max_pt": 120.0,
    "opening_tolerance_pt": 10.0,
    "adjacency_tolerance_pt": 8.0,
    "exterior_padding_pt": 20.0,
    "min_room_area_pt2": 25.0,
}

OPENING_CATEGORIES = (
    EntityType.Category.DOOR,
    EntityType.Category.WINDOW,
    EntityType.Category.OPENING,
)

_AREA_TEXT = re.compile(r"^\s*\d+(?:[.,]\d+)?\s*(?:m2|m²|sqm|mm|cm|m)\s*$", re.IGNORECASE)
_DIM_TEXT = re.compile(r"^[\d\s.,'\"x×/()-]+$")
_GENERIC_LABELS = {"mm", "cm", "m", "rev", "scale", "north", "up", "sheet", "drawing"}


class RoomTopologyError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def resolve_settings(overrides: dict | None) -> dict:
    merged = dict(DEFAULT_SETTINGS)
    if overrides:
        for key, value in overrides.items():
            if key == "version" or key not in merged:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if not math.isfinite(float(value)) or float(value) <= 0:
                continue
            merged[key] = float(value)
    return merged


def settings_key(settings: dict) -> str:
    canonical = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16]


def _round(value: float, places: int = 6) -> float:
    return round(float(value), places)


def _norm_points(points, sheet) -> list[list[float]]:
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    return [[_round(p[0] / width), _round(p[1] / height)] for p in points]


def _page_points(points_norm, sheet) -> list[tuple[float, float]]:
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    return [(float(p[0]) * width, float(p[1]) * height) for p in points_norm]


def _ring_to_norm(ring, sheet) -> list[list[float]]:
    return _norm_points(list(ring.coords), sheet)


def _room_polygon_page(room: dict, sheet) -> Polygon | None:
    try:
        exterior = _page_points(room.get("polygon", []), sheet)
        holes = [_page_points(hole, sheet) for hole in room.get("holes", [])]
        if len(exterior) < 3:
            return None
        polygon = Polygon(exterior, holes)
        if not polygon.is_valid:
            polygon = polygon.buffer(0)
        return polygon if not polygon.is_empty else None
    except Exception:
        return None


def _angle_diff(a: float, b: float) -> float:
    diff = abs(a - b) % 180.0
    return min(diff, 180.0 - diff)


def _line_angle(a, b) -> float:
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0


def _selected_wall_runs(sheet, region: list[float] | None) -> list[WallRun]:
    runs = list(
        WallRun.objects.filter(
            sheet=sheet,
            status=WallRun.Status.CONFIRMED,
            sheet_revision=sheet.revision,
        )
        .select_related("sheet__drawing")
        .order_by("created_at", "id")
    )
    selected = []
    for run in runs:
        if run.sheet.floor != sheet.floor:
            continue
        if isinstance(run.metadata, dict) and run.metadata.get("superseded_by_split"):
            continue
        points = run.points or []
        if len(points) < 2:
            continue
        if region and region != [0.0, 0.0, 1.0, 1.0]:
            xs = [float(p[0]) for p in points]
            ys = [float(p[1]) for p in points]
            if max(xs) < region[0] or min(xs) > region[2] or max(ys) < region[1] or min(ys) > region[3]:
                continue
        selected.append(run)
    return selected


def wall_geometry_fingerprint(wall_runs: list[WallRun], sheet) -> str:
    payload = json.dumps(
        {
            "sheet_revision": sheet.revision,
            "floor": sheet.floor,
            "width_pt": sheet.width_pt,
            "height_pt": sheet.height_pt,
            "walls": sorted(
                (
                    {
                        "id": str(run.id),
                        "points": [[_round(p[0]), _round(p[1])] for p in (run.points or [])],
                        "status": run.status,
                    }
                    for run in wall_runs
                ),
                key=lambda row: row["id"],
            ),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _wall_segments(wall_runs: list[WallRun], sheet) -> list[dict]:
    segments = []
    for run in wall_runs:
        points = _page_points(run.points or [], sheet)
        for index in range(len(points) - 1):
            a, b = points[index], points[index + 1]
            if math.hypot(b[0] - a[0], b[1] - a[1]) <= 1e-6:
                continue
            segments.append(
                {
                    "id": f"{run.id}:{index}",
                    "wall_run_id": str(run.id),
                    "segment_index": index,
                    "a": [a[0], a[1]],
                    "b": [b[0], b[1]],
                    "a_orig": [a[0], a[1]],
                    "b_orig": [b[0], b[1]],
                }
            )
    return segments


def _segments_compatible(seg_a: dict, seg_b: dict, settings: dict) -> bool:
    angle_a = _line_angle(seg_a["a"], seg_a["b"])
    angle_b = _line_angle(seg_b["a"], seg_b["b"])
    diff = _angle_diff(angle_a, angle_b)
    if diff > settings["angle_tolerance_deg"]:
        return True
    # Parallel segments only snap when collinear; parallel offset walls stay apart.
    ux, uy = math.cos(math.radians(angle_a)), math.sin(math.radians(angle_a))
    offset = abs(-uy * (seg_b["a"][0] - seg_a["a"][0]) + ux * (seg_b["a"][1] - seg_a["a"][1]))
    return offset <= settings["collinear_tolerance_pt"]


def snap_segments(segments: list[dict], settings: dict, sheet) -> tuple[list[dict], list[dict]]:
    """Snap nearby compatible endpoints on a derived copy; return copy + evidence."""
    copy_segments = copy.deepcopy(segments)
    tolerance = settings["endpoint_snap_tolerance_pt"]
    endpoints = []
    for index, segment in enumerate(copy_segments):
        endpoints.append(
            {"key": (index, "a"), "segment_index": index, "end": "a", "point": segment["a"]}
        )
        endpoints.append(
            {"key": (index, "b"), "segment_index": index, "end": "b", "point": segment["b"]}
        )
    parent = list(range(len(endpoints)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    for i in range(len(endpoints)):
        for j in range(i + 1, len(endpoints)):
            if endpoints[i]["segment_index"] == endpoints[j]["segment_index"]:
                continue
            distance = math.hypot(
                endpoints[i]["point"][0] - endpoints[j]["point"][0],
                endpoints[i]["point"][1] - endpoints[j]["point"][1],
            )
            if distance > tolerance:
                continue
            if not _segments_compatible(
                copy_segments[endpoints[i]["segment_index"]],
                copy_segments[endpoints[j]["segment_index"]],
                settings,
            ):
                continue
            union(i, j)

    clusters: dict[int, list[int]] = {}
    for index in range(len(endpoints)):
        clusters.setdefault(find(index), []).append(index)
    evidence = []
    moved = set()
    for members in clusters.values():
        if len(members) < 2:
            continue
        xs = [endpoints[m]["point"][0] for m in members]
        ys = [endpoints[m]["point"][1] for m in members]
        centroid = (sum(xs) / len(xs), sum(ys) / len(ys))
        originals = [list(endpoints[m]["point"]) for m in members]
        max_distance = max(
            math.hypot(point[0] - centroid[0], point[1] - centroid[1]) for point in originals
        )
        for member in members:
            endpoint = endpoints[member]
            segment = copy_segments[endpoint["segment_index"]]
            segment[endpoint["end"]] = [centroid[0], centroid[1]]
            moved.add(endpoint["key"])
        evidence.append(
            {
                "kind": "endpoint_cluster",
                "segment_ids": sorted(
                    {copy_segments[endpoints[m]["segment_index"]]["id"] for m in members}
                ),
                "original_points": _norm_points(originals, sheet),
                "snapped_point": _norm_points([centroid], sheet)[0],
                "max_move_pt": _round(max_distance, 3),
            }
        )

    # Endpoint-to-segment snap: close a small T-junction gap without moving
    # parallel offset walls.
    for index, segment in enumerate(copy_segments):
        for end in ("a", "b"):
            if (index, end) in moved:
                continue
            point = segment[end]
            best = None
            for other_index, other in enumerate(copy_segments):
                if other_index == index:
                    continue
                angle_diff = _angle_diff(
                    _line_angle(segment["a"], segment["b"]),
                    _line_angle(other["a"], other["b"]),
                )
                if angle_diff <= settings["angle_tolerance_deg"]:
                    ux = other["b"][0] - other["a"][0]
                    uy = other["b"][1] - other["a"][1]
                    length = math.hypot(ux, uy) or 1.0
                    offset = abs(
                        -(uy / length) * (point[0] - other["a"][0])
                        + (ux / length) * (point[1] - other["a"][1])
                    )
                    if offset > settings["collinear_tolerance_pt"]:
                        continue
                line = LineString([other["a"], other["b"]])
                nearest = nearest_points(Point(point), line)[1]
                distance = math.hypot(nearest.x - point[0], nearest.y - point[1])
                if distance <= 1e-6 or distance > tolerance:
                    continue
                if best is None or distance < best[0]:
                    best = (distance, (nearest.x, nearest.y), other_index)
            if best is not None:
                distance, snapped, other_index = best
                segment[end] = [snapped[0], snapped[1]]
                evidence.append(
                    {
                        "kind": "endpoint_to_segment",
                        "segment_ids": sorted([segment["id"], copy_segments[other_index]["id"]]),
                        "original_points": _norm_points([point], sheet),
                        "snapped_point": _norm_points([snapped], sheet)[0],
                        "max_move_pt": _round(distance, 3),
                    }
                )
    return copy_segments, evidence


def _sheet_openings(sheet, region=None) -> list[dict]:
    entities = list(
        Entity.objects.filter(
            sheet=sheet,
            entity_type__category__in=OPENING_CATEGORIES,
            duplicate_of__isnull=True,
        )
        .exclude(verification=Entity.Verification.REJECTED)
        .select_related("entity_type", "sheet__drawing")
        .order_by("created_at", "id")
    )
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    rows = []
    for entity in entities:
        evidence = opening_geometry.opening_evidence_payload(entity, sheet)
        point_norm = None
        point_page = None
        if entity.x is not None and entity.y is not None:
            point_norm = [entity.x, entity.y]
            point_page = (entity.x * width, entity.y * height)
        elif evidence.get("bbox") and len(evidence["bbox"]) == 4:
            box = evidence["bbox"]
            point_norm = [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]
            point_page = (point_norm[0] * width, point_norm[1] * height)
        if region and region != [0.0, 0.0, 1.0, 1.0] and point_norm is not None:
            if not (region[0] <= point_norm[0] <= region[2] and region[1] <= point_norm[1] <= region[3]):
                continue
        span_page = None
        if evidence.get("span"):
            span_page = [
                (evidence["span"][0][0] * width, evidence["span"][0][1] * height),
                (evidence["span"][1][0] * width, evidence["span"][1][1] * height),
            ]
        rows.append(
            {
                "occurrence_id": str(entity.id),
                "reference": entity.reference,
                "category": entity.entity_type.category,
                "tag": entity.tag,
                "evidence": evidence,
                "point_norm": point_norm,
                "point_page": point_page,
                "span_page": span_page,
                "bbox_page": (
                    [
                        evidence["bbox"][0] * width,
                        evidence["bbox"][1] * height,
                        evidence["bbox"][2] * width,
                        evidence["bbox"][3] * height,
                    ]
                    if evidence.get("bbox") and len(evidence["bbox"]) == 4
                    else None
                ),
            }
        )
    return rows


def _opening_covers_gap(opening: dict, gap_a, gap_b, settings: dict) -> bool:
    gap_line = LineString([gap_a, gap_b])
    gap_length = gap_line.length
    if gap_length <= 1e-6:
        return False
    tolerance = settings["opening_tolerance_pt"]
    gap_angle = _line_angle(gap_a, gap_b)
    span = opening.get("span_page")
    if span and math.hypot(span[1][0] - span[0][0], span[1][1] - span[0][1]) > 1e-6:
        span_line = LineString(span)
        if _angle_diff(gap_angle, _line_angle(span[0], span[1])) > 15.0:
            return False
        if gap_line.distance(span_line) > tolerance:
            return False
        gap_mid = gap_line.interpolate(0.5, normalized=True)
        return span_line.distance(gap_mid) <= max(tolerance, gap_length * 0.6)
    bbox = opening.get("bbox_page")
    if bbox:
        centre = Point((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
        return gap_line.distance(centre) <= tolerance
    point = opening.get("point_page")
    if point:
        return gap_line.distance(Point(point[0], point[1])) <= tolerance
    return False


def find_opening_closures(
    segments: list[dict],
    openings: list[dict],
    wall_runs: list[WallRun],
    sheet,
    settings: dict,
) -> list[dict]:
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    closures = []
    seen = set()

    def add_closure(a, b, opening, wall_ids, reason):
        key = (
            tuple(sorted((_round(a[0]), _round(a[1]), _round(b[0]), _round(b[1])))),
            opening["occurrence_id"] if opening else "",
        )
        if key in seen:
            return
        seen.add(key)
        closures.append(
            {
                "kind": "temporary_opening_closure",
                "billable": False,
                "opening_occurrence_id": opening["occurrence_id"] if opening else None,
                "opening_reference": opening["reference"] if opening else "",
                "wall_run_ids": sorted(set(wall_ids)),
                "gap_length_pt": _round(math.hypot(b[0] - a[0], b[1] - a[1]), 3),
                "reason": reason,
                "points": _norm_points([a, b], sheet),
                "points_page": [[a[0], a[1]], [b[0], b[1]]],
            }
        )

    # Gap between collinear wall segment endpoints covered by an opening span.
    endpoint_pairs = []
    for i, seg_a in enumerate(segments):
        for end_a in ("a", "b"):
            point_a = seg_a[end_a]
            for j, seg_b in enumerate(segments):
                if i == j:
                    continue
                for end_b in ("a", "b"):
                    point_b = seg_b[end_b]
                    if point_a is point_b:
                        continue
                    gap = math.hypot(point_b[0] - point_a[0], point_b[1] - point_a[1])
                    if gap <= 1e-3 or gap > settings["opening_gap_max_pt"]:
                        continue
                    angle_a = _line_angle(seg_a["a"], seg_a["b"])
                    angle_b = _line_angle(seg_b["a"], seg_b["b"])
                    if _angle_diff(angle_a, angle_b) > 5.0:
                        continue
                    ux, uy = math.cos(math.radians(angle_a)), math.sin(math.radians(angle_a))
                    offset = abs(
                        -uy * (point_b[0] - point_a[0]) + ux * (point_b[1] - point_a[1])
                    )
                    if offset > max(2.0, settings["collinear_tolerance_pt"] * 2.0):
                        continue
                    endpoint_pairs.append((gap, point_a, point_b, seg_a, seg_b))
    endpoint_pairs.sort(key=lambda row: row[0])
    for _gap, point_a, point_b, seg_a, seg_b in endpoint_pairs:
        for opening in openings:
            if _opening_covers_gap(opening, point_a, point_b, settings):
                add_closure(
                    point_a,
                    point_b,
                    opening,
                    [seg_a["wall_run_id"], seg_b["wall_run_id"]],
                    "opening_span_covers_gap",
                )
                break

    # Wall-run gap evidence naming an opening (from Stage 4A proposals).
    opening_by_id = {row["occurrence_id"]: row for row in openings}
    for run in wall_runs:
        loc = run.location_evidence if isinstance(run.location_evidence, dict) else {}
        prop = loc.get("proposal_evidence") if isinstance(loc.get("proposal_evidence"), dict) else {}
        for source in (prop, loc):
            for gap in source.get("gaps") or []:
                if not isinstance(gap, dict):
                    continue
                opening_ids = [str(value) for value in (gap.get("opening_ids") or [])]
                if not opening_ids:
                    continue
                points = gap.get("points")
                if not isinstance(points, list) or len(points) < 2:
                    continue
                a = (float(points[0][0]) * width, float(points[0][1]) * height)
                b = (float(points[-1][0]) * width, float(points[-1][1]) * height)
                if math.hypot(b[0] - a[0], b[1] - a[1]) > settings["opening_gap_max_pt"]:
                    continue
                opening = next(
                    (opening_by_id[oid] for oid in opening_ids if oid in opening_by_id), None
                )
                if opening is not None:
                    add_closure(
                        a,
                        b,
                        opening,
                        [str(run.id)],
                        "wall_evidence_opening_gap",
                    )
    return closures


def _page_texts(sheet) -> list[dict]:
    try:
        from benchmarks.detectors.vector_geometry import extract_page_vector

        field = sheet.drawing.file
        with field.storage.open(field.name, "rb") as handle:
            pdf_bytes = handle.read()
        vector = extract_page_vector(
            pdf_bytes,
            sheet.page_number,
            cache_key=sheet.drawing.sha256 or None,
            use_cache=True,
        )
        return [
            {
                "text": text.text.strip(),
                "cx": float(text.cx),
                "cy": float(text.cy),
                "width": float(text.width),
                "height": float(text.height),
            }
            for text in vector.texts
            if text.text and text.text.strip()
        ]
    except Exception:
        return []


def _plausible_label(text: str) -> bool:
    value = text.strip()
    if len(value) < 2:
        return False
    if not re.search(r"[A-Za-z]", value):
        return False
    if _AREA_TEXT.match(value) or _DIM_TEXT.match(value):
        return False
    if value.lower() in _GENERIC_LABELS:
        return False
    return True


def _room_labels(polygon_page: Polygon, texts: list[dict], sheet) -> dict:
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    candidates = []
    seen = set()
    for text in texts or []:
        point = Point(text["cx"], text["cy"])
        if not polygon_page.buffer(2.0).covers(point):
            continue
        value = text["text"].strip()
        if not _plausible_label(value) or value in seen:
            continue
        seen.add(value)
        candidates.append(
            {
                "text": value,
                "centre": [_round(text["cx"] / width), _round(text["cy"] / height)],
            }
        )
    if not candidates:
        status = "absent"
        name = ""
    elif len(candidates) == 1:
        status = "single"
        name = candidates[0]["text"]
    else:
        status = "multiple"
        name = ""
    return {"name": name, "name_status": status, "label_candidates": candidates}


def _wall_context(wall_runs: list[WallRun], sheet) -> list[dict]:
    context = []
    for run in wall_runs:
        points = [list(p) for p in (run.points or [])]
        faces = wall_geometry.offset_faces(
            points,
            sheet.width_pt,
            sheet.height_pt,
            thickness_m=run.thickness_m,
            length_m=run.length_m,
        )
        face_map = {face["face_id"]: face["points"] for face in faces}
        loc = run.location_evidence if isinstance(run.location_evidence, dict) else {}
        grid = loc.get("grid_reference")
        grid_text = grid.get("grid_text", "") if isinstance(grid, dict) else (grid or "")
        context.append(
            {
                "wall_run_id": str(run.id),
                "reference": run.reference,
                "points": points,
                "thickness_m": f"{run.thickness_m:.3f}",
                "length_m": f"{run.length_m:.3f}" if run.length_m is not None else None,
                "grid_reference": grid_text,
                "faces": face_map,
                "face_pending_scale": bool(faces and faces[0].get("offset_pending_scale")),
            }
        )
    return context


def _room_adjacency(
    polygon_page: Polygon,
    centroid_page: Point,
    walls_context: list[dict],
    sheet,
    settings: dict,
) -> list[dict]:
    tolerance = settings["adjacency_tolerance_pt"]
    adjacency = []
    boundary = polygon_page.boundary
    for wall in walls_context:
        wall_points = _page_points(wall["points"], sheet)
        if len(wall_points) < 2:
            continue
        line = LineString(wall_points)
        distance = boundary.distance(line)
        if distance > tolerance:
            continue
        shared = boundary.intersection(line.buffer(tolerance)).length
        if shared <= 0.5 and distance > tolerance:
            continue
        # Face side from the nearest wall segment to the room centroid.
        best_segment = None
        for index in range(len(wall_points) - 1):
            a, b = wall_points[index], wall_points[index + 1]
            seg = LineString([a, b])
            seg_distance = centroid_page.distance(seg)
            if best_segment is None or seg_distance < best_segment[0]:
                best_segment = (seg_distance, a, b)
        if best_segment is None:
            continue
        _dist, a, b = best_segment
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        signed = -uy * (centroid_page.x - a[0]) + ux * (centroid_page.y - a[1])
        face_id = "a" if signed >= 0 else "b"
        side = "left" if face_id == "a" else "right"
        face_points = (wall.get("faces") or {}).get(face_id) or wall["points"]
        adjacency.append(
            {
                "wall_run_id": wall["wall_run_id"],
                "wall_reference": wall["reference"],
                "wall_points": wall["points"],
                "grid_reference": wall.get("grid_reference", ""),
                "face_id": face_id,
                "face_label": f"Face {face_id.upper()}",
                "side": side,
                "face_points": face_points,
                "face_offset_pending_scale": bool(wall.get("face_pending_scale")),
                "distance_pt": _round(distance, 3),
                "shared_length_pt": _round(shared, 3),
            }
        )
    adjacency.sort(key=lambda row: (-row["shared_length_pt"], row["distance_pt"]))
    return adjacency


def _exterior_spaces(rooms_page: list[dict], walls_context: list[dict], sheet, settings: dict) -> list[dict]:
    if not rooms_page:
        return []
    all_points = []
    for wall in walls_context:
        all_points.extend(_page_points(wall["points"], sheet))
    if not all_points:
        return []
    xs = [p[0] for p in all_points]
    ys = [p[1] for p in all_points]
    pad = settings["exterior_padding_pt"]
    bbox = shapely_box(min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
    room_union = unary_union([row["polygon"] for row in rooms_page if row["polygon"] is not None])
    try:
        difference = bbox.difference(room_union)
    except Exception:
        return []
    polygons = []
    if difference.geom_type == "Polygon":
        polygons = [difference]
    elif difference.geom_type == "MultiPolygon":
        polygons = list(difference.geoms)
    elif hasattr(difference, "geoms"):
        polygons = [geom for geom in difference.geoms if geom.geom_type == "Polygon"]
    exterior = []
    for index, polygon in enumerate(polygons):
        if polygon.area < settings["min_room_area_pt2"]:
            continue
        exterior.append(
            {
                "exterior_id": f"ext_{index + 1}",
                "space_type": "exterior",
                "is_room": False,
                "polygon": _ring_to_norm(polygon.exterior, sheet),
                "holes": [_ring_to_norm(ring, sheet) for ring in polygon.interiors],
                "area_preview_pt2": _round(polygon.area, 3),
                "area_unit": "pt^2",
                "physical_floor_area_m2": None,
                "note": "Unbounded exterior space around the room topology; not a room.",
                "_geom": polygon,
            }
        )
    return exterior


def _build_room_payload(
    polygon_page: Polygon,
    sheet,
    texts: list[dict],
    walls_context: list[dict],
    settings: dict,
    *,
    room_id: str | None = None,
    name_override: str | None = None,
    manual_edits: int = 0,
    review_status: str = "pending_review",
) -> dict:
    if polygon_page is None or polygon_page.is_empty or polygon_page.geom_type != "Polygon":
        raise RoomTopologyError("A room boundary must be a single valid polygon.")
    if not polygon_page.is_valid:
        polygon_page = polygon_page.buffer(0)
        if polygon_page.geom_type != "Polygon":
            raise RoomTopologyError("A room boundary must be a single valid polygon.")
    polygon_norm = _ring_to_norm(polygon_page.exterior, sheet)
    if room_id is None:
        room_id = "rm_" + hashlib.sha1(
            json.dumps(polygon_norm, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:12]
    centroid = polygon_page.centroid
    labels = _room_labels(polygon_page, texts, sheet)
    if name_override is not None:
        name = name_override.strip()
        name_status = "manual"
    else:
        name = labels["name"]
        name_status = labels["name_status"]
    adjacency = _room_adjacency(polygon_page, centroid, walls_context, sheet, settings)
    return {
        "room_id": room_id,
        "polygon": polygon_norm,
        "holes": [_ring_to_norm(ring, sheet) for ring in polygon_page.interiors],
        "has_holes": bool(polygon_page.interiors),
        "centroid": [_round(centroid.x / max(sheet.width_pt, 1.0)), _round(centroid.y / max(sheet.height_pt, 1.0))],
        "area_preview_pt2": _round(polygon_page.area, 3),
        "area_unit": "pt^2",
        "physical_floor_area_m2": None,
        "is_topology_preview": True,
        "space_type": "room",
        "source": "centreline_topology",
        "name": name,
        "name_status": name_status,
        "label_candidates": labels["label_candidates"],
        "review_status": review_status,
        "manual_edits": manual_edits,
        "wall_face_adjacency": adjacency,
        "touches_exterior": False,
        "evidence_version": hashlib.sha1(
            json.dumps(polygon_norm, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:16],
    }


def _public_result(result: dict) -> dict:
    return {key: value for key, value in result.items() if not key.startswith("_")}


def build_room_result(
    sheet,
    wall_runs: list[WallRun],
    settings: dict,
    region: list[float],
) -> dict:
    started = time.perf_counter()
    segments = _wall_segments(wall_runs, sheet)
    snapped, snap_evidence = snap_segments(segments, settings, sheet)
    openings = _sheet_openings(sheet, region)
    closures = find_opening_closures(snapped, openings, wall_runs, sheet, settings)
    texts = _page_texts(sheet)
    walls_context = _wall_context(wall_runs, sheet)
    wall_payloads = [
        {
            "wall_run_id": wall["wall_run_id"],
            "reference": wall["reference"],
            "points": wall["points"],
            "faces": wall["faces"],
            "face_pending_scale": wall["face_pending_scale"],
            "grid_reference": wall["grid_reference"],
            "sheet_revision": sheet.revision,
            "floor": sheet.floor,
        }
        for wall in walls_context
    ]
    linework = [[seg["a"], seg["b"]] for seg in snapped]
    closure_lines = [closure["points_page"] for closure in closures]
    topology = wall_geometry.polygonize_room_topology(linework, closures=closure_lines)

    rooms_page = []
    for entry in topology["rooms"]:
        try:
            holes = [
                [(float(p[0]), float(p[1])) for p in ring]
                for ring in (entry.get("holes") or [])
            ]
            polygon = Polygon(
                [(float(p[0]), float(p[1])) for p in entry["coordinates"]], holes
            )
            if not polygon.is_valid:
                polygon = polygon.buffer(0)
            if polygon.geom_type == "Polygon" and polygon.area >= settings["min_room_area_pt2"]:
                rooms_page.append({"polygon": polygon})
        except Exception:
            continue
    exterior = _exterior_spaces(rooms_page, walls_context, sheet, settings)
    exterior_geoms = [row["_geom"] for row in exterior]
    exterior_union = unary_union(exterior_geoms) if exterior_geoms else None
    exterior_boundary = exterior_union.boundary if exterior_union is not None else None
    rooms = []
    for index, entry in enumerate(rooms_page):
        polygon = entry["polygon"]
        room = _build_room_payload(
            polygon,
            sheet,
            texts,
            walls_context,
            settings,
            room_id=f"rm_{index + 1:02d}_{hashlib.sha1(json.dumps(_ring_to_norm(polygon.exterior, sheet), separators=(',', ':')).encode('utf-8')).hexdigest()[:8]}",
        )
        if exterior_boundary is not None:
            room["touches_exterior"] = bool(
                polygon.boundary.distance(exterior_boundary) <= settings["adjacency_tolerance_pt"]
            )
        rooms.append(room)
    rooms.sort(key=lambda row: (row["centroid"][1], row["centroid"][0], row["room_id"]))

    def convert_issues(issues, prefix):
        output = []
        for index, issue in enumerate(issues):
            coords = issue.get("coordinates") or []
            # wall_geometry returns coordinates either [[x,y],...] or nested lists.
            flat = coords if coords and isinstance(coords[0], (list, tuple)) and coords[0] and isinstance(coords[0][0], (int, float)) else []
            if flat:
                norm = _norm_points(flat, sheet)
                xs = [p[0] for p in norm]
                ys = [p[1] for p in norm]
                repair = [_round((min(xs) + max(xs)) / 2), _round((min(ys) + max(ys)) / 2)]
                box = [_round(min(xs)), _round(min(ys)), _round(max(xs)), _round(max(ys))]
            else:
                norm = []
                repair = None
                box = None
            output.append(
                {
                    "issue_id": f"{prefix}_{index + 1}",
                    "kind": issue.get("kind", prefix),
                    "message": issue.get("message", ""),
                    "coordinates": norm,
                    "repair_location": repair,
                    "focus_box": box,
                    "requires_repair": True,
                }
            )
        return output

    repair_issues = convert_issues(topology.get("issues", []), "ri")
    temporary_closures = [
        {
            **{k: v for k, v in closure.items() if k != "points_page"},
            "kind": "temporary_opening_closure",
            "billable": False,
        }
        for closure in closures
    ]
    warnings = []
    if not wall_runs:
        warnings.append("no_confirmed_wall_runs: confirm wall runs before recovering rooms.")
    if not rooms:
        warnings.append("no_enclosed_rooms: linework does not enclose a room; repair dangles or gaps.")
    if repair_issues:
        warnings.append(f"{len(repair_issues)} repair issue(s) need review (dangles, cuts or invalid rings).")
    status = "ok" if rooms else ("no_walls" if not wall_runs else "no_rooms")
    elapsed = (time.perf_counter() - started) * 1000.0
    result = {
        "detector_version": settings["version"],
        "status": status,
        "warnings": warnings,
        "rooms": rooms,
        "exterior_spaces": [{k: v for k, v in row.items() if not k.startswith("_")} for row in exterior],
        "repair_issues": repair_issues,
        "dangles": [row["coordinates"] for row in repair_issues if row["kind"] == "dangle"],
        "cuts": [row["coordinates"] for row in repair_issues if row["kind"] == "cut"],
        "invalid_rings": [row["coordinates"] for row in repair_issues if row["kind"] == "invalid_ring"],
        "temporary_closures": temporary_closures,
        "billable_closures": [],
        "snap_evidence": snap_evidence,
        "walls": wall_payloads,
        "openings": [
            {
                "occurrence_id": opening["occurrence_id"],
                "reference": opening["reference"],
                "category": opening["category"],
                "tag": opening["tag"],
            }
            for opening in openings
        ],
        "counts": {
            "rooms": len(rooms),
            "exterior_spaces": len(exterior),
            "closures": len(temporary_closures),
            "repair_issues": len(repair_issues),
            "dangles": sum(1 for row in repair_issues if row["kind"] == "dangle"),
            "cuts": sum(1 for row in repair_issues if row["kind"] == "cut"),
            "invalid_rings": sum(1 for row in repair_issues if row["kind"] == "invalid_ring"),
            "snapped_endpoints": len(snap_evidence),
            "confirmed_walls": len(wall_runs),
        },
        "timings_ms": {"total_ms": _round(elapsed, 2)},
        "note": (
            "Centreline room polygons are a topology preview only. Physical floor areas require verified "
            "internal boundaries and measurement inputs later. Temporary opening closures are never billable "
            "and never create wall runs, occurrences or bill rows."
        ),
        "_context": {
            "texts": texts,
            "walls": walls_context,
            "settings": settings,
        },
    }
    return result


def re_enrich_rooms(result: dict, sheet, settings: dict) -> None:
    """Recompute exterior spaces and per-room derived fields after manual edits."""
    context = result.get("_context") or {}
    texts = context.get("texts") or []
    walls_context = context.get("walls") or []
    rooms = result.get("rooms") or []
    rooms_page = []
    for room in rooms:
        polygon = _room_polygon_page(room, sheet)
        if polygon is not None:
            rooms_page.append({"polygon": polygon})
    exterior = _exterior_spaces(rooms_page, walls_context, sheet, settings)
    exterior_geoms = [row["_geom"] for row in exterior]
    exterior_union = unary_union(exterior_geoms) if exterior_geoms else None
    exterior_boundary = exterior_union.boundary if exterior_union is not None else None
    for room in rooms:
        polygon = _room_polygon_page(room, sheet)
        if polygon is None:
            continue
        room["polygon"] = _ring_to_norm(polygon.exterior, sheet)
        room["holes"] = [_ring_to_norm(ring, sheet) for ring in polygon.interiors]
        room["has_holes"] = bool(polygon.interiors)
        centroid = polygon.centroid
        room["centroid"] = [
            _round(centroid.x / max(sheet.width_pt, 1.0)),
            _round(centroid.y / max(sheet.height_pt, 1.0)),
        ]
        room["area_preview_pt2"] = _round(polygon.area, 3)
        labels = _room_labels(polygon, texts, sheet)
        if room.get("name_status") != "manual":
            room["name"] = labels["name"]
            room["name_status"] = labels["name_status"]
        room["label_candidates"] = labels["label_candidates"]
        room["wall_face_adjacency"] = _room_adjacency(
            polygon, centroid, walls_context, sheet, settings
        )
        room["touches_exterior"] = bool(
            exterior_boundary is not None
            and polygon.boundary.distance(exterior_boundary) <= settings["adjacency_tolerance_pt"]
        )
        room["evidence_version"] = hashlib.sha1(
            json.dumps(room["polygon"], separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:16]
    result["exterior_spaces"] = [{k: v for k, v in row.items() if not k.startswith("_")} for row in exterior]
    result["rooms"] = rooms
    result["counts"] = {
        **(result.get("counts") or {}),
        "rooms": len(rooms),
        "exterior_spaces": len(exterior),
    }


def parse_room_boundary(points, sheet, settings: dict) -> Polygon:
    if not isinstance(points, (list, tuple)) or len(points) < 3:
        raise RoomTopologyError("A room boundary needs at least three normalised [x, y] points.")
    cleaned = []
    for item in points:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            raise RoomTopologyError("Each room boundary point must be [x, y].")
        try:
            x, y = float(item[0]), float(item[1])
        except (TypeError, ValueError):
            raise RoomTopologyError("Room boundary coordinates must be numbers.")
        if not (math.isfinite(x) and math.isfinite(y) and 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise RoomTopologyError("Room boundary coordinates must be normalised 0..1.")
        cleaned.append((x, y))
    if cleaned[0] != cleaned[-1]:
        cleaned.append(cleaned[0])
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    polygon = Polygon([(x * width, y * height) for x, y in cleaned])
    if not polygon.is_valid or polygon.area <= 0:
        raise RoomTopologyError("The room boundary is not a valid simple polygon.")
    if polygon.area < settings["min_room_area_pt2"]:
        raise RoomTopologyError("The room boundary is too small.")
    return polygon


def split_room_polygon(polygon: Polygon, params: dict) -> tuple[Polygon, Polygon]:
    if polygon is None or polygon.is_empty:
        raise RoomTopologyError("The room polygon is not available.")
    minx, miny, maxx, maxy = polygon.bounds
    if params.get("line") and isinstance(params["line"], list) and len(params["line"]) == 2:
        try:
            a = (float(params["line"][0][0]), float(params["line"][0][1]))
            b = (float(params["line"][1][0]), float(params["line"][1][1]))
        except (TypeError, ValueError, IndexError):
            raise RoomTopologyError("Split line must be two normalised points.")
        line = LineString([a, b])
    else:
        axis = params.get("axis", "x")
        fraction = min(0.95, max(0.05, float(params.get("fraction", 0.5))))
        if axis == "y":
            y = miny + (maxy - miny) * fraction
            line = LineString([(minx - 10, y), (maxx + 10, y)])
        else:
            x = minx + (maxx - minx) * fraction
            line = LineString([(x, miny - 10), (x, maxy + 10)])
    try:
        parts = shapely_split(polygon, line)
    except Exception as exc:
        raise RoomTopologyError(f"Split failed: {exc}")
    polygons = [geom for geom in parts.geoms if geom.geom_type == "Polygon" and geom.area > 0]
    if len(polygons) < 2:
        raise RoomTopologyError("The split line does not divide the room into two polygons.")
    polygons.sort(key=lambda geom: -geom.area)
    return polygons[0], polygons[1]


def merge_room_polygons(first: Polygon, second: Polygon) -> Polygon:
    if first is None or second is None:
        raise RoomTopologyError("Both room polygons are required.")
    if first.distance(second) > 1e-3:
        raise RoomTopologyError("Rooms must touch or overlap to merge.")
    try:
        merged = unary_union([first, second])
    except Exception as exc:
        raise RoomTopologyError(f"Merge failed: {exc}")
    if merged.geom_type != "Polygon":
        raise RoomTopologyError("Merged boundary is not a single polygon.")
    return merged
