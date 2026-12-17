"""Reference annotation schema, validation and loading utilities.

This module has no Django imports so annotation files can be loaded, compared
and validated by scripts and the benchmark engine without a database.

Schema (version 1)
------------------
A reference annotation export is a JSON document::

    {
      "schema_version": 1,
      "kind": "grandee_reference_annotations",
      "annotation_set": {...},
      "drawing": {"id": ..., "filename": ..., "sha256": ...},
      "documents": [
        {
          "drawing_id": "...",
          "filename": "...",
          "sha256": "...",
          "project": "...",
          "format": "vector" | "raster" | "hybrid",
          "pages": [
            {
              "page_number": 1,
              "sheet_id": "...",
              "width_pt": 1190.6,
              "height_pt": 841.9,
              "annotation_status": "fully_annotated",
              "objects": [
                {
                  "id": "uuid",
                  "category": "door" | "window",
                  "geometry_type": "bbox" | "segment",
                  "bbox": [x0, y0, x1, y1],
                  "segment": [[x0, y0], [x1, y1]],
                  "tag": "D01",
                  "classification_confirmed": true,
                  "ambiguous": false,
                  "source": "manual" | "imported" | "ai",
                  "notes": ""
                }
              ],
              "regions": [
                {"id": "uuid", "kind": "excluded", "bbox": [...], "label": "", "notes": "", "source": "manual"}
              ]
            }
          ]
        }
      ]
    }

Coordinates are normalised against the unrotated page, exactly like markers
and grid geometry elsewhere in Grandee.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 1
KIND = "grandee_reference_annotations"
CATEGORIES = ("door", "window")
GEOMETRY_TYPES = ("bbox", "segment")
SOURCES = ("manual", "imported", "ai")
REGION_KINDS = ("eligible", "excluded", "legend", "schedule", "irrelevant")
PAGE_STATUSES = ("unannotated", "in_progress", "fully_annotated")


class AnnotationError(ValueError):
    """An annotation document or geometry value is invalid."""


def _unit(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise AnnotationError(f"{name} must be a number.") from exc
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise AnnotationError(f"{name} must be between 0 and 1 (normalised page coordinates).")
    return round(number, 6)


def validate_bbox(value: Any) -> list[float]:
    """Validate and normalise a bounding box to ``[x0, y0, x1, y1]``."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise AnnotationError("A bounding box must be [x0, y0, x1, y1].")
    x0 = _unit(value[0], "x0")
    y0 = _unit(value[1], "y0")
    x1 = _unit(value[2], "x1")
    y1 = _unit(value[3], "y1")
    left, right = min(x0, x1), max(x0, x1)
    bottom, top = min(y0, y1), max(y0, y1)
    if right - left <= 0 or top - bottom <= 0:
        raise AnnotationError("A bounding box must have positive width and height.")
    return [left, bottom, right, top]


def validate_segment(value: Any) -> list[list[float]]:
    """Validate and normalise an opening segment to ``[[x0, y0], [x1, y1]]``."""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise AnnotationError("An opening segment must be [[x0, y0], [x1, y1]].")
    points = []
    for index, point in enumerate(value):
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise AnnotationError("Each segment point must be an [x, y] pair.")
        points.append([_unit(point[0], f"p{index}.x"), _unit(point[1], f"p{index}.y")])
    if math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1]) <= 1e-6:
        raise AnnotationError("An opening segment must have positive length.")
    return points


