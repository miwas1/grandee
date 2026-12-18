"""Analysis run API and service tests with synthetic detector candidates.

No PDF is parsed: ``contexts_for_sheet`` and ``detect_candidates_for_sheet``
are monkeypatched. One real-PDF integration test lives in
``test_integration.py``.
"""
from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from unittest.mock import patch

from django.test import override_settings

from analysis import services
from analysis.models import AnalysisChange, AnalysisRegion, AnalysisRun
from analysis.tests.test_matching import make_test_candidate
from benchmarks.detectors.context import RegionContext, frame_for
from benchmarks.detectors.registry import get_detector
from core.models import BOQItem, Entity, EntityType
from core.tests.base import GrandeeAPITestCase


def cand(
    candidate_id,
    *,
    category="door",
    bbox=(0.10, 0.10, 0.20, 0.20),
    score=0.8,
    subtype="single_swing",
    tag="",
    evidence=None,
):
    associated_text = [{"text": tag}] if tag else []
    return make_test_candidate(
        category=category,
        bbox=bbox,
        score=score,
        subtype=subtype,
        candidate_id=candidate_id,
        associated_text=associated_text,
        evidence=evidence,
    )


class AnalysisTestBase(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project("Analysis project")
        self.drawing = self.upload_blank(self.project["id"], pages=1)
        self.sheet = self.drawing["sheets"][0]
        self.types = self.entity_types()

    def add_sheets(self, project_id, pages=2):
        drawing = self.upload_blank(project_id, pages=pages)
        return drawing["sheets"]

    def region_context(self, sheet, bbox=None):
        return RegionContext(
            document_filename="blank.pdf",
            document_sha256=sheet.drawing.sha256,
            drawing_id=str(sheet.drawing_id),
            page_number=sheet.page_number,
            width_pt=595.0,
            height_pt=842.0,
            frame=frame_for(595.0, 842.0),
            region_id=f"sheet-{sheet.id}#p{sheet.page_number}#r1",
            bbox_norm=list(bbox or [0.0, 0.0, 1.0, 1.0]),
            page_format="vector",
            drawing_types=["floor_plan"],
            pdf_path="/nonexistent.pdf",
            metadata={"project": "test"},
        )

    @contextmanager
    def fake_detection(self, candidates, calls=None, ai_calls=0):
        def fake_contexts(sheet):
            return [self.region_context(sheet)]

        def fake_detect(sheet, detector_keys, contexts, use_service=False, options=None):
            if calls is not None:
                calls.append(
                    {
                        "sheet_id": str(sheet.id),
                        "detector_keys": list(detector_keys),
                        "contexts": [[float(v) for v in ctx.bbox_norm] for ctx in contexts],
                        "use_service": use_service,
                    }
                )
            payload = candidates(sheet) if callable(candidates) else candidates
            if isinstance(payload, Exception):
                raise payload
            return {
                "candidates": [dict(item) for item in payload],
                "ai_calls": ai_calls,
                "ai_cost_usd": 0.0 if not ai_calls else 0.01,
                "duration_s": 0.01,
            }

        with patch.object(services, "contexts_for_sheet", fake_contexts), patch.object(
            services, "detect_candidates_for_sheet", fake_detect
        ):
            yield

    def post_run(self, payload, expect=200, project_id=None):
        project_id = project_id or self.project["id"]
        response = self.json_post(f"/api/projects/{project_id}/analysis/runs", payload)
        self.assertEqual(response.status_code, expect, response.content)
        return response.json()

    def advance(self, run_id, budget_s=None, expect=200):
        path = f"/api/analysis/runs/{run_id}/advance"
        if budget_s is None:
            response = self.client.post(path)
        else:
            response = self.json_post(path, {"budget_s": budget_s})
        self.assertEqual(response.status_code, expect, response.content)
        return response.json()

    def advance_to_end(self, run_id, max_calls=10):
        payload = None
        for _ in range(max_calls):
            payload = self.advance(run_id)
            if payload["status"] in ("awaiting_review", "completed", "failed", "cancelled", "partial"):
                return payload
        self.fail(f"Run did not finish after {max_calls} advance calls: {payload}")

    def get_run(self, run_id, query=""):
        response = self.client.get(f"/api/analysis/runs/{run_id}{query}")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def sheet_entities(self, sheet_id):
        response = self.client.get(f"/api/sheets/{sheet_id}/entities")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def patch_entity(self, entity_id, payload):
        response = self.json_patch(f"/api/entities/{entity_id}", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def create_section_and_item(self, code="1.1", **fields):
        section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"code": "1", "title": "Manual"}
        ).json()
        return self.create_item(section["id"], code=code, **fields)


class OptionsTests(AnalysisTestBase):
    def test_options_returns_drawings_sheets_regions_detectors_and_ai(self):
        with override_settings(GRANDEE_ALLOW_CLAUDE_DETECTION=False), patch.dict(
            os.environ, {}, clear=False
        ):
            os.environ.pop("GRANDEE_ANTHROPIC_API_KEY", None)
            os.environ.pop("ANTHROPIC_API_KEY", None)
            available, reason = get_detector("F").available()
            self.assertFalse(available)
            self.assertTrue(reason)
            with patch.object(
                services,
                "contexts_for_sheet",
                lambda sheet: [self.region_context(sheet, [0.1, 0.2, 0.3, 0.4])],
            ):
                response = self.client.get(
                    f"/api/projects/{self.project['id']}/analysis/options"
                )
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(len(payload["drawings"]), 1)
        self.assertEqual(len(payload["sheets"]), 1)
        sheet = payload["sheets"][0]
        self.assertEqual(sheet["id"], self.sheet["id"])
        self.assertEqual(sheet["regions"][0]["bbox"], [0.1, 0.2, 0.3, 0.4])
        self.assertEqual(payload["categories"], ["door", "window"])
        detector_keys = {row["key"] for row in payload["detectors"]}
        self.assertTrue({"A", "B", "C", "D", "E", "F", "G"} <= detector_keys)
        f_row = next(row for row in payload["detectors"] if row["key"] == "F")
        self.assertFalse(f_row["available"])
        self.assertEqual(payload["ai"]["available"], False)
        self.assertEqual(payload["ai"]["reason"], reason)
        self.assertEqual(payload["default_detectors"], ["A", "B", "C", "D"])
        self.assertTrue(payload["ensemble"]["always"])
        self.assertEqual(payload["project_id"], self.project["id"])

    def test_options_survives_bad_sheet_contexts(self):
        with patch.object(services, "contexts_for_sheet", side_effect=RuntimeError("broken pdf")):
            response = self.client.get(f"/api/projects/{self.project['id']}/analysis/options")
        self.assertEqual(response.status_code, 200)
        sheet = response.json()["sheets"][0]
        self.assertEqual(sheet["regions"], [])
        self.assertIn("broken pdf", sheet["regions_error"])


