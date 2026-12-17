"""Day 5: drawing scale calibration (pure functions, no Django imports).

Three methods produce a candidate ``mm_per_pt`` (physical millimetres per
unrotated PDF point), kept separately for X and Y:

* **A — automatic**: bounded printed dimensions (value + measured span) are
  independent references. A consensus search (RANSAC over hypotheses, median
  of inliers) rejects outliers; independent references must agree within the
  tolerance (default 2 %) or the result needs manual confirmation. Fewer than
  two independent references blocks the calibration.
* **B — manual two-point**: the user picks two points and types the known
  distance; preview first, confirm second.
* **C — printed scale**: ``1:100`` is only a candidate. The page size is
  compared with the declared paper size; an unknown or mismatching paper
  size needs independent check dimensions before use.

Generated reference grids are never accepted as references: only printed
dimension evidence or user-entered distances calibrate a drawing.
"""
from __future__ import annotations

import math
import statistics
from decimal import Decimal

PT_MM = 25.4 / 72.0
DEFAULT_TOLERANCE_PCT = 2.0
MIN_INDEPENDENT = 2
# 1:1 (0.353 mm/pt) to roughly 1:850 — outside this, the pair is not a
# dimension/line relationship at any plausible drawing scale.
MIN_MM_PER_PT = 0.3
MAX_MM_PER_PT = 300.0

PAPER_SIZES_MM = {
    "A0": (1189.0, 841.0),
    "A1": (841.0, 594.0),
    "A2": (594.0, 420.0),
    "A3": (420.0, 297.0),
    "A4": (297.0, 210.0),
    "ANSIA": (279.4, 215.9),
    "LETTER": (279.4, 215.9),
    "ANSIB": (431.8, 279.4),
    "TABLOID": (431.8, 279.4),
    "ANSIC": (558.8, 431.8),
    "ANSID": (863.6, 558.8),
    "ANSIE": (1117.6, 863.6),
}

REFERENCE_EXCLUDED_FLAGS = {
    "reference_dimension_in_brackets",
    "approximate",
    "value_unknown_marker",
    "unbounded_span",
    "degenerate_span",
}


def rel_diff_pct(a: float, b: float) -> float:
    base = (abs(a) + abs(b)) / 2.0
    if base <= 0:
        return math.inf
    return abs(a - b) / base * 100.0


# ---------------------------------------------------------------------------
# Method A
# ---------------------------------------------------------------------------
def reference_rows(candidates: list[dict]) -> list[dict]:
    """Bounded printed dimensions usable as calibration references."""
    rows = []
    for c in candidates:
        if c.get("source_kind", "explicit_printed") != "explicit_printed":
            continue
        if c.get("generated_grid"):
            continue
        if not c.get("bounded") or not c.get("length_pt") or not c.get("value_mm"):
            continue
        flags = set(c.get("flags") or []) | set((c.get("parse") or {}).get("flags") or [])
        if flags & REFERENCE_EXCLUDED_FLAGS:
            continue
        if c.get("status") in ("rejected", "deleted"):
            continue
        value = float(c["value_mm"])
        length = float(c["length_pt"])
        if value <= 0 or length <= 0:
            continue
        # Physical scale range: real architectural drawings run from full-size
        # details (1:1, ~0.35 mm/pt) to small site plans (1:500, ~176 mm/pt).
        # Schedule tables produce "references" whose numbers span whole table
        # rows (values like 2 or 52 over 100+ pt), implying sub-1:0.01 scales
        # that no drawing has. Those are row counts, not dimensions.
        mm_per_pt = value / length
        if not (MIN_MM_PER_PT <= mm_per_pt <= MAX_MM_PER_PT):
            continue
        group = c.get("covers_chain") or c.get("chain_key") or c.get("id") or c.get("stable_key")
        rows.append(
            {
                "id": c.get("id") or c.get("stable_key"),
                "text": c.get("text", ""),
                "value_mm": value,
                "length_pt": length,
                "mm_per_pt": value / length,
                "direction": c.get("direction", "rotated"),
                "angle_deg": c.get("angle_deg"),
                "group": str(group),
                "span": c.get("span") or {},
            }
        )
    return rows


