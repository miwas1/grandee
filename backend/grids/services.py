"""Grid persistence, editing, undo/redo and derived geometry.

Rules enforced here (not in the browser):

* Re-running detection never overwrites the surveyor's work: confirmed,
  locked, user-modified and manual axes are preserved, and new detections that
  coincide with them are skipped. Axes the surveyor rejected stay recorded as
  rejected, and matching detections are suppressed instead of re-proposed.
* Detection never invents axes: only lines found on the drawing are stored.
* Locked axes refuse edits (HTTP 409) until unlocked.
* Intersections and bays are recomputed on the server after every change.
* Every edit writes a :class:`GridRevision` so it can be undone and redone.
* Every change also numbers a :class:`GridVersion` and recomputes the sheet's
  entity references (see :mod:`grids.references`), flagging changed ones.
* Generated reference grids (``source = generated``) are never touched by
  detection, never host hand-drawn original axes, and always keep a ``REF-``
  label. A generated axis that mirrors a confirmed original axis follows that
  axis and cannot be edited on its own.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction

from core.models import Sheet

from . import references
from .detection.config import GridDetectionConfig
from .detection.labels import normalise_label
from .detection.pipeline import DetectionResult, detect_grids
from .detection.primitives import angle_difference
from .detection.systems import AxisGeom, intersect, layout
from .models import (
    GridAxis,
    GridBay,
    GridDetectionRun,
    GridIntersection,
    GridLabel,
    GridRevision,
    GridSystem,
)

ENGINE_VERSION = "grid-1.0"
MAX_LABEL = 40


class GridError(Exception):
    status = 400


class GridConflict(GridError):
    status = 409


# ---------------------------------------------------------------------------
# Geometry helpers (normalised <-> points for this sheet)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SheetFrame:
    width: float
    height: float

    @classmethod
    def of(cls, sheet: Sheet) -> "SheetFrame":
        return cls(max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0))

    @property
    def diagonal(self) -> float:
        return math.hypot(self.width, self.height)

    def to_pt(self, x: float, y: float) -> tuple[float, float]:
        return (x * self.width, y * self.height)

    def to_norm(self, x: float, y: float) -> tuple[float, float]:
        return (round(x / self.width, 6), round(y / self.height, 6))


def _angle_pt(frame: SheetFrame, x0, y0, x1, y1) -> float:
    a = frame.to_pt(x0, y0)
    b = frame.to_pt(x1, y1)
    return round(math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0, 3)


def _check_point(value, name: str) -> tuple[float, float]:
    try:
        x, y = float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError):
        raise GridError(f"{name} must be a point [x, y].")
    if not (math.isfinite(x) and math.isfinite(y)) or not (0 <= x <= 1 and 0 <= y <= 1):
        raise GridError(f"{name} must lie on the page (normalised 0 to 1).")
    return (x, y)


def _check_length(frame: SheetFrame, start, end) -> None:
    a, b = frame.to_pt(*start), frame.to_pt(*end)
    if math.hypot(b[0] - a[0], b[1] - a[1]) < 0.01 * frame.diagonal:
        raise GridError("An axis must be longer than 1% of the sheet diagonal.")


# ---------------------------------------------------------------------------
# Snapshots and history
# ---------------------------------------------------------------------------
AXIS_FIELDS = (
    "original_label",
    "normalised_label",
    "label_source",
    "angle_deg",
    "family",
    "x0",
    "y0",
    "x1",
    "y1",
    "region",
    "supporting_geometry",
    "detection_method",
    "detection_status",
    "confidence",
    "score_components",
    "reasons",
    "verification",
    "source",
    "user_modified",
    "locked",
    "ambiguous",
    "basis",
    "sort_order",
)
SYSTEM_FIELDS = (
    "name",
    "region",
    "family_angles",
    "status",
    "source",
    "user_modified",
    "settings",
    "generation_report",
    "sort_order",
)


def axis_snapshot(axis: GridAxis) -> dict:
    data = {field: getattr(axis, field) for field in AXIS_FIELDS}
    data.update(
        id=str(axis.id),
        system_id=str(axis.system_id),
        sheet_id=str(axis.sheet_id),
        derived_from_id=str(axis.derived_from_id) if axis.derived_from_id else None,
        label_ids=[str(v) for v in GridLabel.objects.filter(axis=axis).values_list("id", flat=True)],
    )
    return data


def system_snapshot(system: GridSystem) -> dict:
    data = {field: getattr(system, field) for field in SYSTEM_FIELDS}
    data.update(id=str(system.id), sheet_id=str(system.sheet_id), run_id=str(system.run_id) if system.run_id else None)
    return data


def _restore(kind: str, object_id: str, snapshot: dict | None) -> None:
    model = GridAxis if kind == "axis" else GridSystem
    if snapshot is None:
        model.objects.filter(id=object_id).delete()
        return
    if kind == "axis":
        defaults = {field: snapshot[field] for field in AXIS_FIELDS if field in snapshot}
        defaults.update(system_id=snapshot["system_id"], sheet_id=snapshot["sheet_id"])
        derived = snapshot.get("derived_from_id")
        defaults["derived_from_id"] = derived if derived and GridAxis.objects.filter(id=derived).exists() else None
        if not GridSystem.objects.filter(id=snapshot["system_id"]).exists():
            raise GridConflict("The grid system for this change no longer exists.")
        GridAxis.objects.update_or_create(id=object_id, defaults=defaults)
        if snapshot.get("label_ids"):
            GridLabel.objects.filter(id__in=snapshot["label_ids"]).update(axis_id=object_id)
    else:
        defaults = {field: snapshot[field] for field in SYSTEM_FIELDS if field in snapshot}
        defaults.update(sheet_id=snapshot["sheet_id"])
        if snapshot.get("run_id") and GridDetectionRun.objects.filter(id=snapshot["run_id"]).exists():
            defaults["run_id"] = snapshot["run_id"]
        GridSystem.objects.update_or_create(id=object_id, defaults=defaults)


def _record(sheet: Sheet, action: str, changes: list[dict]) -> GridRevision | None:
    changes = [c for c in changes if c["before"] != c["after"]]
    if not changes:
        return None
    sheet.grid_revisions.filter(undone=True).delete()
    return GridRevision.objects.create(sheet=sheet, action=action, changes=changes)


def _systems_in(changes: list[dict]) -> set[str]:
    ids = set()
    for change in changes:
        for state in (change["before"], change["after"]):
            if state:
                ids.add(state["system_id"] if change["kind"] == "axis" else state["id"])
    return ids


@transaction.atomic
def undo(sheet: Sheet) -> GridRevision:
    revision = sheet.grid_revisions.filter(undone=False).order_by("-id").first()
    if revision is None:
        raise GridConflict("Nothing to undo.")
    # Systems first on the way back in (axes need them), then original axes
    # before any reference axes that mirror them. Derived axes must never lose
    # their derived_from link because the original was restored afterwards.
    def undo_order(change: dict) -> tuple[int, int]:
        if change["kind"] == "system":
            return (0, 0)
        before = change.get("before") or {}
        return (1, 1 if before.get("derived_from_id") else 0)

    for change in sorted(revision.changes, key=undo_order):
        _restore(change["kind"], change["id"], change["before"])
    revision.undone = True
    revision.save(update_fields=["undone"])
    _recompute_ids(_systems_in(revision.changes))
    references.grid_changed(sheet, f"Undo: {revision.action}")
    return revision


@transaction.atomic
def redo(sheet: Sheet) -> GridRevision:
    revision = sheet.grid_revisions.filter(undone=True).order_by("id").first()
    if revision is None:
        raise GridConflict("Nothing to redo.")
    for change in revision.changes:
        _restore(change["kind"], change["id"], change["after"])
    revision.undone = False
    revision.save(update_fields=["undone"])
    _recompute_ids(_systems_in(revision.changes))
    references.grid_changed(sheet, f"Redo: {revision.action}")
    return revision


def history_status(sheet: Sheet) -> dict:
    last = sheet.grid_revisions.filter(undone=False).order_by("-id").first()
    return {
        "undo_available": last is not None,
        "redo_available": sheet.grid_revisions.filter(undone=True).exists(),
        "last_action": last.action if last else None,
    }


# ---------------------------------------------------------------------------
# Derived geometry
# ---------------------------------------------------------------------------
def _recompute_ids(system_ids: set[str]) -> None:
    for system in GridSystem.objects.filter(id__in=system_ids):
        recompute_system(system)


def recompute_system(system: GridSystem) -> None:
    """Rebuild intersections and bays from the system's live axes."""
    sheet = system.sheet
    frame = SheetFrame.of(sheet)
    axes = list(system.axes.exclude(verification=GridAxis.Verification.REJECTED))
    geoms = [
        AxisGeom(str(a.id), *frame.to_pt(a.x0, a.y0), *frame.to_pt(a.x1, a.y1), a.normalised_label or a.original_label)
        for a in axes
    ]
    tolerance = _tolerance(frame)
    info = layout(geoms, tolerance)
    by_id = {str(a.id): a for a in axes}
    for family_index, keys in enumerate(info.families):
        for order, key in enumerate(keys):
            axis = by_id[key]
            if axis.family != family_index or axis.sort_order != order:
                GridAxis.objects.filter(id=axis.id).update(family=family_index, sort_order=order)

    keep_points = set()
    for point in info.intersections:
        x, y = frame.to_norm(point.x, point.y)
        first, second = sorted((point.a, point.b))  # stable key whatever the family order
        obj, _ = GridIntersection.objects.update_or_create(
            axis_a_id=first, axis_b_id=second, defaults={"system": system, "x": x, "y": y, "label": point.label}
        )
        keep_points.add(obj.id)
    system.intersections.exclude(id__in=keep_points).delete()

    keep_bays = set()
    for bay in info.bays:
        polygon = [list(frame.to_norm(x, y)) for x, y in bay.polygon]
        obj, _ = GridBay.objects.update_or_create(
            a_start_id=bay.a_start,
            a_end_id=bay.a_end,
            b_start_id=bay.b_start,
            b_end_id=bay.b_end,
            defaults={"system": system, "polygon": polygon, "label": bay.label},
        )
        keep_bays.add(obj.id)
    system.bays.exclude(id__in=keep_bays).delete()

    all_axes = list(system.axes.all())
    if all_axes:
        xs = [v for a in all_axes for v in (a.x0, a.x1)]
        ys = [v for a in all_axes for v in (a.y0, a.y1)]
        system.region = [min(xs), min(ys), max(xs), max(ys)]
    system.family_angles = info.family_angles
    system.missing_corners = info.missing_corners
    system.duplicate_labels = info.duplicate_labels
    system.save(update_fields=["region", "family_angles", "missing_corners", "duplicate_labels", "updated_at"])


