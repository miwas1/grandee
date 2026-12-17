"""Annotation-set persistence, export, import and comparison services."""
from __future__ import annotations

from django.db import transaction

from core.models import Drawing, Sheet

from . import annotations as annotation_schema
from .models import AnnotationObject, AnnotationPage, AnnotationRegion, AnnotationSet


class AnnotationServiceError(Exception):
    """A benchmark annotation operation is not allowed."""


def _ensure_editable(annotation_set: AnnotationSet) -> None:
    if annotation_set.status == AnnotationSet.Status.FROZEN:
        raise AnnotationServiceError(
            "This annotation version is frozen. Create a new version or unfreeze it first."
        )


def _sheet_for(annotation_set: AnnotationSet, sheet: Sheet) -> Sheet:
    if sheet.drawing_id != annotation_set.drawing_id:
        raise AnnotationServiceError("The sheet does not belong to this annotation set's drawing.")
    return sheet


def _page_for(annotation_set: AnnotationSet, sheet: Sheet) -> AnnotationPage:
    page, _ = AnnotationPage.objects.get_or_create(annotation_set=annotation_set, sheet=sheet)
    return page


def _check_ground_truth(annotation_set: AnnotationSet, wanted: bool) -> None:
    if not wanted:
        return
    if annotation_set.origin == AnnotationSet.Origin.AI:
        raise AnnotationServiceError(
            "AI-generated annotations cannot be ground truth. Have a reviewer confirm them into a human version."
        )
    if annotation_set.annotation_objects.filter(source=AnnotationObject.Source.AI).exists():
        raise AnnotationServiceError(
            "A version containing AI-generated objects cannot be ground truth until a reviewer confirms them."
        )


def set_summary(annotation_set: AnnotationSet) -> dict:
    objects = list(annotation_set.annotation_objects.all())
    pages = {page.sheet_id: page for page in annotation_set.pages.all()}
    return {
        "id": str(annotation_set.id),
        "drawing_id": str(annotation_set.drawing_id),
        "version_label": annotation_set.version_label,
        "reviewer": annotation_set.reviewer,
        "notes": annotation_set.notes,
        "origin": annotation_set.origin,
        "document_format": annotation_set.document_format,
        "is_ground_truth": annotation_set.is_ground_truth,
        "status": annotation_set.status,
        "created_at": annotation_set.created_at.isoformat(),
        "updated_at": annotation_set.updated_at.isoformat(),
        "object_count": len(objects),
        "door_count": sum(1 for obj in objects if obj.category == AnnotationObject.Category.DOOR),
        "window_count": sum(1 for obj in objects if obj.category == AnnotationObject.Category.WINDOW),
        "ambiguous_count": sum(1 for obj in objects if obj.ambiguous),
        "unconfirmed_count": sum(1 for obj in objects if not obj.classification_confirmed),
        "region_count": annotation_set.regions.count(),
        "fully_annotated_pages": sum(
            1 for page in pages.values() if page.status == AnnotationPage.Status.FULLY_ANNOTATED
        ),
        "page_count": annotation_set.drawing.sheets.count(),
    }


def object_payload(obj: AnnotationObject) -> dict:
    return {
        "id": str(obj.id),
        "annotation_set_id": str(obj.annotation_set_id),
        "sheet_id": str(obj.sheet_id),
        "category": obj.category,
        "geometry_type": obj.geometry_type,
        "bbox": obj.bbox,
        "segment": obj.segment,
        "tag": obj.tag,
        "classification_confirmed": obj.classification_confirmed,
        "ambiguous": obj.ambiguous,
        "source": obj.source,
        "notes": obj.notes,
        "created_at": obj.created_at.isoformat(),
        "updated_at": obj.updated_at.isoformat(),
    }


def region_payload(region: AnnotationRegion) -> dict:
    return {
        "id": str(region.id),
        "annotation_set_id": str(region.annotation_set_id),
        "sheet_id": str(region.sheet_id),
        "kind": region.kind,
        "bbox": region.bbox,
        "label": region.label,
        "notes": region.notes,
        "source": region.source,
        "created_at": region.created_at.isoformat(),
    }


