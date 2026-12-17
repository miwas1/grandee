"""Day 5: AI-assisted interpretation of an ambiguous dimension (optional).

Reuses the Detector F Claude client (:class:`benchmarks.detectors.detector_f.ClaudeClient`):
server-owned API key/models/pricing, request cache, call and cost budget,
timeout and bounded concurrency. Requirements before any request:

* ``GRANDEE_ALLOW_CLAUDE_DIMENSIONS=1`` (default off) and an API key;
* the project's explicit AI consent (``Project.ai_enabled``).

The model receives a cropped image, the candidate text exactly as read and
the ids of nearby candidate geometry. It may suggest a classification, a unit,
an associated candidate id and conflicts. The response is validated:

* every number in ``value_text`` must already be present in the source text,
  otherwise the suggestion is rejected as fabricated;
* the candidate id must be one that was offered;
* the unit must agree with an explicitly printed unit.

Suggestions are stored on the evidence as ``ai_suggestion``; they never change
the value, never fill a missing dimension and need a reviewer to act on them.
The fast model is used first; the reasoning model only when the fast answer is
invalid or below the escalation confidence.
"""
from __future__ import annotations

import json
import os
import re

from django.conf import settings

from core.services import dimension_text

CLASSIFICATIONS = (
    "dimension",
    "chain_segment",
    "overall",
    "wall_thickness",
    "opening_size",
    "grid_spacing",
    "ceiling_height",
    "floor_to_floor_height",
    "grid_label",
    "opening_reference",
    "room_number",
    "drawing_number",
    "level",
    "area",
    "quantity",
    "not_a_dimension",
    "unsure",
)

PROMPT = """You are checking one annotation on an architectural drawing crop.
Candidate text, exactly as read from the PDF: {text!r}
Parser reading: kind={kind}, value_mm={value}, unit={unit} ({unit_source}).
Nearby candidate geometry ids (choose only from these, or null): {geometry}
Drawing unit convention: {convention}.

Return only JSON with keys:
  "is_dimension": true|false,
  "classification": one of {classes},
  "unit": "mm"|"cm"|"m"|null,
  "value_text": the exact substring of the candidate text that is the value, or null,
  "entity_candidate_id": one of the candidate geometry ids, or null,
  "conflicts": [short strings],
  "confidence": number 0..1,
  "notes": short string.
Never invent or calculate a number that is not printed in the candidate text.
If the value is missing or unreadable, use null and say so in notes."""


