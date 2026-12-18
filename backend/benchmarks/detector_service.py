"""Sheet-level detector runs, persistence and review for the debugging UI."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path

from django.conf import settings
from django.db import transaction

from core.models import Sheet

from . import services as annotation_services
from .detectors.context import RegionContext, frame_for
from .detectors.detector_g import EnsembleDetector
from .detectors.registry import ENSEMBLE_COMBINATIONS, detector_catalog, get_detector
from .detectors.runner import contexts_for_detector, duplicate_proxy, run_detector_on_contexts
from .models import AnnotationSet, DetectionRun

class _ContextCache:
    """Bounded LRU of sheet contexts, evicted by estimated memory.

    Evicted contexts release their PDF bytes, parsed page vectors and raster
    arrays immediately so a long session does not retain whole books.
    """

    def __init__(self):
        self._items: "OrderedDict[tuple, tuple[list[RegionContext], int]]" = OrderedDict()
        self._lock = threading.RLock()
        self.evictions = 0

    @staticmethod
    def _limits():
        max_bytes = int(getattr(settings, "GRANDEE_CONTEXT_CACHE_MAX_BYTES", 64 * 1024 * 1024))
        max_entries = int(getattr(settings, "GRANDEE_CONTEXT_CACHE_MAX_ENTRIES", 32))
        return max(1, max_bytes), max(1, max_entries)

    def get(self, key):
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            self._items.move_to_end(key)
            return entry[0]

    def put(self, key, contexts):
        size = sum(context.estimated_bytes() for context in contexts)
        max_bytes, max_entries = self._limits()
        evicted = []
        with self._lock:
            if key in self._items:
                old_contexts, old_size = self._items.pop(key)
                for context in old_contexts:
                    context.release()
            self._items[key] = (contexts, size)
            while self._items and (
                sum(entry[1] for entry in self._items.values()) > max_bytes
                or len(self._items) > max_entries
            ):
                old_key, (old_contexts, _old_size) = self._items.popitem(last=False)
                for context in old_contexts:
                    context.release()
                evicted.append(old_key)
                self.evictions += 1
        return evicted

    def clear(self):
        with self._lock:
            for contexts, _size in self._items.values():
                for context in contexts:
                    context.release()
            self._items.clear()

    def info(self) -> dict:
        with self._lock:
            return {
                "entries": len(self._items),
                "bytes": sum(size for _contexts, size in self._items.values()),
                "evictions": self.evictions,
            }


_CONTEXT_CACHE = _ContextCache()


def clear_context_cache() -> None:
    _CONTEXT_CACHE.clear()


class DetectorServiceError(Exception):
    pass


def _repo_private_dir() -> Path:
    return Path(settings.BASE_DIR).resolve().parent / "private"


_MANIFEST_LOCK = threading.Lock()
_MANIFEST_CACHE: dict[str, tuple[float, dict | None]] = {}


def _load_manifest() -> dict | None:
    """The private dataset manifest, re-read only when the file changes."""
    manifest_path = _repo_private_dir() / "analysis" / "dataset_manifest.json"
    try:
        mtime = manifest_path.stat().st_mtime
    except OSError:
        return None
    key = str(manifest_path)
    with _MANIFEST_LOCK:
        cached = _MANIFEST_CACHE.get(key)
        if cached is not None and cached[0] == mtime:
            return cached[1]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        manifest = None
    if not isinstance(manifest, dict):
        manifest = None
    with _MANIFEST_LOCK:
        _MANIFEST_CACHE[key] = (mtime, manifest)
    return manifest


def _manifest_document(sha256: str) -> tuple[dict, dict] | None:
    manifest = _load_manifest()
    if manifest is None:
        return None
    for document in manifest.get("documents", []):
        if document.get("sha256") == sha256:
            return manifest, document
    return None


def _manifest_page(document: dict, page_number: int) -> dict | None:
    return next(
        (row for row in document.get("pages", []) if int(row.get("page_number", 0)) == page_number),
        None,
    )


# Bump when the page inspector changes what it reports for the same bytes.
PAGE_INFO_VERSION = 1
PAGE_INFO_MEMORY_ENTRIES = 4096


class _PageInfoStore:
    """Plan regions the inspector found on a page, kept after the first look.

    Inspecting a page costs seconds and the answer depends only on the PDF
    bytes, so it is stored by content hash: in memory for this process and in a
    small private JSON file per drawing so a restart does not repeat the work.
    The heavy contexts above are evicted freely; this record is what makes
    rebuilding them cheap. Disk errors only cost a recomputation.
    """

    def __init__(self):
        self._memory: "OrderedDict[tuple[str, str, int], dict]" = OrderedDict()
        self._lock = threading.RLock()

    @staticmethod
    def directory() -> Path:
        configured = getattr(settings, "GRANDEE_ANALYSIS_CACHE_DIR", None)
        base = Path(configured) if configured else Path(settings.MEDIA_ROOT) / "analysis-cache"
        return base / "page-info"

    def _file(self, sha256: str) -> Path:
        return self.directory() / f"{sha256}.json"

    def _read_file(self, sha256: str) -> dict:
        try:
            payload = json.loads(self._file(sha256).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(payload, dict) or payload.get("version") != PAGE_INFO_VERSION:
            return {}
        pages = payload.get("pages")
        return pages if isinstance(pages, dict) else {}

    @staticmethod
    def _valid(info) -> bool:
        return (
            isinstance(info, dict)
            and isinstance(info.get("regions"), list)
            and all(isinstance(box, list) and len(box) == 4 for box in info["regions"])
            and isinstance(info.get("drawing_types"), list)
            and isinstance(info.get("page_format"), str)
        )

    def _remember(self, key, info: dict) -> None:
        self._memory[key] = info
        self._memory.move_to_end(key)
        while len(self._memory) > PAGE_INFO_MEMORY_ENTRIES:
            self._memory.popitem(last=False)

    def get(self, sha256: str, page_number: int) -> dict | None:
        if not sha256:
            return None
        key = (str(self.directory()), sha256, int(page_number))
        with self._lock:
            info = self._memory.get(key)
            if info is not None:
                self._memory.move_to_end(key)
                return info
            info = self._read_file(sha256).get(str(int(page_number)))
            if not self._valid(info):
                return None
            self._remember(key, info)
            return info

    def put(self, sha256: str, page_number: int, info: dict, *, persist: bool = True) -> None:
        if not sha256:
            return
        key = (str(self.directory()), sha256, int(page_number))
        with self._lock:
            self._remember(key, info)
            if not persist:
                return
            try:
                directory = self.directory()
                directory.mkdir(parents=True, exist_ok=True)
                pages = self._read_file(sha256)
                pages[str(int(page_number))] = info
                handle, temp_name = tempfile.mkstemp(dir=directory, prefix=f".{sha256[:16]}-", suffix=".tmp")
                try:
                    with os.fdopen(handle, "w", encoding="utf-8") as stream:
                        json.dump({"version": PAGE_INFO_VERSION, "sha256": sha256, "pages": pages}, stream)
                    os.replace(temp_name, self._file(sha256))
                except BaseException:
                    try:
                        os.unlink(temp_name)
                    except OSError:
                        pass
                    raise
            except OSError:
                pass

    def clear_memory(self) -> None:
        with self._lock:
            self._memory.clear()


_PAGE_INFO = _PageInfoStore()


def clear_page_info_memory() -> None:
    _PAGE_INFO.clear_memory()


def _inspected_page_info(drawing, sheet: Sheet, path: Path) -> dict:
    """Regions, drawing types and format for a page outside the manifest."""
    cached = _PAGE_INFO.get(drawing.sha256, sheet.page_number)
    if cached is not None:
        return cached
    from grids.detection.config import GridDetectionConfig

    from . import discovery

    try:
        page_info = discovery.inspect_page(
            path.read_bytes(),
            sheet.page_number,
            config=GridDetectionConfig(raster_dpi=120, ocr_enabled=False),
            page_count_doc=drawing.page_count,
            include_grid=False,
        )
        info = {
            "regions": [[float(v) for v in box] for box in page_info.get("eligible_detection_regions") or []],
            "drawing_types": [str(v) for v in page_info.get("drawing_types") or []],
            "page_format": str(page_info.get("classification") or "vector"),
        }
        inspected = True
    except Exception:
        info = {"regions": [], "drawing_types": ["floor_plan"], "page_format": "vector"}
        inspected = False
    # A failed inspection is remembered for this process only, so a later
    # start can try the page again.
    _PAGE_INFO.put(drawing.sha256, sheet.page_number, info, persist=inspected)
    return info


def page_regions_ready(sheet: Sheet) -> bool:
    """True when a sheet's plan regions are known without inspecting its page."""
    drawing = sheet.drawing
    try:
        path = Path(drawing.file.path)
    except (ValueError, NotImplementedError):
        return False
    if _CONTEXT_CACHE.get((drawing.sha256, sheet.page_number, str(path))) is not None:
        return True
    manifest_info = _manifest_document(drawing.sha256)
    if manifest_info is not None:
        page = _manifest_page(manifest_info[1], sheet.page_number)
        if page is not None and page.get("eligible_detection_regions"):
            return True
    return _PAGE_INFO.get(drawing.sha256, sheet.page_number) is not None


