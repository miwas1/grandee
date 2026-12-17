"""Restricted formula expressions: a JSON operation tree, never ``eval``.

Two ways to build an expression:

* a JSON tree using only the whitelisted operations below;
* a short text formula such as ``length * height - door_area`` which is
  parsed with :mod:`ast` and converted to the same tree. Only names, numeric
  constants, ``+``, ``-``, ``*`` and parentheses are accepted. Calls,
  attributes, subscripts, comparisons, division, powers, lambdas and every
  other node are refused, so user text can never execute code.

Operations::

    {"op": "input", "name": "length"}
    {"op": "const", "value": "2", "unit": "No."}
    {"op": "add" | "mul", "args": [node, node, ...]}
    {"op": "sub", "args": [node, node]}

Evaluation applies unit algebra from :mod:`core.measurement.units`; adding a
length to an area raises :class:`ExpressionError`. A missing input makes the
whole result pending (``None``) and lists every missing name; it never
becomes zero.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from decimal import Decimal

from core.measurement.units import Quantity, UnitError, normalise_unit, to_decimal

MAX_NODES = 200
MAX_DEPTH = 24
ALLOWED_OPS = ("input", "const", "add", "sub", "mul")
NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789_")


class ExpressionError(ValueError):
    pass


def _check_name(name) -> str:
    if not isinstance(name, str) or not name or len(name) > 60:
        raise ExpressionError("Input names must be 1-60 characters.")
    if name[0].isdigit() or any(ch not in NAME_CHARS for ch in name):
        raise ExpressionError(f"Invalid input name {name!r}: use lower-case letters, digits and underscores.")
    return name


def validate(tree, *, _depth: int = 0, _count: list | None = None) -> dict:
    """Validate and return a normalised copy of an operation tree."""
    counter = _count if _count is not None else [0]
    counter[0] += 1
    if counter[0] > MAX_NODES:
        raise ExpressionError("The formula is too large.")
    if _depth > MAX_DEPTH:
        raise ExpressionError("The formula is nested too deeply.")
    if not isinstance(tree, dict):
        raise ExpressionError("Each formula node must be an object.")
    op = tree.get("op")
    if op not in ALLOWED_OPS:
        raise ExpressionError(f"Operation {op!r} is not allowed.")
    extra = set(tree) - {"op", "name", "value", "unit", "args"}
    if extra:
        raise ExpressionError(f"Unknown formula keys: {', '.join(sorted(extra))}.")
    if op == "input":
        return {"op": "input", "name": _check_name(tree.get("name"))}
    if op == "const":
        try:
            value = to_decimal(tree.get("value"), "constant")
            unit = normalise_unit(tree.get("unit") or "No.")
        except UnitError as exc:
            raise ExpressionError(str(exc))
        return {"op": "const", "value": str(value), "unit": unit}
    args = tree.get("args")
    if not isinstance(args, list) or len(args) < 2:
        raise ExpressionError(f"{op} needs at least two arguments.")
    if op == "sub" and len(args) != 2:
        raise ExpressionError("sub needs exactly two arguments.")
    return {"op": op, "args": [validate(arg, _depth=_depth + 1, _count=counter) for arg in args]}


_BINOPS = {ast.Add: "add", ast.Sub: "sub", ast.Mult: "mul"}


def parse_text(text: str) -> dict:
    """Parse a short arithmetic formula into a validated operation tree."""
    if not isinstance(text, str) or not text.strip():
        raise ExpressionError("The formula is empty.")
    if len(text) > 500:
        raise ExpressionError("The formula is too long.")
    try:
        node = ast.parse(text.strip(), mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"The formula is not valid: {exc.msg}.")

    def convert(item, depth=0):
        if depth > MAX_DEPTH:
            raise ExpressionError("The formula is nested too deeply.")
        if isinstance(item, ast.Expression):
            return convert(item.body, depth + 1)
        if isinstance(item, ast.BinOp) and type(item.op) in _BINOPS:
            op = _BINOPS[type(item.op)]
            left = convert(item.left, depth + 1)
            right = convert(item.right, depth + 1)
            # Flatten chains of the same associative operation.
            args = []
            for part in (left, right):
                if op in ("add", "mul") and part.get("op") == op:
                    args.extend(part["args"])
                else:
                    args.append(part)
            return {"op": op, "args": args}
        if isinstance(item, ast.Name):
            return {"op": "input", "name": item.id}
        if isinstance(item, ast.Constant) and isinstance(item.value, (int, float)) and not isinstance(item.value, bool):
            return {"op": "const", "value": str(item.value), "unit": "No."}
        raise ExpressionError(
            f"'{type(item).__name__}' is not allowed in a formula; use names, numbers, +, - and *."
        )

    return validate(convert(node))


def input_names(tree: dict) -> list[str]:
    names: list[str] = []

    def walk(node):
        if node["op"] == "input":
            if node["name"] not in names:
                names.append(node["name"])
        for arg in node.get("args", []):
            walk(arg)

    walk(tree)
    return names


@dataclass
class Evaluation:
    value: Quantity | None
    missing: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)


def evaluate(tree: dict, env: dict[str, Quantity | None]) -> Evaluation:
    """Evaluate a validated tree; unknown/missing inputs make it pending."""
    missing: list[str] = []
    steps: list[str] = []

    def walk(node):
        op = node["op"]
        if op == "input":
            name = node["name"]
            if name not in env:
                raise ExpressionError(f"The formula uses an undefined input {name!r}.")
            value = env[name]
            if value is None:
                if name not in missing:
                    missing.append(name)
                return None
            return value
        if op == "const":
            return Quantity(Decimal(node["value"]), node["unit"])
        values = [walk(arg) for arg in node["args"]]
        if any(v is None for v in values):
            return None
        try:
            result = values[0]
            for value in values[1:]:
                if op == "add":
                    result = result + value
                elif op == "sub":
                    result = result - value
                else:
                    result = _multiply(result, value)
        except UnitError as exc:
            raise ExpressionError(str(exc))
        steps.append(f"{op}({', '.join(_fmt(v) for v in values)}) = {_fmt(result)}")
        return result

    value = walk(tree)
    return Evaluation(value=None if missing else value, missing=missing, steps=steps)


def _multiply(a: Quantity, b: Quantity) -> Quantity:
    # A count is a plain multiplier: 2 No. x 1.89 m2 = 3.78 m2.
    if a.quantity_type == "count" and b.quantity_type != "count":
        return Quantity(a.value * b.value, b.unit)
    if b.quantity_type == "count" and a.quantity_type != "count":
        return Quantity(a.value * b.value, a.unit)
    if a.quantity_type == "count" and b.quantity_type == "count":
        return Quantity(a.value * b.value, "No.")
    return a * b


def _fmt(q: Quantity | None) -> str:
    if q is None:
        return "pending"
    return f"{q.value.normalize():f} {q.unit}"


def to_text(tree: dict) -> str:
    """Readable formula text for explanations."""
    op = tree["op"]
    if op == "input":
        return tree["name"]
    if op == "const":
        return tree["value"] if tree["unit"] == "No." else f"{tree['value']} {tree['unit']}"
    symbol = {"add": " + ", "sub": " - ", "mul": " × "}[op]
    parts = []
    for arg in tree["args"]:
        text = to_text(arg)
        if arg["op"] in ("add", "sub") and op == "mul":
            text = f"({text})"
        parts.append(text)
    return symbol.join(parts)
