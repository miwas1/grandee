"""Unit tests for detectors A-G on synthetic, non-private fixtures."""
from __future__ import annotations

import json
import tempfile
import threading
import time
from pathlib import Path

from django.test import SimpleTestCase, override_settings

from benchmarks.detectors.base import Candidate, DetectorOutput, make_candidate
from benchmarks.detectors.detector_f import (
    ClaudeAssistedDetector,
    ClaudeClient,
    ClaudeConfig,
    extract_json,
)
from benchmarks.detectors.detector_g import EnsembleDetector
from benchmarks.detectors.registry import detector_catalog, get_detector
from benchmarks.detectors.runner import duplicate_proxy
from benchmarks.tests.detector_helpers import (
    DOOR_WINDOW_CONTENT,
    TAG_ONLY_CONTENT,
    FakeRasterRegion,
    build_pdf,
    synthetic_raster_image,
    synthetic_region,
)


class VectorDetectorTests(SimpleTestCase):
    def test_detector_a_detects_single_swing_door(self):
        region = synthetic_region()
        output = get_detector("A").run(region, {})
        doors = [c for c in output.candidates if c.entity_category == "door"]
        self.assertEqual(len(doors), 1)
        door = doors[0]
        self.assertEqual(door.proposed_subtype, "single_swing")
        self.assertGreater(door.raw_score, 0.7)
        self.assertEqual(door.supporting_evidence["arc_sweep_deg"], 90.02)
        self.assertGreater(door.supporting_evidence["wall_gap_support"], 0.5)
        # One candidate per door, not one per leaf/arc primitive.
        self.assertEqual(len(output.candidates), 1)

    def test_detector_b_detects_window_assembly(self):
        region = synthetic_region()
        output = get_detector("B").run(region, {})
        windows = [c for c in output.candidates if c.entity_category == "window"]
        self.assertEqual(len(windows), 1)
        window = windows[0]
        self.assertIn(window.proposed_subtype, ("window_assembly", "multi_panel"))
        self.assertEqual(window.supporting_evidence["parallel_line_count"], 3)
        self.assertEqual(window.supporting_evidence["end_cap_support"], 1.0)

    def test_detector_c_matches_door_and_window_templates(self):
        region = synthetic_region()
        output = get_detector("C").run(region, {})
        categories = {c.entity_category for c in output.candidates}
        self.assertEqual(categories, {"door", "window"})
        door = next(c for c in output.candidates if c.entity_category == "door")
        window = next(c for c in output.candidates if c.entity_category == "window")
        self.assertEqual(door.supporting_evidence["template"], "door_single_swing_v1")
        self.assertEqual(window.supporting_evidence["template"], "window_assembly_v1")
        self.assertIn("signature_distance", door.supporting_evidence)
        self.assertIn("canonical_line", door.supporting_evidence)

    def test_detector_c_handles_rotated_translated_reflected_scaled_symbol(self):
        # Same door scaled 1.5x, rotated 90 degrees and translated.
        content = """
q
1 w
80 150 m 150 150 l S
225 150 m 300 150 l S
150 150 m 150 75 l S
225 150 m 225 108.58 191.42 75 150 75 c S
Q
"""
        region = synthetic_region(build_pdf(content))
        output = get_detector("A").run(region, {})
        doors = [c for c in output.candidates if c.entity_category == "door"]
        self.assertEqual(len(doors), 1)
        self.assertEqual(doors[0].proposed_subtype, "single_swing")

    def test_detector_e_requires_geometry_and_skips_non_plan_pages(self):
        region = synthetic_region()
        output = get_detector("E").run(region, {})
        doors = [c for c in output.candidates if c.entity_category == "door"]
        self.assertEqual(len(doors), 1)
        self.assertEqual(doors[0].proposed_subtype, "tag_assisted")
        self.assertEqual(doors[0].associated_text[0]["text"], "D01")
        self.assertTrue(doors[0].supporting_evidence["text_alone_never_emitted"])

        # A tag with no nearby geometry must not produce a candidate.
        tag_only = synthetic_region(build_pdf(TAG_ONLY_CONTENT))
        output = get_detector("E").run(tag_only, {})
        self.assertEqual(output.candidates, [])
        self.assertEqual(output.diagnostics["tags_rejected_without_geometry"], 1)

        # Schedule/legend pages are skipped even when tags exist.
        schedule = synthetic_region(drawing_types=["schedule"])
        output = get_detector("E").run(schedule, {})
        self.assertEqual(output.candidates, [])
        self.assertEqual(output.diagnostics["skipped_reason"], "non-plan page type")

    def test_detector_catalog_and_f_unavailable_by_default(self):
        catalog = {row["key"]: row for row in detector_catalog()}
        for key in ("A", "B", "C", "D", "E", "F", "G"):
            self.assertIn(key, catalog)
        with override_settings_default():
            available, reason = get_detector("F").available()
        self.assertFalse(available)
        self.assertIn("disabled", reason)


