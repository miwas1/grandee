"""Optional AI-assisted visual verification and missed-opening detection.

This is the final extraction experiment. It never replaces the deterministic
pipeline: it reviews the candidates that pipeline already produced (or the
occurrences already on a sheet) and returns *proposals only* for a quantity
surveyor to confirm. Creating a review run never creates, verifies, rejects,
merges or deletes an occurrence. Only an explicit reviewer decision through
:func:`apply_decision` changes project data, through the normal entity services
and undo history.

Safety properties:

* Disabled unless ``GRANDEE_ENABLE_AI_REVIEW=1``.
* Requires an Anthropic API key in server settings and explicit project consent
  (``Project.ai_enabled``). Client request options cannot change the endpoint,
  model, pricing, cache directory or spending limits.
* Reuses :class:`benchmarks.detectors.detector_f.ClaudeClient` (caching,
  bounded concurrency, call/cost budget, consent flag).
* Results are validated server-side. Unknown candidate ids, invalid geometry,
  duplicates of existing entities and unvalidated omissions are rejected or
  kept separate; model output is never trusted as a geometry source for
  existing candidates.
* No physical dimensions are requested or accepted from the model.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import time
import uuid
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from benchmarks.detectors.detector_f import (
    ClaudeClient,
    claude_config,
    extract_json,
    validate_visual_geometry,
)
from core.models import Entity, EntityType, Project, Sheet
from core.services import entities as entity_service
from core.services import history

from . import matching, services
from .models import AIReviewDecision, AIReviewRun

PROMPT_VERSION_VERIFY = "grandee-ai-review-verify-v1"
PROMPT_VERSION_OMISSIONS = "grandee-ai-review-omissions-v1"

OPENING_TYPES = ("door", "window", "opening")
LIKELY_TYPES = (
    "door",
    "window",
    "opening",
    "wall_line",
    "wardrobe",
    "stair",
    "roof",
    "furniture",
    "other",
    "unclear",
)
NON_OPENING_TYPES = ("wall_line", "wardrobe", "stair", "roof", "furniture", "other")
PHYSICAL_ASSEMBLIES = (
    "single_opening",
    "multi_pane_window",
    "double_door",
    "sliding_door_components",
    "independent_openings",
    "not_an_opening",
    "unclear",
)
RECOMMENDED_ACTIONS = (
    "keep",
    "review",
    "reject",
    "merge",
    "split",
    "verify",
    "keep_as_group",
)
DECISION_ACTIONS = (
    "accept_group",
    "reject_group",
    "accept_candidate",
    "reject_candidate",
    "accept_omission",
    "reject_omission",
    "merge_groups",
    "split_group",
)


class AIReviewError(Exception):
    """A user-facing AI review error (reported as HTTP 404/400/409)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Structured-output schemas (official Messages API json_schema format)
# ---------------------------------------------------------------------------
def _verify_schema() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["candidate_assessments", "proposed_groups", "notes"],
        "properties": {
            "candidate_assessments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "candidate_id",
                        "likely_type",
                        "is_false_positive",
                        "physical_group_id",
                        "confidence",
                        "evidence",
                        "ambiguity",
                        "ambiguity_reasons",
                        "recommended_action",
                    ],
                    "properties": {
                        "candidate_id": {"type": "string"},
                        "likely_type": {"type": "string", "enum": list(LIKELY_TYPES)},
                        "is_false_positive": {"type": "boolean"},
                        "physical_group_id": {"type": "string"},
                        "confidence": {"type": "number"},
                        "evidence": {"type": "string"},
                        "ambiguity": {"type": "boolean"},
                        "ambiguity_reasons": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "recommended_action": {
                            "type": "string",
                            "enum": list(RECOMMENDED_ACTIONS),
                        },
                    },
                },
            },
            "proposed_groups": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "group_id",
                        "candidate_ids",
                        "physical_assembly",
                        "likely_type",
                        "confidence",
                        "evidence",
                        "ambiguity",
                        "recommended_action",
                    ],
                    "properties": {
                        "group_id": {"type": "string"},
                        "candidate_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "physical_assembly": {
                            "type": "string",
                            "enum": list(PHYSICAL_ASSEMBLIES),
                        },
                        "likely_type": {"type": "string", "enum": list(LIKELY_TYPES)},
                        "confidence": {"type": "number"},
                        "evidence": {"type": "string"},
                        "ambiguity": {"type": "boolean"},
                        "recommended_action": {
                            "type": "string",
                            "enum": list(RECOMMENDED_ACTIONS),
                        },
                    },
                },
            },
            "notes": {"type": "string"},
        },
    }


def _omissions_schema() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["openings", "notes"],
        "properties": {
            "openings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "category",
                        "subtype",
                        "bbox",
                        "confidence",
                        "evidence",
                        "ambiguity",
                        "label",
                    ],
                    "properties": {
                        "category": {"type": "string", "enum": ["door", "window"]},
                        "subtype": {"type": "string"},
                        "bbox": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 4,
                            "maxItems": 4,
                        },
                        "confidence": {"type": "number"},
                        "evidence": {"type": "string"},
                        "ambiguity": {"type": "boolean"},
                        "label": {"type": "string"},
                    },
                },
            },
            "notes": {"type": "string"},
        },
    }


# ---------------------------------------------------------------------------
# Settings, availability and consent
# ---------------------------------------------------------------------------
def _review_model(config) -> str:
    return str(
        getattr(settings, "GRANDEE_AI_REVIEW_MODEL", "")
        or config.reasoning_model
        or "claude-opus-5-5"
    )


def _review_limits() -> dict:
    return {
        "max_calls": int(getattr(settings, "GRANDEE_CLAUDE_MAX_CALLS", 12)),
        "max_cost_usd": float(getattr(settings, "GRANDEE_CLAUDE_MAX_COST_USD", 0.25)),
        "max_tokens": int(getattr(settings, "GRANDEE_AI_REVIEW_MAX_TOKENS", 2000)),
        "max_tiles": int(getattr(settings, "GRANDEE_AI_REVIEW_MAX_TILES", 4)),
        "crop_dpi": int(getattr(settings, "GRANDEE_AI_REVIEW_CROP_DPI", 150)),
        "max_side": int(getattr(settings, "GRANDEE_AI_REVIEW_MAX_SIDE", 1400)),
    }


def ai_review_availability(project, *, config=None, client=None) -> dict:
    """Describe whether AI review can run for this project right now."""
    flag = bool(getattr(settings, "GRANDEE_ENABLE_AI_REVIEW", False))
    config = config or claude_config()
    model = _review_model(config)
    pricing = config.pricing.get(model)
    pricing_known = (
        isinstance(pricing, dict)
        and all(
            isinstance(pricing.get(key), (int, float))
            and math.isfinite(float(pricing.get(key)))
            and float(pricing.get(key)) >= 0
            for key in ("input", "output")
        )
    )
    key_configured = bool(config.api_key) or client is not None
    consent = bool(getattr(project, "ai_enabled", False))
    if not flag:
        reason = "AI review is disabled on this server (set GRANDEE_ENABLE_AI_REVIEW=1)."
    elif not key_configured:
        reason = "No Anthropic API key is configured on this server."
    elif not consent:
        reason = "AI review needs explicit project consent (turn on AI consent for this project)."
    elif not pricing_known:
        reason = f"No pricing is configured for model {model}; paid calls fail closed."
    else:
        reason = ""
    available = flag and key_configured and consent and pricing_known
    return {
        "flag_enabled": flag,
        "available": available,
        "reason": reason,
        "consent": consent,
        "key_configured": key_configured,
        "pricing_known": pricing_known,
        "model": model,
        "prompt_versions": {
            "verify": PROMPT_VERSION_VERIFY,
            "omissions": PROMPT_VERSION_OMISSIONS,
        },
        "limits": _review_limits(),
        "pricing": pricing if pricing_known else None,
    }


def require_available(project, *, config=None, client=None) -> dict:
    availability = ai_review_availability(project, config=config, client=client)
    if not availability["flag_enabled"]:
        raise AIReviewError(availability["reason"], 404)
    if not availability["available"]:
        raise AIReviewError(availability["reason"], 409)
    return availability


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------
def _bbox_intersection(a: list[float], b: list[float]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _union_bbox(boxes: list[list[float]]) -> list[float]:
    boxes = [box for box in boxes if box and len(box) == 4]
    if not boxes:
        return [0.0, 0.0, 1.0, 1.0]
    return [
        round(min(b[0] for b in boxes), 6),
        round(min(b[1] for b in boxes), 6),
        round(max(b[2] for b in boxes), 6),
        round(max(b[3] for b in boxes), 6),
    ]


def _clamp_box(box: list[float]) -> list[float]:
    return [
        round(max(0.0, min(1.0, box[0])), 6),
        round(max(0.0, min(1.0, box[1])), 6),
        round(max(0.0, min(1.0, box[2])), 6),
        round(max(0.0, min(1.0, box[3])), 6),
    ]


def crop_pixel_point(box_norm: list[float], transform: dict, norm_point: tuple[float, float]) -> tuple[float, float]:
    """Map a normalised page point to crop pixel coordinates (top-left origin)."""
    crop_box = transform["crop_bbox_norm"]
    width, height = transform["crop_size_px"]
    x = (norm_point[0] - crop_box[0]) / max(crop_box[2] - crop_box[0], 1e-9) * width
    y = (crop_box[3] - norm_point[1]) / max(crop_box[3] - crop_box[1], 1e-9) * height
    return x, y


def crop_bbox_pixels(bbox_norm: list[float], transform: dict) -> list[int]:
    x0, y0 = crop_pixel_point(bbox_norm, transform, (bbox_norm[0], bbox_norm[3]))
    x1, y1 = crop_pixel_point(bbox_norm, transform, (bbox_norm[2], bbox_norm[1]))
    return [int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))]


def map_crop_box_to_page(bbox_crop: list[float], transform: dict) -> list[float]:
    """Map a normalised crop box (origin top-left) to unrotated page coordinates."""
    crop_box = transform["crop_bbox_norm"]
    x0, y0, x1, y1 = [float(v) for v in bbox_crop]
    return [
        round(crop_box[0] + x0 * (crop_box[2] - crop_box[0]), 6),
        round(crop_box[3] - y1 * (crop_box[3] - crop_box[1]), 6),
        round(crop_box[0] + x1 * (crop_box[2] - crop_box[0]), 6),
        round(crop_box[3] - y0 * (crop_box[3] - crop_box[1]), 6),
    ]


def _expanded_crop_box(group_bbox: list[float], page_bbox: list[float]) -> list[float]:
    width = group_bbox[2] - group_bbox[0]
    height = group_bbox[3] - group_bbox[1]
    margin_x = max(0.35 * width, 0.03)
    margin_y = max(0.35 * height, 0.03)
    box = [
        max(page_bbox[0], group_bbox[0] - margin_x),
        max(page_bbox[1], group_bbox[1] - margin_y),
        min(page_bbox[2], group_bbox[2] + margin_x),
        min(page_bbox[3], group_bbox[3] + margin_y),
    ]
    # Ensure a usable minimum crop size around the group, within the page.
    for low_index, high_index in ((0, 2), (1, 3)):
        if box[high_index] - box[low_index] < 0.06:
            centre = (box[low_index] + box[high_index]) / 2.0
            low = max(page_bbox[low_index], centre - 0.03)
            high = min(page_bbox[high_index], centre + 0.03)
            if high - low < 0.06:
                low = max(page_bbox[low_index], min(low, page_bbox[high_index] - 0.06))
                high = min(page_bbox[high_index], low + 0.06)
            box[low_index], box[high_index] = low, high
    return _clamp_box(box)


