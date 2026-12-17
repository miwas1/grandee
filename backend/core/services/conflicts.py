"""Classification conflict detection and persisted reviewer resolutions.

Original detection evidence (``Entity.evidence``) is immutable. Re-analysis
evidence is recorded in ``Entity.latest_evidence`` with its own version. A
reviewer resolution is stored in ``Entity.conflict_resolution`` and is only
valid for the evidence version, category and tag it explicitly resolved. New
conflicting evidence therefore reopens the conflict.
"""
from __future__ import annotations

from django.utils import timezone


def evidence_version(entity) -> str:
    """Stable identifier for the evidence currently in force on an entity."""
    latest = entity.latest_evidence if isinstance(entity.latest_evidence, dict) else {}
    original = entity.evidence if isinstance(entity.evidence, dict) else {}
    source = latest if (latest.get("candidate_id") or latest.get("run_id")) else original
    candidate = str(source.get("candidate_id") or "").strip()
    run_id = str(source.get("run_id") or "").strip()
    if candidate or run_id:
        return f"{candidate}@{run_id}"
    key = str(getattr(entity, "detection_key", "") or "").strip()
    return f"key:{key}" if key else ""


def _evidence_has_class_conflict(evidence) -> bool:
    if not isinstance(evidence, dict):
        return False
    return bool(evidence.get("class_conflict") or evidence.get("class_conflicts"))


def raw_conflict_reasons(entity) -> list[str]:
    """Conflict reasons from the active detection evidence and tag/category."""
    reasons: list[str] = []
    if _evidence_has_class_conflict(entity.evidence) or _evidence_has_class_conflict(
        entity.latest_evidence
    ):
        reasons.append("Detection class conflict")
    tag = (entity.tag or "").strip().upper()
    category = entity.entity_type.category
    if tag:
        if category == "door" and tag.startswith("W"):
            reasons.append(f"Tag {entity.tag.strip()} contradicts door category")
        elif category == "window" and tag.startswith("D"):
            reasons.append(f"Tag {entity.tag.strip()} contradicts window category")
    return reasons


def resolution_matches(entity) -> bool:
    """True when the persisted reviewer decision covers the current state."""
    resolution = entity.conflict_resolution if isinstance(entity.conflict_resolution, dict) else {}
    if not resolution.get("resolved"):
        return False
    if resolution.get("evidence_version") != evidence_version(entity):
        return False
    if resolution.get("category") != entity.entity_type.category:
        return False
    if resolution.get("tag") != (entity.tag or "").strip():
        return False
    return True


def active_conflict_reasons(entity) -> list[str]:
    """Conflict reasons that still block review (resolved ones are omitted)."""
    reasons = raw_conflict_reasons(entity)
    if not reasons:
        return []
    if resolution_matches(entity):
        return []
    return reasons


def has_active_conflict(entity) -> bool:
    return bool(active_conflict_reasons(entity))


def record_resolution(entity, action: str) -> bool:
    """Persist an explicit reviewer decision for the current evidence version."""
    if not raw_conflict_reasons(entity):
        # Nothing to resolve; clear any stale marker.
        if entity.conflict_resolution:
            entity.conflict_resolution = {}
            return True
        return False
    if resolution_matches(entity):
        return False
    resolution = {
        "resolved": True,
        "evidence_version": evidence_version(entity),
        "category": entity.entity_type.category,
        "tag": (entity.tag or "").strip(),
        "action": action,
        "resolved_at": timezone.now().isoformat(),
    }
    if entity.conflict_resolution == resolution:
        return False
    entity.conflict_resolution = resolution
    return True