def set_payload(annotation_set: AnnotationSet) -> dict:
    """Full annotation set with every sheet, object and region."""
    sheets = list(annotation_set.drawing.sheets.all().order_by("page_number"))
    pages = {page.sheet_id: page for page in annotation_set.pages.all()}
    objects_by_sheet: dict = {}
    for obj in annotation_set.annotation_objects.all().order_by("created_at", "id"):
        objects_by_sheet.setdefault(obj.sheet_id, []).append(object_payload(obj))
    regions_by_sheet: dict = {}
    for region in annotation_set.regions.all().order_by("created_at", "id"):
        regions_by_sheet.setdefault(region.sheet_id, []).append(region_payload(region))
    page_rows = []
    for sheet in sheets:
        page = pages.get(sheet.id)
        page_rows.append(
            {
                "sheet_id": str(sheet.id),
                "page_number": sheet.page_number,
                "sheet_number": sheet.sheet_number,
                "title": sheet.title,
                "width_pt": sheet.width_pt,
                "height_pt": sheet.height_pt,
                "status": page.status if page else AnnotationPage.Status.UNANNOTATED,
                "notes": page.notes if page else "",
                "objects": objects_by_sheet.get(sheet.id, []),
                "regions": regions_by_sheet.get(sheet.id, []),
            }
        )
    return {
        **set_summary(annotation_set),
        "drawing": {
            "id": str(annotation_set.drawing_id),
            "filename": annotation_set.drawing.original_filename,
            "title": annotation_set.drawing.title,
            "sha256": annotation_set.drawing.sha256,
            "page_count": annotation_set.drawing.page_count,
            "project": annotation_set.drawing.project.name,
        },
        "pages": page_rows,
    }


def _drawing_format(drawing: Drawing) -> str:
    """Classify a drawing's first page as vector, raster or hybrid."""
    try:
        from grids.detection.config import GridDetectionConfig
        from grids.detection.vector import extract_vector

        path = drawing.file.path
        with open(path, "rb") as handle:
            data = handle.read()
        config = GridDetectionConfig()
        geometry = extract_vector(
            data, 1, config.bubble_min_radius_pt, config.bubble_max_radius_pt
        )
        if geometry.image_coverage >= 0.5 and len(geometry.segments) < 40:
            return "raster"
        if geometry.image_coverage >= 0.5:
            return "hybrid"
        return "vector"
    except Exception:  # pragma: no cover - defensive for missing/broken files
        return ""


def export_payload(annotation_set: AnnotationSet) -> dict:
    """Build the version-1 reference annotation export document."""
    drawing = annotation_set.drawing
    pages = {page.sheet_id: page for page in annotation_set.pages.all()}
    objects_by_sheet: dict = {}
    for obj in annotation_set.annotation_objects.all().order_by("created_at", "id"):
        objects_by_sheet.setdefault(obj.sheet_id, []).append(
            {
                "id": str(obj.id),
                "category": obj.category,
                "geometry_type": obj.geometry_type,
                "bbox": obj.bbox if obj.geometry_type == AnnotationObject.Geometry.BBOX else [],
                "segment": obj.segment if obj.geometry_type == AnnotationObject.Geometry.SEGMENT else [],
                "tag": obj.tag,
                "classification_confirmed": obj.classification_confirmed,
                "ambiguous": obj.ambiguous,
                "source": obj.source,
                "notes": obj.notes,
            }
        )
    regions_by_sheet: dict = {}
    for region in annotation_set.regions.all().order_by("created_at", "id"):
        regions_by_sheet.setdefault(region.sheet_id, []).append(
            {
                "id": str(region.id),
                "kind": region.kind,
                "bbox": region.bbox,
                "label": region.label,
                "notes": region.notes,
                "source": region.source,
            }
        )
    document_format = annotation_set.document_format or _drawing_format(drawing)
    document_pages = []
    for sheet in drawing.sheets.all().order_by("page_number"):
        page = pages.get(sheet.id)
        document_pages.append(
            {
                "page_number": sheet.page_number,
                "sheet_id": str(sheet.id),
                "width_pt": sheet.width_pt,
                "height_pt": sheet.height_pt,
                "annotation_status": page.status if page else AnnotationPage.Status.UNANNOTATED,
                "objects": objects_by_sheet.get(sheet.id, []),
                "regions": regions_by_sheet.get(sheet.id, []),
            }
        )
    identity_map = []
    for sheet in drawing.sheets.all().order_by("page_number"):
        identity_map.append(
            {
                "drawing_id": str(drawing.id),
                "sha256": drawing.sha256,
                "file_revision": drawing.sha256,
                "page_number": sheet.page_number,
                "region": "",
                "sheet_revision": sheet.revision,
            }
        )
    if not identity_map:
        identity_map.append(
            {
                "drawing_id": str(drawing.id),
                "sha256": drawing.sha256,
                "file_revision": drawing.sha256,
                "region": "",
            }
        )
    return {
        "schema_version": annotation_schema.SCHEMA_VERSION,
        "kind": annotation_schema.KIND,
        "annotation_set": {
            "id": str(annotation_set.id),
            "version_label": annotation_set.version_label,
            "reviewer": annotation_set.reviewer,
            "origin": annotation_set.origin,
            "is_ground_truth": annotation_set.is_ground_truth,
            "status": annotation_set.status,
            "notes": annotation_set.notes,
        },
        "identity_map": identity_map,
        "drawing": {
            "id": str(drawing.id),
            "filename": drawing.original_filename,
            "sha256": drawing.sha256,
            "page_count": drawing.page_count,
        },
        "documents": [
            {
                "drawing_id": str(drawing.id),
                "filename": drawing.original_filename,
                "sha256": drawing.sha256,
                "file_revision": drawing.sha256,
                "project": drawing.project.name,
                "format": document_format,
                "pages": document_pages,
            }
        ],
    }


