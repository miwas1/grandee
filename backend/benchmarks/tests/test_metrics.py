"""Tests for the benchmark matching engine and metrics."""
from __future__ import annotations

from django.test import SimpleTestCase

from benchmarks import annotations, metrics


def reference_payload(objects, *, drawing_id="d1", filename="plan.pdf", project="P", fmt="vector", page=1):
    return {
        "schema_version": 1,
        "kind": "grandee_reference_annotations",
        "documents": [
            {
                "drawing_id": drawing_id,
                "filename": filename,
                "sha256": "abc",
                "project": project,
                "format": fmt,
                "pages": [
                    {
                        "page_number": page,
                        "annotation_status": "fully_annotated",
                        "objects": objects,
                        "regions": [],
                    }
                ],
            }
        ],
    }


def prediction_payload(objects, *, drawing_id="d1", filename="plan.pdf", project="P", fmt="vector", page=1, **meta):
    document = {
        "drawing_id": drawing_id,
        "filename": filename,
        "sha256": "abc",
        "project": project,
        "format": fmt,
        "pages": [{"page_number": page, "objects": objects, "regions": []}],
    }
    for key in ("algorithm", "processing_time_s", "inference_cost", "manual_corrections"):
        if key in meta:
            document[key] = meta[key]
    payload = {
        "schema_version": 1,
        "kind": "grandee_predictions",
        "documents": [document],
    }
    for key in ("algorithm", "processing_time_s", "inference_cost", "manual_corrections"):
        if key in meta and key == "algorithm":
            payload[key] = meta[key]
    return payload


def bbox_object(id_, category, box, **extra):
    return {
        "id": id_,
        "category": category,
        "geometry_type": "bbox",
        "bbox": box,
        "classification_confirmed": True,
        "ambiguous": False,
        "source": "manual",
        **extra,
    }


def segment_object(id_, category, segment, **extra):
    return {
        "id": id_,
        "category": category,
        "geometry_type": "segment",
        "segment": segment,
        "classification_confirmed": True,
        "ambiguous": False,
        "source": "manual",
        **extra,
    }


class GeometryTests(SimpleTestCase):
    def test_bbox_iou(self):
        self.assertAlmostEqual(metrics.bbox_iou([0, 0, 1, 1], [0, 0, 1, 1]), 1.0)
        self.assertAlmostEqual(metrics.bbox_iou([0, 0, 1, 1], [0.5, 0, 1.5, 1]), 1 / 3)
        self.assertEqual(metrics.bbox_iou([0, 0, 0.1, 0.1], [0.5, 0.5, 0.6, 0.6]), 0.0)

    def test_segment_match_endpoints_and_overlap(self):
        a = [[0.1, 0.1], [0.2, 0.1]]
        self.assertIsNotNone(metrics.segment_match_score(a, [[0.101, 0.1], [0.201, 0.1]]))
        self.assertIsNotNone(metrics.segment_match_score(a, [[0.15, 0.1], [0.25, 0.1]]))
        self.assertIsNone(metrics.segment_match_score(a, [[0.1, 0.1], [0.1, 0.2]]))
        self.assertIsNone(metrics.segment_match_score(a, [[0.5, 0.5], [0.6, 0.5]]))

    def test_geometry_match_threshold(self):
        ref = bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])
        # IoU = 0.2*0.2 / (0.04+0.04-0.04?) -> partial overlap below 0.5
        pred = bbox_object("p1", "door", [0.18, 0.1, 0.28, 0.2])
        score, kind = metrics.geometry_match_score(ref, pred, iou_threshold=0.5)
        self.assertIsNone(score)
        self.assertEqual(kind, "iou")
        close = bbox_object("p2", "door", [0.105, 0.1, 0.205, 0.2])
        score, kind = metrics.geometry_match_score(ref, close, iou_threshold=0.5)
        self.assertIsNotNone(score)
        self.assertEqual(kind, "iou")