def normalise_object(obj: dict) -> dict:
    """Return a validated annotation object with consistent defaults."""
    if not isinstance(obj, dict):
        raise AnnotationError("Each annotation object must be a JSON object.")
    category = str(obj.get("category", "")).strip().lower()
    if category not in CATEGORIES:
        raise AnnotationError(f"Unknown category '{category}'. Use door or window.")
    geometry_type = str(obj.get("geometry_type", "")).strip().lower()
    if geometry_type not in GEOMETRY_TYPES:
        raise AnnotationError(
            f"Unknown geometry_type '{geometry_type}'. Use bbox or segment."
        )
    bbox: list[float] = []
    segment: list[list[float]] = []
    if geometry_type == "bbox":
        bbox = validate_bbox(obj.get("bbox"))
    else:
        segment = validate_segment(obj.get("segment"))
    source = str(obj.get("source", "manual")).strip().lower()
    if source not in SOURCES:
        raise AnnotationError(f"Unknown annotation source '{source}'.")
    return {
        "id": str(obj.get("id") or ""),
        "category": category,
        "geometry_type": geometry_type,
        "bbox": bbox,
        "segment": segment,
        "tag": str(obj.get("tag") or "").strip()[:60],
        "classification_confirmed": bool(obj.get("classification_confirmed", True)),
        "ambiguous": bool(obj.get("ambiguous", False)),
        "source": source,
        "notes": str(obj.get("notes") or ""),
    }


def normalise_region(region: dict) -> dict:
    if not isinstance(region, dict):
        raise AnnotationError("Each annotation region must be a JSON object.")
    kind = str(region.get("kind", "excluded")).strip().lower()
    if kind not in REGION_KINDS:
        raise AnnotationError(f"Unknown region kind '{kind}'.")
    source = str(region.get("source", "manual")).strip().lower()
    if source not in SOURCES:
        raise AnnotationError(f"Unknown annotation source '{source}'.")
    return {
        "id": str(region.get("id") or ""),
        "kind": kind,
        "bbox": validate_bbox(region.get("bbox")),
        "label": str(region.get("label") or "").strip()[:120],
        "notes": str(region.get("notes") or ""),
        "source": source,
    }


def normalise_document(document: dict) -> dict:
    if not isinstance(document, dict):
        raise AnnotationError("Each document must be a JSON object.")
    pages_in = document.get("pages") or []
    if not isinstance(pages_in, list):
        raise AnnotationError("A document's pages must be a list.")
    pages = []
    for page in pages_in:
        if not isinstance(page, dict):
            raise AnnotationError("Each page must be a JSON object.")
        try:
            page_number = int(page.get("page_number"))
        except (TypeError, ValueError) as exc:
            raise AnnotationError("Each page needs a numeric page_number.") from exc
        if page_number < 1:
            raise AnnotationError("page_number must be at least 1.")
        status = str(page.get("annotation_status", "unannotated")).strip().lower()
        if status not in PAGE_STATUSES:
            raise AnnotationError(f"Unknown page annotation status '{status}'.")
        objects = [normalise_object(obj) for obj in (page.get("objects") or [])]
        regions = [normalise_region(region) for region in (page.get("regions") or [])]
        pages.append(
            {
                "page_number": page_number,
                "sheet_id": str(page.get("sheet_id") or ""),
                "width_pt": float(page.get("width_pt") or 0),
                "height_pt": float(page.get("height_pt") or 0),
                "annotation_status": status,
                "objects": objects,
                "regions": regions,
            }
        )
    return {
        "drawing_id": str(document.get("drawing_id") or ""),
        "filename": str(document.get("filename") or ""),
        "sha256": str(document.get("sha256") or ""),
        "file_revision": str(document.get("file_revision") or ""),
        "project": str(document.get("project") or ""),
        "format": str(document.get("format") or "").strip().lower(),
        "pages": pages,
    }