@transaction.atomic
def create_set(
    drawing: Drawing,
    *,
    version_label: str,
    reviewer: str = "",
    notes: str = "",
    origin: str = AnnotationSet.Origin.HUMAN,
    is_ground_truth: bool = False,
    document_format: str = "",
) -> AnnotationSet:
    version_label = version_label.strip()
    if not version_label:
        raise AnnotationServiceError("A version label is required.")
    if origin not in AnnotationSet.Origin.values:
        raise AnnotationServiceError("Unknown annotation origin.")
    if origin == AnnotationSet.Origin.AI and is_ground_truth:
        raise AnnotationServiceError(
            "AI-generated annotations cannot be ground truth. Have a reviewer confirm them into a human version."
        )
    if AnnotationSet.objects.filter(drawing=drawing, version_label=version_label).exists():
        raise AnnotationServiceError(
            f"Version '{version_label}' already exists for this drawing. Use a new version label."
        )
    annotation_set = AnnotationSet.objects.create(
        drawing=drawing,
        version_label=version_label,
        reviewer=reviewer.strip(),
        notes=notes.strip(),
        origin=origin,
        document_format=document_format.strip().lower()[:20],
        is_ground_truth=bool(is_ground_truth) and origin != AnnotationSet.Origin.AI,
    )
    for sheet in drawing.sheets.all():
        AnnotationPage.objects.get_or_create(annotation_set=annotation_set, sheet=sheet)
    return annotation_set


@transaction.atomic
def update_set(annotation_set: AnnotationSet, **fields) -> AnnotationSet:
    if "version_label" in fields and fields["version_label"] is not None:
        label = fields["version_label"].strip()
        if not label:
            raise AnnotationServiceError("A version label is required.")
        if (
            AnnotationSet.objects.filter(
                drawing=annotation_set.drawing, version_label=label
            )
            .exclude(pk=annotation_set.pk)
            .exists()
        ):
            raise AnnotationServiceError(f"Version '{label}' already exists for this drawing.")
        annotation_set.version_label = label
    if "reviewer" in fields and fields["reviewer"] is not None:
        annotation_set.reviewer = fields["reviewer"].strip()[:120]
    if "notes" in fields and fields["notes"] is not None:
        annotation_set.notes = fields["notes"]
    if "origin" in fields and fields["origin"] is not None:
        if fields["origin"] not in AnnotationSet.Origin.values:
            raise AnnotationServiceError("Unknown annotation origin.")
        annotation_set.origin = fields["origin"]
        if annotation_set.origin == AnnotationSet.Origin.AI:
            annotation_set.is_ground_truth = False
    if "status" in fields and fields["status"] is not None:
        if fields["status"] not in AnnotationSet.Status.values:
            raise AnnotationServiceError("Unknown annotation set status.")
        annotation_set.status = fields["status"]
    if "is_ground_truth" in fields and fields["is_ground_truth"] is not None:
        wanted = bool(fields["is_ground_truth"])
        _check_ground_truth(annotation_set, wanted)
        annotation_set.is_ground_truth = wanted
    annotation_set.save()
    return annotation_set