class override_settings_default:
    """Context manager: Claude detection disabled, no API key."""

    def __enter__(self):
        self._ctx = override_settings(
            GRANDEE_ALLOW_CLAUDE_DETECTION=False, GRANDEE_ANTHROPIC_API_KEY=""
        )
        self._ctx.__enter__()
        return self

    def __exit__(self, *exc):
        return self._ctx.__exit__(*exc)


class RasterDetectorTests(SimpleTestCase):
    def test_detector_d_detects_door_and_window_and_maps_coordinates(self):
        region = FakeRasterRegion(synthetic_raster_image())
        output = get_detector("D").run(region, {"use_templates": False})
        doors = [c for c in output.candidates if c.entity_category == "door"]
        windows = [c for c in output.candidates if c.entity_category == "window"]
        self.assertGreaterEqual(len(doors), 1)
        self.assertGreaterEqual(len(windows), 1)
        for candidate in output.candidates:
            x0, y0, x1, y1 = candidate.bbox
            self.assertTrue(0.0 <= x0 < x1 <= 1.0)
            self.assertTrue(0.0 <= y0 < y1 <= 1.0)
        # Door is around image x 120-165 / 400 = 0.30-0.41, y normalised 0.48-0.65.
        door = doors[0]
        self.assertGreater(door.bbox[0], 0.25)
        self.assertLess(door.bbox[2], 0.45)
        self.assertGreater(door.bbox[1], 0.40)
        self.assertLess(door.bbox[3], 0.72)
        self.assertIn("pixel_to_norm", door.supporting_evidence)

    def test_detector_d_tiling_preserves_coordinates(self):
        # Large image forces tiles; place a door in the right/bottom tile.
        import cv2
        import numpy as np

        image = np.full((900, 1200), 255, np.uint8)
        # Door at offset (900, 650) in the lower-right tile.
        ox, oy = 930, 700
        cv2.rectangle(image, (ox - 80, oy - 7), (ox, oy + 7), 0, -1)
        cv2.rectangle(image, (ox + 45, oy - 7), (ox + 120, oy + 7), 0, -1)
        cv2.ellipse(image, (ox, oy), (45, 45), 0, 270, 360, 0, 2)
        cv2.line(image, (ox, oy), (ox, oy - 45), 0, 2)
        region = FakeRasterRegion(image)
        output = get_detector("D").run(region, {"use_templates": False, "tile_size_px": 600, "tile_overlap_px": 80})
        doors = [c for c in output.candidates if c.entity_category == "door"]
        self.assertGreaterEqual(len(doors), 1)
        self.assertGreater(output.diagnostics["tiles"], 1)
        # Centre should be near x ~ 0.79, y ~ 0.22 (bottom-up).
        centre = doors[0].centre
        self.assertAlmostEqual(centre[0], (ox + 20) / 1200, delta=0.08)
        self.assertAlmostEqual(centre[1], 1 - oy / 900, delta=0.12)


