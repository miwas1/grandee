"""Day 4 feature-flagged wall runs, host openings and typed BOQ links.

Additive only: the legacy ``Entity.boq_item`` FK stays the authoritative
calculation path for bill quantities. Wall measurements are draft objects and
never write to live bill rows; typed links can be backfilled, checked for
count/money parity and rolled back without touching the old FK.
"""
from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.models import (
    BOQEntityLink,
    BOQItem,
    Entity,
    EntityType,
    MONEY,
    OpeningHost,
    Project,
    QUANTITY,
    Sheet,
    WallRun,
    is_counted_entity,
)
from core.services import opening_geometry, wall_geometry
from core.services.boq import annotated_items

QTY = Decimal("0.001")
AREA = Decimal("0.01")


class MeasurementError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class FeatureDisabled(MeasurementError):
    def __init__(self, flag: str):
        super().__init__(
            f"Feature disabled: set {flag}=1 (or override_settings) to use this Day 4 path.",
            status=409,
        )


def wall_measurements_enabled() -> bool:
    return bool(getattr(settings, "GRANDEE_ENABLE_WALL_MEASUREMENTS", False))


def typed_links_enabled() -> bool:
    return bool(getattr(settings, "GRANDEE_ENABLE_TYPED_BOQ_LINKS", False))


def require_wall_measurements() -> None:
    if not wall_measurements_enabled():
        raise FeatureDisabled("GRANDEE_ENABLE_WALL_MEASUREMENTS")


def require_typed_links() -> None:
    if not typed_links_enabled():
        raise FeatureDisabled("GRANDEE_ENABLE_TYPED_BOQ_LINKS")


def _parse_dimension(value, field: str) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise MeasurementError(f"{field} must be a number.")
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise MeasurementError(f"{field} must be a number.")
    if not number.is_finite() or number < 0:
        raise MeasurementError(f"{field} must be a finite non-negative number.")
    if number.as_tuple().exponent < -3:
        raise MeasurementError(f"{field} can have at most 3 decimal places.")
    return number.quantize(QTY)


def _parse_points(raw) -> list[list[float]]:
    if not isinstance(raw, (list, tuple)):
        raise MeasurementError("Wall points must be a list of normalised [x, y] pairs.")
    points = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise MeasurementError("Each wall point must be [x, y].")
        try:
            x, y = float(item[0]), float(item[1])
        except (TypeError, ValueError):
            raise MeasurementError("Wall coordinates must be numbers.")
        if not (math.isfinite(x) and math.isfinite(y) and 0 <= x <= 1 and 0 <= y <= 1):
            raise MeasurementError("Wall coordinates must be normalised 0..1.")
        points.append([round(x, 6), round(y, 6)])
    if len(points) < 2:
        raise MeasurementError("A wall run needs at least two points.")
    return points


def _polyline_length_pt(points, width_pt, height_pt) -> float:
    page = [(p[0] * width_pt, p[1] * height_pt) for p in points]
    return sum(
        math.hypot(page[i][0] - page[i - 1][0], page[i][1] - page[i - 1][1])
        for i in range(1, len(page))
    )


def _location_evidence(sheet, entity, points, grid_rows=None) -> dict:
    bbox = None
    if points:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        bbox = [min(xs), min(ys), max(xs), max(ys)]
    row = (grid_rows or {}).get(str(entity.id)) if entity is not None else None
    return {
        "sheet_id": str(sheet.id),
        "drawing_id": str(sheet.drawing_id),
        "drawing_sha256": sheet.drawing.sha256,
        "page_number": sheet.page_number,
        "sheet_revision": sheet.revision,
        "occurrence_id": str(entity.id) if entity is not None else None,
        "entity_label": entity.reference if entity is not None else "",
        "points": points,
        "bbox": bbox,
        "grid_reference": {
            "grid_text": row.get("grid_text", "") if row else "",
            "full_text": row.get("full_text", "") if row else "",
            "reference_source": row.get("reference_source", "none") if row else "none",
            "status": row.get("status", "missing") if row else "missing",
        }
        if row
        else None,
    }


def _grid_rows(entities):
    try:
        from grids.references import references_for_entities
    except Exception:
        return {}
    entities = [e for e in entities if e is not None]
    if not entities:
        return {}
    try:
        return {str(row["entity_id"]): row for row in references_for_entities(entities, include_history=False)}
    except Exception:
        return {}