# ---------------------------------------------------------------------------
# Candidates and regions
# ---------------------------------------------------------------------------
def _candidate_from_change(change) -> dict | None:
    bbox = matching.clean_bbox(change.bbox)
    if bbox is None:
        bbox = matching.clean_bbox((change.candidate or {}).get("bbox"))
    if bbox is None:
        return None
    candidate = change.candidate or {}
    return {
        "candidate_id": f"change:{change.id}",
        "category": change.category or candidate.get("entity_category") or "opening",
        "subtype": change.subtype or "",
        "bbox": bbox,
        "score": float(change.score) if change.score is not None else None,
        "entity_id": str(change.entity_id) if change.entity_id else None,
        "change_id": str(change.id),
        "source": "analysis_change",
        "label": "",
        "tag": "",
        "orientation_deg": candidate.get("orientation_deg"),
        "detection_method": candidate.get("detection_method") or "",
    }


def _candidate_from_entity(entity: Entity) -> dict | None:
    bbox = matching.entity_box(entity)
    if bbox is None:
        return None
    evidence = entity.evidence or {}
    orientation = evidence.get("orientation_deg") if isinstance(evidence, dict) else None
    return {
        "candidate_id": f"entity:{entity.id}",
        "category": entity.entity_type.category,
        "subtype": entity.subtype or "",
        "bbox": bbox,
        "score": float(entity.confidence) if entity.confidence is not None else None,
        "entity_id": str(entity.id),
        "change_id": None,
        "source": entity.source,
        "label": entity.label,
        "tag": entity.tag,
        "orientation_deg": orientation,
        "detection_method": str(evidence.get("method") or evidence.get("detector") or "")
        if isinstance(evidence, dict)
        else "",
    }


def collect_candidates(sheet: Sheet, analysis_run=None) -> list[dict]:
    """Reuse existing opening detections as review candidates."""
    candidates: list[dict] = []
    if analysis_run is not None:
        changes = (
            analysis_run.changes.select_related("sheet", "entity")
            .filter(sheet=sheet, kind__in=["new", "unchanged", "class_change"])
            .exclude(status="dismissed")
            .order_by("created_at", "id")
        )
        for change in changes:
            row = _candidate_from_change(change)
            if row is not None:
                candidates.append(row)
    else:
        entities = (
            Entity.objects.select_related("entity_type", "sheet")
            .filter(
                sheet=sheet,
                entity_type__category__in=OPENING_TYPES,
                duplicate_of__isnull=True,
            )
            .exclude(verification=Entity.Verification.REJECTED)
            .order_by("created_at", "id")
        )
        for entity in entities:
            row = _candidate_from_entity(entity)
            if row is not None:
                candidates.append(row)
    # De-duplicate by stable id, deterministic order.
    seen: set[str] = set()
    unique = []
    for row in candidates:
        if row["candidate_id"] in seen:
            continue
        seen.add(row["candidate_id"])
        unique.append(row)
    unique.sort(key=lambda row: (row["bbox"][0], row["bbox"][1], row["candidate_id"]))
    return unique


def _region_boxes_for(sheet: Sheet, analysis_run, raw_regions) -> list[list[float]] | None:
    if raw_regions is not None:
        if not isinstance(raw_regions, list) or not raw_regions:
            raise AIReviewError("regions must be a non-empty list of [x0, y0, x1, y1] boxes.")
        cleaned = []
        for raw in raw_regions:
            try:
                cleaned.append(services._check_region_bbox(raw))
            except services.AnalysisError as exc:
                raise AIReviewError(str(exc))
        return cleaned
    if analysis_run is not None:
        config_regions = (analysis_run.config or {}).get("regions") or {}
        boxes = config_regions.get(str(sheet.id))
        if boxes:
            return [list(map(float, box)) for box in boxes]
        rows = analysis_run.regions.filter(sheet=sheet).order_by("created_at", "id")
        boxes = [list(map(float, row.bbox)) for row in rows if row.bbox and len(row.bbox) == 4]
        if boxes:
            return boxes
    return None


def _fallback_context(sheet: Sheet):
    try:
        return services._template_context(sheet)
    except Exception:
        from benchmarks.detectors.context import build_context_from_pdf
        from benchmarks.detectors.context import frame_for

        path = Path(sheet.drawing.file.path)
        data = path.read_bytes()
        width = float(sheet.width_pt or 0.0)
        height = float(sheet.height_pt or 0.0)
        if not width or not height:
            try:
                from pypdf import PdfReader

                page = PdfReader(str(path)).pages[sheet.page_number - 1]
                x0, y0, x1, y1 = map(float, page.cropbox)
                width, height = x1 - x0, y1 - y0
            except Exception:
                width, height = 595.0, 842.0
        context = build_context_from_pdf(
            pdf_bytes=data,
            filename=sheet.drawing.original_filename,
            sha256=sheet.drawing.sha256,
            drawing_id=str(sheet.drawing_id),
            page_number=sheet.page_number,
            width_pt=width,
            height_pt=height,
            region_id=f"{sheet.drawing.original_filename}#p{sheet.page_number}#ai0",
            bbox_norm=[0.0, 0.0, 1.0, 1.0],
            page_format="vector",
            pdf_path=str(path),
        )
        context.frame = frame_for(width, height)
        return context


def resolve_contexts(sheet: Sheet, analysis_run, raw_regions) -> tuple[list, list[list[float]]]:
    boxes = _region_boxes_for(sheet, analysis_run, raw_regions)
    try:
        contexts, _source = services.resolve_sheet_contexts(sheet, boxes)
    except Exception:
        fallback = _fallback_context(sheet)
        if boxes:
            import dataclasses

            contexts = [
                dataclasses.replace(
                    fallback,
                    region_id=f"{fallback.document_filename}#p{sheet.page_number}#ai{index + 1}",
                    bbox_norm=[float(v) for v in box],
                )
                for index, box in enumerate(boxes)
            ]
        else:
            contexts = [fallback]
            boxes = [list(contexts[0].bbox_norm)]
    if not boxes:
        boxes = [list(context.bbox_norm) for context in contexts]
    return contexts, boxes


def _candidates_in_regions(candidates: list[dict], boxes: list[list[float]]) -> list[dict]:
    selected = []
    for candidate in candidates:
        if any(_bbox_intersection(candidate["bbox"], box) > 0 for box in boxes):
            selected.append(candidate)
    return selected


# ---------------------------------------------------------------------------
# Spatial grouping and heuristic hints
# ---------------------------------------------------------------------------
def _pt_box(bbox: list[float], width_pt: float, height_pt: float) -> list[float]:
    return [
        bbox[0] * width_pt,
        bbox[1] * height_pt,
        bbox[2] * width_pt,
        bbox[3] * height_pt,
    ]


def _box_gap_pt(a: list[float], b: list[float]) -> float:
    dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return math.hypot(dx, dy)


def _aspect(box: list[float]) -> float:
    width = max(box[2] - box[0], 1e-6)
    height = max(box[3] - box[1], 1e-6)
    return max(width, height) / min(width, height)


def _pair_relation(a: list[float], b: list[float]) -> dict:
    """Compare two boxes in points; ``a`` is treated as left/below ``b``."""
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    aw, ah = max(ax1 - ax0, 1e-6), max(ay1 - ay0, 1e-6)
    bw, bh = max(bx1 - bx0, 1e-6), max(by1 - by0, 1e-6)
    overlap_x = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    overlap_y = max(0.0, min(ay1, by1) - max(ay0, by0))
    gap_x = max(0.0, max(ax0, bx0) - min(ax1, bx1))
    gap_y = max(0.0, max(ay0, by0) - min(ay1, by1))
    return {
        "gap_x": gap_x,
        "gap_y": gap_y,
        "overlap_x": overlap_x,
        "overlap_y": overlap_y,
        "aw": aw,
        "ah": ah,
        "bw": bw,
        "bh": bh,
    }


