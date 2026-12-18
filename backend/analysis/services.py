"""Analysis run orchestration (see docs/day-3-integration.md).

A run analyses selected sheets of a project with the ensemble detector, turns
each surviving candidate into an :class:`AnalysisChange`, auto-applies `new`
changes on a sheet's first run, and stops at ``awaiting_review`` on re-runs.
Execution is cooperative and synchronous: ``advance_run`` processes sheets
within a time budget (at least one sheet) and returns the updated run.
"""
from __future__ import annotations

import dataclasses
import json
import math
import re
import time
import uuid
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from benchmarks import detector_service
from benchmarks.detectors.context import RegionContext, frame_for
from benchmarks.detectors.detector_g import EnsembleDetector
from benchmarks.detectors.registry import detector_catalog, get_detector
from benchmarks.detectors.runner import contexts_for_detector, run_detector_on_contexts
from core.models import Entity, EntityType, Sheet
from core.services import entities as entity_service
from core.services import history

from . import matching
from .models import AnalysisChange, AnalysisRegion, AnalysisRun

CATEGORIES = ("door", "window")
DEFAULT_DETECTORS = ["A", "B", "C", "D"]
DEFAULT_MIN_SCORE = 0.5
DEFAULT_AUTO_APPLY = False
DEFAULT_GENERATE_BOQ = False
DEFAULT_BUDGET_S = 4.0
MAX_BUDGET_S = 20.0
# Time one options call may spend finding plan regions on pages it has not seen.
OPTIONS_REGION_BUDGET_S = 5.0
ACTIONABLE_KINDS = (
    AnalysisChange.Kind.NEW,
    AnalysisChange.Kind.MISSING,
    AnalysisChange.Kind.CLASS_CHANGE,
)
TYPE_CODES = {"door": "D", "window": "W", "opening": "OP"}
ALLOWED_DETECTORS = ("A", "B", "C", "D", "E", "F", "G")
TAG_RE = re.compile(r"^[DW]\d+[A-Z]?$")


class AnalysisError(Exception):
    """A user-facing analysis error (reported as HTTP 400/404/409)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _parse_uuid(value, label: str = "id") -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise AnalysisError(f"Unknown {label}: {value}.")


def _check_bool(raw: dict, key: str, default: bool) -> bool:
    if key not in raw or raw[key] is None:
        return default
    value = raw[key]
    if not isinstance(value, bool):
        raise AnalysisError(f"{key} must be true or false.")
    return value


def _check_region_bbox(raw) -> list[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise AnalysisError("A region needs four normalised coordinates [x0, y0, x1, y1].")
    values = []
    for value in raw:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AnalysisError("Region coordinates must be numbers.")
        number = float(value)
        if not math.isfinite(number):
            raise AnalysisError("Region coordinates must be finite numbers.")
        values.append(number)
    x0, y0, x1, y1 = values
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise AnalysisError(
            "A region needs 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1 (normalised page coordinates)."
        )
    return [round(value, 6) for value in values]


def _parse_int_list(raw, label: str) -> list[str]:
    if not isinstance(raw, list):
        raise AnalysisError(f"{label} must be a list of change ids.")
    cleaned: list[str] = []
    for value in raw:
        parsed = _parse_uuid(value, "change id")
        if parsed not in cleaned:
            cleaned.append(parsed)
    return cleaned


def _ai_availability() -> tuple[bool, str]:
    detector = get_detector("F")
    if detector is None:
        return False, "Detector F is not registered."
    try:
        available, reason = detector.available()
    except Exception as exc:  # never fail a run because availability check broke
        return False, f"{type(exc).__name__}: {exc}"
    return bool(available), str(reason or "")


def _effective_detectors(config: dict) -> tuple[list[str], bool, str]:
    """Local detectors plus F only when AI assistance is requested and available."""
    requested_ai = bool(config.get("ai_assisted"))
    available, reason = _ai_availability()
    keys = [str(key).upper() for key in (config.get("detectors") or DEFAULT_DETECTORS)]
    keys = [key for key in keys if key != "F" and key != "G"]
    if requested_ai and available:
        keys.append("F")
    if not keys:
        keys = list(DEFAULT_DETECTORS)
    return keys, available, reason


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def normalize_config(project, raw) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise AnalysisError("The run configuration must be an object.")

    # Sheets -----------------------------------------------------------------
    sheet_values = raw.get("sheet_ids")
    if sheet_values is None:
        raise AnalysisError("Select at least one sheet to analyse.")
    if not isinstance(sheet_values, list):
        raise AnalysisError("sheet_ids must be a list of sheet ids.")
    if not sheet_values:
        raise AnalysisError("Select at least one sheet to analyse.")
    sheet_ids: list[str] = []
    sheet_revisions = {}
    for value in sheet_values:
        sheet_id = _parse_uuid(value, "sheet id")
        sheet = Sheet.objects.select_related("drawing").filter(id=sheet_id).first()
        if sheet is None:
            raise AnalysisError(f"Unknown sheet: {value}.")
        if sheet.drawing.project_id != project.id:
            raise AnalysisError("A selected sheet does not belong to this project.")
        if sheet_id not in sheet_ids:
            sheet_ids.append(sheet_id)
            sheet_revisions[sheet_id] = sheet.revision

    # Categories -------------------------------------------------------------
    raw_categories = raw.get("categories", list(CATEGORIES))
    if raw_categories is None:
        raw_categories = list(CATEGORIES)
    if not isinstance(raw_categories, list):
        raise AnalysisError("Categories must be a list containing door and/or window.")
    categories: list[str] = []
    for value in raw_categories:
        category = str(value).strip().lower() if isinstance(value, str) else ""
        if category not in CATEGORIES:
            raise AnalysisError("Categories must be door and/or window.")
        if category not in categories:
            categories.append(category)
    if not categories:
        raise AnalysisError("Select at least one category (door or window).")

    # Detectors --------------------------------------------------------------
    raw_detectors = raw.get("detectors")
    if raw_detectors is None:
        detectors = list(DEFAULT_DETECTORS)
    else:
        if not isinstance(raw_detectors, list):
            raise AnalysisError("Detectors must be a list of detector keys.")
        detectors = []
        for value in raw_detectors:
            key = str(value).strip().upper() if isinstance(value, str) else ""
            if key not in ALLOWED_DETECTORS:
                raise AnalysisError(f"Unknown detector: {value}.")
            if key == "G":
                # The ensemble is always run; listing it explicitly is harmless.
                continue
            if key not in detectors:
                detectors.append(key)
        if not detectors:
            raise AnalysisError("Select at least one detector.")

    ai_assisted = _check_bool(raw, "ai_assisted", False)
    if "F" in detectors and not ai_assisted:
        raise AnalysisError("Detector F requires AI assistance to be enabled.")

    # Regions ----------------------------------------------------------------
    raw_regions = raw.get("regions", {})
    if raw_regions is None:
        raw_regions = {}
    if not isinstance(raw_regions, dict):
        raise AnalysisError("regions must map sheet ids to lists of [x0, y0, x1, y1] boxes.")
    regions: dict[str, list[list[float]]] = {}
    for key, boxes in raw_regions.items():
        sheet_id = _parse_uuid(key, "sheet id")
        if sheet_id not in sheet_ids:
            raise AnalysisError("Regions were given for a sheet that is not selected.")
        if boxes is None:
            continue
        if not isinstance(boxes, list):
            raise AnalysisError("Regions for a sheet must be a list of [x0, y0, x1, y1] boxes.")
        cleaned = [_check_region_bbox(box) for box in boxes]
        if not cleaned:
            raise AnalysisError("Select at least one plan region for each sheet with explicit regions.")
        regions[sheet_id] = cleaned

    # Score ------------------------------------------------------------------
    raw_min = raw.get("min_score", DEFAULT_MIN_SCORE)
    if raw_min is None:
        raw_min = DEFAULT_MIN_SCORE
    if isinstance(raw_min, bool) or not isinstance(raw_min, (int, float)):
        raise AnalysisError("min_score must be a number between 0 and 1.")
    min_score = float(raw_min)
    if not math.isfinite(min_score) or not 0.0 <= min_score <= 1.0:
        raise AnalysisError("min_score must be a number between 0 and 1.")

    auto_apply = _check_bool(raw, "auto_apply", DEFAULT_AUTO_APPLY)
    generate_boq = _check_bool(raw, "generate_boq", DEFAULT_GENERATE_BOQ)

    return {
        "sheet_ids": sheet_ids,
        "regions": regions,
        "sheet_revisions": sheet_revisions,
        "categories": categories,
        "detectors": detectors,
        "min_score": round(min_score, 6),
        "ai_assisted": ai_assisted,
        "auto_apply": auto_apply,
        "generate_boq": generate_boq,
    }


def start_run(project, raw_config) -> AnalysisRun:
    config = normalize_config(project, raw_config)
    available, reason = _ai_availability()
    previous = project.analysis_runs.order_by("-created_at").first()
    progress = {
        "sheets_total": len(config["sheet_ids"]),
        "sheets_done": 0,
        "current_sheet_id": None,
        "sheets": {
            sheet_id: {
                "status": "queued",
                "candidates": 0,
                "duration_s": 0.0,
                "error": "",
                "regions": 0,
            }
            for sheet_id in config["sheet_ids"]
        },
    }
    summary = {
        "by_kind": {},
        "by_category": {},
        "status_counts": {},
        "ai": {
            "requested": bool(config["ai_assisted"]),
            "available": available,
            "reason": "" if available else reason,
            "calls": 0,
            "cost_usd": 0.0,
        },
        "timings": {
            "started_at": None,
            "total_s": 0.0,
            "detection_s": 0.0,
            "apply_s": 0.0,
            "bill_s": 0.0,
        },
        "auto_applied": 0,
    }
    return AnalysisRun.objects.create(
        project=project,
        status=AnalysisRun.Status.QUEUED,
        config=config,
        progress=progress,
        summary=summary,
        previous_run=previous,
    )


# ---------------------------------------------------------------------------
# Contexts and detection
# ---------------------------------------------------------------------------
def contexts_for_sheet(sheet: Sheet):
    """Seam for tests: the detector service's eligible regions for a sheet."""
    return detector_service.contexts_for_sheet(sheet)


