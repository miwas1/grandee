"""Editable Excel workbook export with live formulas and evidence references.

See ``docs/day-3-integration.md`` ("Excel export"). Two modes exist:

* ``draft`` (default) — the working bill;
* ``reviewed`` — only produced when the project has no unverified counting
  occurrences, no unverified or stale bill rows and no open conflicts. The API
  refuses it with 409 otherwise.

The BOQ quantity is a ``COUNTIFS`` formula over the References (evidence) sheet
plus the explicit adjustment, or the override value. The Breakdown sheet counts
confirmed, pending, total and rejected occurrences per row × sheet with
``COUNTIFS`` formulas over the same sheet. User text is always written as
literal text, never as a formula.
"""
from __future__ import annotations

import io
from datetime import datetime
from decimal import Decimal

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from core.models import Project, is_counted_entity
from core.services.boq import project_boq

HEADER_FILL = PatternFill("solid", fgColor="1F2937")
SECTION_FILL = PatternFill("solid", fgColor="E5E7EB")
TOTAL_FILL = PatternFill("solid", fgColor="F3F4F6")
THIN = Side(style="thin", color="D1D5DB")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
MONEY_FORMAT = "#,##0.00"
QTY_FORMAT = "#,##0.###"

# References sheet columns used by formulas (1-indexed).
REF_VERIFICATION_COL = get_column_letter(14)  # N: Entity verification
REF_SHEET_ID_COL = get_column_letter(29)  # AC: Sheet ID
REF_ITEM_ID_COL = get_column_letter(31)  # AE: Bill row ID
REF_SHEET_COUNTS_COL = get_column_letter(32)  # AF: Sheet counts toward quantities
REF_COUNTS_IN_QTY_COL = get_column_letter(33)  # AG: Counts in quantity
REF_LAST_COL = get_column_letter(33)  # AG: every evidence column
# BOQ column holding the stable bill row UUID.
BOQ_ITEM_ID_COL = get_column_letter(19)  # S: Item ID
_RISKY_TEXT_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

MODES = ("draft", "reviewed")


def _natural(label: str) -> tuple:
    """Sort D01-2 before D01-10."""
    head, _, tail = (label or "").rpartition("-")
    return (head, int(tail)) if tail.isdigit() else (label or "", 0)


def _apply_literal(cell, raw) -> None:
    """Write user text as a safe literal cell (see :func:`_literal_cell`)."""
    value = raw
    if value is None:
        value = ""
    elif not isinstance(value, str):
        value = str(value)
    value = ILLEGAL_CHARACTERS_RE.sub("", value)
    cell.value = value
    cell.data_type = "s"
    if value.startswith(_RISKY_TEXT_PREFIXES):
        cell.quotePrefix = True


def _literal(cell) -> None:
    """Force user-supplied text to stay literal, never a formula.

    XML-illegal control characters are stripped (they otherwise make openpyxl
    raise and return HTTP 500) and cells whose text starts with a formula-like
    character are marked with Excel's ``quotePrefix`` so re-editing cannot
    activate them as formulas.
    """
    _apply_literal(cell, cell.value)


def _literal_cell(sheet, *, row: int, column: int, value):
    """Create a cell from untrusted text without openpyxl validating raw XML first."""
    cell = sheet.cell(row=row, column=column)
    _apply_literal(cell, value)
    return cell


def _style_header(row, width: int) -> None:
    for col in range(1, width + 1):
        cell = row[col - 1]
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = BORDER


def _bbox_values(raw) -> list:
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        try:
            return [float(value) for value in raw]
        except (TypeError, ValueError):
            pass
    return [None, None, None, None]


