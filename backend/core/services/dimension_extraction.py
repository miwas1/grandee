"""Day 5: printed dimension extraction from native PDF text and geometry.

Pipeline (all in unrotated PDF points, then normalised for storage):

1. Words from the cached pdfminer page are merged into phrases on a shared
   baseline (``150`` + ``mm``; ``900`` ``x`` ``2100``) and read with
   :mod:`core.services.dimension_text`. Look-alikes (grid labels inside
   bubbles, door marks, levels, areas, scales, dates, room numbers ...) are
   rejected with a reason and kept for diagnostics.
2. A shapely STRtree over the page segments finds, for each dimension text,
   the parallel dimension line it sits on. Collinear pieces are merged so a
   line broken by ticks or by the text itself is one dimension line.
3. Boundary marks are found on that line: perpendicular extension (witness)
   lines, oblique architectural ticks, arrowheads (two short converging
   strokes or a closed triangle) and dots. Marks closer than the merge
   tolerance become one boundary.
4. The measured span of a text is the pair of boundaries either side of it.
   Texts sharing a dimension line form a chain; a boundary used by two
   adjacent spans is a shared extension line. A parallel line whose span
   covers a whole chain is an overall dimension.

Reading a value (step 1) is kept separate from deciding what it measures
(steps 2–4). A text without a supporting line stays ``text_only``: its value
is known but its span is not, so it can never calibrate a drawing.
"""
from __future__ import annotations

import hashlib
import math
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal

from core.services import dimension_text

EXTRACTOR_VERSION = "dimextract-1"

DEFAULT_SETTINGS: dict = {
    "version": EXTRACTOR_VERSION,
    "parallel_tolerance_deg": 3.0,
    "perpendicular_tolerance_deg": 6.0,
    "max_text_offset_factor": 2.6,  # x text height, text centre to dimension line
    "collinear_offset_pt": 0.8,
    "collinear_gap_factor": 6.0,  # x text height
    "boundary_merge_pt": 1.2,
    "boundary_touch_pt": 2.0,
    "tick_max_length_factor": 3.5,  # x text height
    "tick_min_angle_deg": 25.0,
    "arrow_max_length_factor": 3.0,
    "arrow_max_angle_deg": 35.0,
    "merge_gap_factor": 1.1,
    "merge_perp_factor": 0.4,
    "overall_max_offset_pt": 60.0,
    "max_texts": 4000,
}

_RE_UNIT_NOTE = re.compile(
    r"(?:all\s*)?dimensions?\s*(?:are\s*)?(?:shown\s*)?(?:in|:)\s*(millimet(?:re|er)s?|mm|met(?:re|er)s?|m)\b",
    re.I,
)


def resolve_settings(overrides: dict | None) -> dict:
    merged = dict(DEFAULT_SETTINGS)
    for key, value in (overrides or {}).items():
        if key == "version" or key not in merged:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if not math.isfinite(float(value)) or float(value) <= 0:
            continue
        merged[key] = float(value)
    return merged


def settings_key(settings: dict) -> str:
    payload = ",".join(f"{key}={settings[key]}" for key in sorted(settings))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Small geometry helpers (PDF points)
# ---------------------------------------------------------------------------
def _angle(x0: float, y0: float, x1: float, y1: float) -> float:
    return math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0


def _angle_diff(a: float, b: float) -> float:
    diff = abs((a - b) % 180.0)
    return min(diff, 180.0 - diff)


def _direction_name(angle: float) -> str:
    if _angle_diff(angle, 0.0) <= 2.0:
        return "horizontal"
    if _angle_diff(angle, 90.0) <= 2.0:
        return "vertical"
    return "rotated"


@dataclass
class _Line:
    index: int
    x0: float
    y0: float
    x1: float
    y1: float
    width: float
    closed: bool

    @property
    def length(self) -> float:
        return math.hypot(self.x1 - self.x0, self.y1 - self.y0)

    @property
    def angle(self) -> float:
        return _angle(self.x0, self.y0, self.x1, self.y1)


