"""Grid coverage assessment and reference grid generation (persistence).

Coverage
--------
Each plan region on a sheet is classified from the *original* grid systems
(detected or drawn by hand, never generated) that fall inside it:

* ``none``      no live original axis;
* ``unusable``  axes exist but cannot locate anything reliably: fewer than
  two usable axes, no direction with two usable axes, or most axes unlabelled;
* ``complete``  two directions with usable axes, labels on at least 90% of
  axes, the grid spans at least 80% of the plan, at least 90% of the expected
  intersections exist and at most a quarter of the axes are uncertain;
* ``partial``   anything in between.

The surveyor can override the classification; the override is kept across
re-assessment and changes which grid is preferred for references.

Generation
----------
See :mod:`grids.detection.reference` for the geometry. Generated systems are
stored with ``source = generated``, axes labelled ``REF-…``, and are never
mixed into original systems.
"""
from __future__ import annotations

from django.db import transaction

from core.models import Sheet

from . import references, services
from .detection.labels import normalise_label
from .detection.pipeline import extract
from .detection.reference import (
    ExistingAxis,
    ReferenceSettings,
    dominant_orientation,
    plan_regions,
    usable_segments,
)
from .detection.reference import generate_reference_grids as _generate
from .models import GridAxis, GridCoverage, GridSystem, SheetPlanProfile

BASIS_TEXT = dict(GridAxis.Basis.choices)


# ---------------------------------------------------------------------------
# Plan profile
# ---------------------------------------------------------------------------
def _geometry(sheet: Sheet):
    data = services.read_drawing_bytes(sheet)
    try:
        geometry, _raster = extract(data, sheet.page_number, services.detection_config())
    except Exception as exc:  # report, never leave partial state
        raise services.GridError(f"The sheet's line work could not be read ({type(exc).__name__}).")
    return geometry


def _original_axes(sheet: Sheet, confirmed_only: bool = False):
    qs = GridAxis.objects.filter(sheet=sheet).exclude(source=GridAxis.Source.GENERATED).exclude(
        verification=GridAxis.Verification.REJECTED
    ).exclude(system__status=GridSystem.Status.REJECTED)
    if confirmed_only:
        qs = qs.filter(verification=GridAxis.Verification.CONFIRMED)
    return list(qs)


def _axes_pt(geometry, axes: list[GridAxis]):
    f = geometry.frame
    return [f.denormalise(a.x0, a.y0) + f.denormalise(a.x1, a.y1) for a in axes]


def build_profile(sheet: Sheet, geometry=None, regions=None) -> SheetPlanProfile:
    geometry = geometry or _geometry(sheet)
    frame = geometry.frame
    axes_pt = _axes_pt(geometry, _original_axes(sheet))
    if regions is None:
        regions = plan_regions(geometry, axes_pt)
    segments = {s.id: s for s in usable_segments(geometry, axes_pt)}
    payload = []
    for region in regions:
        row = region.to_dict(frame.width, frame.height)
        x0, y0, x1, y1 = region.box
        row["box"] = frame.normalise_box((x0, y0, x1, y1))
        row["orientation_deg"] = dominant_orientation([segments[i] for i in region.segment_ids if i in segments])
        payload.append(row)
    orientation = dominant_orientation(list(segments.values()))
    notes = list(geometry.notes)
    if not regions:
        notes.append(
            "Linework was read, but no plan region could be isolated. Select an extent around one floor plan."
            if geometry.segments else "No vector or raster linework could be read on this sheet."
        )
    profile, _ = SheetPlanProfile.objects.update_or_create(
        sheet=sheet,
        defaults={"mode": geometry.mode, "orientation_deg": orientation, "regions": payload, "notes": notes},
    )
    return profile


def profile_payload(profile: SheetPlanProfile | None) -> dict | None:
    if profile is None:
        return None
    return {
        "mode": profile.mode,
        "orientation_deg": profile.orientation_deg,
        "regions": profile.regions,
        "notes": profile.notes,
        "extracted_at": profile.extracted_at.isoformat(),
    }


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------
def _area(box) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _intersection(a, b) -> list[float]:
    return [max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])]


def _iou(a, b) -> float:
    inter = _area(_intersection(a, b))
    union = _area(a) + _area(b) - inter
    return inter / union if union > 0 else 0.0


