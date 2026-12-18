"""Find Similar services: templates, searches, review decisions and feedback.

Search execution is *stepped*: ``start_search`` queues sheets, and each call
to ``advance_search`` processes sheets until a time budget is spent, then
returns progress. The browser drives the loop, which gives live progress and
trivial cancellation without background workers, Redis or threads.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.models import BOQItem, Drawing, Entity, EntityType, Project, Sheet, is_counted_entity
from core.services import entities as entity_service
from core.services import history as history_service

from . import runtime
from .engine.features import Example, InvalidExample, build_example
from .engine.raster import ENGINE_VERSION, choose_dpi, encode_png
from .engine.search import Proposal, SearchError, SearchOptions, propose, same_symbol, verify
from .models import (
    MatchDecision,
    ProposalCache,
    SimilarityMatch,
    SimilaritySearch,
    SimilaritySettings,
    SymbolExample,
    SymbolTemplate,
)
from .references import grid_texts
from .runtime import SimilarityError

POINT_CATEGORIES = (EntityType.Category.DOOR, EntityType.Category.WINDOW, EntityType.Category.OTHER)
MAX_MATCHES_PER_SHEET = 150
DEFAULT_STORE_FLOOR = 0.40
DEFAULT_DISPLAY_THRESHOLD = 0.60
MAX_EXAMPLES = 12
MONEY = Decimal("0.01")
QTY = Decimal("0.001")


# ---------------------------------------------------------------------------
# Lookups and validation
# ---------------------------------------------------------------------------
def settings_for(project: Project) -> SimilaritySettings:
    settings, _created = SimilaritySettings.objects.get_or_create(project=project)
    return settings


def _sheet_in_project(project: Project, sheet_id) -> Sheet:
    sheet = Sheet.objects.select_related("drawing").filter(id=sheet_id, drawing__project=project).first()
    if sheet is None:
        raise SimilarityError("That sheet does not belong to this project.", 404)
    return sheet


def _entity_type(project: Project, entity_type_id, category: str | None = None) -> EntityType | None:
    if not entity_type_id:
        return None
    entity_type = EntityType.objects.filter(id=entity_type_id).first()
    if entity_type is None:
        raise SimilarityError("Unknown classification.", 400)
    if entity_type.category not in POINT_CATEGORIES:
        raise SimilarityError("Find Similar classifies doors, windows and other point symbols only.", 400)
    if category and category != SymbolTemplate.Category.OTHER and entity_type.category != category:
        raise SimilarityError(
            f"{entity_type.code} is a {entity_type.category}, but this symbol is a {category}.", 400
        )
    return entity_type


def _boq_item(project: Project, item_id) -> BOQItem | None:
    if not item_id:
        return None
    item = BOQItem.objects.filter(id=item_id, section__project=project).first()
    if item is None:
        raise SimilarityError("The selected bill row does not belong to this project.", 400)
    return item


def _clean_bbox(bbox) -> list[float]:
    try:
        cleaned = entity_service.check_bbox(bbox)
    except entity_service.InvalidEntity as exc:
        raise SimilarityError(str(exc), 400) from exc
    if not cleaned:
        raise SimilarityError("Select a symbol boundary first.", 400)
    return cleaned


def default_entity_type(category: str) -> EntityType | None:
    """System classification used when a template has no type reference."""
    queryset = EntityType.objects.filter(category=category)
    return queryset.filter(is_system=True).order_by("code").first() or queryset.order_by("code").first()


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------
def example_payload(example: SymbolExample) -> dict:
    sheet = example.sheet
    descriptor = example.descriptor or {}
    return {
        "id": str(example.id),
        "template_id": str(example.template_id),
        "polarity": example.polarity,
        "sheet_id": str(example.sheet_id),
        "sheet_label": sheet.display_name,
        "page_number": sheet.page_number,
        "bbox": example.bbox,
        "source_kind": example.source_kind,
        "source_ref": example.source_ref,
        "entity_id": str(example.entity_id) if example.entity_id else None,
        "tags": descriptor.get("tags") or [],
        "has_vector": bool(descriptor.get("geometry")),
        "note": example.note,
        "created_at": example.created_at.isoformat(),
    }


def template_payload(template: SymbolTemplate, include_examples: bool = True) -> dict:
    examples = list(template.examples.select_related("sheet").all()) if include_examples else []
    payload = {
        "id": str(template.id),
        "project_id": str(template.project_id),
        "name": template.name,
        "category": template.category,
        "entity_type_id": str(template.entity_type_id) if template.entity_type_id else None,
        "entity_type_code": template.entity_type.code if template.entity_type_id else None,
        "boq_item_id": str(template.boq_item_id) if template.boq_item_id else None,
        "boq_item_code": template.boq_item.code if template.boq_item_id else None,
        "boq_item_description": template.boq_item.description if template.boq_item_id else None,
        "dpi": template.dpi,
        "version": template.version,
        "created_at": template.created_at.isoformat(),
        "updated_at": template.updated_at.isoformat(),
    }
    if include_examples:
        payload["examples"] = [example_payload(example) for example in examples]
        payload["positive_count"] = sum(1 for e in examples if e.polarity == SymbolExample.Polarity.POSITIVE)
        payload["negative_count"] = sum(1 for e in examples if e.polarity == SymbolExample.Polarity.NEGATIVE)
    return payload


def _entity_summary(entity: Entity | None) -> dict | None:
    if entity is None:
        return None
    item = entity.boq_item
    return {
        "id": str(entity.id),
        "label": entity.reference,
        "type_code": entity.entity_type.code,
        "type_name": entity.entity_type.name,
        "category": entity.entity_type.category,
        "verification": entity.verification,
        "source": entity.source,
        "boq_item_id": str(entity.boq_item_id) if entity.boq_item_id else None,
        "boq_item_code": item.code if item else None,
        "boq_item_description": item.description if item else None,
    }


def match_payloads(matches: list[SimilarityMatch]) -> list[dict]:
    by_sheet: dict = {}
    for match in matches:
        by_sheet.setdefault(match.sheet_id, []).append(match)
    references: dict = {}
    for sheet_id, rows in by_sheet.items():
        sheet = rows[0].sheet
        texts = grid_texts(sheet, [((m.bbox[0] + m.bbox[2]) / 2, (m.bbox[1] + m.bbox[3]) / 2) for m in rows])
        for match, text in zip(rows, texts):
            references[match.id] = text
    payloads = []
    for match in matches:
        sheet = match.sheet
        drawing = sheet.drawing
        existing = match.existing_entity
        payloads.append(
            {
                "id": str(match.id),
                "search_id": str(match.search_id),
                "sheet_id": str(match.sheet_id),
                "drawing_id": str(sheet.drawing_id),
                "drawing_title": drawing.title or drawing.original_filename,
                "sheet_label": sheet.display_name,
                "sheet_title": sheet.title,
                "page_number": sheet.page_number,
                "floor": sheet.floor,
                "grid_reference": references.get(match.id),
                "bbox": match.bbox,
                "centre": [round((match.bbox[0] + match.bbox[2]) / 2, 6), round((match.bbox[1] + match.bbox[3]) / 2, 6)],
                "rotation": match.rotation,
                "mirrored": match.mirrored,
                "scale": match.scale,
                "score": round(match.score, 4),
                "components": match.components,
                "flags": match.flags,
                "tags": match.tags,
                "kind": match.kind,
                "status": match.status,
                "existing": _entity_summary(existing),
                "entity_id": str(match.entity_id) if match.entity_id else None,
                "created_entity": match.created_entity,
                "proposed_entity_type_id": str(match.proposed_entity_type_id) if match.proposed_entity_type_id else None,
                "proposed_entity_type_code": match.proposed_entity_type.code if match.proposed_entity_type_id else None,
                "proposed_boq_item_id": str(match.proposed_boq_item_id) if match.proposed_boq_item_id else None,
                "proposed_boq_set": match.proposed_boq_set,
                "decided_at": match.decided_at.isoformat() if match.decided_at else None,
            }
        )
    return payloads


def _match_queryset(search: SimilaritySearch):
    return search.matches.select_related(
        "sheet__drawing",
        "existing_entity__entity_type",
        "existing_entity__boq_item",
        "proposed_entity_type",
    )


def search_payload(search: SimilaritySearch, include_matches: bool = True, min_score: float | None = None) -> dict:
    total = len(search.sheet_ids or [])
    done = len(search.sheets_done or [])
    template = search.template
    payload = {
        "id": str(search.id),
        "project_id": str(search.project_id),
        "template_id": str(search.template_id),
        "template_name": template.name,
        "template_version": search.template_version,
        "template_current_version": template.version,
        "category": template.category,
        "scope": search.scope,
        "scope_params": search.scope_params,
        "options": search.options,
        "status": search.status,
        "progress": {
            "sheets_total": total,
            "sheets_done": done,
            "fraction": round(done / total, 4) if total else 1.0,
            "current_sheet_id": (search.sheet_ids[done] if done < total else None),
        },
        "sheet_errors": search.sheet_errors,
        "stats": search.stats,
        "error": search.error,
        "duration_s": round(search.duration_s, 3),
        "created_at": search.created_at.isoformat(),
        "finished_at": search.finished_at.isoformat() if search.finished_at else None,
        "display_threshold": DEFAULT_DISPLAY_THRESHOLD,
        "store_floor": float((search.options or {}).get("floor", DEFAULT_STORE_FLOOR)),
    }
    if include_matches:
        queryset = _match_queryset(search)
        if min_score is not None:
            queryset = queryset.filter(score__gte=min_score)
        payload["matches"] = match_payloads(list(queryset))
    return payload


# ---------------------------------------------------------------------------
# Examples and templates
# ---------------------------------------------------------------------------
def _build_descriptor(sheet: Sheet, bbox: list[float], dpi: float, polarity: str, example_id: str) -> Example:
    page = runtime.page_image(sheet, dpi)
    vector = runtime.vector_page(sheet)
    try:
        return build_example(page, bbox, example_id=example_id, polarity=polarity, vector=vector)
    except InvalidExample as exc:
        raise SimilarityError(str(exc), 400) from exc


def _resolve_source(project: Project, sheet: Sheet | None, payload: dict) -> tuple[Sheet, list[float], str, str, Entity | None]:
    """Turn a template/example request into (sheet, bbox, source_kind, source_ref, entity)."""
    kind = payload.get("source_kind") or SymbolExample.SourceKind.RECTANGLE
    entity = None
    if kind == SymbolExample.SourceKind.ENTITY:
        entity = (
            Entity.objects.select_related("sheet__drawing", "entity_type")
            .filter(id=payload.get("entity_id"), sheet__drawing__project=project)
            .first()
        )
        if entity is None:
            raise SimilarityError("That occurrence does not belong to this project.", 404)
        if entity.entity_type.category not in POINT_CATEGORIES:
            raise SimilarityError("Only door, window and other symbol occurrences can seed a search.", 400)
        sheet = entity.sheet
        bbox = payload.get("bbox") or entity.bbox or suggest_boundary(sheet, entity.x, entity.y)["bbox"]
        return sheet, _clean_bbox(bbox), kind, str(entity.id), entity
    if kind == SymbolExample.SourceKind.CANDIDATE:
        from benchmarks.models import DetectionRun

        run = DetectionRun.objects.select_related("sheet__drawing").filter(
            id=payload.get("run_id"), sheet__drawing__project=project
        ).first()
        if run is None:
            raise SimilarityError("That detection run does not belong to this project.", 404)
        candidate = next(
            (c for c in run.candidates or [] if c.get("candidate_id") == payload.get("candidate_id")), None
        )
        if candidate is None:
            raise SimilarityError("That detected candidate no longer exists.", 404)
        bbox = payload.get("bbox") or candidate.get("bbox")
        return run.sheet, _clean_bbox(bbox), kind, f"{run.id}:{candidate['candidate_id']}", None
    if kind == SymbolExample.SourceKind.MATCH:
        match = SimilarityMatch.objects.select_related("sheet__drawing").filter(
            id=payload.get("match_id"), search__project=project
        ).first()
        if match is None:
            raise SimilarityError("That search result does not belong to this project.", 404)
        return match.sheet, _clean_bbox(payload.get("bbox") or match.bbox), kind, str(match.id), None
    if kind != SymbolExample.SourceKind.RECTANGLE:
        raise SimilarityError("Unknown example source.", 400)
    if sheet is None:
        sheet = _sheet_in_project(project, payload.get("sheet_id"))
    return sheet, _clean_bbox(payload.get("bbox")), kind, "", None


@transaction.atomic
def create_template(project: Project, payload: dict) -> SymbolTemplate:
    sheet, bbox, kind, ref, entity = _resolve_source(project, None, payload)
    category = payload.get("category") or (entity.entity_type.category if entity else SymbolTemplate.Category.DOOR)
    if category not in SymbolTemplate.Category.values:
        raise SimilarityError("Category must be door, window or other.", 400)
    entity_type = _entity_type(project, payload.get("entity_type_id"), category)
    if entity_type is None and entity is not None and payload.get("entity_type_id") is None:
        entity_type = entity.entity_type if entity.entity_type.category == category else None
    item = _boq_item(project, payload.get("boq_item_id"))
    if item is None and entity is not None and payload.get("boq_item_id") is None:
        item = entity.boq_item
    dpi = choose_dpi(bbox, sheet.width_pt or 1.0, sheet.height_pt or 1.0)
    name = (payload.get("name") or "").strip()
    if not name:
        name = f"{entity_type.code} {category}" if entity_type else f"{category.title()} symbol"
    template = SymbolTemplate.objects.create(
        project=project, name=name[:120], category=category, entity_type=entity_type, boq_item=item, dpi=dpi
    )
    _store_example(template, sheet, bbox, SymbolExample.Polarity.POSITIVE, kind, ref, entity)
    return template


def _store_example(
    template: SymbolTemplate,
    sheet: Sheet,
    bbox: list[float],
    polarity: str,
    kind: str,
    ref: str,
    entity: Entity | None = None,
    note: str = "",
) -> tuple[SymbolExample, bool]:
    existing = [
        e for e in template.examples.filter(sheet=sheet, polarity=polarity) if same_symbol(e.bbox, bbox, 0.6)
    ]
    if existing:
        return existing[0], False
    if template.examples.count() >= MAX_EXAMPLES:
        raise SimilarityError(f"A template keeps at most {MAX_EXAMPLES} examples. Remove one first.", 409)
    example = SymbolExample(
        project=template.project,
        template=template,
        polarity=polarity,
        sheet=sheet,
        bbox=bbox,
        source_kind=kind,
        source_ref=ref,
        entity=entity,
        note=note[:200],
    )
    descriptor = _build_descriptor(sheet, bbox, template.dpi, polarity, str(example.id))
    example.descriptor = descriptor.to_dict()
    example.descriptor_hash = descriptor.descriptor_hash
    example.save()
    template.version += 1
    template.save(update_fields=["version", "updated_at"])
    return example, True


@transaction.atomic
def add_example(template: SymbolTemplate, payload: dict) -> tuple[SymbolExample, bool]:
    polarity = payload.get("polarity") or SymbolExample.Polarity.POSITIVE
    if polarity not in SymbolExample.Polarity.values:
        raise SimilarityError("Polarity must be positive or negative.", 400)
    sheet, bbox, kind, ref, entity = _resolve_source(template.project, None, payload)
    return _store_example(template, sheet, bbox, polarity, kind, ref, entity, payload.get("note") or "")


@transaction.atomic
def remove_example(example: SymbolExample) -> None:
    template = example.template
    if (
        example.polarity == SymbolExample.Polarity.POSITIVE
        and template.examples.filter(polarity=SymbolExample.Polarity.POSITIVE).count() <= 1
    ):
        raise SimilarityError("A template needs at least one positive example.", 409)
    example.delete()
    template.version += 1
    template.save(update_fields=["version", "updated_at"])


@transaction.atomic
def update_template(template: SymbolTemplate, payload: dict) -> SymbolTemplate:
    project = template.project
    if "name" in payload and payload["name"] is not None:
        name = payload["name"].strip()
        if not name:
            raise SimilarityError("A template needs a name.", 400)
        template.name = name[:120]
    if "category" in payload and payload["category"] is not None:
        if payload["category"] not in SymbolTemplate.Category.values:
            raise SimilarityError("Category must be door, window or other.", 400)
        template.category = payload["category"]
    if "entity_type_id" in payload:
        template.entity_type = _entity_type(project, payload["entity_type_id"], template.category)
    elif template.entity_type_id and template.category != SymbolTemplate.Category.OTHER and template.entity_type.category != template.category:
        template.entity_type = None
    if "boq_item_id" in payload:
        template.boq_item = _boq_item(project, payload["boq_item_id"])
    template.save()
    return template


def load_examples(template: SymbolTemplate) -> tuple[list[Example], list[Example], list[SymbolExample]]:
    rows = list(template.examples.all())
    positives: list[Example] = []
    negatives: list[Example] = []
    for row in rows:
        descriptor = row.descriptor or {}
        if descriptor.get("engine_version") != ENGINE_VERSION or abs(float(descriptor.get("dpi", 0)) - template.dpi) > 0.5:
            # Rebuild descriptors made by an older engine (keeps the source box).
            rebuilt = _build_descriptor(row.sheet, row.bbox, template.dpi, row.polarity, str(row.id))
            row.descriptor = rebuilt.to_dict()
            row.descriptor_hash = rebuilt.descriptor_hash
            row.save(update_fields=["descriptor", "descriptor_hash"])
            descriptor = row.descriptor
        example = Example.from_dict(descriptor, example_id=str(row.id), polarity=row.polarity)
        (positives if row.polarity == SymbolExample.Polarity.POSITIVE else negatives).append(example)
    return positives, negatives, rows


def example_crop_png(example: SymbolExample) -> bytes:
    return crop_png(example.sheet, example.bbox, example.template.dpi)


def crop_png(sheet: Sheet, bbox: list[float], dpi: float, max_side: int = 168) -> bytes:
    """Thumbnail of a symbol with context; the boundary is drawn as a thin frame."""
    import cv2

    page = runtime.page_image(sheet, dpi)
    width = bbox[2] - bbox[0]
    height = bbox[3] - bbox[1]
    pad = 0.35
    outer = [
        max(0.0, bbox[0] - width * pad),
        max(0.0, bbox[1] - height * pad),
        min(1.0, bbox[2] + width * pad),
        min(1.0, bbox[3] + height * pad),
    ]
    c0, r0, c1, r1 = page.norm_to_px(outer)
    crop = page.grey[r0:r1, c0:c1]
    if crop.size == 0:
        raise SimilarityError("The symbol lies outside the page.", 409)
    image = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
    bc0, br0, bc1, br1 = page.norm_to_px(bbox)
    cv2.rectangle(image, (bc0 - c0, br0 - r0), (bc1 - c0 - 1, br1 - r0 - 1), (40, 120, 220), 1)
    scale = max_side / float(max(image.shape[:2]))
    if scale < 1.0 or scale > 1.6:
        scale = min(scale, 3.0)
        interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
        image = cv2.resize(image, (max(1, int(image.shape[1] * scale)), max(1, int(image.shape[0] * scale))), interpolation=interpolation)
    return encode_png(image)


# ---------------------------------------------------------------------------
# Boundary suggestion
# ---------------------------------------------------------------------------
def suggest_boundary(sheet: Sheet, x: float | None, y: float | None, category: str | None = None) -> dict:
    """Propose a symbol box around a marker position for the user to adjust."""
    if x is None or y is None or not (0 <= x <= 1 and 0 <= y <= 1):
        raise SimilarityError("A boundary suggestion needs a point on the page.", 400)
    width_pt, height_pt = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
    # 1. A detected candidate covering (or right next to) the point.
    from benchmarks.models import DetectionRun

    best = None
    for run in DetectionRun.objects.filter(sheet=sheet, status=DetectionRun.Status.COMPLETED).order_by("-created_at")[:5]:
        for candidate in run.candidates or []:
            if category and candidate.get("entity_category") not in (category, None):
                continue
            box = candidate.get("bbox") or []
            if len(box) != 4:
                continue
            cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            inside = box[0] <= x <= box[2] and box[1] <= y <= box[3]
            distance = math.hypot((cx - x) * width_pt, (cy - y) * height_pt)
            if inside or distance < 12:
                if best is None or distance < best[0]:
                    best = (distance, box)
    if best is not None:
        return {"bbox": [round(v, 6) for v in best[1]], "method": "detector"}
    # 2. Thin strokes connected to the point.
    try:
        bbox = _stroke_boundary(sheet, x, y)
    except SimilarityError:
        raise
    except Exception:
        bbox = None
    if bbox is not None:
        return {"bbox": bbox, "method": "strokes"}
    # 3. A default box about the size of a door symbol at 1:100.
    half_w, half_h = 13.0 / width_pt, 13.0 / height_pt
    return {
        "bbox": [round(max(0.0, x - half_w), 6), round(max(0.0, y - half_h), 6), round(min(1.0, x + half_w), 6), round(min(1.0, y + half_h), 6)],
        "method": "default",
    }


def _stroke_boundary(sheet: Sheet, x: float, y: float) -> list[float] | None:
    import cv2
    import numpy as np

    dpi = 100.0
    page = runtime.page_image(sheet, dpi)
    binary = page.binary()
    height, width = binary.shape
    px, py = int(round(x * width)), int(round((1 - y) * height))
    radius = int(42 / 72 * dpi)  # ~42 pt search window
    near = int(7 / 72 * dpi)
    c0, r0 = max(0, px - radius), max(0, py - radius)
    c1, r1 = min(width, px + radius), min(height, py + radius)
    window = binary[r0:r1, c0:c1].copy()
    if window.sum() < 8:
        return None
    count, labels, stats, _centroids = cv2.connectedComponentsWithStats(window, connectivity=8)
    lx, ly = px - c0, py - r0
    yy, xx = np.ogrid[: window.shape[0], : window.shape[1]]
    disc = (xx - lx) ** 2 + (yy - ly) ** 2 <= near * near
    touching = set(np.unique(labels[disc & (labels > 0)]).tolist())
    if not touching:
        return None
    xs0, ys0, xs1, ys1 = [], [], [], []
    for label in touching:
        sx, sy, sw, sh, _area = stats[label]
        # Skip components that span the whole window (walls, frames).
        if sw >= window.shape[1] - 2 and sh >= window.shape[0] - 2:
            continue
        xs0.append(sx)
        ys0.append(sy)
        xs1.append(sx + sw)
        ys1.append(sy + sh)
    if not xs0:
        return None
    bx0, by0, bx1, by1 = min(xs0), min(ys0), max(xs1), max(ys1)
    side_pt = max(bx1 - bx0, by1 - by0) / dpi * 72
    if side_pt < 6 or side_pt > 80:
        return None
    return page.px_to_norm(c0 + bx0, r0 + by0, c0 + bx1, r0 + by1)


# ---------------------------------------------------------------------------
# Scope and search lifecycle
# ---------------------------------------------------------------------------
def resolve_scope(project: Project, scope: str, params: dict) -> list[Sheet]:
    sheets = Sheet.objects.select_related("drawing").filter(drawing__project=project).order_by(
        "drawing__created_at", "page_number"
    )
    current_id = params.get("sheet_id")
    if scope in (SimilaritySearch.Scope.REGION, SimilaritySearch.Scope.SHEET):
        if not current_id:
            raise SimilarityError("Choose the sheet to search.", 400)
        sheet = _sheet_in_project(project, current_id)
        if scope == SimilaritySearch.Scope.REGION:
            region = params.get("region")
            try:
                cleaned = entity_service.check_bbox(region)
            except entity_service.InvalidEntity as exc:
                raise SimilarityError(f"Region: {exc}", 400) from exc
            if not cleaned:
                raise SimilarityError("Draw the region to search first.", 400)
            params["region"] = cleaned
        return [sheet]
    if scope == SimilaritySearch.Scope.FLOOR:
        floor = (params.get("floor") or "").strip()
        if not floor:
            raise SimilarityError("Choose a floor. Set sheet floors in the sheet details first.", 400)
        result = [s for s in sheets if s.floor.strip().lower() == floor.lower()]
        if not result:
            raise SimilarityError(f"No sheet is marked as floor “{floor}”.", 400)
    elif scope == SimilaritySearch.Scope.DRAWINGS:
        drawing_ids = [str(v) for v in params.get("drawing_ids") or []]
        if not drawing_ids:
            raise SimilarityError("Select at least one drawing.", 400)
        known = {str(v) for v in Drawing.objects.filter(project=project, id__in=drawing_ids).values_list("id", flat=True)}
        if len(known) != len(set(drawing_ids)):
            raise SimilarityError("A selected drawing does not belong to this project.", 400)
        result = [s for s in sheets if str(s.drawing_id) in known]
    elif scope == SimilaritySearch.Scope.PROJECT:
        result = list(sheets)
    else:
        raise SimilarityError("Unknown search scope.", 400)
    if current_id:
        result.sort(key=lambda s: 0 if str(s.id) == str(current_id) else 1)
    return result


def _options(payload: dict | None) -> SearchOptions:
    raw = dict(payload or {})
    for key in ("mirror", "use_vector", "use_text"):
        if key in raw and isinstance(raw[key], str):
            raw[key] = raw[key].lower() in ("1", "true", "yes")
    allowed = {k: raw[k] for k in SearchOptions().__dict__ if k in raw}
    allowed.setdefault("floor", DEFAULT_STORE_FLOOR)
    try:
        return SearchOptions.from_dict(allowed)
    except (SearchError, TypeError, ValueError) as exc:
        raise SimilarityError(f"Invalid search options: {exc}", 400) from exc


@transaction.atomic
def start_search(template: SymbolTemplate, scope: str, params: dict | None, options: dict | None) -> SimilaritySearch:
    params = dict(params or {})
    if not template.examples.filter(polarity=SymbolExample.Polarity.POSITIVE).exists():
        raise SimilarityError("Add a positive example before searching.", 409)
    sheets = resolve_scope(template.project, scope, params)
    engine_options = _options(options)
    stored = engine_options.to_dict()
    stored["exclude_confirmed"] = bool((options or {}).get("exclude_confirmed", True))
    return SimilaritySearch.objects.create(
        project=template.project,
        template=template,
        template_version=template.version,
        scope=scope,
        scope_params=params,
        options=stored,
        sheet_ids=[str(s.id) for s in sheets],
        stats={"proposals_computed": 0, "proposals_cached": 0, "matches": 0, "timings": {}},
    )


def cancel_search(search: SimilaritySearch) -> SimilaritySearch:
    if search.status == SimilaritySearch.Status.RUNNING:
        search.status = SimilaritySearch.Status.CANCELLED
        search.finished_at = timezone.now()
        search.save(update_fields=["status", "finished_at"])
    return search


def _proposal_key(example_row: SymbolExample, sheet: Sheet, options: SearchOptions, region) -> str:
    payload = {
        "example": example_row.descriptor_hash,
        "doc": sheet.drawing.sha256 or str(sheet.drawing_id),
        "page": sheet.page_number,
        "options": options.proposal_key(),
        "region": [round(v, 5) for v in region] if region else None,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def advance_search(search: SimilaritySearch, budget_s: float = 4.0) -> SimilaritySearch:
    """Process queued sheets until ``budget_s`` is spent (at least one sheet)."""
    if search.status != SimilaritySearch.Status.RUNNING:
        return search
    template = search.template
    if template.version != search.template_version:
        # Examples changed mid-search: finish with the examples as they are now.
        search.stats = {**search.stats, "template_changed": True}
    started = time.perf_counter()
    options = SearchOptions.from_dict({k: v for k, v in search.options.items() if k in SearchOptions().__dict__})
    positives, negatives, rows = load_examples(template)
    rows_by_id = {str(r.id): r for r in rows}
    region = search.scope_params.get("region") if search.scope == SimilaritySearch.Scope.REGION else None
    processed = 0
    while len(search.sheets_done) < len(search.sheet_ids):
        if processed and time.perf_counter() - started >= budget_s:
            break
        sheet_id = search.sheet_ids[len(search.sheets_done)]
        sheet = Sheet.objects.select_related("drawing").filter(id=sheet_id).first()
        if sheet is None:
            search.sheet_errors = {**search.sheet_errors, sheet_id: "The sheet was deleted."}
        else:
            try:
                _search_sheet(search, sheet, positives, negatives, rows_by_id, options, region)
            except SimilarityError as exc:
                search.sheet_errors = {**search.sheet_errors, sheet_id: str(exc)}
            except Exception as exc:  # keep going on other sheets; report the failure
                search.sheet_errors = {**search.sheet_errors, sheet_id: f"{type(exc).__name__}: {exc}"}
        search.sheets_done = [*search.sheets_done, sheet_id]
        processed += 1
    search.duration_s += time.perf_counter() - started
    if len(search.sheets_done) >= len(search.sheet_ids):
        search.finished_at = timezone.now()
        if search.sheet_ids and len(search.sheet_errors) >= len(search.sheet_ids):
            search.status = SimilaritySearch.Status.FAILED
            search.error = "No sheet could be searched. " + next(iter(search.sheet_errors.values()), "")
        else:
            search.status = SimilaritySearch.Status.COMPLETED
    search.save()
    return search


def _search_sheet(search, sheet: Sheet, positives, negatives, rows_by_id, options: SearchOptions, region) -> None:
    template = search.template
    timings = dict(search.stats.get("timings") or {})
    t0 = time.perf_counter()
    page = runtime.page_image(sheet, template.dpi)
    page.stroke()
    t1 = time.perf_counter()
    vector = runtime.vector_page(sheet) if options.use_vector or options.use_text else None
    t2 = time.perf_counter()
    proposals: list[Proposal] = []
    computed = cached = 0
    for example in positives:
        row = rows_by_id[example.example_id]
        key = _proposal_key(row, sheet, options, region)
        hit = ProposalCache.objects.filter(key=key).first()
        if hit is not None:
            proposals.extend(Proposal.from_dict({**p, "example_id": example.example_id}) for p in hit.proposals)
            cached += 1
            continue
        found, stats = propose(page, example, options, region)
        ProposalCache.objects.update_or_create(
            key=key,
            defaults={"example": row, "sheet": sheet, "proposals": [p.to_dict() for p in found], "stats": stats},
        )
        proposals.extend(found)
        computed += 1
    t3 = time.perf_counter()
    matches, _verify_stats = verify(page, proposals, positives, negatives, options, vector)
    if region:
        matches = [m for m in matches if _centre_in(m.bbox, region)]
    seed = rows_by_id[positives[0].example_id]
    if seed.sheet_id == sheet.id:
        matches = [match for match in matches if not same_symbol(match.bbox, seed.bbox, 0.5)]
    matches = matches[:MAX_MATCHES_PER_SHEET]
    t4 = time.perf_counter()
    _store_matches(search, sheet, matches)
    t5 = time.perf_counter()
    for name, value in (("render", t1 - t0), ("vector", t2 - t1), ("propose", t3 - t2), ("verify", t4 - t3), ("store", t5 - t4)):
        timings[name] = round(timings.get(name, 0.0) + value, 3)
    per_sheet = dict(search.stats.get("per_sheet") or {})
    per_sheet[str(sheet.id)] = {"matches": len(matches), "seconds": round(t5 - t0, 3), "proposals_cached": cached, "proposals_computed": computed}
    search.stats = {
        **search.stats,
        "proposals_computed": search.stats.get("proposals_computed", 0) + computed,
        "proposals_cached": search.stats.get("proposals_cached", 0) + cached,
        "matches": search.stats.get("matches", 0) + len(matches),
        "timings": timings,
        "per_sheet": per_sheet,
    }


def _centre_in(bbox, region) -> bool:
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    return region[0] <= cx <= region[2] and region[1] <= cy <= region[3]


def find_existing_entity(sheet: Sheet, bbox: list[float], exclude_ids=()) -> Entity | None:
    """The occurrence already covering this symbol, if any (duplicate protection).

    An entity matches when its own symbol boundary overlaps the box, or, for
    point markers without a boundary, when its marker lies inside the box
    (slightly enlarged so a marker on the edge still counts).
    """
    width = bbox[2] - bbox[0]
    height = bbox[3] - bbox[1]
    grown = [bbox[0] - width * 0.1, bbox[1] - height * 0.1, bbox[2] + width * 0.1, bbox[3] + height * 0.1]
    candidates = (
        Entity.objects.select_related("entity_type", "boq_item")
        .filter(sheet=sheet, entity_type__category__in=POINT_CATEGORIES)
        .exclude(id__in=list(exclude_ids))
    )
    best = None
    for entity in candidates:
        if entity.bbox and len(entity.bbox) == 4:
            hit = same_symbol(entity.bbox, bbox, 0.3)
        elif entity.x is not None and entity.y is not None:
            hit = grown[0] <= entity.x <= grown[2] and grown[1] <= entity.y <= grown[3]
        else:
            hit = False
        if hit:
            cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
            distance = math.hypot((entity.x or cx) - cx, (entity.y or cy) - cy)
            if best is None or distance < best[0]:
                best = (distance, entity)
    return best[1] if best else None


def _previously_rejected(search: SimilaritySearch, sheet: Sheet, bbox: list[float]) -> MatchDecision | None:
    """Latest decision at this location for this template, if it is a rejection."""
    decisions = MatchDecision.objects.filter(project=search.project, template=search.template, sheet=sheet).order_by("-created_at")
    for decision in decisions:
        if same_symbol(decision.bbox, bbox, 0.5):
            return decision if decision.action == MatchDecision.Action.REJECTED else None
    return None


def _store_matches(search: SimilaritySearch, sheet: Sheet, matches) -> None:
    examples = list(search.template.examples.filter(sheet=sheet, polarity=SymbolExample.Polarity.POSITIVE))
    rows = []
    for match in matches:
        kind = SimilarityMatch.Kind.NEW
        status = SimilarityMatch.Status.PROPOSED
        existing = find_existing_entity(sheet, match.bbox)
        if existing is not None:
            kind = (
                SimilarityMatch.Kind.CONFIRMED
                if existing.verification == Entity.Verification.VERIFIED
                else SimilarityMatch.Kind.EXISTING
            )
        elif any(same_symbol(e.bbox, match.bbox, 0.5) for e in examples):
            kind = SimilarityMatch.Kind.EXAMPLE
        elif _previously_rejected(search, sheet, match.bbox) is not None:
            kind = SimilarityMatch.Kind.PREVIOUSLY_REJECTED
            status = SimilarityMatch.Status.REJECTED
        rows.append(
            SimilarityMatch(
                search=search,
                sheet=sheet,
                bbox=match.bbox,
                rotation=match.rotation,
                mirrored=match.mirrored,
                scale=match.scale,
                score=round(match.score, 4),
                components={k: (None if v is None else round(float(v), 4)) for k, v in match.components.items()},
                flags=match.flags,
                tags=match.tags,
                kind=kind,
                status=status,
                existing_entity=existing,
            )
        )
    SimilarityMatch.objects.bulk_create(rows)


# ---------------------------------------------------------------------------
# Review decisions (plan → preview → apply)
# ---------------------------------------------------------------------------
UNSET = object()


def _target_type(match: SimilarityMatch, template: SymbolTemplate, override: EntityType | None) -> EntityType | None:
    return override or match.proposed_entity_type or template.entity_type or default_entity_type(template.category)


def _target_item(match: SimilarityMatch, template: SymbolTemplate, override):
    if override is not UNSET:
        return override
    if match.proposed_boq_set:
        return match.proposed_boq_item
    return template.boq_item


def plan_decisions(
    search: SimilaritySearch,
    match_ids: list[str],
    action: str,
    *,
    entity_type_id=None,
    boq_item_id=UNSET,
) -> dict:
    """Work out exactly what a bulk decision would change, without changing it."""
    if action not in ("accept", "reject", "reset"):
        raise SimilarityError("Action must be accept, reject or reset.", 400)
    ids = list(dict.fromkeys(str(v) for v in match_ids))
    if not ids:
        raise SimilarityError("Select at least one match.", 400)
    project = search.project
    template = search.template
    type_override = _entity_type(project, entity_type_id, template.category) if entity_type_id else None
    item_override = UNSET if boq_item_id is UNSET else _boq_item(project, boq_item_id)
    matches = {
        str(m.id): m
        for m in search.matches.select_related(
            "sheet__drawing", "existing_entity__entity_type", "existing_entity__boq_item", "entity__boq_item", "proposed_entity_type", "proposed_boq_item"
        ).filter(id__in=ids)
    }
    missing = [i for i in ids if i not in matches]
    if missing:
        raise SimilarityError("Some selected matches are not part of this search.", 400)
    operations: list[dict] = []
    item_deltas: dict[str, int] = {}
    planned_new: dict[str, list[tuple[list[float], str]]] = {}
    planned_existing: set[str] = set()

    def bump(item_id, delta):
        if item_id:
            item_deltas[str(item_id)] = item_deltas.get(str(item_id), 0) + delta

    for match_id in ids:
        match = matches[match_id]
        op = {"match_id": match_id, "sheet_id": str(match.sheet_id), "bbox": match.bbox}
        if action == "accept":
            if match.status == SimilarityMatch.Status.ACCEPTED:
                operations.append({**op, "op": "skip", "reason": "already accepted"})
                continue
            entity_type = _target_type(match, template, type_override)
            if entity_type is None:
                raise SimilarityError("Choose a classification for these symbols before accepting.", 400)
            item = _target_item(match, template, item_override)
            # Collapse onto a new occurrence already planned in this batch.
            twin = next(
                (ref for box, ref in planned_new.get(str(match.sheet_id), []) if same_symbol(box, match.bbox, 0.3)),
                None,
            )
            if twin is not None:
                operations.append({**op, "op": "duplicate", "duplicate_of": twin, "reason": "overlaps another match in this batch"})
                continue
            existing = match.existing_entity
            if existing is None or not Entity.objects.filter(id=existing.id).exists():
                existing = find_existing_entity(match.sheet, match.bbox)
            if existing is not None:
                if str(existing.id) in planned_existing:
                    operations.append({**op, "op": "duplicate", "entity_id": str(existing.id), "reason": "same occurrence as another match in this batch"})
                    continue
                planned_existing.add(str(existing.id))
                new_type = type_override if (type_override and type_override.id != existing.entity_type_id) else None
                if new_type is not None and (new_type.category in POINT_CATEGORIES) is False:
                    new_type = None
                if item_override is not UNSET:
                    new_item = item_override
                elif existing.boq_item_id is None and item is not None:
                    new_item = item
                else:
                    new_item = existing.boq_item
                can_count = bool(
                    existing.sheet.counts_toward_quantities
                    and existing.duplicate_of_id is None
                )
                if existing.verification == Entity.Verification.REJECTED:
                    # Accepting confirms a rejected occurrence: it starts counting
                    # again on its (new) row and never counted on the old one.
                    if can_count:
                        bump(new_item.id if new_item else None, +1)
                elif (new_item.id if new_item else None) != existing.boq_item_id:
                    if is_counted_entity(existing):
                        bump(existing.boq_item_id, -1)
                    if can_count:
                        bump(new_item.id if new_item else None, +1)
                operations.append(
                    {
                        **op,
                        "op": "merge",
                        "entity_id": str(existing.id),
                        "entity_label": existing.reference,
                        "entity_type_id": str(new_type.id) if new_type else str(existing.entity_type_id),
                        "entity_type_code": new_type.code if new_type else existing.entity_type.code,
                        "reclassified": new_type is not None,
                        "boq_item_id": str(new_item.id) if new_item else None,
                        "was_verified": existing.verification == Entity.Verification.VERIFIED,
                    }
                )
                continue
            ref = f"new:{match_id}"
            planned_new.setdefault(str(match.sheet_id), []).append((match.bbox, ref))
            if match.sheet.counts_toward_quantities:
                bump(item.id if item else None, +1)
            operations.append(
                {
                    **op,
                    "op": "create",
                    "ref": ref,
                    "entity_type_id": str(entity_type.id),
                    "entity_type_code": entity_type.code,
                    "boq_item_id": str(item.id) if item else None,
                }
            )
        elif action == "reject":
            if match.status == SimilarityMatch.Status.REJECTED:
                operations.append({**op, "op": "skip", "reason": "already rejected"})
                continue
            removal = _removal(match)
            if removal and removal.get("counted"):
                bump(removal.get("boq_item_id"), -1)
            operations.append({**op, "op": "reject", "remove_entity": removal})
        else:  # reset
            if match.status == SimilarityMatch.Status.PROPOSED:
                operations.append({**op, "op": "skip", "reason": "no decision to undo"})
                continue
            removal = _removal(match)
            if removal and removal.get("counted"):
                bump(removal.get("boq_item_id"), -1)
            operations.append({**op, "op": "reset", "remove_entity": removal})
    items = _item_impacts(project, item_deltas)
    # Server-side Decimal total; None when any affected row has no rate (a
    # partial total would be misleading, and null must never be treated as 0).
    if any(row["amount_delta"] is None for row in items):
        net_amount_delta = None
    else:
        net_amount_delta = str(
            sum((Decimal(row["amount_delta"]) for row in items), Decimal("0")).quantize(MONEY)
        )
    return {
        "action": action,
        "operations": operations,
        "summary": _summary(operations),
        "items": items,
        "net_amount_delta": net_amount_delta,
    }


def _removal(match: SimilarityMatch) -> dict | None:
    """The occurrence an accepted match created, which undoing the accept removes."""
    if match.status != SimilarityMatch.Status.ACCEPTED or not match.created_entity or not match.entity_id:
        return None
    entity = Entity.objects.select_related("boq_item", "sheet").filter(id=match.entity_id).first()
    if entity is None:
        return None
    return {
        "entity_id": str(entity.id),
        "label": entity.reference,
        "boq_item_id": str(entity.boq_item_id) if entity.boq_item_id else None,
        # Only count-eligible occurrences move a quantity when removed.
        "counted": is_counted_entity(entity),
    }


def _summary(operations: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for op in operations:
        counts[op["op"]] = counts.get(op["op"], 0) + 1
    removed = sum(1 for op in operations if op.get("remove_entity"))
    return {
        "selected": len(operations),
        "new_occurrences": counts.get("create", 0),
        "existing_confirmed": counts.get("merge", 0),
        "reclassified": sum(1 for op in operations if op.get("reclassified")),
        "duplicates_collapsed": counts.get("duplicate", 0),
        "rejected": counts.get("reject", 0),
        "reset": counts.get("reset", 0),
        "skipped": counts.get("skip", 0),
        "occurrences_removed": removed,
        "unlinked_new": sum(1 for op in operations if op["op"] == "create" and not op.get("boq_item_id")),
    }


def _item_impacts(project: Project, deltas: dict[str, int]) -> list[dict]:
    impacts = []
    if not deltas:
        return impacts
    items = BOQItem.objects.filter(id__in=list(deltas), section__project=project)
    for item in items:
        delta = deltas.get(str(item.id), 0)
        if delta == 0:
            continue
        linked = item.linked_count  # rejected links never count
        derived_before = (Decimal(linked) + item.quantity_adjustment).quantize(QTY)
        derived_after = (Decimal(linked + delta) + item.quantity_adjustment).quantize(QTY)
        overridden = item.override_quantity is not None
        effective_before = item.effective_quantity
        effective_after = item.override_quantity.quantize(QTY) if overridden else derived_after
        amount_before = (item.rate * effective_before).quantize(MONEY, rounding=ROUND_HALF_UP) if item.rate is not None else None
        amount_after = (item.rate * effective_after).quantize(MONEY, rounding=ROUND_HALF_UP) if item.rate is not None else None
        impacts.append(
            {
                "item_id": str(item.id),
                "code": item.code,
                "description": item.description,
                "unit": item.unit,
                "linked_before": linked,
                "linked_after": linked + delta,
                "count_delta": delta,
                "derived_before": str(derived_before),
                "derived_after": str(derived_after),
                "effective_before": str(effective_before),
                "effective_after": str(effective_after),
                "overridden": overridden,
                "rate": str(item.rate) if item.rate is not None else None,
                "amount_before": str(amount_before) if amount_before is not None else None,
                "amount_after": str(amount_after) if amount_after is not None else None,
                "amount_delta": str(amount_after - amount_before) if amount_before is not None else None,
                "verification_state": item.verification_state,
                "will_invalidate_verification": item.verified_at is not None and effective_after != effective_before,
            }
        )
    impacts.sort(key=lambda row: (row["code"], row["description"]))
    return impacts


@transaction.atomic
def apply_decisions(
    search: SimilaritySearch,
    match_ids: list[str],
    action: str,
    *,
    entity_type_id=None,
    boq_item_id=UNSET,
    learn: bool = False,
) -> dict:
    """Apply a decision exactly as :func:`plan_decisions` previews it."""
    plan = plan_decisions(search, match_ids, action, entity_type_id=entity_type_id, boq_item_id=boq_item_id)
    template = search.template
    project = search.project
    now = timezone.now()
    created_refs: dict[str, Entity] = {}
    negatives_added = 0
    matches = {str(m.id): m for m in search.matches.select_related("sheet__drawing", "entity").filter(id__in=[op["match_id"] for op in plan["operations"]])}
    for op in plan["operations"]:
        match = matches[op["match_id"]]
        kind = op["op"]
        if kind == "skip":
            continue
        if kind == "create":
            entity_type = EntityType.objects.get(id=op["entity_type_id"])
            cx, cy = (match.bbox[0] + match.bbox[2]) / 2, (match.bbox[1] + match.bbox[3]) / 2
            try:
                entity = entity_service.create_entity(
                    match.sheet,
                    entity_type,
                    x=cx,
                    y=cy,
                    bbox=match.bbox,
                    boq_item_id=op.get("boq_item_id"),
                    source=Entity.Source.DETECTED,
                    verification=Entity.Verification.VERIFIED,
                    confidence=round(match.score, 4),
                    notes=f"Accepted from Find Similar ({template.name}).",
                )
            except entity_service.InvalidEntity as exc:
                raise SimilarityError(str(exc), 400) from exc
            created_refs[op["ref"]] = entity
            _decide(match, SimilarityMatch.Status.ACCEPTED, entity, created=True, now=now)
            _record(project, search, match, MatchDecision.Action.ACCEPTED, entity, {"entity_type": entity_type.code, "boq_item_id": op.get("boq_item_id")})
        elif kind == "merge":
            entity = Entity.objects.select_related("entity_type").get(id=op["entity_id"])
            patch: dict = {"verification": Entity.Verification.VERIFIED}
            if op.get("reclassified"):
                patch["entity_type"] = EntityType.objects.get(id=op["entity_type_id"])
            if op.get("boq_item_id") != (str(entity.boq_item_id) if entity.boq_item_id else None):
                patch["boq_item_id"] = op.get("boq_item_id")
            try:
                entity_service.update_entity(entity, **patch)
            except entity_service.InvalidEntity as exc:
                raise SimilarityError(str(exc), 400) from exc
            if not entity.bbox:
                entity.bbox = match.bbox
                entity.save(update_fields=["bbox", "updated_at"])
            _decide(match, SimilarityMatch.Status.ACCEPTED, entity, created=False, now=now, existing=entity)
            _record(project, search, match, MatchDecision.Action.MERGED, entity, {"reclassified": op.get("reclassified", False)})
        elif kind == "duplicate":
            target = created_refs.get(op.get("duplicate_of", "")) or (
                Entity.objects.filter(id=op.get("entity_id")).first() if op.get("entity_id") else None
            )
            _decide(match, SimilarityMatch.Status.ACCEPTED, target, created=False, now=now, existing=target)
            _record(project, search, match, MatchDecision.Action.MERGED, target, {"duplicate": True})
        elif kind in ("reject", "reset"):
            removal = op.get("remove_entity")
            if removal:
                entity = Entity.objects.filter(id=removal["entity_id"]).first()
                if entity is not None:
                    entity_service.delete_entity(entity)
            if kind == "reject":
                _decide(match, SimilarityMatch.Status.REJECTED, None, created=False, now=now, keep_existing=True)
                _record(project, search, match, MatchDecision.Action.REJECTED, None, {"removed_entity": removal})
                if learn:
                    _example, added = _store_example(
                        template, match.sheet, match.bbox, SymbolExample.Polarity.NEGATIVE,
                        SymbolExample.SourceKind.MATCH, str(match.id), note="Rejected match",
                    )
                    negatives_added += int(added)
            else:
                _decide(match, SimilarityMatch.Status.PROPOSED, None, created=False, now=None, keep_existing=True)
                _record(project, search, match, MatchDecision.Action.RESET, None, {"removed_entity": removal})
    return {
        **plan,
        "applied": True,
        "negatives_added": negatives_added,
        "created_entity_ids": [str(e.id) for e in created_refs.values()],
        "history": history_service.status(project),
    }


def _decide(match, status, entity, *, created: bool, now, existing=None, keep_existing: bool = False) -> None:
    match.status = status
    match.entity = entity
    match.created_entity = created
    if existing is not None:
        match.existing_entity = existing
        match.kind = SimilarityMatch.Kind.EXISTING if match.kind == SimilarityMatch.Kind.NEW else match.kind
    elif not keep_existing and status == SimilarityMatch.Status.PROPOSED:
        match.existing_entity = None
    match.decided_at = now
    match.save()


def _record(project, search, match, action, entity, details) -> None:
    MatchDecision.objects.create(
        project=project,
        template=search.template,
        search=search,
        match=match,
        sheet=match.sheet,
        bbox=match.bbox,
        category=search.template.category,
        action=action,
        entity_id_value=str(entity.id) if entity else "",
        score=match.score,
        details=details,
    )


@transaction.atomic
def update_match(match: SimilarityMatch, payload: dict) -> SimilarityMatch:
    """Change a match's proposed classification / bill row (and its occurrence if accepted)."""
    project = match.search.project
    template = match.search.template
    if "entity_type_id" in payload:
        match.proposed_entity_type = _entity_type(project, payload["entity_type_id"], template.category)
    if "boq_item_id" in payload:
        match.proposed_boq_item = _boq_item(project, payload["boq_item_id"])
        match.proposed_boq_set = True
    match.save()
    if match.status == SimilarityMatch.Status.ACCEPTED and match.entity_id:
        entity = Entity.objects.select_related("entity_type").filter(id=match.entity_id).first()
        if entity is not None:
            patch: dict = {}
            if "entity_type_id" in payload and match.proposed_entity_type and match.proposed_entity_type.id != entity.entity_type_id:
                patch["entity_type"] = match.proposed_entity_type
            if "boq_item_id" in payload:
                patch["boq_item_id"] = str(match.proposed_boq_item_id) if match.proposed_boq_item_id else None
            if patch:
                try:
                    entity_service.update_entity(entity, **patch)
                except entity_service.InvalidEntity as exc:
                    raise SimilarityError(str(exc), 400) from exc
    return match


