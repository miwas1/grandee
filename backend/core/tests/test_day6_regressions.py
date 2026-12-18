"""Day 6 regressions: one test (or a small group) per defect found by the Day 6 audit.

Every test was written to fail against the Day 5 code before the fix landed.
Synthetic fixtures with exact expected values (not detection accuracy).

D4   opening-size attribute conventions (width_m vs width_mm)
P2.2 door/window section selector must not generate the other category
P2.3 auditable rate decisions when a width change moves an opening to a new row
D5   priced subtotal / missing-rate count; quantity-only reviewed issue
P2.4 rounding order across the 9-dp calculation, 3-dp bill and 2-dp money layers
D8   bulk approval / verification through existing per-object services
D9   a sheet-revision change surfaces affected wall runs for review
"""
from __future__ import annotations

import io
from decimal import Decimal

from django.test import override_settings
from openpyxl import load_workbook

from core.models import BOQItem, BOQSection, Entity, Measurement, MeasurementAdjustment, Project
from core.services import measurement_service as ms
from core.services import measurement_setup as setup
from core.services import room_proposals, takeoff
from core.tests.day5_measure_fixtures import FLAGS, MeasureBase, confirmed
from core.tests.test_day5_measured_boq import MeasuredBoqBase, pycel_values

D = Decimal


def _sections(boq: dict) -> dict:
    return {s["title"]: s for s in boq["sections"]}


def _rows(boq: dict, title: str) -> list[dict]:
    section = _sections(boq).get(title)
    return [i for i in (section["items"] if section else []) if i.get("row_kind", "item") == "item"]


# ---------------------------------------------------------------------------
# D4 — one opening-size convention for grouping and descriptions
# ---------------------------------------------------------------------------
class OpeningSizeConventionTests(MeasureBase):
    def test_width_m_and_width_mm_describe_and_group_identically(self):
        metres = self.mark_pt("D01", 100, 100, attributes={"width_m": confirmed("1.000"), "height_m": confirmed("2.100")})
        millimetres = self.mark_pt("D01", 140, 100, attributes={"width_mm": confirmed("1000"), "height_mm": confirmed("2100")})
        takeoff.generate_bill(self.project["id"])
        doors = _rows(self.boq(self.project["id"]), "Doors")
        self.assertEqual(len(doors), 1, [d["description"] for d in doors])
        self.assertIn("Size: 1000 x 2100 mm", doors[0]["description"])
        self.assertEqual(doors[0]["linked_count"], 2)
        self.assertEqual(
            Entity.objects.get(id=metres["id"]).boq_item_id, Entity.objects.get(id=millimetres["id"]).boq_item_id
        )

    def test_fractional_millimetres_are_kept(self):
        self.mark_pt("W01", 100, 100, attributes={"width_m": confirmed("0.9125"), "height_m": confirmed("1.2")})
        takeoff.generate_bill(self.project["id"])
        windows = _rows(self.boq(self.project["id"]), "Windows")
        self.assertIn("Size: 912.5 x 1200 mm", windows[0]["description"])


# ---------------------------------------------------------------------------
# Prompt 2 §2 — door/window section selector
# ---------------------------------------------------------------------------
class SectionSelectorTests(MeasuredBoqBase):
    def titles(self):
        return [s["title"] for s in self.boq(self.project["id"])["sections"]]

    def test_doors_only_never_generates_windows(self):
        result = self.generate(work_sections=["doors"])
        titles = [s["title"] for s in result["boq"]["sections"]]
        self.assertIn("Doors", titles)
        self.assertNotIn("Windows", titles)
        self.assertEqual(Entity.objects.filter(sheet_id=self.sheet_id, entity_type__category="window", boq_item__isnull=False).count(), 0)
        self.assertEqual(result["counts"]["skipped_categories"], {"window": 2})

    def test_windows_only_never_generates_doors(self):
        result = self.generate(work_sections=["windows"])
        titles = [s["title"] for s in result["boq"]["sections"]]
        self.assertIn("Windows", titles)
        self.assertNotIn("Doors", titles)
        self.assertEqual(_rows(result["boq"], "Windows")[0]["effective_quantity"], "2.000")
        self.assertEqual(result["counts"]["skipped_categories"], {"door": 1})

    def test_both_and_neither(self):
        result = self.generate(work_sections=["masonry"])
        self.assertIsNone(result["counts"])
        self.assertNotIn("Doors", self.titles())
        self.assertNotIn("Windows", self.titles())
        result = self.generate(work_sections=["doors", "windows"])
        self.assertIn("Doors", self.titles())
        self.assertIn("Windows", self.titles())
        self.assertEqual(result["counts"]["skipped_categories"], {})

    def test_regeneration_preserves_priced_rows_and_user_wording(self):
        self.generate(work_sections=["windows"])
        window = _rows(self.boq(self.project["id"]), "Windows")[0]
        self.set_rate(window["id"], "75000")
        response = self.json_patch(f"/api/items/{window['id']}", {"description": "Aluminium casement window, QS wording"})
        self.assertEqual(response.status_code, 200, response.content)
        self.generate(work_sections=["doors"])
        self.generate(work_sections=["doors"])
        after = _rows(self.boq(self.project["id"]), "Windows")
        self.assertEqual(len(after), 1)
        self.assertEqual((after[0]["id"], after[0]["rate"], after[0]["description"], after[0]["effective_quantity"]),
                         (window["id"], "75000.00", "Aluminium casement window, QS wording", "2.000"))
        self.assertEqual(_rows(self.boq(self.project["id"]), "Doors")[0]["effective_quantity"], "1.000")