@dataclass
class _Token:
    text: str
    cx: float
    cy: float
    width: float
    height: float
    angle: float
    members: list[int] = field(default_factory=list)
    source: str = "pdf_text"

    def polygon(self) -> list[tuple[float, float]]:
        rad = math.radians(self.angle)
        ux, uy = math.cos(rad), math.sin(rad)
        nx, ny = -uy, ux
        hw, hh = self.width / 2.0, self.height / 2.0
        return [
            (self.cx - ux * hw - nx * hh, self.cy - uy * hw - ny * hh),
            (self.cx + ux * hw - nx * hh, self.cy + uy * hw - ny * hh),
            (self.cx + ux * hw + nx * hh, self.cy + uy * hw + ny * hh),
            (self.cx - ux * hw + nx * hh, self.cy - uy * hw + ny * hh),
        ]


def detect_unit_convention(texts, *, default: str = dimension_text.DEFAULT_CONVENTION) -> dict:
    """Look for a printed unit note ("ALL DIMENSIONS IN MM") on the page."""
    ordered = sorted(texts, key=lambda item: (-round(item.cy / max(item.height, 1.0)), item.cx))
    joined = " ".join(item.text for item in ordered)
    match = _RE_UNIT_NOTE.search(joined)
    if not match:
        return {"convention": default, "source": "default", "evidence": ""}
    unit = match.group(1).lower()
    convention = "mm" if unit.startswith("mm") or unit.startswith("millimet") else "m"
    return {"convention": convention, "source": "printed_note", "evidence": match.group(0)}


def _merge_tokens(texts, settings: dict) -> list[_Token]:
    """Join words on one baseline into phrases when the phrase reads better."""
    items = [
        _Token(text=t.text, cx=t.cx, cy=t.cy, width=t.width, height=max(t.height, 0.5), angle=t.angle % 360.0, members=[i], source=getattr(t, "source", "pdf_text"))
        for i, t in enumerate(texts)
        if (t.text or "").strip()
    ]
    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    buckets: dict[int, list[int]] = {}
    for index, item in enumerate(items):
        buckets.setdefault(int(round((item.angle % 180.0) / 5.0)) % 36, []).append(index)
    for indexes in buckets.values():
        if len(indexes) < 2:
            continue
        rad = math.radians(items[indexes[0]].angle)
        ux, uy = math.cos(rad), math.sin(rad)
        ordered = sorted(indexes, key=lambda i: (items[i].cx * ux + items[i].cy * uy))
        for pos, i in enumerate(ordered):
            a = items[i]
            a_along = a.cx * ux + a.cy * uy
            for j in ordered[pos + 1 : pos + 4]:
                b = items[j]
                if _angle_diff(a.angle, b.angle) > 4.0:
                    continue
                height = max(a.height, b.height)
                perp = abs(-(b.cx - a.cx) * uy + (b.cy - a.cy) * ux)
                if perp > settings["merge_perp_factor"] * height:
                    continue
                gap = (b.cx * ux + b.cy * uy) - a_along - (a.width + b.width) / 2.0
                if gap > settings["merge_gap_factor"] * height or gap < -0.5 * height:
                    continue
                parent[find(j)] = find(i)
    groups: dict[int, list[int]] = {}
    for index in range(len(items)):
        groups.setdefault(find(index), []).append(index)
    tokens: list[_Token] = []
    for members in groups.values():
        if len(members) == 1:
            tokens.append(items[members[0]])
            continue
        rad = math.radians(items[members[0]].angle)
        ux, uy = math.cos(rad), math.sin(rad)
        members.sort(key=lambda i: items[i].cx * ux + items[i].cy * uy)
        joined = " ".join(items[i].text for i in members)
        parsed = dimension_text.parse_dimension_text(joined)
        useful = parsed.is_dimension or (
            parsed.kind == "non_dimension"
            and parsed.category
            in ("elevation_level", "area_annotation", "scale_ratio", "quantity_annotation", "date", "opening_reference", "room_number")
        ) or parsed.kind == "unknown_value"
        if not useful:
            tokens.extend(items[i] for i in members)
            continue
        first, last = items[members[0]], items[members[-1]]
        start = (first.cx * ux + first.cy * uy) - first.width / 2.0
        end = (last.cx * ux + last.cy * uy) + last.width / 2.0
        cx = sum(items[i].cx for i in members) / len(members)
        cy = sum(items[i].cy for i in members) / len(members)
        tokens.append(
            _Token(
                text=joined,
                cx=cx,
                cy=cy,
                width=max(end - start, first.width),
                height=max(items[i].height for i in members),
                angle=first.angle,
                members=[m for i in members for m in items[i].members],
                source=first.source,
            )
        )
    return tokens


