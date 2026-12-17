"""Room boundary quantities in metres (floor area, perimeter, skirting).

Boundaries are rings of ``(x_m, y_m)`` Decimal pairs describing the *verified
internal* outline. Centreline topology polygons are previews and must be
offset to internal faces (see :func:`offset_inward`) with confirmed wall
thicknesses and a confirmed calibration before they become boundaries.

Area uses the shoelace formula in Decimal. Perimeter uses Decimal square
roots (exact for axis-aligned edges).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal, getcontext

from shapely.geometry import Polygon

getcontext().prec = 34

HOLE_KINDS = ("courtyard", "void", "column", "obstruction", "excluded")
# Hole kinds whose edges are wall faces that normally take skirting unless the
# user says otherwise; voids and excluded areas default to no skirting.
DEFAULT_HOLE_SKIRTING = {"courtyard": True, "column": True, "obstruction": False, "void": False, "excluded": False}


class RoomGeometryError(ValueError):
    pass


def _dec(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(repr(value))
    return Decimal(str(value))


def parse_ring(raw, field_name: str = "boundary") -> list[tuple[Decimal, Decimal]]:
    if not isinstance(raw, (list, tuple)) or len(raw) < 3:
        raise RoomGeometryError(f"{field_name} needs at least three [x, y] points in metres.")
    ring = []
    for point in raw:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise RoomGeometryError(f"Each {field_name} point must be [x, y].")
        try:
            x, y = _dec(point[0]), _dec(point[1])
        except Exception:
            raise RoomGeometryError(f"{field_name} coordinates must be numbers.")
        if not (x.is_finite() and y.is_finite()):
            raise RoomGeometryError(f"{field_name} coordinates must be finite.")
        ring.append((x, y))
    if ring[0] == ring[-1]:
        ring = ring[:-1]
    if len(ring) < 3:
        raise RoomGeometryError(f"{field_name} needs at least three distinct points.")
    return ring


def signed_area(ring) -> Decimal:
    total = Decimal("0")
    for i in range(len(ring)):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % len(ring)]
        total += x1 * y2 - x2 * y1
    return total / 2


def area(ring) -> Decimal:
    return abs(signed_area(ring))


def edge_lengths(ring) -> list[Decimal]:
    lengths = []
    for i in range(len(ring)):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % len(ring)]
        lengths.append(((x2 - x1) ** 2 + (y2 - y1) ** 2).sqrt())
    return lengths


def perimeter(ring) -> Decimal:
    return sum(edge_lengths(ring), Decimal("0"))


def _shape(ring) -> Polygon:
    return Polygon([(float(x), float(y)) for x, y in ring])


def rectangle(length, width) -> list[tuple[Decimal, Decimal]]:
    length, width = _dec(length), _dec(width)
    if length <= 0 or width <= 0:
        raise RoomGeometryError("Room length and width must be greater than zero.")
    zero = Decimal("0")
    return [(zero, zero), (length, zero), (length, width), (zero, width)]


@dataclass
class Hole:
    ring: list
    kind: str = "excluded"
    skirting: bool | None = None
    label: str = ""

    @property
    def takes_skirting(self) -> bool:
        return DEFAULT_HOLE_SKIRTING.get(self.kind, False) if self.skirting is None else bool(self.skirting)


@dataclass
class RoomQuantities:
    gross_floor_area: Decimal
    holes_area: Decimal
    net_floor_area: Decimal
    outer_perimeter: Decimal
    hole_skirting_perimeter: Decimal
    skirting_gross: Decimal
    skirting_interruptions: Decimal
    skirting_net: Decimal
    warnings: list[str] = field(default_factory=list)


def validate_room(outer, holes: list[Hole]) -> list[str]:
    warnings = []
    shell = _shape(outer)
    if not shell.is_valid or shell.area <= 0:
        raise RoomGeometryError("The room boundary is not a simple polygon with a positive area.")
    shapes = []
    for hole in holes:
        if hole.kind not in HOLE_KINDS:
            raise RoomGeometryError(f"Unknown hole kind {hole.kind!r}.")
        shape = _shape(hole.ring)
        if not shape.is_valid or shape.area <= 0:
            raise RoomGeometryError("A hole is not a simple polygon with a positive area.")
        if not shell.buffer(1e-9).contains(shape):
            raise RoomGeometryError("A hole must lie inside the room boundary.")
        for other in shapes:
            if shape.intersection(other).area > 1e-9:
                raise RoomGeometryError("Holes must not overlap each other.")
        shapes.append(shape)
    return warnings


def quantities(outer, holes: list[Hole], interruptions: list[Decimal]) -> RoomQuantities:
    warnings = validate_room(outer, holes)
    gross = area(outer)
    holes_area = sum((area(h.ring) for h in holes), Decimal("0"))
    outer_perimeter = perimeter(outer)
    hole_perimeter = sum((perimeter(h.ring) for h in holes if h.takes_skirting), Decimal("0"))
    skirting_gross = outer_perimeter + hole_perimeter
    interrupted = sum((_dec(v) for v in interruptions), Decimal("0"))
    if interrupted < 0:
        raise RoomGeometryError("Skirting interruptions must not be negative.")
    if interrupted > skirting_gross:
        raise RoomGeometryError("Skirting interruptions exceed the skirting perimeter.")
    return RoomQuantities(
        gross_floor_area=gross,
        holes_area=holes_area,
        net_floor_area=gross - holes_area,
        outer_perimeter=outer_perimeter,
        hole_skirting_perimeter=hole_perimeter,
        skirting_gross=skirting_gross,
        skirting_interruptions=interrupted,
        skirting_net=skirting_gross - interrupted,
        warnings=warnings,
    )


def offset_inward(ring_pt, offsets_pt: list[float]) -> list[tuple[float, float]]:
    """Offset each edge of a closed ring inward by its own distance.

    ``offsets_pt[i]`` applies to the edge ``ring[i] -> ring[i+1]``. Adjacent
    offset lines are intersected; parallel neighbours fall back to the shifted
    vertex. Raises when the result is degenerate (offsets too large).
    """
    pts = [(float(x), float(y)) for x, y in ring_pt]
    if len(pts) >= 2 and pts[0] == pts[-1]:
        pts = pts[:-1]
    n = len(pts)
    if n < 3 or len(offsets_pt) != n:
        raise RoomGeometryError("Offsetting needs one offset per edge of a closed ring.")
    orientation = 1.0 if float(signed_area([(Decimal(repr(x)), Decimal(repr(y))) for x, y in pts])) > 0 else -1.0
    lines = []
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length <= 1e-12:
            raise RoomGeometryError("The ring has a zero-length edge.")
        # Inward normal: left of travel for counter-clockwise rings.
        nx, ny = (-dy / length) * orientation, (dx / length) * orientation
        d = float(offsets_pt[i])
        lines.append(((a[0] + nx * d, a[1] + ny * d), (b[0] + nx * d, b[1] + ny * d)))
    result = []
    for i in range(n):
        (p1, p2), (q1, q2) = lines[i - 1], lines[i]
        r = (p2[0] - p1[0], p2[1] - p1[1])
        s = (q2[0] - q1[0], q2[1] - q1[1])
        denom = r[0] * s[1] - r[1] * s[0]
        if abs(denom) < 1e-12:
            result.append(q1)
            continue
        t = ((q1[0] - p1[0]) * s[1] - (q1[1] - p1[1]) * s[0]) / denom
        result.append((p1[0] + t * r[0], p1[1] + t * r[1]))
    shape = Polygon(result)
    original = Polygon(pts)
    if not shape.is_valid or shape.area <= 0 or not original.buffer(1e-6).contains(shape):
        raise RoomGeometryError("The inward offset is degenerate; check the wall thicknesses and calibration.")
    return result
