"""Unit tests for detectors A-G on synthetic, non-private fixtures."""
from __future__ import annotations

import json
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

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
    def test_contour_door_pass_runs_when_hough_has_no_circles(self):
        import cv2
        import numpy as np

        image = np.full((400, 460), 255, np.uint8)
        cv2.ellipse(image, (170, 210), (60, 60), 0, 270, 354, 0, 1)
        region = FakeRasterRegion(image)
        with patch("benchmarks.detectors.detector_d.cv2.HoughCircles", return_value=None):
            output = get_detector("D").run(region, {"use_templates": False})
        self.assertGreater(output.diagnostics["hough_arcs"], 0)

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
            with override_settings(GRANDEE_CLAUDE_CACHE_DIR=tmp), patch(
                "benchmarks.detectors.detector_f.project_consent", return_value=(True, "")
            ):
                output = detector.detect(
                    region,
                    {
                        "experiment": "candidate_classification",
                        "source_candidates": [source],
                        "transport": transport,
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
            with override_settings(GRANDEE_CLAUDE_CACHE_DIR=tmp), patch(
                "benchmarks.detectors.detector_f.project_consent", return_value=(True, "")
            ):
                output = ClaudeAssistedDetector().detect(
                    region,
                    {
                        "experiment": "independent_visual_detection",
                        "transport": transport,
                        "max_visual_tiles": 1,
                        "min_confidence": 0.5,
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


def _arc_segment_ops(hinge, radius, sx, sy, *, reverse=False):
    """Two 45-degree cubic Bezier runs approximating a quarter door swing."""
    import math

    h = 4 / 3 * math.tan(math.pi / 16) * radius
    p0 = (hinge[0] + sx * radius, hinge[1])
    p1 = (hinge[0], hinge[1] + sy * radius)
    mid = (
        hinge[0] + sx * radius * math.cos(math.pi / 4),
        hinge[1] + sy * radius * math.sin(math.pi / 4),
    )
    c1a = (p0[0], p0[1] + sy * h)
    c2a = (mid[0] + sx * h * math.sin(math.pi / 4), mid[1] - sy * h * math.cos(math.pi / 4))
    c1b = (mid[0] - sx * h * math.sin(math.pi / 4), mid[1] + sy * h * math.cos(math.pi / 4))
    c2b = (p1[0] + sx * h, p1[1])

    def pt(point):
        return f"{point[0]:.3f} {point[1]:.3f}"

    ops = [
        f"{pt(p0)} m {pt(c1a)} {pt(c2a)} {pt(mid)} c S",
        f"{pt(mid)} m {pt(c1b)} {pt(c2b)} {pt(p1)} c S",
    ]
    if reverse:
        ops.reverse()
    return ops


def _door_ops(x, y, *, rot=0, mirror=False, reverse=False, radius=50):
    import math

    def tf(px, py):
        if mirror:
            px = -px
        rad = math.radians(rot)
        c, s = math.cos(rad), math.sin(rad)
        return (x + c * px - s * py, y + s * px + c * py)

    def fmt(point):
        return f"{point[0]:.2f} {point[1]:.2f}"

    ops = []
    for yy in (-4, 4):
        ops.append(f"{fmt(tf(-70, yy))} m {fmt(tf(0, yy))} l S")
        ops.append(f"{fmt(tf(radius, yy))} m {fmt(tf(radius + 70, yy))} l S")
    ops.append(f"{fmt(tf(0, 0))} m {fmt(tf(0, radius))} l S")
    arc = _arc_segment_ops((0, 0), radius, 1, 1, reverse=reverse)
    for op in arc:
        # Transform the op's coordinates (each op has 4 or 2 coordinate pairs).
        tokens = op.split()
        out = []
        i = 0
        while i < len(tokens):
            if tokens[i] in ("m", "l", "c", "S"):
                out.append(tokens[i])
                i += 1
            else:
                q = tf(float(tokens[i]), float(tokens[i + 1]))
                out.append(f"{q[0]:.3f} {q[1]:.3f}")
                i += 2
        ops.append(" ".join(out))
    points = [tf(*p) for p in [(0, 0), (0, radius), (radius, 0)]]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return ops, [min(xs), min(ys), max(xs), max(ys)]


def _window_ops(x, y, width=100):
    ops = []
    for yy in (y - 4, y, y + 4):
        ops.append(f"{x} {yy} m {x + width} {yy} l S")
    ops.append(f"{x} {y - 5} m {x} {y + 5} l S")
    ops.append(f"{x + width} {y - 5} m {x + width} {y + 5} l S")
    for yy in (y - 5, y + 5):
        ops.append(f"{x - 50} {yy} m {x} {yy} l S")
        ops.append(f"{x + width} {yy} m {x + width + 50} {yy} l S")
    return ops, [x, y - 5, x + width, y + 5]


def _evaluate_fixture(region, width, height, gt_objects, candidates):
    from benchmarks import metrics

    def payload(objects, kind):
        return {
            "schema_version": 1,
            "kind": kind,
            "documents": [
                {
                    "drawing_id": "fixture-sha",
                    "filename": "fixture.pdf",
                    "sha256": "fixture-sha",
                    "file_revision": "fixture-sha",
                    "project": "fixture",
                    "format": "vector",
                    "pages": [{"page_number": 1, "objects": objects, "regions": []}],
                }
            ],
        }

    pred_objects = [
        {
            "id": f"p{index}",
            "category": candidate.entity_category,
            "geometry_type": "bbox",
            "bbox": candidate.bbox,
            "classification_confirmed": True,
            "ambiguous": False,
            "source": "manual",
        }
        for index, candidate in enumerate(candidates)
    ]
    return metrics.evaluate_documents(
        payload(gt_objects, "grandee_reference_annotations"),
        payload(pred_objects, "grandee_predictions"),
    )


class WindowBoundingAndBezierTests(SimpleTestCase):
    def test_detector_b_window_bbox_uses_local_frame_not_wall_span(self):
        region = synthetic_region()
        output = get_detector("B").run(region, {})
        windows = [c for c in output.candidates if c.entity_category == "window"]
        self.assertEqual(len(windows), 1)
        bbox = windows[0].bbox
        self.assertAlmostEqual(bbox[0], 330 / 600, delta=0.01)
        self.assertAlmostEqual(bbox[2], 430 / 600, delta=0.01)
        self.assertLess(bbox[2] - bbox[0], 0.25)
        self.assertEqual(
            windows[0].supporting_evidence["bbox_bounded_by"], "local_frame_evidence"
        )

    def test_synthetic_fixture_window_f1_b_alone_c_alone_and_ensemble(self):
        from benchmarks.detectors.detector_g import EnsembleDetector

        width, height = 1400, 900
        ops: list[str] = []
        gt = []
        door_specs = [
            (180, 200, {}),
            (420, 200, {"reverse": True}),
            (700, 200, {"rot": 90}),
            (950, 250, {"mirror": True}),
            (180, 650, {}),
        ]
        for x, y, kwargs in door_specs:
            lines, box = _door_ops(x, y, **kwargs)
            ops.extend(lines)
            gt.append(
                {
                    "id": f"d{len(gt)}",
                    "category": "door",
                    "geometry_type": "bbox",
                    "bbox": [box[0] / width, box[1] / height, box[2] / width, box[3] / height],
                    "classification_confirmed": True,
                    "ambiguous": False,
                    "source": "manual",
                }
            )
        for index, x in enumerate([150, 430, 710, 990]):
            lines, box = _window_ops(x, 450)
            ops.extend(lines)
            gt.append(
                {
                    "id": f"w{index}",
                    "category": "window",
                    "geometry_type": "bbox",
                    "bbox": [box[0] / width, box[1] / height, box[2] / width, box[3] / height],
                    "classification_confirmed": True,
                    "ambiguous": False,
                    "source": "manual",
                }
            )
        from benchmarks.detectors.context import RegionContext, frame_for

        pdf = build_pdf("\n".join(ops), width=width, height=height)
        region = RegionContext(
            document_filename="fixture.pdf",
            document_sha256="fixture-sha",
            drawing_id="fixture-sha",
            page_number=1,
            width_pt=width,
            height_pt=height,
            frame=frame_for(width, height),
            region_id="fixture.pdf#p1#r1",
            bbox_norm=[0, 0, 1, 1],
            page_format="vector",
            drawing_types=["floor_plan"],
            pdf_path=None,
            pdf_bytes_data=pdf,
        )
        outputs = {}
        for key in ("A", "B", "C"):
            outputs[key] = get_detector(key).run(region, {})
        for key in ("B", "C"):
            report = _evaluate_fixture(region, width, height, gt, outputs[key].candidates)
            window = report["by_category"]["window"]
            self.assertGreaterEqual(window["f1"], 0.90, (key, window))
            self.assertEqual(window["false_positives"], 0)
            self.assertEqual(window["false_negatives"], 0)
        ensemble = EnsembleDetector().merge(
            [
                {
                    "detector_key": key,
                    "candidates": [candidate.to_dict() for candidate in outputs[key].candidates],
                }
                for key in ("A", "B", "C")
            ],
            region=region,
        )
        report = _evaluate_fixture(region, width, height, gt, ensemble.candidates)
        self.assertGreaterEqual(report["by_category"]["window"]["f1"], 0.90, report["by_category"])
        self.assertGreaterEqual(report["by_category"]["door"]["f1"], 0.90, report["by_category"])

    def test_adjacent_windows_stay_distinct_in_detector_b(self):
        from benchmarks.detectors.context import RegionContext, frame_for

        ops = []
        for x in (150, 300):
            lines, _box = _window_ops(x, 200)
            ops.extend(lines)
        pdf = build_pdf("\n".join(ops), width=600, height=400)
        region = RegionContext(
            document_filename="adjacent.pdf",
            document_sha256="adjacent",
            drawing_id="adjacent",
            page_number=1,
            width_pt=600,
            height_pt=400,
            frame=frame_for(600, 400),
            region_id="adjacent.pdf#p1#r1",
            bbox_norm=[0, 0, 1, 1],
            page_format="vector",
            drawing_types=["floor_plan"],
            pdf_path=None,
            pdf_bytes_data=pdf,
        )
        output = get_detector("B").run(region, {})
        windows = [c for c in output.candidates if c.entity_category == "window"]
        self.assertEqual(len(windows), 2)
        self.assertLess(windows[0].bbox[2], windows[1].bbox[0] + 0.01)

    def test_ensemble_preserves_strong_candidate_when_other_box_is_huge(self):
        from benchmarks.detectors.detector_g import EnsembleDetector

        region = synthetic_region()
        segment = [[0.55, 0.37], [0.717, 0.37]]

        def candidate(key, bbox, score):
            return make_candidate(
                detector_key=key,
                algorithm_version="1.0",
                region=region,
                category="window",
                subtype="window_assembly",
                bbox=bbox,
                orientation_deg=0.0,
                raw_score=score,
                supporting_evidence={"wall_gap_support": 0.8, "parallel_line_count": 3},
                opening_segment=segment,
                method=key,
            ).to_dict()

        small = candidate("C", [0.55, 0.36, 0.72, 0.39], 0.90)
        huge = candidate("B", [0.13, 0.36, 0.72, 0.39], 0.95)
        output = EnsembleDetector().merge(
            [
                {"detector_key": "C", "candidates": [small]},
                {"detector_key": "B", "candidates": [huge]},
            ]
        )
        self.assertEqual(len(output.candidates), 1)
        bbox = output.candidates[0].bbox
        self.assertAlmostEqual(bbox[0], 0.55, delta=0.02)
        self.assertLess(bbox[2] - bbox[0], 0.25)
        self.assertTrue(output.candidates[0].supporting_evidence["bbox_outliers_ignored"])

    def test_ensemble_disable_b_switch_is_reversible(self):
        from benchmarks.detectors.detector_g import EnsembleDetector

        region = synthetic_region()
        a = make_candidate(
            detector_key="A",
            algorithm_version="1.0",
            region=region,
            category="door",
            subtype="single_swing",
            bbox=[0.25, 0.37, 0.34, 0.5],
            orientation_deg=0.0,
            raw_score=0.9,
            supporting_evidence={"arc_radius_pt": 50},
            method="A",
        ).to_dict()
        b = make_candidate(
            detector_key="B",
            algorithm_version="1.0",
            region=region,
            category="window",
            subtype="window_assembly",
            bbox=[0.5, 0.36, 0.72, 0.39],
            orientation_deg=0.0,
            raw_score=0.8,
            supporting_evidence={"parallel_line_count": 3},
            method="B",
        ).to_dict()
        sources = [
            {"detector_key": "A", "candidates": [a]},
            {"detector_key": "B", "candidates": [b]},
        ]
        on = EnsembleDetector().merge(sources)
        off = EnsembleDetector().merge(sources, options={"exclude_detector_keys": ["B"]})
        self.assertEqual(len(on.candidates), 2)
        self.assertEqual(len(off.candidates), 1)
        self.assertEqual(off.candidates[0].entity_category, "door")
        self.assertEqual(off.diagnostics["disabled_detectors"], ["B"])
        back_on = EnsembleDetector().merge(sources)
        self.assertEqual(len(back_on.candidates), 2)

    def test_single_detector_cluster_gets_no_diversity_or_agreement_bonus(self):
        from benchmarks.detectors.detector_g import EnsembleDetector

        region = synthetic_region()
        one = make_candidate(
            detector_key="A",
            algorithm_version="1.0",
            region=region,
            category="door",
            subtype="single_swing",
            bbox=[0.25, 0.37, 0.34, 0.5],
            orientation_deg=0.0,
            raw_score=0.8,
            supporting_evidence={"arc_radius_pt": 50, "wall_gap_support": 0.9},
            method="A",
        ).to_dict()
        two = make_candidate(
            detector_key="A",
            algorithm_version="1.0",
            region=region,
            category="door",
            subtype="single_swing",
            bbox=[0.252, 0.372, 0.342, 0.502],
            orientation_deg=0.0,
            raw_score=0.7,
            supporting_evidence={"arc_radius_pt": 50, "template": "x"},
            method="A",
        ).to_dict()
        output = EnsembleDetector().merge([{"detector_key": "A", "candidates": [one, two]}])
        self.assertEqual(len(output.candidates), 1)
        fusion = output.candidates[0].supporting_evidence["fusion"]
        self.assertEqual(fusion["agreement_bonus"], 0.0)
        self.assertEqual(fusion["evidence_diversity_bonus"], 0.0)
        self.assertEqual(output.candidates[0].raw_score, 0.8)

    def test_five_two_segment_bezier_doors_old_zero_of_five_case(self):
        # The audited fixture drew five doors as two connected Bezier segments
        # and both A and C scored 0/5. They now detect all five.
        width, height = 1100, 400
        ops: list[str] = []
        gt = []
        for x in (120, 320, 520, 720, 920):
            lines, box = _door_ops(x, 180, reverse=x == 520)
            ops.extend(lines)
            gt.append(
                {
                    "id": f"d{len(gt)}",
                    "category": "door",
                    "geometry_type": "bbox",
                    "bbox": [box[0] / width, box[1] / height, box[2] / width, box[3] / height],
                    "classification_confirmed": True,
                    "ambiguous": False,
                    "source": "manual",
                }
            )
        from benchmarks.detectors.context import RegionContext, frame_for

        pdf = build_pdf("\n".join(ops), width=width, height=height)
        region = RegionContext(
            document_filename="fixture.pdf",
            document_sha256="fixture-sha",
            drawing_id="fixture-sha",
            page_number=1,
            width_pt=width,
            height_pt=height,
            frame=frame_for(width, height),
            region_id="fixture.pdf#p1#r1",
            bbox_norm=[0, 0, 1, 1],
            page_format="vector",
            drawing_types=["floor_plan"],
            pdf_path=None,
            pdf_bytes_data=pdf,
        )
        for key in ("A", "C"):
            output = get_detector(key).run(region, {})
            report = _evaluate_fixture(region, width, height, gt, output.candidates)
            self.assertEqual(report["by_category"]["door"]["true_positives"], 5, key)
            self.assertEqual(report["by_category"]["door"]["false_positives"], 0, key)

    def test_chained_bezier_door_rotated_mirrored_and_double_leaf(self):
        import math

        for kwargs in ({"rot": 90}, {"rot": 180}, {"mirror": True}):
            lines, _box = _door_ops(200, 150, **kwargs)
            region = synthetic_region(build_pdf("q\n1 w\n" + "\n".join(lines) + "\nQ\n"))
            for key in ("A", "C"):
                output = get_detector(key).run(region, {})
                doors = [c for c in output.candidates if c.entity_category == "door"]
                self.assertEqual(len(doors), 1, (kwargs, key))
        # Double-leaf mirrored door: two compatible arcs meeting at the centre.
        radius = 50
        ops = [
            "80 146 m 150 146 l S",
            "80 154 m 150 154 l S",
            "250 146 m 320 146 l S",
            "250 154 m 320 154 l S",
            "150 150 m 150 200 l S",
            "250 150 m 250 200 l S",
        ]
        for hinge, sx in (((150, 150), 1), ((250, 150), -1)):
            h = 4 / 3 * math.tan(math.pi / 16) * radius
            p0 = (hinge[0] + sx * radius, hinge[1])
            p1 = (hinge[0], hinge[1] + radius)
            mid = (
                hinge[0] + sx * radius * math.cos(math.pi / 4),
                hinge[1] + radius * math.sin(math.pi / 4),
            )
            c1a = (p0[0], p0[1] + h)
            c2a = (mid[0] + sx * h * math.sin(math.pi / 4), mid[1] - h * math.cos(math.pi / 4))
            c1b = (mid[0] - sx * h * math.sin(math.pi / 4), mid[1] + h * math.cos(math.pi / 4))
            c2b = (p1[0] + sx * h, p1[1])
            ops.append(
                f"{p0[0]:.3f} {p0[1]:.3f} m {c1a[0]:.3f} {c1a[1]:.3f} {c2a[0]:.3f} {c2a[1]:.3f} {mid[0]:.3f} {mid[1]:.3f} c S"
            )
            ops.append(
                f"{mid[0]:.3f} {mid[1]:.3f} m {c1b[0]:.3f} {c1b[1]:.3f} {c2b[0]:.3f} {c2b[1]:.3f} {p1[0]:.3f} {p1[1]:.3f} c S"
            )
        region = synthetic_region(build_pdf("q\n1 w\n" + "\n".join(ops) + "\nQ\n"))
        for key in ("A", "C"):
            output = get_detector(key).run(region, {})
            doors = [c for c in output.candidates if c.entity_category == "door"]
            self.assertEqual(len(doors), 1, key)
            self.assertIn(doors[0].proposed_subtype, ("mirrored_swing", "double_swing"), key)

    def test_furniture_negatives_do_not_produce_doors(self):
        radius = 30
        k = 0.5523 * radius
        circle = (
            f"{150 + radius} 150 m {150 + radius} {150 + k} {150 + k} {150 + radius} 150 {150 + radius} c "
            f"{150 - k} {150 + radius} {150 - radius} {150 + k} {150 - radius} 150 c "
            f"{150 - radius} {150 - k} {150 - k} {150 - radius} 150 {150 - radius} c "
            f"{150 + k} {150 - radius} {150 + radius} {150 - k} {150 + radius} 150 c S"
        )
        rounded_corner = (
            "300 100 m 330 100 l 330 130 l 300 130 l S "
            "350 100 m 350 114 364 100 378 100 c S "
            "400 100 m 400 130 l 370 130 l S"
        )
        region = synthetic_region(build_pdf("q\n1 w\n" + circle + "\n" + rounded_corner + "\nQ\n"))
        for key in ("A", "C"):
            output = get_detector(key).run(region, {})
            self.assertEqual(
                [c for c in output.candidates if c.entity_category == "door"], [], key
            )

    def test_incompatible_curve_runs_are_not_chained(self):
        from benchmarks.detectors.vector_geometry import CurvePrimitive, chain_curves

        # Two arcs sharing an endpoint but turning the opposite way.
        first = CurvePrimitive(
            points=[(0, 0), (5, 4), (10, 5), (15, 4), (20, 0)]
        )
        second = CurvePrimitive(
            points=[(20, 0), (25, -4), (30, -5), (35, -4), (40, 0)]
        )
        self.assertEqual(len(chain_curves([first, second])), 2)
        # Disjoint endpoints are never chained.
        apart = CurvePrimitive(points=[(60, 0), (65, 4), (70, 5), (75, 4), (80, 0)])
        self.assertEqual(len(chain_curves([first, apart])), 2)
        # Compatible endpoint/tangent but a different circle centre/radius.
        import math

        def arc_points(cx, cy, radius, start_deg, end_deg, steps=8):
            return [
                (
                    cx + radius * math.cos(math.radians(start_deg + (end_deg - start_deg) * i / steps)),
                    cy + radius * math.sin(math.radians(start_deg + (end_deg - start_deg) * i / steps)),
                )
                for i in range(steps + 1)
            ]

        big = CurvePrimitive(points=arc_points(0, 0, 50, 0, 45))
        # Starts where big ends, tangent continuous, but radius 15 around a
        # centre offset by 35 pt along the same normal.
        end_angle = 45
        ex, ey = 50 * math.cos(math.radians(end_angle)), 50 * math.sin(math.radians(end_angle))
        nx, ny = math.cos(math.radians(end_angle)), math.sin(math.radians(end_angle))
        small = CurvePrimitive(
            points=arc_points(ex - 35 * nx, ey - 35 * ny, 15, end_angle, end_angle + 40)
        )
        self.assertEqual(len(chain_curves([big, small])), 2)