def _metrics(systems: list[GridSystem], axes_by_system: dict, region: list[float]) -> tuple[str, dict, list[str]]:
    live = [a for s in systems for a in axes_by_system.get(s.id, []) if a.verification != GridAxis.Verification.REJECTED]
    if not live:
        return GridCoverage.Classification.NONE, {"axes": 0, "usable_axes": 0}, ["No original grid axes in this region."]
    labelled = [a for a in live if a.normalised_label or a.original_label]
    usable = [
        a
        for a in labelled
        if not a.ambiguous
        and (
            a.verification == GridAxis.Verification.CONFIRMED
            or a.detection_status in (GridAxis.DetectionStatus.ACCEPTED, GridAxis.DetectionStatus.MANUAL)
        )
    ]
    uncertain = [
        a
        for a in live
        if a.verification != GridAxis.Verification.CONFIRMED
        and (a.detection_status == GridAxis.DetectionStatus.UNCERTAIN or a.ambiguous or not (a.normalised_label or a.original_label))
    ]
    best_families: list[int] = []
    angles: list[float] = []
    intersections = expected = 0
    extent = None
    for system in systems:
        axes = [a for a in axes_by_system.get(system.id, []) if a.verification != GridAxis.Verification.REJECTED]
        fam: dict[int, list[GridAxis]] = {}
        for a in axes:
            fam.setdefault(a.family, []).append(a)
        usable_counts = sorted((sum(1 for a in rows if a in usable) for rows in fam.values()), reverse=True)
        if sum(c >= 2 for c in usable_counts) > sum(c >= 2 for c in best_families):
            best_families = usable_counts
        angles.extend(system.family_angles or [])
        sizes = sorted((len(rows) for rows in fam.values()), reverse=True)
        if len(sizes) >= 2:
            expected += sizes[0] * sizes[1]
            intersections += system.intersections.count()
            points = list(system.intersections.values_list("x", "y"))
            if points:
                box = [min(p[0] for p in points), min(p[1] for p in points), max(p[0] for p in points), max(p[1] for p in points)]
                extent = box if extent is None else [min(extent[0], box[0]), min(extent[1], box[1]), max(extent[2], box[2]), max(extent[3], box[3])]
        else:
            xs = [v for a in axes for v in (a.x0, a.x1)]
            ys = [v for a in axes for v in (a.y0, a.y1)]
            if xs:
                box = [min(xs), min(ys), max(xs), max(ys)]
                extent = box if extent is None else [min(extent[0], box[0]), min(extent[1], box[1]), max(extent[2], box[2]), max(extent[3], box[3])]
    orientations = sum(1 for c in best_families if c >= 2)
    region_area = _area(region) or 1.0
    spatial = min(1.0, _area(_intersection(extent, region)) / region_area) if extent else 0.0
    label_share = len(labelled) / len(live)
    intersection_share = intersections / expected if expected else 0.0
    uncertainty = len(uncertain) / len(live)
    metrics = {
        "axes": len(live),
        "usable_axes": len(usable),
        "orientations": orientations,
        "family_angles": sorted({round(a, 1) for a in angles}),
        "label_availability": round(label_share, 3),
        "spatial_coverage": round(spatial, 3),
        "intersection_coverage": round(intersection_share, 3),
        "intersections": intersections,
        "expected_intersections": expected,
        "uncertainty": round(uncertainty, 3),
        "uncertain_axes": len(uncertain),
    }
    reasons: list[str] = []
    if len(usable) < 2:
        reasons.append(f"Only {len(usable)} usable labelled axis{'es' if len(usable) != 1 else ''}.")
    if orientations == 0:
        reasons.append("No direction has two usable axes.")
    if label_share < 0.5:
        reasons.append(f"Only {label_share:.0%} of axes are labelled.")
    if reasons:
        return GridCoverage.Classification.UNUSABLE, metrics, reasons
    gaps = []
    if orientations < 2:
        gaps.append("usable axes run in one direction only")
    if label_share < 0.9:
        gaps.append(f"{label_share:.0%} of axes labelled")
    if spatial < 0.8:
        gaps.append(f"grid spans {spatial:.0%} of the plan")
    if intersection_share < 0.9:
        gaps.append(f"{intersection_share:.0%} of expected intersections found")
    if uncertainty > 0.25:
        gaps.append(f"{uncertainty:.0%} of axes uncertain")
    if gaps:
        return GridCoverage.Classification.PARTIAL, metrics, ["Partial: " + "; ".join(gaps) + "."]
    return GridCoverage.Classification.COMPLETE, metrics, ["Two labelled directions cover the plan with their intersections."]