def _group_medians(rows: list[dict]) -> dict[str, float]:
    groups: dict[str, list[float]] = {}
    for row in rows:
        groups.setdefault(row["group"], []).append(row["mm_per_pt"])
    return {key: statistics.median(values) for key, values in groups.items()}


def robust_scale(rows: list[dict], tolerance_pct: float = DEFAULT_TOLERANCE_PCT) -> dict:
    """Consensus scale: the hypothesis supported by most independent groups."""
    if not rows:
        return {"estimate": None, "inliers": [], "outliers": [], "independent": 0, "max_disagreement_pct": None}
    best = None
    for hypothesis in rows:
        inliers = [r for r in rows if rel_diff_pct(r["mm_per_pt"], hypothesis["mm_per_pt"]) <= tolerance_pct]
        groups = {r["group"] for r in inliers}
        key = (len(groups), len(inliers), -statistics.pstdev([r["mm_per_pt"] for r in inliers]) if len(inliers) > 1 else 0.0)
        if best is None or key > best[0]:
            best = (key, inliers)
    inliers = best[1]
    medians = _group_medians(inliers)
    estimate = statistics.median(list(medians.values()))
    # Refine membership around the robust estimate.
    inliers = [r for r in rows if rel_diff_pct(r["mm_per_pt"], estimate) <= tolerance_pct]
    medians = _group_medians(inliers) or medians
    estimate = statistics.median(list(medians.values()))
    inlier_ids = {id(r) for r in inliers}
    outliers = [r for r in rows if id(r) not in inlier_ids]
    values = list(medians.values())
    max_dis = max((rel_diff_pct(a, b) for a in values for b in values), default=0.0) if len(values) > 1 else 0.0
    outlier_groups = {r["group"] for r in outliers} - set(medians)
    return {
        "estimate": estimate,
        "inliers": inliers,
        "outliers": outliers,
        "independent": len(medians),
        "outlier_groups": len(outlier_groups),
        "max_disagreement_pct": round(max_dis, 4),
    }


def _spans_bbox(rows: list[dict]) -> list[float] | None:
    points = []
    for row in rows:
        span = row.get("span") or {}
        for key in ("start", "end"):
            if span.get(key):
                points.append(span[key])
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return [round(min(xs), 6), round(min(ys), 6), round(max(xs), 6), round(max(ys), 6)]


