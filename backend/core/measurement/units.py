"""Typed quantities, units and explicit conversions (Decimal only).

A :class:`Quantity` couples a Decimal value with one of the supported units.
Conversions are explicit and exact (powers of ten); nothing is rounded here.
Adding or comparing quantities of different dimensions raises
:class:`UnitError`; multiplying two lengths gives an area and a length by an
area gives a volume. A count multiplies any quantity without changing its
dimension (``2 No. x 1.89 m2 = 3.78 m2``).
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


class UnitError(ValueError):
    """Incompatible or unknown units."""


class QuantityType:
    COUNT = "count"
    LENGTH = "length"
    AREA = "area"
    VOLUME = "volume"
    ALL = ("count", "length", "area", "volume")


# Power of the length dimension for each quantity type (count is dimensionless).
_POWER = {QuantityType.COUNT: 0, QuantityType.LENGTH: 1, QuantityType.AREA: 2, QuantityType.VOLUME: 3}
_TYPE_FOR_POWER = {value: key for key, value in _POWER.items()}

# Unit -> (quantity type, factor to the base unit of that type).
# Base units: No., m, m2, m3.
UNITS: dict[str, tuple[str, Decimal]] = {
    "No.": (QuantityType.COUNT, Decimal("1")),
    "mm": (QuantityType.LENGTH, Decimal("0.001")),
    "m": (QuantityType.LENGTH, Decimal("1")),
    "mm2": (QuantityType.AREA, Decimal("0.000001")),
    "m2": (QuantityType.AREA, Decimal("1")),
    "m3": (QuantityType.VOLUME, Decimal("1")),
}

BASE_UNIT = {
    QuantityType.COUNT: "No.",
    QuantityType.LENGTH: "m",
    QuantityType.AREA: "m2",
    QuantityType.VOLUME: "m3",
}

DISPLAY = {"No.": "No.", "mm": "mm", "m": "m", "mm2": "mm²", "m2": "m²", "m3": "m³"}

_ALIASES = {
    "no": "No.",
    "no.": "No.",
    "nr": "No.",
    "nr.": "No.",
    "number": "No.",
    "item": "No.",
    "mm": "mm",
    "m": "m",
    "lm": "m",
    "mm2": "mm2",
    "mm²": "mm2",
    "sq mm": "mm2",
    "m2": "m2",
    "m²": "m2",
    "sq m": "m2",
    "sqm": "m2",
    "m3": "m3",
    "m³": "m3",
    "cu m": "m3",
}


def normalise_unit(unit: str) -> str:
    """Return the canonical unit code or raise :class:`UnitError`."""
    if not isinstance(unit, str):
        raise UnitError("A unit must be text.")
    key = unit.strip()
    if key in UNITS:
        return key
    alias = _ALIASES.get(key.lower())
    if alias is None:
        raise UnitError(f"Unknown unit {unit!r}. Supported: No., mm, m, mm2, m2, m3.")
    return alias


def quantity_type_of(unit: str) -> str:
    return UNITS[normalise_unit(unit)][0]


def display_unit(unit: str) -> str:
    try:
        return DISPLAY[normalise_unit(unit)]
    except UnitError:
        return unit


def to_decimal(value, field: str = "value") -> Decimal:
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, bool) or value is None:
        raise UnitError(f"{field} must be a number.")
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        # Floats are converted through their shortest repr, never binary.
        number = Decimal(repr(value))
    elif isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            raise UnitError(f"{field} must be a number.")
        try:
            number = Decimal(text)
        except (InvalidOperation, ValueError):
            raise UnitError(f"{field} must be a number.")
    else:
        raise UnitError(f"{field} must be a number.")
    if not number.is_finite():
        raise UnitError(f"{field} must be finite.")
    return number


def convert(value: Decimal, from_unit: str, to_unit: str) -> Decimal:
    """Exact conversion between units of the same quantity type."""
    source = normalise_unit(from_unit)
    target = normalise_unit(to_unit)
    s_type, s_factor = UNITS[source]
    t_type, t_factor = UNITS[target]
    if s_type != t_type:
        raise UnitError(f"Cannot convert {DISPLAY[source]} ({s_type}) to {DISPLAY[target]} ({t_type}).")
    if source == target:
        return value
    return (value * s_factor) / t_factor


@dataclass(frozen=True)
class Quantity:
    value: Decimal
    unit: str

    def __post_init__(self):
        object.__setattr__(self, "unit", normalise_unit(self.unit))
        object.__setattr__(self, "value", to_decimal(self.value))

    @property
    def quantity_type(self) -> str:
        return UNITS[self.unit][0]

    @property
    def power(self) -> int:
        return _POWER[self.quantity_type]

    def to(self, unit: str) -> "Quantity":
        return Quantity(convert(self.value, self.unit, unit), unit)

    def base(self) -> "Quantity":
        return self.to(BASE_UNIT[self.quantity_type])

    def _same_type(self, other: "Quantity", op: str) -> None:
        if not isinstance(other, Quantity):
            raise UnitError(f"Cannot {op} a quantity and a plain number.")
        if other.quantity_type != self.quantity_type:
            raise UnitError(
                f"Incompatible units: cannot {op} {DISPLAY[self.unit]} ({self.quantity_type}) "
                f"and {DISPLAY[other.unit]} ({other.quantity_type})."
            )

    def __add__(self, other: "Quantity") -> "Quantity":
        self._same_type(other, "add")
        return Quantity(self.base().value + other.base().value, BASE_UNIT[self.quantity_type])

    def __sub__(self, other: "Quantity") -> "Quantity":
        self._same_type(other, "subtract")
        return Quantity(self.base().value - other.base().value, BASE_UNIT[self.quantity_type])

    def __mul__(self, other) -> "Quantity":
        if isinstance(other, Quantity):
            power = self.power + other.power
            if power not in _TYPE_FOR_POWER:
                raise UnitError(
                    f"Incompatible units: {DISPLAY[self.unit]} x {DISPLAY[other.unit]} has no supported unit."
                )
            qtype = _TYPE_FOR_POWER[power]
            return Quantity(self.base().value * other.base().value, BASE_UNIT[qtype])
        raise UnitError("Multiply quantities by quantities; use a count (No.) for multipliers.")

    def compare(self, other: "Quantity") -> int:
        self._same_type(other, "compare")
        a, b = self.base().value, other.base().value
        return (a > b) - (a < b)

    def is_negative(self) -> bool:
        return self.value < 0

    def as_dict(self) -> dict:
        return {"value": format_decimal(self.value), "unit": self.unit, "display_unit": DISPLAY[self.unit]}


def format_decimal(value: Decimal | None) -> str | None:
    """Plain string without exponent and without trailing zeros beyond the value."""
    if value is None:
        return None
    if value == value.to_integral_value():
        return f"{value.quantize(Decimal('1')):f}"
    text = f"{value.normalize():f}"
    return text
