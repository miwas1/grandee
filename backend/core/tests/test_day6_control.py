"""Day 6 §4: the unchanged Day 5 control, end to end at the service/API layer.

6.000 x 3.000 m wall, 0.90 x 2.10 door and two 1.20 x 1.20 windows, a 5 x 4 m
room; rates as used by the Day 5 script (blockwork 12,500; plaster 1,800;
floor 6,500; skirting 2,400; door 85,000; window 75,000; painting unpriced).
The door is resized to 1.00 m with an explicit replacement rate of 90,000 for
its new row, the returned approvals are re-approved, and the priced total
must be NGN 620,422.00; editing the blockwork rate to 13,000 in the workbook
must give NGN 626,932.00.

The workbook is recalculated with pycel here (an independent evaluator, NOT
a spreadsheet application). ``LibreOfficeControlTests`` repeats the check in
headless LibreOffice and is skipped when ``soffice`` is not installed — the CI
job ``.github/workflows/workbook-libreoffice.yml`` installs it.
"""
from __future__ import annotations

import importlib.util
import io
import os
import shutil
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from core.models import BOQItem, MeasurementAdjustment

from core.tests.day5_measure_fixtures import confirmed
from core.tests.test_day5_measured_boq import MeasuredBoqBase

D = Decimal
SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "validate_workbook.py"
SHEETS = ["Project Summary", "Bill of Quantities", "Measurement Sheets", "Opening Deductions", "Room Measurements",
          "Drawing Register", "Quantity References", "Discrepancies", "Manual Adjustments", "Verification Summary"]


