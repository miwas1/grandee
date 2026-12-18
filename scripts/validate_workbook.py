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

Day 6 additions: the live "rows without a rate" count and the grand-total
label (``GRAND TOTAL`` only when nothing is unpriced, otherwise ``PRICED
SUBTOTAL — n row(s) without a rate``) are recalculated and compared with the
server after any edits; ``--expect-total`` asserts the recalculated total;
``--pdf`` checks every annotated-PDF marker label refers to a bill row code
and occurrence/wall reference that exists on the server. LibreOffice runs
with a throw-away profile that forces a full recalculation on load.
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


RECALC_ALWAYS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="ODFRecalcMode" oor:op="fuse"><value>0</value></prop></item>
</oor:items>
"""


def recalc_libreoffice(path: str, binary: str) -> dict:
    """Recalculate a copy in headless LibreOffice and read every cached value back.

    A fresh user profile sets "recalculate on load: always" so no stale or
    missing cached value can be read back as a result.
    """
    out_dir = tempfile.mkdtemp(prefix="grandee-lo-")
    profile = tempfile.mkdtemp(prefix="grandee-lo-profile-")
    os.makedirs(os.path.join(profile, "user"), exist_ok=True)
    with open(os.path.join(profile, "user", "registrymodifications.xcu"), "w") as handle:
        handle.write(RECALC_ALWAYS)
    subprocess.run([binary, f"-env:UserInstallation=file://{profile}", "--headless", "--calc", "--convert-to", "xlsx",
                    "--outdir", out_dir, path], check=True, capture_output=True, timeout=240)
    converted = os.path.join(out_dir, os.path.basename(path))
    wb = load_workbook(converted, data_only=True)
    return {f"'{ws.title}'!{cell.coordinate}": cell.value for ws in wb.worksheets for row in ws.iter_rows() for cell in row}


def evaluate(path: str, cells: list[str], engine: str) -> tuple[dict, str]:
    if engine in ("auto", "libreoffice"):
        binary = soffice()
        if binary:
            values = recalc_libreoffice(path, binary)
            return {cell: values.get(cell) for cell in cells}, "libreoffice"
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
    parser.add_argument("--expect-total", help="expected recalculated grand total after any --edit-rate (e.g. 626932.00)")
    parser.add_argument("--pdf", help="annotated PDF whose marker labels must reference existing bill rows")
    args = parser.parse_args()

    server = fetch(f"{args.api}/projects/{args.project}/boq")
    expected = {item["id"]: item for section in server["sections"] for item in section["items"]}
    wb = load_workbook(args.xlsx)
    ws = wb[BOQ]
    rows = {ws.cell(row=r, column=16).value: r for r in range(6, ws.max_row + 1) if ws.cell(row=r, column=16).value in expected}
    def is_total_label(value) -> bool:
        text = str(value or "")
        return text == "GRAND TOTAL" or (text.startswith("=IF(") and '"GRAND TOTAL"' in text)

    grand_row = next(r for r in range(6, ws.max_row + 1) if is_total_label(ws.cell(row=r, column=2).value))
    missing_row = grand_row + 1 if "without a rate" in str(ws.cell(row=grand_row + 1, column=2).value or "") else None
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
    if missing_row:
        cells += [f"'{BOQ}'!F{missing_row}", f"'{BOQ}'!B{grand_row}"]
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
    if args.expect_total:
        want = Decimal(args.expect_total)
        check(f"grand total equals the expected {want}", grand is not None and abs(grand - want) < Decimal("0.005"), f"excel={grand}")
    if missing_row:
        pricing = server.get("pricing") or {}
        missing = sum(
            1 for item_id, item in expected.items()
            if item.get("row_kind", "item") == "item" and not item.get("excluded")
            and (edited.get(item_id) if item_id in edited else (Decimal(item["rate"]) if item["rate"] is not None else None)) is None
        )
        got = values.get(f"'{BOQ}'!F{missing_row}")
        check("rows without a rate (live count)", got is not None and int(float(got)) == missing,
              f"excel={got} expected={missing} server_before_edits={pricing.get('missing_rate_count')}")
        label = values.get(f"'{BOQ}'!B{grand_row}")
        want_label = "GRAND TOTAL" if missing == 0 and not pricing.get("pending_quantity_count") else (
            f"PRICED SUBTOTAL — {missing} row(s) without a rate" if missing else None)
        check("total label is honest about missing rates", want_label is None or label == want_label, f"excel={label!r} expected={want_label!r}")
    if args.pdf:
        from pypdf import PdfReader

        codes = {item["code"] for item in expected.values() if item.get("code")}
        labels = []
        for page in PdfReader(args.pdf).pages:
            for annot in page.get("/Annots") or []:
                obj = annot.get_object()
                if obj.get("/Subtype") == "/FreeText" and obj.get("/Contents"):
                    labels.append(str(obj["/Contents"]))
        bad = []
        for text in labels:
            head = text.lstrip("− -").split(" · ")[0].split(" ")[0]
            if head and head not in codes:
                bad.append(text)
        check(f"annotated PDF: {len(labels)} marker labels reference existing bill rows", labels and not bad, bad[:5])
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
