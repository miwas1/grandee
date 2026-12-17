"""Isolated wall geometry helpers (Shapely topology, faces, corners, splits).

Nothing in this module writes to the bill or creates occurrences. Temporary
opening closures used to recover room polygons are marked non-billable and are
returned separately so no caller can mistake them for masonry.
"""
from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_UP

from shapely import polygonize_full
from shapely.geometry import LineString
from shapely.ops import unary_union

AREA = Decimal("0.01")


def _linework(segments):
    lines = []
    for item in segments:
        if isinstance(item, dict):
            points = item.get("points") or []
        else:
            points = item
        points = [(float(p[0]), float(p[1])) for p in points if len(p) >= 2]
        if len(points) >= 2:
            lines.append(LineString(points))
    return lines


def _node_lines(lines):
    if not lines:
        return []
    try:
        merged = unary_union(lines)
    except Exception:
        return lines
    if merged.geom_type == "LineString":
        return [merged]
    if merged.geom_type == "MultiLineString":
        return list(merged.geoms)
    if hasattr(merged, "geoms"):
        return [geom for geom in merged.geoms if geom.geom_type in ("LineString", "MultiLineString")]
    return lines


def _coords(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "LineString":
        return [[round(float(x), 6), round(float(y), 6)] for x, y in geom.coords]
    if geom.geom_type == "Polygon":
        return [[round(float(x), 6), round(float(y), 6)] for x, y in geom.exterior.coords]
    if hasattr(geom, "geoms"):
        return [_coords(part) for part in geom.geoms]
    return []


def polygonize_room_topology(segments, *, closures=()):
    """Node linework and recover room polygons with Shapely polygonize_full.

    ``segments`` are permanent wall lines. ``closures`` are temporary bridges
    across confirmed opening gaps: they participate in polygonisation only and
    are never returned as billable geometry. ``polygonize_full`` diagnostics
    (dangles, cuts, invalid rings) are surfaced as repair issues.
    """
    wall_lines = _linework(segments)
    closure_lines = _linework(closures)
    input_invalid = [line for line in wall_lines + closure_lines if not line.is_simple]
    noded_walls = _node_lines(wall_lines)
    noded_closures = _node_lines(closure_lines)
    # Node walls together with closures so a closure that touches a wall at a
    # new point still closes the ring, while keeping the closure list separate.
    combined = _node_lines(noded_walls + noded_closures)
    polygons, cuts, dangles, invalid = polygonize_full(combined)
    rooms = []
    for polygon in polygons.geoms:
        rooms.append(
            {
                "geometry": "polygon",
                "coordinates": _coords(polygon),
                "holes": [_coords(ring) for ring in polygon.interiors],
                "has_holes": bool(polygon.interiors),
                "area": round(float(polygon.area), 6),
                "source": "wall_topology",
                "temporary_closures_are_not_billable": True,
            }
        )
    issues = []
    for kind, collection, label in (
        ("cut", cuts, "Edge cut by polygonisation; inspect junction."),
        ("dangle", dangles, "Dangling wall edge does not close a room; repair or confirm it is intended."),
        ("invalid_ring", invalid, "Invalid ring (self-intersection or topology error); repair before using rooms."),
    ):
        for geom in collection.geoms:
            issues.append(
                {
                    "kind": kind,
                    "message": label,
                    "coordinates": _coords(geom),
                    "requires_repair": True,
                }
            )
    for line in input_invalid:
        issues.append(
            {
                "kind": "invalid_ring",
                "message": "Invalid ring (self-intersection or topology error); repair before using rooms.",
                "coordinates": _coords(line),
                "requires_repair": True,
            }
        )
    return {
        "rooms": rooms,
        "dangles": [_coords(g) for g in dangles.geoms],
        "cuts": [_coords(g) for g in cuts.geoms],
        "invalid_rings": [_coords(g) for g in invalid.geoms] + [_coords(g) for g in input_invalid],
        "issues": issues,
        "temporary_closures": [
            {
                "coordinates": _coords(line),
                "billable": False,
                "kind": "temporary_opening_closure",
            }
            for line in closure_lines
        ],
        "billable_closures": [],
        "note": "Temporary closures are topology-only and never create billable masonry.",
    }


def _polyline_length(points):
    return sum(
        math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1])
        for i in range(1, len(points))
    )


