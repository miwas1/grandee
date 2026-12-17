"""Configurable measurement profiles (project-defined rules only).

The default profile is a neutral *project* profile: it states the choices
Grandee needs (basis, unit, deduction eligibility and threshold, rounding,
included/excluded surfaces, description template, formula version) with
plain defaults that the project team must review. It encodes **no**
published standard and Grandee does not claim compliance with BESMM4 or any
other method of measurement.

Standards are plugged in through :data:`STANDARD_PROVIDERS`. The ``besmm4``
provider is an extension point only: it refuses to supply rules until the
product owner provides authorised, validated rules.
"""
from __future__ import annotations

import copy
from decimal import Decimal, InvalidOperation

from core.measurement.units import UnitError, normalise_unit

WORK_ITEMS = (
    "blockwork",
    "wall_volume",
    "internal_plaster",
    "external_render",
    "internal_paint",
    "external_paint",
    "floor_finish",
    "ceiling_finish",
    "skirting",
)

BASES = ("centreline", "internal_face", "external_face", "face", "boundary")

DEFAULT_RULES: dict[str, dict] = {
    "blockwork": {
        "basis": "centreline",
        "unit": "m2",
        "formula": "wall.gross_area@1",
        "deduct_openings": True,
        "deduction_threshold_m2": "0",
        "rounding": {"places": 2, "mode": "half_up"},
        "description_template": "{thickness_mm} mm {material} walling{spec_suffix}",
        "requires": ["material", "thickness"],
    },
    "wall_volume": {
        "basis": "centreline",
        "unit": "m3",
        "formula": "wall.gross_volume@1",
        "deduct_openings": True,
        "deduction_threshold_m2": "0",
        "rounding": {"places": 3, "mode": "half_up"},
        "description_template": "{thickness_mm} mm {material} walling (volume){spec_suffix}",
        "requires": ["material", "thickness"],
    },
    "internal_plaster": {
        "basis": "face",
        "faces": "internal",
        "unit": "m2",
        "formula": "wall.gross_area@1",
        "deduct_openings": True,
        "deduction_threshold_m2": "0",
        "include_reveals": False,
        "include_soffits": False,
        "rounding": {"places": 2, "mode": "half_up"},
        "description_template": "Internal plaster to wall faces{spec_suffix}",
        "requires": ["face_sides"],
    },
    "external_render": {
        "basis": "face",
        "faces": "external",
        "unit": "m2",
        "formula": "wall.gross_area@1",
        "deduct_openings": True,
        "deduction_threshold_m2": "0",
        "include_reveals": False,
        "include_soffits": False,
        "rounding": {"places": 2, "mode": "half_up"},
        "description_template": "External render to wall faces{spec_suffix}",
        "requires": ["face_sides"],
    },
    "internal_paint": {
        "basis": "face",
        "faces": "internal",
        "unit": "m2",
        "formula": "wall.gross_area@1",
        "deduct_openings": True,
        "deduction_threshold_m2": "0",
        "include_reveals": False,
        "include_soffits": False,
        "rounding": {"places": 2, "mode": "half_up"},
        "description_template": "Internal painting to wall faces{spec_suffix}",
        "requires": ["face_sides"],
    },
    "external_paint": {
        "basis": "face",
        "faces": "external",
        "unit": "m2",
        "formula": "wall.gross_area@1",
        "deduct_openings": True,
        "deduction_threshold_m2": "0",
        "include_reveals": False,
        "include_soffits": False,
        "rounding": {"places": 2, "mode": "half_up"},
        "description_template": "External painting to wall faces{spec_suffix}",
        "requires": ["face_sides"],
    },
    "floor_finish": {
        "basis": "boundary",
        "unit": "m2",
        "rounding": {"places": 2, "mode": "half_up"},
        "description_template": "Floor finish{spec_suffix}",
        "excluded_hole_kinds": ["courtyard", "void", "column", "obstruction", "excluded"],
    },
    "ceiling_finish": {
        "basis": "boundary",
        "unit": "m2",
        "rounding": {"places": 2, "mode": "half_up"},
        "description_template": "Ceiling finish{spec_suffix}",
        "requires": ["ceiling_confirmed"],
    },
    "skirting": {
        "basis": "boundary",
        "unit": "m",
        "deduct_door_openings": True,
        "deduct_windows": False,
        "rounding": {"places": 2, "mode": "half_up"},
        "description_template": "Skirting{spec_suffix}",
    },
}

