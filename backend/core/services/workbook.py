"""Day 5 professional, editable BOQ workbook (10 worksheets, live formulas).

Worksheets: Project Summary, Bill of Quantities, Measurement Sheets, Opening
Deductions, Room Measurements, Drawing Register, Quantity References,
Discrepancies, Manual Adjustments, Verification Summary.

Calculation paths (mirroring the server exactly):

* count rows: ``COUNTIFS`` over counted references on *Quantity References*
  plus the adjustment, or the override;
* measured rows: ``ROUND(SUMIFS(...), places)`` over the NET lines of
  *Measurement Sheets* in the row unit plus the adjustment, or the
  override — never ``COUNTIFS``; a row with no calculated measurement shows
  no quantity (pending), never zero;
* manual rows: the documented manual quantity plus the adjustment;
* amount = ``ROUND(quantity x rate, 2)``; a blank rate leaves the amount
  blank (incomplete pricing) while a zero rate prices at 0.00.

Rounding order (the same on the server, see ``docs/day-6-validation.md``):
measurement nets are held to 9 dp; a measured row sums its nets in the row
unit and rounds **once** to the row's places and mode (half-up, half-even,
up or down — half-even is emulated exactly because Excel has no banker's
ROUND); the adjustment is added and the bill quantity is held to 3 dp;
amount = quantity x rate rounded half-up to 2 dp per row; subtotals and the
total are plain sums of row amounts.

The grand-total label is itself a formula: it reads ``GRAND TOTAL`` only
when every priced row has a rate and a quantity, otherwise ``PRICED
SUBTOTAL — n row(s) without a rate``, so a partial sum is never presented as
a completed priced bill. ``pricing="quantity_only"`` issues the bill without
rates (explicitly marked) for pricing by others.

Each measurement is a block of input rows (editable, base units), a GROSS
line whose formula is generated from the restricted formula tree, DEDUCT and
ADD lines summing approved rows on *Opening Deductions* (whose quantities are
themselves formulas of width x height x number) and a NET line. User text is
always written as literal text (formula injection is neutralised).
"""
from __future__ import annotations

import io
import uuid
from decimal import Decimal

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.hyperlink import Hyperlink

from core.measurement.units import BASE_UNIT, UNITS, convert, display_unit, format_decimal
from core.models import (
    BOQItem,
    Measurement,
    MeasurementAdjustment,
    MeasurementInput,
    Project,
    QuantityAdjustment,
    ScheduleDiscrepancy,
    is_counted_entity,
)
from core.services.export import _literal_cell

FONT = "Calibri"
HEADER_FILL = PatternFill("solid", fgColor="1F2937")
SECTION_FILL = PatternFill("solid", fgColor="E5E7EB")
SUBTOTAL_FILL = PatternFill("solid", fgColor="F3F4F6")
INPUT_FILL = PatternFill("solid", fgColor="FFF7CC")  # editable input cells
BLOCK_FILL = PatternFill("solid", fgColor="EEF2FF")
THIN = Side(style="thin", color="D1D5DB")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
QTY_FORMAT = "#,##0.000"
S = Measurement.Status

SHEETS = (
    "Project Summary",
    "Bill of Quantities",
    "Measurement Sheets",
    "Opening Deductions",
    "Room Measurements",
    "Drawing Register",
    "Quantity References",
    "Discrepancies",
    "Manual Adjustments",
    "Verification Summary",
)


def _q(name: str) -> str:
    return f"'{name}'"


def _link(cell, sheet: str, target: str, text: str | None = None) -> None:
    cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"{_q(sheet)}!{target}", display=text or str(cell.value or ""))
    cell.font = Font(name=FONT, size=10, color="1D4ED8", underline="single")


def _header(ws, row: int, headers: list[str], widths: list[int] | None = None) -> None:
    for col, title in enumerate(headers, start=1):
        cell = ws.cell(row=row, column=col, value=title)
        cell.font = Font(name=FONT, bold=True, color="FFFFFF", size=10)
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = BORDER
    if widths:
        for col, width in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = ws.cell(row=row + 1, column=1).coordinate
    ws.print_title_rows = f"{row}:{row}"


def _text(ws, row, col, value, **font):
    cell = _literal_cell(ws, row=row, column=col, value=value)
    cell.font = Font(**{"name": FONT, "size": 10, **font})
    return cell


def _num(ws, row, col, value, fmt=QTY_FORMAT, *, editable=False, bold=False):
    cell = ws.cell(row=row, column=col, value=value)
    cell.number_format = fmt
    cell.font = Font(name=FONT, size=10, bold=bold)
    if editable:
        cell.fill = INPUT_FILL
    return cell


def _finish(ws, last_col: int, last_row: int, landscape: bool = True) -> None:
    ws.print_area = f"A1:{get_column_letter(last_col)}{max(last_row, 1)}"
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


def _f(value) -> float | None:
    return float(value) if value is not None else None


def _unit_fmt(unit: str) -> str:
    return f'#,##0.000 "{display_unit(unit)}"'


# ---------------------------------------------------------------------------
# Formula-tree -> Excel conversion (restricted operations only)
# ---------------------------------------------------------------------------
def tree_to_excel(node: dict, refs: dict[str, str]) -> str:
    op = node["op"]
    if op == "input":
        return refs[node["name"]]
    if op == "const":
        unit = node.get("unit") or "No."
        value = Decimal(node["value"])
        if unit != "No.":
            value = convert(value, unit, BASE_UNIT[UNITS[unit][0]])
        return format_decimal(value)
    args = [tree_to_excel(arg, refs) for arg in node["args"]]
    joiner = {"add": "+", "sub": "-", "mul": "*"}[op]
    return "(" + joiner.join(args) + ")"


