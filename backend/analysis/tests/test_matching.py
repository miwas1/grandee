"""Unit tests for analysis matching and candidate classification (no PDFs)."""
from __future__ import annotations

from types import SimpleNamespace

from django.test import SimpleTestCase

from analysis import matching
from benchmarks.detectors.base import make_candidate


def make_test_candidate(
    *,
    category="door",
    bbox=(0.10, 0.10, 0.20, 0.20),
    score=0.8,
    subtype="single_swing",
    candidate_id=None,
    associated_text=None,
    evidence=None,
    detector="G",
    index=0,
):
    region = SimpleNamespace(
        document_sha256="abc123",
        page_number=1,
        region_id="r1",
        document_filename="demo.pdf",
        bbox_norm=[0.0, 0.0, 1.0, 1.0],
    )
    candidate = make_candidate(
        detector_key=detector,
        algorithm_version="1.0",
        region=region,
        category=category,
        subtype=subtype,
        bbox=list(bbox),
        associated_text=associated_text or [],
        raw_score=score,
        supporting_evidence=evidence or {},
        index=index,
    ).to_dict()
    if candidate_id is not None:
        candidate["candidate_id"] = candidate_id
    return candidate


class GeometryTests(SimpleTestCase):
    def test_iou_and_centre(self):
        a = [0.0, 0.0, 0.2, 0.2]
        b = [0.1, 0.0, 0.3, 0.2]
        self.assertAlmostEqual(matching.bbox_iou(a, b), 1 / 3, places=6)
        self.assertEqual(matching.bbox_iou(a, [0.5, 0.5, 0.6, 0.6]), 0.0)
        self.assertEqual(matching.bbox_centre(a), (0.1, 0.1))

    def test_boxes_match_iou_threshold(self):
        a = [0.0, 0.0, 0.2, 0.2]
        # IoU = 0.3 exactly: overlap 0.06, union 0.2 -> 0.3.
        b = [0.0, 0.0, 0.2, 0.2]
        self.assertTrue(matching.boxes_match(a, b))
        c = [0.2, 0.2, 0.4, 0.4]  # touching corner, no overlap, far centre
        self.assertFalse(matching.boxes_match(a, c))

    def test_boxes_match_centre_inside(self):
        outer = [0.0, 0.0, 0.4, 0.4]
        inner = [0.10, 0.10, 0.12, 0.12]
        # IoU is tiny but the inner centre is inside the outer box.
        self.assertLess(matching.bbox_iou(outer, inner), 0.30)
        self.assertTrue(matching.boxes_match(outer, inner))

    def test_boxes_match_centre_distance(self):
        a = [0.0, 0.0, 0.1, 0.1]  # diagonal ~0.1414
        b = [0.10, 0.0, 0.20, 0.10]  # centre distance 0.10
        # 0.6 * smaller diagonal ~0.0849 -> 0.10 is too far, and neither
        # centre is inside the other box.
        self.assertFalse(matching.boxes_match(a, b))
        c = [0.08, 0.0, 0.18, 0.10]  # centre distance 0.08 <= 0.0849
        self.assertTrue(matching.boxes_match(a, c))

    def test_entity_box_points_only_default_box(self):
        box = matching.entity_box({"bbox": [], "x": 0.5, "y": 0.5})
        self.assertEqual(box, [0.494, 0.494, 0.506, 0.506])
        self.assertAlmostEqual(box[2] - box[0], 0.012)
        self.assertEqual(matching.entity_box({"bbox": [0.1, 0.2, 0.3, 0.4], "x": 0.2, "y": 0.3}), [0.1, 0.2, 0.3, 0.4])
        self.assertIsNone(matching.entity_box({"bbox": [], "x": None, "y": None}))


