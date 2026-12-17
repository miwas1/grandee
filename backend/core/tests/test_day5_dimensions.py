"""Day 5: dimension evidence, extraction, calibration, measurement, association,
constraint graph, AI/OCR hooks — acceptance tests 1–8, 11 and 12 plus failure paths.
"""
from __future__ import annotations

import json
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings

from core.models import DimensionEvidence, MeasurementRevision, MeasurementSource, Project, ScaleCalibration
from core.services import calibration as cal_lib
from core.services import dimension_ai, dimension_graph
from core.services.dimension_text import parse_dimension_text, parse_scale_ratio
from core.tests.base import GrandeeAPITestCase
from core.tests.dimension_fixtures import PT_MM, anisotropic_sheet, dimensioned_plan, mixed_scale_sheet, mm_to_pt


class ParserTests(SimpleTestCase):
    """Acceptance 1 (text part): every required format, and the look-alikes."""

    def test_required_formats_normalise_to_mm(self):
        cases = {
            "3600": ("3600", None),
            "3,600": ("3600", None),
            "3600mm": ("3600", None),
            "3.6m": ("3600", None),
            "3.600": ("3600", None),
            "900 x 2100": ("900", "2100"),
            "1200 × 1500": ("1200", "1500"),
            "225mm": ("225", None),
            "150 mm": ("150", None),
        }
        for text, (first, second) in cases.items():
            parsed = parse_dimension_text(text)
            self.assertTrue(parsed.is_dimension, text)
            self.assertEqual(Decimal(parsed.values_mm[0]), Decimal(first), text)
            if second:
                self.assertEqual(parsed.kind, "dimension_pair", text)
                self.assertEqual(Decimal(parsed.values_mm[1]), Decimal(second), text)
        self.assertEqual(parse_dimension_text("3600").unit_source, "convention")
        self.assertEqual(parse_dimension_text("3600mm").unit_source, "explicit")
        self.assertIn("three_decimal_equivalent_readings", parse_dimension_text("3.600").flags)
        # A metres-convention drawing reads an unlabelled integer as metres.
        self.assertEqual(Decimal(parse_dimension_text("3", convention="m").values_mm[0]), Decimal("3000"))

    def test_look_alikes_are_not_dimensions(self):
        expected = {
            "A": "grid_label",
            "D01": "opening_reference",
            "W-02": "opening_reference",
            "A-101": "drawing_number",
            "G.01": "room_number",
            "RM 101": "room_number",
            "12/03/2026": "date",
            "1:100": "scale_ratio",
            "SCALE 1:50 @ A1": "scale_ratio",
            "+3.000": "elevation_level",
            "FFL +0.150": "elevation_level",
            "-0.450": "elevation_level",
            "12.5 m²": "area_annotation",
            "24 sqm": "area_annotation",
            "2 No.": "quantity_annotation",
            "x4": "quantity_annotation",
        }
        for text, category in expected.items():
            parsed = parse_dimension_text(text)
            self.assertFalse(parsed.is_dimension, text)
            self.assertEqual(parsed.category, category, text)

    def test_unknown_values_are_never_zero(self):
        for text in ("EQ", "VARIES", "TBC", "", "10'-6\"", "0"):
            parsed = parse_dimension_text(text)
            self.assertFalse(parsed.is_dimension, text)
            self.assertEqual(parsed.values_mm, [], text)
            self.assertIsNone(parsed.value_mm, text)
        small = parse_dimension_text("12")
        self.assertTrue(small.requires_geometry)

    def test_roles_and_scale_ratio(self):
        self.assertEqual(parse_dimension_text("CH 2700").role_hint, "ceiling_height")
        self.assertEqual(parse_dimension_text("F to F 3000").role_hint, "floor_to_floor_height")
        self.assertEqual(parse_dimension_text("225 THK").role_hint, "wall_thickness")
        self.assertEqual(parse_scale_ratio("1:100 @ A1"), {"denominator": 100, "paper": "A1"})
        self.assertIsNone(parse_scale_ratio("3600"))


