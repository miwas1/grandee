"""Milestone 1: upload, validation, pages, persistence and reopening."""
from __future__ import annotations

import hashlib
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile

from core.models import Drawing
from core.tests.base import SAMPLE_PDF, GrandeeAPITestCase


class DocumentUploadTests(GrandeeAPITestCase):
    def test_upload_preserves_bytes_and_enumerates_pages(self):
        project = self.create_project()
        drawing = self.upload_sample(project["id"])

        self.assertEqual(drawing["page_count"], 2)
        self.assertEqual(len(drawing["sheets"]), 2)
        self.assertEqual([s["page_number"] for s in drawing["sheets"]], [1, 2])
        self.assertAlmostEqual(drawing["sheets"][0]["width_pt"], 792.0)
        self.assertAlmostEqual(drawing["sheets"][0]["height_pt"], 600.0)

        stored = Drawing.objects.get(id=drawing["id"])
        original = SAMPLE_PDF.read_bytes()
        self.assertEqual(stored.size_bytes, len(original))
        self.assertEqual(stored.sha256, hashlib.sha256(original).hexdigest())
        self.assertEqual(Path(stored.file.path).read_bytes(), original)

        file_response = self.client.get(f"/api/drawings/{drawing['id']}/file")
        self.assertEqual(file_response.status_code, 200)
        self.assertEqual(file_response["Content-Type"], "application/pdf")
        self.assertEqual(b"".join(file_response.streaming_content), original)

    def test_corrupt_upload_rejected_without_losing_existing_work(self):
        project = self.create_project()
        drawing = self.upload_sample(project["id"])
        before = self.client.get(f"/api/projects/{project['id']}").json()

        corrupt = SimpleUploadedFile(
            "broken.pdf", b"%PDF-1.4\nthis is not a pdf body", content_type="application/pdf"
        )
        response = self.client.post(
            f"/api/projects/{project['id']}/drawings", {"file": corrupt}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("PDF", response.json()["detail"])

        after = self.client.get(f"/api/projects/{project['id']}").json()
        self.assertEqual(len(after["drawings"]), 1)
        self.assertEqual(after["drawings"][0]["id"], drawing["id"])
        self.assertEqual(after["sheet_count"], before["sheet_count"])

    def test_non_pdf_and_empty_files_rejected(self):
        project = self.create_project()
        text = SimpleUploadedFile("notes.txt", b"hello", content_type="text/plain")
        response = self.client.post(f"/api/projects/{project['id']}/drawings", {"file": text})
        self.assertEqual(response.status_code, 400)

        empty = SimpleUploadedFile("empty.pdf", b"", content_type="application/pdf")
        response = self.client.post(f"/api/projects/{project['id']}/drawings", {"file": empty})
        self.assertEqual(response.status_code, 400)

    def test_sheet_names_and_revisions_persist(self):
        project = self.create_project()
        drawing = self.upload_sample(project["id"])
        sheets = drawing["sheets"]
        response = self.json_patch(
            f"/api/sheets/{sheets[0]['id']}",
            {"sheet_number": "A101", "title": "Ground floor", "revision": "01"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["full_label"], "A101 · Ground floor · Rev 01")

        reopened = self.client.get(f"/api/projects/{project['id']}").json()
        sheet = reopened["drawings"][0]["sheets"][0]
        self.assertEqual(sheet["sheet_number"], "A101")
        self.assertEqual(sheet["title"], "Ground floor")
        self.assertEqual(sheet["revision"], "01")

    def test_rotation_validation_and_persistence(self):
        project = self.create_project()
        sheet = self.upload_sample(project["id"])["sheets"][0]
        ok = self.json_patch(f"/api/sheets/{sheet['id']}", {"rotation": 90})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["rotation"], 90)
        bad = self.json_patch(f"/api/sheets/{sheet['id']}", {"rotation": 45})
        self.assertEqual(bad.status_code, 400)

    def test_project_list_reports_counts(self):
        project = self.create_project("Second project")
        self.upload_sample(project["id"])
        listing = self.client.get("/api/projects").json()
        row = next(row for row in listing if row["id"] == project["id"])
        self.assertEqual(row["drawing_count"], 1)
        self.assertEqual(row["sheet_count"], 2)
        self.assertEqual(row["entity_count"], 0)

    def test_delete_drawing_removes_file_and_sheets(self):
        project = self.create_project()
        drawing = self.upload_sample(project["id"])
        stored = Drawing.objects.get(id=drawing["id"])
        path = Path(stored.file.path)
        self.assertTrue(path.exists())
        response = self.client.delete(f"/api/drawings/{drawing['id']}")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(path.exists())
        reopened = self.client.get(f"/api/projects/{project['id']}").json()
        self.assertEqual(reopened["drawings"], [])

    def test_unrelated_pdf_is_accepted_without_invented_content(self):
        project = self.create_project()
        drawing = self.upload_blank(project["id"], pages=1)
        self.assertEqual(drawing["page_count"], 1)
        self.assertEqual(len(drawing["sheets"]), 1)
        entities = self.client.get(f"/api/projects/{project['id']}/entities").json()
        self.assertEqual(entities, [])
