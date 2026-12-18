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


def _build_multipage_pdf(pages, width=600, height=400):
    """Build a tiny multipage PDF: ('vector', content) or ('image', rgb, w, h)."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    page_refs = []
    for spec in pages:
        if spec[0] == "vector":
            content = spec[1].encode("latin-1")
            page_no = len(objects) + 1
            content_no = len(objects) + 2
            objects.append(
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
                    f"/Resources << /Font << /F1 {len(objects) + 3} 0 R >> >> /Contents {content_no} 0 R >>"
                ).encode()
            )
            objects.append(
                b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream"
            )
            objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
            page_refs.append(page_no)
        else:
            _, rgb, w, h = spec
            page_no = len(objects) + 1
            content_no = len(objects) + 2
            img_no = len(objects) + 3
            stream = f"q {width} 0 0 {height} 0 0 cm /Im0 Do Q".encode()
            objects.append(
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
                    f"/Resources << /XObject << /Im0 {img_no} 0 R >> >> /Contents {content_no} 0 R >>"
                ).encode()
            )
            objects.append(
                b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
            )
            objects.append(
                (
                    f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
                    f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Length {len(rgb)} >>\nstream\n"
                ).encode()
                + rgb
                + b"\nendstream"
            )
            page_refs.append(page_no)
    objects[1] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{n} 0 R' for n in page_refs)}] /Count {len(page_refs)} >>"
    ).encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{index} 0 obj\n".encode())
        out.extend(obj)
        out.extend(b"\nendobj\n")
    xref = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    out.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode())
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def _scan_rgb(w=300, h=200):
    buf = bytearray()
    for y in range(h):
        for x in range(w):
            if y in (40, 41, 120, 121) or x in (50, 51, 200, 201):
                buf.extend((40, 40, 40))
            else:
                buf.extend((150, 175, 205))
    return bytes(buf)


VECTOR_PLAN = (
    "q 1 w 80 80 m 300 80 l S 80 250 m 80 80 l S 300 250 m 300 80 l S "
    "80 250 m 300 250 l S Q\nBT /F1 10 Tf 100 300 Td (Floor plan) Tj ET"
)


class RenderingChannelTests(SimpleTestCase):
    def test_red_and_blue_patch_render_as_bgr_and_png(self):
        import cv2
        import tempfile
        from pathlib import Path

        from benchmarks.tests.detector_helpers import build_pdf

        pdf = build_pdf(
            "1 0 0 rg 20 20 100 100 re f\n0 0 1 rg 150 20 100 100 re f\n",
            width=300,
            height=150,
        )
        image = rendering.render_page_bgr(pdf, 1, 72)
        # OpenCV/BGR convention: red has B=0,G=0,R=255; blue has B=255,G=0,R=0.
        self.assertEqual(tuple(int(v) for v in image[75, 30]), (0, 0, 255))
        self.assertEqual(tuple(int(v) for v in image[75, 170]), (255, 0, 0))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "patch.png"
            rendering.save_png(path, image)
            decoded = cv2.imread(str(path))
            # The PNG stores RGB for browser/PDF.js display: red is still red.
            self.assertEqual(tuple(int(v) for v in decoded[75, 30]), (0, 0, 255))
            self.assertEqual(tuple(int(v) for v in decoded[75, 170]), (255, 0, 0))
            crop = rendering.crop_region_from_pdf(pdf, 1, [0.0, 0.4, 0.4, 0.9], dpi=72)
            self.assertEqual(tuple(int(v) for v in crop[crop.shape[0] // 2, crop.shape[1] // 2]), (0, 0, 255))


class PerPageScanEvidenceTests(SimpleTestCase):
    def _config(self):
        from grids.detection.config import GridDetectionConfig

        return GridDetectionConfig(raster_dpi=120, ocr_enabled=False)

    def _discover(self, pages):
        with tempfile.TemporaryDirectory() as tmp:
            private = Path(tmp) / "private"
            private.mkdir()
            (private / "book.pdf").write_bytes(_build_multipage_pdf(pages))
            return discovery.discover_dataset(private, include_grid=False)

    def test_six_page_vector_cad_set_is_not_a_scan(self):
        manifest = self._discover([("vector", VECTOR_PLAN)] * 6)
        pages = manifest["documents"][0]["pages"]
        self.assertEqual(len(pages), 6)
        for page in pages:
            self.assertFalse(page["scan_evidence"]["is_scan_page"])
            self.assertEqual(page["classification"], "vector")
            self.assertIn("floor_plan", page["drawing_types"])
            self.assertTrue(page["eligible_detection_regions"])

    def test_long_scan_uses_per_page_evidence(self):
        manifest = self._discover([("image", _scan_rgb(), 300, 200)] * 7)
        pages = manifest["documents"][0]["pages"]
        self.assertEqual(len(pages), 7)
        for page in pages:
            self.assertTrue(page["scan_evidence"]["is_scan_page"])
            self.assertGreaterEqual(page["scan_evidence"]["blue_background_fraction"], 0.35)
            self.assertIn("floor_plan", page["drawing_types"])

    def test_mixed_file_classifies_each_page_on_its_own_evidence(self):
        pages = [("vector", VECTOR_PLAN)] * 5 + [("image", _scan_rgb(), 300, 200)]
        manifest = self._discover(pages)
        rows = manifest["documents"][0]["pages"]
        self.assertEqual([row["scan_evidence"]["is_scan_page"] for row in rows], [False] * 5 + [True])
        self.assertEqual(rows[0]["classification"], "vector")
        self.assertEqual(rows[5]["classification"], "raster")

    def test_one_vector_page_in_long_book_does_not_render_other_pages(self):
        from unittest import mock

        pdf = _build_multipage_pdf([("vector", VECTOR_PLAN)] * 6)
        with mock.patch(
            "benchmarks.discovery._scan_visual_features",
            side_effect=AssertionError("vector page must not need scan rendering"),
        ):
            info = discovery.inspect_page(pdf, 1, config=self._config(), include_grid=False)
        self.assertFalse(info["scan_evidence"]["is_scan_page"])
        self.assertEqual(info["classification"], "vector")


def _warm_scan_rgb(w=300, h=200):
    """Cream paper with ruled line work, the colour of a real scanned book page."""
    buf = bytearray()
    for y in range(h):
        for x in range(w):
            if y in (40, 41, 120, 121) or x in (50, 51, 200, 201):
                buf.extend((40, 40, 40))
            else:
                buf.extend((239, 225, 191))
    return bytes(buf)


class PaperTintTests(SimpleTestCase):
    """Scan detection must follow the paper as it really renders.

    The tint thresholds were tuned while the renderer swapped red and blue, so
    they matched "blue" paper that was in fact cream. Once the swap was fixed
    the real scanned book stopped being recognised and its plan pages lost
    their plan regions.
    """

    def _page(self, rgb):
        from grids.detection.config import GridDetectionConfig

        pdf = _build_multipage_pdf([("image", rgb, 300, 200)])
        return discovery.inspect_page(
            pdf, 1, config=GridDetectionConfig(raster_dpi=120, ocr_enabled=False), include_grid=False
        )

    def test_cream_paper_scan_is_a_scan_and_a_plan_page(self):
        info = self._page(_warm_scan_rgb())
        evidence = info["scan_evidence"]
        self.assertTrue(evidence["is_scan_page"])
        self.assertGreaterEqual(evidence["tinted_background_fraction"], 0.35)
        self.assertLess(evidence["blue_background_fraction"], 0.05)
        features = discovery._scan_visual_features(_build_multipage_pdf([("image", _warm_scan_rgb(), 300, 200)]), 1)
        self.assertGreaterEqual(features["warm_background_fraction"], 0.35)
        self.assertEqual(features["tinted_background_fraction"], features["warm_background_fraction"])
        self.assertEqual(evidence["reason"], "Tinted-paper scan background detected on this page.")
        self.assertIn("floor_plan", info["drawing_types"])

    def test_blue_paper_scan_is_still_a_scan(self):
        evidence = self._page(_scan_rgb())["scan_evidence"]
        self.assertTrue(evidence["is_scan_page"])
        self.assertGreaterEqual(evidence["blue_background_fraction"], 0.35)
        self.assertGreaterEqual(evidence["tinted_background_fraction"], 0.35)

    def test_white_paper_is_not_tinted(self):
        white = bytes((255, 255, 255)) * (300 * 200)
        self.assertEqual(self._page(white)["scan_evidence"]["tinted_background_fraction"], 0.0)

    def test_paper_tint_reads_either_hue_and_older_payloads(self):
        self.assertEqual(discovery._paper_tint(None), 0.0)
        self.assertEqual(discovery._paper_tint({"blue_background_fraction": 0.6}), 0.6)
        self.assertEqual(
            discovery._paper_tint({"blue_background_fraction": 0.0, "tinted_background_fraction": 0.8}), 0.8
        )


class WhitePaperScanTypeTests(SimpleTestCase):
    """An image-only plan sheet on white paper keeps its plan regions."""

    VISUAL = {"blue_background_fraction": 0.0, "tinted_background_fraction": 0.0, "ink_fraction": 0.03, "long_line_ratio": 0.5}

    def _types(self, regions, visual=None, texts=None):
        return discovery._drawing_types(
            texts or [], regions, [], {}, "raster", 1, is_scan_document=True, visual_features=visual or self.VISUAL
        )

    def test_plan_like_region_makes_the_page_a_floor_plan(self):
        regions = [
            {"kind": "plan_sheet_region", "likely_kind": "elevation_or_title_likely", "bbox": [0.0, 0.5, 1.0, 1.0]},
            {"kind": "plan_sheet_region", "likely_kind": "floor_plan_likely", "bbox": [0.1, 0.1, 0.5, 0.4]},
        ]
        self.assertEqual(self._types(regions), (["floor_plan"], "floor_plan"))
        self.assertEqual(self._types([{"kind": "floor_plan_core", "bbox": [0.1, 0.1, 0.5, 0.4]}])[1], "floor_plan")

    def test_page_without_a_plan_like_region_stays_a_document_page(self):
        elevation = [{"kind": "plan_sheet_region", "likely_kind": "elevation_or_title_likely", "bbox": [0.0, 0.5, 1.0, 1.0]}]
        self.assertEqual(self._types(elevation), (["document_page"], "document_page"))
        self.assertEqual(self._types([]), (["document_page"], "document_page"))

    def test_tinted_book_page_keeps_the_book_rules(self):
        # A tinted page that failed the book's own plan test is not promoted.
        regions = [{"kind": "plan_sheet_region", "likely_kind": "floor_plan_likely", "bbox": [0.1, 0.1, 0.5, 0.4]}]
        tinted = {**self.VISUAL, "tinted_background_fraction": 0.8, "ink_fraction": 0.2, "long_line_ratio": 0.1}
        self.assertEqual(self._types(regions, visual=tinted), (["document_page"], "document_page"))

    def test_text_rules_still_win_over_plan_regions(self):
        regions = [{"kind": "plan_sheet_region", "likely_kind": "floor_plan_likely", "bbox": [0.1, 0.1, 0.5, 0.4]}]
        self.assertEqual(self._types(regions, texts=["Introduction"])[1], "document_text")
        self.assertEqual(self._types(regions, texts=["Drawing legend"])[1], "legend")