def regions_ready(sheet: Sheet) -> bool:
    """Seam for tests: are the sheet's regions known without inspecting its page?"""
    return detector_service.page_regions_ready(sheet)


_MANIFEST_CACHE: dict[str, tuple[float, set[str]]] = {}


def _manifest_sha256s() -> set[str]:
    path = Path(settings.BASE_DIR).resolve().parent / "private" / "analysis" / "dataset_manifest.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return set()
    cached = _MANIFEST_CACHE.get(str(path))
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        shas = {
            str(document.get("sha256") or "")
            for document in manifest.get("documents", [])
            if document.get("sha256")
        }
    except (OSError, json.JSONDecodeError):
        shas = set()
    _MANIFEST_CACHE[str(path)] = (mtime, shas)
    return shas


def _region_source(sheet: Sheet) -> str:
    sha = sheet.drawing.sha256 or ""
    return "manifest" if sha and sha in _manifest_sha256s() else "detected"


def _template_context(sheet: Sheet) -> RegionContext:
    drawing = sheet.drawing
    try:
        path = Path(drawing.file.path)
    except (ValueError, NotImplementedError) as exc:
        raise AnalysisError("The drawing file is unavailable.") from exc
    if not path.exists():
        raise AnalysisError("The stored drawing file is missing.")
    width = sheet.width_pt or 0.0
    height = sheet.height_pt or 0.0
    return RegionContext(
        document_filename=drawing.original_filename,
        document_sha256=drawing.sha256,
        drawing_id=str(drawing.id),
        page_number=sheet.page_number,
        width_pt=width,
        height_pt=height,
        frame=frame_for(width, height),
        region_id=f"{drawing.original_filename}#p{sheet.page_number}#user0",
        bbox_norm=[0.0, 0.0, 1.0, 1.0],
        page_format="vector",
        drawing_types=["floor_plan"],
        pdf_path=str(path),
        metadata={"project": drawing.project.name},
    )


def resolve_sheet_contexts(sheet: Sheet, user_regions: list[list[float]] | None = None) -> tuple[list[RegionContext], str]:
    """Eligible contexts for a sheet, restricted to user boxes when given."""
    base: list[RegionContext] = []
    try:
        base = list(contexts_for_sheet(sheet) or [])
    except detector_service.DetectorServiceError:
        if not user_regions:
            raise
    except AnalysisError:
        raise
    if not user_regions:
        if not base:
            raise AnalysisError("No eligible detection region was found on this sheet.")
        return base, _region_source(sheet)
    template = base[0] if base else _template_context(sheet)
    contexts = [
        dataclasses.replace(
            template,
            region_id=f"{template.document_filename}#p{sheet.page_number}#user{index + 1}",
            bbox_norm=[float(value) for value in bbox],
        )
        for index, bbox in enumerate(user_regions)
    ]
    return contexts, AnalysisRegion.Source.USER


def _merge_ensemble(contexts: list[RegionContext], detector_outputs: list[dict]) -> list[dict]:
    """Merge per-detector candidates through EnsembleDetector, per region."""
    if not detector_outputs:
        return []
    ensemble = EnsembleDetector()
    merged: list[dict] = []
    for context in contexts:
        source_outputs = []
        for output in detector_outputs:
            region_candidates = (output.get("by_region") or {}).get(context.region_id, [])
            source_outputs.append(
                {
                    "detector_key": output["detector_key"],
                    "algorithm_version": output.get("algorithm_version", ""),
                    "candidates": region_candidates,
                }
            )
        result = ensemble.merge(source_outputs, region=context, options={})
        merged.extend(candidate.to_dict() for candidate in result.candidates)
    return merged


def _run_custom_pipeline(
    contexts: list[RegionContext], keys: list[str], options: dict
) -> dict:
    started = time.perf_counter()
    detector_outputs: list[dict] = []
    ai_calls = 0
    ai_cost = 0.0
    duration = 0.0
    for key in keys:
        detector = get_detector(key)
        if detector is None or key == "G":
            continue
        available, _reason = detector.available()
        if not available:
            continue
        detector_contexts = contexts_for_detector(key, contexts, options)
        if not detector_contexts:
            continue
        result = run_detector_on_contexts(detector, detector_contexts, options)
        duration += float(result.get("duration_s") or 0.0)
        ai = result.get("ai") or {}
        ai_calls += int(ai.get("ai_calls", 0) or 0)
        ai_cost += float(ai.get("ai_cost_usd", 0.0) or 0.0)
        by_region: dict[str, list[dict]] = {}
        for entry in result.get("per_region") or []:
            region_id = (entry.get("region") or {}).get("region_id")
            by_region[region_id] = entry.get("candidates") or []
        detector_outputs.append(
            {
                "detector_key": key,
                "algorithm_version": result.get("algorithm_version", ""),
                "by_region": by_region,
            }
        )
    merge_started = time.perf_counter()
    candidates = _merge_ensemble(contexts, detector_outputs)
    duration += time.perf_counter() - merge_started
    return {
        "candidates": candidates,
        "ai_calls": ai_calls,
        "ai_cost_usd": round(ai_cost, 6),
        "duration_s": round(duration, 4),
    }