def wall_run_payload(wall_run: WallRun) -> dict:
    sheet = wall_run.sheet
    entity = wall_run.source_entity
    grid_rows = _grid_rows([entity] if entity is not None else [])
    live = grid_rows.get(str(entity.id)) if entity is not None else None
    return {
        "id": str(wall_run.id),
        "sheet_id": str(wall_run.sheet_id),
        "source_entity_id": str(wall_run.source_entity_id) if wall_run.source_entity_id else None,
        "label": wall_run.label,
        "reference": wall_run.reference,
        "points": wall_run.points,
        "sheet_revision": wall_run.sheet_revision,
        "current_sheet_revision": sheet.revision,
        "sheet_revision_changed": wall_run.sheet_revision != sheet.revision,
        "drawing_sha256": wall_run.drawing_sha256,
        "location_evidence": wall_run.location_evidence,
        "grid_reference": (live or {}).get("grid_text", "") if live else (wall_run.location_evidence or {}).get("grid_reference", {}).get("grid_text", ""),
        "grid_reference_live": live,
        "length_m": f"{wall_run.length_m:.3f}" if wall_run.length_m is not None else None,
        "height_m": f"{wall_run.height_m:.3f}" if wall_run.height_m is not None else None,
        "thickness_m": f"{wall_run.thickness_m:.3f}",
        "status": wall_run.status,
        "confirmed_at": wall_run.confirmed_at.isoformat() if wall_run.confirmed_at else None,
        "confirmed_by": wall_run.confirmed_by,
        "split_from_id": str(wall_run.split_from_id) if wall_run.split_from_id else None,
        "created_at": wall_run.created_at.isoformat(),
        "updated_at": wall_run.updated_at.isoformat(),
    }


@transaction.atomic
def create_wall_run(
    sheet: Sheet,
    entity_id,
    *,
    label: str = "",
    length_m=None,
    height_m=None,
    thickness_m=None,
    confirmed: bool = False,
    confirmed_by: str = "",
) -> WallRun:
    require_wall_measurements()
    entity = (
        Entity.objects.select_related("entity_type", "sheet__drawing__project")
        .filter(id=entity_id, sheet=sheet)
        .first()
    )
    if entity is None:
        raise MeasurementError("The wall occurrence was not found on this sheet.", status=404)
    if entity.entity_type.category != EntityType.Category.WALL:
        raise MeasurementError("A wall run must be created from a traced wall occurrence.")
    if entity.source != Entity.Source.MANUAL:
        raise MeasurementError("A wall run needs a manually traced wall occurrence.")
    points = _parse_points(entity.points or [])
    length = _parse_dimension(length_m, "length_m")
    height = _parse_dimension(height_m, "height_m")
    thickness = _parse_dimension(thickness_m, "thickness_m")
    if thickness is None:
        thickness = Decimal("0.100")
    grid_rows = _grid_rows([entity])
    wall_run = WallRun.objects.create(
        sheet=sheet,
        source_entity=entity,
        label=(label or "").strip()[:100],
        points=points,
        sheet_revision=sheet.revision,
        drawing_sha256=sheet.drawing.sha256,
        location_evidence=_location_evidence(sheet, entity, points, grid_rows),
        length_m=length,
        height_m=height,
        thickness_m=thickness,
        status=WallRun.Status.DRAFT,
    )
    if confirmed:
        return confirm_wall_run(wall_run, confirmed_by=confirmed_by)
    return wall_run


@transaction.atomic
def create_wall_run_from_points(
    sheet: Sheet,
    points,
    *,
    label: str = "",
    length_m=None,
    height_m=None,
    thickness_m=None,
    confirmed: bool = True,
    confirmed_by: str = "",
    location_evidence: dict | None = None,
    metadata: dict | None = None,
) -> WallRun:
    """Create a wall run from confirmed proposal points (no occurrence created).

    Reuses the same validation and confirmation path as a manually traced
    wall. The caller supplies location evidence (for example a vector
    proposal snapshot); no live bill row is written.
    """
    require_wall_measurements()
    parsed = _parse_points(points)
    length = _parse_dimension(length_m, "length_m")
    height = _parse_dimension(height_m, "height_m")
    thickness = _parse_dimension(thickness_m, "thickness_m")
    if thickness is None:
        thickness = Decimal("0.100")
    wall_run = WallRun.objects.create(
        sheet=sheet,
        source_entity=None,
        label=(label or "").strip()[:100],
        points=parsed,
        sheet_revision=sheet.revision,
        drawing_sha256=sheet.drawing.sha256,
        location_evidence=dict(location_evidence or {}),
        length_m=length,
        height_m=height,
        thickness_m=thickness,
        status=WallRun.Status.DRAFT,
        metadata=dict(metadata or {}),
    )
    if confirmed:
        return confirm_wall_run(wall_run, confirmed_by=confirmed_by)
    return wall_run