def _tolerance(frame: SheetFrame) -> float:
    config = detection_config()
    return config.intersection_tolerance * frame.diagonal


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------
def detection_config(overrides: dict | None = None) -> GridDetectionConfig:
    try:
        return GridDetectionConfig.from_overrides(getattr(settings, "GRANDEE_GRID_DETECTION", {}), overrides)
    except (ValueError, TypeError) as exc:
        raise GridError(str(exc))


def _same_line(frame: SheetFrame, a: tuple, b: tuple) -> bool:
    """Do two normalised segments describe the same physical line?"""
    pa0, pa1 = frame.to_pt(a[0], a[1]), frame.to_pt(a[2], a[3])
    pb0, pb1 = frame.to_pt(b[0], b[1]), frame.to_pt(b[2], b[3])
    angle_a = math.degrees(math.atan2(pa1[1] - pa0[1], pa1[0] - pa0[0])) % 180
    angle_b = math.degrees(math.atan2(pb1[1] - pb0[1], pb1[0] - pb0[0])) % 180
    if angle_difference(angle_a, angle_b) > 3:
        return False
    length = math.hypot(pa1[0] - pa0[0], pa1[1] - pa0[1]) or 1.0
    ux, uy = (pa1[0] - pa0[0]) / length, (pa1[1] - pa0[1]) / length
    mx, my = (pb0[0] + pb1[0]) / 2, (pb0[1] + pb1[1]) / 2
    if abs(-uy * (mx - pa0[0]) + ux * (my - pa0[1])) > 0.006 * frame.diagonal:
        return False
    t0 = ux * (pb0[0] - pa0[0]) + uy * (pb0[1] - pa0[1])
    t1 = ux * (pb1[0] - pa0[0]) + uy * (pb1[1] - pa0[1])
    overlap = min(max(t0, t1), length) - max(min(t0, t1), 0.0)
    other = math.hypot(pb1[0] - pb0[0], pb1[1] - pb0[1]) or 1.0
    return overlap >= 0.5 * min(length, other)