def detect_candidates_for_sheet(
    sheet: Sheet,
    detector_keys: list[str],
    contexts: list[RegionContext],
    *,
    use_service: bool = False,
    options: dict | None = None,
) -> dict:
    """Run detectors and return ensemble candidates plus AI/timing metadata.

    Default plan regions reuse ``benchmarks.detector_service.run_sheet_detectors``
    with the ensemble; user regions (or a single detector) run the same
    low-level runner and merge through :class:`EnsembleDetector`.
    """
    options = dict(options or {})
    keys = [
        str(key).strip().upper()
        for key in detector_keys
        if str(key).strip() and str(key).strip().upper() != "G"
    ]
    if not keys:
        raise AnalysisError("Select at least one detector.")
    started = time.perf_counter()
    if use_service and len(keys) >= 2:
        runs = detector_service.run_sheet_detectors(
            sheet, keys, options=options, include_ensemble=True
        )
        ensemble_run = next((row for row in runs if row.get("detector_key") == "G"), None)
        if ensemble_run is not None:
            metadata = ensemble_run.get("metadata") or {}
            return {
                "candidates": ensemble_run.get("candidates") or [],
                "ai_calls": int(metadata.get("ai_calls", 0) or 0),
                "ai_cost_usd": float(metadata.get("ai_cost_usd", 0.0) or 0.0),
                "duration_s": float(ensemble_run.get("duration_s") or 0.0)
                or round(time.perf_counter() - started, 4),
            }
        # Fewer than two detectors produced output: merge whatever succeeded.
        detector_outputs: list[dict] = []
        ai_calls = 0
        ai_cost = 0.0
        for row in runs:
            if row.get("detector_key") in ("G", None):
                continue
            metadata = row.get("metadata") or {}
            ai_calls += int(metadata.get("ai_calls", 0) or 0)
            ai_cost += float(metadata.get("ai_cost_usd", 0.0) or 0.0)
            by_region: dict[str, list[dict]] = {}
            for candidate in row.get("candidates") or []:
                region_id = ((candidate.get("source_region") or {}).get("id")) or ""
                if not region_id and contexts:
                    region_id = contexts[0].region_id
                by_region.setdefault(region_id, []).append(candidate)
            detector_outputs.append(
                {
                    "detector_key": row.get("detector_key"),
                    "algorithm_version": row.get("algorithm_version", ""),
                    "by_region": by_region,
                }
            )
        candidates = _merge_ensemble(contexts, detector_outputs)
        return {
            "candidates": candidates,
            "ai_calls": ai_calls,
            "ai_cost_usd": round(ai_cost, 6),
            "duration_s": round(time.perf_counter() - started, 4),
        }
    return _run_custom_pipeline(contexts, keys, options)


# ---------------------------------------------------------------------------
# Evidence and entity helpers
# ---------------------------------------------------------------------------
def _constituents(evidence: dict) -> list[dict]:
    rows = []
    for item in evidence.get("constituents") or []:
        if not isinstance(item, dict):
            continue
        row = {
            key: item.get(key)
            for key in ("candidate_id", "detector_key", "detection_method", "raw_score", "subtype")
            if key in item
        }
        rows.append(row)
    return rows


def build_evidence(candidate: dict, run: AnalysisRun) -> dict:
    evidence = candidate.get("supporting_evidence") or {}
    if not isinstance(evidence, dict):
        evidence = {}
    return {
        "detector": candidate.get("detector_key", ""),
        "method": candidate.get("detection_method", ""),
        "raw_score": float(candidate.get("raw_score", 0.0) or 0.0),
        "algorithm_version": candidate.get("algorithm_version", ""),
        "subtype": candidate.get("proposed_subtype", ""),
        "constituents": _constituents(evidence),
        "supporting_primitive_count": len(candidate.get("supporting_primitives") or []),
        "associated_text": candidate.get("associated_text") or [],
        "class_conflict": matching.has_class_conflict(candidate),
        "run_id": str(run.id),
        "candidate_id": str(candidate.get("candidate_id") or ""),
    }


def _entity_type_for(category: str) -> EntityType:
    code = TYPE_CODES.get(category, "OP")
    entity_type = EntityType.objects.filter(code=code).first()
    if entity_type is None:
        entity_type = EntityType.objects.filter(category=category, is_system=True).order_by("code").first()
    if entity_type is None:
        entity_type = EntityType.objects.filter(category=category).order_by("code").first()
    if entity_type is None:
        raise AnalysisError(f"No classification exists for category {category}.", 409)
    return entity_type


def _clamp_confidence(score) -> float:
    try:
        value = float(score)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(value):
        return 0.0
    return min(1.0, max(0.0, value))


def _change_candidate_fields(change: AnalysisChange) -> dict:
    candidate = change.candidate or {}
    bbox = matching.clean_bbox(change.bbox)
    if bbox is None:
        centre = candidate.get("centre")
        if isinstance(centre, (list, tuple)) and len(centre) == 2:
            cx, cy = float(centre[0]), float(centre[1])
            bbox = matching.default_point_box(cx, cy)
    return {
        "candidate": candidate,
        "bbox": bbox,
        "detection_key": str(candidate.get("candidate_id") or "").strip()[:64],
        "category": change.category,
        "subtype": change.subtype,
        "score": float(change.score or 0.0),
        "opening_reason": change.reason if change.category == "opening" else "",
    }


def _refresh_entity_evidence(entity: Entity, change: AnalysisChange, run: AnalysisRun) -> bool:
    """Record re-analysis evidence without mutating the original detection evidence.

    ``entity.evidence`` stays as the immutable original record. The latest
    re-analysis evidence (with its own candidate/run version) goes to
    ``entity.latest_evidence``; a conflict resolution tied to an older
    evidence version therefore no longer applies and the conflict reopens.
    """
    candidate = change.candidate or {}
    evidence = build_evidence(candidate, run)
    old_evidence = entity.evidence or {}
    if isinstance(old_evidence, dict) and old_evidence.get("merged"):
        evidence["merged"] = old_evidence["merged"]
    detection_key = str(candidate.get("candidate_id") or "").strip()[:64]
    if entity.latest_evidence == evidence and entity.detection_key == detection_key:
        return False
    before = history.entity_snapshot(entity)
    entity.latest_evidence = evidence
    entity.detection_key = detection_key
    entity.save(update_fields=["latest_evidence", "detection_key", "updated_at"])
    history.record(
        run.project,
        "entity.update",
        entity_before=before,
        entity_after=history.entity_snapshot(entity),
    )
    return True


def _sheet_opening_entities(sheet: Sheet) -> list[Entity]:
    return list(
        Entity.objects.select_related("entity_type", "sheet__drawing__project")
        .filter(sheet=sheet, entity_type__category__in=matching.OPENING_CATEGORIES)
        .order_by("created_at", "id")
    )


def _create_entity_from_change(change: AnalysisChange, run: AnalysisRun) -> Entity:
    fields = _change_candidate_fields(change)
    bbox = fields["bbox"]
    if bbox is None:
        raise AnalysisError("The change has no valid symbol boundary.", 409)
    candidate = fields["candidate"]
    x, y = matching.bbox_centre(bbox)
    entity_type = _entity_type_for(change.category)
    tag = matching.extract_tag(candidate, candidate.get("entity_category")) or matching.extract_tag(
        candidate, change.category
    )
    entity = entity_service.create_entity(
        change.sheet,
        entity_type,
        x=x,
        y=y,
        bbox=bbox,
        source=Entity.Source.DETECTED,
        verification=Entity.Verification.UNVERIFIED,
        confidence=_clamp_confidence(change.score),
        tag=tag,
        subtype=change.subtype,
        evidence=build_evidence(candidate, run),
        detection_key=fields["detection_key"],
        analysis_run_id=run.id,
    )
    return entity


def _is_user_reclassified(entity: Entity) -> bool:
    """True when the occurrence's class was changed by a user after detection.

    ``core``/``takeoff`` do not stamp a marker on reclassification, so the
    original category is read from the applied `new` change that created the
    occurrence, plus any explicit evidence marker another feature may set.
    """
    evidence = entity.evidence or {}
    if isinstance(evidence, dict):
        for key in ("user_reclassified", "reclassified", "reclassified_by_user", "reclassified_at"):
            if evidence.get(key):
                return True
    origin = (
        AnalysisChange.objects.filter(
            entity=entity,
            kind=AnalysisChange.Kind.NEW,
            status=AnalysisChange.Status.APPLIED,
        )
        .order_by("-decided_at", "-created_at")
        .first()
    )
    if origin is not None and origin.category:
        if origin.category != entity.entity_type.category:
            return True
        try:
            expected_type = _entity_type_for(origin.category)
        except AnalysisError:
            expected_type = None
        if expected_type is not None and entity.entity_type_id != expected_type.id:
            # The occurrence's class was changed within the same category.
            return True
    return False


