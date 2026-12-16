"""Raster extraction for scanned or image-only sheets.

The page is rendered (unrotated, CropBox) with pdfium, then:

1. grayscale + median denoise;
2. adaptive threshold (ink = white in the binary image);
3. morphology: opening with long horizontal/vertical kernels isolates long
   axis-aligned strokes; closing bridges dash gaps;
4. Line Segment Detector and probabilistic Hough on the cleaned image find
   lines at *any* orientation (rotated grids);
5. contours (polygon approximation, circularity) and Hough circles find
   bubbles and rectangular labels.

Pixel coordinates are mapped back to unrotated PDF points so the rest of the
pipeline is identical for vector and raster pages. The rendered page is kept
so bubble interiors can be cropped for OCR.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .config import GridDetectionConfig
from .pdfium_guard import PDFIUM_LOCK
from .primitives import Circle, PageFrame, PageGeometry, Segment


@dataclass
class RasterPage:
    grey: np.ndarray  # uint8, 255 = paper
    binary: np.ndarray  # uint8, 255 = ink
    scale: float  # pixels per PDF point
    frame: PageFrame

    def to_pdf(self, col: float, row: float) -> tuple[float, float]:
        # Plain floats: OpenCV hands back numpy scalars, which JSON cannot store.
        return (float(self.frame.x + col / self.scale), float(self.frame.y + self.frame.height - row / self.scale))

    def to_px(self, x: float, y: float) -> tuple[float, float]:
        return ((x - self.frame.x) * self.scale, (self.frame.y + self.frame.height - y) * self.scale)

    def crop(self, x: float, y: float, half: float) -> np.ndarray:
        col, row = self.to_px(x, y)
        r = max(2, int(round(half * self.scale)))
        c0, r0 = max(0, int(col) - r), max(0, int(row) - r)
        c1, r1 = min(self.grey.shape[1], int(col) + r), min(self.grey.shape[0], int(row) + r)
        return self.grey[r0:r1, c0:c1].copy()


def render_page(pdf_bytes: bytes, page_number: int, config: GridDetectionConfig) -> RasterPage:
    import pypdfium2 as pdfium

    with PDFIUM_LOCK:
        document = pdfium.PdfDocument(pdf_bytes)
        try:
            page = document[page_number - 1]
            page.set_rotation(0)
            left, bottom, right, top = page.get_cropbox()
            frame = PageFrame(min(left, right), min(bottom, top), abs(right - left), abs(top - bottom))
            scale = config.raster_dpi / 72.0
            pixels = frame.width * frame.height * scale * scale
            if pixels > config.raster_max_pixels:
                scale *= math.sqrt(config.raster_max_pixels / pixels)
            bitmap = page.render(scale=scale, grayscale=True, rotation=0)
            grey = np.array(bitmap.to_numpy(), dtype=np.uint8)
        finally:
            document.close()
    if grey.ndim == 3:
        grey = grey[..., 0]
    import cv2

    clean = cv2.medianBlur(grey, 3)
    block = config.adaptive_block_px | 1
    binary = cv2.adaptiveThreshold(
        clean, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, block, config.adaptive_c
    )
    # Remove isolated dust specks.
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    # The actual scale may differ slightly from the request after rounding.
    actual_scale = grey.shape[1] / frame.width if frame.width else scale
    return RasterPage(grey=clean, binary=binary, scale=actual_scale, frame=frame)


def _stroke_width(dist: np.ndarray, x0, y0, x1, y1) -> float:
    samples = []
    for t in np.linspace(0.1, 0.9, 9):
        col = int(round(x0 + (x1 - x0) * t))
        row = int(round(y0 + (y1 - y0) * t))
        if 0 <= row < dist.shape[0] and 0 <= col < dist.shape[1]:
            # Largest distance in a 3x3 neighbourhood: the ridge of the stroke.
            window = dist[max(0, row - 1) : row + 2, max(0, col - 1) : col + 2]
            samples.append(float(window.max()))
    return 2.0 * float(np.median(samples)) if samples else 1.0


def extract_raster(raster: RasterPage, config: GridDetectionConfig) -> PageGeometry:
    import cv2

    frame = raster.frame
    geometry = PageGeometry(frame=frame, mode="raster")
    diag_px = math.hypot(*raster.binary.shape)
    min_len_px = max(12.0, config.min_segment_length * diag_px)
    dist = cv2.distanceTransform(raster.binary, cv2.DIST_L2, 3)

    raw: list[tuple[float, float, float, float, str]] = []

    if "morph" in config.raster_methods:
        long_px = max(25, int(0.025 * diag_px))
        for kernel, horizontal in (
            (cv2.getStructuringElement(cv2.MORPH_RECT, (long_px, 1)), True),
            (cv2.getStructuringElement(cv2.MORPH_RECT, (1, long_px)), False),
        ):
            # Bridge dash gaps first, then keep only long runs.
            bridge = cv2.getStructuringElement(
                cv2.MORPH_RECT, (max(9, long_px // 3), 1) if horizontal else (1, max(9, long_px // 3))
            )
            closed = cv2.morphologyEx(raster.binary, cv2.MORPH_CLOSE, bridge)
            opened = cv2.morphologyEx(closed, cv2.MORPH_OPEN, kernel)
            contours, _ = cv2.findContours(opened, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for contour in contours:
                x, y, w, h = cv2.boundingRect(contour)
                if horizontal and w >= min_len_px:
                    raw.append((x, y + h / 2, x + w, y + h / 2, "raster-morph"))
                elif not horizontal and h >= min_len_px:
                    raw.append((x + w / 2, y, x + w / 2, y + h, "raster-morph"))

    if "lsd" in config.raster_methods:
        detector = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
        lines = detector.detect(255 - raster.binary)[0]
        if lines is not None:
            for x0, y0, x1, y1 in lines.reshape(-1, 4):
                if math.hypot(x1 - x0, y1 - y0) >= min_len_px * 0.5:
                    raw.append((x0, y0, x1, y1, "raster-lsd"))

    if "hough" in config.raster_methods:
        lines = cv2.HoughLinesP(
            raster.binary,
            rho=1,
            theta=np.pi / 720,
            threshold=max(30, int(min_len_px)),
            minLineLength=min_len_px * 2,
            maxLineGap=max(6, int(0.004 * diag_px)),
        )
        if lines is not None:
            for x0, y0, x1, y1 in lines.reshape(-1, 4):
                raw.append((float(x0), float(y0), float(x1), float(y1), "raster-hough"))

    for x0, y0, x1, y1, source in raw:
        width_px = _stroke_width(dist, x0, y0, x1, y1)
        a = raster.to_pdf(x0, y0)
        b = raster.to_pdf(x1, y1)
        geometry.segments.append(
            Segment(a[0], a[1], b[0], b[1], width=float(width_px / raster.scale), source=source)
        )

    geometry.circles = _find_bubbles(raster, config)
    geometry.image_coverage = 1.0
    return geometry


def _ring_coverage(binary: np.ndarray, col: float, row: float, radius: float) -> float:
    hits = 0
    total = 48
    for k in range(total):
        angle = 2 * math.pi * k / total
        c = int(round(col + radius * math.cos(angle)))
        r = int(round(row + radius * math.sin(angle)))
        if 0 <= r < binary.shape[0] and 0 <= c < binary.shape[1]:
            window = binary[max(0, r - 1) : r + 2, max(0, c - 1) : c + 2]
            hits += 1 if window.any() else 0
    return hits / total


def _find_bubbles(raster: RasterPage, config: GridDetectionConfig) -> list[Circle]:
    import cv2

    r_min = max(3.0, config.bubble_min_radius_pt * raster.scale)
    r_max = config.bubble_max_radius_pt * raster.scale
    found: list[tuple[float, float, float, str, float, float]] = []

    contours, _ = cv2.findContours(raster.binary, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    for contour in contours:
        perimeter = cv2.arcLength(contour, True)
        if perimeter < 2 * math.pi * r_min:
            continue
        area = cv2.contourArea(contour)
        if area <= 0:
            continue
        (cx, cy), radius = cv2.minEnclosingCircle(contour)
        if not r_min <= radius <= r_max:
            continue
        circularity = 4 * math.pi * area / (perimeter * perimeter)
        if circularity > 0.80:
            found.append((cx, cy, math.sqrt(area / math.pi), "circle", 0.0, 0.0))
            continue
        approx = cv2.approxPolyDP(contour, 0.04 * perimeter, True)
        if len(approx) in (4, 6) and cv2.isContourConvex(approx):
            x, y, w, h = cv2.boundingRect(approx)
            if max(w, h) <= 2.6 * max(min(w, h), 1) and r_min * 1.2 <= max(w, h) / 2 <= r_max:
                fill = area / float(w * h)
                if fill > 0.75:
                    shape = "rectangle" if len(approx) == 4 else "hexagon"
                    found.append((x + w / 2, y + h / 2, max(w, h) / 2, shape, w / 2, h / 2))

    blurred = cv2.GaussianBlur(raster.grey, (5, 5), 1.2)
    circles = cv2.HoughCircles(
        blurred,
        cv2.HOUGH_GRADIENT,
        dp=1.2,
        minDist=max(4.0, r_min * 2),
        param1=120,
        param2=28,
        minRadius=int(max(2, r_min)),
        maxRadius=int(max(r_min + 1, r_max)),
    )
    if circles is not None:
        for cx, cy, radius in circles.reshape(-1, 3):
            if (
                _ring_coverage(raster.binary, cx, cy, radius) >= 0.7
                and _ring_coverage(raster.binary, cx, cy, radius * 1.35) <= 0.35
                and _ring_coverage(raster.binary, cx, cy, radius * 0.62) <= 0.6
            ):
                # A thin ring with clear paper just outside and mostly inside:
                # not a blob of text or a table corner.
                found.append((float(cx), float(cy), float(radius), "circle", 0.0, 0.0))

    # De-duplicate (contours report inner and outer edges of each ring).
    merged: list[tuple[float, float, float, str, float, float]] = []
    for item in sorted(found, key=lambda value: -value[2]):
        if any(math.hypot(item[0] - m[0], item[1] - m[1]) < 0.5 * m[2] for m in merged):
            continue
        merged.append(item)

    bubbles: list[Circle] = []
    for cx, cy, radius, shape, half_w, half_h in merged:
        if not _hollow(raster.binary, cx, cy, radius, shape, half_w, half_h):
            continue
        x, y = raster.to_pdf(cx, cy)
        divided = shape == "circle" and _has_internal_bar(raster.binary, cx, cy, radius)
        bubbles.append(
            Circle(
                cx=x,
                cy=y,
                r=float(radius / raster.scale),
                shape=shape,
                source="raster-contour",
                divided=bool(divided),
                half_w=float(half_w / raster.scale),
                half_h=float(half_h / raster.scale),
            )
        )
    return bubbles


def _hollow(binary: np.ndarray, col: float, row: float, radius: float, shape: str, half_w: float, half_h: float) -> bool:
    """An enclosure is an outline with paper inside, not a solid blob of text."""
    import cv2

    h, w = binary.shape
    inner = np.zeros((h, w), dtype=np.uint8)
    if shape == "circle":
        cv2.circle(inner, (int(round(col)), int(round(row))), max(1, int(radius * 0.7)), 255, -1)
    else:
        hw, hh = max(1, int(half_w * 0.7)), max(1, int(half_h * 0.7))
        c, r = int(round(col)), int(round(row))
        inner[max(0, r - hh) : r + hh + 1, max(0, c - hw) : c + hw + 1] = 255
    area = int(np.count_nonzero(inner))
    if area == 0:
        return False
    ink = int(np.count_nonzero(cv2.bitwise_and(binary, inner)))
    return ink / area <= 0.4


def _has_internal_bar(binary: np.ndarray, col: float, row: float, radius: float) -> bool:
    """A straight chord through the centre (section / detail marker)."""
    r = int(radius * 0.85)
    c, rr = int(round(col)), int(round(row))
    if r < 3:
        return False
    for horizontal in (True, False):
        hits = 0
        for k in range(-r, r + 1):
            pc, pr = (c + k, rr) if horizontal else (c, rr + k)
            if 0 <= pr < binary.shape[0] and 0 <= pc < binary.shape[1]:
                window = binary[max(0, pr - 1) : pr + 2, max(0, pc - 1) : pc + 2]
                hits += 1 if window.any() else 0
        if hits >= 0.92 * (2 * r + 1):
            # A line that runs straight through the bubble continues on both
            # sides; a marker's bar stops at the ring on at least one side.
            beyond = int(radius * 1.45)
            continues = 0
            for sign in (-1, 1):
                pc, pr = (c + sign * beyond, rr) if horizontal else (c, rr + sign * beyond)
                if 0 <= pr < binary.shape[0] and 0 <= pc < binary.shape[1]:
                    window = binary[max(0, pr - 1) : pr + 2, max(0, pc - 1) : pc + 2]
                    continues += 1 if window.any() else 0
            if continues < 2:
                return True
    return False
