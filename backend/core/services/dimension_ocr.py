"""Day 5: selective OCR for dimension text in image-only regions.

Native PDF text is always preferred. OCR runs only on a requested crop of an
image-heavy region, never on a full page by default. Engines are optional and
detected at runtime (CPU only):

* ``rapidocr`` (RapidOCR on ONNX Runtime) — used when importable. It is *not*
  a pinned dependency: ``rapidocr-onnxruntime`` requires ``opencv-python``,
  which conflicts with the project's ``opencv-python-headless`` wheel (both
  install a ``cv2`` package). See docs/day-5-progress.md §3 for the
  evaluation.
* ``tesseract`` — the existing local hook in :mod:`grids.detection.ocr`.
* ``none`` — regions are reported as needing manual entry; nothing is guessed.

OCR output is only ever a *proposal* (``extraction_method="ocr"``); it is
never used as a calibration reference until a reviewer confirms it.
"""
from __future__ import annotations

import importlib.util
from functools import lru_cache

from core.services import dimension_text


@lru_cache(maxsize=1)
def _rapidocr_module() -> str | None:
    for name in ("rapidocr_onnxruntime", "rapidocr"):
        if importlib.util.find_spec(name) is not None:
            return name
    return None


def engine_status() -> dict:
    try:
        from grids.detection import ocr as tess

        tesseract = tess.available()
    except Exception:
        tesseract = False
    rapid = _rapidocr_module()
    preferred = "rapidocr" if rapid else ("tesseract" if tesseract else "none")
    return {
        "preferred": preferred,
        "rapidocr": bool(rapid),
        "rapidocr_module": rapid,
        "tesseract": bool(tesseract),
        "onnxruntime": importlib.util.find_spec("onnxruntime") is not None,
        "paddleocr": importlib.util.find_spec("paddleocr") is not None,
        "policy": "selective_crops_only",
    }


@lru_cache(maxsize=1)
def _rapid_engine():
    name = _rapidocr_module()
    if name is None:
        return None
    module = __import__(name)
    return module.RapidOCR()


def ocr_image(image, *, engine: str | None = None) -> list[dict]:
    """Read text lines from a BGR/grey numpy image crop."""
    status = engine_status()
    chosen = engine or status["preferred"]
    if chosen == "rapidocr" and status["rapidocr"]:
        reader = _rapid_engine()
        result, _elapsed = reader(image)
        rows = []
        for box, text, score in result or []:
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            rows.append({"text": str(text), "confidence": float(score), "box_px": [min(xs), min(ys), max(xs), max(ys)], "engine": "rapidocr"})
        return rows
    if chosen == "tesseract" and status["tesseract"]:
        from grids.detection import ocr as tess

        reading = tess._run(image if image.ndim == 2 else image.mean(axis=2).astype("uint8"), 7, whitelist="0123456789.,xXmM ")
        if reading is None:
            return []
        h, w = image.shape[:2]
        return [{"text": reading.text, "confidence": reading.confidence, "box_px": [0, 0, w, h], "engine": "tesseract"}]
    return []


def ocr_region(pdf_bytes: bytes, page_number: int, bbox_norm: list[float], *, dpi: float = 300.0, engine: str | None = None) -> dict:
    """OCR one normalised region and read each line as dimension text."""
    status = engine_status()
    if (engine or status["preferred"]) == "none":
        return {"engine": "none", "available": False, "lines": [], "message": "No local OCR engine is installed; enter the value manually."}
    from benchmarks.rendering import crop_region_from_pdf

    crop = crop_region_from_pdf(pdf_bytes, page_number, bbox_norm, dpi=dpi, margin=0.0)
    lines = []
    height, width = crop.shape[:2]
    x0, y0, x1, y1 = bbox_norm
    for row in ocr_image(crop, engine=engine):
        parsed = dimension_text.parse_dimension_text(row["text"])
        bx0, by0, bx1, by1 = row["box_px"]
        # Pixel box (top-left origin) back to normalised page coordinates.
        box_norm = [
            round(x0 + (bx0 / width) * (x1 - x0), 6),
            round(y1 - (by1 / height) * (y1 - y0), 6),
            round(x0 + (bx1 / width) * (x1 - x0), 6),
            round(y1 - (by0 / height) * (y1 - y0), 6),
        ]
        lines.append({**row, "box_norm": box_norm, "parse": parsed.as_dict()})
    return {"engine": engine or status["preferred"], "available": True, "lines": lines}
