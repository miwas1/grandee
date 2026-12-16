"""End-to-end analysis tests with the real detectors (no monkeypatching).

* ``samples/Grandee-demo.pdf`` is in Git: proves the API plumbing, cooperative
  advance loop and payload structure on the synthetic fixture (its candidate
  count may legitimately be zero).
* ``private/01_Bungalow_B_Telford_BUNGALOW-01.pdf`` is a private drawing and
  only runs when present locally.
"""
from __future__ import annotations

import unittest
from pathlib import Path

from core.models import BOQItem, Entity
from core.tests.base import GrandeeAPITestCase

REPO = Path(__file__).resolve().parents[3]
PRIVATE_PDF = REPO / "private" / "01_Bungalow_B_Telford_BUNGALOW-01.pdf"

TERMINAL = ("awaiting_review", "completed", "failed", "cancelled", "partial")


class DemoPdfAnalysisTests(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project("Demo analysis")
        self.drawing = self.upload_sample(self.project["id"])
        self.sheet_ids = [sheet["id"] for sheet in self.drawing["sheets"]]

    def test_demo_pdf_analysis_run_completes_through_the_api(self):
        response = self.json_post(
            f"/api/projects/{self.project['id']}/analysis/runs",
            {"sheet_ids": self.sheet_ids, "generate_boq": False},
        )
        self.assertEqual(response.status_code, 200, response.content)
        run = response.json()
        self.assertEqual(run["status"], "queued")
        self.assertEqual(run["progress"]["sheets_total"], len(self.sheet_ids))

        payload = None
        for _ in range(10):
            response = self.client.post(f"/api/analysis/runs/{run['id']}/advance")
            self.assertEqual(response.status_code, 200, response.content)
            payload = response.json()
            if payload["status"] in TERMINAL:
                break
        self.assertIn(payload["status"], ("completed", "awaiting_review"), payload)
        self.assertIsNotNone(payload["finished_at"])

        progress = payload["progress"]
        self.assertEqual(progress["sheets_total"], len(self.sheet_ids))
        self.assertEqual(progress["sheets_done"], len(self.sheet_ids))
        self.assertIsNone(progress["current_sheet_id"])
        for sheet_id in self.sheet_ids:
            entry = progress["sheets"][sheet_id]
            self.assertEqual(entry["status"], "done", entry)
            self.assertEqual(entry["error"], "")
            self.assertIsInstance(entry["candidates"], int)
            self.assertGreaterEqual(entry["regions"], 1)
            self.assertGreaterEqual(entry["duration_s"], 0.0)

        summary = payload["summary"]
        self.assertIn("by_kind", summary)
        self.assertIn("by_category", summary)
        self.assertEqual(summary["ai"]["requested"], False)
        self.assertIn("calls", summary["ai"])
        self.assertIn("cost_usd", summary["ai"])
        self.assertIn("timings", summary)
        self.assertIsNotNone(summary["timings"]["started_at"])
        self.assertGreaterEqual(summary["timings"]["total_s"], 0.0)
        self.assertIn("affected_item_ids", payload)

        response = self.client.get(f"/api/analysis/runs/{run['id']}")
        self.assertEqual(response.status_code, 200, response.content)
        detail = response.json()
        self.assertEqual(detail["id"], run["id"])
        self.assertEqual(detail["status"], payload["status"])
        self.assertIsInstance(detail["regions"], list)
        self.assertGreaterEqual(len(detail["regions"]), len(self.sheet_ids))
        self.assertIsInstance(detail["changes"], list)
        for change in detail["changes"]:
            self.assertIn(
                change["kind"],
                ("new", "unchanged", "suppressed_rejected", "kept_manual", "class_change", "missing"),
            )
            self.assertIn(change["status"], ("proposed", "applied", "dismissed"))

        entities = Entity.objects.filter(sheet__drawing__project_id=self.project["id"])
        new_changes = [c for c in detail["changes"] if c["kind"] == "new"]
        if detail["status"] == "completed" and new_changes:
            self.assertEqual(entities.count(), len(new_changes))
        for entity in entities:
            self.assertEqual(entity.source, Entity.Source.DETECTED)
            self.assertEqual(entity.verification, Entity.Verification.UNVERIFIED)
            self.assertTrue(entity.evidence.get("candidate_id"))
            self.assertTrue(entity.detection_key)
            self.assertEqual(str(entity.analysis_run_id), run["id"])

        # The run is terminal: advancing again is a conflict.
        response = self.client.post(f"/api/analysis/runs/{run['id']}/advance")
        self.assertEqual(response.status_code, 409)


@unittest.skipUnless(PRIVATE_PDF.exists(), "private dataset drawing is not present")
class PrivateDatasetAnalysisTests(GrandeeAPITestCase):
    def test_private_drawing_analyses_to_entities_and_generated_bill(self):
        project = self.create_project("Telford bungalow")
        with PRIVATE_PDF.open("rb") as handle:
            response = self.client.post(
                f"/api/projects/{project['id']}/drawings",
                {"file": handle, "title": "Telford bungalow"},
            )
        self.assertEqual(response.status_code, 200, response.content)
        drawing = response.json()
        sheet_ids = [sheet["id"] for sheet in drawing["sheets"]]
        self.assertTrue(sheet_ids)

        response = self.json_post(
            f"/api/projects/{project['id']}/analysis/runs",
            {
                "sheet_ids": sheet_ids,
                "categories": ["door", "window"],
                "generate_boq": True,
                "auto_apply": True,
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        run = response.json()

        payload = None
        for _ in range(15):
            response = self.client.post(f"/api/analysis/runs/{run['id']}/advance")
            self.assertEqual(response.status_code, 200, response.content)
            payload = response.json()
            if payload["status"] in TERMINAL:
                break
        self.assertIn(payload["status"], ("completed", "awaiting_review"), payload)

        candidates = sum(
            entry["candidates"] for entry in payload["progress"]["sheets"].values()
        )
        self.assertGreater(candidates, 0)
        detail = self.client.get(f"/api/analysis/runs/{run['id']}").json()
        entities = Entity.objects.filter(sheet__drawing__project_id=project["id"])
        self.assertGreater(entities.count(), 0)
        applied_new = [c for c in detail["changes"] if c["kind"] == "new"]
        self.assertGreater(len(applied_new), 0)
        self.assertEqual(entities.count(), len(applied_new))
        self.assertTrue(detail["summary"]["bill"]["generated"])
        generated_items = BOQItem.objects.filter(
            section__project_id=project["id"], origin=BOQItem.Origin.GENERATED
        )
        self.assertGreater(generated_items.count(), 0)
        self.assertTrue(any(item.linked_count > 0 for item in generated_items))
        self.assertTrue(all(e.boq_item_id is not None for e in entities))
