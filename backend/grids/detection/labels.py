"""Grid bubbles and labels: reading, normalising and associating with lines.

A *label candidate* is either

* an enclosure (circle, rectangle or hexagon bubble) with the text inside it —
  native PDF text first, glyph fallback for letter-spaced/rotated labels, OCR
  for raster bubbles when an engine is available; or
* a short free-standing word that looks like a grid reference (``A``, ``12``,
  ``A1``, ``1A``, ``B'``) sitting just beyond a line end.

The original text is always preserved; the normalised form only unifies case,
primes and whitespace. Bubbles whose content cannot be read are kept, marked
``unread``, and never filled in by guessing.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .config import GridDetectionConfig
from .lines import LineCandidate
from .primitives import Circle, PageGeometry, TextItem, angle_difference, unit_vector

PRIMES = str.maketrans({"’": "'", "‘": "'", "′": "'", "`": "'", "´": "'", "ʹ": "'", "″": "''", '"': "''"})

GRID_LABEL = re.compile(
    r"""^(
        [A-Z]{1,2}                # A, AA
      | \d{1,3}                   # 1, 12
      | [A-Z]{1,2}\d{1,2}         # A1, AB12
      | \d{1,3}[A-Z]{1,2}         # 1A
      | [A-Z]\.\d{1,2}            # A.1
      | \d{1,2}\.\d{1,2}          # 1.5
      | [A-Z]{1,2}-\d{1,2}        # A-1
    )'{0,2}$""",
    re.VERBOSE,
)
DIMENSION_TEXT = re.compile(r"^\d{2,6}([.,]\d+)?(MM|M)?$", re.IGNORECASE)


def normalise_label(text: str) -> str:
    value = (text or "").translate(PRIMES).strip().upper()
    value = re.sub(r"^\(|\)$", "", value)
    value = re.sub(r"^GRID\s*(LINE)?\s*", "", value)
    value = re.sub(r"\s+", "", value)
    return value


def label_kind(normalised: str) -> str:
    """'alpha', 'numeric', 'alphanumeric' or '' (for pattern consistency)."""
    core = normalised.rstrip("'")
    if not core:
        return ""
    if core.isalpha():
        return "alpha"
    if core.replace(".", "").isdigit():
        return "numeric"
    if core[0].isalpha():
        return "alpha-numeric"
    return "numeric-alpha"


def is_grid_label(normalised: str) -> bool:
    return bool(GRID_LABEL.match(normalised))


@dataclass
class LabelCandidate:
    id: int
    cx: float
    cy: float
    size: float  # bubble radius, or text half-extent
    enclosure: str  # circle | rectangle | hexagon | none
    original_text: str
    normalised_text: str
    text_source: str  # pdf_text | pdf_glyphs | ocr | none
    confidence: float | None = None  # OCR confidence when relevant
    divided: bool = False
    multi_line: bool = False
    valid: bool = False
    unread: bool = False
    bubble_id: int | None = None
    text_id: int | None = None
    constrained: bool = False  # OCR re-read with a family-derived character set
    notes: list[str] = field(default_factory=list)

    @property
    def is_bubble(self) -> bool:
        return self.enclosure != "none"


@dataclass
class Association:
    label_id: int
    candidate_id: int
    end: str  # start | end
    along_gap: float  # distance past the line end (points)
    offset: float  # perpendicular distance (points)
    quality: float


def _inside(circle: Circle, item: TextItem) -> bool:
    return circle.contains(item.cx, item.cy, slack=0.95)


def read_bubbles(geometry: PageGeometry, config: GridDetectionConfig) -> list[LabelCandidate]:
    labels: list[LabelCandidate] = []
    used_texts: set[int] = set()
    for bubble in geometry.circles:
        words = [t for t in geometry.texts if _inside(bubble, t)]
        text = ""
        source = "none"
        multi_line = False
        if words:
            # Several stacked words (e.g. "1" over "A301") = section/detail marker.
            if len(words) > 1:
                angle = words[0].angle
                ux, uy = unit_vector(angle)
                perps = sorted(-uy * w.cx + ux * w.cy for w in words)
                multi_line = perps[-1] - perps[0] > 0.6 * max(w.height for w in words)
            words.sort(key=lambda w: (-w.cy, w.cx))
            text = "".join(w.text for w in words) if not multi_line else " / ".join(w.text for w in words)
            source = "pdf_text"
            used_texts.update(w.id for w in words)
        else:
            glyphs = [c for c in geometry.chars if c.text.strip() and _inside(bubble, c)]
            if glyphs:
                ux, uy = unit_vector(glyphs[0].angle)
                glyphs.sort(key=lambda c: ux * c.cx + uy * c.cy)
                text = "".join(c.text for c in glyphs)
                source = "pdf_glyphs"
        normalised = normalise_label(text) if not multi_line else normalise_label(text.split("/")[0])
        valid = bool(text) and not multi_line and is_grid_label(normalised) and len(normalised) <= config.label_max_chars + 2
        labels.append(
            LabelCandidate(
                id=len(labels),
                cx=bubble.cx,
                cy=bubble.cy,
                size=bubble.r,
                enclosure=bubble.shape,
                original_text=text,
                normalised_text=normalised if text else "",
                text_source=source,
                divided=bubble.divided,
                multi_line=multi_line,
                valid=valid,
                unread=not text,
                bubble_id=bubble.id,
            )
        )
    # Free-standing words that look like grid references.
    for item in geometry.texts:
        if item.id in used_texts:
            continue
        normalised = normalise_label(item.text)
        if len(normalised) > config.label_max_chars or not is_grid_label(normalised):
            continue
        labels.append(
            LabelCandidate(
                id=len(labels),
                cx=item.cx,
                cy=item.cy,
                size=max(item.width, item.height) / 2,
                enclosure="none",
                original_text=item.text,
                normalised_text=normalised,
                text_source=item.source,
                confidence=item.confidence,
                valid=True,
                text_id=item.id,
            )
        )
    return labels