def _in_box(x: float, y: float, box: tuple[float, float, float, float] | None, margin: float = 0.0) -> bool:
    if box is None:
        return True
    return box[0] - margin <= x <= box[2] + margin and box[1] - margin <= y <= box[3] + margin


def _project(px: float, py: float, ox: float, oy: float, ux: float, uy: float) -> tuple[float, float]:
    """(along, offset) of a point relative to an oriented line."""
    dx, dy = px - ox, py - oy
    return dx * ux + dy * uy, -dx * uy + dy * ux


def _segment_line_intersection(line: _Line, ox, oy, ux, uy) -> tuple[float, float] | None:
    """Intersection of a segment with the infinite line (o, u): (along, segment_t)."""
    ax, ay = _project(line.x0, line.y0, ox, oy, ux, uy)
    bx, by = _project(line.x1, line.y1, ox, oy, ux, uy)
    if ay == by:
        return None
    t = ay / (ay - by)
    if t < -0.05 or t > 1.05:
        return None
    return ax + (bx - ax) * t, t


class _Index:
    """Spatial index over page segments (shapely STRtree)."""

    def __init__(self, lines: list[_Line]):
        from shapely import STRtree
        from shapely.geometry import LineString

        self.lines = lines
        self.geoms = [LineString([(l.x0, l.y0), (l.x1, l.y1)]) for l in lines]
        self.tree = STRtree(self.geoms) if self.geoms else None

    def near(self, x0: float, y0: float, x1: float, y1: float) -> list[_Line]:
        if self.tree is None:
            return []
        from shapely.geometry import box

        hits = self.tree.query(box(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
        return [self.lines[int(i)] for i in hits]


def _norm_point(frame, x: float, y: float) -> list[float]:
    nx, ny = frame.normalise(x, y)
    return [nx, ny]


def _stable_key(page_number: int, token: _Token, version: str) -> str:
    raw = f"{page_number}|{round(token.cx, 1)}|{round(token.cy, 1)}|{token.text}|{version}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def extract_dimensions(
    vector_data,
    *,
    frame,
    page_number: int = 1,
    region: list[float] | None = None,
    settings: dict | None = None,
    convention: str | None = None,
    grid_axes: list[dict] | None = None,
) -> dict:
    """Extract printed dimension candidates from one cached vector page.

    ``region`` is a normalised [x0, y0, x1, y1] plan region (``None`` = page).
    ``grid_axes`` are confirmed *original* grid axes in PDF points
    (``{"x0","y0","x1","y1","label","generated"}``); generated axes are
    ignored so a reference grid is never treated as physical evidence.
    """
    cfg = resolve_settings(settings)
    started = time.perf_counter()
    region_box = None
    if region and len(region) == 4:
        a = frame.denormalise(region[0], region[1])
        b = frame.denormalise(region[2], region[3])
        region_box = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))

    all_texts = list(getattr(vector_data, "texts", []) or [])
    unit_info = detect_unit_convention(all_texts)
    if convention in dimension_text.UNIT_TO_MM:
        unit_info = {"convention": convention, "source": "user", "evidence": ""}
    conv = unit_info["convention"]

    texts = [t for t in all_texts if _in_box(t.cx, t.cy, region_box)]
    if len(texts) > cfg["max_texts"]:
        texts = texts[: int(cfg["max_texts"])]
    raw_lines = list(getattr(vector_data, "lines", []) or [])
    lines = [
        _Line(index=i, x0=s.x0, y0=s.y0, x1=s.x1, y1=s.y1, width=float(getattr(s, "width", 0.0) or 0.0), closed=bool(getattr(s, "closed_shape", False)))
        for i, s in enumerate(raw_lines)
        if math.hypot(s.x1 - s.x0, s.y1 - s.y0) >= 0.4
        and (region_box is None or _in_box((s.x0 + s.x1) / 2, (s.y0 + s.y1) / 2, region_box, margin=40.0))
    ]
    index = _Index(lines)
    circles = list(getattr(vector_data, "circles", []) or [])
    original_axes = [axis for axis in (grid_axes or []) if not axis.get("generated")]

    tokens = _merge_tokens(texts, cfg)
    candidates: list[dict] = []
    rejected: list[dict] = []
    for token in tokens:
        parsed = dimension_text.parse_dimension_text(token.text, convention=conv)
        in_bubble = any(
            math.hypot(token.cx - c.cx, token.cy - c.cy) <= c.r * 1.05 for c in circles if c.r >= token.height * 0.6
        )
        polygon = token.polygon()
        text_box_pt = (
            min(p[0] for p in polygon),
            min(p[1] for p in polygon),
            max(p[0] for p in polygon),
            max(p[1] for p in polygon),
        )
        base = {
            "text": token.text,
            "text_box": frame.normalise_box(text_box_pt),
            "text_polygon": [_norm_point(frame, x, y) for x, y in polygon],
            "text_angle_deg": round(token.angle % 360.0, 2),
            "text_height_pt": round(token.height, 3),
            "text_source": token.source,
        }
        if in_bubble and parsed.kind != "dimension_pair":
            rejected.append({**base, "category": "grid_label", "reason": "Text inside a grid bubble."})
            continue
        if parsed.kind not in ("dimension", "dimension_pair", "unknown_value"):
            rejected.append({**base, "category": parsed.category, "reason": "; ".join(parsed.reasons) or parsed.kind})
            continue
        candidate = _locate(token, parsed, index, cfg, frame, original_axes)
        candidate.update(base)
        candidate["parse"] = parsed.as_dict()
        candidate["stable_key"] = _stable_key(page_number, token, EXTRACTOR_VERSION)
        if parsed.requires_geometry and not candidate["bounded"]:
            rejected.append(
                {
                    **base,
                    "category": "small_number_without_geometry",
                    "reason": "Small unlabelled number without a bounded dimension line (grid label, room or quantity look-alike).",
                }
            )
            continue
        candidates.append(candidate)

    _assign_chains(candidates, cfg)
    _assign_overall(candidates, cfg)
    _assign_location(candidates, lines, region_box)
    for candidate in candidates:
        candidate.pop("_line", None)
        candidate.pop("_boundaries_pt", None)
    elapsed = (time.perf_counter() - started) * 1000.0
    counts = {
        "candidates": len(candidates),
        "bounded": sum(1 for c in candidates if c["bounded"]),
        "text_only": sum(1 for c in candidates if c["support"] == "text_only"),
        "chains": len({c["chain_key"] for c in candidates if c.get("chain_key")}),
        "overall": sum(1 for c in candidates if c["role"] == "overall"),
        "rejected": len(rejected),
        "horizontal": sum(1 for c in candidates if c["direction"] == "horizontal"),
        "vertical": sum(1 for c in candidates if c["direction"] == "vertical"),
        "rotated": sum(1 for c in candidates if c["direction"] == "rotated"),
    }
    rejected_by_category: dict[str, int] = {}
    for row in rejected:
        rejected_by_category[row["category"]] = rejected_by_category.get(row["category"], 0) + 1
    return {
        "extractor_version": EXTRACTOR_VERSION,
        "parser_version": dimension_text.PARSER_VERSION,
        "settings": cfg,
        "unit_convention": unit_info,
        "region": list(region) if region else [],
        "candidates": candidates,
        "rejected": rejected[:500],
        "rejected_by_category": rejected_by_category,
        "counts": counts,
        "timings_ms": {"extract_ms": round(elapsed, 2)},
        "image_coverage": float(getattr(vector_data, "image_coverage", 0.0) or 0.0),
    }


