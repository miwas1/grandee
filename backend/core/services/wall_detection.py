"""Automatic architectural wall suggestions from native vector line work.

Stage 4A. This module is pure geometry: it never writes to the database, the
bill or the occurrence table. It reuses the Day 2/3 pdfminer extraction output
(``benchmarks.detectors.vector_geometry.PageVectorData``) and turns parallel
line families into editable wall proposals.

Coordinates inside this module are PDF points on the unrotated page (the same
aspect-correct space as the vector extractor). Only the returned payload is
normalised to page fractions. A separation between two face lines is reported
in *paper points* and is never treated as a physical wall thickness; the
service layer attaches sheet and grid references.

Pipeline:
1. Filter title blocks, legends, dimensions, furniture/frame candidates and
   confirmed grid axes using provenance, line families and region masks while
   preserving evidence for every rejection. A line coincident with a grid axis
   is rescued when it forms a supported parallel pair (a wall face).
2. Cluster nearly collinear fragments per orientation family (angles modulo
   180 degrees) and merge gaps that are fragments or supported by an opening.
3. Estimate plausible face-separation bands from repeated parallel pairs on
   this view, then pair faces using Shapely STRtree neighbourhood queries,
   perpendicular separation, shared projected length, extent agreement and
   junction support.
4. Derive provisional centrelines and both faces, split at genuine branches,
   keep parent runs across supported openings and flag ambiguous runs.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field

from shapely.geometry import LineString, Point, box as shapely_box
from shapely.strtree import STRtree

DETECTOR_VERSION = "wall-suggest-1"

DEFAULT_SETTINGS: dict = {
    "version": DETECTOR_VERSION,
    "angle_tolerance_deg": 2.5,
    "collinear_tolerance_pt": 1.6,
    "merge_gap_pt": 4.0,
    "opening_gap_max_pt": 80.0,
    "opening_tolerance_pt": 14.0,
    "min_segment_pt": 5.0,
    "min_wall_length_pt": 28.0,
    "min_separation_pt": 1.6,
    "max_separation_pt": 28.0,
    "band_tolerance_pt": 1.2,
    "min_overlap_ratio": 0.35,
    "min_overlap_pt": 14.0,
    "junction_tolerance_pt": 6.0,
    "furniture_max_pt": 30.0,
    "text_block_min_words": 4,
    "text_block_cell_pt": 110.0,
}

_DIM_TEXT = re.compile(r"^\s*[0-9][0-9,.'\"]*\s*(mm|m|cm)?\s*$", re.IGNORECASE)


def resolve_settings(overrides: dict | None) -> dict:
    """Return a complete settings dict with only known numeric keys overridden."""
    merged = dict(DEFAULT_SETTINGS)
    if overrides:
        for key, value in overrides.items():
            if key == "version":
                continue
            if key not in merged:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if not math.isfinite(float(value)) or float(value) <= 0:
                continue
            merged[key] = float(value)
    return merged


def settings_key(settings: dict) -> str:
    canonical = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16]


def _round(value: float, places: int = 4) -> float:
    return round(float(value), places)


def _angle_diff(a: float, b: float) -> float:
    diff = abs(a - b) % 180.0
    return min(diff, 180.0 - diff)


def _circular_mean(angles: list[float], weights: list[float] | None = None) -> float:
    if not angles:
        return 0.0
    use = weights if weights is not None and len(weights) == len(angles) else [1.0] * len(angles)
    x = sum(w * math.cos(math.radians(2.0 * a)) for a, w in zip(angles, use))
    y = sum(w * math.sin(math.radians(2.0 * a)) for a, w in zip(angles, use))
    if abs(x) < 1e-12 and abs(y) < 1e-12:
        return angles[0] % 180.0
    return (math.degrees(math.atan2(y, x)) / 2.0) % 180.0


@dataclass
class _VLine:
    id: int
    x0: float
    y0: float
    x1: float
    y1: float
    width: float = 0.0
    dash: tuple = ()
    closed_shape: bool = False
    flags: set = field(default_factory=set)

    @property
    def length(self) -> float:
        return math.hypot(self.x1 - self.x0, self.y1 - self.y0)

    @property
    def angle(self) -> float:
        return math.degrees(math.atan2(self.y1 - self.y0, self.x1 - self.x0)) % 180.0

    @property
    def midpoint(self) -> tuple[float, float]:
        return ((self.x0 + self.x1) / 2.0, (self.y0 + self.y1) / 2.0)

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        return (min(self.x0, self.x1), min(self.y0, self.y1), max(self.x0, self.x1), max(self.y0, self.y1))

    def coords(self) -> list[tuple[float, float]]:
        return [(self.x0, self.y0), (self.x1, self.y1)]


@dataclass
class _Run:
    id: int
    family: int
    angle: float
    s: float
    t0: float
    t1: float
    pieces: list = field(default_factory=list)  # (line_id, t0, t1)
    gaps: list = field(default_factory=list)  # {t0, t1, kind, opening_ids}
    primitive_ids: list = field(default_factory=list)
    flags: set = field(default_factory=set)
    closed_shape: bool = False
    width: float = 0.0

    @property
    def length(self) -> float:
        return max(0.0, self.t1 - self.t0)

    def point(self, t: float, offset: float | None = None) -> tuple[float, float]:
        ux, uy = math.cos(math.radians(self.angle)), math.sin(math.radians(self.angle))
        nx, ny = -uy, ux
        s = self.s if offset is None else offset
        return (t * ux + s * nx, t * uy + s * ny)

    def line(self, offset: float | None = None) -> LineString:
        return LineString([self.point(self.t0, offset), self.point(self.t1, offset)])


def _as_line(item) -> _VLine:
    if isinstance(item, dict):
        return _VLine(
            id=int(item.get("id", -1)),
            x0=float(item["x0"]),
            y0=float(item["y0"]),
            x1=float(item["x1"]),
            y1=float(item["y1"]),
            width=float(item.get("width", 0.0) or 0.0),
            dash=tuple(item.get("dash") or ()),
            closed_shape=bool(item.get("closed_shape", False)),
        )
    return _VLine(
        id=int(getattr(item, "id", -1)),
        x0=float(item.x0),
        y0=float(item.y0),
        x1=float(item.x1),
        y1=float(item.y1),
        width=float(getattr(item, "width", 0.0) or 0.0),
        dash=tuple(getattr(item, "dash", ()) or ()),
        closed_shape=bool(getattr(item, "closed_shape", False)),
    )


def _text_items(texts) -> list[tuple[str, float, float, float, float]]:
    out = []
    for text in texts or []:
        if isinstance(text, dict):
            value = str(text.get("text", ""))
            cx, cy = float(text.get("cx", 0.0)), float(text.get("cy", 0.0))
            width = float(text.get("width", 0.0) or 0.0)
            height = float(text.get("height", 0.0) or 0.0)
        else:
            value = str(getattr(text, "text", ""))
            cx, cy = float(getattr(text, "cx", 0.0)), float(getattr(text, "cy", 0.0))
            width = float(getattr(text, "width", 0.0) or 0.0)
            height = float(getattr(text, "height", 0.0) or 0.0)
        if value.strip():
            out.append((value, cx, cy, width, height))
    return out


def _norm_region_to_pt(region, frame) -> tuple[float, float, float, float]:
    if not region or len(region) != 4:
        return (frame.x, frame.y, frame.x + frame.width, frame.y + frame.height)
    x0, y0, x1, y1 = [float(v) for v in region]
    x0, x1 = sorted((max(0.0, min(1.0, x0)), max(0.0, min(1.0, x1))))
    y0, y1 = sorted((max(0.0, min(1.0, y0)), max(0.0, min(1.0, y1))))
    return (
        frame.x + x0 * frame.width,
        frame.y + y0 * frame.height,
        frame.x + x1 * frame.width,
        frame.y + y1 * frame.height,
    )


def _clip_segment_to_box(line: _VLine, box: tuple[float, float, float, float]) -> float:
    """Length of the part of ``line`` inside ``box`` (axis-aligned)."""
    try:
        clipped = LineString(line.coords()).intersection(shapely_box(*box))
    except Exception:
        return 0.0
    if clipped.is_empty:
        return 0.0
    if clipped.geom_type == "LineString":
        return clipped.length
    if clipped.geom_type == "MultiLineString":
        return sum(part.length for part in clipped.geoms)
    return 0.0


def _clip_t_range(
    t0: float,
    t1: float,
    angle: float,
    s: float,
    box: tuple[float, float, float, float],
) -> tuple[float, float] | None:
    """Clip a line parameter range ``p(t) = t*u + s*n`` to an axis box."""
    ux, uy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    nx, ny = -uy, ux
    px0 = s * nx
    py0 = s * ny
    lo, hi = t0, t1
    for origin, direction, bmin, bmax in (
        (px0, ux, box[0], box[2]),
        (py0, uy, box[1], box[3]),
    ):
        if abs(direction) < 1e-12:
            if origin < bmin or origin > bmax:
                return None
            continue
        ta = (bmin - origin) / direction
        tb = (bmax - origin) / direction
        if ta > tb:
            ta, tb = tb, ta
        lo = max(lo, ta)
        hi = min(hi, tb)
    if hi - lo <= 1e-6:
        return None
    return lo, hi


def _text_block_masks(texts: list[tuple[str, float, float, float, float]], settings: dict):
    cell = settings["text_block_cell_pt"]
    bins: dict[tuple[int, int], list[tuple[float, float]]] = defaultdict(list)
    for value, cx, cy, _w, _h in texts:
        bins[(math.floor(cx / cell), math.floor(cy / cell))].append((cx, cy))
    dense = {key for key, items in bins.items() if len(items) >= int(settings["text_block_min_words"])}
    if not dense:
        return []
    # Merge 8-connected dense cells into blocks.
    boxes = []
    seen = set()
    for start in dense:
        if start in seen:
            continue
        stack = [start]
        seen.add(start)
        component = []
        while stack:
            key = stack.pop()
            component.append(key)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    neighbour = (key[0] + dx, key[1] + dy)
                    if neighbour in dense and neighbour not in seen:
                        seen.add(neighbour)
                        stack.append(neighbour)
        xs = [k[0] for k in component]
        ys = [k[1] for k in component]
        pad = cell * 0.75
        boxes.append(
            (
                min(xs) * cell - pad,
                min(ys) * cell - pad,
                (max(xs) + 1) * cell + pad,
                (max(ys) + 1) * cell + pad,
            )
        )
    return boxes


def _dimension_flag(line: _VLine, texts: list[tuple[str, float, float, float, float]], settings: dict) -> bool:
    length = line.length
    if length <= 1e-9:
        return False
    ux = (line.x1 - line.x0) / length
    uy = (line.y1 - line.y0) / length
    for value, cx, cy, width, height in texts:
        if not _DIM_TEXT.match(value):
            continue
        rx, ry = cx - line.x0, cy - line.y0
        along = rx * ux + ry * uy
        if along < -8.0 or along > length + 8.0:
            continue
        perpendicular = abs(-uy * rx + ux * ry)
        if perpendicular <= max(10.0, height + 4.0):
            return True
    return False


def _grid_axis_flag(
    line: _VLine,
    grid_axes: list[dict],
    settings: dict,
) -> bool:
    if not grid_axes:
        return False
    length = line.length
    if length <= 1e-9:
        return False
    ux = (line.x1 - line.x0) / length
    uy = (line.y1 - line.y0) / length
    mx, my = line.midpoint
    for axis in grid_axes:
        try:
            ax0, ay0, ax1, ay1 = [float(axis[k]) for k in ("x0", "y0", "x1", "y1")]
        except (KeyError, TypeError, ValueError):
            continue
        alen = math.hypot(ax1 - ax0, ay1 - ay0)
        if alen <= 1e-9:
            continue
        a_angle = math.degrees(math.atan2(ay1 - ay0, ax1 - ax0)) % 180.0
        if _angle_diff(line.angle, a_angle) > settings["angle_tolerance_deg"]:
            continue
        aux, auy = (ax1 - ax0) / alen, (ay1 - ay0) / alen
        perpendicular = abs(-auy * (mx - ax0) + aux * (my - ay0))
        if perpendicular > settings["collinear_tolerance_pt"] * 1.25:
            continue
        # Along-axis overlap of this stroke with the confirmed axis.
        p0 = (line.x0 - ax0) * aux + (line.y0 - ay0) * auy
        p1 = (line.x1 - ax0) * aux + (line.y1 - ay0) * auy
        lo, hi = min(p0, p1), max(p0, p1)
        overlap = max(0.0, min(hi, alen) - max(lo, 0.0))
        if overlap >= 0.5 * min(length, alen):
            return True
    return False


def _openings_in_points(openings) -> list[dict]:
    out = []
    for item in openings or []:
        if not isinstance(item, dict):
            continue
        if item.get("bbox") and len(item["bbox"]) == 4:
            x0, y0, x1, y1 = [float(v) for v in item["bbox"]]
            out.append(
                {
                    "occurrence_id": str(item.get("id") or item.get("occurrence_id") or ""),
                    "category": item.get("category", ""),
                    "tag": item.get("tag", ""),
                    "reference": item.get("reference", ""),
                    "bbox": (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)),
                    "centre": ((x0 + x1) / 2.0, (y0 + y1) / 2.0),
                }
            )
        elif item.get("x") is not None and item.get("y") is not None:
            x, y = float(item["x"]), float(item["y"])
            out.append(
                {
                    "occurrence_id": str(item.get("id") or item.get("occurrence_id") or ""),
                    "category": item.get("category", ""),
                    "tag": item.get("tag", ""),
                    "reference": item.get("reference", ""),
                    "bbox": None,
                    "centre": (x, y),
                }
            )
    return out


def _opening_projection(opening: dict, angle: float) -> tuple[float, float, float]:
    ux, uy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    nx, ny = -uy, ux
    bbox = opening.get("bbox")
    if bbox:
        corners = [(bbox[0], bbox[1]), (bbox[0], bbox[3]), (bbox[2], bbox[1]), (bbox[2], bbox[3])]
        ts = [c[0] * ux + c[1] * uy for c in corners]
        ss = [c[0] * nx + c[1] * ny for c in corners]
        return min(ts), max(ts), (min(ss) + max(ss)) / 2.0
    cx, cy = opening["centre"]
    t = cx * ux + cy * uy
    s = cx * nx + cy * ny
    return t - 1.0, t + 1.0, s


def _orientation_families(lines: list[_VLine], angle_tol: float) -> list[dict]:
    families: list[dict] = []
    for line in sorted(lines, key=lambda row: -row.length):
        angle = line.angle
        best = None
        for index, family in enumerate(families):
            diff = _angle_diff(angle, family["angle"])
            if diff <= angle_tol and (best is None or diff < best[0]):
                best = (diff, index)
        if best is not None:
            family = families[best[1]]
            family["members"].append(line)
            family["angle"] = _circular_mean(
                [row.angle for row in family["members"]],
                [row.length for row in family["members"]],
            )
        else:
            families.append({"angle": angle, "members": [line]})
    for index, family in enumerate(families):
        family["id"] = index
    return families


def _build_runs(
    family: dict,
    openings: list[dict],
    settings: dict,
    run_id_start: int,
) -> list[_Run]:
    angle = family["angle"]
    ux, uy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    nx, ny = -uy, ux
    projected = []
    for line in family["members"]:
        s = ((line.x0 + line.x1) / 2.0) * nx + ((line.y0 + line.y1) / 2.0) * ny
        t0 = line.x0 * ux + line.y0 * uy
        t1 = line.x1 * ux + line.y1 * uy
        if t0 > t1:
            t0, t1 = t1, t0
        projected.append({"line": line, "s": s, "t0": t0, "t1": t1})
    projected.sort(key=lambda row: (row["s"], row["t0"]))
    collinear_tol = settings["collinear_tolerance_pt"]
    clusters: list[dict] = []
    for row in projected:
        if clusters and abs(row["s"] - clusters[-1]["s"]) <= collinear_tol:
            cluster = clusters[-1]
            total = sum(item["line"].length for item in cluster["items"]) + row["line"].length
            cluster["s"] = (
                cluster["s"] * (total - row["line"].length) + row["s"] * row["line"].length
            ) / max(total, 1e-9)
            cluster["items"].append(row)
        else:
            clusters.append({"s": row["s"], "items": [row]})

    opening_proj = [(opening, _opening_projection(opening, angle)) for opening in openings]
    merge_gap = settings["merge_gap_pt"]
    opening_gap_max = settings["opening_gap_max_pt"]
    opening_tol = settings["opening_tolerance_pt"]
    runs: list[_Run] = []
    next_id = run_id_start
    for cluster in clusters:
        s_value = cluster["s"]
        fragments = sorted(cluster["items"], key=lambda row: (row["t0"], row["t1"]))
        merged: list[dict] = []
        for row in fragments:
            if merged and row["t0"] <= merged[-1]["t1"] + 1e-6:
                merged[-1]["t1"] = max(merged[-1]["t1"], row["t1"])
                merged[-1]["items"].append(row)
                continue
            if merged:
                gap = row["t0"] - merged[-1]["t1"]
                opening_ids = []
                for opening, (ot0, ot1, os_value) in opening_proj:
                    if abs(os_value - s_value) > opening_tol:
                        continue
                    if ot1 >= merged[-1]["t1"] - 1.5 and ot0 <= row["t0"] + 1.5:
                        opening_ids.append(opening["occurrence_id"])
                if gap <= merge_gap:
                    gap_start = merged[-1]["t1"]
                    merged[-1]["t1"] = max(merged[-1]["t1"], row["t1"])
                    merged[-1]["gaps"].append(
                        {
                            "t0": gap_start,
                            "t1": row["t0"],
                            "kind": "opening" if opening_ids else "inferred_fragment",
                            "opening_ids": opening_ids,
                        }
                    )
                    merged[-1]["items"].append(row)
                    continue
                if gap <= opening_gap_max and opening_ids:
                    gap_start = merged[-1]["t1"]
                    merged[-1]["t1"] = max(merged[-1]["t1"], row["t1"])
                    merged[-1]["gaps"].append(
                        {
                            "t0": gap_start,
                            "t1": row["t0"],
                            "kind": "opening",
                            "opening_ids": opening_ids,
                        }
                    )
                    merged[-1]["items"].append(row)
                    continue
            merged.append(
                {
                    "t0": row["t0"],
                    "t1": row["t1"],
                    "items": [row],
                    "gaps": [],
                }
            )
        for piece in merged:
            items = piece["items"]
            runs.append(
                _Run(
                    id=next_id,
                    family=family["id"],
                    angle=angle,
                    s=s_value,
                    t0=piece["t0"],
                    t1=piece["t1"],
                    pieces=[(row["line"].id, row["t0"], row["t1"]) for row in items],
                    gaps=piece["gaps"],
                    primitive_ids=[row["line"].id for row in items],
                    flags=set().union(*(row["line"].flags for row in items)),
                    closed_shape=all(row["line"].closed_shape for row in items),
                    width=sum(row["line"].width for row in items) / max(len(items), 1),
                )
            )
            next_id += 1
    return runs


def _run_junction_support(run: _Run, all_runs: list[_Run], tree: STRtree, settings: dict) -> int:
    tol = settings["junction_tolerance_pt"]
    count = 0
    for t in (run.t0, run.t1):
        point = Point(run.point(t))
        try:
            nearby = tree.query(point.buffer(tol))
        except Exception:
            nearby = []
        for index in nearby:
            other = all_runs[int(index)]
            if other.id == run.id:
                continue
            distance = other.line().distance(point)
            if distance <= tol:
                count += 1
                break
    return count


def _pair_geometry(run_a: _Run, run_b: _Run) -> dict:
    separation = abs(run_a.s - run_b.s)
    t0 = max(run_a.t0, run_b.t0)
    t1 = min(run_a.t1, run_b.t1)
    overlap = max(0.0, t1 - t0)
    shorter = max(min(run_a.length, run_b.length), 1e-9)
    return {
        "separation": separation,
        "t0": t0,
        "t1": t1,
        "overlap": overlap,
        "overlap_ratio": overlap / shorter,
    }


def _candidate_key(plane: dict, version: str) -> str:
    payload = "|".join(
        [
            version,
            f"{plane['angle_deg']:.3f}",
            f"{plane['s']:.3f}",
            f"{plane['t0']:.3f}",
            f"{plane['t1']:.3f}",
            f"{plane['separation_pt']:.3f}",
        ]
    )
    return "ws_" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _plane_points(plane: dict, t0: float, t1: float, s: float) -> list[tuple[float, float]]:
    angle = math.radians(plane["angle_deg"])
    ux, uy = math.cos(angle), math.sin(angle)
    nx, ny = -uy, ux
    return [(t0 * ux + s * nx, t0 * uy + s * ny), (t1 * ux + s * nx, t1 * uy + s * ny)]


def _refresh_geometry(
    candidate: dict,
    frame,
    region_box: tuple[float, float, float, float],
    settings: dict,
) -> dict | None:
    """Recompute normalised geometry fields from the candidate's plane."""
    plane = candidate["plane"]
    clipped = _clip_t_range(plane["t0"], plane["t1"], plane["angle_deg"], plane["s"], region_box)
    if clipped is None:
        return None
    t0, t1 = clipped
    if t1 - t0 < max(2.0, settings["min_wall_length_pt"] * 0.25):
        return None
    plane["t0"], plane["t1"] = t0, t1
    separation = plane["separation_pt"]
    center = _plane_points(plane, t0, t1, plane["s"])
    face_a = _plane_points(plane, t0, t1, plane["s"] - separation / 2.0)
    face_b = _plane_points(plane, t0, t1, plane["s"] + separation / 2.0)
    candidate["candidate_id"] = _candidate_key(plane, settings["version"])
    candidate["centerline"] = [list(frame.normalise(*p)) for p in center]
    candidate["centerline_pt"] = [[_round(p[0], 3), _round(p[1], 3)] for p in center]
    candidate["faces"] = {
        "a": [list(frame.normalise(*p)) for p in face_a],
        "b": [list(frame.normalise(*p)) for p in face_b],
    }
    candidate["length_pt"] = _round(t1 - t0, 3)
    candidate["separation_pt"] = _round(separation, 3)
    candidate["physical_thickness_m"] = None
    candidate["orientation_deg"] = _round(plane["angle_deg"], 3)
    evidence = candidate.setdefault("evidence", {})
    gaps = []
    for gap in evidence.get("gaps", []):
        g0, g1 = max(t0, gap["t0"]), min(t1, gap["t1"])
        if g1 <= g0:
            continue
        points = _plane_points(plane, g0, g1, plane["s"])
        gaps.append(
            {
                **gap,
                "t0": _round(g0, 3),
                "t1": _round(g1, 3),
                "points": [list(frame.normalise(*p)) for p in points],
            }
        )
    evidence["gaps"] = gaps
    return candidate


