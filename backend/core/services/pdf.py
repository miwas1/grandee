"""PDF ingestion: validation, byte preservation, page enumeration."""
from __future__ import annotations

import hashlib
import io
import logging
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from core.models import Drawing, Project, Sheet

logger = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF-"


@dataclass(frozen=True)
class PageInfo:
    number: int
    width_pt: float
    height_pt: float


@dataclass(frozen=True)
class ParsedPdf:
    data: bytes
    sha256: str
    pages: list[PageInfo]


def _reject(message: str) -> None:
    raise ValidationError(message)


def parse_pdf_upload(uploaded_file) -> ParsedPdf:
    """Validate an uploaded file and return its bytes plus page geometry.

    The original bytes are read once and kept intact so the stored file is
    exactly what the surveyor supplied.
    """
    name = (getattr(uploaded_file, "name", "") or "").strip()
    if not name.lower().endswith(".pdf"):
        _reject("Only PDF files can be uploaded.")

    max_bytes = settings.MAX_PDF_BYTES
    if getattr(uploaded_file, "size", 0) and uploaded_file.size > max_bytes:
        _reject(f"The PDF is larger than the {max_bytes // (1024 * 1024)} MB limit.")

    uploaded_file.seek(0)
    data = uploaded_file.read(max_bytes + 1)
    uploaded_file.seek(0)
    if len(data) > max_bytes:
        _reject(f"The PDF is larger than the {max_bytes // (1024 * 1024)} MB limit.")
    if not data:
        _reject("The uploaded file is empty.")
    if not data.lstrip()[:5] == PDF_MAGIC:
        _reject("The file is not a valid PDF (missing %PDF header).")

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
    except (PdfReadError, ValueError, KeyError, TypeError) as exc:
        logger.info("Rejected unreadable PDF %s: %s", name, exc)
        _reject("The PDF could not be read. It may be corrupt or incomplete.")

    if reader.is_encrypted:
        _reject("Password-protected PDFs are not supported. Remove the password and retry.")

    try:
        page_count = len(reader.pages)
    except (PdfReadError, ValueError, KeyError) as exc:
        logger.info("Rejected PDF with unreadable pages %s: %s", name, exc)
        _reject("The PDF page tree is unreadable.")

    if page_count == 0:
        _reject("The PDF contains no pages.")

    pages: list[PageInfo] = []
    for index, page in enumerate(reader.pages, start=1):
        try:
            # PDF.js displays the CropBox (which defaults to the MediaBox).
            box = page.cropbox
            width = float(box.width)
            height = float(box.height)
        except (PdfReadError, ValueError, KeyError, TypeError) as exc:
            logger.info("Rejected PDF with bad page %s in %s: %s", index, name, exc)
            _reject(f"Page {index} has no readable page size.")
        if width <= 0 or height <= 0:
            _reject(f"Page {index} has an invalid page size.")
        pages.append(PageInfo(number=index, width_pt=round(width, 3), height_pt=round(height, 3)))

    return ParsedPdf(
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
        pages=pages,
    )


@transaction.atomic
def create_drawing(project: Project, uploaded_file, title: str = "") -> Drawing:
    """Store a validated PDF and enumerate its sheets.

    Any failure rolls the database transaction back and removes the stored
    file, so a rejected upload cannot damage existing project work.
    """
    parsed = parse_pdf_upload(uploaded_file)
    drawing = Drawing(
        project=project,
        title=title.strip() or (uploaded_file.name or "Drawing").rsplit("/", 1)[-1],
        original_filename=(uploaded_file.name or "drawing.pdf").rsplit("/", 1)[-1],
        sha256=parsed.sha256,
        size_bytes=len(parsed.data),
        page_count=len(parsed.pages),
    )
    stored_name = ""
    try:
        drawing.file.save(drawing.original_filename, io.BytesIO(parsed.data), save=False)
        stored_name = drawing.file.name
        drawing.save()
        Sheet.objects.bulk_create(
            [
                Sheet(
                    drawing=drawing,
                    page_number=page.number,
                    width_pt=page.width_pt,
                    height_pt=page.height_pt,
                )
                for page in parsed.pages
            ]
        )
    except Exception:
        if stored_name:
            drawing.file.storage.delete(stored_name)
        raise
    return drawing


def sheet_geometry_ok(sheet: Sheet) -> bool:
    return sheet.width_pt > 0 and sheet.height_pt > 0
