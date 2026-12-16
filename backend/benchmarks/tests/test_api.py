"""API tests for benchmark annotation versions, export/import and comparison."""
from __future__ import annotations

import json

from core.tests.base import GrandeeAPITestCase
from benchmarks.models import AnnotationSet


class AnnotationAPITests(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Benchmark project")
        self.drawing = self.upload_sample(self.project["id"])
        self.sheet_id = self.drawing["sheets"][0]["id"]
        self.drawing_id = self.drawing["id"]

    def create_set(self, **extra):
        payload = {"version_label": "v1", "reviewer": "QS", "origin": "human", **extra}
        response = self.json_post(
            f"/api/drawings/{self.drawing_id}/annotation-sets", payload
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def add_object(self, set_id, **extra):
        payload = {
            "sheet_id": self.sheet_id,
            "category": "door",
            "geometry_type": "bbox",
            "bbox": [0.1, 0.1, 0.2, 0.2],
            **extra,
        }
        response = self.json_post(f"/api/annotation-sets/{set_id}/objects", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_create_list_and_export_annotation_version(self):
        created = self.create_set()
        self.assertEqual(created["version_label"], "v1")
        self.assertFalse(created["is_ground_truth"])
        self.assertEqual(created["object_count"], 0)

        listing = self.client.get(f"/api/drawings/{self.drawing_id}/annotation-sets")
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.json()), 1)

        obj = self.add_object(created["id"], tag="D01")
        self.assertFalse(obj["classification_confirmed"])

        response = self.client.get(f"/api/annotation-sets/{created['id']}/export")
        self.assertEqual(response.status_code, 200)
        export = response.json()
        self.assertEqual(export["schema_version"], 1)
        self.assertEqual(export["documents"][0]["drawing_id"], self.drawing_id)
        page = export["documents"][0]["pages"][0]
        self.assertEqual(len(page["objects"]), 1)
        self.assertEqual(page["objects"][0]["tag"], "D01")

    def test_independent_versions_and_unique_labels(self):
        first = self.create_set(version_label="v1")
        second = self.create_set(version_label="v2")
        self.assertNotEqual(first["id"], second["id"])
        duplicate = self.json_post(
            f"/api/drawings/{self.drawing_id}/annotation-sets",
            {"version_label": "v1"},
        )
        self.assertEqual(duplicate.status_code, 400)

    def test_ai_annotations_cannot_be_ground_truth(self):
        response = self.json_post(
            f"/api/drawings/{self.drawing_id}/annotation-sets",
            {"version_label": "ai-v1", "origin": "ai", "is_ground_truth": True},
        )
        self.assertEqual(response.status_code, 400)
        ai_set = self.create_set(version_label="ai-v2", origin="ai")
        self.assertFalse(ai_set["is_ground_truth"])
        patch = self.json_patch(
            f"/api/annotation-sets/{ai_set['id']}", {"is_ground_truth": True}
        )
        self.assertEqual(patch.status_code, 400)

    def test_ai_object_cannot_be_auto_confirmed(self):
        ai_set = self.create_set(version_label="ai-v1", origin="ai")
        response = self.json_post(
            f"/api/annotation-sets/{ai_set['id']}/objects",
            {
                "sheet_id": self.sheet_id,
                "category": "door",
                "geometry_type": "bbox",
                "bbox": [0.1, 0.1, 0.2, 0.2],
                "source": "ai",
                "classification_confirmed": True,
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_set_with_ai_objects_cannot_become_ground_truth(self):
        annotation_set = self.create_set(version_label="mixed")
        self.add_object(annotation_set["id"], source="ai")
        response = self.json_patch(
            f"/api/annotation-sets/{annotation_set['id']}",
            {"is_ground_truth": True},
        )
        self.assertEqual(response.status_code, 400)

    def test_confirm_and_mark_fully_annotated(self):
        annotation_set = self.create_set()
        obj = self.add_object(annotation_set["id"])
        # Unconfirmed object blocks "fully annotated".
        blocked = self.json_patch(
            f"/api/annotation-sets/{annotation_set['id']}/pages/{self.sheet_id}",
            {"status": "fully_annotated"},
        )
        self.assertEqual(blocked.status_code, 400)

        confirm = self.json_patch(
            f"/api/annotation-objects/{obj['id']}",
            {"classification_confirmed": True, "tag": "D01", "ambiguous": True},
        )
        self.assertEqual(confirm.status_code, 200)
        self.assertTrue(confirm.json()["classification_confirmed"])
        self.assertTrue(confirm.json()["ambiguous"])

        done = self.json_patch(
            f"/api/annotation-sets/{annotation_set['id']}/pages/{self.sheet_id}",
            {"status": "fully_annotated"},
        )
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.json()["status"], "fully_annotated")

    def test_segment_geometry_and_regions(self):
        annotation_set = self.create_set()
        response = self.json_post(
            f"/api/annotation-sets/{annotation_set['id']}/objects",
            {
                "sheet_id": self.sheet_id,
                "category": "window",
                "geometry_type": "segment",
                "segment": [[0.1, 0.2], [0.3, 0.2]],
                "classification_confirmed": True,
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["segment"], [[0.1, 0.2], [0.3, 0.2]])
        self.assertEqual(response.json()["bbox"], [])

        region = self.json_post(
            f"/api/annotation-sets/{annotation_set['id']}/regions",
            {
                "sheet_id": self.sheet_id,
                "kind": "legend",
                "bbox": [0.7, 0.7, 0.95, 0.95],
                "label": "Legend",
            },
        )
        self.assertEqual(region.status_code, 200, region.content)
        self.assertEqual(region.json()["kind"], "legend")

    def test_bad_geometry_is_rejected(self):
        annotation_set = self.create_set()
        response = self.json_post(
            f"/api/annotation-sets/{annotation_set['id']}/objects",
            {
                "sheet_id": self.sheet_id,
                "category": "door",
                "geometry_type": "bbox",
                "bbox": [0.2, 0.2, 0.2, 0.4],
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_frozen_version_refuses_edits(self):
        annotation_set = self.create_set()
        frozen = self.json_patch(
            f"/api/annotation-sets/{annotation_set['id']}", {"status": "frozen"}
        )
        self.assertEqual(frozen.status_code, 200)
        response = self.json_post(
            f"/api/annotation-sets/{annotation_set['id']}/objects",
            {
                "sheet_id": self.sheet_id,
                "category": "door",
                "geometry_type": "bbox",
                "bbox": [0.1, 0.1, 0.2, 0.2],
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_sheet_from_another_drawing_is_rejected(self):
        other = self.upload_blank(self.project["id"])
        annotation_set = self.create_set()
        response = self.json_post(
            f"/api/annotation-sets/{annotation_set['id']}/objects",
            {
                "sheet_id": other["sheets"][0]["id"],
                "category": "door",
                "geometry_type": "bbox",
                "bbox": [0.1, 0.1, 0.2, 0.2],
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_import_export_and_compare_versions(self):
        annotation_set = self.create_set(version_label="v1")
        obj = self.add_object(annotation_set["id"], classification_confirmed=True)
        self.json_patch(
            f"/api/annotation-sets/{annotation_set['id']}/pages/{self.sheet_id}",
            {"status": "fully_annotated"},
        )
        export = self.client.get(f"/api/annotation-sets/{annotation_set['id']}/export").json()
        # A mismatched hash must be refused.
        bad = json.loads(json.dumps(export))
        bad["documents"][0]["sha256"] = "0" * 64
        rejected = self.json_post(
            f"/api/drawings/{self.drawing_id}/annotation-sets/import",
            {"payload": bad, "version_label": "bad"},
        )
        self.assertEqual(rejected.status_code, 400)
        # Importing the matching export creates an independent imported version.
        imported = self.json_post(
            f"/api/drawings/{self.drawing_id}/annotation-sets/import",
            {"payload": export, "version_label": "imported-v1"},
        )
        self.assertEqual(imported.status_code, 200, imported.content)
        imported_body = imported.json()
        self.assertEqual(imported_body["origin"], "imported")
        self.assertFalse(imported_body["is_ground_truth"])
        self.assertEqual(imported_body["object_count"], 1)
        self.assertEqual(
            imported_body["pages"][0]["status"], "fully_annotated"
        )
        compare = self.json_post(
            f"/api/annotation-sets/{annotation_set['id']}/compare",
            {"other_set_id": imported_body["id"]},
        )
        self.assertEqual(compare.status_code, 200, compare.content)
        self.assertEqual(compare.json()["overall"]["true_positives"], 1)
        self.assertEqual(compare.json()["overall"]["false_positives"], 0)

    def test_delete_object_and_set(self):
        annotation_set = self.create_set()
        obj = self.add_object(annotation_set["id"])
        deleted = self.client.delete(f"/api/annotation-objects/{obj['id']}")
        self.assertEqual(deleted.status_code, 200)
        removed = self.client.delete(f"/api/annotation-sets/{annotation_set['id']}")
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(AnnotationSet.objects.count(), 0)
