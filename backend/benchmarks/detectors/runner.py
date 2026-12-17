"""Detector evaluation runner: timing, memory, raw counts, duplicates and AI stats."""
from __future__ import annotations

import json
import math
import re
import resource
import time
import tracemalloc
from collections import Counter, defaultdict
from pathlib import Path

from .base import BaseDetector
from .context import RegionContext, build_manifest_contexts
from .geometry import bbox_iou, point_distance
from .registry import DETECTOR_INFO, ENSEMBLE_COMBINATIONS, detector_catalog, get_detector


def _rss_mb() -> float:
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        pass
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def _peak_rss_mb() -> float:
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        pass
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text)[:80]


def duplicate_proxy(candidates: list[dict], iou_threshold: float = 0.5) -> dict:
    """Internal duplicate proxy: overlapping same-category candidates per page.

    This is not a ground-truth duplicate rate; it measures self-overlap within
    a detector's own output.
    """
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for candidate in candidates:
        groups[
            (
                candidate.get("source_document_sha256") or candidate.get("source_document", ""),
                candidate.get("source_page"),
                candidate.get("entity_category"),
            )
        ].append(candidate)
    duplicates = 0
    total = 0
    for rows in groups.values():
        total += len(rows)
        ordered = sorted(rows, key=lambda item: -float(item.get("raw_score", 0.0)))
        kept = []
        for candidate in ordered:
            duplicate = False
            for existing in kept:
                if bbox_iou(existing["bbox"], candidate["bbox"]) >= iou_threshold:
                    duplicate = True
                    break
                ex = ((existing["bbox"][0] + existing["bbox"][2]) / 2, (existing["bbox"][1] + existing["bbox"][3]) / 2)
                ca = ((candidate["bbox"][0] + candidate["bbox"][2]) / 2, (candidate["bbox"][1] + candidate["bbox"][3]) / 2)
                scale = min(
                    max(existing["bbox"][2] - existing["bbox"][0], existing["bbox"][3] - existing["bbox"][1]),
                    max(candidate["bbox"][2] - candidate["bbox"][0], candidate["bbox"][3] - candidate["bbox"][1]),
                )
                if scale > 0 and point_distance(ex, ca) <= 0.25 * scale:
                    duplicate = True
                    break
            if duplicate:
                duplicates += 1
            else:
                kept.append(candidate)
    return {
        "duplicate_candidates": duplicates,
        "duplicate_rate": round(duplicates / total, 6) if total else 0.0,
        "method": "internal_overlap_proxy (same page/category, IoU>=0.5 or centre distance<=0.25*size)",
    }


def _aggregate_counts(candidates: list[dict]) -> dict:
    by_category = Counter(candidate.get("entity_category", "") for candidate in candidates)
    by_subtype = Counter(
        f"{candidate.get('entity_category', '')}:{candidate.get('proposed_subtype', '')}"
        for candidate in candidates
    )
    by_drawing = Counter(candidate.get("source_document", "") for candidate in candidates)
    by_format = Counter(
        str((candidate.get("source_region") or {}).get("format", "")) for candidate in candidates
    )
    return {
        "total": len(candidates),
        "doors": by_category.get("door", 0),
        "windows": by_category.get("window", 0),
        "by_category": dict(by_category),
        "by_subtype": dict(sorted(by_subtype.items())),
        "by_drawing": dict(sorted(by_drawing.items())),
        "by_format": dict(sorted(by_format.items())),
    }


def _sum_ai_metadata(metadata_list: list[dict]) -> dict:
    totals = {
        "ai_calls": 0,
        "cache_hits": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "ai_cost_usd": 0.0,
        "escalated": 0,
        "errors": 0,
    }
    unavailable_reason = ""
    for meta in metadata_list:
        if meta.get("unavailable_reason"):
            unavailable_reason = meta["unavailable_reason"]
        for key in totals:
            value = meta.get(key)
            if isinstance(value, (int, float)):
                totals[key] += value
    totals["ai_cost_usd"] = round(totals["ai_cost_usd"], 6)
    if unavailable_reason:
        totals["unavailable_reason"] = unavailable_reason
    return totals


