"""Engine tests on synthetic sheets with exact ground truth (no database)."""
from __future__ import annotations

from django.test import SimpleTestCase

from similarity.engine.features import Example, InvalidExample, build_example, saliency_weights
from similarity.engine.raster import PageCache, choose_dpi
from similarity.engine.search import SearchError, SearchOptions, propose, same_symbol, verify
from similarity.engine.vector import coverage_f, load_vector_page, transform_points

from .synthetic import PAGE_H, PAGE_W, build_symbol_set, doors

THRESHOLD = 0.6
_PDF, _TRUTH = build_symbol_set()
_CACHE = PageCache()
TEMPLATE = _TRUTH[1][0]
DPI = choose_dpi(TEMPLATE["bbox"], PAGE_W, PAGE_H)


def page(number: int):
    return _CACHE.get("synthetic", number, DPI, lambda: _PDF, (PAGE_W, PAGE_H))


def vector(number: int):
    return load_vector_page(_PDF, number, PAGE_W, PAGE_H)


def template(bbox=None, example_id="t1", polarity="positive"):
    return build_example(page(1), bbox or TEMPLATE["bbox"], example_id=example_id, polarity=polarity, vector=vector(1))


def search(number: int, positives, negatives=(), **options):
    opts = SearchOptions(floor=0.3, **options)
    proposals = []
    for example in positives:
        found, _stats = propose(page(number), example, opts)
        proposals.extend(found)
    matches, _stats = verify(page(number), proposals, list(positives), list(negatives), opts, vector(number))
    return matches


def hits(matches, truth, threshold=THRESHOLD):
    return [m for m in matches if m.score >= threshold and same_symbol(m.bbox, truth["bbox"], 0.3)]


class EngineSearchTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.example = template()
        cls.page1 = search(1, [cls.example])
        cls.page2 = search(2, [cls.example])

    def test_example_descriptors_cover_every_template_kind(self):
        example = self.example
        self.assertGreater(example.stroke.sum(), 0)  # raster crop
        self.assertIsNotNone(example.geometry)  # vector geometry
        self.assertGreater(len(example.arrangement), 10)  # relative arrangement
        self.assertIsNotNone(example.orb)  # local descriptors
        self.assertEqual(example.tags, ["D01"])  # supporting text
        restored = Example.from_dict(example.to_dict())
        self.assertEqual(restored.descriptor_hash, example.descriptor_hash)
        self.assertEqual(restored.tags, ["D01"])

    def test_repeated_rotated_mirrored_and_scaled_doors_are_found(self):
        missed = [t for t in doors(_TRUTH[1], "D01") if not hits(self.page1, t)]
        self.assertEqual(missed, [], [(t["rotation"], t["mirrored"], t["scale"]) for t in missed])
        rotations = {(t["rotation"], t["mirrored"]) for t in doors(_TRUTH[1], "D01")}
        self.assertIn((90.0, True), rotations)
        self.assertIn((270.0, False), rotations)

    def test_doors_on_another_floor_are_found(self):
        for truth in doors(_TRUTH[2]):
            self.assertTrue(hits(self.page2, truth), truth)

    def test_windows_and_leaf_only_distractors_stay_below_threshold(self):
        for truth in _TRUTH[1] + _TRUTH[2]:
            if truth["category"] in ("window", "leaf_only"):
                self.assertFalse(hits(self.page1 if truth in _TRUTH[1] else self.page2, truth), truth)

    def test_nearby_symbols_are_kept_separate(self):
        pair = [t for t in doors(_TRUTH[1]) if 600 / PAGE_W < t["bbox"][0] < 700 / PAGE_W]
        self.assertEqual(len(pair), 2)
        found = [hits(self.page1, t) for t in pair]
        self.assertTrue(all(found))
        self.assertNotEqual(found[0][0].bbox, found[1][0].bbox)

    def test_no_duplicate_matches_for_one_symbol(self):
        for truth in doors(_TRUTH[1]):
            self.assertLessEqual(len(hits(self.page1, truth)), 1, truth)

    def test_different_type_tag_is_flagged_and_down_weighted(self):
        d02 = doors(_TRUTH[1], "D02")[0]
        match = [m for m in self.page1 if same_symbol(m.bbox, d02["bbox"], 0.3)]
        self.assertTrue(match)
        self.assertIn("different_tag", match[0].flags)
        same = hits(self.page1, doors(_TRUTH[1], "D01")[3])[0]
        self.assertIn("same_tag", same.flags)
        self.assertLess(match[0].score, same.score)

    def test_template_matches_itself_best(self):
        best = max(self.page1, key=lambda m: m.score)
        self.assertTrue(same_symbol(best.bbox, TEMPLATE["bbox"], 0.5))
        self.assertGreater(best.score, 0.9)

    def test_rotation_none_misses_rotated_doors(self):
        matches = search(1, [self.example], rotation="none", mirror=False)
        rotated = [t for t in doors(_TRUTH[1], "D01") if t["rotation"] == 90 and not t["mirrored"]][0]
        self.assertFalse(hits(matches, rotated, 0.75))

    def test_negative_example_suppresses_recurring_false_positive(self):
        # The user rejects the D02 door (same drawn symbol, different type).
        d02 = doors(_TRUTH[1], "D02")[0]
        before = [m for m in self.page1 if same_symbol(m.bbox, d02["bbox"], 0.3)][0]
        negative = template(d02["bbox"], "n1", "negative")
        self.assertEqual(negative.tags, ["D02"])
        after = search(1, [self.example], [negative])
        suppressed = [m for m in after if same_symbol(m.bbox, d02["bbox"], 0.3)]
        self.assertTrue(not suppressed or suppressed[0].score < min(before.score - 0.2, THRESHOLD))
        if suppressed:
            self.assertIn("resembles_rejected", suppressed[0].flags)
        # True D01 doors keep their place above the threshold.
        for truth in doors(_TRUTH[1], "D01"):
            self.assertTrue(hits(after, truth), truth)

    def test_shape_negative_without_tags_lowers_lookalikes(self):
        leaf = [t for t in _TRUTH[1] if t["category"] == "leaf_only"][0]
        negative = build_example(page(1), leaf["bbox"], example_id="n2", polarity="negative", vector=vector(1))
        after = search(1, [self.example], [negative])
        for match in after:
            if match.negative_id == "n2" and "resembles_rejected" in match.flags:
                self.assertLess(match.score, match.positive_score)
        for truth in doors(_TRUTH[1], "D01"):
            self.assertTrue(hits(after, truth), truth)

    def test_second_positive_example_is_used(self):
        rotated = [t for t in doors(_TRUTH[1]) if t["rotation"] == 270][0]
        second = template(rotated["bbox"], "t2")
        matches = search(1, [self.example, second])
        match = hits(matches, rotated)[0]
        self.assertEqual(match.example_id, "t2")
        self.assertGreater(match.score, 0.9)

    def test_region_restriction(self):
        region = [0.05, 0.6, 0.3, 0.8]
        opts = SearchOptions(floor=0.3)
        proposals, _ = propose(page(1), self.example, opts, region)
        for proposal in proposals:
            cx = (proposal.bbox[0] + proposal.bbox[2]) / 2
            self.assertLess(cx, 0.4)