class MatchingTests(SimpleTestCase):
    def test_perfect_match(self):
        ref = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        pred = prediction_payload([bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2])])
        report = metrics.evaluate_documents(ref, pred)
        overall = report["overall"]
        self.assertEqual(overall["true_positives"], 1)
        self.assertEqual(overall["false_positives"], 0)
        self.assertEqual(overall["false_negatives"], 0)
        self.assertEqual(overall["precision"], 1.0)
        self.assertEqual(overall["recall"], 1.0)
        self.assertEqual(overall["f1"], 1.0)
        self.assertEqual(overall["count_error"], 0)
        self.assertEqual(report["by_category"]["door"]["true_positives"], 1)

    def test_false_positive_and_false_negative(self):
        ref = reference_payload(
            [
                bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2]),
                bbox_object("r2", "window", [0.5, 0.5, 0.6, 0.6]),
            ]
        )
        pred = prediction_payload(
            [
                bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2]),
                bbox_object("p2", "door", [0.8, 0.8, 0.9, 0.9]),
            ]
        )
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["overall"]["true_positives"], 1)
        self.assertEqual(report["overall"]["false_positives"], 1)
        self.assertEqual(report["overall"]["false_negatives"], 1)
        self.assertAlmostEqual(report["overall"]["precision"], 0.5)
        self.assertAlmostEqual(report["overall"]["recall"], 0.5)
        self.assertEqual(report["overall"]["count_error"], 0)
        self.assertEqual(report["by_category"]["window"]["false_negatives"], 1)

    def test_category_mismatch_is_not_a_match(self):
        ref = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        pred = prediction_payload([bbox_object("p1", "window", [0.1, 0.1, 0.2, 0.2])])
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["overall"]["true_positives"], 0)
        self.assertEqual(report["overall"]["false_positives"], 1)
        self.assertEqual(report["overall"]["false_negatives"], 1)

    def test_duplicate_prediction_receives_no_credit(self):
        ref = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        pred = prediction_payload(
            [
                bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2]),
                bbox_object("p2", "door", [0.101, 0.1, 0.201, 0.2]),
            ]
        )
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["overall"]["true_positives"], 1)
        self.assertEqual(report["overall"]["false_positives"], 1)
        self.assertEqual(report["overall"]["duplicate_predictions"], 1)
        self.assertAlmostEqual(report["overall"]["duplicate_rate"], 0.5)
        self.assertEqual(len(report["duplicate_predictions"]), 1)
        self.assertEqual(report["duplicate_predictions"][0]["id"], "p2")

    def test_duplicate_cannot_steal_reference_from_another_prediction(self):
        ref = reference_payload(
            [
                bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2]),
                bbox_object("r2", "door", [0.5, 0.5, 0.6, 0.6]),
            ]
        )
        pred = prediction_payload(
            [
                bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2]),
                bbox_object("p2", "door", [0.101, 0.1, 0.201, 0.2]),
                bbox_object("p3", "door", [0.5, 0.5, 0.6, 0.6]),
            ]
        )
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["overall"]["true_positives"], 2)
        self.assertEqual(report["overall"]["false_positives"], 1)
        self.assertEqual(report["overall"]["duplicate_predictions"], 1)
        matched_refs = {match["reference_id"] for match in report["matches"]}
        self.assertEqual(matched_refs, {"r1", "r2"})

    def test_pages_and_drawings_do_not_cross_match(self):
        ref = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        pred = prediction_payload([bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2])], page=2)
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["overall"]["true_positives"], 0)
        self.assertEqual(report["overall"]["false_positives"], 1)
        self.assertEqual(report["overall"]["false_negatives"], 1)

    def test_segment_matching(self):
        ref = reference_payload([segment_object("r1", "window", [[0.1, 0.2], [0.3, 0.2]])])
        pred = prediction_payload([segment_object("p1", "window", [[0.11, 0.2], [0.31, 0.2]])])
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["overall"]["true_positives"], 1)
        self.assertEqual(report["matches"][0]["match_type"], "segment")

    def test_mixed_geometry_uses_enclosing_box_iou(self):
        ref = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        pred = prediction_payload([segment_object("p1", "door", [[0.1, 0.15], [0.2, 0.15]])])
        report = metrics.evaluate_documents(ref, pred)
        # Enclosing box is degenerate (zero height), so IoU is 0.
        self.assertEqual(report["overall"]["true_positives"], 0)
        ref2 = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        pred2 = prediction_payload([segment_object("p1", "door", [[0.1, 0.1], [0.2, 0.2]])])
        report2 = metrics.evaluate_documents(ref2, pred2)
        self.assertEqual(report2["overall"]["true_positives"], 1)
        self.assertEqual(report2["matches"][0]["match_type"], "mixed")

    def test_grouping_by_dimensions_and_algorithm(self):
        ref = reference_payload(
            [
                bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2]),
                bbox_object("r2", "window", [0.5, 0.5, 0.6, 0.6]),
            ],
            project="Project A",
            fmt="raster",
        )
        pred = prediction_payload(
            [bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2])],
            project="Project A",
            fmt="raster",
            algorithm="cv-v0",
            processing_time_s=2.5,
            inference_cost=0.12,
            manual_corrections=3,
        )
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["by_project"]["Project A"]["true_positives"], 1)
        self.assertEqual(report["by_format"]["raster"]["false_negatives"], 1)
        self.assertEqual(report["by_drawing"]["plan.pdf"]["true_positives"], 1)
        algo = report["by_algorithm"]["cv-v0"]
        self.assertEqual(algo["true_positives"], 1)
        self.assertEqual(algo["processing_time_s"], 2.5)
        self.assertEqual(algo["inference_cost"], 0.12)
        self.assertEqual(algo["manual_corrections"], 3)
        self.assertEqual(report["overall"]["processing_time_s"], 2.5)
        self.assertEqual(report["overall"]["manual_corrections"], 3)

    def test_multiple_algorithms_scored_independently(self):
        ref = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        pred = prediction_payload([bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2])], algorithm="algo-a")
        pred["documents"][0]["pages"][0]["objects"].append(
            bbox_object("p2", "door", [0.5, 0.5, 0.6, 0.6], algorithm="algo-b")
        )
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["by_algorithm"]["algo-a"]["true_positives"], 1)
        self.assertEqual(report["by_algorithm"]["algo-b"]["false_positives"], 1)
        self.assertEqual(report["by_algorithm"]["algo-b"]["false_negatives"], 1)

    def test_ai_reference_objects_are_never_ground_truth(self):
        ref = reference_payload(
            [
                bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2], source="ai"),
                bbox_object("r2", "window", [0.5, 0.5, 0.6, 0.6]),
            ]
        )
        pred = prediction_payload(
            [
                bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2]),
                bbox_object("p2", "window", [0.5, 0.5, 0.6, 0.6]),
            ]
        )
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["overall"]["reference_objects_scored"], 1)
        self.assertEqual(report["overall"]["true_positives"], 1)
        self.assertEqual(report["overall"]["false_positives"], 1)

    def test_unconfirmed_and_ambiguous_reference_filters(self):
        ref = reference_payload(
            [
                bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2], classification_confirmed=False),
                bbox_object("r2", "window", [0.5, 0.5, 0.6, 0.6], ambiguous=True),
                bbox_object("r3", "window", [0.7, 0.7, 0.8, 0.8]),
            ]
        )
        pred = prediction_payload(
            [
                bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2]),
                bbox_object("p2", "window", [0.5, 0.5, 0.6, 0.6]),
                bbox_object("p3", "window", [0.7, 0.7, 0.8, 0.8]),
            ]
        )
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["overall"]["reference_objects_scored"], 1)
        self.assertEqual(report["overall"]["true_positives"], 1)
        included = metrics.evaluate_documents(
            ref, pred, include_unconfirmed=True, include_ambiguous=True
        )
        self.assertEqual(included["overall"]["reference_objects_scored"], 3)
        self.assertEqual(included["overall"]["true_positives"], 3)

    def test_payload_level_metadata_counted_once(self):
        ref = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        pred = prediction_payload([bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2])], algorithm="x")
        pred["processing_time_s"] = 4.0
        pred["inference_cost"] = 0.5
        pred["manual_corrections"] = 2
        report = metrics.evaluate_documents(ref, pred)
        self.assertEqual(report["overall"]["processing_time_s"], 4.0)
        self.assertEqual(report["overall"]["inference_cost"], 0.5)
        self.assertEqual(report["overall"]["manual_corrections"], 2)


