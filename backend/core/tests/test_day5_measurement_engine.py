"""Day 5 measurement engine: mandatory acceptance tests 1-8 plus engine unit tests.

Synthetic, independently verifiable arithmetic fixtures only (no detection
accuracy is implied).
"""
from __future__ import annotations

from decimal import Decimal

from django.test import SimpleTestCase

from core.measurement import deductions, expressions, formulas, graph, junctions, profile, rooms, units
from core.measurement.units import Quantity
from core.models import (
    DeductionApproval,
    Measurement,
    MeasurementAdjustment,
    MeasurementRevision,
    MeasurementSnapshot,
    OpeningHost,
    WallJunction,
)
from core.services import measurement_service as ms
from core.services import measurement_setup as setup
from core.services.measurement_service import MeasurementServiceError
from core.tests.day5_measure_fixtures import MeasureBase, confirmed

D = Decimal


class EngineUnitTests(SimpleTestCase):
    def test_units_and_conversions_are_exact(self):
        self.assertEqual(units.convert(D("3000"), "mm", "m"), D("3"))
        self.assertEqual(units.convert(D("1890000"), "mm2", "m2"), D("1.89"))
        self.assertEqual((Quantity("6", "m") * Quantity("3000", "mm")).value, D("18"))
        self.assertEqual((Quantity("6", "m") * Quantity("3", "m") * Quantity("0.225", "m")).unit, "m3")
        with self.assertRaises(units.UnitError):
            units.convert(D("1"), "m", "m2")
        with self.assertRaises(units.UnitError):
            Quantity("1", "m") + Quantity("1", "m2")
        with self.assertRaises(units.UnitError):
            units.normalise_unit("ft")

    def test_restricted_expressions_refuse_code(self):
        for text in ("__import__('os').system('x')", "a.b", "a/b", "a**b", "[a]", "a if b else c", "f(a)", "a < b"):
            with self.assertRaises(expressions.ExpressionError, msg=text):
                expressions.parse_text(text)
        tree = expressions.parse_text("(length + adj) * height")
        self.assertEqual(expressions.input_names(tree), ["length", "adj", "height"])
        result = expressions.evaluate(tree, {"length": Quantity("6", "m"), "adj": Quantity("-0.1", "m"), "height": Quantity("3", "m")})
        self.assertEqual(result.value.value, D("17.7"))
        pending = expressions.evaluate(tree, {"length": Quantity("6", "m"), "adj": Quantity("0", "m"), "height": None})
        self.assertIsNone(pending.value)
        self.assertEqual(pending.missing, ["height"])
        with self.assertRaises(expressions.ExpressionError):
            expressions.validate({"op": "pow", "args": []})

    def test_formula_registry_versions_and_pending(self):
        formula = formulas.get("wall.gross_area", 1)
        self.assertEqual(formula.key, "wall.gross_area@1")
        result = formulas.evaluate(formula, {"length": Quantity("6", "m"), "height": Quantity("3", "m")})
        self.assertEqual((result.status, result.gross), ("calculated", D("18")))
        result = formulas.evaluate(formula, {"length": Quantity("6", "m")})
        self.assertEqual((result.status, result.gross, result.missing), ("pending", None, ["height"]))

    def test_graph_cycles_and_order(self):
        g = graph.DependencyGraph([("b", "a"), ("c", "b")])
        self.assertEqual(g.order(["c", "a", "b"]), ["a", "b", "c"])
        self.assertEqual(g.downstream(["a"]), ["b", "c"])
        with self.assertRaises(graph.CycleError):
            g.add_edge("a", "c")
        with self.assertRaises(graph.CycleError):
            g.add_edge("a", "a")

    def test_deduction_rules(self):
        self.assertEqual(deductions.area(D("0.9"), D("2.1")), D("1.89"))
        with self.assertRaises(deductions.DeductionError):
            deductions.assert_not_duplicate(["opening:x"], "opening:x")
        with self.assertRaises(deductions.DeductionError):
            deductions.assert_within_gross(D("18"), D("18.01"))
        deductions.assert_within_gross(D("18"), D("18"))
        boxes = [
            deductions.ElevationBox("door", 0.5, 1.4, 0.0, 2.1),
            deductions.ElevationBox("window", 1.2, 2.4, 0.9, 2.1),
            deductions.ElevationBox("high", 0.6, 1.0, 2.2, 2.6),
        ]
        self.assertEqual(deductions.overlapping(boxes), [("door", "window")])

    def test_junction_adjustments(self):
        walls = [
            {"id": "w1", "points": [(0, 0), (100, 0)]},
            {"id": "w2", "points": [(0, 0), (0, 100)]},
            {"id": "w3", "points": [(50, 0), (50, 80)]},
        ]
        found = junctions.detect(walls)
        kinds = sorted(j["kind"] for j in found)
        self.assertEqual(kinds, ["l_corner", "t_junction"])
        thick = {w: {"thickness_m": D("0.2"), "thickness_confirmed": True} for w in ("w1", "w2", "w3")}
        adj = junctions.adjustments(thick, found)
        self.assertEqual(adj["w3"]["centreline"], D("-0.1"))  # stem stops at the through wall face
        self.assertEqual(adj["w1"]["centreline"], D("0"))  # L corner centrelines meet once
        self.assertEqual((adj["w1"]["a"], adj["w1"]["b"]), (D("-0.3"), D("0.1")))
        thick["w2"]["thickness_confirmed"] = False
        pending = junctions.adjustments(thick, found)
        self.assertTrue(pending["w1"]["pending"])

    def test_room_quantities_with_holes(self):
        outer = rooms.rectangle(5, 4)
        column = rooms.Hole(ring=rooms.parse_ring([[1, 1], [1.4, 1], [1.4, 1.4], [1, 1.4]]), kind="column")
        void = rooms.Hole(ring=rooms.parse_ring([[3, 2], [4, 2], [4, 3], [3, 3]]), kind="void")
        q = rooms.quantities(outer, [column, void], [D("0.9")])
        self.assertEqual(q.gross_floor_area, D("20"))
        self.assertEqual(q.holes_area, D("1.16"))
        self.assertEqual(q.net_floor_area, D("18.84"))
        self.assertEqual(q.skirting_gross, D("19.6"))  # 18 + column 1.6; void takes no skirting
        self.assertEqual(q.skirting_net, D("18.7"))
        with self.assertRaises(rooms.RoomGeometryError):
            rooms.quantities(outer, [rooms.Hole(ring=rooms.parse_ring([[4, 3], [6, 3], [6, 5], [4, 5]]), kind="void")], [])
        inner = rooms.offset_inward([(0, 0), (100, 0), (100, 50), (0, 50)], [5, 5, 5, 5])
        self.assertEqual([tuple(round(v, 6) for v in p) for p in inner], [(5, 5), (95, 5), (95, 45), (5, 45)])

    def test_profile_validation_and_besmm4_extension(self):
        rules = profile.validate_rules({"blockwork": {"deduction_threshold_m2": "0.5", "rounding": {"places": 2}}})
        self.assertEqual(rules["blockwork"]["deduction_threshold_m2"], "0.5")
        with self.assertRaises(profile.ProfileError):
            profile.validate_rules({"blockwork": {"exec": "x"}})
        with self.assertRaises(profile.ProfileError):
            profile.validate_rules({"blockwork": {"description_template": "{__class__}"}})
        with self.assertRaises(profile.ProfileError):
            profile.STANDARD_PROVIDERS["besmm4"].rules()