class GraphUnitTests(SimpleTestCase):
    def _row(self, rid, value, start, end, status="confirmed", angle=0.0, inputs=None):
        return {
            "id": rid,
            "value_mm": value,
            "status": status,
            "angle_deg": angle,
            "span": {"start_pt": [start, 100.0], "end_pt": [end, 100.0]},
            "derivation": {"inputs": inputs} if inputs else {},
            "text": rid,
        }

    def test_derivation_preconditions(self):
        overall = self._row("O", 10000, 0, 100)
        a = self._row("A", 3000, 0, 30)
        c = self._row("C", 3000, 70, 100)
        result = dimension_graph.derive_missing_segment(overall, [a, c])
        self.assertEqual(result["value_mm"], Decimal("4000"))
        with self.assertRaises(dimension_graph.DerivationError) as ctx:
            dimension_graph.derive_missing_segment(overall, [self._row("A", 3000, 0, 30, status="proposed"), c])
        self.assertEqual(ctx.exception.reason, "component_not_confirmed")
        with self.assertRaises(dimension_graph.DerivationError) as ctx:
            dimension_graph.derive_missing_segment(overall, [a, self._row("B", 4000, 30, 70), c])
        self.assertEqual(ctx.exception.reason, "no_gap")
        with self.assertRaises(dimension_graph.DerivationError) as ctx:
            dimension_graph.derive_missing_segment(overall, [self._row("A", 3000, 0, 20), self._row("C", 3000, 80, 100), self._row("B", 1000, 40, 50)])
        self.assertEqual(ctx.exception.reason, "multiple_gaps")
        with self.assertRaises(dimension_graph.DerivationError) as ctx:
            dimension_graph.derive_missing_segment(overall, [a, self._row("C", 3000, 70, 100, angle=12.0)])
        self.assertEqual(ctx.exception.reason, "not_aligned")
        with self.assertRaises(dimension_graph.DerivationError) as ctx:
            dimension_graph.derive_missing_segment(self._row("O", 10000, 0, 100, status="proposed"), [a, c])
        self.assertEqual(ctx.exception.reason, "overall_not_confirmed")
        with self.assertRaises(dimension_graph.DerivationError) as ctx:
            dimension_graph.derive_missing_segment(overall, [self._row("A", 6000, 0, 30), self._row("C", 5000, 70, 100)])
        self.assertEqual(ctx.exception.reason, "inconsistent_chain")

    def test_cycle_prevention(self):
        rows = {
            "O": self._row("O", 10000, 0, 100),
            "A": self._row("A", 3000, 0, 30),
            "D": self._row("D", 4000, 30, 70, inputs=["O", "A", "M"]),
            "M": self._row("M", None, 70, 100, status="missing"),
        }
        self.assertTrue(dimension_graph.would_create_cycle("M", ["O", "D"], rows))
        self.assertTrue(dimension_graph.would_create_cycle("O", ["O", "A"], rows))
        self.assertFalse(dimension_graph.would_create_cycle("M", ["O", "A"], rows))
        with self.assertRaises(dimension_graph.DerivationError) as ctx:
            dimension_graph.derive_missing_segment(rows["O"], [rows["A"], rows["D"]], target=rows["M"], rows_by_id=rows)
        self.assertEqual(ctx.exception.reason, "circular_dependency")

    def test_chain_check(self):
        overall = self._row("O", 10000, 0, 100)
        self.assertEqual(dimension_graph.chain_check(overall, [self._row("A", 3000, 0, 30), self._row("B", 4000, 30, 70), self._row("C", 3000, 70, 100)])["status"], "consistent")
        bad = dimension_graph.chain_check(overall, [self._row("A", 3000, 0, 30), self._row("B", 4000, 30, 70), self._row("C", 3500, 70, 100)])
        self.assertEqual(bad["status"], "inconsistent")
        self.assertEqual(Decimal(bad["difference_mm"]), Decimal("500"))


class CalibrationUnitTests(SimpleTestCase):
    def _cand(self, value, length, direction="horizontal", group=None):
        return {"bounded": True, "length_pt": length, "value_mm": value, "direction": direction, "chain_key": group or f"g{value}{length}", "flags": [], "parse": {}, "span": {}}

    def test_robust_consensus_rejects_outlier_and_warns(self):
        s = 35.2778
        cands = [self._cand(3000, 3000 / s), self._cand(4000, 4000 / s), self._cand(6000, 6000 / s, "vertical"), self._cand(5000, 5000 / (s * 1.2))]
        result = cal_lib.auto_calibrate(cands)
        self.assertAlmostEqual(result["mm_per_pt_x"], s, places=3)
        self.assertEqual(len(result["rejected_references"]), 1)
        self.assertEqual(result["status"], "needs_confirmation")
        self.assertTrue(any(w["kind"] == "reference_disagreement" for w in result["warnings"]))

    def test_one_reference_blocks(self):
        result = cal_lib.auto_calibrate([self._cand(3000, 85.0)])
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reliability"], "unreliable")

    def test_generated_grid_references_are_ignored(self):
        cands = [dict(self._cand(3000, 85.0), generated_grid=True), dict(self._cand(4000, 113.4), generated_grid=True)]
        self.assertEqual(cal_lib.reference_rows(cands), [])

    def test_printed_scale_paper_validation(self):
        ok = cal_lib.printed_scale(100, paper="A3", width_pt=1190.55, height_pt=841.89)
        self.assertEqual(ok["validation"]["paper_check"], "matches_declared_paper")
        self.assertAlmostEqual(ok["mm_per_pt_x"], 100 * PT_MM, places=6)
        bad = cal_lib.printed_scale(100, paper="A1", width_pt=1190.55, height_pt=841.89)
        self.assertEqual(bad["status"], "blocked")
        self.assertIsNone(bad["mm_per_pt_x"])
        unknown = cal_lib.printed_scale(100, paper=None, width_pt=1190.55, height_pt=841.89)
        self.assertEqual(unknown["status"], "needs_confirmation")