@transaction.atomic
def create_object(
    annotation_set: AnnotationSet,
    sheet: Sheet,
    *,
    category: str,
    geometry_type: str = AnnotationObject.Geometry.BBOX,
    bbox: list | None = None,
    segment: list | None = None,
    tag: str = "",
    ambiguous: bool = False,
    source: str = AnnotationObject.Source.MANUAL,
    notes: str = "",
    classification_confirmed: bool = False,
) -> AnnotationObject:
    _ensure_editable(annotation_set)
    _sheet_for(annotation_set, sheet)
    if category not in AnnotationObject.Category.values:
        raise AnnotationServiceError("Unknown category. Use door or window.")
    if geometry_type not in AnnotationObject.Geometry.values:
        raise AnnotationServiceError("Unknown geometry type. Use bbox or segment.")
    if source not in AnnotationObject.Source.values:
        raise AnnotationServiceError("Unknown annotation source.")
    if source == AnnotationObject.Source.AI and classification_confirmed:
        raise AnnotationServiceError(
            "AI-generated objects cannot be auto-confirmed. A reviewer must confirm the classification."
        )
    try:
        if geometry_type == AnnotationObject.Geometry.BBOX:
            clean_bbox = annotation_schema.validate_bbox(bbox)
            clean_segment: list = []
        else:
            clean_segment = annotation_schema.validate_segment(segment)
            clean_bbox = []
    except annotation_schema.AnnotationError as exc:
        raise AnnotationServiceError(str(exc)) from exc
    obj = AnnotationObject.objects.create(
        annotation_set=annotation_set,
        sheet=sheet,
        category=category,
        geometry_type=geometry_type,
        bbox=clean_bbox,
        segment=clean_segment,
        tag=tag.strip()[:60],
        classification_confirmed=bool(classification_confirmed) and source != AnnotationObject.Source.AI,
        ambiguous=bool(ambiguous),
        source=source,
        notes=notes,
    )
    page = _page_for(annotation_set, sheet)
    if page.status == AnnotationPage.Status.UNANNOTATED:
        page.status = AnnotationPage.Status.IN_PROGRESS
        page.save(update_fields=["status", "updated_at"])
    return obj


@transaction.atomic
def update_object(obj: AnnotationObject, **fields) -> AnnotationObject:
    annotation_set = obj.annotation_set
    _ensure_editable(annotation_set)
    if "category" in fields and fields["category"] is not None:
        if fields["category"] not in AnnotationObject.Category.values:
            raise AnnotationServiceError("Unknown category. Use door or window.")
        obj.category = fields["category"]
    if "tag" in fields and fields["tag"] is not None:
        obj.tag = fields["tag"].strip()[:60]
    if "ambiguous" in fields and fields["ambiguous"] is not None:
        obj.ambiguous = bool(fields["ambiguous"])
    if "notes" in fields and fields["notes"] is not None:
        obj.notes = fields["notes"]
    if "classification_confirmed" in fields and fields["classification_confirmed"] is not None:
        wanted = bool(fields["classification_confirmed"])
        if wanted and obj.source == AnnotationObject.Source.AI:
            raise AnnotationServiceError(
                "AI-generated objects cannot be confirmed as ground truth without a human version."
            )
        obj.classification_confirmed = wanted
    if "geometry_type" in fields and fields["geometry_type"] is not None:
        if fields["geometry_type"] not in AnnotationObject.Geometry.values:
            raise AnnotationServiceError("Unknown geometry type. Use bbox or segment.")
        obj.geometry_type = fields["geometry_type"]
    if "bbox" in fields and fields["bbox"] is not None:
        try:
            obj.bbox = annotation_schema.validate_bbox(fields["bbox"])
        except annotation_schema.AnnotationError as exc:
            raise AnnotationServiceError(str(exc)) from exc
    if "segment" in fields and fields["segment"] is not None:
        try:
            obj.segment = annotation_schema.validate_segment(fields["segment"])
        except annotation_schema.AnnotationError as exc:
            raise AnnotationServiceError(str(exc)) from exc
    # Keep geometry fields consistent with the chosen geometry type.
    if obj.geometry_type == AnnotationObject.Geometry.BBOX:
        if not obj.bbox:
            raise AnnotationServiceError("A bounding-box object needs a bbox.")
        obj.segment = []
    else:
        if not obj.segment:
            raise AnnotationServiceError("A segment object needs an opening segment.")
        obj.bbox = []
    obj.save()
    return obj


@transaction.atomic
def delete_object(obj: AnnotationObject) -> None:
    _ensure_editable(obj.annotation_set)
    obj.delete()


@transaction.atomic
def create_region(
    annotation_set: AnnotationSet,
    sheet: Sheet,
    *,
    kind: str,
    bbox: list,
    label: str = "",
    notes: str = "",
    source: str = AnnotationRegion.Source.MANUAL,
) -> AnnotationRegion:
    _ensure_editable(annotation_set)
    _sheet_for(annotation_set, sheet)
    if kind not in AnnotationRegion.Kind.values:
        raise AnnotationServiceError("Unknown region kind.")
    if source not in AnnotationRegion.Source.values:
        raise AnnotationServiceError("Unknown annotation source.")
    try:
        clean_bbox = annotation_schema.validate_bbox(bbox)
    except annotation_schema.AnnotationError as exc:
        raise AnnotationServiceError(str(exc)) from exc
    return AnnotationRegion.objects.create(
        annotation_set=annotation_set,
        sheet=sheet,
        kind=kind,
        bbox=clean_bbox,
        label=label.strip()[:120],
        notes=notes,
        source=source,
    )