# ---------------------------------------------------------------------------
# Prompt 2 §3 — auditable price change when a width change moves an opening
# ---------------------------------------------------------------------------
class SpecificationChangeTests(MeasuredBoqBase):
    def setUp(self):
        super().setUp()
        self.generate()
        self.door_row = _rows(self.boq(self.project["id"]), "Doors")[0]
        self.set_rate(self.door_row["id"], "85000")
        self.new_size = {"attributes": {"width_m": confirmed("1.000"), "height_m": confirmed("2.100")}}

    def preview(self, body):
        response = self.json_post(f"/api/entities/{self.door['id']}/preview-change", body)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def patch(self, body):
        response = self.json_patch(f"/api/entities/{self.door['id']}", body)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_preview_reports_rows_counts_quantities_approvals_and_rate_status(self):
        before_total = self.boq(self.project["id"])["total"]
        report = self.preview(self.new_size)
        self.assertTrue(report["moves_row"])
        self.assertEqual(report["old_item"]["id"], self.door_row["id"])
        self.assertEqual((report["old_item"]["count_before"], report["old_item"]["count_after"]), (1, 0))
        self.assertEqual(report["old_item"]["rate"], "85000.00")
        self.assertIsNone(report["new_item"]["id"])  # a new row would be created
        self.assertEqual((report["new_item"]["count_before"], report["new_item"]["count_after"]), (0, 1))
        self.assertEqual(report["new_item"]["rate_status"], "unpriced")
        self.assertIn("Size: 1000 x 2100 mm", report["new_item"]["description"])
        self.assertTrue(report["requires_rate_decision"])
        statuses = {(a["before"], a["after"]) for a in report["invalidated_approvals"]}
        self.assertEqual(statuses, {("approved", "proposed")})
        self.assertGreaterEqual(len(report["invalidated_approvals"]), 4)  # blockwork, 2 faces, skirting
        work_items = {m["work_item"] for m in report["measurements"]}
        self.assertIn("blockwork", work_items)
        # Nothing was saved.
        self.assertEqual(self.boq(self.project["id"])["total"], before_total)
        self.assertEqual(Entity.objects.get(id=self.door["id"]).boq_item_id, BOQItem.objects.get(id=self.door_row["id"]).id)

    def test_no_rate_is_carried_without_a_decision(self):
        self.patch(self.new_size)
        doors = _rows(self.boq(self.project["id"]), "Doors")
        new = next(d for d in doors if d["id"] != self.door_row["id"])
        self.assertIsNone(new["rate"])

    def test_reuse_and_replace_decisions_are_recorded_and_undoable(self):
        self.patch({**self.new_size, "rate_decision": {"mode": "reuse"}})
        doors = _rows(self.boq(self.project["id"]), "Doors")
        new = next(d for d in doors if d["id"] != self.door_row["id"])
        self.assertEqual(new["rate"], "85000.00")
        # One undo reverts the size change and the rate decision together.
        response = self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Entity.objects.get(id=self.door["id"]).boq_item_id, BOQItem.objects.get(id=self.door_row["id"]).id)
        # Replace with an explicit rate.
        self.patch({**self.new_size, "rate_decision": {"mode": "replace", "rate": "90000"}})
        doors = _rows(self.boq(self.project["id"]), "Doors")
        new = next(d for d in doors if d["id"] != self.door_row["id"] and d["linked_count"] == 1)
        self.assertEqual(new["rate"], "90000.00")
        self.assertEqual(BOQItem.objects.get(id=self.door_row["id"]).rate, D("85000.00"))  # old row unchanged

    def test_repeated_edits_return_to_the_original_row(self):
        self.patch({**self.new_size, "rate_decision": {"mode": "replace", "rate": "90000"}})
        report = self.preview({"attributes": {"width_m": confirmed("0.900"), "height_m": confirmed("2.100")}})
        self.assertEqual(report["new_item"]["id"], self.door_row["id"])
        self.assertEqual(report["new_item"]["rate_status"], "priced")
        self.assertFalse(report["requires_rate_decision"])
        self.patch({"attributes": {"width_m": confirmed("0.900"), "height_m": confirmed("2.100")}})
        self.assertEqual(Entity.objects.get(id=self.door["id"]).boq_item_id, BOQItem.objects.get(id=self.door_row["id"]).id)

    def test_zero_rate_is_preserved_and_reused(self):
        self.set_rate(self.door_row["id"], "0")
        report = self.preview(self.new_size)
        self.assertEqual(report["old_item"]["rate"], "0.00")
        self.patch({**self.new_size, "rate_decision": {"mode": "reuse"}})
        boq = self.boq(self.project["id"])
        new = next(d for d in _rows(boq, "Doors") if d["linked_count"] == 1)
        self.assertEqual((new["rate"], new["amount"]), ("0.00", "0.00"))

    def test_invalid_decision_is_refused_without_saving(self):
        response = self.json_patch(f"/api/entities/{self.door['id']}", {**self.new_size, "rate_decision": {"mode": "replace"}})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(Entity.objects.get(id=self.door["id"]).boq_item_id, BOQItem.objects.get(id=self.door_row["id"]).id)