@override_settings(GRANDEE_ENABLE_DIMENSIONS=True)
class DimensionAPIBase(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Day 5 dimensions")

    def upload_pdf(self, pdf: bytes, name="plan.pdf") -> dict:
        upload = SimpleUploadedFile(name, pdf, content_type="application/pdf")
        response = self.client.post(f"/api/projects/{self.project['id']}/drawings", {"file": upload, "title": name})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["sheets"][0]

    def extract(self, sheet, **payload):
        response = self.json_post(f"/api/sheets/{sheet['id']}/dimensions/extract", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def by_text(self, dims, text):
        rows = [d for d in dims if d["original_text"].replace(" ", "") == text.replace(" ", "")]
        self.assertTrue(rows, f"{text} not in {[d['original_text'] for d in dims]}")
        return rows

    def norm(self, sheet, x, y):
        return [x / sheet["width_pt"], y / sheet["height_pt"]]


class ExtractionAPITests(DimensionAPIBase):
    def test_flag_off_returns_404(self):
        pdf, _ = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        with override_settings(GRANDEE_ENABLE_DIMENSIONS=False):
            response = self.json_post(f"/api/sheets/{sheet['id']}/dimensions/extract", {})
            self.assertEqual(response.status_code, 404)
            self.assertFalse(self.client.get("/api/day5/status").json()["dimensions_enabled"])

    def test_acceptance_1_extract_and_normalise_explicit_dimensions(self):
        pdf, truth = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        result = self.extract(sheet)
        self.assertEqual(result["unit_convention"]["source"], "printed_note")
        dims = result["dimensions"]
        values = sorted(Decimal(d["value_mm"]) for d in dims if d["measurement_kind"] == "linear")
        self.assertEqual(values, sorted(Decimal(str(int(t["value_mm"]))) for t in truth["dimensions"]))
        overall = self.by_text(dims, "10000")[0]
        self.assertEqual(overall["role"], "overall")
        chain = [d for d in dims if d["chain_key"] and d["direction"] == "horizontal"]
        self.assertEqual(len(chain), 3)
        self.assertEqual(sorted(d["chain_index"] for d in chain), [0, 1, 2])
        middle = [d for d in chain if d["chain_index"] == 1][0]
        self.assertEqual(sorted(middle["span"]["shared_boundaries"]), ["end", "start"])
        for d in dims:
            if d["measurement_kind"] != "linear":
                continue
            self.assertEqual(d["source_kind"], "explicit_printed")
            self.assertEqual(d["status"], "proposed")
            self.assertEqual(len(d["text_box"]), 4)
            self.assertEqual(len(d["dimension_line"]), 2)
            # Two bounding positions; a shared witness line of the overall
            # dimension may coincide with a chain boundary.
            self.assertEqual(len({round(e["along_pt"], 1) for e in d["extension_lines"]}), 2)
            self.assertTrue(d["terminators"])
            self.assertTrue(d["span"]["bounded"])
            mm_per_pt = Decimal(d["value_mm"]) / Decimal(str(d["geometric_length_pt"]))
            self.assertLess(abs(float(mm_per_pt) - truth["mm_per_pt"]) / truth["mm_per_pt"], 0.001)
            self.assertEqual(len(d["sources"]), 1)
            self.assertEqual(d["revision_count"], 1)
        vertical = [d for d in dims if d["direction"] == "vertical"]
        self.assertEqual(sorted(Decimal(d["value_mm"]) for d in vertical), [Decimal("2400"), Decimal("3600")])
        pair = [d for d in dims if d["measurement_kind"] == "size_pair"][0]
        self.assertEqual((Decimal(pair["value_mm"]), Decimal(pair["secondary_value_mm"])), (Decimal("900"), Decimal("2100")))
        rejected = {row["text"].replace(" ", ""): row["category"] for row in result["rejected"]}
        self.assertEqual(rejected.get("1"), "grid_label")
        self.assertEqual(rejected.get("D01"), "opening_reference")
        self.assertEqual(rejected.get("FFL+0.150"), "elevation_level")
        self.assertEqual(rejected.get("12/03/2026"), "date")
        self.assertEqual(rejected.get("A-101"), "drawing_number")
        self.assertEqual(rejected.get("G.01"), "room_number")
        # Re-extraction is idempotent and keeps stable ids.
        again = self.extract(sheet)
        self.assertEqual({d["id"] for d in again["dimensions"]}, {d["id"] for d in dims})
        self.assertEqual(again["counts"]["created"], 0)

    def test_acceptance_4_rotated_drawing(self):
        pdf, truth = dimensioned_plan(rotate_deg=30.0)
        sheet = self.upload_pdf(pdf)
        dims = self.extract(sheet)["dimensions"]
        rotated = [d for d in dims if d["direction"] == "rotated" and d["span"].get("bounded")]
        self.assertEqual(len(rotated), 6)
        cal = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/auto", {}).json()
        self.assertEqual(cal["status"], "proposed")
        self.assertEqual(cal["reliability"], "reliable")
        error = abs(float(cal["mm_per_pt_x"]) - truth["mm_per_pt"]) / truth["mm_per_pt"]
        self.assertLess(error, 0.001)
        self.assertEqual(self.json_post(f"/api/calibrations/{cal['id']}/confirm", {"by": "QS"}).status_code, 200)
        # Measure the rotated 10 m outer wall face, then rotate the viewer: unchanged.
        import math

        rad = math.radians(30.0)
        cx, cy = 300.0, 260.0

        def rot(x, y):
            dx, dy = x - cx, y - cy
            return cx + dx * math.cos(rad) - dy * math.sin(rad), cy + dx * math.sin(rad) + dy * math.cos(rad)

        a = rot(200.0, 200.0)
        b = rot(200.0 + mm_to_pt(10000.0, 100.0), 200.0)
        measured = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "distance", "points": [self.norm(sheet, *a), self.norm(sheet, *b)]}).json()
        self.assertAlmostEqual(float(measured["value_mm"]), 10000.0, delta=10.0)
        self.json_patch(f"/api/sheets/{sheet['id']}", {"rotation": 90})
        reloaded = self.client.get(f"/api/dimensions/{measured['id']}").json()
        self.assertEqual(reloaded["points"], measured["points"])
        self.assertEqual(reloaded["value_mm"], measured["value_mm"])


