"""Review workspace: queues, verification progress, accuracy and empty cells.

See ``docs/day-3-integration.md`` ("Review workspace"). Verification progress is
never presented as accuracy: ``completion.accuracy`` is ``unmeasured`` unless a
ground-truth annotation set covers at least one sheet of the project, in which
case precision/recall/F1 come from the existing benchmark matcher
(``benchmarks.metrics.evaluate_documents``) comparing non-rejected detected
occurrences against the reference objects.
"""
from __future__ import annotations

from collections import defaultdict

from django.utils import timezone

from analysis.matching import bbox_iou, boxes_match, clean_bbox, entity_box
from analysis.models import AnalysisRegion, AnalysisRun
from core.models import BOQItem, Entity, Sheet, counted_entities_q
from core.services.boq import annotated_items
from core.services.conflicts import active_conflict_reasons

# A door type or tag is never an occurrence ID; review covers opening-like
# occurrences, the same scope as classification and bill generation.
REVIEW_CATEGORIES = ("door", "window", "opening")
EMPTY_CELL_GRID = 4
CROSS_SHEET_IOU = 0.5

_REJECTED = Entity.Verification.REJECTED
_UNVERIFIED = Entity.Verification.UNVERIFIED
_VERIFIED = Entity.Verification.VERIFIED


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _scope_entities(project):
    return (
        Entity.objects.filter(
            sheet__drawing__project=project,
            entity_type__category__in=REVIEW_CATEGORIES,
            sheet__counts_toward_quantities=True,
            duplicate_of__isnull=True,
        )
        .select_related("sheet__drawing", "entity_type", "boq_item")
        .order_by("sheet__drawing__created_at", "sheet__page_number", "created_at", "id")
    )


def _project_items(project):
    return list(
        annotated_items(BOQItem.objects.filter(section__project=project))
        .select_related("section")
        .prefetch_related("entities__sheet", "entities__entity_type")
        .order_by("section__sort_order", "section__created_at", "sort_order", "created_at")
    )


def _score(entity: Entity) -> float:
    if entity.confidence is not None:
        return float(entity.confidence)
    evidence = entity.evidence if isinstance(entity.evidence, dict) else {}
    try:
        return float(evidence.get("raw_score"))
    except (TypeError, ValueError):
        return 0.0


def _entity_label(entity: Entity) -> str:
    return f"{entity.entity_type.code} {entity.reference} · {entity.sheet.display_name}"


def _item(
    *,
    entity: Entity | None = None,
    item: BOQItem | None = None,
    sheet_id=None,
    reason: str,
    label: str,
    **extra,
) -> dict:
    if sheet_id is None and entity is not None:
        sheet_id = entity.sheet_id
    payload = {
        "entity_id": str(entity.id) if entity is not None else None,
        "item_id": str(item.id) if item is not None else None,
        "sheet_id": str(sheet_id) if sheet_id is not None else None,
        "reason": reason,
        "label": label,
    }
    payload.update(extra)
    return payload


# ---------------------------------------------------------------------------
# Queues
# ---------------------------------------------------------------------------
def _unverified_queue(entities: list[Entity]) -> list[dict]:
    rows = [entity for entity in entities if entity.verification == _UNVERIFIED]
    rows.sort(key=lambda entity: (-_score(entity), entity.created_at, str(entity.id)))
    return [
        _item(
            entity=entity,
            reason="Unverified occurrence",
            label=_entity_label(entity),
            score=round(_score(entity), 6),
            category=entity.entity_type.category,
            tag=entity.tag,
            source=entity.source,
        )
        for entity in rows
    ]