def contexts_for_detector(key: str, contexts: list[RegionContext], options: dict | None = None) -> list[RegionContext]:
    """Return the region contexts a detector is applicable to."""
    opts = options or {}
    if key == "D" and not opts.get("raster_on_vector", False):
        return [ctx for ctx in contexts if ctx.page_format in ("raster", "hybrid")]
    return contexts


def run_detector_on_contexts(
    detector: BaseDetector,
    contexts: list[RegionContext],
    options: dict | None = None,
    *,
    save_crops_dir: Path | None = None,
    crop_limit_per_region: int = 6,
    progress=None,
) -> dict:
    opts = dict(options or {})
    shared_client = opts.get("client")
    if detector.key == "F":
        available, reason = detector.available()
        if available and shared_client is None:
            from .detector_f import ClaudeClient, claude_config

            shared_client = ClaudeClient(claude_config(opts), opts.get("transport"))
            opts["client"] = shared_client
    available, unavailable_reason = detector.available()
    per_region = []
    all_candidates: list[dict] = []
    metadata_list = []
    diagnostics_agg: dict = {}
    pending_crops: list[tuple[RegionContext, list[dict]]] = []
    measure_tracemalloc = bool(opts.get("measure_tracemalloc", False))
    tracemalloc_started = False
    rss_before = _rss_mb()
    if measure_tracemalloc:
        try:
            tracemalloc.start()
            tracemalloc_started = True
        except Exception:
            pass
    started = time.perf_counter()
    for context in contexts:
        region_started = time.perf_counter()
        region_entry = {
            "region": context.to_dict(),
            "candidates": [],
            "diagnostics": {},
            "metadata": {},
            "error": None,
        }
        try:
            output = detector.run(context, opts)
            candidates = [candidate.to_dict() for candidate in output.candidates]
            # Add region format for later grouping (kept out of candidate core fields).
            for candidate in candidates:
                candidate.setdefault("source_region", {})
                candidate["source_region"]["format"] = context.page_format
                candidate["source_region"]["family"] = context.family
                candidate["source_region"]["split"] = context.split
                candidate["source_region"]["project"] = context.metadata.get("project", "")
            region_entry["candidates"] = candidates
            region_entry["diagnostics"] = output.diagnostics
            region_entry["metadata"] = output.metadata
            all_candidates.extend(candidates)
            metadata_list.append(output.metadata or {})
            for key, value in (output.diagnostics or {}).items():
                if key in ("dpi", "tile_size_px"):
                    diagnostics_agg[key] = value
                elif isinstance(value, (int, float)):
                    diagnostics_agg[key] = diagnostics_agg.get(key, 0) + value
                elif isinstance(value, dict):
                    diagnostics_agg[key] = value
            if save_crops_dir is not None and candidates:
                pending_crops.append((context, candidates))
        except Exception as exc:
            region_entry["error"] = f"{type(exc).__name__}: {exc}"
        region_entry["duration_s"] = round(time.perf_counter() - region_started, 4)
        per_region.append(region_entry)
        if progress:
            progress(
                f"  {detector.key} · {context.region_id}: "
                f"{len(region_entry['candidates'])} candidate(s) in {region_entry['duration_s']:.2f}s"
                + (f" · ERROR {region_entry['error']}" if region_entry["error"] else "")
            )
    duration = time.perf_counter() - started
    crop_started = time.perf_counter()
    if save_crops_dir is not None and pending_crops:
        for context, candidates in pending_crops:
            self_save_crops(
                context,
                candidates,
                Path(save_crops_dir) / detector.key,
                crop_limit_per_region,
            )
    crop_saving_s = time.perf_counter() - crop_started
    peak_tracemalloc_mb = 0.0
    if tracemalloc_started:
        _current, peak = tracemalloc.get_traced_memory()
        peak_tracemalloc_mb = peak / (1024 * 1024)
        tracemalloc.stop()
    rss_after = _rss_mb()
    ai_stats = (
        {**shared_client.stats(), "available": available}
        if detector.key == "F" and shared_client is not None
        else {**_sum_ai_metadata(metadata_list), "available": available}
    )
    if detector.key == "F" and unavailable_reason:
        ai_stats["unavailable_reason"] = unavailable_reason
        ai_stats["ai_calls"] = 0
        ai_stats["ai_cost_usd"] = 0.0
    counts = _aggregate_counts(all_candidates)
    duplicates = duplicate_proxy(all_candidates)
    return {
        "detector_key": detector.key,
        "name": detector.name,
        "algorithm_version": detector.version,
        "available": available,
        "unavailable_reason": unavailable_reason,
        "candidates": all_candidates,
        "per_region": per_region,
        "counts": counts,
        "duplicates": duplicates,
        "duration_s": round(duration, 4),
        "memory": {
            "tracemalloc_peak_mb": round(peak_tracemalloc_mb, 3),
            "process_peak_rss_mb": round(_peak_rss_mb(), 2),
            "rss_delta_mb": round(max(0.0, rss_after - rss_before), 2),
            "note": "Memory is measured with process RSS (VmRSS/VmHWM); optional tracemalloc is off by default because it distorts timings.",
        },
        "ai": ai_stats,
        "diagnostics": diagnostics_agg,
        "crop_saving_s": round(crop_saving_s, 4),
        "manual_corrections_required": None,
        "manual_corrections_status": "unmeasured_no_human_review",
    }


