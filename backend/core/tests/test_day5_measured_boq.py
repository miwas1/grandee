"""Day 5 live BOQ integration: generation, typed quantities, recalculation,
contributions, review workflow, editable workbook and annotated PDF.

Synthetic fixtures with exact expected values (not detection accuracy).
"""
from __future__ import annotations

import io
import os
import tempfile
from decimal import Decimal

from django.test import override_settings
from openpyxl import load_workbook

from core.models import BOQEntityLink, BOQItem, Measurement, MeasurementAdjustment
from core.services import description_ai
from core.services import measurement_service as ms
from core.services import measurement_setup as setup
from core.tests.day5_measure_fixtures import FLAGS, MeasureBase, confirmed

D = Decimal


def pycel_values(data: bytes, cells: list[str]) -> dict:
    from pycel import ExcelCompiler

    handle = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    try:
        handle.write(data)
        handle.close()
        compiler = ExcelCompiler(filename=handle.name)
        return {cell: compiler.evaluate(cell) for cell in cells}
    finally:
        os.unlink(handle.name)


class MeasuredBoqBase(MeasureBase):
    def setUp(self):
        super().setUp()
        self.standard_wall()
        setup.classify_wall(self.wall, {"position": "internal", "material": "Sandcrete blockwork", "material_confirmed": True,
                                        "thickness_m": "0.225", "thickness_confirmed": True}, by="QS")
        for m in Measurement.objects.filter(wall_run=self.wall):
            for adj in m.adjustments.filter(status="proposed"):
                ms.approve_adjustment(adj, by="QS")
        self.room = setup.create_room_boundary(
            self.wall.sheet.drawing.project,
            {"name": "Bedroom 1", "sheet_id": self.sheet_id, "length": "5", "width": "4", "confirm": True,
             "adjacent_wall_run_ids": [str(self.wall.id)]}, by="QS")
        skirting = Measurement.objects.get(room_boundary_id=self.room["id"], work_item="skirting")
        for adj in skirting.adjustments.all():
            ms.approve_adjustment(adj, by="QS")

    def generate(self, **options):
        response = self.json_post(f"/api/projects/{self.project['id']}/boq/generate-measured", options)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def items(self) -> dict:
        boq = self.boq(self.project["id"])
        return {(s["title"], i["description"]): i for s in boq["sections"] for i in s["items"]}

    def item(self, section_title: str) -> dict:
        boq = self.boq(self.project["id"])
        for section in boq["sections"]:
            if section["title"] == section_title:
                return section["items"][0]
        raise AssertionError(f"No section {section_title}: {[s['title'] for s in boq['sections']]}")

    def set_rate(self, item_id, rate):
        response = self.json_patch(f"/api/items/{item_id}", {"rate": rate})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()