def read_drawing_bytes(sheet: Sheet) -> bytes:
    drawing = sheet.drawing
    try:
        with drawing.file.open("rb") as handle:
            return handle.read()
    except (OSError, ValueError) as exc:
        raise GridError(f"The stored drawing file could not be read: {exc}")


def run_detection(sheet: Sheet, overrides: dict | None = None, *, detector=None) -> GridDetectionRun:
    detector = detector or detect_grids
    config = detection_config(overrides)
    data = read_drawing_bytes(sheet)
    started = time.perf_counter()
    try:
        result: DetectionResult = detector(data, sheet.page_number, config)
    except Exception as exc:  # report, never leave partial state
        run = GridDetectionRun.objects.create(
            sheet=sheet,
            status=GridDetectionRun.Status.FAILED,
            engine_version=ENGINE_VERSION,
            config=config.to_dict(),
            error=f"{type(exc).__name__}: {exc}"[:2000],
            duration_s=round(time.perf_counter() - started, 3),
        )
        raise GridError(f"Grid detection failed on this sheet ({type(exc).__name__}). Run {run.id} records the error.")
    return _persist(sheet, result, config, time.perf_counter() - started)


@transaction.atomic
def _persist(sheet: Sheet, result: DetectionResult, config: GridDetectionConfig, duration: float) -> GridDetectionRun:
    frame = result.frame
    norm = frame.normalise
    sheet_frame = SheetFrame.of(sheet)

    run = GridDetectionRun.objects.create(
        sheet=sheet,
        mode=result.mode,
        engine_version=ENGINE_VERSION,
        config=config.to_dict(),
        diagnostics=result.diagnostics,
        duration_s=round(duration, 3),
    )

    # Generated reference grids are Grandee's own and never replaced by detection.
    existing = list(
        GridAxis.objects.filter(sheet=sheet).exclude(source=GridAxis.Source.GENERATED).select_related("system")
    )
    protected = [
        a
        for a in existing
        if a.verification != GridAxis.Verification.UNVERIFIED
        or a.locked
        or a.user_modified
        or a.source == GridAxis.Source.MANUAL
    ]
    replaceable = [a for a in existing if a not in protected]
    GridLabel.objects.filter(axis__in=replaceable).delete()
    GridAxis.objects.filter(id__in=[a.id for a in replaceable]).delete()
    # Unprotected detector systems that are now empty go away.
    for system in GridSystem.objects.filter(sheet=sheet).exclude(source=GridSystem.Source.GENERATED):
        if not system.axes.exists() and system.status == GridSystem.Status.PROPOSED:
            system.delete()
    GridLabel.objects.filter(sheet=sheet, axis__isnull=True).delete()

    created = preserved = suppressed = 0
    by_key = {axis.key: axis for axis in result.axes}
    touched: set = set()
    next_order = GridSystem.objects.filter(sheet=sheet).exclude(source=GridSystem.Source.GENERATED).count()
    for detected_system in result.systems:
        new_axes = []
        host = None
        for key in detected_system.axis_keys:
            axis = by_key[key]
            segment = (*norm(*axis.start), *norm(*axis.end))
            match = next(
                (p for p in protected if _same_line(sheet_frame, (p.x0, p.y0, p.x1, p.y1), segment)), None
            )
            if match is None:
                new_axes.append((axis, segment))
            elif match.verification == GridAxis.Verification.REJECTED:
                suppressed += 1
            else:
                preserved += 1
                if host is None and match.system.status != GridSystem.Status.REJECTED:
                    host = match.system
        if not new_axes:
            continue
        if host is None:
            next_order += 1
            x0, y0, x1, y1 = detected_system.region
            host = GridSystem.objects.create(
                sheet=sheet,
                run=run,
                name=f"Grid {next_order}",
                region=frame.normalise_box((x0, y0, x1, y1)),
                family_angles=detected_system.family_angles,
                source=GridSystem.Source.DETECTED,
                sort_order=next_order,
            )
        touched.add(host.id)
        for axis, segment in new_axes:
            created += 1
            label_boxes = [
                (lab["x"] - lab["size"], lab["y"] - lab["size"], lab["x"] + lab["size"], lab["y"] + lab["size"])
                for lab in axis.labels
            ]
            xs = [axis.start[0], axis.end[0]] + [v for box in label_boxes for v in (box[0], box[2])]
            ys = [axis.start[1], axis.end[1]] + [v for box in label_boxes for v in (box[1], box[3])]
            row = GridAxis.objects.create(
                system=host,
                sheet=sheet,
                original_label=axis.original_label[:MAX_LABEL],
                normalised_label=axis.normalised_label[:MAX_LABEL],
                label_source=axis.label_source,
                angle_deg=axis.angle,
                family=0,
                x0=segment[0],
                y0=segment[1],
                x1=segment[2],
                y1=segment[3],
                region=frame.normalise_box((min(xs), min(ys), max(xs), max(ys))),
                supporting_geometry=axis.supporting,
                detection_method=axis.detection_method,
                detection_status=axis.status,
                confidence=axis.score,
                score_components={"positive": axis.components, "negative": axis.penalties},
                reasons=axis.reasons,
                source=GridAxis.Source.DETECTED,
                ambiguous=axis.ambiguous,
            )
            for lab in axis.labels:
                lx, ly = norm(lab["x"], lab["y"])
                low_conf = lab["text_source"] == "ocr" and (lab["confidence"] or 0) < config.ocr_accept_confidence
                GridLabel.objects.create(
                    sheet=sheet,
                    axis=row,
                    run=run,
                    end=lab["end"],
                    original_text=(lab["original_text"] or "")[:60],
                    normalised_text=(lab["normalised_text"] or "")[:40],
                    x=lx,
                    y=ly,
                    size_pt=round(lab["size"], 3),
                    enclosure=lab["enclosure"],
                    text_source=lab["text_source"],
                    confidence=lab["confidence"],
                    unread=lab["unread"],
                    needs_review=lab["unread"] or not lab["valid"] or low_conf or axis.ambiguous,
                )
    for system in GridSystem.objects.filter(sheet=sheet):
        recompute_system(system)

    # Detection replaces proposals wholesale; it is not part of the undo stack.
    sheet.grid_revisions.all().delete()

    counts = result.diagnostics.get("counts", {})
    run.summary = {
        "created": created,
        "preserved": preserved,
        "suppressed": suppressed,
        "accepted": sum(1 for a in result.axes if a.status == "accepted"),
        "uncertain": sum(1 for a in result.axes if a.status == "uncertain"),
        "rejected_candidates": counts.get("rejected", 0),
        "systems": len(result.systems),
        "mode": result.mode,
        "ocr": result.diagnostics.get("ocr", {}),
        "notes": result.diagnostics.get("notes", []),
    }
    run.save(update_fields=["summary"])
    references.grid_changed(sheet, f"Grid detection: {created} axes proposed, {preserved} kept")
    return run


