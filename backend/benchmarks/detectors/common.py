"""Shared primitive filtering, text association and wall-context helpers."""
from __future__ import annotations

import math
import re

from grids.detection.primitives import PageFrame, Segment, TextItem

from .geometry import (
    angle_difference_deg,
    bbox_centre,
    bbox_from_points,
    bbox_iou,
    point_distance,
    point_line_distance,
    project_point,
    segment_angle_deg,
)

DOOR_TAG_RE = re.compile(r"(?<![A-Za-z])D\s?0?(\d{1,3})(?![0-9])")
WINDOW_TAG_RE = re.compile(r"(?<![A-Za-z])W\s?0?(\d{1,3})(?![0-9])")
DOOR_WORD_RE = re.compile(r"\b(door|doors|hinged|sliding|pocket|folding|double)\b", re.I)
WINDOW_WORD_RE = re.compile(r"\b(window|windows|casement|glazing|fixed|awning)\b", re.I)


def line_bbox(line: Segment) -> list[float]:
    return [
        min(line.x0, line.x1),
        min(line.y0, line.y1),
        max(line.x0, line.x1),
        max(line.y0, line.y1),
    ]


def line_endpoints(line: Segment) -> list[tuple[float, float]]:
    return [(line.x0, line.y0), (line.x1, line.y1)]


def line_to_segment(line: Segment) -> list[list[float]]:
    return [[line.x0, line.y0], [line.x1, line.y1]]


def segment_bbox(segment: list[list[float]]) -> list[float]:
    return bbox_from_points([tuple(segment[0]), tuple(segment[1])])


def segment_length(segment: list[list[float]]) -> float:
    return point_distance(segment[0], segment[1])


def segment_midpoint(segment: list[list[float]]) -> tuple[float, float]:
    return (
        (segment[0][0] + segment[1][0]) / 2.0,
        (segment[0][1] + segment[1][1]) / 2.0,
    )


def text_tag_kind(text: str) -> tuple[str | None, str]:
    raw = (text or "").strip()
    if DOOR_TAG_RE.fullmatch(raw) or DOOR_TAG_RE.search(raw):
        return "door", "tag"
    if WINDOW_TAG_RE.fullmatch(raw) or WINDOW_TAG_RE.search(raw):
        return "window", "tag"
    if DOOR_WORD_RE.search(raw):
        return "door", "keyword"
    if WINDOW_WORD_RE.search(raw):
        return "window", "keyword"
    return None, ""


def associate_texts(
    texts: list[TextItem],
    bbox_pt: list[float],
    frame: PageFrame,
    *,
    radius_pt: float,
    max_items: int = 8,
) -> list[dict]:
    """Nearby text items with normalised bboxes and distances to ``bbox_pt``."""
    cx, cy = bbox_centre(bbox_pt)
    results = []
    for text in texts:
        dx = max(bbox_pt[0] - text.cx, 0.0, text.cx - bbox_pt[2])
        dy = max(bbox_pt[1] - text.cy, 0.0, text.cy - bbox_pt[3])
        distance = math.hypot(dx, dy)
        if distance > radius_pt:
            continue
        nx0, ny0 = frame.normalise(text.cx - text.width / 2, text.cy - text.height / 2)
        nx1, ny1 = frame.normalise(text.cx + text.width / 2, text.cy + text.height / 2)
        results.append(
            {
                "text": text.text,
                "bbox": [min(nx0, nx1), min(ny0, ny1), max(nx0, nx1), max(ny0, ny1)],
                "distance_pt": round(distance, 2),
                "confidence": text.confidence,
                "source": text.source,
                "tag_kind": text_tag_kind(text.text)[0],
            }
        )
    results.sort(key=lambda item: item["distance_pt"])
    return results[:max_items]


def find_wall_gap_support(
    lines: list[Segment],
    opening_a: tuple[float, float],
    opening_b: tuple[float, float],
    *,
    tolerance_pt: float = 8.0,
) -> dict:
    """Find wall-like line work continuing beyond both ends of an opening."""
    length = point_distance(opening_a, opening_b)
    if length <= 1e-6:
        return {"support": 0.0, "wall_lines": []}
    opening_angle = math.degrees(
        math.atan2(opening_b[1] - opening_a[1], opening_b[0] - opening_a[0])
    ) % 180.0
    min_wall_length = max(8.0, 0.25 * length)
    wall_lines = []
    before = 0.0
    after = 0.0
    for line in lines:
        if line.length < min_wall_length:
            continue
        if angle_difference_deg(segment_angle_deg(line_to_segment(line)), opening_angle) > 12.0:
            continue
        mid_dist = point_line_distance(((line.x0 + line.x1) / 2, (line.y0 + line.y1) / 2), opening_a, opening_b)
        if mid_dist > max(tolerance_pt, 0.12 * length):
            continue
        proj0 = project_point((line.x0, line.y0), opening_a, opening_b)
        proj1 = project_point((line.x1, line.y1), opening_a, opening_b)
        low, high = sorted((proj0, proj1))
        # Extent before the hinge or after the far jamb.
        if low < -0.05:
            before = max(before, min(1.0, -low))
        if high > 1.05:
            after = max(after, min(1.0, high - 1.0))
        if low < 0.05 or high > 0.95 or mid_dist <= tolerance_pt:
            wall_lines.append(
                {
                    "type": "line",
                    "id": line.id,
                    "role": "wall_context",
                    "segment": line_to_segment(line),
                    "length": round(line.length, 2),
                }
            )
    support = 0.5 * before + 0.5 * after
    if before > 0 and after > 0:
        support = max(support, 0.85)
    return {"support": min(1.0, support), "wall_lines": wall_lines[:6]}


def find_parallel_lines(
    lines: list[Segment],
    *,
    angle_tolerance_deg: float = 4.0,
    min_length: float = 2.0,
) -> list[list[Segment]]:
    """Group lines by undirected orientation (simple angular clustering)."""
    eligible = [line for line in lines if line.length >= min_length]
    eligible.sort(key=lambda line: -line.length)
    groups: list[list[Segment]] = []
    for line in eligible:
        angle = segment_angle_deg(line_to_segment(line))
        placed = False
        for group in groups:
            reference = segment_angle_deg(line_to_segment(group[0]))
            if angle_difference_deg(angle, reference) <= angle_tolerance_deg:
                group.append(line)
                placed = True
                break
        if not placed:
            groups.append([line])
    return groups


def normalise_line_record(line: Segment, frame: PageFrame, role: str) -> dict:
    return {
        "type": "line",
        "id": line.id,
        "role": role,
        "segment": [
            list(frame.normalise(line.x0, line.y0)),
            list(frame.normalise(line.x1, line.y1)),
        ],
        "width": round(line.width, 3),
        "length_pt": round(line.length, 2),
    }


def normalise_curve_record(curve, frame: PageFrame, role: str = "arc") -> dict:
    return {
        "type": "curve",
        "id": curve.id,
        "role": role,
        "bbox": frame.normalise_box(curve.bbox),
        "point_count": len(curve.points),
        "length_pt": round(curve.length, 2),
    }


def text_tag_summary(texts: list[dict]) -> dict:
    doors = []
    windows = []
    for item in texts:
        text = item.get("text", "")
        if DOOR_TAG_RE.search(text):
            doors.append(text)
        if WINDOW_TAG_RE.search(text):
            windows.append(text)
    return {"door_tags": doors, "window_tags": windows}