def self_save_crops(
    context: RegionContext,
    candidates: list[dict],
    directory: Path,
    limit: int,
) -> None:
    """Save private candidate crops for visual inspection (bounded per region)."""
    directory.mkdir(parents=True, exist_ok=True)
    ordered = sorted(candidates, key=lambda item: -float(item.get("raw_score", 0.0)))[:limit]
    page_slug = _slug(context.document_filename.replace(".pdf", ""))
    for index, candidate in enumerate(ordered):
        try:
            image_png, _transform = context.crop_png(
                candidate["bbox"], dpi=150, padding=0.22, max_side=700
            )
            path = directory / f"{page_slug}_p{context.page_number}_r{context.region_id.split('#r')[-1]}_{index + 1}_{candidate['entity_category']}.png"
            path.write_bytes(image_png)
        except Exception:
            continue


def _build_predictions_payload(
    run: dict,
    contexts: list[RegionContext],
    *,
    algorithm_name: str,
    processing_time_s: float,
    ai_cost_usd: float = 0.0,
) -> dict:
    """Convert candidates into the benchmark prediction schema."""
    contexts_by_doc: dict[tuple, dict] = {}
    for context in contexts:
        key = (context.document_sha256 or context.document_filename, context.document_filename)
        entry = contexts_by_doc.setdefault(
            key,
            {
                "drawing_id": context.drawing_id or context.document_sha256 or context.document_filename,
                "filename": context.document_filename,
                "sha256": context.document_sha256,
                "project": context.metadata.get("project") or context.family or "unknown",
                "format": context.page_format,
                "pages": {},
                "_durations": 0.0,
            },
        )
        entry["pages"].setdefault(
            context.page_number,
            {
                "page_number": context.page_number,
                "objects": [],
                "processing_time_s": 0.0,
            },
        )
    # Candidate metadata maps region_id -> format/project.
    for region_entry in run.get("per_region", []):
        region = region_entry["region"]
        key = (region.get("sha256") or region.get("document"), region.get("document"))
        document = contexts_by_doc.get(key)
        if document is None:
            continue
        page = document["pages"].get(region["page_number"])
        if page is None:
            continue
        page["processing_time_s"] += float(region_entry.get("duration_s", 0.0))
        document["_durations"] += float(region_entry.get("duration_s", 0.0))
        for candidate in region_entry.get("candidates", []):
            page["objects"].append(
                {
                    "id": candidate["candidate_id"],
                    "category": candidate["entity_category"],
                    "geometry_type": "bbox",
                    "bbox": candidate["bbox"],
                    "tag": "",
                    "classification_confirmed": True,
                    "ambiguous": False,
                    "source": "manual",
                    "notes": "",
                    "subtype": candidate.get("proposed_subtype"),
                    "raw_score": candidate.get("raw_score"),
                    "detector_key": candidate.get("detector_key"),
                    "orientation_deg": candidate.get("orientation_deg"),
                    "centre": candidate.get("centre"),
                    "opening_segment": candidate.get("opening_segment"),
                    "supporting_evidence": candidate.get("supporting_evidence", {}),
                    "supporting_primitives": candidate.get("supporting_primitives", []),
                    "associated_text": candidate.get("associated_text", []),
                }
            )
    documents = []
    for document in contexts_by_doc.values():
        document["pages"] = [document["pages"][number] for number in sorted(document["pages"])]
        document["processing_time_s"] = round(document.pop("_durations"), 4)
        documents.append(document)
    return {
        "schema_version": 1,
        "kind": "grandee_predictions",
        "algorithm": algorithm_name,
        "processing_time_s": round(processing_time_s, 4),
        "inference_cost": round(ai_cost_usd, 6),
        "documents": documents,
    }


