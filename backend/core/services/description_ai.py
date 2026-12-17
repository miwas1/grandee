"""Optional AI wording suggestions for generated bill descriptions.

Gates (all required before any request): ``GRANDEE_ALLOW_CLAUDE_DESCRIPTIONS=1``,
an API key, and the project's explicit AI consent (``Project.ai_enabled``).
The model receives only the row's *verified* attributes and the deterministic
description. Its answer is validated and stored as a suggestion; it is never
applied automatically and never overwrites user wording.

Validation refuses a suggestion that:

* contains a number not present in the verified attributes or the
  deterministic description (no invented dimensions);
* introduces a material, method, accessory or compliance term that is not in
  the verified attributes (vocabulary below);
* is empty or longer than 300 characters.
"""
from __future__ import annotations

import json
import os
import re

from django.conf import settings
from django.utils import timezone

from core.models import BOQItem
from core.services import history
from core.services.measured_boq import verified_attributes

PROMPT = """Rewrite one bill of quantities item description in clear, consistent professional wording.
Deterministic description: {description!r}
Verified attributes (the ONLY facts you may use): {attributes}
Rules: do not add materials, dimensions, construction methods, accessories, specifications,
standards or compliance claims that are not in the verified attributes. Do not add numbers.
Return only JSON: {{"description": "<text, at most 200 characters>"}}"""

# Terms that would introduce facts; allowed only when already present in the attributes.
GUARDED_TERMS = (
    "reinforced", "precast", "concrete", "sandcrete", "block", "brick", "stone", "timber", "steel", "aluminium",
    "glass", "glazed", "ceramic", "porcelain", "terrazzo", "vinyl", "granite", "marble", "gypsum", "plasterboard",
    "cement", "lime", "mortar", "render", "emulsion", "gloss", "satin", "primer", "undercoat", "coats", "coat",
    "waterproof", "damp", "insulated", "fire", "acoustic", "hollow", "solid", "dense", "lightweight",
    "bs", "en", "iso", "besmm", "nrm", "smm", "compliant", "compliance", "certified", "approved", "standard",
    "ties", "lintel", "lintels", "dpc", "mesh", "beads", "angle", "fixings", "sealant",
)


class DescriptionAIUnavailable(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def ai_allowed() -> tuple[bool, str]:
    if not getattr(settings, "GRANDEE_ALLOW_CLAUDE_DESCRIPTIONS", False):
        return False, "AI description suggestions are disabled (GRANDEE_ALLOW_CLAUDE_DESCRIPTIONS=0)."
    key = getattr(settings, "GRANDEE_ANTHROPIC_API_KEY", "") or os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        return False, "No Anthropic API key is configured."
    return True, ""


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d+(?:[.,]\d+)*", text or "")}


def validate(suggestion: str, *, description: str, attributes: dict) -> dict:
    errors = []
    text = (suggestion or "").strip()
    if not text:
        errors.append("empty")
    if len(text) > 300:
        errors.append("too_long")
    allowed_numbers = _numbers(description) | _numbers(" ".join(str(v) for v in attributes.values()))
    invented = sorted(_numbers(text) - allowed_numbers)
    if invented:
        errors.append(f"invented_numbers:{','.join(invented)}")
    source_words = set(re.findall(r"[a-z]+", (description + " " + " ".join(str(v) for v in attributes.values())).lower()))
    words = set(re.findall(r"[a-z]+", text.lower()))
    introduced = sorted(term for term in GUARDED_TERMS if term in words and term not in source_words)
    if introduced:
        errors.append(f"introduced_terms:{','.join(introduced)}")
    return {"valid": not errors, "errors": errors, "text": text}


def _text_transport_call(prompt: str, *, transport=None) -> dict:
    """One text-only request through the project's Claude configuration."""
    from benchmarks.detectors.detector_f import claude_config, extract_json

    config = claude_config({})
    model = config.fast_model
    payload = {"model": model, "max_tokens": 300, "messages": [{"role": "user", "content": prompt}]}
    headers = {"x-api-key": config.api_key or "test-key", "anthropic-version": "2023-06-01", "content-type": "application/json"}
    send = transport
    if send is None:
        from benchmarks.detectors.detector_f import _default_transport

        send = _default_transport
    status, body = send(config.base_url, headers, payload, config.timeout_s)
    if status != 200:
        return {"ok": False, "error": f"http_{status}", "model": model}
    try:
        data = json.loads(body) if isinstance(body, (str, bytes)) else body
        text = "".join(part.get("text", "") for part in data.get("content", []) if part.get("type") == "text")
        usage = data.get("usage", {})
    except Exception:
        return {"ok": False, "error": "bad_response", "model": model}
    return {"ok": True, "json": extract_json(text), "model": model, "usage": usage}


def suggest(item: BOQItem, *, transport=None, by: str = "") -> dict:
    allowed, reason = ai_allowed()
    if not allowed and transport is None:
        raise DescriptionAIUnavailable(reason)
    project = item.section.project
    if not project.ai_enabled:
        raise DescriptionAIUnavailable("This project has not enabled AI (explicit project consent is required).", status=403)
    attributes = verified_attributes(item)
    prompt = PROMPT.format(description=item.description, attributes=json.dumps(attributes, sort_keys=True))
    response = _text_transport_call(prompt, transport=transport)
    if not response.get("ok"):
        result = {"status": "unavailable", "error": response.get("error"), "model": response.get("model")}
    else:
        proposed = (response.get("json") or {}).get("description", "") if isinstance(response.get("json"), dict) else ""
        check = validate(proposed, description=item.description, attributes=attributes)
        result = {"status": "valid" if check["valid"] else "rejected", "text": check["text"], "errors": check["errors"],
                  "model": response.get("model"), "usage": response.get("usage", {})}
    result.update({"at": timezone.now().isoformat(), "by": by[:120], "attributes": attributes, "applied": False,
                   "note": "Suggestion only; it never changes the bill until a reviewer applies it."})
    item.spec = {**(item.spec or {}), "ai_description": result}
    item.save(update_fields=["spec", "updated_at"])
    return result


def apply(item: BOQItem, *, by: str = "") -> BOQItem:
    suggestion = (item.spec or {}).get("ai_description") or {}
    if suggestion.get("status") != "valid":
        raise DescriptionAIUnavailable("There is no valid suggestion to apply.", status=409)
    before = history.item_snapshot(item)
    item.description = suggestion["text"][:500]
    item.description_source = BOQItem.DescriptionSource.USER  # the reviewer chose this wording
    item.spec = {**(item.spec or {}), "ai_description": {**suggestion, "applied": True, "applied_by": by[:120]}}
    item.save(update_fields=["description", "description_source", "spec", "updated_at"])
    history.record(item.section.project, "bill.description.ai_apply", item_before=before, item_after=history.item_snapshot(item))
    return item