class CandidateClassificationTests(SimpleTestCase):
    def test_effective_category_rules(self):
        self.assertEqual(matching.effective_category("door", 0.8, False, 0.5), "door")
        self.assertEqual(matching.effective_category("door", 0.5, False, 0.5), "door")
        self.assertEqual(matching.effective_category("door", 0.49, False, 0.5), "opening")
        self.assertEqual(matching.effective_category("door", 0.25, False, 0.5), "opening")
        self.assertIsNone(matching.effective_category("door", 0.2499, False, 0.5))
        # A resolved class conflict becomes an unclassified opening.
        self.assertEqual(matching.effective_category("window", 0.95, True, 0.5), "opening")
        self.assertEqual(matching.effective_category("window", 0.05, True, 0.5), "opening")

    def test_candidate_record_filters_category_and_score(self):
        door = make_test_candidate(category="door", score=0.8)
        window = make_test_candidate(category="window", score=0.8, bbox=(0.5, 0.5, 0.6, 0.6))
        low = make_test_candidate(category="door", score=0.2, bbox=(0.7, 0.7, 0.8, 0.8))
        record = matching.candidate_record(door, categories=["door"], min_score=0.5)
        self.assertEqual(record["category"], "door")
        self.assertIsNone(matching.candidate_record(window, categories=["door"], min_score=0.5))
        self.assertIsNone(matching.candidate_record(low, categories=["door"], min_score=0.5))

    def test_conflict_evidence_becomes_opening(self):
        conflict = make_test_candidate(
            category="door",
            score=0.9,
            evidence={"class_conflicts": [{"suppressed_category": "window"}]},
        )
        record = matching.candidate_record(conflict, categories=["door", "window"], min_score=0.5)
        self.assertEqual(record["category"], "opening")
        self.assertTrue(record["class_conflict"])
        self.assertIn("opening", record["opening_reason"].lower())

    def test_low_score_between_half_and_min_becomes_opening(self):
        candidate = make_test_candidate(category="window", score=0.35)
        record = matching.candidate_record(candidate, categories=["window"], min_score=0.5)
        self.assertEqual(record["category"], "opening")
        self.assertFalse(record["class_conflict"])

    def test_subtype_normalisation(self):
        candidate = make_test_candidate(subtype="unknown")
        record = matching.candidate_record(candidate, categories=["door"], min_score=0.5)
        self.assertEqual(record["subtype"], "")
        candidate = make_test_candidate(subtype="double_swing")
        record = matching.candidate_record(candidate, categories=["door"], min_score=0.5)
        self.assertEqual(record["subtype"], "double_swing")

    def test_tag_extraction(self):
        candidate = make_test_candidate(
            associated_text=[{"text": "Living room"}, {"text": "D01"}, {"text": "W02"}]
        )
        self.assertEqual(matching.extract_tag(candidate, "door"), "D01")
        self.assertEqual(matching.extract_tag(candidate, "window"), "W02")
        self.assertEqual(matching.extract_tag(candidate), "D01")
        no_match = make_test_candidate(associated_text=[{"text": "D01A extra"}, {"text": "door"}])
        self.assertEqual(matching.extract_tag(no_match, "door"), "")

    def test_prepare_candidates_dedupes_overlapping(self):
        high = make_test_candidate(category="door", score=0.9, bbox=(0.1, 0.1, 0.2, 0.2), index=0)
        low = make_test_candidate(category="door", score=0.6, bbox=(0.105, 0.105, 0.205, 0.205), index=1)
        records = matching.prepare_candidates([low, high], categories=["door"], min_score=0.5)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["score"], 0.9)

    def test_prepare_candidates_dedupes_same_detection_key(self):
        first = make_test_candidate(category="door", score=0.9, bbox=(0.1, 0.1, 0.2, 0.2), candidate_id="k1")
        second = make_test_candidate(category="door", score=0.7, bbox=(0.7, 0.7, 0.8, 0.8), candidate_id="k1")
        records = matching.prepare_candidates([first, second], categories=["door"], min_score=0.5)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["score"], 0.9)