def _after_entity_change(entity: Entity, changed_fields: set[str]) -> list[str]:
    """Notify the takeoff regrouping hook; never fail an analysis apply on it."""
    try:
        from core.services.takeoff import after_entity_change
    except ImportError:
        return []
    try:
        result = after_entity_change(entity, changed_fields)
    except Exception:
        return []
    return [str(value) for value in (result or {}).get("affected_item_ids") or []]


# ---------------------------------------------------------------------------
# Sheet processing
# ---------------------------------------------------------------------------
def _process_sheet(run: AnalysisRun, sheet: Sheet, detector_keys: list[str]) -> dict:
    config = run.config or {}
    revisions = config.get("sheet_revisions") or {}
    if revisions.get(str(sheet.id), sheet.revision) != sheet.revision:
        raise AnalysisError("The sheet revision changed. Start a new analysis.")
    user_regions = (config.get("regions") or {}).get(str(sheet.id)) or []
    contexts, region_source = resolve_sheet_contexts(sheet, user_regions)
    if not contexts:
        raise AnalysisError("No eligible detection region was found on this sheet.")

    # Replace any regions left by an interrupted attempt at this sheet.
    AnalysisRegion.objects.filter(run=run, sheet=sheet).delete()
    region_ids = {}
    for context in contexts:
        region = AnalysisRegion.objects.create(
            run=run,
            sheet=sheet,
            bbox=[float(value) for value in context.bbox_norm],
            source=region_source,
            status=AnalysisRegion.Status.UNREVIEWED,
        )

        region_ids[context.region_id] = str(region.id)

    detection_started = time.perf_counter()
    detection = detect_candidates_for_sheet(
        sheet,
        detector_keys,
        contexts,
        use_service=not user_regions and len(detector_keys) >= 2,
    )
    detection_s = float(detection.get("duration_s") or 0.0) or (
        time.perf_counter() - detection_started
    )
    raw_candidates = detection.get("candidates") or []
    records = matching.prepare_candidates(
        raw_candidates,
        categories=config.get("categories") or list(CATEGORIES),
        min_score=float(config.get("min_score", DEFAULT_MIN_SCORE)),
    )

    counts = {region_id: {"door": 0, "window": 0, "opening": 0} for region_id in region_ids.values()}
    for record in records:
        source = record["candidate"].get("source_region") or {}
        region_id = region_ids.get(source.get("id"))
        if region_id is None and len(region_ids) == 1:
            region_id = next(iter(region_ids.values()))
        if region_id is not None:
            counts[region_id][record["category"]] += 1

    apply_started = time.perf_counter()
    existing = _sheet_opening_entities(sheet)
    first_run = not Entity.objects.filter(sheet=sheet, source=Entity.Source.DETECTED).exists()
    result = matching.match_candidates_to_entities(records, existing)
    auto_apply = bool(config.get("auto_apply", DEFAULT_AUTO_APPLY))
    touched_entity_ids: list[str] = []
    auto_applied = 0

    for record, entity in result["matches"]:
        kind, reason = matching.classify_kind(record, entity)
        change = AnalysisChange.objects.create(
            run=run,
            sheet=sheet,
            kind=kind,
            candidate=record["candidate"],
            category=record["category"],
            subtype=record["subtype"],
            bbox=record["bbox"],
            score=record["score"],
            entity=entity,
            status=AnalysisChange.Status.PROPOSED,
            reason=reason[:300],
        )
        if kind == AnalysisChange.Kind.NEW and first_run and auto_apply and record["category"] in CATEGORIES:
            created = _create_entity_from_change(change, run)
            change.entity = created
            change.status = AnalysisChange.Status.APPLIED
            change.decided_at = timezone.now()
            change.save(update_fields=["entity", "status", "decided_at"])
            touched_entity_ids.append(str(created.id))
            auto_applied += 1

    # Missing: unverified detected occurrences this run did not find. Scope is
    # strictly the analysed regions and requested categories, so a sub-region
    # or single-category run never rejects unrelated work elsewhere.
    run_categories = set(config.get("categories") or CATEGORIES)
    region_boxes = [
        [float(value) for value in (context.bbox_norm or [])]
        for context in contexts
        if context.bbox_norm and len(context.bbox_norm) == 4
    ]

    def intersects_analysed_region(box) -> bool:
        if not box or len(box) != 4 or not region_boxes:
            return False
        for region in region_boxes:
            if (
                min(box[2], region[2]) - max(box[0], region[0]) > 1e-12
                and min(box[3], region[3]) - max(box[1], region[1]) > 1e-12
            ):
                return True
        return False

    claimed = result["claimed_entity_ids"]
    for entity in existing:
        if entity.id in claimed:
            continue
        if entity.source != Entity.Source.DETECTED:
            continue
        if entity.verification != Entity.Verification.UNVERIFIED:
            continue
        category = entity.entity_type.category
        if category not in run_categories:
            continue
        box = matching.entity_box(entity) or []
        if not intersects_analysed_region(box):
            continue
        AnalysisChange.objects.create(
            run=run,
            sheet=sheet,
            kind=AnalysisChange.Kind.MISSING,
            candidate={},
            category=category,
            subtype=entity.subtype,
            bbox=box,
            score=None,
            entity=entity,
            status=AnalysisChange.Status.PROPOSED,
            reason="Not found by re-analysis.",
        )

    apply_s = time.perf_counter() - apply_started
    return {
        "candidates": len(records),
        "regions": len(contexts),
        "region_counts": counts,
        "ai_calls": int(detection.get("ai_calls", 0) or 0),
        "ai_cost_usd": float(detection.get("ai_cost_usd", 0.0) or 0.0),
        "detection_s": round(detection_s, 4),
        "apply_s": round(apply_s, 4),
        "auto_applied": auto_applied,
        "touched_entity_ids": touched_entity_ids,
    }


# ---------------------------------------------------------------------------
# Summary and status helpers
# ---------------------------------------------------------------------------
def _refresh_summary(run: AnalysisRun) -> dict:
    summary = dict(run.summary or {})
    by_kind = {kind: 0 for kind in AnalysisChange.Kind.values}
    by_category = {"door": 0, "window": 0, "opening": 0}
    status_counts = {status: 0 for status in AnalysisChange.Status.values}
    for row in run.changes.values("kind", "category", "status"):
        by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + 1
        if row["category"]:
            by_category[row["category"]] = by_category.get(row["category"], 0) + 1
        status_counts[row["status"]] = status_counts.get(row["status"], 0) + 1
    summary["by_kind"] = by_kind
    summary["by_category"] = by_category
    summary["status_counts"] = status_counts
    summary["changes_total"] = sum(status_counts.values())
    run.summary = summary
    return summary


def _refresh_run_status(run: AnalysisRun) -> None:
    if run.status not in (AnalysisRun.Status.AWAITING_REVIEW, AnalysisRun.Status.COMPLETED):
        return
    actionable = run.changes.filter(status=AnalysisChange.Status.PROPOSED, kind__in=ACTIONABLE_KINDS).exists()
    run.status = AnalysisRun.Status.AWAITING_REVIEW if actionable else AnalysisRun.Status.COMPLETED
    if run.finished_at is None:
        run.finished_at = timezone.now()


def _extract_item_ids(bill_result) -> set[str]:
    ids: set[str] = set()
    if not isinstance(bill_result, dict):
        return ids
    for key in ("affected_item_ids", "item_ids", "created_item_ids", "updated_item_ids", "removed_item_ids"):
        values = bill_result.get(key)
        if isinstance(values, (list, tuple, set)):
            for value in values:
                if value is not None:
                    ids.add(str(value))
    for key in ("created", "updated", "removed"):
        values = bill_result.get(key)
        if isinstance(values, (list, tuple)):
            for value in values:
                if isinstance(value, dict) and value.get("id"):
                    ids.add(str(value["id"]))
                elif isinstance(value, str):
                    ids.add(value)
    return ids


