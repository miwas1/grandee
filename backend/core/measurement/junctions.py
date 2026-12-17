"""Wall junctions and the length adjustments that avoid double counting.

Junctions are detected from centreline geometry in aspect-correct page
points. Adjustments are applied only for *confirmed* junctions and only
when the thickness of every wall involved is confirmed; otherwise the wall
is reported as pending. Physical thickness is never inferred from line
spacing on the drawing.

Conventions (``t`` = confirmed thickness of the other wall at the junction):

* L corner: centreline lengths meet at the centreline intersection, so the
  corner square is counted exactly once (no centreline change). The face on
  the inside of the corner is shorter by ``t/2``; the outside face is longer
  by ``t/2``.
* T junction: the stem stops at the through wall's face, so the stem's
  centreline and both its faces are shorter by ``t_through/2``. The through
  wall's face on the stem side is interrupted by ``t_stem``.
* X crossing (one run passing through another): the crossing wall's
  centreline and faces are shorter by ``t_through``; each face of the
  through wall is interrupted by ``t_cross``.
* Collinear continuation: no change.

Face ``a`` is the left side of the wall's point order (same convention as
``wall_geometry.offset_faces``).
"""
from __future__ import annotations

import hashlib
import math
from decimal import Decimal

TWO = Decimal("2")