class CalibrationAPITests(DimensionAPIBase):
    def test_acceptance_2_and_3_manual_6m_then_independent_check(self):
        pdf, truth = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        dims = self.extract(sheet)["dimensions"]
        x0, y0, x1, y1 = truth["plan_box_pt"]
        six_m = [self.norm(sheet, x0, y0), self.norm(sheet, x0, y1)]  # the 6 m gable
        preview = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/two-point", {"points": six_m, "distance": 6, "unit": "m", "preview_only": True}).json()
        self.assertLess(abs(preview["mm_per_pt"] - truth["mm_per_pt"]) / truth["mm_per_pt"], 0.0005)
        self.assertEqual(preview["equivalent_scale"], "1:100.0")
        self.assertEqual(ScaleCalibration.objects.count(), 0)  # preview persists nothing
        cal = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/two-point", {"points": six_m, "distance": 6, "unit": "m", "by": "QS"}).json()
        self.assertEqual(cal["status"], "proposed")
        self.assertFalse(cal["usable"])
        # Measurements are blocked until the calibration is confirmed.
        wall = [self.norm(sheet, x0, y0), self.norm(sheet, x1, y0)]
        blocked = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "distance", "points": wall}).json()
        self.assertEqual(blocked["status"], "blocked")
        self.assertIsNone(blocked["value_mm"])
        confirmed = self.json_post(f"/api/calibrations/{cal['id']}/confirm", {"by": "QS"}).json()
        self.assertTrue(confirmed["usable"])
        measured = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "distance", "points": wall}).json()
        self.assertAlmostEqual(float(measured["value_mm"]), 10000.0, delta=2.0)
        self.assertIn("calibration_unchecked", measured["flags"])
        # Acceptance 3: an independent printed dimension validates the scale.
        overall = self.by_text(dims, "10000")[0]
        checked = self.json_post(f"/api/calibrations/{cal['id']}/check", {"dimension_ids": [overall["id"]], "by": "QS"}).json()
        self.assertTrue(checked["results"][0]["passed"])
        self.assertLess(checked["results"][0]["abs_error_pct"], 0.1)
        self.assertEqual(checked["calibration"]["reliability"], "reliable")
        refreshed = self.client.get(f"/api/dimensions/{measured['id']}").json()
        self.assertNotIn("calibration_unchecked", refreshed["flags"])
        # A failing independent check withdraws reliability and blocks measurements.
        failing = self.json_post(f"/api/calibrations/{cal['id']}/check", {"manual": [{"points": wall, "distance": 9000, "unit": "mm"}]}).json()
        self.assertFalse(failing["results"][0]["passed"])
        self.assertEqual(failing["calibration"]["reliability"], "unreliable")
        after = self.client.get(f"/api/dimensions/{measured['id']}").json()
        self.assertEqual(after["status"], "blocked")
        self.assertIn("calibration_withdrawn", after["flags"])
        self.assertEqual(after["value_mm"], measured["value_mm"])  # value kept as evidence, but blocked

    def test_two_point_failure_paths(self):
        pdf, _ = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        url = f"/api/sheets/{sheet['id']}/calibrations/two-point"
        self.assertEqual(self.json_post(url, {"points": [[0.1, 0.1]], "distance": 6, "unit": "m"}).status_code, 400)
        self.assertEqual(self.json_post(url, {"points": [[0.1, 0.1], [0.2, 0.1]], "distance": 0, "unit": "m"}).status_code, 400)
        self.assertEqual(self.json_post(url, {"points": [[0.1, 0.1], [0.2, 0.1]], "distance": 6, "unit": "ft"}).status_code, 400)
        self.assertEqual(self.json_post(url, {"points": [[0.1, 0.1], [0.1000001, 0.1]], "distance": 6, "unit": "m"}).status_code, 400)
        self.assertEqual(self.json_post(url, {"points": [[0.1, 0.1], [2.0, 0.1]], "distance": 6, "unit": "m"}).status_code, 400)

    def test_auto_calibration_and_printed_scale(self):
        pdf, truth = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        self.extract(sheet)
        auto = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/auto", {}).json()
        self.assertEqual(auto["status"], "proposed")
        self.assertGreaterEqual(auto["validation"]["independent_references"], 2)
        self.assertLess(abs(float(auto["mm_per_pt_x"]) - truth["mm_per_pt"]) / truth["mm_per_pt"], 0.001)
        printed = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/printed-scale", {"scale": "1:100 @ A3"}).json()
        self.assertEqual(printed["validation"]["paper_check"], "matches_declared_paper")
        self.assertTrue(printed["check_results"])
        self.assertTrue(all(row["passed"] for row in printed["check_results"]))
        self.assertEqual(printed["reliability"], "reliable")
        wrong = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/printed-scale", {"scale": "1:100 @ A1"}).json()
        self.assertEqual(wrong["status"], "blocked")
        self.assertEqual(self.json_post(f"/api/calibrations/{wrong['id']}/confirm", {}).status_code, 409)
        self.assertEqual(self.json_post(f"/api/sheets/{sheet['id']}/calibrations/printed-scale", {"scale": "big"}).status_code, 400)

    def test_acceptance_5_mixed_scale_sheet(self):
        pdf, truth = mixed_scale_sheet()
        sheet = self.upload_pdf(pdf)
        self.extract(sheet)
        whole = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/auto", {}).json()
        self.assertEqual(whole["status"], "needs_confirmation")
        kinds = {w["kind"] for w in whole["warnings"]}
        self.assertIn("mixed_scale", kinds)
        plan = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/auto", {"region": truth["regions"]["plan"], "viewport_label": "Plan"}).json()
        detail = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/auto", {"region": truth["regions"]["detail"], "viewport_label": "Detail"}).json()
        for cal, key in ((plan, "plan"), (detail, "detail")):
            self.assertEqual(cal["status"], "proposed", cal["warnings"])
            self.assertLess(abs(float(cal["mm_per_pt_x"]) - truth["mm_per_pt"][key]) / truth["mm_per_pt"][key], 0.001)
            self.assertEqual(self.json_post(f"/api/calibrations/{cal['id']}/confirm", {}).status_code, 200)
        # 900 mm at 1:20 measured inside the detail viewport uses the detail scale.
        a, b = self.norm(sheet, 700.0, 300.0), self.norm(sheet, 700.0 + mm_to_pt(900.0, 20.0), 300.0)
        detail_m = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "distance", "points": [a, b]}).json()
        self.assertAlmostEqual(float(detail_m["value_mm"]), 900.0, delta=1.0)
        self.assertEqual(detail_m["calibration_id"], detail["id"])
        # A measurement spanning both viewports has no single scale: blocked.
        spanning = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "distance", "points": [self.norm(sheet, 150.0, 300.0), self.norm(sheet, 800.0, 300.0)]}).json()
        self.assertEqual(spanning["status"], "blocked")
        self.assertIsNone(spanning["value_mm"])

    def test_acceptance_6_inconsistent_x_and_y(self):
        pdf, truth = anisotropic_sheet()
        sheet = self.upload_pdf(pdf)
        self.extract(sheet)
        cal = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/auto", {}).json()
        self.assertTrue(cal["anisotropic"])
        self.assertEqual(cal["status"], "needs_confirmation")
        self.assertIn("inconsistent_xy", {w["kind"] for w in cal["warnings"]})
        self.assertGreater(cal["xy_disagreement_pct"], 2.0)
        self.assertEqual(self.json_post(f"/api/calibrations/{cal['id']}/confirm", {}).status_code, 409)
        confirmed = self.json_post(f"/api/calibrations/{cal['id']}/confirm", {"acknowledge_warnings": True, "note": "Stretched print; separate X/Y scales accepted"}).json()
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertLess(abs(float(confirmed["mm_per_pt_x"]) - truth["mm_per_pt_x"]) / truth["mm_per_pt_x"], 0.001)
        self.assertLess(abs(float(confirmed["mm_per_pt_y"]) - truth["mm_per_pt_y"]) / truth["mm_per_pt_y"], 0.001)
        h = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "distance", "points": [self.norm(sheet, 150.0, 175.0), self.norm(sheet, 150.0 + mm_to_pt(5000, 100.0), 175.0)]}).json()
        v = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "distance", "points": [self.norm(sheet, 625.0, 200.0), self.norm(sheet, 625.0, 200.0 + mm_to_pt(4000, 110.0))]}).json()
        self.assertAlmostEqual(float(h["value_mm"]), 5000.0, delta=5.0)
        self.assertAlmostEqual(float(v["value_mm"]), 4000.0, delta=5.0)
        self.assertIn("anisotropic_calibration", h["flags"])


