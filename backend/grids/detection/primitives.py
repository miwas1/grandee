"""Geometric primitives shared by the grid detection pipeline.

Everything in ``grids.detection`` works in **PDF user space points** of the
*unrotated* page (origin bottom-left, y up), exactly the space the rest of
Grandee normalises against. Raster detections are mapped back into this space
before they meet vector detections, so later stages never care where a line
came from. Conversion to stored normalised fractions happens only at the end
(:func:`PageFrame.normalise`).

This module has no Django imports so the detector can run in tests, scripts
and the evaluation command without a database.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass(frozen=True)
class PageFrame:
    """The page box used for normalisation (PDF.js ``page.view``)."""

    x: float
    y: float
    width: float
    height: float

    @property
    def diagonal(self) -> float:
        return math.hypot(self.width, self.height)

    def normalise(self, px: float, py: float) -> tuple[float, float]:
        nx = (px - self.x) / self.width if self.width else 0.0
        ny = (py - self.y) / self.height if self.height else 0.0
        return (round(min(1.0, max(0.0, nx)), 6), round(min(1.0, max(0.0, ny)), 6))

    def denormalise(self, nx: float, ny: float) -> tuple[float, float]:
        return (self.x + nx * self.width, self.y + ny * self.height)

    def normalise_box(self, box: tuple[float, float, float, float]) -> list[float]:
        x0, y0 = self.normalise(box[0], box[1])
        x1, y1 = self.normalise(box[2], box[3])
        return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


@dataclass
class Segment:
    """A straight stroke piece. ``dash`` is the PDF dash array, if any."""

    x0: float
    y0: float
    x1: float
    y1: float
    width: float = 0.0
    dash: tuple[float, ...] = ()
    source: str = "vector"  # vector | raster-hough | raster-lsd | raster-morph
    closed_shape: bool = False  # belongs to a closed rectangle/polygon
    id: int = -1

    @property
    def length(self) -> float:
        return math.hypot(self.x1 - self.x0, self.y1 - self.y0)

    @property
    def angle(self) -> float:
        """Undirected angle in degrees, in [0, 180)."""
        return math.degrees(math.atan2(self.y1 - self.y0, self.x1 - self.x0)) % 180.0

    @property
    def midpoint(self) -> tuple[float, float]:
        return ((self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2)

    def as_list(self) -> list[float]:
        return [round(self.x0, 2), round(self.y0, 2), round(self.x1, 2), round(self.y1, 2)]


@dataclass
class Circle:
    """A candidate grid bubble (circle, ellipse-ish or small rectangle)."""

    cx: float
    cy: float
    r: float
    shape: str = "circle"  # circle | rectangle | hexagon
    source: str = "vector"  # vector | raster-hough | raster-contour
    divided: bool = False  # internal bar: typical of section/detail markers
    id: int = -1
    # Rectangles keep their own half-extents (rotated boxes use the larger one).
    half_w: float = 0.0
    half_h: float = 0.0

    def contains(self, x: float, y: float, slack: float = 1.0) -> bool:
        if self.shape == "rectangle" and self.half_w and self.half_h:
            return abs(x - self.cx) <= self.half_w * slack and abs(y - self.cy) <= self.half_h * slack
        return math.hypot(x - self.cx, y - self.cy) <= self.r * slack


@dataclass
class TextItem:
    """A word or label with its centre, size and reading direction."""

    text: str
    cx: float
    cy: float
    height: float
    width: float
    angle: float = 0.0  # reading direction in degrees
    source: str = "pdf_text"  # pdf_text | ocr
    confidence: float | None = None  # OCR confidence 0-1, None for native text
    id: int = -1

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        half = max(self.width, self.height) / 2
        return (self.cx - half, self.cy - half, self.cx + half, self.cy + half)


@dataclass
class PageGeometry:
    """Everything extracted from one page, in PDF points."""

    frame: PageFrame
    segments: list[Segment] = field(default_factory=list)
    circles: list[Circle] = field(default_factory=list)
    texts: list[TextItem] = field(default_factory=list)
    # Characters (single glyphs) kept so bubble contents can be read even when
    # word grouping fails (rotated or letter-spaced labels).
    chars: list[TextItem] = field(default_factory=list)
    image_coverage: float = 0.0  # fraction of the page covered by raster images
    mode: str = "vector"  # vector | raster | hybrid
    notes: list[str] = field(default_factory=list)

    def number(self) -> None:
        for index, item in enumerate(self.segments):
            item.id = index
        for index, item in enumerate(self.circles):
            item.id = index
        for index, item in enumerate(self.texts):
            item.id = index


def angle_difference(a: float, b: float) -> float:
    """Smallest difference between two undirected angles, in [0, 90]."""
    diff = abs(a - b) % 180.0
    return min(diff, 180.0 - diff)


def unit_vector(angle_deg: float) -> tuple[float, float]:
    rad = math.radians(angle_deg)
    return (math.cos(rad), math.sin(rad))


def normal_offset(x: float, y: float, angle_deg: float) -> float:
    """Signed perpendicular offset of a point from the origin line at ``angle``."""
    ux, uy = unit_vector(angle_deg)
    return -uy * x + ux * y


def along(x: float, y: float, angle_deg: float) -> float:
    ux, uy = unit_vector(angle_deg)
    return ux * x + uy * y