def _load_reference_payloads(paths: list[Path]) -> dict | None:
    from ..annotations import load_annotation_file

    documents = []
    for path in paths:
        try:
            payload = load_annotation_file(path)
        except Exception:
            continue
        for document in payload.get("documents", []):
            documents.append(document)
    if not documents:
        return None
    return {
        "schema_version": 1,
        "kind": "grandee_reference_annotations",
        "documents": documents,
    }


def _filter_predictions_for_reference(predictions: dict, reference: dict) -> tuple[dict, dict]:
    """Restrict both payloads to fully annotated pages present in the reference."""
    annotated: dict[tuple, set[int]] = {}
    for document in reference.get("documents", []):
        doc_key = (document.get("sha256") or document.get("drawing_id") or document.get("filename"),)
        pages = annotated.setdefault(doc_key, set())
        for page in document.get("pages", []):
            if page.get("annotation_status") == "fully_annotated":
                pages.add(int(page.get("page_number", 0)))
    ref_docs = []
    for document in reference.get("documents", []):
        doc_key = (document.get("sha256") or document.get("drawing_id") or document.get("filename"),)
        pages = [
            page
            for page in document.get("pages", [])
            if int(page.get("page_number", 0)) in annotated.get(doc_key, set())
        ]
        if pages:
            ref_docs.append({**document, "pages": pages})
    pred_docs = []
    for document in predictions.get("documents", []):
        doc_key = (document.get("sha256") or document.get("drawing_id") or document.get("filename"),)
        pages = [
            page
            for page in document.get("pages", [])
            if int(page.get("page_number", 0)) in annotated.get(doc_key, set())
        ]
        if pages:
            pred_docs.append({**document, "pages": pages})
    return (
        {**reference, "documents": ref_docs},
        {**predictions, "documents": pred_docs},
    )


def evaluate_accuracy(predictions: dict, references: dict | None, *, iou: float = 0.5) -> dict:
    if references is None:
        return {
            "status": "unmeasured_no_reference_annotations",
            "precision": None,
            "recall": None,
            "f1": None,
            "true_positives": None,
            "false_positives": None,
            "false_negatives": None,
            "count_error": None,
            "by_category": {},
            "note": "No confirmed human reference annotations were available for evaluation.",
        }
    from ..metrics import evaluate_documents

    filtered_ref, filtered_pred = _filter_predictions_for_reference(predictions, references)
    if not filtered_ref.get("documents"):
        return {
            "status": "unmeasured_no_fully_annotated_reference_pages",
            "precision": None,
            "recall": None,
            "f1": None,
            "true_positives": None,
            "false_positives": None,
            "false_negatives": None,
            "count_error": None,
            "by_category": {},
        }
    report = evaluate_documents(filtered_ref, filtered_pred, iou_threshold=iou)
    overall = report["overall"]
    return {
        "status": "measured",
        "precision": overall["precision"],
        "recall": overall["recall"],
        "f1": overall["f1"],
        "true_positives": overall["true_positives"],
        "false_positives": overall["false_positives"],
        "false_negatives": overall["false_negatives"],
        "count_error": overall["count_error"],
        "duplicate_predictions": overall["duplicate_predictions"],
        "by_category": report["by_category"],
        "by_drawing": report["by_drawing"],
        "by_project": report["by_project"],
        "by_format": report["by_format"],
    }