def _duplicate_pairs(entities: list[Entity]) -> list[dict]:
    active = [entity for entity in entities if entity.verification != _REJECTED]
    out: list[dict] = []

    # Same sheet: overlap by the contract's matching rule, both non-rejected.
    by_sheet: dict = defaultdict(list)
    for entity in active:
        by_sheet[entity.sheet_id].append(entity)
    for sheet_id, group in by_sheet.items():
        boxes = {entity.id: entity_box(entity) for entity in group}
        for index, first in enumerate(group):
            first_box = boxes[first.id]
            for second in group[index + 1 :]:
                second_box = boxes[second.id]
                key_match = bool(first.detection_key) and first.detection_key == second.detection_key
                spatial = bool(first_box and second_box and boxes_match(first_box, second_box))
                if not (key_match or spatial):
                    continue
                iou = bbox_iou(first_box, second_box) if first_box and second_box else 0.0
                if key_match and spatial:
                    reason = f"Same detection key and overlapping symbols (IoU {iou:.2f})"
                elif key_match:
                    reason = "Same detection key on the same sheet"
                elif iou >= 0.30:
                    reason = f"Overlapping symbols on the same sheet (IoU {iou:.2f})"
                else:
                    reason = "Overlapping symbols on the same sheet"
                out.append(
                    _item(
                        entity=first,
                        sheet_id=sheet_id,
                        reason=reason,
                        label=(
                            f"{first.reference} overlaps {second.reference} "
                            f"on {first.sheet.display_name}"
                        ),
                        other_entity_id=str(second.id),
                        entity_ids=[str(first.id), str(second.id)],
                        sheet_ids=[str(sheet_id)],
                    )
                )

    # Cross-sheet: same tag and floor, coinciding bboxes on counting sheets.
    groups: dict = defaultdict(list)
    for entity in active:
        tag = (entity.tag or "").strip().lower()
        floor = (entity.sheet.floor or "").strip().lower()
        if tag and floor and entity.sheet.counts_toward_quantities:
            groups[(tag, floor)].append(entity)
    for group in groups.values():
        for index, first in enumerate(group):
            first_box = entity_box(first)
            if first_box is None:
                continue
            for second in group[index + 1 :]:
                if first.sheet_id == second.sheet_id:
                    continue
                second_box = entity_box(second)
                if second_box is None:
                    continue
                iou = bbox_iou(first_box, second_box)
                if iou < CROSS_SHEET_IOU:
                    continue
                out.append(
                    _item(
                        entity=first,
                        sheet_id=first.sheet_id,
                        reason=(
                            f"Same tag {first.tag.strip()} and floor on two counting sheets "
                            f"(IoU {iou:.2f})"
                        ),
                        label=(
                            f"{first.reference} on {first.sheet.display_name} coincides with "
                            f"{second.reference} on {second.sheet.display_name}"
                        ),
                        other_entity_id=str(second.id),
                        entity_ids=[str(first.id), str(second.id)],
                        sheet_ids=[str(first.sheet_id), str(second.sheet_id)],
                    )
                )
    return out


def _unclassified_queue(active: list[Entity]) -> list[dict]:
    out: list[dict] = []
    for entity in active:
        category = entity.entity_type.category
        if category == "opening":
            reason = "Unclassified opening"
        elif category in ("door", "window") and not (entity.subtype or "").strip() and not (
            entity.tag or ""
        ).strip():
            reason = f"{category.title()} without a subtype or tag"
        else:
            continue
        out.append(
            _item(
                entity=entity,
                reason=reason,
                label=_entity_label(entity),
                category=category,
                tag=entity.tag,
                subtype=entity.subtype,
            )
        )
    return out


def _missing_reference_queue(
    project, entities: list[Entity], items: list[BOQItem]
) -> list[dict]:
    from grids.references import references_for_entities  # grids depends on core

    active = [entity for entity in entities if entity.verification != _REJECTED]
    refs = {
        row["entity_id"]: row for row in references_for_entities(active, include_history=False)
    }
    out: list[dict] = []
    for entity in active:
        missing: list[str] = []
        if not (refs.get(str(entity.id)) or {}).get("grid_text"):
            missing.append("No grid reference")
        if entity.boq_item_id is None:
            missing.append("No bill row")
        if missing:
            out.append(
                _item(
                    entity=entity,
                    reason="; ".join(missing),
                    label=_entity_label(entity),
                    has_grid_reference=not any("grid" in text.lower() for text in missing),
                    has_bill_row=not any("bill" in text.lower() for text in missing),
                )
            )
    for item in items:
        linked = list(item.entities.all())
        if any(entity.verification != _REJECTED for entity in linked):
            continue
        reason = "Bill row has only rejected occurrences" if linked else "Bill row has no occurrences"
        out.append(
            _item(
                item=item,
                reason=reason,
                label=f"{item.code} {item.description}".strip() or "Bill row",
                item_code=item.code,
            )
        )
    return out


