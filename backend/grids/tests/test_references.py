"""Day 2: coverage, reference grid generation, entity references and history."""
from __future__ import annotations

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from core.models import Entity
from core.tests.base import GrandeeAPITestCase
from grids import synthetic
from grids.detection.assignment import AxisLine, Family, SystemGeometry, assign_point, assign_polygon, assign_polyline, describe
from grids.detection.reference import ReferenceSettings, ref_label
from grids.models import GridAxis, GridReference, GridReferenceHistory, GridSystem, GridVersion

A3 = synthetic.A3


def square_grid(generated=False) -> SystemGeometry:
    """Letters A-D at y = 0, 100, 200, 300; numbers 1-4 at x = 0, 100, 200, 300."""
    letters = [AxisLine(f"L{i}", "ABCD"[i], -20, 100 * i, 320, 100 * i) for i in range(4)]
    numbers = [AxisLine(f"N{i}", str(i + 1), 100 * i, -20, 100 * i, 320) for i in range(4)]
    return SystemGeometry("s", [Family(letters, 0.0), Family(numbers, 90.0)], generated=generated)


def text(assignment, system):
    return describe(assignment, [[a.label for a in f.axes] for f in system.families], system.generated)


class AssignmentGeometryTests(SimpleTestCase):
    diag = 1000.0

    def test_point_in_bay_on_axis_and_on_intersection(self):
        g = square_grid()
        bay = assign_point(g, 150, 250, self.diag)
        self.assertEqual((bay.relation, text(bay, g)), ("in_bay", "Grid C-D/2-3"))
        self.assertEqual(bay.bays, [(2, 1)])
        on = assign_point(g, 150, 100.5, self.diag)
        self.assertEqual((on.relation, text(on, g)), ("on_axis", "Grid B/2-3"))
        self.assertEqual(sorted(on.bays), [(0, 1), (1, 1)])  # an axis touches two bays
        node = assign_point(g, 200, 200, self.diag)
        self.assertEqual((node.relation, text(node, g)), ("on_intersection", "Grid C/3"))

    def test_point_outside_grid(self):
        g = square_grid()
        out = assign_point(g, 150, 400, self.diag)
        self.assertTrue(out.outside)
        self.assertEqual(text(out, g), "Grid beyond D/2-3 (outside grid)")
        before = assign_point(g, -50, 50, self.diag)
        self.assertEqual(text(before, g), "Grid A-B/before 1 (outside grid)")

    def test_wall_along_axis_spanning_intervals(self):
        g = square_grid()
        wall = assign_polyline(g, [(40, 101), (290, 99)], self.diag)
        self.assertEqual(wall.relation, "along_axis")
        self.assertEqual(text(wall, g), "Axis B between 1 and 4")
        self.assertEqual(wall.endpoints[0][1]["state"], "between")
        # On the boundary between rows A-B and B-C, across three column bays.
        self.assertEqual(len(wall.bays), 6)

    def test_wall_between_axes_and_diagonal_and_partly_outside(self):
        g = square_grid()
        between = assign_polyline(g, [(110, 150), (280, 150)], self.diag)
        self.assertEqual((between.relation, text(between, g)), ("across_bays", "Grid B-C/2-4"))
        diagonal = assign_polyline(g, [(10, 10), (290, 290)], self.diag)
        self.assertTrue(diagonal.diagonal)
        self.assertEqual(text(diagonal, g), "Grid A-D/1-4 (diagonal)")
        self.assertIn((0, 0), diagonal.bays)
        self.assertIn((2, 2), diagonal.bays)
        partly = assign_polyline(g, [(150, 150), (150, 360)], self.diag)
        self.assertTrue(partly.partly_outside)
        self.assertIn("partly outside grid", text(partly, g))

    def test_polygon_occupied_bays_and_boundary_axes(self):
        g = square_grid()
        room = assign_polygon(g, [(100, 100), (300, 100), (300, 200), (100, 200)], self.diag)
        self.assertEqual(text(room, g), "Grid B-C/2-4")
        self.assertEqual(room.bays, [(1, 1), (1, 2)])
        self.assertEqual(len(room.boundary_axes), 4)

    def test_generated_grid_text_uses_ref_style(self):
        g = SystemGeometry("r", [
            Family([AxisLine(f"L{i}", f"REF-{'AB'[i]}", -20, 100 * i, 320, 100 * i, True) for i in range(2)], 0.0),
            Family([AxisLine(f"N{i}", f"REF-{i + 1}", 100 * i, -20, 100 * i, 320, True) for i in range(4)], 90.0),
        ], generated=True)
        wall = assign_polyline(g, [(0, 0), (300, 0)], self.diag)
        self.assertEqual(text(wall, g), "Axis REF-A between REF-1 and REF-4")
        point = assign_point(g, 250, 50, self.diag)
        self.assertEqual(text(point, g), "REF-A to REF-B/REF-3 to REF-4")

    def test_rotated_and_non_parallel_axes(self):
        # Axes rotated 30 degrees; a point between the second and third columns.
        import math

        c, s = math.cos(math.radians(30)), math.sin(math.radians(30))

        def rot(x, y):
            return (c * x - s * y, s * x + c * y)

        letters = [AxisLine(f"L{i}", "ABC"[i], *rot(-20, 100 * i), *rot(320, 100 * i)) for i in range(3)]
        numbers = [AxisLine(f"N{i}", str(i + 1), *rot(100 * i, -20), *rot(100 * i, 220)) for i in range(4)]
        g = SystemGeometry("r", [Family(letters, 30.0), Family(numbers, 120.0)])
        self.assertEqual(text(assign_point(g, *rot(150, 50), self.diag), g), "Grid A-B/2-3")

    def test_labels_and_settings(self):
        self.assertEqual([ref_label(i, "alpha") for i in (0, 7, 8, 23, 24)], ["REF-A", "REF-H", "REF-J", "REF-Z", "REF-AA"])
        self.assertEqual(ref_label(2, "numeric"), "REF-3")
        for bad in ({"mode": "bogus"}, {"label_across": "alpha"}, {"prefix": "GRID"}, {"max_axes": 1},
                    {"spacing_up_mm": -4}, {"extent": [0, 0, 0.01, 0.01]}, {"origin": [2, 0]}, {"unknown": 1}):
            with self.assertRaises(ValueError, msg=bad):
                ReferenceSettings.from_dict(bad)


