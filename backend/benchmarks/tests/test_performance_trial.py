"""F-15: bounded caches, single-pass parsing and opt-in pypdfium2 parity trial."""
from __future__ import annotations

import io
import json
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from benchmarks import detector_service, rendering
from benchmarks.detectors.context import RegionContext, frame_for
from benchmarks.detectors.registry import get_detector
from benchmarks.detectors.vector_geometry import (
    PageVectorData,
    clear_page_vector_cache,
    compare_vector_extractions,
    extract_page_vector,
    extract_page_vector_pdfium,
    page_vector_cache_info,
)
from benchmarks.tests.detector_helpers import DOOR_WINDOW_CONTENT, build_pdf


def _pdf_objects(objects):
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


def _nested_form_pdf():
    form_content = b"q 1 w 80 146 m 150 146 l S Q\nBT /F1 8 Tf 160 160 Td (D01) Tj ET"
    page_content = b"q 1 0 0 1 0 0 cm /Fm0 Do Q"
    return _pdf_objects(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 400] /Resources << /XObject << /Fm0 5 0 R >> >> /Contents 4 0 R >>",
            b"<< /Length " + str(len(page_content)).encode() + b" >>\nstream\n" + page_content + b"\nendstream",
            b"<< /Type /XObject /Subtype /Form /BBox [0 0 600 400] /Resources << /Font << /F1 6 0 R >> >> /Length "
            + str(len(form_content)).encode()
            + b" >>\nstream\n"
            + form_content
            + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
    )


def _clipping_pdf():
    content = b"q 0 0 300 400 re W n 1 w 80 146 m 150 146 l S 350 146 m 450 146 l S Q"
    return _pdf_objects(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 400] /Contents 4 0 R >>",
            b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        ]
    )


class VectorParsingCacheTests(SimpleTestCase):
    def setUp(self):
        clear_page_vector_cache()

    def tearDown(self):
        clear_page_vector_cache()

    def test_page_is_parsed_once_for_lines_and_curves(self):
        pdf = build_pdf(DOOR_WINDOW_CONTENT, width=600, height=400)
        with patch(
            "benchmarks.detectors.vector_geometry.extract_vector_with_paths",
            wraps=__import__(
                "grids.detection.vector", fromlist=["extract_vector_with_paths"]
            ).extract_vector_with_paths,
        ) as spy:
            data = extract_page_vector(pdf, 1, use_cache=False)
        self.assertEqual(spy.call_count, 1)
        self.assertTrue(data.lines)
        self.assertTrue(data.curves)

    def test_page_vector_cache_is_bounded_by_bytes(self):
        with override_settings(GRANDEE_VECTOR_CACHE_MAX_BYTES=2500):
            pdfs = [
                build_pdf(
                    f"q 1 w 80 146 m {150 + index} 146 l S 200 150 m 200 177 177 200 150 200 c S Q\n"
                    f"BT /F1 8 Tf 160 160 Td (D0{index + 1}) Tj ET\n",
                    width=600,
                    height=400,
                )
                for index in range(4)
            ]
            for pdf in pdfs:
                extract_page_vector(pdf, 1)
            info = page_vector_cache_info()
            self.assertLessEqual(info["bytes"], 2500)
            self.assertLessEqual(info["entries"], 4)
            self.assertGreaterEqual(info["evictions"], 1)
            # A second call for the most recent page is a cache hit.
            before = page_vector_cache_info()["hits"]
            extract_page_vector(pdfs[-1], 1)
            self.assertEqual(page_vector_cache_info()["hits"], before + 1)
            clear_page_vector_cache()
            self.assertEqual(page_vector_cache_info()["entries"], 0)

    def test_context_cache_bounded_by_memory_releases_evicted_documents(self):
        cache = detector_service._ContextCache()
        pdf_a = b"a" * 2000
        pdf_b = b"b" * 2000

        def make_context(pdf_bytes, page_id):
            return RegionContext(
                document_filename=f"{page_id}.pdf",
                document_sha256=page_id,
                drawing_id=page_id,
                page_number=1,
                width_pt=600,
                height_pt=400,
                frame=frame_for(600, 400),
                region_id=f"{page_id}#p1#r1",
                bbox_norm=[0, 0, 1, 1],
                pdf_bytes_data=pdf_bytes,
            )

        ctx_a = make_context(pdf_a, "a")
        ctx_b = make_context(pdf_b, "b")
        ctx_a._pdf_bytes = ctx_a.pdf_bytes()
        ctx_a._page_vector = PageVectorData(frame=ctx_a.frame)
        ctx_b._pdf_bytes = ctx_b.pdf_bytes()
        ctx_b._page_vector = PageVectorData(frame=ctx_b.frame)
        with override_settings(GRANDEE_CONTEXT_CACHE_MAX_BYTES=5000, GRANDEE_CONTEXT_CACHE_MAX_ENTRIES=10):
            self.assertEqual(cache.put(("a",), [ctx_a]), [])
            evicted = cache.put(("b",), [ctx_b])
        self.assertTrue(evicted)
        self.assertIsNone(ctx_a._pdf_bytes)
        self.assertIsNone(ctx_a._page_vector)
        self.assertIsNotNone(ctx_b._pdf_bytes)
        info = cache.info()
        self.assertEqual(info["entries"], 1)
        self.assertGreaterEqual(info["evictions"], 1)
        cache.clear()
        self.assertIsNone(ctx_b._pdf_bytes)
        self.assertEqual(cache.info()["entries"], 0)


