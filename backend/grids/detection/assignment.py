"""Entity-to-grid assignment (pure geometry, page points).

An entity is located against each direction family of a grid system by its
signed distance to every axis of that family. Distances are measured from
each axis's own line, so slightly rotated or non-parallel axes are handled.
For one family a location is one of

* ``on``      within ``on_tolerance`` of axis *k*;
* ``between`` strictly between axes *k* and *k + 1*;
* ``before``  beyond the first axis; ``after`` beyond the last axis.

Point, linear (polyline) and polygon entities are then described with these
positions: the enclosing axis range in each family, the bays touched, the
axis a wall runs along, and whether any part lies outside the grid.

Nothing here moves an entity: original coordinates are only read.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

ALIGN_ANGLE_DEG = 3.0


@dataclass
class AxisLine:
    id: str
    label: str
    x0: float
    y0: float
    x1: float
    y1: float
    generated: bool = False

    @property
    def length(self) -> float:
        return math.hypot(self.x1 - self.x0, self.y1 - self.y0)

    @property
    def direction(self) -> tuple[float, float]:
        length = self.length or 1.0
        return ((self.x1 - self.x0) / length, (self.y1 - self.y0) / length)

    @property
    def angle(self) -> float:
        return math.degrees(math.atan2(self.y1 - self.y0, self.x1 - self.x0)) % 180.0


@dataclass
class Family:
    axes: list[AxisLine]  # ordered as the grid reads (sort order)
    angle: float
    sign: float = 1.0  # orients normals so offsets increase with index

    def __post_init__(self) -> None:
        if len(self.axes) >= 2:
            first, last = self.axes[0], self.axes[-1]
            mx, my = (last.x0 + last.x1) / 2, (last.y0 + last.y1) / 2
            self.sign = 1.0 if self._raw(first, mx, my) >= 0 else -1.0

    @staticmethod
    def _raw(axis: AxisLine, x: float, y: float) -> float:
        ux, uy = axis.direction
        return -uy * (x - axis.x0) + ux * (y - axis.y0)

    def signed(self, x: float, y: float) -> list[float]:
        # Each axis's own normal, oriented consistently with the family.
        out = []
        ref = self.axes[0].direction
        for axis in self.axes:
            ux, uy = axis.direction
            flip = 1.0 if ux * ref[0] + uy * ref[1] >= 0 else -1.0
            out.append(self.sign * flip * self._raw(axis, x, y))
        return out


@dataclass
class Position:
    state: str  # on | between | before | after
    lo: int
    hi: int
    u: float  # fractional grid coordinate (index units), for ordering only
    distance_pt: float  # to the nearest axis of the family

    def to_dict(self) -> dict:
        return {"state": self.state, "lo": self.lo, "hi": self.hi, "u": round(self.u, 4), "distance_pt": round(self.distance_pt, 2)}


def locate(family: Family, x: float, y: float, on_tolerance: float) -> Position:
    s = family.signed(x, y)
    n = len(s)
    nearest = min(range(n), key=lambda k: abs(s[k]))
    if abs(s[nearest]) <= on_tolerance:
        return Position("on", nearest, nearest, float(nearest), abs(s[nearest]))
    k = max((i for i in range(n) if s[i] > 0), default=-1)
    if k == -1:
        gap = abs(s[1] - s[0]) if n > 1 else max(abs(s[0]), 1.0)
        return Position("before", 0, 0, -abs(s[0]) / max(gap, 1e-9), abs(s[0]))
    if k == n - 1:
        gap = abs(s[-1] - s[-2]) if n > 1 else max(abs(s[-1]), 1.0)
        return Position("after", n - 1, n - 1, n - 1 + abs(s[-1]) / max(gap, 1e-9), abs(s[-1]))
    frac = s[k] / (s[k] - s[k + 1]) if s[k] != s[k + 1] else 0.5
    return Position("between", k, k + 1, k + frac, min(abs(s[k]), abs(s[k + 1])))


@dataclass
class SystemGeometry:
    id: str
    families: list[Family]  # one or two, presentation order (letters first)
    generated: bool = False

    def tolerances(self, diagonal: float) -> tuple[float, float]:
        """(point on-axis tolerance, wall alignment tolerance) in points."""
        return (max(2.0, 0.0025 * diagonal), max(3.0, 0.004 * diagonal))


@dataclass
class Assignment:
    geometry_kind: str  # point | linear | polygon
    relation: str
    ranges: list[tuple[int, int]]  # enclosing (lo, hi) per family, clamped to the grid
    states: list[str]  # per family: on | between | outside | partly_outside | spans
    aligned: tuple[int, int] | None = None  # (family, axis index)
    bays: list[tuple[int, int]] = field(default_factory=list)  # (a cell, b cell) indices
    boundary_axes: list[tuple[int, int]] = field(default_factory=list)  # polygon edges on axes
    diagonal: bool = False
    outside: bool = False
    partly_outside: bool = False
    endpoints: list[list[dict]] = field(default_factory=list)  # linear: start/end positions per family
    vertices: list[list[dict]] = field(default_factory=list)
    nearest: list[dict] = field(default_factory=list)


def _range(positions: list[Position]) -> tuple[int, int]:
    return (min(p.lo for p in positions), max(p.hi for p in positions))


def _state(positions: list[Position]) -> str:
    out = [p.state in ("before", "after") for p in positions]
    if all(out) and len({p.state for p in positions}) == 1:
        return "outside"
    if any(out):
        return "partly_outside"
    if all(p.state == "on" and p.lo == positions[0].lo for p in positions):
        return "on"
    if all(p.state != "on" for p in positions) and len({p.lo for p in positions}) == 1 and len({p.hi for p in positions}) == 1:
        return "between"
    return "spans"


def _cells(position: Position, count: int) -> list[int]:
    """Bay (cell) indices a position belongs to; an axis touches two."""
    if position.state == "between":
        return [position.lo]
    if position.state == "on":
        return [c for c in (position.lo - 1, position.lo) if 0 <= c < count - 1]
    return []


def assign_point(system: SystemGeometry, x: float, y: float, diagonal: float) -> Assignment:
    tol, _ = system.tolerances(diagonal)
    positions = [locate(f, x, y, tol) for f in system.families]
    states = [_state([p]) for p in positions]
    outside = any(s == "outside" for s in states)
    on = [i for i, p in enumerate(positions) if p.state == "on"]
    if outside:
        relation = "outside"
    elif len(on) == len(positions) and len(positions) == 2:
        relation = "on_intersection"
    elif on:
        relation = "on_axis"
    else:
        relation = "in_bay"
    bays: list[tuple[int, int]] = []
    if len(positions) == 2 and not outside:
        for a in _cells(positions[0], len(system.families[0].axes)):
            for b in _cells(positions[1], len(system.families[1].axes)):
                bays.append((a, b))
    nearest = []
    for fi, (family, pos) in enumerate(zip(system.families, positions)):
        s = family.signed(x, y)
        k = min(range(len(s)), key=lambda i: abs(s[i]))
        nearest.append({"family": fi, "axis": k, "distance_pt": round(abs(s[k]), 2)})
    return Assignment(
        "point",
        relation,
        [(p.lo, p.hi) for p in positions],
        states,
        bays=bays,
        outside=outside,
        vertices=[[p.to_dict() for p in positions]],
        nearest=nearest,
    )


def _segment_cells(system: SystemGeometry, a: tuple[float, float], b: tuple[float, float], tol: float) -> set[tuple[int, int]]:
    """Bays crossed by a segment, by dense sampling (1 pt or finer)."""
    if len(system.families) < 2:
        return set()
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    steps = max(2, min(4000, int(length / 1.0) + 1))
    cells: set[tuple[int, int]] = set()
    na, nb = len(system.families[0].axes), len(system.families[1].axes)
    # Interior sample points only, kept clear of the endpoint on-axis
    # tolerance: sampling the endpoints (or their tolerance halo) makes a wall
    # that terminates on an axis touch the bays on both sides of that axis.
    margin = min(0.45 * length, tol * 1.05)
    span = max(length - 2.0 * margin, 1e-9)
    for i in range(steps):
        t = (margin + ((i + 0.5) / steps) * span) / max(length, 1e-9)
        x, y = a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
        pa = locate(system.families[0], x, y, tol)
        pb = locate(system.families[1], x, y, tol)
        for ca in _cells(pa, na):
            for cb in _cells(pb, nb):
                cells.add((ca, cb))
    return cells


def _aligned_axis(system: SystemGeometry, points: list[tuple[float, float]], align_tol: float) -> tuple[int, int] | None:
    """(family, axis) that every segment of the polyline runs along, if any."""
    if len(points) < 2:
        return None
    for fi, family in enumerate(system.families):
        for k, axis in enumerate(family.axes):
            ok = True
            for p, q in zip(points, points[1:]):
                seg_angle = math.degrees(math.atan2(q[1] - p[1], q[0] - p[0])) % 180.0
                diff = abs(seg_angle - axis.angle) % 180.0
                if min(diff, 180 - diff) > ALIGN_ANGLE_DEG:
                    ok = False
                    break
            if not ok:
                continue
            if all(abs(family.signed(px, py)[k]) <= align_tol for px, py in points):
                return (fi, k)
    return None


def _is_diagonal(system: SystemGeometry, points: list[tuple[float, float]]) -> bool:
    for p, q in zip(points, points[1:]):
        if math.hypot(q[0] - p[0], q[1] - p[1]) < 1e-6:
            continue
        angle = math.degrees(math.atan2(q[1] - p[1], q[0] - p[0])) % 180.0
        diffs = []
        for family in system.families:
            d = abs(angle - family.angle) % 180.0
            diffs.append(min(d, 180 - d))
        if min(diffs) > ALIGN_ANGLE_DEG:
            return True
    return False


def assign_polyline(system: SystemGeometry, points: list[tuple[float, float]], diagonal: float) -> Assignment:
    tol, align_tol = system.tolerances(diagonal)
    per_vertex = [[locate(f, x, y, tol) for f in system.families] for x, y in points]
    ranges, states = [], []
    for fi in range(len(system.families)):
        column = [v[fi] for v in per_vertex]
        ranges.append(_range(column))
        states.append(_state(column))
    aligned = _aligned_axis(system, points, align_tol)
    if aligned is not None:
        fi, k = aligned
        ranges[fi] = (k, k)
        states[fi] = "on"
    cells: set[tuple[int, int]] = set()
    for p, q in zip(points, points[1:]):
        cells |= _segment_cells(system, p, q, tol)
    outside = any(s == "outside" for s in states)
    partly = not outside and any(s == "partly_outside" for s in states)
    if outside:
        relation = "outside"
    elif aligned is not None:
        relation = "along_axis"
    elif len(cells) <= 1 and all(s in ("between", "on") for s in states):
        relation = "in_bay"
    else:
        relation = "across_bays"
    return Assignment(
        "linear",
        relation,
        ranges,
        states,
        aligned=aligned,
        bays=sorted(cells),
        diagonal=_is_diagonal(system, points),
        outside=outside,
        partly_outside=partly,
        endpoints=[[p.to_dict() for p in per_vertex[0]], [p.to_dict() for p in per_vertex[-1]]],
        vertices=[[p.to_dict() for p in v] for v in per_vertex],
    )


# -- polygons ----------------------------------------------------------------
def _clip(subject: list[tuple[float, float]], quad: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Sutherland-Hodgman clip of a polygon against a convex quad."""
    def inside(p, a, b, orient):
        return orient * ((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) >= -1e-9

    def cross_point(p, q, a, b):
        x1, y1, x2, y2 = p[0], p[1], q[0], q[1]
        x3, y3, x4, y4 = a[0], a[1], b[0], b[1]
        den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        if abs(den) < 1e-12:
            return q
        t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))

    orient = 1.0 if _area(quad) >= 0 else -1.0
    output = subject
    for i in range(len(quad)):
        a, b = quad[i], quad[(i + 1) % len(quad)]
        current, output = output, []
        if not current:
            break
        prev = current[-1]
        for point in current:
            if inside(point, a, b, orient):
                if not inside(prev, a, b, orient):
                    output.append(cross_point(prev, point, a, b))
                output.append(point)
            elif inside(prev, a, b, orient):
                output.append(cross_point(prev, point, a, b))
            prev = point
    return output