# ---------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------
def _guard(axis: GridAxis) -> None:
    if axis.locked:
        raise GridConflict(f"Axis {axis.display_label} is locked. Unlock it before editing.")


def _host_system(sheet: Sheet, start, end) -> GridSystem:
    """The system a new axis crosses, or a new manual system."""
    frame = SheetFrame.of(sheet)
    new = AxisGeom("new", *frame.to_pt(*start), *frame.to_pt(*end))
    tolerance = _tolerance(frame)
    candidates = GridSystem.objects.filter(sheet=sheet).exclude(status=GridSystem.Status.REJECTED).exclude(
        source=GridSystem.Source.GENERATED
    )
    for system in candidates:
        for axis in system.axes.exclude(verification=GridAxis.Verification.REJECTED):
            other = AxisGeom(str(axis.id), *frame.to_pt(axis.x0, axis.y0), *frame.to_pt(axis.x1, axis.y1))
            if angle_difference(other.angle, new.angle) >= 20 and intersect(new, other, tolerance):
                return system
    order = GridSystem.objects.filter(sheet=sheet).count() + 1
    name_number = GridSystem.objects.filter(sheet=sheet).exclude(source=GridSystem.Source.GENERATED).count() + 1
    return GridSystem.objects.create(
        sheet=sheet,
        name=f"Grid {name_number}",
        source=GridSystem.Source.MANUAL,
        status=GridSystem.Status.PROPOSED,
        user_modified=True,
        sort_order=order,
    )


