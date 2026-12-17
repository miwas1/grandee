"""Process-wide engine caches and sheet access for Find Similar.

Rendered pages and extracted vector primitives are cached in memory and on
disk under ``MEDIA_ROOT/similarity-cache`` (private media, never static
files). Nothing leaves the machine.
"""
from __future__ import annotations

import threading
from pathlib import Path

from django.conf import settings

from core.models import Sheet

from .engine.raster import PageCache, PageImage
from .engine.vector import VectorCache, VectorPage, load_vector_page


class SimilarityError(Exception):
    """A user-facing Find Similar error (reported as HTTP 400/404/409)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


_LOCK = threading.Lock()
_PAGES: PageCache | None = None
_VECTORS: VectorCache | None = None
_VECTOR_PRESENCE: dict[tuple[str, int], bool] = {}


def cache_dir() -> Path:
    configured = getattr(settings, "GRANDEE_SIMILARITY_CACHE_DIR", None)
    return Path(configured) if configured else Path(settings.MEDIA_ROOT) / "similarity-cache"


def pages() -> PageCache:
    global _PAGES
    with _LOCK:
        if _PAGES is None:
            disk = cache_dir() / "pages" if getattr(settings, "GRANDEE_SIMILARITY_DISK_CACHE", True) else None
            _PAGES = PageCache(disk_dir=disk)
        return _PAGES


def vectors() -> VectorCache:
    global _VECTORS
    with _LOCK:
        if _VECTORS is None:
            disk = cache_dir() / "vectors" if getattr(settings, "GRANDEE_SIMILARITY_DISK_CACHE", True) else None
            _VECTORS = VectorCache(disk_dir=disk)
        return _VECTORS


def reset_caches() -> None:
    """Drop in-memory caches (tests and management commands)."""
    global _PAGES, _VECTORS
    with _LOCK:
        _PAGES = None
        _VECTORS = None
        _VECTOR_PRESENCE.clear()


def pdf_path(sheet: Sheet) -> Path:
    drawing = sheet.drawing
    try:
        path = Path(drawing.file.path)
    except (ValueError, NotImplementedError) as exc:
        raise SimilarityError("The drawing file for this sheet is unavailable.", 409) from exc
    if not path.exists():
        raise SimilarityError(
            f"The stored PDF for {drawing.original_filename} is missing; re-upload the drawing.", 409
        )
    return path


def _doc_key(sheet: Sheet) -> str:
    return sheet.drawing.sha256 or str(sheet.drawing_id)


def page_image(sheet: Sheet, dpi: float) -> PageImage:
    path = pdf_path(sheet)
    size = (sheet.width_pt, sheet.height_pt) if sheet.width_pt > 0 and sheet.height_pt > 0 else None
    try:
        return pages().get(_doc_key(sheet), sheet.page_number, dpi, lambda: str(path), size)
    except SimilarityError:
        raise
    except Exception as exc:  # pdfium raises its own error types
        raise SimilarityError(f"The page could not be rendered: {exc}", 409) from exc


def has_vector_content(sheet: Sheet) -> bool:
    """Quick pdfium check for path objects, so scanned pages skip pdfminer."""
    key = (_doc_key(sheet), sheet.page_number)
    if key in _VECTOR_PRESENCE:
        return _VECTOR_PRESENCE[key]
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    from grids.detection.pdfium_guard import PDFIUM_LOCK

    present = False
    try:
        with PDFIUM_LOCK:
            document = pdfium.PdfDocument(str(pdf_path(sheet)))
            try:
                page = document[sheet.page_number - 1]
                count = 0
                for obj in page.get_objects(max_depth=3):
                    if obj.type == pdfium_c.FPDF_PAGEOBJ_PATH:
                        count += 1
                        if count >= 40:
                            present = True
                            break
            finally:
                document.close()
    except Exception:
        present = False
    _VECTOR_PRESENCE[key] = present
    return present


def vector_page(sheet: Sheet) -> VectorPage | None:
    if not has_vector_content(sheet):
        return None
    path = pdf_path(sheet)
    key = f"{_doc_key(sheet)}|{sheet.page_number}"

    def load() -> VectorPage:
        return load_vector_page(path.read_bytes(), sheet.page_number, sheet.width_pt, sheet.height_pt)

    try:
        page = vectors().get(key, load)
    except Exception:
        return None
    return page if page.is_vector else None
