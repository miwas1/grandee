"""Stage 4B: suggest and confirm opening hosts for confirmed wall runs.

Host suggestions reuse :class:`OpeningHost` as the confirmed relationship and
never create occurrences or write bill rows. Scoring prefers exact opening
span, hinge and jamb evidence over a door swing bounding-box centre, retains
competing candidates, keeps close ties pending, and stores geometry snapshots
and evidence versions so stale proposals cannot be saved silently.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import time
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from core.models import (
    Entity,
    EntityType,
    HostSuggestionRun,
    OpeningHost,
    OpeningHostDecision,
    Sheet,
    WallRun,
)
from core.services import measurements, opening_geometry
from core.services import wall_suggestions

DETECTOR_VERSION = "host-suggest-1"

DEFAULT_SETTINGS: dict = {
    "version": DETECTOR_VERSION,
    "max_wall_distance_pt": 80.0,
    "tie_margin": 0.08,
    "tie_distance_tolerance_pt": 12.0,
    "alignment_tolerance_deg": 15.0,
    "min_span_overlap": 0.2,
    "gap_distance_tolerance_pt": 10.0,
    "min_wall_length_pt": 20.0,
}

OPENING_CATEGORIES = (
    EntityType.Category.DOOR,
    EntityType.Category.WINDOW,
    EntityType.Category.OPENING,
)


class HostSuggestionError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def suggestions_enabled() -> bool:
    return measurements.wall_measurements_enabled()


def require_suggestions() -> None:
    if not suggestions_enabled():
        raise measurements.FeatureDisabled("GRANDEE_ENABLE_WALL_MEASUREMENTS")


def resolve_settings(overrides: dict | None) -> dict:
    merged = dict(DEFAULT_SETTINGS)
    if overrides:
        for key, value in overrides.items():
            if key == "version" or key not in merged:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if not math.isfinite(float(value)) or float(value) <= 0:
                continue
            merged[key] = float(value)
    return merged


def settings_key(settings: dict) -> str:
    canonical = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16]


def _canonical_region(region) -> list[float]:
    if not region or len(region) != 4:
        return [0.0, 0.0, 1.0, 1.0]
    try:
        x0, y0, x1, y1 = [float(v) for v in region]
    except (TypeError, ValueError):
        raise HostSuggestionError("Region must be four normalised numbers [x0, y0, x1, y1].")
    for value in (x0, y0, x1, y1):
        if not math.isfinite(value) or value < 0.0 or value > 1.0:
            raise HostSuggestionError("Region coordinates must be normalised 0..1.")
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    if x1 - x0 < 0.002 or y1 - y0 < 0.002:
        raise HostSuggestionError("The selected region is too small.")
    return [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]


def _region_key(region: list[float]) -> str:
    return ",".join(f"{value:.4f}" for value in region)


def _opening_point_norm(evidence: dict) -> list[float] | None:
    if evidence.get("x") is not None and evidence.get("y") is not None:
        return [float(evidence["x"]), float(evidence["y"])]
    if evidence.get("bbox") and len(evidence["bbox"]) == 4:
        box = evidence["bbox"]
        return [(box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0]
    if evidence.get("span"):
        a, b = evidence["span"]
        return [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0]
    if evidence.get("points"):
        pts = evidence["points"]
        return [sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)]
    return None


def _wall_bbox_norm(wall_run: WallRun) -> list[float] | None:
    points = wall_run.points or []
    if not points:
        return None
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return [min(xs), min(ys), max(xs), max(ys)]


def _bbox_overlaps(a, b) -> bool:
    if not a or not b or len(a) != 4 or len(b) != 4:
        return True
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


def _in_region(point, region) -> bool:
    if not region or point is None:
        return True
    x, y = point
    return region[0] <= x <= region[2] and region[1] <= y <= region[3]


def _gap_evidence(wall_run: WallRun, sheet: Sheet) -> dict:
    loc = wall_run.location_evidence if isinstance(wall_run.location_evidence, dict) else {}
    prop = loc.get("proposal_evidence") if isinstance(loc.get("proposal_evidence"), dict) else {}
    opening_ids = set()
    gaps = []
    for source in (prop, loc):
        for row in source.get("openings") or []:
            if isinstance(row, dict):
                value = row.get("occurrence_id") or row.get("id")
            else:
                value = row
            if value:
                opening_ids.add(str(value))
        for gap in source.get("gaps") or []:
            if not isinstance(gap, dict):
                continue
            points = gap.get("points")
            if isinstance(points, list) and len(points) >= 2:
                try:
                    p0 = opening_geometry.to_page_point(points[0], sheet)
                    p1 = opening_geometry.to_page_point(points[-1], sheet)
                except (TypeError, ValueError, IndexError):
                    continue
                if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) > 1e-6:
                    gaps.append((p0, p1))
    return {"opening_ids": opening_ids, "gaps": gaps}


def _point_at(a, u, n, t: float, s: float):
    return (a[0] + u[0] * t + n[0] * s, a[1] + u[1] * t + n[1] * s)


def _score_segment(opening_ev, wall_run, gap_evidence, settings, a, b):
    sheet = wall_run.sheet
    dx, dy = b[0] - a[0], b[1] - a[1]
    seg_len = math.hypot(dx, dy)
    if seg_len <= 1e-6:
        return None
    u = (dx / seg_len, dy / seg_len)
    n = (-u[1], u[0])
    seg_angle = opening_geometry.line_segment_angle(a, b)
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    category = opening_ev.get("category", "")
    reasons: list[str] = []
    span_source = opening_ev.get("span_source") or "point_only"
    span_pts = None
    span_len = 0.0
    alignment_deg = None
    alignment_score = 0.5
    bbox = opening_ev.get("bbox") if len(opening_ev.get("bbox") or []) == 4 else None
    bbox_ts = bbox_ss = None
    hinge_side = (opening_ev.get("hinge_side") or "").lower()
    hinge_pt = None
    anchor_source = "point"
    if opening_ev.get("span"):
        span_pts = [opening_geometry.to_page_point(p, sheet) for p in opening_ev["span"]]
        span_len = math.hypot(span_pts[1][0] - span_pts[0][0], span_pts[1][1] - span_pts[0][1])
        if span_len > 1e-6:
            span_angle = opening_geometry.line_segment_angle(span_pts[0], span_pts[1])
            alignment_deg = opening_geometry.angle_difference(span_angle, seg_angle)
            alignment_score = (
                max(0.0, 1.0 - alignment_deg / max(settings["alignment_tolerance_deg"], 1e-9))
                if alignment_deg <= settings["alignment_tolerance_deg"]
                else 0.0
            )
    elif bbox:
        corners = [
            (bbox[0] * width, bbox[1] * height),
            (bbox[0] * width, bbox[3] * height),
            (bbox[2] * width, bbox[1] * height),
            (bbox[2] * width, bbox[3] * height),
        ]
        bbox_ts = [(cx - a[0]) * u[0] + (cy - a[1]) * u[1] for cx, cy in corners]
        bbox_ss = [(cx - a[0]) * n[0] + (cy - a[1]) * n[1] for cx, cy in corners]
        t_min, t_max = min(bbox_ts), max(bbox_ts)
        s_mid = (min(bbox_ss) + max(bbox_ss)) / 2.0
        span_pts = [_point_at(a, u, n, t_min, s_mid), _point_at(a, u, n, t_max, s_mid)]
        span_len = t_max - t_min
        alignment_score = 0.5
        span_source = "bbox_projection"
    elif opening_ev.get("x") is not None and opening_ev.get("y") is not None:
        point = (opening_ev["x"] * width, opening_ev["y"] * height)
        span_pts = [point, point]
        span_len = 0.0
        span_source = "point_only"
        alignment_score = 0.5
    else:
        return None

    if span_len > 1e-6:
        span_ts = [(p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1] for p in span_pts]
        t0, t1 = min(span_ts), max(span_ts)
        overlap = max(0.0, min(seg_len, t1) - max(0.0, t0))
        overlap_ratio = overlap / max(span_len, 1e-6)
    else:
        point = span_pts[0]
        t = (point[0] - a[0]) * u[0] + (point[1] - a[1]) * u[1]
        overlap = 0.0
        overlap_ratio = 1.0 if -2.0 <= t <= seg_len + 2.0 else 0.0
    if overlap_ratio < settings["min_span_overlap"]:
        return None

    # Anchor: door hinge first, window/opening span midpoint (sill) second.
    anchor_label = "span midpoint"
    if category == EntityType.Category.DOOR:
        if opening_ev.get("hinge"):
            hinge_pt = opening_geometry.to_page_point(opening_ev["hinge"], sheet)
            anchor_source = "explicit_hinge"
            anchor_label = "hinge"
        elif bbox and hinge_side:
            if hinge_side in ("left", "start", "a", "jamb_a", "bottom"):
                t_hinge = min(bbox_ts)
            elif hinge_side in ("right", "end", "b", "jamb_b", "top"):
                t_hinge = max(bbox_ts)
            else:
                t_hinge = None
            if t_hinge is not None:
                side_ss = [
                    s for t_value, s in zip(bbox_ts, bbox_ss) if abs(t_value - t_hinge) <= 1e-6
                ]
                s_hinge = min(side_ss, key=abs) if side_ss else 0.0
                hinge_pt = _point_at(a, u, n, t_hinge, s_hinge)
                anchor_source = "bbox_hinge_side"
                anchor_label = "hinge"
        if hinge_pt is not None:
            distance = opening_geometry.point_to_segment_distance(hinge_pt[0], hinge_pt[1], a, b)
        else:
            anchor_source = "jamb_span"
            anchor_label = "jamb span"
            distance = sum(
                opening_geometry.point_to_segment_distance(p[0], p[1], a, b) for p in span_pts
            ) / max(len(span_pts), 1)
            if span_len <= 1e-6:
                distance = opening_geometry.point_to_segment_distance(span_pts[0][0], span_pts[0][1], a, b)
    else:
        if span_len > 1e-6:
            anchor = (
                (span_pts[0][0] + span_pts[1][0]) / 2.0,
                (span_pts[0][1] + span_pts[1][1]) / 2.0,
            )
            anchor_source = "span_midpoint"
            anchor_label = "sill/span midpoint"
        else:
            anchor = span_pts[0]
            anchor_source = "point"
            anchor_label = "opening point"
        distance = opening_geometry.point_to_segment_distance(anchor[0], anchor[1], a, b)
    if distance > settings["max_wall_distance_pt"]:
        return None
    distance_score = max(0.0, 1.0 - distance / max(settings["max_wall_distance_pt"], 1e-9))

    # Compatible wall gaps / opening evidence.
    occ_id = opening_ev["occurrence_id"]
    if occ_id in gap_evidence["opening_ids"]:
        gap_score = 0.6
        gap_reason = "opening_used_in_wall_proposal"
    elif gap_evidence["gaps"]:
        matched = False
        mid = (
            (span_pts[0][0] + span_pts[1][0]) / 2.0,
            (span_pts[0][1] + span_pts[1][1]) / 2.0,
        )
        for g0, g1 in gap_evidence["gaps"]:
            if opening_geometry.point_to_segment_distance(mid[0], mid[1], g0, g1) > settings["gap_distance_tolerance_pt"]:
                continue
            gdx, gdy = g1[0] - g0[0], g1[1] - g0[1]
            glen = math.hypot(gdx, gdy)
            if glen <= 1e-6:
                continue
            gap_angle = opening_geometry.line_segment_angle(g0, g1)
            if opening_geometry.angle_difference(gap_angle, seg_angle) > settings["alignment_tolerance_deg"]:
                continue
            gt0 = (g0[0] - a[0]) * u[0] + (g0[1] - a[1]) * u[1]
            gt1 = (g1[0] - a[0]) * u[0] + (g1[1] - a[1]) * u[1]
            g0_t, g1_t = min(gt0, gt1), max(gt0, gt1)
            if span_len > 1e-6:
                span_ts = [(p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1] for p in span_pts]
                s0, s1 = min(span_ts), max(span_ts)
            else:
                t = (span_pts[0][0] - a[0]) * u[0] + (span_pts[0][1] - a[1]) * u[1]
                s0, s1 = t, t
            overlap_pt = min(s1, g1_t) - max(s0, g0_t)
            if overlap_pt >= .5 * (s1 - s0):
                matched = True
                break
        gap_score = 1.0 if matched else 0.25
        gap_reason = "opening_matches_wall_gap" if matched else "wall_gap_not_aligned"
    else:
        gap_score = 0.6
        gap_reason = "no_gap_evidence"

    context_score = 1.0 if seg_len >= settings["min_wall_length_pt"] else 0.5
    score = (
        0.35 * distance_score
        + 0.25 * overlap_ratio
        + 0.15 * alignment_score
        + 0.15 * gap_score
        + 0.10 * context_score
    )
    reasons.append(f"{anchor_label} {distance:.1f} pt from wall")
    reasons.append(f"span overlap {overlap_ratio:.0%} of opening")
    if alignment_deg is not None:
        reasons.append(f"opening span aligned {alignment_deg:.1f}° to wall")
    else:
        reasons.append("opening span direction unknown")
    gap_messages = {
        "opening_used_in_wall_proposal": "this opening contributed to the wall proposal; its gap is not independent",
        "opening_matches_wall_gap": "opening span matches a wall gap",
        "wall_gap_not_aligned": "wall gaps exist but do not align with the opening",
        "no_gap_evidence": "no wall gap evidence recorded (manual wall run)",
    }
    reasons.append(gap_messages[gap_reason])
    if span_source == "point_only":
        score *= 0.55
        reasons.append("point-only opening location: exact opening span unknown")
    elif span_source == "bbox_projection":
        score *= 0.85 if category == EntityType.Category.DOOR else 0.92
        reasons.append("opening span derived from symbol bbox; exact jambs not recorded")
    if category == EntityType.Category.DOOR and anchor_source == "jamb_span":
        score *= 0.85
        reasons.append("hinge not recorded: using jamb span instead of bbox centre")
    if alignment_deg is not None and alignment_score == 0.0:
        score *= 0.4
        reasons.append("opening span is not aligned with this wall")
    score = max(0.0, min(1.0, score))
    hinge_norm = None
    if hinge_pt is not None:
        hinge_norm = opening_geometry.to_norm_point(hinge_pt, sheet)
    elif opening_ev.get("hinge"):
        hinge_norm = opening_ev["hinge"]
    return {
        "score": round(score, 4),
        "components": {
            "distance": round(distance_score, 4),
            "span_overlap": round(overlap_ratio, 4),
            "alignment": round(alignment_score, 4),
            "gap_compatibility": round(gap_score, 4),
            "wall_context": round(context_score, 4),
        },
        "reasons": reasons,
        "distance_pt": round(distance, 3),
        "overlap_ratio": round(overlap_ratio, 4),
        "alignment_deg": round(alignment_deg, 2) if alignment_deg is not None else None,
        "gap_score": round(gap_score, 4),
        "gap_reason": gap_reason,
        "span_source": span_source,
        "anchor_source": anchor_source,
        "opening_span": [
            opening_geometry.to_norm_point(span_pts[0], sheet),
            opening_geometry.to_norm_point(span_pts[1], sheet),
        ],
        "hinge": hinge_norm,
        "jambs": opening_ev.get("jambs"),
        "anchor_pt": (
            opening_geometry.to_norm_point(hinge_pt, sheet)
            if hinge_pt is not None
            else None
        ),
        "wall_angle_deg": round(seg_angle, 2),
    }


def _score_wall(opening_ev, wall_run, gap_evidence, settings):
    points = opening_geometry.wall_points_page(wall_run)
    if len(points) < 2:
        return None
    best = None
    for index in range(len(points) - 1):
        result = _score_segment(
            opening_ev, wall_run, gap_evidence, settings, points[index], points[index + 1]
        )
        if result is None:
            continue
        if best is None or result["score"] > best["score"]:
            best = {**result, "segment_index": index}
    if best is None:
        return None
    wall_fp = opening_geometry.wall_geometry_fingerprint(wall_run)
    evidence_version = opening_geometry.evidence_version(
        opening_ev["geometry_fingerprint"], wall_fp, settings["version"]
    )
    candidate_key = "hs_" + hashlib.sha1(
        f"{opening_ev['occurrence_id']}|{wall_run.id}|{opening_ev['geometry_fingerprint']}|{wall_fp}|{settings['version']}".encode(
            "utf-8"
        )
    ).hexdigest()[:16]
    loc = wall_run.location_evidence if isinstance(wall_run.location_evidence, dict) else {}
    grid = loc.get("grid_reference")
    grid_text = grid.get("grid_text", "") if isinstance(grid, dict) else (grid or "")
    return {
        **best,
        "candidate_key": candidate_key,
        "wall_run_id": str(wall_run.id),
        "wall_reference": wall_run.reference,
        "wall_points": [list(p) for p in (wall_run.points or [])],
        "wall_sheet_revision": wall_run.sheet_revision,
        "wall_floor": wall_run.sheet.floor,
        "wall_grid_reference": grid_text,
        "wall_status": wall_run.status,
        "wall_geometry_fingerprint": wall_fp,
        "evidence_version": evidence_version,
    }


def _existing_host_payload(host: OpeningHost, opening_fp: str, sheet: Sheet) -> dict:
    wall_run = host.wall_run
    stale = host.status == OpeningHost.Status.STALE or bool(host.stale_reason)
    snapshot = host.geometry_snapshot or {}
    if not stale and snapshot:
        if opening_geometry.fingerprint_from_snapshot(snapshot) != opening_fp:
            stale = True
    if not stale and host.sheet_revision != sheet.revision:
        stale = True
    if not stale and (wall_run.sheet_revision != sheet.revision or wall_run.status != WallRun.Status.CONFIRMED):
        stale = True
    return {
        "id": str(host.id),
        "wall_run_id": str(host.wall_run_id),
        "wall_reference": wall_run.reference,
        "status": host.status,
        "stale": stale,
        "stale_reason": host.stale_reason,
        "evidence_version": host.evidence_version,
        "geometry_snapshot": host.geometry_snapshot or {},
        "affects_faces": host.affects_faces or [],
        "approval": host.approval or {},
        "sheet_revision": host.sheet_revision,
        "location_evidence": host.location_evidence or {},
    }


def _decision_payload(decision: OpeningHostDecision) -> dict:
    return {
        "id": str(decision.id),
        "opening_occurrence_id": str(decision.opening_occurrence_id),
        "candidate_key": decision.candidate_key,
        "wall_run_id": str(decision.wall_run_id) if decision.wall_run_id else None,
        "action": decision.action,
        "evidence_version": decision.evidence_version,
        "geometry_snapshot": decision.geometry_snapshot or {},
        "evidence": decision.evidence or {},
        "created_at": decision.created_at.isoformat() if decision.created_at else None,
    }


def _opening_grid_map(sheet: Sheet, entities: list[Entity]) -> dict:
    try:
        from grids.references import references_for_entities

        rows = references_for_entities(entities, include_history=False)
        return {str(row["entity_id"]): row for row in rows}
    except Exception:
        return {}


def _compute_result(sheet: Sheet, region: list[float], settings: dict, drawing_sha: str) -> dict:
    started = time.perf_counter()
    width = max(sheet.width_pt, 1.0)
    height = max(sheet.height_pt, 1.0)
    region_box = region if region != [0.0, 0.0, 1.0, 1.0] else None
    entities = list(
        Entity.objects.filter(
            sheet=sheet,
            entity_type__category__in=OPENING_CATEGORIES,
            duplicate_of__isnull=True,
        )
        .exclude(verification=Entity.Verification.REJECTED)
        .select_related("entity_type", "sheet__drawing")
        .order_by("created_at", "id")
    )
    if region_box:
        filtered = []
        for entity in entities:
            ev = opening_geometry.opening_evidence_payload(entity, sheet)
            if _in_region(_opening_point_norm(ev), region_box):
                filtered.append(entity)
        entities = filtered
    grid_rows = _opening_grid_map(sheet, entities)

    wall_runs = list(
        WallRun.objects.filter(
            sheet=sheet,
            status=WallRun.Status.CONFIRMED,
            sheet_revision=sheet.revision,
        )
        .select_related("sheet__drawing", "sheet__drawing__project")
        .order_by("created_at", "id")
    )
    wall_runs = [
        run
        for run in wall_runs
        if run.sheet.floor == sheet.floor
        and not (isinstance(run.metadata, dict) and run.metadata.get("superseded_by_split"))
    ]
    if region_box:
        wall_runs = [run for run in wall_runs if _bbox_overlaps(_wall_bbox_norm(run), region_box)]
    wall_evidence = [
        (run, _gap_evidence(run, sheet), opening_geometry.wall_geometry_fingerprint(run))
        for run in wall_runs
    ]

    decisions = list(
        OpeningHostDecision.objects.filter(
            sheet=sheet,
            drawing_sha256=drawing_sha,
            sheet_revision=sheet.revision,
            floor=sheet.floor,
        ).order_by("created_at", "id")
    )
    rejected_by_opening: dict[str, set[str]] = {}
    decisions_by_opening: dict[str, list[dict]] = {}
    for decision in decisions:
        key = str(decision.opening_occurrence_id)
        decisions_by_opening.setdefault(key, []).append(_decision_payload(decision))
        if decision.action == OpeningHostDecision.Action.REJECTED and decision.candidate_key:
            rejected_by_opening.setdefault(key, set()).add(decision.candidate_key)

    hosts = list(
        OpeningHost.objects.filter(
            wall_run__sheet=sheet,
            occurrence_id__in=[entity.id for entity in entities],
        )
        .exclude(status=OpeningHost.Status.DETACHED)
        .select_related("wall_run", "wall_run__sheet", "opening_entity", "opening_entity__entity_type")
        .order_by("created_at", "id")
    )
    hosts_by_opening: dict[str, list[OpeningHost]] = {}
    for host in hosts:
        hosts_by_opening.setdefault(str(host.occurrence_id), []).append(host)

    openings = []
    counts = {
        "openings": 0,
        "confirmed": 0,
        "pending": 0,
        "pending_tie": 0,
        "stale": 0,
        "unresolved": 0,
        "candidates": 0,
        "rejected_proposals": 0,
    }
    warnings = []
    if not wall_runs:
        warnings.append(
            "no_confirmed_wall_runs: confirm a wall run on this sheet revision and floor before suggesting hosts."
        )
    for entity in entities:
        opening_ev = opening_geometry.opening_evidence_payload(entity, sheet)
        opening_fp = opening_ev["geometry_fingerprint"]
        overall_version = hashlib.sha1(
            f"{opening_fp}|{sheet.revision}|{sheet.floor}|{settings['version']}".encode("utf-8")
        ).hexdigest()
        rejected_keys = rejected_by_opening.get(str(entity.id), set())
        candidates = []
        rejected_candidates = []
        for run, gap_evidence, wall_fp in wall_evidence:
            candidate = _score_wall(opening_ev, run, gap_evidence, settings)
            if candidate is None:
                continue
            if candidate["candidate_key"] in rejected_keys:
                rejected_candidates.append(candidate)
                continue
            candidates.append(candidate)
        candidates.sort(key=lambda row: (-row["score"], row["wall_run_id"]))
        opening_hosts = hosts_by_opening.get(str(entity.id), [])
        host_payloads = [
            _existing_host_payload(host, opening_fp, sheet) for host in opening_hosts
        ]
        active_host = next(
            (row for row in host_payloads if row["status"] == OpeningHost.Status.ACTIVE and not row["stale"]),
            None,
        )
        stale_host = next((row for row in host_payloads if row["stale"]), None)
        status = "pending"
        tie_reason = ""
        unresolved_reason = ""
        proposed_key = None
        proposed_wall = None
        if active_host is not None:
            status = "confirmed"
            proposed_wall = active_host["wall_run_id"]
            matching = next(
                (row for row in candidates if row["wall_run_id"] == active_host["wall_run_id"]),
                None,
            )
            if matching is not None:
                proposed_key = matching["candidate_key"]
                matching["status"] = "existing_host"
                matching["reasons"] = [*matching["reasons"], "current confirmed host"]
            else:
                # A confirmed manual override may point at a wall the scorer
                # would not rank first; keep it visible as the confirmed host.
                wall = next((run for run in wall_runs if str(run.id) == active_host["wall_run_id"]), None)
                if wall is not None:
                    built = _score_wall(opening_ev, wall, _gap_evidence(wall, sheet), settings)
                    if built is not None:
                        built["status"] = "existing_host"
                        built["reasons"] = [*built["reasons"], "current confirmed host (manual override)"]
                        candidates.insert(0, built)
                        proposed_key = built["candidate_key"]
        elif stale_host is not None:
            status = "stale"
            if candidates:
                proposed_wall = candidates[0]["wall_run_id"]
                proposed_key = candidates[0]["candidate_key"]
        elif not candidates:
            status = "unresolved"
            unresolved_reason = (
                "all_candidates_rejected" if rejected_keys else "no_nearby_confirmed_wall"
            )
        else:
            top = candidates[0]
            second = candidates[1] if len(candidates) > 1 else None
            tied = False
            if second is not None:
                score_gap = top["score"] - second["score"]
                angle_gap = opening_geometry.angle_difference(
                    top["wall_angle_deg"], second["wall_angle_deg"]
                )
                distance_gap = abs(top["distance_pt"] - second["distance_pt"])
                if score_gap <= settings["tie_margin"]:
                    tied = True
                    tie_reason = (
                        "corner_tie"
                        if angle_gap >= 30.0
                        else ("parallel_wall_tie" if angle_gap <= 10.0 else "close_scores")
                    )
                elif (
                    distance_gap <= settings["tie_distance_tolerance_pt"]
                    and score_gap <= settings["tie_margin"] * 1.5
                ):
                    tied = True
                    tie_reason = "corner_tie" if angle_gap >= 30.0 else "parallel_wall_tie"
            if tied:
                status = "pending_tie"
                for row in candidates:
                    if top["score"] - row["score"] <= settings["tie_margin"] * 1.5:
                        row["status"] = "tied"
                        row["tie_reason"] = tie_reason
                        row["reasons"] = [*row["reasons"], f"pending {tie_reason.replace('_', ' ')}"]
                proposed_wall = None
                proposed_key = None
            else:
                status = "pending"
                proposed_wall = top["wall_run_id"]
                proposed_key = top["candidate_key"]
        for row in candidates:
            if row.get("status") not in ("existing_host", "tied"):
                row["status"] = (
                    "proposed"
                    if status == "pending" and row["candidate_key"] == proposed_key
                    else "alternative"
                )
        counts["openings"] += 1
        counts[status] = counts.get(status, 0) + 1
        counts["candidates"] += len(candidates)
        counts["rejected_proposals"] += len(rejected_candidates)
        live_entity = entity
        grid_row = grid_rows.get(str(entity.id)) or {}
        openings.append(
            {
                "occurrence_id": str(entity.id),
                "reference": live_entity.reference,
                "category": live_entity.entity_type.category,
                "tag": live_entity.tag,
                "subtype": live_entity.subtype or "",
                "sheet_id": str(sheet.id),
                "sheet_reference": sheet.full_label,
                "floor": sheet.floor,
                "sheet_revision": sheet.revision,
                "grid_reference": grid_row.get("grid_text", ""),
                "grid_reference_full": grid_row.get("full_text", ""),
                "geometry": {
                    "span_source": opening_ev["span_source"],
                    "span": opening_ev["span"],
                    "hinge": opening_ev["hinge"],
                    "hinge_side": opening_ev["hinge_side"],
                    "swing": opening_ev["swing"],
                    "jambs": opening_ev["jambs"],
                    "bbox": opening_ev["bbox"],
                    "x": opening_ev["x"],
                    "y": opening_ev["y"],
                    "points": opening_ev["points"],
                    "attributes_used": opening_ev["attributes_used"],
                    "geometry_fingerprint": opening_fp,
                },
                "evidence_version": overall_version,
                "status": status,
                "tie_reason": tie_reason,
                "unresolved_reason": unresolved_reason,
                "proposed_wall_run_id": proposed_wall,
                "proposed_candidate_key": proposed_key,
                "candidates": candidates,
                "rejected_candidates": rejected_candidates,
                "existing_host": active_host or stale_host,
                "existing_hosts": host_payloads,
                "decisions": decisions_by_opening.get(str(entity.id), []),
            }
        )
    if not entities:
        warnings.append("no_openings_in_region: no door, window or opening occurrences were found in the region.")
    elapsed = (time.perf_counter() - started) * 1000.0
    status = "ok" if entities and wall_runs else ("no_walls" if not wall_runs else "no_openings")
    return {
        "detector_version": settings["version"],
        "status": status,
        "warnings": warnings,
        "counts": counts,
        "openings": openings,
        "timings_ms": {"total_ms": round(elapsed, 2)},
        "note": (
            "Host suggestions are heuristic and uncalibrated. No forced nearest-wall assignment: close ties "
            "stay pending. Confirming or changing a host never creates an occurrence or writes a bill row."
        ),
    }


def run_payload(run: HostSuggestionRun, *, cached: bool = False) -> dict:
    require_suggestions()
    sheet = run.sheet
    drawing_sha = run.drawing_sha256
    result = _compute_result(sheet, run.region, run.settings, drawing_sha)
    stored = run.result or {}
    timings = stored.get("timings_ms") or result.get("timings_ms") or {}
    return {
        "run_id": str(run.id),
        "sheet_id": str(sheet.id),
        "sheet_reference": sheet.full_label,
        "page_number": sheet.page_number,
        "sheet_revision": run.sheet_revision,
        "floor": run.floor,
        "drawing_sha256": drawing_sha,
        "region": run.region,
        "settings": run.settings,
        "detector_version": run.detector_version,
        "cached": cached,
        "status": result["status"],
        "warnings": result["warnings"],
        "counts": result["counts"],
        "openings": result["openings"],
        "timings_ms": timings,
        "note": result["note"],
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
        "history_depth": len(run.history or []),
        "undo_available": bool(run.history),
    }


@transaction.atomic
def suggest_hosts(
    sheet: Sheet,
    *,
    region=None,
    settings: dict | None = None,
    refresh: bool = False,
) -> tuple[HostSuggestionRun, dict]:
    require_suggestions()
    normalized_region = _canonical_region(region)
    cfg = resolve_settings(settings)
    cfg_key = settings_key(cfg)
    drawing_sha = sheet.drawing.sha256 or ""
    region_key = _region_key(normalized_region)
    existing = HostSuggestionRun.objects.filter(
        sheet=sheet,
        drawing_sha256=drawing_sha,
        page_number=sheet.page_number,
        sheet_revision=sheet.revision,
        floor=sheet.floor,
        region_key=region_key,
        settings_key=cfg_key,
    ).first()
    if existing is not None and not refresh:
        payload = run_payload(existing, cached=True)
        return existing, payload
    result = _compute_result(sheet, normalized_region, cfg, drawing_sha)
    if existing is None:
        run = HostSuggestionRun.objects.create(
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
            result=result,
            history=[],
        )
    else:
        existing.result = result
        existing.settings = cfg
        existing.detector_version = cfg["version"]
        existing.save(update_fields=["result", "settings", "detector_version", "updated_at"])
        run = existing
    return run, run_payload(run, cached=False)


def _serialize_host(host: OpeningHost) -> dict:
    return {
        "id": str(host.id),
        "wall_run_id": str(host.wall_run_id),
        "opening_entity_id": str(host.opening_entity_id) if host.opening_entity_id else None,
        "occurrence_id": str(host.occurrence_id),
        "opening_category": host.opening_category,
        "opening_tag": host.opening_tag,
        "sheet_revision": host.sheet_revision,
        "location_evidence": copy.deepcopy(host.location_evidence or {}),
        "affects_faces": list(host.affects_faces or []),
        "status": host.status,
        "evidence_version": host.evidence_version,
        "geometry_snapshot": copy.deepcopy(host.geometry_snapshot or {}),
        "stale_reason": host.stale_reason,
        "approval": copy.deepcopy(host.approval or {}),
    }


def _restore_hosts(opening_id, snapshots: list[dict]) -> None:
    keep_ids = set()
    for snapshot in snapshots:
        keep_ids.add(snapshot["id"])
        defaults = {
            "wall_run_id": snapshot["wall_run_id"],
            "opening_entity_id": snapshot.get("opening_entity_id"),
            "occurrence_id": snapshot["occurrence_id"],
            "opening_category": snapshot.get("opening_category", ""),
            "opening_tag": snapshot.get("opening_tag", ""),
            "sheet_revision": snapshot.get("sheet_revision", ""),
            "location_evidence": snapshot.get("location_evidence", {}),
            "affects_faces": snapshot.get("affects_faces", []),
            "status": snapshot.get("status", OpeningHost.Status.ACTIVE),
            "evidence_version": snapshot.get("evidence_version", ""),
            "geometry_snapshot": snapshot.get("geometry_snapshot", {}),
            "stale_reason": snapshot.get("stale_reason", ""),
            "approval": snapshot.get("approval", {}),
        }
        OpeningHost.objects.update_or_create(id=snapshot["id"], defaults=defaults)
    OpeningHost.objects.filter(occurrence_id=opening_id).exclude(id__in=keep_ids).delete()
    from core.services import measurement_service as _measurement_service

    _measurement_service.on_hosts_changed(opening_id, "Opening host decision undone")


def _push_history(run: HostSuggestionRun, opening_id, action: str, decision_id: str | None = None) -> None:
    snapshots = [
        _serialize_host(host)
        for host in OpeningHost.objects.filter(occurrence_id=opening_id).order_by("created_at", "id")
    ]
    history = list(run.history or [])
    history.append(
        {
            "opening_occurrence_id": str(opening_id),
            "action": action,
            "hosts": snapshots,
            "decision_id": str(decision_id) if decision_id else None,
        }
    )
    run.history = history[-50:]


def _opening_row(run: HostSuggestionRun, occurrence_id) -> dict:
    payload = _compute_result(run.sheet, run.region, run.settings, run.drawing_sha256)
    for row in payload["openings"]:
        if row["occurrence_id"] == str(occurrence_id):
            return row
    raise HostSuggestionError("Opening occurrence was not found in these host suggestions.", status=404)


def _validate_wall_for_opening(sheet: Sheet, wall_run_id):
    wall_run = (
        WallRun.objects.select_related("sheet__drawing", "sheet__drawing__project")
        .filter(id=wall_run_id)
        .first()
    )
    if wall_run is None:
        raise HostSuggestionError("The wall run was not found.", status=404)
    if wall_run.sheet.drawing.project_id != sheet.drawing.project_id:
        raise HostSuggestionError("The wall run belongs to a different project.", status=400)
    if wall_run.sheet_id != sheet.id:
        raise HostSuggestionError("The wall run is on a different sheet.", status=400)
    if wall_run.sheet.floor != sheet.floor:
        raise HostSuggestionError("The wall run is on a different floor.", status=400)
    if wall_run.sheet.revision != sheet.revision or wall_run.sheet_revision != sheet.revision:
        raise HostSuggestionError(
            "The wall run was confirmed against a different sheet revision. Reconfirm it first.",
            status=409,
        )
    if wall_run.status != WallRun.Status.CONFIRMED:
        raise HostSuggestionError("Only confirmed wall runs can host openings.", status=409)
    if isinstance(wall_run.metadata, dict) and wall_run.metadata.get("superseded_by_split"):
        raise HostSuggestionError(
            "This wall run was superseded by a split. Use one of the split parts.", status=409
        )
    return wall_run


@transaction.atomic
def confirm_host(
    run: HostSuggestionRun,
    occurrence_id,
    wall_run_id,
    *,
    candidate_key: str | None = None,
    affects_faces=None,
    confirmed_by: str = "",
    override_reason: str = "",
    evidence_version: str | None = None,
) -> dict:
    require_suggestions()
    sheet = run.sheet
    entity = (
        Entity.objects.select_related("entity_type", "sheet__drawing__project")
        .filter(id=occurrence_id, sheet=sheet)
        .first()
    )
    if entity is None:
        raise HostSuggestionError("The opening occurrence was not found on this sheet.", status=404)
    if entity.entity_type.category not in OPENING_CATEGORIES:
        raise HostSuggestionError("Only door, window or opening occurrences can be hosted.", status=400)
    if entity.verification == Entity.Verification.REJECTED:
        raise HostSuggestionError("A rejected occurrence cannot be hosted on a wall.", status=400)
    wall_run = _validate_wall_for_opening(sheet, wall_run_id)
    opening_row = _opening_row(run, occurrence_id)
    opening_fp = opening_geometry.opening_geometry_fingerprint(entity, sheet)
    wall_fp = opening_geometry.wall_geometry_fingerprint(wall_run)
    candidate = None
    for row in opening_row["candidates"]:
        if candidate_key and row["candidate_key"] == candidate_key:
            candidate = row
            break
        if not candidate_key and row["wall_run_id"] == str(wall_run.id):
            candidate = row
            break
    if candidate is None and candidate_key:
        candidate = next(
            (row for row in opening_row["candidates"] if row["candidate_key"] == candidate_key),
            None,
        )
    if candidate is None:
        candidate = next(
            (row for row in opening_row["candidates"] if row["wall_run_id"] == str(wall_run.id)),
            None,
        )
    rejected_for_wall = any(
        row["candidate_key"] == (candidate_key or "")
        for row in opening_row.get("rejected_candidates", [])
    )
    if rejected_for_wall:
        raise HostSuggestionError(
            "This host proposal was rejected. Undo the rejection or reanalyse before confirming.",
            status=409,
        )
    if opening_row["geometry"]["geometry_fingerprint"] != opening_fp:
        raise HostSuggestionError(
            "The opening geometry changed since these host suggestions were made. Reanalyse hosts before saving.",
            status=409,
        )
    if candidate is not None:
        if candidate.get("wall_geometry_fingerprint") != wall_fp:
            raise HostSuggestionError(
                "The wall geometry changed since this proposal was made. Reanalyse hosts before saving.",
                status=409,
            )
        if evidence_version and evidence_version not in (
            candidate.get("evidence_version"),
            opening_row.get("evidence_version"),
        ):
            raise HostSuggestionError(
                "The opening geometry changed or the host evidence is stale. Reanalyse hosts before saving.",
                status=409,
            )
        current_version = candidate["evidence_version"]
    else:
        current_version = opening_geometry.evidence_version(
            opening_fp, wall_fp, run.settings.get("version", DETECTOR_VERSION)
        )
        if evidence_version and evidence_version not in (
            current_version,
            opening_row.get("evidence_version"),
        ):
            raise HostSuggestionError(
                "The opening geometry changed or the host evidence is stale. Reanalyse hosts before saving.",
                status=409,
            )
    # Recompute proposal evidence for the chosen wall (manual overrides too).
    proposal = candidate or _score_wall(
        opening_geometry.opening_evidence_payload(entity, sheet),
        wall_run,
        _gap_evidence(wall_run, sheet),
        run.settings,
    ) or {
        "candidate_key": "",
        "score": None,
        "components": {},
        "reasons": ["manual override"],
        "evidence_version": current_version,
        "wall_geometry_fingerprint": wall_fp,
    }
    candidate_key_value = proposal.get("candidate_key") or ""
    existing_hosts = list(
        OpeningHost.objects.filter(occurrence_id=entity.id)
        .select_related("wall_run")
        .order_by("created_at", "id")
    )
    non_detached = [host for host in existing_hosts if host.status != OpeningHost.Status.DETACHED]
    same_wall = next(
        (
            host
            for host in non_detached
            if host.wall_run_id == wall_run.id
            and host.status == OpeningHost.Status.ACTIVE
            and not host.stale_reason
            and host.evidence_version == current_version
        ),
        None,
    )
    if same_wall is not None:
        # Repeated confirmation is idempotent: no new host, no new decision,
        # no history entry.
        latest_decision = (
            OpeningHostDecision.objects.filter(
                sheet=sheet,
                opening_occurrence_id=entity.id,
                wall_run=wall_run,
                action__in=[
                    OpeningHostDecision.Action.CONFIRMED,
                    OpeningHostDecision.Action.CHANGED,
                ],
            )
            .order_by("-created_at", "-id")
            .first()
        )
        return {
            "run": run_payload(run),
            "host": measurements.opening_host_payload(same_wall),
            "decision": _decision_payload(latest_decision) if latest_decision else None,
            "breakdown": measurements.wall_breakdown(wall_run),
            "idempotent": True,
        }
    _push_history(run, entity.id, "confirm_host")
    action = (
        OpeningHostDecision.Action.CHANGED
        if non_detached
        else OpeningHostDecision.Action.CONFIRMED
    )
    previous_wall_ids = [str(host.wall_run_id) for host in non_detached]
    faces = affects_faces
    if faces is None and non_detached:
        faces = non_detached[0].affects_faces or ["a", "b"]
    extra = {
        "host_decision": {
            "action": action,
            "candidate_key": candidate_key_value,
            "score": proposal.get("score"),
            "components": proposal.get("components", {}),
            "reasons": proposal.get("reasons", []),
            "evidence_version": current_version,
            "confirmed_by": (confirmed_by or "").strip()[:120],
            "override_reason": (override_reason or "").strip()[:300],
            "previous_wall_run_ids": previous_wall_ids,
            "confirmed_at": timezone.now().isoformat(),
        },
        "proposal": {
            "candidate_key": candidate_key_value,
            "score": proposal.get("score"),
            "components": proposal.get("components", {}),
            "reasons": proposal.get("reasons", []),
            "opening_span": proposal.get("opening_span"),
            "hinge": proposal.get("hinge"),
            "anchor_source": proposal.get("anchor_source"),
            "span_source": proposal.get("span_source"),
        },
    }
    if non_detached:
        # Change host in place so the relationship keeps its stable host id.
        target = non_detached[0]
        conflict = (
            OpeningHost.objects.filter(wall_run=wall_run, occurrence_id=entity.id)
            .exclude(id=target.id)
            .first()
        )
        if conflict is not None:
            conflict.delete()
        if target.wall_run_id != wall_run.id:
            target.wall_run = wall_run
            target.save(update_fields=["wall_run", "updated_at"])
    host = measurements.upsert_opening_host(
        wall_run, entity, affects_faces=faces, extra_evidence=extra
    )
    # Changing host leaves one active relationship for this opening.
    for other in non_detached:
        if other.id != host.id:
            other.status = OpeningHost.Status.DETACHED
            other.stale_reason = "superseded_by_host_change"
            other.location_evidence = {
                **(other.location_evidence or {}),
                "superseded_by_host_id": str(host.id),
                "superseded_at": timezone.now().isoformat(),
            }
            other.save(update_fields=["status", "stale_reason", "location_evidence", "updated_at"])
    from core.services import measurement_service as _measurement_service

    _measurement_service.on_hosts_changed(entity.id, "Opening host changed")
    decision = OpeningHostDecision.objects.create(
        sheet=sheet,
        drawing_sha256=run.drawing_sha256,
        sheet_revision=sheet.revision,
        floor=sheet.floor,
        opening_occurrence_id=entity.id,
        candidate_key=candidate_key_value,
        wall_run=wall_run,
        action=action,
        evidence_version=current_version,
        geometry_snapshot=opening_geometry.opening_geometry_snapshot(entity, sheet),
        evidence={
            "proposal": proposal,
            "affects_faces": host.affects_faces,
            "confirmed_by": (confirmed_by or "").strip()[:120],
            "override_reason": (override_reason or "").strip()[:300],
            "previous_wall_run_ids": previous_wall_ids,
        },
    )
    history = list(run.history or [])
    if history:
        history[-1]["decision_id"] = str(decision.id)
    run.history = history
    run.save(update_fields=["history", "updated_at"])
    return {
        "run": run_payload(run),
        "host": measurements.opening_host_payload(host),
        "decision": _decision_payload(decision),
        "breakdown": measurements.wall_breakdown(wall_run),
        "idempotent": False,
    }


@transaction.atomic
def reject_candidate(
    run: HostSuggestionRun,
    occurrence_id,
    *,
    candidate_key: str | None = None,
    wall_run_id=None,
    reason: str = "",
) -> dict:
    require_suggestions()
    sheet = run.sheet
    opening_row = _opening_row(run, occurrence_id)
    candidate = None
    if candidate_key:
        candidate = next(
            (row for row in opening_row["candidates"] if row["candidate_key"] == candidate_key),
            None,
        )
        if candidate is None:
            candidate = next(
                (
                    row
                    for row in opening_row.get("rejected_candidates", [])
                    if row["candidate_key"] == candidate_key
                ),
                None,
            )
    if candidate is None and wall_run_id:
        candidate = next(
            (row for row in opening_row["candidates"] if row["wall_run_id"] == str(wall_run_id)),
            None,
        )
    if candidate is None:
        raise HostSuggestionError("Host proposal not found.", status=404)
    if candidate_key is None:
        candidate_key = candidate["candidate_key"]
    existing = OpeningHostDecision.objects.filter(
        sheet=sheet,
        drawing_sha256=run.drawing_sha256,
        sheet_revision=sheet.revision,
        floor=sheet.floor,
        opening_occurrence_id=occurrence_id,
        candidate_key=candidate_key,
        action=OpeningHostDecision.Action.REJECTED,
    ).order_by("-created_at", "-id").first()
    if existing is not None:
        return {"run": run_payload(run), "decision": _decision_payload(existing), "idempotent": True}
    active_host = next(
        (
            host
            for host in opening_row.get("existing_hosts", [])
            if host["wall_run_id"] == candidate["wall_run_id"] and not host["stale"]
        ),
        None,
    )
    if active_host is not None:
        raise HostSuggestionError(
            "This wall is the current confirmed host. Detach it or change host instead.",
            status=409,
        )
    _push_history(run, occurrence_id, "reject_candidate")
    decision = OpeningHostDecision.objects.create(
        sheet=sheet,
        drawing_sha256=run.drawing_sha256,
        sheet_revision=sheet.revision,
        floor=sheet.floor,
        opening_occurrence_id=occurrence_id,
        candidate_key=candidate_key,
        wall_run_id=candidate["wall_run_id"],
        action=OpeningHostDecision.Action.REJECTED,
        evidence_version=candidate.get("evidence_version", ""),
        geometry_snapshot=opening_row["geometry"],
        evidence={
            "candidate": candidate,
            "reason": (reason or "").strip()[:300],
            "opening_evidence_version": opening_row.get("evidence_version", ""),
        },
    )
    history = list(run.history or [])
    if history:
        history[-1]["decision_id"] = str(decision.id)
    run.history = history
    run.save(update_fields=["history", "updated_at"])
    return {"run": run_payload(run), "decision": _decision_payload(decision), "idempotent": False}


@transaction.atomic
def detach_host(run: HostSuggestionRun, occurrence_id, *, reason: str = "") -> dict:
    require_suggestions()
    sheet = run.sheet
    hosts = list(
        OpeningHost.objects.filter(occurrence_id=occurrence_id, wall_run__sheet=sheet)
        .exclude(status=OpeningHost.Status.DETACHED)
        .select_related("wall_run")
        .order_by("created_at", "id")
    )
    if not hosts:
        raise HostSuggestionError("No active host relationship exists for this opening.", status=409)
    _push_history(run, occurrence_id, "detach_host")
    now = timezone.now().isoformat()
    for host in hosts:
        previous_approval = host.approval or {}
        host.status = OpeningHost.Status.DETACHED
        host.stale_reason = "detached_by_user"
        host.approval = {
            "approved": False,
            "invalidated_at": now,
            "invalidated_reason": "host_detached",
            "previous": previous_approval,
        }
        host.location_evidence = {
            **(host.location_evidence or {}),
            "detached_at": now,
            "detach_reason": (reason or "").strip()[:300],
        }
        host.save(
            update_fields=["status", "stale_reason", "approval", "location_evidence", "updated_at"]
        )
    from core.services import measurement_service as _measurement_service

    _measurement_service.on_hosts_changed(occurrence_id, "Opening host detached")
    first = hosts[0]
    decision = OpeningHostDecision.objects.create(
        sheet=sheet,
        drawing_sha256=run.drawing_sha256,
        sheet_revision=sheet.revision,
        floor=sheet.floor,
        opening_occurrence_id=occurrence_id,
        candidate_key="",
        wall_run=first.wall_run,
        action=OpeningHostDecision.Action.DETACHED,
        evidence_version=first.evidence_version,
        geometry_snapshot=first.geometry_snapshot or {},
        evidence={
            "detached_host_ids": [str(host.id) for host in hosts],
            "wall_run_ids": [str(host.wall_run_id) for host in hosts],
            "reason": (reason or "").strip()[:300],
        },
    )
    history = list(run.history or [])
    if history:
        history[-1]["decision_id"] = str(decision.id)
    run.history = history
    run.save(update_fields=["history", "updated_at"])
    return {"run": run_payload(run), "decision": _decision_payload(decision)}


@transaction.atomic
def undo_last(run: HostSuggestionRun) -> dict:
    require_suggestions()
    history = list(run.history or [])
    if not history:
        raise HostSuggestionError("There is no host decision to undo.", status=409)
    entry = history.pop()
    opening_id = entry.get("opening_occurrence_id")
    decision_id = entry.get("decision_id")
    if decision_id:
        OpeningHostDecision.objects.filter(id=decision_id).delete()
    if opening_id:
        _restore_hosts(opening_id, entry.get("hosts", []))
    run.history = history
    run.save(update_fields=["history", "updated_at"])
    return run_payload(run)


def invalidate_hosts_for_entity(entity: Entity, reason: str) -> int:
    """Mark hosts stale and clear approvals after an opening moves or is deleted."""
    now = timezone.now().isoformat()
    hosts = OpeningHost.objects.filter(occurrence_id=entity.id).exclude(
        status=OpeningHost.Status.DETACHED
    )
    count = 0
    for host in hosts:
        previous_approval = host.approval or {}
        host.status = OpeningHost.Status.STALE
        host.stale_reason = reason
        host.approval = {
            "approved": False,
            "invalidated_at": now,
            "invalidated_reason": reason,
            "previous": previous_approval,
        }
        evidence = dict(host.location_evidence or {})
        evidence["invalidation"] = {
            "reason": reason,
            "at": now,
            "previous_status": "active",
        }
        host.location_evidence = evidence
        host.save(
            update_fields=["status", "stale_reason", "approval", "location_evidence", "updated_at"]
        )
        count += 1
    return count
