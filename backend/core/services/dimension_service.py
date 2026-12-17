"""Day 5 (feature-flagged): persistence for dimension evidence, measurements,
calibrations, associations, derivations and snapping.

Nothing here writes a bill quantity. Every change to a dimension creates a
:class:`MeasurementRevision`; values never default to zero; evidence is never
deleted (deletion is a status) and sources are deactivated, not removed.
"""
from __future__ import annotations

import hashlib
import math
import time
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.models import (
    DimensionAssociation,
    DimensionEvidence,
    Entity,
    EntityType,
    MeasurementRevision,
    MeasurementSource,
    ScaleCalibration,
    Sheet,
    WallRun,
)
from core.services import calibration as cal_lib
from core.services import dimension_extraction, dimension_graph, dimension_text

SourceKind = DimensionEvidence.SourceKind
Status = DimensionEvidence.Status
MK = DimensionEvidence.MeasurementKind

TOOL_KINDS = {
    "distance": 2,
    "horizontal": 2,
    "vertical": 2,
    "polyline": 2,
    "area": 3,
    "perimeter": 3,
    "wall_length": 2,
    "wall_thickness": 2,
    "opening_width": 2,
    "opening_height": 2,
}
MANUAL_ENTRY_KINDS = set(TOOL_KINDS) | {"linear", "height", "manual_entry"}
UNIT_MM = {"mm": Decimal("1"), "cm": Decimal("10"), "m": Decimal("1000")}


class DimensionError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def dimensions_enabled() -> bool:
    return bool(getattr(settings, "GRANDEE_ENABLE_DIMENSIONS", False))


def require_dimensions() -> None:
    if not dimensions_enabled():
        raise DimensionError(
            "Dimension evidence is disabled. Set GRANDEE_ENABLE_DIMENSIONS=1 to enable Day 5 measurement tools.",
            status=404,
        )


def _now():
    return timezone.now()


def _dec(value) -> str | None:
    if value is None:
        return None
    return format(Decimal(value).normalize(), "f")


def _drawing_sha(sheet: Sheet) -> str:
    drawing = sheet.drawing
    if drawing.sha256:
        return drawing.sha256
    with drawing.file.open("rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _pdf_bytes(sheet: Sheet) -> bytes:
    with sheet.drawing.file.open("rb") as handle:
        return handle.read()


def _vector(sheet: Sheet):
    from benchmarks.detectors.vector_geometry import extract_page_vector

    return extract_page_vector(_pdf_bytes(sheet), sheet.page_number, cache_key=_drawing_sha(sheet) or None, use_cache=True)


def _canonical_region(region) -> list[float]:
    if not region:
        return []
    if not isinstance(region, (list, tuple)) or len(region) != 4:
        raise DimensionError("A region is [x0, y0, x1, y1] in normalised page units.")
    try:
        x0, y0, x1, y1 = (float(v) for v in region)
    except (TypeError, ValueError):
        raise DimensionError("Region values must be numbers.")
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        raise DimensionError("Region values must be finite.")
    x0, x1 = sorted((max(0.0, min(1.0, x0)), max(0.0, min(1.0, x1))))
    y0, y1 = sorted((max(0.0, min(1.0, y0)), max(0.0, min(1.0, y1))))
    if x1 - x0 < 0.002 or y1 - y0 < 0.002:
        raise DimensionError("The region is too small.")
    return [round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6)]


def _points(points, minimum: int) -> list[list[float]]:
    if not isinstance(points, (list, tuple)):
        raise DimensionError("Points must be a list of [x, y] normalised coordinates.")
    cleaned = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise DimensionError("Each point is [x, y].")
        try:
            x, y = float(point[0]), float(point[1])
        except (TypeError, ValueError):
            raise DimensionError("Point coordinates must be numbers.")
        if not (math.isfinite(x) and math.isfinite(y)) or not (-1e-6 <= x <= 1 + 1e-6 and -1e-6 <= y <= 1 + 1e-6):
            raise DimensionError("Points must lie on the page (0..1).")
        cleaned.append([round(min(1.0, max(0.0, x)), 6), round(min(1.0, max(0.0, y)), 6)])
    if len(cleaned) < minimum:
        raise DimensionError(f"This measurement needs at least {minimum} points.")
    if len(cleaned) > 500:
        raise DimensionError("Too many points (500 maximum).")
    return cleaned


def _value_mm(value, unit: str) -> tuple[Decimal, Decimal]:
    if unit not in UNIT_MM:
        raise DimensionError("Unit must be mm, cm or m.")
    if value in (None, ""):
        raise DimensionError("Enter a value; an unknown value is never stored as zero.")
    try:
        number = Decimal(str(value))
    except Exception:
        raise DimensionError("The value must be a number.")
    if not number.is_finite() or number <= 0:
        raise DimensionError("The value must be greater than zero.")
    return number, (number * UNIT_MM[unit]).quantize(Decimal("0.001"))


# ---------------------------------------------------------------------------
# Payloads and revisions
# ---------------------------------------------------------------------------
SNAPSHOT_FIELDS = (
    "source_kind",
    "measurement_kind",
    "role",
    "status",
    "original_text",
    "parsed_value",
    "original_unit",
    "value_mm",
    "secondary_value_mm",
    "area_mm2",
    "points",
    "geometric_length_pt",
    "calibration_id",
    "flags",
    "derivation",
)


def _snapshot(dim: DimensionEvidence) -> dict:
    data = {}
    for name in SNAPSHOT_FIELDS:
        value = getattr(dim, name)
        if isinstance(value, Decimal):
            value = _dec(value)
        elif name == "calibration_id" and value is not None:
            value = str(value)
        data[name] = value
    data["version"] = dim.version
    return data


def _revise(dim: DimensionEvidence, action: str, before: dict | None, *, by: str = "", reason: str = "", bump: bool = True) -> None:
    if bump and before is not None:
        dim.version += 1
        dim.save(update_fields=["version", "updated_at"])
    MeasurementRevision.objects.create(
        dimension=dim,
        version=dim.version,
        action=action,
        before=before or {},
        after=_snapshot(dim),
        by=(by or "QS")[:120],
        reason=(reason or "")[:300],
    )


def source_payload(source: MeasurementSource) -> dict:
    return {
        "id": str(source.id),
        "kind": source.kind,
        "method": source.method,
        "value_mm": _dec(source.value_mm),
        "raw_text": source.raw_text,
        "details": source.details or {},
        "is_active": source.is_active,
        "created_by": source.created_by,
        "created_at": source.created_at.isoformat(),
        "superseded_at": source.superseded_at.isoformat() if source.superseded_at else None,
    }


def association_payload(assoc: DimensionAssociation) -> dict:
    return {
        "id": str(assoc.id),
        "dimension_id": str(assoc.dimension_id),
        "target_kind": assoc.target_kind,
        "target_id": assoc.target_id,
        "target_detail": assoc.target_detail or {},
        "role": assoc.role,
        "status": assoc.status,
        "method": assoc.method,
        "score": assoc.score,
        "created_by": assoc.created_by,
        "history": assoc.history or [],
    }


def value_display(dim: DimensionEvidence) -> str:
    if dim.measurement_kind == MK.AREA:
        if dim.area_mm2 is None:
            return "unknown"
        return f"{(dim.area_mm2 / Decimal(1_000_000)).quantize(Decimal('0.01'))} m²"
    if dim.value_mm is None:
        return "unknown"
    text = f"{_dec(dim.value_mm.quantize(Decimal('1')) if dim.value_mm >= 100 else dim.value_mm)} mm"
    if dim.secondary_value_mm is not None:
        text = f"{_dec(dim.value_mm)} x {_dec(dim.secondary_value_mm)} mm"
    return text


def dimension_payload(dim: DimensionEvidence, *, detail: bool = True) -> dict:
    payload = {
        "id": str(dim.id),
        "project_id": str(dim.project_id),
        "drawing_id": str(dim.drawing_id),
        "sheet_id": str(dim.sheet_id),
        "sheet_revision": dim.sheet_revision,
        "drawing_sha256": dim.drawing_sha256,
        "page_number": dim.page_number,
        "region": dim.region or [],
        "source_kind": dim.source_kind,
        "measurement_kind": dim.measurement_kind,
        "role": dim.role,
        "direction": dim.direction,
        "angle_deg": dim.angle_deg,
        "original_text": dim.original_text,
        "parsed_value": _dec(dim.parsed_value),
        "original_unit": dim.original_unit,
        "unit_source": dim.unit_source,
        "value_mm": _dec(dim.value_mm),
        "secondary_value_mm": _dec(dim.secondary_value_mm),
        "area_mm2": _dec(dim.area_mm2),
        "value_display": value_display(dim),
        "text_box": dim.text_box or [],
        "text_polygon": dim.text_polygon or [],
        "dimension_line": dim.dimension_line or [],
        "extension_lines": dim.extension_lines or [],
        "terminators": dim.terminators or [],
        "points": dim.points or [],
        "geometric_length_pt": dim.geometric_length_pt,
        "chain_key": dim.chain_key,
        "chain_index": dim.chain_index,
        "span": dim.span or {},
        "calibration_id": str(dim.calibration_id) if dim.calibration_id else None,
        "extraction_method": dim.extraction_method,
        "extractor_version": dim.extractor_version,
        "confidence": dim.confidence,
        "status": dim.status,
        "flags": dim.flags or [],
        "derivation": dim.derivation or {},
        "ai_suggestion": dim.ai_suggestion or {},
        "corrections": dim.corrections or [],
        "version": dim.version,
        "verified_by": dim.verified_by,
        "verified_at": dim.verified_at.isoformat() if dim.verified_at else None,
        "created_at": dim.created_at.isoformat(),
        "updated_at": dim.updated_at.isoformat(),
    }
    if detail:
        payload["parse"] = dim.parse or {}
        payload["sources"] = [source_payload(s) for s in dim.sources.order_by("created_at", "id")]
        payload["associations"] = [association_payload(a) for a in dim.associations.order_by("created_at", "id")]
        payload["revision_count"] = dim.revisions.count()
    return payload