def _group_heuristics(
    group_candidates: list[dict],
    width_pt: float,
    height_pt: float,
    long_lines: list[list[float]] | None = None,
) -> list[str]:
    hints: list[str] = []
    if not group_candidates:
        return hints
    pt_boxes = [_pt_box(c["bbox"], width_pt, height_pt) for c in group_candidates]
    diagonals = [math.hypot(b[2] - b[0], b[3] - b[1]) for b in pt_boxes]
    areas = [max(0.0, (b[2] - b[0]) * (b[3] - b[1])) for b in pt_boxes]
    sorted_diag = sorted(diagonals)
    median_diag = sorted_diag[len(sorted_diag) // 2] if sorted_diag else 0.0
    sorted_areas = sorted(areas)
    median_area = sorted_areas[len(sorted_areas) // 2] if sorted_areas else 0.0

    pair_hints: set[str] = set()
    for i in range(len(pt_boxes)):
        for j in range(i + 1, len(pt_boxes)):
            a, b = pt_boxes[i], pt_boxes[j]
            if a[0] > b[0]:
                a, b = b, a
            rel = _pair_relation(a, b)
            # Horizontal neighbours.
            if rel["overlap_y"] >= 0.65 * min(rel["ah"], rel["bh"]) and rel["gap_y"] <= 2.0:
                min_w = min(rel["aw"], rel["bw"])
                size_ratio = min(rel["ah"], rel["bh"]) / max(rel["ah"], rel["bh"], 1e-6)
                if rel["gap_x"] <= 0.35 * min_w and size_ratio >= 0.6:
                    pair_hints.add("multiple_panes_single_frame_possible")
                if 0.35 * min_w < rel["gap_x"] <= 1.6 * max(rel["aw"], rel["bw"]):
                    pair_hints.add("adjacent_independent_openings_possible")
                if (
                    rel["gap_x"] <= 0.5 * min_w
                    and _aspect(a) >= 2.5
                    and _aspect(b) >= 2.5
                ):
                    pair_hints.add("repeated_sliding_door_components_possible")
            # Vertical neighbours.
            if rel["overlap_x"] >= 0.65 * min(rel["aw"], rel["bw"]) and rel["gap_x"] <= 2.0:
                min_h = min(rel["ah"], rel["bh"])
                size_ratio = min(rel["aw"], rel["bw"]) / max(rel["aw"], rel["bw"], 1e-6)
                if rel["gap_y"] <= 0.35 * min_h and size_ratio >= 0.6:
                    pair_hints.add("multiple_panes_single_frame_possible")
                if 0.35 * min_h < rel["gap_y"] <= 1.6 * max(rel["ah"], rel["bh"]):
                    pair_hints.add("adjacent_independent_openings_possible")
    hints.extend(sorted(pair_hints))

    thin = [
        idx
        for idx, box in enumerate(pt_boxes)
        if _aspect(box) >= 3.0
    ]
    if any(_aspect(box) >= 8.0 for box in pt_boxes):
        hints.append("wall_line_like_candidate")
    if len(thin) >= 3:
        # Parallel thin candidates arranged in sequence suggest stairs or
        # repeated slats rather than openings.
        thin_boxes = sorted((pt_boxes[idx] for idx in thin), key=lambda b: (b[1], b[0]))
        centres = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in thin_boxes]
        ys = sorted(c[1] for c in centres)
        xs = sorted(c[0] for c in centres)
        if ys[-1] - ys[0] > xs[-1] - xs[0]:
            gaps = [ys[i + 1] - ys[i] for i in range(len(ys) - 1)]
        else:
            gaps = [xs[i + 1] - xs[i] for i in range(len(xs) - 1)]
        mean_gap = sum(gaps) / len(gaps) if gaps else 0.0
        if mean_gap > 0 and max(gaps) <= 2.2 * mean_gap:
            hints.append("parallel_thin_candidates_stair_like_possible")
    if median_diag > 0 and median_area > 0:
        if any(
            diag >= 2.5 * median_diag and area >= 3.0 * median_area
            for diag, area in zip(diagonals, areas)
        ):
            hints.append("large_candidate_wardrobe_or_furniture_possible")
    for candidate in group_candidates:
        orientation = candidate.get("orientation_deg")
        if isinstance(orientation, (int, float)) and 15.0 <= float(orientation) % 180.0 <= 75.0:
            hints.append("diagonal_candidate_roof_like_possible")
            break
    if long_lines:
        for candidate, box in zip(group_candidates, pt_boxes):
            cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            half_w = max((box[2] - box[0]) * 0.6, 4.0)
            half_h = max((box[3] - box[1]) * 0.6, 4.0)
            for line_box in long_lines:
                if (
                    line_box[0] <= cx <= line_box[2]
                    and line_box[1] <= cy <= line_box[3]
                ):
                    # Long line passes through the candidate's neighbourhood.
                    lx0, ly0, lx1, ly1 = line_box
                    if (lx1 - lx0) >= half_w * 2 or (ly1 - ly0) >= half_h * 2:
                        hints.append("candidate_on_long_wall_line_possible")
                        break
            if "candidate_on_long_wall_line_possible" in hints:
                break
    # Stable, de-duplicated order.
    return list(dict.fromkeys(hints))


def group_candidates(
    candidates: list[dict],
    width_pt: float,
    height_pt: float,
    long_lines: list[list[float]] | None = None,
) -> list[dict]:
    """Group nearby candidates into local architectural regions."""
    if not candidates:
        return []
    boxes = [_pt_box(c["bbox"], width_pt, height_pt) for c in candidates]
    diagonals = [math.hypot(b[2] - b[0], b[3] - b[1]) for b in boxes]
    sorted_diag = sorted(diagonals)
    median_diag = sorted_diag[len(sorted_diag) // 2] if sorted_diag else 0.0
    threshold = max(18.0, 1.5 * median_diag)
    parent = list(range(len(candidates)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            if _box_gap_pt(boxes[i], boxes[j]) <= threshold:
                union(i, j)
    clusters: dict[int, list[dict]] = {}
    for index, candidate in enumerate(candidates):
        clusters.setdefault(find(index), []).append(candidate)

    # A chain of nearby candidates can span a whole room. Split oversized
    # clusters into local regions so each crop stays legible to a reviewer and
    # to the model (bounded candidate count and page span).
    max_span = max(110.0, 6.0 * median_diag)
    max_count = 8
    boxes_by_id = {
        candidate["candidate_id"]: box
        for candidate, box in zip(candidates, boxes)
    }

    def split_cluster(members: list[dict], depth: int = 0) -> list[list[dict]]:
        if len(members) <= 1 or depth >= 12:
            return [members]
        member_boxes = [boxes_by_id[member["candidate_id"]] for member in members]
        min_x = min(box[0] for box in member_boxes)
        max_x = max(box[2] for box in member_boxes)
        min_y = min(box[1] for box in member_boxes)
        max_y = max(box[3] for box in member_boxes)
        span = max(max_x - min_x, max_y - min_y)
        if len(members) <= max_count and span <= max_span:
            return [members]
        centres = [
            (
                (boxes_by_id[m["candidate_id"]][0] + boxes_by_id[m["candidate_id"]][2]) / 2.0,
                (boxes_by_id[m["candidate_id"]][1] + boxes_by_id[m["candidate_id"]][3]) / 2.0,
            )
            for m in members
        ]
        xs = [c[0] for c in centres]
        ys = [c[1] for c in centres]
        axis = 0 if (max(xs) - min(xs)) >= (max(ys) - min(ys)) else 1
        ordered = sorted(
            members,
            key=lambda m: (
                centres[members.index(m)][axis],
                centres[members.index(m)][1 - axis],
                m["candidate_id"],
            ),
        )
        mid = len(ordered) // 2
        if mid == 0 or mid == len(ordered):
            return [members]
        return split_cluster(ordered[:mid], depth + 1) + split_cluster(ordered[mid:], depth + 1)

    groups = []
    split_clusters = []
    for members in clusters.values():
        split_clusters.extend(split_cluster(members))
    for members in split_clusters:
        members = sorted(members, key=lambda row: (row["bbox"][0], row["bbox"][1], row["candidate_id"]))
        ids = sorted(member["candidate_id"] for member in members)
        group_id = "sg-" + hashlib.sha1("|".join(ids).encode()).hexdigest()[:8]
        bbox = _union_bbox([member["bbox"] for member in members])
        groups.append(
            {
                "group_id": group_id,
                "bbox": bbox,
                "candidate_ids": [member["candidate_id"] for member in members],
                "candidates": members,
                "heuristics": _group_heuristics(members, width_pt, height_pt, long_lines),
            }
        )
    groups.sort(key=lambda row: (row["bbox"][0], row["bbox"][1], row["group_id"]))
    return groups


def _context_for_box(contexts: list, box: list[float]):
    return max(contexts, key=lambda context: _bbox_intersection(box, list(context.bbox_norm)))


def _context_geometry(context) -> dict:
    """Nearby labels and long wall-like lines for one region context."""
    labels: list[dict] = []
    long_lines: list[list[float]] = []
    try:
        vector = context.region_vector()
        frame = context.frame
        for text in vector.texts:
            text = str(getattr(text, "text", "") or "").strip()
            if not text:
                continue
            cx = (float(getattr(text, "cx", 0.0)) - frame.x) / max(frame.width, 1e-6)
            cy = (float(getattr(text, "cy", 0.0)) - frame.y) / max(frame.height, 1e-6)
            labels.append({"text": text[:80], "centre": [round(cx, 5), round(cy, 5)]})
        for line in vector.lines:
            if float(getattr(line, "length", 0.0)) >= 60.0:
                box = [
                    min(line.x0, line.x1),
                    min(line.y0, line.y1),
                    max(line.x0, line.x1),
                    max(line.y0, line.y1),
                ]
                long_lines.append([float(v) for v in box])
    except Exception:
        pass
    return {"labels": labels[:200], "long_lines": long_lines[:400]}


def _nearby_labels(labels: list[dict], crop_box: list[float], limit: int = 24) -> list[str]:
    found = []
    for row in labels:
        cx, cy = row["centre"]
        if crop_box[0] <= cx <= crop_box[2] and crop_box[1] <= cy <= crop_box[3]:
            found.append(row["text"])
    return found[:limit]


# ---------------------------------------------------------------------------
# Crops and overlays
# ---------------------------------------------------------------------------
def _draw_overlay(
    clean,
    transform: dict,
    numbered: list[tuple[int, dict, bool]],
) -> object:
    """Draw numbered candidate boxes on a copy of the clean crop."""
    import cv2

    overlay = clean.copy()
    colors = {
        "door": (0, 0, 220),
        "window": (220, 90, 0),
        "opening": (0, 150, 0),
    }
    height, width = overlay.shape[:2]
    font_scale = max(0.42, min(1.0, min(width, height) / 900.0))
    thickness = max(1, int(round(min(width, height) / 500.0)))
    for number, candidate, primary in numbered:
        px0, py0, px1, py1 = crop_bbox_pixels(candidate["bbox"], transform)
        px0 = max(0, min(width - 1, px0))
        py0 = max(0, min(height - 1, py0))
        px1 = max(px0 + 1, min(width - 1, px1))
        py1 = max(py0 + 1, min(height - 1, py1))
        color = colors.get(candidate["category"], (0, 150, 0)) if primary else (130, 130, 130)
        cv2.rectangle(
            overlay,
            (px0, py0),
            (px1, py1),
            color,
            thickness + 1 if primary else max(1, thickness - 1),
        )
        label = str(number)
        text_size, _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 1)
        tx = px0
        ty = py0 - 4 if py0 - 4 - text_size[1] >= 0 else min(height - 4, py0 + text_size[1] + 3)
        cv2.rectangle(
            overlay,
            (tx - 1, ty - text_size[1] - 2),
            (tx + text_size[0] + 2, ty + 2),
            (255, 255, 255),
            -1,
        )
        cv2.putText(
            overlay,
            label,
            (tx, ty),
            cv2.FONT_HERSHEY_SIMPLEX,
            font_scale,
            color if primary else (60, 60, 60),
            1,
            cv2.LINE_AA,
        )
    return overlay


def _prepare_group_crop(
    context,
    group: dict,
    all_candidates: list[dict],
    labels: list[dict],
    *,
    dpi: int,
    max_side: int,
    save_dir: Path | None = None,
) -> dict:
    import cv2

    page_box = list(context.bbox_norm)
    crop_box = _expanded_crop_box(group["bbox"], page_box)
    # Include nearby openings and labels as context (bounded, at most 2 rounds).
    adjacent: dict[str, dict] = {}
    for _ in range(2):
        changed = False
        for candidate in all_candidates:
            if candidate["candidate_id"] in group["candidate_ids"]:
                continue
            if candidate["candidate_id"] in adjacent:
                continue
            if _bbox_intersection(candidate["bbox"], crop_box) > 0:
                adjacent[candidate["candidate_id"]] = candidate
                merged = _union_bbox([crop_box, candidate["bbox"]])
                expanded = _expanded_crop_box(merged, page_box)
                # Only expand moderately; keep the crop local.
                limit = max(
                    (group["bbox"][2] - group["bbox"][0]) * 2.5,
                    (group["bbox"][3] - group["bbox"][1]) * 2.5,
                    0.25,
                )
                if (
                    expanded[2] - expanded[0] <= limit
                    and expanded[3] - expanded[1] <= limit
                ):
                    crop_box = expanded
                    changed = True
        if not changed:
            break
    # Recompute adjacent set for the final crop.
    adjacent = {
        candidate["candidate_id"]: candidate
        for candidate in all_candidates
        if candidate["candidate_id"] not in group["candidate_ids"]
        and _bbox_intersection(candidate["bbox"], crop_box) > 0
    }
    clean, transform = context.crop_bgr(
        crop_box, dpi=dpi, padding=0.0, max_side=max_side
    )
    numbered: list[tuple[int, dict, bool]] = []
    number = 1
    number_map: dict[str, int] = {}
    for candidate in group["candidates"]:
        number_map[candidate["candidate_id"]] = number
        numbered.append((number, candidate, True))
        number += 1
    adjacent_numbers: dict[str, int] = {}
    for candidate_id in sorted(adjacent):
        candidate = adjacent[candidate_id]
        adjacent_numbers[candidate_id] = number
        numbered.append((number, candidate, False))
        number += 1
    overlay = _draw_overlay(clean, transform, numbered)
    clean_name = f"{group['group_id']}-clean.png"
    overlay_name = f"{group['group_id']}-overlay.png"
    if save_dir is not None:
        save_dir.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(save_dir / clean_name), clean):
            raise AIReviewError("Could not write the clean crop image.", 500)
        if not cv2.imwrite(str(save_dir / overlay_name), overlay):
            raise AIReviewError("Could not write the overlay crop image.", 500)
    ok_clean, clean_buf = cv2.imencode(".png", clean)
    ok_overlay, overlay_buf = cv2.imencode(".png", overlay)
    if not ok_clean or not ok_overlay:
        raise AIReviewError("Could not encode a crop image.", 500)
    return {
        "clean_png": bytes(clean_buf.tobytes()),
        "overlay_png": bytes(overlay_buf.tobytes()),
        "clean_file": clean_name,
        "overlay_file": overlay_name,
        "crop_bbox_norm": list(transform["crop_bbox_norm"]),
        "transform": transform,
        "number_map": number_map,
        "adjacent_numbers": adjacent_numbers,
        "adjacent_candidate_ids": sorted(adjacent),
        "nearby_labels": _nearby_labels(labels, crop_box),
        "context_group_id": group["group_id"],
    }


def _omission_tiles(region_bbox: list[float], max_tiles: int, overlap: float = 0.25) -> list[list[float]]:
    max_tiles = max(1, min(int(max_tiles), 9))
    cols = 1 if max_tiles == 1 else 2 if max_tiles <= 4 else 3
    rows = 1 if max_tiles == 1 else 2 if max_tiles <= 4 else 3
    width = region_bbox[2] - region_bbox[0]
    height = region_bbox[3] - region_bbox[1]
    cell_w = width / cols
    cell_h = height / rows
    pad_x = cell_w * overlap
    pad_y = cell_h * overlap
    tiles = []
    for row in range(rows):
        for col in range(cols):
            if len(tiles) >= max_tiles:
                break
            x0 = max(region_bbox[0], region_bbox[0] + col * cell_w - pad_x)
            x1 = min(region_bbox[2], region_bbox[0] + (col + 1) * cell_w + pad_x)
            y0 = max(region_bbox[1], region_bbox[1] + row * cell_h - pad_y)
            y1 = min(region_bbox[3], region_bbox[1] + (row + 1) * cell_h + pad_y)
            tiles.append([round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6)])
    return tiles


def _prepare_tile_crop(
    context,
    tile_box: list[float],
    index: int,
    *,
    dpi: int,
    max_side: int,
    save_dir: Path | None = None,
) -> dict:
    import cv2

    clean, transform = context.crop_bgr(tile_box, dpi=dpi, padding=0.0, max_side=max_side)
    clean_name = f"tile-{index + 1}-clean.png"
    if save_dir is not None:
        save_dir.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(save_dir / clean_name), clean):
            raise AIReviewError("Could not write a tile crop image.", 500)
    ok, buf = cv2.imencode(".png", clean)
    if not ok:
        raise AIReviewError("Could not encode a tile crop image.", 500)
    return {
        "clean_png": bytes(buf.tobytes()),
        "clean_file": clean_name,
        "crop_bbox_norm": list(transform["crop_bbox_norm"]),
        "transform": transform,
        "tile_index": index,
    }


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------
def _format_candidate_table(group: dict, prepared: dict, candidates_by_id: dict) -> str:
    lines = []
    for candidate_id in group["candidate_ids"]:
        candidate = candidates_by_id[candidate_id]
        number = prepared["number_map"].get(candidate_id, "?")
        score = candidate.get("score")
        score_text = f"{float(score):.2f}" if isinstance(score, (int, float)) else "n/a"
        bbox = ",".join(f"{v:.4f}" for v in candidate["bbox"])
        lines.append(
            f"- number {number} | id {candidate_id} | proposed {candidate['category']} "
            f"| subtype {candidate.get('subtype') or 'unknown'} | score {score_text} "
            f"| page bbox [{bbox}]"
        )
    return "\n".join(lines)