class GenerationTests(MeasuredBoqBase):
    def test_generate_bill_sections_and_typed_quantities(self):
        result = self.generate()
        titles = [s["title"] for s in result["boq"]["sections"]]
        for expected in ("Doors", "Windows", "Masonry and blockwork", "Internal plastering", "Floor finishes", "Skirting"):
            self.assertIn(expected, titles)
        self.assertNotIn("External rendering", titles)  # no external faces confirmed: not generated
        self.assertNotIn("Ceiling finishes", titles)  # no confirmed ceiling geometry
        block = self.item("Masonry and blockwork")
        self.assertEqual(block["quantity_type"], "area")
        self.assertEqual(block["unit"], "m2")
        self.assertEqual(block["display_unit"], "m²")
        self.assertEqual(block["effective_quantity"], "13.230")
        self.assertEqual(block["description"], "225 mm Sandcrete blockwork walling — Ground Floor")
        plaster = self.item("Internal plastering")
        self.assertEqual(plaster["effective_quantity"], "26.460")  # two faces x 13.23
        self.assertEqual(self.item("Floor finishes")["effective_quantity"], "20.000")
        self.assertEqual(self.item("Skirting")["effective_quantity"], "17.100")
        doors = self.item("Doors")
        self.assertEqual((doors["quantity_type"], doors["effective_quantity"], doors["linked_count"]), ("count", "1.000", 1))
        self.assertEqual(self.item("Windows")["effective_quantity"], "2.000")
        # Idempotent: generating again creates nothing new.
        again = self.generate()
        self.assertEqual(again["created_items"], [])
        self.assertEqual(again["attached"], 0)
        # Derived typed links mirror deductions without new occurrences.
        block_links = BOQEntityLink.objects.filter(item_id=block["id"], role="deduction")
        self.assertEqual(block_links.count(), 3)
        self.assertEqual(self.door_count(), 1)

    def test_dry_run_preview_changes_nothing(self):
        report = self.generate(dry_run=True)
        self.assertTrue(report["dry_run"])
        self.assertTrue(report["items"])
        self.assertFalse(BOQItem.objects.filter(section__project_id=self.project["id"]).exists())

    def test_confirmed_mode_only_includes_verified(self):
        result = self.generate(quantity_mode="confirmed", work_sections=["masonry"])
        self.assertTrue(result["skipped_unverified"])
        self.assertFalse(any(s["title"] == "Masonry and blockwork" for s in result["boq"]["sections"]))
        ms.verify_measurement(Measurement.objects.get(wall_run=self.wall, work_item="blockwork"), by="QS")
        result = self.generate(quantity_mode="confirmed", work_sections=["masonry"])
        self.assertEqual(self.item("Masonry and blockwork")["effective_quantity"], "13.230")

    def test_specifications_never_merge_and_unclassified_goes_to_review(self):
        second, _e = self.wall_run([(318, 274), (318, 466)], length="6.000", height="3.000", label="W2")
        setup.classify_wall(second, {"position": "internal", "material": "Sandcrete blockwork", "material_confirmed": True,
                                     "thickness_m": "0.150", "thickness_confirmed": True}, by="QS")
        third, _e = self.wall_run([(414, 274), (414, 466)], length="4.000", height="3.000", label="W3")
        setup.classify_wall(third, {"position": "internal"}, by="QS")
        self.generate(work_sections=["masonry"])
        boq = self.boq(self.project["id"])
        masonry = next(s for s in boq["sections"] if s["title"] == "Masonry and blockwork")
        self.assertEqual(sorted(i["description"] for i in masonry["items"]),
                         ["150 mm Sandcrete blockwork walling — Ground Floor", "225 mm Sandcrete blockwork walling — Ground Floor"])
        review = next(s for s in boq["sections"] if s["title"] == "Items requiring review")
        self.assertEqual(len(review["items"]), 1)
        self.assertIn("not classified", review["items"][0]["description"])
        # Incompatible rows refuse to merge.
        response = self.json_post(f"/api/items/{masonry['items'][0]['id']}/merge-measured", {"source_ids": [masonry["items"][1]["id"]]})
        self.assertEqual(response.status_code, 409, response.content)

    def test_manual_wording_is_preserved(self):
        self.generate(work_sections=["masonry"])
        block = self.item("Masonry and blockwork")
        self.json_patch(f"/api/items/{block['id']}", {"description": "Hollow sandcrete walling as spec section 4"})
        self.generate(work_sections=["masonry"])
        response = self.json_post(f"/api/projects/{self.project['id']}/boq/descriptions/regenerate", {})
        self.assertIn(block["id"], response.json()["kept_user_wording"])
        self.assertEqual(self.item("Masonry and blockwork")["description"], "Hollow sandcrete walling as spec section 4")