class FirstRunTests(AnalysisTestBase):
    def test_first_run_auto_applies_new_entities(self):
        candidates = [
            cand("c-door", category="door", bbox=(0.10, 0.10, 0.20, 0.20), score=0.9, tag="D01"),
            cand("c-window", category="window", bbox=(0.50, 0.50, 0.62, 0.58), score=0.8, tag="W02", subtype="window_assembly"),
            cand("c-low", category="door", bbox=(0.75, 0.20, 0.85, 0.30), score=0.30, subtype="single_swing"),
        ]
        with self.fake_detection(candidates):
            run = self.post_run(
                {
                    "sheet_ids": [self.sheet["id"]],
                    "categories": ["door", "window"],
                    "auto_apply": True, "generate_boq": False,
                }
            )
            self.assertEqual(run["status"], "queued")
            self.assertEqual(run["progress"]["sheets_total"], 1)
            self.assertEqual(run["progress"]["sheets_done"], 0)
            self.assertEqual(run["config"]["auto_apply"], True)
            self.assertEqual(run["config"]["detectors"], ["A", "B", "C", "D"])
            self.assertFalse(run["summary"]["ai"]["requested"])

            finished = self.advance(run["id"])
        self.assertEqual(finished["status"], "awaiting_review", finished)
        self.assertIsNotNone(finished["finished_at"])
        progress = finished["progress"]
        self.assertEqual(progress["sheets_total"], 1)
        self.assertEqual(progress["sheets_done"], 1)
        self.assertIsNone(progress["current_sheet_id"])
        sheet_progress = progress["sheets"][self.sheet["id"]]
        self.assertEqual(sheet_progress["status"], "done")
        self.assertEqual(sheet_progress["candidates"], 3)
        self.assertEqual(sheet_progress["regions"], 1)
        self.assertEqual(sheet_progress["error"], "")

        detail = self.get_run(run["id"])
        self.assertEqual(len(detail["regions"]), 1)
        region = detail["regions"][0]
        self.assertEqual(region["sheet_id"], self.sheet["id"])
        self.assertEqual(region["status"], "unreviewed")
        self.assertEqual(region["source"], "detected")
        self.assertEqual(region["bbox"], [0.0, 0.0, 1.0, 1.0])

        self.assertEqual(len(detail["changes"]), 3)
        self.assertTrue(all(c["kind"] == "new" for c in detail["changes"]))
        summary = detail["summary"]
        self.assertEqual(summary["by_kind"]["new"], 3)
        self.assertEqual(summary["by_category"], {"door": 1, "window": 1, "opening": 1})
        self.assertEqual(summary["status_counts"]["applied"], 2)
        pending = next(c for c in detail["changes"] if c["category"] == "opening")
        self.assertEqual(pending["status"], "proposed")
        self.assertIsNone(pending["entity_id"])

        entities = self.sheet_entities(self.sheet["id"])
        self.assertEqual(len(entities), 2)
        by_key = {entity["detection_key"]: entity for entity in entities}
        door = by_key["c-door"]
        self.assertEqual(door["source"], "detected")
        self.assertEqual(door["verification"], "unverified")
        self.assertEqual(door["type_code"], "D01")
        self.assertEqual(door["category"], "door")
        self.assertEqual(door["tag"], "D01")
        self.assertEqual(door["subtype"], "single_swing")
        self.assertEqual(door["bbox"], [0.10, 0.10, 0.20, 0.20])
        self.assertAlmostEqual(door["x"], 0.15)
        self.assertAlmostEqual(door["y"], 0.15)
        self.assertAlmostEqual(door["confidence"], 0.9)
        self.assertEqual(door["analysis_run_id"], run["id"])
        self.assertEqual(door["boq_assignment"], "")
        evidence = door["evidence"]
        for key in (
            "detector",
            "method",
            "raw_score",
            "algorithm_version",
            "subtype",
            "constituents",
            "supporting_primitive_count",
            "associated_text",
            "class_conflict",
            "run_id",
            "candidate_id",
        ):
            self.assertIn(key, evidence)
        self.assertEqual(evidence["candidate_id"], "c-door")
        self.assertEqual(evidence["run_id"], run["id"])
        self.assertFalse(evidence["class_conflict"])

        window = by_key["c-window"]
        self.assertEqual(window["type_code"], "W01")
        self.assertEqual(window["tag"], "W02")
        self.assertEqual(window["subtype"], "window_assembly")
        self.assertAlmostEqual(pending["score"], 0.30)

        # Advance on a terminal run is a conflict.
        self.advance(run["id"], expect=409)

    def test_conflicting_candidate_becomes_opening(self):
        candidates = [
            cand(
                "c-conflict",
                category="door",
                bbox=(0.2, 0.2, 0.3, 0.3),
                score=0.95,
                evidence={"class_conflicts": [{"suppressed_category": "window"}]},
            )
        ]
        with self.fake_detection(candidates):
            run = self.post_run({"sheet_ids": [self.sheet["id"]], "auto_apply": True, "generate_boq": False})
            finished = self.advance(run["id"])
        self.assertEqual(finished["status"], "awaiting_review")
        detail = self.get_run(run["id"])
        change = detail["changes"][0]
        self.assertEqual(change["category"], "opening")
        self.assertIn("conflict", change["reason"].lower())
        self.assertEqual(change["status"], "proposed")
        self.assertEqual(self.sheet_entities(self.sheet["id"]), [])
        response = self.json_post(f"/api/analysis/runs/{run['id']}/apply", {"change_ids": [change["id"]]})
        self.assertEqual(response.status_code, 200, response.content)
        entities = self.sheet_entities(self.sheet["id"])
        self.assertEqual(len(entities), 1)
        self.assertEqual(entities[0]["type_code"], "OP")
        self.assertTrue(entities[0]["evidence"]["class_conflict"])

    def test_ai_assisted_unavailable_records_reason_and_continues_locally(self):
        calls = []
        candidates = [cand("c-ai", bbox=(0.2, 0.2, 0.3, 0.3))]
        with override_settings(GRANDEE_ALLOW_CLAUDE_DETECTION=False), patch.dict(
            os.environ, {}, clear=False
        ):
            os.environ.pop("GRANDEE_ANTHROPIC_API_KEY", None)
            os.environ.pop("ANTHROPIC_API_KEY", None)
            available, reason = get_detector("F").available()
            self.assertFalse(available)
            self.assertTrue(reason)
            with self.fake_detection(candidates, calls=calls):
                run = self.post_run(
                    {
                        "sheet_ids": [self.sheet["id"]],
                        "ai_assisted": True,
                        "auto_apply": True, "generate_boq": False,
                    }
                )
                self.assertTrue(run["summary"]["ai"]["requested"])
                self.assertFalse(run["summary"]["ai"]["available"])
                self.assertEqual(run["summary"]["ai"]["reason"], reason)
                finished = self.advance(run["id"])
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(finished["summary"]["ai"]["requested"], True)
        self.assertEqual(finished["summary"]["ai"]["available"], False)
        self.assertEqual(finished["summary"]["ai"]["reason"], reason)
        self.assertEqual(finished["summary"]["ai"]["calls"], 0)
        self.assertEqual(finished["summary"]["ai"]["cost_usd"], 0.0)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("F", calls[0]["detector_keys"])
        self.assertIn("A", calls[0]["detector_keys"])

    def test_ai_only_detector_falls_back_to_local_when_unavailable(self):
        calls = []
        with override_settings(GRANDEE_ALLOW_CLAUDE_DETECTION=False), patch.dict(
            os.environ, {}, clear=False
        ):
            os.environ.pop("GRANDEE_ANTHROPIC_API_KEY", None)
            os.environ.pop("ANTHROPIC_API_KEY", None)
            with self.fake_detection([], calls=calls):
                run = self.post_run(
                    {
                        "sheet_ids": [self.sheet["id"]],
                        "detectors": ["F"],
                        "ai_assisted": True,
                        "generate_boq": False,
                    }
                )
                self.advance(run["id"])
        self.assertEqual(calls[0]["detector_keys"], ["A", "B", "C", "D"])
        self.assertFalse(run["summary"]["ai"]["available"])

    def test_user_regions_restrict_contexts(self):
        calls = []
        candidates = [cand("c-region", bbox=(0.15, 0.15, 0.25, 0.25))]
        with self.fake_detection(candidates, calls=calls):
            run = self.post_run(
                {
                    "sheet_ids": [self.sheet["id"]],
                    "regions": {self.sheet["id"]: [[0.1, 0.1, 0.4, 0.4], [0.5, 0.5, 0.9, 0.9]]},
                    "auto_apply": True, "generate_boq": False,
                }
            )
            finished = self.advance(run["id"])
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(calls[0]["contexts"], [[0.1, 0.1, 0.4, 0.4], [0.5, 0.5, 0.9, 0.9]])
        self.assertEqual(finished["progress"]["sheets"][self.sheet["id"]]["regions"], 2)
        detail = self.get_run(run["id"])
        self.assertEqual(len(detail["regions"]), 2)
        self.assertTrue(all(region["source"] == "user" for region in detail["regions"]))