def _generate_bill(project, sheet_ids: list[str] | None) -> dict:
    """Call ``core.services.takeoff.generate_bill`` lazily (never at import)."""
    try:
        from core.services.takeoff import generate_bill
    except ImportError:
        return {"generated": False, "reason": "Bill generation is not available."}
    started = time.perf_counter()
    try:
        with transaction.atomic():
            summary = generate_bill(project, sheet_ids=sheet_ids)
    except Exception as exc:
        return {
            "generated": False,
            "reason": f"{type(exc).__name__}: {exc}",
            "duration_s": round(time.perf_counter() - started, 4),
        }
    payload = dict(summary) if isinstance(summary, dict) else {"summary": summary}
    payload["generated"] = True
    payload["duration_s"] = round(time.perf_counter() - started, 4)
    return payload


def _affected_item_ids(project, entity_ids: list[str], bill_result: dict | None = None) -> list[str]:
    ids: set[str] = set()
    if entity_ids:
        valid = []
        for value in entity_ids:
            try:
                valid.append(str(uuid.UUID(str(value))))
            except (TypeError, ValueError):
                continue
        if valid:
            ids.update(
                str(item_id)
                for item_id in Entity.objects.filter(
                    id__in=valid, boq_item__isnull=False
                ).values_list("boq_item_id", flat=True)
            )
    if bill_result:
        ids.update(_extract_item_ids(bill_result.get("summary") if "summary" in bill_result else bill_result))
    return sorted(ids)


# ---------------------------------------------------------------------------
# Advance / cancel
# ---------------------------------------------------------------------------
def _budgeted_advance(run: AnalysisRun, budget_s: float) -> list[str]:
    """Process pending sheets; return entity ids touched in this call."""
    config = run.config or {}
    sheet_ids: list[str] = list(config.get("sheet_ids") or [])
    progress = dict(run.progress or {})
    sheets_progress = dict(progress.get("sheets") or {})
    for sheet_id in sheet_ids:
        sheets_progress.setdefault(
            sheet_id,
            {"status": "queued", "candidates": 0, "duration_s": 0.0, "error": "", "regions": 0},
        )
    progress["sheets"] = sheets_progress
    progress["sheets_total"] = len(sheet_ids)
    run.progress = progress

    summary = dict(run.summary or {})
    timings = dict(summary.get("timings") or {})
    timings.setdefault("total_s", 0.0)
    timings.setdefault("detection_s", 0.0)
    timings.setdefault("apply_s", 0.0)
    timings.setdefault("bill_s", 0.0)
    if not timings.get("started_at"):
        timings["started_at"] = timezone.now().isoformat()

    detector_keys, ai_available, ai_reason = _effective_detectors(config)
    ai = dict(summary.get("ai") or {})
    ai["requested"] = bool(config.get("ai_assisted"))
    ai["available"] = ai_available
    ai["reason"] = "" if ai_available else ai_reason
    ai.setdefault("calls", 0)
    ai.setdefault("cost_usd", 0.0)
    summary["ai"] = ai

    if run.status == AnalysisRun.Status.QUEUED:
        run.status = AnalysisRun.Status.RUNNING
        run.error = ""
        run.save(update_fields=["status", "error"])

    pending = [
        sheet_id
        for sheet_id in sheet_ids
        if sheets_progress.get(sheet_id, {}).get("status") not in ("done", "error", "skipped", "cancelled")
    ]
    started = time.perf_counter()
    processed = 0
    touched_entity_ids: list[str] = []

    for sheet_id in pending:
        if processed and time.perf_counter() - started >= budget_s:
            break
        sheet = Sheet.objects.select_related("drawing__project").filter(id=sheet_id).first()
        if sheet is None or sheet.drawing.project_id != run.project_id:
            sheets_progress[sheet_id] = {
                "status": "error",
                "candidates": 0,
                "duration_s": 0.0,
                "error": "The sheet no longer exists.",
                "regions": 0,
            }
            processed += 1
            continue
        progress["current_sheet_id"] = sheet_id
        sheets_progress[sheet_id] = {
            **sheets_progress.get(sheet_id, {}),
            "status": "running",
            "error": "",
        }
        run.progress = progress
        run.save(update_fields=["progress"])

        sheet_started = time.perf_counter()
        try:
            with transaction.atomic():
                # One undo action reverts everything a sheet's advance changed.
                with history.group():
                    result = _process_sheet(run, sheet, detector_keys)
            duration = time.perf_counter() - sheet_started
            sheets_progress[sheet_id] = {
                "status": "done",
                "candidates": result["candidates"],
                "duration_s": round(duration, 3),
                "error": "",
                "regions": result["regions"],
                "region_counts": result["region_counts"],
            }
            timings["detection_s"] = round(timings["detection_s"] + result["detection_s"], 4)
            timings["apply_s"] = round(timings["apply_s"] + result["apply_s"], 4)
            ai["calls"] = int(ai.get("calls", 0)) + result["ai_calls"]
            ai["cost_usd"] = round(float(ai.get("cost_usd", 0.0)) + result["ai_cost_usd"], 6)
            summary["auto_applied"] = int(summary.get("auto_applied", 0)) + result["auto_applied"]
            touched_entity_ids.extend(result["touched_entity_ids"])
        except Exception as exc:  # report the sheet failure, keep other sheets going
            message = str(exc) if isinstance(exc, AnalysisError) else f"{type(exc).__name__}: {exc}"
            sheets_progress[sheet_id] = {
                "status": "error",
                "candidates": 0,
                "duration_s": round(time.perf_counter() - sheet_started, 3),
                "error": message[:1000],
                "regions": 0,
            }
        processed += 1
        progress["sheets"] = sheets_progress
        progress["sheets_done"] = sum(
            1
            for sid in sheet_ids
            if sheets_progress.get(sid, {}).get("status") in ("done", "error")
        )
        run.progress = progress
        run.summary = {**summary, "timings": timings}
        run.save(update_fields=["progress", "summary"])

    # Finalise when every sheet has been attempted.
    done_ids = [sid for sid in sheet_ids if sheets_progress.get(sid, {}).get("status") == "done"]
    error_ids = [sid for sid in sheet_ids if sheets_progress.get(sid, {}).get("status") == "error"]
    progress["sheets_done"] = len(done_ids) + len(error_ids)
    progress["current_sheet_id"] = None
    run.progress = progress

    bill_result: dict | None = None
    if not any(
        sheets_progress.get(sid, {}).get("status") not in ("done", "error", "skipped", "cancelled")
        for sid in sheet_ids
    ):
        summary["sheets_done"] = len(done_ids)
        summary["sheets_errored"] = len(error_ids)
        if not done_ids and error_ids:
            run.status = AnalysisRun.Status.FAILED
            first_error = sheets_progress[error_ids[0]].get("error") or ""
            run.error = ("No sheet could be analysed. " + first_error)[:1000]
        elif error_ids:
            run.status = AnalysisRun.Status.PARTIAL
            run.error = f"{len(error_ids)} of {len(sheet_ids)} sheet(s) could not be analysed."
        else:
            _refresh_summary(run)
            summary = dict(run.summary or {})
            actionable = run.changes.filter(
                status=AnalysisChange.Status.PROPOSED, kind__in=ACTIONABLE_KINDS
            ).exists()
            run.status = AnalysisRun.Status.AWAITING_REVIEW if actionable else AnalysisRun.Status.COMPLETED
        run.finished_at = timezone.now()
        if int(summary.get("auto_applied", 0) or 0) > 0 and config.get("generate_boq", DEFAULT_GENERATE_BOQ):
            bill_sheet_ids = done_ids or sheet_ids
            bill_result = _generate_bill(run.project, bill_sheet_ids)
            timings["bill_s"] = round(timings["bill_s"] + float(bill_result.get("duration_s", 0.0) or 0.0), 4)
            summary["bill"] = {k: v for k, v in bill_result.items() if k != "duration_s"}
    elif not pending:
        # All sheets were already terminal on entry (defensive; advance rejects terminal runs).
        pass

    timings["total_s"] = round(float(timings.get("total_s", 0.0)) + (time.perf_counter() - started), 4)
    summary["timings"] = timings
    summary["ai"] = ai
    run.summary = summary
    _refresh_summary(run)
    run.save()
    return touched_entity_ids