def _entity_conflicts(entity: Entity) -> list[str]:
    return active_conflict_reasons(entity)


def _item_has_conflicting_spec(item: BOQItem) -> bool:
    return "conflicting_specification" in (item.flags or [])


def _item_has_scope_flag(item: BOQItem) -> bool:
    return "override_scope_changed" in (item.flags or [])


def _conflict_queue(entities: list[Entity], items: list[BOQItem]) -> list[dict]:
    out: list[dict] = []
    for entity in entities:
        if entity.verification == _REJECTED:
            continue
        reasons = _entity_conflicts(entity)
        if reasons:
            out.append(
                _item(
                    entity=entity,
                    reason="; ".join(reasons),
                    label=_entity_label(entity),
                    tag=entity.tag,
                    category=entity.entity_type.category,
                )
            )
    for item in items:
        if _item_has_conflicting_spec(item):
            linked = sorted(
                (entity for entity in item.entities.all() if entity.verification != _REJECTED),
                key=lambda entity: (entity.sheet.page_number, str(entity.id)),
            )
            sheet_id = linked[0].sheet_id if linked else None
            out.append(
                _item(
                    item=item,
                    sheet_id=sheet_id,
                    reason="Bill row flagged conflicting specification",
                    label=f"{item.code} {item.description}".strip() or "Bill row",
                    item_code=item.code,
                    flags=list(item.flags or []),
                )
            )
        elif _item_has_scope_flag(item):
            out.append(
                _item(
                    item=item,
                    reason=(
                        "Manual quantity override is affected by a sheet scope change; "
                        "review and re-confirm the row."
                    ),
                    label=f"{item.code} {item.description}".strip() or "Bill row",
                    item_code=item.code,
                    flags=list(item.flags or []),
                )
            )
    return out


def _boxes_intersect(first: list[float], second: list[float]) -> bool:
    ix0, iy0 = max(first[0], second[0]), max(first[1], second[1])
    ix1, iy1 = min(first[2], second[2]), min(first[3], second[3])
    return (ix1 - ix0) > 1e-12 and (iy1 - iy0) > 1e-12


def _active_regions(project) -> list[AnalysisRegion]:
    """Regions from the latest non-cancelled/non-failed run per sheet."""
    excluded_statuses = [AnalysisRun.Status.CANCELLED, AnalysisRun.Status.FAILED]
    regions = list(
        AnalysisRegion.objects.filter(run__project=project)
        .exclude(run__status__in=excluded_statuses)
        .select_related("sheet", "run")
        .order_by("-run__created_at", "-run__id", "created_at", "id")
    )
    latest_run_by_sheet: dict = {}
    for region in regions:
        latest_run_by_sheet.setdefault(region.sheet_id, region.run_id)
    active = [
        region for region in regions if region.run_id == latest_run_by_sheet[region.sheet_id]
    ]
    active.sort(
        key=lambda region: (
            region.sheet.drawing.created_at,
            region.sheet.page_number,
            region.created_at,
            str(region.id),
        )
    )
    return active