class ApplyTests(AnalysisTestBase):
    def test_apply_is_idempotent_and_explicit_set_is_new_plus_missing(self):
        candidates = [
            cand("c-1", bbox=(0.10, 0.10, 0.20, 0.20)),
            cand("c-2", bbox=(0.50, 0.50, 0.60, 0.60)),
        ]
        with self.fake_detection(candidates):
            run = self.post_run(
                {
                    "sheet_ids": [self.sheet["id"]],
                    "auto_apply": False,
                    "generate_boq": False,
                }
            )
            finished = self.advance(run["id"])
            self.assertEqual(finished["status"], "awaiting_review")
            self.assertEqual(self.sheet_entities(self.sheet["id"]), [])
            detail = self.get_run(run["id"])
            self.assertEqual(len(detail["changes"]), 2)
            self.assertTrue(all(c["status"] == "proposed" for c in detail["changes"]))

            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/apply",
                {"kinds": ["new", "missing"], "generate_boq": False},
            )
            self.assertEqual(response.status_code, 200, response.content)
            result = response.json()
            self.assertEqual(len(result["applied_change_ids"]), 2)
            self.assertEqual(result["skipped"], [])
            self.assertIn("summary", result)
            self.assertIn("bill_impact", result)
            self.assertIn("affected_item_ids", result)
            self.assertEqual(result["run"]["status"], "completed")
            entities = self.sheet_entities(self.sheet["id"])
            self.assertEqual(len(entities), 2)

            # Applying the same selection again creates nothing.
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/apply",
                {"change_ids": result["applied_change_ids"], "generate_boq": False},
            )
            self.assertEqual(response.status_code, 200, response.content)
            again = response.json()
            self.assertEqual(again["applied_change_ids"], [])
            self.assertEqual(len(again["skipped"]), 2)
            self.assertEqual(len(self.sheet_entities(self.sheet["id"])), 2)

            # Default apply again: no proposed new/missing changes left.
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/apply", {"generate_boq": False}
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["applied_change_ids"], [])
            self.assertEqual(len(self.sheet_entities(self.sheet["id"])), 2)

    def test_cross_run_apply_does_not_create_a_second_entity(self):
        candidates = [cand("c-1", bbox=(0.20, 0.20, 0.30, 0.30), tag="D01")]
        with self.fake_detection(candidates):
            run1 = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": False, "generate_boq": False}
            )
            self.advance(run1["id"])
            change = self.get_run(run1["id"])["changes"][0]
            # A second run auto-applies the same physical symbol first.
            run2 = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": True, "generate_boq": False}
            )
            finished2 = self.advance(run2["id"])
            self.assertEqual(finished2["status"], "completed")
            self.assertEqual(len(self.sheet_entities(self.sheet["id"])), 1)
            existing_id = self.sheet_entities(self.sheet["id"])[0]["id"]
            # Applying the first run's proposal must not duplicate it.
            response = self.json_post(
                f"/api/analysis/runs/{run1['id']}/apply",
                {"change_ids": [change["id"]], "generate_boq": False},
            )
            self.assertEqual(response.status_code, 200, response.content)
            result = response.json()
            self.assertEqual(result["applied_change_ids"], [change["id"]])
            entities = self.sheet_entities(self.sheet["id"])
            self.assertEqual(len(entities), 1)
            self.assertEqual(entities[0]["id"], existing_id)
            updated = self.get_run(run1["id"])["changes"][0]
            self.assertEqual(updated["kind"], "unchanged")
            self.assertEqual(updated["entity_id"], existing_id)

    def test_overlapping_candidates_in_one_run_count_once(self):
        candidates = [
            cand("c-a", bbox=(0.20, 0.20, 0.30, 0.30), score=0.9),
            cand("c-b", bbox=(0.205, 0.205, 0.305, 0.305), score=0.7),
        ]
        with self.fake_detection(candidates):
            run = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": True, "generate_boq": False}
            )
            finished = self.advance(run["id"])
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(finished["progress"]["sheets"][self.sheet["id"]]["candidates"], 1)
        self.assertEqual(len(self.sheet_entities(self.sheet["id"])), 1)

    def test_apply_on_running_run_conflicts(self):
        sheets = self.add_sheets(self.project["id"], pages=2)
        calls = []
        with self.fake_detection([cand("c-1", bbox=(0.1, 0.1, 0.2, 0.2))], calls=calls):
            run = self.post_run(
                {"sheet_ids": [sheets[0]["id"], sheets[1]["id"]], "generate_boq": False}
            )
            # Still queued: apply is refused.
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/apply", {"generate_boq": False}
            )
            self.assertEqual(response.status_code, 409, response.content)
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/dismiss", {"change_ids": []}
            )
            self.assertEqual(response.status_code, 409, response.content)
            # Process one sheet only: run stays running.
            progress = self.advance(run["id"], budget_s=0)
            self.assertEqual(progress["status"], "running")
            self.assertEqual(progress["progress"]["sheets_done"], 1)
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/apply", {"generate_boq": False}
            )
            self.assertEqual(response.status_code, 409, response.content)

    def test_unknown_change_ids_and_kinds_are_rejected(self):
        with self.fake_detection([cand("c-1")]):
            run = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": False, "generate_boq": False}
            )
            self.advance(run["id"])
            change_id = self.get_run(run["id"])["changes"][0]["id"]
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/apply",
                {"change_ids": [str(uuid.uuid4())], "generate_boq": False},
            )
            self.assertEqual(response.status_code, 400, response.content)
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/apply",
                {"kinds": ["nonsense"], "generate_boq": False},
            )
            self.assertEqual(response.status_code, 400, response.content)
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/apply",
                {"change_ids": ["not-a-uuid"], "generate_boq": False},
            )
            self.assertEqual(response.status_code, 400, response.content)
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/dismiss",
                {"change_ids": [str(uuid.uuid4())]},
            )
            self.assertEqual(response.status_code, 400, response.content)
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/dismiss", {"change_ids": []}
            )
            self.assertEqual(response.status_code, 400, response.content)
            self.assertEqual(self.sheet_entities(self.sheet["id"]), [])
            self.assertTrue(change_id)

    def test_dismiss_marks_dismissed_and_completes_run(self):
        with self.fake_detection([cand("c-1"), cand("c-2", bbox=(0.5, 0.5, 0.6, 0.6))]):
            run = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": False, "generate_boq": False}
            )
            self.advance(run["id"])
            changes = self.get_run(run["id"])["changes"]
            first = changes[0]["id"]
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/dismiss", {"change_ids": [first]}
            )
            self.assertEqual(response.status_code, 200, response.content)
            result = response.json()
            self.assertEqual(result["dismissed_change_ids"], [first])
            self.assertEqual(result["run"]["status"], "awaiting_review")
            # Dismissing an already dismissed change is skipped, not an error.
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/dismiss", {"change_ids": [first]}
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["dismissed_change_ids"], [])
            # Dismiss the remaining proposed change: nothing actionable left.
            second = changes[1]["id"]
            response = self.json_post(
                f"/api/analysis/runs/{run['id']}/dismiss", {"change_ids": [second]}
            )
            self.assertEqual(response.json()["run"]["status"], "completed")
            detail = self.get_run(run["id"], "?status=dismissed")
            self.assertEqual(len(detail["changes"]), 2)


