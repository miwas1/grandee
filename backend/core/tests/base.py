"""Shared helpers for Grandee API tests."""
from __future__ import annotations

import atexit
import io
import json
import shutil
import tempfile
from pathlib import Path

from django.test import TestCase, override_settings
from pypdf import PdfWriter

SAMPLE_PDF = Path(__file__).resolve().parents[3] / "samples" / "Grandee-demo.pdf"
EXPECTED_JSON = Path(__file__).resolve().parents[3] / "samples" / "expected.json"
TEST_MEDIA = tempfile.mkdtemp(prefix="grandee-test-media-")


# Removed when the test process exits, not in tearDownModule: parallel test
# workers are forked from one process and share this directory, so a worker that
# finishes first must not delete it under the others.
atexit.register(shutil.rmtree, TEST_MEDIA, ignore_errors=True)


def expected() -> dict:
    return json.loads(EXPECTED_JSON.read_text())


def blank_pdf(page_count: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=595, height=842)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@override_settings(MEDIA_ROOT=TEST_MEDIA)
class GrandeeAPITestCase(TestCase):
    def json_post(self, path: str, payload: dict):
        return self.client.post(
            path, data=json.dumps(payload), content_type="application/json"
        )

    def json_patch(self, path: str, payload: dict):
        return self.client.patch(
            path, data=json.dumps(payload), content_type="application/json"
        )

    def create_project(self, name: str = "Lekki residence") -> dict:
        response = self.json_post("/api/projects", {"name": name, "location": "Lagos"})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def upload_sample(self, project_id: str) -> dict:
        with SAMPLE_PDF.open("rb") as handle:
            response = self.client.post(
                f"/api/projects/{project_id}/drawings",
                {"file": handle, "title": "Architectural set"},
            )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def upload_blank(self, project_id: str, pages: int = 1) -> dict:
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile(
            "unrelated.pdf", blank_pdf(pages), content_type="application/pdf"
        )
        response = self.client.post(
            f"/api/projects/{project_id}/drawings", {"file": upload, "title": "Other"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def boq(self, project_id: str) -> dict:
        response = self.client.get(f"/api/projects/{project_id}/boq")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def entity_types(self) -> dict[str, dict]:
        response = self.client.get("/api/entity-types")
        self.assertEqual(response.status_code, 200)
        return {row["code"]: row for row in response.json()}

    def create_item(self, section_id: str, **fields) -> dict:
        payload = {"code": "1.1", "description": "Item", "unit": "No.", **fields}
        response = self.json_post(f"/api/sections/{section_id}/items", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def mark(self, sheet_id: str, type_code: str, x: float, y: float, **extra) -> dict:
        types = self.entity_types()
        payload = {"entity_type_id": types[type_code]["id"], "x": x, "y": y, **extra}
        response = self.json_post(f"/api/sheets/{sheet_id}/entities", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()