def _area(poly: list[tuple[float, float]]) -> float:
    return 0.5 * sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1] for i in range(len(poly)))


def _line_cross(p: AxisLine, q: AxisLine) -> tuple[float, float] | None:
    d1 = (p.x1 - p.x0, p.y1 - p.y0)
    d2 = (q.x1 - q.x0, q.y1 - q.y0)
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-12:
        return None
    t = ((q.x0 - p.x0) * d2[1] - (q.y0 - p.y0) * d2[0]) / den
    return (p.x0 + t * d1[0], p.y0 + t * d1[1])


def cell_quad(system: SystemGeometry, a: int, b: int) -> list[tuple[float, float]] | None:
    fa, fb = system.families
    corners = [
        _line_cross(fa.axes[a], fb.axes[b]),
        _line_cross(fa.axes[a + 1], fb.axes[b]),
        _line_cross(fa.axes[a + 1], fb.axes[b + 1]),
        _line_cross(fa.axes[a], fb.axes[b + 1]),
    ]
    if any(c is None for c in corners):
        return None
    return corners  # type: ignore[return-value]


def assign_polygon(system: SystemGeometry, points: list[tuple[float, float]], diagonal: float) -> Assignment:
    tol, align_tol = system.tolerances(diagonal)
    if len(points) >= 2 and points[0] == points[-1]:
        points = points[:-1]
    per_vertex = [[locate(f, x, y, tol) for f in system.families] for x, y in points]
    ranges, states = [], []
    for fi in range(len(system.families)):
        column = [v[fi] for v in per_vertex]
        ranges.append(_range(column))
        states.append(_state(column))
    bays: list[tuple[int, int]] = []
    if len(system.families) == 2:
        na, nb = len(system.families[0].axes), len(system.families[1].axes)
        poly_area = abs(_area(points)) or 1.0
        for a in range(max(0, ranges[0][0] - 1), min(na - 1, ranges[0][1] + 1)):
            for b in range(max(0, ranges[1][0] - 1), min(nb - 1, ranges[1][1] + 1)):
                quad = cell_quad(system, a, b)
                if quad is None:
                    continue
                piece = _clip(points, quad)
                if len(piece) >= 3:
                    share = abs(_area(piece))
                    if share >= 0.005 * min(poly_area, abs(_area(quad)) or 1.0):
                        bays.append((a, b))
    boundary = []
    closed = points + points[:1]
    for p, q in zip(closed, closed[1:]):
        hit = _aligned_axis(system, [p, q], align_tol)
        if hit is not None and hit not in boundary:
            boundary.append(hit)
    outside = any(s == "outside" for s in states)
    return Assignment(
        "polygon",
        "outside" if outside else "covers_bays",
        ranges,
        states,
        bays=sorted(bays),
        boundary_axes=boundary,
        diagonal=_is_diagonal(system, closed),
        outside=outside,
        partly_outside=not outside and any(s == "partly_outside" for s in states),
        vertices=[[p.to_dict() for p in v] for v in per_vertex],
    )