class CancelTests(AnalysisTestBase):
    def test_cancel_after_some_sheets_keeps_progress_as_partial(self):
        sheets = self.add_sheets(self.project["id"], pages=2)
        candidates = [cand("c-1", bbox=(0.1, 0.1, 0.2, 0.2))]
        with self.fake_detection(candidates):
            run = self.post_run(
                {
                    "sheet_ids": [sheets[0]["id"], sheets[1]["id"]],
                    "auto_apply": True, "generate_boq": False,
                }
            )
            progress = self.advance(run["id"], budget_s=0)
            self.assertEqual(progress["status"], "running")
            self.assertEqual(progress["progress"]["sheets_done"], 1)
            self.assertEqual(len(self.sheet_entities(sheets[0]["id"])), 1)
            self.assertEqual(len(self.sheet_entities(sheets[1]["id"])), 0)
            response = self.client.post(f"/api/analysis/runs/{run['id']}/cancel")
            self.assertEqual(response.status_code, 200, response.content)
            cancelled = response.json()
        self.assertEqual(cancelled["status"], "partial")
        self.assertIsNotNone(cancelled["finished_at"])
        self.assertEqual(cancelled["progress"]["sheets_done"], 1)
        self.assertEqual(cancelled["progress"]["sheets"][sheets[1]["id"]]["status"], "cancelled")
        self.assertEqual(len(self.sheet_entities(sheets[0]["id"])), 1)
        self.assertEqual(len(self.sheet_entities(sheets[1]["id"])), 0)
        # A finished run cannot be advanced.
        self.advance(run["id"], expect=409)

    def test_cancel_before_any_sheet_is_cancelled(self):
        with self.fake_detection([cand("c-1")]):
            run = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "generate_boq": False}
            )
            response = self.client.post(f"/api/analysis/runs/{run['id']}/cancel")
            self.assertEqual(response.status_code, 200, response.content)
            cancelled = response.json()
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["progress"]["sheets_done"], 0)
        self.assertEqual(self.sheet_entities(self.sheet["id"]), [])

    def test_sheet_error_marks_sheet_and_fails_all_error_run(self):
        with self.fake_detection(RuntimeError("detector exploded")):
            run = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "generate_boq": False}
            )
            finished = self.advance(run["id"])
        self.assertEqual(finished["status"], "failed")
        self.assertIn("detector exploded", finished["error"])
        sheet_progress = finished["progress"]["sheets"][self.sheet["id"]]
        self.assertEqual(sheet_progress["status"], "error")
        self.assertIn("detector exploded", sheet_progress["error"])
        self.assertEqual(finished["progress"]["sheets_done"], 1)

    def test_mixed_sheet_errors_produce_partial_run(self):
        sheets = self.add_sheets(self.project["id"], pages=2)
        good = sheets[0]["id"]

        def candidates(sheet):
            if str(sheet.id) != good:
                raise RuntimeError("bad sheet")
            return [cand("c-1", bbox=(0.1, 0.1, 0.2, 0.2))]

        with self.fake_detection(candidates):
            run = self.post_run(
                {
                    "sheet_ids": [good, sheets[1]["id"]],
                    "auto_apply": True, "generate_boq": False,
                }
            )
            finished = self.advance_to_end(run["id"])
        self.assertEqual(finished["status"], "partial")
        self.assertEqual(finished["progress"]["sheets"][good]["status"], "done")
        self.assertEqual(finished["progress"]["sheets"][sheets[1]["id"]]["status"], "error")
        self.assertEqual(len(self.sheet_entities(good)), 1)