def validate_annotation_payload(payload: dict) -> dict:
    """Validate and normalise an annotation export/import payload."""
    if not isinstance(payload, dict):
        raise AnnotationError("An annotation document must be a JSON object.")
    version = payload.get("schema_version", SCHEMA_VERSION)
    if version != SCHEMA_VERSION:
        raise AnnotationError(
            f"Unsupported annotation schema version {version}; expected {SCHEMA_VERSION}."
        )
    documents_in = payload.get("documents")
    if documents_in is None:
        # A single-document export may carry its fields at the top level.
        if "pages" in payload:
            documents_in = [payload]
        else:
            raise AnnotationError("The annotation document has no 'documents' or 'pages'.")
    if not isinstance(documents_in, list):
        raise AnnotationError("'documents' must be a list.")
    documents = [normalise_document(document) for document in documents_in]
    if not documents:
        raise AnnotationError("The annotation document contains no documents.")
    identity_map = payload.get("identity_map") or []
    if not isinstance(identity_map, list):
        raise AnnotationError("'identity_map' must be a list of mapping entries.")
    clean_map = []
    for entry in identity_map:
        if not isinstance(entry, dict):
            raise AnnotationError("Each identity_map entry must be a JSON object.")
        clean = {
            key: entry[key]
            for key in (
                "drawing_id",
                "sha256",
                "file_revision",
                "page_number",
                "region",
                "canonical",
            )
            if entry.get(key) not in (None, "")
        }
        if not any(key in clean for key in ("drawing_id", "sha256", "canonical")):
            raise AnnotationError(
                "Each identity_map entry needs a drawing_id, sha256 or canonical value."
            )
        if "page_number" in clean:
            try:
                clean["page_number"] = int(clean["page_number"])
            except (TypeError, ValueError) as exc:
                raise AnnotationError("identity_map page_number must be numeric.") from exc
        clean_map.append(clean)
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "annotation_set": dict(payload.get("annotation_set") or {}),
        "drawing": dict(payload.get("drawing") or {}),
        "identity_map": clean_map,
        "documents": documents,
    }


def load_annotation_file(source: str | Path | dict) -> dict:
    """Load, parse and validate a reference annotation file or object."""
    if isinstance(source, dict):
        return validate_annotation_payload(source)
    path = Path(source)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise AnnotationError(f"Cannot read annotation file {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise AnnotationError(f"Annotation file {path} is not valid JSON: {exc}") from exc
    return validate_annotation_payload(payload)


def iter_page_objects(document: dict) -> Iterable[tuple[dict, dict, dict]]:
    """Yield ``(document, page, object)`` for every object in a document."""
    for page in document.get("pages", []):
        for obj in page.get("objects", []):
            yield document, page, obj


def iter_annotation_objects(payload: dict) -> Iterable[tuple[dict, dict, dict]]:
    for document in payload.get("documents", []):
        yield from iter_page_objects(document)


def confirmed_objects(payload: dict, include_unconfirmed: bool = False) -> list[dict]:
    """Reference objects eligible for scoring.

    By default only confirmed, non-ambiguous objects count as ground truth;
    ambiguous symbols are reported separately and can be included explicitly.
    """
    result = []
    for document, page, obj in iter_annotation_objects(payload):
        if not include_unconfirmed and not obj.get("classification_confirmed", False):
            continue
        if obj.get("source") == "ai":
            # AI output is never treated as ground truth by default.
            continue
        result.append(
            {
                **obj,
                "drawing_id": document.get("drawing_id", ""),
                "filename": document.get("filename", ""),
                "sha256": document.get("sha256", ""),
                "project": document.get("project", ""),
                "format": document.get("format", ""),
                "page_number": page.get("page_number"),
            }
        )
    return result


def compare_annotation_sets(
    reference: dict,
    candidate: dict,
    *,
    iou_threshold: float = 0.5,
    segment_tolerance: float = 0.02,
    include_unconfirmed: bool = False,
    include_ambiguous: bool = False,
) -> dict:
    """Compare two annotation documents with the benchmark matching engine.

    Used to check an independent annotation version against a reference
    version; it reports agreement and disagreements, not detector performance.
    """
    from .metrics import evaluate_annotations

    result = evaluate_annotations(
        reference,
        candidate,
        iou_threshold=iou_threshold,
        segment_tolerance=segment_tolerance,
        include_unconfirmed=include_unconfirmed,
        include_ambiguous=include_ambiguous,
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "grandee_annotation_comparison",
        "reference": reference.get("annotation_set", {}),
        "candidate": candidate.get("annotation_set", {}),
        "iou_threshold": iou_threshold,
        "segment_tolerance": segment_tolerance,
        "overall": result["overall"],
        "by_category": result["by_category"],
        "by_drawing": result["by_drawing"],
        "by_page": result["by_page"],
        "unmatched_reference": result["unmatched_reference"],
        "unmatched_candidate": result["unmatched_predictions"],
        "duplicate_candidates": result["duplicate_predictions"],
    }