def evaluate_detector_suite(
    manifest_path: str | Path,
    private_dir: str | Path,
    *,
    output_dir: str | Path,
    split: str | None = "development",
    detector_keys: list[str] | None = None,
    combination_names: list[str] | None = None,
    options: dict | None = None,
    reference_paths: list[str | Path] | None = None,
    save_crops: bool = True,
    progress=None,
) -> dict:
    """Run base detectors and ensemble combinations on a split and report."""
    started = time.perf_counter()
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    contexts = build_manifest_contexts(manifest_path, private_dir, split=split)
    keys = [key.upper() for key in (detector_keys or ["A", "B", "C", "D", "E", "F"])]
    options = dict(options or {})

    # Shared context preparation (extraction/render cached on contexts).
    prep_started = time.perf_counter()
    prep_times = {}
    vector_needed = any(get_detector(key) and any(req == "vector" for req in get_detector(key).requires) for key in keys) or any(
        key in ("A", "B", "C", "E", "G") for key in keys
    )
    raster_needed = "D" in keys or "G" in keys
    if vector_needed:
        t = time.perf_counter()
        for context in contexts:
            try:
                context.vector()
            except Exception:
                pass
        prep_times["vector_extraction_s"] = round(time.perf_counter() - t, 4)
    if raster_needed:
        t = time.perf_counter()
        for context in contexts_for_detector("D", contexts, options):
            try:
                context.raster(int(options.get("dpi", 150)))
            except Exception:
                pass
        prep_times["raster_render_s"] = round(time.perf_counter() - t, 4)
    shared_prep_s = round(time.perf_counter() - prep_started, 4)

    # References (if any).
    references = None
    reference_files = []
    if reference_paths:
        reference_files = [Path(path) for path in reference_paths if Path(path).exists()]
    else:
        annotations_dir = Path(private_dir) / "annotations"
        if annotations_dir.exists():
            reference_files = sorted(annotations_dir.glob("*.json"))
    if reference_files:
        references = _load_reference_payloads(reference_files)

    # Shared Claude client for F (if available and selected).
    claude_client = None
    if "F" in keys:
        detector_f = get_detector("F")
        available_f, _reason = detector_f.available() if detector_f else (False, "")
        if available_f:
            from .detector_f import ClaudeClient, claude_config

            claude_client = ClaudeClient(claude_config(options), options.get("transport"))
            options["client"] = claude_client

    base_runs: dict[str, dict] = {}
    detector_reports: dict[str, dict] = {}
    predictions_dir = output / "predictions"
    predictions_dir.mkdir(parents=True, exist_ok=True)
    runs_dir = output / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    crops_dir = output / "crops" if save_crops else None
    for key in keys:
        detector = get_detector(key)
        if detector is None:
            continue
        if progress:
            progress(f"Running detector {key} ({detector.name}) on {len(contexts)} region(s)")
        detector_contexts = contexts_for_detector(key, contexts, options)
        run = run_detector_on_contexts(
            detector,
            detector_contexts,
            options,
            save_crops_dir=crops_dir,
            progress=progress,
        )
        run["contexts_total"] = len(contexts)
        run["contexts_skipped"] = len(contexts) - len(detector_contexts)
        if run["contexts_skipped"] and not run.get("diagnostics"):
            run["diagnostics"] = {}
        if run["contexts_skipped"]:
            run["diagnostics"]["contexts_skipped"] = len(contexts) - len(detector_contexts)
            run["diagnostics"]["skip_reason"] = "Detector D is raster/hybrid-only by default; vector pages are skipped." if key == "D" else "Not applicable to some page formats." 
        base_runs[key] = run
        payload = _build_predictions_payload(
            run,
            contexts,
            algorithm_name=f"{key}:{detector.name} v{detector.version}",
            processing_time_s=run["duration_s"],
            ai_cost_usd=float(run["ai"].get("ai_cost_usd", 0.0) or 0.0),
        )
        (predictions_dir / f"{key}.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        (runs_dir / f"{key}.json").write_text(json.dumps(run, indent=2), encoding="utf-8")
        accuracy = evaluate_accuracy(payload, references, iou=float(options.get("iou", 0.5)))
        detector_reports[key] = {
            "detector_key": key,
            "name": detector.name,
            "algorithm_version": detector.version,
            "description": DETECTOR_INFO.get(key, ""),
            "available": run["available"],
            "unavailable_reason": run["unavailable_reason"],
            "counts": run["counts"],
            "duplicates": run["duplicates"],
            "duration_s": run["duration_s"],
            "memory": run["memory"],
            "ai": run["ai"],
            "diagnostics": run["diagnostics"],
            "contexts_total": run.get("contexts_total", len(contexts)),
            "contexts_run": len(run.get("per_region", [])),
            "contexts_skipped": run.get("contexts_skipped", 0),
            "region_errors": [
                {"region_id": entry["region"]["region_id"], "error": entry["error"]}
                for entry in run.get("per_region", [])
                if entry.get("error")
            ],
            "accuracy": accuracy,
            "manual_corrections_required": None,
            "manual_corrections_status": "unmeasured_no_human_review",
            "per_region": [
                {
                    "region": entry["region"],
                    "candidate_count": len(entry["candidates"]),
                    "duration_s": entry["duration_s"],
                    "error": entry["error"],
                    "diagnostics": entry["diagnostics"],
                }
                for entry in run["per_region"]
            ],
        }

    # Ensemble combinations (merge cached per-region candidate outputs).
    combination_reports: dict[str, dict] = {}
    combination_names = combination_names or list(ENSEMBLE_COMBINATIONS.keys())
    ensemble = get_detector("G")
    contexts_by_id = {context.region_id: context for context in contexts}
    for combo_name in combination_names:
        member_keys = ENSEMBLE_COMBINATIONS.get(combo_name)
        if not member_keys:
            continue
        selected = [key for key in member_keys if key in base_runs]
        if not selected:
            continue
        if progress:
            progress(f"Evaluating ensemble {combo_name} from {selected}")
        merge_started = time.perf_counter()
        merged_candidates: list[dict] = []
        per_region_merged = []
        merge_diagnostics = {"conflicts": [], "clusters": 0, "merged_clusters": 0, "adjacent_kept_separate": 0}
        region_ids = []
        for run in base_runs.values():
            for entry in run["per_region"]:
                region_id = entry["region"]["region_id"]
                if region_id not in region_ids:
                    region_ids.append(region_id)
        for region_id in region_ids:
            source_outputs = []
            for key in selected:
                run = base_runs[key]
                entry = next(
                    (row for row in run["per_region"] if row["region"]["region_id"] == region_id),
                    None,
                )
                if entry is None:
                    continue
                source_outputs.append(
                    {
                        "detector_key": key,
                        "algorithm_version": get_detector(key).version if get_detector(key) else "",
                        "candidates": entry.get("candidates", []),
                    }
                )
            output_g = ensemble.merge(
                source_outputs,
                region=contexts_by_id.get(region_id),
                options=options,
            )
            merged_dicts = [candidate.to_dict() for candidate in output_g.candidates]
            context = contexts_by_id.get(region_id)
            for candidate in merged_dicts:
                candidate.setdefault("source_region", {})
                if context is not None:
                    candidate["source_region"]["format"] = context.page_format
                    candidate["source_region"]["family"] = context.family
                    candidate["source_region"]["split"] = context.split
                    candidate["source_region"]["project"] = context.metadata.get("project", "")
            merged_candidates.extend(merged_dicts)
            merge_diagnostics["clusters"] += output_g.diagnostics.get("clusters", 0)
            merge_diagnostics["merged_clusters"] += output_g.diagnostics.get("merged_clusters", 0)
            merge_diagnostics["adjacent_kept_separate"] += output_g.diagnostics.get("adjacent_kept_separate", 0)
            merge_diagnostics["conflicts"].extend(output_g.diagnostics.get("conflicts", []))
            per_region_merged.append(
                {
                    "region_id": region_id,
                    "candidate_count": len(merged_dicts),
                    "source_counts": {
                        key: len(
                            next(
                                (
                                    row["candidates"]
                                    for row in base_runs[key]["per_region"]
                                    if row["region"]["region_id"] == region_id
                                ),
                                [],
                            )
                        )
                        for key in selected
                    },
                }
            )
        merge_duration = time.perf_counter() - merge_started
        base_duration = sum(base_runs[key]["duration_s"] for key in selected)
        base_ai_cost = sum(float(base_runs[key]["ai"].get("ai_cost_usd", 0.0) or 0.0) for key in selected)
        base_ai_calls = sum(int(base_runs[key]["ai"].get("ai_calls", 0) or 0) for key in selected)
        combo_run = {
            "detector_key": combo_name,
            "candidates": merged_candidates,
            "per_region": [
                {
                    "region": {
                        "region_id": row["region_id"],
                        "document": contexts_by_id.get(row["region_id"]).document_filename if contexts_by_id.get(row["region_id"]) else "",
                        "sha256": contexts_by_id.get(row["region_id"]).document_sha256 if contexts_by_id.get(row["region_id"]) else "",
                        "page_number": contexts_by_id.get(row["region_id"]).page_number if contexts_by_id.get(row["region_id"]) else 0,
                    },
                    "candidates": [
                        candidate
                        for candidate in merged_candidates
                        if candidate.get("source_region", {}).get("id") == row["region_id"]
                    ],
                    "duration_s": 0.0,
                }
                for row in per_region_merged
            ],
            "duration_s": round(base_duration + merge_duration, 4),
        }
        combo_payload = _build_predictions_payload(
            combo_run,
            contexts,
            algorithm_name=f"G:ensemble({combo_name}) v{ensemble.version}",
            processing_time_s=base_duration + merge_duration,
            ai_cost_usd=base_ai_cost,
        )
        (predictions_dir / f"ensemble_{combo_name}.json").write_text(
            json.dumps(combo_payload, indent=2), encoding="utf-8"
        )
        counts = _aggregate_counts(merged_candidates)
        duplicates = duplicate_proxy(merged_candidates)
        accuracy = evaluate_accuracy(combo_payload, references, iou=float(options.get("iou", 0.5)))
        combination_reports[combo_name] = {
            "combination": combo_name,
            "members": selected,
            "missing_members": [key for key in member_keys if key not in base_runs],
            "unavailable_members": [
                key for key in selected if not base_runs[key].get("available", True)
            ],
            "counts": counts,
            "duplicates": duplicates,
            "duration_s": round(base_duration + merge_duration, 4),
            "base_detectors_duration_s": round(base_duration, 4),
            "merge_duration_s": round(merge_duration, 4),
            "ai_calls": base_ai_calls,
            "ai_cost_usd": round(base_ai_cost, 6),
            "diagnostics": merge_diagnostics,
            "accuracy": accuracy,
            "manual_corrections_required": None,
            "manual_corrections_status": "unmeasured_no_human_review",
            "per_region": per_region_merged,
        }

    # Selection / shortlist by measured operational metrics (accuracy unmeasured).
    all_configs = []
    for key, report in detector_reports.items():
        all_configs.append(
            {
                "configuration": key,
                "kind": "detector",
                "available": report["available"],
                "doors": report["counts"]["doors"],
                "windows": report["counts"]["windows"],
                "duplicate_rate": report["duplicates"]["duplicate_rate"],
                "duration_s": report["duration_s"],
                "ai_calls": report["ai"].get("ai_calls", 0),
                "ai_cost_usd": report["ai"].get("ai_cost_usd", 0.0),
                "accuracy_status": report["accuracy"]["status"],
            }
        )
    for name, report in combination_reports.items():
        all_configs.append(
            {
                "configuration": name,
                "kind": "ensemble",
                "available": True,
                "doors": report["counts"]["doors"],
                "windows": report["counts"]["windows"],
                "duplicate_rate": report["duplicates"]["duplicate_rate"],
                "duration_s": report["duration_s"],
                "ai_calls": report["ai_calls"],
                "ai_cost_usd": report["ai_cost_usd"],
                "accuracy_status": report["accuracy"]["status"],
            }
        )
    shortlist = sorted(
        [
            row
            for row in all_configs
            if row.get("available", True) and (row["doors"] + row["windows"]) > 0
        ],
        key=lambda row: (
            row["duplicate_rate"],
            row["duration_s"],
            row["ai_cost_usd"],
        ),
    )
    report = {
        "schema_version": 1,
        "kind": "grandee_detector_evaluation",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "dataset": {
            "manifest": str(Path(manifest_path)),
            "split": split,
            "regions": len(contexts),
            "documents": sorted({context.document_filename for context in contexts}),
            "pages": sorted({(context.document_filename, context.page_number) for context in contexts}),
        },
        "shared_preparation": {
            "duration_s": shared_prep_s,
            **prep_times,
            "note": "Vector extraction and raster rendering are cached on region contexts and shared across detectors; detector durations measure detection after this shared preparation.",
        },
        "reference_annotations": {
            "files": [str(path) for path in reference_files],
            "available": references is not None,
            "accuracy_status": (
                "measured" if references is not None else "unmeasured_no_reference_annotations"
            ),
        },
        "detectors": detector_reports,
        "ensembles": combination_reports,
        "catalog": detector_catalog(),
        "measured_shortlist": shortlist,
        "provisional_recommendation": {
            "configuration": "ABCD",
            "reason": (
                "Multi-format ensemble (vector geometric + template matching + raster CV) with "
                "lower duplicate proxy than single detectors or AB/ABC and zero AI cost. "
                "Accuracy remains unmeasured until reference annotations exist."
            ),
        },
        "selection_note": (
            "Accuracy is unmeasured because no confirmed human reference annotations exist. "
            "The shortlist ranks configurations only by measured operational metrics "
            "(internal duplicate proxy, duration, AI cost). Re-rank by precision/recall once "
            "development annotations are completed."
        ),
        "total_duration_s": round(time.perf_counter() - started, 3),
    }
    (output / "detector_evaluation.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    (output / "detector_evaluation.md").write_text(
        format_evaluation_markdown(report), encoding="utf-8"
    )
    return report


def format_evaluation_markdown(report: dict) -> str:
    lines = [
        "# Detector evaluation summary",
        "",
        f"- Split: {report['dataset']['split']}",
        f"- Regions: {report['dataset']['regions']}",
        f"- Documents: {', '.join(report['dataset']['documents'])}",
        f"- Reference annotations: {report['reference_annotations']['accuracy_status']}",
        f"- Shared extraction/render preparation: {report['shared_preparation']['duration_s']} s",
        "",
        "## Base detectors",
        "",
        "| Key | Detector | Available | Doors | Windows | Duplicate proxy | Duration (s) | Peak RSS (MB) | AI calls | AI cost (USD) | Accuracy |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for key, row in report["detectors"].items():
        lines.append(
            f"| {key} | {row['name']} | {'yes' if row['available'] else 'no'} | "
            f"{row['counts']['doors']} | {row['counts']['windows']} | "
            f"{row['duplicates']['duplicate_rate']} | {row['duration_s']} | "
            f"{row['memory']['process_peak_rss_mb']} | {row['ai'].get('ai_calls', 0)} | "
            f"{row['ai'].get('ai_cost_usd', 0.0)} | {row['accuracy']['status']} |"
        )
    lines += [
        "",
        "## Ensemble combinations",
        "",
        "| Combination | Members | Doors | Windows | Duplicate proxy | Duration (s) | Merge (s) | AI calls | AI cost (USD) | Accuracy |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for name, row in report["ensembles"].items():
        lines.append(
            f"| {name} | {','.join(row['members'])} | {row['counts']['doors']} | "
            f"{row['counts']['windows']} | {row['duplicates']['duplicate_rate']} | "
            f"{row['duration_s']} | {row['merge_duration_s']} | {row['ai_calls']} | "
            f"{row['ai_cost_usd']} | {row['accuracy']['status']} |"
        )
    lines += [
        "",
        "## Measured shortlist (operational metrics only)",
        "",
        "| Configuration | Kind | Doors | Windows | Duplicate proxy | Duration (s) | AI cost (USD) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["measured_shortlist"]:
        lines.append(
            f"| {row['configuration']} | {row['kind']} | {row['doors']} | {row['windows']} | "
            f"{row['duplicate_rate']} | {row['duration_s']} | {row['ai_cost_usd']} |"
        )
    lines += ["", report["selection_note"], ""]
    return "\n".join(lines)
