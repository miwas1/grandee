"""Plan regions and reference grid generation from drawing geometry.

Pure Python (no Django). Works on the :class:`PageGeometry` produced by the
detection extractors, so vector and scanned sheets are handled the same way.

Plan regions
------------
Solid line work (not dashed, not the sheet border, not existing grid axes) is
drawn into a coarse occupancy image, dilated a little and split into connected
components. A component becomes a *plan region* when it carries a substantial
share of the line work, is not a small block tucked into a sheet corner (title
block), and is not dense with text (schedules, legends). Two plans on one sheet
give two regions.

Reference axes
--------------
Within a region, segments are projected onto the two dominant (orthogonal)
directions. For each direction family, candidate axis positions come from, in
priority order:

1. confirmed original grid axes (passed in by the caller);
2. dominant wall alignments: two parallel faces no further apart than
   ``wall_max_thickness_pt`` (or one thick stroke) covering a good share of
   the region;
3. repeated building alignments: a line made of three or more separate pieces
   (wall stubs, jambs, columns) on the same offset;
4. building boundary lines (the region envelope);
5. a configurable uniform grid when a family still has fewer than two axes.

Candidates are accepted greedily in priority order, then by strength, with a
minimum spacing, and capped at ``max_axes`` per family. Furniture, annotation
and short details are excluded by minimum length, coverage (measured as the
*union* of covered intervals, so many small pieces on one line do not add up
to a wall) and the minimum spacing.

Generated positions describe the drawing; they are never evidence of a
physical dimension.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import numpy as np

from .primitives import PageGeometry, Segment, angle_difference

LETTERS = [c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in "IO"]
MM_PER_PT = 25.4 / 72.0


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
@dataclass
class ReferenceSettings:
    mode: str = "auto"  # auto | uniform
    orientation_deg: float | None = None  # None = dominant direction of the plan
    region_index: int | None = None  # None = every plan region
    display_rotation: int | None = None
    extent: list[float] | None = None  # [x0, y0, x1, y1] normalised; overrides the region
    origin: list[float] | None = None  # normalised point of the first axes (uniform mode)
    max_axes: int = 12  # per family, automatic mode
    count_across: int = 5  # uniform / fallback: axes across the plan (numbered by default)
    count_up: int = 4  # uniform / fallback: axes up the plan (lettered by default)
    spacing_across_mm: float | None = None  # paper millimetres, uniform mode
    spacing_up_mm: float | None = None
    label_across: str = "numeric"  # numeric | alpha
    label_up: str = "alpha"
    prefix: str = "REF-"
    include_existing: bool = True
    # Geometry thresholds (paper points unless stated).
    wall_max_thickness_pt: float = 18.0
    thick_stroke_pt: float = 1.5
    min_segment_ratio: float = 0.04  # of the region span along the family
    min_wall_coverage: float = 0.3
    min_repeated_coverage: float = 0.1
    min_repeated_pieces: int = 3
    min_repeated_extent: float = 0.5  # pieces must spread over this share of the plan
    min_spacing_ratio: float = 0.03  # of the region span across the family
    overshoot_ratio: float = 0.04

    @classmethod
    def from_dict(cls, raw: dict | None) -> "ReferenceSettings":
        raw = dict(raw or {})
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        unknown = sorted(set(raw) - known)
        if unknown:
            raise ValueError(f"Unknown reference grid setting(s): {', '.join(unknown)}.")
        settings = cls(**{k: v for k, v in raw.items() if v is not None or k in ("orientation_deg", "region_index", "extent", "origin", "spacing_across_mm", "spacing_up_mm")})
        settings.validate()
        return settings

    def validate(self) -> None:
        if self.mode not in ("auto", "uniform"):
            raise ValueError("mode must be 'auto' or 'uniform'.")
        for name in ("label_across", "label_up"):
            if getattr(self, name) not in ("numeric", "alpha"):
                raise ValueError(f"{name} must be 'numeric' or 'alpha'.")
        if self.label_across == self.label_up:
            raise ValueError("Use letters for one direction and numbers for the other.")
        for name in ("max_axes", "count_across", "count_up"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 2 <= value <= 60:
                raise ValueError(f"{name} must be a whole number from 2 to 60.")
        for name in ("spacing_across_mm", "spacing_up_mm"):
            value = getattr(self, name)
            if value is not None:
                value = float(value)
                if not math.isfinite(value) or not 1 <= value <= 2000:
                    raise ValueError(f"{name} must be between 1 and 2000 paper millimetres.")
                setattr(self, name, value)
        if self.display_rotation is not None and self.display_rotation not in (0, 90, 180, 270):
            raise ValueError("display_rotation must be a quarter turn.")
        if self.orientation_deg is not None:
            value = float(self.orientation_deg)
            if not math.isfinite(value) or abs(value) > 360:
                raise ValueError("orientation_deg must be an angle in degrees.")
            self.orientation_deg = value
        if self.extent is not None:
            box = _box(self.extent, "extent")
            if box[2] - box[0] < 0.02 or box[3] - box[1] < 0.02:
                raise ValueError("The grid extent is too small.")
            self.extent = box
        if self.origin is not None:
            self.origin = list(_point(self.origin, "origin"))
        prefix = str(self.prefix or "").strip().upper()
        if not prefix.startswith("REF"):
            raise ValueError("Generated axes must keep a REF prefix so they are never mistaken for original grids.")
        self.prefix = prefix if prefix.endswith("-") else prefix + "-"
        if self.region_index is not None and (isinstance(self.region_index, bool) or int(self.region_index) < 0):
            raise ValueError("region_index must be a region number.")

    def to_dict(self) -> dict:
        return asdict(self)


def _point(value, name) -> tuple[float, float]:
    try:
        x, y = float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError):
        raise ValueError(f"{name} must be [x, y] in page fractions.")
    if not (math.isfinite(x) and math.isfinite(y) and 0 <= x <= 1 and 0 <= y <= 1):
        raise ValueError(f"{name} must lie on the page (0 to 1).")
    return x, y


def _box(value, name) -> list[float]:
    try:
        x0, y0, x1, y1 = (float(v) for v in value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be [x0, y0, x1, y1] in page fractions.")
    if not all(math.isfinite(v) and 0 <= v <= 1 for v in (x0, y0, x1, y1)):
        raise ValueError(f"{name} must lie on the page (0 to 1).")
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


def ref_label(index: int, style: str, prefix: str = "REF-") -> str:
    if style == "numeric":
        return f"{prefix}{index + 1}"
    letters = ""
    n = index
    while True:
        letters = LETTERS[n % len(LETTERS)] + letters
        n = n // len(LETTERS) - 1
        if n < 0:
            break
    return f"{prefix}{letters}"


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class LocalFrame:
    """Rotation by ``theta`` degrees: local u runs along theta, v across it."""

    theta: float

    def to_local(self, x: float, y: float) -> tuple[float, float]:
        rad = math.radians(self.theta)
        c, s = math.cos(rad), math.sin(rad)
        return (c * x + s * y, -s * x + c * y)

    def to_page(self, u: float, v: float) -> tuple[float, float]:
        rad = math.radians(self.theta)
        c, s = math.cos(rad), math.sin(rad)
        return (c * u - s * v, s * u + c * v)


# ---------------------------------------------------------------------------
# Plan regions
# ---------------------------------------------------------------------------
@dataclass
class PlanRegion:
    box: tuple[float, float, float, float]  # page points
    total_length: float
    segment_ids: list[int] = field(default_factory=list)
    text_count: int = 0

    def to_dict(self, width: float, height: float) -> dict:
        x0, y0, x1, y1 = self.box
        return {
            "box": [round(x0 / width, 6), round(y0 / height, 6), round(x1 / width, 6), round(y1 / height, 6)],
            "line_length_pt": round(self.total_length, 1),
            "segments": len(self.segment_ids),
            "texts": self.text_count,
        }


def _is_border(seg: Segment, frame) -> bool:
    """True when a segment lies on the sheet border of ``frame``.

    ``frame`` is a :class:`PageFrame`, so a non-zero CropBox origin is
    respected: the sheet edges are frame.x/frame.y to frame.x+width/y+height,
    not zero-based.
    """
    width, height = frame.width, frame.height
    ox, oy = frame.x, frame.y
    mid_x, mid_y = (seg.x0 + seg.x1) / 2.0, (seg.y0 + seg.y1) / 2.0
    if not (ox <= mid_x <= ox + width and oy <= mid_y <= oy + height):
        return False
    margin_x, margin_y = 0.04 * width, 0.04 * height
    horizontal = angle_difference(seg.angle, 0) < 2
    vertical = angle_difference(seg.angle, 90) < 2
    if horizontal and seg.length >= 0.8 * width:
        return True
    if vertical and seg.length >= 0.8 * height:
        return True
    near = lambda a, b, lim: abs(a - b) <= lim  # noqa: E731
    for edge_x in (ox, ox + width):
        if near(seg.x0, edge_x, margin_x) and near(seg.x1, edge_x, margin_x) and vertical:
            return True
    for edge_y in (oy, oy + height):
        if near(seg.y0, edge_y, margin_y) and near(seg.y1, edge_y, margin_y) and horizontal:
            return True
    return False


def _on_axis(seg: Segment, axes_pt: list[tuple[float, float, float, float]], tol: float = 1.2) -> bool:
    for x0, y0, x1, y1 in axes_pt:
        length = math.hypot(x1 - x0, y1 - y0)
        if length < 1e-6:
            continue
        ux, uy = (x1 - x0) / length, (y1 - y0) / length
        d0 = abs(-uy * (seg.x0 - x0) + ux * (seg.y0 - y0))
        d1 = abs(-uy * (seg.x1 - x0) + ux * (seg.y1 - y0))
        if d0 <= tol and d1 <= tol:
            return True
    return False


def usable_segments(geometry: PageGeometry, existing_axes_pt=()) -> list[Segment]:
    """Solid line work that can describe a building."""
    out = []
    for seg in geometry.segments:
        if seg.length < 3.0 or seg.dash:
            continue
        if _is_border(seg, geometry.frame):
            continue
        if existing_axes_pt and _on_axis(seg, list(existing_axes_pt)):
            continue
        out.append(seg)
    return out


def plan_regions(
    geometry: PageGeometry, existing_axes_pt=(), min_share: float = 0.3, min_area_share: float = 0.3
) -> list[PlanRegion]:
    import cv2

    width, height = geometry.frame.width, geometry.frame.height
    ox, oy = geometry.frame.x, geometry.frame.y
    segments = usable_segments(geometry, existing_axes_pt)
    if not segments:
        return []
    scale = min(1.0, 2000.0 / max(width, height))
    w_px, h_px = max(1, int(math.ceil(width * scale)) + 1), max(1, int(math.ceil(height * scale)) + 1)
    image = np.zeros((h_px, w_px), np.uint8)

    def px(x, y):
        return (int(round((x - ox) * scale)), int(round((height - (y - oy)) * scale)))

    for seg in segments:
        cv2.line(image, px(seg.x0, seg.y0), px(seg.x1, seg.y1), 255, max(1, int(round(seg.width * scale))))
    kernel = max(3, int(round(8 * scale)) | 1)
    image = cv2.dilate(image, np.ones((kernel, kernel), np.uint8))
    count, labels = cv2.connectedComponents(image, connectivity=8)

    totals: dict[int, float] = {}
    members: dict[int, list[Segment]] = {}
    for seg in segments:
        mx, my = px(*seg.midpoint)
        mx, my = min(max(mx, 0), w_px - 1), min(max(my, 0), h_px - 1)
        label = int(labels[my, mx])
        if label == 0:
            continue
        totals[label] = totals.get(label, 0.0) + seg.length
        members.setdefault(label, []).append(seg)
    if not totals:
        return []
    page_area = width * height
    largest = max(totals.values())
    regions: list[PlanRegion] = []
    for label, total in sorted(totals.items(), key=lambda kv: -kv[1]):
        if total < min_share * largest:
            continue
        segs = members[label]
        xs = [v for s in segs for v in (s.x0, s.x1)]
        ys = [v for s in segs for v in (s.y0, s.y1)]
        box = (min(xs), min(ys), max(xs), max(ys))
        area = max((box[2] - box[0]) * (box[3] - box[1]), 1.0)
        if area < 0.005 * page_area:
            continue
        # Title blocks and legends hug two adjacent sheet edges.
        near_left = box[0] - ox <= 0.08 * width
        near_right = ox + width - box[2] <= 0.08 * width
        near_bottom = box[1] - oy <= 0.08 * height
        near_top = oy + height - box[3] <= 0.08 * height
        corner = (near_left or near_right) and (near_bottom or near_top)
        if corner and area < 0.15 * page_area:
            continue
        texts = [t for t in geometry.texts if box[0] <= t.cx <= box[2] and box[1] <= t.cy <= box[3]]
        if len(texts) >= 8 and len(texts) / area > 6e-4:  # schedules, tables, legends
            continue
        regions.append(PlanRegion(box=box, total_length=total, segment_ids=[s.id for s in segs], text_count=len(texts)))
    # A plan is large compared with the sheet's main plan. Small blocks of line
    # work (schedules and legends on scans, which have no text layer to give
    # them away, keys, north points) are not plans.
    if regions:
        largest_area = max((r.box[2] - r.box[0]) * (r.box[3] - r.box[1]) for r in regions)
        regions = [r for r in regions if (r.box[2] - r.box[0]) * (r.box[3] - r.box[1]) >= min_area_share * largest_area]
    return regions


def dominant_orientation(segments: list[Segment]) -> float:
    """Dominant rectilinear direction in degrees, in [-45, 45)."""
    if not segments:
        return 0.0
    angles = np.array([s.angle % 90.0 for s in segments])
    weights = np.array([s.length for s in segments])
    # Average on the 4x circle so 89.9 and 0.1 agree.
    vec = np.sum(weights * np.exp(1j * np.radians(4 * angles)))
    if abs(vec) < 0.3 * weights.sum():
        return 0.0
    theta = math.degrees(math.atan2(vec.imag, vec.real)) / 4.0
    theta = ((theta + 45.0) % 90.0) - 45.0
    return 0.0 if abs(theta) < 0.3 else round(theta, 3)


# ---------------------------------------------------------------------------
# Alignment clustering
# ---------------------------------------------------------------------------
@dataclass
class Piece:
    offset: float
    a0: float
    a1: float
    width: float


@dataclass
class Alignment:
    offset: float
    intervals: list[tuple[float, float]]
    kind: str  # wall | line
    width: float
    pieces: int = 0
    coverage: float = 0.0
    faces: int = 1
    extent: float = 0.0  # first piece start to last piece end, as a share of the span


def _union(intervals: list[tuple[float, float]], gap: float = 0.0) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _length(intervals) -> float:
    return sum(b - a for a, b in intervals)


def _overlap(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> float:
    total = 0.0
    for a0, a1 in a:
        for b0, b1 in b:
            total += max(0.0, min(a1, b1) - max(a0, b0))
    return total


def cluster_alignments(pieces: list[Piece], span_along: float, settings: ReferenceSettings) -> list[Alignment]:
    if not pieces:
        return []
    pieces = sorted(pieces, key=lambda p: p.offset)
    # 1. Collinear pieces -> lines.
    groups: list[list[Piece]] = [[pieces[0]]]
    for piece in pieces[1:]:
        last = groups[-1]
        mean = sum(p.offset * (p.a1 - p.a0) for p in last) / max(sum(p.a1 - p.a0 for p in last), 1e-9)
        if piece.offset - mean <= 0.8 + 0.5 * max(piece.width, last[-1].width):
            last.append(piece)
        else:
            groups.append([piece])
    lines = []
    for group in groups:
        weight = sum(p.a1 - p.a0 for p in group) or 1.0
        offset = sum(p.offset * (p.a1 - p.a0) for p in group) / weight
        intervals = _union([(p.a0, p.a1) for p in group])
        lines.append(Alignment(offset, intervals, "line", max(p.width for p in group), pieces=len(_union(intervals, 2.0))))
    # 2. Pair parallel faces into walls; thick single strokes are walls already.
    used = [False] * len(lines)
    out: list[Alignment] = []
    for i, line in enumerate(lines):
        if used[i]:
            continue
        # The partner is the nearby parallel line that overlaps it most. Faces
        # of one wall have similar extents, so a door leaf or a furniture edge
        # beside a wall face is not taken for the wall's other face.
        partner, best = None, 0.0
        own = _length(line.intervals)
        for j in range(i + 1, len(lines)):
            other = lines[j]
            if other.offset - line.offset > settings.wall_max_thickness_pt:
                break
            if used[j]:
                continue
            theirs = _length(other.intervals)
            shorter, longer = min(own, theirs), max(own, theirs)
            overlap = _overlap(line.intervals, other.intervals)
            if shorter > 0 and shorter >= 0.4 * longer and overlap >= 0.5 * shorter and overlap > best:
                partner, best = j, overlap
        if partner is not None:
            other = lines[partner]
            used[i] = used[partner] = True
            intervals = _union(line.intervals + other.intervals)
            out.append(
                Alignment(
                    (line.offset + other.offset) / 2,
                    intervals,
                    "wall",
                    max(line.width, other.width),
                    pieces=len(_union(intervals, 2.0)),
                    faces=2,
                )
            )
        else:
            used[i] = True
            if line.width >= settings.thick_stroke_pt:
                line.kind = "wall"
            out.append(line)
    for alignment in out:
        merged = _union(alignment.intervals)
        alignment.coverage = min(1.0, _length(merged) / max(span_along, 1e-9))
        alignment.extent = min(1.0, (merged[-1][1] - merged[0][0]) / max(span_along, 1e-9)) if merged else 0.0
    return out


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------
@dataclass
class GeneratedAxis:
    family: str  # across | up
    offset: float  # local coordinate (u for across, v for up)
    basis: str
    strength: float
    label: str = ""
    start: tuple[float, float] = (0.0, 0.0)  # page points
    end: tuple[float, float] = (0.0, 0.0)
    existing_id: str | None = None
    existing_label: str = ""
    evidence: dict = field(default_factory=dict)


@dataclass
class GeneratedGrid:
    region_index: int
    region_box: tuple[float, float, float, float]  # page points, axis aligned
    orientation: float
    axes: list[GeneratedAxis]
    report: dict


@dataclass
class ExistingAxis:
    id: str
    label: str
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def angle(self) -> float:
        return math.degrees(math.atan2(self.y1 - self.y0, self.x1 - self.x0)) % 180.0


def _weighted_bounds(values: list[float], weights: list[float], tail: float) -> tuple[float, float]:
    order = sorted(zip(values, weights))
    total = sum(w for _, w in order) or 1.0
    lo = hi = None
    acc = 0.0
    for value, weight in order:
        acc += weight
        if lo is None and acc > tail * total:
            lo = value
        if acc >= (1 - tail) * total:
            hi = value
            break
    return (order[0][0] if lo is None else lo, order[-1][0] if hi is None else hi)


def _local_box(frame: LocalFrame, segments: list[Segment], tail: float = 0.02) -> tuple[float, float, float, float]:
    """Envelope of the plan's rectilinear line work in the local frame.

    Length-weighted and trimmed, so a leader or a stray annotation touching
    the building does not push the boundary out.
    """
    rect = [
        s
        for s in segments
        if angle_difference(s.angle, frame.theta % 180.0) <= 2 or angle_difference(s.angle, (frame.theta + 90) % 180.0) <= 2
    ] or segments
    us, vs, ws = [], [], []
    for seg in rect:
        for x, y in ((seg.x0, seg.y0), (seg.x1, seg.y1)):
            u, v = frame.to_local(x, y)
            us.append(u)
            vs.append(v)
            ws.append(seg.length / 2)
    u0, u1 = _weighted_bounds(us, ws, tail)
    v0, v1 = _weighted_bounds(vs, ws, tail)
    return (u0, v0, u1, v1)


def _box_corners_local(frame: LocalFrame, box) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = box
    pts = [frame.to_local(x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


def _repeated(al: Alignment, settings: ReferenceSettings) -> bool:
    """Several separate pieces on one line, spread across the plan (not a local cluster)."""
    return (
        al.pieces >= settings.min_repeated_pieces
        and al.coverage >= settings.min_repeated_coverage
        and al.extent >= settings.min_repeated_extent
    )


def _family_candidates(
    family: str,
    segments: list[Segment],
    frame: LocalFrame,
    local_box,
    existing: list[ExistingAxis],
    settings: ReferenceSettings,
) -> tuple[list[GeneratedAxis], dict]:
    """Ranked candidate positions for one direction family."""
    u0, v0, u1, v1 = local_box
    # 'across' axes are lines of constant u (they run along v).
    direction = frame.theta + 90.0 if family == "across" else frame.theta
    lo, hi = (u0, u1) if family == "across" else (v0, v1)
    along_lo, along_hi = (v0, v1) if family == "across" else (u0, u1)
    span_across = max(hi - lo, 1e-6)
    span_along = max(along_hi - along_lo, 1e-6)
    min_len = max(4.0, settings.min_segment_ratio * span_along)
    pieces = []
    for seg in segments:
        if angle_difference(seg.angle, direction % 180.0) > 2.0 or seg.length < min_len:
            continue
        a = frame.to_local(seg.x0, seg.y0)
        b = frame.to_local(seg.x1, seg.y1)
        if family == "across":
            offset, s0, s1 = (a[0] + b[0]) / 2, a[1], b[1]
        else:
            offset, s0, s1 = (a[1] + b[1]) / 2, a[0], b[0]
        pieces.append(Piece(offset, min(s0, s1), max(s0, s1), seg.width))
    alignments = cluster_alignments(pieces, span_along, settings)

    candidates: list[GeneratedAxis] = []
    if settings.include_existing:
        for axis in existing:
            if angle_difference(axis.angle, direction % 180.0) > 3.0:
                continue
            mid = frame.to_local((axis.x0 + axis.x1) / 2, (axis.y0 + axis.y1) / 2)
            offset = mid[0] if family == "across" else mid[1]
            if lo - 0.05 * span_across <= offset <= hi + 0.05 * span_across:
                candidates.append(
                    GeneratedAxis(family, offset, "existing_axis", 2.0, existing_id=axis.id, existing_label=axis.label)
                )
    for al in alignments:
        evidence = {
            "kind": al.kind,
            "faces": al.faces,
            "coverage": round(al.coverage, 3),
            "pieces": al.pieces,
            "stroke_pt": round(al.width, 2),
            "extent": round(al.extent, 3),
        }
        if al.kind == "wall" and al.coverage >= settings.min_wall_coverage:
            candidates.append(GeneratedAxis(family, al.offset, "wall_alignment", al.coverage, evidence=evidence))
        elif _repeated(al, settings):
            candidates.append(GeneratedAxis(family, al.offset, "repeated_alignment", al.coverage, evidence=evidence))
    for offset in (lo, hi):
        candidates.append(GeneratedAxis(family, offset, "boundary", 0.5, evidence={"kind": "envelope"}))

    priority = {"existing_axis": 0, "wall_alignment": 1, "repeated_alignment": 2, "boundary": 3}
    candidates.sort(key=lambda c: (priority[c.basis], -c.strength))
    min_spacing = max(settings.wall_max_thickness_pt, settings.min_spacing_ratio * span_across)
    chosen: list[GeneratedAxis] = []
    suppressed = 0
    for cand in candidates:
        if any(abs(cand.offset - c.offset) < min_spacing for c in chosen):
            suppressed += 1
            continue
        chosen.append(cand)
    if len(chosen) > settings.max_axes:
        keep = [c for c in chosen if c.basis in ("existing_axis", "boundary")]
        rest = sorted((c for c in chosen if c not in keep), key=lambda c: -c.strength)
        chosen = keep + rest[: max(0, settings.max_axes - len(keep))]
        if len(chosen) > settings.max_axes:  # pathological: too many confirmed axes
            chosen = chosen[: settings.max_axes]
    chosen.sort(key=lambda c: c.offset)
    report = {
        "alignments_found": len(alignments),
        "wall_alignments": sum(1 for a in alignments if a.kind == "wall" and a.coverage >= settings.min_wall_coverage),
        "minor_alignments_ignored": sum(
            1
            for a in alignments
            if not (a.kind == "wall" and a.coverage >= settings.min_wall_coverage)
            and not _repeated(a, settings)
        ),
        "candidates": len(candidates),
        "suppressed_by_spacing": suppressed,
        "min_spacing_pt": round(min_spacing, 2),
    }
    return chosen, report


def _uniform(family: str, lo: float, hi: float, count: int, spacing: float | None, start: float | None) -> list[GeneratedAxis]:
    if spacing:
        first = lo if start is None else start
        offsets = [first + k * spacing for k in range(count)]
    else:
        step = (hi - lo) / max(count - 1, 1)
        offsets = [lo + k * step for k in range(count)]
    return [GeneratedAxis(family, o, "uniform", 0.0, evidence={"spacing_pt": round(spacing or (hi - lo) / max(count - 1, 1), 3)}) for o in offsets]


def generate_reference_grids(
    geometry: PageGeometry,
    settings: ReferenceSettings,
    existing: list[ExistingAxis] | None = None,
    regions: list[PlanRegion] | None = None,
) -> list[GeneratedGrid]:
    """Generate one reference grid per plan region (or for the given extent)."""
    existing = existing or []
    width, height = geometry.frame.width, geometry.frame.height
    ox, oy = geometry.frame.x, geometry.frame.y
    axes_pt = [(a.x0, a.y0, a.x1, a.y1) for a in existing]
    segments = usable_segments(geometry, axes_pt)
    by_id = {s.id: s for s in segments}
    if regions is None:
        regions = plan_regions(geometry, axes_pt)
    notes: list[str] = []

    targets: list[tuple[int, tuple[float, float, float, float], list[Segment]]] = []
    if settings.extent is not None:
        x0, y0, x1, y1 = settings.extent
        box = (ox + x0 * width, oy + y0 * height, ox + x1 * width, oy + y1 * height)
        inside = [s for s in segments if box[0] <= s.midpoint[0] <= box[2] and box[1] <= s.midpoint[1] <= box[3]]
        targets.append((settings.region_index or 0, box, inside))
    elif regions:
        for index, region in enumerate(regions):
            if settings.region_index is not None and index != settings.region_index:
                continue
            targets.append((index, region.box, [by_id[i] for i in region.segment_ids if i in by_id]))
        if not targets:
            raise ValueError(f"There is no plan region {settings.region_index} on this sheet.")
    else:
        margin_x, margin_y = 0.08 * width, 0.08 * height
        targets.append((0, (ox + margin_x, oy + margin_y, ox + width - margin_x, oy + height - margin_y), []))
        if geometry.segments:
            notes.append("Linework was read, but no plan region could be isolated. Select a floor extent to limit the grid.")
        else:
            notes.append("No linework was read, so the reference grid covers the sheet's drawing area.")

    grids: list[GeneratedGrid] = []
    for index, box, region_segments in targets:
        theta = settings.orientation_deg if settings.orientation_deg is not None else dominant_orientation(region_segments)
        if settings.display_rotation is not None:
            # Select the equivalent local axis that points closest to screen-right.
            theta = settings.display_rotation + (theta - settings.display_rotation + 45) % 90 - 45
        frame = LocalFrame(theta)
        if region_segments and settings.extent is None:
            local = _local_box(frame, region_segments)
        else:
            local = _box_corners_local(frame, box)
        u0, v0, u1, v1 = local
        report: dict = {"orientation_deg": theta, "mode": settings.mode, "notes": list(notes), "families": {}}
        families: dict[str, list[GeneratedAxis]] = {}
        for family, count, spacing_mm, label_style in (
            ("across", settings.count_across, settings.spacing_across_mm, settings.label_across),
            ("up", settings.count_up, settings.spacing_up_mm, settings.label_up),
        ):
            lo, hi = (u0, u1) if family == "across" else (v0, v1)
            start = None
            if settings.origin is not None:
                op = frame.to_local(ox + settings.origin[0] * width, oy + settings.origin[1] * height)
                start = op[0] if family == "across" else op[1]
            spacing = spacing_mm / MM_PER_PT if spacing_mm else None
            if settings.mode == "uniform" or not region_segments:
                chosen = _uniform(family, lo, hi, count, spacing, start)
                family_report = {"fallback": "uniform", "reason": "uniform mode" if settings.mode == "uniform" else "no line work"}
            else:
                chosen, family_report = _family_candidates(family, region_segments, frame, local, existing, settings)
                if len(chosen) < 2:
                    chosen = _uniform(family, lo, hi, count, spacing, start)
                    family_report["fallback"] = "uniform"
                    family_report["reason"] = "fewer than two meaningful alignments"
            family_report["bases"] = _count([c.basis for c in chosen])
            report["families"][family] = family_report
            ref_index = 0
            for axis in chosen:
                if axis.basis == "existing_axis":
                    axis.label = axis.existing_label
                else:
                    axis.label = ref_label(ref_index, label_style, settings.prefix)
                    ref_index += 1
            families[family] = chosen
        # Extents: every axis spans the whole grid plus a small overshoot.
        all_u = [a.offset for a in families["across"]] + [u0, u1]
        all_v = [a.offset for a in families["up"]] + [v0, v1]
        lo_u, hi_u, lo_v, hi_v = min(all_u), max(all_u), min(all_v), max(all_v)
        over = settings.overshoot_ratio * max(hi_u - lo_u, hi_v - lo_v)
        for axis in families["across"]:
            axis.start = frame.to_page(axis.offset, lo_v - over)
            axis.end = frame.to_page(axis.offset, hi_v + over)
        for axis in families["up"]:
            axis.start = frame.to_page(lo_u - over, axis.offset)
            axis.end = frame.to_page(hi_u + over, axis.offset)
        axes = families["across"] + families["up"]
        if settings.extent is not None:
            clipped_axes = []
            for axis in axes:
                segment = _clip_to_extent(axis.start, axis.end, box)
                if segment is not None:
                    axis.start, axis.end = segment
                    clipped_axes.append(axis)
            axes = clipped_axes
            if not axes:
                raise ValueError("No grid axes intersect the selected extent.")
        else:
            for axis in axes:
                axis.start = _clip(axis.start, geometry)
                axis.end = _clip(axis.end, geometry)
        report["axes"] = len(axes)
        grids.append(GeneratedGrid(index, box, theta, axes, report))
    return grids


def _clip_to_extent(start, end, box):
    lower, upper = 0.0, 1.0
    dx, dy = end[0] - start[0], end[1] - start[1]
    for value, delta, minimum, maximum in zip(start, (dx, dy), box[:2], box[2:]):
        if abs(delta) < 1e-10:
            if value < minimum - 1e-8 or value > maximum + 1e-8:
                return None
            continue
        entry, exit = sorted(((minimum - value) / delta, (maximum - value) / delta))
        lower, upper = max(lower, entry), min(upper, exit)
        if upper - lower < 1e-9:
            return None
    return ((start[0] + dx * lower, start[1] + dy * lower),
            (start[0] + dx * upper, start[1] + dy * upper))


def _clip(point: tuple[float, float], geometry: PageGeometry) -> tuple[float, float]:
    f = geometry.frame
    return (min(max(point[0], f.x), f.x + f.width), min(max(point[1], f.y), f.y + f.height))


def _count(values: list[str]) -> dict:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out
