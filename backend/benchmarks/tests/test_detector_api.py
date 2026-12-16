"""API tests for the detector lab endpoints and reference review."""
from __future__ import annotations

from core.tests.base import GrandeeAPITestCase
from benchmarks.models import DetectionRun


class DetectorAPITests(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Detector project")
        self.drawing = self.upload_sample(self.project["id"])
        self.sheet_id = self.drawing["sheets"][0]["id"]
        self.drawing_id = self.drawing["id"]

    def test_catalog_and_run_endpoints(self):
        catalog = self.client.get(f"/api/sheets/{self.sheet_id}/detectors")
        self.assertEqual(catalog.status_code, 200, catalog.content)
        body = catalog.json()
        keys = {row["key"] for row in body["detectors"]}
        self.assertEqual(keys, {"A", "B", "C", "D", "E", "F", "G"})
        self.assertIn("ensemble_combinations", body)
        self.assertEqual(body["runs"], [])

        # F is unavailable by default; E runs and returns quickly.
        response = self.json_post(
            f"/api/sheets/{self.sheet_id}/detectors/run",
            {"detectors": ["E", "F"], "include_ensemble": False},
        )
        self.assertEqual(response.status_code, 200, response.content)
        runs = response.json()["runs"]
        self.assertEqual(len(runs), 2)
        by_key = {run["detector_key"]: run for run in runs}
        self.assertEqual(by_key["E"]["status"], "completed")
        self.assertEqual(by_key["F"]["status"], "unavailable")
        self.assertIn("disabled", by_key["F"]["error"])

        # Run two local detectors with ensemble merging.
        response = self.json_post(
            f"/api/sheets/{self.sheet_id}/detectors/run",
            {"detectors": ["A", "B"], "include_ensemble": True},
        )
        self.assertEqual(response.status_code, 200, response.content)
        runs = response.json()["runs"]
        keys = [run["detector_key"] for run in runs]
        self.assertEqual(keys, ["A", "B", "G"])
        self.assertEqual(runs[2]["detector_name"], "Ensemble (A+B)")

        listing = self.client.get(f"/api/sheets/{self.sheet_id}/detectors")
        self.assertEqual(listing.status_code, 200)
        self.assertGreaterEqual(len(listing.json()["runs"]), 5)

    def test_review_run_against_reference_annotations(self):
        run = DetectionRun.objects.create(
            sheet_id=self.sheet_id,
            detector_key="A",
            detector_name="Geometric door detection",
            algorithm_version="1.0",
            status="completed",
            region_inputs=[{"format": "vector"}],
            candidates=[
                {
                    "candidate_id": "cand-1",
                    "entity_category": "door",
                    "proposed_subtype": "single_swing",
                    "bbox": [0.1, 0.1, 0.2, 0.2],
                    "centre": [0.15, 0.15],
                    "orientation_deg": 0,
                    "source_document": "sample.pdf",
                    "source_page": 1,
                    "source_region": {"id": "r1", "bbox": [0, 0, 1, 1]},
                    "supporting_primitives": [],
                    "associated_text": [],
                    "detection_method": "A",
                    "raw_score": 0.9,
                    "algorithm_version": "1.0",
                    "supporting_evidence": {},
                    "detector_key": "A",
                    "opening_segment": None,
                },
                {
                    "candidate_id": "cand-2",
                    "entity_category": "window",
                    "proposed_subtype": "window_assembly",
                    "bbox": [0.7, 0.7, 0.8, 0.8],
                    "centre": [0.75, 0.75],
                    "orientation_deg": 0,
                    "source_document": "sample.pdf",
                    "source_page": 1,
                    "source_region": {"id": "r1", "bbox": [0, 0, 1, 1]},
                    "supporting_primitives": [],
                    "associated_text": [],
                    "detection_method": "A",
                    "raw_score": 0.8,
                    "algorithm_version": "1.0",
                    "supporting_evidence": {},
                    "detector_key": "A",
                    "opening_segment": None,
                },
            ],
            metadata={"counts": {"total": 2, "doors": 1, "windows": 1}},
            duration_s=0.5,
        )
        # No reference annotations -> unmeasured.
        review = self.json_post(f"/api/detection-runs/{run.id}/review", {})
        self.assertEqual(review.status_code, 200, review.content)
        self.assertEqual(review.json()["status"], "unmeasured_no_reference_annotations")

        # Create a confirmed reference set with one matching door and one
        # missed window.
        annotation_set = self.json_post(
            f"/api/drawings/{self.drawing_id}/annotation-sets",
            {"version_label": "v1", "reviewer": "QS", "origin": "human"},
        ).json()
        for category, bbox in (
            ("door", [0.1, 0.1, 0.2, 0.2]),
            ("window", [0.3, 0.3, 0.4, 0.4]),
        ):
            response = self.json_post(
                f"/api/annotation-sets/{annotation_set['id']}/objects",
                {
                    "sheet_id": self.sheet_id,
                    "category": category,
                    "geometry_type": "bbox",
                    "bbox": bbox,
                    "classification_confirmed": True,
                },
            )
            self.assertEqual(response.status_code, 200, response.content)

        review = self.json_post(
            f"/api/detection-runs/{run.id}/review",
            {"annotation_set_id": annotation_set["id"]},
        )
        self.assertEqual(review.status_code, 200, review.content)
        body = review.json()
        self.assertEqual(body["status"], "measured")
        self.assertEqual(body["summary"]["true_positives"], 1)
        self.assertEqual(body["summary"]["false_positives"], 1)
        self.assertEqual(body["summary"]["false_negatives"], 1)
        self.assertEqual(body["candidate_status"]["cand-1"]["status"], "matched")
        self.assertEqual(body["candidate_status"]["cand-2"]["status"], "false_positive")
        self.assertEqual(len(body["missed_references"]), 1)
        self.assertEqual(body["missed_references"][0]["category"], "window")

        deleted = self.client.delete(f"/api/detection-runs/{run.id}")
        self.assertEqual(deleted.status_code, 200)