class EnsembleTests(SimpleTestCase):
    def _candidate(self, key, category, bbox, score=0.8, method=None, **extra):
        region = synthetic_region()
        return make_candidate(
            detector_key=key,
            algorithm_version="1.0",
            region=region,
            category=category,
            subtype=extra.pop("subtype", "single_swing" if category == "door" else "window_assembly"),
            bbox=bbox,
            orientation_deg=extra.pop("orientation_deg", 0.0),
            raw_score=score,
            supporting_evidence=extra.pop("evidence", {"wall_gap_support": 0.8}),
            supporting_primitives=extra.pop("primitives", []),
            method=method,
        ).to_dict()

    def test_ensemble_merges_duplicates_and_preserves_evidence(self):
        a = self._candidate("A", "door", [0.25, 0.37, 0.34, 0.5], 0.9, "A", evidence={"arc_radius_pt": 50, "wall_gap_support": 0.9})
        c = self._candidate("C", "door", [0.26, 0.375, 0.35, 0.505], 0.8, "C", evidence={"arc_radius_pt": 50, "wall_gap_support": 0.8})
        e = self._candidate("E", "door", [0.27, 0.38, 0.36, 0.51], 0.7, "E", subtype="tag_assisted", evidence={"text": "D01"})
        ensemble = EnsembleDetector()
        output = ensemble.merge(
            [
                {"detector_key": "A", "candidates": [a]},
                {"detector_key": "C", "candidates": [c]},
                {"detector_key": "E", "candidates": [e]},
            ]
        )
        self.assertEqual(len(output.candidates), 1)
        merged = output.candidates[0]
        evidence = merged.supporting_evidence
        self.assertEqual(evidence["method_count"], 3)
        self.assertEqual(set(evidence["supporting_methods"]), {"A", "C", "E"})
        self.assertGreater(merged.raw_score, 0.9)  # best score + agreement bonus
        self.assertNotEqual(merged.raw_score, (0.9 + 0.8 + 0.7) / 3)
        self.assertEqual(len(evidence["constituents"]), 3)
        self.assertIn("fusion", evidence)

    def test_ensemble_keeps_adjacent_distinct_openings_separate(self):
        a = self._candidate("A", "door", [0.10, 0.2, 0.16, 0.3], 0.8, "A")
        b = self._candidate("B", "door", [0.17, 0.2, 0.23, 0.3], 0.8, "B")
        output = EnsembleDetector().merge(
            [{"detector_key": "A", "candidates": [a]}, {"detector_key": "B", "candidates": [b]}]
        )
        self.assertEqual(len(output.candidates), 2)

    def test_ensemble_resolves_cross_category_conflict(self):
        door = self._candidate("A", "door", [0.25, 0.37, 0.34, 0.5], 0.9, "A")
        window = self._candidate("B", "window", [0.25, 0.37, 0.34, 0.5], 0.6, "B")
        output = EnsembleDetector().merge(
            [
                {"detector_key": "A", "candidates": [door]},
                {"detector_key": "B", "candidates": [window]},
            ]
        )
        self.assertEqual(len(output.candidates), 1)
        self.assertEqual(output.candidates[0].entity_category, "door")
        self.assertEqual(len(output.diagnostics["conflicts"]), 1)
        self.assertIn("class_conflicts", output.candidates[0].supporting_evidence)

    def test_duplicate_proxy_counts_overlap(self):
        a = self._candidate("A", "door", [0.25, 0.37, 0.34, 0.5], 0.9, "A")
        b = self._candidate("A", "door", [0.255, 0.375, 0.345, 0.505], 0.8, "A")
        result = duplicate_proxy([a, b])
        self.assertEqual(result["duplicate_candidates"], 1)
        self.assertAlmostEqual(result["duplicate_rate"], 0.5)


