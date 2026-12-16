"""Geometry helpers shared by detectors (PDF points and normalised space)."""
from __future__ import annotations

import math
from typing import Iterable

import numpy as np


def bbox_from_points(points: Iterable[tuple[float, float]]) -> list[float]:
    xs = []
    ys = []
    for x, y in points:
        xs.append(float(x))
        ys.append(float(y))
    if not xs:
        return [0.0, 0.0, 0.0, 0.0]
    return [min(xs), min(ys), max(xs), max(ys)]


def bbox_union(a: list[float], b: list[float]) -> list[float]:
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def bbox_area(box: list[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def bbox_centre(box: list[float]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def bbox_iou(a: list[float], b: list[float]) -> float:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    if inter <= 0:
        return 0.0
    union = bbox_area(a) + bbox_area(b) - inter
    return inter / union if union > 0 else 0.0


def bbox_contains(box: list[float], point: tuple[float, float], margin: float = 0.0) -> bool:
    return (
        box[0] - margin <= point[0] <= box[2] + margin
        and box[1] - margin <= point[1] <= box[3] + margin
    )


def bbox_overlaps(a: list[float], b: list[float], margin: float = 0.0) -> bool:
    return not (
        a[2] + margin < b[0]
        or b[2] + margin < a[0]
        or a[3] + margin < b[1]
        or b[3] + margin < a[1]
    )


def point_distance(a, b) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[1]) - float(b[1]))


def segment_length(segment) -> float:
    return math.hypot(segment[1][0] - segment[0][0], segment[1][1] - segment[0][1])


def segment_angle_deg(segment) -> float:
    """Undirected segment angle in degrees, [0, 180)."""
    return math.degrees(
        math.atan2(segment[1][1] - segment[0][1], segment[1][0] - segment[0][0])
    ) % 180.0


def angle_difference_deg(a: float, b: float) -> float:
    diff = abs(a - b) % 180.0
    return min(diff, 180.0 - diff)


def point_line_distance(point, a, b) -> float:
    ax, ay = a
    bx, by = b
    px, py = point
    dx, dy = bx - ax, by - ay
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return math.hypot(px - ax, py - ay)
    return abs(dx * (ay - py) - (ax - px) * dy) / length


def project_point(point, a, b) -> float:
    """Projection parameter (0..1) of a point onto segment a->b."""
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return 0.0
    return ((point[0] - ax) * dx + (point[1] - ay) * dy) / length2


def point_along_segment(a, b, t: float) -> tuple[float, float]:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def fit_circle(points: list[tuple[float, float]]) -> dict | None:
    """Least-squares circle fit (Kasa) with residual and angular sweep.

    Returns ``None`` when fewer than three distinct points are available.
    """
    pts = np.asarray(points, dtype=float)
    if pts.shape[0] < 3:
        return None
    if np.ptp(pts[:, 0]) < 1e-6 and np.ptp(pts[:, 1]) < 1e-6:
        return None
    A = np.column_stack([2 * pts[:, 0], 2 * pts[:, 1], np.ones(pts.shape[0])])
    b = pts[:, 0] ** 2 + pts[:, 1] ** 2
    try:
        solution, *_ = np.linalg.lstsq(A, b, rcond=None)
    except np.linalg.LinAlgError:
        return None
    cx, cy, c = solution
    radius_sq = c + cx * cx + cy * cy
    if radius_sq <= 0 or not math.isfinite(radius_sq):
        return None
    radius = math.sqrt(radius_sq)
    if radius <= 1e-6 or not math.isfinite(radius):
        return None
    distances = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy)
    residual = float(np.sqrt(np.mean((distances - radius) ** 2)))
    angles = np.degrees(np.arctan2(pts[:, 1] - cy, pts[:, 0] - cx)) % 360.0
    order = np.argsort(angles)
    sorted_angles = angles[order]
    gaps = np.diff(np.concatenate([sorted_angles, sorted_angles[:1] + 360.0]))
    largest_gap_index = int(np.argmax(gaps))
    sweep = 360.0 - float(gaps[largest_gap_index])
    start_angle = float(sorted_angles[(largest_gap_index + 1) % len(sorted_angles)])
    end_angle = (start_angle + sweep) % 360.0
    # Endpoint chord endpoints of the arc.
    start_point = (
        cx + radius * math.cos(math.radians(start_angle)),
        cy + radius * math.sin(math.radians(start_angle)),
    )
    end_point = (
        cx + radius * math.cos(math.radians(end_angle)),
        cy + radius * math.sin(math.radians(end_angle)),
    )
    return {
        "centre": (float(cx), float(cy)),
        "radius": float(radius),
        "rms": residual,
        "sweep_deg": sweep,
        "start_angle": start_angle,
        "end_angle": end_angle,
        "start_point": start_point,
        "end_point": end_point,
        "point_count": int(pts.shape[0]),
    }