def _make_candidate(
    plane: dict,
    frame,
    region_box: tuple[float, float, float, float],
    settings: dict,
    *,
    evidence: dict,
    score: float,
    ambiguous_reasons: list[str],
    manual_edits: int = 0,
) -> dict | None:
    candidate = {
        "candidate_id": "",
        "plane": {
            "angle_deg": _round(plane["angle_deg"], 4),
            "s": _round(plane["s"], 4),
            "t0": float(plane["t0"]),
            "t1": float(plane["t1"]),
            "separation_pt": float(plane["separation_pt"]),
        },
        "classification": "provisional",
        "internal_external": "unclassified",
        "score": _round(score, 3),
        "ambiguous": bool(ambiguous_reasons),
        "ambiguous_reasons": list(ambiguous_reasons),
        "evidence": evidence,
        "manual_edits": manual_edits,
    }
    refreshed = _refresh_geometry(candidate, frame, region_box, settings)
    return refreshed


def _split_candidate_at(candidate: dict, split_ts: list[float], frame, region_box, settings, reason: str):
    plane = candidate["plane"]
    cuts = sorted({t for t in split_ts if plane["t0"] + 0.5 < t < plane["t1"] - 0.5})
    if not cuts:
        return [candidate]
    bounds = [plane["t0"], *cuts, plane["t1"]]
    parts = []
    for index in range(len(bounds) - 1):
        t0, t1 = bounds[index], bounds[index + 1]
        if t1 - t0 < max(2.0, settings["min_wall_length_pt"] * 0.25):
            continue
        evidence = dict(candidate.get("evidence") or {})
        evidence["parent_candidate_id"] = candidate["candidate_id"]
        evidence["split_reason"] = reason
        sub_plane = {**plane, "t0": t0, "t1": t1}
        part = _make_candidate(
            sub_plane,
            frame,
            region_box,
            settings,
            evidence=evidence,
            score=candidate["score"],
            ambiguous_reasons=candidate.get("ambiguous_reasons", []),
            manual_edits=candidate.get("manual_edits", 0),
        )
        if part is not None:
            part["evidence"]["gaps"] = [
                gap
                for gap in evidence.get("gaps", [])
                if gap.get("t1", 0) > t0 and gap.get("t0", 0) < t1
            ]
            part["evidence"]["openings"] = [
                opening
                for opening in evidence.get("openings", [])
                if opening.get("t0", t0) >= t0 - 2 and opening.get("t1", t1) <= t1 + 2
            ]
            _refresh_geometry(part, frame, region_box, settings)
            parts.append(part)
    return parts or [candidate]