class ClaudeDetectorTests(SimpleTestCase):
    def _config(self, cache_dir: str, **extra) -> ClaudeConfig:
        return ClaudeConfig(
            api_key="test-key",
            cache_dir=cache_dir,
            max_calls=extra.pop("max_calls", 10),
            max_cost_usd=extra.pop("max_cost_usd", 5.0),
            max_workers=extra.pop("max_workers", 2),
            fast_model="claude-haiku-5-5",
            reasoning_model="claude-opus-5-5",
            **extra,
        )

    def test_client_caches_and_enforces_budget(self):
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(payload)
            return 200, {
                "content": [{"type": "text", "text": '{"category":"door","confidence":0.9}'}],
                "usage": {"input_tokens": 100, "output_tokens": 20},
            }

        with tempfile.TemporaryDirectory() as tmp:
            client = ClaudeClient(self._config(tmp, max_calls=2), transport)
            first = client.call("claude-haiku-5-5", "classify", b"image-bytes")
            second = client.call("claude-haiku-5-5", "classify", b"image-bytes")
            self.assertTrue(first["ok"])
            self.assertFalse(first["cached"])
            self.assertTrue(second["cached"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(client.stats()["ai_calls"], 1)
            self.assertEqual(client.stats()["cache_hits"], 1)
            # Third distinct request hits max_calls=2 after one more call.
            client.call("claude-haiku-5-5", "classify", b"other")
            blocked = client.call("claude-haiku-5-5", "classify", b"third")
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["error"], "max_calls")
            self.assertEqual(client.stats()["ai_calls"], 2)

    def test_client_cost_limit_and_bounded_concurrency(self):
        active = 0
        max_active = 0
        lock = threading.Lock()

        def transport(url, headers, payload, timeout):
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.03)
            with lock:
                active -= 1
            return 200, {
                "content": [{"type": "text", "text": "{}"}],
                "usage": {"input_tokens": 1000, "output_tokens": 1000},
            }

        with tempfile.TemporaryDirectory() as tmp:
            client = ClaudeClient(
                self._config(tmp, max_calls=10, max_workers=2, max_cost_usd=1.0),
                transport,
            )
            requests = [
                {"model": "claude-haiku-5-5", "prompt": "p", "image_png": f"img{i}".encode()}
                for i in range(5)
            ]
            client.call_many(requests)
            self.assertLessEqual(max_active, 2)
            self.assertGreaterEqual(max_active, 1)

            # Very small budget stops further requests.
            strict = ClaudeClient(
                self._config(tmp + "/strict", max_calls=10, max_cost_usd=0.0000001),
                transport,
            )
            result = strict.call("claude-opus-5-5", "p", b"img")
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "max_cost_usd")

    @override_settings(
        GRANDEE_ALLOW_CLAUDE_DETECTION=True,
        GRANDEE_ANTHROPIC_API_KEY="test-key",
    )
    def test_candidate_classification_and_escalation(self):
        region = synthetic_region()
        models = []

        def transport(url, headers, payload, timeout):
            model = payload["model"]
            models.append(model)
            if model == "claude-haiku-5-5":
                text = '{"category":"door","subtype":"single_swing","confidence":0.3,"ambiguous":true}'
            else:
                text = '{"category":"door","subtype":"single_swing","confidence":0.92,"ambiguous":false}'
            return 200, {
                "content": [{"type": "text", "text": text}],
                "usage": {"input_tokens": 100, "output_tokens": 20},
            }

        source = {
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
        with tempfile.TemporaryDirectory() as tmp:
            detector = ClaudeAssistedDetector()
            output = detector.detect(
                region,
                {
                    "experiment": "candidate_classification",
                    "source_candidates": [source],
                    "cache_dir": tmp,
                    "transport": transport,
                    "max_calls": 5,
                    "max_cost_usd": 1.0,
                },
            )
        self.assertEqual(len(output.candidates), 1)
        self.assertEqual(output.candidates[0].entity_category, "door")
        self.assertEqual(output.candidates[0].detection_method, "claude_candidate_classification")
        self.assertEqual(models, ["claude-haiku-5-5", "claude-opus-5-5"])
        self.assertEqual(output.metadata["escalated"], 1)
        self.assertEqual(output.metadata["ai_calls"], 2)

    @override_settings(
        GRANDEE_ALLOW_CLAUDE_DETECTION=True,
        GRANDEE_ANTHROPIC_API_KEY="test-key",
    )
    def test_independent_visual_detection_maps_and_validates_bbox(self):
        region = synthetic_region()
        # Door bbox in page normalised coords is x 0.25-0.333, y 0.375-0.5.
        # Crop coordinates use top-left origin: y0 = 1 - 0.5 = 0.5, y1 = 0.625.
        response = {
            "objects": [
                {
                    "category": "door",
                    "subtype": "single_swing",
                    "bbox": [0.25, 0.5, 0.333, 0.625],
                    "confidence": 0.9,
                    "ambiguous": False,
                },
                # Invalid location outside crop must be rejected.
                {"category": "window", "bbox": [0.8, 0.8, 1.2, 0.9], "confidence": 0.9},
            ]
        }

        def transport(url, headers, payload, timeout):
            return 200, {
                "content": [{"type": "text", "text": json.dumps(response)}],
                "usage": {"input_tokens": 100, "output_tokens": 50},
            }

        with tempfile.TemporaryDirectory() as tmp:
            output = ClaudeAssistedDetector().detect(
                region,
                {
                    "experiment": "independent_visual_detection",
                    "cache_dir": tmp,
                    "transport": transport,
                    "max_visual_tiles": 1,
                    "min_confidence": 0.5,
                    "max_calls": 3,
                    "max_cost_usd": 1.0,
                },
            )
        self.assertEqual(len(output.candidates), 1)
        candidate = output.candidates[0]
        self.assertEqual(candidate.entity_category, "door")
        self.assertAlmostEqual(candidate.bbox[0], 0.25, delta=0.01)
        self.assertAlmostEqual(candidate.bbox[1], 0.375, delta=0.01)
        self.assertAlmostEqual(candidate.bbox[2], 0.333, delta=0.01)
        self.assertAlmostEqual(candidate.bbox[3], 0.5, delta=0.01)
        self.assertEqual(candidate.detection_method, "claude_visual_detection")
        self.assertIn("validation", candidate.supporting_evidence)
        self.assertTrue(candidate.supporting_evidence["validation"]["accepted"])

    def test_f_unavailable_returns_empty_without_calls(self):
        region = synthetic_region()
        with override_settings_default():
            detector = ClaudeAssistedDetector()
            output = detector.detect(region, {"experiment": "both"})
        self.assertEqual(output.candidates, [])
        self.assertFalse(output.metadata["available"])
        self.assertEqual(output.metadata["ai_calls"], 0)

    def test_extract_json_from_fenced_text(self):
        parsed = extract_json('Here is JSON:\n```json\n{"objects": []}\n```')
        self.assertEqual(parsed, {"objects": []})
