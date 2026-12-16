"""Grid systems, intersections and bays (pure geometry).

Used both by detection and after every manual edit, so it works on plain
:class:`AxisGeom` records in PDF points.

* Axes that cross each other (within a small tolerance) belong to the same
  system; separate floor plans on one sheet therefore form separate systems.
* Within a system, axes are split into direction families; family order
  follows perpendicular offset.
* Intersections are computed only where two axes from different families
  actually meet (no extrapolation beyond the tolerance).
* A bay exists only when all four corner intersections exist. Missing axes
  or corners are reported, never fabricated.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .labels import label_kind
from .primitives import angle_difference


@dataclass
class AxisGeom:
    key: str  # stable identifier (UUID string or detection index)
    x0: float
    y0: float
    x1: float
    y1: float
    label: str = ""

    @property
    def angle(self) -> float:
        return math.degrees(math.atan2(self.y1 - self.y0, self.x1 - self.x0)) % 180.0

    @property
    def length(self) -> float:
        return math.hypot(self.x1 - self.x0, self.y1 - self.y0)


@dataclass
class IntersectionGeom:
    a: str
    b: str
    x: float
    y: float
    label: str


@dataclass
class BayGeom:
    a_start: str
    a_end: str
    b_start: str
    b_end: str
    polygon: list[tuple[float, float]]
    label: str


@dataclass
class SystemLayout:
    families: list[list[str]] = field(default_factory=list)  # axis keys ordered by offset
    family_angles: list[float] = field(default_factory=list)
    intersections: list[IntersectionGeom] = field(default_factory=list)
    bays: list[BayGeom] = field(default_factory=list)
    missing_corners: int = 0
    duplicate_labels: list[str] = field(default_factory=list)


def intersect(a: AxisGeom, b: AxisGeom, tolerance: float) -> tuple[float, float] | None:
    """Intersection point of two finite axes, allowing ``tolerance`` overshoot."""
    dx1, dy1 = a.x1 - a.x0, a.y1 - a.y0
    dx2, dy2 = b.x1 - b.x0, b.y1 - b.y0
    denom = dx1 * dy2 - dy1 * dx2
    if abs(denom) < 1e-9:
        return None
    qx, qy = b.x0 - a.x0, b.y0 - a.y0
    t = (qx * dy2 - qy * dx2) / denom
    u = (qx * dy1 - qy * dx1) / denom
    la, lb = max(a.length, 1e-9), max(b.length, 1e-9)
    if -tolerance / la <= t <= 1 + tolerance / la and -tolerance / lb <= u <= 1 + tolerance / lb:
        return (a.x0 + t * dx1, a.y0 + t * dy1)
    return None


def group_systems(axes: list[AxisGeom], tolerance: float, min_cross_angle: float = 20.0) -> list[list[str]]:
    """Connected components of the 'crosses' relation."""
    parent = {axis.key: axis.key for axis in axes}

    def find(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for i, a in enumerate(axes):
        for b in axes[i + 1 :]:
            if angle_difference(a.angle, b.angle) < min_cross_angle:
                continue
            if intersect(a, b, tolerance) is not None:
                parent[find(a.key)] = find(b.key)
    groups: dict[str, list[str]] = {}
    for axis in axes:
        groups.setdefault(find(axis.key), []).append(axis.key)
    return sorted(groups.values(), key=lambda keys: -len(keys))


def _family_split(axes: list[AxisGeom], tolerance_deg: float = 10.0) -> list[list[AxisGeom]]:
    families: list[list[AxisGeom]] = []
    for axis in sorted(axes, key=lambda a: -a.length):
        for family in families:
            if angle_difference(family[0].angle, axis.angle) <= tolerance_deg:
                family.append(axis)
                break
        else:
            families.append([axis])
    return families


def _offset(axis: AxisGeom, angle: float) -> float:
    rad = math.radians(angle)
    mx, my = (axis.x0 + axis.x1) / 2, (axis.y0 + axis.y1) / 2
    return -math.sin(rad) * mx + math.cos(rad) * my


def _family_order(family: list[AxisGeom]) -> tuple[float, list[AxisGeom]]:
    doubled = sum(a.length * complex(math.cos(math.radians(2 * a.angle)), math.sin(math.radians(2 * a.angle))) for a in family)
    angle = (math.degrees(math.atan2(doubled.imag, doubled.real)) / 2) % 180.0
    ordered = sorted(family, key=lambda a: _offset(a, angle))
    # Read in drawing order: left-to-right / bottom-to-top as labels usually run.
    if len(ordered) >= 2:
        first, last = ordered[0], ordered[-1]
        fx, lx = (first.x0 + first.x1) / 2, (last.x0 + last.x1) / 2
        fy, ly = (first.y0 + first.y1) / 2, (last.y0 + last.y1) / 2
        if abs(lx - fx) >= abs(ly - fy):
            if lx < fx:
                ordered.reverse()
        elif ly < fy:
            ordered.reverse()
    return angle, ordered


def _kind(label: str) -> str:
    """Label kind, ignoring the REF- prefix of generated reference axes."""
    label = label or ""
    return label_kind(label[4:] if label.upper().startswith("REF-") else label)


def _pair_label(a: AxisGeom, b: AxisGeom) -> str:
    la, lb = a.label or "?", b.label or "?"
    # Letters first, then numbers: "B/3".
    if _kind(lb).startswith("alpha") and not _kind(la).startswith("alpha"):
        la, lb = lb, la
    return f"{la}/{lb}"


def layout(axes: list[AxisGeom], tolerance: float) -> SystemLayout:
    result = SystemLayout()
    if not axes:
        return result
    families = _family_split(axes)
    ordered_families = []
    for family in families:
        angle, ordered = _family_order(family)
        result.family_angles.append(round(angle, 3))
        ordered_families.append(ordered)
    # Letter family first for stable presentation.
    pairs = list(zip(result.family_angles, ordered_families))
    pairs.sort(key=lambda p: (0 if any(_kind(a.label).startswith("alpha") for a in p[1]) else 1, p[0]))
    result.family_angles = [p[0] for p in pairs]
    ordered_families = [p[1] for p in pairs]
    result.families = [[a.key for a in family] for family in ordered_families]

    labels = [a.label for a in axes if a.label]
    result.duplicate_labels = sorted({label for label in labels if labels.count(label) > 1})

    points: dict[tuple[str, str], tuple[float, float]] = {}
    for i, fam_a in enumerate(ordered_families):
        for fam_b in ordered_families[i + 1 :]:
            for a in fam_a:
                for b in fam_b:
                    point = intersect(a, b, tolerance)
                    if point is None:
                        continue
                    points[(a.key, b.key)] = point
                    result.intersections.append(
                        IntersectionGeom(a=a.key, b=b.key, x=point[0], y=point[1], label=_pair_label(a, b))
                    )
            for a0, a1 in zip(fam_a, fam_a[1:]):
                for b0, b1 in zip(fam_b, fam_b[1:]):
                    corners = [points.get((a0.key, b0.key)), points.get((a1.key, b0.key)),
                               points.get((a1.key, b1.key)), points.get((a0.key, b1.key))]
                    if any(c is None for c in corners):
                        result.missing_corners += 1
                        continue
                    la = f"{a0.label or '?'}-{a1.label or '?'}"
                    lb = f"{b0.label or '?'}-{b1.label or '?'}"
                    result.bays.append(
                        BayGeom(
                            a_start=a0.key,
                            a_end=a1.key,
                            b_start=b0.key,
                            b_end=b1.key,
                            polygon=[c for c in corners if c is not None],
                            label=f"{la}/{lb}",
                        )
                    )
    return result
