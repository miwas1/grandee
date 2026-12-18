#!/usr/bin/env python
"""Evaluate the final extraction experiment (A/B/C/D) on development regions.

Arms:
  A  deterministic detection (A-D pipeline, ensemble G, threshold 0.50)
  B  deterministic detection + AI visual verification (verify mode)
  C  independent AI visual detection (omissions mode)
  D  human-assisted Find Similar (measured separately by
     ``manage.py evaluate_similarity``; pass its report with --similarity-report)

This script never makes a paid request unless ``--live`` and
``--authorise-paid-calls`` are both given, ``GRANDEE_ENABLE_AI_REVIEW=1``, an
Anthropic key is configured and the project has explicit consent. By default
it runs only local work: deterministic detection, spatial grouping, contextual
crop preparation and preflight cost estimates. It never hard-codes expected
counts for any drawing.

Ground truth is optional. When a reference JSON is supplied with boxes per
class, metrics are one-to-one with IoU >= 0.50 in the same region. Without it
only counts, grouping hints, timings and costs are reported (no precision or
recall is claimed).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

import django  # noqa: E402

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "grandee.settings")
django.setup()

from pypdf import PdfReader  # noqa: E402

from analysis import ai_review, matching  # noqa: E402
from analysis.services import detect_candidates_for_sheet  # noqa: E402
from benchmarks.detectors.context import build_context_from_pdf  # noqa: E402
from benchmarks.detectors.detector_f import ClaudeClient, claude_config  # noqa: E402
from benchmarks.detectors.vector_geometry import clear_page_vector_cache  # noqa: E402
from grids.detection.primitives import PageFrame  # noqa: E402


def load_context(row: dict, key: str):
    data = Path(row["file"]).read_bytes()
    x0, y0, x1, y1 = map(float, PdfReader(row["file"]).pages[0].cropbox)
    width, height = x1 - x0, y1 - y0
    context = build_context_from_pdf(
        pdf_bytes=data,
        filename=key,
        sha256=row["sha256"] if "sha256" in row else row.get("sha256", ""),
        width_pt=width,
        height_pt=height,
        bbox_norm=row["bbox"],
        page_format=row.get("format", "vector"),
        region_id=key,
        family=key.split("-")[0],
        split="development",
    )
    context.frame = PageFrame(x0, y0, width, height)
    clear_page_vector_cache()
    return context


def deterministic_predictions(context) -> tuple[list[dict], float]:
    started = time.perf_counter()
    payload = detect_candidates_for_sheet(None, ["A", "B", "C", "D"], [context])
    records = matching.prepare_candidates(
        payload["candidates"], categories=["door", "window", "opening"], min_score=0.5
    )
    elapsed = time.perf_counter() - started
    predictions = []
    for record in records:
        candidate = record["candidate"]
        predictions.append(
            {
                "candidate_id": candidate.get("candidate_id"),
                "category": record["category"],
                "subtype": record.get("subtype", ""),
                "bbox": record["bbox"],
                "score": record.get("score"),
                "orientation_deg": candidate.get("orientation_deg"),
            }
        )
    return predictions, elapsed


def prepare_plan(context, predictions: list[dict], mode: str, max_tiles: int) -> dict:
    """Prepare spatial groups, contextual crops and preflight cost (no network)."""
    started = time.perf_counter()
    sheet = SimpleNamespace(
        page_number=1,
        sheet_number="",
        floor="",
        drawing=SimpleNamespace(sha256=context.document_sha256),
    )
    width_pt = float(context.frame.width)
    height_pt = float(context.frame.height)
    geometry = ai_review._context_geometry(context)
    candidates = []
    for row in predictions:
        candidates.append(
            {
                "candidate_id": row["candidate_id"],
                "category": row["category"],
                "subtype": row.get("subtype", ""),
                "bbox": row["bbox"],
                "score": row.get("score"),
                "entity_id": None,
                "change_id": None,
                "source": "detector",
                "label": "",
                "tag": "",
                "orientation_deg": row.get("orientation_deg"),
                "detection_method": "",
            }
        )
    candidates_by_id = {row["candidate_id"]: row for row in candidates}
    groups = ai_review.group_candidates(candidates, width_pt, height_pt, geometry["long_lines"])
    limits = ai_review._review_limits()
    config = claude_config()
    client = ClaudeClient(config)
    model = ai_review._review_model(config)
    prepared_groups = []
    for group in groups:
        prepared = ai_review._prepare_group_crop(
            context,
            group,
            candidates,
            geometry["labels"],
            dpi=limits["crop_dpi"],
            max_side=limits["max_side"],
            save_dir=None,
        )
        prompt = ai_review.build_verify_prompt(
            sheet=sheet,
            group=group,
            prepared=prepared,
            candidates_by_id=candidates_by_id,
            drawing_sha=context.document_sha256,
            region_bbox=list(context.bbox_norm),
        )
        prepared_groups.append((group, prepared, prompt))
    tiles = []
    if mode in ("omissions", "both"):
        for index, tile_box in enumerate(
            ai_review._omission_tiles(list(context.bbox_norm), max_tiles)
        ):
            prepared = ai_review._prepare_tile_crop(
                context,
                tile_box,
                index,
                dpi=limits["crop_dpi"],
                max_side=limits["max_side"],
                save_dir=None,
            )
            prompt = ai_review.build_omissions_prompt(
                sheet=sheet,
                tile=prepared,
                existing_candidates=candidates,
                drawing_sha=context.document_sha256,
                region_bbox=list(context.bbox_norm),
            )
            tiles.append((prepared, prompt))
    estimate = 0.0
    pricing_known = True
    verify_calls = len(prepared_groups) if mode in ("verify", "both") else 0
    omission_calls = len(tiles) if mode in ("omissions", "both") else 0
    for _group, prepared, prompt in prepared_groups if verify_calls else []:
        cost = client.estimate_cost(
            model,
            prompt,
            [prepared["clean_png"], prepared["overlay_png"]],
            limits["max_tokens"],
        )
        if cost is None:
            pricing_known = False
            break
        estimate += cost
    if pricing_known:
        for prepared, prompt in tiles if omission_calls else []:
            cost = client.estimate_cost(
                model, prompt, [prepared["clean_png"]], limits["max_tokens"]
            )
            if cost is None:
                pricing_known = False
                break
            estimate += cost
    heuristic_counts = Counter()
    for group in groups:
        for hint in group["heuristics"]:
            heuristic_counts[hint] += 1
    return {
        "model": model,
        "pricing_known": pricing_known,
        "estimated_cost_usd": round(estimate, 6) if pricing_known else None,
        "verify_calls": verify_calls,
        "omission_calls": omission_calls,
        "spatial_group_count": len(groups),
        "group_sizes": [len(group["candidate_ids"]) for group in groups],
        "heuristic_counts": dict(heuristic_counts),
        "multi_candidate_group_count": sum(1 for group in groups if len(group["candidate_ids"]) > 1),
        "candidates_in_multi_candidate_groups": sum(
            len(group["candidate_ids"]) for group in groups if len(group["candidate_ids"]) > 1
        ),
        "prep_seconds": round(time.perf_counter() - started, 3),
        "groups": [
            {
                "group_id": group["group_id"],
                "candidate_ids": group["candidate_ids"],
                "bbox": group["bbox"],
                "heuristics": group["heuristics"],
                "crop_bbox_norm": prepared["crop_bbox_norm"],
            }
            for group, prepared, _prompt in prepared_groups
        ],
    }


def iou(a: list[float], b: list[float]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def score(predictions: list[dict], truth: list[dict], iou_threshold: float = 0.50) -> dict:
    """One-to-one greedy matching by category and IoU >= threshold."""
    by_category = {}
    for category in ("door", "window", "opening"):
        preds = [p for p in predictions if p["category"] == category]
        refs = [t for t in truth if t["category"] == category]
        used: set[int] = set()
        tp = 0
        fp = 0
        for pred in sorted(preds, key=lambda row: -(row.get("score") or 0.0)):
            hit = next(
                (
                    index
                    for index, ref in enumerate(refs)
                    if index not in used and iou(pred["bbox"], ref["bbox"]) >= iou_threshold
                ),
                None,
            )
            if hit is None:
                fp += 1
            else:
                used.add(hit)
                tp += 1
        fn = len(refs) - len(used)
        precision = tp / (tp + fp) if tp + fp else None
        recall = tp / len(refs) if refs else None
        by_category[category] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(precision, 4) if precision is not None else None,
            "recall": round(recall, 4) if recall is not None else None,
            "predictions": len(preds),
            "ground_truth": len(refs),
        }
    return by_category


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", default=str(ROOT / "private/day6-5/inputs.json"))
    parser.add_argument("--keys", default="R1-ground,R1-first,R1-bedroom,R2")
    parser.add_argument("--mode", default="both", choices=["verify", "omissions", "both"])
    parser.add_argument("--max-tiles", type=int, default=4)
    parser.add_argument("--output", default=str(ROOT / "private/final-extraction/eval.json"))
    parser.add_argument(
        "--ground-truth",
        default=None,
        help="Optional JSON: {region_key: [{category, bbox}, ...]} (independently verified boxes).",
    )
    parser.add_argument("--similarity-report", default=None, help="Optional Find Similar report.json.")
    parser.add_argument("--live", action="store_true", help="Run live model calls (still requires authorization).")
    parser.add_argument("--authorise-paid-calls", action="store_true")
    args = parser.parse_args()

    if args.live:
        if not args.authorise_paid_calls:
            print(
                "Refusing live calls: pass --authorise-paid-calls and configure the server flag, key and consent.",
                file=sys.stderr,
            )
            return 2
        print(
            "Live calls are exercised through the app/API with an explicit project consent; "
            "this offline script reports local arms only.",
            file=sys.stderr,
        )

    inputs = json.loads(Path(args.inputs).read_text())
    truth = json.loads(Path(args.ground_truth).read_text()) if args.ground_truth else {}
    report: dict = {
        "inputs": args.inputs,
        "mode": args.mode,
        "threshold": 0.50,
        "live_calls_made": 0,
        "regions": {},
        "notes": [],
    }
    for key in [item.strip() for item in args.keys.split(",") if item.strip()]:
        if key not in inputs:
            report["notes"].append(f"{key}: not in inputs")
            continue
        context = load_context(inputs[key], key)
        predictions, detect_s = deterministic_predictions(context)
        counts = Counter(row["category"] for row in predictions)
        plan = prepare_plan(context, predictions, args.mode, args.max_tiles)
        region = {
            "format": inputs[key].get("format"),
            "bbox": inputs[key]["bbox"],
            "A_deterministic": {
                "counts": dict(counts),
                "total": len(predictions),
                "duration_s": round(detect_s, 3),
                "predictions": predictions,
            },
            "spatial_grouping": plan,
            "B_C_plan": {
                "verify_calls": plan["verify_calls"],
                "omission_calls": plan["omission_calls"],
                "estimated_cost_usd": plan["estimated_cost_usd"],
                "pricing_known": plan["pricing_known"],
                "model": plan["model"],
            },
            "B_C_live": {"executed": False, "reason": "No live model call was authorised or configured."},
        }
        if key in truth:
            region["A_deterministic"]["metrics"] = score(predictions, truth[key])
        report["regions"][key] = region
        print(
            f"{key}: A={dict(counts)} groups={plan['spatial_group_count']} "
            f"multi={plan['multi_candidate_group_count']} est=${plan['estimated_cost_usd']} "
            f"detect={detect_s:.2f}s prep={plan['prep_seconds']:.2f}s",
            flush=True,
        )
    if args.similarity_report:
        path = Path(args.similarity_report)
        if path.exists():
            sim = json.loads(path.read_text())
            report["D_find_similar"] = [
                {
                    "case": row.get("case_id") or row.get("id"),
                    "ground_truth": row.get("ground_truth"),
                    "at_default": row.get("at_default"),
                    "timing": row.get("timing"),
                }
                for row in sim.get("results", [])
            ]
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str))
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