def calibration_payload(cal: ScaleCalibration) -> dict:
    sx = float(cal.mm_per_pt_x) if cal.mm_per_pt_x is not None else None
    sy = float(cal.mm_per_pt_y) if cal.mm_per_pt_y is not None else None
    scale_text = None
    if sx and sy:
        if cal.anisotropic:
            scale_text = f"X 1:{sx / cal_lib.PT_MM:.1f} · Y 1:{sy / cal_lib.PT_MM:.1f}"
        else:
            scale_text = f"1:{sx / cal_lib.PT_MM:.1f}"
    return {
        "id": str(cal.id),
        "project_id": str(cal.project_id),
        "sheet_id": str(cal.sheet_id),
        "drawing_sha256": cal.drawing_sha256,
        "sheet_revision": cal.sheet_revision,
        "page_number": cal.page_number,
        "region": cal.region or [],
        "viewport_label": cal.viewport_label,
        "method": cal.method,
        "status": cal.status,
        "reliability": cal.reliability,
        "usable": _usable(cal),
        "mm_per_pt_x": _dec(cal.mm_per_pt_x),
        "mm_per_pt_y": _dec(cal.mm_per_pt_y),
        "equivalent_scale": scale_text,
        "anisotropic": cal.anisotropic,
        "xy_disagreement_pct": cal.xy_disagreement_pct,
        "tolerance_pct": cal.tolerance_pct,
        "max_reference_disagreement_pct": cal.max_reference_disagreement_pct,
        "printed_scale": cal.printed_scale,
        "references": cal.references or [],
        "rejected_references": cal.rejected_references or [],
        "check_results": cal.check_results or [],
        "validation": cal.validation or {},
        "warnings": cal.warnings or [],
        "confirmed_by": cal.confirmed_by,
        "confirmed_at": cal.confirmed_at.isoformat() if cal.confirmed_at else None,
        "note": cal.note,
        "history": cal.history or [],
        "created_at": cal.created_at.isoformat(),
    }


def _cal_event(cal: ScaleCalibration, action: str, by: str, details: dict | None = None) -> None:
    history = list(cal.history or [])
    history.append({"at": _now().isoformat(), "action": action, "by": by or "QS", "details": details or {}})
    cal.history = history


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------
def _grid_axes_pt(sheet: Sheet, *, include_generated: bool = False) -> list[dict]:
    try:
        from grids.models import GridAxis
    except Exception:
        return []
    width, height = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
    axes = GridAxis.objects.filter(sheet=sheet).exclude(verification="rejected")
    rows = []
    for axis in axes:
        generated = axis.source == GridAxis.Source.GENERATED
        if generated and not include_generated:
            continue
        rows.append(
            {
                "id": str(axis.id),
                "label": axis.display_label,
                "x0": axis.x0 * width,
                "y0": axis.y0 * height,
                "x1": axis.x1 * width,
                "y1": axis.y1 * height,
                "generated": generated,
                "verification": axis.verification,
            }
        )
    return rows


def _candidate_row(c: dict) -> dict:
    parse = c.get("parse") or {}
    values = parse.get("values_mm") or []
    return {
        "value_mm": Decimal(values[0]) if values else None,
        "secondary_value_mm": Decimal(values[1]) if len(values) > 1 else None,
        "parsed_value": Decimal(parse["parsed_values"][0]) if parse.get("parsed_values") else None,
    }


@transaction.atomic
def extract_sheet(sheet: Sheet, *, region=None, settings_override: dict | None = None, convention: str | None = None, by: str = "") -> dict:
    require_dimensions()
    region_norm = _canonical_region(region)
    sha = _drawing_sha(sheet)
    started = time.perf_counter()
    vector = _vector(sheet)
    vector_ms = (time.perf_counter() - started) * 1000.0
    result = dimension_extraction.extract_dimensions(
        vector,
        frame=vector.frame,
        page_number=sheet.page_number,
        region=region_norm or None,
        settings=settings_override,
        convention=convention,
        grid_axes=_grid_axes_pt(sheet),
    )
    existing = {
        d.stable_key: d
        for d in DimensionEvidence.objects.filter(sheet=sheet, drawing_sha256=sha).exclude(stable_key="")
    }
    seen = set()
    created = updated = kept = 0
    for c in result["candidates"]:
        values = _candidate_row(c)
        parse = c.get("parse") or {}
        unknown = parse.get("kind") == "unknown_value"
        fields = {
            "region": region_norm,
            "measurement_kind": c["measurement_kind"],
            "role": c.get("role", ""),
            "direction": c.get("direction", ""),
            "angle_deg": c.get("angle_deg"),
            "original_text": c["text"][:200],
            "parsed_value": values["parsed_value"],
            "original_unit": parse.get("unit") or "",
            "unit_source": parse.get("unit_source", ""),
            "value_mm": values["value_mm"],
            "secondary_value_mm": values["secondary_value_mm"],
            "text_box": c["text_box"],
            "text_polygon": c["text_polygon"],
            "dimension_line": c.get("dimension_line") or [],
            "extension_lines": c.get("extension_lines") or [],
            "terminators": c.get("terminators") or [],
            "geometric_length_pt": c.get("length_pt"),
            "chain_key": c.get("chain_key") or "",
            "chain_index": c.get("chain_index"),
            "span": {**(c.get("span") or {}), "support": c.get("support"), "bounded": c.get("bounded"), "location": c.get("location"), "covers_chain": c.get("covers_chain"), "covered_by": c.get("covered_by"), "grid_interval": c.get("grid_interval"), "mm_per_pt": c.get("mm_per_pt"), "text_height_pt": c.get("text_height_pt")},
            "extraction_method": "vector_text",
            "extractor_version": result["extractor_version"],
            "confidence": c.get("confidence"),
            "flags": sorted(set((c.get("flags") or []) + (parse.get("flags") or []))),
            "parse": parse,
        }
        seen.add(c["stable_key"])
        dim = existing.get(c["stable_key"])
        if dim is None:
            dim = DimensionEvidence.objects.create(
                project=sheet.drawing.project,
                drawing=sheet.drawing,
                sheet=sheet,
                sheet_revision=sheet.revision,
                drawing_sha256=sha,
                page_number=sheet.page_number,
                source_kind=SourceKind.MISSING if unknown else SourceKind.EXPLICIT_PRINTED,
                status=Status.MISSING if unknown else Status.PROPOSED,
                stable_key=c["stable_key"],
                **fields,
            )
            MeasurementSource.objects.create(
                dimension=dim,
                kind=dim.source_kind,
                method="vector_text",
                value_mm=dim.value_mm,
                raw_text=dim.original_text,
                details={"extractor_version": result["extractor_version"], "support": c.get("support")},
                created_by="extractor",
            )
            _revise(dim, "extracted", None, by=by or "extractor", bump=False)
            created += 1
            continue
        if dim.status in (Status.PROPOSED, Status.MISSING) and not dim.corrections and dim.source_kind in (SourceKind.EXPLICIT_PRINTED, SourceKind.MISSING):
            before = _snapshot(dim)
            for name, value in fields.items():
                setattr(dim, name, value)
            dim.flags = [f for f in dim.flags if f != "not_in_latest_extraction"]
            dim.save()
            if before != _snapshot(dim):
                _revise(dim, "reextracted", before, by=by or "extractor")
            updated += 1
        else:
            kept += 1
    # Rows that vanished from this region's re-extraction are flagged, never deleted.
    missing = 0
    for key, dim in existing.items():
        if key in seen or dim.extraction_method != "vector_text" or dim.status == Status.DELETED:
            continue
        if region_norm and dim.text_box and not cal_lib.region_contains(region_norm, [[(dim.text_box[0] + dim.text_box[2]) / 2, (dim.text_box[1] + dim.text_box[3]) / 2]]):
            continue
        if "not_in_latest_extraction" not in (dim.flags or []):
            before = _snapshot(dim)
            dim.flags = sorted(set(dim.flags or []) | {"not_in_latest_extraction"})
            dim.save(update_fields=["flags", "updated_at"])
            _revise(dim, "flagged_missing_on_reextraction", before, by="extractor")
            missing += 1
    associations = _propose_associations(sheet)
    graph = refresh_chain_flags(sheet)
    return {
        "sheet_id": str(sheet.id),
        "region": region_norm,
        "unit_convention": result["unit_convention"],
        "counts": {**result["counts"], "created": created, "updated": updated, "kept_reviewed": kept, "flagged_missing": missing, "associations_proposed": associations},
        "rejected": result["rejected"],
        "rejected_by_category": result["rejected_by_category"],
        "timings_ms": {**result["timings_ms"], "vector_ms": round(vector_ms, 2)},
        "image_coverage": result["image_coverage"],
        "ocr": ocr_recommendation(result),
        "graph": graph,
        "dimensions": list_sheet_dimensions(sheet),
    }


