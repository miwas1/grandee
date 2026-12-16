"""Vector primitives and supporting text for similarity search.

Reuses the Day 3 detector extraction (pdfminer lines, Bezier curves and words)
and converts it to compact numpy arrays in PDF points on the unrotated page
(origin bottom-left). Symbol comparisons work in a local frame centred on the
symbol box and scaled by its diagonal, so they are independent of page size,
zoom and the symbol's position.
"""
from __future__ import annotations

import math
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field

import numpy as np

# Tags such as D01, W12, FD3, DR-01 or D01a. Plain numbers are not tags.
TAG_PATTERN = re.compile(r"^(?P<family>[A-Z]{1,3})[-.]?(?P<number>\d{1,3})(?P<suffix>[A-Z]?)$")

MIN_VECTOR_PRIMITIVES = 60


@dataclass
class VectorPage:
    width_pt: float
    height_pt: float
    offset: tuple[float, float]
    lines: np.ndarray  # (N, 4) x0, y0, x1, y1 in page points relative to the frame origin
    curves: list[np.ndarray] = field(default_factory=list)  # each (K, 2)
    texts: list[tuple[str, float, float]] = field(default_factory=list)  # (text, x_pt, y_pt)
    _curve_boxes: np.ndarray | None = field(default=None, init=False, repr=False)

    @property
    def primitive_count(self) -> int:
        return int(len(self.lines) + len(self.curves))

    @property
    def is_vector(self) -> bool:
        return self.primitive_count >= MIN_VECTOR_PRIMITIVES

    def curve_boxes(self) -> np.ndarray:
        if self._curve_boxes is None:
            if self.curves:
                self._curve_boxes = np.array(
                    [[c[:, 0].min(), c[:, 1].min(), c[:, 0].max(), c[:, 1].max()] for c in self.curves],
                    dtype=np.float64,
                )
            else:
                self._curve_boxes = np.zeros((0, 4))
        return self._curve_boxes

    def box_pt(self, bbox: list[float]) -> list[float]:
        return [
            min(bbox[0], bbox[2]) * self.width_pt,
            min(bbox[1], bbox[3]) * self.height_pt,
            max(bbox[0], bbox[2]) * self.width_pt,
            max(bbox[1], bbox[3]) * self.height_pt,
        ]


def load_vector_page(pdf_bytes: bytes, page_number: int, width_pt: float, height_pt: float) -> VectorPage:
    from benchmarks.detectors.vector_geometry import extract_page_vector

    data = extract_page_vector(pdf_bytes, page_number)
    frame = data.frame
    ox, oy = float(frame.x), float(frame.y)
    lines = np.array(
        [[s.x0 - ox, s.y0 - oy, s.x1 - ox, s.y1 - oy] for s in data.lines], dtype=np.float64
    ).reshape(-1, 4)
    curves = [
        np.array([[x - ox, y - oy] for x, y in curve.points], dtype=np.float64)
        for curve in data.curves
        if len(curve.points) >= 2
    ]
    # Circles become closed polylines so they take part in point sampling.
    for circle in data.circles:
        angles = np.linspace(0, 2 * math.pi, 25)
        curves.append(
            np.stack(
                [circle.cx - ox + circle.r * np.cos(angles), circle.cy - oy + circle.r * np.sin(angles)],
                axis=1,
            )
        )
    texts = [(t.text.strip(), float(t.cx) - ox, float(t.cy) - oy) for t in data.texts if t.text.strip()]
    width = float(frame.width) or width_pt
    height = float(frame.height) or height_pt
    return VectorPage(width_pt=width, height_pt=height, offset=(ox, oy), lines=lines, curves=curves, texts=texts)


def save_vector_page(page: VectorPage, path) -> None:
    """Persist extracted primitives (numpy archive; no pickled objects)."""
    import json
    from pathlib import Path

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lengths = np.array([len(c) for c in page.curves], dtype=np.int64)
    points = np.concatenate(page.curves) if page.curves else np.zeros((0, 2))
    meta = json.dumps(
        {"width_pt": page.width_pt, "height_pt": page.height_pt, "offset": list(page.offset), "texts": page.texts}
    )
    temporary = target.with_suffix(".tmp.npz")
    np.savez_compressed(temporary, lines=page.lines, curve_lengths=lengths, curve_points=points, meta=np.array(meta))
    temporary.replace(target)


