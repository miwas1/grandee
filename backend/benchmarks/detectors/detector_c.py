"""Detector C — vector symbol matching.

Matches local primitive clusters against normalised door/window templates.
Each cluster is translated to a canonical origin, rotated to align its primary
axis, reflected to a canonical side and scaled by its characteristic size, so
rotated, translated, reflected and scaled symbols compare with the same
template. A spatial hash grid limits comparisons to nearby primitives.
"""
from __future__ import annotations

import math

from grids.detection.primitives import Segment

from .base import BaseDetector, Candidate, DetectorOutput, make_candidate
from .common import (
    associate_texts,
    find_wall_gap_support,
    line_to_segment,
    normalise_curve_record,
    normalise_line_record,
    segment_angle_deg,
)
from .geometry import (
    angle_difference_deg,
    bbox_from_points,
    bbox_union,
    canonicalize_points,
    fit_circle,
    point_distance,
    point_line_distance,
    project_point,
)
from .spatial import SpatialGrid

TEMPLATES = {
    "door_single_swing_v1": {
        "leaf_length": (0.65, 1.35),
        "hinge_distance": (0.0, 0.22),
        "arc_endpoint_error": (0.0, 0.25),
        "sweep_deg": (65.0, 115.0),
    },
    "window_assembly_v1": {
        "min_parallel_lines": 2,
        "max_lines": 6,
        "spread_over_width": (0.015, 0.22),
        "coverage": (0.55, 1.0),
    },
}


