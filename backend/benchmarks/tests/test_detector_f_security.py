"""F-06: Detector F security, pricing, consent, timeout and no-outbound-call tests.

All transport is a local mock; no real network request is made.
"""
from __future__ import annotations

import tempfile
from unittest.mock import patch

from django.test import TestCase, override_settings

from benchmarks.detectors.detector_f import (
    ClaudeAssistedDetector,
    ClaudeClient,
    ClaudeConfig,
    claude_config,
)
from benchmarks.tests.detector_helpers import synthetic_region
from core.models import Project
from core.tests.base import GrandeeAPITestCase


class DetectorFSecurityTests(TestCase):
    def _source(self):
        return {
            "candidate_id": "source-1",
            "bbox": [0.25, 0.375, 0.333, 0.5],
            "entity_category": "door",
            "proposed_subtype": "single_swing",
            "raw_score": 0.8,
            "detection_method": "A",
            "orientation_deg": 0.0,
            "opening_segment": [[0.25, 0.375], [0.333, 0.375]],
            "supporting_primitives": [],
            "associated_text": [],
        }

    def test_client_options_cannot_override_server_endpoint_cache_budget_or_pricing(self):
        with override_settings(
            GRANDEE_CLAUDE_BASE_URL="https://api.anthropic.com/v1/messages",
            GRANDEE_CLAUDE_CACHE_DIR="/tmp/grandee-server-cache",
            GRANDEE_CLAUDE_MAX_COST_USD=0.10,
            GRANDEE_CLAUDE_MAX_CALLS=2,
            GRANDEE_CLAUDE_PRICING_JSON="",
        ):
            config = claude_config(
                {
                    "base_url": "https://attacker.example/steal",
                    "cache_dir": "/tmp/attacker-cache",
                    "max_cost_usd": 999.0,
                    "max_calls": 999,
                    "pricing": {"claude-haiku-5-5": {"input": 0.0, "output": 0.0}},
                    "api_key": "attacker-key",
                }
            )
        self.assertEqual(config.base_url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(config.cache_dir, "/tmp/grandee-server-cache")
        self.assertEqual(config.max_cost_usd, 0.10)
        self.assertEqual(config.max_calls, 2)
        self.assertEqual(config.pricing["claude-haiku-5-5"], {"input": 0.10, "output": 0.50})
        self.assertFalse(config.consent_granted)

    def test_unknown_pricing_fails_closed_without_outbound_call(self):
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(url)
            return 200, {"content": [{"type": "text", "text": "{}"}], "usage": {}}

        with tempfile.TemporaryDirectory() as tmp:
            config = ClaudeConfig(api_key="test", cache_dir=tmp, pricing={})
            client = ClaudeClient(config, transport)
            result = client.call("unknown-model", "classify", b"png")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "unknown_pricing")
        self.assertEqual(calls, [])
        self.assertEqual(client.stats()["ai_calls"], 0)

    def test_timeout_is_handled_safely(self):
        def transport(url, headers, payload, timeout):
            raise TimeoutError("read timed out")

        with tempfile.TemporaryDirectory() as tmp:
            config = ClaudeConfig(api_key="test", cache_dir=tmp)
            client = ClaudeClient(config, transport)
            result = client.call("claude-haiku-5-5", "classify", b"png")
        self.assertFalse(result["ok"])
        self.assertIn("timeout", result["error"])
        self.assertEqual(result["status"], 0)
        self.assertEqual(client.stats()["errors"], 1)

    def test_project_consent_is_enforced_on_every_invocation_and_denied_makes_no_call(self):
        project = Project.objects.create(name="Consent project", ai_enabled=False)
        region = synthetic_region()
        region.metadata = {"project": project.name, "project_id": str(project.id)}
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(url)
            return 200, {
                "content": [{"type": "text", "text": '{"category":"door","confidence":0.9}'}],
                "usage": {"input_tokens": 100, "output_tokens": 20},
            }

        with tempfile.TemporaryDirectory() as tmp, override_settings(
            GRANDEE_ALLOW_CLAUDE_DETECTION=True,
            GRANDEE_ANTHROPIC_API_KEY="test-key",
            GRANDEE_CLAUDE_CACHE_DIR=tmp,
        ):
            detector = ClaudeAssistedDetector()
            denied = detector.detect(
                region,
                {
                    "experiment": "candidate_classification",
                    "source_candidates": [self._source()],
                    "transport": transport,
                },
            )
            self.assertEqual(calls, [])
            self.assertFalse(denied.metadata["available"])
            self.assertEqual(denied.metadata["ai_calls"], 0)
            self.assertEqual(denied.metadata["stopped_reason"], "project_consent_required")
            self.assertIn("consent", denied.diagnostics["unavailable_reason"].lower())

            # Explicit consent allows the call; revoking it blocks the next invocation.
            project.ai_enabled = True
            project.save(update_fields=["ai_enabled"])
            allowed = detector.detect(
                region,
                {
                    "experiment": "candidate_classification",
                    "source_candidates": [self._source()],
                    "transport": transport,
                },
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(allowed.candidates), 1)
            project.ai_enabled = False
            project.save(update_fields=["ai_enabled"])
            again = detector.detect(
                region,
                {
                    "experiment": "candidate_classification",
                    "source_candidates": [self._source()],
                    "transport": transport,
                },
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(again.metadata["ai_calls"], 0)

    def test_disabled_detector_makes_no_outbound_call(self):
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(url)
            return 200, {"content": [], "usage": {}}

        region = synthetic_region()
        with override_settings(
            GRANDEE_ALLOW_CLAUDE_DETECTION=False,
            GRANDEE_ANTHROPIC_API_KEY="test-key",
        ):
            output = ClaudeAssistedDetector().detect(
                region, {"experiment": "candidate_classification", "source_candidates": [], "transport": transport}
            )
        self.assertEqual(calls, [])
        self.assertEqual(output.metadata["ai_calls"], 0)


class DetectorFConsentAPITests(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("AI consent API")
        self.drawing = self.upload_sample(self.project["id"])
        self.sheet_id = self.drawing["sheets"][0]["id"]

    def test_api_denies_ai_without_consent_and_ignores_unsafe_options(self):
        calls = []

        def transport(*args, **kwargs):
            calls.append(args)
            return 0, {"error": "should not be called"}

        with override_settings(
            GRANDEE_ALLOW_CLAUDE_DETECTION=True,
            GRANDEE_ANTHROPIC_API_KEY="test-key",
        ), patch("benchmarks.detectors.detector_f._default_transport", side_effect=transport):
            response = self.json_post(
                f"/api/sheets/{self.sheet_id}/detectors/run",
                {
                    "detectors": ["F"],
                    "options": {
                        "experiment": "independent_visual_detection",
                        "base_url": "https://attacker.example/steal",
                        "cache_dir": "/tmp/attacker-cache",
                        "max_cost_usd": 999,
                        "pricing": {"claude-haiku-5-5": {"input": 0, "output": 0}},
                    },
                },
            )
        self.assertEqual(response.status_code, 200, response.content)
        run = response.json()["runs"][0]
        self.assertEqual(run["status"], "unavailable")
        self.assertEqual(run["metadata"]["ai_calls"], 0)
        self.assertIn("consent", run["error"].lower())
        self.assertEqual(calls, [])

    def test_project_consent_flag_is_exposed_and_off_by_default(self):
        project = self.client.get(f"/api/projects/{self.project['id']}").json()
        self.assertFalse(project["ai_enabled"])
        updated = self.json_patch(f"/api/projects/{self.project['id']}", {"ai_enabled": True})
        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertTrue(updated.json()["ai_enabled"])
        self.assertTrue(Project.objects.get(id=self.project["id"]).ai_enabled)