def _input_names(node: dict) -> list[str]:
    names = []
    if node.get("op") == "input":
        names.append(node["name"])
    for arg in node.get("args", []):
        for name in _input_names(arg):
            if name not in names:
                names.append(name)
    return names


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------
PRICING_MODES = ("priced", "quantity_only")


def round_formula(expr: str, places: int, mode: str) -> str:
    """Excel formula rounding ``expr`` exactly like ``RoundingPolicy`` (non-negative values).

    ``half_even`` has no Excel function: round half-up, then step back one
    unit in the last place when the scaled value is an exact .5 tie on an
    even digit. Ties are detected with a 1e-9 tolerance on the scaled value
    so binary floating point cannot flip the result.
    """
    if mode == "up":
        return f"ROUNDUP({expr},{places})"
    if mode == "down":
        return f"ROUNDDOWN({expr},{places})"
    if mode == "half_even":
        scaled = f"({expr})*10^{places}"
        return (
            f"IF(ABS(MOD({scaled},2)-0.5)<1E-9,ROUND({expr},{places})-10^-{places},ROUND({expr},{places}))"
        )
    return f"ROUND({expr},{places})"


def build(project: Project, mode: str = "draft", pricing: str = "priced") -> tuple[bytes, str]:
    if mode not in ("draft", "reviewed"):
        raise ValueError("mode must be draft or reviewed")
    if pricing not in PRICING_MODES:
        raise ValueError("pricing must be priced or quantity_only")
    quantity_only = pricing == "quantity_only"
    reviewed = mode == "reviewed"
    issue_ref = f"WB-{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    wb = Workbook()
    sheets = {}
    for index, name in enumerate(SHEETS):
        ws = wb.active if index == 0 else wb.create_sheet(name)
        ws.title = name
        sheets[name] = ws
    currency = project.currency or "NGN"
    money_fmt = f'#,##0.00 "{currency}"'

    from core.services import measurement_service as ms
    from core.services.boq import annotated_items

    sections = list(project.sections.order_by("sort_order", "created_at"))
    items_by_section = {}
    all_items = list(
        annotated_items(BOQItem.objects.filter(section__project=project))
        .prefetch_related("measurements", "adjustments", "entities__sheet__drawing", "entities__entity_type")
        .order_by("sort_order", "created_at")
    )
    for item in all_items:
        items_by_section.setdefault(item.section_id, []).append(item)
    item_by_id = {str(i.id): i for i in all_items}
    measurements = list(
        project.measurements.select_related("boq_item", "sheet", "wall_run", "room_boundary")
        .prefetch_related("inputs", "adjustments")
        .order_by("work_item", "label", "created_at")
    )
    if reviewed:
        measurements = [m for m in measurements if m.status not in (S.SUPERSEDED, S.EXCLUDED)]

    # ---- Quantity References (count evidence) -------------------------
    qr = sheets["Quantity References"]
    _header(qr, 1, ["Bill item", "Item ID", "Occurrence ID", "Reference", "Type", "Category", "Drawing", "Sheet",
                    "Revision", "Page", "X (0-1 from left)", "Y (0-1 from bottom)", "Verification", "Grid reference",
                    "Sheet counts toward quantities", "Counts in quantity"],
            [10, 38, 38, 14, 8, 10, 22, 10, 9, 6, 10, 10, 12, 26, 12, 10])
    from grids.references import references_for_entities

    linked = [e for i in all_items if i.quantity_type == BOQItem.QuantityType.COUNT for e in i.entities.all()]
    grid_rows = {row["entity_id"]: row for row in references_for_entities(linked, include_history=False)} if linked else {}
    qr_row = 2
    first_ref_row: dict[str, int] = {}
    for item in all_items:
        if item.quantity_type != BOQItem.QuantityType.COUNT:
            continue
        for entity in sorted(item.entities.all(), key=lambda e: (e.sheet.page_number, e.label, str(e.id))):
            if reviewed and not entity.sheet.counts_toward_quantities:
                continue  # superseded / excluded revisions are not exported in reviewed mode
            first_ref_row.setdefault(str(item.id), qr_row)
            _text(qr, qr_row, 1, item.code)
            _text(qr, qr_row, 2, str(item.id))
            _text(qr, qr_row, 3, str(entity.id))
            _text(qr, qr_row, 4, entity.reference)
            _text(qr, qr_row, 5, entity.entity_type.code)
            _text(qr, qr_row, 6, entity.entity_type.category)
            _text(qr, qr_row, 7, entity.sheet.drawing.title or entity.sheet.drawing.original_filename)
            _text(qr, qr_row, 8, entity.sheet.sheet_number)
            _text(qr, qr_row, 9, entity.sheet.revision)
            qr.cell(row=qr_row, column=10, value=entity.sheet.page_number)
            qr.cell(row=qr_row, column=11, value=entity.x)
            qr.cell(row=qr_row, column=12, value=entity.y)
            _text(qr, qr_row, 13, entity.verification)
            _text(qr, qr_row, 14, (grid_rows.get(str(entity.id)) or {}).get("grid_text", ""))
            _text(qr, qr_row, 15, "Yes" if entity.sheet.counts_toward_quantities else "No")
            _text(qr, qr_row, 16, "Yes" if is_counted_entity(entity) else "No")
            qr_row += 1
    qr_last = max(2, qr_row - 1)
    _finish(qr, 16, qr_row)

    # ---- Opening Deductions ------------------------------------------
    od = sheets["Opening Deductions"]
    _header(od, 1, ["Adjustment ID", "Measurement ID", "Bill item", "Measurement", "Kind", "Rule", "Physical opening ID",
                    "Opening", "Host wall", "Face", "Width (m)", "Height (m)", "Depth (m)", "Number", "Quantity", "Unit",
                    "Status", "Approved by", "Evidence version", "Reason / source"],
            [38, 38, 10, 30, 10, 16, 38, 16, 12, 6, 10, 10, 10, 8, 12, 7, 11, 14, 20, 40])
    od_row = 2
    adj_rows: dict[str, list[int]] = {}
    for m in measurements:
        for adj in m.adjustments.all():
            r = od_row
            adj_rows.setdefault(str(m.id), []).append(r)
            _text(od, r, 1, str(adj.id))
            _text(od, r, 2, str(m.id))
            _text(od, r, 3, m.boq_item.code if m.boq_item else "")
            _text(od, r, 4, m.reference)
            _text(od, r, 5, adj.kind)
            _text(od, r, 6, adj.rule)
            _text(od, r, 7, str(adj.occurrence_id) if adj.occurrence_id else "")
            _text(od, r, 8, adj.label)
            _text(od, r, 9, adj.wall_run.reference if adj.wall_run_id and adj.wall_run else "")
            _text(od, r, 10, adj.face.upper())
            has_dims = adj.width is not None and (adj.height is not None or m.quantity_type == "length")
            if has_dims:
                _num(od, r, 11, _f(adj.width), editable=True)
                if m.quantity_type != "length":
                    _num(od, r, 12, _f(adj.height), editable=True)
                if adj.depth is not None:
                    _num(od, r, 13, _f(adj.depth), editable=True)
                _num(od, r, 14, adj.multiplier, "0", editable=True)
                factor = format_decimal(convert(Decimal(1), "m2" if m.quantity_type == "area" else ("m" if m.quantity_type == "length" else "m3"), m.unit))
                if m.quantity_type == "length":
                    formula = f'=IF(K{r}="","",K{r}*N{r}*{factor})'
                elif m.quantity_type == "volume":
                    formula = f'=IF(OR(K{r}="",L{r}="",M{r}=""),"",K{r}*L{r}*M{r}*N{r})'
                else:
                    formula = f'=IF(OR(K{r}="",L{r}=""),"",K{r}*L{r}*N{r}*{factor})'
                _num(od, r, 15, formula, _unit_fmt(m.unit))
            else:
                _num(od, r, 15, _f(adj.quantity), _unit_fmt(m.unit), editable=True)
            _text(od, r, 16, display_unit(m.unit))
            _text(od, r, 17, adj.status)
            _text(od, r, 18, adj.approved_by)
            _text(od, r, 19, adj.evidence_version[:40])
            _text(od, r, 20, adj.reason or (adj.dims_source or {}).get("manual_reason", "") or adj.stale_reason)
            od_row += 1
    od_last = max(2, od_row - 1)
    _finish(od, 20, od_row)

    # ---- Measurement Sheets -----------------------------------------
    msh = sheets["Measurement Sheets"]
    _header(msh, 1, ["Line", "Measurement ID", "Bill item", "Item ID", "Description / operand", "Drawing reference",
                     "Grid reference", "Entity reference", "Value", "Unit", "Original value", "Original unit", "Source",
                     "Status", "Included in bill", "Net in bill-row unit", "Has value", "Formula / explanation"],
             [9, 38, 10, 38, 42, 24, 22, 38, 14, 7, 12, 9, 28, 20, 9, 14, 7, 60])
    ms_row = 2
    block_row: dict[str, int] = {}
    net_rows: dict[str, int] = {}
    for m in measurements:
        start = ms_row
        block_row[str(m.id)] = start
        item = m.boq_item
        item_code = item.code if item else ""
        included = (
            item is not None and m.include_in_boq and m.status not in (S.SUPERSEDED, S.EXCLUDED)
            and (not reviewed or m.status == S.VERIFIED)
        )
        entity_ref = str(m.wall_run_id or m.room_boundary_id or "")
        grid = ""
        if m.wall_run is not None:
            gr = (m.wall_run.location_evidence or {}).get("grid_reference")
            grid = gr.get("grid_text", "") if isinstance(gr, dict) else ""
        for col in range(1, 19):
            msh.cell(row=start, column=col).fill = BLOCK_FILL
        _text(msh, start, 1, "MEASURE", bold=True)
        _text(msh, start, 2, str(m.id))
        _text(msh, start, 3, item_code)
        _text(msh, start, 4, str(item.id) if item else "")
        _text(msh, start, 5, m.label or m.reference, bold=True)
        _text(msh, start, 6, m.sheet.full_label if m.sheet else "")
        _text(msh, start, 7, grid)
        _text(msh, start, 8, entity_ref)
        _text(msh, start, 14, m.get_status_display())
        _text(msh, start, 18, f"{m.formula_id}@{m.formula_version}: {(m.trace or {}).get('formula_text', '')}")
        ms_row += 1
        refs = {}
        inputs = {inp.name: inp for inp in m.inputs.all()}
        tree = (m.trace or {}).get("tree") or {}
        names = _input_names(tree) if tree else list(inputs)
        for name in names:
            inp = inputs.get(name)
            r = ms_row
            refs[name] = f"I{r}"
            _text(msh, r, 1, "INPUT")
            _text(msh, r, 2, str(m.id))
            _text(msh, r, 5, f"{name}: {inp.label}" if inp else name)
            if inp is not None and inp.value is not None:
                base_unit = BASE_UNIT[UNITS[inp.unit][0]]
                _num(msh, r, 9, _f(convert(inp.value, inp.unit, base_unit)), _unit_fmt(base_unit), editable=True)
                _text(msh, r, 10, display_unit(base_unit))
                _num(msh, r, 11, _f(inp.value))
                _text(msh, r, 12, display_unit(inp.unit))
            else:
                msh.cell(row=r, column=9).fill = INPUT_FILL
                _text(msh, r, 10, display_unit(inp.unit) if inp else "")
            if inp is not None:
                ref = inp.source_ref or {}
                _text(msh, r, 13, f"{inp.source_kind}" + (f" {inp.evidence_ids[0]}" if inp.evidence_ids else "") + (f" — {inp.note}" if inp.note else ""))
                _text(msh, r, 14, inp.status)
                if ref.get("dimension_id"):
                    _text(msh, r, 8, ref["dimension_id"])
            ms_row += 1
        # GROSS
        g = ms_row
        _text(msh, g, 1, "GROSS", bold=True)
        _text(msh, g, 2, str(m.id))
        _text(msh, g, 5, "Gross")
        if tree and all(name in refs for name in _input_names(tree)):
            factor = format_decimal(convert(Decimal(1), BASE_UNIT[m.quantity_type], m.unit))
            guard = ",".join(f'{refs[n]}=""' for n in _input_names(tree)) or 'FALSE'
            expr = tree_to_excel(tree, refs)
            formula = f'=IF(OR({guard}),"",{expr}*{factor})'
            _num(msh, g, 9, formula, _unit_fmt(m.unit), bold=True)
        else:
            _num(msh, g, 9, _f(m.gross), _unit_fmt(m.unit), bold=True)
        _text(msh, g, 10, display_unit(m.unit))
        _text(msh, g, 18, m.explanation[:1000])
        ms_row += 1
        # DEDUCT / ADD from Opening Deductions
        crit = f"'Opening Deductions'!$B$2:$B${od_last},$B{g}"
        status = f"'Opening Deductions'!$Q$2:$Q${od_last},\"approved\""
        for line, kind in (("DEDUCT", "deduction"), ("ADD", "addition")):
            r = ms_row
            _text(msh, r, 1, line)
            _text(msh, r, 2, str(m.id))
            _text(msh, r, 5, "Approved deductions" if kind == "deduction" else "Approved additions")
            formula = f"=SUMIFS('Opening Deductions'!$O$2:$O${od_last},{crit},'Opening Deductions'!$E$2:$E${od_last},\"{kind}\",{status})"
            _num(msh, r, 9, formula, _unit_fmt(m.unit))
            _text(msh, r, 10, display_unit(m.unit))
            if adj_rows.get(str(m.id)):
                _link(msh.cell(row=r, column=13, value="See Opening Deductions"), "Opening Deductions", f"A{adj_rows[str(m.id)][0]}")
            ms_row += 1
        # NET
        n = ms_row
        net_rows[str(m.id)] = n
        _text(msh, n, 1, "NET", bold=True)
        _text(msh, n, 2, str(m.id))
        _text(msh, n, 3, item_code)
        _text(msh, n, 4, str(item.id) if item else "")
        _text(msh, n, 5, "Net")
        _num(msh, n, 9, f'=IF(I{g}="","",I{g}-I{g + 1}+I{g + 2})', _unit_fmt(m.unit), bold=True)
        _text(msh, n, 10, display_unit(m.unit))
        _text(msh, n, 14, m.get_status_display())
        _text(msh, n, 15, "Yes" if included else "No")
        factor = format_decimal(convert(Decimal(1), m.unit, item.unit)) if item is not None and item.is_measured else "1"
        _num(msh, n, 16, f'=IF(I{n}="","",I{n}*{factor})', QTY_FORMAT)
        _num(msh, n, 17, f'=IF(I{n}="",0,1)', "0")
        rounding = m.rounding or {}
        _text(msh, n, 18, f"Rounded once at bill level ({rounding.get('places', 2)} dp, {rounding.get('mode', 'half_up')}).")
        ms_row += 2  # blank spacer line
    ms_last = max(2, ms_row)
    _finish(msh, 18, ms_row)

    # ---- Bill of Quantities -------------------------------------------
    boq = sheets["Bill of Quantities"]
    boq["A1"] = f"BILL OF QUANTITIES — {'REVIEWED' if reviewed else 'DRAFT'}" + (" — QUANTITY-ONLY (rates not issued)" if quantity_only else "")
    boq["A1"].font = Font(name=FONT, bold=True, size=14)
    _text(boq, 2, 1, project.name, bold=True, size=12)
    _text(boq, 3, 1, f"Currency: {currency} · Issue {issue_ref} · Yellow cells are editable inputs; quantities, amounts and totals are formulas.")
    headers = ["Item No", "Description", "Unit", "Quantity", f"Rate ({currency})", f"Amount ({currency})", "Drawing reference",
               "Grid reference", "Verification status", "Quantity type", "Adjustment", "Override", "Override reason",
               "Manual quantity", "Manual source", "Item ID", "Priced row", "Breakdown"]
    _header(boq, 5, headers, [9, 52, 7, 13, 14, 16, 26, 24, 18, 10, 11, 11, 22, 12, 26, 38, 7, 16])
    boq.print_title_rows = "5:5"
    row = 6
    section_total_cells: list[tuple[str, str]] = []
    item_rows: dict[str, int] = {}
    from core.services.boq import item_payload

    payloads = {}
    for section in sections:
        sec_row = row
        _text(boq, row, 1, section.code, bold=True)
        _text(boq, row, 2, section.title, bold=True, size=11)
        for col in range(1, len(headers) + 1):
            boq.cell(row=row, column=col).fill = SECTION_FILL
            boq.cell(row=row, column=col).border = BORDER
        row += 1
        first = row
        for item in items_by_section.get(section.id, []):
            payload = item_payload(item)
            payloads[str(item.id)] = payload
            r = row
            item_rows[str(item.id)] = r
            _text(boq, r, 1, item.code)
            _text(boq, r, 2, item.description)
            boq.cell(row=r, column=2).alignment = Alignment(wrap_text=True, vertical="top")
            if item.row_kind != BOQItem.RowKind.ITEM:
                boq.cell(row=r, column=2).font = Font(name=FONT, size=10, bold=item.row_kind == "subheading", italic=item.row_kind == "note")
                _num(boq, r, 17, 0, "0")
                row += 1
                continue
            _text(boq, r, 3, display_unit(item.unit) if item.is_measured else item.unit)
            _num(boq, r, 11, _f(item.quantity_adjustment), editable=True)
            if item.override_quantity is not None:
                _num(boq, r, 12, _f(item.override_quantity), editable=True)
            else:
                boq.cell(row=r, column=12).fill = INPUT_FILL
            _text(boq, r, 13, item.override_reason)
            _text(boq, r, 16, str(item.id))
            _text(boq, r, 10, item.quantity_type)
            if item.quantity_type == BOQItem.QuantityType.COUNT:
                formula = (
                    f"=IF(L{r}=\"\",MAX(0,COUNTIFS('Quantity References'!$B$2:$B${qr_last},$P{r},"
                    f"'Quantity References'!$P$2:$P${qr_last},\"Yes\")+K{r}),L{r})"
                )
                if str(item.id) in first_ref_row:
                    _link(boq.cell(row=r, column=18, value="References"), "Quantity References", f"A{first_ref_row[str(item.id)]}")
            elif item.is_measured:
                from core.measurement.rounding import RoundingPolicy

                policy = RoundingPolicy.from_dict(item.rounding, item.unit)
                rng = f"'Measurement Sheets'!$%s$2:$%s${ms_last}"
                sumifs = (
                    f"SUMIFS({rng % ('P', 'P')},{rng % ('D', 'D')},$P{r},{rng % ('A', 'A')},\"NET\",{rng % ('O', 'O')},\"Yes\")"
                )
                has = f"SUMIFS({rng % ('Q', 'Q')},{rng % ('D', 'D')},$P{r},{rng % ('A', 'A')},\"NET\",{rng % ('O', 'O')},\"Yes\")"
                formula = f'=IF(L{r}="",IF({has}=0,"",MAX(0,{round_formula(sumifs, policy.places, policy.mode)}+K{r})),L{r})'
                first_m = next((block_row[str(mm.id)] for mm in measurements if mm.boq_item_id == item.id and str(mm.id) in block_row), None)
                if first_m:
                    _link(boq.cell(row=r, column=18, value="Measurements"), "Measurement Sheets", f"A{first_m}")
            else:
                if item.manual_quantity is not None:
                    _num(boq, r, 14, _f(item.manual_quantity), editable=True)
                else:
                    boq.cell(row=r, column=14).fill = INPUT_FILL
                _text(boq, r, 15, item.manual_source)
                formula = f'=IF(L{r}="",IF(N{r}="","",MAX(0,N{r}+K{r})),L{r})'
            _num(boq, r, 4, formula, QTY_FORMAT, bold=True)
            if item.rate is not None and not quantity_only:
                _num(boq, r, 5, _f(item.rate), money_fmt, editable=True)
            else:
                boq.cell(row=r, column=5).fill = INPUT_FILL
                boq.cell(row=r, column=5).number_format = money_fmt
            if item.excluded:
                _text(boq, r, 6, "")
                _num(boq, r, 17, 0, "0")
                _text(boq, r, 9, "excluded")
            else:
                _num(boq, r, 6, f'=IF(OR(D{r}="",E{r}=""),"",ROUND(D{r}*E{r},2))', money_fmt)
                _num(boq, r, 17, 1, "0")
                _text(boq, r, 9, payload["review_status"].replace("_", " "))
            refs = payload.get("references") or {}
            texts = refs.get("texts") if isinstance(refs, dict) else []
            sheets_text = sorted({mm.sheet.full_label for mm in measurements if mm.boq_item_id == item.id and mm.sheet})
            if item.quantity_type == BOQItem.QuantityType.COUNT:
                sheets_text = sorted({e.sheet.full_label for e in item.entities.all()})
            _text(boq, r, 7, "; ".join(sheets_text)[:500])
            grid_texts = list(texts or [])
            if item.is_measured:
                for mm in measurements:
                    if mm.boq_item_id == item.id and mm.wall_run is not None:
                        gr = (mm.wall_run.location_evidence or {}).get("grid_reference")
                        if isinstance(gr, dict) and gr.get("grid_text"):
                            grid_texts.append(gr["grid_text"])
            _text(boq, r, 8, "; ".join(dict.fromkeys(grid_texts))[:500])
            row += 1
        last = row - 1
        sub = row
        _text(boq, sub, 2, f"Subtotal — {section.title}", bold=True)
        if last >= first:
            _num(boq, sub, 6, f"=SUM(F{first}:F{last})", money_fmt, bold=True)
            _num(boq, sub, 9, f'=IF(SUMPRODUCT((Q{first}:Q{last}=1)*(LEN(E{first}:E{last})=0))>0,"Incomplete pricing","Priced")', "@")
        else:
            _num(boq, sub, 6, 0, money_fmt, bold=True)
        for col in range(1, len(headers) + 1):
            boq.cell(row=sub, column=col).fill = SUBTOTAL_FILL
        section_total_cells.append((section.title, f"F{sub}"))
        _link(boq.cell(row=sec_row, column=18, value="Summary"), "Project Summary", "A1")
        row += 2
    grand = row
    missing_row, pending_row = grand + 1, grand + 2
    span = f"6:$%s${max(grand - 1, 6)}"
    q_rng, e_rng, d_rng = (f"${c}$" + span % c for c in ("Q", "E", "D"))
    label = (f'=IF(F{missing_row}>0,"PRICED SUBTOTAL — "&F{missing_row}&" row(s) without a rate",'
             f'IF(F{pending_row}>0,"PRICED SUBTOTAL — "&F{pending_row}&" row(s) with a pending quantity","GRAND TOTAL"))')
    total_label = boq.cell(row=grand, column=2, value=label)
    total_label.font = Font(name=FONT, bold=True, size=12)
    _num(boq, grand, 6, "=" + ("+".join(cell for _t, cell in section_total_cells) if section_total_cells else "0"), money_fmt, bold=True)
    _text(boq, missing_row, 2, "Rows without a rate (blank rate; a 0.00 rate is priced)")
    _num(boq, missing_row, 6, f"=SUMPRODUCT(({q_rng}=1)*(LEN({e_rng})=0))", "0")
    _text(boq, pending_row, 2, "Rows with a pending quantity (not in the sum)")
    _num(boq, pending_row, 6, f"=SUMPRODUCT(({q_rng}=1)*(LEN({d_rng})=0))", "0")
    _finish(boq, len(headers), pending_row)

    # ---- Room Measurements --------------------------------------------
    rm = sheets["Room Measurements"]
    _header(rm, 1, ["Room boundary ID", "Room", "Floor", "Source", "Status", "Vertex / item", "X (m)", "Y (m)",
                    "Floor area (m²)", "Perimeter (m)", "Notes"], [38, 20, 14, 18, 11, 18, 10, 10, 14, 13, 50])
    r = 2
    from core.services.measurement_setup import room_payload

    for boundary in project.room_boundaries.exclude(status="superseded").order_by("created_at"):
        data = room_payload(boundary)
        q = data.get("quantities") or {}
        _text(rm, r, 1, str(boundary.id))
        _text(rm, r, 2, boundary.name, bold=True)
        _text(rm, r, 3, boundary.floor)
        _text(rm, r, 4, boundary.source)
        _text(rm, r, 5, boundary.status)
        dims = (boundary.evidence or {}).get("dimensions") or {}
        if dims:
            _text(rm, r, 6, "Confirmed internal dimensions")
            _num(rm, r, 7, float(dims["length_m"]), editable=True)
            _num(rm, r, 8, float(dims["width_m"]), editable=True)
            _num(rm, r, 9, f"=G{r}*H{r}", _unit_fmt("m2"))
            _num(rm, r, 10, f"=2*(G{r}+H{r})", _unit_fmt("m"))
        else:
            _num(rm, r, 9, float(q["gross_floor_area_m2"]) if q.get("gross_floor_area_m2") else None, _unit_fmt("m2"))
            _num(rm, r, 10, float(q["perimeter_m"]) if q.get("perimeter_m") else None, _unit_fmt("m"))
        _text(rm, r, 11, f"Net floor area {q.get('net_floor_area_m2', '—')} m² after holes; skirting perimeter {q.get('skirting_perimeter_m', '—')} m. "
                         "Internal boundary (not a centreline preview).")
        r += 1
        for index, (x, y) in enumerate(boundary.outer or [], start=1):
            _text(rm, r, 6, f"Vertex {index}")
            _num(rm, r, 7, float(x))
            _num(rm, r, 8, float(y))
            r += 1
        for hole in boundary.holes or []:
            _text(rm, r, 6, f"Hole: {hole.get('kind')} {hole.get('label', '')}".strip())
            _text(rm, r, 11, "; ".join(f"({a}, {b})" for a, b in hole.get("ring", [])))
            r += 1
        for zone in boundary.zones or []:
            _text(rm, r, 6, f"Finish zone: {zone.get('label', '')}")
            _text(rm, r, 11, f"{zone.get('finish', '')}: " + "; ".join(f"({a}, {b})" for a, b in zone.get("ring", [])))
            r += 1
        r += 1
    _finish(rm, 11, r)

    # ---- Drawing Register --------------------------------------------
    dr = sheets["Drawing Register"]
    _header(dr, 1, ["Drawing ID", "Drawing", "File", "SHA-256 (first 16)", "Sheet ID", "Sheet", "Title", "Revision", "Floor",
                    "Building", "Page", "Counts toward quantities", "Status in this export"],
            [38, 24, 24, 18, 38, 10, 24, 9, 14, 12, 6, 12, 26])
    r = 2
    for drawing in project.drawings.order_by("created_at"):
        for sheet in drawing.sheets.order_by("page_number"):
            _text(dr, r, 1, str(drawing.id))
            _text(dr, r, 2, drawing.title)
            _text(dr, r, 3, drawing.original_filename)
            _text(dr, r, 4, (drawing.sha256 or "")[:16])
            _text(dr, r, 5, str(sheet.id))
            _text(dr, r, 6, sheet.sheet_number)
            _text(dr, r, 7, sheet.title)
            _text(dr, r, 8, sheet.revision)
            _text(dr, r, 9, sheet.floor)
            _text(dr, r, 10, sheet.building)
            dr.cell(row=r, column=11, value=sheet.page_number)
            _text(dr, r, 12, "Yes" if sheet.counts_toward_quantities else "No")
            _text(dr, r, 13, "Active" if sheet.counts_toward_quantities else ("Superseded — excluded" if reviewed else "Superseded / excluded (evidence only)"))
            r += 1
    _finish(dr, 13, r)

    # ---- Discrepancies -------------------------------------------------
    ds = sheets["Discrepancies"]
    _header(ds, 1, ["Source", "ID", "Subject", "Plan / measured", "Schedule / expected", "Status", "Resolution", "Message"],
            [16, 38, 20, 16, 18, 14, 18, 70])
    r = 2
    for disc in ScheduleDiscrepancy.objects.filter(pair__project=project).order_by("mark_key"):
        _text(ds, r, 1, "Schedule count")
        _text(ds, r, 2, str(disc.id))
        _text(ds, r, 3, disc.mark_key)
        ds.cell(row=r, column=4, value=disc.plan_count)
        ds.cell(row=r, column=5, value=disc.schedule_count)
        _text(ds, r, 6, disc.status)
        _text(ds, r, 7, disc.resolution)
        _text(ds, r, 8, disc.resolution_note)
        r += 1
    for m in measurements:
        for issue in m.issues or []:
            _text(ds, r, 1, "Measurement")
            _text(ds, r, 2, str(m.id))
            _text(ds, r, 3, m.reference)
            _text(ds, r, 6, m.status)
            _text(ds, r, 7, issue.get("code", ""))
            _text(ds, r, 8, issue.get("message", ""))
            if str(m.id) in block_row:
                _link(ds.cell(row=r, column=2), "Measurement Sheets", f"A{block_row[str(m.id)]}", str(m.id))
            r += 1
    _finish(ds, 8, r)

    # ---- Manual Adjustments -------------------------------------------
    ma = sheets["Manual Adjustments"]
    _header(ma, 1, ["Kind", "Target", "Bill item", "Previous", "New", "Unit", "Reason / documented source", "By", "Recorded"],
            [22, 38, 10, 12, 12, 7, 60, 16, 20])
    r = 2
    for adj in QuantityAdjustment.objects.filter(item__section__project=project).select_related("item").order_by("created_at"):
        _text(ma, r, 1, f"Bill {adj.kind}")
        _text(ma, r, 2, str(adj.item_id))
        _text(ma, r, 3, adj.item.code)
        ma.cell(row=r, column=4, value=_f(adj.previous_value))
        ma.cell(row=r, column=5, value=_f(adj.new_value))
        _text(ma, r, 6, adj.item.unit)
        _text(ma, r, 7, adj.reason)
        _text(ma, r, 9, adj.created_at.strftime("%Y-%m-%d %H:%M"))
        r += 1
    for item in all_items:
        if item.quantity_type == BOQItem.QuantityType.MANUAL:
            _text(ma, r, 1, "Manual quantity")
            _text(ma, r, 2, str(item.id))
            _text(ma, r, 3, item.code)
            ma.cell(row=r, column=5, value=_f(item.manual_quantity))
            _text(ma, r, 6, item.unit)
            _text(ma, r, 7, item.manual_source or "MISSING SOURCE")
            r += 1
    for inp in MeasurementInput.objects.filter(measurement__project=project, source_kind="manual").select_related("measurement"):
        _text(ma, r, 1, "Manual measurement input")
        _text(ma, r, 2, str(inp.measurement_id))
        _text(ma, r, 3, inp.measurement.boq_item.code if inp.measurement.boq_item else "")
        ma.cell(row=r, column=5, value=_f(inp.value))
        _text(ma, r, 6, display_unit(inp.unit))
        _text(ma, r, 7, f"{inp.name}: {inp.note}")
        _text(ma, r, 8, (inp.source_ref or {}).get("manual_by", ""))
        r += 1
    for adj in MeasurementAdjustment.objects.filter(measurement__project=project).select_related("measurement__boq_item"):
        if (adj.dims_source or {}).get("manual") or adj.rule == "manual":
            _text(ma, r, 1, f"Manual {adj.kind}")
            _text(ma, r, 2, str(adj.id))
            _text(ma, r, 3, adj.measurement.boq_item.code if adj.measurement.boq_item else "")
            ma.cell(row=r, column=5, value=_f(adj.quantity))
            _text(ma, r, 6, display_unit(adj.unit))
            _text(ma, r, 7, (adj.dims_source or {}).get("manual_reason") or adj.reason)
            _text(ma, r, 8, (adj.dims_source or {}).get("manual_by", ""))
            r += 1
    _finish(ma, 9, r)

    # ---- Verification Summary ------------------------------------------
    vs = sheets["Verification Summary"]
    vs["A1"] = "VERIFICATION SUMMARY"
    vs["A1"].font = Font(name=FONT, bold=True, size=13)
    _text(vs, 2, 1, "Application-level review status only. This is not professional certification. "
                    "Measurement rules are project-defined; Grandee does not claim BESMM4 compliance.", italic=True)
    _header(vs, 4, ["Bill item", "Description", "Quantity type", "Review status", "Item ID"], [10, 52, 12, 22, 38])
    r = 5
    for item in all_items:
        payload = payloads.get(str(item.id)) or item_payload(item)
        cell = _text(vs, r, 1, item.code)
        if str(item.id) in item_rows:
            _link(cell, "Bill of Quantities", f"A{item_rows[str(item.id)]}", item.code or "row")
        _text(vs, r, 2, item.description)
        _text(vs, r, 3, item.quantity_type)
        _text(vs, r, 4, payload["review_status"].replace("_", " "))
        _text(vs, r, 5, str(item.id))
        r += 1
    r += 1
    statuses: dict[str, int] = {}
    for m in measurements:
        statuses[m.get_status_display()] = statuses.get(m.get_status_display(), 0) + 1
    _text(vs, r, 1, "Measurements by status", bold=True)
    r += 1
    for label, count in sorted(statuses.items()):
        _text(vs, r, 2, label)
        vs.cell(row=r, column=3, value=count)
        r += 1
    r += 1
    from core.services.measured_boq import review_panel

    panel = review_panel(project)
    _text(vs, r, 1, "Open review issues", bold=True)
    r += 1
    for key, count in panel["counts"].items():
        _text(vs, r, 2, key.replace("_", " "))
        vs.cell(row=r, column=3, value=count)
        r += 1
    _finish(vs, 5, r, landscape=False)

    # ---- Project Summary -------------------------------------------------
    ps = sheets["Project Summary"]
    ps["A1"] = "PROJECT SUMMARY"
    ps["A1"].font = Font(name=FONT, bold=True, size=16)
    meta = [
        ("Project", project.name),
        ("Client", project.client_name or "—"),
        ("Location", project.location or "—"),
        ("Currency", currency),
        ("Export mode", ("REVIEWED — verified quantities only" if reviewed else "DRAFT — includes flagged incomplete items")
         + (" · QUANTITY-ONLY: rates not issued; to be priced" if quantity_only else "")),
        ("Generated", timezone.localtime().strftime("%d %b %Y %H:%M")),
        ("Issue reference", issue_ref),
        ("Measurement rules", "Project-defined profile (not described as BESMM4 compliant)."),
        ("Review", "Application-level review; not professional certification."),
        ("Editable inputs", "Yellow cells. Quantities, amounts, subtotals and totals are live formulas."),
    ]
    for index, (label, value) in enumerate(meta, start=3):
        _text(ps, index, 1, label, bold=True)
        _text(ps, index, 2, value)
    r = 3 + len(meta) + 1
    _header(ps, r, ["Section", f"Subtotal ({currency})", "Link"], [34, 22, 24])
    ps.freeze_panes = None
    r += 1
    for title, cell in section_total_cells:
        _text(ps, r, 1, title)
        _num(ps, r, 2, f"='Bill of Quantities'!{cell}", money_fmt)
        _link(ps.cell(row=r, column=3, value="Open in bill"), "Bill of Quantities", cell.replace("F", "A"))
        r += 1
    total_cell = ps.cell(row=r, column=1, value=f"='Bill of Quantities'!B{grand}")
    total_cell.font = Font(name=FONT, bold=True, size=10)
    _num(ps, r, 2, f"='Bill of Quantities'!F{grand}", money_fmt, bold=True)
    r += 1
    _text(ps, r, 1, "Rows without a rate", bold=True)
    _num(ps, r, 2, f"='Bill of Quantities'!F{missing_row}", "0")
    r += 1
    _text(ps, r, 1, "Rows with a pending quantity", bold=True)
    _num(ps, r, 2, f"='Bill of Quantities'!F{pending_row}", "0")
    r += 1
    _text(ps, r, 1, "Total label", bold=True)
    ps.cell(row=r, column=2, value=f"='Bill of Quantities'!B{grand}")
    r += 2
    _text(ps, r, 1, "Worksheets", bold=True)
    r += 1
    for name in SHEETS[1:]:
        _link(ps.cell(row=r, column=1, value=name), name, "A1")
        r += 1
    _finish(ps, 3, r, landscape=False)

    for ws in wb.worksheets:
        ws.sheet_view.zoomScale = 100
    buffer = io.BytesIO()
    wb.save(buffer)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in project.name)[:40] or "project"
    return buffer.getvalue(), f"{safe}-boq-{mode}.xlsx"


def expected_values(project: Project) -> dict:
    """Authoritative server values keyed by item id (for workbook validation)."""
    from core.services.boq import project_boq

    data = project_boq(project)
    rows = {}
    for section in data["sections"]:
        for item in section["items"]:
            if item.get("row_kind", "item") != "item":
                continue
            rows[item["id"]] = {
                "quantity": item["effective_quantity"] if item.get("quantity_available", True) else None,
                "amount": item["amount"],
                "quantity_type": item.get("quantity_type", "count"),
            }
    return {"items": rows, "total": data["total"], "sections": {s["id"]: s["subtotal"] for s in data["sections"]}}
