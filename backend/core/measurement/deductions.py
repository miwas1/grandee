"""Deduction rules: area, duplicates, limits and overlapping openings.

Pure functions. A deduction is identified inside one measurement by a scope
key such as ``opening:<occurrence>:face:a``; the same key twice in one
measurement is a duplicate and is refused. Approved deductions may never
exceed the gross quantity plus approved additions. Overlap detection works
on the wall elevation (position along the wall x sill/head height) when the
positions are known, otherwise on the plan span along the wall only.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


class DeductionError(ValueError):
    def __init__(self, message: str, code: str = "invalid_deduction"):
        super().__init__(message)
        self.code = code


def opening_scope_key(occurrence_id, face: str = "") -> str:
    key = f"opening:{occurrence_id}"
    return f"{key}:face:{face}" if face else key


def area(width: Decimal | None, height: Decimal | None, multiplier: int = 1) -> Decimal | None:
    if width is None or height is None:
        return None
    if width <= 0 or height <= 0:
        raise DeductionError("Opening width and height must be greater than zero.", "non_positive")
    if not isinstance(multiplier, int) or multiplier < 1:
        raise DeductionError("The multiplier must be a whole number of at least one.", "bad_multiplier")
    return width * height * multiplier


def assert_not_duplicate(existing_keys, scope_key: str) -> None:
    if scope_key in set(existing_keys):
        raise DeductionError(
            "This opening is already deducted in this measurement; a physical opening is deducted once per measurement scope.",
            "duplicate",
        )


def assert_within_gross(gross: Decimal | None, deductions: Decimal, additions: Decimal = Decimal("0")) -> None:
    if gross is None:
        return
    if deductions < 0 or additions < 0:
        raise DeductionError("Deductions and additions must not be negative.", "negative")
    if deductions > gross + additions:
        raise DeductionError(
            f"Approved deductions ({deductions.normalize():f}) would exceed the gross quantity "
            f"({gross.normalize():f}) plus approved additions ({additions.normalize():f}).",
            "exceeds_gross",
        )


@dataclass
class ElevationBox:
    key: str
    start: float  # position along the wall (any consistent unit)
    end: float
    bottom: float | None = None
    top: float | None = None


def overlapping(boxes: list[ElevationBox], tolerance: float = 1e-6) -> list[tuple[str, str]]:
    """Pairs of openings whose elevation boxes (or plan spans) overlap."""
    pairs = []
    ordered = sorted(boxes, key=lambda b: (min(b.start, b.end), b.key))
    for i, first in enumerate(ordered):
        a0, a1 = sorted((first.start, first.end))
        for second in ordered[i + 1:]:
            b0, b1 = sorted((second.start, second.end))
            if b0 >= a1 - tolerance:
                break
            along = min(a1, b1) - max(a0, b0)
            if along <= tolerance:
                continue
            if None not in (first.bottom, first.top, second.bottom, second.top):
                vertical = min(first.top, second.top) - max(first.bottom, second.bottom)
                if vertical <= tolerance:
                    continue
            pairs.append(tuple(sorted((first.key, second.key))))
    return pairs
