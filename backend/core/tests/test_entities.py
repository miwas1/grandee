"""Milestone 2/3: normalised marker storage, rotation, edit, undo and redo."""
from __future__ import annotations

from core.models import Entity
from core.tests.base import GrandeeAPITestCase


class EntityAnnotationTests(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project()
        self.drawing = self.upload_sample(self.project["id"])
        self.sheets = self.drawing["sheets"]

    def test_marker_coordinates_are_normalised_and_stable(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.125, 0.75)
        self.assertEqual(marker["x"], 0.125)
        self.assertEqual(marker["y"], 0.75)
        self.assertEqual(marker["type_code"], "D01")
        self.assertEqual(marker["source"], "manual")
        self.assertEqual(marker["verification"], "unverified")
        self.assertTrue(marker["reference"])

        # Rotation and zoom are view concerns; stored coordinates do not move.
        self.json_patch(f"/api/sheets/{self.sheets[0]['id']}", {"rotation": 90})
        again = self.client.get(f"/api/sheets/{self.sheets[0]['id']}/entities").json()
        self.assertEqual(again[0]["x"], 0.125)
        self.assertEqual(again[0]["y"], 0.75)
        self.assertEqual(again[0]["id"], marker["id"])

        self.json_patch(f"/api/sheets/{self.sheets[0]['id']}", {"rotation": 0})
        moved = self.json_patch(f"/api/entities/{marker['id']}", {"x": 0.2, "y": 0.3})
        self.assertEqual(moved.status_code, 200, moved.content)
        self.assertEqual(moved.json()["x"], 0.2)

    def test_invalid_coordinates_rejected(self):
        types = self.entity_types()
        response = self.json_post(
            f"/api/sheets/{self.sheets[0]['id']}/entities",
            {"entity_type_id": types["D01"]["id"], "x": 1.4, "y": 0.2},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("normalised", response.json()["detail"])

    def test_delete_then_undo_and_redo(self):
        marker = self.mark(self.sheets[0]["id"], "W01", 0.4, 0.4)
        deleted = self.client.delete(f"/api/entities/{marker['id']}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(Entity.objects.count(), 0)

        undo = self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        self.assertEqual(undo.status_code, 200, undo.content)
        restored = Entity.objects.get(id=marker["id"])
        self.assertEqual((restored.x, restored.y), (0.4, 0.4))

        redo = self.client.post(f"/api/projects/{self.project['id']}/history/redo")
        self.assertEqual(redo.status_code, 200, redo.content)
        self.assertFalse(Entity.objects.filter(id=marker["id"]).exists())

    def test_move_undo_restores_position(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1)
        self.json_patch(f"/api/entities/{marker['id']}", {"x": 0.9, "y": 0.8})
        self.assertEqual(Entity.objects.get(id=marker["id"]).x, 0.9)
        self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        restored = Entity.objects.get(id=marker["id"])
        self.assertAlmostEqual(restored.x, 0.1)
        self.assertAlmostEqual(restored.y, 0.1)

    def test_new_edit_clears_redo_branch(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1)
        self.client.delete(f"/api/entities/{marker['id']}")
        self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        # A fresh edit invalidates the redo branch.
        self.mark(self.sheets[0]["id"], "W01", 0.6, 0.6)
        redo = self.client.post(f"/api/projects/{self.project['id']}/history/redo")
        self.assertEqual(redo.status_code, 409)

    def test_entity_can_be_classified_and_verified(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.3, 0.3)
        types = self.entity_types()
        response = self.json_patch(
            f"/api/entities/{marker['id']}",
            {"entity_type_id": types["W01"]["id"], "verification": "verified"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload["type_code"], "W01")
        self.assertEqual(payload["verification"], "verified")

    def test_wall_polyline_requires_two_points(self):
        types = self.entity_types()
        one = self.json_post(
            f"/api/sheets/{self.sheets[0]['id']}/entities",
            {"entity_type_id": types["WALL"]["id"], "points": [[0.1, 0.1]]},
        )
        self.assertEqual(one.status_code, 400)
        two = self.json_post(
            f"/api/sheets/{self.sheets[0]['id']}/entities",
            {"entity_type_id": types["WALL"]["id"], "points": [[0.1, 0.1], [0.5, 0.1]]},
        )
        self.assertEqual(two.status_code, 200, two.content)
        self.assertEqual(len(two.json()["points"]), 2)
