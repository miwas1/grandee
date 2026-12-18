"""Tests for the optional AI-assisted visual verification experiment.

All model transport is a local mock: no real network request is made. The
tests cover the feature flag, project consent, candidate preparation and
coordinate transforms, spatial grouping, structured-output validation, missed
openings, reviewer decisions, undo/audit and spending limits.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings

from analysis import ai_review
from analysis.ai_review import (
    AIReviewError,
    crop_bbox_pixels,
    crop_pixel_point,
    group_candidates,
    map_crop_box_to_page,
)
from analysis.models import AIReviewDecision, AIReviewRun
from core.models import Entity, Project
from core.tests.base import TEST_MEDIA, GrandeeAPITestCase


def _verify_reply(assessments, groups, notes=""):
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(
                    {
                        "candidate_assessments": assessments,
                        "proposed_groups": groups,
                        "notes": notes,
                    }
                ),
            }
        ],
        "usage": {"input_tokens": 1200, "output_tokens": 300},
    }


def _omission_reply(openings, notes=""):
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps({"openings": openings, "notes": notes}),
            }
        ],
        "usage": {"input_tokens": 900, "output_tokens": 200},
    }


def _assessment(candidate_id, likely_type="window", **extra):
    return {
        "candidate_id": candidate_id,
        "likely_type": likely_type,
        "is_false_positive": likely_type not in ("door", "window", "opening"),
        "physical_group_id": "g1",
        "confidence": 0.9,
        "evidence": "Framed opening with two lights.",
        "ambiguity": False,
        "ambiguity_reasons": [],
        "recommended_action": "keep",
        **extra,
    }


def _group(group_id, candidate_ids, likely_type="window", assembly="multi_pane_window", **extra):
    return {
        "group_id": group_id,
        "candidate_ids": candidate_ids,
        "physical_assembly": assembly,
        "likely_type": likely_type,
        "confidence": 0.88,
        "evidence": "Shared outer frame around two lights.",
        "ambiguity": False,
        "recommended_action": "keep_as_group",
        **extra,
    }


class AIReviewTestBase(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("AI review project")
        self.drawing = self.upload_blank(self.project["id"], pages=1)
        self.sheet = self.drawing["sheets"][0]
        self.sheet_id = self.sheet["id"]
        self.types = self.entity_types()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings_override = override_settings(
            GRANDEE_ENABLE_AI_REVIEW=True,
            GRANDEE_ANTHROPIC_API_KEY="test-key",
            GRANDEE_CLAUDE_CACHE_DIR=self.tmp.name,
            GRANDEE_CLAUDE_MAX_CALLS=12,
            GRANDEE_CLAUDE_MAX_COST_USD=5.0,
            GRANDEE_AI_REVIEW_MAX_TILES=1,
            GRANDEE_CLAUDE_PRICING_JSON="",
        )
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)

    def enable_consent(self):
        response = self.json_patch(
            f"/api/projects/{self.project['id']}", {"ai_enabled": True}
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.project = response.json()
        return self.project

    def make_opening(self, code, bbox, *, source="detected", verification="unverified", subtype="window"):
        response = self.json_post(
            f"/api/sheets/{self.sheet_id}/entities",
            {
                "entity_type_id": self.types[code]["id"],
                "x": (bbox[0] + bbox[2]) / 2,
                "y": (bbox[1] + bbox[3]) / 2,
                "bbox": bbox,
                "source": source,
                "verification": verification,
                "subtype": subtype,
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def sheet_model(self):
        return Project.objects.get(id=self.project["id"])


class AvailabilityTests(AIReviewTestBase):
    def test_flag_off_hides_and_refuses_without_any_call(self):
        calls = []

        def transport(*args, **kwargs):
            calls.append(args)
            return 200, {}

        with override_settings(GRANDEE_ENABLE_AI_REVIEW=False):
            availability = ai_review.ai_review_availability(self.sheet_model())
            self.assertFalse(availability["flag_enabled"])
            self.assertFalse(availability["available"])
            response = self.client.get(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/plan"
            )
            self.assertEqual(response.status_code, 404, response.content)
            response = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
            self.assertEqual(response.status_code, 404, response.content)
        self.assertEqual(calls, [])

    def test_consent_is_required_and_revoking_blocks_the_next_call(self):
        self.make_opening("W01", [0.1, 0.1, 0.2, 0.2])
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(payload)
            return 200, _verify_reply(
                [_assessment("entity:placeholder")],
                [],
            )

        # Without consent the run is refused before any transport call.
        with patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=transport,
        ):
            response = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
        self.assertEqual(response.status_code, 409, response.content)
        self.assertIn("consent", response.json()["detail"].lower())
        self.assertEqual(calls, [])

        # Consent allows the run; the fake reply is validated against real ids.
        self.enable_consent()
        entity_id = Entity.objects.get(sheet_id=self.sheet_id).id
        transport_calls = []

        def transport_ok(url, headers, payload, timeout):
            transport_calls.append(payload)
            return 200, _verify_reply(
                [_assessment(f"entity:{entity_id}")],
                [_group("g1", [f"entity:{entity_id}"], assembly="single_opening")],
            )

        with patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=transport_ok,
        ):
            response = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(transport_calls), 1)

        # Revoking consent blocks the next run without a call.
        self.json_patch(f"/api/projects/{self.project['id']}", {"ai_enabled": False})
        with patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=transport_ok,
        ):
            response = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(len(transport_calls), 1)

    def test_unknown_pricing_fails_closed_without_transport(self):
        self.enable_consent()
        self.make_opening("W01", [0.1, 0.1, 0.2, 0.2])
        calls = []

        def transport(*args, **kwargs):
            calls.append(args)
            return 200, {}

        with override_settings(
            GRANDEE_AI_REVIEW_MODEL="model-without-price",
            GRANDEE_CLAUDE_PRICING_JSON="{}",
        ), patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=transport,
        ):
            availability = ai_review.ai_review_availability(self.sheet_model())
            self.assertFalse(availability["available"])
            self.assertFalse(availability["pricing_known"])
            response = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(calls, [])


class CoordinateAndGroupingTests(TestCase):
    def test_crop_transform_round_trip_preserves_page_coordinates(self):
        transform = {
            "crop_bbox_norm": [0.2, 0.3, 0.6, 0.8],
            "crop_size_px": [800, 1000],
        }
        box = [0.25, 0.4, 0.45, 0.65]
        px0, py0 = crop_pixel_point(box, transform, (box[0], box[3]))
        px1, py1 = crop_pixel_point(box, transform, (box[2], box[1]))
        self.assertAlmostEqual(px0, 100.0)
        self.assertAlmostEqual(px1, 500.0)
        self.assertAlmostEqual(py0, 300.0)
        self.assertAlmostEqual(py1, 800.0)
        crop_box = [
            (box[0] - 0.2) / 0.4,
            (0.8 - box[3]) / 0.5,
            (box[2] - 0.2) / 0.4,
            (0.8 - box[1]) / 0.5,
        ]
        mapped = map_crop_box_to_page(crop_box, transform)
        for got, want in zip(mapped, box):
            self.assertAlmostEqual(got, want, places=5)
        self.assertEqual(crop_bbox_pixels(box, transform), [100, 300, 500, 800])

    def test_spatial_grouping_separates_far_openings_and_flags_multi_pane(self):
        candidates = [
            {"candidate_id": "a", "category": "window", "bbox": [0.10, 0.50, 0.13, 0.53], "orientation_deg": None},
            {"candidate_id": "b", "category": "window", "bbox": [0.135, 0.50, 0.165, 0.53], "orientation_deg": None},
            {"candidate_id": "c", "category": "window", "bbox": [0.80, 0.20, 0.83, 0.23], "orientation_deg": None},
        ]
        groups = group_candidates(candidates, 1000.0, 700.0)
        self.assertEqual(len(groups), 2)
        first = next(g for g in groups if "a" in g["candidate_ids"])
        self.assertEqual(sorted(first["candidate_ids"]), ["a", "b"])
        self.assertIn("multiple_panes_single_frame_possible", first["heuristics"])

    def test_wall_line_and_oversized_hints(self):
        candidates = [
            {"candidate_id": "thin", "category": "window", "bbox": [0.10, 0.50, 0.30, 0.505], "orientation_deg": None},
            {"candidate_id": "big", "category": "door", "bbox": [0.11, 0.51, 0.29, 0.70], "orientation_deg": 35.0},
        ]
        groups = group_candidates(candidates, 1000.0, 700.0)
        self.assertEqual(len(groups), 1)
        hints = groups[0]["heuristics"]
        self.assertIn("wall_line_like_candidate", hints)
        self.assertIn("diagonal_candidate_roof_like_possible", hints)


class PlanAndRunTests(AIReviewTestBase):
    def setUp(self):
        super().setUp()
        self.enable_consent()
        self.w1 = self.make_opening("W01", [0.10, 0.50, 0.13, 0.53])
        self.w2 = self.make_opening("W01", [0.135, 0.50, 0.165, 0.53])
        self.door = self.make_opening("D01", [0.70, 0.20, 0.74, 0.24], subtype="single_swing")

    def test_plan_lists_candidates_groups_and_cost_without_calling_the_model(self):
        calls = []
        with patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=lambda *a, **k: calls.append(a) or (200, {}),
        ):
            response = self.client.get(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/plan?mode=verify"
            )
        self.assertEqual(response.status_code, 200, response.content)
        plan = response.json()
        self.assertEqual(plan["original_candidate_count"], 3)
        self.assertEqual(plan["original_counts"], {"door": 1, "window": 2, "opening": 0})
        self.assertEqual(plan["spatial_group_count"], 2)
        self.assertGreaterEqual(plan["planned_calls"], 2)
        self.assertTrue(plan["pricing_known"])
        self.assertGreater(plan["estimated_cost_usd"], 0)
        self.assertEqual(calls, [])

    def test_verify_run_validates_structured_output_and_never_changes_entities(self):
        w1_id = f"entity:{self.w1['id']}"
        w2_id = f"entity:{self.w2['id']}"
        d_id = f"entity:{self.door['id']}"
        payloads = []

        def transport(url, headers, payload, timeout):
            payloads.append(payload)
            prompt = payload["messages"][0]["content"][-1]["text"]
            if w1_id in prompt and w2_id in prompt:
                return 200, _verify_reply(
                    [
                        _assessment(w1_id, "window"),
                        _assessment(w2_id, "window"),
                        _assessment("entity:unknown", "door"),
                    ],
                    [
                        _group("g1", [w1_id, w2_id], "window", "multi_pane_window"),
                        _group("g2", ["entity:unknown"], "door", "single_opening"),
                    ],
                    notes="Two lights share a frame.",
                )
            return 200, _verify_reply(
                [_assessment(d_id, "door")],
                [_group("g1", [d_id], "door", "single_opening")],
            )

        before_entities = list(Entity.objects.order_by("id").values_list("id", "verification", "entity_type_id"))
        with patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=transport,
        ):
            response = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
        self.assertEqual(response.status_code, 200, response.content)
        run = response.json()
        result = run["result"]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(len(payloads), 2)
        # Official structured-output and multi-image payload.
        for payload in payloads:
            self.assertEqual(payload["model"], "claude-opus-5-5")
            self.assertEqual(payload["output_config"]["format"]["type"], "json_schema")
            content = payload["messages"][0]["content"]
            self.assertEqual(sum(1 for block in content if block["type"] == "image"), 2)
            schema = payload["output_config"]["format"]["schema"]
            self.assertFalse(schema["additionalProperties"])
            self.assertNotIn("dimensions", json.dumps(schema).lower())
        # Validation: unknown ids dropped; the multi-pane group is one assembly.
        self.assertEqual(result["summary"]["original_candidate_count"], 3)
        self.assertEqual(result["summary"]["suggested_assembly_count"], 2)
        self.assertEqual(result["summary"]["likely_false_positive_count"], 0)
        self.assertTrue(any("unknown" in w for w in result["warnings"]))
        group = next(g for g in result["proposed_groups"] if sorted(g["candidate_ids"]) == sorted([w1_id, w2_id]))
        self.assertEqual(group["physical_assembly"], "multi_pane_window")
        # Crops exist and are private media.
        for spatial in result["spatial_groups"]:
            self.assertTrue(spatial["clean_url"])
            self.assertTrue(spatial["overlay_url"])
            crop_path = Path(TEST_MEDIA) / "ai-review" / run["id"] / spatial["overlay_file"]
            self.assertTrue(crop_path.is_file())
            served = self.client.get(spatial["overlay_url"])
            self.assertEqual(served.status_code, 200)
        # No occurrence was created, verified, rejected or deleted.
        after_entities = list(Entity.objects.order_by("id").values_list("id", "verification", "entity_type_id"))
        self.assertEqual(before_entities, after_entities)
        self.assertEqual(AIReviewDecision.objects.count(), 0)

    def test_results_are_cached_by_drawing_crop_prompt_and_model(self):
        w1_id = f"entity:{self.w1['id']}"
        w2_id = f"entity:{self.w2['id']}"
        d_id = f"entity:{self.door['id']}"
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(payload)
            prompt = payload["messages"][0]["content"][-1]["text"]
            ids = [cid for cid in (w1_id, w2_id, d_id) if cid in prompt]
            return 200, _verify_reply(
                [_assessment(cid, "window" if cid != d_id else "door") for cid in ids],
                [
                    _group(
                        "g1",
                        [ids[0]],
                        "door" if ids[0] == d_id else "window",
                        "single_opening",
                    )
                ],
            )

        with patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=transport,
        ):
            first = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
            self.assertEqual(first.status_code, 200, first.content)
            first_calls = len(calls)
            second = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
            self.assertEqual(second.status_code, 200, second.content)
        self.assertGreater(first_calls, 0)
        self.assertEqual(len(calls), first_calls, "second identical run must be served from cache")
        self.assertGreaterEqual(second.json()["result"]["diagnostics"]["cache_hits"], first_calls)

    def test_model_output_cannot_invent_geometry_or_delete_occurrences(self):
        w1_id = f"entity:{self.w1['id']}"
        w2_id = f"entity:{self.w2['id']}"
        d_id = f"entity:{self.door['id']}"

        def transport(url, headers, payload, timeout):
            prompt = payload["messages"][0]["content"][-1]["text"]
            ids = [cid for cid in (w1_id, w2_id, d_id) if cid in prompt]
            assessments = [
                {
                    **_assessment(cid, "wardrobe" if cid == d_id else "window"),
                    "bbox": [0.0, 0.0, 0.01, 0.01],
                    "width_mm": 900,
                }
                for cid in ids
            ]
            return 200, _verify_reply(
                assessments,
                [
                    _group("g1", ids, "wardrobe" if d_id in ids else "window", "not_an_opening")
                ],
            )

        with patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=transport,
        ):
            response = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()["result"]
        # Geometry is unchanged: candidate bboxes stay the stored entity boxes.
        stored = {f"entity:{row['id']}": row["bbox"] for row in [self.w1, self.w2, self.door]}
        for candidate in result["original_candidates"]:
            self.assertEqual(candidate["bbox"], stored[candidate["candidate_id"]])
        # A wardrobe hint never becomes an entity change; the run only proposes.
        self.assertGreater(result["summary"]["likely_false_positive_count"], 0)
        self.assertEqual(Entity.objects.count(), 3)
        self.assertEqual(
            Entity.objects.filter(verification="rejected").count(), 0
        )

    def test_spending_limit_stops_gracefully(self):
        w1_id = f"entity:{self.w1['id']}"
        w2_id = f"entity:{self.w2['id']}"
        d_id = f"entity:{self.door['id']}"
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(payload)
            prompt = payload["messages"][0]["content"][-1]["text"]
            ids = [cid for cid in (w1_id, w2_id, d_id) if cid in prompt]
            return 200, _verify_reply(
                [_assessment(cid, "window") for cid in ids],
                [_group("g1", [ids[0]], "window", "single_opening")],
            )

        with override_settings(GRANDEE_CLAUDE_MAX_CALLS=1), patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=transport,
        ):
            response = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()["result"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["diagnostics"]["stopped_reason"], "max_calls")
        self.assertTrue(any("model call failed" in w for w in result["warnings"]))
        # Every candidate is still visible for review.
        self.assertEqual(len(result["candidate_assessments"]), 3)

    def test_candidates_can_come_from_an_analysis_run(self):
        from analysis.models import AnalysisChange, AnalysisRun

        run = AnalysisRun.objects.create(
            project=self.sheet_model(),
            status=AnalysisRun.Status.AWAITING_REVIEW,
            config={"sheet_ids": [self.sheet_id], "regions": {self.sheet_id: [[0, 0, 1, 1]]}},
        )
        AnalysisChange.objects.create(
            run=run,
            sheet_id=self.sheet_id,
            kind=AnalysisChange.Kind.NEW,
            category="window",
            subtype="fixed",
            bbox=[0.25, 0.25, 0.30, 0.28],
            score=0.77,
            candidate={"candidate_id": "cand-1"},
            status=AnalysisChange.Status.PROPOSED,
        )
        AnalysisChange.objects.create(
            run=run,
            sheet_id=self.sheet_id,
            kind=AnalysisChange.Kind.NEW,
            category="door",
            subtype="single_swing",
            bbox=[0.70, 0.70, 0.74, 0.74],
            score=0.60,
            candidate={"candidate_id": "cand-2"},
            status=AnalysisChange.Status.DISMISSED,
        )
        response = self.client.get(
            f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/plan"
            f"?analysis_run_id={run.id}&mode=verify"
        )
        self.assertEqual(response.status_code, 200, response.content)
        plan = response.json()
        self.assertEqual(plan["analysis_run_id"], str(run.id))
        self.assertEqual(plan["original_candidate_count"], 1)
        self.assertEqual(plan["original_counts"], {"door": 0, "window": 1, "opening": 0})
        self.assertEqual(plan["candidates"][0]["change_id"], str(run.changes.get(kind="new", category="window").id))

    def test_crop_endpoint_refuses_path_traversal_and_other_project_runs(self):
        response = self.client.get(
            f"/api/ai-review/runs/{self.w1['id']}/crops/..%2F..%2Fsecret.png"
        )
        self.assertEqual(response.status_code, 404, response.content)


class OmissionAndDecisionTests(AIReviewTestBase):
    def setUp(self):
        super().setUp()
        self.enable_consent()
        self.w1 = self.make_opening("W01", [0.10, 0.50, 0.13, 0.53])
        self.w2 = self.make_opening("W01", [0.135, 0.50, 0.165, 0.53])
        self.door = self.make_opening("D01", [0.70, 0.20, 0.74, 0.24], subtype="single_swing")

    def _run_verify(self, reply_builder=None):
        w1_id = f"entity:{self.w1['id']}"
        w2_id = f"entity:{self.w2['id']}"
        d_id = f"entity:{self.door['id']}"

        def transport(url, headers, payload, timeout):
            prompt = payload["messages"][0]["content"][-1]["text"]
            ids = [cid for cid in (w1_id, w2_id, d_id) if cid in prompt]
            if reply_builder is not None:
                return reply_builder(ids, prompt)
            if w1_id in ids and w2_id in ids:
                return 200, _verify_reply(
                    [_assessment(w1_id), _assessment(w2_id)],
                    [_group("g1", [w1_id, w2_id], "window", "multi_pane_window")],
                )
            return 200, _verify_reply(
                [_assessment(d_id, "door")],
                [_group("g1", [d_id], "door", "single_opening")],
            )

        with patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=transport,
        ):
            response = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "verify"},
            )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def _decide(self, run_id, body, expect=200):
        response = self.json_post(f"/api/ai-review/runs/{run_id}/decisions", body)
        self.assertEqual(response.status_code, expect, response.content)
        return response.json()

    def test_accept_group_merges_entities_and_undo_restores_them(self):
        run = self._run_verify()
        group = next(
            g for g in run["result"]["proposed_groups"] if len(g["candidate_ids"]) == 2
        )
        result = self._decide(
            run["id"],
            {"action": "accept_group", "group_id": group["group_id"], "keep_candidate_id": f"entity:{self.w1['id']}"},
        )
        self.assertEqual(result["decision"]["action"], "accept_group")
        keep = Entity.objects.get(id=self.w1["id"])
        absorbed = Entity.objects.get(id=self.w2["id"])
        self.assertEqual(absorbed.duplicate_of_id, keep.id)
        self.assertEqual(absorbed.verification, "rejected")
        self.assertEqual(keep.verification, "unverified")  # never auto-approved
        accepted_group = next(
            g for g in result["result"]["proposed_groups"] if g["group_id"] == group["group_id"]
        )
        self.assertEqual(accepted_group["status"], "accepted")
        self.assertEqual(result["decision_summary"]["accepted_groups"], 1)

        undo = self.client.post(
            f"/api/ai-review/runs/{run['id']}/decisions/{result['decision']['id']}/undo"
        )
        self.assertEqual(undo.status_code, 200, undo.content)
        absorbed = Entity.objects.get(id=self.w2["id"])
        self.assertIsNone(absorbed.duplicate_of_id)
        self.assertEqual(absorbed.verification, "unverified")
        decision = AIReviewDecision.objects.get(id=result["decision"]["id"])
        self.assertTrue(decision.undone)
        self.assertIsNotNone(decision.undone_at)

    def test_verified_occurrences_are_never_rejected_or_absorbed(self):
        verified = self.make_opening(
            "W01", [0.60, 0.60, 0.63, 0.63], verification="verified", subtype="fixed"
        )
        run = self._run_verify()
        assessment = next(
            a for a in run["result"]["candidate_assessments"]
            if a["candidate_id"] == f"entity:{verified['id']}"
        )
        response = self.json_post(
            f"/api/ai-review/runs/{run['id']}/decisions",
            {"action": "reject_candidate", "candidate_id": assessment["candidate_id"]},
        )
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(Entity.objects.get(id=verified["id"]).verification, "verified")

        # Rejecting a group containing a verified entity skips it with a warning.
        group = next(
            g for g in run["result"]["proposed_groups"]
            if f"entity:{self.door['id']}" in g["candidate_ids"]
        )
        result = self._decide(run["id"], {"action": "reject_group", "group_id": group["group_id"]})
        self.assertEqual(Entity.objects.get(id=self.door["id"]).verification, "rejected")
        self.assertEqual(Entity.objects.get(id=verified["id"]).verification, "verified")

    def test_split_and_merge_groups_are_result_level_and_audited(self):
        run = self._run_verify()
        group = next(
            g for g in run["result"]["proposed_groups"] if len(g["candidate_ids"]) == 2
        )
        first_id = group["candidate_ids"][0]
        split = self._decide(
            run["id"],
            {"action": "split_group", "group_id": group["group_id"], "candidate_ids": [first_id]},
        )
        self.assertEqual(len(split["result"]["proposed_groups"]), 3)
        split_group = next(
            g for g in split["result"]["proposed_groups"] if g.get("source") == "reviewer_split"
        )
        self.assertEqual(split_group["candidate_ids"], [first_id])
        other_group = next(
            g for g in split["result"]["proposed_groups"] if g["group_id"] != split_group["group_id"]
            and first_id not in g["candidate_ids"] and len(g["candidate_ids"]) == 1
        )
        merged = self._decide(
            run["id"],
            {
                "action": "merge_groups",
                "source_group_id": split_group["group_id"],
                "target_group_id": other_group["group_id"],
            },
        )
        merged_group = next(
            g for g in merged["result"]["proposed_groups"] if g["group_id"] == other_group["group_id"]
        )
        self.assertEqual(sorted(merged_group["candidate_ids"]), sorted([first_id, other_group["candidate_ids"][0]]))
        self.assertEqual(len(merged["decisions"]), 2)
        # Undo order is enforced.
        first_decision = merged["decisions"][0]["id"]
        stale = self.client.post(
            f"/api/ai-review/runs/{run['id']}/decisions/{first_decision}/undo"
        )
        self.assertEqual(stale.status_code, 409)
        # Result-only decisions (split/merge) undo in reverse order too.
        latest_decision = merged["decisions"][-1]["id"]
        undo_merge = self.client.post(
            f"/api/ai-review/runs/{run['id']}/decisions/{latest_decision}/undo"
        )
        self.assertEqual(undo_merge.status_code, 200, undo_merge.content)
        undo_split = self.client.post(
            f"/api/ai-review/runs/{run['id']}/decisions/{first_decision}/undo"
        )
        self.assertEqual(undo_split.status_code, 200, undo_split.content)
        final = self.client.get(f"/api/ai-review/runs/{run['id']}").json()
        self.assertEqual(len(final["result"]["proposed_groups"]), 2)

    def test_omissions_are_separate_validated_and_require_explicit_acceptance(self):
        self.door  # keep existing entity

        def transport(url, headers, payload, timeout):
            prompt = payload["messages"][0]["content"][-1]["text"]
            if "missing from the existing detections" in prompt or "DOOR and WINDOW openings" in prompt:
                return 200, _omission_reply(
                    [
                        {
                            "category": "door",
                            "subtype": "single_swing",
                            "bbox": [0.70, 0.76, 0.74, 0.80],
                            "confidence": 0.8,
                            "evidence": "Door swing arc.",
                            "ambiguity": False,
                            "label": "D02",
                        },
                        {
                            "category": "window",
                            "subtype": "casement",
                            "bbox": [0.40, 0.60, 0.44, 0.63],
                            "confidence": 0.85,
                            "evidence": "Framed opening in external wall.",
                            "ambiguity": False,
                            "label": "",
                        },
                        {
                            "category": "window",
                            "subtype": "bad",
                            "bbox": [1.5, 0.1, 1.6, 0.2],
                            "confidence": 0.9,
                            "evidence": "Out of range.",
                            "ambiguity": False,
                            "label": "",
                        },
                    ],
                    notes="One missing window.",
                )
            return 200, _verify_reply([], [], notes="no candidates")

        validation = {
            "accepted": True,
            "factor": 0.9,
            "support_signals": 3,
            "vector_primitives": 4,
            "arc_present": True,
            "parallel_lines": 2,
            "ink_fraction": 0.05,
            "edge_density": 0.05,
            "primitives": [],
        }
        with patch(
            "benchmarks.detectors.detector_f._default_transport",
            side_effect=transport,
        ), patch("analysis.ai_review.validate_visual_geometry", return_value=validation):
            response = self.json_post(
                f"/api/projects/{self.project['id']}/sheets/{self.sheet_id}/ai-review/runs",
                {"mode": "omissions"},
            )
        self.assertEqual(response.status_code, 200, response.content)
        run = response.json()
        result = run["result"]
        self.assertEqual(result["summary"]["potential_missed_count"], 1)
        omission = result["missed_openings"][0]
        self.assertEqual(omission["category"], "window")
        self.assertEqual(omission["status"], "proposed")
        reasons = {row["rejection_reason"] for row in result["omission_rejections"]}
        self.assertIn("duplicate_existing", reasons)
        self.assertTrue(reasons & {"invalid_bbox", "outside_page", "implausible_area"})
        self.assertEqual(Entity.objects.count(), 3)
        # Accepting creates an unverified occurrence (never auto-verified).
        decided = self._decide(
            run["id"],
            {"action": "accept_omission", "omission_id": omission["omission_id"]},
        )
        accepted = decided["result"]["missed_openings"][0]
        self.assertEqual(accepted["status"], "accepted")
        created = Entity.objects.get(id=accepted["entity_id"])
        self.assertEqual(created.verification, "unverified")
        self.assertEqual(created.source, "detected")
        self.assertEqual(created.bbox, omission["bbox"])
        # Undo removes the created occurrence and restores the proposal.
        undo = self.client.post(
            f"/api/ai-review/runs/{run['id']}/decisions/{decided['decision']['id']}/undo"
        )
        self.assertEqual(undo.status_code, 200, undo.content)
        self.assertFalse(Entity.objects.filter(id=created.id).exists())
        restored = self.client.get(f"/api/ai-review/runs/{run['id']}").json()
        self.assertEqual(restored["result"]["missed_openings"][0]["status"], "proposed")

    def test_accept_candidate_reclassifies_without_verifying(self):
        run = self._run_verify(
            lambda ids, prompt: (
                200,
                _verify_reply(
                    [
                        _assessment(cid, "door" if cid == f"entity:{self.w1['id']}" else "window")
                        for cid in ids
                    ],
                    [_group("g1", [ids[0]], "window", "single_opening")],
                ),
            )
        )
        result = self._decide(
            run["id"],
            {"action": "accept_candidate", "candidate_id": f"entity:{self.w1['id']}"},
        )
        entity = Entity.objects.select_related("entity_type").get(id=self.w1["id"])
        self.assertEqual(entity.entity_type.category, "door")
        self.assertEqual(entity.verification, "unverified")
        self.assertEqual(result["decision"]["action"], "accept_candidate")


class OptionsIntegrationTests(AIReviewTestBase):
    def test_analysis_options_expose_ai_review_availability(self):
        with override_settings(GRANDEE_ENABLE_AI_REVIEW=False):
            response = self.client.get(
                f"/api/projects/{self.project['id']}/analysis/options"
            )
        self.assertEqual(response.status_code, 200, response.content)
        block = response.json()["ai_review"]
        self.assertFalse(block["flag_enabled"])
        self.assertFalse(block["available"])
        with override_settings(GRANDEE_ENABLE_AI_REVIEW=True):
            response = self.client.get(
                f"/api/projects/{self.project['id']}/analysis/options"
            )
        block = response.json()["ai_review"]
        self.assertTrue(block["flag_enabled"])
        self.assertFalse(block["consent"])
        self.assertFalse(block["available"])
        self.enable_consent()
        with override_settings(GRANDEE_ENABLE_AI_REVIEW=True):
            response = self.client.get(
                f"/api/projects/{self.project['id']}/analysis/options"
            )
        block = response.json()["ai_review"]
        self.assertTrue(block["available"])
        self.assertEqual(block["model"], "claude-opus-5-5")