def contexts_for_sheet(sheet: Sheet) -> list[RegionContext]:
    drawing = sheet.drawing
    try:
        path = Path(drawing.file.path)
    except (ValueError, NotImplementedError) as exc:
        raise DetectorServiceError("The drawing file is unavailable.") from exc
    if not path.exists():
        raise DetectorServiceError("The stored drawing file is missing.")
    cache_key = (drawing.sha256, sheet.page_number, str(path))
    cached = _CONTEXT_CACHE.get(cache_key)
    if cached is not None:
        return cached
    manifest_info = _manifest_document(drawing.sha256)
    contexts: list[RegionContext] = []
    if manifest_info is not None:
        _manifest, document = manifest_info
        page = _manifest_page(document, sheet.page_number)
        if page is not None:
            regions = page.get("eligible_detection_regions") or []
            for index, bbox in enumerate(regions):
                contexts.append(
                    RegionContext(
                        document_filename=document["filename"],
                        document_sha256=document["sha256"],
                        drawing_id=str(drawing.id),
                        page_number=sheet.page_number,
                        width_pt=float(page["width_pt"]),
                        height_pt=float(page["height_pt"]),
                        frame=frame_for(float(page["width_pt"]), float(page["height_pt"])),
                        region_id=f"{document['filename']}#p{sheet.page_number}#r{index + 1}",
                        bbox_norm=[float(v) for v in bbox],
                        page_format=page.get("classification") or "vector",
                        drawing_types=list(page.get("drawing_types") or []),
                        family=document.get("family", ""),
                        split=document.get("split", ""),
                        pdf_path=str(path),
                        excluded_regions=list(page.get("excluded_regions") or []),
                        metadata={"project": drawing.project.name, "project_id": str(drawing.project_id)},
                    )
                )
    if not contexts:
        # Fallback for uploads not present in the private manifest: inspect the
        # page with the Day 3 discovery inspector (no grid detection). The
        # result is kept, so each page is inspected once.
        info = _inspected_page_info(drawing, sheet, path)
        regions = [list(box) for box in info["regions"]]
        drawing_types = list(info["drawing_types"])
        page_format = info["page_format"]
        if not regions:
            regions = [[0.0, 0.0, 1.0, 1.0]]
        for index, bbox in enumerate(regions):
            contexts.append(
                RegionContext(
                    document_filename=drawing.original_filename,
                    document_sha256=drawing.sha256,
                    drawing_id=str(drawing.id),
                    page_number=sheet.page_number,
                    width_pt=sheet.width_pt,
                    height_pt=sheet.height_pt,
                    frame=frame_for(sheet.width_pt, sheet.height_pt),
                    region_id=f"{drawing.original_filename}#p{sheet.page_number}#r{index + 1}",
                    bbox_norm=[float(v) for v in bbox],
                    page_format=page_format,
                    drawing_types=drawing_types or ["floor_plan"],
                    family="",
                    split="",
                    pdf_path=str(path),
                    excluded_regions=[],
                    metadata={"project": drawing.project.name, "project_id": str(drawing.project_id)},
                )
            )
    _CONTEXT_CACHE.put(cache_key, contexts)
    return contexts


