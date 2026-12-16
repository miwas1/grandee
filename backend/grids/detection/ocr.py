"""Optional OCR for raster grid labels.

Grandee does not bundle an OCR engine. If a local Tesseract binary is
available (``GRANDEE_TESSERACT_CMD`` or ``tesseract`` on PATH) it is used to
read the inside of detected grid bubbles on scanned sheets. Without it the
detector still finds bubbles and lines, but raster labels are reported as
*unread* and the axis is left for the surveyor to label — nothing is guessed.

No network access and no hosted model is ever used here.
"""
from __future__ import annotations

import csv
import io
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

logger = logging.getLogger(__name__)

WHITELIST = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'.-"


@dataclass
class OcrResult:
    text: str
    confidence: float  # 0..1 as reported by the engine (not calibrated)
    rotation: float = 0.0


@lru_cache(maxsize=1)
def tesseract_command() -> str | None:
    configured = os.environ.get("GRANDEE_TESSERACT_CMD", "").strip()
    if configured:
        return configured if (os.path.isfile(configured) or shutil.which(configured)) else None
    return shutil.which("tesseract")


def available() -> bool:
    return tesseract_command() is not None


def _glyph_mask(crop: np.ndarray, shape: str, inner: float) -> np.ndarray | None:
    """Binary mask of the label characters inside a bubble, or None if empty.

    The ring, line stubs entering the bubble and dust are removed.
    """
    import cv2

    h, w = crop.shape[:2]
    _, ink = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    mask = np.zeros_like(ink)
    if shape == "circle":
        cv2.circle(mask, (w // 2, h // 2), max(1, int(min(w, h) / 2 * inner)), 255, -1)
    else:
        mx, my = int(w * (1 - inner * 1.08) / 2), int(h * (1 - inner * 1.08) / 2)
        mask[my : h - my, mx : w - mx] = 255
    ink = cv2.bitwise_and(ink, mask)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    keep = np.zeros_like(ink)
    min_area = max(3, int(0.003 * h * w))
    for index in range(1, count):
        x, y, cw, ch, area = stats[index]
        if area < min_area:
            continue
        # Long thin bars across the bubble are line stubs or marker bars.
        if (cw > 0.8 * w * inner and ch < 0.12 * h) or (ch > 0.8 * h * inner and cw < 0.12 * w and area < 0.05 * h * w):
            continue
        keep[labels == index] = 255
    return keep if cv2.findNonZero(keep) is not None else None


def prepare(
    crop: np.ndarray, shape: str = "circle", inner: float = 0.74, height: int = 64, binarise: bool = False
) -> np.ndarray | None:
    """Image of the label characters for OCR; None when the bubble is empty.

    The *grey* crop is enlarged before any thresholding. Thresholding a small
    scan first and enlarging the result fattens every stroke, which turns B
    into 8, G into 0 and 5 into S.
    """
    import cv2

    if crop.size == 0:
        return None
    keep = _glyph_mask(crop, shape, inner)
    if keep is None:
        return None
    h, w = crop.shape[:2]
    x, y, cw, ch = cv2.boundingRect(cv2.findNonZero(keep))
    pad = max(1, ch // 6)
    x0, y0, x1, y1 = max(0, x - pad), max(0, y - pad), min(w, x + cw + pad), min(h, y + ch + pad)
    region = crop[y0:y1, x0:x1].astype(np.float32)
    near_glyphs = cv2.dilate(keep, np.ones((3, 3), np.uint8))[y0:y1, x0:x1]
    region[near_glyphs == 0] = 255  # ring arcs and stubs never come back
    scale = float(height) / max(ch, 1)
    big = cv2.resize(region, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    big = np.clip(big, 0, 255).astype(np.uint8)
    if binarise:
        _, big = cv2.threshold(big, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return cv2.copyMakeBorder(big, 20, 20, 24, 24, cv2.BORDER_CONSTANT, value=255)


def clean_text(text: str) -> str:
    """Drop punctuation the engine reads from line stubs at the label's edge."""
    return text.strip().strip("-.,:;_").lstrip("'")


def _run(image: np.ndarray, psm: int, whitelist: str = WHITELIST) -> OcrResult | None:
    import cv2

    command = tesseract_command()
    if command is None:
        return None
    with tempfile.TemporaryDirectory(prefix="grandee-ocr-") as folder:
        path = os.path.join(folder, "label.png")
        cv2.imwrite(path, image)
        try:
            completed = subprocess.run(
                [
                    command,
                    path,
                    "stdout",
                    "--psm",
                    str(psm),
                    "-c",
                    f"tessedit_char_whitelist={whitelist}",
                    "tsv",
                ],
                capture_output=True,
                timeout=30,
                check=False,
                env={**os.environ, "OMP_THREAD_LIMIT": "1"},  # one thread per call: reads run in parallel
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("OCR failed to run: %s", exc)
            return None
    if completed.returncode != 0:
        logger.info("OCR returned %s: %s", completed.returncode, completed.stderr[:200])
        return None
    reader = csv.DictReader(io.StringIO(completed.stdout.decode("utf-8", "replace")), delimiter="\t")
    words, confs = [], []
    for row in reader:
        text = (row.get("text") or "").strip()
        try:
            conf = float(row.get("conf") or -1)
        except ValueError:
            conf = -1
        if text and conf >= 0:
            words.append(text)
            confs.append(conf)
    text = clean_text("".join(words))
    if not text:
        return None
    return OcrResult(text=text, confidence=min(confs) / 100.0)


LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ'"
DIGITS = "0123456789'"


# Preparations tried in turn; later ones only when earlier reads are unsure.
PASSES = ((64, False), (48, True))


def read_label(
    crop: np.ndarray, rotations: list[float], shape: str = "circle", whitelist: str = WHITELIST
) -> OcrResult | None:
    """Read a short label from a grey bubble crop.

    Tries each rotation and up to three preparations, stopping at the first
    confident reading. When readings disagree, the text read most often wins
    and its confidence is lowered, so a split decision goes to review.
    ``whitelist`` narrows the character set, e.g. digits only when every
    other label on the same family of axes is a number.
    """
    import cv2

    if not available() or crop.size == 0:
        return None
    readings: list[OcrResult] = []
    seen = set()
    for rotation in rotations:
        key = round(rotation % 360.0, 1)
        if key in seen:
            continue
        seen.add(key)
        h, w = crop.shape[:2]
        if abs(key) > 0.1:
            matrix = cv2.getRotationMatrix2D((w / 2, h / 2), key, 1.0)
            rotated = cv2.warpAffine(crop, matrix, (w, h), flags=cv2.INTER_CUBIC, borderValue=255)
        else:
            rotated = crop
        for height, binarise in PASSES:
            image = prepare(rotated, shape, height=height, binarise=binarise)
            if image is None:
                return None  # an empty bubble: nothing to read, nothing to guess
            ratio = image.shape[1] / max(image.shape[0], 1)
            best = None
            for psm in (10, 8) if ratio < 1.25 else (8, 7):
                result = _run(image, psm, whitelist)
                if result and (best is None or result.confidence > best.confidence):
                    best = result
                if result and result.confidence >= 0.85:
                    break
            if best:
                best.rotation = key
                readings.append(best)
                if best.confidence >= 0.85:
                    return best
    return _vote(readings)


def _vote(readings: list[OcrResult]) -> OcrResult | None:
    if not readings:
        return None
    groups: dict[str, list[OcrResult]] = {}
    for reading in readings:
        groups.setdefault(reading.text.upper(), []).append(reading)
    _, group = max(groups.items(), key=lambda kv: (len(kv[1]), max(r.confidence for r in kv[1])))
    best = max(group, key=lambda r: r.confidence)
    if len(groups) > 1 and len(group) == 1:
        best.confidence *= 0.7  # the preparations disagreed
    return best