def ocr_recommendation(result: dict) -> dict:
    """Selective OCR: only image-heavy regions with little native text need it."""
    from core.services import dimension_ocr

    native = result["counts"]["candidates"] + result["counts"]["rejected"]
    needed = result.get("image_coverage", 0.0) >= 0.25 and native < 3
    return {"recommended": bool(needed), "native_text_items": native, "image_coverage": round(result.get("image_coverage", 0.0), 4), "engines": dimension_ocr.engine_status()}


def _dims_as_rows(dims) -> list[dict]:
    rows = []
    for d in dims:
        span = d.span or {}
        rows.append(
            {
                "id": str(d.id),
                "text": d.original_text,
                "value_mm": float(d.value_mm) if d.value_mm is not None else None,
                "status": d.status,
                "angle_deg": d.angle_deg,
                "direction": d.direction,
                "span": span,
                "length_pt": d.geometric_length_pt,
                "bounded": bool(span.get("bounded")),
                "chain_key": d.chain_key,
                "chain_index": d.chain_index,
                "covers_chain": span.get("covers_chain"),
                "flags": d.flags or [],
                "parse": d.parse or {},
                "source_kind": d.source_kind,
                "derivation": d.derivation or {},
            }
        )
    return rows


def refresh_chain_flags(sheet: Sheet) -> dict:
    dims = list(DimensionEvidence.objects.filter(sheet=sheet).exclude(status__in=[Status.DELETED, Status.REJECTED]))
    rows = _dims_as_rows(dims)
    graph = dimension_graph.build_constraint_graph(rows)
    by_id = {str(d.id): d for d in dims}
    inconsistent_ids: set[str] = set()
    for chain in graph["chains"]:
        for check in chain["checks"]:
            if check["status"] == "inconsistent":
                inconsistent_ids.update(chain["segments"])
                inconsistent_ids.add(check["overall_id"])
    for dim_id, dim in by_id.items():
        flags = set(dim.flags or [])
        has = "chain_inconsistent" in flags
        if dim_id in inconsistent_ids and not has:
            before = _snapshot(dim)
            flags.add("chain_inconsistent")
            dim.flags = sorted(flags)
            if dim.status == Status.PROPOSED:
                dim.status = Status.CONFLICTING
            dim.save(update_fields=["flags", "status", "updated_at"])
            _revise(dim, "flagged_chain_inconsistent", before, by="system")
        elif dim_id not in inconsistent_ids and has:
            before = _snapshot(dim)
            flags.discard("chain_inconsistent")
            dim.flags = sorted(flags)
            if dim.status == Status.CONFLICTING:
                dim.status = Status.PROPOSED
            dim.save(update_fields=["flags", "status", "updated_at"])
            _revise(dim, "chain_consistent_again", before, by="system")
    return graph


def _propose_associations(sheet: Sheet) -> int:
    """Grid-interval references and opening size tags; never changes values."""
    created = 0
    dims = DimensionEvidence.objects.filter(sheet=sheet).exclude(status__in=[Status.DELETED, Status.REJECTED])
    width, height = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
    openings = list(
        Entity.objects.filter(sheet=sheet, entity_type__category__in=["door", "window", "opening"])
        .exclude(verification=Entity.Verification.REJECTED)
        .select_related("entity_type")
    )
    for dim in dims:
        grid = (dim.span or {}).get("grid_interval")
        if grid and grid.get("text"):
            _, made = DimensionAssociation.objects.get_or_create(
                dimension=dim,
                target_kind=DimensionAssociation.TargetKind.GRID_INTERVAL,
                target_id=grid["text"][:80],
                role="grid_spacing",
                defaults={"target_detail": {"labels": grid.get("labels", []), "reference_only": True}, "method": "auto_extension_lines", "score": 0.9, "created_by": "extractor"},
            )
            created += int(made)
        if dim.measurement_kind == MK.SIZE_PAIR and dim.text_box and openings:
            cx = (dim.text_box[0] + dim.text_box[2]) / 2 * width
            cy = (dim.text_box[1] + dim.text_box[3]) / 2 * height
            best = None
            for entity in openings:
                if entity.x is None or entity.y is None:
                    continue
                distance = math.hypot(entity.x * width - cx, entity.y * height - cy)
                if distance <= 40.0 and (best is None or distance < best[0]):
                    best = (distance, entity)
            if best:
                entity = best[1]
                kind = entity.entity_type.category if entity.entity_type.category in ("door", "window") else "opening"
                _, made = DimensionAssociation.objects.get_or_create(
                    dimension=dim,
                    target_kind=kind,
                    target_id=str(entity.id),
                    role="size",
                    defaults={"target_detail": {"reference": entity.reference, "tag": entity.tag}, "method": "auto_proximity", "score": round(max(0.0, 1.0 - best[0] / 40.0), 3), "created_by": "extractor"},
                )
                created += int(made)
    return created


def list_sheet_dimensions(sheet: Sheet, *, include_deleted: bool = False) -> list[dict]:
    qs = DimensionEvidence.objects.filter(sheet=sheet).prefetch_related("sources", "associations")
    if not include_deleted:
        qs = qs.exclude(status=Status.DELETED)
    return [dimension_payload(d) for d in qs.order_by("created_at", "id")]


# ---------------------------------------------------------------------------
# Calibration lookup and measurement
# ---------------------------------------------------------------------------
def _usable(cal: ScaleCalibration) -> bool:
    return (
        cal.status == ScaleCalibration.Status.CONFIRMED
        and cal.reliability != ScaleCalibration.Reliability.UNRELIABLE
        and cal.mm_per_pt_x is not None
        and cal.mm_per_pt_y is not None
    )


def usable_calibration(sheet: Sheet, points: list[list[float]]) -> tuple[ScaleCalibration | None, str]:
    sha = _drawing_sha(sheet)
    candidates = [
        cal
        for cal in ScaleCalibration.objects.filter(sheet=sheet, status=ScaleCalibration.Status.CONFIRMED)
        if cal.drawing_sha256 == sha and cal.sheet_revision == sheet.revision and cal_lib.region_contains(cal.region, points)
    ]
    if not candidates:
        any_confirmed = ScaleCalibration.objects.filter(sheet=sheet, status=ScaleCalibration.Status.CONFIRMED).exists()
        return None, ("no_calibration_for_region" if any_confirmed else "no_confirmed_calibration")
    candidates.sort(key=lambda cal: cal_lib.region_area(cal.region))
    smallest = cal_lib.region_area(candidates[0].region)
    tied = [cal for cal in candidates if abs(cal_lib.region_area(cal.region) - smallest) < 1e-9]
    if len(tied) > 1:
        scales = {(_dec(c.mm_per_pt_x), _dec(c.mm_per_pt_y)) for c in tied}
        if len(scales) > 1:
            return None, "ambiguous_calibrations"
    chosen = tied[0]
    if not _usable(chosen):
        return None, "calibration_unreliable"
    return chosen, ""