def _split_at_branches(candidates: list[dict], frame, region_box, settings):
    tol = settings["junction_tolerance_pt"]
    angle_tol = settings["angle_tolerance_deg"]
    split_map: dict[str, list[float]] = defaultdict(list)
    geometries = []
    for candidate in candidates:
        coords = candidate.get("centerline_pt") or []
        geometries.append(LineString(coords) if len(coords) >= 2 else None)
    for i in range(len(candidates)):
        if geometries[i] is None:
            continue
        for j in range(i + 1, len(candidates)):
            if geometries[j] is None:
                continue
            angle_i = candidates[i]["plane"]["angle_deg"]
            angle_j = candidates[j]["plane"]["angle_deg"]
            if _angle_diff(angle_i, angle_j) < 90.0 - angle_tol:
                continue
            try:
                inter = geometries[i].intersection(geometries[j])
            except Exception:
                continue
            if inter.is_empty or inter.geom_type != "Point":
                continue
            px, py = float(inter.x), float(inter.y)
            for candidate in (candidates[i], candidates[j]):
                plane = candidate["plane"]
                ux = math.cos(math.radians(plane["angle_deg"]))
                uy = math.sin(math.radians(plane["angle_deg"]))
                t = px * ux + py * uy
                if plane["t0"] + tol < t < plane["t1"] - tol:
                    split_map[candidate["candidate_id"]].append(t)
    if not split_map:
        return candidates
    output = []
    for candidate in candidates:
        cuts = split_map.get(candidate["candidate_id"])
        if cuts:
            output.extend(_split_candidate_at(candidate, cuts, frame, region_box, settings, "branch"))
        else:
            output.append(candidate)
    return output


