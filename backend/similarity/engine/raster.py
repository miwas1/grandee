"""Page rasters and stroke maps for symbol similarity search.

Everything here works on the *unrotated* page, the same space as stored
entity coordinates. Image rows run top-down while normalised ``y`` runs
bottom-up, so conversions flip the vertical axis.

The stroke map is the representation every raster comparison uses. Solid
wall poche would otherwise dominate any correlation, so the map keeps:

* thin strokes (ink minus a morphological opening sized to ~2 pt), contrast
  normalised so a grey door arc and a black window frame count alike while
  very light furniture hatching drops out; and
* a one-pixel boundary of solid fills, so the wall gap a symbol sits in still
  contributes context without swamping the symbol itself.
"""
from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

ENGINE_VERSION = "find-similar-1.2"

# Thin-stroke contrast window: below LO is treated as background/hatching,
# above HI as a full-strength stroke.
STROKE_LO = 0.08
STROKE_HI = 0.30
SOLID_EDGE_WEIGHT = 0.8
# Correlation runs on slightly blurred strokes so 1-2 px misalignment (scale
# steps, anti-aliasing) does not decorrelate thin lines.
SOFT_SIGMA = 1.0


def soften(image: np.ndarray) -> np.ndarray:
    return cv2.GaussianBlur(image, (0, 0), SOFT_SIGMA)