class EngineValidationTests(SimpleTestCase):
    def test_tiny_or_empty_boxes_are_rejected(self):
        with self.assertRaises(InvalidExample):
            build_example(page(1), [0.5, 0.5, 0.501, 0.501])
        with self.assertRaises(InvalidExample):
            build_example(page(1), [0.75, 0.15, 0.8, 0.2])  # blank paper inside the room
        with self.assertRaises(InvalidExample):
            build_example(page(1), [0.1, 0.1, 1.2, 0.2])

    def test_options_are_validated(self):
        with self.assertRaises(SearchError):
            SearchOptions.from_dict({"rotation": "diagonal"})
        with self.assertRaises(SearchError):
            SearchOptions.from_dict({"scale_min": 1.2, "scale_max": 0.9})
        self.assertEqual(SearchOptions.from_dict({"rotation": "any", "rotation_step": 30}).rotations()[:3], [0.0, 30.0, 60.0])

    def test_proposal_key_ignores_display_only_options(self):
        a = SearchOptions(floor=0.3).proposal_key()
        b = SearchOptions(floor=0.6, use_text=False).proposal_key()
        self.assertEqual(a, b)
        self.assertNotEqual(a, SearchOptions(mirror=False).proposal_key())

    def test_mismatched_resolution_is_refused(self):
        example = template()
        other = _CACHE.get("synthetic", 1, DPI + 20, lambda: _PDF, (PAGE_W, PAGE_H))
        with self.assertRaises(SearchError):
            propose(other, example, SearchOptions())

    def test_vector_transform_and_coverage(self):
        example = template()
        points = example.geometry.points
        self.assertAlmostEqual(coverage_f(points, points)[2], 1.0)
        turned = transform_points(points, 90, False)
        back = transform_points(turned, 270, False)
        self.assertAlmostEqual(float(abs(back - points).max()), 0.0, places=6)
        self.assertLess(coverage_f(points, transform_points(points, 0, True))[2], 1.0)

    def test_saliency_keeps_window_lines_but_discounts_wall_runs(self):
        import numpy as np

        window = np.zeros((20, 40), np.uint8)
        window[5, :] = window[10, :] = window[15, :] = 1
        self.assertTrue((saliency_weights(window)[window > 0] == 1).all())
        door = np.zeros((40, 40), np.uint8)
        door[38, :] = 1  # wall face crossing the box
        for i in range(60):  # quarter arc
            angle = np.pi / 2 * i / 59
            door[int(round(38 - 34 * np.sin(angle))), int(round(2 + 34 * np.cos(angle)))] = 1
        weights = saliency_weights(door)
        self.assertLess(weights[38, 20], 1.0)
        self.assertEqual(weights[14, 26], 1.0)


class SeedExclusionTests(SimpleTestCase):
    def test_seed_is_excluded_from_both_truth_and_predictions(self):
        from types import SimpleNamespace

        from similarity.evaluation import exclude_seed_from_page

        seed = {"document": "a.pdf", "page": 1, "bbox": [0.10, 0.10, 0.20, 0.20]}
        truth = [
            {"bbox": [0.10, 0.10, 0.20, 0.20], "note": "seed"},
            {"bbox": [0.50, 0.50, 0.60, 0.60], "note": "other"},
        ]
        matches = [
            SimpleNamespace(bbox=[0.10, 0.10, 0.20, 0.20]),
            SimpleNamespace(bbox=[0.50, 0.50, 0.60, 0.60]),
        ]
        kept_truth, kept_matches, truth_removed, matches_removed = exclude_seed_from_page(
            truth, matches, [seed], "a.pdf", 1
        )
        self.assertEqual(truth_removed, 1)
        self.assertEqual(matches_removed, 1)
        self.assertEqual([t["note"] for t in kept_truth], ["other"])
        self.assertEqual(len(kept_matches), 1)
        # A different page is untouched.
        kept_truth2, kept_matches2, t2, m2 = exclude_seed_from_page(
            truth, matches, [seed], "a.pdf", 2
        )
        self.assertEqual((t2, m2), (0, 0))
        self.assertEqual(len(kept_truth2), 2)
        self.assertEqual(len(kept_matches2), 2)