def detect_wall_candidates(
    vector_data,
    *,
    frame=None,
    region=None,
    settings: dict | None = None,
    openings=None,
    grid_axes=None,
) -> dict:
    """Suggest wall candidates from extracted page vector primitives.

    ``vector_data`` may be a ``PageVectorData`` object or a dict with ``lines``,
    ``texts``, ``curves`` and optional ``frame``. ``region`` is a normalised
    ``[x0, y0, x1, y1]`` box. Returns a JSON-serialisable proposal payload.
    """
    cfg = resolve_settings(settings)
    if frame is None:
        frame = getattr(vector_data, "frame", None)
    if frame is None and isinstance(vector_data, dict):
        frame = vector_data.get("frame")
    if frame is None:
        raise ValueError("A PageFrame is required for wall suggestion.")
    region_box = _norm_region_to_pt(region, frame)
    raw_lines = vector_data.get("lines", []) if isinstance(vector_data, dict) else getattr(vector_data, "lines", [])
    raw_texts = vector_data.get("texts", []) if isinstance(vector_data, dict) else getattr(vector_data, "texts", [])
    raw_curves = vector_data.get("curves", []) if isinstance(vector_data, dict) else getattr(vector_data, "curves", [])
    lines = [_as_line(item) for item in raw_lines]
    texts = _text_items(raw_texts)
    opening_list = _openings_in_points(openings)
    grid_list = list(grid_axes or [])

    curves_in_region = 0
    for curve in raw_curves or []:
        points = curve.get("points") if isinstance(curve, dict) else getattr(curve, "points", [])
        if not points:
            continue
        xs = [float(p[0]) for p in points]
        ys = [float(p[1]) for p in points]
        if max(xs) < region_box[0] or min(xs) > region_box[2] or max(ys) < region_box[1] or min(ys) > region_box[3]:
            continue
        curves_in_region += 1

    rejected_lines = []
    rejection_counts: dict[str, int] = defaultdict(int)
    text_masks = _text_block_masks(texts, cfg)
    region_lines: list[_VLine] = []
    for line in lines:
        overlap = _clip_segment_to_box(line, region_box)
        reason = None
        if overlap <= 0.0:
            reason = "outside_region"
        elif line.length < cfg["min_segment_pt"]:
            reason = "too_short"
        elif line.closed_shape and line.length < cfg["furniture_max_pt"]:
            reason = "furniture_or_frame"
        else:
            for mask in text_masks:
                inside = _clip_segment_to_box(line, mask)
                if inside >= 0.8 * max(line.length, 1e-9):
                    reason = "text_block"
                    break
        if reason is None:
            if _dimension_flag(line, texts, cfg):
                line.flags.add("dimension")
            if _grid_axis_flag(line, grid_list, cfg):
                line.flags.add("grid_axis")
            if line.closed_shape and line.length < cfg["furniture_max_pt"] * 1.5:
                line.flags.add("short_closed")
            region_lines.append(line)
        else:
            rejection_counts[reason] += 1
            rejected_lines.append(
                {
                    "primitive_id": line.id,
                    "reason": reason,
                    "flags": [],
                    "coords": [
                        list(frame.normalise(line.x0, line.y0)),
                        list(frame.normalise(line.x1, line.y1)),
                    ],
                }
            )

    # Soft-rejected lines are kept as evidence and can still be rescued as a
    # wall face when they form a supported parallel pair.
    hard_lines = [line for line in region_lines if not (line.flags & {"dimension", "grid_axis"})]
    soft_lines = [line for line in region_lines if line.flags & {"dimension", "grid_axis"}]
    families = _orientation_families(hard_lines + soft_lines, cfg["angle_tolerance_deg"])
    # Ensure every family has at least one hard line before pairing.
    runs: list[_Run] = []
    next_run_id = 0
    for family in families:
        family["members"] = [line for line in family["members"] if line.length >= cfg["min_segment_pt"]]
        if len(family["members"]) < 2:
            continue
        family_runs = _build_runs(family, opening_list, cfg, next_run_id)
        runs.extend(family_runs)
        next_run_id += len(family_runs)

    # STRtree over run geometry for compatible neighbourhood queries.
    geometries = [run.line() for run in runs]
    tree = STRtree(geometries) if geometries else None
    junction_cache: dict[int, int] = {}

    def junction_support(run: _Run) -> int:
        if run.id not in junction_cache:
            junction_cache[run.id] = (
                _run_junction_support(run, runs, tree, cfg) if tree is not None else 0
            )
        return junction_cache[run.id]

    def soft_flagged(run: _Run) -> bool:
        return bool(run.flags & {"dimension", "grid_axis"})

    def is_dimension_run(run: _Run) -> bool:
        return "dimension" in run.flags

    def eligible_for_pairing(run: _Run) -> bool:
        # A dimension line is never a wall face. A stroke coincident with a
        # confirmed grid axis is only rescued below as a grid_axis candidate.
        return not is_dimension_run(run)

    raw_pairs = []
    if tree is not None:
        for index, run in enumerate(runs):
            if not eligible_for_pairing(run):
                continue
            try:
                nearby = tree.query(run.line().buffer(cfg["max_separation_pt"]))
            except Exception:
                nearby = []
            # Only the nearest compatible parallel neighbour on each side is a
            # face candidate. This keeps multi-layer wall assemblies and dense
            # parallel line work from pairing across intervening lines.
            nearest_by_side: dict[int, tuple[float, _Run, dict]] = {}
            for other_index in nearby:
                other_index = int(other_index)
                if other_index == index:
                    continue
                other = runs[other_index]
                if other.family != run.family:
                    continue
                if not eligible_for_pairing(other):
                    continue
                geom = _pair_geometry(run, other)
                if geom["separation"] < cfg["min_separation_pt"] or geom["separation"] > cfg["max_separation_pt"]:
                    continue
                if geom["overlap"] < max(cfg["min_overlap_pt"], cfg["min_wall_length_pt"]):
                    continue
                if geom["overlap_ratio"] < cfg["min_overlap_ratio"]:
                    continue
                side = 1 if other.s > run.s else -1
                current = nearest_by_side.get(side)
                if current is None or geom["separation"] < current[0] - 1e-9:
                    nearest_by_side[side] = (geom["separation"], other, geom)
            for _separation, other, geom in nearest_by_side.values():
                if other.id <= run.id:
                    continue
                raw_pairs.append({"a": run, "b": other, **geom})

    # Estimate repeated separation bands from hard (unflagged) pairs on this
    # view. Grid-axis-rescued pairs never define a band by themselves.
    band_clusters: list[dict] = []
    for pair in sorted(raw_pairs, key=lambda row: row["separation"]):
        if soft_flagged(pair["a"]) or soft_flagged(pair["b"]):
            continue
        if band_clusters and abs(pair["separation"] - band_clusters[-1]["separation"]) <= cfg["band_tolerance_pt"]:
            cluster = band_clusters[-1]
            weight = cluster["weight"] + pair["overlap"]
            cluster["separation"] = (
                cluster["separation"] * cluster["weight"] + pair["separation"] * pair["overlap"]
            ) / max(weight, 1e-9)
            cluster["weight"] = weight
            cluster["pairs"].append(pair)
        else:
            band_clusters.append(
                {"separation": pair["separation"], "weight": pair["overlap"], "pairs": [pair]}
            )
    bands = []
    for cluster in band_clusters:
        pair_count = len(cluster["pairs"])
        strong_single = pair_count == 1 and cluster["pairs"][0]["overlap"] >= cfg["min_wall_length_pt"] * 1.5
        if pair_count < 2 and not strong_single:
            continue
        bands.append(
            {
                "separation_pt": _round(cluster["separation"], 3),
                "pair_count": pair_count,
                "shared_length_pt": _round(cluster["weight"], 3),
                "source": "repeated_parallel_pairs" if pair_count >= 2 else "single_strong_pair",
            }
        )
    band_values = [band["separation_pt"] for band in bands]

    scored_pairs = []
    rejected_pairs = []
    for pair in raw_pairs:
        run_a: _Run = pair["a"]
        run_b: _Run = pair["b"]
        if not band_values:
            rejected_pairs.append(
                {"runs": [run_a.id, run_b.id], "reason": "no_separation_band"}
            )
            continue
        nearest_band = min(band_values, key=lambda value: abs(value - pair["separation"]))
        rescued_grid = bool((run_a.flags | run_b.flags) & {"grid_axis"})
        band_tol = cfg["band_tolerance_pt"] * (0.5 if rescued_grid else 1.25)
        if abs(nearest_band - pair["separation"]) > band_tol:
            rejected_pairs.append({"runs": [run_a.id, run_b.id], "reason": "separation_outside_band"})
            continue
        shared_length = pair["overlap"]
        support_a = junction_support(run_a)
        support_b = junction_support(run_b)
        support = max(support_a, support_b)
        if rescued_grid and (support == 0 or shared_length < cfg["min_wall_length_pt"] * 1.5):
            rejected_pairs.append(
                {"runs": [run_a.id, run_b.id], "reason": "grid_axis_not_rescued_without_wall_context"}
            )
            continue
        if shared_length < cfg["min_wall_length_pt"]:
            rejected_pairs.append({"runs": [run_a.id, run_b.id], "reason": "short_pair_without_wall_context"})
            continue
        if run_a.closed_shape and run_b.closed_shape and shared_length < cfg["min_wall_length_pt"] * 1.5:
            rejected_pairs.append({"runs": [run_a.id, run_b.id], "reason": "frame_like_closed_pair"})
            continue
        if min(run_a.length, run_b.length) < cfg["min_wall_length_pt"] * 0.5 and support == 0:
            rejected_pairs.append({"runs": [run_a.id, run_b.id], "reason": "rail_like_short_pair"})
            continue
        band_score = 1.0 - min(1.0, abs(pair["separation"] - nearest_band) / max(cfg["band_tolerance_pt"], 1e-9))
        overlap_score = min(1.0, pair["overlap_ratio"])
        extent_delta = abs(run_a.t0 - run_b.t0) + abs(run_a.t1 - run_b.t1)
        extent_score = max(0.0, 1.0 - extent_delta / max(max(run_a.length, run_b.length), 1e-9))
        junction_score = min(1.0, support / 2.0)
        score = 0.35 * overlap_score + 0.2 * extent_score + 0.25 * band_score + 0.2 * junction_score
        band_info = next(band for band in bands if abs(band["separation_pt"] - nearest_band) < 1e-6)
        scored_pairs.append(
            {
                **pair,
                "score": score,
                "band": band_info,
                "band_score": band_score,
                "overlap_score": overlap_score,
                "extent_score": extent_score,
                "junction_score": junction_score,
                "junction_support": support,
            }
        )

    # Resolve overlapping face pairs conservatively: each face line is used by
    # at most one wall candidate, best-scoring pair first.
    scored_pairs.sort(key=lambda row: (-row["score"], row["separation"]))
    used_runs: set[int] = set()
    candidates = []
    for pair in scored_pairs:
        run_a: _Run = pair["a"]
        run_b: _Run = pair["b"]
        if run_a.id in used_runs or run_b.id in used_runs:
            rejected_pairs.append({"runs": [run_a.id, run_b.id], "reason": "overlapping_face_pair"})
            continue
        used_runs.update({run_a.id, run_b.id})
        # Order faces consistently by offset so face a is always lower s.
        low, high = (run_a, run_b) if run_a.s <= run_b.s else (run_b, run_a)
        separation = abs(high.s - low.s)
        t0 = max(run_a.t0, run_b.t0)
        t1 = min(run_a.t1, run_b.t1)
        s_center = (low.s + high.s) / 2.0
        plane = {
            "angle_deg": run_a.angle,
            "s": s_center,
            "t0": t0,
            "t1": t1,
            "separation_pt": separation,
        }
        gaps = []
        for run in (low, high):
            for gap in run.gaps:
                if gap["t1"] <= t0 or gap["t0"] >= t1:
                    continue
                gaps.append({**gap, "t0": max(gap["t0"], t0), "t1": min(gap["t1"], t1)})
        # De-duplicate overlapping gap intervals of the same kind.
        gaps.sort(key=lambda row: (row["t0"], row["t1"]))
        deduped_gaps = []
        for gap in gaps:
            if deduped_gaps and abs(gap["t0"] - deduped_gaps[-1]["t0"]) <= 0.5 and abs(gap["t1"] - deduped_gaps[-1]["t1"]) <= 0.5:
                merged_ids = sorted(set(deduped_gaps[-1].get("opening_ids", [])) | set(gap.get("opening_ids", [])))
                if gap["kind"] == "opening":
                    deduped_gaps[-1]["kind"] = "opening"
                deduped_gaps[-1]["opening_ids"] = merged_ids
                continue
            deduped_gaps.append(dict(gap))

        ux, uy = math.cos(math.radians(plane["angle_deg"])), math.sin(math.radians(plane["angle_deg"]))
        nx, ny = -uy, ux
        supported_openings = []
        for opening in opening_list:
            ot0, ot1, os_value = _opening_projection(opening, plane["angle_deg"])
            if abs(os_value - s_center) > cfg["opening_tolerance_pt"]:
                continue
            if ot1 < t0 - 2.0 or ot0 > t1 + 2.0:
                continue
            supported_openings.append(
                {
                    "occurrence_id": opening["occurrence_id"],
                    "category": opening["category"],
                    "tag": opening["tag"],
                    "reference": opening["reference"],
                    "t0": _round(max(ot0, t0), 3),
                    "t1": _round(min(ot1, t1), 3),
                    "distance_to_centerline_pt": _round(abs(os_value - s_center), 3),
                }
            )
        rescued = sorted((run_a.flags | run_b.flags) & {"dimension", "grid_axis"})
        reasons = []
        if pair["band"]["source"] != "repeated_parallel_pairs":
            reasons.append("separation_band_from_single_pair")
        if pair["band_score"] < 0.4:
            reasons.append("separation_near_band_edge")
        if pair["overlap_score"] < 0.5:
            reasons.append("low_shared_face_length")
        if pair["extent_score"] < 0.4:
            reasons.append("faces_have_different_extent")
        if pair["junction_support"] == 0:
            reasons.append("no_junction_support")
        if rescued:
            reasons.append("rescued_soft_filtered_line")
        evidence = {
            "primitive_ids": sorted(set(run_a.primitive_ids + run_b.primitive_ids)),
            "face_primitive_ids": {
                "a": sorted(low.primitive_ids),
                "b": sorted(high.primitive_ids),
            },
            "gaps": deduped_gaps,
            "openings": supported_openings,
            "junction_support": pair["junction_support"],
            "band": pair["band"],
            "rescued_flags": rescued,
            "run_ids": [run_a.id, run_b.id],
            "closed_shapes": bool(run_a.closed_shape or run_b.closed_shape),
        }
        candidate = _make_candidate(
            plane,
            frame,
            region_box,
            cfg,
            evidence=evidence,
            score=pair["score"],
            ambiguous_reasons=reasons,
        )
        if candidate is not None:
            candidates.append(candidate)

    candidates = _split_at_branches(candidates, frame, region_box, cfg)
    candidates.sort(
        key=lambda row: (
            round(row["orientation_deg"], 1),
            round(row["plane"]["t0"], 1),
            round(row["plane"]["s"], 1),
        )
    )
    used_primitive_ids = set()
    for candidate in candidates:
        used_primitive_ids.update((candidate.get("evidence") or {}).get("primitive_ids", []))
    for line in soft_lines:
        if line.id in used_primitive_ids:
            continue
        reason = "dimension" if "dimension" in line.flags else "grid_axis"
        rejection_counts[reason] += 1
        rejected_lines.append(
            {
                "primitive_id": line.id,
                "reason": reason,
                "flags": sorted(line.flags),
                "coords": [
                    list(frame.normalise(line.x0, line.y0)),
                    list(frame.normalise(line.x1, line.y1)),
                ],
            }
        )

    long_unpaired = 0
    if not candidates:
        for line in hard_lines:
            if line.id in used_primitive_ids:
                continue
            if line.length >= cfg["min_wall_length_pt"]:
                long_unpaired += 1
    warnings = []
    if not region_lines and curves_in_region == 0:
        warnings.append("no_vectors_in_region: this may be a scanned sheet; use manual tracing or the raster fallback.")
    if curves_in_region > 0:
        warnings.append("curves_unsupported: curved walls are not proposed; trace them manually.")
    if raw_pairs and not band_values:
        warnings.append("no_repeated_wall_separation_band: no plausible parallel face separation was found on this view.")
    if not candidates and long_unpaired:
        warnings.append("single_line_plan_needs_manual_tracing: unpaired lines were found but no wall faces could be paired.")
    status = "ok" if candidates else ("no_vectors" if not region_lines and curves_in_region == 0 else "no_candidates")

    counts = {
        "segments_total": len(lines),
        "segments_in_region": len(region_lines),
        "usable_lines": len(hard_lines),
        "soft_filtered_lines": len(soft_lines),
        "rejected_lines": len(rejected_lines),
        "rejection_reasons": dict(sorted(rejection_counts.items())),
        "curves_in_region": curves_in_region,
        "families": len(families),
        "runs": len(runs),
        "pairs": len(raw_pairs),
        "bands": len(bands),
        "candidates": len(candidates),
        "ambiguous_candidates": sum(1 for row in candidates if row["ambiguous"]),
    }
    # Cap evidence arrays to keep the payload bounded on dense sheets.
    return {
        "detector_version": cfg["version"],
        "status": status,
        "warnings": warnings,
        "counts": counts,
        "bands": bands,
        "candidates": candidates,
        "rejected_lines": rejected_lines[:400],
        "rejected_pairs": rejected_pairs[:400],
        "region_pt": [_round(v, 3) for v in region_box],
        "note": (
            "Proposals are provisional and uncalibrated. Separation is in paper points, never a physical "
            "thickness. Nothing is persisted until a proposal is accepted; accepting creates a WallRun only."
        ),
    }


