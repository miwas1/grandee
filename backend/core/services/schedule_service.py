"""Persistence, guides, corrections and manual input for Stage 4D schedules."""
from __future__ import annotations

import hashlib
import math
import time
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from core.models import ScheduleExtractionRun, ScheduleRecord, Sheet
from core.services import measurements, schedule_extraction

DETECTOR_VERSION = schedule_extraction.DETECTOR_VERSION


class ScheduleError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def schedules_enabled() -> bool:
    return measurements.wall_measurements_enabled()


def require_schedules() -> None:
    if not schedules_enabled():
        raise measurements.FeatureDisabled("GRANDEE_ENABLE_WALL_MEASUREMENTS")


def _canonical_region(region) -> list[float]:
    if not region or len(region) != 4:
        return [0.0, 0.0, 1.0, 1.0]
    try:
        x0, y0, x1, y1 = [float(v) for v in region]
    except (TypeError, ValueError):
        raise ScheduleError("Region must be four normalised numbers [x0, y0, x1, y1].")
    for value in (x0, y0, x1, y1):
        if not math.isfinite(value) or value < 0.0 or value > 1.0:
            raise ScheduleError("Region coordinates must be normalised 0..1.")
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    if x1 - x0 < 0.002 or y1 - y0 < 0.002:
        raise ScheduleError("The selected region is too small.")
    return [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]


def _region_key(region: list[float]) -> str:
    return ",".join(f"{value:.4f}" for value in region)


def _settings_key(settings: dict, strategy: str) -> str:
    canonical = f"{strategy}|" + __import__("json").dumps(settings, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16]


def _read_pdf(sheet: Sheet) -> bytes:
    field = sheet.drawing.file
    with field.storage.open(field.name, "rb") as handle:
        return handle.read()


def _ocr_available() -> bool:
    try:
        from grids.detection import ocr

        return bool(ocr.available())
    except Exception:
        return False