def _apply_geometry(dim: DimensionEvidence, sheet: Sheet) -> None:
    """Compute geometric length/area and, with a usable calibration, the value."""
    kind = dim.measurement_kind
    calc_kind = {"perimeter": "perimeter", "area": "area", "horizontal": "horizontal", "vertical": "vertical"}.get(kind, "distance")
    cal, reason = usable_calibration(sheet, dim.points)
    sx = float(cal.mm_per_pt_x) if cal else None
    sy = float(cal.mm_per_pt_y) if cal else None
    measured = cal_lib.measure(dim.points, width_pt=max(sheet.width_pt, 1.0), height_pt=max(sheet.height_pt, 1.0), mm_per_pt_x=sx, mm_per_pt_y=sy, kind=calc_kind, rotation=sheet.rotation)
    dim.geometric_length_pt = measured["length_pt"]
    flags = set(dim.flags or []) - {"no_reliable_calibration", "calibration_unchecked", "ambiguous_calibrations", "calibration_withdrawn"}
    if cal is None:
        dim.calibration = None
        dim.value_mm = None
        dim.area_mm2 = None
        dim.status = Status.BLOCKED
        flags.add("ambiguous_calibrations" if reason == "ambiguous_calibrations" else "no_reliable_calibration")
    else:
        dim.calibration = cal
        if kind == "area":
            dim.area_mm2 = Decimal(str(measured["area_mm2"])).quantize(Decimal("0.1")) if measured["area_mm2"] is not None else None
            dim.value_mm = None
        else:
            dim.value_mm = Decimal(str(measured["length_mm"])).quantize(Decimal("0.001"))
        if dim.status in (Status.BLOCKED, Status.MISSING):
            dim.status = Status.PROPOSED
        if cal.reliability != ScaleCalibration.Reliability.RELIABLE:
            flags.add("calibration_unchecked")
        if cal.anisotropic:
            flags.add("anisotropic_calibration")
    dim.flags = sorted(flags)
    if len(dim.points) >= 2:
        (x0, y0), (x1, y1) = dim.points[0], dim.points[-1]
        dx = (x1 - x0) * sheet.width_pt
        dy = (y1 - y0) * sheet.height_pt
        angle = math.degrees(math.atan2(dy, dx)) % 180.0
        dim.angle_deg = round(angle, 3)
        dim.direction = "horizontal" if min(angle, 180 - angle) <= 2 else ("vertical" if abs(angle - 90) <= 2 else "rotated")
        if kind == "horizontal":
            dim.direction = "horizontal"
        elif kind == "vertical":
            dim.direction = "vertical"


@transaction.atomic
def create_measurement(sheet: Sheet, data: dict, *, by: str = "") -> dict:
    require_dimensions()
    kind = (data.get("kind") or "").strip()
    manual_value = data.get("value")
    if kind == "manual_entry":
        measurement_kind = (data.get("measurement_kind") or "linear").strip()
        if measurement_kind not in MK.values:
            raise DimensionError("Unknown measurement kind.")
        points = _points(data.get("points") or [], 0) if data.get("points") else []
    else:
        if kind not in TOOL_KINDS:
            raise DimensionError(f"Unknown measurement tool {kind!r}.")
        measurement_kind = kind
        points = _points(data.get("points") or [], TOOL_KINDS[kind])
    region = _canonical_region(data.get("region")) if data.get("region") else []
    sha = _drawing_sha(sheet)
    dim = DimensionEvidence(
        project=sheet.drawing.project,
        drawing=sheet.drawing,
        sheet=sheet,
        sheet_revision=sheet.revision,
        drawing_sha256=sha,
        page_number=sheet.page_number,
        region=region,
        measurement_kind=measurement_kind,
        role=(data.get("role") or "")[:40],
        points=points,
        extraction_method="manual_tool" if kind != "manual_entry" else "manual_entry",
        extractor_version="",
        flags=[],
    )
    snapping = data.get("snapping") or {}
    if snapping:
        dim.flags = ["snapped"] if any(snapping.get("snapped") or []) else []
        dim.parse = {"snapping": snapping}
    if manual_value not in (None, ""):
        unit = (data.get("unit") or "mm").strip().lower()
        parsed, mm = _value_mm(manual_value, unit)
        dim.source_kind = SourceKind.MANUAL
        dim.parsed_value = parsed
        dim.original_unit = unit
        dim.unit_source = "explicit"
        dim.original_text = str(manual_value)[:200]
        if measurement_kind == "area":
            dim.area_mm2 = (parsed * UNIT_MM[unit] * UNIT_MM[unit]).quantize(Decimal("0.1"))
        else:
            dim.value_mm = mm
        dim.status = Status.PROPOSED
        if points:
            cal_kind = "area" if measurement_kind == "area" else "distance"
            measured = cal_lib.measure(points, width_pt=max(sheet.width_pt, 1.0), height_pt=max(sheet.height_pt, 1.0), mm_per_pt_x=None, mm_per_pt_y=None, kind=cal_kind, rotation=sheet.rotation)
            dim.geometric_length_pt = measured["length_pt"]
        dim.save()
        MeasurementSource.objects.create(dimension=dim, kind=SourceKind.MANUAL, method="manual_entry", value_mm=dim.value_mm, raw_text=dim.original_text, details={"unit": unit}, created_by=by or "QS")
    else:
        if not points:
            raise DimensionError("Pick points on the drawing or enter a value.")
        dim.source_kind = SourceKind.CALIBRATED_GEOMETRIC
        dim.status = Status.PROPOSED
        _apply_geometry(dim, sheet)
        dim.save()
        MeasurementSource.objects.create(
            dimension=dim,
            kind=SourceKind.CALIBRATED_GEOMETRIC,
            method=f"tool_{kind}",
            value_mm=dim.value_mm,
            details={"calibration_id": str(dim.calibration_id) if dim.calibration_id else None, "length_pt": dim.geometric_length_pt, "area_mm2": _dec(dim.area_mm2)},
            created_by=by or "QS",
        )
    _revise(dim, "created", None, by=by, bump=False)
    target = data.get("target") or {}
    if target.get("kind") and target.get("id"):
        add_association(dim, target_kind=target["kind"], target_id=target["id"], role=target.get("role") or measurement_kind, by=by, status="confirmed" if target.get("confirmed") else "proposed")
    return dimension_payload(dim)


def _editable(dim: DimensionEvidence) -> None:
    if dim.status == Status.DELETED:
        raise DimensionError("This dimension was deleted; restore is not supported.", status=409)


@transaction.atomic
def update_dimension(dim: DimensionEvidence, patch: dict, *, by: str = "", reason: str = "") -> dict:
    require_dimensions()
    _editable(dim)
    before = _snapshot(dim)
    sheet = dim.sheet
    changes = {}
    if "points" in patch and patch["points"] is not None:
        if dim.extraction_method not in ("manual_tool", "manual_entry"):
            raise DimensionError("Only drawn measurements can have their endpoints moved; printed dimensions keep their source geometry.", status=409)
        minimum = TOOL_KINDS.get(dim.measurement_kind, 2)
        dim.points = _points(patch["points"], minimum)
        changes["points"] = dim.points
        if dim.source_kind == SourceKind.CALIBRATED_GEOMETRIC:
            _apply_geometry(dim, sheet)
        else:
            measured = cal_lib.measure(dim.points, width_pt=max(sheet.width_pt, 1.0), height_pt=max(sheet.height_pt, 1.0), mm_per_pt_x=None, mm_per_pt_y=None, kind="area" if dim.measurement_kind == "area" else "distance", rotation=sheet.rotation)
            dim.geometric_length_pt = measured["length_pt"]
    if "value" in patch and patch["value"] not in (None, ""):
        unit = (patch.get("unit") or "mm").strip().lower()
        parsed, mm = _value_mm(patch["value"], unit)
        dim.corrections = list(dim.corrections or []) + [
            {"at": _now().isoformat(), "by": by or "QS", "field": "value", "from_mm": _dec(dim.value_mm), "to_mm": _dec(mm), "raw": str(patch["value"]), "unit": unit, "reason": reason}
        ]
        MeasurementSource.objects.filter(dimension=dim, is_active=True).update(is_active=False, superseded_at=_now())
        MeasurementSource.objects.create(dimension=dim, kind=SourceKind.MANUAL, method="user_correction", value_mm=mm, raw_text=str(patch["value"])[:200], details={"unit": unit, "reason": reason}, created_by=by or "QS")
        dim.source_kind = SourceKind.MANUAL
        dim.parsed_value = parsed
        dim.original_unit = unit
        dim.unit_source = "explicit"
        dim.value_mm = mm
        dim.calibration = None
        changes["value_mm"] = _dec(mm)
    if "role" in patch and patch["role"] is not None:
        dim.role = str(patch["role"])[:40]
        changes["role"] = dim.role
    if not changes:
        raise DimensionError("Nothing to change.")
    if dim.status in (Status.CONFIRMED, Status.CONFLICTING, Status.MISSING, Status.BLOCKED) and dim.value_mm is not None:
        dim.status = Status.PROPOSED
    if dim.status == Status.CONFIRMED:
        dim.status = Status.PROPOSED
    dim.verified_at = None
    dim.verified_by = ""
    dim.save()
    _revise(dim, "edited", before, by=by, reason=reason)
    refresh_chain_flags(sheet)
    dim.refresh_from_db()
    return dimension_payload(dim)


@transaction.atomic
def confirm_dimension(dim: DimensionEvidence, *, by: str = "") -> dict:
    require_dimensions()
    _editable(dim)
    if dim.measurement_kind == MK.AREA:
        if dim.area_mm2 is None:
            raise DimensionError("An unknown area cannot be confirmed; calibrate or enter it first.", status=409)
    elif dim.value_mm is None:
        raise DimensionError("An unknown value cannot be confirmed; enter it, derive it or calibrate first.", status=409)
    if dim.status == Status.BLOCKED:
        raise DimensionError("This measurement is blocked until a reliable calibration exists.", status=409)
    before = _snapshot(dim)
    dim.status = Status.CONFIRMED
    dim.verified_by = (by or "QS")[:120]
    dim.verified_at = _now()
    dim.save()
    _revise(dim, "confirmed", before, by=by)
    return dimension_payload(dim)


