"""Persistence, caching and reviewer decisions for vector wall suggestions.

Stage 4A. Suggestions are cached per drawing hash, page, sheet revision,
region and detector settings. Nothing is written to the bill, occurrences or
existing wall runs. Accepting a proposal creates a confirmed :class:`WallRun`
only; rejecting or editing proposals records decisions and history so
reanalysis preserves them.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import time

from django.db import transaction
from django.utils import timezone

from core.models import (
    Entity,
    EntityType,
    Sheet,
    WallRun,
    WallSuggestionDecision,
    WallSuggestionRun,
)
from core.services import measurements, wall_detection

# Wall suggestion geometry is read in PDF points; sheet dimensions are the
# same unrotated page box used by the rest of the app.
DETECTOR_VERSION = wall_detection.DETECTOR_VERSION


class SuggestionError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def suggestions_enabled() -> bool:
    return measurements.wall_measurements_enabled()


def require_suggestions() -> None:
    if not suggestions_enabled():
        raise measurements.FeatureDisabled("GRANDEE_ENABLE_WALL_MEASUREMENTS")


def _canonical_region(region) -> list[float]:
    if not region or len(region) != 4:
        return [0.0, 0.0, 1.0, 1.0]
    try:
        x0, y0, x1, y1 = [float(v) for v in region]
    except (TypeError, ValueError):
        raise SuggestionError("Region must be four normalised numbers [x0, y0, x1, y1].")
    for value in (x0, y0, x1, y1):
        if not math.isfinite(value) or value < 0.0 or value > 1.0:
            raise SuggestionError("Region coordinates must be normalised 0..1.")
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    if x1 - x0 < 0.002 or y1 - y0 < 0.002:
        raise SuggestionError("The selected region is too small.")
    return [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]


def _region_key(region: list[float]) -> str:
    return ",".join(f"{value:.4f}" for value in region)


def _read_drawing_bytes(sheet: Sheet) -> bytes:
    field = sheet.drawing.file
    with field.storage.open(field.name, "rb") as handle:
        return handle.read()


def _sheet_openings(sheet: Sheet) -> list[dict]:
    width = max(sheet.width_pt, 1.0)
    height = max(sheet.height_pt, 1.0)
    rows = []
    entities = (
        Entity.objects.filter(
            sheet=sheet,
            entity_type__category__in=[
                EntityType.Category.DOOR,
                EntityType.Category.WINDOW,
                EntityType.Category.OPENING,
            ],
        )
        .exclude(verification=Entity.Verification.REJECTED)
        .select_related("entity_type")
        .order_by("created_at", "id")
    )
    for entity in entities:
        bbox_pt = None
        if entity.bbox and len(entity.bbox) == 4:
            bx0, by0, bx1, by1 = [float(v) for v in entity.bbox]
            bbox_pt = [bx0 * width, by0 * height, bx1 * width, by1 * height]
        rows.append(
            {
                "id": str(entity.id),
                "category": entity.entity_type.category,
                "tag": entity.tag,
                "reference": entity.reference,
                "bbox": bbox_pt,
                "x": entity.x * width if entity.x is not None else None,
                "y": entity.y * height if entity.y is not None else None,
            }
        )
    return rows


def _confirmed_grid_axes(sheet: Sheet) -> list[dict]:
    try:
        from grids.models import GridAxis
    except Exception:
        return []
    width = max(sheet.width_pt, 1.0)
    height = max(sheet.height_pt, 1.0)
    axes = GridAxis.objects.filter(
        sheet=sheet,
        verification=GridAxis.Verification.CONFIRMED,
    ).exclude(source=GridAxis.Source.GENERATED)
    return [
        {
            "id": str(axis.id),
            "label": axis.display_label,
            "x0": axis.x0 * width,
            "y0": axis.y0 * height,
            "x1": axis.x1 * width,
            "y1": axis.y1 * height,
        }
        for axis in axes
    ]


def _load_grid_systems(sheet: Sheet):
    try:
        from grids.references import _live_systems

        return _live_systems(sheet)
    except Exception:
        return []


def _grid_reference_for_points(sheet: Sheet, points_pt, systems=None) -> dict:
    systems = systems if systems is not None else _load_grid_systems(sheet)
    base = {
        "grid_text": "",
        "full_text": "",
        "reference_source": "none",
        "status": "missing",
        "grid_system_id": None,
        "sheet_id": str(sheet.id),
        "sheet_reference": sheet.full_label,
        "page_number": sheet.page_number,
        "sheet_revision": sheet.revision,
    }
    if not systems or len(points_pt) < 2:
        return base
    try:
        from grids.detection.assignment import assign_polyline, describe
        from grids.references import _labels

        diagonal = math.hypot(max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0))
    except Exception:
        return base
    candidates = []
    for system, geometry in systems:
        try:
            assignment = assign_polyline(geometry, points_pt, diagonal)
            text = describe(assignment, _labels(geometry), geometry.generated)
        except Exception:
            continue
        generated = bool(getattr(geometry, "generated", False))
        rank = (bool(assignment.outside), generated, len(candidates))
        candidates.append((rank, system, geometry, text, generated))
    if not candidates:
        return base
    candidates.sort(key=lambda row: row[0])
    _rank, system, geometry, text, generated = candidates[0]
    return {
        **base,
        "grid_text": text,
        "full_text": " | ".join(
            part for part in (sheet.full_label, sheet.floor, text or "No grid reference") if part
        ),
        "reference_source": "generated" if generated else "original",
        "status": "assigned" if text else "missing",
        "grid_system_id": str(system.id),
    }


def _norm_bbox(points: list[list[float]]) -> list[float] | None:
    if not points:
        return None
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return [round(min(xs), 6), round(min(ys), 6), round(max(xs), 6), round(max(ys), 6)]


def _existing_wall_run_id(sheet: Sheet, candidate: dict, wall_runs: list[WallRun]) -> str | None:
    centerline = candidate.get("centerline") or []
    if len(centerline) < 2:
        return None
    start = centerline[0]
    end = centerline[-1]
    for run in wall_runs:
        points = run.points or []
        if len(points) < 2:
            continue
        a, b = points[0], points[-1]
        forward = math.hypot(start[0] - a[0], start[1] - a[1]) + math.hypot(end[0] - b[0], end[1] - b[1])
        reverse = math.hypot(start[0] - b[0], start[1] - b[1]) + math.hypot(end[0] - a[0], end[1] - a[1])
        if min(forward, reverse) <= 0.004:
            return str(run.id)
    return None


def _decision_map(sheet: Sheet, drawing_sha256: str) -> dict[str, WallSuggestionDecision]:
    decisions = WallSuggestionDecision.objects.filter(
        sheet=sheet, drawing_sha256=drawing_sha256
    ).select_related("wall_run")
    return {row.candidate_key: row for row in decisions}


def _decision_payload(decision: WallSuggestionDecision) -> dict:
    return {
        "id": str(decision.id),
        "candidate_key": decision.candidate_key,
        "decision": decision.decision,
        "wall_run_id": str(decision.wall_run_id) if decision.wall_run_id else None,
        "evidence": decision.evidence or {},
        "created_at": decision.created_at.isoformat() if decision.created_at else None,
    }


def _decorate_candidates(
    sheet: Sheet,
    run: WallSuggestionRun,
    candidates: list[dict],
    decisions: dict[str, WallSuggestionDecision],
    wall_runs: list[WallRun],
) -> list[dict]:
    systems = _load_grid_systems(sheet)
    width = max(sheet.width_pt, 1.0)
    height = max(sheet.height_pt, 1.0)
    decorated = []
    for candidate in candidates:
        key = candidate.get("candidate_id")
        if key in decisions:
            continue
        row = copy.deepcopy(candidate)
        centerline = row.get("centerline") or []
        points_pt = [(float(p[0]) * width, float(p[1]) * height) for p in centerline]
        grid_ref = _grid_reference_for_points(sheet, points_pt, systems=systems)
        row["grid_reference"] = grid_ref.get("grid_text", "")
        row["grid_reference_detail"] = grid_ref
        row["sheet_id"] = str(sheet.id)
        row["sheet_reference"] = sheet.full_label
        row["page_number"] = sheet.page_number
        row["sheet_revision"] = sheet.revision
        row["focus_box"] = _norm_bbox(centerline + list((row.get("faces") or {}).get("a", [])) + list((row.get("faces") or {}).get("b", [])))
        evidence = row.setdefault("evidence", {})
        openings = [dict(opening) for opening in evidence.get("openings", [])]
        # Attach grid references to the opening evidence when the occurrence exists.
        if openings:
            ids = [row_opening.get("occurrence_id") for row_opening in openings if row_opening.get("occurrence_id")]
            if ids:
                entity_map = {
                    str(entity.id): entity
                    for entity in Entity.objects.filter(id__in=ids).select_related("entity_type")
                }
                for opening_row in openings:
                    entity = entity_map.get(str(opening_row.get("occurrence_id")))
                    if entity is not None:
                        opening_row["reference"] = entity.reference
                        opening_row["category"] = entity.entity_type.category
                        opening_row["tag"] = entity.tag
                        opening_row["sheet_id"] = str(sheet.id)
                        opening_row["focus_box"] = entity.bbox or ([entity.x, entity.y, entity.x, entity.y] if entity.x is not None else None)
        evidence["openings"] = openings
        row["existing_wall_run_id"] = _existing_wall_run_id(sheet, row, wall_runs)
        row["physical_thickness_m"] = None
        decorated.append(row)
    return decorated


def run_payload(
    run: WallSuggestionRun,
    *,
    cached: bool = False,
) -> dict:
    require_suggestions()
    sheet = run.sheet
    decisions = _decision_map(sheet, run.drawing_sha256)
    wall_runs = list(
        WallRun.objects.filter(sheet=sheet).select_related("source_entity").order_by("created_at", "id")
    )
    result = run.result or {}
    candidates = _decorate_candidates(
        sheet, run, result.get("candidates", []), decisions, wall_runs
    )
    rejected_keys = [key for key, row in decisions.items() if row.decision == WallSuggestionDecision.Decision.REJECTED]
    accepted_keys = [key for key, row in decisions.items() if row.decision == WallSuggestionDecision.Decision.ACCEPTED]
    return {
        "run_id": str(run.id),
        "sheet_id": str(sheet.id),
        "sheet_reference": sheet.full_label,
        "page_number": sheet.page_number,
        "sheet_revision": run.sheet_revision,
        "drawing_sha256": run.drawing_sha256,
        "region": run.region,
        "settings": run.settings,
        "detector_version": run.detector_version,
        "cached": cached,
        "status": result.get("status", "no_candidates"),
        "warnings": result.get("warnings", []),
        "counts": result.get("counts", {}),
        "bands": result.get("bands", []),
        "candidates": candidates,
        "decisions": [_decision_payload(row) for row in decisions.values()],
        "accepted_keys": accepted_keys,
        "rejected_keys": rejected_keys,
        "rejected_lines": result.get("rejected_lines", []),
        "rejected_pairs": result.get("rejected_pairs", []),
        "timings_ms": result.get("timings_ms", {}),
        "region_pt": result.get("region_pt"),
        "note": result.get("note", ""),
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
        "history_depth": len(run.history or []),
        "undo_available": bool(run.history),
    }


@transaction.atomic
def suggest_walls(
    sheet: Sheet,
    *,
    region=None,
    settings: dict | None = None,
    refresh: bool = False,
) -> tuple[WallSuggestionRun, dict]:
    require_suggestions()
    normalized_region = _canonical_region(region)
    cfg = wall_detection.resolve_settings(settings)
    cfg_key = wall_detection.settings_key(cfg)
    drawing = sheet.drawing
    drawing_sha = drawing.sha256 or ""
    if not drawing_sha:
        drawing_sha = hashlib.sha256(_read_drawing_bytes(sheet)).hexdigest()
    region_key = _region_key(normalized_region)
    existing = WallSuggestionRun.objects.filter(
        sheet=sheet,
        drawing_sha256=drawing_sha,
        page_number=sheet.page_number,
        sheet_revision=sheet.revision,
        region_key=region_key,
        settings_key=cfg_key,
    ).first()
    if existing is not None and not refresh:
        return existing, run_payload(existing, cached=True)

    from benchmarks.detectors.vector_geometry import extract_page_vector

    pdf_bytes = _read_drawing_bytes(sheet)
    extraction_start = time.perf_counter()
    vector_data = extract_page_vector(
        pdf_bytes,
        sheet.page_number,
        cache_key=drawing_sha or None,
        use_cache=True,
    )
    extraction_ms = (time.perf_counter() - extraction_start) * 1000.0
    detection_start = time.perf_counter()
    result = wall_detection.detect_wall_candidates(
        vector_data,
        frame=vector_data.frame,
        region=normalized_region,
        settings=cfg,
        openings=_sheet_openings(sheet),
        grid_axes=_confirmed_grid_axes(sheet),
    )
    detection_ms = (time.perf_counter() - detection_start) * 1000.0
    result["timings_ms"] = {
        "extraction_ms": round(extraction_ms, 2),
        "detection_ms": round(detection_ms, 2),
        "total_ms": round(extraction_ms + detection_ms, 2),
        "path": "pdfminer",
    }
    if existing is None:
        run = WallSuggestionRun.objects.create(
            sheet=sheet,
            drawing_sha256=drawing_sha,
            page_number=sheet.page_number,
            sheet_revision=sheet.revision,
            region=normalized_region,
            region_key=region_key,
            settings=cfg,
            settings_key=cfg_key,
            detector_version=cfg["version"],
            result=result,
            history=[],
        )
    else:
        existing.result = result
        existing.history = []
        existing.settings = cfg
        existing.detector_version = cfg["version"]
        existing.save(update_fields=["result", "history", "settings", "detector_version", "updated_at"])
        run = existing
    return run, run_payload(run, cached=False)


def _candidate_index(run: WallSuggestionRun, candidate_id: str) -> int:
    candidates = (run.result or {}).get("candidates", [])
    for index, candidate in enumerate(candidates):
        if candidate.get("candidate_id") == candidate_id:
            return index
    raise SuggestionError("Wall proposal not found. Run Suggest walls again.", status=404)


def _decision_for(run: WallSuggestionRun, candidate_id: str) -> WallSuggestionDecision | None:
    return WallSuggestionDecision.objects.filter(
        sheet=run.sheet, drawing_sha256=run.drawing_sha256, candidate_key=candidate_id
    ).first()


def _push_history(run: WallSuggestionRun) -> None:
    history = list(run.history or [])
    history.append(copy.deepcopy((run.result or {}).get("candidates", [])))
    run.history = history[-50:]


def _frame_and_region(sheet: Sheet, run: WallSuggestionRun):
    from grids.detection.primitives import PageFrame

    frame = PageFrame(0.0, 0.0, max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0))
    region = run.region or [0.0, 0.0, 1.0, 1.0]
    region_pt = (
        frame.x + region[0] * frame.width,
        frame.y + region[1] * frame.height,
        frame.x + region[2] * frame.width,
        frame.y + region[3] * frame.height,
    )
    return frame, region_pt


@transaction.atomic
def accept_candidate(
    run: WallSuggestionRun,
    candidate_id: str,
    *,
    label: str = "",
    length_m=None,
    height_m=None,
    thickness_m=None,
    confirmed_by: str = "",
) -> dict:
    require_suggestions()
    index = _candidate_index(run, candidate_id)
    decision = _decision_for(run, candidate_id)
    if decision is not None:
        if decision.decision == WallSuggestionDecision.Decision.ACCEPTED:
            raise SuggestionError("This wall proposal was already accepted.", status=409)
        raise SuggestionError("This wall proposal was rejected. Undo or reanalyse before accepting it.", status=409)
    candidates = (run.result or {}).get("candidates", [])
    candidate = candidates[index]
    existing_id = _existing_wall_run_id(run.sheet, candidate, list(WallRun.objects.filter(sheet=run.sheet)))
    if existing_id:
        raise SuggestionError("An existing wall run already covers this geometry.", status=409)
    sheet = run.sheet
    frame, _region_pt = _frame_and_region(sheet, run)
    systems = _load_grid_systems(sheet)
    points_pt = [
        (float(p[0]) * max(sheet.width_pt, 1.0), float(p[1]) * max(sheet.height_pt, 1.0))
        for p in candidate.get("centerline", [])
    ]
    grid_ref = _grid_reference_for_points(sheet, points_pt, systems=systems)
    evidence = {
        "sheet_id": str(sheet.id),
        "drawing_id": str(sheet.drawing_id),
        "drawing_sha256": sheet.drawing.sha256,
        "page_number": sheet.page_number,
        "sheet_revision": sheet.revision,
        "source": "vector_wall_suggestion",
        "suggestion_run_id": str(run.id),
        "candidate_id": candidate_id,
        "proposal_evidence": candidate.get("evidence", {}),
        "proposal_score": candidate.get("score"),
        "proposal_ambiguous": candidate.get("ambiguous"),
        "proposal_ambiguous_reasons": candidate.get("ambiguous_reasons", []),
        "faces": candidate.get("faces", {}),
        "separation_pt": candidate.get("separation_pt"),
        "physical_thickness_m": None,
        "manual_edits": int(candidate.get("manual_edits", 0)),
        "points": candidate.get("centerline", []),
        "bbox": _norm_bbox(candidate.get("centerline", [])),
        "grid_reference": {
            "grid_text": grid_ref.get("grid_text", ""),
            "full_text": grid_ref.get("full_text", ""),
            "reference_source": grid_ref.get("reference_source", "none"),
            "status": grid_ref.get("status", "missing"),
            "grid_system_id": grid_ref.get("grid_system_id"),
            "sheet_reference": grid_ref.get("sheet_reference", sheet.full_label),
        },
        "detector_version": run.detector_version,
    }
    wall_run = measurements.create_wall_run_from_points(
        sheet,
        candidate.get("centerline", []),
        label=label or f"Wall {candidate_id[-4:]}",
        length_m=length_m,
        height_m=height_m,
        thickness_m=thickness_m,
        confirmed=True,
        confirmed_by=confirmed_by,
        location_evidence=evidence,
        metadata={
            "origin": "vector_wall_suggestion",
            "suggestion_run_id": str(run.id),
            "candidate_id": candidate_id,
            "manual_edits": int(candidate.get("manual_edits", 0)),
            "accepted_at": timezone.now().isoformat(),
        },
    )
    decision = WallSuggestionDecision.objects.create(
        sheet=sheet,
        drawing_sha256=run.drawing_sha256,
        candidate_key=candidate_id,
        decision=WallSuggestionDecision.Decision.ACCEPTED,
        wall_run=wall_run,
        evidence={
            "candidate": candidate,
            "grid_reference": evidence["grid_reference"],
            "manual_edits": int(candidate.get("manual_edits", 0)),
            "accepted_by": (confirmed_by or "").strip()[:120],
        },
    )
    return {
        "wall_run": measurements.wall_run_payload(wall_run),
        "decision": _decision_payload(decision),
        "breakdown": measurements.wall_breakdown(wall_run),
    }


@transaction.atomic
def reject_candidate(run: WallSuggestionRun, candidate_id: str, *, reason: str = "") -> dict:
    require_suggestions()
    index = _candidate_index(run, candidate_id)
    decision = _decision_for(run, candidate_id)
    if decision is not None:
        if decision.decision == WallSuggestionDecision.Decision.REJECTED:
            return {"decision": _decision_payload(decision)}
        raise SuggestionError("This wall proposal was already accepted.", status=409)
    candidate = (run.result or {}).get("candidates", [])[index]
    decision = WallSuggestionDecision.objects.create(
        sheet=run.sheet,
        drawing_sha256=run.drawing_sha256,
        candidate_key=candidate_id,
        decision=WallSuggestionDecision.Decision.REJECTED,
        evidence={"candidate": candidate, "reason": (reason or "").strip()[:300]},
    )
    return {"decision": _decision_payload(decision)}


@transaction.atomic
def edit_candidate(
    run: WallSuggestionRun,
    candidate_id: str,
    operation: str,
    params: dict | None = None,
) -> dict:
    require_suggestions()
    params = params or {}
    index = _candidate_index(run, candidate_id)
    decision = _decision_for(run, candidate_id)
    if decision is not None:
        raise SuggestionError("This wall proposal has already been decided.", status=409)
    candidates = copy.deepcopy((run.result or {}).get("candidates", []))
    candidate = candidates[index]
    sheet = run.sheet
    frame, region_pt = _frame_and_region(sheet, run)
    cfg = wall_detection.resolve_settings(run.settings)
    try:
        if operation == "trim":
            updated = wall_detection.trim_candidate(candidate, frame, region_pt, cfg, params)
            candidates[index] = updated
        elif operation == "extend":
            updated = wall_detection.extend_candidate(candidate, frame, region_pt, cfg, params)
            candidates[index] = updated
        elif operation == "split":
            parts = wall_detection.split_candidate(candidate, frame, region_pt, cfg, params)
            candidates[index : index + 1] = parts
        elif operation == "merge":
            other_id = params.get("other_candidate_id")
            if not other_id:
                raise wall_detection.ProposalEditError("Merge needs other_candidate_id.")
            other_index = next(
                (i for i, row in enumerate(candidates) if row.get("candidate_id") == other_id),
                None,
            )
            if other_index is None or other_index == index:
                raise wall_detection.ProposalEditError("The other candidate was not found.")
            other_decision = _decision_for(run, other_id)
            if other_decision is not None:
                raise wall_detection.ProposalEditError("The other candidate has already been decided.")
            merged = wall_detection.merge_candidates(candidate, candidates[other_index], frame, region_pt, cfg)
            for remove_index in sorted((index, other_index), reverse=True):
                candidates.pop(remove_index)
            candidates.append(merged)
        else:
            raise wall_detection.ProposalEditError("Unknown edit operation.")
    except wall_detection.ProposalEditError as exc:
        raise SuggestionError(str(exc), status=400)
    _push_history(run)
    result = dict(run.result or {})
    result["candidates"] = candidates
    result["counts"] = {
        **(result.get("counts") or {}),
        "candidates": len(candidates),
        "ambiguous_candidates": sum(1 for row in candidates if row.get("ambiguous")),
    }
    run.result = result
    run.save(update_fields=["result", "history", "updated_at"])
    return run_payload(run)


@transaction.atomic
def undo_last_edit(run: WallSuggestionRun) -> dict:
    require_suggestions()
    history = list(run.history or [])
    if not history:
        raise SuggestionError("There is no wall proposal edit to undo.", status=409)
    previous = history.pop()
    result = dict(run.result or {})
    result["candidates"] = previous
    result["counts"] = {
        **(result.get("counts") or {}),
        "candidates": len(previous),
        "ambiguous_candidates": sum(1 for row in previous if row.get("ambiguous")),
    }
    run.result = result
    run.history = history
    run.save(update_fields=["result", "history", "updated_at"])
    return run_payload(run)