# -- display -------------------------------------------------------------------
def family_token(labels: list[str], lo: int, hi: int, state: str, generated: bool) -> str:
    sep = " to " if generated else "-"
    if lo == hi:
        token = labels[lo]
        if state == "outside":
            return f"beyond {token}" if lo else f"before {token}"
        return token
    return f"{labels[lo]}{sep}{labels[hi]}"


def describe(assignment: Assignment, labels: list[list[str]], generated: bool) -> str:
    """Human-readable grid text, e.g. ``Grid B-C/2-3`` or ``Axis B between 2 and 5``."""
    prefix = "" if generated else "Grid "
    if assignment.aligned is not None and len(labels) == 2:
        fi, k = assignment.aligned
        other = 1 - fi
        lo, hi = assignment.ranges[other]
        axis = labels[fi][k]
        if lo == hi:
            text = f"Axis {axis} at {labels[other][lo]}"
        else:
            text = f"Axis {axis} between {labels[other][lo]} and {labels[other][hi]}"
    else:
        tokens = [
            family_token(labels[fi], lo, hi, assignment.states[fi], generated)
            for fi, (lo, hi) in enumerate(assignment.ranges)
        ]
        text = prefix + "/".join(tokens)
    notes = []
    if assignment.outside:
        notes.append("outside grid")
    elif assignment.partly_outside:
        notes.append("partly outside grid")
    if assignment.diagonal:
        notes.append("diagonal")
    if notes:
        text += f" ({', '.join(notes)})"
    return text