@transaction.atomic
def reject_dimension(dim: DimensionEvidence, *, by: str = "", reason: str = "") -> dict:
    require_dimensions()
    _editable(dim)
    before = _snapshot(dim)
    dim.status = Status.REJECTED
    dim.verified_at = None
    dim.verified_by = ""
    dim.save()
    _revise(dim, "rejected", before, by=by, reason=reason or "Rejected by reviewer")
    refresh_chain_flags(dim.sheet)
    dim.refresh_from_db()
    return dimension_payload(dim)


@transaction.atomic
def delete_dimension(dim: DimensionEvidence, *, by: str = "", reason: str = "") -> dict:
    require_dimensions()
    _editable(dim)
    dependants = [
        str(d.id)
        for d in DimensionEvidence.objects.filter(sheet=dim.sheet).exclude(status=Status.DELETED)
        if str(dim.id) in [str(i) for i in (d.derivation or {}).get("inputs", [])]
    ]
    if dependants:
        raise DimensionError(f"{len(dependants)} derived dimension(s) depend on this value; reject or re-derive them first.", status=409)
    before = _snapshot(dim)
    dim.status = Status.DELETED
    dim.save()
    _revise(dim, "deleted", before, by=by, reason=reason or "Deleted by reviewer")
    return {"id": str(dim.id), "status": dim.status, "version": dim.version}


@transaction.atomic
def replace_source(dim: DimensionEvidence, data: dict, *, by: str = "") -> dict:
    require_dimensions()
    _editable(dim)
    kind = data.get("kind") or ""
    allowed = {SourceKind.MANUAL, SourceKind.SCHEDULE, SourceKind.CALIBRATED_GEOMETRIC, SourceKind.EXPLICIT_PRINTED}
    if kind not in allowed:
        raise DimensionError("A replacement source is manual, schedule, calibrated_geometric or explicit_printed.")
    reason = (data.get("reason") or "").strip()
    if not reason:
        raise DimensionError("Replacing a measurement source needs a reason.")
    before = _snapshot(dim)
    details = dict(data.get("details") or {})
    if kind == SourceKind.CALIBRATED_GEOMETRIC:
        if not dim.points:
            raise DimensionError("A calibrated source needs measured points.")
        _apply_geometry(dim, dim.sheet)
        if dim.value_mm is None and dim.area_mm2 is None:
            raise DimensionError("No reliable calibration covers this measurement.", status=409)
        value_mm = dim.value_mm
        details["calibration_id"] = str(dim.calibration_id)
    elif kind == SourceKind.SCHEDULE:
        record_id = data.get("schedule_record_id")
        field = data.get("field") or "width"
        from core.models import ScheduleRecord

        record = ScheduleRecord.objects.filter(id=record_id, sheet__drawing__project=dim.project).first() if record_id else None
        if record is None:
            raise DimensionError("Select a schedule record from this project.", status=404)
        raw = record.width_raw if field == "width" else record.height_raw
        parsed = dimension_text.parse_dimension_text(f"{raw}{record.units if record.units in ('mm', 'm', 'cm') and raw and raw[-1].isdigit() else ''}")
        if not parsed.is_dimension or parsed.value_mm is None:
            raise DimensionError("That schedule cell has no readable dimension; it stays unknown.", status=409)
        value_mm = parsed.value_mm
        details.update({"schedule_record_id": str(record.id), "field": field, "raw": raw})
        dim.value_mm = value_mm
    else:
        unit = (data.get("unit") or "mm").lower()
        _, value_mm = _value_mm(data.get("value"), unit)
        details["unit"] = unit
        dim.value_mm = value_mm
        dim.calibration = None if kind != SourceKind.CALIBRATED_GEOMETRIC else dim.calibration
    MeasurementSource.objects.filter(dimension=dim, is_active=True).update(is_active=False, superseded_at=_now())
    MeasurementSource.objects.create(dimension=dim, kind=kind, method="replacement", value_mm=value_mm, raw_text=str(data.get("value") or "")[:200], details={**details, "reason": reason}, created_by=by or "QS")
    dim.source_kind = kind
    if dim.status == Status.CONFIRMED:
        dim.status = Status.PROPOSED
        dim.verified_at = None
        dim.verified_by = ""
    elif dim.status in (Status.MISSING, Status.BLOCKED) and (dim.value_mm is not None or dim.area_mm2 is not None):
        dim.status = Status.PROPOSED
    dim.save()
    _revise(dim, "source_replaced", before, by=by, reason=reason)
    refresh_chain_flags(dim.sheet)
    dim.refresh_from_db()
    return dimension_payload(dim)


@transaction.atomic
def recalculate(dim: DimensionEvidence, *, by: str = "") -> dict:
    require_dimensions()
    _editable(dim)
    if dim.source_kind != SourceKind.CALIBRATED_GEOMETRIC:
        raise DimensionError("Only calibrated geometric measurements are recalculated from a calibration.", status=409)
    before = _snapshot(dim)
    if dim.status == Status.CONFIRMED:
        dim.status = Status.PROPOSED
        dim.verified_at = None
    _apply_geometry(dim, dim.sheet)
    dim.save()
    _revise(dim, "recalculated", before, by=by)
    return dimension_payload(dim)


# ---------------------------------------------------------------------------
# Associations
# ---------------------------------------------------------------------------
def _validate_target(dim: DimensionEvidence, target_kind: str, target_id: str, detail: dict) -> dict:
    TK = DimensionAssociation.TargetKind
    if target_kind not in TK.values:
        raise DimensionError("Unknown association target.")
    if target_kind in (TK.WALL_RUN, TK.WALL_SEGMENT, TK.WALL_FACE):
        run = WallRun.objects.filter(id=target_id, sheet__drawing__project=dim.project).first() if _is_uuid(target_id) else None
        if run is None:
            raise DimensionError("The wall run was not found in this project.", status=404)
        out = {"reference": run.reference, "sheet_id": str(run.sheet_id)}
        if target_kind == TK.WALL_FACE:
            face = (detail.get("face") or "").lower()
            if face not in ("a", "b"):
                raise DimensionError("A wall face association needs face 'a' or 'b'.")
            out["face"] = face
        if target_kind == TK.WALL_SEGMENT:
            try:
                index = int(detail.get("segment_index"))
            except (TypeError, ValueError):
                raise DimensionError("A wall segment association needs segment_index.")
            if index < 0 or index >= max(0, len(run.points or []) - 1):
                raise DimensionError("That wall segment does not exist.")
            out["segment_index"] = index
        return out
    if target_kind in (TK.DOOR, TK.WINDOW, TK.OPENING):
        entity = Entity.objects.filter(id=target_id, sheet__drawing__project=dim.project).select_related("entity_type").first() if _is_uuid(target_id) else None
        if entity is None:
            raise DimensionError("The opening occurrence was not found in this project.", status=404)
        category = entity.entity_type.category
        if target_kind != TK.OPENING and category != target_kind:
            raise DimensionError(f"That occurrence is a {category}, not a {target_kind}.")
        return {"reference": entity.reference, "tag": entity.tag, "sheet_id": str(entity.sheet_id)}
    if target_kind == TK.ROOM:
        from core.models import RoomTopologyRun

        for run in RoomTopologyRun.objects.filter(sheet__drawing__project=dim.project):
            for room in (run.result or {}).get("rooms", []):
                if str(room.get("id")) == str(target_id):
                    return {"name": room.get("name", ""), "run_id": str(run.id), "sheet_id": str(run.sheet_id)}
        raise DimensionError("The room was not found in this project.", status=404)
    # Grid interval: labels on this sheet's axes. Reference only.
    labels = [str(v) for v in (detail.get("labels") or str(target_id).split("-")) if str(v)]
    axes = {a["label"]: a for a in _grid_axes_pt(dim.sheet, include_generated=True)}
    if len(labels) != 2 or any(label not in axes for label in labels):
        raise DimensionError("A grid interval needs two axis labels from this sheet.")
    return {"labels": labels, "generated": any(axes[l]["generated"] for l in labels), "reference_only": True}


def _is_uuid(value) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


@transaction.atomic
def add_association(dim: DimensionEvidence, *, target_kind: str, target_id: str, role: str = "", by: str = "", status: str = "proposed", detail: dict | None = None) -> dict:
    require_dimensions()
    _editable(dim)
    if status not in DimensionAssociation.Status.values:
        raise DimensionError("Unknown association status.")
    target_detail = _validate_target(dim, target_kind, str(target_id), detail or {})
    assoc, created = DimensionAssociation.objects.get_or_create(
        dimension=dim,
        target_kind=target_kind,
        target_id=str(target_id)[:80],
        role=(role or "")[:40],
        defaults={"target_detail": target_detail, "status": status, "method": "manual", "created_by": by or "QS", "history": [{"at": _now().isoformat(), "action": "created", "by": by or "QS", "status": status}]},
    )
    if not created:
        raise DimensionError("This association already exists.", status=409)
    before = _snapshot(dim)
    _revise(dim, "associated", before, by=by, reason=f"{target_kind}:{target_id}", bump=False)
    return association_payload(assoc)