def _reference_countifs(
    range_start: int,
    range_end: int,
    *,
    item_cell: str,
    sheet_cell: str | None = None,
    verification: str,
    require_counting_sheet: bool = True,
) -> str:
    """Build a COUNTIFS over the References (evidence) sheet.

    Count eligibility always requires the occurrence's sheet to count toward
    quantities; rejected occurrences never match ``<>rejected``.
    """
    parts = [
        f"References!${REF_ITEM_ID_COL}${range_start}:${REF_ITEM_ID_COL}${range_end}",
        item_cell,
    ]
    if sheet_cell is not None:
        parts.append(
            f"References!${REF_SHEET_ID_COL}${range_start}:${REF_SHEET_ID_COL}${range_end}"
        )
        parts.append(sheet_cell)
    if require_counting_sheet:
        parts.append(
            f"References!${REF_SHEET_COUNTS_COL}${range_start}:${REF_SHEET_COUNTS_COL}${range_end}"
        )
        parts.append('"Yes"')
    parts.append(
        f"References!${REF_VERIFICATION_COL}${range_start}:${REF_VERIFICATION_COL}${range_end}"
    )
    parts.append(f'"{verification}"')
    return "COUNTIFS(" + ",".join(parts) + ")"


def _snapshot_id(*snapshots) -> str:
    for snapshot in snapshots:
        if isinstance(snapshot, dict) and snapshot.get("id"):
            return str(snapshot["id"])
    return ""