# ---------------------------------------------------------------------------
# Editable proposal operations (operate on the stored candidate payload)
# ---------------------------------------------------------------------------
class ProposalEditError(ValueError):
    pass


def trim_candidate(candidate: dict, frame, region_box, settings: dict, params: dict) -> dict:
    plane = candidate["plane"]
    length = plane["t1"] - plane["t0"]
    start = params.get("start_pt")
    end = params.get("end_pt")
    if start is None and params.get("start_fraction") is not None:
        start = float(params["start_fraction"]) * length
    if end is None and params.get("end_fraction") is not None:
        end = float(params["end_fraction"]) * length
    start = max(0.0, float(start or 0.0))
    end = max(0.0, float(end or 0.0))
    if start + end >= length - 1e-6:
        raise ProposalEditError("Trim removes the whole candidate.")
    updated = {
        **candidate,
        "plane": {**plane, "t0": plane["t0"] + start, "t1": plane["t1"] - end},
        "manual_edits": int(candidate.get("manual_edits", 0)) + 1,
    }
    refreshed = _refresh_geometry(updated, frame, region_box, settings)
    if refreshed is None:
        raise ProposalEditError("The trimmed candidate is too short.")
    return refreshed


def extend_candidate(candidate: dict, frame, region_box, settings: dict, params: dict) -> dict:
    plane = candidate["plane"]
    start = float(params.get("start_pt") or 0.0)
    end = float(params.get("end_pt") or 0.0)
    if start < 0 or end < 0:
        raise ProposalEditError("Extend amounts must be non-negative.")
    if start == 0 and end == 0:
        raise ProposalEditError("Extend needs a positive start_pt or end_pt.")
    updated = {
        **candidate,
        "plane": {**plane, "t0": plane["t0"] - start, "t1": plane["t1"] + end},
        "manual_edits": int(candidate.get("manual_edits", 0)) + 1,
    }
    refreshed = _refresh_geometry(updated, frame, region_box, settings)
    if refreshed is None:
        raise ProposalEditError("The extended candidate is outside the region.")
    return refreshed


