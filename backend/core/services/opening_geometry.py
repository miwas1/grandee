"""Opening geometry evidence and fingerprints for Stage 4B host suggestions.

Pure helpers: no database writes. Coordinates are normalised against the
unrotated PDF page for stored evidence; page-point conversion uses the sheet
width/height exactly like the rest of the app. Geometry fingerprints exclude
labels, tags, notes and non-geometric attributes so a changed label alone never
invalidates a host relationship.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from shapely.geometry import LineString, Point

EVIDENCE_VERSION = "host-suggest-1"

GEOMETRY_ATTRIBUTE_KEYS = (
    "opening_span",
    "jamb_a",
    "jamb_b",
    "hinge_point",
    "hinge_x",
    "hinge_y",
    "hinge_side",
    "swing",
    "swing_direction",
)


def _round(value: float, places: int = 6) -> float:
    return round(float(value), places)


def _attr_value(attributes: dict, name: str) -> str | None:
    spec = (attributes or {}).get(name)
    if isinstance(spec, dict):
        value = spec.get("value")
    else:
        value = spec
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _attr_meta(attributes: dict, name: str) -> dict:
    spec = (attributes or {}).get(name)
    if isinstance(spec, dict):
        return {
            "confirmed": bool(spec.get("confirmed")),
            "source": spec.get("source", "user"),
        }
    return {"confirmed": False, "source": "user"}


def _parse_number_list(text: str) -> list[float] | None:
    cleaned = text.strip().strip("[]()")
    for separator in (",", " ", ";", "|"):
        if separator in cleaned:
            parts = [part for part in cleaned.replace(separator, " ").split() if part]
            break
    else:
        parts = [cleaned] if cleaned else []
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return None
    return numbers if numbers else None


def parse_normalised_point(value: Any) -> list[float] | None:
    """Parse ``x,y`` / ``[x, y]`` / ``{x, y}`` into normalised [x, y]."""
    if value is None:
        return None
    if isinstance(value, dict):
        try:
            x, y = float(value["x"]), float(value["y"])
        except (KeyError, TypeError, ValueError):
            return None
    elif isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            x, y = float(value[0]), float(value[1])
        except (TypeError, ValueError):
            return None
    else:
        numbers = _parse_number_list(str(value))
        if not numbers or len(numbers) < 2:
            return None
        x, y = numbers[0], numbers[1]
    if not (math.isfinite(x) and math.isfinite(y) and 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
        return None
    return [_round(x), _round(y)]


def parse_normalised_span(value: Any) -> list[list[float]] | None:
    """Parse two normalised points from JSON, flat four numbers or delimiters."""
    if value is None:
        return None
    parsed = None
    if isinstance(value, str):
        text = value.strip()
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        if parsed is None:
            numbers = _parse_number_list(text)
            if numbers and len(numbers) == 4:
                parsed = [[numbers[0], numbers[1]], [numbers[2], numbers[3]]]
    elif isinstance(value, (list, tuple)):
        parsed = list(value)
    if not parsed:
        return None
    if isinstance(parsed, (list, tuple)) and len(parsed) == 4 and all(
        isinstance(v, (int, float)) for v in parsed
    ):
        parsed = [[parsed[0], parsed[1]], [parsed[2], parsed[3]]]
    if not isinstance(parsed, (list, tuple)) or len(parsed) != 2:
        return None
    a = parse_normalised_point(parsed[0])
    b = parse_normalised_point(parsed[1])
    if a is None or b is None:
        return None
    return [a, b]


def geometry_attributes(attributes: dict) -> dict:
    return {
        key: _attr_value(attributes or {}, key)
        for key in GEOMETRY_ATTRIBUTE_KEYS
        if _attr_value(attributes or {}, key) is not None
    }


def opening_geometry_snapshot(entity, sheet) -> dict:
    """Geometry-only snapshot of an opening occurrence (normalised)."""
    attributes = entity.attributes or {}
    return {
        "occurrence_id": str(entity.id),
        "category": entity.entity_type.category,
        "subtype": entity.subtype or "",
        "x": entity.x,
        "y": entity.y,
        "bbox": list(entity.bbox or []),
        "points": [list(p) for p in (entity.points or [])],
        "sheet_id": str(sheet.id),
        "sheet_revision": sheet.revision,
        "floor": sheet.floor,
        "geometry_attributes": geometry_attributes(attributes),
    }


def opening_geometry_fingerprint(entity, sheet) -> str:
    """Stable hash of opening geometry only (label/tag/notes excluded)."""
    snapshot = opening_geometry_snapshot(entity, sheet)
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def fingerprint_from_snapshot(snapshot: dict) -> str:
    payload = json.dumps(snapshot or {}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def wall_geometry_snapshot(wall_run) -> dict:
    sheet = wall_run.sheet
    return {
        "wall_run_id": str(wall_run.id),
        "sheet_id": str(wall_run.sheet_id),
        "sheet_revision": wall_run.sheet_revision,
        "points": [list(p) for p in (wall_run.points or [])],
        "width_pt": sheet.width_pt,
        "height_pt": sheet.height_pt,
        "status": wall_run.status,
    }


def wall_geometry_fingerprint(wall_run) -> str:
    payload = json.dumps(wall_geometry_snapshot(wall_run), sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def evidence_version(opening_fingerprint: str, wall_fingerprint: str, detector_version: str) -> str:
    payload = f"{opening_fingerprint}|{wall_fingerprint}|{detector_version}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def opening_evidence_payload(entity, sheet) -> dict:
    """Extract exact opening span / hinge / jamb evidence.

    Priority: explicit opening_span attribute, explicit jamb_a/jamb_b
    attributes, then entity points (an opening segment), then a bbox projection
    (computed per wall direction by the scorer), then a point-only fallback.
    A door swing bounding-box centre is never the primary anchor.
    """
    attributes = entity.attributes or {}
    explicit_span = parse_normalised_span(_attr_value(attributes, "opening_span"))
    jamb_a = parse_normalised_point(_attr_value(attributes, "jamb_a"))
    jamb_b = parse_normalised_point(_attr_value(attributes, "jamb_b"))
    jambs = [jamb_a, jamb_b] if jamb_a and jamb_b else None
    hinge = parse_normalised_point(_attr_value(attributes, "hinge_point"))
    if hinge is None:
        hinge_x = _attr_value(attributes, "hinge_x")
        hinge_y = _attr_value(attributes, "hinge_y")
        if hinge_x is not None and hinge_y is not None:
            hinge = parse_normalised_point(f"{hinge_x},{hinge_y}")
    hinge_side = _attr_value(attributes, "hinge_side")
    swing = _attr_value(attributes, "swing") or _attr_value(attributes, "swing_direction")
    points = [list(p) for p in (entity.points or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
    span_source = None
    span = None
    if explicit_span:
        span = explicit_span
        span_source = "explicit_opening_span"
    elif jambs:
        span = jambs
        span_source = "jamb_attributes"
    elif len(points) >= 2:
        span = [points[0][:2], points[-1][:2]]
        span_source = "entity_points"
    elif entity.bbox and len(entity.bbox) == 4:
        span_source = "bbox_projection"
    elif entity.x is not None and entity.y is not None:
        span_source = "point_only"
    used = {
        name: {"value": _attr_value(attributes, name), **_attr_meta(attributes, name)}
        for name in GEOMETRY_ATTRIBUTE_KEYS
        if _attr_value(attributes, name) is not None
    }
    return {
        "occurrence_id": str(entity.id),
        "reference": entity.reference,
        "category": entity.entity_type.category,
        "tag": entity.tag,
        "subtype": entity.subtype or "",
        "sheet_id": str(sheet.id),
        "sheet_revision": sheet.revision,
        "floor": sheet.floor,
        "x": entity.x,
        "y": entity.y,
        "bbox": list(entity.bbox or []),
        "points": points,
        "span_source": span_source,
        "span": span,
        "hinge": hinge,
        "hinge_side": hinge_side,
        "swing": swing,
        "jambs": jambs,
        "attributes_used": used,
        "geometry_fingerprint": opening_geometry_fingerprint(entity, sheet),
    }


def to_page_point(point_norm, sheet) -> tuple[float, float]:
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    return (float(point_norm[0]) * width, float(point_norm[1]) * height)


def to_norm_point(point_pt, sheet) -> list[float]:
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    return [_round(point_pt[0] / width), _round(point_pt[1] / height)]


def point_to_segment_distance(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def wall_points_page(wall_run) -> list[tuple[float, float]]:
    sheet = wall_run.sheet
    return [to_page_point(p, sheet) for p in (wall_run.points or []) if len(p) >= 2]


def line_segment_angle(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0


def angle_difference(a: float, b: float) -> float:
    diff = abs(a - b) % 180.0
    return min(diff, 180.0 - diff)


def point_in_bbox(point_norm, bbox, slack: float = 0.0) -> bool:
    if not bbox or len(bbox) != 4:
        return True
    x, y = float(point_norm[0]), float(point_norm[1])
    return (
        bbox[0] - slack <= x <= bbox[2] + slack
        and bbox[1] - slack <= y <= bbox[3] + slack
    )