def _format_adjacent_table(prepared: dict, candidates_by_id: dict) -> str:
    lines = []
    for candidate_id in prepared["adjacent_candidate_ids"]:
        candidate = candidates_by_id[candidate_id]
        number = prepared["adjacent_numbers"].get(candidate_id, "?")
        bbox = ",".join(f"{v:.4f}" for v in candidate["bbox"])
        lines.append(
            f"- number {number} | id {candidate_id} | proposed {candidate['category']} "
            f"| page bbox [{bbox}]"
        )
    return "\n".join(lines) or "(none inside this crop)"


def build_verify_prompt(
    *,
    sheet: Sheet,
    group: dict,
    prepared: dict,
    candidates_by_id: dict,
    drawing_sha: str,
    region_bbox: list[float],
) -> str:
    labels = prepared.get("nearby_labels") or []
    heuristics = group.get("heuristics") or []
    return f"""You are a quantity surveyor's assistant reviewing a crop from an architectural floor plan.
Prompt version: {PROMPT_VERSION_VERIFY}
Drawing sha256: {drawing_sha}
Sheet: page {sheet.page_number}, number {sheet.sheet_number or 'not recorded'}, floor {sheet.floor or 'not recorded'}.
Region bbox (normalised unrotated page, origin bottom-left): [{', '.join(f'{v:.4f}' for v in region_bbox)}]
Crop bbox (normalised unrotated page): [{', '.join(f'{v:.4f}' for v in prepared['crop_bbox_norm'])}]

Two images are attached in this order:
1. The clean context crop (walls, adjacent openings, labels, surrounding architectural context).
2. The same crop with numbered boxes around candidate detections. Primary candidates are coloured and numbered; adjacent context candidates are grey and numbered.

Candidates to assess (primary, numbered in the overlay):
{_format_candidate_table(group, prepared, candidates_by_id)}

Adjacent context candidates (do NOT assess these; they are shown only to help grouping decisions):
{_format_adjacent_table(prepared, candidates_by_id)}

Nearby printed labels found in the crop: {', '.join(repr(text) for text in labels) if labels else '(none)'}
Spatial heuristic hints from local geometry (hints only, not conclusions): {', '.join(heuristics) if heuristics else '(none)'}

Task:
- Classify each primary candidate by likely architectural type. A framed window with multiple lights/panes is ONE physical window opening. Two adjacent windows separated by a pier are independent openings. Sliding-door leaves/panels are components of one door assembly. Wall lines, wardrobes, staircases, roof lines, furniture and kitchen counters are not openings and are false positives.
- Propose physical opening groups. Put every primary candidate you consider part of the same physical opening assembly in one proposed group. Independent openings must be separate groups. Candidates that are not openings go in a group with physical_assembly "not_an_opening" (or may be left ungrouped with is_false_positive true).
- Give short supporting visual evidence for each decision, mark ambiguity honestly, and recommend a reviewer action.
- Never invent or estimate physical dimensions, sizes or quantities. Do not output dimensions.
- Only use candidate ids listed above. Do not create candidate ids.
- The model proposes; a human reviewer confirms. Do not claim a suggestion was applied."""


def build_omissions_prompt(
    *,
    sheet: Sheet,
    tile: dict,
    existing_candidates: list[dict],
    drawing_sha: str,
    region_bbox: list[float],
) -> str:
    existing_lines = []
    for candidate in existing_candidates:
        if _bbox_intersection(candidate["bbox"], tile["crop_bbox_norm"]) > 0:
            bbox = ",".join(f"{v:.4f}" for v in candidate["bbox"])
            existing_lines.append(
                f"- {candidate['candidate_id']} | {candidate['category']} | page bbox [{bbox}]"
            )
    existing_text = "\n".join(existing_lines) or "(none inside this tile)"
    return f"""You are a quantity surveyor's assistant looking for DOOR and WINDOW openings that the local detector may have missed on an architectural floor plan.
Prompt version: {PROMPT_VERSION_OMISSIONS}
Drawing sha256: {drawing_sha}
Sheet: page {sheet.page_number}, number {sheet.sheet_number or 'not recorded'}, floor {sheet.floor or 'not recorded'}.
Region bbox (normalised unrotated page, origin bottom-left): [{', '.join(f'{v:.4f}' for v in region_bbox)}]
Tile crop bbox (normalised unrotated page): [{', '.join(f'{v:.4f}' for v in tile['crop_bbox_norm'])}]

The attached image is the clean tile crop. Existing detections already proposed in this tile (do not report these again):
{existing_text}

Task:
- Identify only door and window openings that are visible and missing from the existing detections. One framed multi-light window is one opening; do not split panes. Do not report walls, wardrobes, stairs, roof lines, furniture, schedules, legends or elevation drawings.
- For each opening return category ("door" or "window"), a short subtype, a bbox [x0,y0,x1,y1] normalised 0..1 relative to THIS crop image (origin top-left), confidence 0..1, short visual evidence, whether it is ambiguous, and an optional short printed label if one is clearly legible.
- Never invent or estimate physical dimensions. Do not output dimensions.
- If nothing is missing, return an empty openings list.
- These are potential omissions for a human reviewer; do not claim anything was added."""


# ---------------------------------------------------------------------------
# Plan construction (no API calls)
# ---------------------------------------------------------------------------
def _build_plan(
    project: Project,
    sheet: Sheet,
    *,
    analysis_run=None,
    mode: str = "verify",
    raw_regions=None,
    max_tiles: int | None = None,
    save_dir: Path | None = None,
    config=None,
) -> dict:
    if mode not in AIReviewRun.Mode.values:
        raise AIReviewError("mode must be verify, omissions or both.")
    limits = _review_limits()
    config = config or claude_config()
    model = _review_model(config)
    max_tiles = limits["max_tiles"] if max_tiles is None else max(1, min(int(max_tiles), 9))
    contexts, boxes = resolve_contexts(sheet, analysis_run, raw_regions)
    all_candidates = collect_candidates(sheet, analysis_run)
    candidates = _candidates_in_regions(all_candidates, boxes)
    candidates_by_id = {row["candidate_id"]: row for row in candidates}
    width_pt = float(contexts[0].frame.width)
    height_pt = float(contexts[0].frame.height)

    # Per-context geometry (labels and long lines).
    geometry_by_context = {}
    long_lines_all: list[list[float]] = []
    for context in contexts:
        geometry = _context_geometry(context)
        geometry_by_context[id(context)] = geometry
        long_lines_all.extend(geometry["long_lines"])

    groups = group_candidates(candidates, width_pt, height_pt, long_lines_all)
    prepared_groups: list[dict] = []
    warnings: list[str] = []
    for group in groups:
        context = _context_for_box(contexts, group["bbox"])
        geometry = geometry_by_context.get(id(context)) or {"labels": [], "long_lines": []}
        prepared = _prepare_group_crop(
            context,
            group,
            candidates,
            geometry["labels"],
            dpi=limits["crop_dpi"],
            max_side=limits["max_side"],
            save_dir=save_dir,
        )
        region_bbox = list(context.bbox_norm)
        prompt = build_verify_prompt(
            sheet=sheet,
            group=group,
            prepared=prepared,
            candidates_by_id=candidates_by_id,
            drawing_sha=sheet.drawing.sha256,
            region_bbox=region_bbox,
        )
        prepared_groups.append(
            {
                "group": group,
                "prepared": prepared,
                "context": context,
                "region_bbox": region_bbox,
                "prompt": prompt,
                "heuristics": group["heuristics"],
            }
        )

    # Omission tiles, one set per region context.
    tile_entries: list[dict] = []
    if mode in (AIReviewRun.Mode.OMISSIONS, AIReviewRun.Mode.BOTH):
        tile_counter = 0
        for context in contexts:
            for tile_box in _omission_tiles(list(context.bbox_norm), max_tiles):
                prepared = _prepare_tile_crop(
                    context,
                    tile_box,
                    tile_counter,
                    dpi=limits["crop_dpi"],
                    max_side=limits["max_side"],
                    save_dir=save_dir,
                )
                prompt = build_omissions_prompt(
                    sheet=sheet,
                    tile=prepared,
                    existing_candidates=all_candidates,
                    drawing_sha=sheet.drawing.sha256,
                    region_bbox=list(context.bbox_norm),
                )
                tile_entries.append(
                    {
                        "context": context,
                        "prepared": prepared,
                        "prompt": prompt,
                        "region_bbox": list(context.bbox_norm),
                    }
                )
                tile_counter += 1

    # Preflight cost estimate (no network).
    client = ClaudeClient(config)
    max_tokens = limits["max_tokens"]
    estimate_total = 0.0
    pricing_known = True
    verify_calls = len(prepared_groups) if mode in (AIReviewRun.Mode.VERIFY, AIReviewRun.Mode.BOTH) else 0
    omission_calls = len(tile_entries) if mode in (AIReviewRun.Mode.OMISSIONS, AIReviewRun.Mode.BOTH) else 0
    for entry in prepared_groups if verify_calls else []:
        estimate = client.estimate_cost(
            model,
            entry["prompt"],
            [entry["prepared"]["clean_png"], entry["prepared"]["overlay_png"]],
            max_tokens,
        )
        if estimate is None:
            pricing_known = False
            break
        estimate_total += estimate
    if pricing_known:
        for entry in tile_entries if omission_calls else []:
            estimate = client.estimate_cost(
                model,
                entry["prompt"],
                [entry["prepared"]["clean_png"]],
                max_tokens,
            )
            if estimate is None:
                pricing_known = False
                break
            estimate_total += estimate

    planned_calls = verify_calls + omission_calls
    if pricing_known and estimate_total > float(limits["max_cost_usd"]):
        warnings.append(
            f"Estimated cost ${estimate_total:.4f} exceeds the per-run limit "
            f"${float(limits['max_cost_usd']):.2f}; the run will stop early unless the server limit is raised."
        )
    if planned_calls > int(limits["max_calls"]):
        warnings.append(
            f"{planned_calls} planned calls exceed the per-run limit of {limits['max_calls']}; "
            "the run will stop early unless the server limit is raised."
        )

    return {
        "mode": mode,
        "model": model,
        "prompt_versions": {
            "verify": PROMPT_VERSION_VERIFY,
            "omissions": PROMPT_VERSION_OMISSIONS,
        },
        "contexts": contexts,
        "region_boxes": boxes,
        "candidates": candidates,
        "candidates_by_id": candidates_by_id,
        "all_candidates": all_candidates,
        "groups": groups,
        "prepared_groups": prepared_groups,
        "tile_entries": tile_entries,
        "max_tokens": max_tokens,
        "limits": limits,
        "estimated_calls": verify_calls + omission_calls,
        "verify_calls": verify_calls,
        "omission_calls": omission_calls,
        "estimated_cost_usd": round(estimate_total, 6) if pricing_known else None,
        "pricing_known": pricing_known,
        "warnings": warnings,
    }