def _region_queues(project) -> tuple[list[dict], list[dict]]:
    regions = _active_regions(project)
    region_items: list[dict] = []
    empty_cells: list[dict] = []
    unreviewed = [region for region in regions if region.status == AnalysisRegion.Status.UNREVIEWED]
    sheet_ids = {region.sheet_id for region in unreviewed}
    boxes_by_sheet: dict = defaultdict(list)
    if sheet_ids:
        for entity in (
            Entity.objects.filter(
                sheet_id__in=sheet_ids,
                entity_type__category__in=REVIEW_CATEGORIES,
                duplicate_of__isnull=True,
            )
            .exclude(verification=_REJECTED)
            .select_related("sheet")
        ):
            box = entity_box(entity)
            if box is not None:
                boxes_by_sheet[entity.sheet_id].append(box)

    for region in unreviewed:
        region_items.append(
            {
                "entity_id": None,
                "item_id": None,
                "region_id": str(region.id),
                "run_id": str(region.run_id),
                "sheet_id": str(region.sheet_id),
                "bbox": list(region.bbox or []),
                "source": region.source,
                "reason": "Unreviewed region",
                "label": f"Region on {region.sheet.display_name}",
            }
        )
        box = clean_bbox(region.bbox)
        if box is None:
            continue
        x0, y0, x1, y1 = box
        width = (x1 - x0) / EMPTY_CELL_GRID
        height = (y1 - y0) / EMPTY_CELL_GRID
        sheet_boxes = boxes_by_sheet.get(region.sheet_id, [])
        for row in range(EMPTY_CELL_GRID):
            for col in range(EMPTY_CELL_GRID):
                cell = [
                    round(x0 + col * width, 6),
                    round(y0 + row * height, 6),
                    round(x0 + (col + 1) * width, 6),
                    round(y0 + (row + 1) * height, 6),
                ]
                if any(_boxes_intersect(cell, other) for other in sheet_boxes):
                    continue
                empty_cells.append(
                    {
                        "entity_id": None,
                        "item_id": None,
                        "region_id": str(region.id),
                        "run_id": str(region.run_id),
                        "sheet_id": str(region.sheet_id),
                        "cell": [row, col],
                        "cell_row": row,
                        "cell_col": col,
                        "bbox": cell,
                        "reason": "Empty cell",
                        "label": (
                            f"{region.sheet.display_name} cell row {row + 1}, col {col + 1}"
                        ),
                    }
                )
    return region_items, empty_cells