def auto_calibrate(candidates: list[dict], *, tolerance_pct: float = DEFAULT_TOLERANCE_PCT, min_independent: int = MIN_INDEPENDENT) -> dict:
    """Method A on extracted dimension candidates (dicts)."""
    refs = reference_rows(candidates)
    fit = robust_scale(refs, tolerance_pct)
    horizontal = [r for r in refs if r["direction"] == "horizontal"]
    vertical = [r for r in refs if r["direction"] == "vertical"]
    x_fit = robust_scale(horizontal, tolerance_pct) if horizontal else None
    y_fit = robust_scale(vertical, tolerance_pct) if vertical else None
    warnings: list[dict] = []
    result = {
        "method": "auto_printed",
        "tolerance_pct": tolerance_pct,
        "references": [_ref_public(r) for r in fit["inliers"]],
        "rejected_references": [_ref_public(r) for r in fit["outliers"]],
        "independent_references": fit["independent"],
        "max_reference_disagreement_pct": fit["max_disagreement_pct"],
        "mm_per_pt_x": None,
        "mm_per_pt_y": None,
        "anisotropic": False,
        "xy_disagreement_pct": None,
        "status": "blocked",
        "reliability": "unreliable",
        "warnings": warnings,
        "mixed_scale": None,
    }
    if fit["estimate"] is None or fit["independent"] < min_independent:
        warnings.append(
            {
                "kind": "insufficient_references",
                "message": f"Scale reliability cannot be established: {fit['independent']} independent printed reference(s); at least {min_independent} needed. Use manual two-point calibration or check dimensions.",
            }
        )
        if fit["estimate"] is not None:
            result["mm_per_pt_x"] = result["mm_per_pt_y"] = fit["estimate"]
        return result
    sx = sy = fit["estimate"]
    second = robust_scale(fit["outliers"], tolerance_pct) if fit["outlier_groups"] else None
    first_dirs = {r["direction"] for r in fit["inliers"]}
    second_dirs = {r["direction"] for r in second["inliers"]} if second and second["estimate"] else set()
    split_by_axis = (first_dirs, second_dirs) in (({"horizontal"}, {"vertical"}), ({"vertical"}, {"horizontal"}))
    if split_by_axis:
        # One scale along X and another along Y: a stretched print, not two viewports.
        horizontal_fit = fit if first_dirs == {"horizontal"} else second
        vertical_fit = second if first_dirs == {"horizontal"} else fit
        x_fit, y_fit = horizontal_fit, vertical_fit
    if x_fit and y_fit and x_fit["estimate"] and y_fit["estimate"]:
        xy = rel_diff_pct(x_fit["estimate"], y_fit["estimate"])
        result["xy_disagreement_pct"] = round(xy, 4)
        if xy > tolerance_pct and (split_by_axis or not fit["outlier_groups"]):
            result["anisotropic"] = True
            sx, sy = x_fit["estimate"], y_fit["estimate"]
            result["references"] = [_ref_public(r) for r in x_fit["inliers"] + y_fit["inliers"]]
            result["rejected_references"] = [_ref_public(r) for r in x_fit["outliers"] + y_fit["outliers"] if r not in x_fit["inliers"] + y_fit["inliers"]]
            result["independent_references"] = x_fit["independent"] + y_fit["independent"]
            warnings.append(
                {
                    "kind": "inconsistent_xy",
                    "message": f"Horizontal and vertical scales disagree by {xy:.2f}% (> {tolerance_pct}%). The print may be stretched; confirm separate X/Y scales or recalibrate.",
                    "mm_per_pt_x": x_fit["estimate"],
                    "mm_per_pt_y": y_fit["estimate"],
                }
            )
    result["mm_per_pt_x"] = sx
    result["mm_per_pt_y"] = sy
    # Outliers: independent references that disagree beyond tolerance.
    if fit["outlier_groups"] and not result["anisotropic"]:
        if second and second["estimate"] and second["independent"] >= min_independent:
            result["mixed_scale"] = {
                "primary_mm_per_pt": fit["estimate"],
                "secondary_mm_per_pt": second["estimate"],
                "primary_region": _spans_bbox(fit["inliers"]),
                "secondary_region": _spans_bbox(second["inliers"]),
                "ratio": round(second["estimate"] / fit["estimate"], 6),
            }
            warnings.append(
                {
                    "kind": "mixed_scale",
                    "message": "The sheet appears to contain more than one scale. Calibrate each plan region or viewport separately.",
                }
            )
        disagreements = [
            rel_diff_pct(r["mm_per_pt"], fit["estimate"]) for r in fit["outliers"]
        ]
        warnings.append(
            {
                "kind": "reference_disagreement",
                "message": f"{len(fit['outliers'])} printed reference(s) disagree with the consensus by up to {max(disagreements):.2f}% (> {tolerance_pct}%). Manual confirmation required.",
            }
        )
    if fit["max_disagreement_pct"] and fit["max_disagreement_pct"] > tolerance_pct:
        warnings.append(
            {
                "kind": "reference_disagreement",
                "message": f"Independent references disagree by {fit['max_disagreement_pct']:.2f}% (> {tolerance_pct}%).",
            }
        )
    if warnings:
        result["status"] = "needs_confirmation"
        result["reliability"] = "warning"
    else:
        result["status"] = "proposed"
        result["reliability"] = "reliable"
    return result


def _ref_public(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "text": row["text"],
        "value_mm": round(row["value_mm"], 3),
        "length_pt": round(row["length_pt"], 4),
        "mm_per_pt": round(row["mm_per_pt"], 9),
        "direction": row["direction"],
        "group": row["group"],
    }


# ---------------------------------------------------------------------------
# Method B
# ---------------------------------------------------------------------------
UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0}


def points_to_pt(points_norm: list[list[float]], width_pt: float, height_pt: float) -> list[tuple[float, float]]:
    return [(float(p[0]) * width_pt, float(p[1]) * height_pt) for p in points_norm]