def stroke_map(grey: np.ndarray, dpi: float) -> np.ndarray:
    """Contrast-normalised thin strokes plus solid-fill boundaries in [0, 1]."""
    raw = (255.0 - grey.astype(np.float32)) / 255.0
    k = max(3, int(round(dpi / 72.0 * 2.0)) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    opened = cv2.morphologyEx(raw, cv2.MORPH_OPEN, kernel)
    thin = np.clip(raw - opened, 0.0, 1.0)
    strokes = np.clip((thin - STROKE_LO) / (STROKE_HI - STROKE_LO), 0.0, 1.0)
    solid = (opened > 0.45).astype(np.uint8)
    if solid.any():
        edge = solid - cv2.erode(solid, np.ones((3, 3), np.uint8))
        strokes = np.maximum(strokes, SOLID_EDGE_WEIGHT * edge.astype(np.float32))
    return strokes


@dataclass
class PageImage:
    """One rendered page at one resolution, with lazily derived maps."""

    key: str
    dpi: float
    grey: np.ndarray
    width_pt: float
    height_pt: float
    _stroke: np.ndarray | None = field(default=None, init=False, repr=False)
    _binary: np.ndarray | None = field(default=None, init=False, repr=False)
    _soft: np.ndarray | None = field(default=None, init=False, repr=False)
    _ink: np.ndarray | None = field(default=None, init=False, repr=False)
    _coarse: dict = field(default_factory=dict, init=False, repr=False)

    @property
    def shape(self) -> tuple[int, int]:
        return int(self.grey.shape[0]), int(self.grey.shape[1])

    @property
    def nbytes(self) -> int:
        total = self.grey.nbytes
        if self._stroke is not None:
            total += self._stroke.nbytes
        if self._binary is not None:
            total += self._binary.nbytes
        if self._soft is not None:
            total += self._soft.nbytes
        if self._ink is not None:
            total += self._ink.nbytes
        total += sum(img.nbytes for img in self._coarse.values())
        return total

    def stroke(self) -> np.ndarray:
        if self._stroke is None:
            self._stroke = stroke_map(self.grey, self.dpi)
        return self._stroke

    def soft(self) -> np.ndarray:
        """Blurred stroke map used for full-resolution correlation."""
        if self._soft is None:
            self._soft = soften(self.stroke())
        return self._soft

    def ink(self) -> np.ndarray:
        """Blurred raw ink (solid fills included), for fill-pattern comparison."""
        if self._ink is None:
            self._ink = soften((255.0 - self.grey.astype(np.float32)) / 255.0)
        return self._ink

    def binary(self) -> np.ndarray:
        if self._binary is None:
            self._binary = (self.stroke() >= 0.5).astype(np.uint8)
        return self._binary

    def coarse(self, factor: float) -> np.ndarray:
        """Stroke map downsampled by ``factor`` (area interpolation keeps faint lines)."""
        key = round(float(factor), 4)
        if key not in self._coarse:
            stroke = self.stroke()
            if key >= 0.999:
                self._coarse[key] = stroke
            else:
                height, width = stroke.shape
                size = (max(1, int(round(width * key))), max(1, int(round(height * key))))
                self._coarse[key] = cv2.resize(stroke, size, interpolation=cv2.INTER_AREA)
        return self._coarse[key]

    # -- coordinates -------------------------------------------------------
    def norm_to_px(self, bbox: list[float]) -> tuple[int, int, int, int]:
        """Normalised [x0, y0, x1, y1] (y up) to pixel (c0, r0, c1, r1), clipped."""
        height, width = self.shape
        c0 = int(round(min(bbox[0], bbox[2]) * width))
        c1 = int(round(max(bbox[0], bbox[2]) * width))
        r0 = int(round((1.0 - max(bbox[1], bbox[3])) * height))
        r1 = int(round((1.0 - min(bbox[1], bbox[3])) * height))
        c0, c1 = max(0, min(width, c0)), max(0, min(width, c1))
        r0, r1 = max(0, min(height, r0)), max(0, min(height, r1))
        return c0, r0, c1, r1

    def px_to_norm(self, c0: float, r0: float, c1: float, r1: float) -> list[float]:
        height, width = self.shape
        return [
            round(max(0.0, min(1.0, c0 / width)), 6),
            round(max(0.0, min(1.0, 1.0 - r1 / height)), 6),
            round(max(0.0, min(1.0, c1 / width)), 6),
            round(max(0.0, min(1.0, 1.0 - r0 / height)), 6),
        ]

    def crop(self, bbox: list[float], source: str = "stroke") -> np.ndarray:
        c0, r0, c1, r1 = self.norm_to_px(bbox)
        image = {"stroke": self.stroke, "binary": self.binary}.get(source)
        array = image() if image else self.grey
        return array[r0:r1, c0:c1]


# ---------------------------------------------------------------------------
# Rendering and caching
# ---------------------------------------------------------------------------
def choose_dpi(bbox: list[float], width_pt: float, height_pt: float, target_px: float = 48.0, min_short_px: float = 16.0) -> float:
    """Resolution at which the symbol's long side is about ``target_px`` pixels
    and its short side at least ``min_short_px`` (thin symbols such as windows
    would otherwise shrink to a few pixels).

    Rounded to 5 DPI so examples of similar size share cached renders.
    """
    w_pt = max(abs(bbox[2] - bbox[0]) * width_pt, 0.5)
    h_pt = max(abs(bbox[3] - bbox[1]) * height_pt, 0.5)
    dpi = max(target_px / max(w_pt, h_pt), min_short_px / min(w_pt, h_pt)) * 72.0
    dpi = round(dpi / 5.0) * 5.0
    return float(min(240.0, max(50.0, dpi)))


def render_grey(pdf: str | Path | bytes, page_number: int, dpi: float) -> np.ndarray:
    """Render the unrotated page in greyscale (no network, no external services)."""
    import pypdfium2 as pdfium

    from grids.detection.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:
        document = pdfium.PdfDocument(pdf)
        try:
            page = document[page_number - 1]
            page.set_rotation(0)
            bitmap = page.render(scale=float(dpi) / 72.0, grayscale=True, rotation=0)
            array = np.array(bitmap.to_numpy())
        finally:
            document.close()
    if array.ndim == 3:
        if array.shape[-1] == 4:
            array = array[..., :3]
        array = cv2.cvtColor(array, cv2.COLOR_RGB2GRAY)
    return np.ascontiguousarray(array.astype(np.uint8))


def page_size_pt(pdf: str | Path | bytes, page_number: int) -> tuple[float, float]:
    """Unrotated page size in points."""
    import pypdfium2 as pdfium

    from grids.detection.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:
        document = pdfium.PdfDocument(pdf)
        try:
            page = document[page_number - 1]
            width, height = page.get_size()
            rotation = page.get_rotation() % 180
        finally:
            document.close()
    # pdfium reports the rotated size; stored coordinates use the unrotated page.
    if rotation == 90:
        width, height = height, width
    return float(width), float(height)


class PageCache:
    """In-process LRU of rendered pages bounded by bytes, with optional disk cache.

    The disk cache stores 8-bit greyscale PNGs keyed by document hash, page and
    DPI under a private directory (never static files). Stroke maps are cheap
    to recompute from the grey render, so only the render is persisted.
    """

    def __init__(self, max_bytes: int = 600 * 1024 * 1024, disk_dir: str | Path | None = None):
        self.max_bytes = max_bytes
        self.disk_dir = Path(disk_dir) if disk_dir else None
        self._items: OrderedDict[str, PageImage] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.disk_hits = 0

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def _disk_path(self, key: str) -> Path | None:
        if self.disk_dir is None:
            return None
        digest = hashlib.sha256(key.encode()).hexdigest()[:32]
        return self.disk_dir / f"{digest}.png"

    def get(
        self,
        doc_key: str,
        page_number: int,
        dpi: float,
        pdf: Callable[[], str | Path | bytes],
        size_pt: tuple[float, float] | None = None,
    ) -> PageImage:
        key = f"{doc_key}|{page_number}|{dpi:.1f}"
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
                self.hits += 1
                return self._items[key]
        self.misses += 1
        source = None
        grey = None
        path = self._disk_path(key)
        if path is not None and path.exists():
            grey = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
            if grey is not None:
                self.disk_hits += 1
        if grey is None:
            source = pdf()
            grey = render_grey(source, page_number, dpi)
            if path is not None:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    cv2.imwrite(str(path), grey)
                except OSError:
                    pass
        if size_pt is None:
            size_pt = page_size_pt(source if source is not None else pdf(), page_number)
        image = PageImage(key=key, dpi=dpi, grey=grey, width_pt=size_pt[0], height_pt=size_pt[1])
        with self._lock:
            self._items[key] = image
            self._evict()
        return image

    def _evict(self) -> None:
        total = sum(item.nbytes for item in self._items.values())
        while total > self.max_bytes and len(self._items) > 1:
            _key, item = self._items.popitem(last=False)
            total -= item.nbytes


def encode_png(image: np.ndarray) -> bytes:
    ok, buffer = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("Could not encode image as PNG.")
    return bytes(buffer.tobytes())


def decode_png(data: bytes, flags: int = cv2.IMREAD_GRAYSCALE) -> np.ndarray:
    array = np.frombuffer(data, np.uint8)
    image = cv2.imdecode(array, flags)
    if image is None:
        raise ValueError("Invalid PNG data.")
    return image
