"""Versioned measurement formulas (validated functions over typed inputs).

Every calculation records the formula id and version that produced it, the
inputs with their units and the evaluation steps. Formulas are defined in
code as restricted operation trees (see :mod:`core.measurement.expressions`);
user-defined formulas use the same tree and the same evaluator.

Results keep full Decimal precision. Rounding happens only once, at the end,
under an explicit :class:`~core.measurement.rounding.RoundingPolicy`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from core.measurement import expressions
from core.measurement.units import BASE_UNIT, Quantity, UnitError, convert, format_decimal, normalise_unit


@dataclass(frozen=True)
class InputSpec:
    name: str
    quantity_type: str
    label: str


@dataclass(frozen=True)
class MeasurementFormula:
    id: str
    version: int
    quantity_type: str
    unit: str
    inputs: tuple[InputSpec, ...]
    expression: dict
    explanation: str

    @property
    def key(self) -> str:
        return f"{self.id}@{self.version}"


def _f(fid, version, qtype, unit, inputs, text, explanation):
    tree = expressions.parse_text(text)
    names = expressions.input_names(tree)
    specs = tuple(InputSpec(name, qtype_, label) for name, qtype_, label in inputs)
    declared = [spec.name for spec in specs]
    if sorted(names) != sorted(declared):
        raise AssertionError(f"Formula {fid} inputs {declared} do not match expression names {names}.")
    return MeasurementFormula(fid, version, qtype, unit, specs, tree, explanation)


FORMULAS: dict[str, MeasurementFormula] = {}


def register(formula: MeasurementFormula) -> MeasurementFormula:
    FORMULAS[formula.key] = formula
    FORMULAS.setdefault(formula.id, formula)
    return formula


register(_f(
    "wall.gross_area", 1, "area", "m2",
    [("length", "length", "Wall length on the chosen basis"), ("height", "length", "Confirmed wall height")],
    "length * height",
    "Gross wall area = applicable length × confirmed height.",
))
register(_f(
    "wall.gross_volume", 1, "volume", "m3",
    [
        ("length", "length", "Wall length on the chosen basis"),
        ("height", "length", "Confirmed wall height"),
        ("thickness", "length", "Confirmed wall thickness"),
    ],
    "length * height * thickness",
    "Gross wall volume = applicable length × confirmed height × confirmed thickness.",
))
register(_f(
    "opening.area", 1, "area", "m2",
    [("width", "length", "Verified opening width"), ("height", "length", "Verified opening height")],
    "width * height",
    "Opening area = verified width × verified height.",
))
register(_f(
    "wall.gross_area_adjusted", 1, "area", "m2",
    [
        ("length", "length", "Confirmed wall length"),
        ("junction_adjustment", "length", "Confirmed junction adjustment for the basis"),
        ("height", "length", "Confirmed wall height"),
    ],
    "(length + junction_adjustment) * height",
    "Gross wall area = (confirmed length + confirmed junction adjustment for the chosen basis) × confirmed height.",
))
register(_f(
    "wall.gross_volume_adjusted", 1, "volume", "m3",
    [
        ("length", "length", "Confirmed wall length"),
        ("junction_adjustment", "length", "Confirmed junction adjustment for the basis"),
        ("height", "length", "Confirmed wall height"),
        ("thickness", "length", "Confirmed wall thickness"),
    ],
    "(length + junction_adjustment) * height * thickness",
    "Gross wall volume = (confirmed length + junction adjustment) × confirmed height × confirmed thickness.",
))
register(_f(
    "room.polygon_area", 1, "area", "m2",
    [("outer_area", "area", "Area inside the verified internal boundary"), ("holes_area", "area", "Excluded holes, voids, columns and courtyards")],
    "outer_area - holes_area",
    "Floor area = area inside the verified internal boundary − excluded holes.",
))
register(_f(
    "room.perimeter", 1, "length", "m",
    [("outer_perimeter", "length", "Perimeter of the verified internal boundary"), ("hole_perimeter", "length", "Perimeter of holes that take skirting")],
    "outer_perimeter + hole_perimeter",
    "Skirting perimeter = internal boundary perimeter + perimeters of holes that take skirting.",
))
register(_f(
    "room.rectangle_area", 1, "area", "m2",
    [("length", "length", "Internal room length"), ("width", "length", "Internal room width")],
    "length * width",
    "Floor area = internal length × internal width.",
))


@dataclass
class MeasurementResult:
    formula_id: str
    formula_version: int
    quantity_type: str
    unit: str
    status: str  # "calculated" | "pending"
    gross: Decimal | None
    missing: list[str] = field(default_factory=list)
    inputs: dict = field(default_factory=dict)
    steps: list[str] = field(default_factory=list)
    explanation: str = ""

    def as_dict(self) -> dict:
        return {
            "formula_id": self.formula_id,
            "formula_version": self.formula_version,
            "quantity_type": self.quantity_type,
            "unit": self.unit,
            "status": self.status,
            "gross": format_decimal(self.gross),
            "missing": list(self.missing),
            "inputs": self.inputs,
            "steps": list(self.steps),
            "explanation": self.explanation,
        }


def get(formula_id: str, version: int | None = None) -> MeasurementFormula:
    key = f"{formula_id}@{version}" if version is not None else formula_id
    formula = FORMULAS.get(key)
    if formula is None:
        raise KeyError(f"Unknown formula {key}.")
    return formula


def evaluate_tree(
    *,
    formula_id: str,
    formula_version: int,
    tree: dict,
    unit: str,
    inputs: dict[str, Quantity | None],
    explanation: str = "",
) -> MeasurementResult:
    """Evaluate any validated tree, convert to ``unit`` and record the trace."""
    unit = normalise_unit(unit)
    evaluation = expressions.evaluate(tree, inputs)
    input_rows = {
        name: (value.as_dict() if value is not None else None) for name, value in inputs.items()
    }
    from core.measurement.units import UNITS

    qtype = UNITS[unit][0]
    if evaluation.value is None:
        return MeasurementResult(
            formula_id, formula_version, qtype, unit, "pending", None,
            missing=evaluation.missing, inputs=input_rows, steps=evaluation.steps, explanation=explanation,
        )
    value = evaluation.value
    if value.quantity_type != qtype:
        raise expressions.ExpressionError(
            f"The formula produces {value.quantity_type} ({value.unit}) but the measurement unit is {unit} ({qtype})."
        )
    try:
        gross = convert(value.value, value.unit, unit)
    except UnitError as exc:
        raise expressions.ExpressionError(str(exc))
    return MeasurementResult(
        formula_id, formula_version, qtype, unit, "calculated", gross,
        inputs=input_rows, steps=evaluation.steps, explanation=explanation,
    )


def evaluate(formula: MeasurementFormula, inputs: dict[str, Quantity | None], *, unit: str | None = None) -> MeasurementResult:
    for spec in formula.inputs:
        value = inputs.get(spec.name)
        if spec.name not in inputs:
            inputs = {**inputs, spec.name: None}
        elif value is not None and value.quantity_type != spec.quantity_type:
            raise expressions.ExpressionError(
                f"Input {spec.name} must be a {spec.quantity_type}, got {value.unit}."
            )
    return evaluate_tree(
        formula_id=formula.id,
        formula_version=formula.version,
        tree=formula.expression,
        unit=unit or formula.unit,
        inputs=inputs,
        explanation=formula.explanation,
    )


def sum_quantities(values: list[Quantity], unit: str) -> Decimal:
    """Exact sum in ``unit``; raises UnitError on mixed quantity types."""
    unit = normalise_unit(unit)
    total = Decimal("0")
    for value in values:
        total += convert(value.value, value.unit, unit)
    return total


__all__ = [
    "BASE_UNIT",
    "FORMULAS",
    "InputSpec",
    "MeasurementFormula",
    "MeasurementResult",
    "evaluate",
    "evaluate_tree",
    "get",
    "register",
    "sum_quantities",
]