def build_workbook(project: Project, mode: str = "draft", pricing: str = "priced") -> tuple[bytes, str]:
    """Return (xlsx bytes, suggested filename).

    ``pricing="quantity_only"`` leaves every rate blank and marks the bill
    as quantity-only. The total label is a live formula: ``TOTAL`` only when
    every row has a rate, otherwise ``PRICED SUBTOTAL — n row(s) without a rate``.
    """
    if mode not in MODES:
        raise ValueError(f"Unknown export mode: {mode!r}")
    if pricing not in ("priced", "quantity_only"):
        raise ValueError(f"Unknown pricing mode: {pricing!r}")
    quantity_only = pricing == "quantity_only"
    reviewed = mode == "reviewed"
    mode_label = ("REVIEWED" if reviewed else "DRAFT") + (" — QUANTITY-ONLY (rates not issued)" if quantity_only else "")

    wb = Workbook()
    boq_sheet = wb.active
    boq_sheet.title = "BOQ"
    breakdown_sheet = wb.create_sheet("Breakdown")
    refs_sheet = wb.create_sheet("References")
    adj_sheet = wb.create_sheet("Adjustments")
    history_sheet = wb.create_sheet("History")
    issued_sheet = wb.create_sheet("Issued references")

    sections = list(
        project.sections.prefetch_related(
            "items__adjustments", "items__entities__sheet__drawing", "items__entities__entity_type"
        ).order_by("sort_order", "created_at")
    )

    # Grid references for every linked occurrence, generated from structured data.
    from grids.references import references_for_entities  # grids depends on core

    linked = [entity for section in sections for item in section.items.all() for entity in item.entities.all()]
    ref_rows = {row["entity_id"]: row for row in references_for_entities(linked, include_history=False)}
    # Identically named sheets across drawings must stay distinct in BOQ!K.
    label_drawings: dict[str, set] = {}
    for entity in linked:
        if is_counted_entity(entity):
            label_drawings.setdefault(entity.sheet.full_label, set()).add(entity.sheet.drawing_id)

    def sheet_count_key(entity) -> str:
        label = entity.sheet.full_label
        if len(label_drawings.get(label, ())) > 1:
            drawing = entity.sheet.drawing
            return f"{drawing.title or drawing.original_filename} · {label}"
        return label
    # Last data row of the References sheet (header is row 1). When there are no
    # references the ranges point at the header row, so COUNTIFS returns 0.
    ref_total = len(linked)
    ref_last = max(1, 1 + ref_total)
    ref_start = 2 if ref_total else 1

    # ---- BOQ tab -------------------------------------------------------
    boq_sheet["A1"] = f"BILL OF QUANTITIES — {mode_label}"
    boq_sheet["A1"].font = Font(bold=True, size=16)
    _literal_cell(boq_sheet, row=2, column=1, value=project.name)
    boq_sheet["A2"].font = Font(bold=True, size=12)
    status_text = (
        "REVIEWED — verified bill of quantities traceable to drawing evidence"
        if reviewed
        else "DRAFT — quantities traceable to drawing evidence; not yet fully verified"
    )
    meta = [
        ("Client", project.client_name or "—"),
        ("Location", project.location or "—"),
        ("Currency", project.currency),
        ("Generated", timezone.localtime().strftime("%d %b %Y %H:%M")),
        ("Status", status_text),
        (
            "Grid references",
            "REF- axes are reference grids generated by Grandee, not original engineering grids. "
            "Their spacing is not a measurement.",
        ),
    ]
    row = 3
    for label, value in meta:
        boq_sheet.cell(row=row, column=1, value=label).font = Font(bold=True, size=9)
        _literal_cell(boq_sheet, row=row, column=2, value=value)
        row += 1

    header_row = row + 1
    headers = [
        "Item No",
        "Description",
        "Unit",
        "Quantity",
        f"Rate ({project.currency})",
        f"Amount ({project.currency})",
        "Linked",
        "Adjustment",
        "Override",
        "Override reason",
        "Sheet counts",
        "Evidence",
        "Verification",
        "Grid references",
        "References to review",
        "Drawing references",
        "Verification status",
        "Flags",
        "Item ID",
    ]
    for col, header in enumerate(headers, start=1):
        boq_sheet.cell(row=header_row, column=col, value=header)
    _style_header(boq_sheet[header_row], len(headers))

    ref_row = 2
    ref_headers = [
        "Bill item",
        "Description",
        "Entity ID",
        "Reference",
        "Type",
        "Category",
        "Drawing",
        "Drawing reference",
        "Drawing revision",
        "Page",
        "X (0-1 from left)",
        "Y (0-1 from bottom, PDF)",
        "Source",
        "Entity verification",
        "Floor",
        "Grid reference",
        "Full reference",
        "Reference source",
        "Grid system",
        "Reference status",
        "Review reason",
        "Other grid references",
        "Tag",
        "Subtype",
        "BBox x0",
        "BBox y0",
        "BBox x1",
        "BBox y1",
        "Sheet ID",
        "Drawing ID",
        "Bill row ID",
        "Sheet counts toward quantities",
        "Counts in quantity",
    ]
    for col, header in enumerate(ref_headers, start=1):
        refs_sheet.cell(row=1, column=col, value=header)
    _style_header(refs_sheet[1], len(ref_headers))
    refs_sheet.freeze_panes = "A2"

    for col, header in enumerate(
        ["Bill item", "Kind", "Previous", "New", "Reason", "Recorded"], start=1
    ):
        adj_sheet.cell(row=1, column=col, value=header)
    _style_header(adj_sheet[1], 6)
    adj_sheet.freeze_panes = "A2"
    adj_row = 2

    bd_headers = [
        "Bill item",
        "Description",
        "Bill row ID",
        "Sheet",
        "Sheet ID",
        "Floor",
        "Confirmed",
        "Pending",
        "Total",
        "Rejected",
        "Sheet counts toward quantities",
        "Drawing",
    ]
    for col, header in enumerate(bd_headers, start=1):
        breakdown_sheet.cell(row=1, column=col, value=header)
    _style_header(breakdown_sheet[1], len(bd_headers))
    breakdown_sheet.freeze_panes = "A2"
    bd_row = 2

    current = header_row + 1
    subtotal_cells: list[str] = []
    for section in sections:
        _literal_cell(boq_sheet, row=current, column=1, value=section.code)
        _literal_cell(boq_sheet, row=current, column=2, value=section.title)
        boq_sheet.cell(row=current, column=2).font = Font(bold=True, size=11)
        for col in range(1, len(headers) + 1):
            boq_sheet.cell(row=current, column=col).fill = SECTION_FILL
            boq_sheet.cell(row=current, column=col).border = BORDER
        current += 1

        section_first = current
        for item in section.items.all():
            entities = sorted(
                item.entities.all(),
                key=lambda entity: (
                    entity.sheet.drawing.created_at,
                    entity.sheet.page_number,
                    entity.entity_type.code,
                    _natural(entity.label),
                    entity.created_at,
                ),
            )
            _literal_cell(boq_sheet, row=current, column=1, value=item.code)
            _literal_cell(boq_sheet, row=current, column=2, value=item.description)
            _literal_cell(boq_sheet, row=current, column=3, value=item.unit)
            # Quantity derives from counting links on the References sheet plus
            # the adjustment, unless overridden. Rejected occurrences never count.
            counting_formula = _reference_countifs(
                ref_start,
                ref_last,
                item_cell=f"${BOQ_ITEM_ID_COL}{current}",
                verification="<>rejected",
            )
            if getattr(item, "quantity_type", "count") == "count":
                boq_sheet.cell(
                    row=current,
                    column=4,
                    value=f'=IF(I{current}="",{counting_formula}+H{current},I{current})',
                )
            else:
                # Day 5 typed rows never use the integer COUNTIFS path. This
                # legacy workbook carries the server quantity as a value; the
                # typed workbook holds the full measurement formulas.
                quantity_value = item.effective_quantity if item.quantity_available else None
                boq_sheet.cell(row=current, column=4, value=quantity_value)
            if item.rate is None or quantity_only:
                boq_sheet.cell(row=current, column=5, value=None)
            else:
                boq_sheet.cell(row=current, column=5, value=item.rate)
                boq_sheet.cell(row=current, column=5).number_format = MONEY_FORMAT
            boq_sheet.cell(
                row=current,
                column=6,
                value=f'=IF(OR(D{current}="",E{current}=""),"",ROUND(D{current}*E{current},2))',
            )
            # Rejected and excluded occurrences stay listed as evidence but
            # never count toward the linked total or quantity.
            counting = [entity for entity in entities if is_counted_entity(entity)]
            rejected = [entity for entity in entities if entity.verification == "rejected"]
            boq_sheet.cell(
                row=current,
                column=7,
                value="="
                + _reference_countifs(
                    ref_start,
                    ref_last,
                    item_cell=f"${BOQ_ITEM_ID_COL}{current}",
                    verification="<>rejected",
                ),
            )
            boq_sheet.cell(row=current, column=8, value=item.quantity_adjustment)
            if item.override_quantity is not None:
                boq_sheet.cell(row=current, column=9, value=item.override_quantity)
            _literal_cell(boq_sheet, row=current, column=10, value=item.override_reason)
            sheet_counts: dict[str, int] = {}
            for entity in counting:
                key = sheet_count_key(entity)
                sheet_counts[key] = sheet_counts.get(key, 0) + 1
            _literal_cell(boq_sheet, row=current, column=11, value="; ".join(f"{k}: {v}" for k, v in sheet_counts.items()))
            ref_start_row = ref_row
            for entity in entities:
                _literal_cell(refs_sheet, row=ref_row, column=1, value=item.code)
                _literal_cell(refs_sheet, row=ref_row, column=2, value=item.description)
                _literal_cell(refs_sheet, row=ref_row, column=3, value=str(entity.id))
                _literal_cell(refs_sheet, row=ref_row, column=4, value=entity.label)
                _literal_cell(refs_sheet, row=ref_row, column=5, value=entity.entity_type.code)
                _literal_cell(refs_sheet, row=ref_row, column=6, value=entity.entity_type.category)
                _literal_cell(refs_sheet, row=ref_row, column=7, value=entity.sheet.drawing.title or entity.sheet.drawing.original_filename)
                _literal_cell(refs_sheet, row=ref_row, column=8, value=entity.sheet.sheet_number)
                _literal_cell(refs_sheet, row=ref_row, column=9, value=entity.sheet.revision)
                refs_sheet.cell(row=ref_row, column=10, value=entity.sheet.page_number)
                refs_sheet.cell(row=ref_row, column=11, value=entity.x)
                refs_sheet.cell(row=ref_row, column=12, value=entity.y)
                _literal_cell(refs_sheet, row=ref_row, column=13, value=entity.source)
                _literal_cell(refs_sheet, row=ref_row, column=14, value=entity.verification)
                ref = ref_rows.get(str(entity.id)) or {}
                primary = ref.get("primary") or {}
                _literal_cell(refs_sheet, row=ref_row, column=15, value=entity.sheet.floor)
                _literal_cell(refs_sheet, row=ref_row, column=16, value=ref.get("grid_text", ""))
                _literal_cell(refs_sheet, row=ref_row, column=17, value=ref.get("full_text", ""))
                _literal_cell(refs_sheet, row=ref_row, column=18, value={"original": "Original grid", "generated": "Generated reference grid (REF)"}.get(
                            ref.get("reference_source"), "No grid reference"
                        ))
                _literal_cell(refs_sheet, row=ref_row, column=19, value=primary.get("system_name", ""))
                _literal_cell(refs_sheet, row=ref_row, column=20, value={"current": "Current", "review": "Needs review"}.get(ref.get("status"), "No reference"))
                _literal_cell(refs_sheet, row=ref_row, column=21, value=primary.get("review_reason", ""))
                _literal_cell(refs_sheet, row=ref_row, column=22, value="; ".join(f"{alt['system_name']}: {alt['grid_text']}" for alt in ref.get("alternatives", [])))
                # Appended evidence columns (Day 3).
                _literal_cell(refs_sheet, row=ref_row, column=23, value=entity.tag)
                _literal_cell(refs_sheet, row=ref_row, column=24, value=entity.subtype)
                for offset, value in enumerate(_bbox_values(entity.bbox)):
                    refs_sheet.cell(row=ref_row, column=25 + offset, value=value)
                _literal_cell(refs_sheet, row=ref_row, column=29, value=str(entity.sheet_id))
                _literal_cell(refs_sheet, row=ref_row, column=30, value=str(entity.sheet.drawing_id))
                _literal_cell(refs_sheet, row=ref_row, column=31, value=str(item.id))
                _literal_cell(refs_sheet, row=ref_row, column=32, value="Yes" if entity.sheet.counts_toward_quantities else "No")
                _literal_cell(refs_sheet, row=ref_row, column=33, value="Yes" if is_counted_entity(entity) else "No")
                ref_row += 1
            if entities:
                evidence = f"References!A{ref_start_row}:{REF_LAST_COL}{ref_row - 1}"
                cell = boq_sheet.cell(row=current, column=12, value=evidence)
                cell.hyperlink = f"#'References'!A{ref_start_row}"
                cell.font = Font(color="1D4ED8", underline="single")
            else:
                _literal_cell(boq_sheet, row=current, column=12, value="No linked evidence")
            _literal_cell(boq_sheet, row=current, column=13, value=item.verification_state)
            texts: list[str] = []
            review = 0
            drawing_refs: list[str] = []
            for entity in counting:
                ref = ref_rows.get(str(entity.id)) or {}
                text = f"{entity.sheet.display_name} {ref['grid_text']}" if ref.get("grid_text") else ""
                if text and text not in texts:
                    texts.append(text)
                review += ref.get("status") == "review"
                drawing = entity.sheet.drawing
                drawing_text = (
                    f"{drawing.title or drawing.original_filename} · {entity.sheet.full_label}"
                )
                if drawing_text not in drawing_refs:
                    drawing_refs.append(drawing_text)
            _literal_cell(boq_sheet, row=current, column=14, value="; ".join(texts))
            boq_sheet.cell(row=current, column=15, value=review)
            _literal_cell(boq_sheet, row=current, column=16, value="; ".join(drawing_refs))
            confirmed = sum(1 for entity in entities if entity.verification == "verified")
            pending = sum(1 for entity in entities if entity.verification == "unverified")
            _literal_cell(boq_sheet, row=current, column=17, value=(
                        f"{item.verification_state}; {confirmed} verified, "
                        f"{pending} unverified, {len(rejected)} rejected"
                    ))
            _literal_cell(boq_sheet, row=current, column=18, value="; ".join(str(flag) for flag in (item.flags or [])))
            _literal_cell(boq_sheet, row=current, column=19, value=str(item.id))

            for col in range(1, len(headers) + 1):
                boq_sheet.cell(row=current, column=col).border = BORDER
            boq_sheet.cell(row=current, column=4).number_format = QTY_FORMAT
            boq_sheet.cell(row=current, column=6).number_format = MONEY_FORMAT
            boq_sheet.cell(row=current, column=8).number_format = QTY_FORMAT
            boq_sheet.cell(row=current, column=9).number_format = QTY_FORMAT

            # ---- Breakdown tab: one row per bill row × sheet ----------------
            sheet_groups: dict = {}
            for entity in entities:
                entry = sheet_groups.get(entity.sheet_id)
                if entry is None:
                    entry = (entity.sheet, [])
                    sheet_groups[entity.sheet_id] = entry
                entry[1].append(entity)
            for sheet, sheet_entities in sheet_groups.values():
                _literal_cell(breakdown_sheet, row=bd_row, column=1, value=item.code)
                _literal_cell(breakdown_sheet, row=bd_row, column=2, value=item.description)
                _literal_cell(breakdown_sheet, row=bd_row, column=3, value=str(item.id))
                _literal_cell(breakdown_sheet, row=bd_row, column=4, value=sheet.full_label)
                _literal_cell(breakdown_sheet, row=bd_row, column=5, value=str(sheet.id))
                _literal_cell(breakdown_sheet, row=bd_row, column=6, value=sheet.floor)
                breakdown_sheet.cell(
                    row=bd_row,
                    column=7,
                    value="="
                    + _reference_countifs(
                        2,
                        ref_last,
                        item_cell=f"$C{bd_row}",
                        sheet_cell=f"$E{bd_row}",
                        verification="verified",
                    ),
                )
                breakdown_sheet.cell(
                    row=bd_row,
                    column=8,
                    value="="
                    + _reference_countifs(
                        2,
                        ref_last,
                        item_cell=f"$C{bd_row}",
                        sheet_cell=f"$E{bd_row}",
                        verification="unverified",
                    ),
                )
                breakdown_sheet.cell(
                    row=bd_row,
                    column=9,
                    value="="
                    + _reference_countifs(
                        2,
                        ref_last,
                        item_cell=f"$C{bd_row}",
                        sheet_cell=f"$E{bd_row}",
                        verification="<>rejected",
                    ),
                )
                breakdown_sheet.cell(
                    row=bd_row,
                    column=10,
                    value="="
                    + _reference_countifs(
                        2,
                        ref_last,
                        item_cell=f"$C{bd_row}",
                        sheet_cell=f"$E{bd_row}",
                        verification="rejected",
                    ),
                )
                _literal_cell(breakdown_sheet, row=bd_row, column=11, value="Yes" if sheet.counts_toward_quantities else "No")
                drawing = sheet.drawing
                _literal_cell(breakdown_sheet, row=bd_row, column=12, value=drawing.title or drawing.original_filename)
                for col in range(1, len(bd_headers) + 1):
                    breakdown_sheet.cell(row=bd_row, column=col).border = BORDER
                bd_row += 1

            for adjustment in sorted(item.adjustments.all(), key=lambda row: row.created_at):
                _literal_cell(adj_sheet, row=adj_row, column=1, value=item.code)
                _literal_cell(adj_sheet, row=adj_row, column=2, value=adjustment.kind)
                if adjustment.previous_value is not None:
                    adj_sheet.cell(row=adj_row, column=3, value=adjustment.previous_value)
                if adjustment.new_value is not None:
                    adj_sheet.cell(row=adj_row, column=4, value=adjustment.new_value)
                _literal_cell(adj_sheet, row=adj_row, column=5, value=adjustment.reason)
                adj_sheet.cell(
                    row=adj_row,
                    column=6,
                    value=timezone.localtime(adjustment.created_at).strftime("%d %b %Y %H:%M"),
                )
                adj_row += 1
            current += 1

        section_last = current - 1
        _literal_cell(boq_sheet, row=current, column=2, value=f"Subtotal — {section.title}")
        boq_sheet.cell(row=current, column=2).font = Font(bold=True)
        if section_last >= section_first:
            boq_sheet.cell(
                row=current,
                column=6,
                value=f"=SUM(F{section_first}:F{section_last})",
            )
            subtotal_cells.append(f"F{current}")
        else:
            boq_sheet.cell(row=current, column=6, value=0)
        boq_sheet.cell(row=current, column=6).number_format = MONEY_FORMAT
        boq_sheet.cell(row=current, column=6).font = Font(bold=True)
        for col in range(1, len(headers) + 1):
            boq_sheet.cell(row=current, column=col).fill = TOTAL_FILL
            boq_sheet.cell(row=current, column=col).border = BORDER
        current += 1

    boq_sheet.cell(row=current, column=2, value="TOTAL").font = Font(bold=True, size=12)
    # Day 6: the sum is only a total when every row has a rate. The live note
    # beside it says "priced subtotal — n row(s) without a rate" otherwise.
    missing_formula = f"SUMPRODUCT(ISNUMBER(D1:D{max(current - 1, 1)})*(E1:E{max(current - 1, 1)}=\"\"))"
    boq_sheet.cell(
        row=current,
        column=3,
        value=f'=IF({missing_formula}>0,"PRICED SUBTOTAL — "&{missing_formula}&" row(s) without a rate","Complete")',
    ).font = Font(bold=True)
    if subtotal_cells:
        boq_sheet.cell(row=current, column=6, value=f"=SUM({','.join(subtotal_cells)})")
    else:
        boq_sheet.cell(row=current, column=6, value=0)
    boq_sheet.cell(row=current, column=6).number_format = MONEY_FORMAT
    boq_sheet.cell(row=current, column=6).font = Font(bold=True, size=12)
    for col in range(1, len(headers) + 1):
        boq_sheet.cell(row=current, column=col).fill = SECTION_FILL
        boq_sheet.cell(row=current, column=col).border = BORDER

    # ---- History tab ---------------------------------------------------
    history_headers = [
        "Entry ID",
        "Recorded",
        "Action",
        "Group ID",
        "Entity ID",
        "Item ID",
        "Section ID",
        "Undone",
        "Undone at",
    ]
    for col, header in enumerate(history_headers, start=1):
        history_sheet.cell(row=1, column=col, value=header)
    _style_header(history_sheet[1], len(history_headers))
    history_sheet.freeze_panes = "A2"
    history_row = 2
    for entry in project.history.order_by("id"):
        history_sheet.cell(row=history_row, column=1, value=entry.id)
        _literal_cell(history_sheet, row=history_row, column=2, value=timezone.localtime(entry.created_at).strftime("%d %b %Y %H:%M:%S"))
        _literal_cell(history_sheet, row=history_row, column=3, value=entry.action)
        _literal_cell(history_sheet, row=history_row, column=4, value=str(entry.group_id) if entry.group_id else "")
        _literal_cell(history_sheet, row=history_row, column=5, value=str(entry.entity_id) if entry.entity_id else "")
        _literal_cell(history_sheet, row=history_row, column=6, value=str(entry.item_id) if entry.item_id else "")
        _literal_cell(history_sheet, row=history_row, column=7, value=_snapshot_id(entry.section_after, entry.section_before))
        _literal_cell(history_sheet, row=history_row, column=8, value="Yes" if entry.undone else "No")
        _literal_cell(history_sheet, row=history_row, column=9, value=(
                    timezone.localtime(entry.undone_at).strftime("%d %b %Y %H:%M:%S")
                    if entry.undone_at
                    else ""
                ))
        history_row += 1

    widths = [12, 44, 9, 12, 14, 16, 9, 12, 10, 28, 32, 28, 14, 40, 10, 40, 34, 28, 38]
    for col, width in enumerate(widths, start=1):
        boq_sheet.column_dimensions[get_column_letter(col)].width = width
    boq_sheet.freeze_panes = f"A{header_row + 1}"
    for col, width in enumerate(
        [12, 40, 38, 14, 10, 12, 28, 16, 10, 7, 14, 14, 10, 12, 16, 30, 48, 28, 22, 14, 36, 40,
         14, 18, 12, 12, 12, 12, 38, 38, 38, 16, 12],
        start=1,
    ):
        refs_sheet.column_dimensions[get_column_letter(col)].width = width
    for col, width in enumerate([14, 18, 12, 12, 40, 18], start=1):
        adj_sheet.column_dimensions[get_column_letter(col)].width = width
    for col, width in enumerate([12, 40, 38, 32, 38, 16, 11, 11, 10, 11, 16, 28], start=1):
        breakdown_sheet.column_dimensions[get_column_letter(col)].width = width
    for col, width in enumerate([10, 20, 24, 38, 38, 38, 38, 9, 20], start=1):
        history_sheet.column_dimensions[get_column_letter(col)].width = width

    _issued(issued_sheet, project)

    wb.calculation.fullCalcOnLoad = True
    wb.properties.creator = "Grandee"
    wb.properties.title = ILLEGAL_CHARACTERS_RE.sub(
        "", f"Bill of quantities — {project.name}"
    )

    stream = io.BytesIO()
    wb.save(stream)
    safe_name = "".join(
        char if char.isalnum() or char in ("-", "_") else "-" for char in project.name
    ).strip("-") or "project"
    filename = f"grandee-boq-{safe_name}-{datetime.now().strftime('%Y%m%d-%H%M')}.xlsx"
    return stream.getvalue(), filename