def load_saved_vector_page(path) -> VectorPage:
    import json

    with np.load(path, allow_pickle=False) as data:
        meta = json.loads(str(data["meta"]))
        lengths = data["curve_lengths"]
        points = data["curve_points"]
        lines = data["lines"]
    curves = []
    start = 0
    for length in lengths:
        curves.append(points[start:start + int(length)].copy())
        start += int(length)
    return VectorPage(
        width_pt=float(meta["width_pt"]),
        height_pt=float(meta["height_pt"]),
        offset=tuple(meta["offset"]),
        lines=lines.reshape(-1, 4),
        curves=curves,
        texts=[(str(t[0]), float(t[1]), float(t[2])) for t in meta["texts"]],
    )


class VectorCache:
    """In-process LRU for extracted vector pages, with an optional disk cache.

    Extraction is the slow part (tens of seconds on a dense A1 sheet), so the
    primitives are kept on disk under a private directory keyed by document
    hash and page, and only extracted once per drawing.
    """

    def __init__(self, max_items: int = 8, disk_dir=None):
        self.max_items = max_items
        self.disk_dir = disk_dir
        self._items: OrderedDict[str, VectorPage] = OrderedDict()
        self._lock = threading.Lock()

    def _disk_path(self, key: str):
        if not self.disk_dir:
            return None
        import hashlib
        from pathlib import Path

        return Path(self.disk_dir) / f"vector-{hashlib.sha256(key.encode()).hexdigest()[:32]}.npz"

    def get(self, key: str, loader) -> VectorPage:
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key]
        page = None
        path = self._disk_path(key)
        if path is not None and path.exists():
            try:
                page = load_saved_vector_page(path)
            except (OSError, ValueError, KeyError):
                page = None
        if page is None:
            page = loader()
            if path is not None:
                try:
                    save_vector_page(page, path)
                except OSError:
                    pass
        with self._lock:
            self._items[key] = page
            while len(self._items) > self.max_items:
                self._items.popitem(last=False)
        return page

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


# ---------------------------------------------------------------------------
# Symbol-frame geometry
# ---------------------------------------------------------------------------
def _clip_segment(x0, y0, x1, y1, box) -> tuple[float, float, float, float] | None:
    """Liang-Barsky clip of one segment to an axis-aligned box."""
    dx, dy = x1 - x0, y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - box[0]), (dx, box[2] - x0), (-dy, y0 - box[1]), (dy, box[3] - y0)):
        if abs(p) < 1e-12:
            if q < 0:
                return None
            continue
        t = q / p
        if p < 0:
            if t > t1:
                return None
            t0 = max(t0, t)
        else:
            if t < t0:
                return None
            t1 = min(t1, t)
    if t1 < t0:
        return None
    return x0 + t0 * dx, y0 + t0 * dy, x0 + t1 * dx, y0 + t1 * dy