@transaction.atomic
def delete_region(region: AnnotationRegion) -> None:
    _ensure_editable(region.annotation_set)
    region.delete()


@transaction.atomic
def set_page_status(
    annotation_set: AnnotationSet, sheet: Sheet, status: str, notes: str | None = None
) -> AnnotationPage:
    _ensure_editable(annotation_set)
    _sheet_for(annotation_set, sheet)
    if status not in AnnotationPage.Status.values:
        raise AnnotationServiceError("Unknown page annotation status.")
    if status == AnnotationPage.Status.FULLY_ANNOTATED:
        unconfirmed = annotation_set.annotation_objects.filter(
            sheet=sheet, classification_confirmed=False
        ).count()
        if unconfirmed:
            raise AnnotationServiceError(
                f"Confirm the classification of all {unconfirmed} object(s) on this sheet before marking it fully annotated."
            )
    page = _page_for(annotation_set, sheet)
    page.status = status
    if notes is not None:
        page.notes = notes
    page.save()
    return page


@transaction.atomic
def import_annotation_payload(
    drawing: Drawing,
    payload: dict,
    *,
    version_label: str = "",
    reviewer: str = "",
    is_ground_truth: bool = False,
) -> AnnotationSet:
    """Import a reference annotation document as a new independent version."""
    try:
        clean = annotation_schema.validate_annotation_payload(payload)
    except annotation_schema.AnnotationError as exc:
        raise AnnotationServiceError(str(exc)) from exc
    document = clean["documents"][0]
    if len(clean["documents"]) > 1:
        raise AnnotationServiceError("Import one document at a time.")
    if document.get("sha256") and drawing.sha256 and document["sha256"] != drawing.sha256:
        raise AnnotationServiceError(
            "The annotation file was made for a different PDF (SHA-256 does not match this drawing)."
        )
    label = version_label.strip() or str(
        clean.get("annotation_set", {}).get("version_label") or ""
    ).strip()
    if not label:
        label = f"imported-{drawing.annotation_sets.count() + 1}"
    annotation_set = create_set(
        drawing,
        version_label=label,
        reviewer=reviewer or str(clean.get("annotation_set", {}).get("reviewer") or ""),
        notes=str(clean.get("annotation_set", {}).get("notes") or ""),
        origin=AnnotationSet.Origin.IMPORTED,
        is_ground_truth=False,
        document_format=str(document.get("format") or ""),
    )
    sheets = {sheet.page_number: sheet for sheet in drawing.sheets.all()}
    for page in document.get("pages", []):
        sheet = sheets.get(page["page_number"])
        if sheet is None:
            continue
        for obj in page.get("objects", []):
            source = (
                AnnotationObject.Source.AI
                if obj.get("source") == "ai"
                else AnnotationObject.Source.IMPORTED
            )
            create_object(
                annotation_set,
                sheet,
                category=obj["category"],
                geometry_type=obj["geometry_type"],
                bbox=obj.get("bbox") or None,
                segment=obj.get("segment") or None,
                tag=obj.get("tag", ""),
                ambiguous=obj.get("ambiguous", False),
                source=source,
                notes=obj.get("notes", ""),
                classification_confirmed=bool(obj.get("classification_confirmed", False))
                and source != AnnotationObject.Source.AI,
            )
        for region in page.get("regions", []):
            create_region(
                annotation_set,
                sheet,
                kind=region["kind"],
                bbox=region["bbox"],
                label=region.get("label", ""),
                notes=region.get("notes", ""),
                source=AnnotationRegion.Source.AI
                if region.get("source") == "ai"
                else AnnotationRegion.Source.IMPORTED,
            )
        if page.get("annotation_status"):
            try:
                set_page_status(annotation_set, sheet, page["annotation_status"])
            except AnnotationServiceError:
                # Imported pages with unconfirmed objects stay in progress.
                set_page_status(annotation_set, sheet, AnnotationPage.Status.IN_PROGRESS)
    if is_ground_truth:
        # Only explicit reviewer action after import can mark it ground truth.
        update_set(annotation_set, is_ground_truth=True)
    return annotation_set


def compare_sets(reference: AnnotationSet, candidate: AnnotationSet, **kwargs) -> dict:
    if reference.drawing_id != candidate.drawing_id:
        raise AnnotationServiceError("Compare annotation versions of the same drawing.")
    return annotation_schema.compare_annotation_sets(
        export_payload(reference), export_payload(candidate), **kwargs
    )