def _issued(sheet, project: Project) -> None:
    """Frozen references from every issue, newest first. Never recomputed."""
    headers = [
        "Issue",
        "Issued",
        "Bill item",
        "Description",
        "Entity ID",
        "Reference",
        "Type",
        "Drawing",
        "Drawing reference",
        "Drawing revision",
        "Floor",
        "Grid reference",
        "Full reference",
        "Reference source",
        "Status when issued",
        "Grid version",
    ]
    for col, header in enumerate(headers, start=1):
        sheet.cell(row=1, column=col, value=header)
    _style_header(sheet[1], len(headers))
    sheet.freeze_panes = "A2"
    row = 2
    for issue in project.reference_issues.prefetch_related("rows").order_by("-number"):
        issued = timezone.localtime(issue.created_at).strftime("%d %b %Y %H:%M")
        for ref in issue.rows.all():
            values = [
                f"{issue.number} — {issue.title}",
                issued,
                ref.item_code,
                ref.item_description,
                str(ref.entity_id),
                ref.entity_label,
                ref.type_code,
                ref.drawing_title,
                ref.sheet_number,
                ref.revision,
                ref.floor,
                ref.grid_reference,
                ref.full_reference,
                ref.reference_source,
                ref.status,
            ]
            for col, value in enumerate(values, start=1):
                _literal_cell(sheet, row=row, column=col, value=value)
            sheet.cell(row=row, column=16, value=ref.grid_version)
            row += 1
    for col, width in enumerate([20, 16, 10, 36, 38, 12, 8, 24, 14, 10, 16, 30, 48, 22, 14, 10], start=1):
        sheet.column_dimensions[get_column_letter(col)].width = width


def workbook_totals(project: Project) -> dict:
    """Server-side arithmetic used to verify workbook formulas independently."""
    return project_boq(project)
