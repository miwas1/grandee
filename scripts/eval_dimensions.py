#!/usr/bin/env python
"""Day 5 dimension extraction/calibration check on private drawings (anonymised).

Reads the private dataset manifest, runs printed-dimension extraction and
automatic calibration per sheet page in *this process only* (no AI calls, no
external requests; pdfminer stays the vector extractor), and writes a JSON
report under private/benchmarks. Every page's rows are reported with
anonymised sheet ids. Field accuracy is **unmeasured**: no independently
labelled dimension set exists for these drawings; timings, counts and
calibration outcomes are the measurable results.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND.parent / "scripts"))

import django  # noqa: E402

os_env = None
import os  # noqa: E402

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "grandee.settings")
os.environ.setdefault("GRANDEE_ENABLE_DIMENSIONS", "1")
django.setup()

from benchmarks.detectors.vector_geometry import extract_page_vector  # noqa: E402
from core.services import calibration as cal_lib  # noqa: E402
from core.services import dimension_extraction, dimension_text  # noqa: E402


def candidate_rows(result: dict) -> list[dict]:
    rows = []
    for c in result["candidates"]:
        parse = c.get("parse") or {}
        values = parse.get("values_mm") or []
        rows.append(
            {
                "text": c["text"],
                "kind": parse.get("kind"),
                "value_mm": values[0] if values else None,
                "unit": parse.get("unit"),
                "unit_source": parse.get("unit_source"),
                "role": c.get("role"),
                "direction": c.get("direction"),
                "bounded": c.get("bounded"),
                "length_pt": c.get("length_pt"),
                "text_height_pt": c.get("text_height_pt"),
                "chain": bool(c.get("chain_key")),
                "confidence": c.get("confidence"),
                "mm_per_pt": c.get("mm_per_pt"),
                "flags": c.get("flags"),
            }
        )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default="private/analysis/dataset_manifest.json")
    parser.add_argument("--private-dir", default="private")
    parser.add_argument("--output", default="private/benchmarks/dimension_eval.json")
    parser.add_argument("--max-pages", type=int, default=40)
    parser.add_argument("--region", default=None, help="optional normalised x0,y0,x1,y1 for every page")
    args = parser.parse_args()

    manifest_path = Path(args.manifest)
    entries = []
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        entries = (
            manifest.get("documents")
            or manifest.get("drawings")
            or manifest.get("pages")
            or manifest.get("entries")
            or []
        )
        if isinstance(entries, dict):
            entries = list(entries.values())
    else:
        # No manifest in this worktree: fall back to every private PDF, and
        # label them with anonymised ids (PRIV-01…) so the report stays
        # shareable without naming client files.
        pdfs = sorted(Path(args.private_dir).glob("*.pdf"))
        entries = [
            {"path": str(pdf), "label": f"PRIV-{index:02d}", "pages": list(range(1, min(3, 10**9) + 1))}
            for index, pdf in enumerate(pdfs, start=1)
        ]
        if not entries:
            print(f"No manifest ({manifest_path}) and no PDFs in {args.private_dir}.", file=sys.stderr)
            return 2
    out_dir = Path(args.output).parent
    out_dir.mkdir(parents=True, exist_ok=True)

    region = None
    if args.region:
        region = [float(v) for v in args.region.split(",")]
        if len(region) != 4:
            print("--region must be x0,y0,x1,y1", file=sys.stderr)
            return 2

    report: dict = {"pages": [], "notes": []}
    checked = 0
    for index, entry in enumerate(entries, start=1):
        if checked >= args.max_pages:
            break
        path = entry.get("relative_path") or entry.get("path") or entry.get("file")
        if not path:
            continue
        pdf = Path(args.private_dir) / path if not Path(path).is_absolute() else Path(path)
        if not pdf.exists():
            pdf = Path(args.private_dir) / Path(path).name
        if not pdf.exists() or pdf.suffix.lower() != ".pdf":
            continue
        pages = entry.get("pages") or entry.get("page_numbers") or list(range(1, int(entry.get("page_count") or 1) + 1))
        page_rows = []
        for page in pages if isinstance(pages, list) else [pages]:
            if isinstance(page, dict):
                page_rows.append(page)
            else:
                page_rows.append({"page_number": int(page)})
        for page in page_rows:
            if checked >= args.max_pages:
                break
            page_number = int(page.get("page_number", 1))
            page_region = region
            if page_region is None:
                for candidate in page.get("plan_regions") or []:
                    bbox = candidate.get("bbox")
                    if bbox and len(bbox) == 4:
                        page_region = [float(v) for v in bbox]
                        break
            printed_scale = (page.get("scale") or {}).get("ratios") or []
            drawing_types = page.get("drawing_types") or []
            is_plan = "floor_plan" in drawing_types
            label = entry.get("label") or f"PRIV-{index:02d}"
            started = time.perf_counter()
            try:
                vector = extract_page_vector(pdf.read_bytes(), page_number, use_cache=False)
                result = dimension_extraction.extract_dimensions(vector, frame=vector.frame, page_number=page_number, region=page_region)
            except Exception as exc:  # keep going; a failed page is a result too
                report["pages"].append({"id": label, "page": page_number, "status": "error", "error": f"{type(exc).__name__}: {exc}"})
                checked += 1
                continue
            extract_ms = (time.perf_counter() - started) * 1000.0
            rows = candidate_rows(result)
            candidates = [r for r in rows if r["kind"] in ("dimension", "dimension_pair")]
            bounded = [r for r in candidates if r["bounded"] and r["value_mm"] is not None and r["length_pt"]]
            cal_rows = [
                {
                    "bounded": True,
                    "length_pt": r["length_pt"],
                    "span": {"text_height_pt": r.get("text_height_pt")},
                    "value_mm": float(r["value_mm"]),
                    "direction": r["direction"],
                    "chain_key": r["role"],
                    "covers_chain": None,
                    "flags": r["flags"] or [],
                    "parse": {},
                    "span": {"text_height_pt": r.get("text_height_pt")},
                }
                for r in bounded
                if r["kind"] == "dimension"
            ]
            fit = cal_lib.auto_calibrate(cal_rows)
            mm_per_pt = fit["mm_per_pt_x"]
            scale = None
            if mm_per_pt:
                scale = round(mm_per_pt / cal_lib.PT_MM, 2)
            report["pages"].append(
                {
                    "id": label,
                    "page": page_number,
                    "status": "ok",
                    "native_text_items": result["counts"]["candidates"] + result["counts"]["rejected"],
                    "image_coverage": result["image_coverage"],
                    "unit_convention": result["unit_convention"],
                    "region": page_region,
                    "manifest_scale": printed_scale,
                    "drawing_types": drawing_types,
                    "is_plan": is_plan,
                    "candidates": result["counts"]["candidates"],
                    "bounded": result["counts"]["bounded"],
                    "chains": result["counts"]["chains"],
                    "overall": result["counts"]["overall"],
                    "horizontal": result["counts"]["horizontal"],
                    "vertical": result["counts"]["vertical"],
                    "rotated": result["counts"]["rotated"],
                    "text_only": result["counts"]["text_only"],
                    "rejected": result["counts"]["rejected"],
                    "rejected_by_category": result["rejected_by_category"],
                    "size_pairs": sum(1 for r in candidates if r["kind"] == "dimension_pair"),
                    "calibration": {
                        "status": fit["status"],
                        "reliability": fit["reliability"],
                        "independent_references": fit["independent_references"],
                        "max_disagreement_pct": fit["max_reference_disagreement_pct"],
                        "equivalent_scale": scale,
                        "manifest_scale_ratios": printed_scale,
                        "anisotropic": fit["anisotropic"],
                        "warnings": [w["kind"] for w in fit["warnings"]],
                    },
                    "timings_ms": {"extract_ms": round(extract_ms, 1)},
                    "rows": rows[:200],
                }
            )
            checked += 1

    totals = {
        "pages": len(report["pages"]),
        "errors": sum(1 for p in report["pages"] if p["status"] == "error"),
        "candidates": sum(p.get("candidates", 0) for p in report["pages"]),
        "bounded": sum(p.get("bounded", 0) for p in report["pages"]),
        "chains": sum(p.get("chains", 0) for p in report["pages"]),
        "overall": sum(p.get("overall", 0) for p in report["pages"]),
        "rejected": sum(p.get("rejected", 0) for p in report["pages"]),
        "calibrations": {
            "proposed_reliable": sum(1 for p in report["pages"] if p.get("calibration", {}).get("status") == "proposed"),
            "needs_confirmation": sum(1 for p in report["pages"] if p.get("calibration", {}).get("status") == "needs_confirmation"),
            "blocked": sum(1 for p in report["pages"] if p.get("calibration", {}).get("status") == "blocked"),
        },
        "extract_ms_total": round(sum(p.get("timings_ms", {}).get("extract_ms", 0) for p in report["pages"]), 1),
    }
    report["totals"] = totals
    report["notes"] = [
        "Anonymised: only manifest labels/ids are stored; no drawing content leaves private/.",
        "Field accuracy is unmeasured: no independently labelled dimension set exists for these drawings.",
        "Calibration candidates are not confirmed and are never used to measure without confirmation.",
    ]
    Path(args.output).write_text(json.dumps(report, indent=2))
    print(json.dumps(totals, indent=2))
    print(f"Report written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