# ---------------------------------------------------------------------------
# Completion and accuracy
# ---------------------------------------------------------------------------
def _accuracy(project) -> dict:
    from benchmarks import services as annotation_services  # benchmarks depends on core
    from benchmarks.metrics import DEFAULT_IOU, evaluate_documents
    from benchmarks.models import AnnotationObject, AnnotationPage, AnnotationSet

    sheets = list(
        Sheet.objects.filter(drawing__project=project)
        .select_related("drawing")
        .order_by("drawing__created_at", "page_number")
    )
    sets = list(
        AnnotationSet.objects.filter(drawing__project=project, is_ground_truth=True)
        .exclude(origin=AnnotationSet.Origin.AI)
        .order_by("drawing_id", "-updated_at", "id")
    )
    unmeasured = {
        "status": "unmeasured",
        "reason": "No ground-truth annotation set covers any sheet in this project.",
    }
    if not sheets or not sets:
        return unmeasured

    set_ids = [annotation_set.id for annotation_set in sets]
    page_status = {
        (str(set_id), str(sheet_id)): status
        for set_id, sheet_id, status in AnnotationPage.objects.filter(
            annotation_set_id__in=set_ids
        ).values_list("annotation_set_id", "sheet_id", "status")
    }
    object_pairs = {
        (str(set_id), str(sheet_id))
        for set_id, sheet_id in AnnotationObject.objects.filter(
            annotation_set_id__in=set_ids
        ).values_list("annotation_set_id", "sheet_id")
    }
    sets_by_drawing: dict = defaultdict(list)
    for annotation_set in sets:
        sets_by_drawing[annotation_set.drawing_id].append(annotation_set)

    # Pick the newest ground-truth set that actually covers each sheet.
    chosen: dict = {}
    for sheet in sheets:
        for annotation_set in sets_by_drawing.get(sheet.drawing_id, []):
            key = (str(annotation_set.id), str(sheet.id))
            status = page_status.get(key)
            covered = bool(status and status != AnnotationPage.Status.UNANNOTATED) or key in object_pairs
            if covered:
                chosen[sheet.id] = (sheet, annotation_set)
                break
    if not chosen:
        return unmeasured

    payload_cache: dict = {}

    def exported(annotation_set):
        if annotation_set.id not in payload_cache:
            payload_cache[annotation_set.id] = annotation_services.export_payload(annotation_set)
        return payload_cache[annotation_set.id]

    ref_docs: dict = {}
    covered_ids: list = []
    used_sets: list = []
    for sheet, annotation_set in chosen.values():
        payload = exported(annotation_set)
        document = next(
            (
                doc
                for doc in payload.get("documents", [])
                if str(doc.get("drawing_id")) == str(sheet.drawing_id)
            ),
            None,
        )
        page = None
        if document is not None:
            page = next(
                (
                    item
                    for item in document.get("pages", [])
                    if int(item.get("page_number") or 0) == sheet.page_number
                ),
                None,
            )
        if page is None:
            continue
        ref_doc = ref_docs.setdefault(
            str(sheet.drawing_id),
            {
                "drawing_id": str(sheet.drawing_id),
                "filename": document.get("filename", ""),
                "pages": [],
            },
        )
        ref_doc["pages"].append(page)
        covered_ids.append(sheet.id)
        if annotation_set not in used_sets:
            used_sets.append(annotation_set)
    if not covered_ids:
        return unmeasured

    pred_docs: dict = {}
    entities = (
        Entity.objects.filter(
            sheet_id__in=covered_ids,
            source=Entity.Source.DETECTED,
        )
        .exclude(verification=_REJECTED)
        .select_related("sheet__drawing", "entity_type")
        .order_by("created_at", "id")
    )
    for entity in entities:
        category = entity.entity_type.category
        if category not in ("door", "window"):
            # The benchmark matcher scores doors and windows only.
            continue
        box = entity_box(entity)
        if box is None:
            continue
        doc = pred_docs.setdefault(
            str(entity.sheet.drawing_id),
            {
                "drawing_id": str(entity.sheet.drawing_id),
                "filename": entity.sheet.drawing.original_filename,
                "pages": {},
            },
        )
        page = doc["pages"].setdefault(
            entity.sheet.page_number,
            {"page_number": entity.sheet.page_number, "objects": []},
        )
        page["objects"].append(
            {
                "id": str(entity.id),
                "category": category,
                "geometry_type": "bbox",
                "bbox": box,
                "tag": entity.tag,
                "algorithm": "detected",
            }
        )
    for doc in pred_docs.values():
        doc["pages"] = [doc["pages"][key] for key in sorted(doc["pages"])]
    for doc in ref_docs.values():
        doc["pages"].sort(key=lambda page: int(page.get("page_number") or 0))

    report = evaluate_documents(
        {"documents": list(ref_docs.values())},
        {"documents": list(pred_docs.values())},
        iou_threshold=DEFAULT_IOU,
    )
    overall = report["overall"]
    result = {
        "status": "measured",
        "precision": overall["precision"],
        "recall": overall["recall"],
        "f1": overall["f1"],
        "true_positives": overall["true_positives"],
        "false_positives": overall["false_positives"],
        "false_negatives": overall["false_negatives"],
        "predicted_count": overall["predicted_count"],
        "reference_count": overall["reference_count"],
        "iou_threshold": DEFAULT_IOU,
        "sheets_measured": [str(sheet_id) for sheet_id in covered_ids],
        "sheets_total": len(sheets),
        "reference_sets": [
            {
                "id": str(annotation_set.id),
                "version_label": annotation_set.version_label,
                "drawing_id": str(annotation_set.drawing_id),
            }
            for annotation_set in used_sets
        ],
    }
    if len(covered_ids) < len(sheets):
        result["note"] = (
            f"Measured on {len(covered_ids)} of {len(sheets)} sheets; "
            "no ground-truth annotation set covers the others."
        )
    return result