class RecalculationTests(MeasuredBoqBase):
    def test_door_width_correction_flows_to_money_without_touching_unrelated_rows(self):
        self.generate()
        block = self.item("Masonry and blockwork")
        plaster = self.item("Internal plastering")
        floor = self.item("Floor finishes")
        doors = self.item("Doors")
        self.set_rate(block["id"], "12500.00")
        self.set_rate(plaster["id"], "1800.00")
        self.set_rate(floor["id"], "6500.00")
        self.set_rate(doors["id"], "85000.00")
        boq = self.boq(self.project["id"])
        before = {i["id"]: i for s in boq["sections"] for i in s["items"]}
        self.assertEqual(before[block["id"]]["amount"], "165375.00")  # 13.23 x 12,500
        self.assertEqual(before[plaster["id"]]["amount"], "47628.00")  # 26.46 x 1,800
        # Preview the correction first: nothing is written.
        m = Measurement.objects.get(wall_run=self.wall, work_item="blockwork")
        door_adj = m.adjustments.get(occurrence_id=self.door["id"])
        preview = self.json_patch(f"/api/adjustments/{door_adj.id}", {"width": "1.0", "reason": "Site measure", "approve": True, "preview": True}).json()
        self.assertFalse(preview["applied"])
        changed = {row["id"]: row for row in preview["items"]}
        self.assertEqual(changed[block["id"]]["quantity_after"], "13.020")
        self.assertNotIn(doors["id"], changed)
        self.assertEqual(self.item("Masonry and blockwork")["effective_quantity"], "13.230")
        # Correct the door on the drawing (the physical occurrence).
        response = self.json_patch(f"/api/entities/{self.door['id']}", {"attributes": {"width_m": confirmed("1.000"), "height_m": confirmed("2.100")}})
        self.assertEqual(response.status_code, 200, response.content)
        for adj in MeasurementAdjustment.objects.filter(occurrence_id=self.door["id"], status="proposed"):
            ms.approve_adjustment(adj, by="QS")
        boq = self.boq(self.project["id"])
        after = {i["id"]: i for s in boq["sections"] for i in s["items"]}
        self.assertEqual(after[block["id"]]["effective_quantity"], "13.020")
        self.assertEqual(after[block["id"]]["amount"], "162750.00")
        self.assertEqual(after[plaster["id"]]["effective_quantity"], "26.040")
        self.assertEqual(after[plaster["id"]]["amount"], "46872.00")
        # Unrelated rows unchanged.
        self.assertEqual(after[floor["id"]]["amount"], before[floor["id"]]["amount"])
        # The door is still one physical occurrence; its new confirmed width is a
        # different door specification, so the Day 3 count path regroups it into
        # its own row (which needs a rate) rather than merging specifications.
        door_rows = [i for s in boq["sections"] if s["title"] == "Doors" for i in s["items"]]
        self.assertEqual(sum(D(i["effective_quantity"]) for i in door_rows), D("1"))
        self.assertEqual(self.door_count(), 1)
        self.assertTrue(boq["incomplete"])
        expected_total = sum(D(i["amount"]) for i in after.values() if i["amount"])
        self.assertEqual(D(boq["total"]), expected_total)

    def test_contributions_for_one_door(self):
        self.generate()
        data = self.client.get(f"/api/entities/{self.door['id']}/contributions").json()
        roles = sorted(row["role"] for row in data["contributions"])
        # One door: its count, one blockwork deduction, a deduction per applicable plaster and paint face, one skirting interruption.
        self.assertEqual(roles, ["blockwork_deduction", "count", "internal_paint_deduction", "internal_paint_deduction",
                                 "internal_plaster_deduction", "internal_plaster_deduction", "skirting_interruption"])
        self.assertEqual(data["physical_count"], 1)
        window = self.client.get(f"/api/entities/{self.window1['id']}/contributions").json()
        self.assertNotIn("skirting_interruption", [row["role"] for row in window["contributions"]])

    def test_pending_measured_row_is_never_priced_as_zero(self):
        self.generate(work_sections=["masonry"])
        block = self.item("Masonry and blockwork")
        self.set_rate(block["id"], "12500.00")
        setup.classify_wall(self.wall, {"height_m": None}, by="QS")
        row = self.item("Masonry and blockwork")
        self.assertFalse(row["quantity_available"])
        self.assertIsNone(row["amount"])
        self.assertEqual(row["review_status"], "pending_measurement")
        self.assertTrue(self.boq(self.project["id"])["incomplete"])

    def test_stale_version_is_refused(self):
        m = Measurement.objects.get(wall_run=self.wall, work_item="blockwork")
        response = self.json_patch(f"/api/measurements/{m.id}/inputs/height", {"value": "2.7", "unit": "m", "note": "check", "expected_version": m.version - 1})
        self.assertEqual(response.status_code, 409)
        response = self.json_patch(f"/api/measurements/{m.id}/inputs/height", {"value": "2700", "unit": "mm", "note": "Section A-A", "expected_version": m.version})
        self.assertEqual(response.status_code, 200, response.content)
        m.refresh_from_db()
        self.assertEqual(m.gross, D("16.2"))
        self.assertEqual(m.status, Measurement.Status.MANUALLY_ADJUSTED)