class RerunPreservationTests(AnalysisTestBase):
    def test_rerun_awaits_review_and_preserves_manual_verified_rejected_and_user_edits(self):
        first_candidates = [
            cand("c-a", bbox=(0.10, 0.10, 0.16, 0.16), tag="D01"),  # user reclassifies -> class_change
            cand("c-b", bbox=(0.20, 0.10, 0.26, 0.16), tag="D02"),  # verified -> kept_manual
            cand("c-c", bbox=(0.30, 0.10, 0.36, 0.16), tag="D03"),  # rejected -> suppressed_rejected
            cand("c-d", bbox=(0.40, 0.10, 0.46, 0.16), tag="D04"),  # user edits -> unchanged
            cand("c-e", category="window", bbox=(0.50, 0.10, 0.56, 0.16), tag="W01"),  # omitted -> missing
            cand("c-f", bbox=(0.60, 0.10, 0.66, 0.16), tag="D05"),  # class_change applied (window now)
        ]
        with self.fake_detection(first_candidates):
            run1 = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": True, "generate_boq": False}
            )
            finished1 = self.advance(run1["id"])
        self.assertEqual(finished1["status"], "completed")
        entities = {e["detection_key"]: e for e in self.sheet_entities(self.sheet["id"])}
        self.assertEqual(set(entities), {"c-a", "c-b", "c-c", "c-d", "c-e", "c-f"})
        e_a, e_b, e_c, e_d, e_e, e_f = (
            entities["c-a"],
            entities["c-b"],
            entities["c-c"],
            entities["c-d"],
            entities["c-e"],
            entities["c-f"],
        )

        # User state between runs.
        self.patch_entity(e_a["id"], {"entity_type_id": self.types["W01"]["id"]})  # reclassify
        self.patch_entity(e_b["id"], {"verification": "verified"})
        response = self.client.post(
            f"/api/entities/{e_c['id']}/reject",
            data='{"reason": "not a door"}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.patch_entity(
            e_d["id"],
            {
                "tag": "D99",
                "subtype": "sliding",
                "attributes": {"material": {"value": "Oak", "confirmed": True, "source": "user"}},
            },
        )
        # Manual occurrence at a new location; it matches a re-run candidate.
        manual = self.mark(self.sheet["id"], "D01", 0.80, 0.80)
        # User bill row linked to e_e so its evidence link can be checked after missing.
        item = self.create_section_and_item(code="9.1", description="Manual window", rate="1000.00")
        link = self.json_post(
            f"/api/items/{item['id']}/links", {"entity_ids": [e_e["id"]]}
        )
        self.assertEqual(link.status_code, 200, link.content)

        second_candidates = [
            cand("c-a2", bbox=(0.10, 0.10, 0.16, 0.16), tag="D01"),
            cand("c-b2", bbox=(0.20, 0.10, 0.26, 0.16), tag="D02"),
            cand("c-c2", bbox=(0.30, 0.10, 0.36, 0.16), tag="D03"),
            cand("c-d2", bbox=(0.40, 0.10, 0.46, 0.16), score=0.77, tag="D04", subtype="double_swing"),
            cand("c-f2", category="window", bbox=(0.60, 0.10, 0.66, 0.16), tag="D05"),
            cand("c-manual", bbox=(0.79, 0.79, 0.81, 0.81), tag="D06"),
            cand("c-new", bbox=(0.90, 0.50, 0.96, 0.56), tag="D07"),
        ]
        with self.fake_detection(second_candidates):
            run2 = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "generate_boq": False}
            )
            finished2 = self.advance(run2["id"])
        self.assertEqual(finished2["status"], "awaiting_review")
        detail = self.get_run(run2["id"])
        changes = detail["changes"]
        by_kind: dict[str, list[dict]] = {}
        for change in changes:
            by_kind.setdefault(change["kind"], []).append(change)
        self.assertEqual(len(by_kind.get("new", [])), 1)
        self.assertEqual(len(by_kind.get("unchanged", [])), 1)
        self.assertEqual(len(by_kind.get("kept_manual", [])), 2)
        self.assertEqual(len(by_kind.get("suppressed_rejected", [])), 1)
        self.assertEqual(len(by_kind.get("class_change", [])), 2)
        self.assertEqual(len(by_kind.get("missing", [])), 1)
        self.assertEqual(by_kind["new"][0]["candidate"]["candidate_id"], "c-new")
        self.assertEqual(by_kind["missing"][0]["entity_id"], e_e["id"])
        self.assertEqual(by_kind["unchanged"][0]["entity_id"], e_d["id"])
        self.assertEqual(by_kind["suppressed_rejected"][0]["entity_id"], e_c["id"])
        kept_ids = {change["entity_id"] for change in by_kind["kept_manual"]}
        self.assertEqual(kept_ids, {e_b["id"], manual["id"]})
        class_ids = {change["entity_id"] for change in by_kind["class_change"]}
        self.assertEqual(class_ids, {e_a["id"], e_f["id"]})
        # Nothing auto-applied on a re-run.
        self.assertEqual(len(self.sheet_entities(self.sheet["id"])), 7)

        # Apply the default recommended set (new + missing) without bill regeneration.
        response = self.json_post(
            f"/api/analysis/runs/{run2['id']}/apply", {"kinds": ["new", "missing"], "generate_boq": False}
        )
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(len(result["applied_change_ids"]), 2)
        self.assertEqual(result["run"]["status"], "awaiting_review")  # class_change remains

        entities_after = {str(e["id"]): e for e in self.sheet_entities(self.sheet["id"])}
        self.assertEqual(len(entities_after), 8)  # + c-new; rejected C not re-proposed
        new_entities = [e for e in entities_after.values() if e["detection_key"] == "c-new"]
        self.assertEqual(len(new_entities), 1)
        # Missing occurrence is rejected, never deleted, link kept as evidence.
        e_e_after = entities_after[e_e["id"]]
        self.assertEqual(e_e_after["verification"], "rejected")
        self.assertEqual(e_e_after["rejection_reason"], "Not found by re-analysis")
        self.assertEqual(e_e_after["boq_item_id"], item["id"])
        boq = self.boq(self.project["id"])
        row = next(r for s in boq["sections"] for r in s["items"] if r["id"] == item["id"])
        self.assertEqual(row["linked_count"], 0)
        # Verified, manual, rejected, reclassified and edited occurrences are intact.
        self.assertEqual(entities_after[e_b["id"]]["verification"], "verified")
        self.assertEqual(entities_after[e_c["id"]]["verification"], "rejected")
        self.assertEqual(entities_after[manual["id"]]["source"], "manual")
        self.assertEqual(entities_after[e_a["id"]]["type_code"], "W01")
        e_d_after = entities_after[e_d["id"]]
        self.assertEqual(e_d_after["tag"], "D99")
        self.assertEqual(e_d_after["subtype"], "sliding")
        self.assertEqual(e_d_after["attributes"]["material"]["value"], "Oak")
        self.assertEqual(e_d_after["evidence"]["candidate_id"], "c-d")  # unchanged not applied yet

        # Apply the unchanged change: only evidence + detection_key refresh.
        unchanged_change = by_kind["unchanged"][0]
        response = self.json_post(
            f"/api/analysis/runs/{run2['id']}/apply",
            {"change_ids": [unchanged_change["id"]], "generate_boq": False},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["applied_change_ids"], [unchanged_change["id"]])
        e_d_refreshed = {str(e["id"]): e for e in self.sheet_entities(self.sheet["id"])}[e_d["id"]]
        # Original detection evidence is immutable; re-analysis evidence is
        # recorded separately with its own version.
        self.assertEqual(e_d_refreshed["evidence"]["candidate_id"], "c-d")
        self.assertEqual(e_d_refreshed["evidence"]["raw_score"], e_d["evidence"]["raw_score"])
        self.assertEqual(e_d_refreshed["latest_evidence"]["candidate_id"], "c-d2")
        self.assertAlmostEqual(e_d_refreshed["latest_evidence"]["raw_score"], 0.77)
        self.assertEqual(e_d_refreshed["detection_key"], "c-d2")
        self.assertEqual(e_d_refreshed["tag"], "D99")
        self.assertEqual(e_d_refreshed["subtype"], "sliding")
        self.assertEqual(e_d_refreshed["attributes"]["material"]["value"], "Oak")
        self.assertEqual(e_d_refreshed["bbox"], e_d["bbox"])
        self.assertEqual(e_d_refreshed["type_code"], e_d["type_code"])
        self.assertEqual(e_d_refreshed["verification"], e_d["verification"])

        # class_change is refused for verified and user-reclassified occurrences.
        class_a = next(c for c in by_kind["class_change"] if c["entity_id"] == e_a["id"])
        class_f = next(c for c in by_kind["class_change"] if c["entity_id"] == e_f["id"])
        response = self.json_post(
            f"/api/analysis/runs/{run2['id']}/apply",
            {"change_ids": [class_a["id"]], "generate_boq": False},
        )
        self.assertEqual(response.status_code, 200, response.content)
        class_a_result = response.json()
        self.assertEqual(class_a_result["applied_change_ids"], [])
        self.assertEqual(len(class_a_result["skipped"]), 1)
        self.assertIn("reclassified", class_a_result["skipped"][0]["reason"].lower())
        # class_change is applied to an unverified, non-manual detected occurrence.
        response = self.json_post(
            f"/api/analysis/runs/{run2['id']}/apply",
            {"change_ids": [class_f["id"]], "generate_boq": False},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["applied_change_ids"], [class_f["id"]])
        e_f_after = {str(e["id"]): e for e in self.sheet_entities(self.sheet["id"])}[e_f["id"]]
        self.assertEqual(e_f_after["type_code"], "W01")
        self.assertEqual(e_f_after["category"], "window")
        # The user-reclassified occurrence is still a window.
        e_a_after = {str(e["id"]): e for e in self.sheet_entities(self.sheet["id"])}[e_a["id"]]
        self.assertEqual(e_a_after["type_code"], "W01")

    def test_verified_entity_matched_by_missing_is_never_rejected(self):
        with self.fake_detection([cand("c-1", bbox=(0.2, 0.2, 0.3, 0.3))]):
            run1 = self.post_run({"sheet_ids": [self.sheet["id"]], "auto_apply": True, "generate_boq": False})
            self.advance(run1["id"])
        entity = self.sheet_entities(self.sheet["id"])[0]
        self.patch_entity(entity["id"], {"verification": "verified"})
        with self.fake_detection([]):
            run2 = self.post_run({"sheet_ids": [self.sheet["id"]], "generate_boq": False})
            finished = self.advance(run2["id"])
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(self.get_run(run2["id"])["changes"], [])

    def test_manual_and_verified_occurrences_never_proposed_missing(self):
        with self.fake_detection([cand("c-1", bbox=(0.2, 0.2, 0.3, 0.3))]):
            run1 = self.post_run({"sheet_ids": [self.sheet["id"]], "auto_apply": True, "generate_boq": False})
            self.advance(run1["id"])
        entity = self.sheet_entities(self.sheet["id"])[0]
        self.patch_entity(entity["id"], {"verification": "verified"})
        manual = self.mark(self.sheet["id"], "D01", 0.6, 0.6)
        with self.fake_detection([]):
            run2 = self.post_run({"sheet_ids": [self.sheet["id"]], "generate_boq": False})
            finished = self.advance(run2["id"])
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(self.get_run(run2["id"])["changes"], [])
        self.assertTrue(manual["id"])