def advance_run(run: AnalysisRun, budget_s: float = DEFAULT_BUDGET_S) -> tuple[AnalysisRun, list[str]]:
    if run.status in AnalysisRun.TERMINAL:
        raise AnalysisError("The run has already finished.", 409)
    budget = max(0.0, min(float(budget_s), MAX_BUDGET_S))
    with transaction.atomic():
        # Re-read the row inside the transaction so a stale caller (for example
        # a second browser tab holding an old queued/running snapshot) cannot
        # advance a run that has already finished or been cancelled.
        current = (
            AnalysisRun.objects.select_for_update()
            .select_related("project")
            .filter(pk=run.pk)
            .first()
        )
        if current is None:
            raise AnalysisError("The analysis run no longer exists.", 404)
        if current.status in AnalysisRun.TERMINAL:
            raise AnalysisError("The run has already finished.", 409)
        touched = _budgeted_advance(current, budget)
        bill_result = (current.summary or {}).get("bill")
        affected = _affected_item_ids(
            current.project, touched, bill_result if isinstance(bill_result, dict) else None
        )
    return current, affected


def cancel_run(run: AnalysisRun) -> tuple[AnalysisRun, list[str]]:
    if run.status not in (AnalysisRun.Status.QUEUED, AnalysisRun.Status.RUNNING):
        return run, []
    progress = dict(run.progress or {})
    sheets_progress = dict(progress.get("sheets") or {})
    sheet_ids = list((run.config or {}).get("sheet_ids") or [])
    done_ids = [sid for sid in sheet_ids if sheets_progress.get(sid, {}).get("status") == "done"]
    for sid in sheet_ids:
        entry = sheets_progress.get(sid)
        if entry and entry.get("status") in ("queued", "running"):
            sheets_progress[sid] = {**entry, "status": "cancelled"}
    progress["sheets"] = sheets_progress
    progress["sheets_done"] = sum(
        1
        for sid in sheet_ids
        if sheets_progress.get(sid, {}).get("status") in ("done", "error")
    )
    progress["current_sheet_id"] = None
    run.progress = progress
    run.status = AnalysisRun.Status.PARTIAL if done_ids else AnalysisRun.Status.CANCELLED
    run.finished_at = timezone.now()
    summary = dict(run.summary or {})
    timings = dict(summary.get("timings") or {})
    touched: list[str] = []
    bill_result = None
    if done_ids and int(summary.get("auto_applied", 0) or 0) > 0 and (run.config or {}).get(
        "generate_boq", DEFAULT_GENERATE_BOQ
    ):
        bill_result = _generate_bill(run.project, done_ids)
        timings["bill_s"] = round(float(timings.get("bill_s", 0.0)) + float(bill_result.get("duration_s", 0.0) or 0.0), 4)
        summary["bill"] = {k: v for k, v in bill_result.items() if k != "duration_s"}
    summary["timings"] = timings
    run.summary = summary
    _refresh_summary(run)
    run.save()
    affected = _affected_item_ids(run.project, touched, bill_result)
    return run, affected


# ---------------------------------------------------------------------------
# Apply and dismiss
# ---------------------------------------------------------------------------
def _select_changes(run: AnalysisRun, change_ids, kinds) -> list[AnalysisChange]:
    query = run.changes.select_related("sheet__drawing__project", "entity__entity_type")
    if change_ids is not None:
        parsed = _parse_int_list(change_ids, "change_ids")
        if not parsed:
            # An explicit empty selection applies zero changes; it must never
            # fall through to the default recommended set.
            return []
        found = list(query.filter(id__in=parsed).order_by("created_at", "id"))
        known = {str(change.id) for change in found}
        missing = [value for value in parsed if value not in known]
        if missing:
            raise AnalysisError(f"Unknown change id for this run: {missing[0]}.")
        return found
    if kinds is not None:
        if not isinstance(kinds, list):
            raise AnalysisError("kinds must be a list of change kinds.")
        cleaned: list[str] = []
        for value in kinds:
            kind = str(value).strip().lower() if isinstance(value, str) else ""
            if kind not in AnalysisChange.Kind.values:
                raise AnalysisError(f"Unknown change kind: {value}.")
            if kind not in cleaned:
                cleaned.append(kind)
        if not cleaned:
            raise AnalysisError("Select at least one change kind.")
        return list(
            query.filter(kind__in=cleaned, status=AnalysisChange.Status.PROPOSED).order_by(
                "created_at", "id"
            )
        )
    return []


def _match_for_apply(change: AnalysisChange) -> Entity | None:
    fields = _change_candidate_fields(change)
    if fields["bbox"] is None:
        return None
    record = {
        "category": change.category,
        "bbox": fields["bbox"],
        "detection_key": fields["detection_key"],
        "score": fields["score"],
        "candidate": fields["candidate"],
        "opening_reason": fields["opening_reason"],
    }
    entities = _sheet_opening_entities(change.sheet)
    result = matching.match_candidates_to_entities([record], entities)
    matches = result["matches"]
    if not matches:
        return None
    return matches[0][1]


def _apply_one(change: AnalysisChange, run: AnalysisRun) -> dict:
    """Apply one proposed change. Returns {"status", "entity", "reason"}."""
    now = timezone.now()
    project = run.project

    if change.kind == AnalysisChange.Kind.NEW:
        match = _match_for_apply(change)
        if match is not None:
            fields = _change_candidate_fields(change)
            record = {
                "category": change.category,
                "bbox": fields["bbox"],
                "detection_key": fields["detection_key"],
                "score": fields["score"],
                "candidate": fields["candidate"],
                "opening_reason": fields["opening_reason"],
            }
            kind, reason = matching.classify_kind(record, match)
            change.kind = kind
            change.entity = match
            change.reason = reason[:300]
            if kind == AnalysisChange.Kind.UNCHANGED:
                _refresh_entity_evidence(match, change, run)
                change.status = AnalysisChange.Status.APPLIED
                change.decided_at = now
                change.save()
                return {"status": "applied", "entity": match, "reason": ""}
            if kind in (AnalysisChange.Kind.KEPT_MANUAL, AnalysisChange.Kind.SUPPRESSED_REJECTED):
                change.status = AnalysisChange.Status.APPLIED
                change.decided_at = now
                change.save()
                return {"status": "applied", "entity": match, "reason": ""}
            # Class change: leave for explicit review.
            change.save()
            return {
                "status": "skipped",
                "entity": match,
                "reason": f"The symbol already exists as {matching.entity_category(match)}; recorded as a class change.",
            }
        entity = _create_entity_from_change(change, run)
        change.entity = entity
        change.status = AnalysisChange.Status.APPLIED
        change.decided_at = now
        change.save()
        return {"status": "applied", "entity": entity, "reason": ""}

    entity = None
    if change.entity_id:
        entity = Entity.objects.select_related("entity_type", "sheet__drawing__project").filter(
            id=change.entity_id
        ).first()
    if entity is None and change.kind in (
        AnalysisChange.Kind.UNCHANGED,
        AnalysisChange.Kind.MISSING,
        AnalysisChange.Kind.CLASS_CHANGE,
    ):
        change.entity = None
        change.status = AnalysisChange.Status.DISMISSED
        change.reason = "The occurrence no longer exists."
        change.decided_at = now
        change.save()
        return {"status": "skipped", "entity": None, "reason": "The occurrence no longer exists."}

    if change.kind == AnalysisChange.Kind.UNCHANGED:
        _refresh_entity_evidence(entity, change, run)
        change.status = AnalysisChange.Status.APPLIED
        change.decided_at = now
        change.save()
        return {"status": "applied", "entity": entity, "reason": ""}

    if change.kind == AnalysisChange.Kind.MISSING:
        if entity.verification == Entity.Verification.VERIFIED or entity.source == Entity.Source.MANUAL:
            change.status = AnalysisChange.Status.DISMISSED
            change.reason = "The occurrence is verified or manual and was kept."
            change.decided_at = now
            change.save()
            return {
                "status": "skipped",
                "entity": entity,
                "reason": "Verified and manual occurrences are never rejected as missing.",
            }
        hook_item_ids: list[str] = []
        if entity.verification != Entity.Verification.REJECTED:
            entity_service.update_entity(
                entity,
                verification=Entity.Verification.REJECTED,
                rejection_reason="Not found by re-analysis",
            )
            hook_item_ids = _after_entity_change(entity, {"verification"})
        change.status = AnalysisChange.Status.APPLIED
        change.decided_at = now
        change.save()
        return {"status": "applied", "entity": entity, "reason": "", "hook_item_ids": hook_item_ids}

    if change.kind == AnalysisChange.Kind.CLASS_CHANGE:
        if (
            entity.verification == Entity.Verification.VERIFIED
            or entity.source == Entity.Source.MANUAL
            or _is_user_reclassified(entity)
        ):
            change.reason = "Verified or user-reclassified occurrences are never changed."
            change.save(update_fields=["reason"])
            return {
                "status": "skipped",
                "entity": entity,
                "reason": change.reason,
            }
        if entity.entity_type.category == change.category:
            change.status = AnalysisChange.Status.APPLIED
            change.decided_at = now
            change.save()
            return {"status": "applied", "entity": entity, "reason": ""}
        target_type = _entity_type_for(change.category)
        entity_service.update_entity(entity, entity_type=target_type)
        hook_item_ids = _after_entity_change(entity, {"entity_type_id"})
        change.status = AnalysisChange.Status.APPLIED
        change.decided_at = now
        change.save()
        return {"status": "applied", "entity": entity, "reason": "", "hook_item_ids": hook_item_ids}

    # kept_manual and suppressed_rejected are informational only.
    change.status = AnalysisChange.Status.APPLIED
    change.decided_at = now
    change.save()
    return {"status": "applied", "entity": entity, "reason": ""}