def run_payload(run: DetectionRun, *, include_candidates: bool = True) -> dict:
    payload = {
        "id": str(run.id),
        "sheet_id": str(run.sheet_id),
        "detector_key": run.detector_key,
        "detector_name": run.detector_name,
        "algorithm_version": run.algorithm_version,
        "status": run.status,
        "config": run.config,
        "region_inputs": run.region_inputs,
        "diagnostics": run.diagnostics,
        "metadata": run.metadata,
        "duration_s": run.duration_s,
        "error": run.error,
        "created_at": run.created_at.isoformat(),
        "candidate_count": len(run.candidates or []),
    }
    if include_candidates:
        payload["candidates"] = run.candidates or []
    return payload


def list_runs(sheet: Sheet) -> list[dict]:
    return [
        run_payload(run, include_candidates=False)
        for run in sheet.detection_runs.all().order_by("-created_at")[:30]
    ]


def _store_run(
    sheet: Sheet,
    detector_key: str,
    detector_name: str,
    version: str,
    *,
    status: str,
    config: dict,
    region_inputs: list[dict],
    candidates: list[dict],
    diagnostics: dict,
    metadata: dict,
    duration_s: float,
    error: str = "",
) -> DetectionRun:
    counts = {
        "total": len(candidates),
        "doors": sum(1 for c in candidates if c.get("entity_category") == "door"),
        "windows": sum(1 for c in candidates if c.get("entity_category") == "window"),
    }
    metadata = {**metadata, "counts": counts, "duplicates": duplicate_proxy(candidates)}
    return DetectionRun.objects.create(
        sheet=sheet,
        detector_key=detector_key,
        detector_name=detector_name,
        algorithm_version=version,
        status=status,
        config=config,
        region_inputs=region_inputs,
        candidates=candidates,
        diagnostics=diagnostics,
        metadata=metadata,
        duration_s=duration_s,
        error=error,
    )