def split_candidate(candidate: dict, frame, region_box, settings: dict, params: dict) -> list[dict]:
    plane = candidate["plane"]
    length = plane["t1"] - plane["t0"]
    if params.get("t_pt") is not None:
        split_t = float(params["t_pt"])
    else:
        fraction = params.get("fraction", 0.5)
        fraction = min(0.95, max(0.05, float(fraction)))
        split_t = plane["t0"] + fraction * length
    if not (plane["t0"] + 1.0 < split_t < plane["t1"] - 1.0):
        raise ProposalEditError("The split point is outside the candidate.")
    parts = []
    for t0, t1, suffix in ((plane["t0"], split_t, "A"), (split_t, plane["t1"], "B")):
        evidence = dict(candidate.get("evidence") or {})
        evidence["split_reason"] = "manual_split"
        evidence["parent_candidate_id"] = candidate["candidate_id"]
        part = _make_candidate(
            {**plane, "t0": t0, "t1": t1},
            frame,
            region_box,
            settings,
            evidence=evidence,
            score=candidate["score"],
            ambiguous_reasons=candidate.get("ambiguous_reasons", []),
            manual_edits=int(candidate.get("manual_edits", 0)) + 1,
        )
        if part is None:
            raise ProposalEditError("A split part is too short.")
        part["label_suffix"] = suffix
        parts.append(part)
    return parts