@transaction.atomic
def confirm_wall_run(wall_run: WallRun, *, confirmed_by: str = "") -> WallRun:
    require_wall_measurements()
    if wall_run.status == WallRun.Status.CONFIRMED:
        return wall_run
    sheet = wall_run.sheet
    entity = wall_run.source_entity
    points = _parse_points(wall_run.points)
    if entity is not None:
        if entity.sheet_id != wall_run.sheet_id:
            raise MeasurementError("The source occurrence is no longer on this sheet.")
        if entity.entity_type.category != EntityType.Category.WALL:
            raise MeasurementError("The source occurrence is no longer a wall.")
        points = _parse_points(entity.points or points)
        wall_run.points = points
    grid_rows = _grid_rows([entity] if entity is not None else [])
    wall_run.sheet_revision = sheet.revision
    wall_run.drawing_sha256 = sheet.drawing.sha256
    base_evidence = _location_evidence(sheet, entity, points, grid_rows)
    if entity is None and isinstance(wall_run.location_evidence, dict) and wall_run.location_evidence:
        # Preserve proposal evidence (primitive ids, gaps, grid/sheet refs).
        merged = {**base_evidence, **wall_run.location_evidence}
        merged["points"] = points
        wall_run.location_evidence = merged
    else:
        wall_run.location_evidence = base_evidence
    wall_run.status = WallRun.Status.CONFIRMED
    wall_run.confirmed_at = timezone.now()
    wall_run.confirmed_by = (confirmed_by or "").strip()[:120]
    wall_run.save()
    return wall_run


def _nearest_on_polyline(points, width_pt, height_pt, x_pt, y_pt):
    page = [(p[0] * width_pt, p[1] * height_pt) for p in points]
    best = None
    walked = 0.0
    total = _polyline_length_pt(points, width_pt, height_pt)
    for index in range(1, len(page)):
        ax, ay = page[index - 1]
        bx, by = page[index]
        dx, dy = bx - ax, by - ay
        seg_len = math.hypot(dx, dy)
        if seg_len <= 1e-9:
            continue
        t = max(0.0, min(1.0, ((x_pt - ax) * dx + (y_pt - ay) * dy) / (seg_len * seg_len)))
        px, py = ax + t * dx, ay + t * dy
        distance = math.hypot(x_pt - px, y_pt - py)
        along = walked + t * seg_len
        if best is None or distance < best["distance_pt"]:
            best = {
                "distance_pt": distance,
                "segment_index": index - 1,
                "along_pt": along,
                "along_fraction": along / total if total > 1e-9 else 0.0,
                "nearest_point_pt": [round(px, 4), round(py, 4)],
                "nearest_point_norm": [round(px / width_pt, 6), round(py / height_pt, 6)],
            }
        walked += seg_len
    return best or {
        "distance_pt": None,
        "segment_index": None,
        "along_pt": None,
        "along_fraction": None,
        "nearest_point_pt": None,
        "nearest_point_norm": None,
    }


@transaction.atomic
def upsert_opening_host(
    wall_run: WallRun,
    entity: Entity,
    *,
    affects_faces=None,
    extra_evidence: dict | None = None,
) -> OpeningHost:
    """Create or update the host relationship for one opening and wall run.

    Reused by the manual hosting endpoint and Stage 4B suggestion
    confirmation. Hosting never creates an occurrence or writes a bill row.
    Geometry snapshots and evidence versions are stored for stale detection.
    """
    require_wall_measurements()
    if wall_run.status != WallRun.Status.CONFIRMED:
        raise MeasurementError("Confirm the wall run before hosting openings.")
    sheet = wall_run.sheet
    if entity.sheet_id != wall_run.sheet_id:
        raise MeasurementError("An opening must be on the same sheet as its wall run.")
    if entity.sheet.drawing.project_id != sheet.drawing.project_id:
        raise MeasurementError("The opening and wall run belong to different projects.")
    if wall_run.sheet_revision != sheet.revision:
        raise MeasurementError(
            "The wall run was confirmed against a different sheet revision. Reconfirm it before hosting.",
            status=409,
        )
    if wall_run.sheet.floor != sheet.floor:
        raise MeasurementError("The wall run and opening are on different floors.")
    if isinstance(wall_run.metadata, dict) and wall_run.metadata.get("superseded_by_split"):
        raise MeasurementError("This wall run was superseded by a split.", status=409)
    if entity.entity_type.category not in (
        EntityType.Category.DOOR,
        EntityType.Category.WINDOW,
        EntityType.Category.OPENING,
    ):
        raise MeasurementError("Only door, window or opening occurrences can be hosted on a wall.")
    if entity.verification == Entity.Verification.REJECTED:
        raise MeasurementError("A rejected occurrence cannot be hosted on a wall.")
    width_pt = max(sheet.width_pt, 1.0)
    height_pt = max(sheet.height_pt, 1.0)
    if entity.bbox and len(entity.bbox) == 4:
        cx = (entity.bbox[0] + entity.bbox[2]) / 2 * width_pt
        cy = (entity.bbox[1] + entity.bbox[3]) / 2 * height_pt
    elif entity.x is not None and entity.y is not None:
        cx, cy = entity.x * width_pt, entity.y * height_pt
    else:
        raise MeasurementError("The opening has no location on the sheet.")
    nearest = _nearest_on_polyline(wall_run.points, width_pt, height_pt, cx, cy)
    grid_rows = _grid_rows([entity])
    snapshot = opening_geometry.opening_geometry_snapshot(entity, sheet)
    fingerprint = opening_geometry.opening_geometry_fingerprint(entity, sheet)
    wall_fingerprint = opening_geometry.wall_geometry_fingerprint(wall_run)
    version = opening_geometry.evidence_version(
        fingerprint, wall_fingerprint, opening_geometry.EVIDENCE_VERSION
    )
    evidence = {
        "sheet_id": str(sheet.id),
        "drawing_sha256": sheet.drawing.sha256,
        "page_number": sheet.page_number,
        "sheet_revision": sheet.revision,
        "wall_run_id": str(wall_run.id),
        "occurrence_id": str(entity.id),
        "occurrence_reference": entity.reference,
        "category": entity.entity_type.category,
        "tag": entity.tag,
        "bbox": entity.bbox or [],
        "x": entity.x,
        "y": entity.y,
        "points": entity.points or [],
        "nearest_on_wall": nearest,
        "grid_reference": (grid_rows.get(str(entity.id)) or {}).get("grid_text", ""),
        "attributes_snapshot": entity.attributes or {},
        "geometry_fingerprint": fingerprint,
        "wall_geometry_fingerprint": wall_fingerprint,
        "evidence_version": version,
    }
    if extra_evidence:
        evidence.update(extra_evidence)
    faces = list(affects_faces) if affects_faces is not None else ["a", "b"]
    allowed = {"a", "b", "both"}
    if not faces or any(face not in allowed for face in faces):
        raise MeasurementError("affects_faces must be a non-empty list of 'a', 'b' or 'both'.")
    existing = OpeningHost.objects.filter(
        wall_run=wall_run, occurrence_id=entity.id
    ).first()
    defaults = {
        "opening_entity": entity,
        "opening_category": entity.entity_type.category,
        "opening_tag": entity.tag,
        "sheet_revision": sheet.revision,
        "location_evidence": evidence,
        "affects_faces": faces,
        "status": OpeningHost.Status.ACTIVE,
        "evidence_version": version,
        "geometry_snapshot": snapshot,
        "stale_reason": "",
        "approval": {},
    }
    if existing is None:
        host = OpeningHost.objects.create(
            wall_run=wall_run, occurrence_id=entity.id, **defaults
        )
    else:
        for field, value in defaults.items():
            setattr(existing, field, value)
        existing.save()
        host = existing
    from core.services import measurement_service as _measurement_service

    _measurement_service.on_hosts_changed(entity.id, f"Opening {entity.reference} hosted on {wall_run.reference}")
    return host


