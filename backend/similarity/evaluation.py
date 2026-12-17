"""Find Similar evaluation on real drawings (engine level, no database).

A reference file lists cases. Each case has one example symbol (document,
page, box), optional extra/overlapping examples, search options and, for each
searched page, the ground-truth boxes of the occurrences that *should* be
found. Everything else a search returns above the threshold is an incorrect
match.

Measured per case:

* search speed — cold (render + vector + proposals + verification) and warm
  (cached proposals, verification only);
* correct / incorrect / missed matches at a threshold sweep, one-to-one;
* recall per labelled variant (rotated, mirrored, other floor…);
* duplicate matches for one physical symbol within a search;
* duplicate occurrences after a repeated search with an overlapping second
  template, with and without the service's duplicate protection;
* user actions: Find Similar workflow versus marking every occurrence.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .engine.features import build_example
from .engine.raster import PageCache, choose_dpi, page_size_pt
from .engine.search import Match, SearchOptions, propose, same_symbol, verify
from .engine.vector import VectorCache, load_vector_page

THRESHOLDS = [0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85]
DEFAULT_THRESHOLD = 0.6
MATCH_IOU = 0.3


@dataclass
class Runtime:
    private_dir: Path
    pages: PageCache
    vectors: VectorCache
    _bytes: dict = field(default_factory=dict)

    def pdf(self, document: str) -> Path:
        path = self.private_dir / document
        if not path.exists():
            raise FileNotFoundError(f"{document} is not in {self.private_dir}")
        return path

    def size(self, document: str, page: int) -> tuple[float, float]:
        return page_size_pt(str(self.pdf(document)), page)

    def page(self, document: str, page: int, dpi: float):
        path = self.pdf(document)
        return self.pages.get(document, page, dpi, lambda: str(path), self.size(document, page))

    def vector(self, document: str, page: int):
        path = self.pdf(document)
        width, height = self.size(document, page)

        def load():
            return load_vector_page(path.read_bytes(), page, width, height)

        data = self.vectors.get(f"{document}|{page}", load)
        return data if data.is_vector else None


def assign(matches: list[Match], truth: list[dict], threshold: float) -> dict:
    """Greedy one-to-one assignment by score; returns TP/FP/FN and duplicates."""
    kept = [m for m in sorted(matches, key=lambda m: -m.score) if m.score >= threshold]
    used: set[int] = set()
    tp, fp = [], []
    duplicates = 0
    for match in kept:
        hit = next((i for i, t in enumerate(truth) if i not in used and same_symbol(match.bbox, t["bbox"], MATCH_IOU)), None)
        if hit is None:
            if any(same_symbol(match.bbox, t["bbox"], MATCH_IOU) for t in truth):
                duplicates += 1  # a second match on an already-matched symbol
            fp.append(match)
        else:
            used.add(hit)
            tp.append((match, truth[hit]))
    fn = [t for i, t in enumerate(truth) if i not in used]
    precision = len(tp) / (len(tp) + len(fp)) if tp or fp else None
    recall = len(tp) / len(truth) if truth else None
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "duplicates": duplicates, "precision": precision, "recall": recall, "f1": f1}


def simulate_acceptance(runs: list[list[Match]], threshold: float, protect: bool) -> list[list[float]]:
    """Accept every match above the threshold, run after run, as the review UI would.

    With ``protect`` a match overlapping an existing occurrence is merged (the
    service's duplicate protection); without it every acceptance adds one.
    """
    occurrences: list[list[float]] = []
    for matches in runs:
        for match in matches:
            if match.score < threshold:
                continue
            if protect and any(same_symbol(box, match.bbox, MATCH_IOU) for box in occurrences):
                continue
            occurrences.append(match.bbox)
    return occurrences


def exclude_seed_from_page(
    truth: list[dict],
    matches: list[Match],
    seed_specs: list[dict],
    document: str,
    page_number: int,
    *,
    iou: float = MATCH_IOU,
) -> tuple[list[dict], list[Match], int, int]:
    """Remove the Find Similar seed example from both truth and predictions.

    The seed is the example the reviewer selected to start the search; scoring
    it as a found match would inflate recall and precision. Returns
    ``(truth, matches, truth_removed, matches_removed)``.
    """
    seeds = [
        spec
        for spec in seed_specs
        if spec.get("document") == document and int(spec.get("page") or 0) == int(page_number)
    ]
    if not seeds:
        return truth, matches, 0, 0
    kept_truth = [
        obj
        for obj in truth
        if not any(same_symbol(obj["bbox"], seed["bbox"], iou) for seed in seeds)
    ]
    kept_matches = [
        match
        for match in matches
        if not any(same_symbol(match.bbox, seed["bbox"], iou) for seed in seeds)
    ]
    return kept_truth, kept_matches, len(truth) - len(kept_truth), len(matches) - len(kept_matches)


def run_case(runtime: Runtime, case: dict, dump_dir: Path | None = None) -> dict:
    example_spec = case["example"]
    width, height = runtime.size(example_spec["document"], example_spec["page"])
    dpi = choose_dpi(example_spec["bbox"], width, height)
    options = SearchOptions.from_dict({"floor": 0.3, **case.get("options", {})})

    def make_example(spec: dict, example_id: str, polarity: str = "positive"):
        page = runtime.page(spec["document"], spec["page"], dpi)
        vector = runtime.vector(spec["document"], spec["page"])
        return build_example(page, spec["bbox"], example_id=example_id, polarity=polarity, vector=vector)

    started = time.perf_counter()
    example = make_example(example_spec, "e1")
    extras = [make_example(spec, f"e{i + 2}") for i, spec in enumerate(case.get("extra_examples", []))]
    negatives = [make_example(spec, f"n{i + 1}", "negative") for i, spec in enumerate(case.get("negative_examples", []))]
    overlap = make_example(case["overlap_example"], "o1") if case.get("overlap_example") else None
    example_s = time.perf_counter() - started
    positives = [example, *extras]

    page_reports = []
    all_truth: list[dict] = []
    first_run: list[Match] = []
    second_run: list[Match] = []
    timing = {"render": 0.0, "vector": 0.0, "propose": 0.0, "verify": 0.0, "warm_verify": 0.0}
    for target in case["targets"]:
        document, page_number = target["document"], target["page"]
        t0 = time.perf_counter()
        page = runtime.page(document, page_number, dpi)
        page.stroke()
        t1 = time.perf_counter()
        vector = runtime.vector(document, page_number) if options.use_vector or options.use_text else None
        t2 = time.perf_counter()
        region = target.get("region") if case.get("use_region") else None
        proposals = []
        for item in positives:
            found, _stats = propose(page, item, options, region)
            proposals.extend(found)
        t3 = time.perf_counter()
        matches, _ = verify(page, proposals, positives, negatives, options, vector)
        if region:
            matches = [m for m in matches if region[0] <= (m.bbox[0] + m.bbox[2]) / 2 <= region[2] and region[1] <= (m.bbox[1] + m.bbox[3]) / 2 <= region[3]]
        t4 = time.perf_counter()
        # Warm run: proposals cached, verification only (what a threshold-
        # independent re-search or a new negative example costs).
        verify(page, proposals, positives, negatives, options, vector)
        t5 = time.perf_counter()
        timing["render"] += t1 - t0
        timing["vector"] += t2 - t1
        timing["propose"] += t3 - t2
        timing["verify"] += t4 - t3
        timing["warm_verify"] += t5 - t4
        truth = [{**obj, "document": document, "page": page_number} for obj in target.get("objects", [])]
        seed_specs = [example_spec, *case.get("extra_examples", [])]
        truth, matches, seed_truth_removed, seed_matches_removed = exclude_seed_from_page(
            truth, matches, seed_specs, document, page_number
        )
        all_truth.extend(truth)
        tagged = [_tag(m, document, page_number) for m in matches]
        first_run.extend(tagged)
        if overlap is not None:
            overlap_props, _ = propose(page, overlap, options, region)
            overlap_matches, _ = verify(page, overlap_props, [overlap], [], options, vector)
            second_run.extend(_tag(m, document, page_number) for m in overlap_matches)
        report = assign(matches, truth, DEFAULT_THRESHOLD)
        page_reports.append(
            {
                "document": document,
                "page": page_number,
                "ground_truth": len(truth),
                "matches_stored": len(matches),
                "correct": len(report["tp"]),
                "incorrect": len(report["fp"]),
                "missed": len(report["fn"]),
                "seed_excluded_from_ground_truth": seed_truth_removed,
                "seed_excluded_from_predictions": seed_matches_removed,
                "seconds": round(t4 - t0, 2),
                "warm_seconds": round(t5 - t4, 2),
                "missed_notes": [t.get("note", "") for t in report["fn"]],
            }
        )
        if dump_dir is not None:
            _dump(dump_dir, case["id"], page, matches, truth, report)
    sweep = []
    for threshold in THRESHOLDS:
        result = _assign_across(first_run, all_truth, threshold)
        sweep.append(
            {
                "threshold": threshold,
                "correct": len(result["tp"]),
                "incorrect": len(result["fp"]),
                "missed": len(result["fn"]),
                "precision": _round(result["precision"]),
                "recall": _round(result["recall"]),
                "f1": _round(result["f1"]),
                "duplicates": result["duplicates"],
                "user_actions": _actions(len(result["fp"]), len(result["fn"])),
            }
        )
    at_default = _assign_across(first_run, all_truth, DEFAULT_THRESHOLD)
    variants: dict[str, dict] = {}
    found_ids = {id(t) for _m, t in at_default["tp"]}
    for truth in all_truth:
        for variant in truth.get("variants", []) or ["plain"]:
            row = variants.setdefault(variant, {"total": 0, "found": 0})
            row["total"] += 1
            row["found"] += int(id(truth) in found_ids)
    duplicates = None
    if overlap is not None:
        protected = simulate_acceptance([first_run, second_run], DEFAULT_THRESHOLD, protect=True)
        unprotected = simulate_acceptance([first_run, second_run], DEFAULT_THRESHOLD, protect=False)
        duplicates = {
            "occurrences_with_protection": len(protected),
            "occurrences_without_protection": len(unprotected),
            "duplicate_occurrences_with_protection": _duplicates(protected, all_truth),
            "duplicate_occurrences_without_protection": _duplicates(unprotected, all_truth),
        }
    best = max(sweep, key=lambda row: (row["f1"] or 0, -row["threshold"]))
    return {
        "id": case["id"],
        "description": case.get("description", ""),
        "category": case.get("category", ""),
        "format": case.get("format", ""),
        "labeller": case.get("labeller", ""),
        "dpi": dpi,
        "options": {k: v for k, v in options.to_dict().items() if k in ("rotation", "mirror", "scale_min", "scale_max")},
        "ground_truth": len(all_truth),
        "pages": page_reports,
        "at_default": {
            "threshold": DEFAULT_THRESHOLD,
            "correct": len(at_default["tp"]),
            "incorrect": len(at_default["fp"]),
            "missed": len(at_default["fn"]),
            "precision": _round(at_default["precision"]),
            "recall": _round(at_default["recall"]),
            "f1": _round(at_default["f1"]),
            "duplicates_within_search": at_default["duplicates"],
            "user_actions": _actions(len(at_default["fp"]), len(at_default["fn"])),
            "manual_actions": 2 * len(all_truth),
        },
        "best_threshold": best,
        "sweep": sweep,
        "variants": variants,
        "repeated_search": duplicates,
        "timing_s": {k: round(v, 2) for k, v in timing.items()} | {"examples": round(example_s, 2)},
    }


def _tag(match: Match, document: str, page: int) -> Match:
    match.tags = list(match.tags)
    match.__dict__["_where"] = (document, page)
    return match


def _assign_across(matches: list[Match], truth: list[dict], threshold: float) -> dict:
    """One-to-one assignment per page, aggregated."""
    pages = {(t["document"], t["page"]) for t in truth} | {m.__dict__["_where"] for m in matches}
    merged = {"tp": [], "fp": [], "fn": [], "duplicates": 0}
    for where in pages:
        page_matches = [m for m in matches if m.__dict__["_where"] == where]
        page_truth = [t for t in truth if (t["document"], t["page"]) == where]
        result = assign(page_matches, page_truth, threshold)
        for key in ("tp", "fp", "fn"):
            merged[key].extend(result[key])
        merged["duplicates"] += result["duplicates"]
    tp, fp = len(merged["tp"]), len(merged["fp"])
    merged["precision"] = tp / (tp + fp) if tp + fp else None
    merged["recall"] = tp / len(truth) if truth else None
    p, r = merged["precision"], merged["recall"]
    merged["f1"] = 2 * p * r / (p + r) if p and r else 0.0
    return merged


def _actions(incorrect: int, missed: int) -> int:
    """Select (1) + search (1) + accept visible and confirm (2) + one reject per
    incorrect match + two actions (place, classify/link) per missed one."""
    return 4 + incorrect + 2 * missed


def _duplicates(boxes: list[list[float]], truth: list[dict]) -> int:
    extra = 0
    for t in truth:
        covering = sum(1 for box in boxes if same_symbol(box, t["bbox"], MATCH_IOU))
        extra += max(0, covering - 1)
    return extra


def _round(value):
    return None if value is None else round(value, 3)


def _dump(directory: Path, case_id: str, page, matches, truth, report) -> None:
    import cv2

    directory.mkdir(parents=True, exist_ok=True)
    image = cv2.cvtColor(page.grey, cv2.COLOR_GRAY2BGR)
    tp_ids = {id(m) for m, _t in report["tp"]}
    for t in truth:
        c0, r0, c1, r1 = page.norm_to_px(t["bbox"])
        cv2.rectangle(image, (c0 - 3, r0 - 3), (c1 + 3, r1 + 3), (0, 170, 0), 1)
    for index, match in enumerate(sorted(matches, key=lambda m: -m.score)):
        if match.score < 0.45:
            continue
        c0, r0, c1, r1 = page.norm_to_px(match.bbox)
        colour = (200, 90, 0) if id(match) in tp_ids else (0, 0, 220) if match.score >= DEFAULT_THRESHOLD else (0, 150, 230)
        cv2.rectangle(image, (c0, r0), (c1, r1), colour, 2)
        cv2.putText(image, f"{index}:{match.score:.2f}", (c0, max(10, r0 - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.38, colour, 1)
    for t in report["fn"]:
        c0, r0, c1, r1 = page.norm_to_px(t["bbox"])
        cv2.rectangle(image, (c0 - 5, r0 - 5), (c1 + 5, r1 + 5), (0, 140, 255), 2)
    name = f"{case_id}_{Path(getattr(page, 'key', 'page')).name.split('|')[0]}_p{page.key.split('|')[1]}.png"
    cv2.imwrite(str(directory / name.replace("/", "_")), image)
    listing = [
        {"index": index, "score": round(m.score, 3), "bbox": [round(v, 4) for v in m.bbox], "rotation": m.rotation, "mirrored": m.mirrored}
        for index, m in enumerate(sorted(matches, key=lambda m: -m.score))
        if m.score >= 0.45
    ]
    (directory / name.replace("/", "_").replace(".png", ".json")).write_text(json.dumps(listing, indent=1), encoding="utf-8")


def load_reference(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def render_markdown(results: list[dict]) -> str:
    lines = [
        "# Find Similar evaluation (generated)",
        "",
        "| Case | Format | GT | Correct | Incorrect | Missed | Precision | Recall | Dup. | Actions (manual) | Cold s | Warm s |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: |",
    ]
    for r in results:
        d = r["at_default"]
        cold = sum(p["seconds"] for p in r["pages"])
        warm = sum(p["warm_seconds"] for p in r["pages"])
        lines.append(
            f"| {r['id']} | {r['format']} | {r['ground_truth']} | {d['correct']} | {d['incorrect']} | {d['missed']} | "
            f"{d['precision']} | {d['recall']} | {d['duplicates_within_search']} | {d['user_actions']} ({d['manual_actions']}) | {cold:.1f} | {warm:.1f} |"
        )
    return "\n".join(lines) + "\n"