class BillGenerationTests(AnalysisTestBase):
    def test_bill_generated_on_first_run_and_preserves_user_description_and_rate(self):
        candidates = [
            cand("c-1", bbox=(0.10, 0.10, 0.20, 0.20), tag="D01", subtype="single_swing"),
            cand("c-2", bbox=(0.30, 0.10, 0.40, 0.20), tag="D01", subtype="single_swing"),
        ]
        with self.fake_detection(candidates):
            run1 = self.post_run({"sheet_ids": [self.sheet["id"]], "auto_apply": True, "generate_boq": True})
            finished = self.advance(run1["id"])
        self.assertEqual(finished["status"], "completed", finished)
        self.assertTrue(finished["summary"]["bill"]["generated"])
        boq = self.boq(self.project["id"])
        generated = [
            row
            for section in boq["sections"]
            for row in section["items"]
            if row["origin"] == "generated"
        ]
        self.assertEqual(len(generated), 1)
        row = generated[0]
        self.assertEqual(row["linked_count"], 2)
        self.assertEqual(row["unit"], "No.")
        self.assertIsNone(row["rate"])
        self.assertEqual(row["description_source"], "generated")
        self.assertIn("D01", row["description"])
        entities = self.sheet_entities(self.sheet["id"])
        self.assertTrue(all(e["boq_assignment"] == "auto" for e in entities))
        self.assertTrue(all(e["boq_item_id"] == row["id"] for e in entities))

        # User edits the description and rate.
        response = self.json_patch(
            f"/api/items/{row['id']}", {"description": "My bespoke door row", "rate": "125000.50"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        edited = response.json()
        self.assertEqual(edited["description_source"], "user")

        # Re-run: unchanged existing two + one new door D02.
        second_candidates = candidates + [
            cand("c-3", bbox=(0.60, 0.10, 0.70, 0.20), tag="D02", subtype="single_swing")
        ]
        with self.fake_detection(second_candidates):
            run2 = self.post_run({"sheet_ids": [self.sheet["id"]]})
            finished2 = self.advance(run2["id"])
        self.assertEqual(finished2["status"], "awaiting_review")
        response = self.json_post(
            f"/api/analysis/runs/{run2['id']}/apply", {"kinds": ["new", "missing"], "generate_boq": True}
        )
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertTrue(result["bill_impact"]["generated"])
        self.assertTrue(result["affected_item_ids"])

        boq2 = self.boq(self.project["id"])
        rows = {
            r["id"]: r for section in boq2["sections"] for r in section["items"]
        }
        kept = rows[row["id"]]
        self.assertEqual(kept["description"], "My bespoke door row")
        self.assertEqual(kept["description_source"], "user")
        self.assertEqual(kept["rate"], "125000.50")
        self.assertEqual(kept["linked_count"], 2)
        d02_rows = [
            r for r in rows.values() if r["origin"] == "generated" and "D02" in r["description"]
        ]
        self.assertEqual(len(d02_rows), 1)
        self.assertEqual(d02_rows[0]["linked_count"], 1)
        self.assertIsNone(d02_rows[0]["rate"])


class FailurePathTests(AnalysisTestBase):
    def test_config_validation_errors(self):
        other = self.create_project("Other project")
        other_drawing = self.upload_blank(other["id"], pages=1)
        other_sheet = other_drawing["sheets"][0]
        sheet_id = self.sheet["id"]

        cases = [
            ({}, "missing sheet_ids"),
            ({"sheet_ids": []}, "empty sheet_ids"),
            ({"sheet_ids": [str(uuid.uuid4())]}, "unknown sheet"),
            ({"sheet_ids": [other_sheet["id"]]}, "sheet from another project"),
            ({"sheet_ids": [sheet_id], "categories": []}, "empty categories"),
            ({"sheet_ids": [sheet_id], "categories": ["opening"]}, "opening not selectable"),
            ({"sheet_ids": [sheet_id], "categories": "door"}, "categories not a list"),
            ({"sheet_ids": [sheet_id], "detectors": []}, "empty detectors"),
            ({"sheet_ids": [sheet_id], "detectors": ["Z"]}, "unknown detector"),
            ({"sheet_ids": [sheet_id], "detectors": ["F"]}, "F without ai"),
            ({"sheet_ids": [sheet_id], "min_score": 1.5}, "min_score too high"),
            ({"sheet_ids": [sheet_id], "min_score": "high"}, "min_score not a number"),
            ({"sheet_ids": [sheet_id], "min_score": True}, "min_score bool"),
            ({"sheet_ids": [sheet_id], "auto_apply": "yes"}, "auto_apply not bool"),
            ({"sheet_ids": [sheet_id], "generate_boq": 1}, "generate_boq not bool"),
            ({"sheet_ids": [sheet_id], "regions": {sheet_id: [[0.1, 0.1, 0.4]]}}, "bbox length"),
            ({"sheet_ids": [sheet_id], "regions": {sheet_id: [[0.1, 0.1, 1.4, 0.4]]}}, "bbox out of range"),
            ({"sheet_ids": [sheet_id], "regions": {sheet_id: [[0.5, 0.1, 0.4, 0.4]]}}, "bbox inverted"),
            ({"sheet_ids": [sheet_id], "regions": {sheet_id: [[0.1, 0.1, "x", 0.4]]}}, "bbox not number"),
            ({"sheet_ids": [sheet_id], "regions": {other_sheet["id"]: [[0.1, 0.1, 0.4, 0.4]]}}, "region for unselected sheet"),
            ({"sheet_ids": [sheet_id], "regions": {sheet_id: "nope"}}, "regions not list"),
            ({"sheet_ids": [sheet_id], "regions": []}, "regions not object"),
        ]
        for payload, label in cases:
            with self.subTest(label=label):
                response = self.json_post(
                    f"/api/projects/{self.project['id']}/analysis/runs", payload
                )
                self.assertEqual(response.status_code, 400, f"{label}: {response.content}")

    def test_unknown_run_and_region_and_bad_filters(self):
        missing = uuid.uuid4()
        response = self.client.get(f"/api/analysis/runs/{missing}")
        self.assertEqual(response.status_code, 404)
        response = self.client.post(f"/api/analysis/runs/{missing}/advance")
        self.assertEqual(response.status_code, 404)
        response = self.client.post(f"/api/analysis/runs/{missing}/cancel")
        self.assertEqual(response.status_code, 404)
        response = self.json_post(
            f"/api/analysis/runs/{missing}/apply", {"generate_boq": False}
        )
        self.assertEqual(response.status_code, 404)
        response = self.json_post(
            f"/api/analysis/runs/{missing}/dismiss", {"change_ids": [str(uuid.uuid4())]}
        )
        self.assertEqual(response.status_code, 404)
        response = self.json_post(
            f"/api/analysis/regions/{missing}", {"status": "reviewed"}
        )
        self.assertEqual(response.status_code, 404)

        with self.fake_detection([cand("c-1")]):
            run = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "auto_apply": False, "generate_boq": False}
            )
            self.advance(run["id"])
        for query in ("?kind=nope", "?status=nope", "?sheet_id=not-a-uuid"):
            response = self.client.get(f"/api/analysis/runs/{run['id']}{query}")
            self.assertEqual(response.status_code, 400, query)
        response = self.client.get(
            f"/api/analysis/runs/{run['id']}?kind=new&status=proposed&sheet_id={self.sheet['id']}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["changes"]), 1)
        response = self.client.get(
            f"/api/analysis/runs/{run['id']}?kind=missing&status=proposed"
        )
        self.assertEqual(response.json()["changes"], [])

        # Runs list.
        response = self.client.get(f"/api/projects/{self.project['id']}/analysis/runs")
        self.assertEqual(response.status_code, 200)
        runs = response.json()["runs"]
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["id"], run["id"])
        self.assertNotIn("changes", runs[0])
        self.assertEqual(runs[0]["previous_run_id"], None)

    def test_region_update_validation_and_review(self):
        with self.fake_detection([cand("c-1")]):
            run = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "generate_boq": False}
            )
            self.advance(run["id"])
        region = self.get_run(run["id"])["regions"][0]
        response = self.json_post(
            f"/api/analysis/regions/{region['id']}", {"status": "bogus"}
        )
        self.assertEqual(response.status_code, 400)
        response = self.json_post(
            f"/api/analysis/regions/{region['id']}", {"status": "reviewed", "note": "x" * 301}
        )
        self.assertEqual(response.status_code, 400)
        response = self.json_post(
            f"/api/analysis/regions/{region['id']}",
            {"status": "reviewed", "note": "Checked the whole plan"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        updated = response.json()
        self.assertEqual(updated["status"], "reviewed")
        self.assertEqual(updated["note"], "Checked the whole plan")
        self.assertIsNotNone(updated["reviewed_at"])
        self.assertEqual(updated["affected_item_ids"], [])
        response = self.json_post(
            f"/api/analysis/regions/{region['id']}", {"status": "unreviewed"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["reviewed_at"])
        self.assertEqual(response.json()["note"], "Checked the whole plan")

    def test_run_history_links_previous_run(self):
        with self.fake_detection([cand("c-1")]):
            run1 = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "generate_boq": False}
            )
            self.advance(run1["id"])
            run2 = self.post_run(
                {"sheet_ids": [self.sheet["id"]], "generate_boq": False}
            )
        self.assertEqual(run2["previous_run_id"], run1["id"])
        response = self.client.get(f"/api/projects/{self.project['id']}/analysis/runs")
        runs = response.json()["runs"]
        self.assertEqual([r["id"] for r in runs], [run2["id"], run1["id"]])