class VectorSymbolMatcher(BaseDetector):
    key = "C"
    name = "Vector symbol matching"
    version = "1.0"
    categories = ("door", "window")
    requires = ("vector",)

    def detect(self, region, options: dict | None = None) -> DetectorOutput:
        opts = options or {}
        min_score = float(opts.get("min_score", 0.55))
        vector = region.region_vector()
        frame = region.frame
        diag = region.diagonal_pt
        lines = [line for line in vector.lines if line.length >= 2.0]
        diagnostics = {
            "region_lines": len(lines),
            "region_curves": len(vector.curves),
            "grid_cells_used": 0,
            "door_template_matches": 0,
            "window_template_matches": 0,
            "comparisons": 0,
        }

        cell_size = max(18.0, 0.05 * diag)
        line_grid = SpatialGrid(cell_size)
        for line in lines:
            line_grid.insert(line, [min(line.x0, line.x1), min(line.y0, line.y1), max(line.x0, line.x1), max(line.y0, line.y1)])
        diagnostics["grid_cells_used"] = len(line_grid.cells)

        candidates: list[Candidate] = []
        door_candidates = self._match_doors(
            region, vector, lines, line_grid, diag, min_score, diagnostics
        )
        candidates.extend(door_candidates)
        candidates.extend(
            self._match_windows(region, lines, vector.texts, diag, min_score, diagnostics, cell_size)
        )
        candidates.sort(key=lambda item: -item.raw_score)
        from .geometry import bbox_centre, bbox_iou, point_distance

        kept: list[Candidate] = []
        for candidate in candidates:
            duplicate = False
            for existing in kept:
                if existing.entity_category != candidate.entity_category:
                    continue
                if bbox_iou(existing.bbox, candidate.bbox) >= 0.5:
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

    # ------------------------------------------------------------------
    # Door template matching
    # ------------------------------------------------------------------
    def _match_doors(self, region, vector, lines, line_grid, diag, min_score, diagnostics):
        frame = region.frame
        min_radius = max(5.0, 0.018 * diag)
        max_radius = min(220.0, 0.22 * diag)
        template = TEMPLATES["door_single_swing_v1"]
        matches: list[dict] = []
        for curve in vector.curves:
            if len(curve.points) < 4:
                continue
            fit = fit_circle(curve.points)
            if fit is None:
                continue
            radius = fit["radius"]
            if not (min_radius <= radius <= max_radius):
                continue
            if not (template["sweep_deg"][0] <= fit["sweep_deg"] <= template["sweep_deg"][1]):
                continue
            if fit["rms"] > max(1.8, 0.10 * radius):
                continue
            if curve.chord / max(curve.length, 1e-6) > 0.985:
                continue
            centre = fit["centre"]
            p1, p2 = fit["start_point"], fit["end_point"]
            query_box = [
                centre[0] - 2.2 * radius,
                centre[1] - 2.2 * radius,
                centre[0] + 2.2 * radius,
                centre[1] + 2.2 * radius,
            ]
            nearby = line_grid.query_items(query_box)
            if not nearby:
                continue
            best = None
            for line in nearby:
                diagnostics["comparisons"] += 1
                for hinge_end, far_end in (
                    ((line.x0, line.y0), (line.x1, line.y1)),
                    ((line.x1, line.y1), (line.x0, line.y0)),
                ):
                    hinge_distance = point_distance(hinge_end, centre) / max(radius, 1e-6)
                    if hinge_distance > template["hinge_distance"][1]:
                        continue
                    leaf_length = point_distance(hinge_end, far_end) / max(radius, 1e-6)
                    if not (template["leaf_length"][0] <= leaf_length <= template["leaf_length"][1]):
                        continue
                    for open_endpoint, closed_endpoint in ((p1, p2), (p2, p1)):
                        endpoint_error = point_distance(far_end, open_endpoint) / max(radius, 1e-6)
                        if endpoint_error > template["arc_endpoint_error"][1]:
                            continue
                        # Canonical signature: hinge at origin, closed endpoint
                        # on +x, open endpoint on +y (after reflection).
                        closed_vector = (
                            closed_endpoint[0] - centre[0],
                            closed_endpoint[1] - centre[1],
                        )
                        closed_angle = math.degrees(math.atan2(closed_vector[1], closed_vector[0]))
                        canon_line = canonicalize_points(
                            [hinge_end, far_end], centre, closed_angle, radius
                        )
                        canon_arc = canonicalize_points(
                            [open_endpoint, closed_endpoint], centre, closed_angle, radius
                        )
                        if canon_arc[0][1] < 0:
                            canon_line = [(x, -y) for x, y in canon_line]
                            canon_arc = [(x, -y) for x, y in canon_arc]
                            reflected = True
                        else:
                            reflected = False
                        # Template descriptor distance (all quantities normalised).
                        d_leaf = abs(canon_line[1][0] - 0.0) + abs(abs(canon_line[1][1]) - 1.0)
                        d_hinge = abs(canon_line[0][0]) + abs(canon_line[0][1])
                        d_arc = abs(canon_arc[0][0]) + abs(abs(canon_arc[0][1]) - 1.0)
                        d_arc_closed = abs(canon_arc[1][0] - 1.0) + abs(canon_arc[1][1])
                        signature_distance = 0.35 * d_leaf + 0.25 * d_hinge + 0.25 * d_arc + 0.15 * d_arc_closed
                        # Weight endpoint/leaf deviations as soft template score.
                        score = (
                            0.30 * max(0.0, 1.0 - abs(leaf_length - 1.0) / 0.45)
                            + 0.25 * max(0.0, 1.0 - hinge_distance / 0.22)
                            + 0.25 * max(0.0, 1.0 - endpoint_error / 0.25)
                            + 0.20 * max(0.0, 1.0 - signature_distance / 1.5)
                        )
                        wall = find_wall_gap_support(
                            lines, centre, closed_endpoint, tolerance_pt=max(6.0, 0.28 * radius)
                        )
                        score = 0.82 * score + 0.18 * wall["support"]
                        if best is None or score > best["score"]:
                            best = {
                                "score": score,
                                "line": line,
                                "hinge": centre,
                                "open_endpoint": open_endpoint,
                                "closed_endpoint": closed_endpoint,
                                "radius": radius,
                                "signature_distance": signature_distance,
                                "reflected": reflected,
                                "wall": wall,
                                "leaf_length_ratio": leaf_length,
                                "hinge_distance_ratio": hinge_distance,
                                "endpoint_error_ratio": endpoint_error,
                                "canonical_line": canon_line,
                                "canonical_arc": canon_arc,
                                "sweep": fit["sweep_deg"],
                                "rms": fit["rms"],
                            }
            if best is None:
                continue
            if best["score"] < min_score:
                continue
            diagnostics["door_template_matches"] += 1
            candidates = self._door_candidate(region, curve, best, vector.texts, diag)
            if candidates is not None:
                matches.append(
                    {
                        "candidate": candidates,
                        "hinge": best["hinge"],
                        "other": best["closed_endpoint"],
                        "radius": best["radius"],
                        "score": best["score"],
                        "leaf_side": 1
                        if (best["closed_endpoint"][0] - best["hinge"][0])
                        * (best["open_endpoint"][1] - best["hinge"][1])
                        - (best["closed_endpoint"][1] - best["hinge"][1])
                        * (best["open_endpoint"][0] - best["hinge"][0])
                        >= 0
                        else -1,
                        "opening_angle": segment_angle_deg(
                            [[best["hinge"][0], best["hinge"][1]], [best["closed_endpoint"][0], best["closed_endpoint"][1]]]
                        ),
                    }
                )
        # Double/mirrored template pairing.
        matches = self._merge_pairs(region, matches)
        return [item["candidate"] for item in matches]

    def _door_candidate(self, region, curve, best, texts, diag):
        frame = region.frame
        hinge = best["hinge"]
        closed_endpoint = best["closed_endpoint"]
        opening_segment_pdf = [hinge, closed_endpoint]
        opening_length = point_distance(hinge, closed_endpoint)
        if opening_length <= 1e-6:
            return None
        bbox_pdf = bbox_from_points(
            [
                (curve.bbox[0], curve.bbox[1]),
                (curve.bbox[2], curve.bbox[3]),
                hinge,
                closed_endpoint,
                (best["line"].x0, best["line"].y0),
                (best["line"].x1, best["line"].y1),
            ]
        )
        bbox_norm = frame.normalise_box(bbox_pdf)
        opening_norm = [
            list(frame.normalise(*hinge)),
            list(frame.normalise(*closed_endpoint)),
        ]
        supporting = [
            normalise_curve_record(curve, frame, role="template_arc"),
            normalise_line_record(best["line"], frame, role="template_leaf"),
        ] + best["wall"]["wall_lines"]
        associated = associate_texts(
            texts, bbox_pdf, frame, radius_pt=max(0.06 * diag, 2.2 * best["radius"])
        )
        evidence = {
            "template": "door_single_swing_v1",
            "template_version": "1.0",
            "signature_distance": round(best["signature_distance"], 4),
            "reflected": best["reflected"],
            "canonical_line": [[round(x, 4), round(y, 4)] for x, y in best["canonical_line"]],
            "canonical_arc": [[round(x, 4), round(y, 4)] for x, y in best["canonical_arc"]],
            "arc_radius_pt": round(best["radius"], 2),
            "arc_sweep_deg": round(best["sweep"], 2),
            "arc_rms_pt": round(best["rms"], 3),
            "leaf_length_ratio": round(best["leaf_length_ratio"], 3),
            "hinge_distance_ratio": round(best["hinge_distance_ratio"], 3),
            "endpoint_error_ratio": round(best["endpoint_error_ratio"], 3),
            "wall_gap_support": round(best["wall"]["support"], 4),
            "score_components": {"template_match": round(best["score"], 4)},
        }
        return make_candidate(
            detector_key=self.key,
            algorithm_version=self.version,
            region=region,
            category="door",
            subtype="single_swing",
            bbox=bbox_norm,
            orientation_deg=segment_angle_deg(
                [[hinge[0], hinge[1]], [closed_endpoint[0], closed_endpoint[1]]]
            ),
            opening_segment=opening_norm,
            supporting_primitives=supporting,
            associated_text=associated,
            raw_score=best["score"],
            supporting_evidence=evidence,
            index=0,
        )

    def _merge_pairs(self, region, matches):
        if len(matches) < 2:
            return matches
        used: set[int] = set()
        pairs = []
        for i in range(len(matches)):
            for j in range(i + 1, len(matches)):
                a, b = matches[i], matches[j]
                ra, rb = a["radius"], b["radius"]
                if max(ra, rb) / max(min(ra, rb), 1e-6) > 1.35:
                    continue
                if point_distance(a["other"], b["other"]) > max(4.0, 0.4 * max(ra, rb)):
                    continue
                hinge_dist = point_distance(a["hinge"], b["hinge"])
                if not (0.65 * (ra + rb) <= hinge_dist <= 1.35 * (ra + rb)):
                    continue
                if angle_difference_deg(a["opening_angle"], b["opening_angle"]) > 14.0:
                    continue
                if point_line_distance(b["hinge"], a["hinge"], a["other"]) > max(4.0, 0.25 * max(ra, rb)):
                    continue
                pairs.append((1.0 - point_distance(a["other"], b["other"]) / max(4.0, 0.4 * ra), i, j))
        pairs.sort(reverse=True)
        output = list(matches)
        for _score, i, j in pairs:
            if i in used or j in used:
                continue
            a, b = matches[i], matches[j]
            used.update({i, j})
            frame = region.frame
            subtype = "double_swing" if a["leaf_side"] == b["leaf_side"] else "mirrored_swing"
            bbox_norm = bbox_union(a["candidate"].bbox, b["candidate"].bbox)
            supporting = a["candidate"].supporting_primitives + b["candidate"].supporting_primitives
            associated = a["candidate"].associated_text + b["candidate"].associated_text
            score = min(1.0, max(a["score"], b["score"]) + 0.08)
            evidence = {
                "template": "door_double_swing_v1" if subtype == "double_swing" else "door_mirrored_swing_v1",
                "paired_arcs": True,
                "arc_radius_pt": [round(a["radius"], 2), round(b["radius"], 2)],
                "leaf_sides": [a["leaf_side"], b["leaf_side"]],
                "component_scores": [round(a["score"], 4), round(b["score"], 4)],
            }
            merged = make_candidate(
                detector_key=self.key,
                algorithm_version=self.version,
                region=region,
                category="door",
                subtype=subtype,
                bbox=bbox_norm,
                orientation_deg=segment_angle_deg(
                    [[a["hinge"][0], a["hinge"][1]], [b["hinge"][0], b["hinge"][1]]]
                ),
                opening_segment=[
                    list(frame.normalise(*a["hinge"])),
                    list(frame.normalise(*b["hinge"])),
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
                    "score": score,
                    "leaf_side": a["leaf_side"],
                    "opening_angle": segment_angle_deg(
                        [[a["hinge"][0], a["hinge"][1]], [b["hinge"][0], b["hinge"][1]]]
                    ),
                }
            )
        return [item for index, item in enumerate(output) if index not in used]

    # ------------------------------------------------------------------
    # Window template matching
    # ------------------------------------------------------------------
    def _match_windows(self, region, lines, texts, diag, min_score, diagnostics, cell_size):
        frame = region.frame
        template = TEMPLATES["window_assembly_v1"]
        min_len = max(4.0, 0.006 * diag)
        max_len = min(0.34 * diag, 220.0)
        candidate_lines = [line for line in lines if min_len <= line.length <= max_len]
        grid = SpatialGrid(cell_size)
        for line in candidate_lines:
            grid.insert(
                line,
                [
                    min(line.x0, line.x1),
                    min(line.y0, line.y1),
                    max(line.x0, line.x1),
                    max(line.y0, line.y1),
                ],
            )
        max_spread = max(7.0, 0.018 * diag)
        seen_groups: set[tuple[int, ...]] = set()
        groups: list[dict] = []
        for line in candidate_lines:
            angle = segment_angle_deg(line_to_segment(line))
            rad = math.radians(angle)
            ux, uy = math.cos(rad), math.sin(rad)
            nx, ny = -uy, ux
            box = [
                min(line.x0, line.x1) - max_spread * 1.5,
                min(line.y0, line.y1) - max_spread * 1.5,
                max(line.x0, line.x1) + max_spread * 1.5,
                max(line.y0, line.y1) + max_spread * 1.5,
            ]
            nearby = grid.query_items(box)
            diagnostics["comparisons"] += len(nearby)
            members = [line]
            offsets = [((line.x0 + line.x1) / 2) * nx + ((line.y0 + line.y1) / 2) * ny]
            seed_offset = offsets[0]
            seed_along = sorted((line.x0 * ux + line.y0 * uy, line.x1 * ux + line.y1 * uy))
            for other in nearby:
                if other.id == line.id:
                    continue
                other_angle = segment_angle_deg(line_to_segment(other))
                if angle_difference_deg(angle, other_angle) > 4.0:
                    continue
                other_offset = ((other.x0 + other.x1) / 2) * nx + ((other.y0 + other.y1) / 2) * ny
                if abs(other_offset - seed_offset) > max_spread or abs(other_offset - seed_offset) < 0.2:
                    continue
                other_along = sorted((other.x0 * ux + other.y0 * uy, other.x1 * ux + other.y1 * uy))
                overlap = max(0.0, min(seed_along[1], other_along[1]) - max(seed_along[0], other_along[0]))
                if overlap < 0.45 * min(line.length, other.length):
                    continue
                members.append(other)
                offsets.append(other_offset)
            if len(members) < template["min_parallel_lines"] or len(members) > template["max_lines"]:
                continue
            key = tuple(sorted(item.id for item in members))
            if key in seen_groups:
                continue
            seen_groups.add(key)
            # Canonicalise into a local frame and build the descriptor.
            along_values = []
            for member in members:
                along_values.extend([member.x0 * ux + member.y0 * uy, member.x1 * ux + member.y1 * uy])
            start, end = min(along_values), max(along_values)
            width = end - start
            if width <= max(12.0, 0.02 * diag) or width > min(0.34 * diag, 220.0):
                continue
            spread = max(offsets) - min(offsets)
            spread_ratio = spread / max(width, 1e-6)
            if not (
                template["spread_over_width"][0]
                <= spread_ratio
                <= template["spread_over_width"][1]
            ):
                continue
            if spread / max(len(members) - 1, 1) < max(0.8, 0.0012 * diag):
                continue
            # Coverage and end-cap signature.
            coverage_sum = 0.0
            for member in members:
                m0, m1 = sorted((member.x0 * ux + member.y0 * uy, member.x1 * ux + member.y1 * uy))
                coverage_sum += max(0.0, min(end, m1) - max(start, m0))
            coverage = coverage_sum / max(width * len(members), 1e-6)
            if not (template["coverage"][0] <= coverage <= template["coverage"][1]):
                continue
            # End caps / mullions using nearby perpendicular short lines.
            caps = 0
            mullions = 0
            ends = [
                (start * ux + ((min(offsets) + max(offsets)) / 2) * nx, start * uy + ((min(offsets) + max(offsets)) / 2) * ny),
                (end * ux + ((min(offsets) + max(offsets)) / 2) * nx, end * uy + ((min(offsets) + max(offsets)) / 2) * ny),
            ]
            cap_tolerance = max(4.0, 0.4 * spread, 0.12 * width)
            for other in lines:
                if other.id in {m.id for m in members}:
                    continue
                other_angle = segment_angle_deg(line_to_segment(other))
                if abs(angle_difference_deg(angle, other_angle) - 90.0) > 18.0:
                    continue
                if other.length > max(10.0, 2.2 * spread + 4.0):
                    continue
                mid = ((other.x0 + other.x1) / 2, (other.y0 + other.y1) / 2)
                if min(point_distance(mid, ends[0]), point_distance(mid, ends[1])) <= cap_tolerance:
                    caps += 1
                    continue
                along = mid[0] * ux + mid[1] * uy
                perp = mid[0] * nx + mid[1] * ny
                if (
                    start + 0.12 * width < along < end - 0.12 * width
                    and abs(perp - (min(offsets) + max(offsets)) / 2) <= spread + 2.0
                ):
                    mullions += 1
            end_cap_support = min(1.0, caps / 2.0)
            # Template distance combines normalised spacing, coverage, line
            # count and frame evidence.
            line_count_score = min(1.0, 0.35 + 0.22 * len(members))
            spacing_regularity = 1.0
            if len(offsets) > 2:
                sorted_offsets = sorted(offsets)
                gaps = [sorted_offsets[k + 1] - sorted_offsets[k] for k in range(len(sorted_offsets) - 1)]
                mean_gap = sum(gaps) / len(gaps)
                if mean_gap > 1e-6:
                    variance = sum((gap - mean_gap) ** 2 for gap in gaps) / len(gaps)
                    spacing_regularity = max(0.0, 1.0 - math.sqrt(variance) / mean_gap)
            signature_distance = (
                0.30 * (1.0 - coverage)
                + 0.20 * abs(spread_ratio - 0.10) / 0.28
                + 0.20 * (1.0 - end_cap_support)
                + 0.15 * (1.0 - spacing_regularity)
                + 0.15 * (1.0 - line_count_score)
            )
            score = (
                0.30 * line_count_score
                + 0.22 * coverage
                + 0.18 * end_cap_support
                + 0.12 * spacing_regularity
                + 0.10 * (1.0 - min(1.0, signature_distance))
                + 0.08 * (1.0 if mullions else 0.0)
            )
            if end_cap_support < 0.5 and not mullions and len(members) < 3:
                score *= 0.8
            if end_cap_support < 0.5:
                continue
            if end_cap_support < 1.0 and len(members) < 3 and not mullions:
                continue
            if score < min_score:
                continue
            diagnostics["window_template_matches"] += 1
            # Build candidate.
            bbox_points = []
            for member in members:
                bbox_points.extend([(member.x0, member.y0), (member.x1, member.y1)])
            mid_offset = (min(offsets) + max(offsets)) / 2.0
            point_a = (start * ux + mid_offset * nx, start * uy + mid_offset * ny)
            point_b = (end * ux + mid_offset * nx, end * uy + mid_offset * ny)
            bbox_points.extend([point_a, point_b])
            wall = find_wall_gap_support(
                lines, point_a, point_b, tolerance_pt=max(6.0, 0.03 * diag)
            )
            if wall["support"] < 0.45:
                continue
            score = 0.88 * score + 0.12 * wall["support"]
            if score < min_score:
                continue
            bbox_pdf = bbox_from_points(bbox_points)
            bbox_norm = frame.normalise_box(bbox_pdf)
            opening_norm = [
                list(frame.normalise(*point_a)),
                list(frame.normalise(*point_b)),
            ]
            associated = associate_texts(texts, bbox_pdf, frame, radius_pt=max(0.05 * diag, 18.0))
            supporting = [
                normalise_line_record(member, frame, role="template_frame_line")
                for member in members
            ] + wall["wall_lines"]
            subtype = "multi_panel" if len(members) >= 4 or mullions else "window_assembly"
            evidence = {
                "template": "window_assembly_v1",
                "template_version": "1.0",
                "signature_distance": round(signature_distance, 4),
                "parallel_line_count": len(members),
                "coverage": round(coverage, 4),
                "spread_over_width": round(spread_ratio, 4),
                "spacing_regularity": round(spacing_regularity, 4),
                "end_cap_support": round(end_cap_support, 4),
                "mullion_count": mullions,
                "wall_gap_support": round(wall["support"], 4),
                "canonical_offsets": [round((offset - min(offsets)) / max(width, 1e-6), 4) for offset in sorted(offsets)],
                "score_components": {
                    "template_match": round(score, 4),
                    "line_count": round(line_count_score, 4),
                    "coverage": round(coverage, 4),
                    "end_caps": round(end_cap_support, 4),
                },
            }
            candidate = make_candidate(
                detector_key=self.key,
                algorithm_version=self.version,
                region=region,
                category="window",
                subtype=subtype,
                bbox=bbox_norm,
                orientation_deg=angle,
                opening_segment=opening_norm,
                supporting_primitives=supporting,
                associated_text=associated,
                raw_score=score,
                supporting_evidence=evidence,
                index=len(groups),
            )
            groups.append({"candidate": candidate})
        return [item["candidate"] for item in groups]