@transaction.atomic
def host_opening(
    wall_run: WallRun,
    opening_entity_id,
    *,
    affects_faces=None,
) -> OpeningHost:
    require_wall_measurements()
    sheet = wall_run.sheet
    entity = (
        Entity.objects.select_related("entity_type", "sheet__drawing__project")
        .filter(id=opening_entity_id)
        .first()
    )
    if entity is None:
        raise MeasurementError("The opening occurrence was not found.", status=404)
    return upsert_opening_host(wall_run, entity, affects_faces=affects_faces)


def opening_host_payload(host: OpeningHost) -> dict:
    entity = host.opening_entity
    grid_rows = _grid_rows([entity] if entity is not None else [])
    live = grid_rows.get(str(entity.id)) if entity is not None else None
    return {
        "id": str(host.id),
        "wall_run_id": str(host.wall_run_id),
        "occurrence_id": str(host.occurrence_id),
        "opening_entity_id": str(host.opening_entity_id) if host.opening_entity_id else None,
        "reference": entity.reference if entity is not None else host.location_evidence.get("occurrence_reference", ""),
        "category": host.opening_category,
        "tag": host.opening_tag,
        "verification": entity.verification if entity is not None else "missing",
        "bbox": entity.bbox if entity is not None else host.location_evidence.get("bbox", []),
        "x": entity.x if entity is not None else host.location_evidence.get("x"),
        "y": entity.y if entity is not None else host.location_evidence.get("y"),
        "grid_reference": (live or {}).get("grid_text", "") if live else host.location_evidence.get("grid_reference", ""),
        "sheet_revision": host.sheet_revision,
        "location_evidence": host.location_evidence,
        "resolution_status": (
            "pending_split_resolution"
            if isinstance(host.location_evidence, dict)
            and isinstance(host.location_evidence.get("split_resolution"), dict)
            and host.location_evidence["split_resolution"].get("status") == "pending"
            else ("stale_invalidated" if host.status == OpeningHost.Status.STALE else "resolved")
        ),
        "status": host.status,
        "stale": host.status == OpeningHost.Status.STALE,
        "stale_reason": host.stale_reason,
        "evidence_version": host.evidence_version,
        "geometry_snapshot": host.geometry_snapshot,
        "approval": host.approval or {},
        "affects_faces": host.affects_faces or [],
        "attributes": (entity.attributes if entity is not None else host.location_evidence.get("attributes_snapshot", {})) or {},
    }


