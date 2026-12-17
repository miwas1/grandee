"""Stage 4C: editable room topology, labels, adjacency, edits and versions."""
from __future__ import annotations

import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from core.models import Entity, RoomPlanVersion, WallRun
from core.tests.base import GrandeeAPITestCase
from grids.synthetic import Canvas, write_pdf

W, H = 595.0, 842.0


def nx(x_pt: float) -> float:
    return round(x_pt / W, 6)


def ny(y_pt: float) -> float:
    return round(y_pt / H, 6)


def pt(x_pt: float, y_pt: float) -> list[float]:
    return [nx(x_pt), ny(y_pt)]


def attr(value: str) -> dict:
    return {"value": value, "confirmed": True, "source": "user"}


def make_pdf(texts=()) -> bytes:
    canvas = Canvas(W, H)
    for x_pt, y_pt, text, size in texts:
        canvas.text(x_pt, y_pt, text, size)
    return write_pdf([canvas])


@override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=True, GRANDEE_ENABLE_TYPED_BOQ_LINKS=True)
class RoomTopologyBase(GrandeeAPITestCase):
    texts: tuple = ()

    def setUp(self):
        super().setUp()
        self.project = self.create_project("Room topology project")
        upload = SimpleUploadedFile(
            "rooms.pdf", make_pdf(self.texts), content_type="application/pdf"
        )
        response = self.client.post(
            f"/api/projects/{self.project['id']}/drawings", {"file": upload}
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.sheet = response.json()["sheets"][0]
        self.sheet_id = self.sheet["id"]
        self.json_patch(
            f"/api/sheets/{self.sheet_id}",
            {"sheet_number": "A101", "floor": "Ground Floor", "revision": "A"},
        )
        self.types = self.entity_types()

    def make_wall(self, points_pt, label="Wall", length_m="6.000", height_m="3.000"):
        payload = {
            "entity_type_id": self.types["WALL"]["id"],
            "points": [pt(x, y) for x, y in points_pt],
            "label": label,
        }
        wall = self.json_post(f"/api/sheets/{self.sheet_id}/entities", payload)
        self.assertEqual(wall.status_code, 200, wall.content)
        response = self.json_post(
            f"/api/sheets/{self.sheet_id}/wall-runs",
            {
                "source_entity_id": wall.json()["id"],
                "label": label,
                "length_m": length_m,
                "height_m": height_m,
                "confirmed": True,
                "confirmed_by": "QS",
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def make_door(self, x_pt, y_pt, span_pt):
        payload = {
            "entity_type_id": self.types["D01"]["id"],
            "x": nx(x_pt),
            "y": ny(y_pt),
            "tag": "D01",
            "bbox": [
                nx(min(p[0] for p in span_pt) - 5),
                ny(min(p[1] for p in span_pt) - 5),
                nx(max(p[0] for p in span_pt) + 5),
                ny(max(p[1] for p in span_pt) + 5),
            ],
            "attributes": {"opening_span": attr(json.dumps([pt(*p) for p in span_pt]))},
        }
        response = self.json_post(f"/api/sheets/{self.sheet_id}/entities", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def suggest(self, **payload):
        response = self.json_post(
            f"/api/sheets/{self.sheet_id}/room-proposals",
            {"region": [0.0, 0.0, 1.0, 1.0], **payload},
        )
        return response

    def outer_walls(self):
        return self.make_wall(
            [(100, 100), (500, 100), (500, 400), (100, 400), (100, 100)], "Outer"
        )

    def two_room_walls(self):
        outer = self.outer_walls()
        divider_bottom = self.make_wall([(300, 100), (300, 250)], "Divider lower")
        divider_top = self.make_wall([(300, 290), (300, 400)], "Divider upper")
        return outer, divider_bottom, divider_top


class RoomTopologyRecoveryTests(RoomTopologyBase):
    def test_two_rooms_separated_by_one_doorway(self):
        outer, divider_bottom, divider_top = self.two_room_walls()
        door = self.make_door(300, 270, [(300, 250), (300, 290)])
        before_entities = Entity.objects.count()
        before_walls = WallRun.objects.count()
        before_boq = self.boq(self.project["id"])
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(len(body["rooms"]), 2)
        self.assertEqual(len(body["temporary_closures"]), 1)
        closure = body["temporary_closures"][0]
        self.assertFalse(closure["billable"])
        self.assertEqual(closure["opening_occurrence_id"], door["id"])
        self.assertEqual(closure["kind"], "temporary_opening_closure")
        self.assertEqual(body["billable_closures"], [])
        self.assertEqual(body["counts"]["closures"], 1)
        for room in body["rooms"]:
            self.assertTrue(room["is_topology_preview"])
            self.assertIsNone(room["physical_floor_area_m2"])
            self.assertEqual(room["area_unit"], "pt^2")
            self.assertGreater(room["area_preview_pt2"], 0)
        # No occurrence, wall run, wall points or bill row changed.
        self.assertEqual(Entity.objects.count(), before_entities)
        self.assertEqual(WallRun.objects.count(), before_walls)
        self.assertEqual(self.boq(self.project["id"])["total"], before_boq["total"])
        for wall in (outer, divider_bottom, divider_top):
            stored = WallRun.objects.get(id=wall["id"])
            self.assertEqual(stored.points, wall["points"])
        # Exterior space is distinguished from rooms.
        self.assertGreaterEqual(len(body["exterior_spaces"]), 1)
        self.assertTrue(all(not row["is_room"] and row["space_type"] == "exterior" for row in body["exterior_spaces"]))
        self.assertTrue(any(room["touches_exterior"] for room in body["rooms"]))

    def test_open_plan_space_is_one_room(self):
        self.outer_walls()
        body = self.suggest().json()
        self.assertEqual(len(body["rooms"]), 1)
        self.assertEqual(body["temporary_closures"], [])
        self.assertEqual(body["rooms"][0]["has_holes"], False)
        self.assertTrue(body["rooms"][0]["touches_exterior"])

    def test_courtyard_holes_and_exterior(self):
        self.outer_walls()
        self.make_wall(
            [(250, 180), (350, 180), (350, 320), (250, 320), (250, 180)], "Courtyard"
        )
        body = self.suggest().json()
        self.assertEqual(len(body["rooms"]), 2)
        with_holes = [room for room in body["rooms"] if room["has_holes"]]
        without_holes = [room for room in body["rooms"] if not room["has_holes"]]
        self.assertEqual(len(with_holes), 1)
        self.assertEqual(len(without_holes), 1)
        self.assertGreaterEqual(len(with_holes[0]["holes"]), 1)
        self.assertTrue(with_holes[0]["touches_exterior"])
        self.assertFalse(without_holes[0]["touches_exterior"])
        self.assertGreaterEqual(len(body["exterior_spaces"]), 1)

    def test_incomplete_boundary_returns_repair_issues_with_locations(self):
        self.make_wall([(100, 100), (500, 100), (500, 400), (100, 400)], "Open top")
        body = self.suggest().json()
        self.assertEqual(body["rooms"], [])
        self.assertEqual(body["status"], "no_rooms")
        self.assertTrue(body["repair_issues"])
        dangles = [row for row in body["repair_issues"] if row["kind"] == "dangle"]
        self.assertTrue(dangles)
        for issue in body["repair_issues"]:
            self.assertTrue(issue["requires_repair"])
            self.assertIsNotNone(issue["repair_location"])
            self.assertIsNotNone(issue["focus_box"])
            self.assertTrue(0.0 <= issue["repair_location"][0] <= 1.0)
            self.assertTrue(0.0 <= issue["repair_location"][1] <= 1.0)
        self.assertTrue(any("no_enclosed_rooms" in warning for warning in body["warnings"]))

    def test_t_junction_snaps_local_endpoint_and_nodes_intersections(self):
        self.outer_walls()
        # Divider stops 2 pt short of the outer walls; within local snap tolerance.
        short = self.make_wall([(300, 102), (300, 398)], "Divider short")
        body = self.suggest().json()
        self.assertEqual(len(body["rooms"]), 2)
        self.assertGreaterEqual(len(body["snap_evidence"]), 2)
        self.assertTrue(all(row["max_move_pt"] <= 4.0 for row in body["snap_evidence"]))
        stored = WallRun.objects.get(id=short["id"])
        self.assertEqual(stored.points, short["points"])
        # Both rooms are adjacent to the divider, on opposite faces.
        adjacency = []
        for room in body["rooms"]:
            divider = next(
                row for row in room["wall_face_adjacency"] if row["wall_run_id"] == short["id"]
            )
            adjacency.append(divider["face_id"])
        self.assertEqual(sorted(adjacency), ["a", "b"])

    def test_snap_only_within_local_tolerance(self):
        self.outer_walls()
        self.make_wall([(300, 110), (300, 390)], "Divider far")
        body = self.suggest().json()
        self.assertLess(len(body["rooms"]), 2)
        self.assertTrue(body["repair_issues"])

    def test_opening_gap_only_closed_when_opening_evidence_exists(self):
        outer, divider_bottom, divider_top = self.two_room_walls()
        without_door = self.suggest().json()
        self.assertEqual(without_door["temporary_closures"], [])
        self.assertLess(len(without_door["rooms"]), 2)
        self.make_door(300, 270, [(300, 250), (300, 290)])
        with_door = self.suggest(refresh=True).json()
        self.assertEqual(len(with_door["temporary_closures"]), 1)
        self.assertEqual(len(with_door["rooms"]), 2)
        self.assertEqual(with_door["billable_closures"], [])

    def test_manual_edit_split_merge_and_undo(self):
        self.outer_walls()
        body = self.suggest().json()
        room_id = body["rooms"][0]["room_id"]
        run_id = body["run_id"]
        original_area = body["rooms"][0]["area_preview_pt2"]

        corrected = self.json_post(
            f"/api/room-proposals/{run_id}/rooms/{room_id}/correct",
            {"points": [pt(120, 120), pt(480, 120), pt(480, 380), pt(120, 380)]},
        )
        self.assertEqual(corrected.status_code, 200, corrected.content)
        room = corrected.json()["rooms"][0]
        self.assertEqual(room["manual_edits"], 1)
        self.assertLess(room["area_preview_pt2"], original_area)
        invalid = self.json_post(
            f"/api/room-proposals/{run_id}/rooms/{room_id}/correct",
            {"points": [pt(100, 100), pt(400, 400), pt(400, 100), pt(100, 400)]},
        )
        self.assertEqual(invalid.status_code, 400)

        split = self.json_post(
            f"/api/room-proposals/{run_id}/rooms/{room_id}/split",
            {"params": {"axis": "x", "fraction": 0.5}},
        )
        self.assertEqual(split.status_code, 200, split.content)
        split_rooms = split.json()["rooms"]
        self.assertEqual(len(split_rooms), 2)
        self.assertAlmostEqual(
            sum(row["area_preview_pt2"] for row in split_rooms),
            room["area_preview_pt2"],
            places=1,
        )
        other_id = next(row["room_id"] for row in split_rooms if row["room_id"] != room_id)
        merged = self.json_post(
            f"/api/room-proposals/{run_id}/rooms/{room_id}/merge",
            {"other_room_id": other_id},
        )
        self.assertEqual(merged.status_code, 200, merged.content)
        self.assertEqual(len(merged.json()["rooms"]), 1)
        self.assertAlmostEqual(
            merged.json()["rooms"][0]["area_preview_pt2"], room["area_preview_pt2"], places=1
        )
        # Undo merge, split and correction in order.
        undone = self.json_post(f"/api/room-proposals/{run_id}/undo", {})
        self.assertEqual(undone.status_code, 200, undone.content)
        self.assertEqual(len(undone.json()["rooms"]), 2)
        undone2 = self.json_post(f"/api/room-proposals/{run_id}/undo", {})
        self.assertEqual(len(undone2.json()["rooms"]), 1)
        undone3 = self.json_post(f"/api/room-proposals/{run_id}/undo", {})
        self.assertAlmostEqual(
            undone3.json()["rooms"][0]["area_preview_pt2"], original_area, places=1
        )

    def test_review_approve_version_rebuild_and_preserve_prior_version(self):
        self.outer_walls()
        body = self.suggest().json()
        run_id = body["run_id"]
        room_id = body["rooms"][0]["room_id"]
        # Approving without a confirmed room is refused.
        refused = self.json_post(
            f"/api/room-proposals/{run_id}/approve", {"approved_by": "QS"}
        )
        self.assertEqual(refused.status_code, 409)
        confirmed = self.json_post(
            f"/api/room-proposals/{run_id}/rooms/{room_id}/review",
            {"status": "confirmed", "reviewed_by": "QS"},
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        approved = self.json_post(
            f"/api/room-proposals/{run_id}/approve",
            {"approved_by": "QS", "note": "initial plan"},
        )
        self.assertEqual(approved.status_code, 200, approved.content)
        version = approved.json()["version"]
        self.assertEqual(version["version_number"], 1)
        self.assertEqual(len(version["rooms"]), 1)
        old_fingerprint = approved.json()["run"]["wall_geometry_fingerprint"]

        # Move/change wall geometry: add an internal divider and re-read the run.
        self.make_wall([(300, 100), (300, 400)], "New divider")
        rebuilt = self.client.get(f"/api/room-proposals/{run_id}")
        self.assertEqual(rebuilt.status_code, 200, rebuilt.content)
        rebuilt_body = rebuilt.json()
        self.assertTrue(rebuilt_body["rebuilt"])
        self.assertTrue(rebuilt_body["wall_geometry_changed"])
        self.assertNotEqual(rebuilt_body["wall_geometry_fingerprint"], old_fingerprint)
        self.assertEqual(len(rebuilt_body["rooms"]), 2)
        versions = rebuilt_body["approved_versions"]
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["version_number"], 1)
        self.assertEqual(len(versions[0]["rooms"]), 1)
        self.assertEqual(versions[0]["wall_geometry_fingerprint"], old_fingerprint)
        fetched = self.client.get(f"/api/room-plan-versions/{version['id']}")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json()["rooms"][0]["room_id"], room_id)

    def test_no_room_operation_changes_bill_or_creates_walls(self):
        outer, divider_bottom, divider_top = self.two_room_walls()
        self.make_door(300, 270, [(300, 250), (300, 290)])
        before_entities = Entity.objects.count()
        before_walls = WallRun.objects.count()
        before_boq = self.boq(self.project["id"])
        body = self.suggest().json()
        run_id = body["run_id"]
        room_id = body["rooms"][0]["room_id"]
        self.json_post(f"/api/room-proposals/{run_id}/rooms/{room_id}/rename", {"name": "Room 1"})
        self.json_post(
            f"/api/room-proposals/{run_id}/rooms/{room_id}/review", {"status": "confirmed"}
        )
        self.json_post(f"/api/room-proposals/{run_id}/approve", {"approved_by": "QS"})
        self.json_post(f"/api/room-proposals/{run_id}/rooms/{room_id}/split", {"params": {"axis": "x"}})
        self.assertEqual(Entity.objects.count(), before_entities)
        self.assertEqual(WallRun.objects.count(), before_walls)
        self.assertEqual(self.boq(self.project["id"])["total"], before_boq["total"])
        self.assertEqual(self.boq(self.project["id"])["sections"], before_boq["sections"])

    def test_feature_flag_off_and_status(self):
        response = self.client.get("/api/day4/status")
        self.assertTrue(response.json()["room_suggestions_enabled"])
        with override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=False):
            refused = self.suggest()
            self.assertEqual(refused.status_code, 409)
            self.assertFalse(self.client.get("/api/day4/status").json()["room_suggestions_enabled"])


@override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=True, GRANDEE_ENABLE_TYPED_BOQ_LINKS=True)
class RoomLabelTests(RoomTopologyBase):
    texts = (
        (250, 250, "LIVING", 8),
        (250, 225, "12.5 m2", 6),
        (400, 250, "KITCHEN", 8),
    )

    def test_single_and_multiple_absent_labels_and_manual_rename(self):
        self.outer_walls()
        self.make_wall([(300, 100), (300, 400)], "Divider")
        body = self.suggest().json()
        self.assertEqual(len(body["rooms"]), 2)
        names = sorted(room["name"] for room in body["rooms"])
        self.assertEqual(names, ["KITCHEN", "LIVING"])
        for room in body["rooms"]:
            self.assertEqual(room["name_status"], "single")
            self.assertNotIn("12.5 m2", [row["text"] for row in room["label_candidates"]])
        run_id = body["run_id"]
        room_id = body["rooms"][0]["room_id"]
        renamed = self.json_post(
            f"/api/room-proposals/{run_id}/rooms/{room_id}/rename", {"name": "DINING"}
        )
        self.assertEqual(renamed.status_code, 200, renamed.content)
        room = next(row for row in renamed.json()["rooms"] if row["room_id"] == room_id)
        self.assertEqual(room["name"], "DINING")
        self.assertEqual(room["name_status"], "manual")
        undone = self.json_post(f"/api/room-proposals/{run_id}/undo", {})
        room = next(row for row in undone.json()["rooms"] if row["room_id"] == room_id)
        self.assertNotEqual(room["name"], "DINING")


@override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=True, GRANDEE_ENABLE_TYPED_BOQ_LINKS=True)
class RoomAmbiguousLabelTests(RoomTopologyBase):
    texts = ((220, 250, "ROOM A", 8), (240, 220, "ROOM B", 8))

    def test_multiple_and_absent_labels_are_flagged(self):
        self.outer_walls()
        self.make_wall([(300, 100), (300, 400)], "Divider")
        body = self.suggest().json()
        self.assertEqual(len(body["rooms"]), 2)
        left = next(room for room in body["rooms"] if room["centroid"][0] < 0.5)
        right = next(room for room in body["rooms"] if room["centroid"][0] >= 0.5)
        self.assertEqual(left["name_status"], "multiple")
        self.assertEqual(left["name"], "")
        self.assertEqual(len(left["label_candidates"]), 2)
        self.assertEqual(right["name_status"], "absent")
        self.assertEqual(right["name"], "")
        self.assertEqual(right["label_candidates"], [])
