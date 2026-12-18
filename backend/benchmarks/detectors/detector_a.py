"""Detector A — geometric door detection (vector).

Looks for circular/Bezier arc hypotheses, matches them with door leaf lines,
hinge points, wall interruptions and nearby text, groups double/mirrored
leaves and adds a conservative sliding-door pass.
"""
from __future__ import annotations

import math

from grids.detection.primitives import Segment

from .spatial import SpatialGrid

from .base import BaseDetector, Candidate, DetectorOutput, make_candidate, primitive_record
from .common import (
    associate_texts,
    find_wall_gap_support,
    line_to_segment,
    normalise_curve_record,
    normalise_line_record,
    segment_angle_deg,
    segment_length,
)
from .geometry import (
    angle_difference_deg,
    bbox_from_points,
    bbox_union,
    fit_circle,
    point_distance,
    point_line_distance,
    project_point,
    segment_angle_deg as _seg_angle,
)


class GeometricDoorDetector(BaseDetector):
    key = "A"
    name = "Geometric door detection"
    version = "1.1"
    categories = ("door",)
    requires = ("vector",)

    def detect(self, region, options: dict | None = None) -> DetectorOutput:
        opts = options or {}
        min_score = float(opts.get("min_score", 0.40))
        min_radius = float(opts.get("min_radius_pt", 5.0))
        min_radius_fraction = float(opts.get("min_radius_fraction", 0.018))
        max_radius_fraction = float(opts.get("max_radius_fraction", 0.22))
        require_leaf = bool(opts.get("require_leaf", True))
        max_radius_pt = float(opts.get("max_radius_pt", 220.0))
        sweep_low, sweep_high = opts.get("sweep_range_deg", (55.0, 125.0))
        detect_sliding = bool(opts.get("detect_sliding", True))
        detect_double = bool(opts.get("detect_double", True))
        allow_polyline_arcs = bool(opts.get("allow_polyline_arcs", True))

        vector = region.region_vector()
        frame = region.frame
        diag = region.diagonal_pt
        max_radius = min(max_radius_pt, max_radius_fraction * diag)
        min_radius = max(min_radius, min_radius_fraction * diag)
        lines = [line for line in vector.lines if line.length >= 2.0]
        texts = vector.texts
        diagnostics: dict = {
            "region_lines": len(lines),
            "region_curves": len(vector.curves),
            "arc_hypotheses": 0,
            "arcs_rejected": 0,
            "leaf_matches": 0,
            "single_candidates": 0,
            "double_candidates": 0,
            "sliding_candidates": 0,
        }

        arc_hypotheses = self._arc_hypotheses(
            region, vector, lines, min_radius, max_radius, sweep_low, sweep_high, allow_polyline_arcs
        )
        diagnostics["arc_hypotheses"] = len(arc_hypotheses)

        singles: list[dict] = []
        for hypothesis in arc_hypotheses:
            candidate = self._door_from_arc(
                region, hypothesis, lines, texts, min_score, min_radius, max_radius, diag, require_leaf
            )
            if candidate is None:
                diagnostics["arcs_rejected"] += 1
                continue
            singles.append(candidate)

        diagnostics["single_candidates"] = len(singles)
        if detect_double and len(singles) > 1:
            singles = self._merge_double_doors(region, singles)
            diagnostics["double_candidates"] = sum(
                1 for item in singles if item["candidate"].proposed_subtype != "single_swing"
            )

        candidates = [item["candidate"] for item in singles]
        if detect_sliding:
            sliding = self._detect_sliding(region, lines, texts, diag, min_score, max_radius)
            diagnostics["sliding_candidates"] = len(sliding)
            candidates.extend(sliding)

        # Remove exact/near duplicates (arc + polyline approximation of the
        # same arc) but never merge different door openings.
        candidates = self._dedupe_candidates(region, candidates)
        return DetectorOutput(
            detector_key=self.key,
            algorithm_version=self.version,
            candidates=candidates,
            diagnostics=diagnostics,
        )

    # ------------------------------------------------------------------
    # Arc hypotheses
    # ------------------------------------------------------------------
    def _arc_hypotheses(
        self,
        region,
        vector,
        lines: list[Segment],
        min_radius: float,
        max_radius: float,
        sweep_low: float,
        sweep_high: float,
        allow_polyline_arcs: bool,
    ) -> list[dict]:
        hypotheses: list[dict] = []
        for curve in vector.curves:
            if curve.closed and len(curve.points) > 8:
                # A closed full circle is a bubble/fixture, not a door swing.
                if curve.length > 0 and curve.chord / max(curve.length, 1e-6) < 0.05:
                    continue
            hypothesis = self._fit_arc(curve.points, min_radius, max_radius, sweep_low, sweep_high)
            if hypothesis is None:
                continue
            hypothesis.update(
                {
                    "source": "curve",
                    "curve_id": curve.id,
                    "curve": curve,
                    "primitive_ids": [curve.id],
                    "arc_length": curve.length,
                    "chord": curve.chord,
                }
            )
            hypotheses.append(hypothesis)

        if allow_polyline_arcs:
            for chain in self._short_line_chains(lines, max_piece=max(6.0, 0.45 * max_radius)):
                if len(chain) < 4:
                    continue
                points = [(chain[0].x0, chain[0].y0)]
                for line in chain:
                    if point_distance(points[-1], (line.x0, line.y0)) <= point_distance(
                        points[-1], (line.x1, line.y1)
                    ):
                        points.append((line.x1, line.y1))
                    else:
                        points.append((line.x0, line.y0))
                hypothesis = self._fit_arc(points, min_radius, max_radius, sweep_low, sweep_high)
                if hypothesis is None:
                    continue
                hypothesis.update(
                    {
                        "source": "polyline",
                        "curve_id": None,
                        "curve": None,
                        "primitive_ids": [line.id for line in chain],
                        "arc_length": sum(line.length for line in chain),
                        "chord": point_distance(points[0], points[-1]),
                    }
                )
                hypotheses.append(hypothesis)
        return hypotheses

    def _fit_arc(
        self,
        points: list[tuple[float, float]],
        min_radius: float,
        max_radius: float,
        sweep_low: float,
        sweep_high: float,
    ) -> dict | None:
        if len(points) < 4:
            return None
        fit = fit_circle(points)
        if fit is None:
            return None
        radius = fit["radius"]
        if not (min_radius <= radius <= max_radius):
            return None
        sweep = fit["sweep_deg"]
        if not (sweep_low <= sweep <= sweep_high):
            return None
        rms_limit = max(1.8, 0.10 * radius)
        if fit["rms"] > rms_limit:
            return None
        chord = point_distance(fit["start_point"], fit["end_point"])
        arc_length = sum(
            point_distance(points[i - 1], points[i]) for i in range(1, len(points))
        )
        if arc_length <= 1e-6 or chord / arc_length > 0.985:
            return None
        fit["bbox"] = bbox_from_points(points)
        fit["rms_limit"] = rms_limit
        return fit

    def _short_line_chains(self, lines: list[Segment], max_piece: float) -> list[list[Segment]]:
        short = [line for line in lines if 1.5 <= line.length <= max_piece]
        if len(short) < 4:
            return []
        # Endpoint spatial hash (2 pt cells) so chains stay linear in practice.
        buckets: dict[tuple[int, int], list[int]] = {}
        cell = 2.0

        def key(point):
            return (int(math.floor(point[0] / cell)), int(math.floor(point[1] / cell)))

        for index, line in enumerate(short):
            for point in ((line.x0, line.y0), (line.x1, line.y1)):
                k = key(point)
                buckets.setdefault(k, []).append(index)
        adjacency: dict[int, set[int]] = {index: set() for index in range(len(short))}
        tolerance = 1.8
        for index, line in enumerate(short):
            for endpoint in ((line.x0, line.y0), (line.x1, line.y1)):
                kx, ky = key(endpoint)
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for other in buckets.get((kx + dx, ky + dy), []):
                            if other <= index:
                                continue
                            other_line = short[other]
                            if min(
                                point_distance(endpoint, (other_line.x0, other_line.y0)),
                                point_distance(endpoint, (other_line.x1, other_line.y1)),
                            ) <= tolerance:
                                adjacency[index].add(other)
                                adjacency[other].add(index)
        visited: set[int] = set()
        chains: list[list[Segment]] = []
        for start in range(len(short)):
            if start in visited or len(adjacency[start]) > 2:
                continue
            # Walk a simple chain.
            chain_indices = [start]
            visited.add(start)
            current = start
            while True:
                candidates = [n for n in adjacency[current] if n not in visited]
                if len(candidates) != 1:
                    break
                nxt = candidates[0]
                if len(adjacency[nxt]) > 2:
                    break
                visited.add(nxt)
                chain_indices.append(nxt)
                current = nxt
            if len(chain_indices) >= 4:
                chains.append([short[index] for index in chain_indices])
        return chains

    # ------------------------------------------------------------------
    # Single door from one arc
    # ------------------------------------------------------------------
    def _door_from_arc(
        self,
        region,
        hypothesis: dict,
        lines: list[Segment],
        texts,
        min_score: float,
        min_radius: float,
        max_radius: float,
        diag: float,
        require_leaf: bool = True,
    ) -> dict | None:
        frame = region.frame
        centre = hypothesis["centre"]
        radius = hypothesis["radius"]
        p1, p2 = hypothesis["start_point"], hypothesis["end_point"]
        hinge_tolerance = max(2.5, 0.18 * radius)
        endpoint_tolerance = max(2.5, 0.22 * radius)
        best_leaf: dict | None = None
        for line in lines:
            if line.length < 0.55 * radius or line.length > 1.45 * radius:
                continue
            endpoints = ((line.x0, line.y0), (line.x1, line.y1))
            for hinge_index in (0, 1):
                hinge_point = endpoints[hinge_index]
                far_point = endpoints[1 - hinge_index]
                hinge_dist = point_distance(hinge_point, centre)
                if hinge_dist > hinge_tolerance:
                    continue
                for open_endpoint, closed_endpoint in ((p1, p2), (p2, p1)):
                    open_dist = point_distance(far_point, open_endpoint)
                    if open_dist > endpoint_tolerance:
                        continue
                    length_error = abs(line.length - radius) / max(radius, 1e-6)
                    leaf_score = (
                        0.45 * (1.0 - min(1.0, length_error))
                        + 0.35 * (1.0 - min(1.0, open_dist / endpoint_tolerance))
                        + 0.20 * (1.0 - min(1.0, hinge_dist / hinge_tolerance))
                    )
                    if best_leaf is None or leaf_score > best_leaf["score"]:
                        best_leaf = {
                            "line": line,
                            "score": leaf_score,
                            "hinge": hinge_point,
                            "open_endpoint": open_endpoint,
                            "closed_endpoint": closed_endpoint,
                            "length": line.length,
                            "leaf_side": self._side(hinge_point, closed_endpoint, far_point),
                        }
                    break
        # If no line meets the arc exactly, look for a plausible leaf near the
        # hinge and choose the opening orientation with stronger wall support.
        leaf_missing = best_leaf is None
        if leaf_missing and require_leaf:
            return None
        if best_leaf is None:
            best_leaf = {
                "line": None,
                "score": 0.0,
                "hinge": centre,
                "open_endpoint": p2,
                "closed_endpoint": p1,
                "length": 0.0,
                "leaf_side": 1,
            }
            support1 = find_wall_gap_support(
                lines, centre, p1, tolerance_pt=max(6.0, 0.3 * radius)
            )["support"]
            support2 = find_wall_gap_support(
                lines, centre, p2, tolerance_pt=max(6.0, 0.3 * radius)
            )["support"]
            if support2 > support1:
                best_leaf.update(
                    {"open_endpoint": p1, "closed_endpoint": p2, "leaf_side": self._side(centre, p2, p1)}
                )

        hinge = best_leaf["hinge"]
        closed_endpoint = best_leaf["closed_endpoint"]
        open_endpoint = best_leaf["open_endpoint"]
        opening_segment_pdf = [hinge, closed_endpoint]
        opening_length = point_distance(hinge, closed_endpoint)
        if opening_length <= 1e-6:
            return None

        wall = find_wall_gap_support(
            lines, hinge, closed_endpoint, tolerance_pt=max(6.0, 0.28 * radius)
        )
        wall_support = wall["support"]

        size_fraction = radius / max(diag, 1e-6)
        size_score = 1.0
        if size_fraction < 0.015 or size_fraction > 0.30:
            size_score = 0.3
        sweep_score = max(0.0, 1.0 - abs(hypothesis["sweep_deg"] - 90.0) / 45.0)
        arc_quality = max(0.0, 1.0 - hypothesis["rms"] / hypothesis["rms_limit"])
        leaf_score = 0.0 if leaf_missing else best_leaf["score"]
        raw_score = (
            0.22 * arc_quality
            + 0.12 * sweep_score
            + 0.30 * leaf_score
            + 0.22 * wall_support
            + 0.14 * size_score
        )
        if leaf_missing:
            raw_score *= 0.78
        if raw_score < min_score:
            return None

        primitive_points = [tuple(point) for point in hypothesis["bbox_points"]] if "bbox_points" in hypothesis else []
        arc_bbox = hypothesis["bbox"]
        bbox_pts = [
            (arc_bbox[0], arc_bbox[1]),
            (arc_bbox[2], arc_bbox[3]),
            hinge,
            closed_endpoint,
        ]
        if best_leaf["line"] is not None:
            line = best_leaf["line"]
            bbox_pts.extend([(line.x0, line.y0), (line.x1, line.y1)])
        bbox_pdf = bbox_from_points(bbox_pts)
        bbox_norm = frame.normalise_box(bbox_pdf)
        opening_norm = [
            list(frame.normalise(*hinge)),
            list(frame.normalise(*closed_endpoint)),
        ]
        orientation = segment_angle_deg(
            [[hinge[0], hinge[1]], [closed_endpoint[0], closed_endpoint[1]]]
        )

        supporting = []
        if hypothesis.get("curve") is not None:
            supporting.append(
                normalise_curve_record(hypothesis["curve"], frame, role="swing_arc")
            )
        else:
            for line_id in hypothesis["primitive_ids"]:
                line = next((item for item in lines if item.id == line_id), None)
                if line is not None:
                    supporting.append(normalise_line_record(line, frame, role="arc_polyline"))
        if best_leaf["line"] is not None:
            supporting.append(
                normalise_line_record(best_leaf["line"], frame, role="door_leaf")
            )
        supporting.extend(wall["wall_lines"])

        associated = associate_texts(
            texts,
            bbox_pdf,
            frame,
            radius_pt=max(0.06 * diag, 2.2 * radius),
        )
        evidence = {
            "arc_source": hypothesis["source"],
            "arc_radius_pt": round(radius, 2),
            "arc_sweep_deg": round(hypothesis["sweep_deg"], 2),
            "arc_rms_pt": round(hypothesis["rms"], 3),
            "arc_quality": round(arc_quality, 4),
            "sweep_score": round(sweep_score, 4),
            "leaf_length_pt": round(best_leaf["length"], 2),
            "leaf_score": round(leaf_score, 4),
            "leaf_missing": leaf_missing,
            "hinge_point_pdf": [round(hinge[0], 2), round(hinge[1], 2)],
            "opening_width_pt": round(opening_length, 2),
            "wall_gap_support": round(wall_support, 4),
            "size_fraction_of_region": round(size_fraction, 4),
            "leaf_side": best_leaf["leaf_side"],
            "swing_direction": "cw"
            if self._cross(hinge, closed_endpoint, open_endpoint) < 0
            else "ccw",
            "score_components": {
                "arc_quality": round(arc_quality, 4),
                "sweep": round(sweep_score, 4),
                "leaf": round(leaf_score, 4),
                "wall_gap": round(wall_support, 4),
                "size": round(size_score, 4),
            },
        }
        candidate = make_candidate(
            detector_key=self.key,
            algorithm_version=self.version,
            region=region,
            category="door",
            subtype="single_swing",
            bbox=bbox_norm,
            orientation_deg=orientation,
            opening_segment=opening_norm,
            supporting_primitives=supporting,
            associated_text=associated,
            raw_score=raw_score,
            supporting_evidence=evidence,
            index=len(primitive_points),
        )
        return {
            "candidate": candidate,
            "hinge": hinge,
            "other": closed_endpoint,
            "radius": radius,
            "leaf_side": best_leaf["leaf_side"],
            "opening_angle": orientation,
            "score": raw_score,
        }

    @staticmethod
    def _side(a, b, point) -> int:
        return 1 if GeometricDoorDetector._cross(a, b, point) >= 0 else -1

    @staticmethod
    def _cross(a, b, point) -> float:
        return (b[0] - a[0]) * (point[1] - a[1]) - (b[1] - a[1]) * (point[0] - a[0])

    # ------------------------------------------------------------------
    # Double / mirrored doors
    # ------------------------------------------------------------------
    def _merge_double_doors(self, region, singles: list[dict]) -> list[dict]:
        used: set[int] = set()
        pairs: list[tuple[float, int, int]] = []
        for i in range(len(singles)):
            for j in range(i + 1, len(singles)):
                a, b = singles[i], singles[j]
                if a["candidate"].proposed_subtype != "single_swing":
                    continue
                if b["candidate"].proposed_subtype != "single_swing":
                    continue
                radius_a, radius_b = a["radius"], b["radius"]
                radius_ratio = max(radius_a, radius_b) / max(min(radius_a, radius_b), 1e-6)
                if radius_ratio > 1.35:
                    continue
                meeting_distance = point_distance(a["other"], b["other"])
                if meeting_distance > max(4.0, 0.40 * max(radius_a, radius_b)):
                    continue
                hinge_distance = point_distance(a["hinge"], b["hinge"])
                expected = radius_a + radius_b
                if not (0.65 * expected <= hinge_distance <= 1.35 * expected):
                    continue
                angle_diff = angle_difference_deg(a["opening_angle"], b["opening_angle"])
                if angle_diff > 14.0:
                    continue
                if point_line_distance(b["hinge"], a["hinge"], a["other"]) > max(
                    4.0, 0.25 * max(radius_a, radius_b)
                ):
                    continue
                pair_score = 1.0 - min(1.0, meeting_distance / max(4.0, 0.4 * radius_a)) * 0.5
                pairs.append((pair_score, i, j))
        pairs.sort(reverse=True)
        output = list(singles)
        for _pair_score, i, j in pairs:
            if i in used or j in used:
                continue
            a, b = singles[i], singles[j]
            used.update({i, j})
            subtype = "double_swing" if a["leaf_side"] == b["leaf_side"] else "mirrored_swing"
            frame = region.frame
            full_opening_pdf = [a["hinge"], b["hinge"]]
            bbox_norm = bbox_union(a["candidate"].bbox, b["candidate"].bbox)
            orientation = segment_angle_deg(
                [[a["hinge"][0], a["hinge"][1]], [b["hinge"][0], b["hinge"][1]]]
            )
            supporting = a["candidate"].supporting_primitives + b["candidate"].supporting_primitives
            associated = a["candidate"].associated_text + b["candidate"].associated_text
            score = min(
                1.0,
                max(a["score"], b["score"]) + 0.08 + 0.04 * (1.0 - abs(a["radius"] - b["radius"]) / max(a["radius"], b["radius"])),
            )
            evidence = {
                "paired_arcs": True,
                "arc_radius_pt": [round(a["radius"], 2), round(b["radius"], 2)],
                "leaf_sides": [a["leaf_side"], b["leaf_side"]],
                "meeting_point_pdf": [
                    round((a["other"][0] + b["other"][0]) / 2, 2),
                    round((a["other"][1] + b["other"][1]) / 2, 2),
                ],
                "hinge_separation_pt": round(point_distance(a["hinge"], b["hinge"]), 2),
                "component_scores": [round(a["score"], 4), round(b["score"], 4)],
                "score_components": {"paired_arcs": 0.08},
            }
            merged = make_candidate(
                detector_key=self.key,
                algorithm_version=self.version,
                region=region,
                category="door",
                subtype=subtype,
                bbox=bbox_norm,
                orientation_deg=orientation,
                opening_segment=[
                    list(frame.normalise(*full_opening_pdf[0])),
                    list(frame.normalise(*full_opening_pdf[1])),
                ],
                supporting_primitives=supporting,
                associated_text=associated,
                raw_score=score,
                supporting_evidence=evidence,
                index=0,
            )
            output.append(
                {
                    "candidate": merged,
                    "hinge": a["hinge"],
                    "other": b["hinge"],
                    "radius": max(a["radius"], b["radius"]),
                    "leaf_side": a["leaf_side"],
                    "opening_angle": orientation,
                    "score": score,
                }
            )
        return [item for index, item in enumerate(output) if index not in used]

    # ------------------------------------------------------------------
    # Sliding doors (conservative, no arc)
    # ------------------------------------------------------------------
    def _detect_sliding(
        self,
        region,
        lines: list[Segment],
        texts,
        diag: float,
        min_score: float,
        max_radius: float,
    ) -> list[Candidate]:
        frame = region.frame
        max_len = min(0.24 * diag, 140.0)
        min_len = max(14.0, 0.03 * diag)
        short = [line for line in lines if min_len <= line.length <= max_len]
        short.sort(key=lambda line: -line.length)
        used: set[int] = set()
        candidates: list[Candidate] = []
        decorated = []
        for line in short:
            decorated.append(
                {
                    "line": line,
                    "mid": ((line.x0 + line.x1) / 2, (line.y0 + line.y1) / 2),
                    "angle": segment_angle_deg(line_to_segment(line)),
                    "bbox": [min(line.x0, line.x1), min(line.y0, line.y1), max(line.x0, line.x1), max(line.y0, line.y1)],
                }
            )
        index = SpatialGrid(max_len)
        for row in decorated:
            index.insert(row, row["bbox"])
        for i, seed in enumerate(decorated):
            a = seed["line"]
            if a.id in used:
                continue
            a_start = (a.x0, a.y0)
            a_end = (a.x1, a.y1)
            pre_candidates = []
            x0, y0, x1, y1 = seed["bbox"]
            neighbours = index.query([x0 - max_len, y0 - max_len, x1 + max_len, y1 + max_len])
            for other_index in neighbours:
                if other_index <= i:
                    continue
                other = decorated[other_index]
                b = other["line"]
                if b.id in used:
                    continue
                # Cheap bounding-box proximity filter before geometry work.
                if (
                    other["bbox"][0] > seed["bbox"][2] + max_len
                    or other["bbox"][2] < seed["bbox"][0] - max_len
                    or other["bbox"][1] > seed["bbox"][3] + max_len
                    or other["bbox"][3] < seed["bbox"][1] - max_len
                ):
                    continue
                if angle_difference_deg(seed["angle"], other["angle"]) > 5.0:
                    continue
                offset_b0 = point_line_distance((b.x0, b.y0), a_start, a_end)
                offset_b1 = point_line_distance((b.x1, b.y1), a_start, a_end)
                offset = (offset_b0 + offset_b1) / 2.0
                if not (max(2.0, 0.004 * diag) <= offset <= min(9.0, 0.025 * diag)):
                    continue
                b0 = project_point((b.x0, b.y0), a_start, a_end)
                b1 = project_point((b.x1, b.y1), a_start, a_end)
                low, high = sorted((b0, b1))
                overlap = max(0.0, min(1.0, high) - max(0.0, low))
                min_ratio = overlap * a.length / max(min(a.length, b.length), 1e-6)
                if min_ratio < 0.55:
                    continue
                overlap_width = min_ratio * max(min(a.length, b.length), 1e-6)
                if overlap_width < max(10.0, 0.022 * diag):
                    continue
                # Identical fully-overlapping parallel lines are the two faces
                # of a wall segment, not sliding leaves. Sliding leaves are
                # staggered or partially overlapping.
                a_low, a_high = 0.0, 1.0
                if b.length > 1e-6:
                    b_low_norm, b_high_norm = sorted(
                        (
                            project_point((b.x0, b.y0), a_start, a_end) * a.length / b.length,
                            project_point((b.x1, b.y1), a_start, a_end) * a.length / b.length,
                        )
                    )
                else:
                    b_low_norm, b_high_norm = 0.0, 1.0
                stagger = max(abs(a_low - b_low_norm), abs(a_high - b_high_norm))
                if min_ratio > 0.94 and stagger < 0.08:
                    continue
                if max(a.length, b.length) / max(min(a.length, b.length), 1e-6) > 2.2:
                    continue
                pre = min_ratio + max(0.0, 1.0 - abs(offset - 3.5) / 8.0) * 0.4
                pre_candidates.append((pre, b, low, high, offset, min_ratio))
            if not pre_candidates:
                continue
            pre_candidates.sort(key=lambda item: -item[0])
            best_pair = None
            for pre, b, low, high, offset, min_ratio in pre_candidates[:4]:
                # Use the outside ends of both leaves as the physical opening.
                # Require adjacent jambs rather than remote collinear linework.
                low, high = min(0.0, low), max(1.0, high)
                opening_a = (
                    a_start[0] + (a_end[0] - a_start[0]) * low,
                    a_start[1] + (a_end[1] - a_start[1]) * low,
                )
                opening_b = (
                    a_start[0] + (a_end[0] - a_start[0]) * high,
                    a_start[1] + (a_end[1] - a_start[1]) * high,
                )
                wall = find_wall_gap_support(
                    lines, opening_a, opening_b, tolerance_pt=max(5.0, 0.03 * diag)
                )
                if wall["support"] < 0.85 or not self._has_sliding_jambs(
                    lines, a, b, opening_a, opening_b, offset,
                ):
                    continue
                end_cap = self._end_cap_support(lines, a, b, opening_a, opening_b)
                if end_cap >= 0.5:
                    # Perpendicular end caps indicate a window/frame, not a sliding leaf.
                    continue
                offset_score = max(0.0, 1.0 - abs(offset - 3.5) / 8.0)
                score = (
                    0.30 * min_ratio
                    + 0.34 * wall["support"]
                    + 0.22 * (1.0 - end_cap)
                    + 0.14 * offset_score
                )
                if score < max(0.78, min_score):
                    continue
                if best_pair is None or score > best_pair["score"]:
                    best_pair = {
                        "b": b,
                        "score": score,
                        "opening_a": opening_a,
                        "opening_b": opening_b,
                        "wall": wall,
                        "overlap": min_ratio,
                        "offset": offset,
                        "end_cap": end_cap,
                    }
            if best_pair is None:
                continue
            b = best_pair["b"]
            used.update({a.id, b.id})
            bbox_pdf = bbox_from_points(
                [
                    (a.x0, a.y0),
                    (a.x1, a.y1),
                    (b.x0, b.y0),
                    (b.x1, b.y1),
                ]
            )
            bbox_norm = frame.normalise_box(bbox_pdf)
            opening_norm = [
                list(frame.normalise(*best_pair["opening_a"])),
                list(frame.normalise(*best_pair["opening_b"])),
            ]
            orientation = segment_angle_deg(
                [list(best_pair["opening_a"]), list(best_pair["opening_b"])]
            )
            supporting = [
                normalise_line_record(a, frame, role="sliding_leaf"),
                normalise_line_record(b, frame, role="sliding_leaf"),
            ] + best_pair["wall"]["wall_lines"]
            associated = associate_texts(texts, bbox_pdf, frame, radius_pt=max(0.06 * diag, 20.0))
            evidence = {
                "sliding_pair": True,
                "parallel_offset_pt": round(best_pair["offset"], 2),
                "overlap_ratio": round(best_pair["overlap"], 3),
                "wall_gap_support": round(best_pair["wall"]["support"], 4),
                "end_cap_support": round(best_pair["end_cap"], 4),
                "score_components": {
                    "overlap": round(best_pair["overlap"], 4),
                    "wall_gap": round(best_pair["wall"]["support"], 4),
                    "no_end_caps": round(1.0 - best_pair["end_cap"], 4),
                },
            }
            candidates.append(
                make_candidate(
                    detector_key=self.key,
                    algorithm_version=self.version,
                    region=region,
                    category="door",
                    subtype="sliding",
                    bbox=bbox_norm,
                    orientation_deg=orientation,
                    opening_segment=opening_norm,
                    supporting_primitives=supporting,
                    associated_text=associated,
                    raw_score=best_pair["score"],
                    supporting_evidence=evidence,
                    index=len(candidates),
                )
            )
        return candidates

    @staticmethod
    def _has_sliding_jambs(lines, leaf_a, leaf_b, start, end, depth):
        length = point_distance(start, end)
        tolerance = max(3.0, 1.5 * depth)
        near = tolerance / length
        angle = segment_angle_deg([start, end])
        jambs = set()
        for line in lines:
            if line.id in (leaf_a.id, leaf_b.id) or line.length < length * .18:
                continue
            if angle_difference_deg(angle, line.angle) > 8:
                continue
            if point_line_distance(line.midpoint, start, end) > tolerance:
                continue
            t0, t1 = sorted(project_point(point, start, end) for point in ((line.x0, line.y0), (line.x1, line.y1)))
            if t0 <= -.12 and abs(t1) <= near:
                jambs.add("start")
            if t1 >= 1.12 and abs(t0 - 1) <= near:
                jambs.add("end")
            if len(jambs) == 2:
                return True
        return False

    def _end_cap_support(self, lines, a: Segment, b: Segment, opening_a, opening_b) -> float:
        """Short perpendicular lines near the ends make a window-like frame."""
        length = point_distance(opening_a, opening_b)
        if length <= 1e-6:
            return 0.0
        angle = segment_angle_deg([list(opening_a), list(opening_b)])
        hits = 0
        for line in lines:
            if line.id in (a.id, b.id):
                continue
            if line.length > max(6.0, 0.35 * length):
                continue
            line_angle = segment_angle_deg(line_to_segment(line))
            if abs(angle_difference_deg(angle, line_angle) - 90.0) > 15.0:
                continue
            midpoint = ((line.x0 + line.x1) / 2, (line.y0 + line.y1) / 2)
            if min(
                point_distance(midpoint, opening_a), point_distance(midpoint, opening_b)
            ) <= max(4.0, 0.20 * length):
                hits += 1
        return min(1.0, hits / 2.0)

    def _dedupe_candidates(self, region, candidates: list[Candidate]) -> list[Candidate]:
        from .geometry import bbox_iou

        ordered = sorted(candidates, key=lambda item: -item.raw_score)
        kept: list[Candidate] = []
        for candidate in ordered:
            duplicate = False
            for existing in kept:
                if existing.proposed_subtype == candidate.proposed_subtype:
                    if bbox_iou(existing.bbox, candidate.bbox) >= 0.65:
                        duplicate = True
                        break
                elif (
                    existing.proposed_subtype != "sliding"
                    and candidate.proposed_subtype != "sliding"
                    and bbox_iou(existing.bbox, candidate.bbox) >= 0.80
                ):
                    duplicate = True
                    break
            if not duplicate:
                kept.append(candidate)
        return kept