# ---------------------------------------------------------------------------
# D5 — priced subtotal, missing-rate count, quantity-only issue
# ---------------------------------------------------------------------------
class PricingCompletenessTests(MeasuredBoqBase):
    def setUp(self):
        super().setUp()
        self.generate()

    def verify_everything(self):
        for m in Measurement.objects.filter(project_id=self.project["id"]).exclude(status__in=["superseded", "excluded"]):
            if m.status != "verified":
                ms.verify_measurement(m, by="QS")
        Entity.objects.filter(sheet_id=self.sheet_id).update(verification="verified")
        for item in BOQItem.objects.filter(section__project_id=self.project["id"]):
            item.verify()

    def test_boq_reports_priced_subtotal_and_missing_rate_count(self):
        boq = self.boq(self.project["id"])
        self.assertEqual(boq["pricing"]["missing_rate_count"], boq["pricing"]["priceable_count"])
        for row in _rows(boq, "Masonry and blockwork") + _rows(boq, "Doors"):
            self.set_rate(row["id"], "1000")
        zero = _rows(boq, "Windows")[0]
        self.set_rate(zero["id"], "0")  # a legitimate zero rate is priced
        boq = self.boq(self.project["id"])
        pricing = boq["pricing"]
        self.assertEqual(pricing["zero_rate_count"], 1)
        self.assertEqual(pricing["missing_rate_count"], pricing["priceable_count"] - 3)
        self.assertFalse(pricing["complete"])
        self.assertEqual(pricing["total_label"], "Priced subtotal")
        self.assertIn(zero["id"], [r for r in pricing["priced_item_ids"]])
        for section in boq["sections"]:
            for row in section["items"]:
                if row["rate"] is None and row.get("row_kind", "item") == "item":
                    self.set_rate(row["id"], "10")
        pricing = self.boq(self.project["id"])["pricing"]
        self.assertTrue(pricing["complete"])
        self.assertEqual((pricing["missing_rate_count"], pricing["total_label"]), (0, "Total"))

    def test_reviewed_export_refuses_missing_rates_unless_quantity_only(self):
        self.verify_everything()
        response = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=reviewed")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertTrue(any("without a rate" in r for r in response.json()["reasons"]))
        response = self.client.get(f"/api/projects/{self.project['id']}/export.xlsx?mode=reviewed")
        self.assertEqual(response.status_code, 409)
        response = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=reviewed&pricing=quantity_only")
        self.assertEqual(response.status_code, 200, response.content)
        wb = load_workbook(io.BytesIO(response.content))
        summary = {wb["Project Summary"].cell(row=r, column=1).value: wb["Project Summary"].cell(row=r, column=2).value for r in range(1, 40)}
        self.assertIn("QUANTITY-ONLY", summary["Export mode"])
        boq_sheet = wb["Bill of Quantities"]
        self.assertIn("QUANTITY-ONLY", boq_sheet["A1"].value)
        rates = [boq_sheet.cell(row=r, column=5).value for r in range(6, boq_sheet.max_row + 1)]
        self.assertTrue(all(v in (None, "") for v in rates), rates)

    def test_draft_workbook_labels_partial_sum_and_counts_missing_rates(self):
        boq = self.boq(self.project["id"])
        block = _rows(boq, "Masonry and blockwork")[0]
        self.set_rate(block["id"], "12500")
        response = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=draft")
        self.assertEqual(response.status_code, 200)
        wb = load_workbook(io.BytesIO(response.content))
        ps = wb["Project Summary"]
        labels = {ps.cell(row=r, column=1).value: (r, ps.cell(row=r, column=2).value) for r in range(1, 60)}
        self.assertIn("Rows without a rate", labels)
        self.assertIn("Total label", labels)
        row_missing, _ = labels["Rows without a rate"]
        row_label, _ = labels["Total label"]
        values = pycel_values(response.content, [f"Project Summary!B{row_missing}", f"Project Summary!B{row_label}"])
        expected_missing = self.boq(self.project["id"])["pricing"]["missing_rate_count"]
        self.assertEqual(int(values[f"Project Summary!B{row_missing}"]), expected_missing)
        self.assertEqual(values[f"Project Summary!B{row_label}"], f"PRICED SUBTOTAL — {expected_missing} row(s) without a rate")


