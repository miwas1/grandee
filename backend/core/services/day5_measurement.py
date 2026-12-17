"""Day 5 deduction fixture only. Not wired to live BOQ rows or approvals.

Confirmed wall 6.00 m x 3.00 m; deduct a 0.90 x 2.10 door and two 1.20 x 1.20
windows once per applicable face. Expected one face: 13.23 m²; a 1.00 m door
width gives 13.02 m²; missing height is pending, never zero.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

AREA = Decimal("0.01")


def _decimal(value):
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def compute_face_net_area(length_m, height_m, openings):
    """Return dict with status, gross, deductions and net area for one face.

    ``openings`` are explicit per-face deductions: ``{"kind": "door", "width_m":
    ..., "height_m": ...}`` or window entries. Missing wall or opening height
    yields ``status="pending"`` and ``net_area_m2=None`` (never 0).
    """
    length = _decimal(length_m)
    height = _decimal(height_m)
    if length is None or height is None:
        return {
            "status": "pending",
            "reason": "Missing confirmed wall dimension (height or length).",
            "gross_area_m2": None,
            "deduction_area_m2": None,
            "net_area_m2": None,
        }
    gross = (length * height).quantize(AREA, rounding=ROUND_HALF_UP)
    deduction_total = Decimal("0.00")
    deductions = []
    pending = []
    for opening in openings or []:
        width = _decimal(opening.get("width_m"))
        opening_height = _decimal(opening.get("height_m"))
        if width is None or opening_height is None:
            pending.append(opening)
            deductions.append(
                {
                    "kind": opening.get("kind", "opening"),
                    "width_m": str(width) if width is not None else None,
                    "height_m": str(opening_height) if opening_height is not None else None,
                    "area_m2": None,
                    "status": "pending",
                }
            )
            continue
        area = (width * opening_height).quantize(AREA, rounding=ROUND_HALF_UP)
        deduction_total += area
        deductions.append(
            {
                "kind": opening.get("kind", "opening"),
                "width_m": f"{width:.2f}",
                "height_m": f"{opening_height:.2f}",
                "area_m2": f"{area:.2f}",
                "status": "deducted",
            }
        )
    net = (gross - deduction_total).quantize(AREA, rounding=ROUND_HALF_UP)
    return {
        "status": "pending" if pending else "calculated",
        "reason": "An opening is missing a confirmed height/width." if pending else "",
        "gross_area_m2": f"{gross:.2f}",
        "deduction_area_m2": f"{deduction_total:.2f}",
        "net_area_m2": None if pending else f"{net:.2f}",
        "deductions": deductions,
    }
