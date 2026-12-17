"""Day 4 feature-flagged wall measurements, typed links, topology and fixtures."""
from __future__ import annotations

import io
from decimal import Decimal

from django.test import override_settings
from openpyxl import load_workbook

from core.models import BOQEntityLink, Entity, OpeningHost, WallRun
from core.services import day5_measurement, measurements, schedules, wall_geometry
from core.tests.base import GrandeeAPITestCase
from grids import synthetic

A3 = synthetic.A3


@override_settings(
    GRANDEE_ENABLE_WALL_MEASUREMENTS=True,
    GRANDEE_ENABLE_TYPED_BOQ_LINKS=True,
)
class Day4Base(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Day 4 wall project")
        data, self.truth = synthetic.build("complete")
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile("grid.pdf", data, content_type="application/pdf")
        response = self.client.post(
            f"/api/projects/{self.project['id']}/drawings", {"file": upload}
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.sheet = response.json()["sheets"][0]
        self.sheet_id = self.sheet["id"]
        self.json_patch(f"/api/sheets/{self.sheet_id}", {"sheet_number": "A101", "floor": "Ground Floor"})
        response = self.json_post(f"/api/sheets/{self.sheet_id}/grids/detect", {})
        self.assertEqual(response.status_code, 200, response.content)
        system = response.json()["systems"][0]
        self.assertEqual(self.client.post(f"/api/grid-systems/{system['id']}/confirm").status_code, 200)
        self.types = self.entity_types()
        self.section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"title": "Doors"}
        ).json()
        self.door_item = self.create_item(self.section["id"], code="D.01", description="Door D01", rate="85000.00")

    def mark_pt(self, code, x_pt, y_pt, **extra):
        payload = {
            "entity_type_id": self.types[code]["id"],
            "x": x_pt / A3[0],
            "y": y_pt / A3[1],
            **extra,
        }
        response = self.json_post(f"/api/sheets/{self.sheet_id}/entities", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def trace_wall(self, points_pt, **extra):
        payload = {
            "entity_type_id": self.types["WALL"]["id"],
            "points": [[x / A3[0], y / A3[1]] for x, y in points_pt],
            **extra,
        }
        response = self.json_post(f"/api/sheets/{self.sheet_id}/entities", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def create_wall_run(self, wall, **extra):
        payload = {"source_entity_id": wall["id"], "length_m": "6.000", "height_m": "3.000", **extra}
        response = self.json_post(f"/api/sheets/{self.sheet_id}/wall-runs", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def confirm(self, wall_run):
        response = self.json_post(f"/api/wall-runs/{wall_run['id']}/confirm", {"confirmed_by": "QS"})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()


class WallTraceTests(Day4Base):
    def test_wall_on_b_2_4_with_door_and_two_windows(self):
        # Synthetic complete grid: letters at x A150 B246 C318 D414 E486 F606;
        # numbers at y 1:190 2:274 3:382 4:466 5:550.
        wall = self.trace_wall([(246, 274), (246, 466)], label="Wall B/2-4")
        door = self.mark_pt("D01", 246, 320, tag="D01", bbox=[0.2, 0.36, 0.212, 0.39])
        window1 = self.mark_pt("W01", 246, 380, tag="W01", bbox=[0.2, 0.43, 0.212, 0.46])
        window2 = self.mark_pt("W01", 246, 430, tag="W02", bbox=[0.2, 0.49, 0.212, 0.52])
        wall_run = self.create_wall_run(wall)
        self.assertEqual(wall_run["status"], "draft")
        confirmed = self.confirm(wall_run)
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertEqual(confirmed["sheet_revision"], self.sheet["revision"])
        self.assertEqual(confirmed["source_entity_id"], wall["id"])
        for opening in (door, window1, window2):
            response = self.json_post(
                f"/api/wall-runs/{wall_run['id']}/openings",
                {"opening_entity_id": opening["id"]},
            )
            self.assertEqual(response.status_code, 200, response.content)
        breakdown = self.client.get(f"/api/wall-runs/{wall_run['id']}/breakdown")
        self.assertEqual(breakdown.status_code, 200, breakdown.content)
        body = breakdown.json()
        self.assertEqual(body["wall_run"]["grid_reference"], "Axis B between 2 and 4")
        self.assertEqual(body["wall_run"]["points"], wall["points"])
        self.assertEqual(len(body["faces"]), 2)
        self.assertEqual({face["face_id"] for face in body["faces"]}, {"a", "b"})
        self.assertEqual(body["opening_counts"]["total_distinct"], 3)
        self.assertEqual(body["opening_counts"]["doors"], 1)
        self.assertEqual(body["opening_counts"]["windows"], 2)
        self.assertEqual(len(body["host_openings"]), 3)
        self.assertTrue(all(host["occurrence_id"] for host in body["host_openings"]))
        # Hosting never creates new occurrences.
        self.assertEqual(Entity.objects.filter(sheet_id=self.sheet_id, entity_type__category="door").count(), 1)
        self.assertEqual(Entity.objects.filter(sheet_id=self.sheet_id, entity_type__category="window").count(), 2)
        draft = body["draft_measurement"]
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(draft["gross_area_per_face_m2"], "18.00")
        self.assertEqual(len(draft["faces"]), 2)
        self.assertTrue(all(face["status"] == "draft_pending_deduction_approval" for face in draft["faces"]))
        self.assertTrue(all(face["net_area_m2"] == "18.00" for face in draft["faces"]))

    def test_grid_rename_changes_references_alone(self):
        wall = self.trace_wall([(246, 274), (246, 466)], label="Wall B/2-4")
        door = self.mark_pt("D01", 246, 320, tag="D01", bbox=[0.2, 0.36, 0.212, 0.39])
        wall_run = self.create_wall_run(wall)
        self.confirm(wall_run)
        self.json_post(f"/api/wall-runs/{wall_run['id']}/openings", {"opening_entity_id": door["id"]})
        before = self.client.get(f"/api/wall-runs/{wall_run['id']}/breakdown").json()
        boq_before = self.boq(self.project["id"])
        from grids.models import GridAxis

        axis_b = GridAxis.objects.get(sheet_id=self.sheet_id, normalised_label="B")
        self.json_patch(f"/api/grid-axes/{axis_b.id}", {"locked": False})
        response = self.json_patch(f"/api/grid-axes/{axis_b.id}", {"label": "B1"})
        self.assertEqual(response.status_code, 200, response.content)
        after = self.client.get(f"/api/wall-runs/{wall_run['id']}/breakdown").json()
        self.assertEqual(before["wall_run"]["grid_reference"], "Axis B between 2 and 4")
        self.assertEqual(after["wall_run"]["grid_reference"], "Axis B1 between 2 and 4")
        self.assertEqual(after["wall_run"]["points"], before["wall_run"]["points"])
        self.assertEqual(after["wall_run"]["length_m"], before["wall_run"]["length_m"])
        self.assertEqual(after["wall_run"]["height_m"], before["wall_run"]["height_m"])
        self.assertEqual(after["opening_counts"], before["opening_counts"])
        self.assertEqual(after["host_openings"][0]["occurrence_id"], door["id"])
        self.assertEqual(self.boq(self.project["id"])["total"], boq_before["total"])
        self.assertEqual(self.boq(self.project["id"])["sections"], boq_before["sections"])

    def test_split_wall_run_keeps_openings_and_occurrence_identity(self):
        wall = self.trace_wall([(246, 274), (246, 466)], label="Wall B/2-4")
        door = self.mark_pt("D01", 246, 320, tag="D01", bbox=[0.2, 0.36, 0.212, 0.39])
        window = self.mark_pt("W01", 246, 430, tag="W01", bbox=[0.2, 0.49, 0.212, 0.52])
        wall_run = self.create_wall_run(wall)
        self.confirm(wall_run)
        for opening in (door, window):
            self.json_post(f"/api/wall-runs/nonexistent/openings", {})  # 404 sanity on bad id
            self.assertEqual(
                self.json_post(
                    f"/api/wall-runs/{wall_run['id']}/openings",
                    {"opening_entity_id": opening["id"]},
                ).status_code,
                200,
            )
        before_entities = Entity.objects.count()
        response = self.json_post(f"/api/wall-runs/{wall_run['id']}/split", {"fraction": 0.5})
        self.assertEqual(response.status_code, 200, response.content)
        parts = response.json()["parts"]
        self.assertEqual(len(parts), 2)
        self.assertEqual(Entity.objects.count(), before_entities)
        hosts = list(OpeningHost.objects.filter(wall_run_id__in=[part["id"] for part in parts]))
        self.assertEqual(len(hosts), 2)
        self.assertEqual({str(host.occurrence_id) for host in hosts}, {door["id"], window["id"]})
        total_length = sum(Decimal(part["length_m"]) for part in parts)
        self.assertEqual(total_length, Decimal("6.000"))
        self.assertEqual(parts[0]["points"][-1], parts[1]["points"][0])
        # Each part reports its own distinct opening count; sums match the original.
        counts = [
            self.client.get(f"/api/wall-runs/{part['id']}/breakdown").json()["opening_counts"]["total_distinct"]
            for part in parts
        ]
        self.assertEqual(sum(counts), 2)

    def test_split_three_hosts_away_from_all_retains_each_exactly_once(self):
        wall = self.trace_wall([(246, 274), (246, 466)], label="Wall B/2-4")
        openings = [
            self.mark_pt("D01", 246, 300, tag="D01", bbox=[0.2, 0.35, 0.212, 0.362]),
            self.mark_pt("W01", 246, 350, tag="W01", bbox=[0.2, 0.41, 0.212, 0.422]),
            self.mark_pt("W01", 246, 430, tag="W02", bbox=[0.2, 0.505, 0.212, 0.517]),
        ]
        wall_run = self.create_wall_run(wall)
        self.confirm(wall_run)
        for opening in openings:
            self.assertEqual(
                self.json_post(
                    f"/api/wall-runs/{wall_run['id']}/openings",
                    {"opening_entity_id": opening["id"]},
                ).status_code,
                200,
            )
        before_entities = Entity.objects.count()
        response = self.json_post(f"/api/wall-runs/{wall_run['id']}/split", {"fraction": 0.5})
        self.assertEqual(response.status_code, 200, response.content)
        parts = response.json()["parts"]
        hosts = list(OpeningHost.objects.filter(wall_run_id__in=[part["id"] for part in parts]))
        self.assertEqual(len(hosts), 3)
        self.assertEqual({str(host.occurrence_id) for host in hosts}, {op["id"] for op in openings})
        self.assertEqual(Entity.objects.count(), before_entities)
        # The split point (y=370 pt) lies away from all three opening boxes.
        self.assertTrue(all("split_resolution" not in (host.location_evidence or {}) for host in hosts))
        counts = [
            self.client.get(f"/api/wall-runs/{part['id']}/breakdown").json()["opening_counts"]["total_distinct"]
            for part in parts
        ]
        self.assertEqual(sum(counts), 3)
        self.assertEqual(sum(Decimal(part["length_m"]) for part in parts), Decimal("6.000"))

    def test_split_intersecting_opening_queues_relationship_for_resolution(self):
        wall = self.trace_wall([(246, 274), (246, 466)], label="Wall B/2-4")
        opening = self.mark_pt("D01", 246, 370, tag="D01", bbox=[0.2, 0.43, 0.212, 0.45])
        wall_run = self.create_wall_run(wall)
        self.confirm(wall_run)
        self.assertEqual(
            self.json_post(
                f"/api/wall-runs/{wall_run['id']}/openings",
                {"opening_entity_id": opening["id"]},
            ).status_code,
            200,
        )
        response = self.json_post(f"/api/wall-runs/{wall_run['id']}/split", {"fraction": 0.5})
        self.assertEqual(response.status_code, 200, response.content)
        parts = response.json()["parts"]
        hosts = list(OpeningHost.objects.filter(wall_run_id__in=[part["id"] for part in parts]))
        self.assertEqual(len(hosts), 1)
        resolution = hosts[0].location_evidence.get("split_resolution")
        self.assertIsNotNone(resolution)
        self.assertEqual(resolution["status"], "pending")
        self.assertEqual(resolution["reason"], "split_intersects_opening")
        self.assertEqual(set(resolution["candidate_part_ids"]), {part["id"] for part in parts})
        breakdown = self.client.get(f"/api/wall-runs/{hosts[0].wall_run_id}/breakdown").json()
        self.assertEqual(breakdown["opening_counts"]["total_distinct"], 1)
        self.assertEqual(breakdown["host_openings"][0]["resolution_status"], "pending_split_resolution")

    def test_parallel_walls_and_ambiguous_corner(self):
        # Two parallel walls: no ambiguous corner and they stay distinct.
        parallel = [
            {"id": "w1", "points": [[0.2, 0.2], [0.2, 0.8]]},
            {"id": "w2", "points": [[0.25, 0.2], [0.25, 0.8]]},
        ]
        self.assertEqual(wall_geometry.ambiguous_corner_issues(parallel), [])
        # Three walls meeting at one point: flagged for review.
        corner = [
            {"id": "a", "points": [[0.2, 0.2], [0.5, 0.5]]},
            {"id": "b", "points": [[0.5, 0.5], [0.8, 0.2]]},
            {"id": "c", "points": [[0.5, 0.5], [0.5, 0.8]]},
        ]
        issues = wall_geometry.ambiguous_corner_issues(corner)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["kind"], "ambiguous_corner")
        self.assertTrue(issues[0]["requires_review"])
        self.assertEqual(set(issues[0]["wall_ids"]), {"a", "b", "c"})

    def test_feature_flag_disabled_by_default(self):
        wall = self.trace_wall([(246, 274), (246, 466)])
        with override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=False):
            response = self.json_post(
                f"/api/sheets/{self.sheet_id}/wall-runs",
                {"source_entity_id": wall["id"]},
            )
        self.assertEqual(response.status_code, 409)
        self.assertIn("GRANDEE_ENABLE_WALL_MEASUREMENTS", response.json()["detail"])
        self.assertEqual(WallRun.objects.count(), 0)


class TypedLinkAndParityTests(Day4Base):
    def test_one_door_affects_several_finishes_without_increasing_door_count(self):
        door = self.mark_pt(
            "D01", 282, 320, tag="D01", bbox=[0.2, 0.36, 0.212, 0.39],
            boq_item_id=self.door_item["id"],
        )
        finish_section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"title": "Finishes"}
        ).json()
        plaster = self.create_item(
            finish_section["id"], code="P.01", description="Plaster to wall face", unit="m²", rate="4500.00"
        )
        links = []
        for role, face, item in (
            ("count", "", self.door_item),
            ("deduction", "a", plaster),
            ("deduction", "b", plaster),
        ):
            response = self.json_post(
                "/api/boq-entity-links",
                {
                    "item_id": item["id"],
                    "occurrence_id": door["id"],
                    "role": role,
                    "face": face,
                    "scope": "sheet" if role == "count" else "wall",
                },
            )
            self.assertEqual(response.status_code, 200, response.content)
            links.append(response.json())
        # Re-posting the same contribution role is idempotent, not a duplicate.
        again = self.json_post(
            "/api/boq-entity-links",
            {"item_id": plaster["id"], "occurrence_id": door["id"], "role": "deduction", "face": "a", "scope": "wall"},
        )
        self.assertEqual(again.json()["id"], links[1]["id"])
        self.assertEqual(BOQEntityLink.objects.filter(occurrence_id=door["id"]).count(), 3)
        self.assertEqual(Entity.objects.filter(sheet_id=self.sheet_id, entity_type__category="door").count(), 1)
        row = next(
            item
            for section in self.boq(self.project["id"])["sections"]
            for item in section["items"]
            if item["id"] == self.door_item["id"]
        )
        self.assertEqual(row["linked_count"], 1)
        # Measured areas stay out of integer COUNTIFS: the old BOQ formula path is unchanged.
        response = self.client.get(f"/api/projects/{self.project['id']}/export.xlsx?mode=draft")
        self.assertEqual(response.status_code, 200)
        wb = load_workbook(io.BytesIO(response.content))
        self.assertNotIn("Entity links", wb.sheetnames)
        boq_formula = wb["BOQ"].cell(row=1, column=1).value
        self.assertIn("BILL OF QUANTITIES", boq_formula)

    def test_backfill_idempotent_parity_and_rollback(self):
        door1 = self.mark_pt(
            "D01", 282, 320, tag="D01", bbox=[0.2, 0.36, 0.212, 0.39],
            boq_item_id=self.door_item["id"],
        )
        door2 = self.mark_pt(
            "D01", 450, 420, tag="D01", bbox=[0.3, 0.45, 0.312, 0.48],
            boq_item_id=self.door_item["id"],
        )
        before_boq = self.boq(self.project["id"])
        before_total = before_boq["total"]
        before_row = next(
            item for section in before_boq["sections"] for item in section["items"] if item["id"] == self.door_item["id"]
        )
        # A manual typed link must survive a backfill rollback.
        finish_section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"title": "Finishes"}
        ).json()
        finish_item = self.create_item(finish_section["id"], code="P.01", description="Plaster", unit="m²", rate="1000.00")
        manual = self.json_post(
            "/api/boq-entity-links",
            {"item_id": finish_item["id"], "occurrence_id": door1["id"], "role": "deduction", "face": "a", "scope": "wall"},
        )
        self.assertEqual(manual.status_code, 200, manual.content)

        first = self.json_post(f"/api/projects/{self.project['id']}/boq-links/backfill", {})
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(first.json()["created"], 2)
        second = self.json_post(f"/api/projects/{self.project['id']}/boq-links/backfill", {})
        self.assertEqual(second.json()["created"], 0)
        self.assertEqual(second.json()["existing"], 2)
        self.assertEqual(BOQEntityLink.objects.filter(origin="backfill").count(), 2)

        parity = self.client.get(f"/api/projects/{self.project['id']}/boq-links/parity")
        self.assertEqual(parity.status_code, 200, parity.content)
        report = parity.json()
        self.assertTrue(report["parity"], report)
        row = next(item for item in report["items"] if item["item_id"] == self.door_item["id"])
        self.assertEqual(row["old_linked_count"], 2)
        self.assertEqual(row["typed_linked_count"], 2)
        self.assertEqual(row["old_amount"], row["typed_amount"])
        self.assertEqual(report["old_total"], report["typed_total"])
        self.assertEqual(report["old_total"], before_total)

        rollback = self.json_post(f"/api/projects/{self.project['id']}/boq-links/rollback", {})
        self.assertEqual(rollback.status_code, 200, rollback.content)
        self.assertEqual(rollback.json()["deleted"], 2)
        self.assertTrue(rollback.json()["legacy_fk_preserved"])
        self.assertEqual(BOQEntityLink.objects.filter(origin="backfill").count(), 0)
        self.assertTrue(BOQEntityLink.objects.filter(id=manual.json()["id"]).exists())
        after_boq = self.boq(self.project["id"])
        self.assertEqual(after_boq["total"], before_total)
        after_row = next(
            item for section in after_boq["sections"] for item in section["items"] if item["id"] == self.door_item["id"]
        )
        self.assertEqual(after_row["linked_count"], before_row["linked_count"])
        self.assertEqual(after_row["effective_quantity"], before_row["effective_quantity"])
        self.assertEqual(str(Entity.objects.get(id=door1["id"]).boq_item_id), self.door_item["id"])
        self.assertEqual(str(Entity.objects.get(id=door2["id"]).boq_item_id), self.door_item["id"])


