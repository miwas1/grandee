"""Persistence, manual edits, review and versions for Stage 4C rooms.

Rooms are derived topology previews from confirmed wall centrelines. No room
operation writes to wall runs, wall faces, occurrences, typed links or bill
rows. Approved snapshots live in ``RoomPlanVersion`` and are preserved when
wall geometry changes rebuilds the proposals.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math

from django.db import transaction
from django.db.models import Max

from core.models import RoomPlanVersion, RoomTopologyRun, Sheet, WallRun
from core.services import measurements, room_topology

DETECTOR_VERSION = room_topology.DETECTOR_VERSION


class RoomProposalError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def rooms_enabled() -> bool:
    return measurements.wall_measurements_enabled()


def require_rooms() -> None:
    if not rooms_enabled():
        raise measurements.FeatureDisabled("GRANDEE_ENABLE_WALL_MEASUREMENTS")


def _canonical_region(region) -> list[float]:
    if not region or len(region) != 4:
        return [0.0, 0.0, 1.0, 1.0]
    try:
        x0, y0, x1, y1 = [float(v) for v in region]
    except (TypeError, ValueError):
        raise RoomProposalError("Region must be four normalised numbers [x0, y0, x1, y1].")
    for value in (x0, y0, x1, y1):
        if not math.isfinite(value) or value < 0.0 or value > 1.0:
            raise RoomProposalError("Region coordinates must be normalised 0..1.")
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    if x1 - x0 < 0.002 or y1 - y0 < 0.002:
        raise RoomProposalError("The selected region is too small.")
    return [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]


def _region_key(region: list[float]) -> str:
    return ",".join(f"{value:.4f}" for value in region)


def _settings_key(settings: dict) -> str:
    canonical = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16]


def _current_walls(sheet: Sheet, region: list[float]):
    walls = room_topology._selected_wall_runs(sheet, region)
    return walls, room_topology.wall_geometry_fingerprint(walls, sheet)


def _version_payload(version: RoomPlanVersion) -> dict:
    return {
        "id": str(version.id),
        "sheet_id": str(version.sheet_id),
        "sheet_revision": version.sheet_revision,
        "floor": version.floor,
        "version_number": version.version_number,
        "wall_geometry_fingerprint": version.wall_geometry_fingerprint,
        "rooms": version.rooms or [],
        "room_count": len(version.rooms or []),
        "approved_by": version.approved_by,
        "note": version.note,
        "created_at": version.created_at.isoformat() if version.created_at else None,
    }


def _approved_versions(sheet: Sheet) -> list[dict]:
    return [
        _version_payload(version)
        for version in RoomPlanVersion.objects.filter(sheet=sheet).order_by("-version_number", "-created_at")
    ]


def run_payload(run: RoomTopologyRun, *, cached: bool = False) -> dict:
    require_rooms()
    sheet = run.sheet
    walls, current_fingerprint = _current_walls(sheet, run.region)
    rebuilt = False
    previous_fingerprint = run.wall_geometry_fingerprint
    if previous_fingerprint != current_fingerprint:
        result = room_topology.build_room_result(sheet, walls, run.settings, run.region)
        run.result = result
        run.wall_geometry_fingerprint = current_fingerprint
        run.history = []
        run.save(
            update_fields=["result", "wall_geometry_fingerprint", "history", "updated_at"]
        )
        rebuilt = True
    result = run.result or {}
    rebuilt = rebuilt or bool(result.pop("_rebuilt", False))
    public = room_topology._public_result(result)
    rooms = public.get("rooms") or []
    counts = dict(public.get("counts") or {})
    counts["rooms"] = len(rooms)
    counts["confirmed_rooms"] = sum(1 for room in rooms if room.get("review_status") == "confirmed")
    counts["pending_rooms"] = sum(1 for room in rooms if room.get("review_status") != "confirmed")
    return {
        "run_id": str(run.id),
        "sheet_id": str(sheet.id),
        "sheet_reference": sheet.full_label,
        "page_number": sheet.page_number,
        "sheet_revision": run.sheet_revision,
        "floor": run.floor,
        "drawing_sha256": run.drawing_sha256,
        "region": run.region,
        "settings": run.settings,
        "detector_version": run.detector_version,
        "cached": cached,
        "rebuilt": rebuilt,
        "wall_geometry_changed": rebuilt,
        "previous_wall_geometry_fingerprint": previous_fingerprint,
        "wall_geometry_fingerprint": current_fingerprint,
        "status": public.get("status", "no_rooms"),
        "warnings": public.get("warnings", []),
        "counts": counts,
        "rooms": rooms,
        "exterior_spaces": public.get("exterior_spaces", []),
        "repair_issues": public.get("repair_issues", []),
        "dangles": public.get("dangles", []),
        "cuts": public.get("cuts", []),
        "invalid_rings": public.get("invalid_rings", []),
        "temporary_closures": public.get("temporary_closures", []),
        "billable_closures": public.get("billable_closures", []),
        "snap_evidence": public.get("snap_evidence", []),
        "walls": public.get("walls", []),
        "openings": public.get("openings", []),
        "timings_ms": public.get("timings_ms", {}),
        "note": public.get("note", ""),
        "approved_versions": _approved_versions(sheet),
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
        "history_depth": len(run.history or []),
        "undo_available": bool(run.history),
    }


@transaction.atomic
def suggest_rooms(
    sheet: Sheet,
    *,
    region=None,
    settings: dict | None = None,
    refresh: bool = False,
) -> tuple[RoomTopologyRun, dict]:
    require_rooms()
    normalized_region = _canonical_region(region)
    cfg = room_topology.resolve_settings(settings)
    cfg_key = _settings_key(cfg)
    drawing_sha = sheet.drawing.sha256 or ""
    region_key = _region_key(normalized_region)
    walls, fingerprint = _current_walls(sheet, normalized_region)
    existing = RoomTopologyRun.objects.filter(
        sheet=sheet,
        drawing_sha256=drawing_sha,
        page_number=sheet.page_number,
        sheet_revision=sheet.revision,
        floor=sheet.floor,
        region_key=region_key,
        settings_key=cfg_key,
    ).first()
    if (
        existing is not None
        and not refresh
        and existing.wall_geometry_fingerprint == fingerprint
    ):
        return existing, run_payload(existing, cached=True)
    result = room_topology.build_room_result(sheet, walls, cfg, normalized_region)
    if existing is not None and existing.wall_geometry_fingerprint != fingerprint:
        result["_rebuilt"] = True
    if existing is None:
        run = RoomTopologyRun.objects.create(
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
            wall_geometry_fingerprint=fingerprint,
            result=result,
            history=[],
        )
    else:
        existing.result = result
        existing.wall_geometry_fingerprint = fingerprint
        existing.history = []
        existing.settings = cfg
        existing.detector_version = cfg["version"]
        existing.save(
            update_fields=[
                "result",
                "wall_geometry_fingerprint",
                "history",
                "settings",
                "detector_version",
                "updated_at",
            ]
        )
        run = existing
    return run, run_payload(run, cached=False)


def _room_index(run: RoomTopologyRun, room_id: str) -> int:
    rooms = (run.result or {}).get("rooms") or []
    for index, room in enumerate(rooms):
        if room.get("room_id") == room_id:
            return index
    raise RoomProposalError("Room proposal not found. Suggest rooms again.", status=404)


def _push_history(run: RoomTopologyRun, action: str, room_id: str | None) -> None:
    result = run.result or {}
    history = list(run.history or [])
    history.append(
        {
            "action": action,
            "room_id": room_id,
            "rooms": copy.deepcopy(result.get("rooms") or []),
            "exterior_spaces": copy.deepcopy(result.get("exterior_spaces") or []),
            "counts": copy.deepcopy(result.get("counts") or {}),
        }
    )
    run.history = history[-50:]


def _save_rooms(run: RoomTopologyRun, rooms: list[dict]) -> None:
    result = dict(run.result or {})
    result["rooms"] = rooms
    settings = room_topology.resolve_settings(run.settings)
    room_topology.re_enrich_rooms(result, run.sheet, settings)
    run.result = result
    run.save(update_fields=["result", "history", "updated_at"])


def _room_build_kwargs(room: dict) -> dict:
    return {
        "name_override": room.get("name") if room.get("name_status") == "manual" else None,
        "manual_edits": int(room.get("manual_edits", 0)),
        "review_status": room.get("review_status", "pending_review"),
    }


def correct_room(run: RoomTopologyRun, room_id: str, points) -> dict:
    require_rooms()
    index = _room_index(run, room_id)
    sheet = run.sheet
    settings = room_topology.resolve_settings(run.settings)
    polygon = room_topology.parse_room_boundary(points, sheet, settings)
    rooms = copy.deepcopy((run.result or {}).get("rooms") or [])
    existing = rooms[index]
    context = (run.result or {}).get("_context") or {}
    rebuilt = room_topology._build_room_payload(
        polygon,
        sheet,
        context.get("texts") or [],
        context.get("walls") or [],
        settings,
        room_id=room_id,
        name_override=existing.get("name") if existing.get("name_status") == "manual" else None,
        manual_edits=int(existing.get("manual_edits", 0)) + 1,
        review_status="pending_review",
    )
    rooms[index] = rebuilt
    _push_history(run, "correct_boundary", room_id)
    _save_rooms(run, rooms)
    return run_payload(run)


def rename_room(run: RoomTopologyRun, room_id: str, name: str) -> dict:
    require_rooms()
    index = _room_index(run, room_id)
    cleaned = (name or "").strip()[:120]
    if not cleaned:
        raise RoomProposalError("A room name cannot be empty.")
    rooms = copy.deepcopy((run.result or {}).get("rooms") or [])
    _push_history(run, "rename", room_id)
    rooms[index]["name"] = cleaned
    rooms[index]["name_status"] = "manual"
    rooms[index]["manual_edits"] = int(rooms[index].get("manual_edits", 0)) + 1
    _save_rooms(run, rooms)
    return run_payload(run)


def review_room(run: RoomTopologyRun, room_id: str, status: str, *, reviewed_by: str = "") -> dict:
    require_rooms()
    index = _room_index(run, room_id)
    if status not in ("confirmed", "pending_review"):
        raise RoomProposalError("Room review status must be 'confirmed' or 'pending_review'.")
    rooms = copy.deepcopy((run.result or {}).get("rooms") or [])
    _push_history(run, "review", room_id)
    rooms[index]["review_status"] = status
    rooms[index]["reviewed_by"] = (reviewed_by or "").strip()[:120]
    _save_rooms(run, rooms)
    return run_payload(run)


def split_room(run: RoomTopologyRun, room_id: str, params: dict | None = None) -> dict:
    require_rooms()
    params = params or {}
    index = _room_index(run, room_id)
    sheet = run.sheet
    settings = room_topology.resolve_settings(run.settings)
    rooms = copy.deepcopy((run.result or {}).get("rooms") or [])
    existing = rooms[index]
    polygon = room_topology._room_polygon_page(existing, sheet)
    if polygon is None:
        raise RoomProposalError("The room polygon is not available.")
    split_params = dict(params)
    if isinstance(split_params.get("line"), list) and len(split_params["line"]) == 2:
        try:
            split_params["line"] = [
                [
                    float(split_params["line"][0][0]) * max(sheet.width_pt, 1.0),
                    float(split_params["line"][0][1]) * max(sheet.height_pt, 1.0),
                ],
                [
                    float(split_params["line"][1][0]) * max(sheet.width_pt, 1.0),
                    float(split_params["line"][1][1]) * max(sheet.height_pt, 1.0),
                ],
            ]
        except (TypeError, ValueError, IndexError):
            raise RoomProposalError("Split line must be two normalised points.")
    try:
        first_polygon, second_polygon = room_topology.split_room_polygon(polygon, split_params)
    except room_topology.RoomTopologyError as exc:
        raise RoomProposalError(str(exc), status=exc.status)
    context = (run.result or {}).get("_context") or {}
    texts = context.get("texts") or []
    walls_context = context.get("walls") or []
    first = room_topology._build_room_payload(
        first_polygon,
        sheet,
        texts,
        walls_context,
        settings,
        room_id=room_id,
        name_override=existing.get("name") if existing.get("name_status") == "manual" else None,
        manual_edits=int(existing.get("manual_edits", 0)) + 1,
        review_status="pending_review",
    )
    second_id = "rm_" + hashlib.sha1(
        json.dumps(first["polygon"], separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:12]
    # Ensure the second room id is distinct from existing ids.
    existing_ids = {room.get("room_id") for room in rooms}
    if second_id in existing_ids or second_id == room_id:
        second_id = second_id + "_b"
    second = room_topology._build_room_payload(
        second_polygon,
        sheet,
        texts,
        walls_context,
        settings,
        room_id=second_id,
        name_override=None,
        manual_edits=int(existing.get("manual_edits", 0)) + 1,
        review_status="pending_review",
    )
    _push_history(run, "split", room_id)
    rooms[index : index + 1] = [first, second]
    _save_rooms(run, rooms)
    return run_payload(run)


def merge_rooms(run: RoomTopologyRun, room_id: str, other_room_id: str) -> dict:
    require_rooms()
    if not other_room_id or other_room_id == room_id:
        raise RoomProposalError("Merge needs a different room id.")
    index = _room_index(run, room_id)
    other_index = _room_index(run, other_room_id)
    sheet = run.sheet
    settings = room_topology.resolve_settings(run.settings)
    rooms = copy.deepcopy((run.result or {}).get("rooms") or [])
    first_room = rooms[index]
    second_room = rooms[other_index]
    first_polygon = room_topology._room_polygon_page(first_room, sheet)
    second_polygon = room_topology._room_polygon_page(second_room, sheet)
    try:
        merged = room_topology.merge_room_polygons(first_polygon, second_polygon)
    except room_topology.RoomTopologyError as exc:
        raise RoomProposalError(str(exc), status=exc.status)
    context = (run.result or {}).get("_context") or {}
    texts = context.get("texts") or []
    walls_context = context.get("walls") or []
    manual_name = None
    if first_room.get("name_status") == "manual":
        manual_name = first_room.get("name")
    elif second_room.get("name_status") == "manual":
        manual_name = second_room.get("name")
    merged_room = room_topology._build_room_payload(
        merged,
        sheet,
        texts,
        walls_context,
        settings,
        room_id=room_id,
        name_override=manual_name,
        manual_edits=int(first_room.get("manual_edits", 0))
        + int(second_room.get("manual_edits", 0))
        + 1,
        review_status="pending_review",
    )
    _push_history(run, "merge", room_id)
    new_rooms = [room for room in rooms if room.get("room_id") != other_room_id]
    for position, room in enumerate(new_rooms):
        if room.get("room_id") == room_id:
            new_rooms[position] = merged_room
            break
    _save_rooms(run, new_rooms)
    return run_payload(run)


def undo_last(run: RoomTopologyRun) -> dict:
    require_rooms()
    history = list(run.history or [])
    if not history:
        raise RoomProposalError("There is no room edit to undo.", status=409)
    entry = history.pop()
    result = dict(run.result or {})
    result["rooms"] = entry.get("rooms") or []
    result["exterior_spaces"] = entry.get("exterior_spaces") or []
    if entry.get("counts"):
        result["counts"] = entry["counts"]
    settings = room_topology.resolve_settings(run.settings)
    room_topology.re_enrich_rooms(result, run.sheet, settings)
    run.result = result
    run.history = history
    run.save(update_fields=["result", "history", "updated_at"])
    return run_payload(run)


@transaction.atomic
def approve_version(run: RoomTopologyRun, *, approved_by: str = "", note: str = "") -> dict:
    require_rooms()
    payload = run_payload(run)
    confirmed = [room for room in payload["rooms"] if room.get("review_status") == "confirmed"]
    if not confirmed:
        raise RoomProposalError(
            "Confirm at least one room before approving a room-plan version.", status=409
        )
    next_number = (
        RoomPlanVersion.objects.filter(sheet=run.sheet).aggregate(n=Max("version_number"))["n"] or 0
    ) + 1
    version = RoomPlanVersion.objects.create(
        sheet=run.sheet,
        drawing_sha256=run.drawing_sha256,
        page_number=run.page_number,
        sheet_revision=run.sheet_revision,
        floor=run.floor,
        version_number=next_number,
        wall_geometry_fingerprint=payload["wall_geometry_fingerprint"],
        rooms=copy.deepcopy(confirmed),
        approved_by=(approved_by or "").strip()[:120],
        note=(note or "").strip()[:300],
    )
    return {
        "run": run_payload(run),
        "version": _version_payload(version),
    }


def version_payload_for(version: RoomPlanVersion) -> dict:
    return _version_payload(version)