@dataclass
class SymbolGeometry:
    """Vector content of one symbol box in its local frame."""

    points: np.ndarray  # (K, 2) sampled points; centre at 0, scaled by box diagonal
    line_count: int
    curve_count: int
    curve_fraction: float  # share of drawn length that is curved
    relations: list[float]  # parallel, perpendicular, junction ratios

    def to_dict(self) -> dict:
        return {
            "points": np.round(self.points, 4).tolist(),
            "line_count": self.line_count,
            "curve_count": self.curve_count,
            "curve_fraction": round(self.curve_fraction, 4),
            "relations": [round(v, 4) for v in self.relations],
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> "SymbolGeometry | None":
        if not data:
            return None
        return cls(
            points=np.array(data.get("points") or [], dtype=np.float64).reshape(-1, 2),
            line_count=int(data.get("line_count", 0)),
            curve_count=int(data.get("curve_count", 0)),
            curve_fraction=float(data.get("curve_fraction", 0.0)),
            relations=[float(v) for v in data.get("relations") or [0, 0, 0]],
        )


def symbol_geometry(page: VectorPage, bbox: list[float], max_points: int = 420, margin: float = 0.0) -> SymbolGeometry | None:
    """Sample the vector strokes inside ``bbox`` (normalised) into the symbol frame.

    ``margin`` grows the sampling window (as a fraction of the box size) while
    the frame stays centred on, and scaled by, the tight box. Candidates are
    sampled with a margin so lines lying on the box edge are not lost to a
    sub-point shift.
    """
    tight = page.box_pt(bbox)
    cx, cy = (tight[0] + tight[2]) / 2.0, (tight[1] + tight[3]) / 2.0
    diag = max(math.hypot(tight[2] - tight[0], tight[3] - tight[1]), 1e-6)
    grow_x = (tight[2] - tight[0]) * margin
    grow_y = (tight[3] - tight[1]) * margin
    box = [tight[0] - grow_x, tight[1] - grow_y, tight[2] + grow_x, tight[3] + grow_y]
    step = diag / 36.0
    pieces: list[tuple[float, float, float, float]] = []
    lines = page.lines
    if len(lines):
        lx0 = np.minimum(lines[:, 0], lines[:, 2])
        lx1 = np.maximum(lines[:, 0], lines[:, 2])
        ly0 = np.minimum(lines[:, 1], lines[:, 3])
        ly1 = np.maximum(lines[:, 1], lines[:, 3])
        mask = (lx1 >= box[0]) & (lx0 <= box[2]) & (ly1 >= box[1]) & (ly0 <= box[3])
        for x0, y0, x1, y1 in lines[mask]:
            clipped = _clip_segment(x0, y0, x1, y1, box)
            if clipped and math.hypot(clipped[2] - clipped[0], clipped[3] - clipped[1]) > 1e-3:
                pieces.append(clipped)
    line_length = sum(math.hypot(p[2] - p[0], p[3] - p[1]) for p in pieces)
    curve_pieces: list[tuple[float, float, float, float]] = []
    curve_count = 0
    boxes = page.curve_boxes()
    if len(boxes):
        mask = (boxes[:, 2] >= box[0]) & (boxes[:, 0] <= box[2]) & (boxes[:, 3] >= box[1]) & (boxes[:, 1] <= box[3])
        for index in np.nonzero(mask)[0]:
            curve = page.curves[int(index)]
            inside = False
            for a, b in zip(curve[:-1], curve[1:]):
                clipped = _clip_segment(a[0], a[1], b[0], b[1], box)
                if clipped:
                    curve_pieces.append(clipped)
                    inside = True
            curve_count += int(inside)
    curve_length = sum(math.hypot(p[2] - p[0], p[3] - p[1]) for p in curve_pieces)
    total = line_length + curve_length
    if total <= diag * 0.2:
        return None
    samples: list[tuple[float, float]] = []
    for x0, y0, x1, y1 in pieces + curve_pieces:
        length = math.hypot(x1 - x0, y1 - y0)
        n = max(1, int(length / step))
        for k in range(n + 1):
            t = k / n
            samples.append((x0 + t * (x1 - x0), y0 + t * (y1 - y0)))
    points = (np.array(samples, dtype=np.float64) - [cx, cy]) / diag
    points = _dedupe_points(points, 0.01)
    if len(points) > max_points:
        index = np.linspace(0, len(points) - 1, max_points).astype(int)
        points = points[index]
    return SymbolGeometry(
        points=points,
        line_count=len(pieces),
        curve_count=curve_count,
        curve_fraction=curve_length / total if total else 0.0,
        relations=_relations(pieces, diag),
    )


def _dedupe_points(points: np.ndarray, tolerance: float) -> np.ndarray:
    if len(points) == 0:
        return points
    keys = np.round(points / tolerance).astype(np.int64)
    _, index = np.unique(keys, axis=0, return_index=True)
    return points[np.sort(index)]


def _relations(pieces, diag: float) -> list[float]:
    """Parallel, perpendicular and endpoint-junction ratios among significant lines."""
    significant = [p for p in pieces if math.hypot(p[2] - p[0], p[3] - p[1]) >= diag * 0.12]
    n = len(significant)
    if n < 2:
        return [0.0, 0.0, 0.0]
    angles = [math.degrees(math.atan2(p[3] - p[1], p[2] - p[0])) % 180.0 for p in significant]
    parallel = perpendicular = junction = pairs = 0
    tol = diag * 0.04
    for i in range(n):
        for j in range(i + 1, n):
            pairs += 1
            diff = abs(angles[i] - angles[j]) % 180.0
            diff = min(diff, 180.0 - diff)
            if diff < 8:
                parallel += 1
            elif abs(diff - 90) < 8:
                perpendicular += 1
            a, b = significant[i], significant[j]
            ends_a = ((a[0], a[1]), (a[2], a[3]))
            ends_b = ((b[0], b[1]), (b[2], b[3]))
            if any(math.hypot(p[0] - q[0], p[1] - q[1]) <= tol for p in ends_a for q in ends_b):
                junction += 1
    return [parallel / pairs, perpendicular / pairs, junction / pairs]


def transform_points(points: np.ndarray, rotation_deg: float, mirrored: bool) -> np.ndarray:
    """Mirror (x -> -x) then rotate counter-clockwise, in the symbol frame (y up)."""
    if len(points) == 0:
        return points
    out = points.copy()
    if mirrored:
        out[:, 0] = -out[:, 0]
    theta = math.radians(rotation_deg)
    c, s = math.cos(theta), math.sin(theta)
    return out @ np.array([[c, s], [-s, c]])


def coverage_f(
    a: np.ndarray, b: np.ndarray, tolerance: float = 0.045, b_extent: tuple[float, float] | None = None
) -> tuple[float, float, float]:
    """Point coverage: (recall of template ``a`` in ``b``, precision, F1).

    ``b_extent`` (half width, half height in the symbol frame) limits the
    precision term to candidate points inside the candidate's own box, so the
    sampling margin around a candidate is used for recall only.
    """
    if len(a) == 0 or len(b) == 0:
        return 0.0, 0.0, 0.0
    d = np.sqrt(((a[:, None, :] - b[None, :, :]) ** 2).sum(axis=2))
    # One alignment step: shift the template by the median displacement to its
    # nearest candidate points (absorbs the 1-2 px offset of raster boxes).
    nearest = d.argmin(axis=1)
    close = d.min(axis=1) <= tolerance * 3
    if close.sum() >= 3:
        shift = np.median(b[nearest[close]] - a[close], axis=0)
        if np.hypot(*shift) <= tolerance * 2:
            a = a + shift
            d = np.sqrt(((a[:, None, :] - b[None, :, :]) ** 2).sum(axis=2))
    recall = float((d.min(axis=1) <= tolerance).mean())
    inside = np.ones(len(b), dtype=bool)
    if b_extent is not None:
        inside = (np.abs(b[:, 0]) <= b_extent[0] + tolerance / 2) & (np.abs(b[:, 1]) <= b_extent[1] + tolerance / 2)
        if not inside.any():
            return recall, 0.0, 0.0
    precision = float((d.min(axis=0)[inside] <= tolerance).mean())
    f1 = 2 * recall * precision / (recall + precision) if recall + precision else 0.0
    return recall, precision, f1


def nearby_tags(page: VectorPage, bbox: list[float], expand: float = 0.6) -> list[str]:
    """Door/window style tags (D01, W03) near a symbol box, closest first."""
    box = page.box_pt(bbox)
    w, h = box[2] - box[0], box[3] - box[1]
    margin = max(w, h) * expand
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    found: list[tuple[float, str]] = []
    for text, x, y in page.texts:
        token = text.replace(" ", "").upper()
        if not TAG_PATTERN.match(token):
            continue
        if box[0] - margin <= x <= box[2] + margin and box[1] - margin <= y <= box[3] + margin:
            found.append((math.hypot(x - cx, y - cy), token))
    found.sort()
    seen: list[str] = []
    for _distance, token in found:
        if token not in seen:
            seen.append(token)
    return seen[:3]


def tag_family(tag: str) -> str:
    match = TAG_PATTERN.match(tag.replace(" ", "").upper())
    return match.group("family") if match else ""