@transaction.atomic
def assess(sheet: Sheet, refresh_profile: bool = False) -> list[GridCoverage]:
    profile = SheetPlanProfile.objects.filter(sheet=sheet).first()
    if profile is None or refresh_profile:
        profile = build_profile(sheet)
    regions = [list(r["box"]) for r in profile.regions]
    systems = list(
        GridSystem.objects.filter(sheet=sheet)
        .exclude(source=GridSystem.Source.GENERATED)
        .exclude(status=GridSystem.Status.REJECTED)
    )
    axes_by_system: dict = {}
    for axis in GridAxis.objects.filter(system__in=systems):
        axes_by_system.setdefault(axis.system_id, []).append(axis)
    systems = [s for s in systems if any(a.verification != GridAxis.Verification.REJECTED for a in axes_by_system.get(s.id, []))]
    members: list[list[GridSystem]] = [[] for _ in regions]
    for system in systems:
        box = system.region if len(system.region or []) == 4 else None
        if box is None:
            continue
        overlaps = [(_area(_intersection(box, r)) / (_area(box) or 1.0), i) for i, r in enumerate(regions)]
        best = max(overlaps, default=(0.0, -1))
        if best[0] >= 0.1:
            members[best[1]].append(system)
        else:
            regions.append(list(box))
            members.append([system])
    if not regions:
        regions = [[0.08, 0.08, 0.92, 0.92]]
        members = [[]]

    previous = list(GridCoverage.objects.filter(sheet=sheet))
    GridCoverage.objects.filter(sheet=sheet).delete()
    rows = []
    for index, (region, group) in enumerate(zip(regions, members)):
        classification, metrics, reasons = _metrics(group, axes_by_system, region)
        match = max(previous, key=lambda p: _iou(p.region, region), default=None)
        override = override_reason = ""
        if match is not None and match.override and _iou(match.region, region) >= 0.5:
            override, override_reason = match.override, match.override_reason
        rows.append(
            GridCoverage.objects.create(
                sheet=sheet,
                region_index=index,
                region=[round(v, 6) for v in region],
                system_ids=[str(s.id) for s in group],
                classification=classification,
                metrics=metrics,
                reasons=reasons,
                override=override,
                override_reason=override_reason,
            )
        )
    return rows


RECOMMEND = {
    "complete": "Use the original grid. A reference grid is not needed.",
    "partial": "Generate a reference grid to cover what the original grid does not; original axes stay preferred where they exist.",
    "unusable": "Generate a reference grid. The original grid cannot locate items reliably.",
    "none": "Generate a reference grid. This region has no original grid.",
}


def coverage_payload(row: GridCoverage) -> dict:
    return {
        "id": str(row.id),
        "region_index": row.region_index,
        "region": row.region,
        "system_ids": row.system_ids,
        "classification": row.classification,
        "override": row.override or None,
        "override_reason": row.override_reason,
        "effective": row.effective,
        "label": GridCoverage.Classification(row.effective).label,
        "metrics": row.metrics,
        "reasons": row.reasons,
        "recommendation": RECOMMEND[row.effective],
        "assessed_at": row.assessed_at.isoformat(),
    }


def sheet_coverage(sheet: Sheet, refresh_profile: bool = False) -> dict:
    rows = assess(sheet, refresh_profile=refresh_profile)
    return {
        "sheet_id": str(sheet.id),
        "profile": profile_payload(SheetPlanProfile.objects.filter(sheet=sheet).first()),
        "regions": [coverage_payload(r) for r in rows],
    }


@transaction.atomic
def override_coverage(row: GridCoverage, override: str | None, reason: str = "") -> GridCoverage:
    value = (override or "").strip()
    if value and value not in GridCoverage.Classification.values:
        raise services.GridError("Classification must be complete, partial, unusable or none.")
    reason = (reason or "").strip()
    if value and value != row.classification and not reason:
        raise services.GridError("Give a reason when overriding the grid coverage classification.")
    row.override = "" if value == row.classification else value
    row.override_reason = reason[:300] if row.override else ""
    row.save(update_fields=["override", "override_reason", "assessed_at"])
    label = GridCoverage.Classification(row.effective).label.lower()
    references.grid_changed(row.sheet, f"Region {row.region_index + 1} classified as {label}")
    return row


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------
def _overlapping_generated(sheet: Sheet, box: list[float]) -> list[GridSystem]:
    out = []
    for system in GridSystem.objects.filter(sheet=sheet, source=GridSystem.Source.GENERATED):
        region = system.region if len(system.region or []) == 4 else None
        if region is None or _iou(region, box) >= 0.3 or _area(_intersection(region, box)) >= 0.5 * min(_area(region), _area(box)):
            out.append(system)
    return out