def resample_polyline(points: list[tuple[float, float]], count: int = 12) -> list[tuple[float, float]]:
    """Resample a polyline by arc length to roughly ``count`` points."""
    if len(points) <= 1:
        return list(points)
    cumulative = [0.0]
    for index in range(1, len(points)):
        cumulative.append(cumulative[-1] + point_distance(points[index - 1], points[index]))
    total = cumulative[-1]
    if total <= 1e-9:
        return [points[0]]
    result = []
    for step in range(count):
        target = total * step / max(1, count - 1)
        index = 1
        while index < len(cumulative) and cumulative[index] < target:
            index += 1
        if index >= len(points):
            result.append(points[-1])
            continue
        prev = index - 1
        span = cumulative[index] - cumulative[prev]
        t = 0.0 if span <= 1e-12 else (target - cumulative[prev]) / span
        result.append(point_along_segment(points[prev], points[index], t))
    return result


def nms_candidates(
    candidates: list[dict],
    iou_threshold: float = 0.5,
    category_key: str = "entity_category",
) -> list[dict]:
    """Non-maximum suppression by raw score, never merging different categories."""
    ordered = sorted(
        candidates,
        key=lambda item: (-float(item.get("raw_score", 0.0)), str(item.get("candidate_id", ""))),
    )
    kept: list[dict] = []
    for candidate in ordered:
        duplicate = False
        for existing in kept:
            if existing.get(category_key) != candidate.get(category_key):
                continue
            if bbox_iou(existing["bbox"], candidate["bbox"]) >= iou_threshold:
                duplicate = True
                break
        if not duplicate:
            kept.append(candidate)
    return kept


def cluster_by_overlap(
    candidates: list[dict],
    iou_threshold: float = 0.5,
    centre_factor: float = 0.35,
    category_key: str = "entity_category",
) -> list[list[dict]]:
    """Group same-category candidates that describe the same opening."""
    n = len(candidates)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        for j in range(i + 1, n):
            a, b = candidates[i], candidates[j]
            if a.get(category_key) != b.get(category_key):
                continue
            iou = bbox_iou(a["bbox"], b["bbox"])
            ax, ay = bbox_centre(a["bbox"])
            bx, by = bbox_centre(b["bbox"])
            scale = min(
                max(a["bbox"][2] - a["bbox"][0], a["bbox"][3] - a["bbox"][1]),
                max(b["bbox"][2] - b["bbox"][0], b["bbox"][3] - b["bbox"][1]),
            )
            distance = math.hypot(ax - bx, ay - by)
            if iou >= iou_threshold or (scale > 0 and distance <= centre_factor * scale):
                union(i, j)
    groups: dict[int, list[dict]] = {}
    for index, candidate in enumerate(candidates):
        groups.setdefault(find(index), []).append(candidate)
    return list(groups.values())


def canonicalize_points(
    points: list[tuple[float, float]],
    origin: tuple[float, float],
    angle_deg: float,
    scale: float,
    reflect_y: bool = False,
) -> list[tuple[float, float]]:
    """Translate, rotate (align angle to +x) and scale points; optional reflection."""
    rad = math.radians(-angle_deg)
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    result = []
    for x, y in points:
        dx, dy = x - origin[0], y - origin[1]
        rx = dx * cos_a - dy * sin_a
        ry = dx * sin_a + dy * cos_a
        if reflect_y:
            ry = -ry
        result.append((rx / max(scale, 1e-9), ry / max(scale, 1e-9)))
    return result


def weighted_circular_mean_deg(angles: list[tuple[float | None, float]]) -> float | None:
    """Weighted mean of undirected angles (mod 180°)."""
    values = [(angle, weight) for angle, weight in angles if angle is not None]
    if not values:
        return None
    # Double the angle so 0 and 180 agree.
    x = sum(weight * math.cos(math.radians(2 * angle)) for angle, weight in values)
    y = sum(weight * math.sin(math.radians(2 * angle)) for angle, weight in values)
    if abs(x) < 1e-9 and abs(y) < 1e-9:
        return None
    return (math.degrees(math.atan2(y, x)) / 2.0) % 180.0