def merge_candidates(first: dict, second: dict, frame, region_box, settings: dict) -> dict:
    plane_a = first["plane"]
    plane_b = second["plane"]
    if _angle_diff(plane_a["angle_deg"], plane_b["angle_deg"]) > settings["angle_tolerance_deg"]:
        raise ProposalEditError("Only parallel, collinear candidates can be merged.")
    if abs(plane_a["s"] - plane_b["s"]) > max(settings["collinear_tolerance_pt"] * 2.0, 3.0):
        raise ProposalEditError("Candidates are not collinear.")
    if abs(plane_a["separation_pt"] - plane_b["separation_pt"]) > settings["band_tolerance_pt"] * 2.0:
        raise ProposalEditError("Candidates have different face separations.")
    gap = max(plane_a["t0"], plane_b["t0"]) - min(plane_a["t1"], plane_b["t1"])
    if gap > settings["opening_gap_max_pt"]:
        raise ProposalEditError("Candidates are too far apart to merge.")
    t0 = min(plane_a["t0"], plane_b["t0"])
    t1 = max(plane_a["t1"], plane_b["t1"])
    merged_plane = {
        "angle_deg": (plane_a["angle_deg"] + plane_b["angle_deg"]) / 2.0,
        "s": (plane_a["s"] + plane_b["s"]) / 2.0,
        "t0": t0,
        "t1": t1,
        "separation_pt": (plane_a["separation_pt"] + plane_b["separation_pt"]) / 2.0,
    }
    evidence_a = first.get("evidence") or {}
    evidence_b = second.get("evidence") or {}
    evidence = {
        **evidence_a,
        "primitive_ids": sorted(set(evidence_a.get("primitive_ids", [])) | set(evidence_b.get("primitive_ids", []))),
        "face_primitive_ids": {
            "a": sorted(set(evidence_a.get("face_primitive_ids", {}).get("a", [])) | set(evidence_b.get("face_primitive_ids", {}).get("a", []))),
            "b": sorted(set(evidence_a.get("face_primitive_ids", {}).get("b", [])) | set(evidence_b.get("face_primitive_ids", {}).get("b", []))),
        },
        "gaps": sorted(
            [*(evidence_a.get("gaps", [])), *(evidence_b.get("gaps", []))],
            key=lambda row: (row.get("t0", 0), row.get("t1", 0)),
        ),
        "openings": [*(evidence_a.get("openings", [])), *(evidence_b.get("openings", []))],
        "merged_from": [first["candidate_id"], second["candidate_id"]],
        "junction_support": max(
            evidence_a.get("junction_support", 0), evidence_b.get("junction_support", 0)
        ),
        "band": evidence_a.get("band") or evidence_b.get("band"),
        "rescued_flags": sorted(
            set(evidence_a.get("rescued_flags", [])) | set(evidence_b.get("rescued_flags", []))
        ),
    }
    merged = _make_candidate(
        merged_plane,
        frame,
        region_box,
        settings,
        evidence=evidence,
        score=min(first["score"], second["score"]),
        ambiguous_reasons=sorted(
            set(first.get("ambiguous_reasons", [])) | set(second.get("ambiguous_reasons", []))
        ),
        manual_edits=int(first.get("manual_edits", 0)) + int(second.get("manual_edits", 0)) + 1,
    )
    if merged is None:
        raise ProposalEditError("The merged candidate is outside the region.")
    return merged