class AnnotationUtilityTests(SimpleTestCase):
    def test_validation_rejects_bad_geometry(self):
        self.assertEqual(annotations.validate_bbox([0.2, 0.2, 0.1, 0.1]), [0.1, 0.1, 0.2, 0.2])
        with self.assertRaises(annotations.AnnotationError):
            annotations.validate_bbox([0.2, 0.2, 0.2, 0.3])
        with self.assertRaises(annotations.AnnotationError):
            annotations.validate_bbox([0.1, 0.1, 1.2, 0.3])
        with self.assertRaises(annotations.AnnotationError):
            annotations.validate_segment([[0.1, 0.1], [0.1, 0.1]])

    def test_compare_annotation_sets(self):
        reference = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        candidate = reference_payload(
            [
                bbox_object("c1", "door", [0.1, 0.1, 0.2, 0.2]),
                bbox_object("c2", "window", [0.4, 0.4, 0.5, 0.5]),
            ]
        )
        comparison = annotations.compare_annotation_sets(reference, candidate)
        self.assertEqual(comparison["overall"]["true_positives"], 1)
        self.assertEqual(comparison["overall"]["false_positives"], 1)
        self.assertEqual(comparison["by_category"]["window"]["false_positives"], 1)

    def test_load_annotation_file_from_disk(self):
        import json
        import tempfile
        from pathlib import Path

        payload = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ref.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            loaded = annotations.load_annotation_file(path)
        self.assertEqual(loaded["documents"][0]["pages"][0]["objects"][0]["category"], "door")

    def test_markdown_report_contains_headings(self):
        ref = reference_payload([bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])])
        pred = prediction_payload([bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2])])
        report = metrics.evaluate_documents(ref, pred)
        markdown = metrics.format_markdown_report(report, "Test run")
        self.assertIn("# Test run", markdown)
        self.assertIn("By entity category", markdown)