def _locate(token: _Token, parsed, index: _Index, cfg: dict, frame, grid_axes: list[dict]) -> dict:
    """Find the dimension line and the boundary marks that bound a text."""
    text_angle = token.angle % 180.0
    reach = cfg["max_text_offset_factor"] * token.height + token.width
    near = index.near(token.cx - reach, token.cy - reach, token.cx + reach, token.cy + reach)
    best = None
    for line in near:
        if line.closed and line.length < token.width:
            continue
        if _angle_diff(line.angle, text_angle) > cfg["parallel_tolerance_deg"]:
            continue
        rad = math.radians(line.angle)
        ux, uy = math.cos(rad), math.sin(rad)
        along, offset = _project(token.cx, token.cy, line.x0, line.y0, ux, uy)
        if abs(offset) > cfg["max_text_offset_factor"] * token.height:
            continue
        if along < -token.width or along > line.length + token.width:
            continue
        # Prefer the closest line; a line through the text (offset ~0) is a
        # leader or the line broken by the text, both acceptable.
        score = abs(offset) + (0.0 if 0.0 <= along <= line.length else token.height)
        if best is None or score < best[0]:
            best = (score, line)
    result = {
        "support": "text_only",
        "bounded": False,
        "direction": _direction_name(text_angle),
        "angle_deg": round(text_angle, 3),
        "dimension_line": [],
        "extension_lines": [],
        "terminators": [],
        "span": {},
        "length_pt": None,
        "mm_per_pt": None,
        "confidence": 0.3,
        "role": parsed.role_hint or "",
        "measurement_kind": "size_pair" if parsed.kind == "dimension_pair" else ("height" if parsed.role_hint in ("ceiling_height", "floor_to_floor_height", "height") else "linear"),
        "chain_key": "",
        "chain_index": None,
        "flags": [],
        "grid_interval": None,
        "_line": None,
        "_boundaries_pt": [],
    }
    if parsed.kind == "dimension_pair" or result["measurement_kind"] == "height":
        # Size tags (900 x 2100) and height notes are read from text; they are
        # not spans on a dimension line, so they never calibrate a drawing.
        result["support"] = "text_tag"
        result["confidence"] = 0.5
        return result
    if parsed.kind == "unknown_value":
        # EQ / VARIES on a chain keeps its span; the value stays unknown.
        result["flags"].append("value_unknown_marker")
    return _attach_line_if_any(result, best, token, index, cfg, frame, grid_axes, parsed)


