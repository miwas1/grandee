"""Day 5 live BOQ integration for typed (measured and manual) quantities.

One authoritative calculation path per bill row type:

* ``count``  — unchanged legacy path: counted ``Entity.boq_item`` links plus
  the explicit adjustment, or the override;
* ``length`` / ``area`` / ``volume`` — the sum of the row's contributing
  ``Measurement.net`` values converted to the row's unit, rounded once under
  the row's rounding policy, plus the adjustment, or the override;
* ``manual`` — a documented manual quantity (source text required).

Integer ``COUNTIFS`` formulas are never used for measured rows. Generation
is idempotent, preserves user descriptions, rates and manual moves, never
merges incompatible specifications and keeps unidentified quantities in an
explicit review section.
"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from core.measurement import profile as profile_rules
from core.measurement.units import display_unit, normalise_unit, quantity_type_of, UnitError
from core.models import (
    BOQEntityLink,
    BOQItem,
    BOQSection,
    Entity,
    Measurement,
    MeasurementAdjustment,
    OpeningHost,
    Project,
    RoomBoundary,
    ScheduleDiscrepancy,
    Sheet,
    WallRun,
)
from core.services import boq as boq_service
from core.services import history
from core.services import measurement_service as ms
from core.services.measurement_service import MeasurementServiceError

S = Measurement.Status
MEASURED_TYPES = ("length", "area", "volume")

SECTION_DEFS = {
    "masonry": ("MW", "Masonry and blockwork", "measured_masonry"),
    "internal_plaster": ("PL", "Internal plastering", "measured_plaster"),
    "external_render": ("RD", "External rendering", "measured_render"),
    "painting": ("PT", "Painting", "measured_painting"),
    "floor_finish": ("FF", "Floor finishes", "measured_floor"),
    "ceiling_finish": ("CF", "Ceiling finishes", "measured_ceiling"),
    "skirting": ("SK", "Skirting", "measured_skirting"),
    "custom": ("UD", "Other measured items", "measured_custom"),
    "review": ("RV", "Items requiring review", "measured_review"),
}
WORK_SECTIONS = ("masonry", "doors", "windows", "internal_plaster", "external_render", "painting",
                 "floor_finish", "ceiling_finish", "skirting", "custom")
GROUP_FIELDS = {
    "masonry": ("material", "thickness_mm", "floor", "building", "wall_type", "specification"),
    "internal_plaster": ("floor", "building"),
    "external_render": ("floor", "building"),
    "painting": ("floor", "building"),
    "floor_finish": ("finish", "floor", "building"),
    "ceiling_finish": ("finish", "floor", "building"),
    "skirting": ("floor", "building"),
    "custom": ("floor",),
    "review": ("material", "thickness_mm", "floor", "building"),
}


def section_for(work_item: str) -> str | None:
    if work_item == "room_perimeter":
        return None
    if work_item.startswith("masonry_unclassified"):
        return "review"
    if work_item in ("blockwork", "wall_volume") or work_item.startswith("masonry:"):
        return "masonry"
    if work_item in ("internal_plaster", "external_render", "floor_finish", "ceiling_finish", "skirting"):
        return work_item
    if work_item in ("internal_paint", "external_paint"):
        return "painting"
    return "custom"


def group_key(measurement: Measurement, section_key: str) -> str:
    spec = measurement.spec or {}
    parts = [f"measured|{measurement.work_item}|{measurement.unit}"]
    parts += [f"{name}={str(spec.get(name, '')).strip().lower()}" for name in GROUP_FIELDS[section_key]]
    key = "|".join(parts)
    if len(key) > 280:
        key = key[:200] + "|" + hashlib.sha1(key.encode()).hexdigest()[:16]
    return key


# ---------------------------------------------------------------------------
# Descriptions
# ---------------------------------------------------------------------------
_FIELD_RE = re.compile(r"{(\w+)}")


def describe(measurement: Measurement, rules: dict) -> str:
    spec = dict(measurement.spec or {})
    rule = rules.get(measurement.work_item) or {}
    template = rule.get("description_template")
    if not template:
        if measurement.work_item.startswith("masonry_unclassified"):
            template = "Walling — material not classified ({thickness_mm} mm){spec_suffix}"
        elif measurement.work_item.startswith("masonry:"):
            template = "{thickness_mm} mm {material} walling{spec_suffix}"
        else:
            template = measurement.work_item.replace("_", " ").capitalize() + "{spec_suffix}"
    fields = {
        "thickness_mm": spec.get("thickness_mm") or "unconfirmed thickness",
        "material": spec.get("material") or "unclassified material",
        "floor": spec.get("floor", ""),
        "wall_type": spec.get("wall_type", ""),
        "specification": spec.get("specification", ""),
        "finish": spec.get("finish", ""),
        "work_item": measurement.work_item.replace("_", " "),
        "spec_suffix": f"; {spec['specification']}" if spec.get("specification") else (f"; {spec['finish']}" if spec.get("finish") else ""),
    }
    text = _FIELD_RE.sub(lambda m: str(fields.get(m.group(1), "")), template).strip()
    if spec.get("floor"):
        text += f" — {spec['floor']}"
    return text[:500]


def verified_attributes(item: BOQItem) -> dict:
    """The only attributes an AI wording suggestion may use."""
    spec = item.spec or {}
    return {k: v for k, v in spec.items() if k in ("material", "thickness_mm", "floor", "work_item", "finish", "specification", "wall_type") and v}


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------
def _sections(project: Project, wanted: set[str]) -> dict[str, BOQSection]:
    existing = {}
    for section in project.sections.filter(generated_category__startswith="measured_"):
        for key, (_code, _title, category) in SECTION_DEFS.items():
            if section.generated_category == category:
                existing.setdefault(key, section)
    highest = project.sections.aggregate(value=Max("sort_order"))["value"]
    order = 0 if highest is None else highest + 1
    for key in SECTION_DEFS:
        if key in wanted and key not in existing:
            code, title, category = SECTION_DEFS[key]
            section = BOQSection.objects.create(project=project, code=code, title=title, sort_order=order, generated_category=category)
            history.record(project, "measured.section.create", section_after=history.section_snapshot(section))
            existing[key] = section
            order += 1
    return existing


def _next_code(section: BOQSection) -> str:
    from core.services.takeoff import _next_item_code

    return _next_item_code(section)


def _scoped_sheets(project: Project, options: dict) -> list[Sheet]:
    qs = Sheet.objects.filter(drawing__project=project).select_related("drawing")
    if options.get("drawing_ids"):
        qs = qs.filter(drawing_id__in=list(options["drawing_ids"]))
    if options.get("sheet_ids"):
        qs = qs.filter(id__in=list(options["sheet_ids"]))
    if options.get("building"):
        qs = qs.filter(building=options["building"])
    if options.get("floors"):
        qs = qs.filter(floor__in=list(options["floors"]))
    if options.get("active_revisions_only", True):
        qs = qs.filter(counts_toward_quantities=True)
    return list(qs)


def validate_options(project: Project, options: dict) -> dict:
    options = dict(options or {})
    sections = options.get("work_sections") or list(WORK_SECTIONS)
    unknown = [s for s in sections if s not in WORK_SECTIONS]
    if unknown:
        raise MeasurementServiceError(f"Unknown work sections: {', '.join(unknown)}.")
    options["work_sections"] = list(dict.fromkeys(sections))
    mode = options.get("quantity_mode", "draft")
    if mode not in ("draft", "confirmed"):
        raise MeasurementServiceError("quantity_mode must be draft or confirmed.")
    options["quantity_mode"] = mode
    if options.get("profile_id"):
        if not project.measurement_profiles.filter(id=options["profile_id"]).exists():
            raise MeasurementServiceError("Measurement profile not found in this project.", status=404)
    for key in ("drawing_ids", "sheet_ids", "floors"):
        if options.get(key) is not None and not isinstance(options[key], list):
            raise MeasurementServiceError(f"{key} must be a list.")
    return options


def _work_items_for_sections(sections: list[str]) -> set[str]:
    items = set()
    mapping = {
        "masonry": {"blockwork"},
        "internal_plaster": {"internal_plaster"},
        "external_render": {"external_render"},
        "painting": {"internal_paint", "external_paint"},
    }
    for section in sections:
        items |= mapping.get(section, set())
    return items


def _generate(project: Project, options: dict, *, by: str) -> dict:
    profile = project.measurement_profiles.filter(id=options["profile_id"]).first() if options.get("profile_id") else ms.active_profile(project)
    rules = ms.rules_for(profile)
    sections_wanted = set(options["work_sections"])
    sheets = _scoped_sheets(project, options)
    sheet_ids = {s.id for s in sheets}
    summary = {"created_items": [], "updated_items": [], "attached": 0, "skipped_unverified": [], "pending_measurements": [],
               "review_items": [], "flagged_empty_items": [], "sections": [], "counts": None, "options": options}
    # 1. Doors and windows: the unchanged Day 3 count path.
    if {"doors", "windows"} & sections_wanted:
        from core.services import takeoff

        # Only the chosen categories are generated. Unclassified openings are
        # generated only when both doors and windows are chosen, so choosing
        # doors alone can never place windows (or openings) in the bill.
        categories = [c for c, key in (("door", "doors"), ("window", "windows")) if key in sections_wanted]
        if {"doors", "windows"} <= sections_wanted:
            categories.append("opening")
        summary["counts"] = takeoff.generate_bill(project, sheet_ids=[str(s) for s in sheet_ids], categories=categories)
    # 2. Walls -> blockwork and face finishes.
    work_items = _work_items_for_sections(list(sections_wanted))
    user_finishes = [k for k, v in rules.items() if v.get("basis") == "face" and k not in profile_rules.DEFAULT_RULES]
    if "custom" in sections_wanted:
        work_items |= set(user_finishes)
    walls = WallRun.objects.filter(sheet_id__in=sheet_ids, status=WallRun.Status.CONFIRMED).select_related("sheet__drawing")
    if work_items:
        for wall in walls:
            ms.ensure_wall_measurements(wall, work_items=sorted(work_items), profile=profile)
    # 3. Rooms -> floor, ceiling and skirting.
    if {"floor_finish", "ceiling_finish", "skirting"} & sections_wanted:
        boundaries = RoomBoundary.objects.filter(project=project).exclude(status=RoomBoundary.Status.SUPERSEDED)
        boundaries = [b for b in boundaries if b.sheet_id is None or b.sheet_id in sheet_ids]
        if options.get("floors"):
            boundaries = [b for b in boundaries if b.floor in options["floors"]]
        for boundary in boundaries:
            if options["quantity_mode"] == "confirmed" and boundary.status != RoomBoundary.Status.CONFIRMED:
                continue
            ms.ensure_room_measurements(boundary, profile=profile)
    # 4. Group measurements into bill rows by specification.
    candidates = (
        project.measurements.exclude(status__in=[S.SUPERSEDED, S.EXCLUDED]).filter(include_in_boq=True)
        .select_related("boq_item__section", "sheet")
        .order_by("created_at", "id")
    )
    needed = set()
    planned = []
    for m in candidates:
        if m.sheet_id is not None and m.sheet_id not in sheet_ids:
            continue
        key = section_for(m.work_item)
        if key is None:
            continue
        gate = key
        if key == "review":
            gate = "masonry"
        if gate not in sections_wanted:
            continue
        if options["quantity_mode"] == "confirmed" and m.status != S.VERIFIED:
            summary["skipped_unverified"].append({"id": str(m.id), "label": m.reference, "status": m.status})
            continue
        if m.boq_item_id and (m.boq_item.origin == BOQItem.Origin.MANUAL or not m.boq_item.section.generated_category.startswith("measured_")):
            continue  # a reviewer placed it manually; never moved silently
        needed.add(key)
        planned.append((m, key))
    sections = _sections(project, needed)
    summary["sections"] = [{"key": k, "id": str(s.id), "code": s.code, "title": s.title} for k, s in sections.items() if k in needed]
    touched: set[str] = set()
    moves: dict = {}
    previous_items: set = set()
    for m, key in planned:
        section = sections[key]
        gkey = group_key(m, key)
        item = section.items.filter(origin=BOQItem.Origin.GENERATED, group_key=gkey).first()
        if item is None:
            item = BOQItem.objects.create(
                section=section,
                code=_next_code(section),
                description=describe(m, rules),
                unit=m.unit,
                quantity_type=m.quantity_type,
                rate=None,
                sort_order=(section.items.aggregate(v=Max("sort_order"))["v"] or 0) + 1,
                origin=BOQItem.Origin.GENERATED,
                group_key=gkey,
                description_source=BOQItem.DescriptionSource.GENERATED,
                spec={**{k: v for k, v in (m.spec or {}).items() if k != "zone_index"}, "work_item": m.work_item},
                rounding=(rules.get(m.work_item) or {}).get("rounding") or {},
                flags=["review_required"] if key == "review" else [],
            )
            history.record(project, "measured.item.create", item_after=history.item_snapshot(item))
            summary["created_items"].append(str(item.id))
        elif item.description_source == BOQItem.DescriptionSource.GENERATED:
            new_description = describe(m, rules)
            if new_description != item.description:
                before = history.item_snapshot(item)
                item.description = new_description
                item.save(update_fields=["description", "updated_at"])
                history.record(project, "measured.item.describe", item_before=before, item_after=history.item_snapshot(item))
        if m.boq_item_id != item.id:
            moves.setdefault(item.id, (item, []))[1].append(m)
            if m.boq_item_id:
                previous_items.add(m.boq_item_id)
            summary["attached"] += 1
            if str(item.id) not in summary["created_items"]:
                summary["updated_items"].append(str(item.id))
        if m.net is None:
            summary["pending_measurements"].append({"id": str(m.id), "label": m.reference, "missing": m.missing_inputs})
        if key == "review":
            summary["review_items"].append(str(item.id))
        touched.add(str(item.id))
    # One undoable snapshot per bill row rather than per measurement.
    previous_snapshots = {pid: history.item_snapshot(row) for pid, row in ((r.id, r) for r in BOQItem.objects.filter(id__in=previous_items))}
    for item_id, (item, rows) in moves.items():
        before = history.item_snapshot(item)
        Measurement.objects.filter(id__in=[m.id for m in rows]).update(boq_item=item, updated_at=timezone.now())
        history.record(project, "measured.attach", item_before=before, item_after=history.item_snapshot(item))
    for pid, before in previous_snapshots.items():
        row = BOQItem.objects.filter(id=pid).first()
        if row is not None and str(pid) not in {str(k) for k in moves}:
            history.record(project, "measured.detach", item_before=before, item_after=history.item_snapshot(row))
        if row is not None:
            touched.add(str(pid))
    # 5. Generated measured rows that lost every measurement are flagged, never deleted.
    for item in BOQItem.objects.filter(section__project=project, section__generated_category__startswith="measured_", origin=BOQItem.Origin.GENERATED):
        has = item.measurements.exclude(status__in=[S.SUPERSEDED, S.EXCLUDED]).exists()
        flags = [f for f in (item.flags or []) if f != "no_contributing_measurements"]
        if not has:
            flags.append("no_contributing_measurements")
            summary["flagged_empty_items"].append(str(item.id))
        if flags != (item.flags or []):
            item.flags = flags
            item.save(update_fields=["flags", "updated_at"])
    for item_id in touched:
        item = BOQItem.objects.filter(id=item_id).first()
        if item is not None:
            sync_derived_links(item)
            item.invalidate_verification()
    summary["updated_items"] = sorted(set(summary["updated_items"]))
    summary["review_items"] = sorted(set(summary["review_items"]))
    return summary


def generate(project: Project, options: dict | None = None, *, by: str = "") -> dict:
    ms.require_enabled()
    options = validate_options(project, options or {})
    if options.get("dry_run"):
        result = {}

        def run():
            Project.objects.select_for_update(no_key=True).get(pk=project.pk)
            result.update(_generate(project, options, by=by))
            return result

        report = ms.preview(project, run)
        report["summary"] = result
        report["dry_run"] = True
        return report
    with transaction.atomic(), history.group():
        Project.objects.select_for_update(no_key=True).get(pk=project.pk)
        summary = _generate(project, options, by=by)
    summary["dry_run"] = False
    summary["boq"] = boq_service.project_boq(project)
    return summary


def sync_derived_links(item: BOQItem) -> None:
    """Mirror measurement contributions as typed BOQEntityLink rows (derived origin)."""
    BOQEntityLink.objects.filter(item=item, origin=BOQEntityLink.Origin.DERIVED).delete()
    if not item.is_measured:
        return
    measured = list(
        Measurement.objects.filter(boq_item=item, include_in_boq=True).exclude(status__in=[S.SUPERSEDED, S.EXCLUDED])
        .select_related("wall_run").prefetch_related("adjustments")
    )
    adjustments = [(m, adj) for m in measured for adj in m.adjustments.all()
                   if adj.kind == MeasurementAdjustment.Kind.DEDUCTION and adj.occurrence_id]
    existing_entities = set(Entity.objects.filter(id__in={adj.occurrence_id for _m, adj in adjustments}).values_list("id", flat=True))
    taken = set(BOQEntityLink.objects.filter(item=item).values_list("occurrence_id", "role", "face", "scope"))
    rows = []

    def add(occurrence_id, role, face, scope, wall_run_id, metadata):
        key = (occurrence_id, role, face, scope)
        if key in taken:
            return
        taken.add(key)
        rows.append(BOQEntityLink(item=item, occurrence_id=occurrence_id, role=role, face=face, scope=scope,
                                  wall_run_id=wall_run_id, origin=BOQEntityLink.Origin.DERIVED, metadata=metadata))

    for m in measured:
        if m.wall_run_id and m.wall_run and m.wall_run.source_entity_id:
            add(m.wall_run.source_entity_id, BOQEntityLink.Role.MEASUREMENT, m.face or BOQEntityLink.Face.NONE,
                BOQEntityLink.Scope.WALL, m.wall_run_id, {"measurement_id": str(m.id)})
    for m, adj in adjustments:
        if adj.occurrence_id not in existing_entities:
            continue
        add(adj.occurrence_id, BOQEntityLink.Role.DEDUCTION, adj.face or BOQEntityLink.Face.BOTH,
            BOQEntityLink.Scope.ROOM if m.room_boundary_id else BOQEntityLink.Scope.WALL, adj.wall_run_id,
            {"measurement_id": str(m.id), "adjustment_id": str(adj.id), "status": adj.status})
    BOQEntityLink.objects.bulk_create(rows)


# ---------------------------------------------------------------------------
# Typed row editing
# ---------------------------------------------------------------------------
@transaction.atomic
def update_typed_fields(item: BOQItem, data: dict, *, by: str = "") -> BOQItem:
    item = BOQItem.objects.select_for_update().get(pk=item.pk)
    before = history.item_snapshot(item)
    if "quantity_type" in data:
        qtype = data["quantity_type"]
        if qtype not in BOQItem.QuantityType.values:
            raise MeasurementServiceError("Unknown quantity type.")
        if qtype != item.quantity_type:
            if item.quantity_type == "count" and item.entities.exists():
                raise MeasurementServiceError("Unlink the counted occurrences before changing this row to a measured or manual quantity.", status=409)
            if item.is_measured and item.measurements.exists() and qtype not in MEASURED_TYPES:
                raise MeasurementServiceError("Detach the measurements before changing this row's quantity type.", status=409)
            item.quantity_type = qtype
            if qtype in MEASURED_TYPES and quantity_type_of_unit(item.unit) != qtype:
                item.unit = {"length": "m", "area": "m2", "volume": "m3"}[qtype]
    if "unit" in data and item.is_measured:
        try:
            unit = normalise_unit(data["unit"])
        except UnitError as exc:
            raise MeasurementServiceError(str(exc))
        if quantity_type_of(unit) != item.quantity_type:
            raise MeasurementServiceError(f"A {item.quantity_type} row needs a {item.quantity_type} unit.", code="incompatible_units")
        item.unit = unit
    if "manual_quantity" in data:
        if item.quantity_type != BOQItem.QuantityType.MANUAL:
            raise MeasurementServiceError("Set quantity_type to manual before entering a documented manual quantity.", status=409)
        value = boq_service.parse_decimal(data["manual_quantity"], "manual_quantity", allow_negative=False)
        source = (data.get("manual_source") if data.get("manual_source") is not None else item.manual_source or "").strip()
        if value is not None and not source:
            raise MeasurementServiceError("A documented source is required for a manual quantity (for example: 'Site measure 12 Dec, A. Bello').")
        item.manual_quantity = value
        item.manual_source = source[:300]
    elif "manual_source" in data:
        item.manual_source = (data["manual_source"] or "").strip()[:300]
    if "row_kind" in data:
        if data["row_kind"] not in BOQItem.RowKind.values:
            raise MeasurementServiceError("Unknown row kind.")
        if data["row_kind"] != BOQItem.RowKind.ITEM and (item.entities.exists() or item.measurements.exists()):
            raise MeasurementServiceError("A row with linked quantities cannot become a heading or note.", status=409)
        item.row_kind = data["row_kind"]
    if "excluded" in data:
        item.excluded = bool(data["excluded"])
    if "rounding" in data:
        rounding = data["rounding"] or {}
        try:
            from core.measurement.rounding import RoundingPolicy

            item.rounding = RoundingPolicy.from_dict(rounding, item.unit).as_dict()
        except (ValueError, TypeError) as exc:
            raise MeasurementServiceError(str(exc))
    item.save()
    after = history.item_snapshot(item)
    if after != before:
        history.record(item.section.project, "bill.update.typed", item_before=before, item_after=after)
        item.invalidate_verification()
    return item


def quantity_type_of_unit(unit: str) -> str | None:
    try:
        return quantity_type_of(unit)
    except UnitError:
        return None


@transaction.atomic
def attach_measurements(item: BOQItem, measurement_ids: list[str], *, by: str = "") -> BOQItem:
    if not item.is_measured:
        raise MeasurementServiceError("Only length, area or volume rows take measurements.", status=409)
    project = item.section.project
    rows = list(Measurement.objects.filter(id__in=measurement_ids, project=project))
    if len(rows) != len(set(measurement_ids)):
        raise MeasurementServiceError("Some measurements were not found in this project.", status=404)
    with history.group():
        affected = {str(item.id)}
        for m in rows:
            if m.quantity_type != item.quantity_type:
                raise MeasurementServiceError(
                    f"Incompatible units: {m.reference} is {display_unit(m.unit)} but the row is {display_unit(item.unit)}.",
                    code="incompatible_units",
                )
            if m.boq_item_id and m.boq_item_id != item.id:
                old = m.boq_item
                before_old = history.item_snapshot(old)
                m.boq_item = None
                m.save(update_fields=["boq_item", "updated_at"])
                history.record(project, "measured.detach", item_before=before_old, item_after=history.item_snapshot(old))
                affected.add(str(old.id))
            before = history.item_snapshot(item)
            m.boq_item = item
            m.save(update_fields=["boq_item", "updated_at"])
            history.record(project, "measured.attach", item_before=before, item_after=history.item_snapshot(item))
    for item_id in affected:
        row = BOQItem.objects.get(id=item_id)
        sync_derived_links(row)
        row.invalidate_verification()
    return BOQItem.objects.get(pk=item.pk)


@transaction.atomic
def detach_measurements(item: BOQItem, measurement_ids: list[str], *, by: str = "") -> BOQItem:
    project = item.section.project
    with history.group():
        before = history.item_snapshot(item)
        Measurement.objects.filter(id__in=measurement_ids, boq_item=item).update(boq_item=None)
        history.record(project, "measured.detach", item_before=before, item_after=history.item_snapshot(item))
    sync_derived_links(item)
    item.invalidate_verification()
    return BOQItem.objects.get(pk=item.pk)


@transaction.atomic
def split_measured_item(item: BOQItem, measurement_ids: list[str], *, by: str = "") -> dict:
    if not item.is_measured:
        raise MeasurementServiceError("Use the count split for count rows.", status=409)
    if not measurement_ids:
        raise MeasurementServiceError("Choose the measurements to move to the new row.")
    ids = set(str(v) for v in item.measurements.values_list("id", flat=True))
    if not set(measurement_ids) <= ids:
        raise MeasurementServiceError("Only this row's measurements can be split off.", status=409)
    if set(measurement_ids) == ids:
        raise MeasurementServiceError("Leave at least one measurement on the original row.", status=409)
    project = item.section.project
    with history.group():
        new = BOQItem.objects.create(
            section=item.section, code=_next_code(item.section), description=f"{item.description} (split)"[:500], unit=item.unit,
            quantity_type=item.quantity_type, rate=item.rate, sort_order=item.sort_order + 1, origin=BOQItem.Origin.MANUAL,
            description_source=BOQItem.DescriptionSource.USER, spec=item.spec, rounding=item.rounding,
        )
        history.record(project, "measured.split.create", item_after=history.item_snapshot(new))
        before = history.item_snapshot(item)
        before_new = history.item_snapshot(new)
        Measurement.objects.filter(id__in=measurement_ids).update(boq_item=new)
        history.record(project, "measured.split.move", item_before=before, item_after=history.item_snapshot(item))
        history.record(project, "measured.split.move", item_before=before_new, item_after=history.item_snapshot(new))
    for row in (item, new):
        sync_derived_links(row)
        row.invalidate_verification()
    return {"original": boq_service.item_payload(BOQItem.objects.get(pk=item.pk)), "new": boq_service.item_payload(new)}


@transaction.atomic
def merge_measured_items(target: BOQItem, source_ids: list[str], *, by: str = "") -> dict:
    project = target.section.project
    sources = list(BOQItem.objects.filter(id__in=source_ids, section__project=project).exclude(id=target.id))
    if len(sources) != len(set(source_ids) - {str(target.id)}):
        raise MeasurementServiceError("Some rows were not found in this project.", status=404)
    for row in sources:
        if row.quantity_type != target.quantity_type or (target.is_measured and quantity_type_of_unit(row.unit) != quantity_type_of_unit(target.unit)):
            raise MeasurementServiceError(
                f"Row {row.code or row.id} has a different quantity type or unit; incompatible rows are never merged.", status=409,
                code="incompatible_units",
            )
        if (row.spec or {}).get("material", "") != (target.spec or {}).get("material", "") or (row.spec or {}).get("thickness_mm", "") != (target.spec or {}).get("thickness_mm", ""):
            raise MeasurementServiceError(
                f"Row {row.code or row.id} has a different material or thickness; incompatible specifications are never merged.", status=409,
                code="incompatible_specification",
            )
    with history.group():
        for row in sources:
            # Snapshot the source before its measurements move so undo restores them.
            snapshot = history.item_snapshot(row)
            before_t = history.item_snapshot(target)
            Measurement.objects.filter(boq_item=row).update(boq_item=target)
            history.record(project, "measured.merge.move", item_before=before_t, item_after=history.item_snapshot(target))
            history.record(project, "measured.merge.delete", item_before=snapshot, item_after=None)
            row.delete()
    sync_derived_links(target)
    target.invalidate_verification()
    return {"item": boq_service.item_payload(BOQItem.objects.get(pk=target.pk)), "merged": [str(r.id) for r in sources]}


@transaction.atomic
def insert_row(section: BOQSection, data: dict, *, by: str = "") -> dict:
    kind = data.get("row_kind", BOQItem.RowKind.ITEM)
    if kind not in BOQItem.RowKind.values:
        raise MeasurementServiceError("Unknown row kind.")
    qtype = data.get("quantity_type", "count")
    if qtype not in BOQItem.QuantityType.values:
        raise MeasurementServiceError("Unknown quantity type.")
    position = data.get("position")
    items = list(section.items.order_by("sort_order", "created_at"))
    if position is None or not isinstance(position, int) or position > len(items):
        position = len(items)
    if position < 0:
        raise MeasurementServiceError("position must be zero or more.")
    unit = data.get("unit") or {"length": "m", "area": "m2", "volume": "m3"}.get(qtype, "No.")
    if qtype in MEASURED_TYPES:
        try:
            unit = normalise_unit(unit)
        except UnitError as exc:
            raise MeasurementServiceError(str(exc))
        if quantity_type_of(unit) != qtype:
            raise MeasurementServiceError("The unit does not match the quantity type.", code="incompatible_units")
    project = section.project
    with history.group():
        for index, row in enumerate(items):
            new_order = index if index < position else index + 1
            if row.sort_order != new_order:
                before = history.item_snapshot(row)
                row.sort_order = new_order
                row.save(update_fields=["sort_order", "updated_at"])
                history.record(project, "bill.reorder", item_before=before, item_after=history.item_snapshot(row))
        item = BOQItem.objects.create(
            section=section, code="" if kind != BOQItem.RowKind.ITEM else _next_code(section),
            description=(data.get("description") or "").strip()[:500], unit=unit, quantity_type=qtype, row_kind=kind,
            sort_order=position, origin=BOQItem.Origin.MANUAL,
        )
        history.record(project, "bill.insert", item_after=history.item_snapshot(item))
    return boq_service.item_payload(item)


@transaction.atomic
def duplicate_row(item: BOQItem, *, by: str = "") -> dict:
    """Copy wording, unit, rate and type. Quantities are never duplicated."""
    project = item.section.project
    with history.group():
        for row in item.section.items.filter(sort_order__gt=item.sort_order):
            before = history.item_snapshot(row)
            row.sort_order += 1
            row.save(update_fields=["sort_order", "updated_at"])
            history.record(project, "bill.reorder", item_before=before, item_after=history.item_snapshot(row))
        copy = BOQItem.objects.create(
            section=item.section, code=_next_code(item.section) if item.row_kind == BOQItem.RowKind.ITEM else "",
            description=item.description, unit=item.unit, rate=item.rate, quantity_type=item.quantity_type, row_kind=item.row_kind,
            sort_order=item.sort_order + 1, origin=BOQItem.Origin.MANUAL, description_source=BOQItem.DescriptionSource.USER,
            spec=item.spec, rounding=item.rounding,
        )
        history.record(project, "bill.duplicate", item_after=history.item_snapshot(copy))
    return boq_service.item_payload(copy)


@transaction.atomic
def move_row(item: BOQItem, *, section_id=None, position: int) -> dict:
    project = item.section.project
    target = item.section
    if section_id and str(section_id) != str(item.section_id):
        target = BOQSection.objects.filter(id=section_id, project=project).first()
        if target is None:
            raise MeasurementServiceError("Section not found.", status=404)
    rows = [r for r in target.items.order_by("sort_order", "created_at") if r.id != item.id]
    position = max(0, min(int(position), len(rows)))
    rows.insert(position, item)
    with history.group():
        for index, row in enumerate(rows):
            if row.sort_order != index or row.section_id != target.id:
                before = history.item_snapshot(row)
                row.sort_order = index
                row.section = target
                row.save(update_fields=["sort_order", "section", "updated_at"])
                history.record(project, "bill.move", item_before=before, item_after=history.item_snapshot(row))
    return boq_service.project_boq(project)


@transaction.atomic
def renumber_section(section: BOQSection) -> dict:
    """Automatic item numbering: <section code>.<nn> in display order (headings skipped)."""
    project = section.project
    prefix = (section.code or "").strip() or "X"
    number = 0
    with history.group():
        for row in section.items.order_by("sort_order", "created_at"):
            if row.row_kind != BOQItem.RowKind.ITEM:
                continue
            number += 1
            code = f"{prefix}.{number:02d}"
            if row.code != code:
                before = history.item_snapshot(row)
                row.code = code
                row.save(update_fields=["code", "updated_at"])
                history.record(project, "bill.renumber", item_before=before, item_after=history.item_snapshot(row))
    return boq_service.project_boq(project)


@transaction.atomic
def regenerate_descriptions(project: Project) -> dict:
    """Refresh generated wording; user-edited descriptions are never rewritten."""
    rules = ms.rules_for(ms.active_profile(project))
    changed = []
    kept = []
    for item in BOQItem.objects.filter(section__project=project, quantity_type__in=MEASURED_TYPES):
        if item.description_source == BOQItem.DescriptionSource.USER:
            kept.append(str(item.id))
            continue
        first = item.measurements.exclude(status=S.SUPERSEDED).order_by("created_at").first()
        if first is None:
            continue
        text = describe(first, rules)
        if text != item.description:
            before = history.item_snapshot(item)
            item.description = text
            item.save(update_fields=["description", "updated_at"])
            history.record(project, "measured.item.describe", item_before=before, item_after=history.item_snapshot(item))
            changed.append(str(item.id))
    return {"changed": changed, "kept_user_wording": kept}


# ---------------------------------------------------------------------------
# Contributions (drawing element <-> bill rows)
# ---------------------------------------------------------------------------
def _item_ref(item: BOQItem | None) -> dict | None:
    if item is None:
        return None
    return {"id": str(item.id), "code": item.code, "description": item.description, "section": item.section.title,
            "unit": item.unit, "quantity_type": item.quantity_type}


def contributions_for_entity(entity: Entity) -> dict:
    """Every relationship that actually exists for one physical occurrence."""
    from core.models import is_counted_entity

    rows = []
    if entity.boq_item_id:
        rows.append({
            "role": "count",
            "label": "Physical occurrence count",
            "item": _item_ref(entity.boq_item),
            "quantity": "1" if is_counted_entity(entity) else "0",
            "unit": "No.",
            "status": entity.verification,
            "counts": is_counted_entity(entity),
        })
    adjustments = (
        MeasurementAdjustment.objects.filter(occurrence_id=entity.id)
        .select_related("measurement__boq_item__section", "measurement__wall_run")
        .order_by("measurement__work_item", "face")
    )
    for adj in adjustments:
        m = adj.measurement
        if m.status == S.SUPERSEDED:
            continue
        role = {"door_interruption": "skirting_interruption"}.get(adj.rule, f"{m.work_item}_deduction")
        rows.append({
            "role": role,
            "label": f"{m.work_item.replace('_', ' ').capitalize()} deduction" + (f" (face {adj.face.upper()})" if adj.face else ""),
            "measurement_id": str(m.id),
            "measurement_label": m.reference,
            "adjustment_id": str(adj.id),
            "item": _item_ref(m.boq_item),
            "quantity": ms._d(adj.quantity),
            "unit": adj.unit,
            "status": adj.status,
            "face": adj.face,
            "counts": False,
        })
    walls = []
    if entity.entity_type.category == "wall":
        for wall in entity.wall_runs.all():
            walls.append(str(wall.id))
            for m in wall.measurements.exclude(status=S.SUPERSEDED):
                rows.append({
                    "role": "measurement",
                    "label": m.reference,
                    "measurement_id": str(m.id),
                    "item": _item_ref(m.boq_item),
                    "quantity": ms._d(m.net),
                    "unit": m.unit,
                    "status": m.status,
                    "face": m.face,
                    "counts": False,
                })
    hosts = OpeningHost.objects.filter(occurrence_id=entity.id).exclude(status=OpeningHost.Status.DETACHED)
    return {
        "occurrence_id": str(entity.id),
        "reference": entity.reference,
        "category": entity.entity_type.category,
        "physical_count": 1,
        "note": "One physical occurrence; deductions are measurement contributions, never extra occurrences.",
        "hosted_on": [{"wall_run_id": str(h.wall_run_id), "faces": h.affects_faces, "status": h.status} for h in hosts],
        "wall_run_ids": walls,
        "contributions": rows,
    }


def contributions_for_wall(wall: WallRun) -> dict:
    rows = []
    for m in wall.measurements.exclude(status=S.SUPERSEDED).select_related("boq_item__section"):
        rows.append({"role": "measurement", "label": m.reference, "measurement_id": str(m.id), "item": _item_ref(m.boq_item),
                     "quantity": ms._d(m.net), "unit": m.unit, "status": m.status, "face": m.face, "work_item": m.work_item})
    return {"wall_run_id": str(wall.id), "reference": wall.reference, "contributions": rows}


def item_breakdown(item: BOQItem) -> dict:
    measured = list(item.measurements.select_related("wall_run", "room_boundary", "sheet").order_by("created_at"))
    return {
        "item": boq_service.item_payload(BOQItem.objects.get(pk=item.pk)),
        "measurements": [ms.measurement_payload(m) for m in measured],
        "formula": "Quantity = Σ contributing net quantities (converted to the row unit, rounded once) + adjustment, unless overridden.",
    }


# ---------------------------------------------------------------------------
# Central review panel and export gates
# ---------------------------------------------------------------------------
def review_panel(project: Project) -> dict:
    groups: dict[str, list] = {key: [] for key in (
        "unverified_entities", "unverified_measurements", "missing_dimensions", "schedule_discrepancies",
        "unapproved_deductions", "unclassified_materials", "unsupported_quantities", "missing_drawing_references",
    )}
    for entity in Entity.objects.filter(sheet__drawing__project=project, verification=Entity.Verification.UNVERIFIED,
                                        sheet__counts_toward_quantities=True).select_related("sheet", "entity_type")[:500]:
        groups["unverified_entities"].append({"target": {"type": "entity", "id": str(entity.id)}, "sheet_id": str(entity.sheet_id),
                                              "message": f"{entity.reference} ({entity.entity_type.name}) is not verified."})
    measurements = project.measurements.exclude(status__in=[S.SUPERSEDED, S.EXCLUDED]).select_related("boq_item", "wall_run")
    for m in measurements:
        target = {"type": "measurement", "id": str(m.id)}
        if m.net is None:
            groups["missing_dimensions"].append({"target": target, "sheet_id": str(m.sheet_id) if m.sheet_id else None,
                                                 "item_id": str(m.boq_item_id) if m.boq_item_id else None,
                                                 "message": f"{m.reference}: pending — missing {', '.join(m.missing_inputs) or 'inputs'}."})
        elif m.status != S.VERIFIED:
            groups["unverified_measurements"].append({"target": target, "sheet_id": str(m.sheet_id) if m.sheet_id else None,
                                                      "item_id": str(m.boq_item_id) if m.boq_item_id else None,
                                                      "message": f"{m.reference}: {m.get_status_display().lower()}."})
        if m.work_item.startswith("masonry_unclassified"):
            groups["unclassified_materials"].append({"target": {"type": "wall", "id": str(m.wall_run_id)}, "sheet_id": str(m.sheet_id) if m.sheet_id else None,
                                                     "message": f"{m.wall_run.reference if m.wall_run else m.reference}: wall material not classified."})
        if m.sheet_id is None and m.room_boundary_id is None and m.kind != "custom":
            groups["missing_drawing_references"].append({"target": target, "message": f"{m.reference} has no drawing reference."})
        if m.kind == "custom" and not m.inputs.exclude(source_kind="measurement").exclude(note="").exists() and m.inputs.exclude(source_kind="measurement").exists():
            groups["missing_drawing_references"].append({"target": target, "message": f"{m.reference}: manual inputs have no documented source."})
    for adj in MeasurementAdjustment.objects.filter(measurement__project=project, status__in=["proposed", "stale"]).exclude(
        measurement__status__in=[S.SUPERSEDED, S.EXCLUDED]
    ).select_related("measurement"):
        groups["unapproved_deductions"].append({
            "target": {"type": "adjustment", "id": str(adj.id), "measurement_id": str(adj.measurement_id)},
            "message": f"{adj.measurement.reference}: {adj.label or adj.rule} is {adj.status}" + (f" ({adj.stale_reason})" if adj.stale_reason else "") + ".",
        })
    for disc in ScheduleDiscrepancy.objects.filter(pair__project=project, status__in=["open", "ambiguous"]).select_related("pair"):
        groups["schedule_discrepancies"].append({"target": {"type": "discrepancy", "id": str(disc.id)},
                                                 "message": f"Schedule {disc.mark_key}: plan {disc.plan_count} vs schedule {disc.schedule_count if disc.schedule_count is not None else 'unknown'} ({disc.status})."})
    for item in BOQItem.objects.filter(section__project=project, row_kind=BOQItem.RowKind.ITEM, excluded=False).prefetch_related("measurements"):
        target = {"type": "item", "id": str(item.id)}
        if item.is_measured and not item.contributing_measurements():
            groups["unsupported_quantities"].append({"target": target, "message": f"{item.code or 'Row'}: measured row has no contributing measurement."})
        if item.quantity_type == BOQItem.QuantityType.MANUAL and (item.manual_quantity is None or not item.manual_source):
            groups["unsupported_quantities"].append({"target": target, "message": f"{item.code or 'Row'}: manual quantity without a documented source."})
        if item.quantity_type == BOQItem.QuantityType.COUNT and item.unit.strip().lower() in ("m", "m2", "m²", "m3", "m³"):
            groups["unsupported_quantities"].append({"target": target, "message": f"{item.code or 'Row'}: a count row cannot carry a measured unit ({item.unit})."})
        if item.override_quantity is not None and not item.override_reason:
            groups["unsupported_quantities"].append({"target": target, "message": f"{item.code or 'Row'}: override without a reason."})
    for wall in WallRun.objects.filter(sheet__drawing__project=project, status=WallRun.Status.CONFIRMED).select_related("sheet"):
        if (wall.sheet.revision or "") != (wall.sheet_revision or "") and not (wall.metadata or {}).get("superseded_by_split"):
            groups["unverified_measurements"].append({
                "target": {"type": "wall", "id": str(wall.id)}, "sheet_id": str(wall.sheet_id),
                "message": (f"{wall.reference}: sheet revision changed from {wall.sheet_revision or '(blank)'} to "
                            f"{wall.sheet.revision or '(blank)'} since this wall was confirmed; re-check its dimensions and measurements."),
            })
        if not wall.material_confirmed and not (wall.metadata or {}).get("superseded_by_split") and not wall.measurements.exists():
            groups["unclassified_materials"].append({"target": {"type": "wall", "id": str(wall.id)}, "sheet_id": str(wall.sheet_id),
                                                     "message": f"{wall.reference}: confirm the wall material and thickness."})
    total = sum(len(v) for v in groups.values())
    return {
        "groups": groups,
        "counts": {k: len(v) for k, v in groups.items()},
        "total": total,
        "note": "Application-level review status only; this is not professional certification.",
    }


# ---------------------------------------------------------------------------
# Day 6: bulk review through the existing per-object services
# ---------------------------------------------------------------------------
def bulk_approve_adjustments(project: Project, ids: list[str] | None = None, *, by: str = "") -> dict:
    """Approve proposed deductions one by one (each keeps its own approval log entry).

    Adjustments that cannot be approved (stale source, missing dimensions,
    pending gross) are skipped with the service's reason, never forced.
    """
    qs = MeasurementAdjustment.objects.filter(measurement__project=project, status="proposed").exclude(
        measurement__status__in=[S.SUPERSEDED, S.EXCLUDED]
    ).select_related("measurement").order_by("measurement__work_item", "created_at")
    if ids:
        qs = qs.filter(id__in=ids)
    approved, skipped = [], []
    for adj in list(qs):
        try:
            with transaction.atomic():
                ms.approve_adjustment(adj, by=by, reason="Bulk approval from the review panel")
            approved.append(str(adj.id))
        except MeasurementServiceError as exc:
            skipped.append({"id": str(adj.id), "label": f"{adj.measurement.reference}: {adj.label or adj.rule}", "reason": str(exc)})
    return {"approved": len(approved), "approved_ids": approved, "skipped": skipped}


def bulk_verify_measurements(project: Project, ids: list[str] | None = None, *, by: str = "") -> dict:
    qs = project.measurements.exclude(status__in=[S.SUPERSEDED, S.EXCLUDED, S.VERIFIED]).order_by("work_item", "created_at")
    if ids:
        qs = qs.filter(id__in=ids)
    verified, skipped = [], []
    for m in list(qs):
        try:
            with transaction.atomic():
                ms.verify_measurement(m, by=by)
            verified.append(str(m.id))
        except MeasurementServiceError as exc:
            skipped.append({"id": str(m.id), "label": m.reference, "reason": str(exc)})
    return {"verified": len(verified), "verified_ids": verified, "skipped": skipped}


def bulk_verify_items(project: Project, ids: list[str] | None = None) -> dict:
    """Verify bill rows whose evidence is already fully verified; explain every skip."""
    qs = boq_service.annotated_items(BOQItem.objects.filter(section__project=project, row_kind=BOQItem.RowKind.ITEM, excluded=False))
    if ids:
        qs = qs.filter(id__in=ids)
    verified, skipped = [], []
    for item in qs.prefetch_related("measurements").order_by("section__sort_order", "sort_order"):
        label = item.code or item.description[:40] or str(item.id)[:8]
        reason = ""
        if item.verification_state == "verified":
            continue
        if item.quantity_type == BOQItem.QuantityType.COUNT:
            if item.__dict__.get("pending_total"):
                reason = f"{item.pending_total} occurrence(s) are not verified yet"
            elif "conflicting_specification" in (item.flags or []):
                reason = "conflicting specification"
        elif item.is_measured:
            measured = item.contributing_measurements()
            if not measured:
                reason = "no contributing measurement"
            elif any(m.net is None for m in measured):
                reason = "a measurement is pending"
            elif any(m.status != S.VERIFIED for m in measured):
                reason = "a measurement is not verified yet"
        elif item.manual_quantity is None or not item.manual_source:
            reason = "manual quantity needs a value and a documented source"
        if reason:
            skipped.append({"id": str(item.id), "label": label, "reason": reason})
            continue
        boq_service.verify_item(item)
        verified.append(str(item.id))
    return {"verified": len(verified), "verified_ids": verified, "skipped": skipped}


def export_blockers(project: Project) -> list[str]:
    """Reviewed-export blockers for typed quantities (draft export is never blocked)."""
    reasons = []
    for item in BOQItem.objects.filter(section__project=project, row_kind=BOQItem.RowKind.ITEM, excluded=False).prefetch_related("measurements"):
        label = item.code or (item.description[:40] or str(item.id)[:8])
        if item.is_measured:
            measured = item.contributing_measurements()
            if not measured:
                reasons.append(f"Row {label}: no contributing measurement.")
                continue
            pending = [m.reference for m in measured if m.net is None]
            if pending:
                reasons.append(f"Row {label}: pending measurement(s) {', '.join(pending[:5])}.")
            unverified = [m.reference for m in measured if m.net is not None and m.status != S.VERIFIED]
            if unverified:
                reasons.append(f"Row {label}: unverified measurement(s) {', '.join(unverified[:5])}.")
        elif item.quantity_type == BOQItem.QuantityType.MANUAL:
            if item.manual_quantity is None or not item.manual_source:
                reasons.append(f"Row {label}: manual quantity needs a value and a documented source.")
        if item.is_measured or item.quantity_type == BOQItem.QuantityType.MANUAL:
            if item.verification_state != "verified":
                reasons.append(f"Row {label}: the bill row is not verified.")
    return reasons