def _opening_dims(host: OpeningHost):
    attributes = (host.opening_entity.attributes if host.opening_entity is not None else host.location_evidence.get("attributes_snapshot")) or {}
    width = height = None
    for name in ("width_m", "height_m"):
        spec = attributes.get(name)
        if isinstance(spec, dict) and spec.get("confirmed") and spec.get("value") not in (None, ""):
            try:
                value = Decimal(str(spec["value"]))
                if value > 0:
                    if name == "width_m":
                        width = value
                    else:
                        height = value
            except InvalidOperation:
                pass
    for name in ("width_mm", "height_mm"):
        spec = attributes.get(name)
        if isinstance(spec, dict) and spec.get("confirmed") and spec.get("value") not in (None, ""):
            try:
                value = Decimal(str(spec["value"])) / Decimal("1000")
                if value > 0:
                    if name == "width_mm":
                        width = width or value
                    else:
                        height = height or value
            except InvalidOperation:
                pass
    return width, height


def _draft_measurement(wall_run: WallRun, hosts: list[OpeningHost]) -> dict:
    length = wall_run.length_m
    height = wall_run.height_m
    gross = None
    if length is not None and height is not None:
        gross = (length * height).quantize(AREA, rounding=ROUND_HALF_UP)
    faces = []
    for face_id in ("a", "b"):
        face_hosts = [
            host for host in hosts
            if face_id in (host.affects_faces or []) or "both" in (host.affects_faces or [])
        ]
        deductions = []
        approved_total = Decimal("0.00")
        stale_count = 0
        for host in face_hosts:
            width, opening_height = _opening_dims(host)
            area = (
                (width * opening_height).quantize(AREA, rounding=ROUND_HALF_UP)
                if width is not None and opening_height is not None
                else None
            )
            stale = host.status == OpeningHost.Status.STALE or bool(host.stale_reason)
            if stale:
                stale_count += 1
            approval = host.approval or {}
            approved = (
                bool(approval.get("approved"))
                and not stale
                and host.status == OpeningHost.Status.ACTIVE
                and host.opening_entity_id is not None
            )
            if approved and area is not None:
                approved_total += area
            deductions.append(
                {
                    "host_id": str(host.id),
                    "occurrence_id": str(host.occurrence_id),
                    "category": host.opening_category,
                    "reference": host.opening_entity.reference if host.opening_entity is not None else host.location_evidence.get("occurrence_reference", ""),
                    "width_m": f"{width:.3f}" if width is not None else None,
                    "height_m": f"{opening_height:.3f}" if opening_height is not None else None,
                    "area_m2": f"{area:.2f}" if area is not None else None,
                    "status": (
                        "stale_invalidated"
                        if stale
                        else ("approved" if approved else "pending_approval")
                    ),
                    "approved": approved,
                    "stale": stale,
                    "stale_reason": host.stale_reason,
                    "evidence_version": host.evidence_version,
                    "approval": approval,
                }
            )
        net = (gross - approved_total).quantize(AREA, rounding=ROUND_HALF_UP) if gross is not None else None
        face_status = (
            "stale_host_requires_review"
            if stale_count
            else ("draft_pending_deduction_approval" if gross is not None else "pending_dimensions")
        )
        faces.append(
            {
                "face_id": face_id,
                "gross_area_m2": f"{gross:.2f}" if gross is not None else None,
                "approved_deduction_m2": f"{approved_total:.2f}",
                "net_area_m2": f"{net:.2f}" if net is not None else None,
                "status": face_status,
                "stale_hosts": stale_count,
                "deductions": deductions,
            }
        )
    status = "draft" if gross is not None else "pending_dimensions"
    return {
        "status": status,
        "length_m": f"{length:.3f}" if length is not None else None,
        "height_m": f"{height:.3f}" if height is not None else None,
        "thickness_m": f"{wall_run.thickness_m:.3f}",
        "gross_area_per_face_m2": f"{gross:.2f}" if gross is not None else None,
        "faces": faces,
        "note": "Draft measurement only. Opening deductions stay pending until an explicit approval; stale hosts invalidate their draft deductions and approvals. No live BOQ row is written. Measured areas are Decimal square metres and stay outside integer COUNTIFS.",
    }


