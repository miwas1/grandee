"""Day 3.5 analysis regressions (F-03/F-04/F-07/F-08)."""
from __future__ import annotations

from analysis import matching
from analysis.models import AnalysisChange, AnalysisRegion, AnalysisRun
from analysis.tests.test_analysis_api import AnalysisTestBase, cand
from core.models import BOQItem, Entity


class AnalysisScopeAndIdempotencyTests(AnalysisTestBase):
    """F-07/F-08: sub-region/category scope, empty selection, grouping, coverage."""

    def test_subregion_rerun_never_marks_outside_entities_missing(self):
        candidates = [
            cand("c-left", bbox=(0.10, 0.10, 0.20, 0.20), tag="D01"),
            cand("c-right", bbox=(0.70, 0.70, 0.80, 0.80), tag="D02"),
        ]
        with self.fake_detection(candidates):
            run1 = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": True, "generate_boq": False}
            )
            self.advance_to_end(run1["id"])
        entities = self.sheet_entities(self.sheet["id"])
        self.assertEqual(len(entities), 2)
        left = next(e for e in entities if e["tag"] == "D01")
        right = next(e for e in entities if e["tag"] == "D02")

        # Re-analyse only the left half with no detections found there.
        with self.fake_detection([]):
            run2 = self.post_run(
                {
                    "sheet_ids": [self.sheet["id"]],
                    "regions": {self.sheet["id"]: [[0.0, 0.0, 0.5, 1.0]]},
                    "auto_apply": False,
                    "generate_boq": False,
                }
            )
            self.advance_to_end(run2["id"])
        detail = self.get_run(run2["id"])
        missing_entities = {c["entity_id"] for c in detail["changes"] if c["kind"] == "missing"}
        self.assertIn(left["id"], missing_entities)
        self.assertNotIn(right["id"], missing_entities)
        self.assertEqual(Entity.objects.get(id=right["id"]).verification, "unverified")

    def test_single_category_run_does_not_mark_openings_or_other_categories_missing(self):
        types = self.types
        response = self.json_post(
            f"/api/sheets/{self.sheet['id']}/entities",
            {
                "entity_type_id": types["OP"]["id"],
                "x": 0.2,
                "y": 0.2,
                "source": "detected",
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        opening = response.json()
        window = self.mark(self.sheet["id"], "W01", 0.5, 0.5, source="detected")
        with self.fake_detection([]):
            run = self.post_run(
                {
                    "sheet_ids": [self.sheet["id"]],
                    "categories": ["door"],
                    "auto_apply": False,
                    "generate_boq": False,
                }
            )
            self.advance_to_end(run["id"])
        detail = self.get_run(run["id"])
        missing = {c["entity_id"] for c in detail["changes"] if c["kind"] == "missing"}
        self.assertNotIn(opening["id"], missing)
        self.assertNotIn(window["id"], missing)

    def test_classify_kind_never_proposes_class_change_on_manual_or_verified(self):
        record = {"category": "door", "bbox": [0.1, 0.1, 0.2, 0.2], "detection_key": "k", "score": 0.9}
        for entity in (
            {"category": "window", "verification": "verified", "source": "detected"},
            {"category": "window", "verification": "unverified", "source": "manual"},
        ):
            kind, _reason = matching.classify_kind(record, entity)
            self.assertEqual(kind, "kept_manual")

    def test_explicit_empty_change_ids_applies_zero_changes(self):
        with self.fake_detection([cand("c-1"), cand("c-2", bbox=(0.5, 0.5, 0.6, 0.6))]):
            run = self.post_run(
                {
                    "sheet_ids": [self.sheet["id"]],
                    "auto_apply": False,
                    "generate_boq": False,
                }
            )
            self.advance_to_end(run["id"])
        before = AnalysisChange.objects.filter(run_id=run["id"], status="proposed").count()
        self.assertEqual(before, 2)
        response = self.json_post(
            f"/api/analysis/runs/{run['id']}/apply",
            {"change_ids": [], "generate_boq": True},
        )
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result["applied_change_ids"], [])
        self.assertEqual(result["skipped"], [])
        self.assertEqual(self.sheet_entities(self.sheet["id"]), [])
        self.assertEqual(BOQItem.objects.filter(section__project_id=self.project["id"]).count(), 0)
        self.assertEqual(
            AnalysisChange.objects.filter(run_id=run["id"], status="proposed").count(), before
        )

    def test_auto_apply_is_one_undo_action(self):
        candidates = [
            cand("c-1", bbox=(0.10, 0.10, 0.20, 0.20), tag="D01"),
            cand("c-2", bbox=(0.40, 0.10, 0.50, 0.20), tag="D01"),
            cand("c-3", bbox=(0.70, 0.10, 0.80, 0.20), tag="D02"),
        ]
        with self.fake_detection(candidates):
            run = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": True, "generate_boq": False}
            )
            self.advance_to_end(run["id"])
        self.assertEqual(len(self.sheet_entities(self.sheet["id"])), 3)
        undo = self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        self.assertEqual(undo.status_code, 200, undo.content)
        self.assertEqual(self.sheet_entities(self.sheet["id"]), [])

    def test_only_latest_non_cancelled_run_contributes_regions(self):
        with self.fake_detection([cand("c-1")]):
            run1 = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": False, "generate_boq": False}
            )
            self.advance_to_end(run1["id"])
            run2 = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": False, "generate_boq": False}
            )
            self.advance_to_end(run2["id"])
        review = self.client.get(f"/api/projects/{self.project['id']}/review").json()
        self.assertEqual(review["completion"]["regions_total"], 1)
        self.assertEqual(len(review["queues"]["unreviewed_regions"]), 1)

        # A cancelled run's regions never contribute coverage.
        run3 = AnalysisRun.objects.create(
            project_id=self.project["id"], status=AnalysisRun.Status.CANCELLED, config={}
        )
        AnalysisRegion.objects.create(
            run=run3,
            sheet_id=self.sheet["id"],
            bbox=[0.0, 0.0, 1.0, 1.0],
            status=AnalysisRegion.Status.UNREVIEWED,
        )
        review = self.client.get(f"/api/projects/{self.project['id']}/review").json()
        self.assertEqual(review["completion"]["regions_total"], 1)

    def test_repeat_advance_and_apply_leave_counts_and_coverage_unchanged(self):
        with self.fake_detection([cand("c-1"), cand("c-2", bbox=(0.5, 0.5, 0.6, 0.6))]):
            run = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": False, "generate_boq": False}
            )
            self.advance_to_end(run["id"])
        entities_before = Entity.objects.filter(sheet_id=self.sheet["id"]).count()
        changes_before = AnalysisChange.objects.filter(run_id=run["id"]).count()
        regions_before = AnalysisRegion.objects.filter(run_id=run["id"]).count()
        second_advance = self.advance(run["id"], expect=409)
        self.assertEqual(Entity.objects.filter(sheet_id=self.sheet["id"]).count(), entities_before)
        self.assertEqual(AnalysisChange.objects.filter(run_id=run["id"]).count(), changes_before)
        self.assertEqual(AnalysisRegion.objects.filter(run_id=run["id"]).count(), regions_before)
        self.assertTrue(second_advance)

        applied = self.json_post(
            f"/api/analysis/runs/{run['id']}/apply", {"kinds": ["new", "missing"], "generate_boq": False}
        ).json()
        self.assertEqual(len(applied["applied_change_ids"]), 2)
        again = self.json_post(
            f"/api/analysis/runs/{run['id']}/apply",
            {"change_ids": applied["applied_change_ids"], "generate_boq": False},
        ).json()
        self.assertEqual(again["applied_change_ids"], [])
        self.assertEqual(Entity.objects.filter(sheet_id=self.sheet["id"]).count(), 2)
        self.assertEqual(AnalysisChange.objects.filter(run_id=run["id"]).count(), changes_before)
        self.assertEqual(AnalysisRegion.objects.filter(run_id=run["id"]).count(), regions_before)

    def test_apply_persists_bill_summary_and_timings(self):
        with self.fake_detection([cand("c-1", tag="D01")]):
            run = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": False, "generate_boq": True}
            )
            self.advance_to_end(run["id"])
        response = self.json_post(
            f"/api/analysis/runs/{run['id']}/apply", {"kinds": ["new", "missing"], "generate_boq": True}
        )
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertTrue(result["bill_impact"]["generated"])
        stored = self.get_run(run["id"])
        self.assertIn("bill", stored["summary"])
        self.assertTrue(stored["summary"]["bill"]["generated"])
        self.assertIn("bill_s", stored["summary"]["timings"])

    def test_omitted_options_preview_and_only_selected_change_is_added(self):
        with self.fake_detection([cand("one"), cand("two", bbox=(0.5, 0.5, 0.6, 0.6))]):
            run = self.post_run({"sheet_ids": [self.sheet["id"]]})
            self.advance_to_end(run["id"])
        detail = self.get_run(run["id"])
        self.assertEqual(detail["status"], "awaiting_review")
        self.assertEqual(detail["regions"][0]["counts"], {"door": 2, "window": 0, "opening": 0})
        self.assertEqual(self.sheet_entities(self.sheet["id"]), [])
        url = f"/api/analysis/runs/{run['id']}/apply"
        result = self.json_post(url, {}).json()
        self.assertEqual(result["applied_change_ids"], [])
        selected = detail["changes"][0]["id"]
        result = self.json_post(url, {"change_ids": [selected]}).json()
        self.assertEqual(result["applied_change_ids"], [selected])
        self.assertEqual(len(self.sheet_entities(self.sheet["id"])), 1)
        self.assertFalse(BOQItem.objects.filter(section__project_id=self.project["id"]).exists())
        self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        self.assertEqual(self.sheet_entities(self.sheet["id"]), [])

    def test_old_revision_proposals_cannot_be_applied(self):
        from core.models import Sheet

        with self.fake_detection([cand("one")]):
            run = self.post_run({"sheet_ids": [self.sheet["id"]], "auto_apply": False})
            self.advance_to_end(run["id"])
        selected = self.get_run(run["id"])["changes"][0]["id"]
        Sheet.objects.filter(pk=self.sheet["id"]).update(revision="B")
        result = self.json_post(f"/api/analysis/runs/{run['id']}/apply", {"change_ids": [selected]}).json()
        self.assertEqual(result["applied_change_ids"], [])
        self.assertIn("revision", result["skipped"][0]["reason"].lower())
        self.assertEqual(self.sheet_entities(self.sheet["id"]), [])
