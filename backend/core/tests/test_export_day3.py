"""Day 3 Excel export: breakdown, history, reviewed mode, formulas and literals."""
from __future__ import annotations

import io
import shutil
import tempfile
from decimal import Decimal

from django.utils import timezone
from openpyxl import load_workbook

from core.models import BOQItem, Entity, Project, Sheet
from core.tests.base import GrandeeAPITestCase

try:  # Test-only dependency from requirements-dev.txt.
    from pycel import ExcelCompiler
except ImportError:  # pragma: no cover
    ExcelCompiler = None


class ExportDay3Base(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project("Day 3 export")
        self.project_obj = Project.objects.get(id=self.project["id"])
        self.drawing = self.upload_blank(self.project["id"], pages=3)
        sheets = self.drawing["sheets"]
        self.sheet_ids = [sheet["id"] for sheet in sheets]
        self.sheet_objs = [Sheet.objects.get(id=sheet_id) for sheet_id in self.sheet_ids]
        self.patch_sheet(
            self.sheet_ids[0],
            {"sheet_number": "A101", "title": "Ground floor", "revision": "01", "floor": "=2+2"},
        )
        self.patch_sheet(
            self.sheet_ids[1],
            {"sheet_number": "A102", "title": "First floor", "revision": "02", "floor": "First Floor"},
        )
        self.patch_sheet(
            self.sheet_ids[2],
            {
                "sheet_number": "A103",
                "title": "Duplicate view",
                "revision": "01",
                "floor": "Ground Floor",
                "counts_toward_quantities": False,
            },
        )
        self.section = self.json_post(
            f"/api/projects/{self.project['id']}/sections",
            {"code": "1", "title": "Doors and windows"},
        ).json()
        self.doors = self.create_item(
            self.section["id"],
            code="1.1",
            description="Door, single swing, type D01",
            rate="85000",
        )
        self.windows = self.create_item(
            self.section["id"],
            code="1.2",
            description="Window, sliding, type W01",
            rate="1234.56",
        )
        self.frames = self.create_item(
            self.section["id"],
            code="1.3",
            description="Frames",
            rate="999.99",
            override_quantity="4.5",
            override_reason="=2+2",
        )
        self.unpriced = self.create_item(
            self.section["id"],
            code="1.4",
            description="=SUM(A1:A2)",
            rate=None,
        )
        self.items = {
            "1.1": self.doors,
            "1.2": self.windows,
            "1.3": self.frames,
            "1.4": self.unpriced,
        }

        self.e1 = self.make_entity(
            0, "D01", 0.1, 0.1, label="D01-1", tag="D01", subtype="single_swing",
            bbox=[0.1, 0.1, 0.2, 0.2], verification="verified", source="detected",
        )
        self.e2 = self.make_entity(
            1, "D01", 0.3, 0.3, label="D01-2", tag="D01", subtype="single_swing",
            bbox=[0.3, 0.3, 0.4, 0.4], source="detected",
        )
        self.e3 = self.make_entity(
            0, "D01", 0.6, 0.6, label="D01-3", tag="D01", subtype="single_swing",
            bbox=[0.6, 0.6, 0.7, 0.7], verification="rejected", source="detected",
        )
        self.w1 = self.make_entity(
            0, "W01", 0.2, 0.5, label="W01-1", tag="W01", subtype="sliding",
            bbox=[0.2, 0.5, 0.3, 0.6], verification="verified",
        )
        self.w2 = self.make_entity(
            0, "W01", 0.4, 0.5, label="W01-2", tag="W01", subtype="sliding",
            bbox=[0.4, 0.5, 0.5, 0.6]
        )
        self.u1 = self.make_entity(
            0, "D01", 0.8, 0.1, label="=1+1", tag="=CMD()", verification="verified"
        )
        # On an excluded sheet (a duplicate view) and unlinked: never generated
        # or counted toward quantities.
        self.excluded = self.make_entity(
            2, "D01", 0.2, 0.2, label="D01-EX", tag="D01", source="detected"
        )

        self.link(self.doors, [self.e1, self.e2, self.e3])
        self.link(self.windows, [self.w1, self.w2])
        self.link(self.unpriced, [self.u1])
        self.json_patch(
            f"/api/items/{self.doors['id']}",
            {"quantity_adjustment": "1", "adjustment_reason": "Frame allowance"},
        )
        self.json_patch(
            f"/api/items/{self.windows['id']}",
            {"quantity_adjustment": "0.5", "adjustment_reason": "=1+1"},
        )
        Entity.objects.filter(id=self.e3["id"]).update(rejection_reason="Duplicate")

    def patch_sheet(self, sheet_id, payload):
        response = self.json_patch(f"/api/sheets/{sheet_id}", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def make_entity(self, sheet_index, type_code, x, y, **fields):
        source = fields.pop("source", "manual")
        marker = self.mark(
            self.sheet_ids[sheet_index],
            type_code,
            x,
            y,
            label=fields.pop("label", ""),
            source=source,
        )
        fields.setdefault("tag", "")
        fields.setdefault("subtype", "")
        response = self.json_patch(f"/api/entities/{marker['id']}", fields)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def link(self, item, entities):
        response = self.json_post(
            f"/api/items/{item['id']}/links", {"entity_ids": [entity["id"] for entity in entities]}
        )
        self.assertEqual(response.status_code, 200, response.content)

    def download(self, mode=None):
        url = f"/api/projects/{self.project['id']}/export.xlsx"
        if mode is not None:
            url += f"?mode={mode}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content)
        return load_workbook(io.BytesIO(response.content), data_only=False)

    def server_rows(self):
        boq = self.boq(self.project["id"])
        return boq, {row["code"]: row for section in boq["sections"] for row in section["items"]}

    def tmp_dir(self):
        directory = tempfile.mkdtemp(prefix="grandee-day3-xlsx-")
        self.addCleanup(shutil.rmtree, directory, True)
        return directory

    def verify_all(self):
        for entity in (self.e2, self.w2):
            response = self.json_patch(f"/api/entities/{entity['id']}", {"verification": "verified"})
            self.assertEqual(response.status_code, 200, response.content)
        for item in self.items.values():
            response = self.client.post(f"/api/items/{item['id']}/verify")
            self.assertEqual(response.status_code, 200, response.content)


class ExportStructureTests(ExportDay3Base):
    def test_sheets_columns_header_and_literal_text(self):
        workbook = self.download()
        self.assertEqual(
            workbook.sheetnames,
            ["BOQ", "Breakdown", "References", "Adjustments", "History", "Issued references"],
        )
        boq = workbook["BOQ"]
        self.assertIn("DRAFT", boq["A1"].value)
        status_row = next(
            row for row in range(1, boq.max_row + 1) if boq.cell(row=row, column=1).value == "Status"
        )
        self.assertIn("DRAFT", boq.cell(row=status_row, column=2).value)
        generated_row = next(
            row for row in range(1, boq.max_row + 1) if boq.cell(row=row, column=1).value == "Generated"
        )
        self.assertTrue(boq.cell(row=generated_row, column=2).value)
        headers = [boq.cell(row=10, column=col).value for col in range(1, 20)]
        for header in (
            "Drawing references",
            "Verification status",
            "Flags",
            "Item ID",
            "Grid references",
            "Verification",
        ):
            self.assertIn(header, headers)

        rows = {}
        for row in range(1, boq.max_row + 1):
            code = boq.cell(row=row, column=1).value
            if code in self.items:
                rows[code] = row
        door_row = rows["1.1"]
        # Linked is a live COUNTIFS over References (rejected excluded).
        linked_formula = boq.cell(row=door_row, column=7).value
        self.assertIsInstance(linked_formula, str)
        self.assertTrue(linked_formula.startswith("=COUNTIFS("), linked_formula)
        self.assertIn('"<>rejected"', linked_formula)
        self.assertIn("IF(I", boq.cell(row=door_row, column=4).value)
        self.assertIn("COUNTIFS", boq.cell(row=door_row, column=4).value)
        self.assertIn("A101 · Ground floor · Rev 01", boq.cell(row=door_row, column=16).value)
        self.assertIn("A102 · First floor · Rev 02", boq.cell(row=door_row, column=16).value)
        self.assertIn("1 verified, 1 unverified, 1 rejected", boq.cell(row=door_row, column=17).value)
        self.assertEqual(boq.cell(row=door_row, column=19).value, self.doors["id"])
        self.assertEqual(boq.cell(row=door_row, column=19).data_type, "s")

        # User text starting with '=' stays literal text everywhere.
        literal_row = rows["1.4"]
        self.assertEqual(boq.cell(row=literal_row, column=2).value, "=SUM(A1:A2)")
        self.assertEqual(boq.cell(row=literal_row, column=2).data_type, "s")
        self.assertEqual(boq.cell(row=rows["1.3"], column=10).value, "=2+2")
        self.assertEqual(boq.cell(row=rows["1.3"], column=10).data_type, "s")

        refs = workbook["References"]
        ref_headers = [refs.cell(row=1, column=col).value for col in range(1, 34)]
        for header in (
            "Tag", "Subtype", "BBox x0", "BBox y0", "BBox x1", "BBox y1",
            "Sheet ID", "Drawing ID", "Bill row ID", "Sheet counts toward quantities",
            "Counts in quantity",
        ):
            self.assertIn(header, ref_headers)
        ref_rows = [
            {ref_headers[col - 1]: refs.cell(row=row, column=col).value for col in range(1, 34)}
            for row in range(2, refs.max_row + 1)
        ]
        by_id = {row["Entity ID"]: row for row in ref_rows}
        self.assertEqual(
            set(by_id),
            {
                self.e1["id"], self.e2["id"], self.e3["id"],
                self.w1["id"], self.w2["id"], self.u1["id"],
            },
        )
        self.assertNotIn(self.excluded["id"], by_id)
        row = by_id[self.e1["id"]]
        self.assertEqual(row["Tag"], "D01")
        self.assertEqual(row["Subtype"], "single_swing")
        self.assertEqual(
            [row["BBox x0"], row["BBox y0"], row["BBox x1"], row["BBox y1"]],
            [0.1, 0.1, 0.2, 0.2],
        )
        self.assertEqual(row["Sheet ID"], self.sheet_ids[0])
        self.assertEqual(row["Drawing ID"], self.drawing["id"])
        self.assertEqual(row["Bill row ID"], self.doors["id"])
        self.assertEqual(row["Counts in quantity"], "Yes")
        self.assertEqual(row["Sheet counts toward quantities"], "Yes")
        rejected = by_id[self.e3["id"]]
        self.assertEqual(rejected["Entity verification"], "rejected")
        self.assertEqual(rejected["Counts in quantity"], "No")
        literal = by_id[self.u1["id"]]
        self.assertEqual(literal["Reference"], "=1+1")
        self.assertEqual(refs.cell(row=2 + list(by_id).index(self.u1["id"]), column=4).data_type, "s")
        self.assertEqual(literal["Tag"], "=CMD()")
        self.assertEqual(literal["Floor"], "=2+2")
        literal_row_index = 2 + list(by_id).index(self.u1["id"])
        self.assertEqual(refs.cell(row=literal_row_index, column=23).data_type, "s")
        self.assertEqual(refs.cell(row=literal_row_index, column=15).data_type, "s")
        self.assertEqual(refs.cell(row=literal_row_index, column=2).value, "=SUM(A1:A2)")
        self.assertEqual(refs.cell(row=literal_row_index, column=2).data_type, "s")

        breakdown = workbook["Breakdown"]
        bd_headers = [breakdown.cell(row=1, column=col).value for col in range(1, 13)]
        self.assertEqual(
            bd_headers,
            [
                "Bill item", "Description", "Bill row ID", "Sheet", "Sheet ID", "Floor",
                "Confirmed", "Pending", "Total", "Rejected",
                "Sheet counts toward quantities", "Drawing",
            ],
        )
        bd_rows = [
            {bd_headers[col - 1]: breakdown.cell(row=row, column=col).value for col in range(1, 13)}
            for row in range(2, breakdown.max_row + 1)
        ]
        keys = {(row["Bill item"], row["Sheet ID"]) for row in bd_rows}
        self.assertEqual(
            keys,
            {
                ("1.1", self.sheet_ids[0]),
                ("1.1", self.sheet_ids[1]),
                ("1.2", self.sheet_ids[0]),
                ("1.4", self.sheet_ids[0]),
            },
        )
        self.assertNotIn(("1.1", self.sheet_ids[2]), keys)
        self.assertNotIn(("1.3", self.sheet_ids[0]), keys)
        door_a101 = next(
            row for row in bd_rows if row["Bill item"] == "1.1" and row["Sheet ID"] == self.sheet_ids[0]
        )
        self.assertEqual(door_a101["Floor"], "=2+2")
        self.assertEqual(
            breakdown.cell(row=2 + bd_rows.index(door_a101), column=6).data_type, "s"
        )
        for column in (7, 8, 9, 10):
            self.assertIn("COUNTIFS", breakdown.cell(row=2, column=column).value)

        adjustments = workbook["Adjustments"]
        reasons = {
            adjustments.cell(row=row, column=5).value: adjustments.cell(row=row, column=5).data_type
            for row in range(2, adjustments.max_row + 1)
        }
        self.assertEqual(reasons.get("=1+1"), "s")
        self.assertIn("Frame allowance", reasons)
        self.assertIn("=2+2", reasons)

    def test_history_sheet_lists_actions_ids_and_undo(self):
        workbook = self.download()
        history = workbook["History"]
        headers = [history.cell(row=1, column=col).value for col in range(1, 10)]
        self.assertEqual(
            headers,
            ["Entry ID", "Recorded", "Action", "Group ID", "Entity ID", "Item ID", "Section ID", "Undone", "Undone at"],
        )
        rows = [
            {headers[col - 1]: history.cell(row=row, column=col).value for col in range(1, 10)}
            for row in range(2, history.max_row + 1)
        ]
        actions = {row["Action"] for row in rows}
        self.assertIn("bill.link", actions)
        link_rows = [row for row in rows if row["Action"] == "bill.link"]
        self.assertIn(self.e1["id"], {row["Entity ID"] for row in link_rows})
        self.assertTrue(all(row["Recorded"] for row in link_rows))
        item_rows = [row for row in rows if row["Item ID"] == self.doors["id"]]
        self.assertTrue(item_rows, "Expected history rows for the bill item")
        self.assertTrue(
            all(row["Section ID"] in (None, "", self.section["id"]) for row in item_rows)
        )

        # Undo the newest history group and confirm the History sheet marks it.
        response = self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        self.assertEqual(response.status_code, 200, response.content)
        workbook = self.download()
        history = workbook["History"]
        rows = [
            {headers[col - 1]: history.cell(row=row, column=col).value for col in range(1, 10)}
            for row in range(2, history.max_row + 1)
        ]
        self.assertTrue(any(row["Undone"] == "Yes" and row["Undone at"] for row in rows))

    def test_default_mode_is_draft_and_invalid_mode_is_400(self):
        default = self.download()
        self.assertIn("DRAFT", default["BOQ"]["A1"].value)
        explicit = self.download("draft")
        self.assertIn("DRAFT", explicit["BOQ"]["A1"].value)
        response = self.client.get(
            f"/api/projects/{self.project['id']}/export.xlsx?mode=final"
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.get(
            "/api/projects/00000000-0000-0000-0000-000000000000/export.xlsx"
        )
        self.assertEqual(response.status_code, 404)


class ExportFormulaTests(ExportDay3Base):
    def test_formulas_recompute_to_server_totals(self):
        if ExcelCompiler is None:
            self.skipTest("pycel is not installed (pip install -r requirements-dev.txt)")
        boq_payload, server_rows = self.server_rows()
        self.assertEqual(server_rows["1.1"]["linked_count"], 2)
        self.assertEqual(server_rows["1.1"]["effective_quantity"], "3.000")
        self.assertEqual(server_rows["1.1"]["amount"], "255000.00")
        self.assertEqual(server_rows["1.2"]["effective_quantity"], "2.500")
        self.assertEqual(server_rows["1.2"]["amount"], "3086.40")
        self.assertEqual(server_rows["1.3"]["effective_quantity"], "4.500")
        self.assertEqual(server_rows["1.3"]["amount"], "4499.96")
        self.assertEqual(server_rows["1.4"]["effective_quantity"], "1.000")
        self.assertIsNone(server_rows["1.4"]["amount"])
        self.assertEqual(Decimal(boq_payload["total"]), Decimal("262586.36"))

        path = f"{self.tmp_dir()}/day3.xlsx"
        with open(path, "wb") as handle:
            handle.write(self.client.get(f"/api/projects/{self.project['id']}/export.xlsx").content)
        workbook = load_workbook(path)
        compiler = ExcelCompiler(filename=path)
        boq = workbook["BOQ"]
        found = {}
        total_row = None
        for row in range(1, boq.max_row + 1):
            code = boq.cell(row=row, column=1).value
            if code in server_rows:
                found[code] = row
            if boq.cell(row=row, column=2).value == "TOTAL":
                total_row = row
        self.assertEqual(set(found), set(server_rows))
        for code, row in found.items():
            quantity = compiler.evaluate(f"BOQ!D{row}")
            amount = compiler.evaluate(f"BOQ!F{row}")
            expected = server_rows[code]
            self.assertAlmostEqual(
                float(quantity), float(expected["effective_quantity"]), places=6, msg=code
            )
            if expected["amount"] is None:
                self.assertIn(amount, ("", None), code)
            else:
                self.assertEqual(
                    Decimal(str(amount)).quantize(Decimal("0.01")),
                    Decimal(expected["amount"]),
                    code,
                )
        excel_total = Decimal(str(compiler.evaluate(f"BOQ!F{total_row}"))).quantize(Decimal("0.01"))
        self.assertEqual(excel_total, Decimal(boq_payload["total"]))

        # Breakdown COUNTIFS match per row × sheet counts (rejected excluded).
        breakdown = workbook["Breakdown"]
        expected_breakdown = {
            ("1.1", self.sheet_ids[0]): (1, 0, 1, 1),
            ("1.1", self.sheet_ids[1]): (0, 1, 1, 0),
            ("1.2", self.sheet_ids[0]): (1, 1, 2, 0),
            ("1.4", self.sheet_ids[0]): (1, 0, 1, 0),
        }
        seen = {}
        for row in range(2, breakdown.max_row + 1):
            key = (breakdown.cell(row=row, column=1).value, breakdown.cell(row=row, column=5).value)
            seen[key] = tuple(
                int(compiler.evaluate(f"Breakdown!{column}{row}")) for column in ("G", "H", "I", "J")
            )
        self.assertEqual(seen, expected_breakdown)


class ReviewedExportTests(ExportDay3Base):
    def test_reviewed_refused_then_allowed_after_verification(self):
        response = self.client.get(
            f"/api/projects/{self.project['id']}/export.xlsx?mode=reviewed"
        )
        self.assertEqual(response.status_code, 409, response.content)
        body = response.json()
        reasons = body["reasons"]
        self.assertTrue(reasons)
        self.assertIn("Reviewed export refused", body["detail"])
        joined = " ".join(reasons)
        self.assertIn("2 unverified counting occurrence", joined)
        self.assertIn("4 bill row(s) are unverified or stale", joined)
        self.assertTrue(all(reason in body["detail"] for reason in reasons))

        self.verify_all()
        # Day 6: a reviewed *priced* issue needs every rate; row 1.4 has none.
        response = self.client.get(
            f"/api/projects/{self.project['id']}/export.xlsx?mode=reviewed"
        )
        self.assertEqual(response.status_code, 409, response.content)
        self.assertTrue(any("without a rate" in r for r in response.json()["reasons"]))
        response = self.client.get(
            f"/api/projects/{self.project['id']}/export.xlsx?mode=reviewed&pricing=quantity_only"
        )
        self.assertEqual(response.status_code, 200, response.content)
        workbook = load_workbook(io.BytesIO(response.content), data_only=False)
        self.assertIn("REVIEWED", workbook["BOQ"]["A1"].value)
        status_row = next(
            row for row in range(1, workbook["BOQ"].max_row + 1)
            if workbook["BOQ"].cell(row=row, column=1).value == "Status"
        )
        self.assertIn("REVIEWED", workbook["BOQ"].cell(row=status_row, column=2).value)
        # Draft mode still exports the same data with a DRAFT header.
        draft = self.download("draft")
        self.assertIn("DRAFT", draft["BOQ"]["A1"].value)

    def test_reviewed_refused_on_open_conflicts_and_stale_rows(self):
        self.verify_all()
        # Conflict gates are tested on an explicit quantity-only issue (row 1.4 is unpriced).
        url = f"/api/projects/{self.project['id']}/export.xlsx?mode=reviewed&pricing=quantity_only"
        self.assertEqual(self.client.get(url).status_code, 200)

        BOQItem.objects.filter(id=self.doors["id"]).update(
            flags=["conflicting_specification"]
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(any("conflict" in reason for reason in response.json()["reasons"]))
        BOQItem.objects.filter(id=self.doors["id"]).update(flags=[])
        self.assertEqual(self.client.get(url).status_code, 200)

        Entity.objects.filter(id=self.e1["id"]).update(evidence={"class_conflict": True})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(any("conflict" in reason for reason in response.json()["reasons"]))
        Entity.objects.filter(id=self.e1["id"]).update(evidence={})
        self.assertEqual(self.client.get(url).status_code, 200)

        # A W tag on a door occurrence is an open classification conflict.
        response = self.json_patch(f"/api/entities/{self.e1['id']}", {"tag": "W01"})
        self.assertEqual(response.status_code, 200, response.content)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(any("conflict" in reason for reason in response.json()["reasons"]))
        response = self.json_patch(f"/api/entities/{self.e1['id']}", {"tag": "D01"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.client.get(url).status_code, 200)

        # A stale bill row blocks until it is re-verified.
        BOQItem.objects.filter(id=self.doors["id"]).update(
            verified_at=timezone.now(), verified_quantity=Decimal("99.000")
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(any("stale" in reason for reason in response.json()["reasons"]))
        response = self.client.post(f"/api/items/{self.doors['id']}/verify")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.client.get(url).status_code, 200)

        # An unverified counting occurrence blocks again.
        response = self.json_patch(
            f"/api/entities/{self.e1['id']}", {"verification": "unverified"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(
            any("unverified counting occurrence" in reason for reason in response.json()["reasons"])
        )

    def test_empty_project_reviewed_export_is_allowed(self):
        project = self.create_project("Empty reviewed")
        response = self.client.get(
            f"/api/projects/{project['id']}/export.xlsx?mode=reviewed"
        )
        self.assertEqual(response.status_code, 200, response.content)
        workbook = load_workbook(io.BytesIO(response.content), data_only=False)
        self.assertIn("REVIEWED", workbook["BOQ"]["A1"].value)
        self.assertEqual(workbook["Breakdown"].max_row, 1)
        self.assertEqual(workbook["History"].max_row, 1)