def _attach_line_if_any(result, best, token, index, cfg, frame, grid_axes, parsed) -> dict:
    if best is None:
        result["flags"].append("no_dimension_line")
        return result
    seed = best[1]
    rad = math.radians(seed.angle)
    ux, uy = math.cos(rad), math.sin(rad)
    ox, oy = seed.x0, seed.y0
    # Merge collinear pieces into one dimension line.
    gap_limit = cfg["collinear_gap_factor"] * token.height
    extent = [0.0, seed.length]
    members = [seed]
    changed = True
    reach_lines = index.near(
        seed.x0 - 400.0 * abs(ux) - 5, seed.y0 - 400.0 * abs(uy) - 5, seed.x1 + 400.0 * abs(ux) + 5, seed.y1 + 400.0 * abs(uy) + 5
    )
    collinear = []
    for line in reach_lines:
        if line is seed or _angle_diff(line.angle, seed.angle) > cfg["parallel_tolerance_deg"]:
            continue
        a_along, a_off = _project(line.x0, line.y0, ox, oy, ux, uy)
        b_along, b_off = _project(line.x1, line.y1, ox, oy, ux, uy)
        if abs(a_off) > cfg["collinear_offset_pt"] or abs(b_off) > cfg["collinear_offset_pt"]:
            continue
        collinear.append((min(a_along, b_along), max(a_along, b_along), line))
    while changed:
        changed = False
        for start, end, line in collinear:
            if line in members:
                continue
            if start <= extent[1] + gap_limit and end >= extent[0] - gap_limit:
                extent = [min(extent[0], start), max(extent[1], end)]
                members.append(line)
                changed = True
    line_start = (ox + ux * extent[0], oy + uy * extent[0])
    line_end = (ox + ux * extent[1], oy + uy * extent[1])
    result["dimension_line"] = [_norm_point(frame, *line_start), _norm_point(frame, *line_end)]
    result["angle_deg"] = round(seed.angle, 3)
    result["direction"] = _direction_name(seed.angle)
    result["support"] = "dimension_line"
    result["confidence"] = 0.55
    result["_line"] = {
        "ox": ox,
        "oy": oy,
        "ux": ux,
        "uy": uy,
        "extent": extent,
        "member_ids": sorted(line.index for line in members),
        "angle": seed.angle,
    }

    # Boundary marks.
    pad = 3.0 * token.height + 4.0
    probe = index.near(
        min(line_start[0], line_end[0]) - pad,
        min(line_start[1], line_end[1]) - pad,
        max(line_start[0], line_end[0]) + pad,
        max(line_start[1], line_end[1]) + pad,
    )
    member_ids = {line.index for line in members}
    marks: list[dict] = []
    tick_max = cfg["tick_max_length_factor"] * token.height + 2.0
    arrow_max = cfg["arrow_max_length_factor"] * token.height + 2.0
    short_converging: list[tuple[float, _Line]] = []
    for line in probe:
        if line.index in member_ids:
            continue
        diff = _angle_diff(line.angle, seed.angle)
        hit = _segment_line_intersection(line, ox, oy, ux, uy)
        a_along, a_off = _project(line.x0, line.y0, ox, oy, ux, uy)
        b_along, b_off = _project(line.x1, line.y1, ox, oy, ux, uy)
        if diff >= 90.0 - cfg["perpendicular_tolerance_deg"]:
            # Extension line: crosses or touches the dimension line.
            touch = None
            if hit is not None:
                touch = hit[0]
            else:
                for along, off in ((a_along, a_off), (b_along, b_off)):
                    if abs(off) <= cfg["boundary_touch_pt"]:
                        touch = along
            if touch is None or touch < extent[0] - cfg["boundary_touch_pt"] or touch > extent[1] + cfg["boundary_touch_pt"]:
                continue
            marks.append(
                {
                    "along": touch,
                    "kind": "extension_line",
                    "segment_id": line.index,
                    "points": [_norm_point(frame, line.x0, line.y0), _norm_point(frame, line.x1, line.y1)],
                    "length_pt": round(line.length, 3),
                }
            )
        elif cfg["tick_min_angle_deg"] <= diff < 90.0 - cfg["perpendicular_tolerance_deg"] and line.length <= tick_max:
            if hit is None:
                continue
            along = hit[0]
            if along < extent[0] - 2.0 or along > extent[1] + 2.0:
                continue
            marks.append(
                {
                    "along": along,
                    "kind": "tick",
                    "segment_id": line.index,
                    "points": [_norm_point(frame, line.x0, line.y0), _norm_point(frame, line.x1, line.y1)],
                    "length_pt": round(line.length, 3),
                }
            )
        elif 4.0 <= diff <= cfg["arrow_max_angle_deg"] and line.length <= arrow_max:
            # Arrowhead stroke: one end on the dimension line.
            for along, off in ((a_along, a_off), (b_along, b_off)):
                if abs(off) <= cfg["boundary_touch_pt"] * 0.6 and extent[0] - 2.0 <= along <= extent[1] + 2.0:
                    short_converging.append((along, line))
    # Two arrow strokes meeting at the same point = an arrowhead boundary.
    short_converging.sort(key=lambda row: row[0])
    used = set()
    for i, (along_a, line_a) in enumerate(short_converging):
        if i in used:
            continue
        for j in range(i + 1, len(short_converging)):
            along_b, line_b = short_converging[j]
            if j in used or abs(along_b - along_a) > cfg["boundary_merge_pt"]:
                continue
            used.update({i, j})
            marks.append(
                {
                    "along": (along_a + along_b) / 2.0,
                    "kind": "arrowhead",
                    "segment_id": line_a.index,
                    "points": [_norm_point(frame, line_a.x0, line_a.y0), _norm_point(frame, line_a.x1, line_a.y1)],
                    "length_pt": round(line_a.length, 3),
                }
            )
            break

    # Merge marks into boundaries.
    marks.sort(key=lambda row: row["along"])
    boundaries: list[dict] = []
    for mark in marks:
        if boundaries and abs(mark["along"] - boundaries[-1]["along"]) <= cfg["boundary_merge_pt"]:
            group = boundaries[-1]
            group["marks"].append(mark)
            group["along"] = sum(m["along"] for m in group["marks"]) / len(group["marks"])
        else:
            boundaries.append({"along": mark["along"], "marks": [mark]})
    result["_boundaries_pt"] = [b["along"] for b in boundaries]
    text_along, _ = _project(token.cx, token.cy, ox, oy, ux, uy)
    left = [b for b in boundaries if b["along"] <= text_along]
    right = [b for b in boundaries if b["along"] >= text_along]
    result["terminators"] = [
        {"kind": m["kind"], "points": m["points"], "along_pt": round(m["along"], 3)}
        for b in boundaries
        for m in b["marks"]
        if m["kind"] != "extension_line"
    ]
    result["extension_lines"] = [
        {"points": m["points"], "along_pt": round(m["along"], 3), "segment_id": m["segment_id"]}
        for b in boundaries
        for m in b["marks"]
        if m["kind"] == "extension_line"
    ]
    if not left or not right or left[-1] is right[0]:
        result["flags"].append("unbounded_span")
        return result
    b0, b1 = left[-1], right[0]
    # The evidence keeps the marks that bound this span; the other chain
    # boundaries stay available as positions for chain analysis.
    result["terminators"] = [
        {"kind": m["kind"], "points": m["points"], "along_pt": round(m["along"], 3)}
        for b in (b0, b1)
        for m in b["marks"]
        if m["kind"] != "extension_line"
    ]
    result["extension_lines"] = [
        {"points": m["points"], "along_pt": round(m["along"], 3), "segment_id": m["segment_id"]}
        for b in (b0, b1)
        for m in b["marks"]
        if m["kind"] == "extension_line"
    ]
    length = b1["along"] - b0["along"]
    if length <= 0.5:
        result["flags"].append("degenerate_span")
        return result
    p0 = (ox + ux * b0["along"], oy + uy * b0["along"])
    p1 = (ox + ux * b1["along"], oy + uy * b1["along"])
    kinds0 = sorted({m["kind"] for m in b0["marks"]})
    kinds1 = sorted({m["kind"] for m in b1["marks"]})
    result["bounded"] = True
    result["support"] = "bounded_dimension"
    result["length_pt"] = round(length, 4)
    result["span"] = {
        "start": _norm_point(frame, *p0),
        "end": _norm_point(frame, *p1),
        "start_along_pt": round(b0["along"], 4),
        "end_along_pt": round(b1["along"], 4),
        "start_marks": kinds0,
        "end_marks": kinds1,
        "start_pt": [round(p0[0], 4), round(p0[1], 4)],
        "end_pt": [round(p1[0], 4), round(p1[1], 4)],
        "line_boundaries_along_pt": [round(b["along"], 3) for b in boundaries],
        "line_offset_pt": round(-ox * uy + oy * ux, 4),
    }
    has_terminators = any(k != "extension_line" for k in kinds0) and any(k != "extension_line" for k in kinds1)
    has_extension = "extension_line" in kinds0 and "extension_line" in kinds1
    result["confidence"] = round(0.75 + (0.1 if has_terminators else 0.0) + (0.1 if has_extension else 0.0), 3)
    value = parsed.values_mm[0] if parsed.values_mm and parsed.kind == "dimension" else None
    if value is not None and length > 0:
        result["mm_per_pt"] = float(Decimal(value) / Decimal(str(length)))
    # Grid spacing: both boundaries coincide with confirmed original grid axes.
    if grid_axes:
        hits = []
        for along in (b0["along"], b1["along"]):
            px, py = ox + ux * along, oy + uy * along
            for axis in grid_axes:
                if _angle_diff(_angle(axis["x0"], axis["y0"], axis["x1"], axis["y1"]), seed.angle) < 90.0 - 4.0:
                    continue
                arad = math.radians(_angle(axis["x0"], axis["y0"], axis["x1"], axis["y1"]))
                _, off = _project(px, py, axis["x0"], axis["y0"], math.cos(arad), math.sin(arad))
                if abs(off) <= 2.0:
                    hits.append(axis.get("label") or "")
                    break
        if len(hits) == 2:
            result["grid_interval"] = {"labels": hits, "text": f"{hits[0]}-{hits[1]}"}
            if not result["role"]:
                result["role"] = "grid_spacing"
    return result