@transaction.atomic
def review_association(assoc: DimensionAssociation, *, status: str, by: str = "") -> dict:
    require_dimensions()
    if status not in (DimensionAssociation.Status.CONFIRMED, DimensionAssociation.Status.REJECTED):
        raise DimensionError("Review status is confirmed or rejected.")
    history = list(assoc.history or [])
    history.append({"at": _now().isoformat(), "action": status, "by": by or "QS", "from": assoc.status})
    assoc.status = status
    assoc.history = history
    assoc.save(update_fields=["status", "history", "updated_at"])
    return association_payload(assoc)


# ---------------------------------------------------------------------------
# Constraint graph
# ---------------------------------------------------------------------------
@transaction.atomic
def derive_segment(sheet: Sheet, *, overall_id: str, component_ids: list[str], target_id: str | None = None, by: str = "") -> dict:
    require_dimensions()
    dims = {str(d.id): d for d in DimensionEvidence.objects.filter(sheet=sheet).exclude(status=Status.DELETED)}
    rows = {row["id"]: row for row in _dims_as_rows(dims.values())}
    if str(overall_id) not in rows:
        raise DimensionError("The overall dimension was not found on this sheet.", status=404)
    missing = [cid for cid in component_ids if str(cid) not in rows]
    if missing:
        raise DimensionError("A component dimension was not found on this sheet.", status=404)
    target = None
    if target_id:
        if str(target_id) not in rows:
            raise DimensionError("The missing dimension was not found on this sheet.", status=404)
        target = rows[str(target_id)]
        if target["value_mm"] is not None and dims[str(target_id)].source_kind != SourceKind.MISSING:
            raise DimensionError("The target already has a value; derivation only fills a missing value.", status=409)
    try:
        derived = dimension_graph.derive_missing_segment(rows[str(overall_id)], [rows[str(c)] for c in component_ids], target=target, rows_by_id=rows)
    except dimension_graph.DerivationError as exc:
        raise DimensionError(str(exc), status=409) from exc
    overall = dims[str(overall_id)]
    derivation = {
        "formula": derived["formula"],
        "inputs": derived["inputs"],
        "input_versions": {i: dims[i].version for i in derived["inputs"]},
        "gap_along_pt": derived["gap_along_pt"],
        "geometric_check_mm": derived["geometric_check_mm"],
        "flags": derived["flags"],
        "at": _now().isoformat(),
        "by": by or "QS",
    }
    value = Decimal(derived["value_mm"]).quantize(Decimal("0.001"))
    if target is not None:
        dim = dims[str(target_id)]
        before = _snapshot(dim)
    else:
        p0, p1 = dimension_graph.gap_endpoints(derived, [rows[str(c)] for c in component_ids], rows[str(overall_id)])
        width, height = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
        dim = DimensionEvidence(
            project=sheet.drawing.project,
            drawing=sheet.drawing,
            sheet=sheet,
            sheet_revision=sheet.revision,
            drawing_sha256=overall.drawing_sha256,
            page_number=sheet.page_number,
            region=overall.region,
            measurement_kind=MK.LINEAR,
            role="chain_segment",
            direction=overall.direction,
            angle_deg=overall.angle_deg,
            original_text="",
            dimension_line=[[round(p0[0] / width, 6), round(p0[1] / height, 6)], [round(p1[0] / width, 6), round(p1[1] / height, 6)]],
            span={"start_pt": p0, "end_pt": p1, "start": [round(p0[0] / width, 6), round(p0[1] / height, 6)], "end": [round(p1[0] / width, 6), round(p1[1] / height, 6)], "bounded": True, "support": "derived"},
            chain_key=dims[str(component_ids[0])].chain_key,
            extraction_method="derived",
            flags=[],
        )
        before = None
    dim.source_kind = SourceKind.DERIVED
    dim.value_mm = value
    dim.status = Status.PROPOSED
    dim.derivation = derivation
    dim.flags = sorted(set(dim.flags or []) | set(derived["flags"]))
    dim.save()
    MeasurementSource.objects.filter(dimension=dim, is_active=True).update(is_active=False, superseded_at=_now())
    MeasurementSource.objects.create(dimension=dim, kind=SourceKind.DERIVED, method="chain_derivation", value_mm=value, raw_text=derived["formula"], details=derivation, created_by=by or "QS")
    _revise(dim, "derived", before, by=by, reason=derived["formula"], bump=before is not None)
    refresh_chain_flags(sheet)
    dim.refresh_from_db()
    return dimension_payload(dim)


def sheet_graph(sheet: Sheet) -> dict:
    require_dimensions()
    dims = DimensionEvidence.objects.filter(sheet=sheet).exclude(status__in=[Status.DELETED, Status.REJECTED])
    return dimension_graph.build_constraint_graph(_dims_as_rows(dims))


# ---------------------------------------------------------------------------
# Calibration services
# ---------------------------------------------------------------------------
def _cal_base(sheet: Sheet, region, viewport_label: str) -> dict:
    return {
        "project": sheet.drawing.project,
        "sheet": sheet,
        "drawing_sha256": _drawing_sha(sheet),
        "sheet_revision": sheet.revision,
        "page_number": sheet.page_number,
        "region": _canonical_region(region) if region else [],
        "viewport_label": (viewport_label or "")[:120],
    }


def _tolerance(value) -> float:
    if value in (None, ""):
        return cal_lib.DEFAULT_TOLERANCE_PCT
    try:
        tol = float(value)
    except (TypeError, ValueError):
        raise DimensionError("Tolerance must be a number (percent).")
    if not math.isfinite(tol) or tol <= 0 or tol > 20:
        raise DimensionError("Tolerance must be between 0 and 20 percent.")
    return tol


@transaction.atomic
def auto_calibrate_sheet(sheet: Sheet, *, region=None, viewport_label: str = "", tolerance_pct=None, by: str = "") -> dict:
    require_dimensions()
    base = _cal_base(sheet, region, viewport_label)
    tol = _tolerance(tolerance_pct)
    dims = DimensionEvidence.objects.filter(
        sheet=sheet,
        drawing_sha256=base["drawing_sha256"],
        source_kind=SourceKind.EXPLICIT_PRINTED,
    ).exclude(status__in=[Status.DELETED, Status.REJECTED])
    if not dims.exists():
        extract_sheet(sheet, region=base["region"] or None, by=by)
    rows = []
    for d in dims:
        span = d.span or {}
        if base["region"] and span.get("start") and not cal_lib.region_contains(base["region"], [span["start"], span["end"]]):
            continue
        rows.append(
            {
                "id": str(d.id),
                "text": d.original_text,
                "value_mm": float(d.value_mm) if d.value_mm is not None else None,
                "length_pt": d.geometric_length_pt,
                "bounded": bool(span.get("bounded")),
                "direction": d.direction,
                "angle_deg": d.angle_deg,
                "chain_key": d.chain_key,
                "covers_chain": span.get("covers_chain"),
                "flags": d.flags or [],
                "parse": d.parse or {},
                "status": d.status,
                "span": span,
                "source_kind": d.source_kind,
            }
        )
    fit = cal_lib.auto_calibrate(rows, tolerance_pct=tol)
    cal = ScaleCalibration(
        **base,
        method=ScaleCalibration.Method.AUTO_PRINTED,
        status=fit["status"],
        reliability=fit["reliability"],
        mm_per_pt_x=cal_lib.to_decimal(fit["mm_per_pt_x"]),
        mm_per_pt_y=cal_lib.to_decimal(fit["mm_per_pt_y"]),
        anisotropic=fit["anisotropic"],
        xy_disagreement_pct=fit["xy_disagreement_pct"],
        tolerance_pct=tol,
        max_reference_disagreement_pct=fit["max_reference_disagreement_pct"],
        references=fit["references"],
        rejected_references=fit["rejected_references"],
        warnings=fit["warnings"] + ([{"kind": "mixed_scale_detail", **fit["mixed_scale"]}] if fit["mixed_scale"] else []),
        validation={"independent_references": fit["independent_references"], "mixed_scale": fit["mixed_scale"]},
    )
    _cal_event(cal, "proposed", by or "system", {"method": "auto_printed", "status": fit["status"]})
    cal.save()
    return calibration_payload(cal)


def preview_two_point(sheet: Sheet, data: dict) -> dict:
    require_dimensions()
    points = _points(data.get("points") or [], 2)
    try:
        preview = cal_lib.two_point(points, data.get("distance"), (data.get("unit") or "mm").lower(), width_pt=max(sheet.width_pt, 1.0), height_pt=max(sheet.height_pt, 1.0))
    except ValueError as exc:
        raise DimensionError(str(exc)) from exc
    preview["points"] = points
    return preview


