"""Consolidate pane proposals against a single, drawn vector frame."""
from __future__ import annotations

from dataclasses import replace
from itertools import combinations
import math

from .common import normalise_line_record
from .geometry import angle_difference_deg
from .spatial import SpatialGrid


def consolidate_window_lights(region, candidates):
    windows = [
        candidate for candidate in candidates
        if candidate.entity_category == "window" and candidate.opening_segment
        and candidate.orientation_deg is not None
    ]
    if len(windows) < 2:
        return candidates
    frame = region.frame
    index = SpatialGrid(36)
    for line in region.region_vector().lines:
        if line.length >= 1:
            index.insert(line, _bounds([(line.x0, line.y0), (line.x1, line.y1)]))
    claimed = set()
    assemblies = []
    for seed in sorted(windows, key=lambda row: -row.raw_score):
        if seed.candidate_id in claimed:
            continue
        theta = math.radians(seed.orientation_deg)
        u = (math.cos(theta), math.sin(theta))
        n = (-u[1], u[0])

        def project(point):
            x, y = point
            return x * u[0] + y * u[1], x * n[0] + y * n[1]

        def point(along, across):
            return along * u[0] + across * n[0], along * u[1] + across * n[1]

        a, b = [frame.denormalise(*p) for p in seed.opening_segment]
        centre = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        seed_along, seed_across = project(centre)
        seed_width = math.dist(a, b)
        radius = min(160.0, seed_width * 5)
        nearby = index.query_items([centre[0] - radius, centre[1] - radius, centre[0] + radius, centre[1] + radius])
        rails, caps = [], []
        for line in nearby:
            p, q = sorted((project((line.x0, line.y0)), project((line.x1, line.y1))))
            lo, depth = p
            hi, other_depth = q
            if abs(depth - other_depth) < 1.2 and lo < seed_along < hi:
                if hi - lo <= 2 * radius and abs(depth - seed_across) <= min(14.0, seed_width * .35):
                    rails.append((lo, hi, (depth + other_depth) / 2, line))
            elif hi - lo < 1.5:
                caps.append(((lo + hi) / 2, min(depth, other_depth), max(depth, other_depth), line))
        proposals = []
        for first, second in combinations(rails, 2):
            left, right = (first[0] + second[0]) / 2, (first[1] + second[1]) / 2
            span = right - left
            if span < seed_width * 1.25 or abs(first[0] - second[0]) > 1.5 or abs(first[1] - second[1]) > 1.5:
                continue
            lower, upper = sorted((first[2], second[2]))
            depth = upper - lower
            if not 1.0 <= depth <= min(14.0, span * .15):
                continue
            jambs = [
                next((row[3] for row in caps if abs(row[0] - end) <= 1.5
                      and row[1] <= lower + .6 and row[2] >= upper - .6), None)
                for end in (left, right)
            ]
            if not all(jambs):
                continue
            members = _inside_frame(
                windows, claimed, seed.orientation_deg, frame, project,
                left, right, lower, upper,
            )
            if not any(row[2] is seed for row in members) or len(members) < 2:
                continue
            intervals = sorted((start, end) for start, end, _ in members)
            if intervals[0][0] > left + .13 * span or max(end for _, end in intervals) < right - .13 * span:
                continue
            # Distinct panes and continuous coverage across this one frame.
            covered, edge = 0.0, left
            for start, end in intervals:
                covered += max(0.0, min(right, end) - max(edge, start))
                edge = max(edge, end)
            centres = sorted((lo + hi) / 2 for lo, hi in intervals)
            if covered < .78 * span or centres[-1] - centres[0] < .28 * span:
                continue
            proposals.append((span, left, right, lower, upper, members, [first[3], second[3], *jambs]))
        if not proposals:
            continue
        _, left, right, lower, upper, members, geometry = max(proposals, key=lambda row: row[0])
        box = frame.normalise_box(_bounds([point(x, y) for x in (left, right) for y in (lower, upper)]))
        mid = (lower + upper) / 2
        evidence = {
            **seed.supporting_evidence,
            "assembly_basis": "continuous_parallel_rails_and_outer_jambs",
            "physical_components": [row[2].to_dict() for row in members],
        }
        assemblies.append(replace(
            seed, bbox=box, centre=[(box[0]+box[2])/2, (box[1]+box[3])/2],
            opening_segment=[list(frame.normalise(*point(x, mid))) for x in (left, right)],
            proposed_subtype="multi_panel", supporting_evidence=evidence,
            supporting_primitives=[normalise_line_record(line, frame, role="shared_window_frame") for line in geometry],
        ))
        claimed.update(row[2].candidate_id for row in members)
    return [candidate for candidate in candidates if candidate.candidate_id not in claimed] + assemblies


def _bounds(points):
    xs, ys = zip(*points)
    return [min(xs), min(ys), max(xs), max(ys)]


def _inside_frame(windows, claimed, angle, frame, project, left, right, lower, upper):
    matches = []
    marks = set()
    for candidate in windows:
        if candidate.candidate_id in claimed or angle_difference_deg(angle, candidate.orientation_deg) > 5:
            continue
        a, b = sorted(project(frame.denormalise(*point)) for point in candidate.opening_segment)
        if a[0] < left - 2 or b[0] > right + 2:
            continue
        if not lower - 1.5 <= (a[1] + b[1]) / 2 <= upper + 1.5:
            continue
        marks.update(text["text"].strip().upper() for text in candidate.associated_text
                     if text.get("tag_kind") == "window" and text.get("distance_pt", 99) <= 3)
        matches.append((a[0], b[0], candidate))
    return matches if len(marks) <= 1 else []