def _validator():
    spec = importlib.util.spec_from_file_location("validate_workbook", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ControlBase(MeasuredBoqBase):
    RATES = {"Masonry and blockwork": "12500", "Internal plastering": "1800", "Floor finishes": "6500",
             "Skirting": "2400", "Doors": "85000", "Windows": "75000"}

    def build_control(self):
        self.generate()
        boq = self.boq(self.project["id"])
        for section in boq["sections"]:
            if section["title"] in self.RATES:
                for row in section["items"]:
                    self.set_rate(row["id"], self.RATES[section["title"]])
        self.assertEqual(self.boq(self.project["id"])["total"], "619043.00")
        # Resize the door through the same endpoint the inspector uses, with an explicit new-row rate.
        response = self.json_patch(f"/api/entities/{self.door['id']}", {
            "attributes": {"width_m": confirmed("1.000"), "height_m": confirmed("2.100")},
            "rate_decision": {"mode": "replace", "rate": "90000"},
        })
        self.assertEqual(response.status_code, 200, response.content)
        response = self.json_post(f"/api/projects/{self.project['id']}/adjustments/approve-bulk", {})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(MeasurementAdjustment.objects.filter(measurement__project_id=self.project["id"], status="proposed").count(), 0)
        boq = self.boq(self.project["id"])
        self.block = next(i for s in boq["sections"] if s["title"] == "Masonry and blockwork" for i in s["items"])
        return boq

    def workbook(self) -> bytes:
        response = self.client.get(f"/api/projects/{self.project['id']}/boq-workbook.xlsx?mode=draft")
        self.assertEqual(response.status_code, 200)
        return response.content

    def locate(self, data: bytes) -> tuple[int, int, int]:
        ws = load_workbook(io.BytesIO(data))["Bill of Quantities"]
        grand = next(r for r in range(6, ws.max_row + 1) if '"GRAND TOTAL"' in str(ws.cell(row=r, column=2).value or ""))
        block_row = next(r for r in range(6, ws.max_row + 1) if ws.cell(row=r, column=16).value == self.block["id"])
        return grand, grand + 1, block_row

    def edited_copy(self, data: bytes, row: int, rate: float) -> str:
        wb = load_workbook(io.BytesIO(data))
        wb["Bill of Quantities"].cell(row=row, column=5).value = rate
        handle = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        handle.close()
        wb.save(handle.name)
        return handle.name


class ControlTests(ControlBase):
    def test_priced_total_rate_edit_sheets_and_labels(self):
        boq = self.build_control()
        self.assertEqual(boq["total"], "620422.00")
        rows = {i["description"]: i for s in boq["sections"] for i in s["items"]}
        self.assertEqual(self.block["effective_quantity"], "13.020")
        self.assertEqual(self.block["amount"], "162750.00")
        self.assertEqual(boq["pricing"]["missing_rate_count"], 1)  # painting
        self.assertEqual(boq["pricing"]["total_label"], "Priced subtotal")
        doors = [i for s in boq["sections"] if s["title"] == "Doors" for i in s["items"]]
        self.assertEqual(sorted((d["effective_quantity"], d["rate"]) for d in doors), [("0.000", "85000.00"), ("1.000", "90000.00")])
        self.assertTrue(any("Size: 1000 x 2100 mm" in d["description"] for d in doors), [d["description"] for d in doors])
        self.assertTrue(any("Size: 900 x 2100 mm" in d["description"] for d in doors), [d["description"] for d in doors])
        data = self.workbook()
        wb = load_workbook(io.BytesIO(data))
        self.assertEqual(wb.sheetnames, SHEETS)
        grand, missing, block_row = self.locate(data)
        from pycel import ExcelCompiler

        path = self.edited_copy(data, block_row, 12500)
        try:
            c = ExcelCompiler(filename=path)
            self.assertAlmostEqual(float(c.evaluate(f"Bill of Quantities!F{grand}")), 620422.00, places=2)
            self.assertEqual(int(c.evaluate(f"Bill of Quantities!F{missing}")), 1)
            self.assertEqual(c.evaluate(f"Bill of Quantities!B{grand}"), "PRICED SUBTOTAL — 1 row(s) without a rate")
        finally:
            os.unlink(path)
        path = self.edited_copy(data, block_row, 13000)
        try:
            c = ExcelCompiler(filename=path)
            self.assertAlmostEqual(float(c.evaluate(f"Bill of Quantities!F{grand}")), 626932.00, places=2)
            self.assertAlmostEqual(float(c.evaluate(f"Bill of Quantities!F{block_row}")), 169260.00, places=2)
        finally:
            os.unlink(path)
        # Pricing the painting row turns the label into GRAND TOTAL.
        painting = next(i for s in boq["sections"] if s["title"] == "Painting" for i in s["items"])
        self.set_rate(painting["id"], "0")
        data = self.workbook()
        grand, missing, _row = self.locate(data)
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as handle:
            handle.write(data)
        try:
            c = ExcelCompiler(filename=handle.name)
            self.assertEqual(c.evaluate(f"Bill of Quantities!B{grand}"), "GRAND TOTAL")
            self.assertEqual(int(c.evaluate(f"Bill of Quantities!F{missing}")), 0)
        finally:
            os.unlink(handle.name)
        self.assertEqual(BOQItem.objects.filter(section__project_id=self.project["id"], rate__isnull=True).count(), 0)


@unittest.skipUnless(shutil.which("soffice") or shutil.which("libreoffice"), "LibreOffice (soffice) is not installed: UNVERIFIED in a real spreadsheet engine")
class LibreOfficeControlTests(ControlBase):
    def test_libreoffice_recalculates_the_control(self):
        self.build_control()
        data = self.workbook()
        grand, missing, block_row = self.locate(data)
        module = _validator()
        binary = module.soffice()
        for rate, total, label in ((12500, 620422.00, "PRICED SUBTOTAL — 1 row(s) without a rate"), (13000, 626932.00, None)):
            path = self.edited_copy(data, block_row, rate)
            try:
                values = module.recalc_libreoffice(path, binary)
            finally:
                os.unlink(path)
            self.assertAlmostEqual(float(values[f"'Bill of Quantities'!F{grand}"]), total, places=2)
            self.assertEqual(int(float(values[f"'Bill of Quantities'!F{missing}"])), 1)
            if label:
                self.assertEqual(values[f"'Bill of Quantities'!B{grand}"], label)