def _unit_normal(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return (0.0, 0.0)
    return (-dy / length, dx / length)


def offset_faces(points_norm, width_pt, height_pt, *, thickness_m, length_m=None):
    """Return the two faces (left/right) of a wall path as normalised polylines.

    The offset is half the wall thickness converted through the confirmed
    physical length when available. Without a confirmed length the faces are
    returned as pending geometry on the path (offset 0, ``pending_scale``).
    """
    points = [(float(p[0]), float(p[1])) for p in points_norm]
    if len(points) < 2:
        return []
    width_pt = max(float(width_pt), 1.0)
    height_pt = max(float(height_pt), 1.0)
    page_points = [(x * width_pt, y * height_pt) for x, y in points]
    length_pt = _polyline_length(page_points)
    thickness = Decimal(str(thickness_m)) if thickness_m is not None else Decimal("0.100")
    if length_m is not None and Decimal(str(length_m)) > 0 and length_pt > 1e-9:
        scale_m_per_pt = Decimal(str(length_m)) / Decimal(str(length_pt))
        offset_pt = float((thickness / Decimal("2")) / scale_m_per_pt)
        pending_scale = False
    else:
        offset_pt = 0.0
        pending_scale = True
    faces = []
    for face_id, side, sign in (("a", "left", 1.0), ("b", "right", -1.0)):
        shifted = []
        for index, point in enumerate(page_points):
            normals = []
            if index > 0:
                normals.append(_unit_normal(page_points[index - 1], point))
            if index < len(page_points) - 1:
                normals.append(_unit_normal(point, page_points[index + 1]))
            if normals:
                nx = sum(n[0] for n in normals) / len(normals)
                ny = sum(n[1] for n in normals) / len(normals)
                length = math.hypot(nx, ny) or 1.0
                nx, ny = nx / length, ny / length
            else:
                nx = ny = 0.0
            sx = point[0] + sign * nx * offset_pt
            sy = point[1] + sign * ny * offset_pt
            shifted.append([round(min(1.0, max(0.0, sx / width_pt)), 6), round(min(1.0, max(0.0, sy / height_pt)), 6)])
        faces.append(
            {
                "face_id": face_id,
                "side": side,
                "points": shifted,
                "offset_m": str((thickness / Decimal("2")).quantize(Decimal("0.001"))) if not pending_scale else None,
                "offset_pending_scale": pending_scale,
            }
        )
    return faces


def _endpoint_direction(points, at_start):
    if at_start:
        a, b = points[0], points[1]
    else:
        a, b = points[-2], points[-1]
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy) or 1.0
    return (dx / length, dy / length)


def ambiguous_corner_issues(walls, *, tolerance=0.012):
    """Flag ambiguous corners (three+ walls meeting, or acute joins) for review.

    ``walls`` is a list of ``{"id": ..., "points": [[x, y], ...]}``. Parallel
    walls are never merged or flagged as corners.
    """
    issues = []
    endpoints = []
    for wall in walls:
        points = wall.get("points") or []
        if len(points) < 2:
            continue
        endpoints.append((wall.get("id"), points, True, points[0]))
        endpoints.append((wall.get("id"), points, False, points[-1]))
    used = set()
    for index, (wid, points, at_start, point) in enumerate(endpoints):
        if index in used:
            continue
        cluster = [index]
        for other_index in range(index + 1, len(endpoints)):
            if other_index in used:
                continue
            _owid, _opoints, _ostart, other_point = endpoints[other_index]
            if math.hypot(point[0] - other_point[0], point[1] - other_point[1]) <= tolerance:
                cluster.append(other_index)
        if len(cluster) >= 2:
            used.update(cluster)
            members = [endpoints[i] for i in cluster]
            wall_ids = sorted({str(m[0]) for m in members})
            if len(members) >= 3 or len(wall_ids) >= 3:
                issues.append(
                    {
                        "kind": "ambiguous_corner",
                        "reason": "multiple_walls_meet",
                        "point": [round(point[0], 6), round(point[1], 6)],
                        "wall_ids": wall_ids,
                        "requires_review": True,
                    }
                )
                continue
            # Two walls sharing an endpoint: flag an acute/ambiguous join.
            dirs = []
            for _wid, mpoints, mstart, _pt in members:
                dirs.append(_endpoint_direction(mpoints, mstart))
            dot = max(-1.0, min(1.0, dirs[0][0] * dirs[1][0] + dirs[0][1] * dirs[1][1]))
            angle = math.degrees(math.acos(dot))
            # Directions point away from the join; straight continuation is 180.
            if 15.0 <= angle <= 45.0 or 135.0 <= angle <= 165.0:
                issues.append(
                    {
                        "kind": "ambiguous_corner",
                        "reason": "ambiguous_join_angle",
                        "angle_deg": round(angle, 2),
                        "point": [round(point[0], 6), round(point[1], 6)],
                        "wall_ids": wall_ids,
                        "requires_review": True,
                    }
                )
    return issues


def split_polyline(points, fraction=0.5, *, width_pt=1.0, height_pt=1.0):
    """Split a normalised polyline at a fraction of its page length."""
    fraction = min(0.999, max(0.001, float(fraction)))
    pts = [(float(p[0]) * width_pt, float(p[1]) * height_pt) for p in points]
    total = _polyline_length(pts)
    target = total * fraction
    walked = 0.0
    for index in range(1, len(pts)):
        seg = math.hypot(pts[index][0] - pts[index - 1][0], pts[index][1] - pts[index - 1][1])
        if walked + seg >= target and seg > 1e-9:
            t = (target - walked) / seg
            split = (
                pts[index - 1][0] + (pts[index][0] - pts[index - 1][0]) * t,
                pts[index - 1][1] + (pts[index][1] - pts[index - 1][1]) * t,
            )
            left = pts[:index] + [split]
            right = [split] + pts[index:]
            to_norm = lambda seq: [[round(x / width_pt, 6), round(y / height_pt, 6)] for x, y in seq]
            return to_norm(left), to_norm(right)
        walked += seg
    return [[round(p[0], 6), round(p[1], 6)] for p in points], []