def apply_changes(
    run: AnalysisRun,
    *,
    change_ids=None,
    kinds=None,
    generate_boq: bool | None = None,
) -> dict:
    if run.status in (AnalysisRun.Status.QUEUED, AnalysisRun.Status.RUNNING):
        raise AnalysisError("The run is still running. Wait for it to finish before applying changes.", 409)
    if run.status in (AnalysisRun.Status.FAILED, AnalysisRun.Status.CANCELLED):
        raise AnalysisError("The run did not produce reviewable changes.", 409)
    config = run.config or {}
    generate_boq = generate_boq is True
    explicit_empty = isinstance(change_ids, list) and len(change_ids) == 0
    if explicit_empty:
        # Applying an explicit empty selection changes nothing, including no
        # incidental bill generation.
        generate_boq = False

    applied_ids: list[str] = []
    skipped: list[dict] = []
    touched_entity_ids: list[str] = []
    extra_item_ids: list[str] = []
    bill_result: dict | None = None
    run_id = run.id

    with transaction.atomic():
        # Re-read the run inside the transaction: a stale caller cannot apply
        # changes to a run that has since been cancelled or moved on.
        current = (
            AnalysisRun.objects.select_for_update()
            .select_related("project")
            .filter(id=run_id)
            .first()
        )
        if current is None:
            raise AnalysisError("The analysis run no longer exists.", 404)
        if current.status in (AnalysisRun.Status.QUEUED, AnalysisRun.Status.RUNNING):
            raise AnalysisError(
                "The run is still running. Wait for it to finish before applying changes.", 409
            )
        if current.status in (AnalysisRun.Status.FAILED, AnalysisRun.Status.CANCELLED):
            raise AnalysisError("The run did not produce reviewable changes.", 409)
        project = current.project
        targets = _select_changes(current, change_ids, kinds)
        with history.group():
            for change in targets:
                if change.status != AnalysisChange.Status.PROPOSED:
                    skipped.append(
                        {
                            "change_id": str(change.id),
                            "reason": f"The change is already {change.status}.",
                        }
                    )
                    continue
                revisions = config.get("sheet_revisions") or {}
                if revisions.get(str(change.sheet_id), change.sheet.revision) != change.sheet.revision:
                    skipped.append({"change_id": str(change.id), "reason": "The sheet revision changed. Re-run analysis."})
                    continue
                if (change.entity and change.kind in (AnalysisChange.Kind.MISSING, AnalysisChange.Kind.CLASS_CHANGE)
                        and change.entity.updated_at > change.created_at
                        and change.entity.verification == Entity.Verification.UNVERIFIED):
                    skipped.append({"change_id": str(change.id), "reason": "The occurrence was edited after analysis. Re-run analysis."})
                    continue
                outcome = _apply_one(change, current)
                if outcome["status"] == "applied":
                    applied_ids.append(str(change.id))
                    if outcome.get("entity") is not None:
                        touched_entity_ids.append(str(outcome["entity"].id))
                    extra_item_ids.extend(outcome.get("hook_item_ids") or [])
                else:
                    skipped.append({"change_id": str(change.id), "reason": outcome["reason"]})
            if generate_boq and applied_ids:
                bill_result = _generate_bill(project, config.get("sheet_ids"))
                timings = dict((current.summary or {}).get("timings") or {})
                timings["bill_s"] = round(
                    float(timings.get("bill_s", 0.0))
                    + float(bill_result.get("duration_s", 0.0) or 0.0),
                    4,
                )
                summary = dict(current.summary or {})
                summary["timings"] = timings
                summary["bill"] = {k: v for k, v in bill_result.items() if k != "duration_s"}
                current.summary = summary
        _refresh_run_status(current)
        _refresh_summary(current)
        current.save()
        run = current
        affected = set(_affected_item_ids(project, touched_entity_ids, bill_result))
        affected.update(str(value) for value in extra_item_ids if value)
        summary = dict(run.summary or {})
        payload = {
            "run": run_payload(run, include_changes=False),
            "summary": summary,
            "applied_change_ids": applied_ids,
            "skipped": skipped,
            "skipped_change_ids": [row["change_id"] for row in skipped],
            "bill_impact": bill_result if bill_result is not None else {"generated": False, "reason": "Bill generation is turned off for this run."},
            "affected_item_ids": sorted(affected),
        }
    return payload


def dismiss_changes(run: AnalysisRun, change_ids) -> dict:
    if run.status in (AnalysisRun.Status.QUEUED, AnalysisRun.Status.RUNNING):
        raise AnalysisError("The run is still running. Wait for it to finish before dismissing changes.", 409)
    if not isinstance(change_ids, list) or not change_ids:
        raise AnalysisError("Select at least one change to dismiss.")
    parsed = _parse_int_list(change_ids, "change_ids")
    found = list(run.changes.filter(id__in=parsed).order_by("created_at", "id"))
    known = {str(change.id) for change in found}
    missing = [value for value in parsed if value not in known]
    if missing:
        raise AnalysisError(f"Unknown change id for this run: {missing[0]}.")
    dismissed: list[str] = []
    skipped: list[dict] = []
    now = timezone.now()
    for change in found:
        if change.status != AnalysisChange.Status.PROPOSED:
            skipped.append({"change_id": str(change.id), "reason": f"The change is already {change.status}."})
            continue
        change.status = AnalysisChange.Status.DISMISSED
        change.decided_at = now
        change.save(update_fields=["status", "decided_at"])
        dismissed.append(str(change.id))
    _refresh_run_status(run)
    _refresh_summary(run)
    run.save()
    return {
        "run": run_payload(run, include_changes=False),
        "summary": run.summary,
        "dismissed_change_ids": dismissed,
        "skipped": skipped,
        "skipped_change_ids": [row["change_id"] for row in skipped],
        "affected_item_ids": [],
    }