@transaction.atomic
def create_two_point(sheet: Sheet, data: dict, *, by: str = "") -> dict:
    preview = preview_two_point(sheet, data)
    base = _cal_base(sheet, data.get("region"), data.get("viewport_label") or "")
    if base["region"] and not cal_lib.region_contains(base["region"], preview["points"]):
        raise DimensionError("Both calibration points must lie inside the selected region.")
    cal = ScaleCalibration(
        **base,
        method=ScaleCalibration.Method.MANUAL_TWO_POINT,
        status=ScaleCalibration.Status.PROPOSED,
        reliability=ScaleCalibration.Reliability.UNKNOWN,
        mm_per_pt_x=cal_lib.to_decimal(preview["mm_per_pt_x"]),
        mm_per_pt_y=cal_lib.to_decimal(preview["mm_per_pt_y"]),
        tolerance_pct=_tolerance(data.get("tolerance_pct")),
        references=[{"id": "manual", "points": preview["points"], "distance_mm": preview["distance_mm"], "length_pt": preview["length_pt"], "mm_per_pt": preview["mm_per_pt"], "direction": preview["direction"], "angle_deg": preview["angle_deg"]}],
        warnings=preview["warnings"],
    )
    _cal_event(cal, "proposed", by, {"method": "manual_two_point"})
    cal.save()
    if data.get("confirm"):
        return confirm_calibration(cal, by=by)
    return calibration_payload(cal)


@transaction.atomic
def printed_scale_calibration(sheet: Sheet, data: dict, *, by: str = "") -> dict:
    require_dimensions()
    text = (data.get("scale") or "").strip()
    parsed = dimension_text.parse_scale_ratio(text) if text else None
    if parsed is None:
        raise DimensionError("Enter the printed scale as 1:N (optionally @ A1).")
    paper = (data.get("paper") or parsed.get("paper") or "").strip() or None
    try:
        candidate = cal_lib.printed_scale(parsed["denominator"], paper=paper, width_pt=max(sheet.width_pt, 1.0), height_pt=max(sheet.height_pt, 1.0))
    except ValueError as exc:
        raise DimensionError(str(exc)) from exc
    base = _cal_base(sheet, data.get("region"), data.get("viewport_label") or "")
    cal = ScaleCalibration(
        **base,
        method=ScaleCalibration.Method.PRINTED_SCALE,
        status=candidate["status"],
        reliability=candidate["reliability"],
        mm_per_pt_x=cal_lib.to_decimal(candidate["mm_per_pt_x"]),
        mm_per_pt_y=cal_lib.to_decimal(candidate["mm_per_pt_y"]),
        printed_scale=candidate["printed_scale"][:40],
        tolerance_pct=_tolerance(data.get("tolerance_pct")),
        validation=candidate["validation"],
        warnings=candidate["warnings"],
    )
    _cal_event(cal, "proposed", by, {"method": "printed_scale", "printed_scale": candidate["printed_scale"]})
    cal.save()
    # Cross-check against printed dimensions already extracted in the viewport.
    if cal.mm_per_pt_x is not None:
        dims = [d for d in _check_candidates(cal) if d.geometric_length_pt]
        if dims:
            _run_checks(cal, dims, [], by=by or "system", label="printed_dimension_cross_check")
    return calibration_payload(cal)


def _check_candidates(cal: ScaleCalibration) -> list[DimensionEvidence]:
    used = {str(r.get("id")) for r in (cal.references or [])}
    rows = []
    for d in DimensionEvidence.objects.filter(sheet=cal.sheet, drawing_sha256=cal.drawing_sha256, source_kind=SourceKind.EXPLICIT_PRINTED).exclude(status__in=[Status.DELETED, Status.REJECTED]):
        span = d.span or {}
        if str(d.id) in used or not span.get("bounded") or d.value_mm is None:
            continue
        if cal.region and span.get("start") and not cal_lib.region_contains(cal.region, [span["start"], span["end"]]):
            continue
        rows.append(d)
    return rows


def _run_checks(cal: ScaleCalibration, dims: list[DimensionEvidence], manual: list[dict], *, by: str, label: str = "check_dimension") -> list[dict]:
    if cal.mm_per_pt_x is None or cal.mm_per_pt_y is None:
        raise DimensionError("This calibration has no scale to check.", status=409)
    sx, sy = float(cal.mm_per_pt_x), float(cal.mm_per_pt_y)
    used = {str(r.get("id")) for r in (cal.references or [])}
    results = []
    for d in dims:
        if str(d.id) in used:
            raise DimensionError("A calibration reference cannot also be its own check dimension.", status=409)
        if d.value_mm is None or not d.geometric_length_pt:
            raise DimensionError("A check dimension needs a known value and a measured span.", status=409)
        row = cal_lib.check_reference(sx, sy, length_pt=float(d.geometric_length_pt), angle_deg=d.angle_deg, expected_mm=float(d.value_mm), tolerance_pct=cal.tolerance_pct)
        results.append({"kind": label, "dimension_id": str(d.id), "text": d.original_text, **row, "at": _now().isoformat(), "by": by or "QS"})
    sheet = cal.sheet
    for item in manual:
        points = _points(item.get("points") or [], 2)
        unit = (item.get("unit") or "mm").lower()
        _, expected = _value_mm(item.get("distance"), unit)
        pts = cal_lib.points_to_pt(points, max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0))
        dx, dy = pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]
        angle = math.degrees(math.atan2(dy, dx)) % 180.0
        row = cal_lib.check_reference(sx, sy, length_pt=math.hypot(dx, dy), angle_deg=angle, expected_mm=float(expected), tolerance_pct=cal.tolerance_pct)
        results.append({"kind": "manual_check", "points": points, **row, "at": _now().isoformat(), "by": by or "QS"})
    cal.check_results = list(cal.check_results or []) + results
    _apply_check_outcome(cal)
    _cal_event(cal, "checked", by, {"results": len(results), "passed": sum(1 for r in results if r["passed"])})
    cal.save()
    return results


def _apply_check_outcome(cal: ScaleCalibration) -> None:
    checks = cal.check_results or []
    if not checks:
        return
    failed = [c for c in checks if not c["passed"]]
    warnings = [w for w in (cal.warnings or []) if w.get("kind") != "check_failed"]
    if failed:
        cal.reliability = ScaleCalibration.Reliability.UNRELIABLE
        worst = max(abs(c.get("error_pct") or 0) for c in failed)
        warnings.append({"kind": "check_failed", "message": f"{len(failed)} independent check dimension(s) disagree by up to {worst:.2f}% (> {cal.tolerance_pct}%). Calibrated measurements are blocked."})
        if cal.status == ScaleCalibration.Status.PROPOSED:
            cal.status = ScaleCalibration.Status.NEEDS_CONFIRMATION
    elif cal.status != ScaleCalibration.Status.BLOCKED and (not cal.anisotropic or cal.status == ScaleCalibration.Status.CONFIRMED):
        cal.reliability = ScaleCalibration.Reliability.RELIABLE
    cal.warnings = warnings


@transaction.atomic
def check_calibration(cal: ScaleCalibration, data: dict, *, by: str = "") -> dict:
    require_dimensions()
    if cal.status in (ScaleCalibration.Status.REJECTED, ScaleCalibration.Status.SUPERSEDED):
        raise DimensionError("This calibration is no longer active.", status=409)
    ids = [str(i) for i in (data.get("dimension_ids") or [])]
    dims = list(DimensionEvidence.objects.filter(id__in=ids, sheet=cal.sheet)) if ids else []
    if len(dims) != len(set(ids)):
        raise DimensionError("A check dimension was not found on this sheet.", status=404)
    manual = data.get("manual") or []
    if not dims and not manual:
        raise DimensionError("Select at least one independent check dimension or enter a known distance.")
    results = _run_checks(cal, dims, manual, by=by)
    _flag_measurements_for(cal)
    return {"calibration": calibration_payload(cal), "results": results}


def _flag_measurements_for(cal: ScaleCalibration) -> None:
    """A calibration that becomes unreliable blocks its measurements (visible, not silent)."""
    for dim in DimensionEvidence.objects.filter(calibration=cal).exclude(status=Status.DELETED):
        before = _snapshot(dim)
        flags = set(dim.flags or [])
        if cal.reliability == ScaleCalibration.Reliability.UNRELIABLE or cal.status in (ScaleCalibration.Status.REJECTED, ScaleCalibration.Status.SUPERSEDED):
            flags.add("calibration_withdrawn")
            if dim.status != Status.BLOCKED:
                dim.status = Status.BLOCKED
                dim.verified_at = None
            dim.flags = sorted(flags)
            dim.save()
            _revise(dim, "calibration_withdrawn", before, by="system", reason=f"calibration {cal.status}/{cal.reliability}")
        elif cal.reliability == ScaleCalibration.Reliability.RELIABLE and "calibration_unchecked" in flags:
            flags.discard("calibration_unchecked")
            dim.flags = sorted(flags)
            dim.save(update_fields=["flags", "updated_at"])
            _revise(dim, "calibration_validated", before, by="system")


