"""Local rendering helpers for visual inspection (no network, no external AI).

All derivatives stay inside the caller's private output directory. Page crops
use normalised unrotated-page coordinates, the same space as markers,
annotation boxes and grid axes.
"""
from __future__ import annotations

import math
from pathlib import Path

import cv2
import numpy as np


def _pdfium_document(pdf: str | Path | bytes):
    import pypdfium2 as pdfium

    return pdfium.PdfDocument(pdf)


def render_page_bgr(
    pdf: str | Path | bytes,
    page_number: int,
    dpi: float = 120.0,
    *,
    upright: bool = False,
) -> np.ndarray:
    """Render one page to a BGR numpy image.

    ``upright=True`` applies the PDF's intrinsic /Rotate for human reading;
    ``upright=False`` renders the unrotated page that stored coordinates use.
    Every pdfium call is serialised through the process-wide lock.
    """
    from grids.detection.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:
        document = _pdfium_document(pdf)
        mode = ""
        try:
            page = document[page_number - 1]
            if upright:
                page.set_rotation(page.get_rotation())
            else:
                page.set_rotation(0)
            bitmap = page.render(scale=float(dpi) / 72.0, grayscale=False, rotation=0)
            mode = str(getattr(bitmap, "mode", "") or "").upper()
            array = np.array(bitmap.to_numpy())
            try:
                bitmap.close()
            except Exception:
                pass
        finally:
            document.close()
    if array.ndim == 2:
        array = np.stack([array, array, array], axis=-1)
    if array.shape[-1] == 4:
        array = array[..., :3]
    # pypdfium2 returns BGRA/BGR bitmaps on this build; only convert when the
    # bitmap actually reports RGB/RGBA so red and blue never swap.
    if mode.startswith("RGB"):
        array = cv2.cvtColor(array, cv2.COLOR_RGB2BGR)
    return np.ascontiguousarray(array)


def render_page_grey(
    pdf: str | Path | bytes,
    page_number: int,
    dpi: float = 120.0,
    *,
    upright: bool = False,
) -> np.ndarray:
    image = render_page_bgr(pdf, page_number, dpi, upright=upright)
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def fit_image(image: np.ndarray, max_width: int = 1400) -> np.ndarray:
    height, width = image.shape[:2]
    if width <= max_width:
        return image
    scale = max_width / float(width)
    return cv2.resize(image, (max_width, max(1, int(height * scale))), interpolation=cv2.INTER_AREA)


def label_strip(text: str, width: int, height: int = 22) -> np.ndarray:
    strip = np.full((height, width, 3), 255, np.uint8)
    cv2.putText(
        strip,
        text[: max(8, width // 8)],
        (4, height - 6),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.42,
        (20, 20, 20),
        1,
        cv2.LINE_AA,
    )
    return strip


def save_png(path: str | Path, image: np.ndarray) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(target), image):
        raise OSError(f"Could not write image {target}")
    return target


def make_contact_sheet(
    tiles: list[tuple[np.ndarray, str]],
    *,
    columns: int = 4,
    cell_width: int = 240,
    cell_height: int = 310,
    out_path: str | Path | None = None,
) -> np.ndarray:
    """Tile labelled thumbnails into a contact sheet."""
    cells = []
    for image, label in tiles:
        h, w = image.shape[:2]
        scale = min(cell_width / max(w, 1), cell_height / max(h, 1))
        resized = cv2.resize(
            image,
            (max(1, int(w * scale)), max(1, int(h * scale))),
            interpolation=cv2.INTER_AREA,
        )
        canvas = np.full((cell_height, cell_width, 3), 238, np.uint8)
        y = (cell_height - resized.shape[0]) // 2
        x = (cell_width - resized.shape[1]) // 2
        canvas[y : y + resized.shape[0], x : x + resized.shape[1]] = resized
        cells.append(np.vstack([label_strip(label, cell_width, 20), canvas]))
    if not cells:
        sheet = np.full((40, cell_width, 3), 255, np.uint8)
    else:
        while len(cells) % columns:
            cells.append(np.full_like(cells[0], 255))
        rows = [
            np.hstack(cells[index : index + columns])
            for index in range(0, len(cells), columns)
        ]
        sheet = np.vstack(rows)
    if out_path is not None:
        save_png(out_path, sheet)
    return sheet


def crop_normalised(
    page_image: np.ndarray,
    bbox: list[float],
    *,
    margin: float = 0.01,
) -> np.ndarray:
    """Crop a BGR *unrotated* page image using normalised [x0,y0,x1,y1].

    Normalised y follows PDF user space (origin bottom-left), so it is
    flipped for the image's top-left pixel coordinates.
    """
    height, width = page_image.shape[:2]
    x0, y0, x1, y1 = bbox
    x0 = max(0.0, min(1.0, x0 - margin))
    y0 = max(0.0, min(1.0, y0 - margin))
    x1 = max(0.0, min(1.0, x1 + margin))
    y1 = max(0.0, min(1.0, y1 + margin))
    col0 = int(round(x0 * width))
    col1 = int(round(x1 * width))
    row0 = int(round((1.0 - y1) * height))
    row1 = int(round((1.0 - y0) * height))
    col0, col1 = max(0, col0), min(width, max(col0 + 1, col1))
    row0, row1 = max(0, row0), min(height, max(row0 + 1, row1))
    return page_image[row0:row1, col0:col1].copy()


def crop_region_from_pdf(
    pdf: str | Path | bytes,
    page_number: int,
    bbox: list[float],
    *,
    dpi: float = 200.0,
    margin: float = 0.01,
    max_width: int = 2000,
) -> np.ndarray:
    """Render an unrotated page and crop a normalised region."""
    image = render_page_bgr(pdf, page_number, dpi, upright=False)
    crop = crop_normalised(image, bbox, margin=margin)
    if crop.shape[1] > max_width:
        scale = max_width / float(crop.shape[1])
        crop = cv2.resize(
            crop,
            (max_width, max(1, int(crop.shape[0] * scale))),
            interpolation=cv2.INTER_AREA,
        )
    return crop


def render_preview(
    pdf: str | Path | bytes,
    page_number: int,
    out_path: str | Path,
    *,
    dpi: float = 110.0,
    upright: bool = True,
    max_width: int = 1400,
) -> Path:
    image = render_page_bgr(pdf, page_number, dpi, upright=upright)
    return save_png(out_path, fit_image(image, max_width=max_width))


def contact_sheet_for_pdf(
    pdf: str | Path,
    out_path: str | Path,
    *,
    page_numbers: list[int] | None = None,
    dpi: float = 45.0,
    columns: int = 5,
    cell_width: int = 220,
    cell_height: int = 285,
    upright: bool = True,
) -> Path:
    """Render every (or selected) page as a thumbnail contact sheet."""
    import pypdfium2 as pdfium

    from grids.detection.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:
        document = pdfium.PdfDocument(pdf)
        try:
            count = len(document)
            numbers = page_numbers or list(range(1, count + 1))
        finally:
            document.close()
    tiles = []
    for number in numbers:
        try:
            image = render_page_bgr(pdf, number, dpi, upright=upright)
        except Exception as exc:  # keep the sheet usable if one page fails
            image = np.full((cell_height, cell_width, 3), 250, np.uint8)
            label = f"p{number} render failed: {type(exc).__name__}"
        else:
            label = f"p{number}"
        tiles.append((image, label))
    sheet = make_contact_sheet(
        tiles,
        columns=columns,
        cell_width=cell_width,
        cell_height=cell_height,
        out_path=out_path,
    )
    return Path(out_path)
