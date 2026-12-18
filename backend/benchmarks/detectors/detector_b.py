"""Detector B — geometric window detection (vector).

Finds closely spaced parallel lines inside wall interruptions, verifies frame
geometry and end caps, groups adjacent glazing panels into one window
assembly, and associates nearby window tags/text.
"""
from __future__ import annotations

import math

from grids.detection.primitives import Segment

from .base import BaseDetector, Candidate, DetectorOutput, make_candidate
from .common import (
    associate_texts,
    find_wall_gap_support,
    line_to_segment,
    normalise_line_record,
    segment_angle_deg,
)
from .geometry import (
    angle_difference_deg,
    bbox_from_points,
    bbox_union,
    point_distance,
    point_line_distance,
    project_point,
)


class GeometricWindowDetector(BaseDetector):
    key = "B"
    name = "Geometric window detection"
    version = "1.0"
    categories = ("window",)
    requires = ("vector",)

    def detect(self, region, options: dict | None = None) -> DetectorOutput:
        opts = options or {}
        min_score = float(opts.get("min_score", 0.55))
        min_lines = int(opts.get("min_parallel_lines", 2))
        angle_tolerance = float(opts.get("angle_tolerance_deg", 4.0))
        vector = region.region_vector()
        frame = region.frame
        diag = region.diagonal_pt
        lines = [line for line in vector.lines if line.length >= 2.0]
        diagnostics = {
            "region_lines": len(lines),
            "orientation_clusters": 0,
            "raw_parallel_groups": 0,
            "merged_assemblies": 0,
            "candidates_before_threshold": 0,
        }

        min_len = max(4.0, 0.006 * diag)
        max_len = min(0.34 * diag, 220.0)
        candidate_lines = [
            line for line in lines if min_len <= line.length <= max_len
        ]
        max_spread = max(7.0, 0.018 * diag)
        min_spread = max(0.8, 0.0012 * diag)
        min_width = max(12.0, 0.018 * diag)
        max_width = min(0.34 * diag, 220.0)

        orientation_groups = self._orientation_clusters(candidate_lines, angle_tolerance)
        diagnostics["orientation_clusters"] = len(orientation_groups)

        raw_groups: list[dict] = []
        for group_lines, ref_angle in orientation_groups:
            raw_groups.extend(
                self._parallel_groups(
                    group_lines,
                    ref_angle,
                    max_spread=max_spread,
                    min_spread=min_spread,
                    min_width=min_width,
                    max_width=max_width,
                    min_lines=min_lines,
                )
            )
        diagnostics["raw_parallel_groups"] = len(raw_groups)
        merged = self._merge_assemblies(raw_groups, angle_tolerance)
        diagnostics["merged_assemblies"] = len(merged)

        candidates: list[Candidate] = []
        for index, assembly in enumerate(merged):
            candidate = self._candidate_from_assembly(
                region,
                assembly,
                lines,
                vector.texts,
                diag,
                min_score,
                max_spread,
            )
            if candidate is None:
                continue
            diagnostics["candidates_before_threshold"] += 1
            candidates.append(candidate)

        candidates.sort(key=lambda item: -item.raw_score)
        # Suppress overlapping duplicate assemblies of the same category.
        kept: list[Candidate] = []
        from .geometry import bbox_centre, bbox_iou, point_distance

        for candidate in candidates:
            duplicate = False
            for existing in kept:
                if bbox_iou(candidate.bbox, existing.bbox) >= 0.5:
                    duplicate = True
                    break
                scale = max(
                    existing.bbox[2] - existing.bbox[0],
                    existing.bbox[3] - existing.bbox[1],
                    candidate.bbox[2] - candidate.bbox[0],
                    candidate.bbox[3] - candidate.bbox[1],
                )
                cx, cy = bbox_centre(candidate.bbox)
                ex, ey = bbox_centre(existing.bbox)
                angle_diff = angle_difference_deg(
                    candidate.orientation_deg or 0.0, existing.orientation_deg or 0.0
                )
                if scale > 0 and point_distance((cx, cy), (ex, ey)) <= 0.30 * scale and angle_diff <= 12.0:
                    duplicate = True
                    break
            if duplicate:
                continue
            kept.append(candidate)
        return DetectorOutput(
            detector_key=self.key,
            algorithm_version=self.version,
            candidates=kept,
            diagnostics=diagnostics,
        )

    def _orientation_clusters(self, lines: list[Segment], tolerance: float):
        ordered = sorted(lines, key=lambda line: -line.length)
        clusters: list[dict] = []
        for line in ordered:
            angle = segment_angle_deg(line_to_segment(line))
            placed = False
            for cluster in clusters:
                if angle_difference_deg(angle, cluster["angle"]) <= tolerance:
                    cluster["lines"].append(line)
                    placed = True
                    break
            if not placed:
                clusters.append({"angle": angle, "lines": [line]})
        # Recompute weighted mean angle per cluster (undirected).
        result = []
        for cluster in clusters:
            lines_in = cluster["lines"]
            if len(lines_in) < 2:
                continue
            x = sum(
                line.length * math.cos(math.radians(2 * segment_angle_deg(line_to_segment(line))))
                for line in lines_in
            )
            y = sum(
                line.length * math.sin(math.radians(2 * segment_angle_deg(line_to_segment(line))))
                for line in lines_in
            )
            angle = (math.degrees(math.atan2(y, x)) / 2.0) % 180.0 if (x or y) else cluster["angle"]
            result.append((lines_in, angle))
        return result

    def _parallel_groups(
        self,
        lines: list[Segment],
        ref_angle: float,
        *,
        max_spread: float,
        min_spread: float,
        min_width: float,
        max_width: float,
        min_lines: int,
    ) -> list[dict]:
        rad = math.radians(ref_angle)
        ux, uy = math.cos(rad), math.sin(rad)
        nx, ny = -uy, ux

        def along(point):
            return point[0] * ux + point[1] * uy

        def perp(point):
            return point[0] * nx + point[1] * ny

        decorated = []
        for line in lines:
            a, b = (line.x0, line.y0), (line.x1, line.y1)
            p0, p1 = perp(a), perp(b)
            a0, a1 = along(a), along(b)
            low, high = sorted((a0, a1))
            decorated.append(
                {
                    "line": line,
                    "offset": (p0 + p1) / 2.0,
                    "start": low,
                    "end": high,
                    "length": high - low,
                }
            )
        decorated.sort(key=lambda item: item["offset"])
        groups: list[dict] = []
        seen: set[tuple[int, ...]] = set()
        n = len(decorated)
        for i in range(n):
            seed = decorated[i]
            members = [seed]
            for j in range(i + 1, n):
                other = decorated[j]
                if other["offset"] - seed["offset"] > max_spread:
                    break
                overlap = max(0.0, min(seed["end"], other["end"]) - max(seed["start"], other["start"]))
                if overlap < 0.45 * min(seed["length"], other["length"]):
                    continue
                # Reject lines that are nearly the same segment (duplicates).
                if other["offset"] - seed["offset"] < 0.15:
                    continue
                members.append(other)
            if len(members) < min_lines or len(members) > 5:
                continue
            key = tuple(sorted(item["line"].id for item in members))
            if key in seen:
                continue
            seen.add(key)
            span_start = min(item["start"] for item in members)
            span_end = max(item["end"] for item in members)
            width = span_end - span_start
            if not (min_width <= width <= max_width):
                continue
            offsets = [item["offset"] for item in members]
            spread = max(offsets) - min(offsets)
            if spread < min_spread:
                continue
            if spread / max(width, 1e-6) > 0.18:
                continue
            # Parallel lines must cover most of the assembly span.
            coverage = sum(
                max(0.0, min(span_end, item["end"]) - max(span_start, item["start"]))
                for item in members
            ) / max(width * len(members), 1e-6)
            if coverage < 0.45:
                continue
            groups.append(
                {
                    "angle": ref_angle,
                    "lines": [item["line"] for item in members],
                    "start": span_start,
                    "end": span_end,
                    "offset_min": min(offsets),
                    "offset_max": max(offsets),
                    "offset_mid": (min(offsets) + max(offsets)) / 2.0,
                    "width": width,
                    "spread": spread,
                    "coverage": coverage,
                    "u": (ux, uy),
                    "n": (nx, ny),
                }
            )
        return groups

    def _merge_assemblies(self, groups: list[dict], angle_tolerance: float) -> list[dict]:
        """Merge adjacent collinear glazing panels into one window assembly."""
        if not groups:
            return []
        # Union-find over groups with similar orientation, offset band and
        # touching/overlapping spans.
        n = len(groups)
        parent = list(range(n))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for i in range(n):
            for j in range(i + 1, n):
                a, b = groups[i], groups[j]
                if angle_difference_deg(a["angle"], b["angle"]) > angle_tolerance:
                    continue
                # Compare offsets in a common frame (a's).
                rad = math.radians(a["angle"])
                ux, uy = math.cos(rad), math.sin(rad)
                nx, ny = -uy, ux
                # Project b's representative line onto a's normal.
                line_b = b["lines"][0]
                b_offset = ((line_b.x0 + line_b.x1) / 2) * nx + ((line_b.y0 + line_b.y1) / 2) * ny
                tolerance_offset = max(3.0, 0.5 * max(a["spread"], b["spread"]))
                if abs(b_offset - a["offset_mid"]) > tolerance_offset:
                    continue
                if abs(a["spread"] - b["spread"]) > 0.20 * max(a["spread"], b["spread"]):
                    continue
                # Only glazing panels with the same frame structure join;
                # two-line wall runs must never be merged into a window.
                if len(a["lines"]) != len(b["lines"]):
                    continue
                # Project b's span onto a's axis.
                corners_b = [
                    (line.x0, line.y0) for line in b["lines"]
                ] + [(line.x1, line.y1) for line in b["lines"]]
                b_along = [x * ux + y * uy for x, y in corners_b]
                b_low, b_high = min(b_along), max(b_along)
                gap = max(a["start"], b_low) - min(a["end"], b_high)
                if gap > max(0.75, 0.02 * max(a["width"], b["width"])):
                    continue
                # Ensure the merged span is not implausibly long (two separate
                # windows far apart on the same wall must stay separate).
                merged_width = max(a["end"], b_high) - min(a["start"], b_low)
                if merged_width > max(a["width"], b["width"]) * 1.5:
                    continue
                union(i, j)
        clusters: dict[int, list[dict]] = {}
        for index, group in enumerate(groups):
            clusters.setdefault(find(index), []).append(group)
        merged = []
        for members in clusters.values():
            if len(members) == 1:
                merged.append(members[0])
                continue
            # Merge using the longest member's orientation frame.
            reference = max(members, key=lambda item: item["width"])
            rad = math.radians(reference["angle"])
            ux, uy = math.cos(rad), math.sin(rad)
            nx, ny = -uy, ux
            all_lines = []
            for member in members:
                all_lines.extend(member["lines"])
            offsets = []
            alongs = []
            for line in all_lines:
                for point in ((line.x0, line.y0), (line.x1, line.y1)):
                    offsets.append(point[0] * nx + point[1] * ny)
                    alongs.append(point[0] * ux + point[1] * uy)
            merged.append(
                {
                    "angle": reference["angle"],
                    "lines": all_lines,
                    "start": min(alongs),
                    "end": max(alongs),
                    "offset_min": min(offsets),
                    "offset_max": max(offsets),
                    "offset_mid": (min(offsets) + max(offsets)) / 2.0,
                    "width": max(alongs) - min(alongs),
                    "spread": max(offsets) - min(offsets),
                    "coverage": max(member["coverage"] for member in members),
                    "u": (ux, uy),
                    "n": (nx, ny),
                    "panel_count": len(members),
                }
            )
        return merged

    def _end_cap_support(
        self, all_lines: list[Segment], assembly: dict, endpoints: list[tuple[float, float]], width: float, spread: float
    ) -> tuple[float, list[Segment]]:
        angle = assembly["angle"]
        line_ids = {line.id for line in assembly["lines"]}
        caps: list[Segment] = []
        ends_covered = set()
        tolerance = max(4.0, 0.35 * spread, 0.12 * width)
        max_cap_length = max(8.0, 1.8 * spread + 2.0)
        for line in all_lines:
            if line.id in line_ids or line.length > max_cap_length:
                continue
            line_angle = segment_angle_deg(line_to_segment(line))
            if abs(angle_difference_deg(angle, line_angle) - 90.0) > 18.0:
                continue
            midpoint = ((line.x0 + line.x1) / 2, (line.y0 + line.y1) / 2)
            for index, endpoint in enumerate(endpoints):
                if point_distance(midpoint, endpoint) <= tolerance:
                    if line not in caps:
                        caps.append(line)
                    ends_covered.add(index)
        return len(ends_covered) / 2.0, caps

    def _candidate_from_assembly(
        self,
        region,
        assembly: dict,
        all_lines: list[Segment],
        texts,
        diag: float,
        min_score: float,
        max_spread: float,
    ) -> Candidate | None:
        frame = region.frame
        ux, uy = assembly["u"]
        nx, ny = assembly["n"]
        mid_offset = assembly["offset_mid"]
        start = assembly["start"]
        end = assembly["end"]
        width = assembly["width"]
        if width <= 1e-6:
            return None
        point_a = (start * ux + mid_offset * nx, start * uy + mid_offset * ny)
        point_b = (end * ux + mid_offset * nx, end * uy + mid_offset * ny)
        line_angle = assembly["angle"]
        wall = find_wall_gap_support(
            all_lines, point_a, point_b, tolerance_pt=max(6.0, 0.03 * diag)
        )
        end_cap_support, caps = self._end_cap_support(
            all_lines, assembly, [point_a, point_b], width, assembly["spread"]
        )
        # Count perpendicular dividers (mullions) inside the assembly span.
        mullions = []
        frame_ids = {item.id for item in assembly["lines"]}
        for line in all_lines:
            if line.id in frame_ids:
                continue
            if line.length > max(10.0, 2.2 * assembly["spread"] + 3.0):
                continue
            if abs(angle_difference_deg(line_angle, segment_angle_deg(line_to_segment(line))) - 90.0) > 18.0:
                continue
            midpoint = ((line.x0 + line.x1) / 2, (line.y0 + line.y1) / 2)
            along = midpoint[0] * ux + midpoint[1] * uy
            perp = midpoint[0] * nx + midpoint[1] * ny
            if (
                start + 0.12 * width < along < end - 0.12 * width
                and abs(perp - mid_offset) <= assembly["spread"] + 2.0
            ):
                mullions.append(line)
        line_count = len(assembly["lines"])
        parallel_support = min(1.0, 0.35 + 0.22 * line_count)
        spacing = assembly["spread"] / max(line_count - 1, 1)
        size_fraction = width / max(diag, 1e-6)
        size_score = 1.0 if 0.015 <= size_fraction <= 0.42 else 0.35
        coverage_score = min(1.0, max(0.0, (assembly["coverage"] - 0.4) / 0.6))
        frame_score = min(1.0, 0.55 * end_cap_support + 0.45 * (1.0 if mullions else 0.0))
        wall_support = wall["support"]
        raw_score = (
            0.26 * parallel_support
            + 0.18 * wall_support
            + 0.16 * end_cap_support
            + 0.12 * coverage_score
            + 0.14 * frame_score
            + 0.14 * size_score
        )
        # A wall-face pair with no end caps, no mullions and no wall break is
        # usually just a wall; require some window-like evidence.
        if wall_support < 0.45:
            return None
        if end_cap_support < 0.5 and not (len(mullions) >= 1 and line_count >= 3):
            return None
        if line_count > 5:
            return None
        if raw_score < min_score:
            return None

        # Bound the candidate by local frame evidence only: the glazing lines,
        # end caps and mullions. Wall continuation lines are context evidence,
        # never part of the window's own bounding box.
        bbox_points = [(point_a[0], point_a[1]), (point_b[0], point_b[1])]
        for line in assembly["lines"] + caps + mullions:
            bbox_points.extend([(line.x0, line.y0), (line.x1, line.y1)])
        bbox_pdf = bbox_from_points(bbox_points)
        bbox_norm = frame.normalise_box(bbox_pdf)
        opening_norm = [
            list(frame.normalise(*point_a)),
            list(frame.normalise(*point_b)),
        ]
        associated = associate_texts(texts, bbox_pdf, frame, radius_pt=max(0.05 * diag, 18.0))
        has_window_tag = any(
            item.get("tag_kind") == "window" and item.get("text", "").strip().upper().startswith("W")
            for item in associated
        )
        if has_window_tag:
            raw_score = min(1.0, raw_score + 0.04)

        supporting = [
            normalise_line_record(line, frame, role="window_frame")
            for line in assembly["lines"]
        ]
        supporting.extend(normalise_line_record(line, frame, role="end_cap") for line in caps)
        supporting.extend(normalise_line_record(line, frame, role="mullion") for line in mullions)
        supporting.extend(wall["wall_lines"])

        subtype = (
            "multi_panel"
            if line_count >= 4 or mullions or assembly.get("panel_count", 1) > 1
            else "window_assembly"
        )
        evidence = {
            "parallel_line_count": line_count,
            "panel_count": int(assembly.get("panel_count", 1)),
            "spacing_pt": round(spacing, 2),
            "frame_spread_pt": round(assembly["spread"], 2),
            "opening_width_pt": round(width, 2),
            "end_cap_support": round(end_cap_support, 4),
            "mullion_count": len(mullions),
            "wall_gap_support": round(wall_support, 4),
            "coverage": round(assembly["coverage"], 4),
            "size_fraction_of_region": round(size_fraction, 4),
            "window_tag_associated": has_window_tag,
            "bbox_bounded_by": "local_frame_evidence",
            "score_components": {
                "parallel": round(parallel_support, 4),
                "wall_gap": round(wall_support, 4),
                "end_caps": round(end_cap_support, 4),
                "coverage": round(coverage_score, 4),
                "frame": round(frame_score, 4),
                "size": round(size_score, 4),
            },
        }
        return make_candidate(
            detector_key=self.key,
            algorithm_version=self.version,
            region=region,
            category="window",
            subtype=subtype,
            bbox=bbox_norm,
            orientation_deg=line_angle,
            opening_segment=opening_norm,
            supporting_primitives=supporting,
            associated_text=associated,
            raw_score=raw_score,
            supporting_evidence=evidence,
            index=0,
        )