class IdentityReconciliationTests(SimpleTestCase):
    """F-05: DB UUID exports and CLI SHA-256 predictions share explicit identity."""

    def _db_reference(self, *, uuid="11111111-1111-1111-1111-111111111111", sha="a" * 64):
        return {
            "schema_version": 1,
            "kind": "grandee_reference_annotations",
            "identity_map": [
                {
                    "drawing_id": uuid,
                    "sha256": sha,
                    "file_revision": sha,
                    "page_number": 1,
                    "region": "",
                }
            ],
            "documents": [
                {
                    "drawing_id": uuid,
                    "filename": "plan.pdf",
                    "sha256": sha,
                    "file_revision": sha,
                    "project": "P",
                    "format": "vector",
                    "pages": [
                        {
                            "page_number": 1,
                            "annotation_status": "fully_annotated",
                            "objects": [bbox_object("r1", "door", [0.1, 0.1, 0.2, 0.2])],
                            "regions": [],
                        }
                    ],
                }
            ],
        }

    def _cli_prediction(self, *, sha="a" * 64, page=1, drawing_id=None):
        return {
            "schema_version": 1,
            "kind": "grandee_predictions",
            "documents": [
                {
                    "drawing_id": drawing_id or sha,
                    "filename": "plan.pdf",
                    "sha256": sha,
                    "project": "P",
                    "format": "vector",
                    "pages": [
                        {
                            "page_number": page,
                            "objects": [bbox_object("p1", "door", [0.1, 0.1, 0.2, 0.2])],
                            "regions": [],
                        }
                    ],
                }
            ],
        }

    def test_same_perfect_prediction_via_db_uuid_and_cli_sha256(self):
        reference = self._db_reference()
        cli = self._cli_prediction()
        report = metrics.evaluate_documents(reference, cli)
        overall = report["overall"]
        self.assertEqual(overall["true_positives"], 1)
        self.assertEqual(overall["false_positives"], 0)
        self.assertEqual(overall["false_negatives"], 0)
        # The same document evaluated through the export route also scores 1.
        db_route = metrics.evaluate_documents(reference, reference)
        self.assertEqual(db_route["overall"]["true_positives"], 1)
        self.assertEqual(db_route["overall"]["false_positives"], 0)
        self.assertEqual(db_route["overall"]["false_negatives"], 0)

    def test_explicit_identity_map_links_uuid_only_to_sha_only(self):
        reference = self._db_reference()
        reference["documents"][0]["sha256"] = ""
        reference["documents"][0]["file_revision"] = ""
        reference["identity_map"] = [
            {"drawing_id": "11111111-1111-1111-1111-111111111111", "sha256": "b" * 64, "file_revision": "rev-1"}
        ]
        prediction = self._cli_prediction(sha="b" * 64)
        prediction["documents"][0]["file_revision"] = "rev-1"
        report = metrics.evaluate_documents(reference, prediction)
        self.assertEqual(report["overall"]["true_positives"], 1)

    def test_different_page_is_a_negative_control(self):
        reference = self._db_reference()
        report = metrics.evaluate_documents(reference, self._cli_prediction(page=2))
        overall = report["overall"]
        self.assertEqual(overall["true_positives"], 0)
        self.assertEqual(overall["false_positives"], 1)
        self.assertEqual(overall["false_negatives"], 1)

    def test_different_file_revision_and_region_do_not_cross_match(self):
        reference = self._db_reference()
        other_revision = self._cli_prediction()
        other_revision["documents"][0]["file_revision"] = "rev-2"
        report = metrics.evaluate_documents(reference, other_revision)
        self.assertEqual(report["overall"]["true_positives"], 0)
        other_region = self._cli_prediction()
        other_region["documents"][0]["pages"][0]["objects"][0]["region"] = "sheet-region-2"
        report = metrics.evaluate_documents(reference, other_region)
        self.assertEqual(report["overall"]["true_positives"], 0)

    def test_unknown_identity_fails_visibly(self):
        reference = self._db_reference()
        unknown = self._cli_prediction(sha="c" * 64)
        with self.assertRaises(metrics.IdentityError) as ctx:
            metrics.evaluate_documents(reference, unknown)
        self.assertIn("Unknown prediction drawing identity", str(ctx.exception))