class MissingAndConflictTests(DimensionAPIBase):
    def test_acceptance_7_missing_dimensions(self):
        pdf, _ = dimensioned_plan(chain_text=["3000", "EQ", "3000"])
        sheet = self.upload_pdf(pdf)
        dims = self.extract(sheet)["dimensions"]
        eq = self.by_text(dims, "EQ")[0]
        self.assertEqual(eq["source_kind"], "missing")
        self.assertEqual(eq["status"], "missing")
        self.assertIsNone(eq["value_mm"])
        self.assertTrue(eq["span"]["bounded"])
        self.assertEqual(self.json_post(f"/api/dimensions/{eq['id']}/confirm", {}).status_code, 409)
        # A drawn measurement without calibration stays unknown, never 0.
        blocked = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "polyline", "points": [[0.2, 0.2], [0.3, 0.2], [0.3, 0.3]]}).json()
        self.assertEqual(blocked["status"], "blocked")
        self.assertIsNone(blocked["value_mm"])
        self.assertEqual(self.json_post(f"/api/dimensions/{blocked['id']}/confirm", {}).status_code, 409)
        self.assertEqual(self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "manual_entry", "value": ""}).status_code, 400)
        self.assertEqual(self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "manual_entry", "value": "0", "unit": "mm"}).status_code, 400)
        # Derive the missing segment from the confirmed overall and components.
        overall = self.by_text(dims, "10000")[0]
        parts = [d for d in self.by_text(dims, "3000") if d["direction"] == "horizontal"]
        for row in [overall, *parts]:
            self.assertEqual(self.json_post(f"/api/dimensions/{row['id']}/confirm", {"by": "QS"}).status_code, 200)
        derived = self.json_post(
            f"/api/sheets/{sheet['id']}/dimension-chains/derive",
            {"overall_id": overall["id"], "component_ids": [p["id"] for p in parts], "target_id": eq["id"], "by": "QS"},
        ).json()
        self.assertEqual(derived["id"], eq["id"])
        self.assertEqual(Decimal(derived["value_mm"]), Decimal("4000"))
        self.assertEqual(derived["source_kind"], "derived")
        self.assertEqual(set(derived["derivation"]["inputs"]), {overall["id"], *(p["id"] for p in parts)})
        self.assertIn("10000", derived["derivation"]["formula"])
        self.assertEqual(derived["status"], "proposed")
        # A contributing dimension cannot be deleted while a derivation depends on it.
        self.assertEqual(self.json_post(f"/api/dimensions/{parts[0]['id']}/delete", {}).status_code, 409)
        # Cannot derive a value that already exists.
        again = self.json_post(f"/api/sheets/{sheet['id']}/dimension-chains/derive", {"overall_id": overall["id"], "component_ids": [parts[0]["id"]], "target_id": parts[1]["id"]})
        self.assertEqual(again.status_code, 409)

    def test_acceptance_8_conflicting_chain(self):
        pdf, _ = dimensioned_plan(chain_override=[3000.0, 4000.0, 3000.0], chain_text=["3000", "4000", "3500"])
        sheet = self.upload_pdf(pdf)
        result = self.extract(sheet)
        dims = result["dimensions"]
        overall = self.by_text(dims, "10000")[0]
        self.assertIn("chain_inconsistent", overall["flags"])
        self.assertEqual(overall["status"], "conflicting")
        bad = self.by_text(dims, "3500")[0]
        self.assertEqual(bad["status"], "conflicting")
        checks = [c for chain in result["graph"]["chains"] for c in chain["checks"]]
        self.assertEqual(checks[0]["status"], "inconsistent")
        self.assertEqual(Decimal(checks[0]["difference_mm"]), Decimal("500"))
        # Correcting the misprint clears the conflict and keeps history.
        corrected = self.json_patch(f"/api/dimensions/{bad['id']}", {"value": 3000, "unit": "mm", "reason": "Misprint; scaled 3000", "by": "QS"}).json()
        self.assertEqual(corrected["source_kind"], "manual")
        self.assertNotIn("chain_inconsistent", corrected["flags"])
        self.assertEqual(self.client.get(f"/api/dimensions/{overall['id']}").json()["status"], "proposed")
        sources = self.client.get(f"/api/dimensions/{bad['id']}").json()["sources"]
        self.assertEqual([s["is_active"] for s in sources], [False, True])
        self.assertEqual(sources[0]["value_mm"], "3500")