def run_sheet_detectors(
    sheet: Sheet,
    detector_keys: list[str],
    *,
    options: dict | None = None,
    include_ensemble: bool = False,
    ensemble_name: str | None = None,
) -> list[dict]:
    keys = [str(key).strip().upper() for key in detector_keys if str(key).strip()]
    if not keys:
        raise DetectorServiceError("Select at least one detector.")
    options = dict(options or {})
    contexts = contexts_for_sheet(sheet)
    if not contexts:
        raise DetectorServiceError("No eligible detection region was found on this sheet.")
    region_inputs = [context.to_dict() for context in contexts]
    outputs: dict[str, dict] = {}
    created: list[DetectionRun] = []
    for key in keys:
        detector = get_detector(key)
        if detector is None:
            continue
        available, reason = detector.available()
        if not available:
            run = _store_run(
                sheet,
                key,
                detector.name,
                detector.version,
                status=DetectionRun.Status.UNAVAILABLE,
                config=options,
                region_inputs=region_inputs,
                candidates=[],
                diagnostics={"unavailable_reason": reason},
                metadata={"available": False, "unavailable_reason": reason, "ai_calls": 0, "ai_cost_usd": 0.0},
                duration_s=0.0,
                error=reason,
            )
            created.append(run)
            continue
        if key == "G":
            continue
        if key == "F" and not sheet.drawing.project.ai_enabled:
            reason = "AI detection needs explicit project consent (Project.ai_enabled is off)."
            run = _store_run(
                sheet,
                key,
                detector.name,
                detector.version,
                status=DetectionRun.Status.UNAVAILABLE,
                config=options,
                region_inputs=region_inputs,
                candidates=[],
                diagnostics={"unavailable_reason": reason},
                metadata={
                    "available": False,
                    "unavailable_reason": reason,
                    "ai_calls": 0,
                    "ai_cost_usd": 0.0,
                    "stopped_reason": "project_consent_required",
                },
                duration_s=0.0,
                error=reason,
            )
            created.append(run)
            continue
        detector_contexts = contexts_for_detector(key, contexts, options)
        if not detector_contexts:
            run = _store_run(
                sheet,
                key,
                detector.name,
                detector.version,
                status=DetectionRun.Status.COMPLETED,
                config=options,
                region_inputs=region_inputs,
                candidates=[],
                diagnostics={
                    "skipped_reason": "Detector D is raster/hybrid-only by default; this page is vector.",
                    "contexts_skipped": len(contexts),
                },
                metadata={"available": True, "skipped": True},
                duration_s=0.0,
            )
            created.append(run)
            outputs[key] = {
                "detector_key": key,
                "algorithm_version": detector.version,
                "candidates": [],
                "per_region": [],
                "duration_s": 0.0,
                "ai": {"ai_calls": 0, "ai_cost_usd": 0.0},
            }
            continue
        try:
            result = run_detector_on_contexts(detector, detector_contexts, options)
            outputs[key] = result
            run = _store_run(
                sheet,
                key,
                detector.name,
                detector.version,
                status=DetectionRun.Status.COMPLETED,
                config=options,
                region_inputs=region_inputs,
                candidates=result["candidates"],
                diagnostics=result["diagnostics"],
                metadata={
                    "available": True,
                    "ai": result["ai"],
                    "memory": result["memory"],
                    "manual_corrections_required": None,
                },
                duration_s=result["duration_s"],
            )
            created.append(run)
        except Exception as exc:
            run = _store_run(
                sheet,
                key,
                detector.name,
                detector.version,
                status=DetectionRun.Status.FAILED,
                config=options,
                region_inputs=region_inputs,
                candidates=[],
                diagnostics={},
                metadata={},
                duration_s=0.0,
                error=f"{type(exc).__name__}: {exc}",
            )
            created.append(run)
    if include_ensemble and len(outputs) >= 2:
        ensemble = EnsembleDetector()
        merge_started = time.perf_counter()
        merged_candidates: list[dict] = []
        diagnostics = {"clusters": 0, "merged_clusters": 0, "adjacent_kept_separate": 0, "conflicts": []}
        region_ids = [context.region_id for context in contexts]
        for region_id in region_ids:
            source_outputs = []
            for key, result in outputs.items():
                entry = next(
                    (row for row in result["per_region"] if row["region"]["region_id"] == region_id),
                    None,
                )
                source_outputs.append(
                    {
                        "detector_key": key,
                        "algorithm_version": result["algorithm_version"],
                        "candidates": entry["candidates"] if entry else [],
                    }
                )
            context = next((ctx for ctx in contexts if ctx.region_id == region_id), None)
            output = ensemble.merge(source_outputs, region=context, options=options)
            merged_candidates.extend(candidate.to_dict() for candidate in output.candidates)
            diagnostics["clusters"] += output.diagnostics.get("clusters", 0)
            diagnostics["merged_clusters"] += output.diagnostics.get("merged_clusters", 0)
            diagnostics["adjacent_kept_separate"] += output.diagnostics.get("adjacent_kept_separate", 0)
            diagnostics["conflicts"].extend(output.diagnostics.get("conflicts", []))
        merge_duration = time.perf_counter() - merge_started
        combo = ensemble_name or "+".join(outputs.keys())
        base_duration = sum(result["duration_s"] for result in outputs.values())
        base_ai_cost = sum(float(result["ai"].get("ai_cost_usd", 0.0) or 0.0) for result in outputs.values())
        run = _store_run(
            sheet,
            "G",
            f"Ensemble ({combo})",
            ensemble.version,
            status=DetectionRun.Status.COMPLETED,
            config={**options, "ensemble_of": list(outputs.keys())},
            region_inputs=region_inputs,
            candidates=merged_candidates,
            diagnostics=diagnostics,
            metadata={
                "available": True,
                "ai_calls": sum(int(result["ai"].get("ai_calls", 0) or 0) for result in outputs.values()),
                "ai_cost_usd": round(base_ai_cost, 6),
                "merge_duration_s": round(merge_duration, 4),
            },
            duration_s=round(base_duration + merge_duration, 4),
        )
        created.append(run)
    return [run_payload(run) for run in created]