def _unit(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return (0.0, 0.0)
    return (dx / length, dy / length)


def _left_normal(direction):
    return (-direction[1], direction[0])


def _project(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    seg = dx * dx + dy * dy
    if seg <= 1e-12:
        return 0.0, a, math.hypot(point[0] - a[0], point[1] - a[1])
    t = ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / seg
    t = max(0.0, min(1.0, t))
    px, py = a[0] + t * dx, a[1] + t * dy
    return t, (px, py), math.hypot(point[0] - px, point[1] - py)


def _segment_intersection(p1, p2, q1, q2):
    r = (p2[0] - p1[0], p2[1] - p1[1])
    s = (q2[0] - q1[0], q2[1] - q1[1])
    denom = r[0] * s[1] - r[1] * s[0]
    if abs(denom) < 1e-12:
        return None
    qp = (q1[0] - p1[0], q1[1] - p1[1])
    t = (qp[0] * s[1] - qp[1] * s[0]) / denom
    u = (qp[0] * r[1] - qp[1] * r[0]) / denom
    if 0.0 < t < 1.0 and 0.0 < u < 1.0:
        return (p1[0] + t * r[0], p1[1] + t * r[1]), t, u
    return None


def junction_key(kind: str, members: list[dict]) -> str:
    parts = sorted(f"{m['wall_id']}:{m['end']}" for m in members)
    return hashlib.sha1(f"{kind}|{'|'.join(parts)}".encode()).hexdigest()[:16]


def detect(walls: list[dict], tolerance_pt: float = 3.0) -> list[dict]:
    """Detect L, T, X and collinear junctions between wall centrelines.

    ``walls``: ``[{"id", "points": [(x_pt, y_pt), ...]}]``.
    """
    junctions: dict[str, dict] = {}
    ends = []
    for wall in walls:
        pts = wall["points"]
        if len(pts) < 2:
            continue
        ends.append((wall["id"], "start", pts[0], _unit(pts[0], pts[1])))
        ends.append((wall["id"], "end", pts[-1], _unit(pts[-1], pts[-2])))

    def add(kind, point, members):
        key = junction_key(kind, members)
        junctions[key] = {
            "key": key,
            "kind": kind,
            "point_pt": [round(point[0], 4), round(point[1], 4)],
            "members": members,
        }

    # End-to-end: L corner or collinear continuation.
    for i, (wid_a, end_a, pa, da) in enumerate(ends):
        for wid_b, end_b, pb, db in ends[i + 1:]:
            if wid_a == wid_b:
                continue
            if math.hypot(pa[0] - pb[0], pa[1] - pb[1]) > tolerance_pt:
                continue
            dot = da[0] * db[0] + da[1] * db[1]
            if dot < -0.985:
                add("collinear", pa, [
                    {"wall_id": wid_a, "end": end_a, "role": "continuation"},
                    {"wall_id": wid_b, "end": end_b, "role": "continuation"},
                ])
            else:
                add("l_corner", pa, [
                    {"wall_id": wid_a, "end": end_a, "role": "leg", "away": list(da)},
                    {"wall_id": wid_b, "end": end_b, "role": "leg", "away": list(db)},
                ])
    end_points = {(wid, end): p for wid, end, p, _d in ends}
    # End onto the interior of another wall: T junction.
    for wid, end, point, direction in ends:
        for wall in walls:
            if wall["id"] == wid:
                continue
            pts = wall["points"]
            for index in range(len(pts) - 1):
                t, foot, distance = _project(point, pts[index], pts[index + 1])
                if distance > tolerance_pt:
                    continue
                near_end = (
                    math.hypot(foot[0] - pts[0][0], foot[1] - pts[0][1]) <= tolerance_pt
                    or math.hypot(foot[0] - pts[-1][0], foot[1] - pts[-1][1]) <= tolerance_pt
                )
                if near_end:
                    continue
                through_dir = _unit(pts[index], pts[index + 1])
                add("t_junction", foot, [
                    {"wall_id": wall["id"], "end": "interior", "role": "through", "segment": index, "direction": list(through_dir)},
                    {"wall_id": wid, "end": end, "role": "stem", "away": list(direction)},
                ])
    # Interior crossings: X junction.
    for i, first in enumerate(walls):
        for second in walls[i + 1:]:
            for a_index in range(len(first["points"]) - 1):
                for b_index in range(len(second["points"]) - 1):
                    hit = _segment_intersection(
                        first["points"][a_index], first["points"][a_index + 1],
                        second["points"][b_index], second["points"][b_index + 1],
                    )
                    if hit is None:
                        continue
                    point, _t, _u = hit
                    if any(
                        math.hypot(point[0] - p[0], point[1] - p[1]) <= tolerance_pt
                        for p in end_points.values()
                    ):
                        continue
                    add("x_crossing", point, [
                        {"wall_id": first["id"], "end": "interior", "role": "through", "segment": a_index,
                         "direction": list(_unit(first["points"][a_index], first["points"][a_index + 1]))},
                        {"wall_id": second["id"], "end": "interior", "role": "crossing", "segment": b_index,
                         "direction": list(_unit(second["points"][b_index], second["points"][b_index + 1]))},
                    ])
    return sorted(junctions.values(), key=lambda j: (j["kind"], j["key"]))


def _travel(member: dict) -> tuple[float, float]:
    """Direction of the wall's point order at the junction."""
    if member.get("end") == "start":
        return tuple(member["away"])
    if member.get("end") == "end":
        away = member["away"]
        return (-away[0], -away[1])
    return tuple(member["direction"])


def adjustments(walls: dict[str, dict], junctions: list[dict]) -> dict[str, dict]:
    """Per-wall length adjustments (metres, Decimal) from confirmed junctions.

    ``walls``: ``{id: {"thickness_m": Decimal|None, "thickness_confirmed": bool}}``.
    ``junctions``: confirmed junction dicts from :func:`detect` (optionally
    with ``"through_wall_id"`` chosen by the user for X crossings).
    Returns ``{id: {"centreline", "a", "b", "notes", "pending"}}``.
    """
    result = {
        wid: {"centreline": Decimal("0"), "a": Decimal("0"), "b": Decimal("0"), "notes": [], "pending": [], "entries": []}
        for wid in walls
    }

    def entry(wid, field, amount, end, junction):
        result[wid][field] += amount
        result[wid]["entries"].append(
            {"field": field, "amount": amount, "end": end, "junction_key": junction["key"], "point_pt": junction.get("point_pt")}
        )

    def thickness(wid):
        wall = walls.get(wid) or {}
        if not wall.get("thickness_confirmed") or wall.get("thickness_m") is None:
            return None
        return Decimal(str(wall["thickness_m"]))

    for junction in junctions:
        members = junction["members"]
        kind = junction["kind"]
        if kind == "collinear":
            continue
        ids = [m["wall_id"] for m in members]
        missing = [wid for wid in ids if wid in result and thickness(wid) is None]
        # The other wall's thickness is needed for each adjustment.
        if missing:
            for wid in ids:
                if wid in result:
                    result[wid]["pending"].append(
                        f"{kind.replace('_', ' ')} at {junction['key']}: confirm the thickness of wall(s) {', '.join(missing)}"
                    )
            continue
        if kind == "l_corner":
            first, second = members
            for this, other in ((first, second), (second, first)):
                wid = this["wall_id"]
                if wid not in result:
                    continue
                t_other = thickness(other["wall_id"])
                normal = _left_normal(_travel(this))
                towards = other["away"]
                inner_face = "a" if normal[0] * towards[0] + normal[1] * towards[1] > 0 else "b"
                outer_face = "b" if inner_face == "a" else "a"
                entry(wid, inner_face, -t_other / TWO, this["end"], junction)
                entry(wid, outer_face, t_other / TWO, this["end"], junction)
                result[wid]["notes"].append(
                    f"L corner with {other['wall_id']}: face {inner_face.upper()} −{t_other / TWO} m, "
                    f"face {outer_face.upper()} +{t_other / TWO} m"
                )
        elif kind == "t_junction":
            through = next(m for m in members if m["role"] == "through")
            stem = next(m for m in members if m["role"] == "stem")
            t_through = thickness(through["wall_id"])
            t_stem = thickness(stem["wall_id"])
            if stem["wall_id"] in result:
                row = result[stem["wall_id"]]
                for field in ("centreline", "a", "b"):
                    entry(stem["wall_id"], field, -t_through / TWO, stem["end"], junction)
                row["notes"].append(
                    f"T junction into {through['wall_id']}: centreline and faces −{t_through / TWO} m (stops at the through wall)"
                )
            if through["wall_id"] in result:
                normal = _left_normal(tuple(through["direction"]))
                # ``away`` points from the junction into the stem body, i.e.
                # towards the side of the through wall that the stem occupies.
                side_vector = stem["away"]
                face = "a" if normal[0] * side_vector[0] + normal[1] * side_vector[1] > 0 else "b"
                entry(through["wall_id"], face, -t_stem, "interior", junction)
                result[through["wall_id"]]["notes"].append(
                    f"T junction with {stem['wall_id']}: face {face.upper()} interrupted by {t_stem} m"
                )
        elif kind == "x_crossing":
            chosen = junction.get("through_wall_id")
            through = next((m for m in members if m["wall_id"] == chosen), None) or next(
                m for m in members if m["role"] == "through"
            )
            crossing = next(m for m in members if m is not through)
            t_through = thickness(through["wall_id"])
            t_cross = thickness(crossing["wall_id"])
            if crossing["wall_id"] in result:
                row = result[crossing["wall_id"]]
                for field in ("centreline", "a", "b"):
                    entry(crossing["wall_id"], field, -t_through, "interior", junction)
                row["notes"].append(f"X crossing through {through['wall_id']}: centreline and faces −{t_through} m")
            if through["wall_id"] in result:
                row = result[through["wall_id"]]
                entry(through["wall_id"], "a", -t_cross, "interior", junction)
                entry(through["wall_id"], "b", -t_cross, "interior", junction)
                row["notes"].append(f"X crossing with {crossing['wall_id']}: both faces interrupted by {t_cross} m")
    return result