class EditingTests(MeasuredBoqBase):
    def test_rows_insert_duplicate_move_renumber_and_undo(self):
        self.generate(work_sections=["masonry"])
        block = self.item("Masonry and blockwork")
        section_id = block["section_id"]
        heading = self.json_post(f"/api/sections/{section_id}/rows", {"row_kind": "subheading", "description": "Ground floor walls", "position": 0}).json()
        self.assertEqual(heading["row_kind"], "subheading")
        copy = self.json_post(f"/api/items/{block['id']}/duplicate", {}).json()
        self.assertEqual(copy["measurement_count"], 0)  # quantities are never duplicated
        self.assertFalse(copy["quantity_available"])
        self.json_post(f"/api/items/{copy['id']}/move", {"position": 1})
        boq = self.json_post(f"/api/sections/{section_id}/renumber", {}).json()
        rows = next(s for s in boq["sections"] if s["id"] == section_id)["items"]
        self.assertEqual([r["code"] for r in rows], ["", "MW.01", "MW.02"])
        self.assertEqual(rows[1]["id"], copy["id"])
        undo = self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        self.assertEqual(undo.status_code, 200, undo.content)
        rows = next(s for s in self.boq(self.project["id"])["sections"] if s["id"] == section_id)["items"]
        self.assertNotEqual([r["code"] for r in rows], ["", "MW.01", "MW.02"])

    def test_split_and_merge_measured_rows_with_undo(self):
        self.generate(work_sections=["internal_plaster"])
        plaster = self.item("Internal plastering")
        face_a = Measurement.objects.get(wall_run=self.wall, work_item="internal_plaster", face="a")
        split = self.json_post(f"/api/items/{plaster['id']}/split-measured", {"measurement_ids": [str(face_a.id)]}).json()
        self.assertEqual(split["original"]["effective_quantity"], "13.230")
        self.assertEqual(split["new"]["effective_quantity"], "13.230")
        merged = self.json_post(f"/api/items/{plaster['id']}/merge-measured", {"source_ids": [split["new"]["id"]]}).json()
        self.assertEqual(merged["item"]["effective_quantity"], "26.460")
        self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        restored = BOQItem.objects.get(id=split["new"]["id"])
        self.assertEqual(restored.effective_quantity, D("13.230"))
        self.assertEqual(BOQItem.objects.get(id=plaster["id"]).effective_quantity, D("13.230"))

    def test_manual_quantity_needs_documented_source(self):
        section = self.json_post(f"/api/projects/{self.project['id']}/sections", {"title": "Sundries"}).json()
        row = self.json_post(f"/api/sections/{section['id']}/rows", {"quantity_type": "manual", "description": "Make good", "unit": "m"}).json()
        bad = self.json_patch(f"/api/items/{row['id']}/typed", {"manual_quantity": "12.5"})
        self.assertEqual(bad.status_code, 400)
        good = self.json_patch(f"/api/items/{row['id']}/typed", {"manual_quantity": "12.5", "manual_source": "Site measure 12 Dec"}).json()
        self.assertEqual(good["effective_quantity"], "12.500")
        self.assertEqual(self.set_rate(row["id"], "0")["amount"], "0.00")  # zero rate prices at zero
        self.assertIsNone(self.set_rate(row["id"], None)["amount"])  # blank rate stays incomplete

    def test_count_rows_cannot_silently_become_measured(self):
        self.generate(work_sections=["doors"])
        doors = self.item("Doors")
        response = self.json_patch(f"/api/items/{doors['id']}/typed", {"quantity_type": "area"})
        self.assertEqual(response.status_code, 409)