class AssociationAndTraceTests(DimensionAPIBase):
    def _grid(self, sheet):
        from grids.models import GridAxis, GridSystem
        from core.models import Sheet

        sheet_model = Sheet.objects.get(id=sheet["id"])
        system = GridSystem.objects.create(sheet=sheet_model, name="Main")
        axes = {}
        for label, x in (("1", 200.0), ("2", 200.0 + mm_to_pt(5000, 100.0))):
            axes[label] = GridAxis.objects.create(system=system, sheet=sheet_model, original_label=label, normalised_label=label, x0=x / sheet["width_pt"], y0=0.1, x1=x / sheet["width_pt"], y1=0.9, angle_deg=90.0, verification="confirmed", source="detected")
        generated = GridAxis.objects.create(system=system, sheet=sheet_model, original_label="REF-1", normalised_label="REF-1", x0=0.05, y0=0.2, x1=0.95, y1=0.2, angle_deg=0.0, verification="confirmed", source="generated")
        return axes, generated

    def test_acceptance_11_grid_changes_never_change_measurements(self):
        pdf, truth = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        axes, generated = self._grid(sheet)
        self.extract(sheet)
        cal = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/auto", {}).json()
        self.assertNotIn("REF-1", json.dumps(cal["references"]))
        self.json_post(f"/api/calibrations/{cal['id']}/confirm", {})
        x0, y0, x1, _ = truth["plan_box_pt"]
        m = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "distance", "points": [self.norm(sheet, x0, y0), self.norm(sheet, x0 + mm_to_pt(5000, 100), y0)]}).json()
        assoc = self.json_post(f"/api/dimensions/{m['id']}/associations", {"target_kind": "grid_interval", "target_id": "1-2", "role": "grid_spacing"})
        self.assertEqual(assoc.status_code, 200, assoc.content)
        self.assertTrue(assoc.json()["target_detail"]["reference_only"])
        revisions_before = MeasurementRevision.objects.filter(dimension_id=m["id"]).count()
        # Rename and move grid axes through the grid API.
        self.assertEqual(self.json_patch(f"/api/grid-axes/{axes['1'].id}", {"label": "A"}).status_code, 200)
        self.assertEqual(self.json_patch(f"/api/grid-axes/{axes['2'].id}", {"translate": [0.02, 0.0]}).status_code, 200)
        self.assertEqual(self.json_patch(f"/api/grid-axes/{generated.id}", {"translate": [0.0, 0.05]}).status_code, 200)
        after = self.client.get(f"/api/dimensions/{m['id']}").json()
        self.assertEqual(after["value_mm"], m["value_mm"])
        self.assertEqual(after["points"], m["points"])
        self.assertEqual(after["version"], m["version"])
        self.assertEqual(MeasurementRevision.objects.filter(dimension_id=m["id"]).count(), revisions_before)
        self.assertEqual(after["associations"][0]["target_detail"]["labels"], ["1", "2"])  # snapshot kept

    def test_acceptance_12_traceable_after_reload(self):
        pdf, truth = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        dims = self.extract(sheet)["dimensions"]
        x0, y0, x1, y1 = truth["plan_box_pt"]
        cal = self.json_post(f"/api/sheets/{sheet['id']}/calibrations/two-point", {"points": [self.norm(sheet, x0, y0), self.norm(sheet, x0, y1)], "distance": 6000, "unit": "mm", "confirm": True}).json()
        area = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "area", "points": [self.norm(sheet, x0, y0), self.norm(sheet, x1, y0), self.norm(sheet, x1, y1), self.norm(sheet, x0, y1)], "snapping": {"snapped": [True, True, False, False], "kinds": ["wall_endpoint", "wall_endpoint", None, None]}}).json()
        self.assertAlmostEqual(float(area["area_mm2"]) / 1e6, 60.0, delta=0.05)
        self.assertEqual(area["value_display"], "60.00 m²")
        wall = self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "wall_length", "points": [self.norm(sheet, x0, y0), self.norm(sheet, x1, y0)], "by": "QS"}).json()
        self.json_post(f"/api/dimensions/{wall['id']}/confirm", {"by": "QS"})
        moved = self.json_patch(f"/api/dimensions/{wall['id']}", {"points": [self.norm(sheet, x0, y0), self.norm(sheet, x0 + mm_to_pt(7000, 100), y0)], "reason": "Stop at internal wall", "by": "QS"}).json()
        self.assertAlmostEqual(float(moved["value_mm"]), 7000.0, delta=2.0)
        self.assertEqual(moved["status"], "proposed")  # editing invalidates confirmation
        replaced = self.json_post(f"/api/dimensions/{wall['id']}/sources", {"kind": "manual", "value": 7.0, "unit": "m", "reason": "Site measured", "by": "QS"}).json()
        self.assertEqual(replaced["source_kind"], "manual")
        self.assertEqual(self.json_post(f"/api/dimensions/{wall['id']}/sources", {"kind": "manual", "value": 7.0, "unit": "m"}).status_code, 400)
        printed = self.by_text(dims, "4000")[0]
        self.json_post(f"/api/dimensions/{printed['id']}/reject", {"reason": "duplicate", "by": "QS"})
        # "Reload": everything comes back from a fresh request.
        reloaded = {d["id"]: d for d in self.client.get(f"/api/sheets/{sheet['id']}/dimensions").json()["dimensions"]}
        w = reloaded[wall["id"]]
        self.assertEqual(w["points"], moved["points"])
        self.assertEqual(w["calibration_id"], None)  # manual source replaced the calibrated value
        self.assertEqual([s["kind"] for s in w["sources"]], ["calibrated_geometric", "manual"])
        self.assertEqual([s["is_active"] for s in w["sources"]], [False, True])
        self.assertEqual(reloaded[printed["id"]]["status"], "rejected")
        self.assertEqual(reloaded[area["id"]]["calibration_id"], cal["id"])
        self.assertEqual(reloaded[area["id"]]["parse"]["snapping"]["kinds"][0], "wall_endpoint")
        history = self.client.get(f"/api/dimensions/{wall['id']}/revisions").json()["revisions"]
        self.assertEqual([h["action"] for h in history], ["created", "confirmed", "edited", "source_replaced"])
        self.assertEqual([h["version"] for h in history], [1, 2, 3, 4])
        self.assertEqual(history[2]["reason"], "Stop at internal wall")
        # Deletion is a status; evidence and history stay.
        self.json_post(f"/api/dimensions/{area['id']}/delete", {"reason": "redraw"})
        self.assertNotIn(area["id"], {d["id"] for d in self.client.get(f"/api/sheets/{sheet['id']}/dimensions").json()["dimensions"]})
        self.assertTrue(DimensionEvidence.objects.filter(id=area["id"], status="deleted").exists())
        self.assertEqual(MeasurementSource.objects.filter(dimension_id=area["id"]).count(), 1)

    def test_associations_validate_targets_and_snap_points(self):
        pdf, truth = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        dims = self.extract(sheet)["dimensions"]
        d = dims[0]
        self.assertEqual(self.json_post(f"/api/dimensions/{d['id']}/associations", {"target_kind": "door", "target_id": "00000000-0000-0000-0000-000000000000"}).status_code, 404)
        self.assertEqual(self.json_post(f"/api/dimensions/{d['id']}/associations", {"target_kind": "grid_interval", "target_id": "X-Y"}).status_code, 400)
        self.assertEqual(self.json_post(f"/api/dimensions/{d['id']}/associations", {"target_kind": "spaceship", "target_id": "1"}).status_code, 400)
        other = self.create_project("Other")
        types = self.entity_types()
        other_sheet = self.upload_blank(other["id"])["sheets"][0]
        foreign = self.json_post(f"/api/sheets/{other_sheet['id']}/entities", {"entity_type_id": types["D01"]["id"], "x": 0.5, "y": 0.5}).json()
        self.assertEqual(self.json_post(f"/api/dimensions/{d['id']}/associations", {"target_kind": "door", "target_id": foreign["id"]}).status_code, 404)
        door = self.json_post(f"/api/sheets/{sheet['id']}/entities", {"entity_type_id": types["D01"]["id"], "x": 0.6, "y": 0.4}).json()
        assoc = self.json_post(f"/api/dimensions/{d['id']}/associations", {"target_kind": "door", "target_id": door["id"], "role": "width"}).json()
        reviewed = self.json_post(f"/api/dimension-associations/{assoc['id']}/review", {"status": "confirmed", "by": "QS"}).json()
        self.assertEqual(reviewed["status"], "confirmed")
        self.assertEqual(len(reviewed["history"]), 2)
        snaps = self.client.get(f"/api/sheets/{sheet['id']}/snap-points").json()
        self.assertGreater(len(snaps["vector_endpoints"]), 10)
        self.assertTrue(snaps["opening_jambs"] == [] or snaps["opening_jambs"][0]["kind"] == "opening_jamb")