def wall_breakdown(wall_run: WallRun) -> dict:
    require_wall_measurements()
    sheet = wall_run.sheet
    hosts = list(
        wall_run.opening_hosts.exclude(status=OpeningHost.Status.DETACHED)
        .select_related("opening_entity__entity_type", "opening_entity__sheet")
        .order_by("created_at", "id")
    )
    grid_rows = _grid_rows(
        [wall_run.source_entity] + [host.opening_entity for host in hosts if host.opening_entity is not None]
    )
    wall_live = grid_rows.get(str(wall_run.source_entity_id)) if wall_run.source_entity_id else None
    wall_payload = wall_run_payload(wall_run)
    if wall_live is not None:
        wall_payload["grid_reference"] = wall_live.get("grid_text", "")
        wall_payload["grid_reference_live"] = wall_live
    faces = wall_geometry.offset_faces(
        wall_run.points,
        sheet.width_pt,
        sheet.height_pt,
        thickness_m=wall_run.thickness_m,
        length_m=wall_run.length_m,
    )
    host_payloads = [opening_host_payload(host) for host in hosts]
    distinct_occurrences = {str(host.occurrence_id) for host in hosts}
    categories = {}
    for host in hosts:
        categories[host.opening_category] = categories.get(host.opening_category, 0) + 1
    links = [
        {
            "id": str(link.id),
            "item_id": str(link.item_id),
            "item_code": link.item.code,
            "occurrence_id": str(link.occurrence_id),
            "role": link.role,
            "face": link.face,
            "scope": link.scope,
            "origin": link.origin,
        }
        for link in wall_run.boq_links.select_related("item", "occurrence").order_by("created_at", "id")
    ]
    return {
        "wall_run": wall_payload,
        "path": {
            "points": wall_run.points,
            "length_pt": round(
                _polyline_length_pt(wall_run.points, max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)), 3
            ),
            "bbox": wall_run.location_evidence.get("bbox") if isinstance(wall_run.location_evidence, dict) else None,
        },
        "faces": faces,
        "grid": {
            "wall": wall_live
            or (wall_run.location_evidence or {}).get("grid_reference")
            or {"grid_text": "", "reference_source": "none", "status": "missing"},
            "openings": {
                host_payload["occurrence_id"]: host_payload["grid_reference"] for host_payload in host_payloads
            },
        },
        "host_openings": host_payloads,
        "opening_counts": {
            "total_distinct": len(distinct_occurrences),
            "doors": categories.get("door", 0),
            "windows": categories.get("window", 0),
            "other": sum(v for k, v in categories.items() if k not in ("door", "window")),
            "counted_per_face": False,
            "note": "Physical opening count is distinct occurrences; a door hosted on both faces counts once.",
        },
        "boq_links": links,
        "draft_measurement": _draft_measurement(wall_run, hosts),
        "sheet_revision": wall_run.sheet_revision,
        "sheet_revision_changed": wall_run.sheet_revision != sheet.revision,
    }


@transaction.atomic
def split_wall_run(wall_run: WallRun, *, fraction=0.5) -> list[WallRun]:
    require_wall_measurements()
    sheet = wall_run.sheet
    width_pt, height_pt = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
    left_points, right_points = wall_geometry.split_polyline(
        wall_run.points, fraction, width_pt=width_pt, height_pt=height_pt
    )
    if not left_points or not right_points:
        raise MeasurementError("The wall run is too short to split there.")
    left_len = _polyline_length_pt(left_points, width_pt, height_pt)
    right_len = _polyline_length_pt(right_points, width_pt, height_pt)
    total_len = left_len + right_len
    length = wall_run.length_m
    left_m = (length * Decimal(str(left_len / total_len))).quantize(QTY) if length is not None and total_len > 0 else None
    right_m = (length - left_m).quantize(QTY) if length is not None and left_m is not None else None
    parts = []
    for suffix, points, part_length in (("A", left_points, left_m), ("B", right_points, right_m)):
        part = WallRun.objects.create(
            sheet=sheet,
            source_entity=wall_run.source_entity,
            label=f"{wall_run.label or wall_run.reference}-{suffix}",
            points=points,
            sheet_revision=wall_run.sheet_revision,
            drawing_sha256=wall_run.drawing_sha256,
            location_evidence={
                **(wall_run.location_evidence or {}),
                "points": points,
                "split_from_id": str(wall_run.id),
            },
            length_m=part_length,
            height_m=wall_run.height_m,
            thickness_m=wall_run.thickness_m,
            status=wall_run.status,
            confirmed_at=wall_run.confirmed_at,
            confirmed_by=wall_run.confirmed_by,
            split_from=wall_run,
        )
        parts.append(part)
    # The split point is shared by both children; an opening whose footprint
    # contains it cannot be assigned silently to one side.
    split_point_norm = left_points[-1] if left_points else right_points[0]
    pending_resolutions = []
    # Reassign hosted openings to the nearest part without creating occurrences.
    for host in wall_run.opening_hosts.exclude(status=OpeningHost.Status.DETACHED).select_related("opening_entity__entity_type").all():
        entity = host.opening_entity
        intersects_split = False
        if entity is not None and entity.entity_type.category in (
            EntityType.Category.DOOR,
            EntityType.Category.WINDOW,
            EntityType.Category.OPENING,
        ):
            ev = opening_geometry.opening_evidence_payload(entity, sheet)
            footprint = None
            if ev.get("span"):
                xs = [p[0] for p in ev["span"]]
                ys = [p[1] for p in ev["span"]]
                footprint = [min(xs), min(ys), max(xs), max(ys)]
            elif ev.get("bbox") and len(ev["bbox"]) == 4:
                footprint = [float(v) for v in ev["bbox"]]
            elif ev.get("x") is not None and ev.get("y") is not None:
                footprint = [ev["x"], ev["y"], ev["x"], ev["y"]]
            if footprint is not None:
                intersects_split = (
                    footprint[0] - 1e-4 <= split_point_norm[0] <= footprint[2] + 1e-4
                    and footprint[1] - 1e-4 <= split_point_norm[1] <= footprint[3] + 1e-4
                )
                cx = ((footprint[0] + footprint[2]) / 2) * width_pt
                cy = ((footprint[1] + footprint[3]) / 2) * height_pt
            elif entity.x is not None and entity.y is not None:
                cx, cy = entity.x * width_pt, entity.y * height_pt
            else:
                intersects_split = True
                cx, cy = None, None
        elif entity is not None and entity.bbox and len(entity.bbox) == 4:
            bx0, by0, bx1, by1 = [float(v) for v in entity.bbox]
            intersects_split = bx0 <= split_point_norm[0] <= bx1 and by0 <= split_point_norm[1] <= by1
            cx = (bx0 + bx1) / 2 * width_pt
            cy = (by0 + by1) / 2 * height_pt
        elif entity is not None and entity.x is not None and entity.y is not None:
            cx, cy = entity.x * width_pt, entity.y * height_pt
        else:
            # The occurrence was deleted; keep the relationship and queue it
            # for resolution rather than guessing a location.
            intersects_split = True
            cx, cy = None, None
        if cx is None or cy is None:
            distances = [0.0, 0.0]
        else:
            distances = [
                _nearest_on_polyline(part.points, width_pt, height_pt, cx, cy)["distance_pt"] or 0.0
                for part in parts
            ]
        target = parts[0] if distances[0] <= distances[1] else parts[1]
        evidence = dict(host.location_evidence or {})
        evidence["wall_run_id"] = str(target.id)
        if cx is not None and cy is not None:
            evidence["nearest_on_wall"] = _nearest_on_polyline(target.points, width_pt, height_pt, cx, cy)
        if intersects_split or cx is None:
            resolution = {
                "status": "pending",
                "reason": "split_intersects_opening" if intersects_split else "opening_location_missing",
                "parent_wall_run_id": str(wall_run.id),
                "candidate_part_ids": [str(part.id) for part in parts],
                "split_point": [round(float(split_point_norm[0]), 6), round(float(split_point_norm[1]), 6)],
                "occurrence_id": str(host.occurrence_id),
            }
            evidence["split_resolution"] = resolution
            pending_resolutions.append(resolution)
        else:
            evidence.pop("split_resolution", None)
        host.wall_run = target
        host.location_evidence = evidence
        if entity is not None:
            snapshot = opening_geometry.opening_geometry_snapshot(entity, sheet)
            fingerprint = opening_geometry.opening_geometry_fingerprint(entity, sheet)
            host.evidence_version = opening_geometry.evidence_version(
                fingerprint,
                opening_geometry.wall_geometry_fingerprint(target),
                opening_geometry.EVIDENCE_VERSION,
            )
            host.geometry_snapshot = snapshot
        host.save(
            update_fields=[
                "wall_run",
                "location_evidence",
                "evidence_version",
                "geometry_snapshot",
                "updated_at",
            ]
        )
    wall_run.metadata = {
        **(wall_run.metadata or {}),
        "split_into": [str(part.id) for part in parts],
        "superseded_by_split": True,
        "pending_host_resolutions": pending_resolutions,
    }
    wall_run.save(update_fields=["metadata", "updated_at"])
    return parts