# ---------------------------------------------------------------------------
# Prompt 2 §4 — rounding order and precision
# ---------------------------------------------------------------------------
class PrecisionTests(MeasureBase):
    def setUp(self):
        super().setUp()
        self.wall, _e = self.wall_run([(246, 274), (246, 466)], length="3.333", height="2.777")
        setup.classify_wall(self.wall, {"position": "internal", "material": "Sandcrete blockwork", "material_confirmed": True,
                                        "thickness_m": "0.225", "thickness_confirmed": True}, by="QS")
        response = self.json_post(f"/api/projects/{self.project['id']}/boq/generate-measured", {"work_sections": ["masonry"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.block = Measurement.objects.get(wall_run=self.wall, work_item="blockwork")
        self.item = self.block.boq_item

    def test_layers_round_once_in_order(self):
        # 3.333 x 2.777 = 9.255741 exactly at the 9-dp calculation layer.
        self.assertEqual(self.block.net, D("9.255741000"))
        # Bill layer: rounded once to the row's places (2 for m2), then held at 3 dp.
        self.assertEqual(self.item.effective_quantity, D("9.260"))
        # Money layer: rate x bill quantity, half-up to 2 dp.
        self.item.rate = D("1234.57")
        self.item.save()
        self.assertEqual(self.item.amount, D("11432.12"))  # 9.26 x 1234.57 = 11432.1182

    def test_workbook_matches_server_for_fractional_and_half_even_rows(self):
        self.item.rate = D("1234.57")
        self.item.rounding = {"places": 2, "mode": "half_even", "stage": "final"}
        self.item.save()
        # 9.255741 half-even to 2 dp is 9.26 too; force a tie: change length so net = x.xx5 exactly.
        setup.classify_wall(self.wall, {"length_m": "3.000", "height_m": "1.675"}, by="QS")  # 5.025 m2 -> 5.02 (half-even)
        self.item.refresh_from_db()
        self.assertEqual(self.item.effective_quantity, D("5.020"))
        data = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=draft").content
        wb = load_workbook(io.BytesIO(data))
        boq_ws = wb["Bill of Quantities"]
        row = next(r for r in range(6, boq_ws.max_row + 1) if boq_ws.cell(row=r, column=16).value == str(self.item.id))
        values = pycel_values(data, [f"Bill of Quantities!D{row}", f"Bill of Quantities!F{row}"])
        self.assertAlmostEqual(float(values[f"Bill of Quantities!D{row}"]), 5.02, places=9)
        self.assertAlmostEqual(float(values[f"Bill of Quantities!F{row}"]), float(self.item.amount), places=9)

    def test_blank_and_zero_rates_and_non_ngn_currency(self):
        Project.objects.filter(id=self.project["id"]).update(currency="USD")
        boq = self.boq(self.project["id"])
        self.assertEqual(boq["currency"], "USD")
        row = _rows(boq, "Masonry and blockwork")[0]
        self.assertIsNone(row["amount"])
        self.assertEqual(boq["pricing"]["missing_rate_count"], 1)
        self.item.rate = D("0")
        self.item.save()
        boq = self.boq(self.project["id"])
        self.assertEqual(_rows(boq, "Masonry and blockwork")[0]["amount"], "0.00")
        self.assertEqual(boq["pricing"]["missing_rate_count"], 0)
        data = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=draft").content
        wb = load_workbook(io.BytesIO(data))
        boq_ws = wb["Bill of Quantities"]
        self.assertIn("USD", boq_ws.cell(row=5, column=5).value)
        row_idx = next(r for r in range(6, boq_ws.max_row + 1) if boq_ws.cell(row=r, column=16).value == str(self.item.id))
        self.assertIn('"USD"', boq_ws.cell(row=row_idx, column=6).number_format)

    def test_repeated_deductions_do_not_accumulate(self):
        door = self.opening("D01", 246, 300, "0.900", "2.100", "D01")
        self.host(self.wall, door)
        block = Measurement.objects.get(wall_run=self.wall, work_item="blockwork")
        adj = block.adjustments.get(status="proposed")
        for _ in range(3):
            ms.approve_adjustment(adj, by="QS")
            adj.refresh_from_db()
            ms.set_adjustment_status(adj, "undo", by="QS")
            adj.refresh_from_db()
        ms.approve_adjustment(adj, by="QS")
        block.refresh_from_db()
        self.assertEqual(block.net, D("9.255741") - D("1.89"))


# ---------------------------------------------------------------------------
# D8 — bulk approval / verification (one log entry per object)
# ---------------------------------------------------------------------------
class BulkReviewTests(MeasuredBoqBase):
    def setUp(self):
        super().setUp()
        self.generate()
        # Return every approval to review so there is work to complete in bulk.
        for adj in MeasurementAdjustment.objects.filter(measurement__project_id=self.project["id"], status="approved"):
            ms.set_adjustment_status(adj, "undo", by="QS")

    def test_bulk_approve_previews_then_applies_each_with_its_own_log(self):
        url = f"/api/projects/{self.project['id']}/adjustments/approve-bulk"
        pending = MeasurementAdjustment.objects.filter(measurement__project_id=self.project["id"], status="proposed").count()
        self.assertGreater(pending, 3)
        preview = self.json_post(url, {"preview": True})
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertFalse(preview.json()["applied"])
        self.assertEqual(MeasurementAdjustment.objects.filter(measurement__project_id=self.project["id"], status="proposed").count(), pending)
        applied = self.json_post(url, {})
        self.assertEqual(applied.status_code, 200, applied.content)
        self.assertEqual(applied.json()["approved"], pending)
        self.assertEqual(MeasurementAdjustment.objects.filter(measurement__project_id=self.project["id"], status="proposed").count(), 0)
        from core.models import DeductionApproval

        for adj in MeasurementAdjustment.objects.filter(measurement__project_id=self.project["id"]):
            self.assertTrue(DeductionApproval.objects.filter(adjustment=adj, action="approve").exists(), adj.id)
        self.assertEqual(self.item("Masonry and blockwork")["effective_quantity"], "13.230")

    def test_bulk_verify_measurements_and_rows(self):
        self.json_post(f"/api/projects/{self.project['id']}/adjustments/approve-bulk", {})
        response = self.json_post(f"/api/projects/{self.project['id']}/measurements/verify-bulk", {})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Measurement.objects.filter(project_id=self.project["id"]).exclude(status__in=["verified", "superseded", "excluded"]).count(), 0)
        response = self.json_post(f"/api/projects/{self.project['id']}/items/verify-bulk", {})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        # Count rows with unverified occurrences are skipped with a reason, never verified silently.
        self.assertTrue(body["skipped"])
        self.assertTrue(all(s["reason"] for s in body["skipped"]))


# ---------------------------------------------------------------------------
# D9 — revision change surfaces stale wall runs
# ---------------------------------------------------------------------------
class RevisionChangeTests(MeasuredBoqBase):
    def test_revision_change_is_listed_for_review(self):
        self.generate()
        before = self.client.get(f"/api/projects/{self.project['id']}/review-panel").json()
        response = self.json_patch(f"/api/sheets/{self.sheet_id}", {"revision": "B"})
        self.assertEqual(response.status_code, 200, response.content)
        after = self.client.get(f"/api/projects/{self.project['id']}/review-panel").json()
        messages = [r["message"] for r in after["groups"]["unverified_measurements"]]
        self.assertTrue(any("revision" in m.lower() for m in messages), messages)
        self.assertGreater(after["total"], before["total"])


@override_settings(**FLAGS)
class PricingFlagsOffContractTests(MeasureBase):
    """The count-only (legacy) BOQ payload keeps its contract and gains pricing info."""

    def test_count_payload_has_pricing_block(self):
        self.mark_pt("D01", 100, 100)
        takeoff.generate_bill(self.project["id"])
        boq = self.boq(self.project["id"])
        self.assertIn("pricing", boq)
        self.assertEqual(boq["pricing"]["missing_rate_count"], 1)
        self.assertEqual(boq["total"], "0.00")


# ---------------------------------------------------------------------------
# D13 / Prompt 2 §1 — a confirmed dimension becomes the measurement source without a manual recalculate
# ---------------------------------------------------------------------------
@override_settings(GRANDEE_ENABLE_DIMENSIONS=True, **FLAGS)
class DimensionSourceTests(MeasureBase):
    def test_confirmed_height_dimension_feeds_the_wall_measurement_immediately(self):
        wall, _e = self.wall_run([(246, 274), (246, 466)], length="6.000", height="3.000")
        setup.classify_wall(wall, {"position": "internal", "material": "Sandcrete blockwork", "material_confirmed": True,
                                   "thickness_m": "0.225", "thickness_confirmed": True}, by="QS")
        block = Measurement.objects.get(wall_run=wall, work_item="blockwork")
        before = {i.name: i.source_kind for i in block.inputs.all()}
        self.assertNotEqual(before.get("height"), "dimension")
        # The UI path: manual entry, associate to the wall run (role height), confirm the dimension.
        response = self.json_post(f"/api/sheets/{self.sheet_id}/measurements",
                                  {"kind": "manual_entry", "measurement_kind": "linear", "value": "3000", "unit": "mm"})
        self.assertEqual(response.status_code, 200, response.content)
        dim = response.json()
        response = self.json_post(f"/api/dimensions/{dim['id']}/associations",
                                  {"target_kind": "wall_run", "target_id": str(wall.id), "role": "height", "status": "confirmed"})
        self.assertEqual(response.status_code, 200, response.content)
        response = self.json_post(f"/api/dimensions/{dim['id']}/confirm", {})
        self.assertEqual(response.status_code, 200, response.content)
        block.refresh_from_db()
        height = block.inputs.get(name="height")
        self.assertEqual(height.source_kind, "dimension")
        self.assertEqual(block.gross, D("18"))


# ---------------------------------------------------------------------------
# D16 / Prompt 2 §1 — a proposed room boundary can be rejected without feeding the bill
# ---------------------------------------------------------------------------
@override_settings(GRANDEE_ENABLE_DIMENSIONS=True)
class CalibratedRoomTests(MeasureBase):
    def test_room_floor_requires_confirmation_of_the_offset_boundary(self):
        corners = [(150, 170), (450, 170), (450, 370), (150, 370)]
        walls = []
        for index, (start, end) in enumerate(zip(corners, corners[1:] + corners[:1])):
            wall, _ = self.wall_run([start, end], length="6" if index % 2 == 0 else "4", label=f"Room wall {index + 1}")
            setup.classify_wall(wall, {"thickness_m": "0.2", "thickness_confirmed": True,
                                       "material": "Blockwork", "material_confirmed": True}, by="QS")
            walls.append(wall)
        sheet = walls[0].sheet
        anchors = [[x / sheet.width_pt, y / sheet.height_pt] for x, y in corners[:2]]
        calibration = self.json_post(f"/api/sheets/{sheet.id}/calibrations/two-point", {
            "points": anchors, "distance": 6, "unit": "m", "confirm": True, "by": "QS",
        })
        self.assertEqual(calibration.status_code, 200, calibration.content)
        run, _ = room_proposals.suggest_rooms(sheet)
        room, = run.result["rooms"]
        room_proposals.review_room(run, room["room_id"], "confirmed", reviewed_by="QS")
        self.assertFalse(Measurement.objects.filter(project=sheet.drawing.project, kind="room").exists())
        proposal = self.json_post(f"/api/sheets/{sheet.id}/room-boundaries/derive", {"room_key": room["room_id"]})
        self.assertEqual(proposal.status_code, 200, proposal.content)
        boundary = proposal.json()
        self.assertEqual(boundary["status"], "proposed")
        self.assertAlmostEqual(float(boundary["quantities"]["net_floor_area_m2"]), 22.04, places=3)
        confirm = self.json_patch(f"/api/room-boundaries/{boundary['id']}", {"confirm": True, "by": "QS"})
        self.assertEqual(confirm.status_code, 200, confirm.content)
        generate = self.json_post(f"/api/projects/{self.project['id']}/boq/generate-measured", {})
        self.assertEqual(generate.status_code, 200, generate.content)
        floor = next(row for section in self.boq(self.project["id"])["sections"]
                     if section["title"] == "Floor finishes" for row in section["items"])
        self.assertEqual(floor["effective_quantity"], "22.040")


class RoomBoundaryRejectTests(MeasureBase):
    def test_rejected_boundary_is_kept_but_never_billed(self):
        room = setup.create_room_boundary(
            Project.objects.get(id=self.project["id"]),
            {"name": "Store", "sheet_id": self.sheet_id, "length": "3", "width": "2"}, by="QS")
        self.assertEqual(room["status"], "proposed")
        response = self.json_patch(f"/api/room-boundaries/{room['id']}", {"reject": True, "reason": "Derived outline is wrong"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["room"]["status"], "superseded")
        measurements = Measurement.objects.filter(room_boundary_id=room["id"])
        self.assertTrue(measurements.exists())
        self.assertTrue(all(m.status == "excluded" for m in measurements))
        response = self.json_post(f"/api/projects/{self.project['id']}/boq/generate-measured", {"work_sections": ["floor_finish", "skirting"]})
        self.assertEqual(response.status_code, 200, response.content)
        titles = [s["title"] for s in response.json()["boq"]["sections"]]
        self.assertNotIn("Floor finishes", titles)


import shutil as _shutil
import unittest as _unittest


@_unittest.skipUnless(_shutil.which("soffice") or _shutil.which("libreoffice"), "LibreOffice (soffice) is not installed: UNVERIFIED in a real spreadsheet engine")
class LibreOfficePrecisionTests(PrecisionTests):
    """The half-even tie and fractional quantities, recalculated by headless LibreOffice (CI)."""

    def test_libreoffice_half_even_and_fractional(self):
        import importlib.util
        import os
        import tempfile
        from pathlib import Path

        script = Path(__file__).resolve().parents[3] / "scripts" / "validate_workbook.py"
        spec = importlib.util.spec_from_file_location("validate_workbook", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.item.rate = D("1234.57")
        self.item.rounding = {"places": 2, "mode": "half_even", "stage": "final"}
        self.item.save()
        for length, height, expected in (("3.000", "1.675", "5.020"), ("3.000", "1.685", "5.060"), ("3.333", "2.777", "9.260")):
            setup.classify_wall(self.wall, {"length_m": length, "height_m": height}, by="QS")
            self.item.refresh_from_db()
            self.assertEqual(self.item.effective_quantity, D(expected))
            data = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=draft").content
            ws = load_workbook(io.BytesIO(data))["Bill of Quantities"]
            row = next(r for r in range(6, ws.max_row + 1) if ws.cell(row=r, column=16).value == str(self.item.id))
            handle = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
            handle.write(data)
            handle.close()
            try:
                values = module.recalc_libreoffice(handle.name, module.soffice())
            finally:
                os.unlink(handle.name)
            self.assertAlmostEqual(float(values[f"'Bill of Quantities'!D{row}"]), float(expected), places=9)
            self.assertAlmostEqual(float(values[f"'Bill of Quantities'!F{row}"]), float(self.item.amount), places=9)