def _assign_chains(candidates: list[dict], cfg: dict) -> None:
    """Texts on one dimension line form a chain; mark shared boundaries."""
    groups: dict[str, list[dict]] = {}
    for candidate in candidates:
        line = candidate.get("_line")
        if not line or not candidate["bounded"]:
            continue
        key = hashlib.sha1(",".join(str(i) for i in line["member_ids"]).encode()).hexdigest()[:16]
        groups.setdefault(key, []).append(candidate)
    for key, group in groups.items():
        group.sort(key=lambda c: c["span"]["start_along_pt"])
        if len(group) < 2:
            continue
        for index, candidate in enumerate(group):
            candidate["chain_key"] = key
            candidate["chain_index"] = index
            if not candidate["role"]:
                candidate["role"] = "chain_segment"
            shared = []
            if index > 0 and abs(group[index - 1]["span"]["end_along_pt"] - candidate["span"]["start_along_pt"]) <= cfg["boundary_merge_pt"]:
                shared.append("start")
            if index + 1 < len(group) and abs(group[index + 1]["span"]["start_along_pt"] - candidate["span"]["end_along_pt"]) <= cfg["boundary_merge_pt"]:
                shared.append("end")
            candidate["span"]["shared_boundaries"] = shared


def _assign_overall(candidates: list[dict], cfg: dict) -> None:
    """A parallel span covering a whole chain is the overall dimension."""
    chains: dict[str, list[dict]] = {}
    for candidate in candidates:
        if candidate.get("chain_key"):
            chains.setdefault(candidate["chain_key"], []).append(candidate)
    for candidate in candidates:
        if not candidate["bounded"] or candidate.get("chain_key"):
            continue
        a = candidate["span"]
        for key, chain in chains.items():
            first, last = chain[0]["span"], chain[-1]["span"]
            if _angle_diff(candidate["angle_deg"], chain[0]["angle_deg"]) > cfg["parallel_tolerance_deg"]:
                continue
            ux = math.cos(math.radians(chain[0]["angle_deg"]))
            uy = math.sin(math.radians(chain[0]["angle_deg"]))
            s0 = a["start_pt"][0] * ux + a["start_pt"][1] * uy
            s1 = a["end_pt"][0] * ux + a["end_pt"][1] * uy
            c0 = first["start_pt"][0] * ux + first["start_pt"][1] * uy
            c1 = last["end_pt"][0] * ux + last["end_pt"][1] * uy
            offset_a = -a["start_pt"][0] * uy + a["start_pt"][1] * ux
            offset_c = -first["start_pt"][0] * uy + first["start_pt"][1] * ux
            if abs(offset_a - offset_c) > cfg["overall_max_offset_pt"]:
                continue
            tol = max(cfg["boundary_merge_pt"] * 2, 0.002 * abs(c1 - c0))
            if abs(min(s0, s1) - min(c0, c1)) <= tol and abs(max(s0, s1) - max(c0, c1)) <= tol:
                candidate["role"] = candidate["role"] or "overall"
                if candidate["role"] == "grid_spacing":
                    candidate["role"] = "overall"
                candidate["covers_chain"] = key
                for member in chain:
                    member.setdefault("covered_by", []).append(candidate["stable_key"])
                break


