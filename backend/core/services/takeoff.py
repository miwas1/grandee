"""Day 3 takeoff workflow: bill generation, corrections, breakdown and classification.

See docs/day-3-integration.md ("Bill generation", "Bill item operations",
"Corrections", "Breakdown", "Classification").

Design notes
------------
* Every multi-step mutation runs in one ``history.group()`` and one database
  transaction, so a single undo reverts the whole operation.
* Rejected occurrences keep their bill-row link as evidence but never count.
  Bill generation never detaches evidence: a generated row with only rejected
  links is kept (flagged ``empty``) rather than removed.
* Auto-generated links (``boq_assignment == "auto"``) are re-grouped after a
  reclassification, retag or confirmed-attribute change. Manual links are
  never moved; their row is flagged ``conflicting_specification`` when its
  members no longer share one group key.
"""
from __future__ import annotations

import copy
import re
import uuid
from decimal import Decimal

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from core.models import (
    BOQItem,
    BOQSection,
    Entity,
    EntityType,
    Project,
    QuantityAdjustment,
    Sheet,
    counted_entities_q,
    is_counted_entity,
)
from core.services import boq as boq_service
from core.services import conflicts as conflict_service
from core.services import entities as entity_service
from core.services import history

GENERATED_CATEGORIES = ("door", "window", "opening")
CATEGORY_SECTIONS = {
    "door": ("D", "Doors"),
    "window": ("W", "Windows"),
    "opening": ("X", "Unclassified openings"),
}
CATEGORY_LABELS = {
    "door": "Door",
    "window": "Window",
    "opening": "Unclassified opening",
}
CATEGORY_RANK = {"door": 0, "window": 1, "opening": 2}
FLAG_ORDER = (
    "conflicting_specification",
    "empty",
    "contains_unverified",
    "override_scope_changed",
)
REGROUP_FIELDS = {"tag", "subtype", "attributes", "entity_type_id", "entity_type", "category"}
LINK_FIELDS = {"verification", "boq_item_id", "boq_assignment"}
NOT_RECORDED_KEY = "not_recorded"
NOT_RECORDED_LABEL = "Not recorded"
CLASSIFICATION_DIMENSIONS = (
    "category",
    "subtype",
    "drawing",
    "floor",
    "grid",
    "tag",
    "material",
    "dimensions",
)

_VERIFIED = Entity.Verification.VERIFIED
_UNVERIFIED = Entity.Verification.UNVERIFIED
_REJECTED = Entity.Verification.REJECTED
_GENERATED = BOQItem.Origin.GENERATED
_MANUAL = BOQItem.Origin.MANUAL


class InvalidTakeoff(Exception):
    """A takeoff request is not usable (400)."""


class TakeoffConflict(Exception):
    """The requested operation conflicts with current state (409)."""


class TakeoffNotFound(Exception):
    """A referenced project, bill row, occurrence or sheet does not exist (404)."""


# ---------------------------------------------------------------------------
# Small parsing helpers
# ---------------------------------------------------------------------------
def _parse_uuid(value, label: str = "ID") -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise InvalidTakeoff(f"{value!r} is not a valid {label}.")


def _id_of(value, label: str = "ID") -> str:
    if hasattr(value, "pk"):
        value = value.pk
    return _parse_uuid(value, label)


def _parse_id_list(values, label: str, *, required: bool = True) -> list[str]:
    if not isinstance(values, (list, tuple)):
        raise InvalidTakeoff(f"{label} must be a list of IDs.")
    cleaned: list[str] = []
    for raw in values:
        if hasattr(raw, "pk"):
            raw = raw.pk
        value = _parse_uuid(raw, label)
        if value not in cleaned:
            cleaned.append(value)
    if required and not cleaned:
        raise InvalidTakeoff(f"Choose at least one {label.rstrip('s')}.")
    return cleaned


def _get_project(project) -> Project:
    if isinstance(project, Project):
        return project
    pid = _parse_uuid(project, "project ID")
    obj = Project.objects.filter(id=pid).first()
    if obj is None:
        raise TakeoffNotFound("Project not found.")
    return obj


def _get_item(item) -> BOQItem:
    iid = _id_of(item, "bill row ID")
    obj = (
        BOQItem.objects.select_related("section__project")
        .filter(id=iid)
        .first()
    )
    if obj is None:
        raise TakeoffNotFound("Bill row not found.")
    return obj


def _load_entities(values, *, project: Project | None = None) -> list[Entity]:
    ids = [_id_of(value, "occurrence ID") for value in values]
    # Preserve caller order while de-duplicating.
    ordered = list(dict.fromkeys(ids))
    qs = (
        Entity.objects.select_for_update(of=("self",))
        .select_related("entity_type", "sheet__drawing__project", "boq_item__section")
        .filter(id__in=ordered)
        .order_by("id")
    )
    if project is not None:
        qs = qs.filter(sheet__drawing__project=project)
    entities = {str(e.id): e for e in qs}
    missing = [eid for eid in ordered if eid not in entities]
    if missing:
        raise TakeoffNotFound(f"Unknown occurrence(s): {', '.join(missing)}")
    return [entities[eid] for eid in ordered]


# ---------------------------------------------------------------------------
# Group key, description and flags
# ---------------------------------------------------------------------------
def _key_part(value: str) -> str:
    return (value or "").replace("|", "/")


def confirmed_attributes(entity_or_attrs) -> dict[str, str]:
    """Only confirmed attributes feed grouping and generated descriptions."""
    attrs = entity_or_attrs
    if hasattr(entity_or_attrs, "attributes"):
        attrs = entity_or_attrs.attributes
    out: dict[str, str] = {}
    for name, spec in (attrs or {}).items():
        if not isinstance(spec, dict):
            continue
        if spec.get("confirmed") is not True:
            continue
        value = spec.get("value")
        if isinstance(value, str) and value.strip():
            out[_key_part(str(name).strip())] = value.strip()
    return out