@transaction.atomic
def confirm_calibration(cal: ScaleCalibration, *, by: str = "", acknowledge_warnings: bool = False, note: str = "") -> dict:
    require_dimensions()
    if cal.status == ScaleCalibration.Status.BLOCKED or cal.mm_per_pt_x is None or cal.mm_per_pt_y is None:
        raise DimensionError("Scale reliability is not established; this calibration cannot be confirmed. Use manual two-point calibration or add check dimensions.", status=409)
    if cal.reliability == ScaleCalibration.Reliability.UNRELIABLE:
        raise DimensionError("An independent check failed; this calibration cannot be confirmed.", status=409)
    if cal.status in (ScaleCalibration.Status.REJECTED, ScaleCalibration.Status.SUPERSEDED):
        raise DimensionError("This calibration is no longer active.", status=409)
    if cal.status == ScaleCalibration.Status.NEEDS_CONFIRMATION or cal.reliability == ScaleCalibration.Reliability.WARNING:
        if not acknowledge_warnings or not (note or "").strip():
            raise DimensionError("This calibration has warnings (reference disagreement or X/Y inconsistency). Acknowledge them with a note to confirm.", status=409)
    # Supersede other confirmed calibrations for the same scope.
    for other in ScaleCalibration.objects.filter(sheet=cal.sheet, status=ScaleCalibration.Status.CONFIRMED).exclude(id=cal.id):
        if other.drawing_sha256 == cal.drawing_sha256 and other.sheet_revision == cal.sheet_revision and (other.region or []) == (cal.region or []):
            other.status = ScaleCalibration.Status.SUPERSEDED
            _cal_event(other, "superseded", by, {"by_calibration": str(cal.id)})
            other.save()
            _flag_measurements_for(other)
    cal.status = ScaleCalibration.Status.CONFIRMED
    cal.confirmed_by = (by or "QS")[:120]
    cal.confirmed_at = _now()
    if note:
        cal.note = note[:300]
    if cal.method == ScaleCalibration.Method.MANUAL_TWO_POINT and cal.reliability == ScaleCalibration.Reliability.UNKNOWN:
        # A user-asserted reference: usable, flagged unchecked until validated.
        pass
    _cal_event(cal, "confirmed", by, {"acknowledged_warnings": bool(acknowledge_warnings), "note": note})
    cal.save()
    return calibration_payload(cal)


@transaction.atomic
def reject_calibration(cal: ScaleCalibration, *, by: str = "", reason: str = "") -> dict:
    require_dimensions()
    cal.status = ScaleCalibration.Status.REJECTED
    _cal_event(cal, "rejected", by, {"reason": reason})
    cal.save()
    _flag_measurements_for(cal)
    return calibration_payload(cal)


def list_calibrations(sheet: Sheet) -> list[dict]:
    return [calibration_payload(c) for c in ScaleCalibration.objects.filter(sheet=sheet).order_by("-created_at", "id")]


# ---------------------------------------------------------------------------
# Snapping
# ---------------------------------------------------------------------------
def _intersection(a, b):
    (x1, y1), (x2, y2) = a
    (x3, y3), (x4, y4) = b
    den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(den) < 1e-9:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
    u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / den
    if -0.02 <= t <= 1.02 and -0.02 <= u <= 1.02:
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
    return None


def snap_points(sheet: Sheet, *, region=None, max_vector: int = 3000) -> dict:
    require_dimensions()
    width, height = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
    region_norm = _canonical_region(region) if region else []

    def keep(nx, ny):
        return cal_lib.region_contains(region_norm, [[nx, ny]])

    def norm(x, y):
        return [round(x / width, 6), round(y / height, 6)]

    walls = list(WallRun.objects.filter(sheet=sheet))
    wall_points, wall_lines = [], []
    for run in walls:
        pts = [(float(p[0]) * width, float(p[1]) * height) for p in (run.points or []) if len(p) == 2]
        for x, y in pts:
            point = norm(x, y)
            if keep(*point):
                wall_points.append({"point": point, "kind": "wall_endpoint", "ref": run.reference, "wall_run_id": str(run.id)})
        wall_lines.extend(zip(pts, pts[1:]))
    wall_x = []
    for i, a in enumerate(wall_lines):
        for b in wall_lines[i + 1 :]:
            hit = _intersection(a, b)
            if hit:
                point = norm(*hit)
                if keep(*point):
                    wall_x.append({"point": point, "kind": "wall_intersection"})
    axes = _grid_axes_pt(sheet, include_generated=True)
    grid_x = []
    for i, a in enumerate(axes):
        for b in axes[i + 1 :]:
            hit = _intersection(((a["x0"], a["y0"]), (a["x1"], a["y1"])), ((b["x0"], b["y0"]), (b["x1"], b["y1"])))
            if hit:
                point = norm(*hit)
                if keep(*point):
                    grid_x.append({"point": point, "kind": "grid_intersection", "labels": [a["label"], b["label"]], "generated": a["generated"] or b["generated"]})
    jambs = []
    for entity in Entity.objects.filter(sheet=sheet, entity_type__category__in=["door", "window", "opening"]).exclude(verification=Entity.Verification.REJECTED):
        span = (entity.attributes or {}).get("opening_span") or {}
        value = span.get("value") if isinstance(span, dict) else None
        points = []
        if isinstance(value, list) and len(value) == 2:
            points = value
        elif entity.bbox and len(entity.bbox) == 4:
            x0, y0, x1, y1 = entity.bbox
            points = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        for p in points:
            try:
                point = [round(float(p[0]), 6), round(float(p[1]), 6)]
            except (TypeError, ValueError, IndexError):
                continue
            if keep(*point):
                jambs.append({"point": point, "kind": "opening_jamb", "ref": entity.reference, "entity_id": str(entity.id)})
    vector_points = []
    try:
        vector = _vector(sheet)
        frame = vector.frame
        seen = set()
        for segment in vector.lines:
            if segment.length < 3.0:
                continue
            for x, y in ((segment.x0, segment.y0), (segment.x1, segment.y1)):
                key = (round(x * 2) / 2, round(y * 2) / 2)
                if key in seen:
                    continue
                seen.add(key)
                nx, ny = frame.normalise(x, y)
                if keep(nx, ny):
                    vector_points.append({"point": [nx, ny], "kind": "vector_endpoint"})
                if len(vector_points) >= max_vector:
                    break
            if len(vector_points) >= max_vector:
                break
    except Exception:
        vector_points = []
    return {
        "sheet_id": str(sheet.id),
        "region": region_norm,
        "wall_endpoints": wall_points,
        "wall_intersections": wall_x,
        "grid_intersections": grid_x,
        "opening_jambs": jambs,
        "vector_endpoints": vector_points,
        "truncated": len(vector_points) >= max_vector,
    }


def revisions(dim: DimensionEvidence) -> list[dict]:
    return [
        {"version": r.version, "action": r.action, "before": r.before, "after": r.after, "reason": r.reason, "by": r.by, "at": r.created_at.isoformat()}
        for r in dim.revisions.order_by("version", "created_at")
    ]


# ---------------------------------------------------------------------------
# AI-assisted interpretation and selective OCR
# ---------------------------------------------------------------------------
@transaction.atomic
def ai_interpret(dim: DimensionEvidence, *, by: str = "", transport=None, image_png: bytes | None = None) -> dict:
    require_dimensions()
    _editable(dim)
    from core.services import dimension_ai

    try:
        suggestion = dimension_ai.interpret(dim, transport=transport, image_png=image_png)
    except dimension_ai.AIUnavailable as exc:
        raise DimensionError(str(exc), status=exc.status) from exc
    before = _snapshot(dim)
    dim.ai_suggestion = {**suggestion, "requested_by": by or "QS", "at": _now().isoformat()}
    dim.save(update_fields=["ai_suggestion", "updated_at"])
    _revise(dim, "ai_suggestion", before, by=by, reason=suggestion["status"], bump=False)
    return dimension_payload(dim)


def ocr_region(sheet: Sheet, data: dict) -> dict:
    """Selective OCR of one image region; returns proposals, persists nothing."""
    require_dimensions()
    from core.services import dimension_ocr

    region = _canonical_region(data.get("region"))
    area = cal_lib.region_area(region)
    if area > 0.25 and not data.get("allow_large"):
        raise DimensionError("OCR runs on selected regions only (at most a quarter of the sheet). Select a smaller region.")
    vector = _vector(sheet)
    frame = vector.frame
    native = [t for t in vector.texts if cal_lib.region_contains(region, [list(frame.normalise(t.cx, t.cy))])]
    if native and not data.get("force"):
        return {"engine": "native_text", "skipped": True, "native_text_items": len(native), "lines": [], "message": "Native PDF text exists in this region; OCR is not needed."}
    return dimension_ocr.ocr_region(_pdf_bytes(sheet), sheet.page_number, region)
