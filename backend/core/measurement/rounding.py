"""Explicit rounding policies, applied once at the end of a calculation."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

MODES = {
    "half_up": ROUND_HALF_UP,
    "half_even": ROUND_HALF_EVEN,
    "up": ROUND_CEILING,
    "down": ROUND_FLOOR,
}

# Display/bill defaults per unit; calculations stay unrounded.
DEFAULT_PLACES = {"No.": 0, "mm": 0, "m": 2, "mm2": 0, "m2": 2, "m3": 3}


@dataclass(frozen=True)
class RoundingPolicy:
    places: int = 2
    mode: str = "half_up"
    stage: str = "final"  # rounding is applied to the final net value only

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f"Unknown rounding mode {self.mode!r}.")
        if not isinstance(self.places, int) or not 0 <= self.places <= 3:
            raise ValueError("Rounding places must be an integer from 0 to 3.")

    def apply(self, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        quantum = Decimal(1).scaleb(-self.places)
        return value.quantize(quantum, rounding=MODES[self.mode])

    def as_dict(self) -> dict:
        return {"places": self.places, "mode": self.mode, "stage": self.stage}

    @classmethod
    def from_dict(cls, data: dict | None, unit: str = "m2") -> "RoundingPolicy":
        data = data or {}
        return cls(
            places=int(data.get("places", DEFAULT_PLACES.get(unit, 2))),
            mode=str(data.get("mode", "half_up")),
            stage="final",
        )
