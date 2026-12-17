"""Day 5: dimensional constraint graph (pure functions).

A chain of dimensions is a set of intervals on one axis. An overall dimension
constrains the sum of the intervals it covers. This module

* checks chains for consistency (sum of segments vs overall);
* derives exactly one missing segment from a confirmed overall and confirmed
  components, only when scope, alignment, endpoints and coverage are proven;
* prevents circular derivations (a value may never depend on itself).

Rows are plain dicts: ``id``, ``value_mm`` (``None`` = unknown), ``status``,
``angle_deg``, ``span`` (``start_pt``/``end_pt`` in PDF points), optional
``derivation`` (``{"inputs": [ids]}``).
"""
from __future__ import annotations

import math
from decimal import Decimal

DEFAULT_ABS_TOL_MM = Decimal("5")
DEFAULT_REL_TOL = Decimal("0.005")  # 0.5 % of the overall
ALIGN_TOL_DEG = 1.0


class DerivationError(Exception):
    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


def _axis(row: dict) -> tuple[float, float]:
    rad = math.radians(float(row.get("angle_deg") or 0.0))
    return math.cos(rad), math.sin(rad)


def _interval(row: dict, ux: float, uy: float) -> tuple[float, float] | None:
    span = row.get("span") or {}
    a, b = span.get("start_pt"), span.get("end_pt")
    if not a or not b:
        return None
    s0 = a[0] * ux + a[1] * uy
    s1 = b[0] * ux + b[1] * uy
    return (min(s0, s1), max(s0, s1))


def _offset(row: dict, ux: float, uy: float) -> float | None:
    span = row.get("span") or {}
    a = span.get("start_pt")
    if not a:
        return None
    return -a[0] * uy + a[1] * ux


def _angle_diff(a: float, b: float) -> float:
    diff = abs((a - b) % 180.0)
    return min(diff, 180.0 - diff)


def tolerance_for(overall_mm: Decimal) -> Decimal:
    return max(DEFAULT_ABS_TOL_MM, abs(overall_mm) * DEFAULT_REL_TOL)


def dependency_closure(row_id: str, rows_by_id: dict[str, dict]) -> set[str]:
    """All ids that ``row_id`` transitively depends on through derivations."""
    seen: set[str] = set()
    stack = [row_id]
    while stack:
        current = stack.pop()
        row = rows_by_id.get(current) or {}
        for parent in (row.get("derivation") or {}).get("inputs", []) or []:
            parent = str(parent)
            if parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return seen


def would_create_cycle(target_id: str | None, input_ids: list[str], rows_by_id: dict[str, dict]) -> bool:
    if target_id is None:
        return False
    if target_id in input_ids:
        return True
    for input_id in input_ids:
        if target_id in dependency_closure(input_id, rows_by_id):
            return True
    return False


def chain_check(overall: dict, segments: list[dict]) -> dict:
    """Compare an overall dimension with the segments it covers."""
    total = Decimal("0")
    unknown = []
    for segment in segments:
        if segment.get("value_mm") in (None, ""):
            unknown.append(str(segment.get("id")))
        else:
            total += Decimal(str(segment["value_mm"]))
    overall_value = overall.get("value_mm")
    if overall_value in (None, ""):
        return {"status": "overall_unknown", "sum_mm": str(total), "unknown_segments": unknown}
    overall_mm = Decimal(str(overall_value))
    if unknown:
        remaining = overall_mm - total
        return {
            "status": "incomplete",
            "sum_mm": str(total),
            "overall_mm": str(overall_mm),
            "unknown_segments": unknown,
            "remaining_mm": str(remaining),
        }
    difference = total - overall_mm
    tol = tolerance_for(overall_mm)
    return {
        "status": "consistent" if abs(difference) <= tol else "inconsistent",
        "sum_mm": str(total),
        "overall_mm": str(overall_mm),
        "difference_mm": str(difference),
        "tolerance_mm": str(tol),
        "unknown_segments": [],
    }


