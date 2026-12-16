"""Labels, systems, intersections and bays (pure functions, no database)."""
from __future__ import annotations

import math

from django.test import SimpleTestCase

from grids.detection.config import GridDetectionConfig
from grids.detection.labels import is_grid_label, label_kind, normalise_label
from grids.detection.systems import AxisGeom, group_systems, intersect, layout


class LabelTests(SimpleTestCase):
    def test_normalisation_preserves_meaning(self):
        self.assertEqual(normalise_label(" a "), "A")
        self.assertEqual(normalise_label("A’"), "A'")
        self.assertEqual(normalise_label("B′"), "B'")
        self.assertEqual(normalise_label("Grid C"), "C")
        self.assertEqual(normalise_label("(4)"), "4")
        self.assertEqual(normalise_label("1 a"), "1A")

    def test_recognises_common_grid_labels(self):
        for text in ["A", "B", "AA", "1", "12", "A1", "B12", "1A", "12B", "A'", "B''", "A.1", "1.5", "A-1"]:
            with self.subTest(text=text):
                self.assertTrue(is_grid_label(normalise_label(text)))

    def test_rejects_ordinary_words(self):
        for text in ["NO.", "REV", "LIVING", "D/W", "1:100", "", "A301/2", "12.5M2"]:
            with self.subTest(text=text):
                self.assertFalse(is_grid_label(normalise_label(text)))

    def test_label_kinds(self):
        self.assertEqual(label_kind("A"), "alpha")
        self.assertEqual(label_kind("A'"), "alpha")
        self.assertEqual(label_kind("12"), "numeric")
        self.assertEqual(label_kind("A1"), "alpha-numeric")
        self.assertEqual(label_kind("1A"), "numeric-alpha")


def orthogonal(nx=3, ny=3, spacing=100.0, extend=20.0, origin=(0.0, 0.0)):
    ox, oy = origin
    axes = []
    for i in range(nx):
        x = ox + i * spacing
        axes.append(AxisGeom(f"x{i}", x, oy - extend, x, oy + (ny - 1) * spacing + extend, chr(65 + i)))
    for j in range(ny):
        y = oy + j * spacing
        axes.append(AxisGeom(f"y{j}", ox - extend, y, ox + (nx - 1) * spacing + extend, y, str(j + 1)))
    return axes


class SystemTests(SimpleTestCase):
    def test_orthogonal_grid_intersections_and_bays(self):
        info = layout(orthogonal(3, 3), tolerance=2.0)
        self.assertEqual(len(info.intersections), 9)
        self.assertEqual(len(info.bays), 4)
        self.assertEqual(info.missing_corners, 0)
        # Letter family first, ordered left to right.
        self.assertEqual(info.families[0], ["x0", "x1", "x2"])
        labels = sorted(p.label for p in info.intersections)
        self.assertIn("A/1", labels)
        self.assertIn("C/3", labels)
        self.assertIn("A-B/1-2", {b.label for b in info.bays})

    def test_nonorthogonal_grid(self):
        # Second family at 60 degrees instead of 90.
        axes = []
        for i in range(3):
            x = i * 100.0
            axes.append(AxisGeom(f"v{i}", x, -20, x, 220, chr(65 + i)))
        angle = math.radians(30)
        for j in range(3):
            y = j * 100.0
            dx, dy = math.cos(angle) * 300, math.sin(angle) * 300
            axes.append(AxisGeom(f"s{j}", -50, y - 30, -50 + dx, y - 30 + dy, str(j + 1)))
        info = layout(axes, tolerance=2.0)
        self.assertEqual(len(info.family_angles), 2)
        self.assertGreater(len(info.intersections), 4)
        for bay in info.bays:
            self.assertEqual(len(bay.polygon), 4)

    def test_missing_corner_is_not_fabricated(self):
        axes = orthogonal(3, 3)
        # Shorten axis C so it no longer reaches row 3.
        c = next(a for a in axes if a.key == "x2")
        c.y1 = 150.0
        info = layout(axes, tolerance=2.0)
        self.assertEqual(len(info.intersections), 8)
        self.assertEqual(len(info.bays), 3)
        self.assertEqual(info.missing_corners, 1)

    def test_separate_plans_form_separate_systems(self):
        left = orthogonal(3, 3)
        right = orthogonal(2, 2, origin=(1000.0, 0.0))
        for axis in right:
            axis.key = "r" + axis.key
        groups = group_systems(left + right, tolerance=2.0)
        self.assertEqual(sorted(len(g) for g in groups), [4, 6])

    def test_intersect_respects_tolerance(self):
        a = AxisGeom("a", 0, 0, 100, 0)
        b = AxisGeom("b", 105, -10, 105, 10)
        self.assertIsNone(intersect(a, b, tolerance=2.0))
        self.assertIsNotNone(intersect(a, b, tolerance=6.0))

    def test_duplicate_labels_reported(self):
        axes = orthogonal(2, 2)
        axes[1].label = "A"
        info = layout(axes, tolerance=2.0)
        self.assertEqual(info.duplicate_labels, ["A"])


class ConfigTests(SimpleTestCase):
    def test_overrides_apply_and_validate(self):
        config = GridDetectionConfig.from_overrides({"accept_score": 0.7, "weights": {"bubble": 0.5}})
        self.assertEqual(config.accept_score, 0.7)
        self.assertEqual(config.weights.bubble, 0.5)
        with self.assertRaises(ValueError):
            GridDetectionConfig.from_overrides({"no_such_setting": 1})
        with self.assertRaises(ValueError):
            GridDetectionConfig.from_overrides({"weights": {"nope": 1}})
        with self.assertRaises(ValueError):
            GridDetectionConfig.from_overrides({"accept_score": 0.2, "review_score": 0.5})
        with self.assertRaises(ValueError):
            GridDetectionConfig.from_overrides({"extraction_mode": "magic"})
