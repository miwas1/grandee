"""Day 3.5 Prompt 2: identity adapters, marker bbox sync and manual references."""
from __future__ import annotations

from core.models import Entity
from core.tests.base import GrandeeAPITestCase


class IdentityAdapterTests(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Identity project")
        self.drawing = self.upload_sample(self.project["id"])
        self.sheet_id = self.drawing["sheets"][0]["id"]
        self.drawing_id = self.drawing["id"]

    def test_export_carries_identity_map_and_import_preserves_annotations(self):
        annotation_set = self.json_post(
            f"/api/drawings/{self.drawing_id}/annotation-sets",
            {"version_label": "v1", "reviewer": "QS", "origin": "human"},
        ).json()
        obj = self.json_post(
            f"/api/annotation-sets/{annotation_set['id']}/objects",
            {
                "sheet_id": self.sheet_id,
                "category": "door",
                "geometry_type": "bbox",
                "bbox": [0.1, 0.1, 0.2, 0.2],
                "classification_confirmed": True,
            },
        ).json()
        exported = self.client.get(f"/api/annotation-sets/{annotation_set['id']}/export").json()
        self.assertTrue(exported["identity_map"])
        entry = exported["identity_map"][0]
        self.assertEqual(entry["drawing_id"], self.drawing_id)
        self.assertTrue(entry["sha256"])
        self.assertEqual(entry["file_revision"], entry["sha256"])
        self.assertEqual(entry["page_number"], 1)
        self.assertIn("region", entry)
        self.assertEqual(exported["documents"][0]["file_revision"], exported["documents"][0]["sha256"])

        # Import the same document as a new version; existing annotations survive.
        imported = self.json_post(
            f"/api/drawings/{self.drawing_id}/annotation-sets/import",
            {"payload": exported, "version_label": "v2-imported"},
        )
        self.assertEqual(imported.status_code, 200, imported.content)
        reexported = self.client.get(
            f"/api/annotation-sets/{imported.json()['id']}/export"
        ).json()
        objects = reexported["documents"][0]["pages"][0]["objects"]
        self.assertEqual(len(objects), 1)
        self.assertEqual(objects[0]["bbox"], obj["bbox"])
        self.assertTrue(objects[0]["classification_confirmed"])
        self.assertTrue(reexported["identity_map"])


class MarkerGeometrySyncTests(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Marker sync")
        self.drawing = self.upload_sample(self.project["id"])
        self.sheet_id = self.drawing["sheets"][0]["id"]
        self.types = {row["code"]: row for row in self.client.get("/api/entity-types").json()}

    def test_moving_marker_translates_bbox_and_explicit_bbox_still_wins(self):
        door = self.json_post(
            f"/api/sheets/{self.sheet_id}/entities",
            {
                "entity_type_id": self.types["D01"]["id"],
                "x": 0.4,
                "y": 0.3,
                "bbox": [0.38, 0.28, 0.42, 0.32],
            },
        )
        self.assertEqual(door.status_code, 200, door.content)
        moved = self.json_patch(f"/api/entities/{door.json()['id']}", {"x": 0.45, "y": 0.35})
        self.assertEqual(moved.status_code, 200, moved.content)
        body = moved.json()
        self.assertAlmostEqual(body["x"], 0.45)
        self.assertAlmostEqual(body["y"], 0.35)
        self.assertEqual(
            [round(value, 4) for value in body["bbox"]],
            [0.43, 0.33, 0.47, 0.37],
        )
        explicit = self.json_patch(
            f"/api/entities/{door.json()['id']}",
            {"x": 0.5, "y": 0.5, "bbox": [0.49, 0.49, 0.51, 0.51]},
        )
        self.assertEqual(explicit.json()["bbox"], [0.49, 0.49, 0.51, 0.51])

    def test_marker_bbox_clamps_at_page_edge(self):
        door = self.json_post(
            f"/api/sheets/{self.sheet_id}/entities",
            {
                "entity_type_id": self.types["D01"]["id"],
                "x": 0.99,
                "y": 0.5,
                "bbox": [0.98, 0.48, 0.999, 0.52],
            },
        ).json()
        moved = self.json_patch(f"/api/entities/{door['id']}", {"x": 1.0, "y": 0.5})
        self.assertEqual(moved.status_code, 200, moved.content)
        bbox = moved.json()["bbox"]
        self.assertLessEqual(bbox[2], 1.0)
        self.assertGreater(bbox[2], bbox[0])