def _build_ocr_fn(sheet: Sheet, pdf_bytes: bytes):
    """Return a crop OCR callback only when local Tesseract is available."""
    try:
        from grids.detection import ocr

        if not ocr.available():
            return None
    except Exception:
        return None
    try:
        import cv2
        import numpy as np
        import pypdfium2 as pdfium

        document = pdfium.PdfDocument(pdf_bytes)
        page = document[sheet.page_number - 1]
        scale = 2.5
        bitmap = page.render(scale=scale)
        image = bitmap.to_numpy()[:, :, :3]
        gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
        width_pt = max(float(sheet.width_pt), 1.0)
        height_pt = max(float(sheet.height_pt), 1.0)
        pixel_w = gray.shape[1]
        pixel_h = gray.shape[0]

        def ocr_cell(box_pt):
            x0, y0, x1, y1 = box_pt
            px0 = int(max(0, x0 / width_pt * pixel_w))
            px1 = int(min(pixel_w, x1 / width_pt * pixel_w))
            # PDF y is bottom-up; image y is top-down.
            py0 = int(max(0, (1 - y1 / height_pt) * pixel_h))
            py1 = int(min(pixel_h, (1 - y0 / height_pt) * pixel_h))
            if px1 <= px0 or py1 <= py0:
                return None
            crop = gray[py0:py1, px0:px1]
            if crop.size == 0:
                return None
            _, binary = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            padded = cv2.copyMakeBorder(binary, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
            result = ocr._run(padded, 6, whitelist="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-./() ")
            if result is None:
                return None
            return {"text": result.text, "confidence": result.confidence}

        def cleanup():
            try:
                document.close()
            except Exception:
                pass

        return ocr_cell, cleanup
    except Exception:
        return None


def record_payload(record: ScheduleRecord) -> dict:
    return {
        "id": str(record.id),
        "sheet_id": str(record.sheet_id),
        "run_id": str(record.run_id) if record.run_id else None,
        "source": record.source,
        "drawing_sha256": record.drawing_sha256,
        "page_number": record.page_number,
        "sheet_revision": record.sheet_revision,
        "floor": record.floor,
        "region": record.region,
        "table_index": record.table_index,
        "row_index": record.row_index,
        "table_box": record.table_box,
        "row_box": record.row_box,
        "cell_boxes": record.cell_boxes or {},
        "source_text": record.source_text or {},
        "original_text": record.original_text,
        "original_mark": record.original_mark,
        "proposed_mark": record.proposed_mark,
        "normalised_mark": record.normalised_mark,
        "mark_key": record.mark_key,
        "mark_collision": record.mark_collision,
        "collision_with": record.collision_with or [],
        "qty": record.qty,
        "qty_raw": record.qty_raw,
        "qty_explicit": record.qty_explicit,
        "width_raw": record.width_raw,
        "height_raw": record.height_raw,
        "width_value": record.width_value,
        "height_value": record.height_value,
        "units": record.units,
        "material": record.material,
        "description": record.description,
        "confirmed_fields": record.confirmed_fields or {},
        "floor_scope": record.floor_scope,
        "schedule_type": record.schedule_type,
        "status": record.status,
        "issues": record.issues or [],
        "manual_corrections": record.manual_corrections or [],
        "column_mapping": record.column_mapping or {},
        "source_highlight": {
            "sheet_id": str(record.sheet_id),
            "page_number": record.page_number,
            "sheet_revision": record.sheet_revision,
            "region": record.region,
            "table_box": record.table_box,
            "row_box": record.row_box,
            "cell_boxes": record.cell_boxes or {},
            "source_text": record.source_text or {},
            "highlight_box": record.row_box or record.table_box,
        },
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }


def _sync_records(run: ScheduleExtractionRun, result: dict) -> None:
    run.records.all().delete()
    table = result.get("table") or {}
    unsupported = bool(table.get("unsupported_features"))
    rows = table.get("rows") or []
    for row in rows:
        ScheduleRecord.objects.create(
            sheet=run.sheet,
            run=run,
            source="extracted",
            drawing_sha256=run.drawing_sha256,
            page_number=run.page_number,
            sheet_revision=run.sheet_revision,
            floor=run.floor,
            region=run.region,
            region_key=run.region_key,
            table_index=row.get("table_index", 0),
            row_index=row.get("row_index", 0),
            table_box=table.get("box") or [],
            row_box=row.get("row_box") or [],
            cell_boxes=row.get("cell_boxes") or {},
            source_text=row.get("source_text") or {},
            original_text=row.get("original_text", ""),
            original_mark=row.get("original_mark", ""),
            proposed_mark=row.get("proposed_mark", ""),
            normalised_mark=row.get("normalised_mark", ""),
            mark_key=row.get("mark_key", ""),
            mark_collision=bool(row.get("mark_collision")),
            collision_with=row.get("collision_with") or [],
            qty=row.get("qty"),
            qty_raw=row.get("qty_raw", ""),
            qty_explicit=bool(row.get("qty_explicit")),
            width_raw=row.get("width_raw", ""),
            height_raw=row.get("height_raw", ""),
            width_value=row.get("width_value", ""),
            height_value=row.get("height_value", ""),
            units=row.get("units", ""),
            material=row.get("material", ""),
            description=(row.get("description") or "")[:300],
            floor_scope=row.get("floor_scope", ""),
            schedule_type=row.get("schedule_type") or table.get("schedule_type") or ScheduleRecord.ScheduleType.TYPE_ONLY,
            status=ScheduleRecord.Status.UNSUPPORTED if unsupported else ScheduleRecord.Status.PROPOSED,
            issues=row.get("issues") or [],
            column_mapping=row.get("column_mapping") or {},
        )


def run_payload(run: ScheduleExtractionRun, *, cached: bool = False) -> dict:
    require_schedules()
    result = run.result or {}
    records = list(run.records.order_by("table_index", "row_index", "created_at", "id"))
    manual = list(
        ScheduleRecord.objects.filter(sheet=run.sheet, run__isnull=True).order_by("created_at", "id")
    )
    payload_records = [record_payload(record) for record in records]
    counts = {
        "tables": len(result.get("tables") or []),
        "rows": len(payload_records),
        "counted_rows": sum(1 for row in payload_records if row["qty_explicit"]),
        "blank_qty_rows": sum(1 for row in payload_records if row["qty"] is None),
        "explicit_zero_rows": sum(1 for row in payload_records if row["qty_explicit"] and row["qty"] == 0),
        "collisions": sum(1 for row in payload_records if row["mark_collision"]),
        "type_only": sum(1 for row in payload_records if row["schedule_type"] == "type_only"),
        "counted_schedules": sum(1 for row in payload_records if row["schedule_type"] == "counted"),
        "manual_records": len(manual),
    }
    diagnostics = dict(result.get("diagnostics") or {})
    diagnostics["ocr_available"] = _ocr_available()
    return {
        "run_id": str(run.id),
        "sheet_id": str(run.sheet_id),
        "sheet_reference": run.sheet.full_label,
        "page_number": run.page_number,
        "sheet_revision": run.sheet_revision,
        "floor": run.floor,
        "drawing_sha256": run.drawing_sha256,
        "region": run.region,
        "settings": run.settings,
        "detector_version": run.detector_version,
        "strategy": result.get("strategy", run.strategy),
        "cached": cached,
        "status": result.get("status", "no_table"),
        "warnings": result.get("warnings", []),
        "note": result.get("note", ""),
        "table": result.get("table"),
        "tables": result.get("tables") or [],
        "strategy_comparison": result.get("strategy_comparison") or [],
        "diagnostics": diagnostics,
        "timings_ms": result.get("timings_ms") or {},
        "records": payload_records,
        "manual_records": [record_payload(record) for record in manual],
        "counts": counts,
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
    }


@transaction.atomic
def extract_schedule(
    sheet: Sheet,
    *,
    region=None,
    settings: dict | None = None,
    strategy: str = "auto",
    refresh: bool = False,
) -> tuple[ScheduleExtractionRun, dict]:
    require_schedules()
    normalized_region = _canonical_region(region)
    cfg = schedule_extraction.resolve_settings(settings)
    strategy = (strategy or "auto").lower()
    if strategy not in ("auto", "ruled", "text_alignment"):
        strategy = "auto"
    cfg_key = _settings_key(cfg, strategy)
    drawing_sha = sheet.drawing.sha256 or ""
    region_key = _region_key(normalized_region)
    existing = ScheduleExtractionRun.objects.filter(
        sheet=sheet,
        drawing_sha256=drawing_sha,
        page_number=sheet.page_number,
        sheet_revision=sheet.revision,
        floor=sheet.floor,
        region_key=region_key,
        settings_key=cfg_key,
        strategy=strategy,
    ).first()
    if existing is not None and not refresh:
        return existing, run_payload(existing, cached=True)
    started = time.perf_counter()
    pdf_bytes = _read_pdf(sheet)
    from benchmarks.detectors.vector_geometry import extract_page_vector

    parse_start = time.perf_counter()
    vector_data = extract_page_vector(
        pdf_bytes,
        sheet.page_number,
        cache_key=drawing_sha or None,
        use_cache=True,
    )
    parse_ms = (time.perf_counter() - parse_start) * 1000.0
    pdfplumber_info = schedule_extraction.pdfplumber_diagnostics(pdf_bytes, sheet, normalized_region)
    ocr_bundle = _build_ocr_fn(sheet, pdf_bytes)
    ocr_fn = None
    cleanup = None
    if isinstance(ocr_bundle, tuple):
        ocr_fn, cleanup = ocr_bundle
    elif callable(ocr_bundle):
        ocr_fn = ocr_bundle
    try:
        result = schedule_extraction.extract_schedule_region(
            vector_data,
            sheet,
            normalized_region,
            settings=cfg,
            strategy=strategy,
            ocr_fn=ocr_fn,
            pdfplumber_info=pdfplumber_info,
        )
    finally:
        if cleanup is not None:
            cleanup()
    total_ms = (time.perf_counter() - started) * 1000.0
    result["timings_ms"] = {
        "page_parse_ms": round(parse_ms, 2),
        "total_ms": round(total_ms, 2),
    }
    if existing is None:
        run = ScheduleExtractionRun.objects.create(
            sheet=sheet,
            drawing_sha256=drawing_sha,
            page_number=sheet.page_number,
            sheet_revision=sheet.revision,
            floor=sheet.floor,
            region=normalized_region,
            region_key=region_key,
            settings=cfg,
            settings_key=cfg_key,
            detector_version=cfg["version"],
            strategy=strategy,
            result=result,
        )
    else:
        existing.result = result
        existing.settings = cfg
        existing.strategy = strategy
        existing.detector_version = cfg["version"]
        existing.save(update_fields=["result", "settings", "strategy", "detector_version", "updated_at"])
        run = existing
    _sync_records(run, result)
    return run, run_payload(run, cached=False)


@transaction.atomic
def update_guides(
    run: ScheduleExtractionRun,
    *,
    table_index: int = 0,
    row_guides=None,
    column_guides=None,
) -> dict:
    require_schedules()
    result = run.result or {}
    table = result.get("table") or {}
    current_rows = table.get("row_guides") or []
    current_cols = table.get("column_guides") or []
    rows = row_guides if row_guides is not None else current_rows
    cols = column_guides if column_guides is not None else current_cols
    try:
        rows = sorted({float(value) for value in rows})
        cols = sorted({float(value) for value in cols})
    except (TypeError, ValueError):
        raise ScheduleError("Row and column guides must be numeric normalised positions.")
    for value in [*rows, *cols]:
        if not math.isfinite(value) or value < 0.0 or value > 1.0:
            raise ScheduleError("Guide positions must be normalised 0..1.")
    if len(rows) < 2 or len(cols) < 2:
        raise ScheduleError("Row and column guides need at least two positions each.")
    pdf_bytes = _read_pdf(run.sheet)
    from benchmarks.detectors.vector_geometry import extract_page_vector

    vector_data = extract_page_vector(
        pdf_bytes,
        run.page_number,
        cache_key=run.drawing_sha256 or None,
        use_cache=True,
    )
    pdfplumber_info = schedule_extraction.pdfplumber_diagnostics(pdf_bytes, run.sheet, run.region)
    result = schedule_extraction.extract_schedule_region(
        vector_data,
        run.sheet,
        run.region,
        settings=run.settings,
        strategy="manual_guides",
        ocr_fn=None,
        pdfplumber_info=pdfplumber_info,
        guides={"row_guides": rows, "column_guides": cols},
    )
    result["timings_ms"] = (run.result or {}).get("timings_ms", {})
    run.result = result
    run.strategy = "manual_guides"
    run.save(update_fields=["result", "strategy", "updated_at"])
    _sync_records(run, result)
    return run_payload(run)


def _recompute_collisions(records: list[ScheduleRecord]) -> None:
    groups: dict[str, list[ScheduleRecord]] = {}
    for record in records:
        if record.mark_key:
            groups.setdefault(record.mark_key, []).append(record)
    changed = []
    for record in records:
        group = groups.get(record.mark_key, []) if record.mark_key else []
        collision = len(group) > 1
        marks = sorted({other.original_mark or other.proposed_mark for other in group}) if collision else []
        others = sorted(
            {
                other.original_mark or other.proposed_mark
                for other in group
                if other.id != record.id
            }
        ) if collision else []
        issues = [issue for issue in (record.issues or []) if issue.get("kind") != "mark_collision"]
        if collision:
            issues.append(
                {
                    "kind": "mark_collision",
                    "message": f"Normalised mark {record.mark_key} collides with other rows: {', '.join(marks)}.",
                }
            )
        if record.mark_collision != collision or (record.collision_with or []) != others or issues != (record.issues or []):
            record.mark_collision = collision
            record.collision_with = others
            record.issues = issues
            changed.append(record)
    for record in changed:
        record.save(update_fields=["mark_collision", "collision_with", "issues", "updated_at"])


def _parse_manual_qty(value) -> tuple[int | None, bool]:
    if value is None:
        return None, False
    if isinstance(value, bool):
        raise ScheduleError("Quantity must be an integer or blank.")
    if isinstance(value, int):
        if value < 0:
            raise ScheduleError("Quantity cannot be negative.")
        return value, True
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0 or value != int(value):
            raise ScheduleError("Quantity must be an integer or blank.")
        return int(value), True
    text = str(value).strip()
    if text == "":
        return None, False
    compact = text.replace(",", "")
    if not compact.isdigit():
        raise ScheduleError("Quantity must be an explicit integer or blank.")
    return int(compact), True


def _parse_dimension(value) -> tuple[str, str]:
    text = "" if value is None else str(value).strip()
    if not text:
        return "", ""
    try:
        number = Decimal(text.replace(",", "."))
        if number.is_finite():
            normalized = format(number.normalize(), "f")
            return text, normalized
    except (InvalidOperation, ValueError):
        pass
    return text, schedule_extraction._numeric_value(text)


@transaction.atomic
def patch_record(record: ScheduleRecord, payload: dict) -> dict:
    require_schedules()
    before = record_payload(record)
    changed_fields = []
    if "original_mark" in payload or "proposed_mark" in payload or "mark" in payload:
        raw = payload.get("original_mark", payload.get("proposed_mark", payload.get("mark")))
        if raw is None:
            raw = ""
        original = str(raw).strip()[:120]
        proposed, key = schedule_extraction.normalize_mark(original)
        record.original_mark = original
        record.proposed_mark = proposed
        record.normalised_mark = key
        record.mark_key = key
        changed_fields.extend(["original_mark", "proposed_mark", "normalised_mark", "mark_key"])
    if "qty" in payload or "qty_raw" in payload:
        value = payload.get("qty", payload.get("qty_raw"))
        qty, explicit = _parse_manual_qty(value)
        record.qty = qty
        record.qty_raw = "" if value is None else str(value).strip()
        record.qty_explicit = explicit
        changed_fields.extend(["qty", "qty_raw", "qty_explicit"])
    if "width_raw" in payload or "width" in payload:
        raw, value = _parse_dimension(payload.get("width_raw", payload.get("width")))
        record.width_raw = raw[:60]
        record.width_value = value[:60]
        changed_fields.extend(["width_raw", "width_value"])
    if "height_raw" in payload or "height" in payload:
        raw, value = _parse_dimension(payload.get("height_raw", payload.get("height")))
        record.height_raw = raw[:60]
        record.height_value = value[:60]
        changed_fields.extend(["height_raw", "height_value"])
    for field, limit in (("units", 40), ("material", 200), ("description", 300), ("floor_scope", 120)):
        if field in payload:
            setattr(record, field, str(payload[field] or "").strip()[:limit])
            changed_fields.append(field)
    if "schedule_type" in payload:
        value = str(payload["schedule_type"] or "")
        if value not in ("counted", "type_only", "unsupported"):
            raise ScheduleError("schedule_type must be counted, type_only or unsupported.")
        record.schedule_type = value
        changed_fields.append("schedule_type")
    if not changed_fields:
        raise ScheduleError("No editable fields were supplied.")
    corrections = list(record.manual_corrections or [])
    corrections.append(
        {
            "at": timezone.now().isoformat(),
            "fields": sorted(set(changed_fields)),
            "before": before,
        }
    )
    record.manual_corrections = corrections
    # A correction supersedes any earlier confirmation of the changed fields.
    field_names = {"original_mark": "mark", "qty": "qty", "width_raw": "width", "height_raw": "height", "material": "material", "description": "description", "floor_scope": "floor_scope", "units": "units"}
    confirmed = dict(record.confirmed_fields or {})
    for name in changed_fields:
        confirmed.pop(field_names.get(name, name), None)
    record.confirmed_fields = confirmed
    changed_fields.append("confirmed_fields")
    record.status = (
        ScheduleRecord.Status.MANUAL if record.source == "manual" else ScheduleRecord.Status.CORRECTED
    )
    changed_fields.extend(["manual_corrections", "status", "updated_at"])
    record.save(update_fields=sorted(set(changed_fields)))
    from core.services import schedules as _schedules

    _schedules.invalidate_for_record(record)
    scope = list(ScheduleRecord.objects.filter(sheet=record.sheet))
    _recompute_collisions(scope)
    record.refresh_from_db()
    return record_payload(record)


@transaction.atomic
def create_manual_record(sheet: Sheet, payload: dict) -> dict:
    require_schedules()
    raw_mark = str(payload.get("original_mark", payload.get("proposed_mark", payload.get("mark", ""))) or "").strip()
    if not raw_mark:
        raise ScheduleError("A manual schedule row needs a mark/type.")
    qty, explicit = _parse_manual_qty(payload.get("qty", payload.get("qty_raw")))
    proposed, key = schedule_extraction.normalize_mark(raw_mark)
    width_raw, width_value = _parse_dimension(payload.get("width_raw", payload.get("width")))
    height_raw, height_value = _parse_dimension(payload.get("height_raw", payload.get("height")))
    region = payload.get("region") or []
    if region:
        try:
            region = _canonical_region(region)
        except ScheduleError:
            region = []
    schedule_type = payload.get("schedule_type")
    if schedule_type not in ("counted", "type_only", "unsupported"):
        schedule_type = "counted" if explicit else "type_only"
    page_number = payload.get("page_number") or sheet.page_number
    try:
        page_number = int(page_number)
    except (TypeError, ValueError):
        page_number = sheet.page_number
    record = ScheduleRecord.objects.create(
        sheet=sheet,
        run=None,
        source="manual",
        drawing_sha256=sheet.drawing.sha256 or "",
        page_number=page_number,
        sheet_revision=str(payload.get("sheet_revision") or sheet.revision)[:50],
        floor=str(payload.get("floor_scope") or payload.get("floor") or sheet.floor or "")[:120],
        region=region,
        region_key=_region_key(region) if region else "",
        table_index=0,
        row_index=0,
        table_box=[],
        row_box=[],
        cell_boxes={},
        source_text={"mark": raw_mark, "manual": True},
        original_text=raw_mark,
        original_mark=raw_mark[:120],
        proposed_mark=proposed[:120],
        normalised_mark=key[:120],
        mark_key=key[:120],
        qty=qty,
        qty_raw="" if payload.get("qty") is None else str(payload.get("qty")).strip(),
        qty_explicit=explicit,
        width_raw=width_raw[:60],
        height_raw=height_raw[:60],
        width_value=width_value[:60],
        height_value=height_value[:60],
        units=str(payload.get("units") or "")[:40],
        material=str(payload.get("material") or "")[:200],
        description=str(payload.get("description") or "")[:300],
        floor_scope=str(payload.get("floor_scope") or sheet.floor or "")[:120],
        schedule_type=schedule_type,
        status=ScheduleRecord.Status.MANUAL,
        issues=[],
        column_mapping={},
    )
    _recompute_collisions(list(ScheduleRecord.objects.filter(sheet=sheet)))
    record.refresh_from_db()
    return record_payload(record)


def list_records(sheet: Sheet, run_id=None) -> list[dict]:
    require_schedules()
    qs = ScheduleRecord.objects.filter(sheet=sheet).select_related("run").order_by(
        "run_id", "table_index", "row_index", "created_at", "id"
    )
    if run_id is not None:
        qs = qs.filter(run_id=run_id)
    return [record_payload(record) for record in qs]


@transaction.atomic
def update_mapping(run: ScheduleExtractionRun, column_mapping: dict) -> dict:
    require_schedules()
    result = dict(run.result or {})
    table = result.get("table") or {}
    if not table:
        raise ScheduleError("No schedule table is available to remap.", status=409)
    try:
        updated = schedule_extraction.rebuild_table_with_mapping(
            table, column_mapping or {}, run.sheet, run.settings
        )
    except ValueError as exc:
        raise ScheduleError(str(exc))
    result["table"] = updated
    result["tables"] = [updated]
    run.result = result
    run.save(update_fields=["result", "updated_at"])
    _sync_records(run, result)
    return run_payload(run)


CONFIRMABLE_FIELDS = ("mark", "description", "width", "height", "material", "qty", "floor_scope", "units")


@transaction.atomic
def confirm_record_fields(record: ScheduleRecord, fields: list[str], *, by: str = "") -> dict:
    """Record a reviewer's confirmation of field values (entity reference,
    description, width, height, material, quantity, applicable floors).

    A blank quantity confirmed stays unknown (``qty`` null); confirming never
    creates plan occurrences.
    """
    require_schedules()
    if not fields:
        raise ScheduleError("Select at least one field to confirm.")
    unknown = [field for field in fields if field not in CONFIRMABLE_FIELDS]
    if unknown:
        raise ScheduleError(f"Unknown schedule field(s): {', '.join(unknown)}.")
    values = {
        "mark": record.original_mark,
        "description": record.description,
        "width": record.width_raw,
        "height": record.height_raw,
        "material": record.material,
        "qty": record.qty if record.qty_explicit else None,
        "floor_scope": record.floor_scope,
        "units": record.units,
    }
    confirmed = dict(record.confirmed_fields or {})
    now = timezone.now().isoformat()
    for field in fields:
        confirmed[field] = {"value": values[field], "by": (by or "QS")[:120], "at": now}
    record.confirmed_fields = confirmed
    corrections = list(record.manual_corrections or [])
    corrections.append({"at": now, "action": "confirmed_fields", "fields": sorted(fields), "by": (by or "QS")[:120]})
    record.manual_corrections = corrections
    record.save(update_fields=["confirmed_fields", "manual_corrections", "updated_at"])
    return record_payload(record)