def two_point(points_norm: list[list[float]], distance, unit: str, *, width_pt: float, height_pt: float) -> dict:
    """Preview a manual two-point calibration. Raises ``ValueError`` on bad input."""
    if not points_norm or len(points_norm) != 2:
        raise ValueError("Select exactly two points.")
    if unit not in UNIT_MM:
        raise ValueError("Unit must be mm, cm or m.")
    try:
        value = float(distance)
    except (TypeError, ValueError):
        raise ValueError("Enter the known distance as a number.")
    if not math.isfinite(value) or value <= 0:
        raise ValueError("The known distance must be greater than zero.")
    (x0, y0), (x1, y1) = points_to_pt(points_norm, width_pt, height_pt)
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy)
    if length < 1.0:
        raise ValueError("The two points are too close together to calibrate (under 1 pt).")
    distance_mm = value * UNIT_MM[unit]
    scale = distance_mm / length
    angle = math.degrees(math.atan2(dy, dx)) % 180.0
    direction = "horizontal" if min(angle, 180 - angle) <= 2.0 else ("vertical" if abs(angle - 90) <= 2.0 else "rotated")
    return {
        "method": "manual_two_point",
        "distance_mm": distance_mm,
        "length_pt": round(length, 4),
        "mm_per_pt": scale,
        "mm_per_pt_x": scale,
        "mm_per_pt_y": scale,
        "direction": direction,
        "angle_deg": round(angle, 3),
        "equivalent_scale": f"1:{scale / PT_MM:.1f}",
        "warnings": [
            {
                "kind": "single_reference",
                "message": "One reference assumes equal X and Y scales. Validate with an independent check dimension.",
            }
        ],
    }