class AIUnavailable(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def ai_allowed() -> tuple[bool, str]:
    if not getattr(settings, "GRANDEE_ALLOW_CLAUDE_DIMENSIONS", False):
        return False, "AI dimension interpretation is disabled (GRANDEE_ALLOW_CLAUDE_DIMENSIONS=0)."
    key = getattr(settings, "GRANDEE_ANTHROPIC_API_KEY", "") or os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        return False, "No Anthropic API key is configured."
    return True, ""


def _digits(text: str) -> list[str]:
    return re.findall(r"\d+(?:[.,]\d+)*", text or "")


def validate_response(data, *, source_text: str, candidate_ids: list[str], parsed: dimension_text.ParsedText) -> dict:
    """Return ``{"valid": bool, "errors": [...], "suggestion": {...}}``."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return {"valid": False, "errors": ["response_not_object"], "suggestion": {}}
    suggestion = {
        "is_dimension": data.get("is_dimension"),
        "classification": data.get("classification"),
        "unit": data.get("unit"),
        "value_text": data.get("value_text"),
        "entity_candidate_id": data.get("entity_candidate_id"),
        "conflicts": data.get("conflicts") if isinstance(data.get("conflicts"), list) else [],
        "confidence": data.get("confidence"),
        "notes": str(data.get("notes") or "")[:300],
    }
    if not isinstance(suggestion["is_dimension"], bool):
        errors.append("is_dimension_not_boolean")
    if suggestion["classification"] not in CLASSIFICATIONS:
        errors.append("unknown_classification")
    if suggestion["unit"] not in (None, "mm", "cm", "m"):
        errors.append("unknown_unit")
    try:
        confidence = float(suggestion["confidence"])
        if not 0.0 <= confidence <= 1.0:
            raise ValueError
        suggestion["confidence"] = confidence
    except (TypeError, ValueError):
        errors.append("confidence_out_of_range")
        suggestion["confidence"] = 0.0
    value_text = suggestion["value_text"]
    if value_text is not None:
        if not isinstance(value_text, str):
            errors.append("value_text_not_string")
        else:
            normalised_source = dimension_text.normalise_text(source_text).replace(" ", "").lower()
            normalised_value = dimension_text.normalise_text(value_text).replace(" ", "").lower()
            source_numbers = set(_digits(source_text))
            fabricated = [n for n in _digits(value_text) if n not in source_numbers]
            if fabricated or (normalised_value and normalised_value not in normalised_source):
                errors.append("fabricated_value")
    if suggestion["entity_candidate_id"] is not None and str(suggestion["entity_candidate_id"]) not in candidate_ids:
        errors.append("unknown_candidate_id")
    if parsed.unit_source == "explicit" and suggestion["unit"] and suggestion["unit"] != parsed.unit:
        errors.append("unit_contradicts_printed_unit")
    if not parsed.is_dimension and suggestion["is_dimension"] is True and not _digits(source_text):
        errors.append("dimension_without_digits")
    return {"valid": not errors, "errors": errors, "suggestion": suggestion}


def _crop_png(dim) -> bytes:
    import cv2

    from benchmarks.rendering import crop_region_from_pdf

    box = dim.text_box or []
    if dim.dimension_line:
        xs = [p[0] for p in dim.dimension_line] + [box[0], box[2]] if box else [p[0] for p in dim.dimension_line]
        ys = [p[1] for p in dim.dimension_line] + [box[1], box[3]] if box else [p[1] for p in dim.dimension_line]
        box = [min(xs), min(ys), max(xs), max(ys)]
    if not box:
        raise AIUnavailable("This dimension has no text or line geometry to crop.", status=409)
    with dim.drawing.file.open("rb") as handle:
        pdf = handle.read()
    crop = crop_region_from_pdf(pdf, dim.page_number, box, dpi=200.0, margin=0.02, max_width=900)
    ok, encoded = cv2.imencode(".png", crop)
    if not ok:
        raise AIUnavailable("The crop could not be encoded.", status=500)
    return encoded.tobytes()


def interpret(dim, *, transport=None, image_png: bytes | None = None, candidate_ids: list[str] | None = None) -> dict:
    """Ask the model about one dimension; returns the stored suggestion payload."""
    from benchmarks.detectors.detector_f import ClaudeClient, claude_config, extract_json

    allowed, reason = ai_allowed()
    if not allowed and transport is None:
        raise AIUnavailable(reason)
    if not dim.project.ai_enabled:
        raise AIUnavailable("This project has not enabled AI (explicit project consent is required).", status=403)
    parsed = dimension_text.parse_dimension_text(dim.original_text)
    candidate_ids = candidate_ids if candidate_ids is not None else _candidate_ids(dim)
    prompt = PROMPT.format(
        text=dim.original_text,
        kind=parsed.kind,
        value=parsed.values_mm[0] if parsed.values_mm else None,
        unit=parsed.unit,
        unit_source=parsed.unit_source or "none",
        geometry=json.dumps(candidate_ids),
        convention=(dim.parse or {}).get("convention", "mm"),
        classes=json.dumps(list(CLASSIFICATIONS)),
    )
    config = claude_config({})
    config.consent_granted = True  # checked above against Project.ai_enabled
    if transport is not None and not config.api_key:
        config.api_key = "test-key"
    client = ClaudeClient(config, transport=transport)
    png = image_png if image_png is not None else _crop_png(dim)
    attempts = []
    final = None
    for model in (config.fast_model, config.reasoning_model):
        response = client.call(model, prompt, png)
        record = {"model": model, "ok": response.get("ok"), "cached": response.get("cached", False), "error": response.get("error")}
        if not response.get("ok"):
            attempts.append(record)
            if response.get("error") in ("max_calls", "max_cost_usd", "unknown_pricing", "project_consent_required"):
                break
            continue
        validation = validate_response(extract_json(response.get("text", "")), source_text=dim.original_text, candidate_ids=candidate_ids, parsed=parsed)
        record["validation"] = validation
        attempts.append(record)
        final = record
        if validation["valid"] and validation["suggestion"]["confidence"] >= config.escalate_confidence:
            break
        if model == config.fast_model:
            client.escalated += 1
    stats = client.stats()
    suggestion = {
        "status": "valid" if final and final["validation"]["valid"] else ("invalid" if final else "unavailable"),
        "suggestion": final["validation"]["suggestion"] if final else None,
        "errors": final["validation"]["errors"] if final else [a.get("error") for a in attempts],
        "attempts": attempts,
        "stats": stats,
        "candidate_ids": candidate_ids,
        "applied": False,
        "note": "AI suggestions never change the value; a reviewer must act on them.",
    }
    return suggestion


def _candidate_ids(dim) -> list[str]:
    ids = []
    for assoc in dim.associations.all():
        ids.append(f"{assoc.target_kind}:{assoc.target_id}")
    for line in dim.extension_lines or []:
        if line.get("segment_id") is not None:
            ids.append(f"segment:{line['segment_id']}")
    return ids[:20]