# ---------------------------------------------------------------------------
# Typed BOQEntityLink (additive; old Entity.boq_item FK stays authoritative)
# ---------------------------------------------------------------------------
def _validate_link_fields(role: str, face: str, scope: str) -> tuple[str, str, str]:
    if role not in BOQEntityLink.Role.values:
        raise MeasurementError("Unknown BOQ link role.")
    face = face or BOQEntityLink.Face.NONE
    if face not in BOQEntityLink.Face.values:
        raise MeasurementError("Unknown BOQ link face.")
    scope = scope or BOQEntityLink.Scope.SHEET
    if scope not in BOQEntityLink.Scope.values:
        raise MeasurementError("Unknown BOQ link scope.")
    if role == BOQEntityLink.Role.DEDUCTION and face not in (BOQEntityLink.Face.A, BOQEntityLink.Face.B, BOQEntityLink.Face.BOTH):
        raise MeasurementError("A deduction link needs face a, b or both.")
    return role, face, scope


@transaction.atomic
def link_occurrence(
    item: BOQItem,
    occurrence: Entity,
    *,
    role: str = BOQEntityLink.Role.COUNT,
    face: str = "",
    scope: str = BOQEntityLink.Scope.SHEET,
    wall_run: WallRun | None = None,
    origin: str = BOQEntityLink.Origin.MANUAL,
    metadata: dict | None = None,
) -> BOQEntityLink:
    require_typed_links()
    role, face, scope = _validate_link_fields(role, face, scope)
    if item.section.project_id != occurrence.sheet.drawing.project_id:
        raise MeasurementError("The bill row and occurrence belong to different projects.")
    if wall_run is not None and wall_run.sheet_id != occurrence.sheet_id:
        raise MeasurementError("The wall run and occurrence are on different sheets.")
    if origin not in BOQEntityLink.Origin.values:
        raise MeasurementError("Unknown link origin.")
    link, _created = BOQEntityLink.objects.get_or_create(
        item=item,
        occurrence=occurrence,
        role=role,
        face=face,
        scope=scope,
        defaults={
            "wall_run": wall_run,
            "origin": origin,
            "metadata": metadata or {},
        },
    )
    return link