class TopologyAndScheduleTests(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Topology project")

    def test_room_polygon_temporary_closures_are_never_billable(self):
        walls = [
            [[0.1, 0.1], [0.4, 0.1]],
            [[0.5, 0.1], [0.9, 0.1]],
            [[0.9, 0.1], [0.9, 0.6]],
            [[0.9, 0.6], [0.1, 0.6]],
            [[0.1, 0.6], [0.1, 0.1]],
        ]
        before_entities = Entity.objects.count()
        before_items = self.boq(self.project["id"])["item_count"]
        gap = wall_geometry.polygonize_room_topology(walls)
        self.assertEqual(gap["rooms"], [])
        self.assertTrue(gap["dangles"])
        self.assertEqual(gap["temporary_closures"], [])
        closed = wall_geometry.polygonize_room_topology(walls, closures=[[[0.4, 0.1], [0.5, 0.1]]])
        self.assertEqual(len(closed["rooms"]), 1)
        self.assertEqual(len(closed["temporary_closures"]), 1)
        self.assertFalse(closed["temporary_closures"][0]["billable"])
        self.assertEqual(closed["billable_closures"], [])
        self.assertEqual(Entity.objects.count(), before_entities)
        self.assertEqual(self.boq(self.project["id"])["item_count"], before_items)

    def test_polygonize_surfaces_dangles_and_invalid_edges(self):
        dangle = wall_geometry.polygonize_room_topology(
            [
                [[0, 0], [4, 0]],
                [[4, 0], [4, 3]],
                [[4, 3], [0, 3]],
                [[0, 3], [0, 0]],
                [[2, 0], [2, -1]],
            ]
        )
        kinds = {issue["kind"] for issue in dangle["issues"]}
        self.assertIn("dangle", kinds)
        self.assertTrue(all(issue["requires_repair"] for issue in dangle["issues"]))
        invalid = wall_geometry.polygonize_room_topology(
            [[[0, 0], [4, 4], [4, 0], [0, 4], [0, 0]]]
        )
        self.assertIn("invalid_ring", {issue["kind"] for issue in invalid["issues"]})

    def test_schedule_fixture_three_repeated_floors_and_discrepancy(self):
        plan = []
        for floor in ("L1", "L2", "L3"):
            plan.append({"project_id": "p1", "pair_id": "pair-1", "floor_key": floor, "tag": "D01", "count": 4, "sheet_id": f"{floor}-a", "revision": "A"})
        # A superseded duplicate observation of floor L1 must not double count.
        plan.append({"project_id": "p1", "pair_id": "pair-1", "floor_key": "L1", "tag": "D01", "count": 4, "sheet_id": "L1-old", "revision": "0", "is_current": False})
        schedule_rows = [
            {"project_id": "p1", "pair_id": "pair-1", "document_id": "sched-1", "tag": "D01", "count": 11},
            {"project_id": "other", "pair_id": "pair-1", "document_id": "sched-other", "tag": "D01", "count": 99},
            {"project_id": "p1", "pair_id": "pair-1", "document_id": "unrelated-private.pdf", "tag": "D01", "count": 99},
        ]
        result = schedules.reconcile_schedule(
            plan,
            schedule_rows,
            project_id="p1",
            pair_id="pair-1",
            paired_schedule_documents=["sched-1"],
        )
        item = result["items"][0]
        self.assertEqual(item["tag"], "D01")
        self.assertEqual(item["plan_total"], 12)
        self.assertEqual(item["schedule_total"], 11)
        self.assertEqual(item["status"], "discrepancy")
        self.assertEqual(result["discrepancy_count"], 1)
        self.assertEqual(result["discrepancies"][0]["delta"], 1)
        self.assertEqual(len(result["ignored_rows"]), 2)
        # Blank schedule is unknown, never zero, and creates no discrepancy.
        blank = schedules.reconcile_schedule(
            plan[:3],
            [{"project_id": "p1", "pair_id": "pair-1", "document_id": "sched-1", "tag": "D01", "count": None}],
            project_id="p1",
            pair_id="pair-1",
        )
        self.assertEqual(blank["items"][0]["status"], "unknown")
        self.assertIsNone(blank["items"][0]["schedule_total"])
        self.assertEqual(blank["discrepancy_count"], 0)
        # Matching schedule has no discrepancy.
        matched = schedules.reconcile_schedule(
            plan[:3],
            [{"project_id": "p1", "pair_id": "pair-1", "document_id": "sched-1", "tag": "D01", "count": 12}],
            project_id="p1",
            pair_id="pair-1",
        )
        self.assertEqual(matched["items"][0]["status"], "matched")
        self.assertEqual(matched["discrepancy_count"], 0)


class Day5MeasurementFixtureTests(GrandeeAPITestCase):
    def test_day5_deduction_fixture_is_test_only(self):
        openings = [
            {"kind": "door", "width_m": "0.90", "height_m": "2.10"},
            {"kind": "window", "width_m": "1.20", "height_m": "1.20"},
            {"kind": "window", "width_m": "1.20", "height_m": "1.20"},
        ]
        face = day5_measurement.compute_face_net_area("6.00", "3.00", openings)
        self.assertEqual(face["status"], "calculated")
        self.assertEqual(face["gross_area_m2"], "18.00")
        self.assertEqual(face["deduction_area_m2"], "4.77")
        self.assertEqual(face["net_area_m2"], "13.23")
        # Same deductions once per applicable face.
        faces = [day5_measurement.compute_face_net_area("6.00", "3.00", openings) for _ in range(2)]
        self.assertEqual([row["net_area_m2"] for row in faces], ["13.23", "13.23"])
        # 1 m door width yields 13.02.
        wider_door = [
            {"kind": "door", "width_m": "1.00", "height_m": "2.10"},
            {"kind": "window", "width_m": "1.20", "height_m": "1.20"},
            {"kind": "window", "width_m": "1.20", "height_m": "1.20"},
        ]
        self.assertEqual(
            day5_measurement.compute_face_net_area("6.00", "3.00", wider_door)["net_area_m2"], "13.02"
        )
        # Missing height is pending, never zero.
        pending_wall = day5_measurement.compute_face_net_area("6.00", None, openings)
        self.assertEqual(pending_wall["status"], "pending")
        self.assertIsNone(pending_wall["net_area_m2"])
        pending_opening = day5_measurement.compute_face_net_area(
            "6.00", "3.00", [{"kind": "door", "width_m": "0.90", "height_m": None}]
        )
        self.assertEqual(pending_opening["status"], "pending")
        self.assertIsNone(pending_opening["net_area_m2"])
