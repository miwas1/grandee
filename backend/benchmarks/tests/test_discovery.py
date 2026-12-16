"""Tests for dataset discovery, splitting and local rendering helpers."""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from benchmarks import discovery, rendering
from core.tests.base import SAMPLE_PDF


class SplitTests(SimpleTestCase):
    def test_related_families_never_split(self):
        self.assertEqual(
            discovery.family_for("01_Bungalow_B_Haverhill_2BB.pdf"),
            discovery.family_for("01_Bungalow_C_Haverhill_3BB.pdf"),
        )
        self.assertEqual(
            discovery.family_for("02_TwoStorey_A_Haverhill_Hampstead.pdf"),
            discovery.family_for("02_TwoStorey_B_Haverhill_Cambridge.pdf"),
        )
        # No family is assigned to both splits.
        dev = discovery.SPLIT_RULES["development"]
        ev = discovery.SPLIT_RULES["evaluation"]
        self.assertFalse(dev & ev)

    def test_split_assignments_are_explicit(self):
        split, reason = discovery.split_for("haverhill_bungalow_bc")
        self.assertEqual(split, "development")
        self.assertIn("development", reason)
        split, _ = discovery.split_for("cmhc_scanned_book")
        self.assertEqual(split, "evaluation")
        split, _ = discovery.split_for("brand_new_project")
        self.assertEqual(split, "unassigned")

    def test_scale_and_tag_extraction(self):
        scale = discovery._scale_info(["Scale:", "1:100", "@A1", "Plan"])
        self.assertEqual(scale["ratios"], ["1:100"])
        self.assertEqual(scale["paper_sizes"], ["A1"])
        tags = discovery._tags_info(["D01", "D01", "W03", "W12", "DOOR"])
        self.assertEqual(tags["doors"], ["D01"])
        self.assertEqual(tags["windows"], ["W03", "W12"])


class DiscoveryTests(SimpleTestCase):
    def test_discover_sample_dataset(self):
        with tempfile.TemporaryDirectory() as tmp:
            private = Path(tmp) / "private"
            private.mkdir()
            shutil.copy(SAMPLE_PDF, private / "sample.pdf")
            manifest = discovery.discover_dataset(private, include_grid=False)
            self.assertEqual(manifest["schema_version"], 1)
            self.assertEqual(manifest["dataset"]["document_count"], 1)
            document = manifest["documents"][0]
            self.assertEqual(document["page_count"], 2)
            self.assertEqual(document["split"], "unassigned")
            self.assertEqual(len(document["pages"]), 2)
            page = document["pages"][0]
            self.assertIn("classification", page)
            self.assertIn("plan_regions", page)
            self.assertIn("eligible_detection_regions", page)
            self.assertIn("suitability", page)
            self.assertEqual(page["annotation_status"], "unannotated")
            # Manifest must be JSON-serialisable.
            json.dumps(manifest)

    def test_rendering_crop_uses_normalised_coordinates(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = rendering.render_page_bgr(SAMPLE_PDF, 1, 72, upright=False)
            self.assertGreater(image.shape[0], 0)
            crop = rendering.crop_normalised(image, [0.1, 0.1, 0.5, 0.5])
            self.assertGreater(crop.shape[0], 0)
            self.assertGreater(crop.shape[1], 0)
            out = Path(tmp) / "crop.png"
            rendering.save_png(out, crop)
            self.assertTrue(out.exists())
            sheet = Path(tmp) / "contact.png"
            rendering.contact_sheet_for_pdf(SAMPLE_PDF, sheet, page_numbers=[1, 2], dpi=40)
            self.assertTrue(sheet.exists())