@transaction.atomic
def create_axis(sheet: Sheet, start, end, label: str = "", system_id: str | None = None) -> GridAxis:
    start = _check_point(start, "start")
    end = _check_point(end, "end")
    frame = SheetFrame.of(sheet)
    _check_length(frame, start, end)
    label = (label or "").strip()[:MAX_LABEL]
    generated = False
    changes: list[dict] = []
    if system_id:
        system = GridSystem.objects.filter(id=system_id, sheet=sheet).first()
        if system is None:
            raise GridError("That grid system does not belong to this sheet.")
        created_system = False
        generated = system.is_generated
        if generated:
            label = generated_label(label)
    else:
        before_count = GridSystem.objects.filter(sheet=sheet).count()
        system = _host_system(sheet, start, end)
        created_system = GridSystem.objects.filter(sheet=sheet).count() > before_count
    if created_system:
        changes.append({"kind": "system", "id": str(system.id), "before": None, "after": system_snapshot(system)})
    axis = GridAxis.objects.create(
        system=system,
        sheet=sheet,
        original_label=label,
        normalised_label=normalise_label(label),
        label_source=("generated" if generated else "user") if label else "none",
        angle_deg=_angle_pt(frame, *start, *end),
        x0=start[0],
        y0=start[1],
        x1=end[0],
        y1=end[1],
        region=[min(start[0], end[0]), min(start[1], end[1]), max(start[0], end[0]), max(start[1], end[1])],
        detection_method=GridAxis.Method.GENERATED if generated else GridAxis.Method.MANUAL,
        detection_status=GridAxis.DetectionStatus.MANUAL,
        source=GridAxis.Source.GENERATED if generated else GridAxis.Source.MANUAL,
        basis=GridAxis.Basis.USER if generated else "",
        verification=GridAxis.Verification.UNVERIFIED if generated else GridAxis.Verification.CONFIRMED,
        user_modified=True,
        sort_order=system.axes.count(),
    )
    recompute_system(system)
    axis.refresh_from_db()
    changes.append({"kind": "axis", "id": str(axis.id), "before": None, "after": axis_snapshot(axis)})
    _record(sheet, "add axis", changes)
    references.grid_changed(sheet, f"Axis {axis.display_label} added to {system.name or 'grid'}")
    return axis


def generated_label(text: str) -> str:
    """Generated axes always carry a REF- label (``C`` becomes ``REF-C``)."""
    value = normalise_label(text or "")
    if not value:
        return ""
    if value.startswith("REF-"):
        return value[:MAX_LABEL]
    if value.startswith("REF"):
        value = value[3:]
    return f"REF-{value}"[:MAX_LABEL]


_UNSET = object()


