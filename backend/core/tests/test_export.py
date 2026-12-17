"""Milestone 6: editable workbook, formulas, references and literal text."""
from __future__ import annotations

import io
from decimal import Decimal

from openpyxl import load_workbook

from core.tests.base import GrandeeAPITestCase


class WorkbookExportTests(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project("Victoria Island duplex")
        self.drawing = self.upload_sample(self.project["id"])
        sheets = self.drawing["sheets"]
        self.json_patch(
            f"/api/sheets/{sheets[0]['id']}",
            {"sheet_number": "A101", "title": "Ground floor", "revision": "01"},
        )
        self.json_patch(
            f"/api/sheets/{sheets[1]['id']}",
            {"sheet_number": "A102", "title": "First floor", "revision": "02"},
        )
        section = self.json_post(
            f"/api/projects/{self.project['id']}/sections",
            {"code": "1", "title": "Doors and windows"},
        ).json()
        self.doors = self.create_item(
            section["id"], code="1.1", description="Single door D01", rate="85000"
        )
        self.windows = self.create_item(
            section["id"], code="1.2", description="Window W01", rate="75000"
        )
        self.blank = self.create_item(
            section["id"],
            code="1.3",
            description="=SUM(A1:A2)",
            rate=None,
        )
        door_entities = [
            self.mark(sheets[0]["id"], "D01", 0.2, 0.2, label="=SUM(A1:A2)"),
            self.mark(sheets[1]["id"], "D01", 0.2, 0.2),
        ]
        window_entities = [
            self.mark(sheets[0]["id"], "W01", 0.4, 0.4),
            self.mark(sheets[1]["id"], "W01", 0.4, 0.4),
        ]
        self.json_post(
            f"/api/items/{self.doors['id']}/links",
            {"entity_ids": [entity["id"] for entity in door_entities]},
        )
        self.json_post(
            f"/api/items/{self.windows['id']}/links",
            {"entity_ids": [entity["id"] for entity in window_entities]},
        )
        self.json_patch(
            f"/api/items/{self.doors['id']}",
            {"quantity_adjustment": "1", "adjustment_reason": "Frame allowance"},
        )
        self.entity_ids = [entity["id"] for entity in door_entities + window_entities]

    def download(self):
        response = self.client.get(f"/api/projects/{self.project['id']}/export.xlsx")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertIn("attachment", response["Content-Disposition"])
        return load_workbook(io.BytesIO(response.content), data_only=False)

    def find_row(self, sheet, needle: str) -> int:
        for row in range(1, sheet.max_row + 1):
            if sheet.cell(row=row, column=2).value == needle:
                return row
        self.fail(f"Row with description {needle!r} not found")

    def test_workbook_structure_and_formulas(self):
        wb = self.download()
        self.assertEqual(
            wb.sheetnames,
            ["BOQ", "Breakdown", "References", "Adjustments", "History", "Issued references"],
        )
        boq = wb["BOQ"]

        door_row = self.find_row(boq, "Single door D01")
        # Linked is a live COUNTIFS over the References sheet (rejected excluded).
        linked_formula = boq.cell(row=door_row, column=7).value
        self.assertIsInstance(linked_formula, str)
        self.assertTrue(linked_formula.startswith("=COUNTIFS("), linked_formula)
        self.assertIn("References!", linked_formula)
        self.assertEqual(boq.cell(row=door_row, column=8).value, 1)
        self.assertIn("IF(I", boq.cell(row=door_row, column=4).value)
        self.assertIn("ROUND(D", boq.cell(row=door_row, column=6).value)
        self.assertIn("E", boq.cell(row=door_row, column=6).value)

        blank_row = self.find_row(boq, "=SUM(A1:A2)")
        self.assertIsNone(boq.cell(row=blank_row, column=5).value)
        self.assertIn("IF(OR(D", boq.cell(row=blank_row, column=6).value)
        self.assertEqual(boq.cell(row=blank_row, column=2).data_type, "s")

        formulas = [
            cell.value
            for row in boq.iter_rows()
            for cell in row
            if isinstance(cell.value, str) and cell.value.startswith("=SUM(F")
        ]
        self.assertTrue(formulas, "Expected a subtotal SUM formula")
        total_row = max(
            row
            for row in range(1, boq.max_row + 1)
            if boq.cell(row=row, column=2).value == "TOTAL"
        )
        total_formula = boq.cell(row=total_row, column=6).value
        self.assertTrue(total_formula.startswith("=SUM("), total_formula)

        references = wb["References"]
        exported_ids = {
            references.cell(row=row, column=3).value
            for row in range(2, references.max_row + 1)
        }
        for entity_id in self.entity_ids:
            self.assertIn(entity_id, exported_ids)
        sheet_numbers = {
            references.cell(row=row, column=8).value
            for row in range(2, references.max_row + 1)
        }
        self.assertEqual(sheet_numbers, {"A101", "A102"})
        revisions = {
            references.cell(row=row, column=9).value
            for row in range(2, references.max_row + 1)
        }
        self.assertEqual(revisions, {"01", "02"})
        label_cells = {
            references.cell(row=row, column=4).value: references.cell(row=row, column=4).data_type
            for row in range(2, references.max_row + 1)
        }
        self.assertEqual(label_cells.get("=SUM(A1:A2)"), "s")

        adjustments = wb["Adjustments"]
        reasons = {
            adjustments.cell(row=row, column=5).value
            for row in range(2, adjustments.max_row + 1)
        }
        self.assertIn("Frame allowance", reasons)

    def test_arithmetic_is_independent_of_excel(self):
        boq = self.boq(self.project["id"])
        rows = {row["code"]: row for row in boq["sections"][0]["items"]}
        self.assertEqual(rows["1.1"]["linked_count"], 2)
        self.assertEqual(rows["1.1"]["effective_quantity"], "3.000")
        self.assertEqual(Decimal(rows["1.1"]["amount"]), Decimal("255000.00"))
        self.assertEqual(Decimal(rows["1.2"]["amount"]), Decimal("150000.00"))
        self.assertIsNone(rows["1.3"]["amount"])
        self.assertEqual(Decimal(boq["total"]), Decimal("405000.00"))

        wb = self.download()
        self.assertIsNotNone(wb["BOQ"]["A1"].value)