def _metres_to_mm(value: str) -> str | None:
    try:
        mm = (Decimal(str(value).strip()) * 1000).normalize()
    except Exception:
        return None
    if not mm.is_finite() or mm <= 0:
        return None
    text = format(mm, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def normalise_size_attributes(attrs: dict[str, str]) -> dict[str, str]:
    """One opening-size convention: ``width_mm``/``height_mm``.

    Confirmed ``width_m``/``height_m`` (the Day 5 measurement convention) are
    read as aliases so grouping and generated descriptions agree whichever
    key the occurrence carries. An explicit ``*_mm`` value wins.
    """
    out = dict(attrs)
    for name in ("width", "height"):
        metres = out.pop(f"{name}_m", None)
        if metres is not None and not out.get(f"{name}_mm"):
            converted = _metres_to_mm(metres)
            if converted is not None:
                out[f"{name}_mm"] = converted
            else:
                out[f"{name}_m"] = metres
    return out


def group_key_for(entity: Entity) -> str | None:
    """``category|tag|subtype|`` + sorted confirmed ``name=value`` pairs.

    Returns ``None`` for categories that bill generation does not own.
    Opening sizes are normalised to millimetres (``width_m`` is an alias).
    """
    category = entity.entity_type.category
    if category not in GENERATED_CATEGORIES:
        return None
    tag = _key_part((entity.tag or "").strip()) or "untagged"
    subtype = _key_part((entity.subtype or "").strip()) or "unknown"
    attrs = normalise_size_attributes(confirmed_attributes(entity))
    tokens = [f"{_key_part(name)}={_key_part(value)}" for name, value in sorted(attrs.items())]
    return f"{category}|{tag}|{subtype}|" + "|".join(tokens)


def parse_group_key(group_key: str) -> tuple[str, str, str, dict[str, str]]:
    parts = (group_key or "").split("|")
    category = parts[0] if parts else ""
    tag = parts[1] if len(parts) > 1 and parts[1] else "untagged"
    subtype = parts[2] if len(parts) > 2 and parts[2] else "unknown"
    attrs: dict[str, str] = {}
    for token in parts[3:]:
        if "=" in token:
            name, value = token.split("=", 1)
            attrs[name] = value
    return category, tag, subtype, attrs


def describe_group_key(group_key: str) -> str:
    """Generated description using only recorded facts; never invents specs."""
    category, tag, subtype, attrs = parse_group_key(group_key)
    attrs = normalise_size_attributes(attrs)
    label = CATEGORY_LABELS.get(category, "Occurrence")
    pieces = [label]
    if subtype and subtype != "unknown":
        pieces.append(subtype.replace("_", " "))
    if tag and tag != "untagged":
        pieces.append(f"type {tag}")
    else:
        pieces.append("untagged")
    base = ", ".join(pieces) + "."

    material = attrs.get("material") or "to be confirmed"
    width = attrs.get("width_mm")
    height = attrs.get("height_mm")
    if width and height:
        size = f"{width} x {height} mm"
    elif width:
        size = f"width {width} mm, height to be confirmed"
    elif height:
        size = f"width to be confirmed, height {height} mm"
    else:
        size = "to be confirmed"

    text = f"{base} Material: {material}. Size: {size}."
    if attrs.get("finish"):
        text += f" Finish: {attrs['finish']}."
    if attrs.get("fire_rating"):
        text += f" Fire rating: {attrs['fire_rating']}."
    return text[:500]


def _is_removable_empty(item: BOQItem) -> bool:
    """A generated row with nothing of its own left can be removed safely.

    Any linked occurrence (including a rejected one kept as evidence) keeps the
    row alive, so evidence is never silently detached.
    """
    if item.origin != _GENERATED or item.description_source != BOQItem.DescriptionSource.GENERATED:
        return False
    if item.rate is not None or item.quantity_adjustment != 0 or item.override_quantity is not None:
        return False
    return not item.entities.exists()


def compute_item_flags(item: BOQItem, entities: list[Entity] | None = None) -> list[str]:
    """Recompute the managed flags: conflicting_specification, empty, contains_unverified.

    Only count-eligible occurrences (non-rejected, non-duplicate, on a sheet
    that counts toward quantities) can create a conflict or an unverified
    flag. An empty generated row whose only links are rejected/excluded is
    ignored when deciding whether an active sibling has a live conflict.
    """
    if entities is None:
        entities = list(
            item.entities.select_related("entity_type", "sheet")
        )
    counting = [e for e in entities if is_counted_entity(e)]
    flags: list[str] = []

    conflicting = False
    member_keys = {
        key for key in (group_key_for(entity) for entity in counting) if key is not None
    }
    if len(member_keys) > 1:
        conflicting = True

    if counting and not conflicting and item.origin == _GENERATED and item.group_key:
        _, tag, _, _ = parse_group_key(item.group_key)
        if tag and tag != "untagged":
            siblings = (
                BOQItem.objects.filter(section=item.section, origin=_GENERATED)
                .exclude(pk=item.pk)
                .exclude(group_key="")
                .only("id", "group_key")
            )
            for sibling in siblings:
                # A generated row with no counted occurrences (for example only
                # rejected evidence) is not a live conflicting group.
                if not sibling.entities.filter(counted_entities_q("")).exists():
                    continue
                _, sibling_tag, _, _ = parse_group_key(sibling.group_key)
                if sibling_tag == tag and sibling.group_key != item.group_key:
                    conflicting = True
                    break
    if conflicting:
        flags.append("conflicting_specification")

    if item.origin == _GENERATED and not counting:
        flags.append("empty")
    if any(e.verification == _UNVERIFIED for e in counting):
        flags.append("contains_unverified")
    if item.override_quantity is not None and "override_scope_changed" in (item.flags or []):
        flags.append("override_scope_changed")
    return [flag for flag in FLAG_ORDER if flag in flags]


def _finalize_items(
    item_ids,
    *,
    remove_empty: bool = False,
    remove_only_ids=None,
) -> dict:
    """Regenerate descriptions, recompute flags and optionally remove empty rows.

    ``item_ids`` may contain ids of rows that no longer exist (ignored). When
    ``remove_empty`` is set, only rows in ``remove_only_ids`` are eligible for
    removal unless it is ``None`` (all eligible rows).
    """
    ids = list(dict.fromkeys(str(i) for i in item_ids))
    result = {"updated": set(), "removed": set()}
    if not ids:
        return result
    items = (
        BOQItem.objects.filter(id__in=ids)
        .select_related("section__project")
        .order_by("created_at", "id")
    )
    remove_only = None if remove_only_ids is None else {str(i) for i in remove_only_ids}
    items = list(items)
    # Remove eligible empty rows first so sibling conflict flags are computed
    # against the rows that remain.
    remaining: list[BOQItem] = []
    for item in items:
        if (
            remove_empty
            and _is_removable_empty(item)
            and (remove_only is None or str(item.id) in remove_only)
        ):
            before = history.item_snapshot(item)
            item_id = str(item.id)
            project = item.section.project
            item.delete()
            history.record(project, "takeoff.item.delete", item_before=before)
            result["removed"].add(item_id)
            continue
        remaining.append(item)
    for item in remaining:
        before = history.item_snapshot(item)
        if (
            item.origin == _GENERATED
            and item.description_source == BOQItem.DescriptionSource.GENERATED
            and item.group_key
        ):
            item.description = describe_group_key(item.group_key)
        item.flags = compute_item_flags(item)
        after = history.item_snapshot(item)
        if after != before:
            project = item.section.project
            item.save(update_fields=["description", "flags", "updated_at"])
            history.record(project, "takeoff.item.update", item_before=before, item_after=after)
            result["updated"].add(str(item.id))
    return result


def refresh_item_flags(item) -> dict:
    """Recompute one row's flags/description in its own (or enclosing) group."""
    with history.group():
        try:
            obj = _get_item(item)
        except TakeoffNotFound:
            return {"updated": set(), "removed": set()}
        return _finalize_items([str(obj.id)], remove_empty=False)


# ---------------------------------------------------------------------------
# Sections and generated items
# ---------------------------------------------------------------------------
def _next_item_sort_order(section: BOQSection) -> int:
    highest = section.items.aggregate(value=Max("sort_order"))["value"]
    return 0 if highest is None else highest + 1


def _section_code(section: BOQSection) -> str:
    return (section.code or "").strip() or CATEGORY_SECTIONS.get(
        section.generated_category, ("X",)
    )[0]


def _next_item_code(section: BOQSection) -> str:
    prefix = _section_code(section)
    pattern = re.compile(rf"^{re.escape(prefix)}\.(\d+)$")
    highest = 0
    existing = set(
        section.items.exclude(code="").values_list("code", flat=True)
    )
    for code in existing:
        match = pattern.match(code.strip())
        if match:
            highest = max(highest, int(match.group(1)))
    number = highest + 1
    while f"{prefix}.{number:02d}" in existing:
        number += 1
    return f"{prefix}.{number:02d}"


def _get_or_create_sections(project: Project, categories=GENERATED_CATEGORIES) -> dict[str, BOQSection]:
    existing: dict[str, BOQSection] = {}
    for section in project.sections.filter(generated_category__in=GENERATED_CATEGORIES).order_by(
        "sort_order", "created_at"
    ):
        existing.setdefault(section.generated_category, section)
    missing = [cat for cat in GENERATED_CATEGORIES if cat not in existing and cat in categories]
    if missing:
        highest = project.sections.aggregate(value=Max("sort_order"))["value"]
        order = 0 if highest is None else highest + 1
        for category in missing:
            code, title = CATEGORY_SECTIONS[category]
            section = BOQSection.objects.create(
                project=project,
                code=code,
                title=title,
                sort_order=order,
                generated_category=category,
            )
            order += 1
            history.record(
                project, "takeoff.section.create", section_after=history.section_snapshot(section)
            )
            existing[category] = section
    return existing


def _create_generated_item(section: BOQSection, group_key: str) -> BOQItem:
    item = BOQItem.objects.create(
        section=section,
        code=_next_item_code(section),
        description=describe_group_key(group_key),
        unit="No.",
        rate=None,
        sort_order=_next_item_sort_order(section),
        origin=_GENERATED,
        group_key=group_key,
        description_source=BOQItem.DescriptionSource.GENERATED,
        flags=[],
    )
    history.record(
        section.project,
        "takeoff.item.create",
        item_after=history.item_snapshot(item),
    )
    return item


def _generated_item_ids(project: Project, categories=GENERATED_CATEGORIES) -> list[str]:
    return [
        str(value)
        for value in BOQItem.objects.filter(
            section__project=project,
            section__generated_category__in=list(categories),
            origin=_GENERATED,
        ).values_list("id", flat=True)
    ]


def _link_entity(entity: Entity, item: BOQItem, assignment: str, action: str = "takeoff.link") -> None:
    project = entity.sheet.drawing.project
    before = history.entity_snapshot(entity)
    entity.boq_item = item
    entity.boq_assignment = assignment
    entity.save(update_fields=["boq_item", "boq_assignment", "updated_at"])
    history.record(
        project,
        action,
        entity_before=before,
        entity_after=history.entity_snapshot(entity),
    )


def _unlink_entity(entity: Entity, action: str = "takeoff.unlink") -> None:
    project = entity.sheet.drawing.project
    before = history.entity_snapshot(entity)
    entity.boq_item = None
    entity.boq_assignment = Entity.BoqAssignment.NONE
    entity.save(update_fields=["boq_item", "boq_assignment", "updated_at"])
    history.record(
        project,
        action,
        entity_before=before,
        entity_after=history.entity_snapshot(entity),
    )


# ---------------------------------------------------------------------------
# Bill generation
# ---------------------------------------------------------------------------
def _validate_sheet_ids(project: Project, sheet_ids) -> list[str]:
    if not isinstance(sheet_ids, (list, tuple)):
        raise InvalidTakeoff("sheet_ids must be a list of sheet IDs.")
    ids = [_id_of(raw, "sheet ID") for raw in sheet_ids]
    ordered = list(dict.fromkeys(ids))
    known = {
        str(value)
        for value in Sheet.objects.filter(id__in=ordered, drawing__project=project).values_list(
            "id", flat=True
        )
    }
    missing = [sid for sid in ordered if sid not in known]
    if missing:
        raise InvalidTakeoff(f"Unknown sheet(s) for this project: {', '.join(missing)}")
    return ordered


@transaction.atomic
def generate_bill(project, *, sheet_ids=None, categories=None) -> dict:
    """Generate draft bill rows for eligible, unlinked occurrences.

    ``categories`` restricts generation to a subset of ``door``, ``window``
    and ``opening`` (default: all). Occurrences of other categories are never
    linked and their sections are not created; they are reported in
    ``skipped_categories`` so the caller can say what was left out.

    One history group; returns a summary dict with ``created_items``,
    ``updated_items``, ``removed_items``, ``assigned``, ``conflicts``,
    ``affected_item_ids`` and ``skipped_categories``.
    """
    project = _get_project(project)
    chosen = tuple(GENERATED_CATEGORIES if categories is None else [c for c in GENERATED_CATEGORIES if c in set(categories)])
    unknown = sorted(set(categories or []) - set(GENERATED_CATEGORIES))
    if unknown:
        raise InvalidTakeoff(f"Unknown categories: {', '.join(unknown)}.")
    with history.group():
        sections = _get_or_create_sections(project, chosen)
        eligible = (
            Entity.objects.select_related("entity_type", "sheet")
            .filter(
                sheet__drawing__project=project,
                entity_type__category__in=GENERATED_CATEGORIES,
                sheet__counts_toward_quantities=True,
                boq_item__isnull=True,
            )
            .exclude(verification=_REJECTED)
        )
        if sheet_ids is not None:
            ids = _validate_sheet_ids(project, sheet_ids)
            eligible = eligible.filter(sheet_id__in=ids)
        skipped: dict[str, int] = {}
        for category in eligible.exclude(entity_type__category__in=chosen).values_list("entity_type__category", flat=True):
            skipped[category] = skipped.get(category, 0) + 1
        qs = eligible.filter(entity_type__category__in=chosen)
        entities = list(
            qs.order_by(
                "sheet__drawing__created_at",
                "sheet__page_number",
                "created_at",
                "id",
            )
        )

        items_by_key: dict[tuple[str, str], BOQItem] = {}
        for category, section in sections.items():
            for item in section.items.filter(origin=_GENERATED).exclude(group_key="").order_by(
                "sort_order", "created_at"
            ):
                items_by_key.setdefault((category, item.group_key), item)

        created_ids: list[str] = []
        assigned = 0
        for entity in entities:
            key = group_key_for(entity)
            if key is None:
                continue
            category = entity.entity_type.category
            item = items_by_key.get((category, key))
            if item is None:
                item = _create_generated_item(sections[category], key)
                items_by_key[(category, key)] = item
                created_ids.append(str(item.id))
            _link_entity(entity, item, Entity.BoqAssignment.AUTO)
            assigned += 1

        finalize_ids = set(_generated_item_ids(project, chosen)) | set(created_ids)
        result = _finalize_items(finalize_ids, remove_empty=True)

        created_set = set(created_ids)
        updated_ids = sorted(result["updated"] - created_set)
        removed_ids = sorted(result["removed"])
        affected = list(dict.fromkeys(created_ids + updated_ids + removed_ids))

        conflicts = sum(
            1
            for flags in BOQItem.objects.filter(id__in=finalize_ids).values_list("flags", flat=True)
            if "conflicting_specification" in (flags or [])
        )
        return {
            "created_items": len(created_ids),
            "updated_items": len(updated_ids),
            "removed_items": len(removed_ids),
            "assigned": assigned,
            "conflicts": conflicts,
            "affected_item_ids": affected,
            "categories": list(chosen),
            "skipped_categories": skipped,
        }


# ---------------------------------------------------------------------------
# Re-grouping hooks
# ---------------------------------------------------------------------------
def _fresh_entity(entity_or_id) -> Entity:
    eid = _id_of(entity_or_id, "occurrence ID")
    obj = (
        Entity.objects.select_related(
            "entity_type", "sheet__drawing__project", "boq_item__section"
        )
        .filter(id=eid)
        .first()
    )
    if obj is None:
        raise TakeoffNotFound("Occurrence not found.")
    return obj


def place_entity(entity: Entity, *, assignment: str = Entity.BoqAssignment.AUTO) -> dict:
    """Place one unlinked occurrence through generation grouping (one group)."""
    with history.group():
        entity = _fresh_entity(entity)
        if entity.boq_item_id:
            return {"affected_item_ids": [], "item_id": str(entity.boq_item_id), "created_item": False}
        if not entity.sheet.counts_toward_quantities:
            # Excluded sheets keep their occurrences as evidence but never
            # place new occurrences into bill quantities.
            return {"affected_item_ids": [], "item_id": None, "created_item": False}
        key = group_key_for(entity)
        if key is None:
            return {"affected_item_ids": [], "item_id": None, "created_item": False}
        project = entity.sheet.drawing.project
        sections = _get_or_create_sections(project)
        category = entity.entity_type.category
        section = sections[category]
        item = (
            section.items.filter(origin=_GENERATED, group_key=key)
            .order_by("sort_order", "created_at")
            .first()
        )
        created = False
        if item is None:
            item = _create_generated_item(section, key)
            created = True
        _link_entity(entity, item, assignment)
        finalize_ids = set(_generated_item_ids(project)) | {str(item.id)}
        _finalize_items(finalize_ids, remove_empty=False)
        return {
            "affected_item_ids": [str(item.id)],
            "item_id": str(item.id),
            "created_item": created,
        }


def _with_finalized(affected, finalized) -> list[str]:
    """Merge the rows touched by ``_finalize_items`` into an affected list."""
    ids = [str(value) for value in affected if value]
    if isinstance(finalized, dict):
        for key in ("updated", "removed"):
            for value in finalized.get(key) or []:
                text = str(value)
                if text not in ids:
                    ids.append(text)
    return ids


@transaction.atomic
def regroup_entity(entity) -> dict:
    """Re-group an auto-placed occurrence after a class/tag/attribute change.

    Unlinks the occurrence and re-assigns it through the same group-key logic
    as :func:`generate_bill`, in one history group (joined to any outer group).
    Manual links are never moved. Returns ``affected_item_ids``.
    """
    with history.group():
        entity = _fresh_entity(entity)
        project = entity.sheet.drawing.project
        old_item = (
            BOQItem.objects.select_related("section")
            .filter(id=entity.boq_item_id)
            .first()
            if entity.boq_item_id
            else None
        )
        old_item_id = str(old_item.id) if old_item else None

        # A rejected occurrence keeps its link as evidence; only flags refresh.
        if entity.verification == _REJECTED or not entity.sheet.counts_toward_quantities:
            affected = [old_item_id] if old_item_id else []
            if affected:
                finalized = _finalize_items(
                    set(_generated_item_ids(project)) | set(affected), remove_empty=False
                )
                affected = _with_finalized(affected, finalized)
            return {"affected_item_ids": affected, "moved": False}

        if old_item is None or entity.boq_assignment != Entity.BoqAssignment.AUTO:
            # Never move manual links automatically; refresh the row's flags.
            affected = [old_item_id] if old_item_id else []
            if affected:
                finalized = _finalize_items(
                    set(_generated_item_ids(project)) | set(affected), remove_empty=False
                )
                affected = _with_finalized(affected, finalized)
            return {"affected_item_ids": affected, "moved": False}

        new_key = group_key_for(entity)
        category = entity.entity_type.category
        if (
            new_key is not None
            and old_item.origin == _GENERATED
            and old_item.group_key == new_key
            and old_item.section.generated_category == category
        ):
            affected = [old_item_id]
            finalized = _finalize_items(
                set(_generated_item_ids(project)) | set(affected), remove_empty=False
            )
            return {
                "affected_item_ids": _with_finalized(affected, finalized),
                "moved": False,
            }

        moved = True
        target_item: BOQItem | None = None
        if new_key is not None:
            sections = _get_or_create_sections(project)
            section = sections[category]
            target_item = (
                section.items.filter(origin=_GENERATED, group_key=new_key)
                .exclude(pk=old_item.pk)
                .order_by("sort_order", "created_at")
                .first()
            )
            if target_item is None:
                target_item = _create_generated_item(section, new_key)
            _link_entity(entity, target_item, Entity.BoqAssignment.AUTO)
        else:
            _unlink_entity(entity)

        affected = [old_item_id]
        if target_item is not None and str(target_item.id) != old_item_id:
            affected.append(str(target_item.id))
        boq_service.assert_items_non_negative(affected, TakeoffConflict)
        # Refresh every generated row in the project so tag-conflict flags on
        # sibling rows clear or appear immediately; only the emptied old row
        # may be removed.
        finalize_ids = set(_generated_item_ids(project)) | set(affected)
        finalized = _finalize_items(
            finalize_ids,
            remove_empty=True,
            remove_only_ids={old_item_id},
        )
        return {
            "affected_item_ids": _with_finalized(affected, finalized),
            "moved": moved,
        }


@transaction.atomic
def after_entity_change(entity, changed_fields) -> dict:
    """Hook called after an occurrence edit; re-groups auto links and refreshes flags."""
    fields = set(changed_fields or [])
    try:
        entity = _fresh_entity(entity)
    except TakeoffNotFound:
        return {"affected_item_ids": []}
    project = entity.sheet.drawing.project
    if fields & REGROUP_FIELDS:
        if entity.boq_item_id and entity.boq_assignment == Entity.BoqAssignment.AUTO:
            return regroup_entity(entity)
        if entity.boq_item_id:
            item_id = str(entity.boq_item_id)
            with history.group():
                finalized = _finalize_items([item_id], remove_empty=False)
            return {"affected_item_ids": _with_finalized([item_id], finalized)}
        return {"affected_item_ids": []}
    if fields & LINK_FIELDS:
        if entity.boq_item_id:
            item_id = str(entity.boq_item_id)
            with history.group():
                finalized = _finalize_items([item_id], remove_empty=False)
            return {"affected_item_ids": _with_finalized([item_id], finalized)}
        return {"affected_item_ids": []}
    return {"affected_item_ids": []}


# ---------------------------------------------------------------------------
# Bill item operations
# ---------------------------------------------------------------------------
@transaction.atomic
def merge_items(target, source_ids) -> dict:
    """Move all occurrences of the source rows into the target row and delete them."""
    with history.group():
        target_item = _get_item(target)
        project = target_item.section.project
        ids = _parse_id_list(source_ids, "source_ids")
        if str(target_item.id) in ids:
            raise InvalidTakeoff("The target row cannot also be in source_ids.")
        sources = list(
            BOQItem.objects.select_for_update()
            .select_related("section__project")
            .filter(id__in=ids)
        )
        found = {str(s.id): s for s in sources}
        missing = [sid for sid in ids if sid not in found]
        if missing:
            raise TakeoffNotFound(f"Unknown bill row(s): {', '.join(missing)}")
        sources = [found[sid] for sid in ids]
        cross = [s for s in sources if s.section.project_id != project.id]
        if cross:
            raise InvalidTakeoff("All bill rows must belong to the same project.")
        overridden = [s for s in sources if s.override_quantity is not None]
        if overridden:
            codes = ", ".join(s.code or str(s.id)[:8] for s in overridden)
            raise TakeoffConflict(
                f"Cannot merge row(s) with a quantity override: {codes}. Remove the override first."
            )

        moved_ids: list[str] = []
        for source in sources:
            for entity in (
                Entity.objects.select_for_update()
                .select_related("entity_type", "sheet__drawing__project")
                .filter(boq_item=source)
                .order_by("id")
            ):
                before = history.entity_snapshot(entity)
                entity.boq_item = target_item
                entity.boq_assignment = Entity.BoqAssignment.MANUAL
                entity.save(update_fields=["boq_item", "boq_assignment", "updated_at"])
                history.record(
                    project,
                    "takeoff.link",
                    entity_before=before,
                    entity_after=history.entity_snapshot(entity),
                )
                moved_ids.append(str(entity.id))

        source_adjustments = [s for s in sources if s.quantity_adjustment != 0]
        if source_adjustments:
            before_item = history.item_snapshot(target_item)
            previous = target_item.quantity_adjustment
            total = sum((s.quantity_adjustment for s in source_adjustments), Decimal("0"))
            new_value = previous + total
            codes = [s.code or str(s.id)[:8] for s in source_adjustments]
            reasons = [
                s.adjustment_reason.strip()
                for s in source_adjustments
                if s.adjustment_reason.strip()
            ]
            reason = f"Merged from {', '.join(codes)}"
            if reasons:
                reason += ": " + "; ".join(reasons)
            if target_item.adjustment_reason.strip():
                reason = f"{target_item.adjustment_reason.strip()}; {reason}"
            reason = reason[:300]
            QuantityAdjustment.objects.create(
                item=target_item,
                kind=QuantityAdjustment.Kind.ADJUSTMENT,
                previous_value=previous,
                new_value=new_value,
                reason=reason,
            )
            target_item.quantity_adjustment = new_value
            target_item.adjustment_reason = reason
            target_item.save(
                update_fields=["quantity_adjustment", "adjustment_reason", "updated_at"]
            )
            after_item = history.item_snapshot(target_item)
            if after_item != before_item:
                history.record(
                    project, "takeoff.item.update", item_before=before_item, item_after=after_item
                )

        boq_service.assert_items_non_negative([target_item.id], TakeoffConflict)
        source_ids_str = [str(s.id) for s in sources]
        for source in sources:
            snapshot = history.item_snapshot(source)
            source.delete()
            history.record(project, "takeoff.item.delete", item_before=snapshot)

        target_item.invalidate_verification()
        _finalize_items([str(target_item.id)], remove_empty=False)
        affected = [str(target_item.id)] + source_ids_str
        return {
            "affected_item_ids": affected,
            "target_id": str(target_item.id),
            "merged_source_ids": source_ids_str,
            "moved_entity_ids": moved_ids,
        }


@transaction.atomic
def split_item(item, entity_ids, description=None) -> dict:
    """Create a new row in the same section and move the given occurrences to it."""
    with history.group():
        source = _get_item(item)
        project = source.section.project
        ids = _parse_id_list(entity_ids, "entity_ids")
        entities = _load_entities(ids)
        cross = [e for e in entities if e.sheet.drawing.project_id != project.id]
        if cross:
            raise InvalidTakeoff("All occurrences must belong to the same project.")
        not_linked = [e for e in entities if e.boq_item_id != source.id]
        if not_linked:
            refs = ", ".join(e.reference for e in not_linked)
            raise InvalidTakeoff(f"Occurrence(s) are not linked to this bill row: {refs}")

        if description is not None and not isinstance(description, str):
            raise InvalidTakeoff("description must be text.")
        cleaned_description = (description or "").strip()
        if not cleaned_description:
            cleaned_description = f"{source.description} (split)".strip()[:500]

        section = source.section
        new_item = BOQItem.objects.create(
            section=section,
            code=_next_item_code(section),
            description=cleaned_description[:500],
            unit=source.unit,
            rate=source.rate,
            sort_order=_next_item_sort_order(section),
            origin=_MANUAL,
            description_source=BOQItem.DescriptionSource.USER,
            group_key="",
            flags=[],
        )
        history.record(
            project, "takeoff.item.create", item_after=history.item_snapshot(new_item)
        )
        moved_ids: list[str] = []
        for entity in entities:
            _link_entity(entity, new_item, Entity.BoqAssignment.MANUAL)
            moved_ids.append(str(entity.id))

        boq_service.assert_items_non_negative([source.id, new_item.id], TakeoffConflict)
        source.invalidate_verification()
        new_item.invalidate_verification()
        _finalize_items([str(source.id), str(new_item.id)], remove_empty=False)
        return {
            "affected_item_ids": [str(source.id), str(new_item.id)],
            "item_id": str(source.id),
            "new_item_id": str(new_item.id),
            "moved_entity_ids": moved_ids,
        }


@transaction.atomic
def reassign_entities(entity_ids, target_item) -> dict:
    """Move occurrences to the target bill row, marking the links manual."""
    with history.group():
        target = _get_item(target_item)
        project = target.section.project
        ids = _parse_id_list(entity_ids, "entity_ids")
        entities = _load_entities(ids)
        cross = [e for e in entities if e.sheet.drawing.project_id != project.id]
        if cross:
            raise InvalidTakeoff("All occurrences must belong to the target row's project.")

        previous_items: set[str] = set()
        moved_ids: list[str] = []
        for entity in entities:
            if entity.boq_item_id:
                previous_items.add(str(entity.boq_item_id))
            if (
                entity.boq_item_id == target.id
                and entity.boq_assignment == Entity.BoqAssignment.MANUAL
            ):
                continue
            _link_entity(entity, target, Entity.BoqAssignment.MANUAL)
            moved_ids.append(str(entity.id))

        affected = [str(target.id)] + sorted(previous_items - {str(target.id)})
        boq_service.assert_items_non_negative(affected, TakeoffConflict)
        for item_id in affected:
            obj = BOQItem.objects.filter(id=item_id).first()
            if obj:
                obj.invalidate_verification()
        _finalize_items(affected, remove_empty=False)
        return {
            "affected_item_ids": affected,
            "target_id": str(target.id),
            "moved_entity_ids": moved_ids,
        }


# ---------------------------------------------------------------------------
# Corrections
# ---------------------------------------------------------------------------
def _apply_verification(entity_ids, action: str, reason: str = "") -> dict:
    if reason is None:
        reason = ""
    if not isinstance(reason, str):
        raise InvalidTakeoff("reason must be text.")
    reason = reason.strip()[:300]
    ids = _parse_id_list(entity_ids, "entity_ids")
    with history.group():
        entities = _load_entities(ids)
        # Validate the whole batch before writing anything: every occurrence
        # must share one project and its linked bill row must belong to that
        # same project. A mixed request is rejected in full.
        projects = {entity.sheet.drawing.project_id for entity in entities}
        if len(projects) > 1:
            raise InvalidTakeoff(
                "All occurrences in a bulk edit must belong to the same project."
            )
        batch_project = next(iter(projects))
        incompatible = [
            entity.reference
            for entity in entities
            if entity.boq_item_id
            and entity.boq_item.section.project_id != batch_project
        ]
        if incompatible:
            raise InvalidTakeoff(
                "Occurrence(s) are linked to a bill row in another project: "
                + ", ".join(incompatible)
            )
        now = timezone.now()
        changed_ids: list[str] = []
        affected_items: list[str] = []
        for entity in entities:
            project = entity.sheet.drawing.project
            before = history.entity_snapshot(entity)
            if action == "confirm":
                entity.verification = _VERIFIED
                if entity.verified_at is None:
                    entity.verified_at = now
                entity.rejection_reason = ""
                entity.duplicate_of = None
                conflict_service.record_resolution(entity, "confirm")
            elif action == "reject":
                entity.verification = _REJECTED
                entity.verified_at = None
                entity.rejection_reason = reason
            elif action == "restore":
                if entity.verification != _REJECTED:
                    if entity.boq_item_id:
                        affected_items.append(str(entity.boq_item_id))
                    continue
                entity.verification = _UNVERIFIED
                entity.verified_at = None
                entity.rejection_reason = ""
                entity.duplicate_of = None
            else:
                raise InvalidTakeoff("Unknown correction action.")
            after = history.entity_snapshot(entity)
            if after != before:
                entity.save(
                    update_fields=[
                        "verification",
                        "verified_at",
                        "rejection_reason",
                        "duplicate_of",
                        "conflict_resolution",
                        "updated_at",
                    ]
                )
                history.record(
                    project,
                    f"takeoff.entity.{action}",
                    entity_before=before,
                    entity_after=after,
                )
                changed_ids.append(str(entity.id))
            if entity.boq_item_id:
                affected_items.append(str(entity.boq_item_id))

        affected = list(dict.fromkeys(affected_items))
        boq_service.assert_items_non_negative(affected, TakeoffConflict)
        for item_id in affected:
            obj = BOQItem.objects.filter(id=item_id).first()
            if obj:
                obj.invalidate_verification()
        _finalize_items(affected, remove_empty=False)
        return {
            "action": action,
            "affected_item_ids": affected,
            "updated_entity_ids": changed_ids,
            "count": len(changed_ids),
        }


@transaction.atomic
def confirm_entities(entity_ids, reason: str = "") -> dict:
    """Mark occurrences verified. Returns ``affected_item_ids``."""
    return _apply_verification(entity_ids, "confirm", reason)


@transaction.atomic
def reject_entities(entity_ids, reason: str = "") -> dict:
    """Reject occurrences (the link is kept as evidence). Returns ``affected_item_ids``."""
    return _apply_verification(entity_ids, "reject", reason)


@transaction.atomic
def restore_entities(entity_ids, reason: str = "") -> dict:
    """Return rejected occurrences to unverified. Returns ``affected_item_ids``."""
    return _apply_verification(entity_ids, "restore", reason)


@transaction.atomic
def merge_entities(keep_id, absorb_ids) -> dict:
    """Merge absorbed occurrences into ``keep``: reject them and keep their evidence."""
    with history.group():
        keep = _fresh_entity(keep_id)
        project = keep.sheet.drawing.project
        ids = _parse_id_list(absorb_ids, "absorb_ids")
        if str(keep.id) in ids:
            raise InvalidTakeoff("The kept occurrence cannot also be in absorb_ids.")
        absorbed = _load_entities(ids)
        cross = [e for e in absorbed if e.sheet.drawing.project_id != project.id]
        if cross:
            raise InvalidTakeoff("All occurrences must belong to the same project.")

        keep_before = history.entity_snapshot(keep)
        evidence = copy.deepcopy(keep.evidence or {})
        merged = list(evidence.get("merged") or [])
        for entity in absorbed:
            merged.append(copy.deepcopy(entity.evidence or {}))
        evidence["merged"] = merged
        keep.evidence = evidence
        keep.save(update_fields=["evidence", "updated_at"])
        history.record(
            project,
            "takeoff.entity.merge",
            entity_before=keep_before,
            entity_after=history.entity_snapshot(keep),
        )

        affected_items: list[str] = []
        if keep.boq_item_id:
            affected_items.append(str(keep.boq_item_id))
        for entity in absorbed:
            before = history.entity_snapshot(entity)
            entity.verification = _REJECTED
            entity.verified_at = None
            entity.duplicate_of = keep
            entity.rejection_reason = f"Merged into {keep.reference}"[:300]
            entity.save(
                update_fields=[
                    "verification",
                    "verified_at",
                    "duplicate_of",
                    "rejection_reason",
                    "updated_at",
                ]
            )
            history.record(
                project,
                "takeoff.entity.merge",
                entity_before=before,
                entity_after=history.entity_snapshot(entity),
            )
            if entity.boq_item_id:
                affected_items.append(str(entity.boq_item_id))

        affected = list(dict.fromkeys(affected_items))
        boq_service.assert_items_non_negative(affected, TakeoffConflict)
        for item_id in affected:
            obj = BOQItem.objects.filter(id=item_id).first()
            if obj:
                obj.invalidate_verification()
        _finalize_items(affected, remove_empty=False)
        return {
            "affected_item_ids": affected,
            "keep_id": str(keep.id),
            "absorbed_ids": [str(e.id) for e in absorbed],
            "merged_count": len(absorbed),
        }


def _default_point_box(x: float, y: float) -> list[float]:
    half = 0.006
    x0 = max(0.0, round(x - half, 6))
    x1 = min(1.0, round(x + half, 6))
    y0 = max(0.0, round(y - half, 6))
    y1 = min(1.0, round(y + half, 6))
    if x1 <= x0:
        x0, x1 = (0.0, min(1.0, 0.012)) if x <= 0 else (max(0.0, 1.0 - 0.012), 1.0)
    if y1 <= y0:
        y0, y1 = (0.0, min(1.0, 0.012)) if y <= 0 else (max(0.0, 1.0 - 0.012), 1.0)
    return [x0, y0, x1, y1]


def _split_boxes(entity: Entity, parts, bboxes) -> list[list[float]]:
    cleaned_boxes: list[list[float]] | None = None
    if bboxes is not None:
        if not isinstance(bboxes, (list, tuple)) or len(bboxes) < 2:
            raise InvalidTakeoff("Give at least two boxes to split an occurrence.")
        cleaned_boxes = []
        for raw in bboxes:
            try:
                cleaned_boxes.append(entity_service.check_bbox(raw))
            except entity_service.InvalidEntity as exc:
                raise InvalidTakeoff(str(exc))
        if any(not box for box in cleaned_boxes):
            raise InvalidTakeoff("Each split box needs four normalised coordinates.")
        if len(set(tuple(box) for box in cleaned_boxes)) != len(cleaned_boxes):
            raise InvalidTakeoff("Split boxes must be distinct.")

    cleaned_parts: int | None = None
    if parts is not None:
        if isinstance(parts, bool) or not isinstance(parts, int):
            raise InvalidTakeoff("parts must be a whole number.")
        if parts < 2:
            raise InvalidTakeoff("parts must be at least 2.")
        if parts > 100:
            raise InvalidTakeoff("parts can be at most 100.")
        cleaned_parts = parts

    if cleaned_boxes is not None:
        if cleaned_parts is not None and cleaned_parts != len(cleaned_boxes):
            raise InvalidTakeoff("parts must match the number of boxes.")
        return cleaned_boxes
    if cleaned_parts is None:
        raise InvalidTakeoff("Give parts or bboxes to split an occurrence.")

    base = entity.bbox if isinstance(entity.bbox, list) and len(entity.bbox) == 4 else None
    if base is None:
        if entity.x is None or entity.y is None:
            raise InvalidTakeoff("This occurrence has no position to split.")
        base = _default_point_box(entity.x, entity.y)
    x0, y0, x1, y1 = [float(v) for v in base]
    width, height = x1 - x0, y1 - y0
    n = cleaned_parts
    boxes: list[list[float]] = []
    if width >= height:
        for index in range(n):
            a = x0 if index == 0 else round(x0 + width * index / n, 6)
            b = x1 if index == n - 1 else round(x0 + width * (index + 1) / n, 6)
            boxes.append([a, y0, b, y1])
    else:
        for index in range(n):
            a = y0 if index == 0 else round(y0 + height * index / n, 6)
            b = y1 if index == n - 1 else round(y0 + height * (index + 1) / n, 6)
            boxes.append([x0, a, x1, b])
    return boxes


@transaction.atomic
def split_entity(entity_id, parts=None, bboxes=None) -> dict:
    """Split one occurrence into N parts (the original plus N-1 new occurrences)."""
    with history.group():
        entity = _fresh_entity(entity_id)
        if entity.entity_type.category in (EntityType.Category.WALL, EntityType.Category.AREA):
            raise InvalidTakeoff("Only point occurrences (doors, windows and openings) can be split.")
        if entity.verification == _REJECTED:
            raise InvalidTakeoff("Restore the occurrence before splitting it.")
        boxes = _split_boxes(entity, parts, bboxes)
        project = entity.sheet.drawing.project

        before = history.entity_snapshot(entity)
        first = boxes[0]
        entity.bbox = first
        entity.x = round((first[0] + first[2]) / 2, 6)
        entity.y = round((first[1] + first[3]) / 2, 6)
        entity.save(update_fields=["bbox", "x", "y", "updated_at"])
        history.record(
            project,
            "takeoff.entity.split",
            entity_before=before,
            entity_after=history.entity_snapshot(entity),
        )

        new_entities: list[Entity] = []
        for box in boxes[1:]:
            cx = round((box[0] + box[2]) / 2, 6)
            cy = round((box[1] + box[3]) / 2, 6)
            created = Entity.objects.create(
                sheet=entity.sheet,
                entity_type=entity.entity_type,
                label=entity_service._auto_label(entity.entity_type, entity.sheet),
                x=cx,
                y=cy,
                bbox=box,
                source=Entity.Source.MANUAL,
                verification=_UNVERIFIED,
                tag=entity.tag,
                subtype=entity.subtype,
                attributes=copy.deepcopy(entity.attributes or {}),
                evidence=copy.deepcopy(entity.evidence or {}),
                boq_item=entity.boq_item,
                boq_assignment=entity.boq_assignment if entity.boq_item_id else "",
                notes=f"Split from {entity.reference}.",
            )
            history.record(
                project,
                "entity.create",
                entity_before=None,
                entity_after=history.entity_snapshot(created),
            )
            new_entities.append(created)

        affected = [str(entity.boq_item_id)] if entity.boq_item_id else []
        if affected:
            obj = BOQItem.objects.filter(id=entity.boq_item_id).first()
            if obj:
                obj.invalidate_verification()
            _finalize_items(affected, remove_empty=False)
        return {
            "affected_item_ids": affected,
            "entity_id": str(entity.id),
            "new_entity_ids": [str(e.id) for e in new_entities],
            "split_count": len(new_entities),
        }


# ---------------------------------------------------------------------------
# Breakdown
# ---------------------------------------------------------------------------
def _occurrence_payload(entity: Entity, ref_row: dict | None) -> dict:
    sheet = entity.sheet
    drawing = sheet.drawing
    primary = (ref_row or {}).get("primary")
    return {
        "id": str(entity.id),
        "label": entity.label,
        "reference": entity.reference,
        "tag": entity.tag,
        "type_code": entity.entity_type.code,
        "type_name": entity.entity_type.name,
        "category": entity.entity_type.category,
        "subtype": entity.subtype,
        "sheet_id": str(sheet.id),
        "sheet": sheet.display_name,
        "sheet_number": sheet.sheet_number,
        "sheet_title": sheet.title,
        "revision": sheet.revision,
        "drawing_id": str(drawing.id),
        "drawing": drawing.title or drawing.original_filename,
        "page": sheet.page_number,
        "floor": sheet.floor,
        "grid_reference": (ref_row or {}).get("grid_text") or "",
        "grid_reference_full": (ref_row or {}).get("full_text") or "",
        "grid_axis_ids": (primary or {}).get("highlight_axis_ids", []) if primary else [],
        "verification": entity.verification,
        "source": entity.source,
        "confidence": entity.confidence,
        "boq_item_id": str(entity.boq_item_id) if entity.boq_item_id else None,
        "boq_assignment": entity.boq_assignment,
        "x": entity.x,
        "y": entity.y,
        "bbox": entity.bbox or [],
        "evidence": entity.evidence or {},
        "attributes": entity.attributes or {},
        "notes": entity.notes,
        "rejection_reason": entity.rejection_reason,
        "counts_toward_quantities": sheet.counts_toward_quantities,
        "excluded": not sheet.counts_toward_quantities,
    }


def breakdown(item) -> dict:
    """Item breakdown: occurrences, per drawing/floor, grid locations and quantities."""
    item = _get_item(item)
    entities = list(
        item.entities.select_related("entity_type", "sheet__drawing")
        .order_by(
            "sheet__drawing__created_at",
            "sheet__page_number",
            "entity_type__code",
            "label",
            "created_at",
            "id",
        )
    )
    from grids.references import references_for_entities  # lazy: grids depends on core

    refs = references_for_entities(entities, include_history=False)
    ref_by_id = {row["entity_id"]: row for row in refs}

    occurrences: list[dict] = []
    rejected: list[dict] = []
    excluded: list[dict] = []
    for entity in entities:
        payload = _occurrence_payload(entity, ref_by_id.get(str(entity.id)))
        if entity.verification == _REJECTED:
            rejected.append(payload)
            continue
        eligible = is_counted_entity(entity)
        payload["excluded"] = not eligible
        occurrences.append(payload)
        if not eligible:
            excluded.append(payload)

    by_drawing: dict[str, dict] = {}
    by_floor: dict[str, dict] = {}
    grid_locations: dict[str, dict] = {}
    for payload in occurrences:
        sheet_entry = by_drawing.setdefault(
            payload["sheet_id"],
            {
                "sheet_id": payload["sheet_id"],
                "sheet": payload["sheet"],
                "sheet_number": payload["sheet_number"],
                "sheet_label": payload["sheet"],
                "sheet_title": payload["sheet_title"],
                "revision": payload["revision"],
                "drawing_id": payload["drawing_id"],
                "drawing": payload["drawing"],
                "page": payload["page"],
                "floor": payload["floor"],
                "counts_toward_quantities": payload["counts_toward_quantities"],
                "confirmed": 0,
                "pending": 0,
                "total": 0,
                "excluded": 0,
            },
        )
        if payload["excluded"]:
            # Preserved as evidence with an explicit marker; never counted in
            # the breakdown totals.
            sheet_entry["excluded"] += 1
            continue
        floor_label = payload["floor"].strip() or NOT_RECORDED_LABEL
        floor_entry = by_floor.setdefault(
            floor_label, {"floor": floor_label, "confirmed": 0, "pending": 0, "total": 0}
        )
        if payload["verification"] == _VERIFIED:
            sheet_entry["confirmed"] += 1
            floor_entry["confirmed"] += 1
        else:
            sheet_entry["pending"] += 1
            floor_entry["pending"] += 1
        sheet_entry["total"] += 1
        floor_entry["total"] += 1

        text = payload["grid_reference"].strip()
        if text:
            grid_entry = grid_locations.setdefault(
                text, {"text": text, "count": 0, "confirmed": 0, "pending": 0, "axis_ids": set()}
            )
            grid_entry["count"] += 1
            if payload["verification"] == _VERIFIED:
                grid_entry["confirmed"] += 1
            else:
                grid_entry["pending"] += 1
            grid_entry["axis_ids"].update(payload["grid_axis_ids"])

    floor_rows = sorted(
        by_floor.values(),
        key=lambda row: (row["floor"] == NOT_RECORDED_LABEL, row["floor"].casefold()),
    )
    grid_rows = []
    for text in sorted(grid_locations):
        entry = grid_locations[text]
        entry["axis_ids"] = sorted(entry["axis_ids"])
        grid_rows.append(entry)

    counts = boq_service.verification_counts(item)
    confirmed = counts["confirmed"]
    pending = counts["pending"]
    return {
        "item_id": str(item.id),
        "code": item.code,
        "description": item.description,
        "unit": item.unit,
        "origin": item.origin,
        "group_key": item.group_key,
        "description_source": item.description_source,
        "occurrences": occurrences,
        "rejected_candidates": rejected,
        "by_drawing": list(by_drawing.values()),
        "by_floor": floor_rows,
        "grid_locations": grid_rows,
        "confirmed_quantity": boq_service.quantity_str(Decimal(confirmed)),
        "pending_quantity": boq_service.quantity_str(Decimal(pending)),
        "linked_count": item.linked_count,
        "rejected_count": len(rejected),
        "quantity_adjustment": boq_service.quantity_str(item.quantity_adjustment),
        "override_quantity": boq_service.quantity_str(item.override_quantity),
        "derived_quantity": boq_service.quantity_str(item.derived_quantity),
        "effective_quantity": boq_service.quantity_str(item.effective_quantity),
        "rate": boq_service.money_str(item.rate),
        "amount": boq_service.money_str(item.amount),
        "adjustments": [boq_service.adjustment_payload(a) for a in item.adjustments.all()],
        "excluded": excluded,
        "excluded_count": len(excluded),
        "flags": list(item.flags or []),
        "verification_state": item.verification_state,
    }


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
def parse_group_by(group_by) -> list[str]:
    if group_by is None:
        return ["category", "subtype"]
    if not isinstance(group_by, str):
        raise InvalidTakeoff("group_by must be a comma-separated list of fields.")
    raw = group_by.strip()
    if not raw:
        raise InvalidTakeoff("group_by cannot be empty.")
    keys: list[str] = []
    for part in raw.split(","):
        key = part.strip().lower()
        if not key:
            raise InvalidTakeoff("group_by contains an empty field.")
        if key not in CLASSIFICATION_DIMENSIONS:
            raise InvalidTakeoff(
                f"Unknown group_by field {part.strip()!r}. Use: "
                + ", ".join(CLASSIFICATION_DIMENSIONS)
                + "."
            )
        if key not in keys:
            keys.append(key)
    return keys


def _classification_value(entity: Entity, key: str, grid_by_id: dict) -> tuple[str, str]:
    if key == "category":
        category = entity.entity_type.category
        return category, CATEGORY_LABELS.get(category, category)
    if key == "subtype":
        value = (entity.subtype or "").strip()
        return (value, value) if value else (NOT_RECORDED_KEY, NOT_RECORDED_LABEL)
    if key == "drawing":
        drawing = entity.sheet.drawing
        return str(drawing.id), (drawing.title or drawing.original_filename)
    if key == "floor":
        value = (entity.sheet.floor or "").strip()
        return (value, value) if value else (NOT_RECORDED_KEY, NOT_RECORDED_LABEL)
    if key == "grid":
        text = ((grid_by_id.get(str(entity.id)) or {}).get("grid_text") or "").strip()
        return (text, text) if text else (NOT_RECORDED_KEY, NOT_RECORDED_LABEL)
    if key == "tag":
        value = (entity.tag or "").strip()
        return (value, value) if value else (NOT_RECORDED_KEY, NOT_RECORDED_LABEL)
    attrs = confirmed_attributes(entity)
    if key == "material":
        value = (attrs.get("material") or "").strip()
        return (value, value) if value else (NOT_RECORDED_KEY, NOT_RECORDED_LABEL)
    if key == "dimensions":
        width = (attrs.get("width_mm") or "").strip()
        height = (attrs.get("height_mm") or "").strip()
        if width and height:
            value = f"{width} x {height} mm"
        elif width:
            value = f"width {width} mm"
        elif height:
            value = f"height {height} mm"
        else:
            return NOT_RECORDED_KEY, NOT_RECORDED_LABEL
        return value, value
    raise InvalidTakeoff(f"Unknown group_by field {key!r}.")


def classification(project, group_by=None) -> list[dict]:
    """Nested classification tree over non-rejected door/window/opening occurrences."""
    project = _get_project(project)
    keys = parse_group_by(group_by)
    entities = list(
        Entity.objects.filter(
            sheet__drawing__project=project,
            entity_type__category__in=GENERATED_CATEGORIES,
            sheet__counts_toward_quantities=True,
            duplicate_of__isnull=True,
        )
        .exclude(verification=_REJECTED)
        .select_related("entity_type", "sheet__drawing")
        .order_by("sheet__drawing__created_at", "sheet__page_number", "created_at", "id")
    )
    grid_by_id: dict = {}
    if "grid" in keys and entities:
        from grids.references import references_for_entities

        grid_by_id = {
            row["entity_id"]: row for row in references_for_entities(entities, include_history=False)
        }

    def sort_key(dimension: str, node: dict):
        if dimension == "category":
            return (0, CATEGORY_RANK.get(node["key"], 99), node["label"].casefold())
        return (
            1 if node["key"] == NOT_RECORDED_KEY else 0,
            node["label"].casefold(),
            node["key"],
        )

    def build(subset: list[Entity], depth: int) -> list[dict]:
        dimension = keys[depth]
        groups: dict[tuple[str, str], list[Entity]] = {}
        for entity in subset:
            pair = _classification_value(entity, dimension, grid_by_id)
            groups.setdefault(pair, []).append(entity)
        nodes: list[dict] = []
        for (key_value, label), members in groups.items():
            children = build(members, depth + 1) if depth + 1 < len(keys) else []
            nodes.append(
                {
                    "key": key_value,
                    "label": label,
                    "count": len(members),
                    "confirmed": sum(1 for e in members if e.verification == _VERIFIED),
                    "pending": sum(1 for e in members if e.verification == _UNVERIFIED),
                    "entity_ids": [str(e.id) for e in members],
                    "children": children,
                }
            )
        nodes.sort(key=lambda node: sort_key(dimension, node))
        return nodes

    return build(entities, 0)
