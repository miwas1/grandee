"""Editable Excel workbook export with live formulas and evidence references."""
from __future__ import annotations

import io
from datetime import datetime
from decimal import Decimal

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from core.models import Project
from core.services.boq import project_boq

HEADER_FILL = PatternFill("solid", fgColor="1F2937")
SECTION_FILL = PatternFill("solid", fgColor="E5E7EB")
TOTAL_FILL = PatternFill("solid", fgColor="F3F4F6")
THIN = Side(style="thin", color="D1D5DB")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
MONEY_FORMAT = "#,##0.00"
QTY_FORMAT = "#,##0.###"


def _natural(label: str) -> tuple:
    """Sort D01-2 before D01-10."""
    head, _, tail = (label or "").rpartition("-")
    return (head, int(tail)) if tail.isdigit() else (label or "", 0)


def _literal(cell) -> None:
    """Force user-supplied text to stay literal, never a formula."""
    if cell.value is None:
        cell.value = ""
    cell.data_type = "s"


def _style_header(row, width: int) -> None:
    for col in range(1, width + 1):
        cell = row[col - 1]
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = BORDER


def build_workbook(project: Project) -> tuple[bytes, str]:
    """Return (xlsx bytes, suggested filename)."""
    wb = Workbook()
    boq_sheet = wb.active
    boq_sheet.title = "BOQ"
    refs_sheet = wb.create_sheet("References")
    adj_sheet = wb.create_sheet("Adjustments")

    sections = list(
        project.sections.prefetch_related(
            "items__adjustments", "items__entities__sheet__drawing", "items__entities__entity_type"
        ).order_by("sort_order", "created_at")
    )

    # ---- BOQ tab -------------------------------------------------------
    boq_sheet["A1"] = "BILL OF QUANTITIES"
    boq_sheet["A1"].font = Font(bold=True, size=16)
    boq_sheet["A2"] = project.name
    _literal(boq_sheet["A2"])
    boq_sheet["A2"].font = Font(bold=True, size=12)
    meta = [
        ("Client", project.client_name or "—"),
        ("Location", project.location or "—"),
        ("Currency", project.currency),
        ("Generated", timezone.localtime().strftime("%d %b %Y %H:%M")),
        ("Status", "Draft — quantities traceable to drawing evidence"),
    ]
    row = 3
    for label, value in meta:
        boq_sheet.cell(row=row, column=1, value=label).font = Font(bold=True, size=9)
        _literal(boq_sheet.cell(row=row, column=2, value=value))
        row += 1

    header_row = row + 1
    headers = [
        "Item No",
        "Description",
        "Unit",
        "Quantity",
        "Rate (NGN)",
        "Amount (NGN)",
        "Linked",
        "Adjustment",
        "Override",
        "Override reason",
        "Sheet counts",
        "Evidence",
        "Verification",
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
        "Sheet",
        "Revision",
        "Page",
        "X (0-1 from left)",
        "Y (0-1 from bottom, PDF)",
        "Source",
        "Verification",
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

    current = header_row + 1
    subtotal_cells: list[str] = []
    for section in sections:
        _literal(boq_sheet.cell(row=current, column=1, value=section.code))
        _literal(boq_sheet.cell(row=current, column=2, value=section.title))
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
            _literal(boq_sheet.cell(row=current, column=1, value=item.code))
            _literal(boq_sheet.cell(row=current, column=2, value=item.description))
            _literal(boq_sheet.cell(row=current, column=3, value=item.unit))
            # Quantity derives from unique links + adjustment, unless overridden.
            boq_sheet.cell(
                row=current, column=4, value=f'=IF(I{current}="",G{current}+H{current},I{current})'
            )
            if item.rate is None:
                boq_sheet.cell(row=current, column=5, value=None)
            else:
                boq_sheet.cell(row=current, column=5, value=float(item.rate))
                boq_sheet.cell(row=current, column=5).number_format = MONEY_FORMAT
            boq_sheet.cell(
                row=current,
                column=6,
                value=f'=IF(OR(D{current}="",E{current}=""),"",ROUND(D{current}*E{current},2))',
            )
            boq_sheet.cell(row=current, column=7, value=len(entities))
            boq_sheet.cell(row=current, column=8, value=float(item.quantity_adjustment))
            if item.override_quantity is not None:
                boq_sheet.cell(row=current, column=9, value=float(item.override_quantity))
            _literal(boq_sheet.cell(row=current, column=10, value=item.override_reason))
            sheet_counts: dict[str, int] = {}
            for entity in entities:
                key = entity.sheet.full_label
                sheet_counts[key] = sheet_counts.get(key, 0) + 1
            _literal(
                boq_sheet.cell(
                    row=current,
                    column=11,
                    value="; ".join(f"{k}: {v}" for k, v in sheet_counts.items()),
                )
            )
            ref_start = ref_row
            for entity in entities:
                _literal(refs_sheet.cell(row=ref_row, column=1, value=item.code))
                _literal(refs_sheet.cell(row=ref_row, column=2, value=item.description))
                _literal(refs_sheet.cell(row=ref_row, column=3, value=str(entity.id)))
                _literal(refs_sheet.cell(row=ref_row, column=4, value=entity.label))
                _literal(refs_sheet.cell(row=ref_row, column=5, value=entity.entity_type.code))
                _literal(refs_sheet.cell(row=ref_row, column=6, value=entity.entity_type.category))
                _literal(
                    refs_sheet.cell(
                        row=ref_row,
                        column=7,
                        value=entity.sheet.drawing.title or entity.sheet.drawing.original_filename,
                    )
                )
                _literal(refs_sheet.cell(row=ref_row, column=8, value=entity.sheet.sheet_number))
                _literal(refs_sheet.cell(row=ref_row, column=9, value=entity.sheet.revision))
                refs_sheet.cell(row=ref_row, column=10, value=entity.sheet.page_number)
                refs_sheet.cell(row=ref_row, column=11, value=entity.x)
                refs_sheet.cell(row=ref_row, column=12, value=entity.y)
                _literal(refs_sheet.cell(row=ref_row, column=13, value=entity.source))
                _literal(refs_sheet.cell(row=ref_row, column=14, value=entity.verification))
                ref_row += 1
            if entities:
                evidence = f"References!A{ref_start}:N{ref_row - 1}"
                cell = boq_sheet.cell(row=current, column=12, value=evidence)
                cell.hyperlink = f"#'References'!A{ref_start}"
                cell.font = Font(color="1D4ED8", underline="single")
            else:
                _literal(boq_sheet.cell(row=current, column=12, value="No linked evidence"))
            _literal(boq_sheet.cell(row=current, column=13, value=item.verification_state))

            for col in range(1, len(headers) + 1):
                boq_sheet.cell(row=current, column=col).border = BORDER
            boq_sheet.cell(row=current, column=4).number_format = QTY_FORMAT
            boq_sheet.cell(row=current, column=6).number_format = MONEY_FORMAT
            boq_sheet.cell(row=current, column=8).number_format = QTY_FORMAT
            boq_sheet.cell(row=current, column=9).number_format = QTY_FORMAT

            for adjustment in sorted(item.adjustments.all(), key=lambda row: row.created_at):
                _literal(adj_sheet.cell(row=adj_row, column=1, value=item.code))
                _literal(adj_sheet.cell(row=adj_row, column=2, value=adjustment.kind))
                if adjustment.previous_value is not None:
                    adj_sheet.cell(row=adj_row, column=3, value=float(adjustment.previous_value))
                if adjustment.new_value is not None:
                    adj_sheet.cell(row=adj_row, column=4, value=float(adjustment.new_value))
                _literal(adj_sheet.cell(row=adj_row, column=5, value=adjustment.reason))
                adj_sheet.cell(
                    row=adj_row,
                    column=6,
                    value=timezone.localtime(adjustment.created_at).strftime("%d %b %Y %H:%M"),
                )
                adj_row += 1
            current += 1

        section_last = current - 1
        _literal(boq_sheet.cell(row=current, column=2, value=f"Subtotal — {section.title}"))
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
    if subtotal_cells:
        boq_sheet.cell(row=current, column=6, value=f"=SUM({','.join(subtotal_cells)})")
    else:
        boq_sheet.cell(row=current, column=6, value=0)
    boq_sheet.cell(row=current, column=6).number_format = MONEY_FORMAT
    boq_sheet.cell(row=current, column=6).font = Font(bold=True, size=12)
    for col in range(1, len(headers) + 1):
        boq_sheet.cell(row=current, column=col).fill = SECTION_FILL
        boq_sheet.cell(row=current, column=col).border = BORDER

    widths = [12, 44, 9, 12, 14, 16, 9, 12, 10, 28, 32, 28, 14]
    for col, width in enumerate(widths, start=1):
        boq_sheet.column_dimensions[get_column_letter(col)].width = width
    boq_sheet.freeze_panes = f"A{header_row + 1}"
    for col, width in enumerate([12, 40, 38, 14, 10, 12, 28, 16, 10, 7, 14, 14, 10, 12], start=1):
        refs_sheet.column_dimensions[get_column_letter(col)].width = width
    for col, width in enumerate([14, 18, 12, 12, 40, 18], start=1):
        adj_sheet.column_dimensions[get_column_letter(col)].width = width

    wb.calculation.fullCalcOnLoad = True
    wb.properties.creator = "Grandee"
    wb.properties.title = f"Bill of quantities — {project.name}"

    stream = io.BytesIO()
    wb.save(stream)
    safe_name = "".join(
        char if char.isalnum() or char in ("-", "_") else "-" for char in project.name
    ).strip("-") or "project"
    filename = f"grandee-boq-{safe_name}-{datetime.now().strftime('%Y%m%d-%H%M')}.xlsx"
    return stream.getvalue(), filename


def workbook_totals(project: Project) -> dict:
    """Server-side arithmetic used to verify workbook formulas independently."""
    return project_boq(project)