class AcceptanceTests(MeasureBase):
    def classify(self, **data):
        return setup.classify_wall(self.wall, {
            "position": "internal", "material": "Sandcrete blockwork", "material_confirmed": True,
            "thickness_m": "0.225", "thickness_confirmed": True, **data,
        }, by="QS")

    def blockwork(self) -> Measurement:
        return Measurement.objects.get(wall_run=self.wall, work_item="blockwork")

    def approve_all(self, m: Measurement):
        for adj in m.adjustments.filter(status="proposed"):
            ms.approve_adjustment(adj, by="QS")
        return Measurement.objects.get(pk=m.pk)

    def test_1_wall_gross_area(self):
        self.standard_wall()
        self.classify()
        m = self.blockwork()
        self.assertEqual(m.gross, D("18"))
        self.assertEqual(m.unit, "m2")
        self.assertEqual(m.formula_id, "wall.gross_area_adjusted")
        self.assertEqual(m.formula_version, 1)
        inputs = {i.name: i for i in m.inputs.all()}
        self.assertEqual(inputs["length"].value, D("6"))
        self.assertEqual(inputs["height"].value, D("3"))
        self.assertEqual(inputs["junction_adjustment"].value, D("0"))
        self.assertEqual(inputs["length"].source_kind, "wall_run")
        # Deductions are proposed, never applied before approval.
        self.assertEqual(m.adjustments.filter(status="proposed").count(), 3)
        self.assertEqual(m.net, D("18"))
        self.assertEqual(m.projected_net, D("13.23"))
        self.assertIn("Gross = 18", m.explanation)

    def test_2_opening_deductions(self):
        self.standard_wall()
        self.classify()
        m = self.approve_all(self.blockwork())
        door = m.adjustments.get(occurrence_id=self.door["id"])
        windows = m.adjustments.exclude(occurrence_id=self.door["id"])
        self.assertEqual(door.quantity, D("1.89"))
        self.assertEqual(sum(w.quantity for w in windows), D("2.88"))
        self.assertEqual(m.deductions, D("4.77"))
        self.assertEqual(m.net, D("13.23"))
        self.assertEqual(m.rounded_net, D("13.23"))
        self.assertEqual(DeductionApproval.objects.filter(adjustment__measurement=m, action="approve").count(), 3)

    def test_3_recalculation_after_door_width_change(self):
        self.standard_wall()
        self.classify()
        m = self.approve_all(self.blockwork())
        attrs = {"width_m": confirmed("1.000"), "height_m": confirmed("2.100")}
        response = self.json_patch(f"/api/entities/{self.door['id']}", {"attributes": attrs})
        self.assertEqual(response.status_code, 200, response.content)
        m.refresh_from_db()
        door = m.adjustments.get(occurrence_id=self.door["id"])
        # A resized opening returns its approval to review; the change is visible as a projection.
        self.assertEqual(door.status, "proposed")
        self.assertEqual(door.quantity, D("2.1"))
        self.assertEqual(m.projected_net, D("13.02"))
        self.assertTrue(DeductionApproval.objects.filter(adjustment=door, action="invalidate").exists())
        ms.approve_adjustment(door, by="QS")
        m.refresh_from_db()
        self.assertEqual(m.net, D("13.02"))
        self.assertTrue(MeasurementRevision.objects.filter(measurement=m, action="recalculate").exists())

    def test_3b_modify_deduction_in_measurement_sheet(self):
        self.standard_wall()
        self.classify()
        m = self.approve_all(self.blockwork())
        door = m.adjustments.get(occurrence_id=self.door["id"])
        with self.assertRaises(MeasurementServiceError):
            ms.modify_adjustment(door, {"width": "1.0"}, by="QS")  # reason required
        ms.modify_adjustment(door, {"width": "1.0", "reason": "Site check: 1000 mm leaf"}, by="QS", approve=True)
        m.refresh_from_db()
        self.assertEqual(m.net, D("13.02"))
        self.assertEqual(m.status, Measurement.Status.MANUALLY_ADJUSTED)

    def test_4_two_confirmed_finish_faces(self):
        self.standard_wall()
        self.classify(position="internal")
        faces = list(Measurement.objects.filter(wall_run=self.wall, work_item="internal_plaster").order_by("face"))
        self.assertEqual([f.face for f in faces], ["a", "b"])
        nets = [self.approve_all(f).net for f in faces]
        self.assertEqual(nets, [D("13.23"), D("13.23")])
        self.assertEqual(sum(nets), D("26.46"))
        # One physical door: its deduction exists once per face measurement, still one occurrence.
        self.assertEqual(self.door_count(), 1)
        self.assertEqual(MeasurementAdjustment.objects.filter(occurrence_id=self.door["id"], measurement__work_item="internal_plaster").count(), 2)
        self.assertEqual(OpeningHost.objects.filter(occurrence_id=self.door["id"]).count(), 1)
        # External face finish is not generated for an internal wall (no automatic doubling).
        self.assertFalse(Measurement.objects.filter(wall_run=self.wall, work_item="external_render").exists())

    def test_5_room_measurements(self):
        self.standard_wall()
        room = setup.create_room_boundary(
            self.wall.sheet.drawing.project,
            {"name": "Bedroom 1", "sheet_id": self.sheet_id, "length": "5", "width": "4", "confirm": True,
             "adjacent_wall_run_ids": [str(self.wall.id)]},
            by="QS",
        )
        floor = Measurement.objects.get(room_boundary_id=room["id"], work_item="floor_finish")
        perimeter = Measurement.objects.get(room_boundary_id=room["id"], work_item="room_perimeter")
        skirting = Measurement.objects.get(room_boundary_id=room["id"], work_item="skirting")
        self.assertEqual(floor.net, D("20"))
        self.assertEqual(perimeter.net, D("18"))
        # Only the door is proposed as a skirting interruption; ordinary windows are not deducted.
        proposals = list(skirting.adjustments.all())
        self.assertEqual([str(p.occurrence_id) for p in proposals], [self.door["id"]])
        self.assertEqual(proposals[0].quantity, D("0.9"))
        ms.approve_adjustment(proposals[0], by="QS")
        skirting.refresh_from_db()
        self.assertEqual(skirting.net, D("17.1"))
        self.assertFalse(Measurement.objects.filter(room_boundary_id=room["id"], work_item="ceiling_finish").exists())

    def test_6_missing_height_is_pending_not_zero(self):
        self.standard_wall()
        self.classify()
        m = self.blockwork()
        self.assertEqual(m.net, D("18"))
        setup.classify_wall(self.wall, {"height_m": None}, by="QS")
        m.refresh_from_db()
        self.assertEqual(m.status, Measurement.Status.PENDING_MEASUREMENT)
        self.assertIsNone(m.gross)
        self.assertIsNone(m.net)
        self.assertIsNone(m.rounded_net)
        self.assertIn("height", m.missing_inputs)
        self.assertIn("pending", m.explanation)
        with self.assertRaises(MeasurementServiceError):
            ms.verify_measurement(m, by="QS")

    def test_7_negative_duplicate_units_and_cycles_rejected(self):
        self.standard_wall()
        self.classify()
        m = self.blockwork()
        # Duplicate deduction of the same physical door in the same measurement.
        with self.assertRaises(MeasurementServiceError) as ctx:
            ms.add_adjustment(m, {"kind": "deduction", "rule": "opening", "occurrence_id": self.door["id"], "width": "0.9",
                                  "height": "2.1", "reason": "again"}, by="QS")
        self.assertEqual(ctx.exception.code, "duplicate")
        # A deduction larger than the gross quantity.
        big = ms.add_adjustment(m, {"kind": "deduction", "quantity": "18.5", "reason": "test oversize"}, by="QS")
        with self.assertRaises(MeasurementServiceError) as ctx:
            ms.approve_adjustment(MeasurementAdjustment.objects.get(id=big["id"]), by="QS")
        self.assertEqual(ctx.exception.code, "exceeds_gross")
        m.refresh_from_db()
        self.assertEqual(m.net, D("18"))
        # Incompatible units: a length adjustment on an area measurement.
        with self.assertRaises(MeasurementServiceError) as ctx:
            ms.add_adjustment(m, {"kind": "addition", "quantity": "2", "unit": "m", "reason": "x"}, by="QS")
        self.assertEqual(ctx.exception.code, "incompatible_units")
        # Incompatible units inside a formula: the result is conflicting, never a number.
        project = m.project
        bad = ms.create_custom_measurement(project, {
            "label": "Bad", "unit": "m2", "formula": "a + b",
            "inputs": [{"name": "a", "value": "1", "unit": "m", "note": "test"}, {"name": "b", "value": "1", "unit": "m2", "note": "test"}],
        }, by="QS")
        self.assertEqual(bad.status, Measurement.Status.CONFLICTING)
        self.assertIsNone(bad.net)
        # Circular dependencies.
        first = ms.create_custom_measurement(project, {
            "label": "First", "unit": "m2", "formula": "x * 2",
            "inputs": [{"name": "x", "measurement_id": str(m.id)}],
        }, by="QS")
        self.assertEqual(first.net, D("36"))
        second = ms.create_custom_measurement(project, {
            "label": "Second", "unit": "m2", "formula": "y + 0",
            "inputs": [{"name": "y", "measurement_id": str(first.id)}],
        }, by="QS")
        with self.assertRaises(MeasurementServiceError) as ctx:
            ms.update_custom_measurement(first, {"formula": "z * 2", "inputs": [{"name": "z", "measurement_id": str(second.id)}]}, by="QS")
        self.assertEqual(ctx.exception.code, "circular_dependency")
        first.refresh_from_db()
        self.assertEqual(first.net, D("36"))  # rolled back
        # Formula injection never executes.
        with self.assertRaises(MeasurementServiceError):
            ms.create_custom_measurement(project, {"label": "Evil", "unit": "m2", "formula": "__import__('os').getcwd()", "inputs": []})

    def test_8_revision_invalidation_preserves_issued_snapshots(self):
        self.standard_wall()
        self.classify()
        m = self.approve_all(self.blockwork())
        ms.verify_measurement(m, by="QS")
        m.refresh_from_db()
        self.assertEqual(m.status, Measurement.Status.VERIFIED)
        issue = ms.issue_snapshots(m.project, label="Draft issue 1", by="QS")
        snapshot = MeasurementSnapshot.objects.get(measurement=m, issue_ref=issue["issue_ref"])
        self.assertEqual(snapshot.payload["net"], "13.23")
        # Move the confirmed door on the drawing.
        response = self.json_patch(f"/api/entities/{self.door['id']}", {"x": 250 / 1190.55, "y": 330 / 841.89})
        self.assertEqual(response.status_code, 200, response.content)
        m.refresh_from_db()
        door = m.adjustments.get(occurrence_id=self.door["id"])
        self.assertEqual(door.status, "stale")
        self.assertIsNone(m.verified_at)
        self.assertEqual(m.status, Measurement.Status.PENDING_VERIFICATION)
        self.assertEqual(m.net, D("15.12"))  # the stale door no longer deducts until re-reviewed
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.payload["net"], "13.23")
        self.assertEqual(snapshot.payload["status"], "verified")
        # Re-confirming the host proposes the deduction again for approval.
        self.host(self.wall, self.door)
        ms.recalculate(m)
        door.refresh_from_db()
        self.assertEqual(door.status, "proposed")

    def test_junction_avoids_double_counting_at_t(self):
        self.standard_wall()
        self.classify()
        # A 4 m stem wall meeting the middle of the first wall at a T junction.
        stem, _e = self.wall_run([(246, 370), (318, 370)], length="4.000", height="3.000", label="W2")
        setup.classify_wall(stem, {"position": "internal", "material": "Sandcrete blockwork", "material_confirmed": True,
                                   "thickness_m": "0.150", "thickness_confirmed": True}, by="QS")
        result = setup.detect_junctions(stem.sheet, by="QS")
        kinds = [j["kind"] for j in result["junctions"]]
        self.assertIn("t_junction", kinds)
        stem_m = Measurement.objects.get(wall_run=stem, work_item="blockwork")
        self.assertTrue(any(i["code"] == "junction_unconfirmed" for i in stem_m.issues))
        with self.assertRaises(MeasurementServiceError):
            ms.verify_measurement(stem_m, by="QS")
        junction = WallJunction.objects.get(sheet_id=self.sheet_id, kind="t_junction")
        setup.review_junction(junction, status="confirmed", by="QS")
        stem_m.refresh_from_db()
        # Stem stops at the 225 mm wall face: (4 - 0.1125) x 3 = 11.6625 m2.
        self.assertEqual(stem_m.gross, D("11.6625"))
        self.assertEqual(stem_m.rounded_net, D("11.66"))
        face_a = Measurement.objects.get(wall_run=self.wall, work_item="internal_plaster", face="a")
        face_b = Measurement.objects.get(wall_run=self.wall, work_item="internal_plaster", face="b")
        # Exactly one face of the through wall is interrupted by the 150 mm stem.
        self.assertEqual(sorted([face_a.gross, face_b.gross]), [D("17.55"), D("18")])

    def test_unclassified_material_is_not_blockwork_and_thickness_never_inferred(self):
        self.standard_wall()
        setup.classify_wall(self.wall, {"position": "internal"}, by="QS")
        self.assertFalse(Measurement.objects.filter(wall_run=self.wall, work_item="blockwork").exists())
        unclassified = Measurement.objects.get(wall_run=self.wall, work_item="masonry_unclassified")
        self.assertTrue(any(i["code"] == "material_unclassified" for i in unclassified.issues))
        volume = ms.ensure_wall_measurements(self.wall, work_items=["wall_volume"])
        self.assertTrue(all(v.net is None for v in volume))  # default 0.100 thickness is unconfirmed
        setup.classify_wall(self.wall, {"material": "Sandcrete blockwork", "material_confirmed": True}, by="QS")
        unclassified.refresh_from_db()
        self.assertEqual(unclassified.status, Measurement.Status.SUPERSEDED)
        self.assertTrue(Measurement.objects.filter(wall_run=self.wall, work_item="blockwork").exists())

    def test_overlapping_openings_are_conflicting(self):
        self.standard_wall()
        overlap = self.opening("W01", 246, 362, "1.200", "1.200", "W09")
        self.host(self.wall, overlap)
        self.classify()
        m = self.blockwork()
        self.assertEqual(m.status, Measurement.Status.CONFLICTING)
        self.assertTrue(any(i["code"] == "overlapping_openings" for i in m.issues))

    def test_opening_spanning_two_walls_is_deducted_once(self):
        self.standard_wall()
        second, _e = self.wall_run([(246, 274), (246, 466)], label="W1-dup")
        setup.classify_wall(second, {"position": "internal", "material": "Sandcrete blockwork", "material_confirmed": True,
                                     "thickness_m": "0.225", "thickness_confirmed": True}, by="QS")
        self.host(second, self.door)
        self.classify()
        statuses = sorted(
            MeasurementAdjustment.objects.filter(occurrence_id=self.door["id"], measurement__work_item="blockwork").values_list("status", flat=True)
        )
        self.assertEqual(statuses, ["excluded", "proposed"])

    def test_variable_wall_heights(self):
        self.standard_wall()
        self.classify(height_segments=[{"length_m": "2", "height_m": "3"}, {"length_m": "4", "height_m": "2.7"}])
        m = self.blockwork()
        self.assertEqual(m.formula_id, "wall.gross_area_segments")
        self.assertEqual(m.gross, D("16.8"))
        self.classify(height_segments=[{"length_m": "2", "height_m": "3"}, {"length_m": "3", "height_m": "2.7"}])
        m.refresh_from_db()
        self.assertEqual(m.status, Measurement.Status.CONFLICTING)