def plan_payload(
    project: Project,
    sheet: Sheet,
    *,
    analysis_run=None,
    mode: str = "verify",
    raw_regions=None,
    max_tiles: int | None = None,
    config=None,
    client=None,
) -> dict:
    """Preview candidates, spatial groups, planned calls and estimated cost."""
    availability = ai_review_availability(project, config=config, client=client)
    if not availability["flag_enabled"]:
        raise AIReviewError(availability["reason"], 404)
    if sheet.drawing.project_id != project.id:
        raise AIReviewError("The sheet does not belong to this project.", 404)
    plan = _build_plan(
        project,
        sheet,
        analysis_run=analysis_run,
        mode=mode,
        raw_regions=raw_regions,
        max_tiles=max_tiles,
        save_dir=None,
        config=config,
    )
    groups = []
    for entry in plan["prepared_groups"]:
        group = entry["group"]
        prepared = entry["prepared"]
        groups.append(
            {
                "group_id": group["group_id"],
                "bbox": group["bbox"],
                "candidate_ids": group["candidate_ids"],
                "candidate_count": len(group["candidate_ids"]),
                "heuristics": group["heuristics"],
                "crop_bbox_norm": prepared["crop_bbox_norm"],
                "adjacent_candidate_ids": prepared["adjacent_candidate_ids"],
                "nearby_labels": prepared["nearby_labels"],
                "number_map": prepared["number_map"],
            }
        )
    return {
        "project_id": str(project.id),
        "sheet_id": str(sheet.id),
        "analysis_run_id": str(analysis_run.id) if analysis_run else None,
        "availability": availability,
        "mode": plan["mode"],
        "model": plan["model"],
        "prompt_versions": plan["prompt_versions"],
        "region_boxes": plan["region_boxes"],
        "original_candidate_count": len(plan["candidates"]),
        "original_counts": _count_categories(plan["candidates"]),
        "spatial_group_count": len(groups),
        "spatial_groups": groups,
        "planned_calls": plan["estimated_calls"],
        "verify_calls": plan["verify_calls"],
        "omission_calls": plan["omission_calls"],
        "estimated_cost_usd": plan["estimated_cost_usd"],
        "pricing_known": plan["pricing_known"],
        "limits": plan["limits"],
        "warnings": plan["warnings"],
        "candidates": plan["candidates"],
    }