import tempfile as _tempfile

_AI_CACHE = _tempfile.mkdtemp(prefix="grandee-day5-ai-cache-")


@override_settings(GRANDEE_ENABLE_DIMENSIONS=True, GRANDEE_ALLOW_CLAUDE_DIMENSIONS=True, GRANDEE_CLAUDE_CACHE_DIR=_AI_CACHE)
class AIAndOCRTests(DimensionAPIBase):
    def _transport(self, replies):
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(payload["model"])
            text = replies[min(len(calls) - 1, len(replies) - 1)]
            return 200, {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 100, "output_tokens": 20}}

        return transport, calls

    def _png(self, shade: int) -> bytes:
        import cv2
        import numpy as np

        return cv2.imencode(".png", np.full((40, 80), shade, dtype="uint8"))[1].tobytes()

    def _dim(self):
        pdf, _ = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        dims = self.extract(sheet)["dimensions"]
        return DimensionEvidence.objects.get(id=self.by_text(dims, "4000")[0]["id"])

    def test_consent_required_and_endpoint_reports_disabled(self):
        dim = self._dim()
        from core.services import dimension_service

        transport, calls = self._transport(["{}"])
        with self.assertRaises(dimension_service.DimensionError) as ctx:
            dimension_service.ai_interpret(dim, transport=transport, image_png=b"png")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(calls, [])
        with override_settings(GRANDEE_ALLOW_CLAUDE_DIMENSIONS=False):
            response = self.json_post(f"/api/dimensions/{dim.id}/ai-interpret", {})
            self.assertEqual(response.status_code, 409)

    def test_valid_suggestion_never_changes_value_and_fabrication_is_rejected(self):
        dim = self._dim()
        Project.objects.filter(id=dim.project_id).update(ai_enabled=True)
        dim.refresh_from_db()
        from core.services import dimension_service

        good = json.dumps({"is_dimension": True, "classification": "chain_segment", "unit": "mm", "value_text": "4000", "entity_candidate_id": None, "conflicts": [], "confidence": 0.9, "notes": ""})
        transport, calls = self._transport([good])
        payload = dimension_service.ai_interpret(dim, transport=transport, image_png=self._png(0))
        self.assertEqual(payload["ai_suggestion"]["status"], "valid")
        self.assertEqual(payload["value_mm"], "4000")
        self.assertEqual(len(calls), 1)  # confident fast answer: no escalation
        fabricated = json.dumps({"is_dimension": True, "classification": "chain_segment", "unit": "mm", "value_text": "4200", "entity_candidate_id": None, "conflicts": [], "confidence": 0.95, "notes": ""})
        transport, calls = self._transport([fabricated, fabricated])
        payload = dimension_service.ai_interpret(dim, transport=transport, image_png=self._png(255))
        self.assertEqual(payload["ai_suggestion"]["status"], "invalid")
        self.assertIn("fabricated_value", payload["ai_suggestion"]["errors"])
        self.assertEqual(len(calls), 2)  # escalated to the reasoning model
        self.assertEqual(payload["value_mm"], "4000")

    def test_validation_rules(self):
        parsed = parse_dimension_text("3600mm")
        ok = dimension_ai.validate_response({"is_dimension": True, "classification": "overall", "unit": "mm", "value_text": "3600mm", "entity_candidate_id": "wall_run:1", "conflicts": [], "confidence": 0.8}, source_text="3600mm", candidate_ids=["wall_run:1"], parsed=parsed)
        self.assertTrue(ok["valid"], ok)
        bad = dimension_ai.validate_response({"is_dimension": True, "classification": "overall", "unit": "m", "value_text": "3600", "entity_candidate_id": "wall_run:9", "conflicts": [], "confidence": 2}, source_text="3600mm", candidate_ids=["wall_run:1"], parsed=parsed)
        self.assertEqual(set(bad["errors"]), {"unknown_candidate_id", "unit_contradicts_printed_unit", "confidence_out_of_range"})
        self.assertFalse(dimension_ai.validate_response("nope", source_text="x", candidate_ids=[], parsed=parsed)["valid"])

    def test_selective_ocr_policy(self):
        pdf, _ = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        too_big = self.json_post(f"/api/sheets/{sheet['id']}/dimension-ocr", {"region": [0.0, 0.0, 1.0, 1.0]})
        self.assertEqual(too_big.status_code, 400)
        native = self.json_post(f"/api/sheets/{sheet['id']}/dimension-ocr", {"region": [0.1, 0.1, 0.5, 0.5]}).json()
        self.assertTrue(native["skipped"])
        self.assertEqual(native["engine"], "native_text")
        status = self.client.get("/api/day5/status").json()
        self.assertIn(status["ocr"]["preferred"], ("rapidocr", "tesseract", "none"))
        self.assertFalse(status["live_measured_boq"])

    def test_no_bill_quantity_changes(self):
        pdf, truth = dimensioned_plan()
        sheet = self.upload_pdf(pdf)
        before = self.boq(self.project["id"])
        self.extract(sheet)
        x0, y0, x1, y1 = truth["plan_box_pt"]
        self.json_post(f"/api/sheets/{sheet['id']}/calibrations/two-point", {"points": [self.norm(sheet, x0, y0), self.norm(sheet, x0, y1)], "distance": 6, "unit": "m", "confirm": True})
        self.json_post(f"/api/sheets/{sheet['id']}/measurements", {"kind": "wall_length", "points": [self.norm(sheet, x0, y0), self.norm(sheet, x1, y0)]})
        after = self.boq(self.project["id"])
        self.assertEqual(before.get("total"), after.get("total"))
        self.assertEqual(json.dumps(before.get("sections"), sort_keys=True), json.dumps(after.get("sections"), sort_keys=True))
