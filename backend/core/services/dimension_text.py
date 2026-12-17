"""Day 5: read printed architectural dimension text and say what it is.

This module only *reads* text. It never decides what a value measures; that
needs geometry (dimension lines, extension lines, ticks) and is done in
:mod:`core.services.dimension_extraction`. Keeping the two apart preserves the
difference between "this text says 3,600" and "this wall is 3,600 mm long".

Rules
-----
* An unknown or unreadable value is ``None``. Nothing here returns zero for a
  value it could not read.
* Unit interpretation follows the drawing convention (architectural metric
  drawings are dimensioned in millimetres unless a unit is printed). Decimal
  values such as ``3.6`` or ``3.600`` are read as metres; the latter is flagged
  because a dot thousands separator would give the same 3,600 mm.
* Look-alikes are classified, not guessed: grid labels, door/window marks,
  drawing numbers, room numbers, dates, scale ratios, levels, areas and
  quantity annotations are returned as ``non_dimension`` with a category.
* Small unlabelled integers (below ``SMALL_VALUE_MM``) are returned as
  dimensions that ``requires_geometry``: they are only accepted when a full
  dimension line with two boundaries supports them.

No Django imports: usable from tests, scripts and the evaluation harness.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation

PARSER_VERSION = "dimtext-1"

# Convention: unlabelled integers on metric architectural drawings are mm.
DEFAULT_CONVENTION = "mm"
SMALL_VALUE_MM = Decimal("100")
MAX_PLAUSIBLE_MM = Decimal("500000")  # 500 m: anything larger is not a plan dimension

UNIT_TO_MM = {"mm": Decimal("1"), "cm": Decimal("10"), "m": Decimal("1000")}

_NUM = r"\d+(?:[.,]\d+)*"
_UNIT = r"(?:mm|cm|m)(?![a-z0-9²])"

_RE_SCALE = re.compile(r"^(?:scale\s*[:=]?\s*)?1\s*[:/]\s*(\d{1,5})(?:\s*@\s*(a[0-4]|ansi\s*[a-e]|letter|tabloid))?$", re.I)
_RE_NTS = re.compile(r"^(?:n\.?t\.?s\.?|not\s+to\s+scale)$", re.I)
_RE_DATE = re.compile(
    r"^(?:\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|\d{4}[/.\-]\d{1,2}[/.\-]\d{1,2}|"
    r"\d{1,2}\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s*\d{2,4})$",
    re.I,
)
_RE_LEVEL = re.compile(
    r"^(?:(?:ffl|sfl|ssl|tos|tof|fl|el|lvl|level|rl|sl|cl|tol|bos)\.?\s*[:=]?\s*)?[+\-±]\s*\d+(?:[.,]\d+)?\s*(?:m)?$"
    r"|^(?:ffl|sfl|ssl|tos|tof|el|lvl|level|rl|sl|tol|bos)\.?\s*[:=]?\s*[+\-±]?\s*\d+(?:[.,]\d+)?\s*(?:m)?$",
    re.I,
)
_RE_AREA = re.compile(r"(?:m²|m2\b|m\^2|sq\.?\s*m\b|sqm\b|sq\.?\s*ft|ft²|ha\b)", re.I)
_RE_QTY = re.compile(r"^(?:\d+\s*(?:no\.?|nos\.?|nr|pcs|off)|[x×]\s*\d+|qty\.?\s*[:=]?\s*\d+|\d+\s*[x×])$", re.I)
_RE_CEILING = re.compile(
    r"^(?:c\.?\s*h\.?|clg\.?\s*h(?:t|eight)?\.?|ceiling\s*(?:height|ht)\.?|ch)\s*[:=]?\s*(" + _NUM + r")\s*(" + _UNIT + r")?$",
    re.I,
)
_RE_FLOOR_TO_FLOOR = re.compile(
    r"^(?:f\s*(?:to|-|–)\s*f|ffl\s*(?:to|-|–)\s*ffl|floor\s*to\s*floor|flr\s*-\s*flr)\s*[:=]?\s*(" + _NUM + r")\s*(" + _UNIT + r")?$",
    re.I,
)
_RE_HEIGHT = re.compile(r"^(?:h|ht|height)\s*[:=]\s*(" + _NUM + r")\s*(" + _UNIT + r")?$", re.I)
_RE_THICKNESS = re.compile(
    r"^(" + _NUM + r")\s*(" + _UNIT + r")?\s*(?:thk\.?|thick|wall|blk|block(?:work)?|blockwall)$"
    r"|^(?:wall|blk|block(?:work)?)\s*(" + _NUM + r")\s*(" + _UNIT + r")?(?:\s*(?:thk\.?|thick))?$",
    re.I,
)
_RE_PAIR = re.compile(
    r"^(" + _NUM + r")\s*(" + _UNIT + r")?\s*[x×*]\s*(" + _NUM + r")\s*(" + _UNIT + r")?(?:\s*(?:h|high|ht))?$",
    re.I,
)
_RE_OPENING_REF = re.compile(r"^(?:[dw]|dr|wd|win|wdw|door|window)\s*[-_.]?\s*\d{1,3}[a-z]?$", re.I)
_RE_GRID_LETTER = re.compile(r"^[a-z]{1,2}'?$", re.I)
_RE_DRAWING_NUMBER = re.compile(r"^(?:[a-z]{1,4}[-_ ]?\d{2,4}(?:[-_.]\d{1,3})?|dwg\.?\s*(?:no\.?)?\s*\S+)$", re.I)
_RE_ROOM_NUMBER = re.compile(r"^(?:rm|room|r|g|b|l\d|gf|ff|sf)\s*[-.]?\s*\d{1,3}(?:\.\d{1,2})?$", re.I)
_RE_REFERENCE_BRACKETS = re.compile(r"^\((.*)\)$")
_RE_APPROX = re.compile(r"^(?:~|c\.|approx\.?|circa)\s*", re.I)
_RE_CC = re.compile(r"\s*(?:c\s*/\s*c|ctrs?|centres?|centers?|o\.?c\.?)$", re.I)
_RE_UNKNOWN_MARKER = re.compile(r"^(?:eq\.?|equal|varies|vary|tbc|tba|tbd|v\.?i\.?f\.?|\?+)$", re.I)
_RE_IMPERIAL = re.compile(r"\d+\s*['’]\s*-?\s*\d*\s*(?:\d+/\d+)?\s*[\"”]?|\d+\s*[\"”]")

_RE_THOUSANDS = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_RE_INTEGER = re.compile(r"^\d+$")
_RE_DECIMAL_DOT = re.compile(r"^\d+\.\d+$")
_RE_DECIMAL_COMMA = re.compile(r"^\d+,\d{1,2}$")
_RE_WITH_UNIT = re.compile(r"^(" + _NUM + r")\s*(" + _UNIT + r")$", re.I)


@dataclass
class ParsedText:
    """What a piece of drawing text says, without deciding what it measures."""

    text: str
    kind: str  # dimension | dimension_pair | non_dimension | unknown_value | unparsed
    category: str = ""  # dimension, grid_label, opening_reference, ...
    raw_numbers: list[str] = field(default_factory=list)
    parsed_values: list[str] = field(default_factory=list)  # Decimal strings in original unit
    values_mm: list[str] = field(default_factory=list)  # Decimal strings, normalised
    unit: str | None = None  # mm | cm | m | None (unknown)
    unit_source: str = ""  # explicit | convention | decimal_implies_m | decimal_comma
    role_hint: str = ""  # wall_thickness | opening_size | ceiling_height | floor_to_floor_height | ...
    requires_geometry: bool = False
    flags: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    parser_version: str = PARSER_VERSION

    @property
    def is_dimension(self) -> bool:
        return self.kind in ("dimension", "dimension_pair")

    @property
    def value_mm(self) -> Decimal | None:
        return Decimal(self.values_mm[0]) if self.values_mm else None

    def as_dict(self) -> dict:
        return asdict(self)


def normalise_text(text: str) -> str:
    cleaned = (text or "").replace("\u00d7", "x").replace("\u2013", "-").replace("\u2212", "-")
    cleaned = cleaned.replace("\u00b2", "²").replace("\u2009", " ").replace("\u00a0", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned.strip(" ;")


def _decimal(value: str) -> Decimal | None:
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return number


def _interpret_number(raw: str, unit: str | None, convention: str) -> tuple[Decimal | None, Decimal | None, str | None, str, list[str]]:
    """Return (parsed value in original unit, value in mm, unit, unit_source, flags)."""
    flags: list[str] = []
    raw = raw.strip()
    if unit:
        unit = unit.lower()
        number_text = raw.replace(",", "") if _RE_THOUSANDS.match(raw) else raw.replace(",", ".")
        number = _decimal(number_text)
        if number is None:
            return None, None, unit, "explicit", ["unreadable_number"]
        return number, number * UNIT_TO_MM[unit], unit, "explicit", flags
    if _RE_THOUSANDS.match(raw):
        number = _decimal(raw.replace(",", ""))
        if number is None:
            return None, None, None, "", ["unreadable_number"]
        flags.append("thousands_separator")
        unit = convention
        return number, number * UNIT_TO_MM[unit], unit, "convention", flags
    if _RE_INTEGER.match(raw):
        number = _decimal(raw)
        if number is None:
            return None, None, None, "", ["unreadable_number"]
        unit = convention
        return number, number * UNIT_TO_MM[unit], unit, "convention", flags
    if _RE_DECIMAL_DOT.match(raw):
        number = _decimal(raw)
        if number is None:
            return None, None, None, "", ["unreadable_number"]
        decimals = len(raw.split(".", 1)[1])
        if convention == "mm" and number >= 1000:
            # e.g. 3600.5 on a mm drawing stays mm.
            return number, number, "mm", "convention", flags
        if decimals == 3:
            # 3.600 = 3.6 m, or 3,600 mm with a dot thousands separator: same length.
            flags.append("three_decimal_equivalent_readings")
        return number, number * UNIT_TO_MM["m"], "m", "decimal_implies_m", flags
    if _RE_DECIMAL_COMMA.match(raw):
        number = _decimal(raw.replace(",", "."))
        if number is None:
            return None, None, None, "", ["unreadable_number"]
        flags.append("decimal_comma")
        return number, number * UNIT_TO_MM["m"], "m", "decimal_comma", flags
    return None, None, None, "", ["unreadable_number"]


def _fmt(value: Decimal | None) -> str:
    if value is None:
        return ""
    normalised = value.normalize()
    text = format(normalised, "f")
    return text


def _single(text: str, raw: str, unit: str | None, convention: str, *, role_hint: str = "", category: str = "dimension") -> ParsedText:
    parsed, mm, unit_out, source, flags = _interpret_number(raw, unit, convention)
    if mm is None:
        return ParsedText(text=text, kind="unparsed", category="unreadable", raw_numbers=[raw], unit=unit_out, flags=flags, reasons=["The number could not be read."])
    result = ParsedText(
        text=text,
        kind="dimension",
        category=category,
        raw_numbers=[raw],
        parsed_values=[_fmt(parsed)],
        values_mm=[_fmt(mm)],
        unit=unit_out,
        unit_source=source,
        role_hint=role_hint,
        flags=flags,
    )
    return _plausibility(result, mm)


def _plausibility(result: ParsedText, mm: Decimal) -> ParsedText:
    if mm <= 0:
        return ParsedText(
            text=result.text,
            kind="non_dimension",
            category="zero_or_negative",
            raw_numbers=result.raw_numbers,
            flags=result.flags,
            reasons=["A zero or negative value is not a length."],
        )
    if mm > MAX_PLAUSIBLE_MM:
        return ParsedText(
            text=result.text,
            kind="non_dimension",
            category="implausible_value",
            raw_numbers=result.raw_numbers,
            flags=result.flags,
            reasons=[f"{_fmt(mm)} mm is larger than any plan dimension."],
        )
    if result.unit_source == "convention" and mm < SMALL_VALUE_MM:
        result.requires_geometry = True
        result.flags.append("small_unlabelled_number")
        result.reasons.append(
            "A small unlabelled number can be a grid label, room or quantity; it needs a supporting dimension line."
        )
    return result


def parse_dimension_text(text: str, *, convention: str = DEFAULT_CONVENTION) -> ParsedText:
    """Read one text item. ``convention`` is the drawing's default unit (mm or m)."""
    if convention not in UNIT_TO_MM:
        convention = DEFAULT_CONVENTION
    original = text or ""
    cleaned = normalise_text(original)
    if not cleaned:
        return ParsedText(text=original, kind="unparsed", category="empty", reasons=["No text."])

    flags: list[str] = []
    bracket = _RE_REFERENCE_BRACKETS.match(cleaned)
    if bracket:
        cleaned = bracket.group(1).strip()
        flags.append("reference_dimension_in_brackets")
    approx = _RE_APPROX.match(cleaned)
    if approx:
        cleaned = cleaned[approx.end():].strip()
        flags.append("approximate")
    if _RE_CC.search(cleaned):
        cleaned = _RE_CC.sub("", cleaned).strip()
        flags.append("centre_to_centre")

    def done(result: ParsedText) -> ParsedText:
        result.text = original
        result.flags = flags + [flag for flag in result.flags if flag not in flags]
        return result

    if _RE_NTS.match(cleaned):
        return done(ParsedText(text=original, kind="non_dimension", category="not_to_scale_note", reasons=["NTS note."]))
    if _RE_UNKNOWN_MARKER.match(cleaned):
        return done(
            ParsedText(
                text=original,
                kind="unknown_value",
                category="equal_or_unknown_marker",
                reasons=["Dimension marker without a value (EQ/VARIES/TBC); the value stays unknown."],
            )
        )
    scale = _RE_SCALE.match(cleaned)
    if scale:
        return done(
            ParsedText(
                text=original,
                kind="non_dimension",
                category="scale_ratio",
                raw_numbers=[scale.group(1)],
                reasons=[f"Scale ratio 1:{scale.group(1)}" + (f" at {scale.group(2).upper()}" if scale.group(2) else "")],
            )
        )
    if _RE_DATE.match(cleaned):
        return done(ParsedText(text=original, kind="non_dimension", category="date", reasons=["Date."]))
    if _RE_AREA.search(cleaned):
        return done(ParsedText(text=original, kind="non_dimension", category="area_annotation", reasons=["Area annotation."]))
    if _RE_LEVEL.match(cleaned):
        return done(ParsedText(text=original, kind="non_dimension", category="elevation_level", reasons=["Level / elevation annotation."]))
    if _RE_QTY.match(cleaned):
        return done(ParsedText(text=original, kind="non_dimension", category="quantity_annotation", reasons=["Quantity annotation."]))
    if _RE_IMPERIAL.search(cleaned) and ("'" in cleaned or "’" in cleaned or '"' in cleaned or "”" in cleaned):
        return done(
            ParsedText(
                text=original,
                kind="unparsed",
                category="imperial_unsupported",
                reasons=["Feet/inch dimensions are not interpreted; the value stays unknown."],
            )
        )

    match = _RE_CEILING.match(cleaned)
    if match:
        return done(_single(original, match.group(1), match.group(2), convention, role_hint="ceiling_height"))
    match = _RE_FLOOR_TO_FLOOR.match(cleaned)
    if match:
        return done(_single(original, match.group(1), match.group(2), convention, role_hint="floor_to_floor_height"))
    match = _RE_HEIGHT.match(cleaned)
    if match:
        return done(_single(original, match.group(1), match.group(2), convention, role_hint="height"))
    match = _RE_THICKNESS.match(cleaned)
    if match:
        raw = match.group(1) or match.group(3)
        unit = match.group(2) or match.group(4)
        result = _single(original, raw, unit or "mm", convention, role_hint="wall_thickness")
        if result.is_dimension and not unit:
            result.unit_source = "convention"
        return done(result)
    match = _RE_PAIR.match(cleaned)
    if match:
        raw_a, unit_a, raw_b, unit_b = match.groups()
        shared_unit = unit_a or unit_b
        a_parsed, a_mm, a_unit, a_source, a_flags = _interpret_number(raw_a, unit_a or shared_unit, convention)
        b_parsed, b_mm, b_unit, b_source, b_flags = _interpret_number(raw_b, unit_b or shared_unit, convention)
        if a_mm is None or b_mm is None:
            return done(ParsedText(text=original, kind="unparsed", category="unreadable", raw_numbers=[raw_a, raw_b], reasons=["A size pair could not be read."]))
        if a_unit != b_unit:
            flags.append("mixed_units_in_pair")
        result = ParsedText(
            text=original,
            kind="dimension_pair",
            category="dimension",
            raw_numbers=[raw_a, raw_b],
            parsed_values=[_fmt(a_parsed), _fmt(b_parsed)],
            values_mm=[_fmt(a_mm), _fmt(b_mm)],
            unit=a_unit if a_unit == b_unit else None,
            unit_source=a_source if a_source == b_source else "mixed",
            role_hint="opening_size",
            flags=a_flags + [flag for flag in b_flags if flag not in a_flags],
        )
        for mm in (a_mm, b_mm):
            if mm <= 0 or mm > MAX_PLAUSIBLE_MM:
                return done(
                    ParsedText(text=original, kind="non_dimension", category="implausible_value", raw_numbers=[raw_a, raw_b], reasons=["Implausible size pair."])
                )
        return done(result)

    if _RE_OPENING_REF.match(cleaned):
        return done(ParsedText(text=original, kind="non_dimension", category="opening_reference", reasons=["Door/window mark (a type, not a size)."]))
    if _RE_ROOM_NUMBER.match(cleaned) and re.search(r"[a-z]", cleaned, re.I):
        return done(ParsedText(text=original, kind="non_dimension", category="room_number", reasons=["Room number."]))
    if _RE_GRID_LETTER.match(cleaned):
        return done(ParsedText(text=original, kind="non_dimension", category="grid_label", reasons=["Letter label (grid or reference)."]))
    if _RE_DRAWING_NUMBER.match(cleaned) and re.search(r"[a-z]", cleaned, re.I):
        return done(ParsedText(text=original, kind="non_dimension", category="drawing_number", reasons=["Drawing or sheet number."]))

    match = _RE_WITH_UNIT.match(cleaned)
    if match:
        return done(_single(original, match.group(1), match.group(2), convention))
    compact = cleaned.replace(" ", "")
    if re.fullmatch(r"\d+(?:[.,]\d+)*", compact):
        return done(_single(original, compact, None, convention))
    if re.search(r"[a-z]", cleaned, re.I):
        return done(ParsedText(text=original, kind="non_dimension", category="text", reasons=["Words, not a dimension."]))
    return done(ParsedText(text=original, kind="unparsed", category="unreadable", reasons=["Not a recognised dimension format."]))


def parse_scale_ratio(text: str) -> dict | None:
    """Return ``{"denominator": int, "paper": "A1"|None}`` for ``1:100`` / ``1:50 @ A1``."""
    cleaned = normalise_text(text)
    match = _RE_SCALE.match(cleaned)
    if not match:
        return None
    denominator = int(match.group(1))
    if denominator <= 0:
        return None
    paper = match.group(2).upper().replace(" ", "") if match.group(2) else None
    return {"denominator": denominator, "paper": paper}