def _count_categories(candidates: list[dict]) -> dict:
    counts = {"door": 0, "window": 0, "opening": 0}
    for candidate in candidates:
        category = candidate.get("category") or "opening"
        counts[category] = counts.get(category, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# Model response validation
# ---------------------------------------------------------------------------
def _clean_confidence(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return round(min(1.0, max(0.0, number)), 4)


def _clean_text(value, limit: int = 600) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return value.strip()[:limit]


def validate_verify_response(
    parsed,
    *,
    primary_ids: list[str],
    adjacent_ids: list[str],
    spatial_group_id: str,
    warnings: list[str],
) -> dict:
    """Validate one model response; never trust ids, enums or geometry blindly."""
    primary = set(primary_ids)
    adjacent = set(adjacent_ids)
    assessments: list[dict] = []
    groups: list[dict] = []
    seen_assessments: set[str] = set()
    if not isinstance(parsed, dict):
        warnings.append(
            f"{spatial_group_id}: model response was not valid JSON; no assessments accepted."
        )
        parsed = {}
    raw_assessments = parsed.get("candidate_assessments")
    if isinstance(raw_assessments, list):
        for raw in raw_assessments:
            if not isinstance(raw, dict):
                continue
            candidate_id = raw.get("candidate_id")
            if candidate_id not in primary:
                warnings.append(
                    f"{spatial_group_id}: ignored assessment for unknown or adjacent candidate {candidate_id!r}."
                )
                continue
            if candidate_id in seen_assessments:
                warnings.append(f"{spatial_group_id}: ignored duplicate assessment for {candidate_id}.")
                continue
            likely_type = str(raw.get("likely_type") or "unclear").strip().lower()
            if likely_type not in LIKELY_TYPES:
                warnings.append(
                    f"{spatial_group_id}: unknown likely_type {likely_type!r} for {candidate_id}; marked unclear."
                )
                likely_type = "unclear"
            action = str(raw.get("recommended_action") or "review").strip().lower()
            if action not in RECOMMENDED_ACTIONS:
                action = "review"
            reasons = raw.get("ambiguity_reasons")
            if not isinstance(reasons, list):
                reasons = []
            assessment = {
                "candidate_id": candidate_id,
                "likely_type": likely_type,
                "is_false_positive": bool(raw.get("is_false_positive"))
                or likely_type in NON_OPENING_TYPES,
                "physical_group_id": _clean_text(raw.get("physical_group_id"), 80),
                "confidence": _clean_confidence(raw.get("confidence")),
                "evidence": _clean_text(raw.get("evidence")),
                "ambiguity": bool(raw.get("ambiguity")),
                "ambiguity_reasons": [_clean_text(item, 200) for item in reasons if item][:6],
                "recommended_action": action,
                "spatial_group_id": spatial_group_id,
                "status": "proposed",
            }
            if assessment["is_false_positive"] and assessment["likely_type"] in OPENING_TYPES:
                # Contradictory model output: keep the false-positive flag but
                # note that the type is inconsistent; do not fabricate a type.
                assessment["ambiguity"] = True
                assessment["ambiguity_reasons"].append("Model marked an opening type as a false positive.")
            seen_assessments.add(candidate_id)
            assessments.append(assessment)
    raw_groups = parsed.get("proposed_groups")
    if isinstance(raw_groups, list):
        for index, raw in enumerate(raw_groups):
            if not isinstance(raw, dict):
                continue
            ids = raw.get("candidate_ids")
            if not isinstance(ids, list):
                continue
            cleaned_ids = []
            for value in ids:
                if value in primary and value not in cleaned_ids:
                    cleaned_ids.append(value)
                elif value in adjacent:
                    warnings.append(
                        f"{spatial_group_id}: dropped adjacent context candidate {value!r} from a proposed group."
                    )
                else:
                    warnings.append(
                        f"{spatial_group_id}: dropped unknown candidate {value!r} from a proposed group."
                    )
            if not cleaned_ids:
                continue
            assembly = str(raw.get("physical_assembly") or "unclear").strip().lower()
            if assembly not in PHYSICAL_ASSEMBLIES:
                assembly = "unclear"
            likely_type = str(raw.get("likely_type") or "unclear").strip().lower()
            if likely_type not in LIKELY_TYPES:
                likely_type = "unclear"
            action = str(raw.get("recommended_action") or "review").strip().lower()
            if action not in RECOMMENDED_ACTIONS:
                action = "review"
            model_group_id = _clean_text(raw.get("group_id"), 60) or f"group-{index + 1}"
            groups.append(
                {
                    "group_id": f"{spatial_group_id}:{model_group_id}",
                    "model_group_id": model_group_id,
                    "spatial_group_id": spatial_group_id,
                    "candidate_ids": cleaned_ids,
                    "physical_assembly": assembly,
                    "likely_type": likely_type,
                    "confidence": _clean_confidence(raw.get("confidence")),
                    "evidence": _clean_text(raw.get("evidence")),
                    "ambiguity": bool(raw.get("ambiguity")),
                    "recommended_action": action,
                    "source": "model",
                    "status": "proposed",
                }
            )
    # Every primary candidate must have an assessment (fill gaps honestly).
    for candidate_id in primary_ids:
        if candidate_id not in seen_assessments:
            warnings.append(
                f"{spatial_group_id}: no model assessment for {candidate_id}; kept for reviewer."
            )
            assessments.append(
                {
                    "candidate_id": candidate_id,
                    "likely_type": "unclear",
                    "is_false_positive": False,
                    "physical_group_id": "",
                    "confidence": 0.0,
                    "evidence": "No model assessment was returned for this candidate.",
                    "ambiguity": True,
                    "ambiguity_reasons": ["Missing model assessment."],
                    "recommended_action": "review",
                    "spatial_group_id": spatial_group_id,
                    "status": "proposed",
                }
            )
    return {
        "assessments": assessments,
        "groups": groups,
        "notes": _clean_text(parsed.get("notes")),
    }


def validate_omission_response(
    parsed,
    *,
    tile: dict,
    context,
    existing_candidates: list[dict],
    accepted_so_far: list[dict],
    warnings: list[str],
) -> dict:
    """Map, validate and de-duplicate model-proposed missed openings."""
    result = {
        "accepted": [],
        "rejected": [],
        "notes": "",
    }
    if not isinstance(parsed, dict):
        warnings.append(f"tile {tile['tile_index'] + 1}: model response was not valid JSON.")
        return result
    result["notes"] = _clean_text(parsed.get("notes"))
    raw_openings = parsed.get("openings")
    if not isinstance(raw_openings, list):
        return result
    transform = tile["transform"]
    tile_box = tile["crop_bbox_norm"]
    tile_area = max((tile_box[2] - tile_box[0]) * (tile_box[3] - tile_box[1]), 1e-9)
    for index, raw in enumerate(raw_openings):
        reason = ""
        if not isinstance(raw, dict):
            continue
        category = str(raw.get("category") or "").strip().lower()
        if category not in ("door", "window"):
            reason = "invalid_category"
        bbox_crop = raw.get("bbox")
        page_bbox = None
        if not reason:
            if not isinstance(bbox_crop, list) or len(bbox_crop) != 4:
                reason = "invalid_bbox"
            else:
                try:
                    values = [float(v) for v in bbox_crop]
                    if not all(math.isfinite(v) for v in values):
                        raise ValueError
                    if not (
                        0.0 <= values[0] < values[2] <= 1.0
                        and 0.0 <= values[1] < values[3] <= 1.0
                    ):
                        raise ValueError
                    page_bbox = map_crop_box_to_page(values, transform)
                except (TypeError, ValueError):
                    reason = "invalid_bbox"
        if not reason and page_bbox is not None:
            # Must lie inside the region/page and have a plausible area.
            if (
                page_bbox[0] < -1e-6
                or page_bbox[1] < -1e-6
                or page_bbox[2] > 1.0 + 1e-6
                or page_bbox[3] > 1.0 + 1e-6
            ):
                reason = "outside_page"
        if not reason and page_bbox is not None:
            area = (page_bbox[2] - page_bbox[0]) * (page_bbox[3] - page_bbox[1])
            if area < 0.000005 or area > 0.5 * tile_area:
                reason = "implausible_area"
        if not reason and page_bbox is not None:
            for excluded in getattr(context, "excluded_regions", []) or []:
                excluded_box = excluded.get("bbox") if isinstance(excluded, dict) else None
                if excluded_box and len(excluded_box) == 4 and matching.bbox_iou(page_bbox, excluded_box) > 0.5:
                    reason = "excluded_region"
                    break
        if not reason and page_bbox is not None:
            for existing in existing_candidates:
                if matching.boxes_match(page_bbox, existing["bbox"]):
                    reason = "duplicate_existing"
                    break
        if not reason and page_bbox is not None:
            for previous in accepted_so_far:
                if matching.bbox_iou(page_bbox, previous["bbox"]) >= 0.5 or matching.boxes_match(
                    page_bbox, previous["bbox"]
                ):
                    reason = "duplicate_tile_overlap"
                    break
        validation = None
        if not reason and page_bbox is not None:
            try:
                validation = validate_visual_geometry(context, page_bbox, category)
            except Exception as exc:  # validation failure rejects, never accepts
                validation = {"accepted": False, "error": f"{type(exc).__name__}: {exc}"}
            if not validation.get("accepted"):
                reason = "rejected_geometry_validation"
        entry = {
            "omission_id": "om-"
            + hashlib.sha1(
                f"{category}|{','.join(f'{v:.4f}' for v in (page_bbox or [0, 0, 0, 0]))}|{tile['tile_index']}|{index}".encode()
            ).hexdigest()[:10],
            "category": category,
            "subtype": _clean_text(raw.get("subtype"), 40),
            "bbox": page_bbox,
            "crop_bbox": bbox_crop if isinstance(bbox_crop, list) else None,
            "confidence": _clean_confidence(raw.get("confidence")),
            "evidence": _clean_text(raw.get("evidence")),
            "ambiguity": bool(raw.get("ambiguity")),
            "label": _clean_text(raw.get("label"), 80),
            "tile_index": tile["tile_index"],
            "crop_file": tile["clean_file"],
            "crop_transform": transform,
            "validation": validation,
            "status": "proposed",
        }
        if reason:
            entry["status"] = "rejected"
            entry["rejection_reason"] = reason
            result["rejected"].append(entry)
        else:
            result["accepted"].append(entry)
    return result


# ---------------------------------------------------------------------------
# Run creation (model calls)
# ---------------------------------------------------------------------------
def _crop_url(run_id, filename: str) -> str:
    return f"/api/ai-review/runs/{run_id}/crops/{filename}"


def _fallback_groups(
    plan: dict,
    assessments: list[dict],
    warnings: list[str],
) -> list[dict]:
    """Ensure every non-false-positive candidate appears in a proposed group."""
    assessment_by_id = {row["candidate_id"]: row for row in assessments}
    covered = {
        candidate_id
        for group in plan["proposed_groups"]
        for candidate_id in group["candidate_ids"]
    }
    groups = []
    for candidate in plan["candidates"]:
        candidate_id = candidate["candidate_id"]
        if candidate_id in covered:
            continue
        assessment = assessment_by_id.get(candidate_id) or {}
        if assessment.get("is_false_positive"):
            continue
        groups.append(
            {
                "group_id": "fallback:" + hashlib.sha1(candidate_id.encode()).hexdigest()[:8],
                "model_group_id": "",
                "spatial_group_id": assessment.get("spatial_group_id", ""),
                "candidate_ids": [candidate_id],
                "physical_assembly": "single_opening",
                "likely_type": assessment.get("likely_type", "unclear")
                if assessment.get("likely_type") in LIKELY_TYPES
                else "unclear",
                "confidence": assessment.get("confidence", 0.0),
                "evidence": "No model grouping returned; kept as a separate candidate for review.",
                "ambiguity": True,
                "recommended_action": "review",
                "source": "fallback",
                "status": "proposed",
            }
        )
    if groups:
        warnings.append(f"{len(groups)} candidate(s) were not placed in a model group; kept separately.")
    return groups


def _summarise(result: dict) -> dict:
    candidates = result.get("original_candidates") or []
    assessments = result.get("candidate_assessments") or []
    groups = result.get("proposed_groups") or []
    missed = result.get("missed_openings") or []
    original_counts = _count_categories(candidates)
    fp_ids = {row["candidate_id"] for row in assessments if row.get("is_false_positive")}
    opening_groups = [
        group
        for group in groups
        if group.get("physical_assembly") != "not_an_opening"
        and group.get("likely_type") in OPENING_TYPES
        and group.get("status") not in ("rejected",)
    ]
    grouped_ids = {cid for group in opening_groups for cid in group.get("candidate_ids", [])}
    ungrouped = [
        row
        for row in assessments
        if row["candidate_id"] not in grouped_ids
        and row["candidate_id"] not in fp_ids
        and row.get("likely_type") in OPENING_TYPES
        and row.get("status") not in ("rejected",)
    ]
    proposed_counts = {"door": 0, "window": 0, "opening": 0}
    for group in opening_groups:
        if group["likely_type"] in proposed_counts:
            proposed_counts[group["likely_type"]] += 1
    for row in ungrouped:
        proposed_counts[row["likely_type"]] += 1
    proposed_assembly_count = len(opening_groups) + len(ungrouped)
    proposed_missed = [row for row in missed if row.get("status") == "proposed"]
    accepted_missed = [row for row in missed if row.get("status") == "accepted"]
    rejected_missed = [row for row in missed if row.get("status") == "rejected"]
    summary = {
        "original_candidate_count": len(candidates),
        "original_counts": original_counts,
        "spatial_group_count": len(result.get("spatial_groups") or []),
        "suggested_assembly_count": proposed_assembly_count,
        "suggested_group_count": len(groups),
        "likely_false_positive_count": len(fp_ids),
        "likely_false_positive_ids": sorted(fp_ids),
        "potential_missed_count": len(proposed_missed),
        "accepted_missed_count": len(accepted_missed),
        "rejected_missed_count": len(rejected_missed),
        "proposed_counts": proposed_counts,
        "delta": {
            key: proposed_counts.get(key, 0) - original_counts.get(key, 0)
            for key in ("door", "window", "opening")
        },
        "ambiguous_assessment_count": sum(1 for row in assessments if row.get("ambiguity")),
        "groups_needing_review": sum(
            1
            for group in groups
            if group.get("ambiguity") or group.get("recommended_action") in ("review", "split", "merge")
        ),
    }
    result["summary"] = summary
    result["comparison"] = {
        "original_counts": original_counts,
        "proposed_counts": proposed_counts,
        "delta": summary["delta"],
        "original_total": len(candidates),
        "proposed_total": proposed_assembly_count,
    }
    return summary


def _decision_summary(result: dict) -> dict:
    groups = result.get("proposed_groups") or []
    assessments = result.get("candidate_assessments") or []
    missed = result.get("missed_openings") or []
    return {
        "accepted_groups": sum(1 for g in groups if g.get("status") == "accepted"),
        "rejected_groups": sum(1 for g in groups if g.get("status") == "rejected"),
        "accepted_candidates": sum(1 for a in assessments if a.get("status") == "accepted"),
        "rejected_candidates": sum(1 for a in assessments if a.get("status") == "rejected"),
        "accepted_omissions": sum(1 for m in missed if m.get("status") == "accepted"),
        "rejected_omissions": sum(1 for m in missed if m.get("status") == "rejected"),
    }


def create_run(
    project: Project,
    sheet: Sheet,
    *,
    analysis_run=None,
    mode: str = "verify",
    raw_regions=None,
    max_tiles: int | None = None,
    config=None,
    client=None,
    transport=None,
) -> AIReviewRun:
    """Run the optional AI review and store validated proposals (no entity writes)."""
    if sheet.drawing.project_id != project.id:
        raise AIReviewError("The sheet does not belong to this project.", 404)
    config = config or claude_config()
    availability = require_available(project, config=config, client=client)
    if client is None:
        client = ClaudeClient(config, transport)
    client.config.consent_granted = True  # checked above against Project.ai_enabled
    started = time.perf_counter()
    run = AIReviewRun.objects.create(
        project=project,
        sheet=sheet,
        analysis_run=analysis_run,
        mode=mode,
        status=AIReviewRun.Status.RUNNING,
        config={
            "mode": mode,
            "analysis_run_id": str(analysis_run.id) if analysis_run else None,
            "model": availability["model"],
            "prompt_versions": availability["prompt_versions"],
            "limits": availability["limits"],
            "regions": raw_regions,
            "max_tiles": max_tiles,
        },
    )
    media_dir = Path(settings.MEDIA_ROOT) / "ai-review" / str(run.id)
    try:
        plan = _build_plan(
            project,
            sheet,
            analysis_run=analysis_run,
            mode=mode,
            raw_regions=raw_regions,
            max_tiles=max_tiles,
            save_dir=media_dir,
            config=config,
        )
        warnings = list(plan["warnings"])
        model = plan["model"]
        max_tokens = plan["max_tokens"]
        result: dict = {
            "prompt_version_verify": PROMPT_VERSION_VERIFY,
            "prompt_version_omissions": PROMPT_VERSION_OMISSIONS,
            "model": model,
            "mode": mode,
            "region_boxes": plan["region_boxes"],
            "original_candidates": plan["candidates"],
            "original_counts": _count_categories(plan["candidates"]),
            "spatial_groups": [],
            "candidate_assessments": [],
            "proposed_groups": [],
            "missed_openings": [],
            "omission_rejections": [],
            "warnings": warnings,
            "diagnostics": {},
        }
        for entry in plan["prepared_groups"]:
            group = entry["group"]
            prepared = entry["prepared"]
            result["spatial_groups"].append(
                {
                    "group_id": group["group_id"],
                    "bbox": group["bbox"],
                    "candidate_ids": group["candidate_ids"],
                    "candidate_count": len(group["candidate_ids"]),
                    "heuristics": group["heuristics"],
                    "crop_bbox_norm": prepared["crop_bbox_norm"],
                    "clean_file": prepared["clean_file"],
                    "overlay_file": prepared["overlay_file"],
                    "clean_url": _crop_url(run.id, prepared["clean_file"]),
                    "overlay_url": _crop_url(run.id, prepared["overlay_file"]),
                    "adjacent_candidate_ids": prepared["adjacent_candidate_ids"],
                    "nearby_labels": prepared["nearby_labels"],
                    "number_map": prepared["number_map"],
                    "transform": prepared["transform"],
                }
            )

        verification_requests = []
        verification_entries = []
        if mode in (AIReviewRun.Mode.VERIFY, AIReviewRun.Mode.BOTH):
            for entry in plan["prepared_groups"]:
                verification_requests.append(
                    {
                        "model": model,
                        "prompt": entry["prompt"],
                        "images": [
                            entry["prepared"]["clean_png"],
                            entry["prepared"]["overlay_png"],
                        ],
                        "max_tokens": max_tokens,
                        "cache_context": {
                            "drawing": sheet.drawing.sha256,
                            "sheet_id": str(sheet.id),
                            "crop_bbox": entry["prepared"]["crop_bbox_norm"],
                            "prompt_version": PROMPT_VERSION_VERIFY,
                            "group_id": entry["group"]["group_id"],
                        },
                        "response_format": _verify_schema(),
                    }
                )
                verification_entries.append(entry)
        verify_responses = client.call_many(verification_requests) if verification_requests else []
        for entry, response in zip(verification_entries, verify_responses):
            group = entry["group"]
            prepared = entry["prepared"]
            if not response.get("ok"):
                warnings.append(
                    f"{group['group_id']}: model call failed ({response.get('error', 'error')})."
                )
                # Keep the spatial group visible for review even without a model reply.
                result["candidate_assessments"].extend(
                    validate_verify_response(
                        None,
                        primary_ids=group["candidate_ids"],
                        adjacent_ids=prepared["adjacent_candidate_ids"],
                        spatial_group_id=group["group_id"],
                        warnings=warnings,
                    )["assessments"]
                )
                continue
            parsed = extract_json(response.get("text", ""))
            validated = validate_verify_response(
                parsed,
                primary_ids=group["candidate_ids"],
                adjacent_ids=prepared["adjacent_candidate_ids"],
                spatial_group_id=group["group_id"],
                warnings=warnings,
            )
            result["candidate_assessments"].extend(validated["assessments"])
            result["proposed_groups"].extend(validated["groups"])

        # Ensure every candidate has an assessment and a proposed group when
        # the model answered; if the call failed, keep fallback singletons.
        if mode in (AIReviewRun.Mode.VERIFY, AIReviewRun.Mode.BOTH):
            plan_view = {
                "candidates": plan["candidates"],
                "proposed_groups": result["proposed_groups"],
            }
            result["proposed_groups"].extend(
                _fallback_groups(plan_view, result["candidate_assessments"], warnings)
            )
            # Derive false-positive flags from groups marked not_an_opening.
            fp_ids = {a["candidate_id"] for a in result["candidate_assessments"] if a["is_false_positive"]}
            for group in result["proposed_groups"]:
                if group["physical_assembly"] == "not_an_opening":
                    for candidate_id in group["candidate_ids"]:
                        fp_ids.add(candidate_id)
            for assessment in result["candidate_assessments"]:
                if assessment["candidate_id"] in fp_ids:
                    assessment["is_false_positive"] = True

        omission_requests = []
        omission_entries = []
        if mode in (AIReviewRun.Mode.OMISSIONS, AIReviewRun.Mode.BOTH):
            for entry in plan["tile_entries"]:
                omission_requests.append(
                    {
                        "model": model,
                        "prompt": entry["prompt"],
                        "images": [entry["prepared"]["clean_png"]],
                        "max_tokens": max_tokens,
                        "cache_context": {
                            "drawing": sheet.drawing.sha256,
                            "sheet_id": str(sheet.id),
                            "crop_bbox": entry["prepared"]["crop_bbox_norm"],
                            "prompt_version": PROMPT_VERSION_OMISSIONS,
                            "tile_index": entry["prepared"]["tile_index"],
                        },
                        "response_format": _omissions_schema(),
                    }
                )
                omission_entries.append(entry)
        omission_responses = client.call_many(omission_requests) if omission_requests else []
        accepted_omissions: list[dict] = []
        for entry, response in zip(omission_entries, omission_responses):
            tile = entry["prepared"]
            if not response.get("ok"):
                warnings.append(
                    f"tile {tile['tile_index'] + 1}: model call failed ({response.get('error', 'error')})."
                )
                continue
            parsed = extract_json(response.get("text", ""))
            validated = validate_omission_response(
                parsed,
                tile=tile,
                context=entry["context"],
                existing_candidates=plan["all_candidates"],
                accepted_so_far=accepted_omissions,
                warnings=warnings,
            )
            for omission in validated["accepted"]:
                omission["crop_url"] = _crop_url(run.id, tile["clean_file"])
                omission["status"] = "proposed"
                accepted_omissions.append(omission)
            for rejected in validated["rejected"]:
                rejected["crop_url"] = _crop_url(run.id, tile["clean_file"])
                result["omission_rejections"].append(rejected)
            result["missed_openings"] = accepted_omissions

        stats = client.stats()
        result["diagnostics"] = {
            **stats,
            "verify_requests": len(verification_requests),
            "omission_requests": len(omission_requests),
            "duration_s": round(time.perf_counter() - started, 3),
            "estimated_cost_usd": plan["estimated_cost_usd"],
            "pricing_known": plan["pricing_known"],
            "crop_directory": str(media_dir),
        }
        _summarise(result)
        run.result = result
        run.status = AIReviewRun.Status.COMPLETED
        run.finished_at = timezone.now()
        run.save(update_fields=["result", "status", "finished_at"])
        return run
    except AIReviewError as exc:
        run.status = AIReviewRun.Status.FAILED
        run.error = str(exc)
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "error", "finished_at"])
        raise
    except Exception as exc:
        run.status = AIReviewRun.Status.FAILED
        run.error = f"{type(exc).__name__}: {exc}"
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "error", "finished_at"])
        raise AIReviewError(f"AI review failed: {type(exc).__name__}: {exc}", 500)


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------
def _iso(value) -> str | None:
    return value.isoformat() if value else None


