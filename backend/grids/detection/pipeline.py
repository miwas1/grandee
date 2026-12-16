"""Grid detection pipeline: extraction -> lines -> labels -> scoring -> systems.

Pure Python (no Django). ``detect_grids`` returns everything the persistence
layer needs plus a diagnostics payload in *normalised* page coordinates for
the debugging overlay.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field

from . import ocr
from .config import GridDetectionConfig
from .labels import (
    associate,
    is_grid_label,
    label_kind,
    normalise_label,
    ocr_rotations,
    ocr_unread_bubbles,
    read_bubbles,
)
from .lines import build_candidates, split_at_bubbles
from .primitives import PageFrame, PageGeometry, angle_difference
from .scoring import NEGATIVE, POSITIVE, score_candidates
from .systems import AxisGeom, group_systems, layout
from .vector import extract_vector

logger = logging.getLogger(__name__)

DIAGNOSTIC_SEGMENT_LIMIT = 4000


class DetectionFailed(Exception):
    pass


@dataclass
class DetectedAxis:
    key: str
    start: tuple[float, float]
    end: tuple[float, float]
    angle: float
    family: int
    status: str  # accepted | uncertain
    score: float
    components: dict
    penalties: dict
    original_label: str
    normalised_label: str
    label_source: str
    label_confidence: float | None
    ambiguous: bool
    detection_method: str
    supporting: dict
    labels: list[dict]
    reasons: list[str]


@dataclass
class DetectedSystem:
    axis_keys: list[str]
    families: list[list[str]]
    family_angles: list[float]
    region: tuple[float, float, float, float]
    duplicate_labels: list[str]
    missing_corners: int


@dataclass
class DetectionResult:
    frame: PageFrame
    mode: str
    axes: list[DetectedAxis] = field(default_factory=list)
    systems: list[DetectedSystem] = field(default_factory=list)
    diagnostics: dict = field(default_factory=dict)


def _combine(primary: PageGeometry, extra: PageGeometry) -> None:
    primary.segments.extend(extra.segments)
    for circle in extra.circles:
        if not any(math.hypot(c.cx - circle.cx, c.cy - circle.cy) < 0.5 * c.r for c in primary.circles):
            primary.circles.append(circle)


def extract(pdf_bytes: bytes, page_number: int, config: GridDetectionConfig):
    """Return (geometry, raster_page_or_None, notes)."""
    notes: list[str] = []
    vector = None
    try:
        vector = extract_vector(pdf_bytes, page_number, config.bubble_min_radius_pt, config.bubble_max_radius_pt)
    except Exception as exc:  # pdfminer raises a wide variety of parse errors
        logger.info("Vector extraction failed on page %s: %s", page_number, exc)
        notes.append(f"Native geometry could not be read ({type(exc).__name__}); used the rendered image.")

    mode = config.extraction_mode
    scanned = vector is None or (
        vector.image_coverage >= config.raster_image_coverage
        and len(vector.segments) < config.raster_min_vector_segments
    )
    hybrid = vector is not None and not scanned and vector.image_coverage >= config.raster_image_coverage
    if mode == "vector" and vector is not None:
        scanned = hybrid = False
    elif mode == "raster":
        scanned, hybrid = True, False

    raster = None
    if scanned or hybrid:
        from .raster import extract_raster, render_page

        raster = render_page(pdf_bytes, page_number, config)
        raster_geometry = extract_raster(raster, config)
        if scanned:
            geometry = raster_geometry
            if vector is not None:
                # A text layer (e.g. OCR'd scan) is still the best label source.
                geometry.texts, geometry.chars = vector.texts, vector.chars
            notes.append("Sheet treated as scanned: lines and bubbles were found in the rendered image.")
        else:
            geometry = vector
            geometry.mode = "hybrid"
            _combine(geometry, raster_geometry)
            notes.append("Sheet mixes vector line work and large images: both were analysed.")
    else:
        geometry = vector
        geometry.mode = "vector"
    geometry.notes.extend(notes)
    geometry.number()
    return geometry, raster


def detect_grids(pdf_bytes: bytes, page_number: int, config: GridDetectionConfig | None = None) -> DetectionResult:
    config = config or GridDetectionConfig()
    timings: dict[str, float] = {}
    started = time.perf_counter()

    def lap(name: str, since: float) -> float:
        now = time.perf_counter()
        timings[name] = round(now - since, 3)
        return now

    t = time.perf_counter()
    geometry, raster = extract(pdf_bytes, page_number, config)
    t = lap("extract", t)
    frame = geometry.frame
    diag = frame.diagonal

    offset_tolerance = config.raster_collinear_px / raster.scale if geometry.mode == "raster" and raster else None
    candidates, orientations = build_candidates(geometry.segments, frame, config, offset_tolerance)
    candidates = split_at_bubbles(candidates, geometry.segments, geometry.circles, frame, config)
    t = lap("lines", t)

    labels = read_bubbles(geometry, config)
    associations = associate(candidates, labels, diag, config)
    ocr_read = 0
    if raster is not None and config.ocr_enabled:
        at_line_ends = {a.label_id for a in associations}
        ocr_read = ocr_unread_bubbles(labels, raster, orientations, only=at_line_ends)
        if ocr_read:
            associations = associate(candidates, labels, diag, config)
    t = lap("labels", t)

    scored = score_candidates(candidates, labels, associations, geometry, config)
    if raster is not None and config.ocr_enabled and ocr.available():
        reread = _constrained_reread(scored, raster, orientations, config, diag)
        ocr_read += reread
        if reread:
            associations = associate(candidates, labels, diag, config)
            scored = score_candidates(candidates, labels, associations, geometry, config)
    t = lap("scoring", t)

    tolerance = config.intersection_tolerance * diag
    _demote_isolated(scored, tolerance, config.min_axes_per_family)
    kept = [item for item in scored if item.status in ("accepted", "uncertain")]
    axes: list[DetectedAxis] = []
    for item in kept:
        cand = item.candidate
        label = item.label
        sources = cand.sources
        method = "vector" if sources <= {"vector"} else "raster" if not (sources & {"vector"}) else "hybrid"
        axes.append(
            DetectedAxis(
                key=str(cand.id),
                start=cand.start,
                end=cand.end,
                angle=round(cand.angle, 3),
                family=cand.family,
                status=item.status,
                score=item.score,
                components={k: round(v, 4) for k, v in item.components.items()},
                penalties={k: round(v, 4) for k, v in item.penalties.items()},
                original_label=label.original_text if label else "",
                normalised_label=label.normalised_text if (label and label.valid) else "",
                label_source=label.text_source if label else "none",
                label_confidence=label.confidence if label else None,
                ambiguous=item.ambiguous,
                detection_method=method,
                supporting={
                    "pieces": cand.piece_count,
                    "piece_ids": cand.pieces[:200],
                    "coverage": round(cand.coverage, 4),
                    "gaps": [[round(a - cand.t0, 2), round(b - cand.t0, 2)] for a, b in cand.gaps],
                    "width_pt": round(cand.width, 3),
                    "dashed": cand.dashed,
                    "dash_dot": cand.dash_dot,
                    "dash_pattern": list(cand.dash_pattern),
                    "sources": sorted(cand.sources),
                },
                labels=[
                    {
                        "label_id": lab.id,
                        "end": assoc.end,
                        "original_text": lab.original_text,
                        "normalised_text": lab.normalised_text,
                        "enclosure": lab.enclosure,
                        "text_source": lab.text_source,
                        "confidence": lab.confidence,
                        "x": lab.cx,
                        "y": lab.cy,
                        "size": lab.size,
                        "valid": lab.valid,
                        "unread": lab.unread,
                        "association": round(assoc.quality, 4),
                    }
                    for lab, assoc in item.labels
                    if not lab.divided and not lab.multi_line
                ],
                reasons=item.reasons,
            )
        )

    geoms = [AxisGeom(a.key, a.start[0], a.start[1], a.end[0], a.end[1], a.normalised_label) for a in axes]
    systems: list[DetectedSystem] = []
    for keys in group_systems(geoms, tolerance):
        members = [g for g in geoms if g.key in keys]
        info = layout(members, tolerance)
        xs = [v for g in members for v in (g.x0, g.x1)]
        ys = [v for g in members for v in (g.y0, g.y1)]
        systems.append(
            DetectedSystem(
                axis_keys=keys,
                families=info.families,
                family_angles=info.family_angles,
                region=(min(xs), min(ys), max(xs), max(ys)),
                duplicate_labels=info.duplicate_labels,
                missing_corners=info.missing_corners,
            )
        )
    lap("systems", t)
    timings["total"] = round(time.perf_counter() - started, 3)

    for axis in axes:
        axis.components = jsonable(axis.components)
        axis.penalties = jsonable(axis.penalties)
        axis.supporting = jsonable(axis.supporting)
        axis.labels = jsonable(axis.labels)
        axis.score = float(axis.score)
    result = DetectionResult(frame=frame, mode=geometry.mode, axes=axes, systems=systems)
    result.diagnostics = _diagnostics(geometry, candidates, labels, associations, scored, orientations, timings, ocr_read, raster, config)
    return result


def _constrained_reread(scored, raster, orientations, config, diag) -> int:
    """Re-read doubtful raster labels with the character set their family uses.

    If every confidently read label on a family of axes is a number, a bubble
    on that family read as "S" is re-read with digits only (and vice versa).
    The result is marked ``constrained`` so the axis always goes to review;
    the unconstrained reading is kept in the label notes.
    """
    from concurrent.futures import ThreadPoolExecutor

    tolerance = config.intersection_tolerance * diag
    plausible = [item for item in scored if item.status != "rejected"]
    geoms = [AxisGeom(str(i), *item.candidate.as_segment()) for i, item in enumerate(plausible)]
    cluster_of = {}
    for number, keys in enumerate(group_systems(geoms, tolerance)):
        for key in keys:
            cluster_of[plausible[int(key)].candidate.id] = number
    kinds: dict[tuple, dict[str, int]] = {}
    for item in plausible:
        label = item.label
        if label and label.valid and (label.text_source != "ocr" or (label.confidence or 0) >= 0.6):
            key = (cluster_of.get(item.candidate.id), item.candidate.family)
            kind = label_kind(label.normalised_text)
            kinds.setdefault(key, {}).setdefault(kind, 0)
            kinds[key][kind] += 1
    todo = []
    for item in plausible:
        key = (cluster_of.get(item.candidate.id), item.candidate.family)
        votes = kinds.get(key)
        if not votes:
            continue
        kind, count = max(votes.items(), key=lambda kv: kv[1])
        if count < 2 or kind not in ("alpha", "numeric"):
            continue
        whitelist = ocr.LETTERS if kind == "alpha" else ocr.DIGITS
        for label, _assoc in item.labels:
            if not label.is_bubble or label.divided or label.text_source not in ("ocr", "none"):
                continue
            doubtful = (
                label.unread
                or not label.valid
                or label_kind(label.normalised_text) != kind
                or (label.confidence or 0) < 0.6
            )
            if doubtful and not label.constrained:
                todo.append((label, whitelist, kind))
    rotations = ocr_rotations(orientations)

    def work(job):
        label, whitelist, _kind = job
        crop = raster.crop(label.cx, label.cy, label.size)
        shape = "circle" if label.enclosure == "circle" else "rectangle"
        return job, ocr.read_label(crop, rotations, shape, whitelist=whitelist)

    changed = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for (label, _whitelist, kind), result in pool.map(work, todo):
            if result is None:
                continue
            normalised = normalise_label(result.text)
            if not is_grid_label(normalised) or label_kind(normalised) != kind:
                continue
            previous = label.original_text or "(unread)"
            label.notes.append(f"re-read as {kind} from the family pattern; unconstrained OCR read {previous}")
            label.original_text = result.text
            label.normalised_text = normalised
            label.text_source = "ocr"
            label.confidence = result.confidence
            label.unread = False
            label.valid = True
            label.constrained = True
            changed += 1
    return changed


def _demote_isolated(scored, tolerance: float, min_per_family: int) -> None:
    """Reject bubble-less fragments that cannot be a grid on their own.

    A group of kept lines (connected by crossings) with no bubble anywhere and
    fewer than ``min_per_family`` lines in every direction is a centre line,
    match line or crossing pair of construction lines, not a grid. A bubbled
    lone axis is kept: a sheet may legitimately show a single grid line.
    """
    kept = [item for item in scored if item.status in ("accepted", "uncertain")]
    geoms = [AxisGeom(str(i), *item.candidate.as_segment()) for i, item in enumerate(kept)]
    for keys in group_systems(geoms, tolerance):
        members = [kept[int(k)] for k in keys]
        if any(item.components.get("bubble", 0) > 0 for item in members):
            continue
        # Parallel kept lines elsewhere also count towards a family.
        largest = 0
        for item in members:
            family = [
                other
                for other in kept
                if angle_difference(other.candidate.angle, item.candidate.angle) <= 3
            ]
            largest = max(largest, len(family))
        if largest >= min_per_family:
            continue
        for item in members:
            item.status = "rejected"
            item.reasons.append("isolated lines without grid bubbles")


def jsonable(value):
    """Convert numpy scalars/arrays (from OpenCV) into plain JSON types."""
    import numpy as np

    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _diagnostics(geometry, candidates, labels, associations, scored, orientations, timings, ocr_read, raster, config) -> dict:
    return jsonable(_build_diagnostics(geometry, candidates, labels, associations, scored, orientations, timings, ocr_read, raster, config))


def _build_diagnostics(geometry, candidates, labels, associations, scored, orientations, timings, ocr_read, raster, config) -> dict:
    frame = geometry.frame
    norm = frame.normalise
    statuses = {"accepted": 0, "uncertain": 0, "rejected": 0}
    for item in scored:
        statuses[item.status] += 1
    segments = geometry.segments[:DIAGNOSTIC_SEGMENT_LIMIT]
    return {
        "mode": geometry.mode,
        "notes": geometry.notes,
        "orientations": [round(o, 3) for o in orientations],
        "timings": timings,
        "ocr": {"available": ocr.available(), "read": ocr_read, "used": raster is not None and config.ocr_enabled},
        "counts": {
            "segments": len(geometry.segments),
            "circles": len(geometry.circles),
            "texts": len(geometry.texts),
            "candidates": len(candidates),
            "labels": len(labels),
            "associations": len(associations),
            **statuses,
        },
        "score_components": {"positive": list(POSITIVE), "negative": list(NEGATIVE)},
        "segments_truncated": len(geometry.segments) > DIAGNOSTIC_SEGMENT_LIMIT,
        "segments": [[*norm(s.x0, s.y0), *norm(s.x1, s.y1)] for s in segments],
        "candidates": [
            {
                "id": item.candidate.id,
                "family": item.candidate.family,
                "angle": round(item.candidate.angle, 3),
                "start": list(norm(*item.candidate.start)),
                "end": list(norm(*item.candidate.end)),
                "length_pt": round(item.candidate.length, 2),
                "status": item.status,
                "score": item.score,
                "components": {k: round(v, 4) for k, v in item.components.items()},
                "penalties": {k: round(v, 4) for k, v in item.penalties.items()},
                "label": item.label.normalised_text if item.label else "",
                "reasons": item.reasons,
                "width_pt": round(item.candidate.width, 3),
                "dashed": item.candidate.dashed,
                "gaps": len(item.candidate.gaps),
            }
            for item in scored
        ],
        "labels": [
            {
                "id": label.id,
                "center": list(norm(label.cx, label.cy)),
                "size_pt": round(label.size, 3),
                "enclosure": label.enclosure,
                "text": label.original_text,
                "normalised": label.normalised_text,
                "source": label.text_source,
                "confidence": label.confidence,
                "valid": label.valid,
                "unread": label.unread,
                "divided": label.divided,
                "multi_line": label.multi_line,
            }
            for label in labels
        ],
        "associations": [
            {
                "label_id": assoc.label_id,
                "candidate_id": assoc.candidate_id,
                "end": assoc.end,
                "along_gap_pt": round(assoc.along_gap, 2),
                "offset_pt": round(assoc.offset, 2),
                "quality": round(assoc.quality, 4),
            }
            for assoc in associations
        ],
        "config": config.to_dict(),
    }