def review_run(run: DetectionRun, annotation_set_id: str | None = None) -> dict:
    """Match a run's candidates against a reference annotation set (if any)."""
    drawing = run.sheet.drawing
    annotation_set = None
    if annotation_set_id:
        annotation_set = AnnotationSet.objects.filter(
            id=annotation_set_id, drawing=drawing
        ).first()
        if annotation_set is None:
            raise DetectorServiceError("Annotation set not found for this drawing.")
    else:
        annotation_set = (
            drawing.annotation_sets.filter(is_ground_truth=True).order_by("-updated_at").first()
            or drawing.annotation_sets.filter(origin__in=["human", "imported"]).order_by("-updated_at").first()
        )
    if annotation_set is None:
        return {
            "status": "unmeasured_no_reference_annotations",
            "annotation_set": None,
            "summary": {
                "true_positives": None,
                "false_positives": None,
                "false_negatives": None,
                "precision": None,
                "recall": None,
                "f1": None,
                "note": "No reference annotation version exists for this drawing; accuracy is unmeasured.",
            },
            "candidate_status": {},
            "missed_references": [],
        }
    from .metrics import evaluate_documents

    reference = annotation_services.export_payload(annotation_set)
    # Restrict to this sheet/page.
    ref_docs = []
    for document in reference.get("documents", []):
        pages = [
            page
            for page in document.get("pages", [])
            if int(page.get("page_number", 0)) == run.sheet.page_number
        ]
        if pages:
            ref_docs.append({**document, "pages": pages})
    reference = {**reference, "documents": ref_docs}
    format_value = ""
    if run.region_inputs:
        format_value = run.region_inputs[0].get("format", "")
    objects = [
        {
            "id": candidate["candidate_id"],
            "category": candidate["entity_category"],
            "geometry_type": "bbox",
            "bbox": candidate["bbox"],
            "classification_confirmed": True,
            "ambiguous": False,
            "source": "manual",
        }
        for candidate in (run.candidates or [])
    ]
    predictions = {
        "schema_version": 1,
        "kind": "grandee_predictions",
        "documents": [
            {
                "drawing_id": str(drawing.id),
                "filename": drawing.original_filename,
                "sha256": drawing.sha256,
                "project": drawing.project.name,
                "format": format_value,
                "pages": [
                    {
                        "page_number": run.sheet.page_number,
                        "objects": objects,
                        "regions": [],
                    }
                ],
            }
        ],
    }
    report = evaluate_documents(reference, predictions)
    duplicate_ids = {
        row["id"] for row in report.get("duplicate_predictions", []) if row.get("id")
    }
    candidate_status: dict[str, dict] = {}
    for match in report.get("matches", []):
        candidate_status[match["prediction_id"]] = {
            "status": "matched",
            "reference_id": match["reference_id"],
            "similarity": match["similarity"],
            "match_type": match["match_type"],
        }
    for row in report.get("unmatched_predictions", []):
        candidate_status[row["id"]] = {
            "status": "duplicate" if row["id"] in duplicate_ids else "false_positive",
            "reference_id": None,
        }
    # Reference objects missed by this run.
    missed = []
    for page in ref_docs[0]["pages"] if ref_docs else []:
        for obj in page.get("objects", []):
            missed.append(
                {
                    "id": obj.get("id"),
                    "category": obj.get("category"),
                    "bbox": obj.get("bbox"),
                    "segment": obj.get("segment"),
                    "tag": obj.get("tag", ""),
                    "ambiguous": obj.get("ambiguous", False),
                    "geometry_type": obj.get("geometry_type"),
                }
            )
    unmatched_ids = {row["id"] for row in report.get("unmatched_reference", [])}
    missed = [obj for obj in missed if obj["id"] in unmatched_ids]
    overall = report["overall"]
    return {
        "status": "measured",
        "annotation_set": {
            "id": str(annotation_set.id),
            "version_label": annotation_set.version_label,
            "is_ground_truth": annotation_set.is_ground_truth,
        },
        "summary": {
            "true_positives": overall["true_positives"],
            "false_positives": overall["false_positives"],
            "false_negatives": overall["false_negatives"],
            "precision": overall["precision"],
            "recall": overall["recall"],
            "f1": overall["f1"],
            "duplicate_predictions": overall["duplicate_predictions"],
        },
        "by_category": report.get("by_category", {}),
        "candidate_status": candidate_status,
        "missed_references": missed,
    }


def catalog() -> dict:
    return {
        "detectors": detector_catalog(),
        "ensemble_combinations": {
            name: members for name, members in ENSEMBLE_COMBINATIONS.items()
        },
    }