def decision_payload(decision: AIReviewDecision) -> dict:
    return {
        "id": str(decision.id),
        "run_id": str(decision.run_id),
        "action": decision.action,
        "payload": decision.payload or {},
        "history_group_id": str(decision.history_group_id) if decision.history_group_id else None,
        "undone": bool(decision.undone),
        "undone_at": _iso(decision.undone_at),
        "created_at": _iso(decision.created_at),
    }


def run_payload(run: AIReviewRun, *, include_decisions: bool = True) -> dict:
    result = dict(run.result or {})
    payload = {
        "id": str(run.id),
        "project_id": str(run.project_id),
        "sheet_id": str(run.sheet_id),
        "analysis_run_id": str(run.analysis_run_id) if run.analysis_run_id else None,
        "status": run.status,
        "mode": run.mode,
        "config": run.config or {},
        "result": result,
        "decision_summary": _decision_summary(result),
        "error": run.error,
        "created_at": _iso(run.created_at),
        "finished_at": _iso(run.finished_at),
    }
    if include_decisions:
        payload["decisions"] = [
            decision_payload(row)
            for row in run.decisions.order_by("created_at", "id")
        ]
    return payload


def list_runs(project: Project, sheet: Sheet | None = None) -> list[dict]:
    query = project.ai_review_runs.order_by("-created_at")
    if sheet is not None:
        query = query.filter(sheet=sheet)
    return [run_payload(run, include_decisions=False) for run in query[:100]]


# ---------------------------------------------------------------------------
# Reviewer decisions (explicit, undoable, audited)
# ---------------------------------------------------------------------------
def _entity_type_for_category(category: str) -> EntityType:
    return services._entity_type_for(category)


def _entity_for_candidate(run: AIReviewRun, candidate_id: str) -> Entity | None:
    result = run.result or {}
    candidate = next(
        (row for row in result.get("original_candidates") or [] if row.get("candidate_id") == candidate_id),
        None,
    )
    entity_id = (candidate or {}).get("entity_id")
    if not entity_id:
        return None
    return (
        Entity.objects.select_related("entity_type", "sheet__drawing__project", "boq_item")
        .filter(id=entity_id, sheet_id=run.sheet_id)
        .first()
    )


def _protected(entity: Entity) -> bool:
    """Verified occurrences are never absorbed, rejected or reclassified automatically."""
    return entity.verification == Entity.Verification.VERIFIED


def _affected_ids(entities: list[Entity], extra=None) -> list[str]:
    ids: set[str] = set()
    for entity in entities:
        if entity is None:
            continue
        if entity.boq_item_id:
            ids.add(str(entity.boq_item_id))
        for value in getattr(entity, "_takeoff_affected_item_ids", []) or []:
            ids.add(str(value))
    for value in extra or []:
        if value:
            ids.add(str(value))
    return sorted(ids)


def _candidate_entity_map(run: AIReviewRun, candidate_ids: list[str]) -> dict[str, Entity]:
    entities: dict[str, Entity] = {}
    for candidate_id in candidate_ids:
        entity = _entity_for_candidate(run, candidate_id)
        if entity is not None:
            entities[candidate_id] = entity
    return entities


def _create_entity_from_box(
    run: AIReviewRun,
    *,
    bbox: list[float],
    category: str,
    subtype: str,
    confidence: float | None,
    evidence: dict,
    notes: str = "",
) -> Entity:
    entity_type = _entity_type_for_category(category)
    cx = round((bbox[0] + bbox[2]) / 2, 6)
    cy = round((bbox[1] + bbox[3]) / 2, 6)
    return entity_service.create_entity(
        run.sheet,
        entity_type,
        x=cx,
        y=cy,
        bbox=bbox,
        source=Entity.Source.DETECTED,
        verification=Entity.Verification.UNVERIFIED,
        confidence=confidence,
        subtype=subtype,
        evidence=evidence,
        notes=notes,
    )