ALLOWED_RULE_KEYS = {
    "basis", "faces", "unit", "formula", "deduct_openings", "deduction_threshold_m2",
    "include_reveals", "include_soffits", "include_jambs", "rounding", "description_template",
    "requires", "excluded_hole_kinds", "deduct_door_openings", "deduct_windows", "included_surfaces",
    "excluded_surfaces", "formula_version", "label",
}


class ProfileError(ValueError):
    pass


def default_rules() -> dict:
    return copy.deepcopy(DEFAULT_RULES)


def validate_rules(rules: dict) -> dict:
    """Validate a rules dict; unknown work items are user-defined finishes."""
    if not isinstance(rules, dict):
        raise ProfileError("Profile rules must be an object keyed by work item.")
    cleaned = {}
    for work_item, rule in rules.items():
        if not isinstance(work_item, str) or not work_item.strip() or len(work_item) > 60:
            raise ProfileError("Each work item needs a short name.")
        if not isinstance(rule, dict):
            raise ProfileError(f"Rules for {work_item} must be an object.")
        unknown = set(rule) - ALLOWED_RULE_KEYS
        if unknown:
            raise ProfileError(f"Unknown rule keys for {work_item}: {', '.join(sorted(unknown))}.")
        out = dict(rule)
        if "basis" in out and out["basis"] not in BASES:
            raise ProfileError(f"{work_item}: basis must be one of {', '.join(BASES)}.")
        if "faces" in out and out["faces"] not in ("internal", "external", "both", "a", "b"):
            raise ProfileError(f"{work_item}: faces must be internal, external, both, a or b.")
        if "unit" in out:
            try:
                out["unit"] = normalise_unit(out["unit"])
            except UnitError as exc:
                raise ProfileError(f"{work_item}: {exc}")
        if "deduction_threshold_m2" in out:
            try:
                threshold = Decimal(str(out["deduction_threshold_m2"]))
            except (InvalidOperation, ValueError):
                raise ProfileError(f"{work_item}: deduction threshold must be a number.")
            if not threshold.is_finite() or threshold < 0:
                raise ProfileError(f"{work_item}: deduction threshold must be zero or more.")
            out["deduction_threshold_m2"] = str(threshold)
        if "rounding" in out:
            rounding = out["rounding"]
            if not isinstance(rounding, dict):
                raise ProfileError(f"{work_item}: rounding must be an object.")
            places = rounding.get("places", 2)
            if not isinstance(places, int) or not 0 <= places <= 3:
                raise ProfileError(f"{work_item}: rounding places must be 0-3.")
            if rounding.get("mode", "half_up") not in ("half_up", "half_even", "up", "down"):
                raise ProfileError(f"{work_item}: unknown rounding mode.")
        if "description_template" in out:
            template = out["description_template"]
            if not isinstance(template, str) or len(template) > 300:
                raise ProfileError(f"{work_item}: description template must be text up to 300 characters.")
            try:
                template.format_map(_TemplateProbe())
            except (ValueError, IndexError, AttributeError, KeyError) as exc:
                raise ProfileError(f"{work_item}: invalid description template ({exc}).")
        for key in ("deduct_openings", "include_reveals", "include_soffits", "include_jambs", "deduct_door_openings", "deduct_windows"):
            if key in out and not isinstance(out[key], bool):
                raise ProfileError(f"{work_item}: {key} must be true or false.")
        cleaned[work_item.strip()] = out
    return cleaned


class _TemplateProbe(dict):
    """Allows only plain ``{name}`` fields from the known attribute list."""

    FIELDS = {"thickness_mm", "material", "spec_suffix", "floor", "wall_type", "work_item", "specification", "finish"}

    def __missing__(self, key):
        if key not in self.FIELDS:
            raise KeyError(f"unknown field {key!r}")
        return ""


def merged_rules(profile_rules: dict | None) -> dict:
    rules = default_rules()
    for work_item, rule in (profile_rules or {}).items():
        rules[work_item] = {**rules.get(work_item, {}), **rule}
    return rules


class StandardProvider:
    key = "project"
    label = "Project-defined rules"
    available = True

    def rules(self) -> dict:
        return default_rules()


class BESMM4Provider(StandardProvider):
    key = "besmm4"
    label = "BESMM4 (extension point — rules not provided)"
    available = False

    def rules(self) -> dict:
        raise ProfileError(
            "BESMM4 rules are not configured. Grandee does not ship or claim BESMM4 rules; "
            "authorised, validated rules must be supplied by the product owner."
        )


STANDARD_PROVIDERS = {"project": StandardProvider(), "besmm4": BESMM4Provider()}
