"""Annotated PDF: markers and labels must be visible in every viewer.

PDFium-based viewers (Chrome, Edge) draw nothing for a free-text annotation
that has no appearance stream, so each annotation carries its own. Labels stay
upright on rotated sheets and follow the CropBox like the rest of the app.
"""
from __future__ import annotations

import io

import pypdfium2 as pdfium
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, FloatObject, NameObject, NumberObject

from core.services import annotated_pdf
from core.tests.base import TEST_MEDIA, GrandeeAPITestCase, tearDownModule  # noqa: F401

FLAGS = dict(GRANDEE_ENABLE_MEASURED_BOQ=True, GRANDEE_ENABLE_TYPED_BOQ_LINKS=True)


def page_pdf(rotate: int = 0, cropbox: list[float] | None = None) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    if cropbox:
        page[NameObject("/CropBox")] = ArrayObject([FloatObject(v) for v in cropbox])
    if rotate:
        page[NameObject("/Rotate")] = NumberObject(rotate)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@override_settings(MEDIA_ROOT=TEST_MEDIA, **FLAGS)
class AnnotatedPdfTests(GrandeeAPITestCase):
    def build(self, pdf: bytes, bbox: list[float]):
        project = self.create_project()
        upload = SimpleUploadedFile("plan.pdf", pdf, content_type="application/pdf")
        response = self.client.post(f"/api/projects/{project['id']}/drawings", {"file": upload})
        self.assertEqual(response.status_code, 200, response.content)
        sheet = response.json()["sheets"][0]
        section = self.json_post(f"/api/projects/{project['id']}/sections", {"title": "Doors"}).json()
        item = self.create_item(section["id"], code="D.01", description="Door")
        centre = ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
        self.mark(sheet["id"], "D01", centre[0], centre[1], bbox=bbox, boq_item_id=item["id"])
        response = self.client.get(f"/api/projects/{project['id']}/annotated.pdf")
        self.assertEqual(response.status_code, 200, response.content)
        data = response.content
        page = PdfReader(io.BytesIO(data)).pages[0]
        annots = [a.get_object() for a in page.get("/Annots") or []]
        return data, annots

    def by_subtype(self, annots, subtype):
        found = [a for a in annots if a["/Subtype"] == subtype]
        self.assertEqual(len(found), 1, [a["/Subtype"] for a in annots])
        return found[0]

    def test_every_annotation_has_an_appearance_stream(self):
        _, annots = self.build(page_pdf(), [0.4, 0.5, 0.5, 0.55])
        self.assertEqual(len(annots), 2)
        for annot in annots:
            stream = annot["/AP"]["/N"].get_object()
            self.assertEqual(stream["/Subtype"], "/Form")
            self.assertEqual([float(v) for v in stream["/BBox"]], [float(v) for v in annot["/Rect"]])
            self.assertTrue(stream.get_data().strip())

    def test_label_text_is_drawn_and_sized_to_the_text(self):
        _, annots = self.build(page_pdf(), [0.4, 0.5, 0.5, 0.55])
        label = self.by_subtype(annots, "/FreeText")
        content = label["/AP"]["/N"].get_object().get_data()
        self.assertIn(b"(D.01 \xb7 ", content)
        self.assertIn(b"/F1 6 Tf", content)
        self.assertIn(b"1 0 0 1 ", content)
        self.assertTrue(str(label["/Contents"]).startswith("D.01 · "))
        rect = [float(v) for v in label["/Rect"]]
        width = rect[2] - rect[0]
        self.assertLess(width, 140)
        self.assertGreater(width, annotated_pdf.FONT_SIZE * 0.4 * len(str(label["/Contents"])))
        # The label sits directly above the marker's left edge.
        marker = [float(v) for v in self.by_subtype(annots, "/Square")["/Rect"]]
        self.assertAlmostEqual(rect[0], 240, delta=2)
        self.assertGreaterEqual(rect[1], marker[3] - 2)

    def test_label_renders_ink_in_pdfium(self):
        data, annots = self.build(page_pdf(), [0.4, 0.5, 0.5, 0.55])
        rect = [float(v) for v in self.by_subtype(annots, "/FreeText")["/Rect"]]
        scale = 4
        image = pdfium.PdfDocument(data)[0].render(scale=scale, draw_annots=True).to_numpy()[:, :, :3]
        top, bottom = int((800 - rect[3]) * scale) + 3, int((800 - rect[1]) * scale) - 3
        left, right = int(rect[0] * scale) + 3, int(rect[2] * scale) - 3
        inside = image[top:bottom, left:right]
        dark = (inside.sum(axis=2) < 500).mean()
        self.assertGreater(dark, 0.03, "The label text is not visible in a PDFium render.")

    def test_rotated_page_keeps_labels_upright(self):
        # Stored bbox is in unrotated user space; the page displays rotated 90°.
        _, annots = self.build(page_pdf(rotate=90), [0.4, 0.5, 0.5, 0.55])
        label = self.by_subtype(annots, "/FreeText")
        content = label["/AP"]["/N"].get_object().get_data()
        self.assertIn(b"0 1 -1 0 ", content)
        rect = [float(v) for v in label["/Rect"]]
        # Upright when displayed means tall and narrow in unrotated user space.
        self.assertGreater(rect[3] - rect[1], rect[2] - rect[0])
        marker = [float(v) for v in self.by_subtype(annots, "/Square")["/Rect"]]
        # Displayed "above the marker" is towards smaller x for a 90° page.
        self.assertLessEqual(rect[2], marker[0] + 2)

    def test_other_rotations_use_matching_text_matrices(self):
        for rotate, matrix in ((180, b"-1 0 0 -1 "), (270, b"0 -1 1 0 ")):
            with self.subTest(rotate=rotate):
                _, annots = self.build(page_pdf(rotate=rotate), [0.4, 0.5, 0.5, 0.55])
                content = self.by_subtype(annots, "/FreeText")["/AP"]["/N"].get_object().get_data()
                self.assertIn(matrix, content)

    def test_markers_follow_the_cropbox_origin(self):
        _, annots = self.build(page_pdf(cropbox=[100, 200, 500, 700]), [0.25, 0.5, 0.5, 0.6])
        rect = [float(v) for v in self.by_subtype(annots, "/Square")["/Rect"]]
        pad = annotated_pdf.MARKER_WIDTH
        self.assertAlmostEqual(rect[0] + pad, 100 + 0.25 * 400, places=2)
        self.assertAlmostEqual(rect[1] + pad, 200 + 0.5 * 500, places=2)
        self.assertAlmostEqual(rect[2] - pad, 100 + 0.5 * 400, places=2)
        self.assertAlmostEqual(rect[3] - pad, 200 + 0.6 * 500, places=2)

    def test_project_without_references_gets_a_readable_notice(self):
        project = self.create_project()
        response = self.client.get(f"/api/projects/{project['id']}/annotated.pdf")
        self.assertEqual(response.status_code, 200)
        page = PdfReader(io.BytesIO(response.content)).pages[0]
        annots = [a.get_object() for a in page.get("/Annots") or []]
        self.assertEqual(len(annots), 1)
        self.assertIn(b"(No referenced construction elements to annotate.)", annots[0]["/AP"]["/N"].get_object().get_data())