def apply_decision(run: AIReviewRun, payload: dict) -> dict:
    """Apply one explicit reviewer decision, record it, and return the run."""
    if not isinstance(payload, dict):
        raise AIReviewError("The decision must be an object.")
    action = str(payload.get("action") or "").strip().lower()
    if action not in DECISION_ACTIONS:
        raise AIReviewError(
            "action must be one of: " + ", ".join(DECISION_ACTIONS) + "."
        )
    if run.status != AIReviewRun.Status.COMPLETED:
        raise AIReviewError("The review run is not completed.", 409)
    result_before = copy.deepcopy(run.result or {})
    result = copy.deepcopy(run.result or {})
    project = run.project
    warnings: list[str] = []
    touched_entities: list[Entity] = []
    affected: list[str] = []
    reason = _clean_text(payload.get("reason"), 300) or "AI review decision"

    def find_group(group_id: str) -> dict:
        group = next((g for g in result.get("proposed_groups") or [] if g.get("group_id") == group_id), None)
        if group is None:
            raise AIReviewError(f"Unknown proposed group: {group_id}.")
        return group

    def find_assessment(candidate_id: str) -> dict:
        row = next(
            (a for a in result.get("candidate_assessments") or [] if a.get("candidate_id") == candidate_id),
            None,
        )
        if row is None:
            raise AIReviewError(f"Unknown candidate: {candidate_id}.")
        return row

    with transaction.atomic():
        with history.group() as group_id:
            if action == "accept_group":
                group = find_group(str(payload.get("group_id") or ""))
                if group.get("status") == "accepted":
                    raise AIReviewError("This group is already accepted.", 409)
                likely_type = group.get("likely_type")
                if group.get("physical_assembly") == "not_an_opening" or likely_type not in OPENING_TYPES:
                    raise AIReviewError(
                        "This group is not classified as an opening. Reject it instead, or change the classification first."
                    )
                candidate_ids = list(group.get("candidate_ids") or [])
                entity_map = _candidate_entity_map(run, candidate_ids)
                keep_candidate_id = str(payload.get("keep_candidate_id") or "")
                if keep_candidate_id and keep_candidate_id not in candidate_ids:
                    raise AIReviewError("keep_candidate_id is not part of this group.")
                keep = None
                if entity_map:
                    if keep_candidate_id and keep_candidate_id in entity_map:
                        keep = entity_map[keep_candidate_id]
                    else:
                        # Prefer an entity that is not protected, then the first one.
                        keep = next(
                            (e for e in entity_map.values() if not _protected(e)),
                            next(iter(entity_map.values())),
                        )
                    absorb = []
                    for cid, entity in entity_map.items():
                        if entity.id == keep.id:
                            continue
                        if _protected(entity):
                            warnings.append(
                                f"{entity.reference} is verified and was not merged into another occurrence."
                            )
                            continue
                        absorb.append(entity)
                    if absorb:
                        from core.services import takeoff

                        merge_result = takeoff.merge_entities(
                            keep.id, [str(e.id) for e in absorb]
                        )
                        affected.extend(merge_result.get("affected_item_ids") or [])
                        touched_entities.extend(absorb)
                    touched_entities.append(keep)
                else:
                    bbox = _union_bbox(
                        [
                            row["bbox"]
                            for row in result.get("original_candidates") or []
                            if row.get("candidate_id") in candidate_ids
                        ]
                    )
                    created = _create_entity_from_box(
                        run,
                        bbox=bbox,
                        category=likely_type,
                        subtype=_clean_text(payload.get("subtype"), 40) or "ai_review_group",
                        confidence=group.get("confidence"),
                        evidence={
                            "ai_review": {
                                "run_id": str(run.id),
                                "group_id": group.get("group_id"),
                                "action": "accept_group",
                                "evidence": group.get("evidence"),
                                "candidate_ids": candidate_ids,
                            }
                        },
                        notes=reason,
                    )
                    touched_entities.append(created)
                    keep = created
                    affected.extend(getattr(created, "_takeoff_affected_item_ids", []) or [])
                group["status"] = "accepted"
                group["keep_candidate_id"] = (
                    keep_candidate_id
                    or next((cid for cid, e in entity_map.items() if keep is not None and e.id == keep.id), "")
                )
                group["entity_id"] = str(keep.id) if keep is not None else None
                group["decided_at"] = timezone.now().isoformat()
                for cid in candidate_ids:
                    row = next(
                        (a for a in result.get("candidate_assessments") or [] if a.get("candidate_id") == cid),
                        None,
                    )
                    if row is not None:
                        row["status"] = "accepted"

            elif action == "reject_group":
                group = find_group(str(payload.get("group_id") or ""))
                if group.get("status") == "rejected":
                    raise AIReviewError("This group is already rejected.", 409)
                candidate_ids = list(group.get("candidate_ids") or [])
                entity_map = _candidate_entity_map(run, candidate_ids)
                for cid, entity in entity_map.items():
                    if _protected(entity):
                        warnings.append(f"{entity.reference} is verified and was not rejected.")
                        continue
                    entity_service.update_entity(
                        entity,
                        verification=Entity.Verification.REJECTED,
                        rejection_reason=f"AI review: {reason}"[:300],
                    )
                    touched_entities.append(entity)
                    affected.extend(getattr(entity, "_takeoff_affected_item_ids", []) or [])
                group["status"] = "rejected"
                group["decided_at"] = timezone.now().isoformat()
                for cid in candidate_ids:
                    row = next(
                        (a for a in result.get("candidate_assessments") or [] if a.get("candidate_id") == cid),
                        None,
                    )
                    if row is not None:
                        row["status"] = "rejected"
                        row["is_false_positive"] = True

            elif action == "accept_candidate":
                candidate_id = str(payload.get("candidate_id") or "")
                assessment = find_assessment(candidate_id)
                likely_type = assessment.get("likely_type")
                if likely_type not in OPENING_TYPES:
                    raise AIReviewError(
                        "The candidate is not classified as a door, window or opening. Reject it instead."
                    )
                entity = _entity_for_candidate(run, candidate_id)
                if entity is None:
                    candidate = next(
                        (c for c in result.get("original_candidates") or [] if c.get("candidate_id") == candidate_id),
                        None,
                    )
                    if candidate is None:
                        raise AIReviewError("The candidate geometry is missing.")
                    created = _create_entity_from_box(
                        run,
                        bbox=candidate["bbox"],
                        category=likely_type,
                        subtype=candidate.get("subtype") or "ai_review_candidate",
                        confidence=assessment.get("confidence"),
                        evidence={
                            "ai_review": {
                                "run_id": str(run.id),
                                "candidate_id": candidate_id,
                                "action": "accept_candidate",
                                "evidence": assessment.get("evidence"),
                            }
                        },
                        notes=reason,
                    )
                    touched_entities.append(created)
                    assessment["entity_id"] = str(created.id)
                    affected.extend(getattr(created, "_takeoff_affected_item_ids", []) or [])
                else:
                    if _protected(entity):
                        if entity.entity_type.category != likely_type:
                            raise AIReviewError(
                                f"{entity.reference} is verified and cannot be reclassified from AI review.",
                                409,
                            )
                        warnings.append(f"{entity.reference} is verified; classification unchanged.")
                    elif entity.entity_type.category != likely_type:
                        target = _entity_type_for_category(likely_type)
                        entity_service.update_entity(entity, entity_type=target)
                        touched_entities.append(entity)
                        affected.extend(getattr(entity, "_takeoff_affected_item_ids", []) or [])
                    else:
                        touched_entities.append(entity)
                assessment["status"] = "accepted"
                assessment["decided_at"] = timezone.now().isoformat()

            elif action == "reject_candidate":
                candidate_id = str(payload.get("candidate_id") or "")
                assessment = find_assessment(candidate_id)
                entity = _entity_for_candidate(run, candidate_id)
                if entity is not None:
                    if _protected(entity):
                        raise AIReviewError(
                            f"{entity.reference} is verified and cannot be rejected from AI review.",
                            409,
                        )
                    entity_service.update_entity(
                        entity,
                        verification=Entity.Verification.REJECTED,
                        rejection_reason=f"AI review: {reason}"[:300],
                    )
                    touched_entities.append(entity)
                    affected.extend(getattr(entity, "_takeoff_affected_item_ids", []) or [])
                assessment["status"] = "rejected"
                assessment["is_false_positive"] = True
                assessment["decided_at"] = timezone.now().isoformat()

            elif action == "accept_omission":
                omission_id = str(payload.get("omission_id") or "")
                omission = next(
                    (m for m in result.get("missed_openings") or [] if m.get("omission_id") == omission_id),
                    None,
                )
                if omission is None:
                    raise AIReviewError(f"Unknown potential omission: {omission_id}.")
                if omission.get("status") == "accepted":
                    raise AIReviewError("This omission is already accepted.", 409)
                if omission.get("status") == "rejected":
                    raise AIReviewError("This omission was rejected; re-run the review to restore it.", 409)
                if not omission.get("bbox"):
                    raise AIReviewError("The omission has no valid geometry.")
                created = _create_entity_from_box(
                    run,
                    bbox=omission["bbox"],
                    category=omission["category"],
                    subtype=omission.get("subtype") or "ai_review_omission",
                    confidence=omission.get("confidence"),
                    evidence={
                        "ai_review": {
                            "run_id": str(run.id),
                            "omission_id": omission_id,
                            "action": "accept_omission",
                            "evidence": omission.get("evidence"),
                            "validation": omission.get("validation"),
                            "tile_index": omission.get("tile_index"),
                        }
                    },
                    notes=reason,
                )
                touched_entities.append(created)
                omission["status"] = "accepted"
                omission["entity_id"] = str(created.id)
                omission["decided_at"] = timezone.now().isoformat()
                affected.extend(getattr(created, "_takeoff_affected_item_ids", []) or [])

            elif action == "reject_omission":
                omission_id = str(payload.get("omission_id") or "")
                omission = next(
                    (m for m in result.get("missed_openings") or [] if m.get("omission_id") == omission_id),
                    None,
                )
                if omission is None:
                    raise AIReviewError(f"Unknown potential omission: {omission_id}.")
                if omission.get("status") == "accepted":
                    raise AIReviewError(
                        "This omission was already added as an occurrence. Undo that decision first.",
                        409,
                    )
                omission["status"] = "rejected"
                omission["decided_at"] = timezone.now().isoformat()

            elif action == "merge_groups":
                source = find_group(str(payload.get("source_group_id") or ""))
                target = find_group(str(payload.get("target_group_id") or ""))
                if source["group_id"] == target["group_id"]:
                    raise AIReviewError("Choose two different groups to merge.")
                merged_ids = list(dict.fromkeys(target.get("candidate_ids", []) + source.get("candidate_ids", [])))
                target["candidate_ids"] = merged_ids
                target["status"] = "proposed"
                target["merged_from"] = list(target.get("merged_from") or []) + [source["group_id"]]
                target["ambiguity"] = True
                target["evidence"] = (
                    (target.get("evidence") or "")
                    + f" Merged by reviewer with {source['group_id']} ({reason})."
                ).strip()[:600]
                result["proposed_groups"] = [
                    g for g in result.get("proposed_groups") or [] if g.get("group_id") != source["group_id"]
                ]
                if target not in result["proposed_groups"]:
                    result["proposed_groups"].append(target)

            elif action == "split_group":
                group = find_group(str(payload.get("group_id") or ""))
                split_ids = payload.get("candidate_ids")
                if not isinstance(split_ids, list) or not split_ids:
                    raise AIReviewError("Give candidate_ids to split into a new group.")
                split_ids = [str(v) for v in split_ids]
                current = list(group.get("candidate_ids") or [])
                if any(cid not in current for cid in split_ids):
                    raise AIReviewError("A split candidate is not in this group.")
                remaining = [cid for cid in current if cid not in split_ids]
                if not remaining:
                    raise AIReviewError("Leave at least one candidate in the original group.")
                new_id = "split-" + hashlib.sha1(
                    f"{group['group_id']}|{'|'.join(sorted(split_ids))}|{len(result.get('proposed_groups') or [])}".encode()
                ).hexdigest()[:8]
                new_group = {
                    **copy.deepcopy(group),
                    "group_id": new_id,
                    "model_group_id": "",
                    "candidate_ids": split_ids,
                    "status": "proposed",
                    "source": "reviewer_split",
                    "ambiguity": True,
                    "evidence": f"Split from {group['group_id']} by reviewer ({reason}).",
                    "recommended_action": "review",
                }
                group["candidate_ids"] = remaining
                group["status"] = "proposed"
                group["ambiguity"] = True
                result["proposed_groups"].append(new_group)

            # Recompute summaries and record the audit row inside the same group.
            _summarise(result)
            history_group = (
                group_id
                if project.history.filter(group_id=group_id).exists()
                else None
            )
            decision = AIReviewDecision.objects.create(
                run=run,
                action=action,
                payload={key: value for key, value in payload.items() if key != "action"},
                result_before=result_before,
                history_group_id=history_group,
            )

        run.result = result
        run.save(update_fields=["result"])
        payload_out = run_payload(run)
        payload_out["decision"] = decision_payload(decision)
        payload_out["warnings"] = warnings
        payload_out["affected_item_ids"] = _affected_ids(touched_entities, affected)
        return payload_out


def undo_decision(run: AIReviewRun, decision_id: str) -> dict:
    """Undo the most recent live decision on a run (entities and result state)."""
    decision = run.decisions.filter(id=decision_id).first()
    if decision is None:
        raise AIReviewError("Unknown decision for this run.", 404)
    if decision.undone:
        raise AIReviewError("This decision is already undone.", 409)
    latest = run.decisions.filter(undone=False).order_by("-created_at", "-id").first()
    if latest is None or latest.id != decision.id:
        raise AIReviewError("Undo the latest decision on this run first.", 409)
    project = run.project
    affected: list[str] = []
    with transaction.atomic():
        if decision.history_group_id:
            newest = project.history.filter(undone=False).order_by("-id").first()
            if newest is not None and newest.group_id == decision.history_group_id:
                entry = history.undo(project)
                if entry is not None:
                    affected = sorted(
                        {
                            str(value)
                            for snapshot in (entry.entity_before, entry.entity_after)
                            if snapshot
                            for value in [snapshot.get("boq_item_id")]
                            if value
                        }
                    )
            else:
                raise AIReviewError(
                    "Later project changes exist after this decision; undo those first.", 409
                )
        run.result = decision.result_before or {}
        run.save(update_fields=["result"])
        decision.undone = True
        decision.undone_at = timezone.now()
        decision.save(update_fields=["undone", "undone_at"])
    payload = run_payload(run)
    payload["undone_decision_id"] = str(decision.id)
    payload["affected_item_ids"] = affected
    return payload


# ---------------------------------------------------------------------------
# Private crop files
# ---------------------------------------------------------------------------
def crop_file_path(run: AIReviewRun, filename: str) -> Path:
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or not filename.endswith(".png")
        or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for ch in filename)
    ):
        raise AIReviewError("Unknown crop file.", 404)
    path = (Path(settings.MEDIA_ROOT) / "ai-review" / str(run.id) / filename).resolve()
    base = (Path(settings.MEDIA_ROOT) / "ai-review" / str(run.id)).resolve()
    if base not in path.parents:
        raise AIReviewError("Unknown crop file.", 404)
    if not path.is_file():
        raise AIReviewError("Unknown crop file.", 404)
    return path