class MatchingTests(SimpleTestCase):
    def test_detection_key_equality_wins(self):
        record = {
            "category": "door",
            "bbox": [0.5, 0.5, 0.6, 0.6],
            "detection_key": "key-1",
            "score": 0.8,
        }
        far = {"id": "e-far", "detection_key": "key-1", "bbox": [0.1, 0.1, 0.2, 0.2], "verification": "unverified", "source": "detected", "category": "door"}
        near = {"id": "e-near", "detection_key": "", "bbox": [0.5, 0.5, 0.6, 0.6], "verification": "unverified", "source": "detected", "category": "door"}
        result = matching.match_candidates_to_entities([record], [far, near])
        self.assertEqual(result["matches"][0][1]["id"], "e-far")
        self.assertEqual(result["claimed_entity_ids"], {"e-far"})

    def test_spatial_match_and_classification(self):
        record = {
            "category": "door",
            "bbox": [0.10, 0.10, 0.20, 0.20],
            "detection_key": "new-key",
            "score": 0.8,
        }
        entity = {
            "id": "e1",
            "detection_key": "old-key",
            "bbox": [0.105, 0.10, 0.205, 0.20],
            "verification": "unverified",
            "source": "detected",
            "category": "door",
        }
        result = matching.match_candidates_to_entities([record], [entity])
        matched = result["matches"][0][1]
        self.assertEqual(matched["id"], "e1")
        self.assertEqual(matching.classify_kind(record, matched)[0], "unchanged")

    def test_points_only_entity_matched_by_default_box(self):
        record = {
            "category": "window",
            "bbox": [0.10, 0.10, 0.16, 0.16],
            "detection_key": "k",
            "score": 0.8,
        }
        entity = {
            "id": "point",
            "detection_key": "",
            "bbox": [],
            "x": 0.13,
            "y": 0.13,
            "verification": "unverified",
            "source": "detected",
            "category": "window",
        }
        result = matching.match_candidates_to_entities([record], [entity])
        self.assertIsNotNone(result["matches"][0][1])

    def test_duplicate_candidate_does_not_claim_same_entity(self):
        high = {"category": "door", "bbox": [0.10, 0.10, 0.20, 0.20], "detection_key": "a", "score": 0.9}
        low = {"category": "door", "bbox": [0.12, 0.12, 0.22, 0.22], "detection_key": "b", "score": 0.6}
        entity = {
            "id": "e1",
            "detection_key": "",
            "bbox": [0.10, 0.10, 0.20, 0.20],
            "verification": "unverified",
            "source": "detected",
            "category": "door",
        }
        result = matching.match_candidates_to_entities([low, high], [entity])
        self.assertEqual(len(result["matches"]), 1)
        self.assertEqual(result["matches"][0][0]["detection_key"], "a")
        self.assertEqual(len(result["duplicates"]), 1)

    def test_classify_kind_all_variants(self):
        record = {"category": "door"}
        self.assertEqual(matching.classify_kind(record, None)[0], "new")
        self.assertEqual(
            matching.classify_kind(record, {"verification": "rejected", "source": "manual", "category": "window"})[0],
            "suppressed_rejected",
        )
        self.assertEqual(
            matching.classify_kind(record, {"verification": "unverified", "source": "detected", "category": "window"})[0],
            "class_change",
        )
        self.assertEqual(
            matching.classify_kind(record, {"verification": "unverified", "source": "manual", "category": "door"})[0],
            "kept_manual",
        )
        self.assertEqual(
            matching.classify_kind(record, {"verification": "verified", "source": "detected", "category": "door"})[0],
            "kept_manual",
        )
        self.assertEqual(
            matching.classify_kind(record, {"verification": "unverified", "source": "detected", "category": "door"})[0],
            "unchanged",
        )

    def test_entity_category_reads_related_type(self):
        entity_type = SimpleNamespace(category="window")
        entity = SimpleNamespace(entity_type=entity_type)
        self.assertEqual(matching.entity_category(entity), "window")