class ReviewAndExportTests(MeasuredBoqBase):
    def test_review_panel_and_reviewed_export_gate(self):
        self.generate()
        panel = self.client.get(f"/api/projects/{self.project['id']}/review-panel").json()
        self.assertIn("not professional certification", panel["note"])
        self.assertGreater(panel["counts"]["unverified_measurements"], 0)
        self.assertGreater(panel["counts"]["unverified_entities"], 0)
        blocked = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=reviewed")
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("unverified measurement", blocked.json()["detail"])
        draft = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=draft")
        self.assertEqual(draft.status_code, 200)
        # Resolve: verify measurements, occurrences and bill rows.
        for m in Measurement.objects.filter(project_id=self.project["id"]).exclude(status__in=["superseded", "excluded"]):
            if m.include_in_boq or m.work_item == "room_perimeter":
                ms.verify_measurement(m, by="QS")
        from core.models import Entity

        for entity in Entity.objects.filter(sheet_id=self.sheet_id):
            self.json_patch(f"/api/entities/{entity.id}", {"verification": "verified"})
        for item in BOQItem.objects.filter(section__project_id=self.project["id"]):
            self.client.post(f"/api/items/{item.id}/verify")
        # Day 6: rows are unpriced, so a priced reviewed issue is refused; quantity-only is explicit.
        reviewed = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=reviewed")
        self.assertEqual(reviewed.status_code, 409, reviewed.content[:500])
        self.assertIn("without a rate", reviewed.json()["detail"])
        reviewed = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=reviewed&pricing=quantity_only")
        self.assertEqual(reviewed.status_code, 200, reviewed.content[:500])

    def test_workbook_formulas_match_server_and_stay_editable(self):
        self.generate()
        block = self.item("Masonry and blockwork")
        plaster = self.item("Internal plastering")
        doors = self.item("Doors")
        windows = self.item("Windows")
        self.set_rate(block["id"], "12500.00")
        self.set_rate(plaster["id"], "1800.00")
        self.set_rate(doors["id"], "85000.00")
        self.set_rate(windows["id"], "0")  # zero rate, not blank
        evil = self.json_post(f"/api/projects/{self.project['id']}/sections", {"title": "=HYPERLINK(\"http://x\",\"y\")"}).json()
        self.json_post(f"/api/sections/{evil['id']}/rows", {"description": "+cmd|' /C calc'!A0", "quantity_type": "manual", "unit": "m"})
        data = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx").content
        wb = load_workbook(io.BytesIO(data))
        self.assertEqual(wb.sheetnames, ["Project Summary", "Bill of Quantities", "Measurement Sheets", "Opening Deductions",
                                         "Room Measurements", "Drawing Register", "Quantity References", "Discrepancies",
                                         "Manual Adjustments", "Verification Summary"])
        boq = wb["Bill of Quantities"]
        rows = {boq.cell(row=r, column=16).value: r for r in range(6, boq.max_row + 1) if boq.cell(row=r, column=16).value}
        self.assertIn("SUMIFS", boq.cell(row=rows[block["id"]], column=4).value)
        self.assertNotIn("COUNTIFS", boq.cell(row=rows[block["id"]], column=4).value)
        self.assertIn("COUNTIFS", boq.cell(row=rows[doors["id"]], column=4).value)
        self.assertEqual(boq.freeze_panes, "A6")
        self.assertTrue(boq.print_title_rows)
        # Formula injection is neutralised: user text is literal.
        texts = [c.value for row in boq.iter_rows() for c in row if isinstance(c.value, str) and "cmd" in c.value]
        self.assertTrue(texts)
        self.assertTrue(all(boq[c.coordinate].data_type == "s" for row in boq.iter_rows() for c in row if c.value == "+cmd|' /C calc'!A0"))
        # Real formula evaluation (pycel) against the server.
        cells = {f"'Bill of Quantities'!D{rows[i]}": i for i in (block["id"], plaster["id"], doors["id"], windows["id"])}
        amounts = {f"'Bill of Quantities'!F{rows[i]}": i for i in (block["id"], plaster["id"], doors["id"], windows["id"])}
        values = pycel_values(data, list(cells) + list(amounts))
        server = {i["id"]: i for s in self.boq(self.project["id"])["sections"] for i in s["items"]}
        for cell, item_id in cells.items():
            self.assertAlmostEqual(float(values[cell]), float(server[item_id]["effective_quantity"]), places=6, msg=cell)
        for cell, item_id in amounts.items():
            self.assertAlmostEqual(float(values[cell]), float(server[item_id]["amount"]), places=2, msg=cell)
        # Edit the door width in Opening Deductions and the rate in the bill; formulas recalculate.
        od = wb["Opening Deductions"]
        for r in range(2, od.max_row + 1):
            if od.cell(row=r, column=7).value == self.door["id"]:
                od.cell(row=r, column=11).value = 1.0
        boq.cell(row=rows[block["id"]], column=5).value = 13000
        out = io.BytesIO()
        wb.save(out)
        edited = pycel_values(out.getvalue(), [f"'Bill of Quantities'!D{rows[block['id']]}", f"'Bill of Quantities'!F{rows[block['id']]}",
                                               f"'Bill of Quantities'!D{rows[plaster['id']]}"])
        self.assertAlmostEqual(float(edited[f"'Bill of Quantities'!D{rows[block['id']]}"]), 13.02, places=6)
        self.assertAlmostEqual(float(edited[f"'Bill of Quantities'!F{rows[block['id']]}"]), 169260.00, places=2)
        self.assertAlmostEqual(float(edited[f"'Bill of Quantities'!D{rows[plaster['id']]}"]), 26.04, places=6)

    def test_annotated_pdf_has_markers(self):
        self.generate()
        response = self.client.get(f"/api/projects/{self.project['id']}/annotated.pdf")
        self.assertEqual(response.status_code, 200)
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(response.content))
        annots = reader.pages[0].get("/Annots") or []
        self.assertGreaterEqual(len(annots), 6)

    def test_ai_description_suggestions_are_validated_and_never_applied_automatically(self):
        self.generate(work_sections=["masonry"])
        item = BOQItem.objects.get(id=self.item("Masonry and blockwork")["id"])

        def transport(text):
            def send(url, headers, payload, timeout):
                return 200, {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 50, "output_tokens": 20}}
            return send

        with self.assertRaises(description_ai.DescriptionAIUnavailable):
            description_ai.suggest(item, transport=transport('{"description": "x"}'))  # no project consent
        project = item.section.project
        project.ai_enabled = True
        project.save()
        bad = description_ai.suggest(item, transport=transport('{"description": "225 mm reinforced sandcrete blockwork walling 9 inch"}'))
        self.assertEqual(bad["status"], "rejected")
        self.assertTrue(any(e.startswith("invented_numbers") for e in bad["errors"]))
        self.assertTrue(any("reinforced" in e for e in bad["errors"]))
        item.refresh_from_db()
        self.assertEqual(item.description, "225 mm Sandcrete blockwork walling — Ground Floor")
        good = description_ai.suggest(item, transport=transport('{"description": "Sandcrete blockwork walling, 225 mm thick — Ground Floor"}'))
        self.assertEqual(good["status"], "valid")
        item.refresh_from_db()
        self.assertEqual(item.description, "225 mm Sandcrete blockwork walling — Ground Floor")
        description_ai.apply(item, by="QS")
        item.refresh_from_db()
        self.assertEqual(item.description, "Sandcrete blockwork walling, 225 mm thick — Ground Floor")


class FlagOffTests(MeasureBase):
    def test_flag_off_keeps_count_path_and_hides_endpoints(self):
        with self.settings(GRANDEE_ENABLE_MEASURED_BOQ=False):
            self._flag_off()

    def _flag_off(self):
        status = self.client.get("/api/day5/measure/status").json()
        self.assertFalse(status["measured_boq_enabled"])
        response = self.json_post(f"/api/projects/{self.project['id']}/boq/generate-measured", {})
        self.assertEqual(response.status_code, 409)
        section = self.json_post(f"/api/projects/{self.project['id']}/sections", {"title": "Doors"}).json()
        item = self.create_item(section["id"], code="D.01", description="Door", rate="85000.00")
        self.mark_pt("D01", 246, 300, boq_item_id=item["id"])
        boq = self.boq(self.project["id"])
        row = boq["sections"][0]["items"][0]
        self.assertEqual((row["quantity_type"], row["effective_quantity"], row["amount"]), ("count", "1.000", "85000.00"))
        parity = self.client.get(f"/api/projects/{self.project['id']}/boq-links/parity")
        self.assertEqual(parity.status_code, 200)