@transaction.atomic
def generate(sheet: Sheet, raw_settings: dict | None = None) -> list[GridSystem]:
    try:
        settings = ReferenceSettings.from_dict(raw_settings)
    except (ValueError, TypeError) as exc:
        raise services.GridError(str(exc))
    geometry = _geometry(sheet)
    frame = geometry.frame
    confirmed = _original_axes(sheet, confirmed_only=True)
    existing = [
        ExistingAxis(str(a.id), a.display_label, *frame.denormalise(a.x0, a.y0), *frame.denormalise(a.x1, a.y1))
        for a in confirmed
    ]
    regions = plan_regions(geometry, _axes_pt(geometry, _original_axes(sheet)))
    try:
        grids = _generate(geometry, settings, existing, regions)
    except ValueError as exc:
        raise services.GridError(str(exc))
    build_profile(sheet, geometry, regions)

    changes: list[dict] = []
    created: list[GridSystem] = []
    for grid in grids:
        box = frame.normalise_box(grid.region_box)
        old_systems = _overlapping_generated(sheet, box)
        for old in old_systems:
            if old.axes.filter(locked=True).exists():
                raise services.GridConflict(
                    f"{old.name} has locked axes. Unlock them, or delete that reference grid, before regenerating."
                )
        for old in old_systems:
            for axis in old.axes.all():
                changes.append({"kind": "axis", "id": str(axis.id), "before": services.axis_snapshot(axis), "after": None})
            changes.append({"kind": "system", "id": str(old.id), "before": services.system_snapshot(old), "after": None})
            old.delete()
        order = GridSystem.objects.filter(sheet=sheet).count() + 1
        count = GridSystem.objects.filter(sheet=sheet, source=GridSystem.Source.GENERATED).count() + 1
        system = GridSystem.objects.create(
            sheet=sheet,
            name=f"Reference grid {count}" if len(grids) == 1 else f"Reference grid {count} (region {grid.region_index + 1})",
            region=box,
            family_angles=[grid.orientation % 180.0, (grid.orientation + 90.0) % 180.0],
            status=GridSystem.Status.PROPOSED,
            source=GridSystem.Source.GENERATED,
            settings=settings.to_dict() | {"region_index": grid.region_index},
            generation_report=grid.report,
            sort_order=order,
        )
        for axis in grid.axes:
            nx0, ny0 = frame.normalise(*axis.start)
            nx1, ny1 = frame.normalise(*axis.end)
            reasons = [BASIS_TEXT.get(axis.basis, axis.basis)]
            if axis.evidence.get("coverage") is not None:
                reasons.append(f"Line work covers {axis.evidence['coverage']:.0%} of the plan along this line.")
            if axis.basis == "existing_axis":
                reasons.append(f"Mirrors original axis {axis.existing_label}.")
            if axis.basis == "uniform":
                reasons.append("Placed by spacing only. Not evidence of any physical dimension.")
            GridAxis.objects.create(
                system=system,
                sheet=sheet,
                original_label=axis.label,
                normalised_label=normalise_label(axis.label),
                label_source="original_grid" if axis.basis == "existing_axis" else "generated",
                angle_deg=services._angle_pt(services.SheetFrame.of(sheet), nx0, ny0, nx1, ny1),
                x0=nx0,
                y0=ny0,
                x1=nx1,
                y1=ny1,
                region=[min(nx0, nx1), min(ny0, ny1), max(nx0, nx1), max(ny0, ny1)],
                supporting_geometry={"basis": axis.basis, **axis.evidence},
                detection_method=GridAxis.Method.GENERATED,
                detection_status=GridAxis.DetectionStatus.MANUAL,
                confidence=None,
                reasons=reasons,
                source=GridAxis.Source.GENERATED,
                basis=axis.basis,
                derived_from_id=axis.existing_id,
            )
        services.recompute_system(system)
        system.refresh_from_db()
        created.append(system)

    # Creation snapshots are taken after the layout pass assigned families and order.
    for system in created:
        changes.append({"kind": "system", "id": str(system.id), "before": None, "after": services.system_snapshot(system)})
        for axis in system.axes.all():
            changes.append({"kind": "axis", "id": str(axis.id), "before": None, "after": services.axis_snapshot(axis)})
    services._record(sheet, "generate reference grid", changes)
    total = sum(s.axes.count() for s in created)
    references.grid_changed(sheet, f"Generated {len(created)} reference grid{'s' if len(created) != 1 else ''} ({total} REF axes)")
    return created


@transaction.atomic
def delete_generated(system: GridSystem) -> None:
    if not system.is_generated:
        raise services.GridError("Only generated reference grids can be deleted. Reject an original grid instead.")
    if system.axes.filter(locked=True).exists():
        raise services.GridConflict("This reference grid has locked axes. Unlock them before deleting it.")
    sheet = system.sheet
    changes = [{"kind": "axis", "id": str(a.id), "before": services.axis_snapshot(a), "after": None} for a in system.axes.all()]
    changes.append({"kind": "system", "id": str(system.id), "before": services.system_snapshot(system), "after": None})
    name = system.name
    system.delete()
    services._record(sheet, "delete reference grid", changes)
    references.grid_changed(sheet, f"Deleted {name}")


def settings_defaults() -> dict:
    return ReferenceSettings().to_dict()