class ReferenceAPIBase(GrandeeAPITestCase):
    def upload_pdf(self, data: bytes, name="sheet.pdf") -> dict:
        upload = SimpleUploadedFile(name, data, content_type="application/pdf")
        response = self.client.post(f"/api/projects/{self.project['id']}/drawings", {"file": upload})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["sheets"][0]

    def mark_pt(self, sheet, code, x_pt, y_pt, width=A3[0], height=A3[1], **extra):
        return self.mark(sheet["id"], code, x_pt / width, y_pt / height, **extra)

    def trace(self, sheet, points_pt, code="WALL", width=A3[0], height=A3[1], **extra):
        types = self.entity_types()
        payload = {"entity_type_id": types[code]["id"], "points": [[x / width, y / height] for x, y in points_pt], **extra}
        response = self.json_post(f"/api/sheets/{sheet['id']}/entities", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def refs(self, entity_id) -> dict:
        response = self.client.get(f"/api/entities/{entity_id}/references")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def grid_text(self, entity_id) -> str:
        return self.refs(entity_id)["grid_text"]


class OriginalGridReferenceTests(ReferenceAPIBase):
    """The 'complete' synthetic sheet: letters A-F across x, numbers 1-5 up y."""

    def setUp(self):
        self.project = self.create_project()
        data, self.truth = synthetic.build("complete")
        self.sheet = self.upload_pdf(data)
        self.json_patch(f"/api/sheets/{self.sheet['id']}", {"sheet_number": "A101", "floor": "Ground Floor"})
        response = self.json_post(f"/api/sheets/{self.sheet['id']}/grids/detect", {})
        self.assertEqual(response.status_code, 200)
        self.system = response.json()["systems"][0]
        response = self.client.post(f"/api/grid-systems/{self.system['id']}/confirm")
        self.assertEqual(response.status_code, 200)
        section = self.json_post(f"/api/projects/{self.project['id']}/sections", {"title": "Doors"}).json()
        self.item = self.create_item(section["id"], rate="1000")

    def axis(self, label):
        return GridAxis.objects.get(sheet_id=self.sheet["id"], normalised_label=label, source="detected")

    def test_coverage_is_complete(self):
        data = self.client.get(f"/api/sheets/{self.sheet['id']}/grid-coverage").json()
        self.assertEqual(len(data["regions"]), 1)
        region = data["regions"][0]
        self.assertEqual(region["classification"], "complete", region)
        self.assertEqual(region["metrics"]["orientations"], 2)
        self.assertEqual(region["metrics"]["usable_axes"], 11)
        self.assertGreaterEqual(region["metrics"]["intersection_coverage"], 0.9)

    def test_point_linear_polygon_references(self):
        # Page x: A150 B246 C318 D414 E486 F606; page y: 1:190 2:274 3:382 4:466 5:550.
        door = self.mark_pt(self.sheet, "D01", 282, 320, boq_item_id=self.item["id"])
        window = self.mark_pt(self.sheet, "W01", 150, 230)
        node = self.mark_pt(self.sheet, "D01", 318, 382)
        outside = self.mark_pt(self.sheet, "D01", 100, 320)
        wall = self.trace(self.sheet, [(246, 382), (486, 382)])
        diagonal = self.trace(self.sheet, [(200, 200), (400, 500)])
        area = self.trace(self.sheet, [(246, 274), (414, 274), (414, 466), (246, 466)], code="AREA")
        self.assertEqual(self.grid_text(door["id"]), "Grid B-C/2-3")
        self.assertEqual(self.grid_text(window["id"]), "Grid A/1-2")
        self.assertEqual(self.grid_text(node["id"]), "Grid C/3")
        self.assertEqual(self.grid_text(outside["id"]), "Grid before A/2-3 (outside grid)")
        self.assertEqual(self.grid_text(wall["id"]), "Axis 3 between B and E")
        self.assertIn("(diagonal)", self.grid_text(diagonal["id"]))
        area_refs = self.refs(area["id"])
        self.assertEqual(area_refs["grid_text"], "Grid B-D/2-4")
        self.assertEqual(len(area_refs["primary"]["bays"]), 4)
        full = self.refs(door["id"])
        self.assertEqual(full["full_text"], "A101 | Ground Floor | Grid B-C/2-3")
        self.assertEqual(full["primary"]["source"], "original")
        wall_full = self.refs(wall["id"])["entity_text"]
        self.assertEqual(wall_full, f"A101 | Wall {wall['label']} | Axis 3 between B and E")
        # Structured relationships, not strings.
        ref = GridReference.objects.get(entity_id=door["id"], is_primary=True)
        self.assertEqual({ref.a_start.display_label, ref.a_end.display_label, ref.b_start.display_label, ref.b_end.display_label}, {"B", "C", "2", "3"})

    def test_rename_and_move_axis_updates_and_flags_references(self):
        door = self.mark_pt(self.sheet, "D01", 282, 320, boq_item_id=self.item["id"])
        far = self.mark_pt(self.sheet, "D01", 550, 500, boq_item_id=self.item["id"])
        wall = self.trace(self.sheet, [(246, 382), (486, 382)])
        before_boq = self.boq(self.project["id"])["sections"][0]["items"][0]
        coords = Entity.objects.get(id=door["id"]).x, Entity.objects.get(id=door["id"]).y

        c = self.axis("C")
        self.json_patch(f"/api/grid-axes/{c.id}", {"locked": False})
        response = self.json_patch(f"/api/grid-axes/{c.id}", {"label": "C1"})
        self.assertEqual(response.status_code, 200, response.content)
        door_refs = self.refs(door["id"])
        self.assertEqual(door_refs["grid_text"], "Grid B-C1/2-3")
        self.assertEqual(door_refs["status"], "review")
        self.assertIn("renamed to C1", door_refs["primary"]["review_reason"])
        self.assertEqual(door_refs["history"][0]["display"], "Grid B-C/2-3")
        self.assertEqual(self.refs(far["id"])["status"], "current")  # not affected

        three = self.axis("3")
        self.json_patch(f"/api/grid-axes/{three.id}", {"locked": False})
        self.json_patch(f"/api/grid-axes/{three.id}", {"translate": [0, 0.02]})
        wall_refs = self.refs(wall["id"])
        self.assertNotIn("Axis 3", wall_refs["grid_text"])
        self.assertEqual(wall_refs["status"], "review")

        entity = Entity.objects.get(id=door["id"])
        self.assertEqual((entity.x, entity.y), coords)
        after_boq = self.boq(self.project["id"])["sections"][0]["items"][0]
        for key in ("effective_quantity", "amount", "linked_count"):
            self.assertEqual(before_boq[key], after_boq[key])
        self.assertEqual(after_boq["references"]["review"], 1)

        # Undo both grid edits: references return to what was accepted.
        self.client.post(f"/api/sheets/{self.sheet['id']}/grids/undo")
        self.client.post(f"/api/sheets/{self.sheet['id']}/grids/undo")
        self.client.post(f"/api/sheets/{self.sheet['id']}/grids/undo")
        self.assertEqual(self.refs(wall["id"])["grid_text"], "Axis 3 between B and E")
        self.assertEqual(self.refs(wall["id"])["status"], "current")
        self.assertGreaterEqual(GridVersion.objects.filter(sheet_id=self.sheet["id"]).count(), 5)
        versions = self.client.get(f"/api/sheets/{self.sheet['id']}/grid-versions").json()
        self.assertEqual(versions[0]["number"], len(versions))
        self.assertTrue(any("renamed to C1" in v["action"] for v in versions))

    def test_accepting_reviews(self):
        door = self.mark_pt(self.sheet, "D01", 282, 320, boq_item_id=self.item["id"])
        c = self.axis("C")
        self.json_patch(f"/api/grid-axes/{c.id}", {"locked": False})
        self.json_patch(f"/api/grid-axes/{c.id}", {"label": "CC"})
        self.assertEqual(self.refs(door["id"])["status"], "review")
        response = self.client.post(f"/api/items/{self.item['id']}/references/accept")
        self.assertEqual(response.json()["accepted"], 1)
        self.assertEqual(self.refs(door["id"])["status"], "current")
        self.assertEqual(self.client.post("/api/grid-references/00000000-0000-0000-0000-000000000000/accept").status_code, 404)

    def test_marker_move_updates_reference_without_review(self):
        door = self.mark_pt(self.sheet, "D01", 282, 320)
        self.json_patch(f"/api/entities/{door['id']}", {"x": 450 / A3[0], "y": 420 / A3[1]})
        refs = self.refs(door["id"])
        self.assertEqual(refs["grid_text"], "Grid D-E/3-4")
        self.assertEqual(refs["status"], "current")
        self.assertEqual(refs["history"][0]["display"], "Grid B-C/2-3")

    def test_item_references_and_issue_freeze(self):
        door = self.mark_pt(self.sheet, "D01", 282, 320, boq_item_id=self.item["id"])
        data = self.client.get(f"/api/items/{self.item['id']}/references").json()
        row = data["entities"][0]
        self.assertEqual(row["drawing_number"], "A101")
        self.assertEqual(row["floor"], "Ground Floor")
        self.assertEqual(row["quantity"], "1")
        self.assertTrue(row["primary"]["highlight_axis_ids"])
        self.assertEqual(row["focus_box"][0], door["x"])
        issue = self.json_post(f"/api/projects/{self.project['id']}/reference-issues", {"title": "Tender"}).json()
        self.assertEqual(issue["rows"][0]["grid_reference"], "Grid B-C/2-3")
        c = self.axis("C")
        self.json_patch(f"/api/grid-axes/{c.id}", {"locked": False})
        self.json_patch(f"/api/grid-axes/{c.id}", {"label": "Q"})
        frozen = self.client.get(f"/api/reference-issues/{issue['id']}").json()
        self.assertEqual(frozen["rows"][0]["grid_reference"], "Grid B-C/2-3")
        self.assertEqual(self.grid_text(door["id"]), "Grid B-Q/2-3")

    def test_export_includes_grid_references(self):
        import io

        from openpyxl import load_workbook

        self.mark_pt(self.sheet, "D01", 282, 320, boq_item_id=self.item["id"])
        self.json_post(f"/api/projects/{self.project['id']}/reference-issues", {})
        response = self.client.get(f"/api/projects/{self.project['id']}/export.xlsx")
        wb = load_workbook(io.BytesIO(response.content))
        refs = wb["References"]
        headers = [refs.cell(row=1, column=c).value for c in range(1, 23)]
        for header in ("Drawing reference", "Drawing revision", "Floor", "Grid reference", "Entity ID",
                       "Reference source", "Entity verification", "Reference status"):
            self.assertIn(header, headers)
        row = {headers[c - 1]: refs.cell(row=2, column=c).value for c in range(1, 23)}
        self.assertEqual(row["Grid reference"], "Grid B-C/2-3")
        self.assertEqual(row["Full reference"], "A101 | Ground Floor | Grid B-C/2-3")
        self.assertEqual(row["Reference source"], "Original grid")
        self.assertEqual(row["Floor"], "Ground Floor")
        boq = wb["BOQ"]
        values = [boq.cell(row=r, column=14).value for r in range(1, boq.max_row + 1)]
        self.assertIn("A101 Grid B-C/2-3", values)
        self.assertEqual(wb["Issued references"].cell(row=2, column=12).value, "Grid B-C/2-3")


class GeneratedGridTests(ReferenceAPIBase):
    """The demo sheet has no grid: walls at x = 80/360/640 pt and y = 120/450 pt."""

    W, H = 792.0, 600.0

    def setUp(self):
        self.project = self.create_project()
        drawing = self.upload_sample(self.project["id"])
        self.sheet = drawing["sheets"][0]

    def generate(self, settings=None, status=200):
        response = self.json_post(f"/api/sheets/{self.sheet['id']}/reference-grids", {"settings": settings})
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def test_coverage_none_then_generate_from_walls(self):
        coverage = self.client.get(f"/api/sheets/{self.sheet['id']}/grid-coverage").json()
        self.assertEqual(coverage["regions"][0]["classification"], "none")
        self.assertIn("Generate", coverage["regions"][0]["recommendation"])
        data = self.generate()
        systems = [s for s in data["systems"] if s["source"] == "generated"]
        self.assertEqual(len(systems), 1)
        axes = systems[0]["axes"]
        labels = sorted(a["label"] for a in axes)
        self.assertEqual(labels, ["REF-1", "REF-2", "REF-3", "REF-A", "REF-B"])
        self.assertTrue(all(a["source"] == "generated" and a["basis"] == "wall_alignment" for a in axes))
        xs = sorted(round(a["start"][0] * self.W) for a in axes if a["label"][4:].isdigit())
        self.assertEqual(xs, [80, 360, 640])
        door = self.mark_pt(self.sheet, "D01", 220, 300, self.W, self.H)
        self.assertEqual(self.grid_text(door["id"]), "REF-A to REF-B/REF-1 to REF-2")
        self.assertEqual(self.refs(door["id"])["primary"]["source"], "generated")

    def test_generated_labels_keep_ref_prefix_and_detection_keeps_them(self):
        data = self.generate()
        axis = next(a for s in data["systems"] for a in s["axes"] if a["label"] == "REF-2")
        response = self.json_patch(f"/api/grid-axes/{axis['id']}", {"label": "C"})
        self.assertEqual(response.json()["label"], "REF-C")
        self.json_post(f"/api/sheets/{self.sheet['id']}/grids/detect", {})
        self.assertEqual(GridAxis.objects.filter(sheet_id=self.sheet["id"], source="generated").count(), 5)

    def test_uniform_and_configured_generation(self):
        data = self.generate({"mode": "uniform", "count_across": 6, "count_up": 3, "label_across": "alpha", "label_up": "numeric"})
        axes = [a for s in data["systems"] if s["source"] == "generated" for a in s["axes"]]
        self.assertEqual(len(axes), 9)
        self.assertTrue(all(a["basis"] == "uniform" for a in axes))
        self.assertIn("REF-F", {a["label"] for a in axes})
        self.assertIn("REF-3", {a["label"] for a in axes})
        # Regeneration replaces the previous reference grid rather than stacking.
        data = self.generate({"mode": "uniform", "spacing_across_mm": 50, "count_across": 4, "count_up": 2, "origin": [0.1, 0.2]})
        generated = [s for s in data["systems"] if s["source"] == "generated"]
        self.assertEqual(len(generated), 1)
        across = sorted(a["start"][0] for a in generated[0]["axes"] if a["label"][4:].isdigit())
        self.assertAlmostEqual(across[0], 0.1, places=3)
        self.assertAlmostEqual((across[1] - across[0]) * self.W, 50 / 25.4 * 72, places=1)

    def test_failure_paths(self):
        self.generate({"mode": "bogus"}, status=400)
        self.generate({"prefix": "GRID"}, status=400)
        self.generate({"region_index": 5}, status=400)
        data = self.generate()
        system = next(s for s in data["systems"] if s["source"] == "generated")
        axis = system["axes"][0]
        self.json_patch(f"/api/grid-axes/{axis['id']}", {"locked": True})
        self.generate(status=409)
        self.assertEqual(self.client.delete(f"/api/grid-systems/{system['id']}").status_code, 409)
        self.json_patch(f"/api/grid-axes/{axis['id']}", {"locked": False})
        self.assertEqual(self.client.delete(f"/api/grid-systems/{system['id']}").status_code, 200)
        self.assertFalse(GridSystem.objects.filter(id=system["id"]).exists())
        self.client.post(f"/api/sheets/{self.sheet['id']}/grids/undo")
        self.assertTrue(GridSystem.objects.filter(id=system["id"]).exists())

    def test_override_requires_reason_and_changes_preference(self):
        coverage = self.client.get(f"/api/sheets/{self.sheet['id']}/grid-coverage").json()["regions"][0]
        response = self.json_patch(f"/api/grid-coverage/{coverage['id']}", {"override": "partial"})
        self.assertEqual(response.status_code, 400)
        response = self.json_patch(f"/api/grid-coverage/{coverage['id']}", {"override": "bogus", "reason": "x"})
        self.assertEqual(response.status_code, 400)
        response = self.json_patch(f"/api/grid-coverage/{coverage['id']}", {"override": "partial", "reason": "Grid on structural set"})
        self.assertEqual(response.json()["effective"], "partial")
        again = self.client.get(f"/api/sheets/{self.sheet['id']}/grid-coverage").json()["regions"][0]
        self.assertEqual(again["override"], "partial")  # kept across re-assessment

    def test_overlapping_original_and_generated_grids(self):
        self.generate()
        # Hand-draw an original grid over the left room: two letters and two numbers.
        sid = self.sheet["id"]
        system_id = None
        for start, end, label in (
            ([60 / self.W, 150 / self.H], [380 / self.W, 150 / self.H], "A"),
            ([60 / self.W, 400 / self.H], [380 / self.W, 400 / self.H], "B"),
            ([100 / self.W, 100 / self.H], [100 / self.W, 470 / self.H], "1"),
            ([300 / self.W, 100 / self.H], [300 / self.W, 470 / self.H], "2"),
        ):
            body = {"start": start, "end": end, "label": label, "system_id": system_id}
            response = self.json_post(f"/api/sheets/{sid}/grid-axes", body)
            self.assertEqual(response.status_code, 200, response.content)
            system_id = response.json()["system_id"]
        inside_both = self.mark_pt(self.sheet, "D01", 200, 300, self.W, self.H)
        only_ref = self.mark_pt(self.sheet, "D01", 500, 300, self.W, self.H)
        refs = self.refs(inside_both["id"])
        self.assertEqual(refs["grid_text"], "Grid A-B/1-2")  # original grid preferred
        self.assertEqual(refs["alternatives"][0]["grid_text"], "REF-A to REF-B/REF-1 to REF-2")
        self.assertEqual(self.refs(only_ref["id"])["primary"]["source"], "generated")

    def test_history_survives_entity_deletion(self):
        self.generate()
        door = self.mark_pt(self.sheet, "D01", 220, 300, self.W, self.H)
        axis = GridAxis.objects.get(sheet_id=self.sheet["id"], normalised_label="REF-2")
        self.json_patch(f"/api/grid-axes/{axis.id}", {"label": "REF-9"})
        self.client.delete(f"/api/entities/{door['id']}")
        self.assertTrue(GridReferenceHistory.objects.filter(entity_id=door["id"]).exists())


class GridDirectionAndManualFallbackTests(SimpleTestCase):
    diag = 1000.0

    def test_circular_mean_handles_direction_wraparound(self):
        from grids.references import _circular_mean_deg

        mean = _circular_mean_deg([0.15, 179.85])
        self.assertLess(mean, 1.0)
        self.assertAlmostEqual(min(mean, 180 - mean), 0.0, delta=0.05)

    def test_near_horizontal_axes_do_not_mark_horizontal_walls_diagonal(self):
        from types import SimpleNamespace

        from grids.references import system_geometry

        sheet = SimpleNamespace(width_pt=400.0, height_pt=400.0)
        system = SimpleNamespace(id="s1", is_generated=False)
        # Letters nearly horizontal, one drawn in the opposite direction
        # (0.15 deg and 179.85 deg) around y = 0, 100, 200.
        letters = [
            SimpleNamespace(
                id=f"L{i}",
                display_label="ABC"[i],
                verification="unverified",
                family=0,
                sort_order=i,
                is_generated=False,
                x0=0.0,
                y0=(100 * i) / 400.0,
                x1=1.0,
                y1=(100 * i + (0.0026 if i % 2 == 0 else -0.0026) * 400.0) / 400.0,
            )
            for i in range(3)
        ]
        numbers = [
            SimpleNamespace(
                id=f"N{i}",
                display_label=str(i + 1),
                verification="unverified",
                family=1,
                sort_order=i,
                is_generated=False,
                x0=(100 * i) / 400.0,
                y0=0.0,
                x1=(100 * i) / 400.0,
                y1=1.0,
            )
            for i in range(3)
        ]
        geometry = system_geometry(system, letters + numbers, sheet)
        self.assertIsNotNone(geometry)
        angle = geometry.families[0].angle
        self.assertTrue(min(angle, 180 - angle) < 1.0, angle)
        wall = assign_polyline(geometry, [(110, 150), (190, 150)], self.diag)
        self.assertFalse(wall.diagonal)
        self.assertIn("Grid B-C/2-3", text(wall, geometry))

    def test_segment_cells_samples_interior_only_for_exact_bay(self):
        g = square_grid()
        # Wall from axis 2 (x=100) to axis 3 (x=200), inside row B-C (y=150).
        wall = assign_polyline(g, [(100, 150), (200, 150)], self.diag)
        self.assertEqual(wall.bays, [(1, 1)])
        self.assertEqual(text(wall, g), "Grid B-C/2-3")

    def test_rotated_plan_local_frame_assignment_with_reversed_axis_directions(self):
        import math

        c, s = math.cos(math.radians(30)), math.sin(math.radians(30))

        def rot(x, y):
            return (c * x - s * y, s * x + c * y)

        letters = []
        for i in range(3):
            a, b = rot(-20, 100 * i), rot(320, 100 * i)
            if i % 2:
                a, b = b, a  # reversed direction must not flip the local frame
            letters.append(AxisLine(f"L{i}", "ABC"[i], *a, *b))
        numbers = [AxisLine(f"N{i}", str(i + 1), *rot(100 * i, -20), *rot(100 * i, 220)) for i in range(3)]
        g = SystemGeometry("r", [Family(letters, 30.0), Family(numbers, 120.0)])
        point = assign_point(g, *rot(150, 50), self.diag)
        self.assertEqual(text(point, g), "Grid A-B/2-3")
        self.assertFalse(point.outside)
        wall = assign_polyline(g, [rot(110, 50), rot(190, 50)], self.diag)
        self.assertEqual(text(wall, g), "Grid A-B/2-3")

    def test_border_check_respects_non_zero_cropbox_origin(self):
        from grids.detection.primitives import PageFrame, Segment
        from grids.detection.reference import _is_border

        frame = PageFrame(50.0, 40.0, 400.0, 300.0)
        edge = Segment(50.0, 80.0, 50.0, 320.0, source="vector")
        self.assertTrue(_is_border(edge, frame))
        outside = Segment(0.0, 80.0, 0.0, 320.0, source="vector")
        self.assertFalse(_is_border(outside, frame))
        top = Segment(100.0, 340.0, 300.0, 340.0, source="vector")
        self.assertTrue(_is_border(top, frame))


class ManualGridFallbackTests(ReferenceAPIBase):
    W, H = 792.0, 600.0

    def test_manual_axes_provide_references_when_detection_finds_no_grid(self):
        self.project = self.create_project("Manual reference")
        drawing = self.upload_sample(self.project["id"])
        sheet = drawing["sheets"][0]
        detected = self.json_post(f"/api/sheets/{sheet['id']}/grids/detect", {})
        self.assertEqual(detected.status_code, 200)
        self.assertEqual(detected.json()["systems"], [])

        system_id = None
        for start, end, label in (
            ([60 / self.W, 150 / self.H], [420 / self.W, 150 / self.H], "A"),
            ([60 / self.W, 400 / self.H], [420 / self.W, 400 / self.H], "B"),
            ([100 / self.W, 100 / self.H], [100 / self.W, 470 / self.H], "1"),
            ([300 / self.W, 100 / self.H], [300 / self.W, 470 / self.H], "2"),
        ):
            body = {"start": start, "end": end, "label": label, "system_id": system_id}
            response = self.json_post(f"/api/sheets/{sheet['id']}/grid-axes", body)
            self.assertEqual(response.status_code, 200, response.content)
            system_id = response.json()["system_id"]
        door = self.mark_pt(sheet, "D01", 200, 300, self.W, self.H)
        refs = self.refs(door["id"])
        self.assertEqual(refs["grid_text"], "Grid A-B/1-2")
        self.assertEqual(refs["primary"]["source"], "original")

    def test_delete_axis_undo_restores_derived_axis_link(self):
        self.project = self.create_project("Derived undo")
        data, _truth = synthetic.build("complete")
        sheet = self.upload_pdf(data)
        response = self.json_post(f"/api/sheets/{sheet['id']}/grids/detect", {})
        system = response.json()["systems"][0]
        self.assertEqual(self.client.post(f"/api/grid-systems/{system['id']}/confirm").status_code, 200)
        generated = self.json_post(f"/api/sheets/{sheet['id']}/reference-grids", {})
        self.assertEqual(generated.status_code, 200, generated.content)
        derived = GridAxis.objects.filter(sheet_id=sheet["id"], derived_from__isnull=False).first()
        self.assertIsNotNone(derived)
        original = derived.derived_from
        self.json_patch(f"/api/grid-axes/{original.id}", {"locked": False})
        self.assertEqual(self.client.delete(f"/api/grid-axes/{original.id}").status_code, 200)
        self.client.post(f"/api/sheets/{sheet['id']}/grids/undo")
        restored = GridAxis.objects.get(id=derived.id)
        self.assertEqual(restored.derived_from_id, original.id)


class ReferenceExtentTests(SimpleTestCase):
    def test_two_cropped_floor_extents_keep_their_axes_and_display_order(self):
        from grids.detection.primitives import PageFrame, PageGeometry
        from grids.detection.reference import generate_reference_grids

        frame = PageFrame(100, 200, 600, 400)
        page = PageGeometry(frame)
        for rotation in (0, 90, 180, 270):
            for rect in ([.05, .1, .4, .55], [.6, .15, .95, .75]):
                for across in ("numeric", "alpha"):
                    with self.subTest(rotation=rotation, rect=rect, across=across):
                        settings = ReferenceSettings.from_dict({
                            "mode": "uniform", "extent": rect, "display_rotation": rotation,
                            "label_across": across, "label_up": "alpha" if across == "numeric" else "numeric",
                        })
                        grid, = generate_reference_grids(page, settings)
                        self.assertEqual(frame.normalise_box(grid.region_box), rect)
                        axis = next(axis for axis in grid.axes if axis.family == "across")
                        self.assertEqual(axis.label, "REF-1" if across == "numeric" else "REF-A")
                        self.assertEqual(abs(axis.end[0] - axis.start[0]) < 1e-6, rotation in (0, 180))
                        for item in grid.axes:
                            for x, y in (item.start, item.end):
                                nx, ny = frame.normalise(x, y)
                                self.assertTrue(rect[0] <= nx <= rect[2] and rect[1] <= ny <= rect[3])