def ocr_rotations(orientations: list[float]) -> list[float]:
    """Crop rotations to try: undo the plan rotation first, then upright."""
    first, rest = [], [0.0]
    for theta in orientations:
        r = ((theta + 45.0) % 90.0) - 45.0  # plan rotation implied by this family
        if abs(r) > 2:
            first.append(-r)
            rest.append(r)
    ordered = []
    for value in first + rest:
        if all(abs(value - v) > 1.0 for v in ordered):
            ordered.append(value)
    return ordered


def ocr_unread_bubbles(
    labels: list[LabelCandidate],
    raster,
    orientations: list[float],
    only: set[int] | None = None,
    limit: int = 250,
) -> int:
    """Fill unread raster bubbles with OCR text. Returns the number read.

    ``only`` restricts OCR to the label ids that sit at a candidate line end,
    so door swings, table cells and furniture circles are not read.
    """
    from concurrent.futures import ThreadPoolExecutor

    from . import ocr

    if raster is None or not ocr.available():
        return 0
    rotations = ocr_rotations(orientations)
    todo = [
        label
        for label in labels
        if label.unread and label.is_bubble and not label.divided and (only is None or label.id in only)
    ][:limit]

    def work(label: LabelCandidate):
        half = label.size * 1.0
        crop = raster.crop(label.cx, label.cy, half)
        shape = "circle" if label.enclosure == "circle" else "rectangle"
        return label, ocr.read_label(crop, rotations, shape)

    read = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for label, result in pool.map(work, todo):
            if result is None:
                label.notes.append("bubble could not be read")
                continue
            normalised = normalise_label(result.text)
            label.original_text = result.text
            label.normalised_text = normalised
            label.text_source = "ocr"
            label.confidence = result.confidence
            label.unread = False
            label.valid = is_grid_label(normalised)
            if result.confidence < 0.6:
                label.notes.append("low OCR confidence")
            read += 1
    return read


def associate(
    candidates: list[LineCandidate],
    labels: list[LabelCandidate],
    diag: float,
    config: GridDetectionConfig,
) -> list[Association]:
    """Attach labels to candidate line ends; each label to at most one line end."""
    options: list[Association] = []
    max_gap = config.association_distance * diag
    for cand in candidates:
        ux, uy = unit_vector(cand.angle)
        for label in labels:
            t = ux * label.cx + uy * label.cy
            off = abs((-uy * label.cx + ux * label.cy) - cand.offset)
            if label.is_bubble:
                if off > max(0.35 * label.size, 0.8):
                    continue
                slack_in = 3.0 * label.size  # line may run into/through the bubble
                slack_out = label.size + max_gap
            else:
                if off > config.association_offset_text * diag + 0.5 * label.size:
                    continue
                slack_in = 0.5 * label.size
                slack_out = 2.0 * label.size + max_gap * 0.6
            for end, t_end, sign in (("start", cand.t0, -1.0), ("end", cand.t1, 1.0)):
                beyond = (t - t_end) * sign  # positive = past the end
                if -slack_in <= beyond <= slack_out:
                    expected = label.size if label.is_bubble else label.size * 1.2
                    quality = 1.0 / (1.0 + off / max(label.size, 1.0) + abs(beyond - expected) / max(diag * 0.01, 1.0))
                    if not label.valid:
                        quality *= 0.6
                    options.append(Association(label.id, cand.id, end, beyond, off, quality))
    options.sort(key=lambda a: -a.quality)
    taken_labels: set[int] = set()
    taken_ends: set[tuple[int, str]] = set()
    chosen: list[Association] = []
    for option in options:
        if option.label_id in taken_labels or (option.candidate_id, option.end) in taken_ends:
            continue
        taken_labels.add(option.label_id)
        taken_ends.add((option.candidate_id, option.end))
        chosen.append(option)
    return chosen


def leader_touch(cand: LineCandidate, geometry: PageGeometry, diag: float) -> bool:
    """A line end touching an ordinary (non-label) word: typical of leaders."""
    ux, uy = unit_vector(cand.angle)
    for item in geometry.texts:
        if len(item.text) < 3 or is_grid_label(normalise_label(item.text)):
            continue
        off = abs((-uy * item.cx + ux * item.cy) - cand.offset)
        if off > item.height * 1.5:
            continue
        t = ux * item.cx + uy * item.cy
        for t_end in (cand.t0, cand.t1):
            if abs(t - t_end) <= item.width / 2 + 0.01 * diag and angle_difference(item.angle % 180, cand.angle) < 10:
                return True
    return False
