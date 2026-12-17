"""Pure matching and candidate-classification helpers for analysis runs.

See ``docs/day-3-integration.md`` ("Matching between a candidate and existing
occurrences ..."). Everything here works on plain dicts / light objects so it
can be unit-tested without PDFs or the database.

Coordinates are normalised ``[x0, y0, x1, y1]`` against the unrotated page.
"""
from __future__ import annotations

import math
import re

DEFAULT_POINT_BOX = 0.012
MATCH_IOU = 0.30
MATCH_CENTRE_DIAGONAL = 0.6

TAG_RE = re.compile(r"^[DW]\d+[A-Z]?$")

OPENING_CATEGORIES = ("door", "window", "opening")


def _field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _finite(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def clean_bbox(raw) -> list[float] | None:
    """A valid normalised ``[x0, y0, x1, y1]`` box, or ``None``."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    values = [_finite(value) for value in raw]
    if any(value is None for value in values):
        return None
    x0, y0, x1, y1 = values  # type: ignore[misc]
    if x1 <= x0 or y1 <= y0:
        return None
    return [round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6)]


def default_point_box(x: float, y: float) -> list[float]:
    half = DEFAULT_POINT_BOX / 2.0
    return [
        round(max(0.0, x - half), 6),
        round(max(0.0, y - half), 6),
        round(min(1.0, x + half), 6),
        round(min(1.0, y + half), 6),
    ]


def entity_box(entity) -> list[float] | None:
    """Symbol boundary for an occurrence; point markers get a default box."""
    bbox = clean_bbox(_field(entity, "bbox"))
    if bbox is not None:
        return bbox
    x = _finite(_field(entity, "x"))
    y = _finite(_field(entity, "y"))
    if x is not None and y is not None:
        return default_point_box(x, y)
    return None


def bbox_centre(box: list[float]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def bbox_diagonal(box: list[float]) -> float:
    return math.hypot(box[2] - box[0], box[3] - box[1])


def bbox_iou(a: list[float], b: list[float]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    intersection = (ix1 - ix0) * (iy1 - iy0)
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    union = area_a + area_b - intersection
    return intersection / union if union > 0 else 0.0


def centre_in_box(point: tuple[float, float], box: list[float]) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def boxes_match(a: list[float], b: list[float]) -> bool:
    """The contract's spatial matching rule for two symbol boxes."""
    if bbox_iou(a, b) >= MATCH_IOU:
        return True
    centre_a, centre_b = bbox_centre(a), bbox_centre(b)
    if centre_in_box(centre_a, b) or centre_in_box(centre_b, a):
        return True
    distance = math.hypot(centre_a[0] - centre_b[0], centre_a[1] - centre_b[1])
    smaller = min(bbox_diagonal(a), bbox_diagonal(b))
    return distance <= MATCH_CENTRE_DIAGONAL * smaller


def spatial_score(a: list[float], b: list[float]) -> float:
    """Ranking score for choosing the best of several matching occurrences."""
    iou = bbox_iou(a, b)
    centre_a, centre_b = bbox_centre(a), bbox_centre(b)
    containment = 1.0 if (centre_in_box(centre_a, b) or centre_in_box(centre_b, a)) else 0.0
    distance = math.hypot(centre_a[0] - centre_b[0], centre_a[1] - centre_b[1])
    smaller = max(min(bbox_diagonal_safe(a), bbox_diagonal(b)), 1e-9)
    closeness = max(0.0, 1.0 - distance / (MATCH_CENTRE_DIAGONAL * smaller))
    return iou + 0.25 * containment + 0.25 * closeness


def bbox_diagonal_safe(box: list[float]) -> float:
    return bbox_diagonal(box)


# ---------------------------------------------------------------------------
# Candidate classification
# ---------------------------------------------------------------------------
def has_class_conflict(candidate: dict) -> bool:
    """True when the ensemble evidence records a resolved class conflict."""
    evidence = candidate.get("supporting_evidence") or {}
    if not isinstance(evidence, dict):
        return False
    if evidence.get("class_conflict"):
        return True
    return bool(evidence.get("class_conflicts"))


def normalize_subtype(value) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if cleaned.lower() in ("", "unknown", "none", "unclassified"):
        return ""
    return cleaned[:40]


def extract_tag(candidate: dict, raw_category: str | None = None) -> str:
    """Tag from associated text matching ``^[DW]\\d+[A-Z]?$``."""
    texts: list[str] = []
    for item in candidate.get("associated_text") or []:
        if isinstance(item, dict):
            value = item.get("text")
        elif isinstance(item, str):
            value = item
        else:
            value = None
        if isinstance(value, str):
            texts.append(value.strip())
    matches = [text for text in texts if TAG_RE.fullmatch(text)]
    if not matches:
        return ""
    prefix = {"door": "D", "window": "W"}.get(str(raw_category or "").lower())
    if prefix:
        for text in matches:
            if text.startswith(prefix):
                return text[:40]
    return matches[0][:40]


def effective_category(
    raw_category: str, raw_score: float, class_conflict: bool, min_score: float
) -> str | None:
    """Door/window -> opening for conflicts or low scores; None drops the candidate.

    A resolved class conflict always becomes an unclassified opening. Otherwise
    a score below ``min_score / 2`` is dropped, and a score below ``min_score``
    but at or above ``min_score / 2`` becomes an unclassified opening.
    """
    if class_conflict:
        return "opening"
    if raw_score < min_score / 2.0:
        return None
    if raw_score < min_score:
        return "opening"
    return raw_category


def candidate_record(
    candidate: dict, *, categories: list[str] | tuple[str, ...], min_score: float
) -> dict | None:
    """Turn a standard detector candidate into a normalised analysis record."""
    if not isinstance(candidate, dict):
        return None
    raw_category = str(candidate.get("entity_category") or "").strip().lower()
    if raw_category not in categories:
        return None
    bbox = clean_bbox(candidate.get("bbox"))
    if bbox is None:
        centre = candidate.get("centre")
        if isinstance(centre, (list, tuple)) and len(centre) == 2:
            cx, cy = _finite(centre[0]), _finite(centre[1])
            if cx is not None and cy is not None:
                bbox = default_point_box(cx, cy)
    if bbox is None:
        return None
    score = _finite(candidate.get("raw_score"))
    if score is None:
        return None
    conflict = has_class_conflict(candidate)
    category = effective_category(raw_category, score, conflict, min_score)
    if category is None:
        return None
    detection_key = str(candidate.get("candidate_id") or "").strip()[:64]
    return {
        "candidate": candidate,
        "raw_category": raw_category,
        "category": category,
        "subtype": normalize_subtype(candidate.get("proposed_subtype")),
        "bbox": bbox,
        "score": score,
        "detection_key": detection_key,
        "tag": extract_tag(candidate, raw_category),
        "class_conflict": conflict,
        "opening_reason": (
            "Class conflict resolved; classified as an unclassified opening."
            if conflict
            else "Score below the minimum; classified as an unclassified opening."
            if category == "opening"
            else ""
        ),
    }


def dedupe_records(records: list[dict]) -> list[dict]:
    """Drop overlapping candidates within one run (a symbol seen twice counts once)."""
    ordered = sorted(records, key=lambda rec: (-rec["score"], rec["detection_key"]))
    kept: list[dict] = []
    for record in ordered:
        duplicate = False
        for existing in kept:
            if record["detection_key"] and record["detection_key"] == existing["detection_key"]:
                duplicate = True
                break
            if boxes_match(record["bbox"], existing["bbox"]):
                duplicate = True
                break
        if not duplicate:
            kept.append(record)
    return kept


def prepare_candidates(
    candidates: list[dict], *, categories: list[str] | tuple[str, ...], min_score: float
) -> list[dict]:
    records = []
    for candidate in candidates or []:
        record = candidate_record(candidate, categories=categories, min_score=min_score)
        if record is not None:
            records.append(record)
    return dedupe_records(records)


# ---------------------------------------------------------------------------
# Matching candidates to existing occurrences
# ---------------------------------------------------------------------------
def entity_category(entity) -> str:
    """Category of an occurrence (dict, or model with ``entity_type``)."""
    if isinstance(entity, dict):
        return str(entity.get("category") or "")
    category = getattr(entity, "category", None)
    if category:
        return str(category)
    entity_type = getattr(entity, "entity_type", None)
    return str(getattr(entity_type, "category", "") or "")


def classify_kind(record: dict, entity) -> tuple[str, str]:
    """Kind and reason for a candidate matched against an existing occurrence."""
    if entity is None:
        return "new", record.get("opening_reason", "")
    verification = str(_field(entity, "verification", "") or "")
    source = str(_field(entity, "source", "") or "")
    entity_category_value = entity_category(entity)
    if verification == "rejected":
        return "suppressed_rejected", "Matches a rejected occurrence; not re-proposed."
    # Manual and verified occurrences are never proposed as class changes: a
    # proposal that cannot be applied would trap the run in awaiting_review.
    if source == "manual" or verification == "verified":
        return "kept_manual", "Matches a manual or verified occurrence."
    if entity_category_value and entity_category_value != record["category"]:
        return "class_change", f"Matches an occurrence classified as {entity_category_value}."
    return "unchanged", ""


def match_candidates_to_entities(records: list[dict], entities: list) -> dict:
    """Assign each candidate to at most one existing occurrence.

    ``detection_key`` equality wins; otherwise the best spatial match using the
    contract's matching rule. A candidate that only overlaps an occurrence
    already claimed by another candidate is reported as a duplicate and dropped.
    """
    ordered = sorted(records, key=lambda rec: (-rec["score"], rec["detection_key"]))
    claimed: set = set()
    assignments: dict[int, object] = {}
    duplicates: list[dict] = []

    # Exact detection_key matches first.
    for record in ordered:
        key = record.get("detection_key") or ""
        if not key:
            continue
        for entity in entities:
            entity_id = _field(entity, "id")
            if entity_id in claimed:
                continue
            if str(_field(entity, "detection_key", "") or "") == key:
                claimed.add(entity_id)
                assignments[id(record)] = entity
                break

    # Spatial matches among the remaining candidates.
    for record in ordered:
        if id(record) in assignments:
            continue
        best = None
        for entity in entities:
            entity_id = _field(entity, "id")
            if entity_id in claimed:
                continue
            box = entity_box(entity)
            if box is None or not boxes_match(record["bbox"], box):
                continue
            score = spatial_score(record["bbox"], box)
            if best is None or score > best[0]:
                best = (score, entity)
        if best is not None:
            claimed.add(_field(best[1], "id"))
            assignments[id(record)] = best[1]
            continue
        # No free match: if it overlaps an already claimed occurrence it is a
        # duplicate of that symbol within this run and must not become a new one.
        for entity in entities:
            box = entity_box(entity)
            if box is not None and boxes_match(record["bbox"], box):
                duplicates.append(record)
                break

    matches = [
        (record, assignments.get(id(record)))
        for record in records
        if id(record) not in {id(dup) for dup in duplicates}
    ]
    return {
        "matches": matches,
        "duplicates": duplicates,
        "claimed_entity_ids": set(claimed),
    }