def _completion(project, entities: list[Entity]) -> dict:
    counts = {"verified": 0, "rejected": 0, "unverified": 0}
    for entity in entities:
        if entity.verification in counts:
            counts[entity.verification] += 1
    total = sum(counts.values())
    active_regions = _active_regions(project)
    regions_total = len(active_regions)
    regions_reviewed = sum(
        1
        for region in active_regions
        if region.status
        in (AnalysisRegion.Status.REVIEWED, AnalysisRegion.Status.NO_ENTITIES)
    )
    percent = (
        round((counts["verified"] + counts["rejected"]) / total * 100, 2) if total else 0.0
    )
    return {
        "occurrences_total": total,
        "verified": counts["verified"],
        "rejected": counts["rejected"],
        "unverified": counts["unverified"],
        "regions_total": regions_total,
        "regions_reviewed": regions_reviewed,
        "percent_verified": percent,
        "accuracy": _accuracy(project),
    }


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------
def build_review(project) -> dict:
    """Return the review queues, counts and completion for a project."""
    entities = list(_scope_entities(project))
    items = _project_items(project)
    active = [entity for entity in entities if entity.verification != _REJECTED]
    region_items, empty_cells = _region_queues(project)
    queues = {
        "unverified": _unverified_queue(entities),
        "possible_duplicates": _duplicate_pairs(entities),
        "unclassified": _unclassified_queue(active),
        "missing_references": _missing_reference_queue(project, entities, items),
        "conflicting_classifications": _conflict_queue(entities, items),
        "unreviewed_regions": region_items,
        "empty_cells": empty_cells,
    }
    return {
        "project_id": str(project.id),
        "generated_at": timezone.now().isoformat(),
        "queues": queues,
        "counts": {name: len(rows) for name, rows in queues.items()},
        "completion": _completion(project, entities),
    }


def reviewed_export_blockers(project) -> list[str]:
    """Reasons a ``mode=reviewed`` export must be refused (empty when allowed).

    Refused while any of these remain: unverified counting occurrences,
    unverified or stale bill rows, or open conflicts.
    """
    reasons: list[str] = []
    counting = list(
        Entity.objects.filter(
            sheet__drawing__project=project,
            entity_type__category__in=REVIEW_CATEGORIES,
        )
        .filter(counted_entities_q(""))
        .select_related("sheet", "entity_type")
    )
    unverified = [entity for entity in counting if entity.verification == _UNVERIFIED]
    if unverified:
        labels = ", ".join(
            f"{entity.entity_type.code} {entity.reference} on {entity.sheet.display_name}"
            for entity in unverified[:5]
        )
        more = f" and {len(unverified) - 5} more" if len(unverified) > 5 else ""
        reasons.append(
            f"{len(unverified)} unverified counting occurrence(s) remain on sheets that "
            f"count toward quantities ({labels}{more})."
        )
    items = _project_items(project)
    bad_rows = [item for item in items if item.verification_state in ("unverified", "stale")]
    if bad_rows:
        labels = ", ".join(
            f"{item.code or str(item.id)[:8]} ({item.verification_state})" for item in bad_rows[:10]
        )
        more = f" and {len(bad_rows) - 10} more" if len(bad_rows) > 10 else ""
        reasons.append(
            f"{len(bad_rows)} bill row(s) are unverified or stale ({labels}{more})."
        )
    conflict_entities = [entity for entity in counting if _entity_conflicts(entity)]
    conflict_rows = [item for item in items if _item_has_conflicting_spec(item)]
    if conflict_entities or conflict_rows:
        parts: list[str] = []
        for entity in conflict_entities[:5]:
            parts.append(
                f"{entity.entity_type.code} {entity.reference} on "
                f"{entity.sheet.display_name}: {'; '.join(_entity_conflicts(entity))}"
            )
        if len(conflict_entities) > 5:
            parts.append(f"and {len(conflict_entities) - 5} more occurrence(s)")
        for item in conflict_rows[:5]:
            parts.append(f"bill row {item.code or str(item.id)[:8]} flagged conflicting specification")
        if len(conflict_rows) > 5:
            parts.append(f"and {len(conflict_rows) - 5} more bill row(s)")
        reasons.append(
            f"{len(conflict_entities)} occurrence(s) and {len(conflict_rows)} bill row(s) "
            "have open classification conflicts: " + "; ".join(parts) + "."
        )

    # Stage 4E: unresolved material schedule discrepancies block a reviewed export.
    try:
        from core.services import schedules as _schedules

        reasons.extend(_schedules.reviewed_export_blocker_reasons(project))
    except Exception:
        pass
    # Day 5: measured and manual rows must be complete, verified and documented.
    from core.services import measured_boq as _measured_boq

    reasons.extend(_measured_boq.export_blockers(project))
    return reasons