@transaction.atomic
def update_axis(
    axis: GridAxis,
    *,
    label=_UNSET,
    start=_UNSET,
    end=_UNSET,
    rotate_deg=_UNSET,
    translate=_UNSET,
    verification=_UNSET,
    locked=_UNSET,
) -> GridAxis:
    axis = GridAxis.objects.select_for_update(of=("self",)).select_related("sheet", "system", "derived_from").get(id=axis.id)
    before = axis_snapshot(axis)
    edits_content = any(v is not _UNSET for v in (label, start, end, rotate_deg, translate, verification))
    if edits_content and axis.locked and locked is not False:
        _guard(axis)
    if axis.derived_from_id and any(v is not _UNSET for v in (label, start, end, rotate_deg, translate)):
        raise GridConflict(
            f"Reference axis {axis.display_label} mirrors original axis {axis.derived_from.display_label}. "
            "Edit the original axis; this one follows it."
        )
    if locked is not _UNSET:
        axis.locked = bool(locked)
    frame = SheetFrame.of(axis.sheet)
    geometry_changed = False

    if label is not _UNSET:
        text = (label or "").strip()[:MAX_LABEL]
        if axis.is_generated:
            text = generated_label(text)
            axis.original_label = text
        elif not axis.original_label:
            axis.original_label = text
        axis.normalised_label = normalise_label(text)
        axis.label_source = ("generated" if axis.is_generated else "user") if text else "none"
        axis.ambiguous = False
        axis.user_modified = True

    if start is not _UNSET or end is not _UNSET:
        new_start = _check_point(start, "start") if start is not _UNSET else (axis.x0, axis.y0)
        new_end = _check_point(end, "end") if end is not _UNSET else (axis.x1, axis.y1)
        _check_length(frame, new_start, new_end)
        axis.x0, axis.y0 = new_start
        axis.x1, axis.y1 = new_end
        geometry_changed = True

    if translate is not _UNSET:
        dx, dy = _check_delta(translate)
        points = [(axis.x0 + dx, axis.y0 + dy), (axis.x1 + dx, axis.y1 + dy)]
        if not all(0 <= v <= 1 for p in points for v in p):
            raise GridError("Moving the axis that far would take it off the page.")
        (axis.x0, axis.y0), (axis.x1, axis.y1) = points
        geometry_changed = True

    if rotate_deg is not _UNSET:
        try:
            degrees = float(rotate_deg)
        except (TypeError, ValueError):
            raise GridError("rotate_deg must be a number of degrees.")
        if not math.isfinite(degrees) or abs(degrees) > 360:
            raise GridError("rotate_deg must be between -360 and 360.")
        # Rotate in page points about the midpoint (normalised space is not square).
        a = frame.to_pt(axis.x0, axis.y0)
        b = frame.to_pt(axis.x1, axis.y1)
        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        rad = math.radians(degrees)
        cos, sin = math.cos(rad), math.sin(rad)

        def turn(p):
            dx, dy = p[0] - mx, p[1] - my
            return frame.to_norm(mx + cos * dx - sin * dy, my + sin * dx + cos * dy)

        na, nb = turn(a), turn(b)
        if not all(0 <= v <= 1 for v in (*na, *nb)):
            raise GridError("Rotating the axis that far would take it off the page.")
        (axis.x0, axis.y0), (axis.x1, axis.y1) = na, nb
        geometry_changed = True

    if geometry_changed:
        axis.angle_deg = _angle_pt(frame, axis.x0, axis.y0, axis.x1, axis.y1)
        axis.user_modified = True
        axis.region = [min(axis.x0, axis.x1), min(axis.y0, axis.y1), max(axis.x0, axis.x1), max(axis.y0, axis.y1)]

    if verification is not _UNSET:
        if verification not in GridAxis.Verification.values:
            raise GridError("verification must be unverified, confirmed or rejected.")
        axis.verification = verification
        if verification == GridAxis.Verification.CONFIRMED and locked is _UNSET:
            axis.locked = True  # confirmed axes are locked by default
        if verification == GridAxis.Verification.REJECTED:
            axis.locked = False

    axis.save()
    recompute_system(axis.system)
    axis.refresh_from_db()
    after = axis_snapshot(axis)
    action = _describe(before, after)
    changes = [{"kind": "axis", "id": str(axis.id), "before": before, "after": after}]
    changes += _sync_derived(axis)
    _record(axis.sheet, action, changes)
    if before != after:
        references.grid_changed(axis.sheet, _narrate(action, before, after))
    return axis


PAST_TENSE = {
    "move axis": "moved",
    "rotate axis": "rotated",
    "confirm axis": "confirmed",
    "reject axis": "rejected",
    "reopen axis": "reopened",
    "lock axis": "locked",
    "unlock axis": "unlocked",
}


def _narrate(action: str, before: dict, after: dict) -> str:
    old = before["normalised_label"] or before["original_label"] or "?"
    new = after["normalised_label"] or after["original_label"] or "?"
    if action == "rename axis":
        return f"Axis {old} renamed to {new}"
    return f"Axis {new} {PAST_TENSE.get(action, action)}"


def _sync_derived(original: GridAxis) -> list[dict]:
    """Make generated axes that mirror ``original`` follow its line and label."""
    changes = []
    frame = SheetFrame.of(original.sheet)
    a = frame.to_pt(original.x0, original.y0)
    b = frame.to_pt(original.x1, original.y1)
    length = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    for derived in GridAxis.objects.filter(derived_from=original).select_related("system"):
        before = axis_snapshot(derived)

        def project(nx, ny):
            px, py = frame.to_pt(nx, ny)
            t = (px - a[0]) * ux + (py - a[1]) * uy
            x, y = frame.to_norm(a[0] + t * ux, a[1] + t * uy)
            return (min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0))

        (derived.x0, derived.y0), (derived.x1, derived.y1) = project(derived.x0, derived.y0), project(derived.x1, derived.y1)
        derived.angle_deg = _angle_pt(frame, derived.x0, derived.y0, derived.x1, derived.y1)
        derived.original_label = derived.normalised_label = original.display_label if (original.normalised_label or original.original_label) else ""
        derived.ambiguous = original.verification == GridAxis.Verification.REJECTED
        derived.region = [min(derived.x0, derived.x1), min(derived.y0, derived.y1), max(derived.x0, derived.x1), max(derived.y0, derived.y1)]
        derived.save()
        recompute_system(derived.system)
        derived.refresh_from_db()
        changes.append({"kind": "axis", "id": str(derived.id), "before": before, "after": axis_snapshot(derived)})
    return changes


