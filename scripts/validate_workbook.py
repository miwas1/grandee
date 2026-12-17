#!/usr/bin/env python3
"""Recalculate a Grandee BOQ workbook and compare it with the server values.

Engines, in order of preference:

1. ``libreoffice`` - headless LibreOffice (``soffice``) recalculates a copy
   of the workbook; cached results are then read with openpyxl. This is a
   real spreadsheet calculation engine.
2. ``pycel`` - the pinned Python formula evaluator (dev dependency). It is an
   independent evaluator, NOT a spreadsheet application; results produced
   with it must be reported as "not verified in a real spreadsheet engine".

Usage (from ``backend/`` so the pinned venv is used)::

    .venv/bin/python ../scripts/validate_workbook.py --xlsx book.xlsx \
        --api http://127.0.0.1:8000/api --project <uuid> [--engine auto|libreoffice|pycel] \
        [--edit-rate ITEM_ID=13000] [--json out.json]

Checks: every bill row quantity and amount, the grand total, blank-vs-zero
rate behaviour, pending (blank) measured quantities, that measured rows never
use COUNTIFS, internal hyperlinks point at existing sheets, and (with
``--edit-rate``) that formulas still recalculate after an edit.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from decimal import Decimal

from openpyxl import load_workbook

BOQ = "Bill of Quantities"


def fetch(url: str):
    with urllib.request.urlopen(url, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def soffice() -> str | None:
    for name in ("soffice", "libreoffice", "localc"):
        path = shutil.which(name)
        if path:
            return path
    for path in ("/usr/bin/soffice", "/usr/lib/libreoffice/program/soffice", "/opt/libreoffice/program/soffice",
                 "/Applications/LibreOffice.app/Contents/MacOS/soffice", r"C:\Program Files\LibreOffice\program\soffice.exe"):
        if os.path.exists(path):
            return path
    return None


def recalc_libreoffice(path: str, binary: str) -> dict:
    out_dir = tempfile.mkdtemp(prefix="grandee-lo-")
    subprocess.run([binary, "--headless", "--calc", "--convert-to", "xlsx", "--outdir", out_dir, path],
                   check=True, capture_output=True, timeout=180)
    converted = os.path.join(out_dir, os.path.basename(path))
    wb = load_workbook(converted, data_only=True)
    ws = wb[BOQ]
    return {cell.coordinate: cell.value for row in ws.iter_rows() for cell in row}


def evaluate(path: str, cells: list[str], engine: str) -> tuple[dict, str]:
    if engine in ("auto", "libreoffice"):
        binary = soffice()
        if binary:
            values = recalc_libreoffice(path, binary)
            return {cell: values.get(cell.split("!")[1]) for cell in cells}, "libreoffice"
        if engine == "libreoffice":
            raise SystemExit("LibreOffice (soffice) is not installed; use --engine pycel or install LibreOffice.")
    from pycel import ExcelCompiler

    compiler = ExcelCompiler(filename=path)
    return {cell: compiler.evaluate(cell) for cell in cells}, "pycel"


def as_decimal(value):
    if value in (None, ""):
        return None
    return Decimal(str(value))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--xlsx", required=True)
    parser.add_argument("--api", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--engine", default="auto", choices=("auto", "libreoffice", "pycel"))
    parser.add_argument("--edit-rate", action="append", default=[], help="ITEM_ID=RATE edits applied to a copy before recalculation")
    parser.add_argument("--json")
    args = parser.parse_args()

    server = fetch(f"{args.api}/projects/{args.project}/boq")
    expected = {item["id"]: item for section in server["sections"] for item in section["items"]}
    wb = load_workbook(args.xlsx)
    ws = wb[BOQ]
    rows = {ws.cell(row=r, column=16).value: r for r in range(6, ws.max_row + 1) if ws.cell(row=r, column=16).value in expected}
    grand_row = next(r for r in range(6, ws.max_row + 1) if ws.cell(row=r, column=2).value == "GRAND TOTAL")
    checks = []

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})

    expected_sheets = ["Project Summary", BOQ, "Measurement Sheets", "Opening Deductions", "Room Measurements", "Drawing Register",
                       "Quantity References", "Discrepancies", "Manual Adjustments", "Verification Summary"]
    check("ten worksheets in order", wb.sheetnames == expected_sheets, wb.sheetnames)
    for item_id, r in rows.items():
        item = expected[item_id]
        formula = str(ws.cell(row=r, column=4).value or "")
        if item.get("quantity_path") == "measured":
            check(f"{item['code']}: measured row uses SUMIFS, never COUNTIFS", "SUMIFS" in formula and "COUNTIFS" not in formula, formula[:80])
    bad_links = []
    for sheet in wb.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if cell.hyperlink is not None and cell.hyperlink.location:
                    target = cell.hyperlink.location.split("!")[0].strip("'")
                    if target not in wb.sheetnames:
                        bad_links.append(f"{sheet.title}!{cell.coordinate}->{cell.hyperlink.location}")
    check("internal hyperlinks resolve to existing sheets", not bad_links, bad_links[:5])

    path = args.xlsx
    edited = {}
    if args.edit_rate:
        for spec in args.edit_rate:
            item_id, rate = spec.split("=", 1)
            ws.cell(row=rows[item_id], column=5).value = float(rate)
            edited[item_id] = Decimal(rate)
        handle = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        handle.close()
        wb.save(handle.name)
        path = handle.name

    cells = [f"'{BOQ}'!D{r}" for r in rows.values()] + [f"'{BOQ}'!F{r}" for r in rows.values()] + [f"'{BOQ}'!F{grand_row}"]
    started = time.perf_counter()
    values, engine = evaluate(path, cells, args.engine)
    elapsed = time.perf_counter() - started

    total = Decimal("0")
    for item_id, r in rows.items():
        item = expected[item_id]
        if item.get("row_kind", "item") != "item":
            continue
        quantity = as_decimal(values[f"'{BOQ}'!D{r}"])
        amount = as_decimal(values[f"'{BOQ}'!F{r}"])
        want_q = None if item.get("quantity_available") is False else Decimal(item["effective_quantity"])
        rate = edited.get(item_id, Decimal(item["rate"]) if item["rate"] is not None else None)
        want_a = None
        if rate is not None and want_q is not None and not item.get("excluded"):
            want_a = (rate * want_q).quantize(Decimal("0.01"))
        ok_q = (quantity is None and want_q is None) or (quantity is not None and want_q is not None and abs(quantity - want_q) < Decimal("0.0005"))
        ok_a = (amount is None and want_a is None) or (amount is not None and want_a is not None and abs(amount - want_a) < Decimal("0.005"))
        label = item["code"] or item["description"][:20]
        check(f"{label}: quantity", ok_q, f"excel={quantity} server={want_q}")
        check(f"{label}: amount ({'blank rate' if rate is None else ('zero rate' if rate == 0 else 'priced')})", ok_a,
              f"excel={amount} expected={want_a}")
        if want_a is not None:
            total += want_a
    grand = as_decimal(values[f"'{BOQ}'!F{grand_row}"])
    check("grand total", grand is not None and abs(grand - total) < Decimal("0.005"), f"excel={grand} expected={total} server={server['total']}")
    result = {
        "engine": engine,
        "real_spreadsheet_engine": engine == "libreoffice",
        "note": "" if engine == "libreoffice" else "Recalculated with pycel (independent Python evaluator); NOT verified in a real spreadsheet engine.",
        "recalc_seconds": round(elapsed, 3),
        "passed": sum(1 for c in checks if c["ok"]),
        "failed": sum(1 for c in checks if not c["ok"]),
        "checks": checks,
    }
    for c in checks:
        print(("PASS " if c["ok"] else "FAIL ") + c["name"] + (f" - {c['detail']}" if c["detail"] else ""))
    print(f"engine={engine} passed={result['passed']} failed={result['failed']} recalc={result['recalc_seconds']}s")
    if result["note"]:
        print(result["note"])
    if args.json:
        with open(args.json, "w") as handle:
            json.dump(result, handle, indent=2)
    return 0 if result["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