def derive_missing_segment(
    overall: dict,
    components: list[dict],
    *,
    target: dict | None = None,
    rows_by_id: dict[str, dict] | None = None,
    endpoint_tol_pt: float = 1.5,
) -> dict:
    """Derive the single uncovered interval of ``overall`` from ``components``.

    Every precondition is checked and a :class:`DerivationError` explains the
    first one that fails. ``target`` is an existing unknown/missing dimension
    whose span is the gap (optional); its id participates in cycle checks.
    """
    rows_by_id = rows_by_id or {}
    if overall.get("status") != "confirmed":
        raise DerivationError("The overall dimension must be confirmed first.", "overall_not_confirmed")
    if overall.get("value_mm") in (None, ""):
        raise DerivationError("The overall dimension has no known value.", "overall_unknown")
    if not components:
        raise DerivationError("Select the confirmed component dimensions.", "no_components")
    for component in components:
        if component.get("status") != "confirmed":
            raise DerivationError(f"Component {component.get('text') or component.get('id')} is not confirmed.", "component_not_confirmed")
        if component.get("value_mm") in (None, ""):
            raise DerivationError(f"Component {component.get('text') or component.get('id')} has no known value.", "component_unknown")
    input_ids = [str(overall["id"])] + [str(c["id"]) for c in components]
    if len(set(input_ids)) != len(input_ids):
        raise DerivationError("A dimension is listed twice.", "duplicate_input")
    target_id = str(target["id"]) if target else None
    if would_create_cycle(target_id, input_ids, rows_by_id):
        raise DerivationError("This derivation would make a value depend on itself.", "circular_dependency")

    angle = float(overall.get("angle_deg") or 0.0)
    for component in components:
        if _angle_diff(float(component.get("angle_deg") or 0.0), angle) > ALIGN_TOL_DEG:
            raise DerivationError("Components are not aligned with the overall dimension.", "not_aligned")
    ux, uy = _axis(overall)
    overall_iv = _interval(overall, ux, uy)
    if overall_iv is None:
        raise DerivationError("The overall dimension has no measured endpoints.", "overall_no_endpoints")
    intervals = []
    offsets = []
    for component in components:
        iv = _interval(component, ux, uy)
        if iv is None:
            raise DerivationError("A component has no measured endpoints.", "component_no_endpoints")
        intervals.append((iv, component))
        offsets.append(_offset(component, ux, uy))
    if offsets and max(offsets) - min(offsets) > 1.0:
        raise DerivationError("Components are not on one dimension line (different scope).", "not_one_chain")
    intervals.sort(key=lambda row: row[0][0])
    tol = endpoint_tol_pt
    # Inside the overall.
    for (s0, s1), component in intervals:
        if s0 < overall_iv[0] - tol or s1 > overall_iv[1] + tol:
            raise DerivationError(f"Component {component.get('text')} extends beyond the overall dimension.", "outside_overall")
    # Contiguity: walk the boundaries, allowing exactly one gap.
    gaps = []
    cursor = overall_iv[0]
    for (s0, s1), component in intervals:
        if s0 < cursor - tol:
            raise DerivationError("Components overlap; coverage is ambiguous.", "overlapping_components")
        if s0 > cursor + tol:
            gaps.append((cursor, s0))
        cursor = max(cursor, s1)
    if cursor < overall_iv[1] - tol:
        gaps.append((cursor, overall_iv[1]))
    if not gaps:
        raise DerivationError("The components already cover the overall dimension; nothing is missing.", "no_gap")
    if len(gaps) > 1:
        raise DerivationError(f"{len(gaps)} uncovered intervals: exactly one missing segment can be derived.", "multiple_gaps")
    gap = gaps[0]
    if target is not None:
        target_iv = _interval(target, ux, uy)
        if target_iv is None or abs(target_iv[0] - gap[0]) > tol or abs(target_iv[1] - gap[1]) > tol:
            raise DerivationError("The selected missing dimension does not span the uncovered interval.", "target_mismatch")
    overall_mm = Decimal(str(overall["value_mm"]))
    used = sum((Decimal(str(c["value_mm"])) for c in components), Decimal("0"))
    remaining = overall_mm - used
    if remaining <= 0:
        raise DerivationError(
            f"Components sum to {used} mm, not less than the overall {overall_mm} mm: the chain is inconsistent.",
            "inconsistent_chain",
        )
    # Geometric plausibility: the gap's share of the overall span should match.
    overall_len = overall_iv[1] - overall_iv[0]
    gap_len = gap[1] - gap[0]
    geometric_mm = overall_mm * Decimal(str(gap_len / overall_len)) if overall_len > 0 else None
    flags = []
    if geometric_mm is not None and abs(geometric_mm - remaining) > max(tolerance_for(overall_mm), remaining * Decimal("0.05")):
        flags.append("gap_geometry_disagrees")
    def fmt(value: Decimal) -> str:
        return format(value.normalize(), "f")

    parts = " + ".join(fmt(Decimal(str(c["value_mm"]))) for c in components)
    return {
        "value_mm": remaining,
        "formula": f"{fmt(overall_mm)} − ({parts}) = {fmt(remaining)}",
        "inputs": input_ids,
        "gap_along_pt": [round(gap[0], 4), round(gap[1], 4)],
        "axis": [ux, uy],
        "offset_pt": _offset(overall, ux, uy),
        "geometric_check_mm": str(geometric_mm.quantize(Decimal("0.1"))) if geometric_mm is not None else None,
        "flags": flags,
    }


def gap_endpoints(derived: dict, components: list[dict], overall: dict) -> tuple[list[float], list[float]]:
    """PDF-point endpoints of the derived gap on the components' dimension line."""
    ux, uy = derived["axis"]
    offsets = [_offset(c, ux, uy) for c in components]
    offset = sum(offsets) / len(offsets) if offsets else derived.get("offset_pt") or 0.0
    a, b = derived["gap_along_pt"]
    # point = along * u + offset * n, with n = (-uy, ux)
    p0 = [a * ux - offset * uy, a * uy + offset * ux]
    p1 = [b * ux - offset * uy, b * uy + offset * ux]
    return p0, p1


def build_constraint_graph(rows: list[dict]) -> dict:
    """Chains (shared dimension lines) and the overall dimensions covering them."""
    chains: dict[str, list[dict]] = {}
    for row in rows:
        key = row.get("chain_key")
        if key:
            chains.setdefault(key, []).append(row)
    result = []
    for key, members in chains.items():
        members.sort(key=lambda r: (r.get("chain_index") is None, r.get("chain_index") or 0))
        overall = [r for r in rows if r.get("covers_chain") == key]
        entry = {
            "chain_key": key,
            "segments": [str(r["id"]) for r in members],
            "overall": [str(r["id"]) for r in overall],
            "checks": [],
        }
        for o in overall:
            entry["checks"].append({"overall_id": str(o["id"]), **chain_check(o, members)})
        result.append(entry)
    return {"chains": result}