def _check_delta(value) -> tuple[float, float]:
    try:
        dx, dy = float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError):
        raise GridError("translate must be [dx, dy] in normalised units.")
    if not (math.isfinite(dx) and math.isfinite(dy)):
        raise GridError("translate must be finite.")
    return dx, dy


def _describe(before: dict, after: dict) -> str:
    if before["verification"] != after["verification"]:
        return {"confirmed": "confirm axis", "rejected": "reject axis", "unverified": "reopen axis"}[after["verification"]]
    if before["locked"] != after["locked"]:
        return "lock axis" if after["locked"] else "unlock axis"
    if before["normalised_label"] != after["normalised_label"]:
        return "rename axis"
    if before["angle_deg"] != after["angle_deg"]:
        return "rotate axis"
    return "move axis"


@transaction.atomic
def delete_axis(axis: GridAxis) -> None:
    _guard(axis)
    system = axis.system
    sheet = axis.sheet
    changes = [{"kind": "axis", "id": str(axis.id), "before": axis_snapshot(axis), "after": None}]
    label = axis.display_label
    for derived in GridAxis.objects.filter(derived_from=axis):
        derived_before = axis_snapshot(derived)
        derived.ambiguous = True
        derived.reasons = list(derived.reasons or []) + [f"Original axis {label} was deleted; this reference axis stays where it was."]
        derived.save(update_fields=["ambiguous", "reasons", "updated_at"])
        changes.append({"kind": "axis", "id": str(derived.id), "before": derived_before, "after": axis_snapshot(derived)})
    axis.delete()
    if not system.axes.exists():
        changes.append({"kind": "system", "id": str(system.id), "before": system_snapshot(system), "after": None})
        system.delete()
    else:
        recompute_system(system)
    _record(sheet, "delete axis", changes)
    references.grid_changed(sheet, f"Axis {label} deleted")


@transaction.atomic
def set_system_status(system: GridSystem, status: str) -> GridSystem:
    if status not in (GridSystem.Status.CONFIRMED, GridSystem.Status.REJECTED, GridSystem.Status.PROPOSED):
        raise GridError("Unknown grid system status.")
    axes = list(system.axes.all())
    if status == GridSystem.Status.REJECTED and any(a.locked for a in axes):
        raise GridConflict("This grid has locked axes. Unlock them before rejecting the detection.")
    changes = [{"kind": "system", "id": str(system.id), "before": system_snapshot(system), "after": None}]
    axis_changes = []
    for axis in axes:
        before = axis_snapshot(axis)
        if status == GridSystem.Status.CONFIRMED and axis.verification != GridAxis.Verification.REJECTED:
            axis.verification = GridAxis.Verification.CONFIRMED
            axis.locked = True
        elif status == GridSystem.Status.REJECTED:
            axis.verification = GridAxis.Verification.REJECTED
            axis.locked = False
        axis.save(update_fields=["verification", "locked", "updated_at"])
        axis_changes.append({"kind": "axis", "id": str(axis.id), "before": before, "after": axis_snapshot(axis)})
    system.status = status
    system.save(update_fields=["status", "updated_at"])
    recompute_system(system)
    changes[0]["after"] = system_snapshot(system)
    verb = {"confirmed": "confirm grid", "rejected": "reject grid", "proposed": "reopen grid"}[status]
    _record(system.sheet, verb, changes + axis_changes)
    past = {"confirmed": "confirmed", "rejected": "rejected", "proposed": "reopened"}[status]
    references.grid_changed(system.sheet, f"{system.name or 'Grid'} {past}")
    return system


@transaction.atomic
def rename_system(system: GridSystem, name: str) -> GridSystem:
    before = system_snapshot(system)
    system.name = (name or "").strip()[:100]
    system.user_modified = True
    system.save(update_fields=["name", "user_modified", "updated_at"])
    _record(system.sheet, "rename grid", [{"kind": "system", "id": str(system.id), "before": before, "after": system_snapshot(system)}])
    return system


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------
def label_payload(label: GridLabel) -> dict:
    return {
        "id": str(label.id),
        "axis_id": str(label.axis_id) if label.axis_id else None,
        "end": label.end,
        "original_text": label.original_text,
        "normalised_text": label.normalised_text,
        "x": label.x,
        "y": label.y,
        "size_pt": label.size_pt,
        "enclosure": label.enclosure,
        "text_source": label.text_source,
        "confidence": label.confidence,
        "unread": label.unread,
        "needs_review": label.needs_review,
    }