def link_payload(link: BOQEntityLink) -> dict:
    return {
        "id": str(link.id),
        "item_id": str(link.item_id),
        "occurrence_id": str(link.occurrence_id),
        "role": link.role,
        "face": link.face,
        "scope": link.scope,
        "wall_run_id": str(link.wall_run_id) if link.wall_run_id else None,
        "origin": link.origin,
        "metadata": link.metadata or {},
    }


@transaction.atomic
def backfill_typed_links(project: Project) -> dict:
    """Idempotently backfill legacy Entity.boq_item links as role=count links."""
    require_typed_links()
    created = existing = 0
    links = []
    entities = (
        Entity.objects.filter(sheet__drawing__project=project, boq_item__isnull=False)
        .select_related("boq_item", "sheet")
        .order_by("created_at", "id")
    )
    for entity in entities:
        link, was_created = BOQEntityLink.objects.get_or_create(
            item=entity.boq_item,
            occurrence=entity,
            role=BOQEntityLink.Role.COUNT,
            face=BOQEntityLink.Face.NONE,
            scope=BOQEntityLink.Scope.SHEET,
            defaults={
                "origin": BOQEntityLink.Origin.BACKFILL,
                "wall_run": None,
                "metadata": {"legacy_boq_assignment": entity.boq_assignment},
            },
        )
        if was_created:
            created += 1
        else:
            existing += 1
        links.append(str(link.id))
    return {
        "project_id": str(project.id),
        "created": created,
        "existing": existing,
        "total": created + existing,
        "link_ids": links,
    }


def _typed_item_totals(item: BOQItem) -> tuple[int, Decimal, Decimal | None]:
    count = 0
    links = BOQEntityLink.objects.filter(
        item=item, role=BOQEntityLink.Role.COUNT
    ).select_related("occurrence__sheet")
    for link in links:
        if is_counted_entity(link.occurrence):
            count += 1
    if item.override_quantity is not None:
        effective = item.override_quantity.quantize(QUANTITY)
    else:
        effective = max(Decimal("0.000"), (Decimal(count) + item.quantity_adjustment).quantize(QUANTITY))
    amount = (
        (item.rate * effective).quantize(MONEY, rounding=ROUND_HALF_UP)
        if item.rate is not None
        else None
    )
    return count, effective, amount


def parity_report(project: Project) -> dict:
    """Compare legacy FK bill totals with typed count links (read-only)."""
    items = list(
        annotated_items(BOQItem.objects.filter(section__project=project))
        .select_related("section")
        .order_by("section__sort_order", "sort_order", "code", "id")
    )
    rows = []
    all_match = True
    old_total = Decimal("0.00")
    typed_total = Decimal("0.00")
    for item in items:
        old_count = item.linked_count
        old_effective = item.effective_quantity
        old_amount = item.amount
        typed_count, typed_effective, typed_amount = _typed_item_totals(item)
        match = (
            old_count == typed_count
            and old_effective == typed_effective
            and old_amount == typed_amount
        )
        all_match = all_match and match
        if old_amount is not None:
            old_total += old_amount
        if typed_amount is not None:
            typed_total += typed_amount
        rows.append(
            {
                "item_id": str(item.id),
                "code": item.code,
                "old_linked_count": old_count,
                "typed_linked_count": typed_count,
                "old_effective_quantity": f"{old_effective:.3f}",
                "typed_effective_quantity": f"{typed_effective:.3f}",
                "old_amount": f"{old_amount:.2f}" if old_amount is not None else None,
                "typed_amount": f"{typed_amount:.2f}" if typed_amount is not None else None,
                "match": match,
            }
        )
    return {
        "project_id": str(project.id),
        "parity": all_match,
        "items": rows,
        "old_total": f"{old_total:.2f}",
        "typed_total": f"{typed_total:.2f}",
        "typed_link_count": BOQEntityLink.objects.filter(item__section__project=project).count(),
    }


@transaction.atomic
def rollback_typed_links(project: Project, *, include_manual: bool = False) -> dict:
    """Roll back additive links; the legacy Entity.boq_item FK is untouched."""
    require_typed_links()
    qs = BOQEntityLink.objects.filter(item__section__project=project)
    if not include_manual:
        qs = qs.filter(origin=BOQEntityLink.Origin.BACKFILL)
    deleted = qs.count()
    qs.delete()
    return {
        "project_id": str(project.id),
        "deleted": deleted,
        "include_manual": include_manual,
        "legacy_fk_preserved": True,
    }


def wall_corner_issues(wall_runs: list[WallRun]) -> list[dict]:
    walls = [
        {"id": str(wall.id), "points": wall.points, "sheet_id": str(wall.sheet_id)}
        for wall in wall_runs
    ]
    return wall_geometry.ambiguous_corner_issues(walls)