# ---------------------------------------------------------------------------
# Payloads and options
# ---------------------------------------------------------------------------
def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def region_payload(region: AnalysisRegion) -> dict:
    progress = (region.run.progress or {}).get("sheets") or {}
    counts = (progress.get(str(region.sheet_id), {}).get("region_counts") or {}).get(str(region.id))
    return {
        "counts": counts,
        "id": str(region.id),
        "run_id": str(region.run_id),
        "sheet_id": str(region.sheet_id),
        "bbox": list(region.bbox or []),
        "source": region.source,
        "status": region.status,
        "reviewed_at": _iso(region.reviewed_at),
        "note": region.note,
        "created_at": _iso(region.created_at),
    }


def change_payload(change: AnalysisChange) -> dict:
    return {
        "id": str(change.id),
        "run_id": str(change.run_id),
        "sheet_id": str(change.sheet_id),
        "kind": change.kind,
        "candidate": change.candidate or {},
        "category": change.category,
        "subtype": change.subtype,
        "bbox": list(change.bbox or []),
        "score": change.score,
        "entity_id": str(change.entity_id) if change.entity_id else None,
        "status": change.status,
        "reason": change.reason,
        "decided_at": _iso(change.decided_at),
        "created_at": _iso(change.created_at),
    }


def run_payload(
    run: AnalysisRun,
    *,
    include_changes: bool = True,
    kind: str | None = None,
    status: str | None = None,
    sheet_id: str | None = None,
) -> dict:
    regions = list(run.regions.order_by("created_at", "id"))
    payload = {
        "id": str(run.id),
        "project_id": str(run.project_id),
        "status": run.status,
        "config": run.config or {},
        "progress": run.progress or {},
        "summary": run.summary or {},
        "previous_run_id": str(run.previous_run_id) if run.previous_run_id else None,
        "created_at": _iso(run.created_at),
        "finished_at": _iso(run.finished_at),
        "error": run.error,
        "regions": [region_payload(region) for region in regions],
        "region_count": len(regions),
    }
    if include_changes:
        changes = run.changes.order_by("created_at", "id")
        if kind is not None:
            changes = changes.filter(kind=kind)
        if status is not None:
            changes = changes.filter(status=status)
        if sheet_id is not None:
            changes = changes.filter(sheet_id=sheet_id)
        payload["changes"] = [change_payload(change) for change in changes]
    return payload


def list_runs(project) -> list[dict]:
    return [
        run_payload(run, include_changes=False)
        for run in project.analysis_runs.order_by("-created_at")[:100]
    ]


def run_detail(run: AnalysisRun, *, kind=None, status=None, sheet_id=None) -> dict:
    if kind is not None and kind not in AnalysisChange.Kind.values:
        raise AnalysisError(f"Unknown change kind: {kind}.")
    if status is not None and status not in AnalysisChange.Status.values:
        raise AnalysisError(f"Unknown change status: {status}.")
    parsed_sheet = None
    if sheet_id is not None:
        parsed_sheet = _parse_uuid(sheet_id, "sheet id")
    return run_payload(run, include_changes=True, kind=kind, status=status, sheet_id=parsed_sheet)


def update_region(region: AnalysisRegion, status, note=None) -> AnalysisRegion:
    if status not in AnalysisRegion.Status.values:
        raise AnalysisError("Region status must be unreviewed, reviewed or no_entities.")
    if note is not None:
        if not isinstance(note, str):
            raise AnalysisError("The region note must be text.")
        if len(note.strip()) > 300:
            raise AnalysisError("The region note can be at most 300 characters.")
        region.note = note.strip()
    region.status = status
    if status == AnalysisRegion.Status.UNREVIEWED:
        region.reviewed_at = None
    elif region.reviewed_at is None:
        region.reviewed_at = timezone.now()
    region.save()
    return region


def _sheet_region_options(sheet: Sheet) -> tuple[list[dict], str]:
    try:
        contexts = list(contexts_for_sheet(sheet) or [])
    except Exception as exc:
        return [], str(exc)
    return (
        [
            {
                "bbox": [float(value) for value in context.bbox_norm],
                "region_id": context.region_id,
                "source": _region_source(sheet),
            }
            for context in contexts
        ],
        "",
    )


def _region_options_within_budget(sheets: list[Sheet], priority_sheet_id: str | None, budget_s: float) -> dict:
    """Region options per sheet id; sheets not reached in time are ``None``.

    Finding a page's plan regions takes seconds the first time. Sheets whose
    regions are already known are always answered. The rest are inspected in
    order (the priority sheet first) until the budget is spent, and at least
    one is inspected per call so repeated calls always finish the set.
    """
    deadline = time.monotonic() + max(0.0, budget_s)
    order = sorted(sheets, key=lambda sheet: str(sheet.id) != str(priority_sheet_id or ""))
    results: dict = {}
    inspected = 0
    for sheet in order:
        try:
            ready = bool(regions_ready(sheet))
        except Exception:
            ready = False
        if not ready and inspected and time.monotonic() >= deadline:
            results[sheet.id] = None
            continue
        results[sheet.id] = _sheet_region_options(sheet)
        if not ready:
            inspected += 1
    return results


def _ai_review_options(project) -> dict:
    try:
        from . import ai_review

        return ai_review.ai_review_availability(project)
    except Exception as exc:  # never fail analysis options if AI review is misconfigured
        return {"flag_enabled": False, "available": False, "reason": f"{type(exc).__name__}: {exc}"}


def options_payload(project, *, priority_sheet_id: str | None = None, budget_s: float | None = None) -> dict:
    drawings = []
    sheets_flat = []
    project_drawings = list(project.drawings.order_by("created_at"))
    sheets_by_drawing = {
        drawing.id: list(drawing.sheets.order_by("page_number").select_related("drawing", "drawing__project"))
        for drawing in project_drawings
    }
    region_options = _region_options_within_budget(
        [sheet for drawing in project_drawings for sheet in sheets_by_drawing[drawing.id]],
        priority_sheet_id,
        OPTIONS_REGION_BUDGET_S if budget_s is None else budget_s,
    )
    for drawing in project_drawings:
        sheet_rows = []
        for sheet in sheets_by_drawing[drawing.id]:
            found = region_options[sheet.id]
            regions, error = found if found is not None else ([], "")
            row = {
                "id": str(sheet.id),
                "drawing_id": str(drawing.id),
                "drawing_title": drawing.title or drawing.original_filename,
                "page_number": sheet.page_number,
                "sheet_number": sheet.sheet_number,
                "title": sheet.title,
                "revision": sheet.revision,
                "floor": sheet.floor,
                "width_pt": sheet.width_pt,
                "height_pt": sheet.height_pt,
                "display_name": sheet.display_name,
                "full_label": sheet.full_label,
                "counts_toward_quantities": sheet.counts_toward_quantities,
                "regions": regions,
                "regions_error": error,
                "regions_pending": found is None,
            }
            sheet_rows.append(row)
            sheets_flat.append(row)
        drawings.append(
            {
                "id": str(drawing.id),
                "title": drawing.title,
                "original_filename": drawing.original_filename,
                "page_count": drawing.page_count,
                "sheets": sheet_rows,
            }
        )
    available, reason = _ai_availability()
    ensemble = get_detector("G")
    return {
        "project_id": str(project.id),
        "drawings": drawings,
        "sheets": sheets_flat,
        "pending_region_sheets": sum(1 for row in sheets_flat if row["regions_pending"]),
        "categories": list(CATEGORIES),
        "category_labels": {"door": "Door", "window": "Window"},
        "detectors": detector_catalog(),
        "default_detectors": list(DEFAULT_DETECTORS),
        "ensemble": {
            "key": "G",
            "name": ensemble.name if ensemble else "Ensemble detection",
            "version": ensemble.version if ensemble else "",
            "always": True,
        },
        "min_score_default": DEFAULT_MIN_SCORE,
        "auto_apply_default": DEFAULT_AUTO_APPLY,
        "generate_boq_default": DEFAULT_GENERATE_BOQ,
        "ai": {
            "available": available,
            "reason": reason,
            "detector": "F",
        },
        "ai_review": _ai_review_options(project),
    }
