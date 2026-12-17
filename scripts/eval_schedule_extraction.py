#!/usr/bin/env python3
"""Anonymised Stage 4D schedule extraction check on private schedule PDFs.

Extraction only; no plan reconciliation is attempted or claimed. Private file
names and text content are not written to the output; only anonymous labels and
counts/field metadata are reported.

Usage (from backend/):
    .venv/bin/python ../scripts/eval_schedule_extraction.py \
        --manifest ../private/analysis/dataset_manifest.json \
        --private-dir ../private --output ../private/benchmarks/schedule_eval.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", default="../private/analysis/dataset_manifest.json")
    parser.add_argument("--private-dir", default="../private")
    parser.add_argument("--output", default="../private/benchmarks/schedule_eval.json")
    parser.add_argument("--labels", default="")
    args = parser.parse_args()
    backend = Path(__file__).resolve().parents[1] / "backend"
    sys.path.insert(0, str(backend))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "grandee.settings")
    import django

    django.setup()
    from benchmarks.detectors.vector_geometry import extract_page_vector
    from core.services import schedule_extraction

    manifest = json.loads(Path(args.manifest).read_text())
    wanted = {label.strip() for label in args.labels.split(",") if label.strip()}
    rows = []
    for index, doc in enumerate(manifest.get("documents", [])):
        label = f"P{index + 1:02d}"
        if wanted and label not in wanted:
            continue
        page = (doc.get("pages") or [{}])[0]
        if page.get("primary_type") != "schedule":
            continue
        schedules = page.get("schedules") or []
        bbox = (schedules[0].get("bbox") if schedules else None) or [0.0, 0.0, 1.0, 1.0]
        path = Path(args.private_dir) / doc["filename"]
        if not path.exists():
            rows.append({"label": label, "error": "file missing"})
            continue
        data = path.read_bytes()
        vector = extract_page_vector(data, 1, use_cache=False)
        sheet = SimpleNamespace(
            width_pt=vector.frame.width,
            height_pt=vector.frame.height,
            page_number=1,
            revision="A",
            floor="",
        )
        started = time.perf_counter()
        result = schedule_extraction.extract_schedule_region(vector, sheet, bbox, strategy="auto")
        elapsed = time.perf_counter() - started
        table = result.get("table") or {}
        records = table.get("rows") or []
        rows.append(
            {
                "label": label,
                "lines": len(vector.lines),
                "chars": len(vector.chars),
                "words": len(vector.texts),
                "elapsed_s": round(elapsed, 3),
                "status": result["status"],
                "strategy": result["strategy"],
                "rows": len(records),
                "columns": len(table.get("column_labels") or []),
                "column_mapping": table.get("column_mapping"),
                "header_rows": table.get("header_rows"),
                "schedule_type": table.get("schedule_type"),
                "unsupported": table.get("unsupported_features"),
                "issue_kinds": [issue.get("kind") for issue in (table.get("issues") or [])][:10],
                "comparison": result["strategy_comparison"],
                "sample_field_counts": {
                    "mark_present": sum(1 for row in records if row.get("original_mark")),
                    "qty_explicit": sum(1 for row in records if row.get("qty_explicit")),
                    "width_present": sum(1 for row in records if row.get("width_raw")),
                    "height_present": sum(1 for row in records if row.get("height_raw")),
                    "material_present": sum(1 for row in records if row.get("material")),
                },
            }
        )
        print(label, result["status"], result["strategy"], "rows", len(records), flush=True)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(rows, indent=2))
    print(f"wrote {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