def axis_payload(axis: GridAxis, labels: list[GridLabel] | None = None) -> dict:
    if labels is None:
        labels = list(axis.labels.all())
    return {
        "id": str(axis.id),
        "system_id": str(axis.system_id),
        "sheet_id": str(axis.sheet_id),
        "label": axis.display_label if (axis.normalised_label or axis.original_label) else "",
        "original_label": axis.original_label,
        "normalised_label": axis.normalised_label,
        "label_source": axis.label_source,
        "angle_deg": axis.angle_deg,
        "family": axis.family,
        "start": [axis.x0, axis.y0],
        "end": [axis.x1, axis.y1],
        "region": axis.region,
        "supporting_geometry": axis.supporting_geometry,
        "detection_method": axis.detection_method,
        "detection_status": axis.detection_status,
        "confidence": axis.confidence,
        "score_components": axis.score_components,
        "reasons": axis.reasons,
        "verification": axis.verification,
        "source": axis.source,
        "user_modified": axis.user_modified,
        "locked": axis.locked,
        "ambiguous": axis.ambiguous,
        "basis": axis.basis,
        "derived_from": str(axis.derived_from_id) if axis.derived_from_id else None,
        "sort_order": axis.sort_order,
        "labels": [label_payload(label) for label in labels],
    }


def system_payload(system: GridSystem) -> dict:
    axes = list(system.axes.all())
    labels_by_axis: dict = {}
    for label in GridLabel.objects.filter(axis__in=axes):
        labels_by_axis.setdefault(label.axis_id, []).append(label)
    live = [a for a in axes if a.verification != GridAxis.Verification.REJECTED]
    return {
        "id": str(system.id),
        "sheet_id": str(system.sheet_id),
        "run_id": str(system.run_id) if system.run_id else None,
        "name": system.name,
        "region": system.region,
        "family_angles": system.family_angles,
        "status": system.status,
        "source": system.source,
        "user_modified": system.user_modified,
        "missing_corners": system.missing_corners,
        "duplicate_labels": system.duplicate_labels,
        "settings": system.settings,
        "generation_report": system.generation_report,
        "counts": {
            "axes": len(live),
            "confirmed": sum(1 for a in live if a.verification == GridAxis.Verification.CONFIRMED),
            "uncertain": sum(1 for a in live if a.detection_status == GridAxis.DetectionStatus.UNCERTAIN and a.verification == GridAxis.Verification.UNVERIFIED),
            "rejected": len(axes) - len(live),
            "intersections": system.intersections.count(),
            "bays": system.bays.count(),
        },
        "axes": [axis_payload(a, labels_by_axis.get(a.id, [])) for a in axes],
        "intersections": [
            {"id": str(p.id), "axis_a": str(p.axis_a_id), "axis_b": str(p.axis_b_id), "x": p.x, "y": p.y, "label": p.label}
            for p in system.intersections.all()
        ],
        "bays": [
            {
                "id": str(b.id),
                "a_start": str(b.a_start_id),
                "a_end": str(b.a_end_id),
                "b_start": str(b.b_start_id),
                "b_end": str(b.b_end_id),
                "polygon": b.polygon,
                "label": b.label,
            }
            for b in system.bays.all()
        ],
    }


def run_payload(run: GridDetectionRun | None) -> dict | None:
    if run is None:
        return None
    return {
        "id": str(run.id),
        "status": run.status,
        "mode": run.mode,
        "engine_version": run.engine_version,
        "summary": run.summary,
        "error": run.error,
        "duration_s": run.duration_s,
        "created_at": run.created_at.isoformat(),
    }


def sheet_payload(sheet: Sheet) -> dict:
    systems = list(GridSystem.objects.filter(sheet=sheet).order_by("sort_order", "created_at"))
    return {
        "sheet_id": str(sheet.id),
        "systems": [system_payload(system) for system in systems],
        "latest_run": run_payload(sheet.grid_runs.order_by("-created_at").first()),
        "history": history_status(sheet),
        "version": references.current_version(sheet),
    }


def label_crop_png(label: GridLabel, margin: float = 2.2, dpi: int = 220) -> bytes:
    """Render a small PNG of the drawing around a label (unrotated page)."""
    import cv2

    from .detection.pdfium_guard import PDFIUM_LOCK

    sheet = label.sheet
    data = read_drawing_bytes(sheet)
    with PDFIUM_LOCK:  # pdfium is not thread-safe
        pixels = _render_label_area(data, sheet.page_number, label, margin, dpi)
    ok, encoded = cv2.imencode(".png", pixels)
    if not ok:
        raise GridError("The label crop could not be encoded.")
    return encoded.tobytes()


def _render_label_area(data: bytes, page_number: int, label: GridLabel, margin: float, dpi: int):
    import numpy as np
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(data)
    try:
        page = document[page_number - 1]
        page.set_rotation(0)
        left, bottom, right, top = page.get_cropbox()
        x0, y0 = min(left, right), min(bottom, top)
        width, height = abs(right - left), abs(top - bottom)
        half = max(label.size_pt, 4.0) * margin
        cx = x0 + label.x * width
        cy = y0 + label.y * height
        crop = (
            max(0.0, cx - half - x0),
            max(0.0, cy - half - y0),
            max(0.0, x0 + width - (cx + half)),
            max(0.0, y0 + height - (cy + half)),
        )
        bitmap = page.render(scale=dpi / 72.0, crop=crop, grayscale=True)
        return np.array(bitmap.to_numpy(), dtype=np.uint8)
    except Exception as exc:
        raise GridError(f"The label area could not be rendered ({type(exc).__name__}).")
    finally:
        document.close()