# ---------------------------------------------------------------------------
# Method C
# ---------------------------------------------------------------------------
def printed_scale(denominator: int, *, paper: str | None, width_pt: float, height_pt: float, tolerance_pct: float = DEFAULT_TOLERANCE_PCT) -> dict:
    """Candidate from a printed ``1:N`` scale, validated against the paper size."""
    if not isinstance(denominator, int) or denominator <= 0 or denominator > 100000:
        raise ValueError("The printed scale must be 1:N with a positive N.")
    page_w_mm = width_pt * PT_MM
    page_h_mm = height_pt * PT_MM
    long_page, short_page = max(page_w_mm, page_h_mm), min(page_w_mm, page_h_mm)
    nominal = denominator * PT_MM
    validation = {
        "page_mm": [round(page_w_mm, 1), round(page_h_mm, 1)],
        "declared_paper": paper,
        "matched_paper": None,
        "paper_check": "unknown",
        "print_factor": None,
    }
    for name, (long_side, short_side) in PAPER_SIZES_MM.items():
        if rel_diff_pct(long_page, long_side) <= 1.5 and rel_diff_pct(short_page, short_side) <= 1.5:
            validation["matched_paper"] = name
            break
    warnings = []
    status = "needs_confirmation"
    reliability = "warning"
    scale = nominal
    if paper:
        key = paper.upper().replace(" ", "")
        if key not in PAPER_SIZES_MM:
            warnings.append({"kind": "unknown_paper", "message": f"Paper size {paper} is not recognised."})
        else:
            long_side, short_side = PAPER_SIZES_MM[key]
            factor = long_page / long_side
            validation["print_factor"] = round(factor, 4)
            if rel_diff_pct(long_page, long_side) <= 1.5 and rel_diff_pct(short_page, short_side) <= 1.5:
                validation["paper_check"] = "matches_declared_paper"
                status = "proposed"
                reliability = "unknown"
                warnings.append(
                    {
                        "kind": "printed_scale_unchecked",
                        "message": "Page size matches the declared paper. Validate with an independent check dimension before relying on it.",
                    }
                )
            else:
                validation["paper_check"] = "mismatch"
                scale = nominal / factor if factor > 0 else nominal
                status = "blocked"
                reliability = "unreliable"
                warnings.append(
                    {
                        "kind": "paper_mismatch",
                        "message": f"The page is {validation['matched_paper'] or 'not'} {key}-sized: the sheet was rescaled by {factor:.3f}. The printed scale cannot be used without check dimensions.",
                    }
                )
    else:
        validation["paper_check"] = "no_declared_paper"
        warnings.append(
            {
                "kind": "paper_unknown",
                "message": "No paper size is printed with the scale; the PDF may have been rescaled. Validate with check dimensions.",
            }
        )
    return {
        "method": "printed_scale",
        "printed_scale": f"1:{denominator}" + (f" @ {paper}" if paper else ""),
        "nominal_mm_per_pt": nominal,
        "mm_per_pt_x": scale if status != "blocked" else None,
        "mm_per_pt_y": scale if status != "blocked" else None,
        "status": status,
        "reliability": reliability,
        "validation": validation,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Checks and measurement
# ---------------------------------------------------------------------------
def scale_for_direction(mm_per_pt_x: float, mm_per_pt_y: float, angle_deg: float | None) -> float:
    if angle_deg is None:
        return (mm_per_pt_x + mm_per_pt_y) / 2.0
    rad = math.radians(angle_deg)
    return math.hypot(math.cos(rad) * mm_per_pt_x, math.sin(rad) * mm_per_pt_y)


def check_reference(mm_per_pt_x: float, mm_per_pt_y: float, *, length_pt: float, angle_deg: float | None, expected_mm: float, tolerance_pct: float) -> dict:
    predicted = length_pt * scale_for_direction(mm_per_pt_x, mm_per_pt_y, angle_deg)
    error = rel_diff_pct(predicted, expected_mm) if expected_mm > 0 else math.inf
    signed = (predicted - expected_mm) / expected_mm * 100.0 if expected_mm > 0 else None
    return {
        "expected_mm": round(expected_mm, 3),
        "predicted_mm": round(predicted, 3),
        "error_pct": round(signed, 4) if signed is not None else None,
        "abs_error_pct": round(abs(signed), 4) if signed is not None else None,
        "passed": bool(error <= tolerance_pct),
        "tolerance_pct": tolerance_pct,
    }


def measure(points_norm: list[list[float]], *, width_pt: float, height_pt: float, mm_per_pt_x: float | None, mm_per_pt_y: float | None, kind: str, rotation: int = 0) -> dict:
    """Geometric length/area of normalised points; physical values need a scale."""
    pts = points_to_pt(points_norm, width_pt, height_pt)
    closed = kind in ("area", "perimeter")
    segments = list(zip(pts, pts[1:])) + ([(pts[-1], pts[0])] if closed and len(pts) > 2 else [])
    swap = rotation % 180 == 90
    length_pt = 0.0
    length_mm = 0.0 if mm_per_pt_x and mm_per_pt_y else None
    for (ax, ay), (bx, by) in segments:
        dx, dy = bx - ax, by - ay
        if kind == "horizontal":
            dx, dy = (0.0, dy) if swap else (dx, 0.0)
        elif kind == "vertical":
            dx, dy = (dx, 0.0) if swap else (0.0, dy)
        length_pt += math.hypot(dx, dy)
        if length_mm is not None:
            length_mm += math.hypot(dx * mm_per_pt_x, dy * mm_per_pt_y)
    area_pt2 = None
    area_mm2 = None
    if kind == "area" and len(pts) >= 3:
        twice = sum(ax * by - bx * ay for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]))
        area_pt2 = abs(twice) / 2.0
        if mm_per_pt_x and mm_per_pt_y:
            area_mm2 = area_pt2 * mm_per_pt_x * mm_per_pt_y
    return {
        "length_pt": round(length_pt, 4),
        "length_mm": round(length_mm, 3) if length_mm is not None else None,
        "area_pt2": round(area_pt2, 3) if area_pt2 is not None else None,
        "area_mm2": round(area_mm2, 1) if area_mm2 is not None else None,
    }


def region_contains(region: list[float] | None, points_norm: list[list[float]]) -> bool:
    if not region or len(region) != 4:
        return True
    x0, y0, x1, y1 = region
    return all(x0 - 1e-6 <= p[0] <= x1 + 1e-6 and y0 - 1e-6 <= p[1] <= y1 + 1e-6 for p in points_norm)


def region_area(region: list[float] | None) -> float:
    if not region or len(region) != 4:
        return 1.0
    return max(0.0, region[2] - region[0]) * max(0.0, region[3] - region[1])


def to_decimal(value: float | None, places: str = "0.000000001") -> Decimal | None:
    if value is None or not math.isfinite(value):
        return None
    return Decimal(str(value)).quantize(Decimal(places))