def decision_history(project: Project, limit: int = 200, sheet_id=None, template_id=None) -> list[dict]:
    queryset = MatchDecision.objects.filter(project=project).select_related("sheet", "template")
    if sheet_id:
        queryset = queryset.filter(sheet_id=sheet_id)
    if template_id:
        queryset = queryset.filter(template_id=template_id)
    return [
        {
            "id": str(d.id),
            "action": d.action,
            "template_id": str(d.template_id) if d.template_id else None,
            "template_name": d.template.name if d.template_id else None,
            "search_id": str(d.search_id) if d.search_id else None,
            "match_id": str(d.match_id) if d.match_id else None,
            "sheet_id": str(d.sheet_id),
            "sheet_label": d.sheet.display_name,
            "bbox": d.bbox,
            "category": d.category,
            "entity_id": d.entity_id_value or None,
            "score": d.score,
            "details": d.details,
            "created_at": d.created_at.isoformat(),
        }
        for d in queryset[:limit]
    ]


def training_export(project: Project) -> dict:
    """Feedback export for model training: refused without explicit consent."""
    settings = settings_for(project)
    if not settings.training_consent:
        raise SimilarityError(
            "Model training on this project's drawings needs explicit permission. "
            "Enable it in Find Similar settings first.",
            403,
        )
    examples = SymbolExample.objects.filter(project=project).select_related("template", "sheet")
    return {
        "project_id": str(project.id),
        "consent_changed_at": settings.consent_changed_at.isoformat() if settings.consent_changed_at else None,
        "examples": [
            {
                "template": e.template.name,
                "category": e.template.category,
                "polarity": e.polarity,
                "sheet_id": str(e.sheet_id),
                "page_number": e.sheet.page_number,
                "bbox": e.bbox,
            }
            for e in examples
        ],
        "decisions": decision_history(project, limit=10_000),
    }


def set_consent(project: Project, consent: bool, note: str = "") -> SimilaritySettings:
    settings = settings_for(project)
    if settings.training_consent != consent:
        settings.training_consent = consent
        settings.consent_changed_at = timezone.now()
    settings.consent_note = (note or "")[:300]
    settings.save()
    return settings


def settings_payload(project: Project) -> dict:
    settings = settings_for(project)
    return {
        "training_consent": settings.training_consent,
        "consent_changed_at": settings.consent_changed_at.isoformat() if settings.consent_changed_at else None,
        "consent_note": settings.consent_note,
        "feedback": {
            "positive_examples": SymbolExample.objects.filter(project=project, polarity="positive").count(),
            "negative_examples": SymbolExample.objects.filter(project=project, polarity="negative").count(),
            "decisions": MatchDecision.objects.filter(project=project).count(),
        },
        "notice": (
            "Examples and accept/reject decisions improve matching inside this project only. "
            "They are never used to train models or shared with other projects unless you enable "
            "training permission."
        ),
    }
