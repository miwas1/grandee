"""End-to-end detection on synthetic sheets with known grids (no database)."""
from __future__ import annotations

from unittest import mock

from django.test import SimpleTestCase

from grids import synthetic
from grids.detection import ocr
from grids.detection.config import GridDetectionConfig
from grids.detection.pipeline import detect_grids
from grids.evaluation import Counts, evaluate, score_page


def run(name: str, config: GridDetectionConfig | None = None):
    data, truth = synthetic.build(name)
    return detect_grids(data, 1, config), truth["pages"][0]["axes"]


def proposed(result):
    return [a for a in result.axes if a.status in ("accepted", "uncertain")]


class VectorDetectionTests(SimpleTestCase):
    def test_complete_grid(self):
        result, truth = run("complete")
        self.assertEqual(result.mode, "vector")
        labels = sorted(a.normalised_label for a in result.axes if a.status == "accepted")
        self.assertEqual(labels, sorted(t["label"] for t in truth))
        self.assertEqual(len([s for s in result.systems if len(s.axis_keys) > 1]), 1)
        for axis in result.axes:
            self.assertTrue(axis.labels, "every accepted axis keeps its label evidence")
            self.assertEqual(axis.detection_method, "vector")
            self.assertLessEqual(axis.score, 1.0)

    def test_rotated_grid(self):
        result, truth = run("rotated")
        counts, errors = score_page(result, truth, ("accepted",))
        self.assertEqual(counts.labelled, len(truth), errors)
        angles = {round(a.angle) for a in result.axes}
        self.assertTrue({25, 115} <= angles)

    def test_partial_grid_keeps_gaps_and_unlabelled_axes(self):
        result, truth = run("partial")
        counts, errors = score_page(result, truth, ("accepted", "uncertain"))
        self.assertEqual(counts.labelled, len(truth), errors)
        unlabelled = [a for a in result.axes if not a.normalised_label]
        self.assertEqual(len(unlabelled), 1)
        self.assertEqual(unlabelled[0].status, "uncertain", "an axis without a label is never auto-accepted")
        interrupted = [a for a in result.axes if a.supporting["gaps"]]
        self.assertTrue(interrupted, "the interrupted axis records its gap")
        primes = {a.normalised_label for a in result.axes}
        self.assertTrue({"A'", "1A", "E1"} <= primes)

    def test_missing_labels_are_not_invented(self):
        result, truth = run("missing_labels")
        self.assertEqual(len(proposed(result)), len(truth))
        for axis in result.axes:
            self.assertEqual(axis.normalised_label, "")
            self.assertEqual(axis.status, "uncertain")

    def test_dimension_lines_and_decoys_are_rejected(self):
        result, _ = run("dimension_decoys")
        self.assertEqual(proposed(result), [])
        reasons = {r for c in result.diagnostics["candidates"] for r in c["reasons"]}
        self.assertIn("looks like a dimension line", reasons)

    def test_multiple_plans_form_separate_systems(self):
        result, truth = run("multiple_plans")
        counts, errors = score_page(result, truth, ("accepted",))
        self.assertEqual(counts.labelled, len(truth), errors)
        systems = [s for s in result.systems if len(s.axis_keys) > 1]
        self.assertEqual(sorted(len(s.axis_keys) for s in systems), [6, 8])

    def test_sheet_without_grid(self):
        result, _ = run("no_grid")
        self.assertEqual(proposed(result), [])
        self.assertGreater(result.diagnostics["counts"]["candidates"], 0, "candidates were considered and rejected")

    def test_thresholds_are_configurable(self):
        strict = GridDetectionConfig.from_overrides({"accept_score": 1.2, "review_score": 1.1})
        result, _ = run("complete", strict)
        self.assertEqual(proposed(result), [])

    def test_diagnostics_payload(self):
        result, _ = run("complete")
        diagnostics = result.diagnostics
        for key in ("segments", "candidates", "labels", "associations", "counts", "timings", "config"):
            self.assertIn(key, diagnostics)
        rejected = [c for c in diagnostics["candidates"] if c["status"] == "rejected"]
        self.assertTrue(rejected)
        sample = diagnostics["candidates"][0]
        self.assertIn("bubble", sample["components"])
        self.assertIn("dimension", sample["penalties"])
        for point in (sample["start"], sample["end"]):
            self.assertTrue(all(0 <= v <= 1 for v in point))

    def test_precision_and_recall_on_vector_scenarios(self):
        """Regression guard on the development scenarios (see docs/grid-evaluation.md)."""
        accepted, offered = Counts(), Counts()
        for name in ("complete", "partial", "rotated", "missing_labels", "dimension_decoys", "multiple_plans", "no_grid"):
            data, truth = synthetic.build(name)
            result = evaluate(name, data, truth)
            accepted.add(result.accepted)
            offered.add(result.proposed)
        self.assertGreaterEqual(accepted.labelled_precision, 0.9)
        self.assertGreaterEqual(offered.labelled_precision, 0.9)
        self.assertGreaterEqual(offered.labelled_recall, 0.9)


class RasterDetectionTests(SimpleTestCase):
    def test_scanned_grid_without_ocr_finds_lines_and_never_guesses_labels(self):
        data, truth = synthetic.build("scanned")
        with mock.patch.object(ocr, "available", return_value=False):
            result = detect_grids(data, 1)
        self.assertEqual(result.mode, "raster")
        counts, errors = score_page(result, truth["pages"][0]["axes"], ("accepted", "uncertain"))
        self.assertGreaterEqual(counts.recall, 0.9, errors)
        self.assertGreaterEqual(counts.precision, 0.75, errors)
        for axis in result.axes:
            self.assertEqual(axis.normalised_label, "", "no OCR: labels stay unread")
            self.assertNotEqual(axis.status, "accepted")
        self.assertFalse(result.diagnostics["ocr"]["available"])


class OcrHelperTests(SimpleTestCase):
    def test_clean_text_strips_edge_punctuation_from_stubs(self):
        from grids.detection.ocr import clean_text

        self.assertEqual(clean_text(" 1- "), "1")
        self.assertEqual(clean_text(".2"), "2")
        self.assertEqual(clean_text("'"), "")
        self.assertEqual(clean_text("B'"), "B'")

    def test_vote_prefers_majority_and_lowers_confidence_on_disagreement(self):
        import numpy as np

        from grids.detection.ocr import OcrResult, _vote, prepare

        agreed = _vote([OcrResult("B", 0.8), OcrResult("B", 0.6)])
        self.assertEqual(agreed.text, "B")
        self.assertAlmostEqual(agreed.confidence, 0.8)
        split = _vote([OcrResult("8", 0.9), OcrResult("B", 0.7)])
        self.assertEqual(split.text, "8")
        self.assertLess(split.confidence, 0.9, "a split decision must not look certain")

    def test_prepare_returns_none_for_an_empty_bubble(self):
        import numpy as np

        from grids.detection.ocr import prepare

        blank = np.full((40, 40), 250, dtype=np.uint8)
        self.assertIsNone(prepare(blank, "circle"))
