"""Detector G — evidence-based ensemble fusion.

Merges candidates from several methods using spatial overlap, centre distance,
shared geometric evidence, class compatibility, orientation, wall relationship
and supporting text. Scores are fused by evidence agreement, never by averaging
unrelated detector scores. Adjacent distinct openings are kept separate.
"""
from __future__ import annotations

import math

from .base import BaseDetector, Candidate, DetectorOutput, make_candidate
from .geometry import (
    angle_difference_deg,
    bbox_area,
    bbox_centre,
    bbox_iou,
    bbox_union,
    point_distance,
    segment_length,
    weighted_circular_mean_deg,
)


def _candidate_dict(candidate) -> dict:
    return candidate.to_dict() if hasattr(candidate, "to_dict") else dict(candidate)


class EnsembleDetector(BaseDetector):
    key = "G"
    name = "Ensemble detection"
    version = "1.0"
    categories = ("door", "window")
    requires = ("ensemble",)

    def detect(self, region, options: dict | None = None) -> DetectorOutput:
        opts = options or {}
        source_outputs = opts.get("source_outputs")
        if source_outputs is None:
            from .registry import get_detector

            keys = opts.get("detectors") or ["A", "B", "C"]
            source_outputs = []
            for key in keys:
                detector = get_detector(key)
                if detector is None:
                    continue
                available, _reason = detector.available()
                if not available:
                    continue
                source_outputs.append(detector.run(region, opts.get("detector_options")))
        return self.merge(source_outputs, region=region, options=opts)

    def merge(self, source_outputs: list, *, region=None, options: dict | None = None) -> DetectorOutput:
        opts = options or {}
        candidates: list[dict] = []
        input_counts: dict[str, int] = {}
        disabled = {
            str(key).strip().upper()
            for key in (opts.get("exclude_detector_keys") or opts.get("disable_detector_keys") or [])
            if str(key).strip()
        }
        disabled_seen: list[str] = []
        for output in source_outputs:
            if hasattr(output, "to_dict"):
                payload = output.to_dict()
            else:
                payload = dict(output)
            detector_key = payload.get("detector_key") or ""
            raw = payload.get("candidates") or []
            if str(detector_key).strip().upper() in disabled:
                disabled_seen.append(str(detector_key))
                continue
            input_counts[detector_key] = input_counts.get(detector_key, 0) + len(raw)
            for item in raw:
                record = dict(item)
                record["detector_key"] = record.get("detector_key") or detector_key
                candidates.append(record)
        if not candidates:
            return DetectorOutput(
                detector_key=self.key,
                algorithm_version=self.version,
                candidates=[],
                diagnostics={"input_counts": input_counts, "clusters": 0, "merged": 0, "conflicts": []},
            )

        diagnostics = {
            "input_counts": input_counts,
            "input_candidates": len(candidates),
            "clusters": 0,
            "merged_clusters": 0,
            "conflicts": [],
            "suppressed_conflicts": 0,
            "adjacent_kept_separate": 0,
            "disabled_detectors": [],
        }

        if disabled_seen:
            diagnostics["disabled_detectors"] = disabled_seen
        # Resolve cross-category conflicts first: strongly overlapping door and
        # window candidates cannot both describe the same physical opening.
        suppressed: set[int] = set()
        conflict_notes: dict[int, list[dict]] = {}
        for i in range(len(candidates)):
            for j in range(i + 1, len(candidates)):
                a, b = candidates[i], candidates[j]
                if a["entity_category"] == b["entity_category"]:
                    continue
                spatial = self._spatial_score(a, b)
                if spatial < 0.68:
                    continue
                strength_a = float(a.get("raw_score", 0.0)) + 0.05 * self._evidence_strength(a)
                strength_b = float(b.get("raw_score", 0.0)) + 0.05 * self._evidence_strength(b)
                if strength_a >= strength_b:
                    loser, winner, winner_index = j, a, i
                else:
                    loser, winner, winner_index = i, b, j
                if loser in suppressed:
                    continue
                suppressed.add(loser)
                note = {
                    "suppressed_candidate_id": candidates[loser].get("candidate_id"),
                    "suppressed_category": candidates[loser]["entity_category"],
                    "suppressed_method": candidates[loser].get("detection_method"),
                    "kept_candidate_id": winner.get("candidate_id"),
                    "kept_category": winner["entity_category"],
                    "spatial_agreement": round(spatial, 4),
                }
                diagnostics["conflicts"].append(note)
                conflict_notes.setdefault(winner_index, []).append(note)
        diagnostics["suppressed_conflicts"] = len(suppressed)

        active_indices = [index for index in range(len(candidates)) if index not in suppressed]

        # Pairwise merge decision for same-category candidates.
        parent = {index: index for index in active_indices}

        def find(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for pos, i in enumerate(active_indices):
            for j in active_indices[pos + 1 :]:
                a, b = candidates[i], candidates[j]
                if a["entity_category"] != b["entity_category"]:
                    continue
                decision = self._merge_decision(a, b)
                if decision["merge"]:
                    union(i, j)
                elif decision["adjacent"]:
                    diagnostics["adjacent_kept_separate"] += 1

        clusters: dict[int, list[int]] = {}
        for index in active_indices:
            clusters.setdefault(find(index), []).append(index)
        diagnostics["clusters"] = len(clusters)
        diagnostics["merged_clusters"] = sum(1 for members in clusters.values() if len(members) > 1)

        output_candidates: list[Candidate] = []
        for cluster_index, members in enumerate(
            sorted(clusters.values(), key=lambda rows: (candidates[rows[0]]["entity_category"], candidates[rows[0]]["bbox"]))
        ):
            if len(members) == 1:
                index = members[0]
                record = candidates[index]
                if index in conflict_notes:
                    record = dict(record)
                    evidence = dict(record.get("supporting_evidence") or {})
                    evidence["class_conflicts"] = conflict_notes[index]
                    record["supporting_evidence"] = evidence
                output_candidates.append(self._record_to_candidate(record, region, cluster_index))
                continue
            output_candidates.append(
                self._merge_cluster(
                    [candidates[index] for index in members],
                    region,
                    cluster_index,
                    conflict_notes.get(members[0], []),
                )
            )

        if region is not None and region.page_format in ("vector", "hybrid"):
            from django.conf import settings
            from .window_assemblies import consolidate_window_lights

            if opts.get("group_window_lights", getattr(settings, "GRANDEE_GROUP_WINDOW_LIGHTS", False)):
                original_count = len(output_candidates)
                output_candidates = consolidate_window_lights(region, output_candidates)
                diagnostics["window_components_consolidated"] = original_count - len(output_candidates)

        return DetectorOutput(
            detector_key=self.key,
            algorithm_version=self.version,
            candidates=output_candidates,
            diagnostics=diagnostics,
        )

    # ------------------------------------------------------------------
    # Agreement components
    # ------------------------------------------------------------------
    def _spatial_score(self, a: dict, b: dict) -> float:
        box_a, box_b = a["bbox"], b["bbox"]
        iou = bbox_iou(box_a, box_b)
        ax, ay = bbox_centre(box_a)
        bx, by = bbox_centre(box_b)
        centre_distance = math.hypot(ax - bx, ay - by)
        scale = min(
            max(box_a[2] - box_a[0], box_a[3] - box_a[1]),
            max(box_b[2] - box_b[0], box_b[3] - box_b[1]),
        )
        centre_score = max(0.0, 1.0 - centre_distance / max(0.65 * scale, 1e-9))
        segment_score = 0.0
        seg_a, seg_b = a.get("opening_segment"), b.get("opening_segment")
        if seg_a and seg_b:
            mid_a = ((seg_a[0][0] + seg_a[1][0]) / 2, (seg_a[0][1] + seg_a[1][1]) / 2)
            mid_b = ((seg_b[0][0] + seg_b[1][0]) / 2, (seg_b[0][1] + seg_b[1][1]) / 2)
            length = max(segment_length(seg_a), segment_length(seg_b), 1e-9)
            segment_score = max(0.0, 1.0 - point_distance(mid_a, mid_b) / (0.7 * length))
        return max(iou, 0.75 * centre_score, 0.6 * segment_score)

    def _orientation_score(self, a: dict, b: dict) -> float:
        angle_a, angle_b = a.get("orientation_deg"), b.get("orientation_deg")
        if angle_a is None or angle_b is None:
            return 0.6
        diff = angle_difference_deg(float(angle_a), float(angle_b))
        return max(0.0, 1.0 - diff / 40.0)

    def _shared_evidence_score(self, a: dict, b: dict) -> float:
        prims_a = a.get("supporting_primitives") or []
        prims_b = b.get("supporting_primitives") or []

        def signature(prim: dict) -> tuple:
            kind = prim.get("type")
            if kind == "line":
                segment = prim.get("segment") or prim.get("segment_px")
                if segment and len(segment) == 2:
                    coords = sorted(
                        tuple(round(float(v), 3) for v in point) for point in segment
                    )
                    return ("line", tuple(coords))
            if kind == "curve":
                bbox = prim.get("bbox")
                return ("curve", prim.get("id"), tuple(round(float(v), 3) for v in bbox) if bbox else None)
            return (kind, prim.get("id"), prim.get("role"))

        sig_a = {signature(prim) for prim in prims_a if isinstance(prim, dict)}
        sig_b = {signature(prim) for prim in prims_b if isinstance(prim, dict)}
        if not sig_a or not sig_b:
            primitive_overlap = 0.0
        else:
            primitive_overlap = len(sig_a & sig_b) / max(1, min(len(sig_a), len(sig_b)))
        ev_a = a.get("supporting_evidence") or {}
        ev_b = b.get("supporting_evidence") or {}
        shared_keys = set()
        for key in (
            "arc_radius_pt",
            "arc_sweep_deg",
            "wall_gap_support",
            "parallel_line_count",
            "opening_width_pt",
            "template",
        ):
            if key not in ev_a or key not in ev_b:
                continue
            value_a, value_b = ev_a[key], ev_b[key]
            if isinstance(value_a, (int, float)) and isinstance(value_b, (int, float)):
                tolerance = max(0.15, 0.25 * max(abs(float(value_a)), abs(float(value_b))))
                if abs(float(value_a) - float(value_b)) <= tolerance:
                    shared_keys.add(key)
            elif value_a == value_b:
                shared_keys.add(key)
        evidence_key_score = min(1.0, len(shared_keys) / 3.0)
        return max(primitive_overlap, 0.75 * evidence_key_score)

    def _wall_text_score(self, a: dict, b: dict) -> float:
        ev_a = a.get("supporting_evidence") or {}
        ev_b = b.get("supporting_evidence") or {}
        wall_a = float(ev_a.get("wall_gap_support", 0.0) or 0.0)
        wall_b = float(ev_b.get("wall_gap_support", 0.0) or 0.0)
        wall_score = 0.5 * (min(1.0, wall_a) + min(1.0, wall_b))
        text_a = {item.get("text") for item in (a.get("associated_text") or []) if isinstance(item, dict)}
        text_b = {item.get("text") for item in (b.get("associated_text") or []) if isinstance(item, dict)}
        text_score = 1.0 if (text_a and text_b and text_a & text_b) else 0.0
        return max(wall_score * 0.8, text_score)

    @staticmethod
    def _evidence_strength(candidate: dict) -> float:
        primitives = len(candidate.get("supporting_primitives") or [])
        evidence = candidate.get("supporting_evidence") or {}
        return min(1.0, 0.2 + 0.1 * primitives + 0.1 * len(evidence))

    def _merge_decision(self, a: dict, b: dict) -> dict:
        spatial = self._spatial_score(a, b)
        orientation = self._orientation_score(a, b)
        shared = self._shared_evidence_score(a, b)
        wall_text = self._wall_text_score(a, b)
        # Keep nearby distinct openings separate: if the boxes barely overlap
        # and the centres are separated by a meaningful distance, do not merge.
        box_a, box_b = a["bbox"], b["bbox"]
        iou = bbox_iou(box_a, box_b)
        ax, ay = bbox_centre(box_a)
        bx, by = bbox_centre(box_b)
        centre_distance = math.hypot(ax - bx, ay - by)
        scale = max(
            max(box_a[2] - box_a[0], box_a[3] - box_a[1]),
            max(box_b[2] - box_b[0], box_b[3] - box_b[1]),
        )
        adjacent = iou < 0.12 and centre_distance > 0.42 * scale
        # Distinct collinear opening segments with a gap also stay separate.
        seg_a, seg_b = a.get("opening_segment"), b.get("opening_segment")
        if seg_a and seg_b:
            if angle_difference_deg(
                math.degrees(math.atan2(seg_a[1][1] - seg_a[0][1], seg_a[1][0] - seg_a[0][0])) % 180.0,
                math.degrees(math.atan2(seg_b[1][1] - seg_b[0][1], seg_b[1][0] - seg_b[0][0])) % 180.0,
            ) <= 10.0:
                mid_a = ((seg_a[0][0] + seg_a[1][0]) / 2, (seg_a[0][1] + seg_a[1][1]) / 2)
                mid_b = ((seg_b[0][0] + seg_b[1][0]) / 2, (seg_b[0][1] + seg_b[1][1]) / 2)
                max_len = max(segment_length(seg_a), segment_length(seg_b), 1e-9)
                if point_distance(mid_a, mid_b) > 0.75 * max_len and iou < 0.25:
                    adjacent = True
        pair_score = (
            0.40 * spatial
            + 0.18 * orientation
            + 0.22 * shared
            + 0.10 * wall_text
            + 0.10 * (1.0 if a["entity_category"] == b["entity_category"] else 0.0)
        )
        merge = (
            not adjacent
            and spatial >= 0.50
            and orientation >= 0.45
            and pair_score >= 0.52
            and (shared >= 0.10 or spatial >= 0.65)
        )
        return {
            "merge": merge,
            "adjacent": adjacent,
            "spatial": spatial,
            "orientation": orientation,
            "shared": shared,
            "wall_text": wall_text,
            "pair_score": pair_score,
        }

    # ------------------------------------------------------------------
    # Cluster fusion
    # ------------------------------------------------------------------
    def _merge_cluster(self, members: list[dict], region, cluster_index: int, conflicts: list[dict]) -> Candidate:
        members = sorted(
            members,
            key=lambda item: (-float(item.get("raw_score", 0.0)), str(item.get("detector_key", ""))),
        )
        best_score = max(float(member.get("raw_score", 0.0)) for member in members)
        strong = [
            member
            for member in members
            if float(member.get("raw_score", 0.0)) >= best_score - 0.20
        ]
        base = min(strong or members, key=lambda item: bbox_area(item["bbox"]))
        base_area = max(bbox_area(base["bbox"]), 1e-9)
        bbox = base["bbox"]
        ignored_for_bbox = []
        for member in members:
            if member is base:
                continue
            area = bbox_area(member["bbox"])
            if area <= 2.5 * base_area and bbox_iou(base["bbox"], member["bbox"]) >= 0.15:
                bbox = bbox_union(bbox, member["bbox"])
            else:
                ignored_for_bbox.append(
                    {
                        "candidate_id": member.get("candidate_id"),
                        "detector_key": member.get("detector_key"),
                        "area_ratio": round(area / base_area, 3),
                    }
                )
        # Subtype vote weighted by score and evidence strength.
        subtype_weights: dict[str, float] = {}
        for member in members:
            subtype = member.get("proposed_subtype") or "unknown"
            subtype_weights[subtype] = subtype_weights.get(subtype, 0.0) + float(
                member.get("raw_score", 0.0)
            ) * (1.0 + 0.1 * self._evidence_strength(member))
        subtype = max(subtype_weights.items(), key=lambda kv: (kv[1], kv[0]))[0]
        orientation = weighted_circular_mean_deg(
            [
                (member.get("orientation_deg"), max(0.05, float(member.get("raw_score", 0.0))))
                for member in members
            ]
        )
        segment = None
        for member in members:
            if member.get("opening_segment"):
                segment = member["opening_segment"]
                break
        primitives = []
        seen_primitives = set()
        for member in members:
            for primitive in member.get("supporting_primitives") or []:
                key = (
                    primitive.get("type"),
                    primitive.get("id"),
                    primitive.get("role"),
                    str(primitive.get("segment") or primitive.get("segment_px") or primitive.get("bbox")),
                )
                if key in seen_primitives:
                    continue
                seen_primitives.add(key)
                primitives.append(primitive)
        associated = []
        seen_text = set()
        for member in members:
            for item in member.get("associated_text") or []:
                key = (item.get("text"), tuple(item.get("bbox") or []))
                if key in seen_text:
                    continue
                seen_text.add(key)
                associated.append(item)
        methods = []
        for member in members:
            method = member.get("detection_method") or member.get("detector_key") or "unknown"
            if method not in methods:
                methods.append(method)
        constituent_evidence = []
        evidence_types = set()
        for member in members:
            ev = member.get("supporting_evidence") or {}
            evidence_types.update(key for key in ev if key not in ("score_components",))
            constituent_evidence.append(
                {
                    "candidate_id": member.get("candidate_id"),
                    "detector_key": member.get("detector_key"),
                    "detection_method": member.get("detection_method"),
                    "raw_score": round(float(member.get("raw_score", 0.0)), 4),
                    "subtype": member.get("proposed_subtype"),
                    "bbox": member.get("bbox"),
                    "orientation_deg": member.get("orientation_deg"),
                    "evidence_keys": sorted(ev.keys()),
                    "algorithm_version": member.get("algorithm_version"),
                }
            )
        method_count = len(methods)
        agreement_bonus = 0.10 * min(2, max(0, method_count - 1))
        # Diversity is measured from distinct detection methods, never from
        # dictionary key names, so a single-detector cluster earns no bonus.
        diversity_bonus = 0.04 * min(2, max(0, method_count - 1))
        fused_score = min(1.0, best_score + agreement_bonus + diversity_bonus)
        # Pairwise agreement summary for the cluster.
        agreement = []
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                decision = self._merge_decision(members[i], members[j])
                agreement.append(
                    {
                        "a": members[i].get("candidate_id"),
                        "b": members[j].get("candidate_id"),
                        "spatial": round(decision["spatial"], 4),
                        "orientation": round(decision["orientation"], 4),
                        "shared_evidence": round(decision["shared"], 4),
                        "wall_text": round(decision["wall_text"], 4),
                        "pair_score": round(decision["pair_score"], 4),
                    }
                )
        evidence = {
            "ensemble": True,
            "supporting_methods": methods,
            "method_count": method_count,
            "constituents": constituent_evidence,
            "bbox_source_candidate_id": base.get("candidate_id"),
            "bbox_outliers_ignored": ignored_for_bbox,
            "subtype_votes": {key: round(value, 4) for key, value in subtype_weights.items()},
            "agreement": agreement,
            "fusion": {
                "best_score": round(best_score, 4),
                "agreement_bonus": round(agreement_bonus, 4),
                "evidence_diversity_bonus": round(diversity_bonus, 4),
                "formula": "best constituent score + agreement bonus + evidence diversity bonus (not an average)",
            },
        }
        if conflicts:
            evidence["class_conflicts"] = conflicts
        return make_candidate(
            detector_key=self.key,
            algorithm_version=self.version,
            region=region or _RegionShim(members[0]),
            category=members[0]["entity_category"],
            subtype=subtype,
            bbox=bbox,
            orientation_deg=orientation,
            opening_segment=segment,
            supporting_primitives=primitives,
            associated_text=associated,
            raw_score=fused_score,
            supporting_evidence=evidence,
            index=cluster_index,
            method="ensemble",
        )

    def _record_to_candidate(self, record: dict, region, cluster_index: int) -> Candidate:
        return make_candidate(
            detector_key=self.key,
            algorithm_version=self.version,
            region=region or _RegionShim(record),
            category=record["entity_category"],
            subtype=record.get("proposed_subtype") or "unknown",
            bbox=record["bbox"],
            orientation_deg=record.get("orientation_deg"),
            opening_segment=record.get("opening_segment"),
            supporting_primitives=record.get("supporting_primitives") or [],
            associated_text=record.get("associated_text") or [],
            raw_score=float(record.get("raw_score", 0.0)),
            supporting_evidence={
                **(record.get("supporting_evidence") or {}),
                "ensemble": True,
                "supporting_methods": [record.get("detection_method") or record.get("detector_key")],
                "method_count": 1,
                "constituents": [
                    {
                        "candidate_id": record.get("candidate_id"),
                        "detector_key": record.get("detector_key"),
                        "detection_method": record.get("detection_method"),
                        "raw_score": round(float(record.get("raw_score", 0.0)), 4),
                        "subtype": record.get("proposed_subtype"),
                    }
                ],
                "fusion": {"formula": "single constituent, score unchanged"},
            },
            index=cluster_index,
            method="ensemble",
        )


class _RegionShim:
    """Fallback region metadata when merging outputs outside a region context."""

    def __init__(self, record: dict):
        self.document_filename = record.get("source_document", "")
        self.document_sha256 = record.get("source_document_sha256", "")
        self.page_number = int(record.get("source_page", 0) or 0)
        self.region_id = (record.get("source_region") or {}).get("id", "")
        self.bbox_norm = (record.get("source_region") or {}).get("bbox", [0, 0, 1, 1])