def _assign_location(candidates: list[dict], lines: list[_Line], region_box) -> None:
    """Inside/outside the building footprint (bbox of long thick strokes)."""
    heavy = [l for l in lines if l.width >= 0.45 and l.length >= 30.0]
    if len(heavy) < 4:
        for candidate in candidates:
            candidate["location"] = "unknown"
        return
    xs = sorted(v for l in heavy for v in (l.x0, l.x1))
    ys = sorted(v for l in heavy for v in (l.y0, l.y1))
    trim = max(0, len(xs) // 50)
    box = (xs[trim], ys[trim], xs[-1 - trim], ys[-1 - trim])
    for candidate in candidates:
        span = candidate.get("span") or {}
        point = None
        if span.get("start_pt"):
            point = ((span["start_pt"][0] + span["end_pt"][0]) / 2.0, (span["start_pt"][1] + span["end_pt"][1]) / 2.0)
        if point is None:
            candidate["location"] = "unknown"
            continue
        inside = box[0] + 1 < point[0] < box[2] - 1 and box[1] + 1 < point[1] < box[3] - 1
        candidate["location"] = "inside_plan" if inside else "outside_plan"
        if inside and not candidate["role"]:
            candidate["role"] = "internal"
        elif not candidate["role"]:
            candidate["role"] = "external"
