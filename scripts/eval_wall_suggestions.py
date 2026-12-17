#!/usr/bin/env python3
"""Anonymised evaluation of Stage 4A wall suggestions on private drawings.

Reads the private dataset manifest (git-ignored ``private/``) and reports one
row per document using only anonymous labels (P01, P02, ...), so no private
filename or drawing content is copied into tracked documentation.

Usage (from backend/ so Django and the venv are available):
    .venv/bin/python ../scripts/eval_wall_suggestions.py \
        --manifest ../private/analysis/dataset_manifest.json \
        --output ../private/benchmarks/wall_eval.json \
        --memory
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import tracemalloc
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", default="../private/analysis/dataset_manifest.json")
    parser.add_argument("--private-dir", default="../private")
    parser.add_argument("--output", default="../private/benchmarks/wall_eval.json")
    parser.add_argument("--labels", default="", help="Comma-separated anonymous labels to run (default: all)")
    parser.add_argument("--memory", action="store_true", help="Measure tracemalloc peak per sheet")
    args = parser.parse_args()

    backend_dir = Path(__file__).resolve().parents[1] / "backend"
    sys.path.insert(0, str(backend_dir))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "grandee.settings")
    import django

    django.setup()
    from benchmarks.detectors.vector_geometry import clear_page_vector_cache, extract_page_vector
    from core.services import wall_detection

    manifest = json.loads(Path(args.manifest).read_text())
    wanted = {label.strip() for label in args.labels.split(",") if label.strip()}
    rows = []
    for index, doc in enumerate(manifest.get("documents", [])):
        label = f"P{index + 1:02d}"
        if wanted and label not in wanted:
            continue
        pages = doc.get("pages") or [{}]
        page = pages[0]
        regions = page.get("plan_regions") or []
        eligible = page.get("eligible_detection_regions") or []
        region = regions[0]["bbox"] if regions and regions[0].get("bbox") else (eligible[0] if eligible else None)
        path = Path(args.private_dir) / doc["filename"]
        if not path.exists():
            rows.append({"label": label, "error": "file missing"})
            continue
        data = path.read_bytes()
        clear_page_vector_cache()
        if args.memory:
            tracemalloc.start()
        t0 = time.perf_counter()
        try:
            vector = extract_page_vector(data, 1, use_cache=False)
        except Exception as exc:  # pragma: no cover - defensive on damaged PDFs
            if args.memory:
                tracemalloc.stop()
            rows.append({"label": label, "error": str(exc)})
            continue
        cold_extract = time.perf_counter() - t0
        t1 = time.perf_counter()
        result = wall_detection.detect_wall_candidates(vector, frame=vector.frame, region=region)
        cold_detect = time.perf_counter() - t1
        peak_mb = None
        if args.memory:
            _current, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            peak_mb = round(peak / 1048576, 3)
        t2 = time.perf_counter()
        cached_vector = extract_page_vector(data, 1, use_cache=True)
        warm_extract = time.perf_counter() - t2
        t3 = time.perf_counter()
        result2 = wall_detection.detect_wall_candidates(cached_vector, frame=cached_vector.frame, region=region)
        warm_detect = time.perf_counter() - t3
        rows.append(
            {
                "label": label,
                "classification": page.get("classification"),
                "lines": len(vector.lines),
                "curves": len(vector.curves),
                "texts": len(vector.texts),
                "status": result["status"],
                "counts": result["counts"],
                "bands": result["bands"],
                "warnings": result["warnings"],
                "candidate_samples": [
                    {
                        "angle_deg": row["orientation_deg"],
                        "length_pt": row["length_pt"],
                        "separation_pt": row["separation_pt"],
                        "ambiguous": row["ambiguous"],
                        "reasons": row["ambiguous_reasons"],
                        "gaps": len(row["evidence"].get("gaps", [])),
                        "openings": len(row["evidence"].get("openings", [])),
                    }
                    for row in result["candidates"][:5]
                ],
                "cold_extract_s": round(cold_extract, 3),
                "cold_detect_s": round(cold_detect, 3),
                "warm_extract_s": round(warm_extract, 4),
                "warm_detect_s": round(warm_detect, 3),
                "peak_tracemalloc_mb": peak_mb,
                "deterministic": [row["candidate_id"] for row in result["candidates"]]
                == [row["candidate_id"] for row in result2["candidates"]],
            }
        )
        print(label, rows[-1].get("classification"), "status", result["status"], "candidates", result["counts"]["candidates"], flush=True)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(rows, indent=2))
    print(f"wrote {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
