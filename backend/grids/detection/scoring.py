"""Deterministic grid-axis scoring.

Each candidate line gets component values in [0, 1]:

Positive evidence
  bubble      a bubble/box at one (0.75) or both (1.0) ends
  label       a readable grid-style label (bubble text 1.0, free text 0.7,
              unread bubble 0.35)
  pattern     label kind consistent with its parallel family, and different
              from the crossing family (letters x numbers)
  continuity  share of the line not lost to meaningful interruptions
  parallel    number of comparable parallel lines (grids repeat)
  extension   how far the line runs past the last thing that crosses it
              (grid lines overshoot the building; walls stop at it)
  crossing    number of other candidate lines it crosses
  stroke      thin and/or centre-line (dash-dot) stroke

Negative evidence
  dimension   oblique ticks / extension lines and dimension values along it
  wall        thick stroke, or a one-sided close parallel partner (wall face)
  border      at the page edge, or a page-sized closed frame
  leader      runs into an ordinary word without a bubble
  section     divided bubble, stacked "1 / A301" text, or a slash label
  table       part of a tight stack of equal rows (schedules, title blocks)
  short       shorter than a typical grid line

``score = sum(weight * positive) - sum(weight * penalty)``. The score ranks
candidates and drives configurable thresholds. It is **not** a calibrated
probability and must not be presented as one.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .config import GridDetectionConfig
from .labels import DIMENSION_TEXT, Association, LabelCandidate, label_kind, leader_touch
from .lines import LineCandidate
from .primitives import PageGeometry, Segment, angle_difference, unit_vector
from .systems import AxisGeom, group_systems

POSITIVE = ("bubble", "label", "pattern", "continuity", "parallel", "extension", "crossing", "stroke")
NEGATIVE = ("dimension", "wall", "border", "leader", "section", "table", "short")


@dataclass
class ScoredCandidate:
    candidate: LineCandidate
    components: dict[str, float] = field(default_factory=dict)
    penalties: dict[str, float] = field(default_factory=dict)
    score: float = 0.0
    status: str = "rejected"  # accepted | uncertain | rejected
    label: LabelCandidate | None = None
    label_end: str | None = None
    labels: list[tuple[LabelCandidate, Association]] = field(default_factory=list)
    ambiguous: bool = False
    reasons: list[str] = field(default_factory=list)


def _seg_array(segments: list[Segment]) -> np.ndarray:
    if not segments:
        return np.zeros((0, 4))
    return np.array([[s.x0, s.y0, s.x1, s.y1] for s in segments], dtype=float)


def _crossing_params(cand: LineCandidate, segs: np.ndarray, exclude: set[int], tol: float) -> tuple[np.ndarray, np.ndarray]:
    """Along-line positions where segments cross the candidate, and their indices."""
    if segs.shape[0] == 0:
        return np.zeros(0), np.zeros(0, dtype=int)
    (ax, ay), (bx, by) = cand.start, cand.end
    dx, dy = bx - ax, by - ay
    ex = segs[:, 2] - segs[:, 0]
    ey = segs[:, 3] - segs[:, 1]
    denom = dx * ey - dy * ex
    ok = np.abs(denom) > 1e-9
    denom_safe = np.where(ok, denom, 1.0)
    qx = segs[:, 0] - ax
    qy = segs[:, 1] - ay
    t = (qx * ey - qy * ex) / denom_safe  # along candidate, 0..1
    u = (qx * dy - qy * dx) / denom_safe  # along segment, 0..1
    length = max(cand.length, 1e-6)
    seg_len = np.hypot(ex, ey) + 1e-9
    mask = ok & (t >= -tol / length) & (t <= 1 + tol / length) & (u >= -tol / seg_len) & (u <= 1 + tol / seg_len)
    if exclude:
        idx = np.arange(segs.shape[0])
        mask &= ~np.isin(idx, list(exclude))
    hits = np.nonzero(mask)[0]
    return cand.t0 + t[hits] * length, hits


def _partner_overlap(cand, segs, seg_lengths, seg_angles, exclude, diag) -> dict[int, float]:
    """Length of close parallel line work on each side of the candidate.

    A wall face has its partner face on one side only; an axis drawn down the
    middle of a wall has faces on both sides.
    """
    result = {-1: 0.0, 1: 0.0}
    if segs.shape[0] == 0:
        return result
    ux, uy = unit_vector(cand.angle)
    diff = np.abs(((seg_angles - cand.angle) + 90.0) % 180.0 - 90.0)
    mx = (segs[:, 0] + segs[:, 2]) / 2
    my = (segs[:, 1] + segs[:, 3]) / 2
    gap = (-uy * mx + ux * my) - cand.offset
    mask = (diff <= 2.0) & (np.abs(gap) >= 0.6) & (np.abs(gap) <= 0.012 * diag) & (seg_lengths >= 0.01 * diag)
    for side in (-1, 1):
        idx = np.nonzero(mask & (np.sign(gap) == side))[0]
        intervals = []
        for i in idx:
            if i in exclude:
                continue
            a = ux * segs[i, 0] + uy * segs[i, 1]
            b = ux * segs[i, 2] + uy * segs[i, 3]
            lo, hi = max(min(a, b), cand.t0), min(max(a, b), cand.t1)
            if hi > lo:
                intervals.append((lo, hi))
        result[side] = _union(intervals)
    return result


def _union(intervals: list[tuple[float, float]]) -> float:
    total, current = 0.0, None
    for a, b in sorted(intervals):
        if current is None or a > current[1]:
            if current:
                total += current[1] - current[0]
            current = [a, b]
        else:
            current[1] = max(current[1], b)
    if current:
        total += current[1] - current[0]
    return total


def score_candidates(
    candidates: list[LineCandidate],
    labels: list[LabelCandidate],
    associations: list[Association],
    geometry: PageGeometry,
    config: GridDetectionConfig,
) -> list[ScoredCandidate]:
    frame = geometry.frame
    diag = frame.diagonal
    weights = config.weights
    segs = _seg_array(geometry.segments)
    seg_lengths = np.hypot(segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1]) if segs.size else np.zeros(0)
    seg_angles = (np.degrees(np.arctan2(segs[:, 3] - segs[:, 1], segs[:, 2] - segs[:, 0])) % 180.0) if segs.size else np.zeros(0)
    widths = sorted(s.width for s in geometry.segments if s.length > 0.01 * diag) or [0.5]
    median_width = widths[len(widths) // 2]
    thin_limit = max(0.6 if geometry.mode == "vector" else 1.4, 1.25 * min(median_width, widths[len(widths) // 4] * 2))
    labels_by_id = {label.id: label for label in labels}
    by_candidate: dict[int, list[Association]] = {}
    for assoc in associations:
        by_candidate.setdefault(assoc.candidate_id, []).append(assoc)
    # Fragments inside bubbles (ring arcs, glyph strokes) are not drawing
    # geometry for crossing/tick purposes; raster extraction produces many.
    ignore = np.zeros(segs.shape[0], dtype=bool)
    if segs.size and geometry.circles:
        mids = np.column_stack(((segs[:, 0] + segs[:, 2]) / 2, (segs[:, 1] + segs[:, 3]) / 2))
        for circle in geometry.circles:
            ignore |= np.hypot(mids[:, 0] - circle.cx, mids[:, 1] - circle.cy) <= 1.4 * circle.r
    if segs.size:
        ignore |= seg_lengths < 0.002 * diag
    ignored = set(np.nonzero(ignore)[0].tolist())
    # Ticks and witness lines are standalone short strokes, never pieces of a
    # longer merged line (dashes of a crossing axis, for example).
    in_runs = np.zeros(segs.shape[0], dtype=bool)
    for other in candidates:
        for pid in other.pieces:
            if 0 <= pid < segs.shape[0]:
                in_runs[pid] = True

    scored: list[ScoredCandidate] = []
    for cand in candidates:
        comp: dict[str, float] = {}
        pen: dict[str, float] = {}
        item = ScoredCandidate(candidate=cand)
        assocs = sorted(by_candidate.get(cand.id, []), key=lambda a: -a.quality)
        item.labels = [(labels_by_id[a.label_id], a) for a in assocs]

        # --- bubbles and labels -------------------------------------------
        bubble_ends = {a.end for a in assocs if labels_by_id[a.label_id].is_bubble
                       and not labels_by_id[a.label_id].divided and not labels_by_id[a.label_id].multi_line}
        comp["bubble"] = 1.0 if len(bubble_ends) == 2 else 0.75 if bubble_ends else 0.0
        best_label = None
        best_value = 0.0
        valid_texts = set()
        for label, assoc in item.labels:
            if label.divided or label.multi_line:
                continue
            if label.valid:
                value = 1.0 if label.is_bubble else 0.7
                if label.text_source == "ocr" and (label.confidence or 0) < config.ocr_accept_confidence:
                    # A doubtful reading is evidence of *a* label, not of this one.
                    value *= 0.4 + 0.6 * (label.confidence or 0) / config.ocr_accept_confidence
                valid_texts.add(label.normalised_text)
            elif label.unread:
                value = 0.35
            else:
                value = 0.0
            if value > best_value:
                best_value, best_label = value, (label, assoc)
        comp["label"] = best_value
        if best_label:
            item.label, item.label_end = best_label[0], best_label[1].end
        if any(label.constrained for label, _ in item.labels):
            item.ambiguous = True
            item.reasons.append("label read with a family-constrained OCR pass")
        if len(valid_texts) > 1:
            item.ambiguous = True
            item.reasons.append("labels at the two ends disagree: " + ", ".join(sorted(valid_texts)))

        # --- continuity ---------------------------------------------------
        interrupted = sum(b - a for a, b in cand.gaps)
        comp["continuity"] = max(0.0, 1.0 - interrupted / max(cand.length, 1e-6))

        # --- crossings and extension -------------------------------------
        tol = config.intersection_tolerance * diag * 0.3
        exclude = set(cand.pieces)
        crossing_t, crossing_idx = _crossing_params(cand, segs, exclude | ignored, tol=1.0)
        if crossing_t.size:
            angle_ok = np.array([angle_difference(seg_angles[i], cand.angle) > 20 for i in crossing_idx])
            crossing_t = crossing_t[angle_ok]
            crossing_idx = crossing_idx[angle_ok]
        if crossing_t.size:
            ext_start = float(crossing_t.min() - cand.t0)
            ext_end = float(cand.t1 - crossing_t.max())
            unit = 0.012 * diag
            comp["extension"] = 0.5 * min(1.0, max(0.0, ext_start) / unit) + 0.5 * min(1.0, max(0.0, ext_end) / unit)
        else:
            comp["extension"] = 0.0

        others = [o for o in candidates if o.id != cand.id and angle_difference(o.angle, cand.angle) > 20]
        crosses = 0
        if others:
            other_segs = np.array([o.as_segment() for o in others])
            _, hits = _crossing_params(cand, other_segs, set(), tol=tol)
            crosses = len(hits)
        comp["crossing"] = min(1.0, crosses / 3.0)

        # --- parallels, wall partners, table stacks ------------------------
        siblings = 0
        table_rows = 0
        for other in candidates:
            if other.id == cand.id or angle_difference(other.angle, cand.angle) > config.orientation_tolerance_deg:
                continue
            overlap = min(cand.t1, other.t1) - max(cand.t0, other.t0)
            if overlap <= 0:
                continue
            gap = other.offset - cand.offset
            if abs(gap) >= 0.02 * diag and overlap >= 0.5 * cand.length and other.length >= 0.5 * cand.length:
                siblings += 1
            # Ruled tables: a stack of close parallel rules. An axis between
            # two wall faces has at most two such neighbours.
            if (
                6.0 <= abs(gap) <= 0.015 * diag
                and overlap >= 0.6 * min(cand.length, other.length)
                and min(cand.length, other.length) >= 0.7 * max(cand.length, other.length)
            ):
                table_rows += 1
        comp["parallel"] = min(1.0, siblings / 3.0)

        # --- stroke ------------------------------------------------------
        thin = cand.width <= thin_limit
        comp["stroke"] = (0.5 if thin else 0.0) + (0.5 if cand.dash_dot else 0.3 if cand.dashed else 0.0)

        # --- penalties ---------------------------------------------------
        ux, uy = unit_vector(cand.angle)
        ticks = 0
        extension_lines = 0
        if segs.size:
            mids_x = (segs[:, 0] + segs[:, 2]) / 2
            mids_y = (segs[:, 1] + segs[:, 3]) / 2
            side0 = -uy * segs[:, 0] + ux * segs[:, 1] - cand.offset
            side1 = -uy * segs[:, 2] + ux * segs[:, 3] - cand.offset
            along_t = ux * mids_x + uy * mids_y
            short = seg_lengths < 0.015 * diag
            # A tick or extension line actually crosses the dimension line.
            crossing = (side0 * side1 < 0) & short & ~ignore & ~in_runs
            near = crossing & (along_t >= cand.t0 - 2) & (along_t <= cand.t1 + 2)
            for i in np.nonzero(near)[0]:
                if i in exclude:
                    continue
                diff = angle_difference(seg_angles[i], cand.angle)
                if 25 <= diff <= 65:
                    ticks += 1
                elif diff > 75:
                    extension_lines += 1  # witness line crossing the dimension line
        numeric = 0
        for text in geometry.texts:
            if not DIMENSION_TEXT.match(text.text.strip()):
                continue
            if angle_difference(text.angle % 180.0, cand.angle) > 10:
                continue
            t = ux * text.cx + uy * text.cy
            off = abs(-uy * text.cx + ux * text.cy - cand.offset)
            if cand.t0 <= t <= cand.t1 and 0.2 * text.height <= off <= 2.5 * text.height + 2:
                numeric += 1
        # A 45-degree tick sits on *both* lines where a grid axis crosses a
        # dimension string, so ticks only count alongside the asymmetric
        # evidence: witness lines crossing this line, or dimension values.
        asymmetric = 0.5 * min(1.0, extension_lines / 2.0) + 0.5 * min(1.0, float(numeric))
        pen["dimension"] = min(1.0, asymmetric + (0.25 * min(1.0, ticks / 2.0) if asymmetric > 0 else 0.0))

        thick = cand.width >= 2.0 * thin_limit
        sides = _partner_overlap(cand, segs, seg_lengths, seg_angles, exclude, diag)
        strong = [side for side, cover in sides.items() if cover >= 0.6 * cand.length]
        weak = [side for side, cover in sides.items() if cover >= 0.3 * cand.length]
        one_sided = len(strong) >= 1 and len(weak) == 1
        pen["wall"] = min(1.0, (0.5 if thick else 0.0) + (0.8 if one_sided else 0.0))

        edge = 0.025 * diag
        (sx, sy), (ex_, ey_) = cand.start, cand.end

        def near_edge(px, py):
            return (
                px - frame.x <= edge
                or frame.x + frame.width - px <= edge
                or py - frame.y <= edge
                or frame.y + frame.height - py <= edge
            )

        page_sized = cand.length >= 0.8 * min(frame.width, frame.height) and cand.closed_share > 0.5
        along_edge = near_edge(sx, sy) and near_edge(ex_, ey_) and near_edge(*cand.point((cand.t0 + cand.t1) / 2))
        pen["border"] = 1.0 if along_edge else 0.7 if page_sized else 0.0

        pen["leader"] = 1.0 if (not bubble_ends and leader_touch(cand, geometry, diag)) else 0.0

        section = any(
            label.divided or label.multi_line or "/" in label.original_text for label, _ in item.labels
        )
        pen["section"] = 1.0 if section else 0.0
        pen["table"] = 1.0 if table_rows >= 3 else 0.0
        typical = max(0.05 * diag, 80.0)
        pen["short"] = min(1.0, max(0.0, (typical - cand.length) / (0.5 * typical)))

        item.components = comp
        item.penalties = pen
        scored.append(item)

    _pattern_pass(scored, config, config.intersection_tolerance * diag)

    for item in scored:
        positive = sum(getattr(weights, k) * item.components.get(k, 0.0) for k in POSITIVE)
        negative = sum(getattr(weights, f"{k}_penalty") * item.penalties.get(k, 0.0) for k in NEGATIVE)
        item.score = round(positive - negative, 4)
        labelled = item.label is not None and item.label.valid
        if item.score >= config.accept_score and (labelled or not config.require_label_to_accept) and not item.penalties["section"]:
            item.status = "accepted"
        elif item.score >= config.review_score:
            item.status = "uncertain"
            if not labelled:
                item.reasons.append("no readable grid label")
        else:
            item.status = "rejected"
        if item.ambiguous and item.status == "accepted":
            item.status = "uncertain"
        if (
            item.status == "accepted"
            and item.label is not None
            and item.label.text_source == "ocr"
            and (item.label.confidence or 0) < config.ocr_accept_confidence
        ):
            item.status = "uncertain"
            item.reasons.append("low OCR confidence for the label")
        if (
            item.status == "accepted"
            and config.ocr_require_corroboration
            and item.label is not None
            and item.label.text_source == "ocr"
        ):
            readings = [
                label.normalised_text
                for label, _ in item.labels
                if label.text_source == "ocr" and label.valid and not label.divided and not label.multi_line
            ]
            if len(readings) < 2 or len(set(readings)) != 1:
                item.status = "uncertain"
                item.reasons.append("label read once by OCR; confirm it against the drawing")
        item.reasons.extend(_explain(item))
    return scored


def _pattern_pass(scored: list[ScoredCandidate], config: GridDetectionConfig, tolerance: float) -> None:
    """Label-kind consistency within each parallel family and across families."""
    weights = config.weights

    def provisional(item: ScoredCandidate) -> float:
        positive = sum(getattr(weights, k) * item.components.get(k, 0.0) for k in POSITIVE if k != "pattern")
        negative = sum(getattr(weights, f"{k}_penalty") * item.penalties.get(k, 0.0) for k in NEGATIVE)
        return positive - negative

    # Group by crossing-connected cluster *and* direction, so two plans on one
    # sheet (or a plan and its schedule) do not vote on each other's labels.
    plausible = [item for item in scored if provisional(item) >= config.review_score * 0.6]
    geoms = [AxisGeom(str(i), *item.candidate.as_segment()) for i, item in enumerate(plausible)]
    cluster_of: dict[int, int] = {}
    for number, keys in enumerate(group_systems(geoms, tolerance)):
        for key in keys:
            cluster_of[plausible[int(key)].candidate.id] = number

    def family_key(item: ScoredCandidate) -> tuple[int, int]:
        return (cluster_of.get(item.candidate.id, -1 - item.candidate.id), item.candidate.family)

    families: dict[tuple[int, int], list[ScoredCandidate]] = {}
    for item in scored:
        families.setdefault(family_key(item), []).append(item)
    majority: dict[tuple[int, int], tuple[str, int, int]] = {}
    for family, items in families.items():
        kinds: dict[str, set[str]] = {}
        for item in items:
            if item.label and item.label.valid and provisional(item) >= config.review_score * 0.6:
                kinds.setdefault(label_kind(item.label.normalised_text), set()).add(item.label.normalised_text)
        if kinds:
            kind, members = max(kinds.items(), key=lambda kv: len(kv[1]))
            majority[family] = (kind, len(members), sum(len(v) for v in kinds.values()))
    for item in scored:
        family = family_key(item)
        own = majority.get(family)
        readings = [label for label, _ in item.labels if label.valid and not label.divided and not label.multi_line]
        if own and len({label.normalised_text for label in readings}) > 1:
            # Ends disagree: prefer the reading that fits the family, then the
            # more confident one. The disagreement itself stays flagged.
            readings.sort(
                key=lambda label: (label_kind(label.normalised_text) == own[0], label.confidence if label.confidence is not None else 1.0),
                reverse=True,
            )
            item.label = readings[0]
        if not (item.label and item.label.valid):
            item.components["pattern"] = 0.0
            continue
        kind = label_kind(item.label.normalised_text)
        if own is None or own[2] <= 1:
            own_value = 0.5
        elif kind == own[0] and own[1] >= 2:
            own_value = 1.0
        else:
            own_value = 0.2
        cross_kinds = {
            majority[f][0] for f in majority if f[0] == family[0] and f != family and majority[f][1] >= 2
        }
        if not cross_kinds:
            cross_value = 0.5
        else:
            cross_value = 1.0 if any(k != kind for k in cross_kinds) else 0.3
        item.components["pattern"] = round(0.7 * own_value + 0.3 * cross_value, 4)


def _explain(item: ScoredCandidate) -> list[str]:
    notes = []
    c, p = item.components, item.penalties
    if c.get("bubble", 0) >= 1:
        notes.append("bubbles at both ends")
    elif c.get("bubble", 0) > 0:
        notes.append("bubble at one end")
    if p.get("dimension", 0) >= 0.5:
        notes.append("looks like a dimension line")
    if p.get("wall", 0) >= 0.5:
        notes.append("looks like a wall face")
    if p.get("border", 0) >= 0.5:
        notes.append("drawing border / frame")
    if p.get("section", 0):
        notes.append("section or detail marker")
    if p.get("table", 0):
        notes.append("table or schedule ruling")
    if p.get("leader", 0):
        notes.append("leader to a note")
    if c.get("extension", 0) < 0.3:
        notes.append("does not extend past crossing geometry")
    return notes