class PdfiumParityTests(SimpleTestCase):
    def setUp(self):
        clear_page_vector_cache()

    def tearDown(self):
        clear_page_vector_cache()

    def test_curves_text_crop_offset_and_rotation_parity(self):
        pdf = build_pdf(DOOR_WINDOW_CONTENT, width=600, height=400)
        old = extract_page_vector(pdf, 1, use_cache=False)
        new = extract_page_vector_pdfium(pdf, 1)
        report = compare_vector_extractions(old, new)
        self.assertTrue(report["parity"], report["reasons"])
        rotated = pdf.replace(
            b"/MediaBox [0 0 600 400]",
            b"/MediaBox [0 0 600 400] /CropBox [50 40 550 360] /Rotate 90",
        )
        old_rot = extract_page_vector(rotated, 1, use_cache=False)
        new_rot = extract_page_vector_pdfium(rotated, 1)
        report_rot = compare_vector_extractions(old_rot, new_rot)
        self.assertTrue(report_rot["parity"], report_rot["reasons"])
        self.assertEqual(new_rot.frame.x, 50.0)
        self.assertEqual(new_rot.frame.y, 40.0)

    def test_nested_form_and_clipping_parity(self):
        for name, pdf in (("nested_form", _nested_form_pdf()), ("clipping", _clipping_pdf())):
            old = extract_page_vector(pdf, 1, use_cache=False)
            new = extract_page_vector_pdfium(pdf, 1)
            report = compare_vector_extractions(old, new)
            self.assertTrue(report["parity"], (name, report["reasons"]))

    def test_symbol_recall_matches_between_paths(self):
        pdf = build_pdf(DOOR_WINDOW_CONTENT, width=600, height=400)
        old = extract_page_vector(pdf, 1, use_cache=False)
        new = extract_page_vector_pdfium(pdf, 1)

        def candidates(data):
            context = RegionContext(
                document_filename="trial.pdf",
                document_sha256="trial",
                drawing_id="trial",
                page_number=1,
                width_pt=600,
                height_pt=400,
                frame=data.frame,
                region_id="trial#p1#r1",
                bbox_norm=[0, 0, 1, 1],
                page_format="vector",
                drawing_types=["floor_plan"],
                pdf_path=None,
                pdf_bytes_data=pdf,
            )
            context._page_vector = data
            result = {}
            for key in ("A", "B", "C"):
                output = get_detector(key).run(context, {})
                result[key] = sorted(
                    (candidate.entity_category, tuple(round(v, 3) for v in candidate.bbox))
                    for candidate in output.candidates
                )
            return result

        self.assertEqual(candidates(old), candidates(new))

    def test_feature_flag_selects_pdfium_path_and_default_stays_old(self):
        pdf = build_pdf(DOOR_WINDOW_CONTENT, width=600, height=400)
        with override_settings(GRANDEE_PDFIUM_VECTOR_EXTRACTOR=False):
            clear_page_vector_cache()
            with patch(
                "benchmarks.detectors.vector_geometry.extract_page_vector_pdfium",
                side_effect=AssertionError("pdfium path must be off by default"),
            ):
                data = extract_page_vector(pdf, 1)
            self.assertTrue(data.lines)
        with override_settings(GRANDEE_PDFIUM_VECTOR_EXTRACTOR=True):
            clear_page_vector_cache()
            old = extract_page_vector_pdfium(pdf, 1)
            selected = extract_page_vector(pdf, 1)
        self.assertTrue(compare_vector_extractions(old, selected)["parity"])

    def test_pdfium_rendering_is_serialised_across_threads(self):
        pdf = build_pdf(DOOR_WINDOW_CONTENT, width=600, height=400)
        results = []
        errors = []

        def render():
            try:
                results.append(rendering.render_page_bgr(pdf, 1, 72))
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=render) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 4)
        self.assertTrue(all(result.shape == results[0].shape for result in results))


class PerformanceCommandTests(SimpleTestCase):
    def test_command_reports_cold_warm_end_to_end_and_peak_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "fixture.pdf"
            pdf_path.write_bytes(build_pdf(DOOR_WINDOW_CONTENT, width=600, height=400))
            output_path = Path(tmp) / "report.json"
            call_command(
                "benchmark_vector_extraction",
                pdf=str(pdf_path),
                page=1,
                output=str(output_path),
                label="synthetic-fixture",
                stdout=io.StringIO(),
            )
            report = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertIn("cold_extraction_s", report["old_path"])
        self.assertIn("warm_extraction_s", report["old_path"])
        self.assertIn("end_to_end_s", report["old_path"])
        self.assertIn("peak_tracemalloc_mb", report["old_path"])
        self.assertIn("cold_extraction_s", report["pdfium_path"])
        self.assertIn("end_to_end_s", report["pdfium_path"])
        self.assertTrue(report["parity"]["parity"], report["parity"]["reasons"])
        self.assertTrue(all(row["same_count"] for row in report["symbol_recall"].values()))
