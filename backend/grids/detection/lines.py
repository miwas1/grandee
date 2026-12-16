"""Dominant orientations, parallel grouping and collinear merging.

Input: raw stroke pieces from vector or raster extraction.
Output: :class:`LineCandidate` objects — one per straight run, with the
pieces that support it, the gaps inside it and its stroke/dash character.

* Orientations are found from a length-weighted histogram of segment angles
  (mod 180°). Peaks above a minimum share of total line length are the
  page's dominant directions, so rotated and multiple grid systems need no
  special casing.
* Within a direction family, pieces are clustered by perpendicular offset,
  then merged along the line. Gaps up to ``merge_gap`` are bridged silently
  (dash patterns, fragments). Gaps up to ``meaningful_gap`` are bridged but
  *recorded* (an interrupted grid line). Larger gaps split the run into
  separate candidates so unrelated collinear lines stay apart.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .config import GridDetectionConfig
from .primitives import PageFrame, Segment, angle_difference, unit_vector


@dataclass
class LineCandidate:
    id: int
    family: int
    angle: float  # degrees, [0, 180)
    offset: float  # perpendicular offset (points) at ``angle``
    t0: float  # along-line extent (points)
    t1: float
    pieces: list[int] = field(default_factory=list)
    gaps: list[tuple[float, float]] = field(default_factory=list)  # meaningful interruptions
    covered: float = 0.0  # union length of supporting pieces
    width: float = 0.0
    dashed: bool = False
    dash_pattern: tuple[float, ...] = ()
    dash_dot: bool = False
    piece_count: int = 0
    sources: set[str] = field(default_factory=set)
    closed_share: float = 0.0  # share of support that comes from closed shapes

    @property
    def length(self) -> float:
        return self.t1 - self.t0

    def point(self, t: float) -> tuple[float, float]:
        ux, uy = unit_vector(self.angle)
        # Origin-line normal is (-uy, ux); offset measured along it.
        return (ux * t - uy * self.offset, uy * t + ux * self.offset)

    @property
    def start(self) -> tuple[float, float]:
        return self.point(self.t0)

    @property
    def end(self) -> tuple[float, float]:
        return self.point(self.t1)

    @property
    def coverage(self) -> float:
        return self.covered / self.length if self.length > 0 else 0.0

    def as_segment(self) -> tuple[float, float, float, float]:
        (x0, y0), (x1, y1) = self.start, self.end
        return (x0, y0, x1, y1)


def dominant_orientations(segments: list[Segment], config: GridDetectionConfig) -> list[float]:
    """Length-weighted orientation peaks, refined to sub-degree precision."""
    if not segments:
        return []
    bins = max(1, int(round(180.0 / config.orientation_bin_deg)))
    hist = np.zeros(bins)
    angles = np.array([s.angle for s in segments])
    lengths = np.array([s.length for s in segments])
    idx = (np.floor(angles / 180.0 * bins).astype(int)) % bins
    np.add.at(hist, idx, lengths)
    smooth = hist + 0.5 * np.roll(hist, 1) + 0.5 * np.roll(hist, -1)
    total = lengths.sum()
    peaks: list[float] = []
    order = np.argsort(-smooth)
    for b in order:
        if smooth[b] < config.orientation_peak_min_share * total:
            break
        if smooth[b] < smooth[(b - 1) % bins] or smooth[b] < smooth[(b + 1) % bins]:
            continue
        centre = (b + 0.5) * 180.0 / bins
        if any(angle_difference(centre, p) < 1.5 * config.orientation_tolerance_deg for p in peaks):
            continue
        # Refine with a length-weighted circular mean of nearby segments.
        near = [s for s in segments if angle_difference(s.angle, centre) <= config.orientation_tolerance_deg]
        if near:
            doubled = sum(s.length * complex(math.cos(math.radians(2 * s.angle)), math.sin(math.radians(2 * s.angle))) for s in near)
            centre = (math.degrees(math.atan2(doubled.imag, doubled.real)) / 2) % 180.0
        peaks.append(centre)
    return peaks


def _intervals_union(intervals: list[tuple[float, float]]) -> float:
    total = 0.0
    current_start = current_end = None
    for a, b in sorted(intervals):
        if current_end is None or a > current_end:
            if current_end is not None:
                total += current_end - current_start
            current_start, current_end = a, b
        else:
            current_end = max(current_end, b)
    if current_end is not None:
        total += current_end - current_start
    return total


def _gap_is_crossed(crossers: np.ndarray, theta: float, before: list, after: list) -> bool:
    """Is anything drawn across the line inside the gap between two runs?

    A grid line interrupted inside a building still has walls or other axes
    crossing the interruption. Two collinear axes of *separate* plans have
    blank paper between them, so they are not joined.
    """
    if crossers.shape[0] == 0:
        return False
    ux, uy = unit_vector(theta)
    rows = before + after
    total = sum(r[3].length for r in rows) or 1.0
    offset = sum(r[0] * r[3].length for r in rows) / total
    g0 = max(r[2] for r in before)
    g1 = min(r[1] for r in after)
    pad = 0.1 * (g1 - g0)
    s0 = -uy * crossers[:, 0] + ux * crossers[:, 1] - offset
    s1 = -uy * crossers[:, 2] + ux * crossers[:, 3] - offset
    crossing = s0 * s1 < 0
    if not crossing.any():
        return False
    t0 = ux * crossers[:, 0] + uy * crossers[:, 1]
    t1 = ux * crossers[:, 2] + uy * crossers[:, 3]
    with np.errstate(divide="ignore", invalid="ignore"):
        t = t0 + (t1 - t0) * (s0 / (s0 - s1))
    inside = crossing & (t >= g0 - pad) & (t <= g1 + pad)
    return bool(inside.any())


def _span_union(rows: list) -> float:
    return _intervals_union([(r[1], r[2]) for r in rows])


def _fit_angle(pieces: list[Segment], fallback: float) -> float:
    weight = sum(p.length for p in pieces)
    if weight <= 0:
        return fallback
    doubled = sum(p.length * complex(math.cos(math.radians(2 * p.angle)), math.sin(math.radians(2 * p.angle))) for p in pieces)
    angle = (math.degrees(math.atan2(doubled.imag, doubled.real)) / 2) % 180.0
    return angle if angle_difference(angle, fallback) < 3 else fallback


def build_candidates(
    segments: list[Segment], frame: PageFrame, config: GridDetectionConfig, offset_tolerance: float | None = None
) -> tuple[list[LineCandidate], list[float]]:
    diag = frame.diagonal
    usable = [s for s in segments if s.length >= config.min_segment_length * diag]
    orientations = dominant_orientations(usable, config)
    candidates: list[LineCandidate] = []
    offset_tol = max(config.collinear_offset_pt, offset_tolerance or 0.0)
    merge_gap = config.merge_gap * diag
    meaningful_gap = config.meaningful_gap * diag
    min_len = max(config.min_axis_length * diag, config.min_axis_length_pt)
    substantial = config.substantial_run * diag

    for family, theta in enumerate(orientations):
        members = [s for s in usable if angle_difference(s.angle, theta) <= config.orientation_tolerance_deg]
        if not members:
            continue
        ux, uy = unit_vector(theta)
        crossers = np.array(
            [[s.x0, s.y0, s.x1, s.y1] for s in usable if angle_difference(s.angle, theta) > 20]
        ).reshape(-1, 4)
        rows = []
        for s in members:
            mx, my = s.midpoint
            off = -uy * mx + ux * my
            a = ux * s.x0 + uy * s.y0
            b = ux * s.x1 + uy * s.y1
            rows.append((off, min(a, b), max(a, b), s))
        rows.sort(key=lambda r: r[0])

        # Cluster by offset; cap the spread so chains cannot drift.
        clusters: list[list] = []
        for row in rows:
            if clusters and row[0] - clusters[-1][0][0] <= offset_tol * 1.5 and row[0] - clusters[-1][-1][0] <= offset_tol:
                clusters[-1].append(row)
            else:
                clusters.append([row])

        for cluster in clusters:
            cluster.sort(key=lambda r: r[1])
            # Stage 1: bridge dash-sized gaps only.
            pieces_runs: list[list] = []
            for row in cluster:
                if pieces_runs and row[1] - max(r[2] for r in pieces_runs[-1]) <= merge_gap:
                    pieces_runs[-1].append(row)
                else:
                    pieces_runs.append([row])
            # Stage 2: bridge an interruption only between two substantial
            # runs, so a stray collinear stub (dimension extension line, tick)
            # is not glued onto a grid line across a large gap.
            runs: list[list] = []
            for part in pieces_runs:
                if runs:
                    previous = runs[-1]
                    gap = min(r[1] for r in part) - max(r[2] for r in previous)
                    prev_len = _span_union(previous)
                    part_len = _span_union(part)
                    if (
                        gap <= meaningful_gap
                        and min(prev_len, part_len) >= substantial
                        and _gap_is_crossed(crossers, theta, previous, part)
                    ):
                        previous.extend(part)
                        continue
                runs.append(list(part))
            for run in runs:
                if max(r[2] for r in run) - min(r[1] for r in run) < min_len:
                    continue
                pieces = [r[3] for r in run]
                candidate = _make_candidate(len(candidates), family, theta, pieces, merge_gap)
                candidates.append(candidate)
    return candidates, orientations


def _make_candidate(cid: int, family: int, theta: float, pieces: list[Segment], merge_gap: float) -> LineCandidate:
    """Describe one merged run in the frame of its own fitted angle."""
    angle = _fit_angle(pieces, theta)
    ux, uy = unit_vector(angle)
    spans = []
    for p in pieces:
        a = ux * p.x0 + uy * p.y0
        b = ux * p.x1 + uy * p.y1
        spans.append((min(a, b), max(a, b), p))
    spans.sort(key=lambda item: item[0])
    total_len = sum(p.length for p in pieces) or 1.0
    offset = sum((-uy * p.midpoint[0] + ux * p.midpoint[1]) * p.length for p in pieces) / total_len

    gaps: list[tuple[float, float]] = []
    small_gaps: list[float] = []
    reach = None
    for a, b, _ in spans:
        if reach is not None and a > reach:
            gap = a - reach
            if gap > merge_gap:
                gaps.append((reach, a))
            else:
                small_gaps.append(gap)
        reach = b if reach is None else max(reach, b)

    widths = sorted(p.width for p in pieces)
    dash_arrays = [p.dash for p in pieces if p.dash]
    dash_pattern = max(dash_arrays, key=len) if dash_arrays else ()
    # Fragmented runs with regular gaps read as dashes too.
    regular = len(small_gaps) >= 4 and float(np.std(small_gaps)) <= 0.6 * (float(np.mean(small_gaps)) + 1e-6)
    positive = [v for v in dash_pattern if v > 0]
    dash_dot = len(dash_pattern) >= 4 and bool(positive) and max(dash_pattern) >= 2.5 * min(positive)
    if not dash_dot and regular and len(spans) >= 6:
        # Alternating long and short pieces = dash-dot drawn as fragments.
        ordered = [b - a for a, b, _ in spans]
        alternating = sum(1 for x, y in zip(ordered, ordered[1:]) if x > 2.2 * y or y > 2.2 * x)
        dash_dot = alternating >= 0.6 * (len(ordered) - 1)

    return LineCandidate(
        id=cid,
        family=family,
        angle=angle,
        offset=offset,
        t0=spans[0][0],
        t1=max(b for _, b, _ in spans),
        pieces=[p.id for p in pieces],
        gaps=gaps,
        covered=_intervals_union([(a, b) for a, b, _ in spans]),
        width=widths[len(widths) // 2],
        dashed=bool(dash_pattern) or regular,
        dash_pattern=tuple(round(v, 2) for v in dash_pattern),
        dash_dot=dash_dot,
        piece_count=len(pieces),
        sources={p.source for p in pieces},
        closed_share=sum(p.length for p in pieces if p.closed_shape) / total_len,
    )


def split_at_bubbles(
    candidates: list[LineCandidate],
    segments: list[Segment],
    circles: list,
    frame: PageFrame,
    config: GridDetectionConfig,
) -> list[LineCandidate]:
    """Cut candidates where a bubble sits on the line's interior.

    Grid lines stop at their bubbles. When collinear geometry beyond a bubble
    (dimension extension lines, a neighbouring plan's axis) was merged into a
    run, the bubble marks the true end; the part beyond becomes a separate
    candidate and is scored on its own merits.
    """
    by_id = {s.id: s for s in segments}
    min_len = max(config.min_axis_length * frame.diagonal, config.min_axis_length_pt)
    merge_gap = config.merge_gap * frame.diagonal
    result: list[LineCandidate] = []
    for cand in candidates:
        ux, uy = unit_vector(cand.angle)
        cuts = []
        for circle in circles:
            off = abs((-uy * circle.cx + ux * circle.cy) - cand.offset)
            if off > max(0.35 * circle.r, 0.8):
                continue
            t = ux * circle.cx + uy * circle.cy
            if cand.t0 + 0.5 * circle.r < t < cand.t1 - 0.5 * circle.r:
                cuts.append((t - circle.r, t + circle.r))
        if not cuts:
            result.append(cand)
            continue
        cuts.sort()
        intervals = []
        start = cand.t0
        for a, b in cuts:
            if a > start:
                intervals.append((start, a))
            start = max(start, b)
        if start < cand.t1:
            intervals.append((start, cand.t1))
        for lo, hi in intervals:
            if hi - lo < min_len:
                continue
            pieces = []
            for pid in cand.pieces:
                piece = by_id.get(pid)
                if piece is None:
                    continue
                pa = ux * piece.x0 + uy * piece.y0
                pb = ux * piece.x1 + uy * piece.y1
                s0, s1 = max(min(pa, pb), lo), min(max(pa, pb), hi)
                if s1 - s0 <= 0.5:
                    continue
                if pa <= pb:
                    f0, f1 = (s0 - pa) / (pb - pa or 1), (s1 - pa) / (pb - pa or 1)
                else:
                    f0, f1 = (pa - s1) / (pa - pb or 1), (pa - s0) / (pa - pb or 1)
                dx, dy = piece.x1 - piece.x0, piece.y1 - piece.y0
                pieces.append(
                    Segment(
                        piece.x0 + dx * f0,
                        piece.y0 + dy * f0,
                        piece.x0 + dx * f1,
                        piece.y0 + dy * f1,
                        width=piece.width,
                        dash=piece.dash,
                        source=piece.source,
                        closed_shape=piece.closed_shape,
                        id=piece.id,
                    )
                )
            if pieces:
                result.append(_make_candidate(0, cand.family, cand.angle, pieces, merge_gap))
    for index, cand in enumerate(result):
        cand.id = index
    return result
