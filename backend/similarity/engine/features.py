"""Reusable symbol templates: descriptors built from one drawn example.

An :class:`Example` keeps, for one user-selected symbol box:

* ``stroke`` — the raster crop of the stroke map at the template resolution
  (the raster template used for correlation and contour coverage);
* ``geometry`` — vector strokes sampled into the symbol frame, when the page
  has vector content;
* ``arrangement`` — rotation/mirror-invariant relative arrangement features
  (ring and quadrant ink distribution, orientation spread, line relations);
* ``orb`` — local binary feature descriptors (ORB) of the crop;
* ``tags`` — supporting architectural text near the symbol (D01, W03…).

Everything serialises to JSON so the original example and its descriptors are
stored with their source reference.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from .raster import ENGINE_VERSION, PageImage, decode_png, encode_png
from .vector import SymbolGeometry, VectorPage, nearby_tags, symbol_geometry

MIN_SYMBOL_PX = 8
RING_COUNT = 6
# Long straight runs (wall faces, frame lines crossing the box) appear around
# almost every symbol; they count for less than arcs, leaves and short marks.
GENERIC_WEIGHT = 0.3
GENERIC_SPAN = 0.45
GENERIC_LIMIT = 0.75
# Elongated symbols (windows, sliding doors) are matched with surrounding
# context: the wall ends either side are what tell a window from a wall.
CONTEXT_ASPECT = 0.4
CONTEXT_FRACTION = 0.12


class InvalidExample(ValueError):
    """The selected box cannot be used as a symbol example."""


@dataclass
class Example:
    example_id: str
    polarity: str  # positive | negative
    dpi: float
    stroke: np.ndarray  # float32 [0, 1]
    size_pt: tuple[float, float]
    arrangement: np.ndarray
    orb: np.ndarray | None = None
    orb_count: int = 0
    geometry: SymbolGeometry | None = None
    tags: list[str] = field(default_factory=list)
    ink: np.ndarray | None = None  # blurred raw ink crop (solid fills included)
    context_px: int = 0  # margin of context around the symbol in the crops
    _variant_cache: dict = field(default_factory=dict, init=False, repr=False)

    @property
    def binary(self) -> np.ndarray:
        return (self.stroke >= 0.5).astype(np.uint8)

    def weights(self) -> np.ndarray:
        """Per-pixel stroke weights: 1 for distinctive strokes, lower for long straight runs."""
        if "weights" not in self._variant_cache:
            self._variant_cache["weights"] = saliency_weights(self.binary)
        return self._variant_cache["weights"]

    def attenuation(self) -> np.ndarray:
        """Multiplicative map: GENERIC_WEIGHT on and around generic runs, 1 elsewhere."""
        if "attenuation" not in self._variant_cache:
            weights = self.weights()
            factor = np.where(weights > 0, weights, 1.0).astype(np.float32)
            # Spread the attenuation to anti-aliased neighbours of generic runs.
            self._variant_cache["attenuation"] = cv2.erode(factor, np.ones((3, 3), np.uint8))
        return self._variant_cache["attenuation"]

    def weighted_stroke(self) -> np.ndarray:
        """Stroke crop with generic straight runs attenuated (used for correlation)."""
        if "weighted" not in self._variant_cache:
            self._variant_cache["weighted"] = (self.stroke * self.attenuation()).astype(np.float32)
        return self._variant_cache["weighted"]

    @property
    def solid_fraction(self) -> float:
        """Share of the crop covered by solid fill (wall poche, filled frames)."""
        if self.ink is None:
            return 0.0
        return float(((self.ink > 0.6) & (self.stroke < 0.5)).mean())

    @property
    def descriptor_hash(self) -> str:
        """Hash of everything that affects candidate proposals for this example."""
        digest = hashlib.sha256()
        digest.update(ENGINE_VERSION.encode())
        digest.update(f"{self.dpi:.1f}|{self.stroke.shape}".encode())
        digest.update(np.round(self.stroke * 255).astype(np.uint8).tobytes())
        return digest.hexdigest()

    def to_dict(self) -> dict:
        return {
            "engine_version": ENGINE_VERSION,
            "example_id": self.example_id,
            "polarity": self.polarity,
            "dpi": self.dpi,
            "stroke_png": base64.b64encode(encode_png(np.round(self.stroke * 255).astype(np.uint8))).decode(),
            "size_pt": [round(self.size_pt[0], 3), round(self.size_pt[1], 3)],
            "arrangement": [round(float(v), 5) for v in self.arrangement],
            "orb": base64.b64encode(self.orb.tobytes()).decode() if self.orb is not None else None,
            "orb_count": self.orb_count,
            "geometry": self.geometry.to_dict() if self.geometry else None,
            "tags": list(self.tags),
            "ink_png": base64.b64encode(encode_png(np.round(np.clip(self.ink, 0, 1) * 255).astype(np.uint8))).decode()
            if self.ink is not None
            else None,
            "context_px": self.context_px,
        }

    @classmethod
    def from_dict(cls, data: dict, *, example_id: str | None = None, polarity: str | None = None) -> "Example":
        stroke = decode_png(base64.b64decode(data["stroke_png"])).astype(np.float32) / 255.0
        orb = None
        if data.get("orb"):
            orb = np.frombuffer(base64.b64decode(data["orb"]), dtype=np.uint8).reshape(-1, 32).copy()
        return cls(
            example_id=example_id or data.get("example_id", ""),
            polarity=polarity or data.get("polarity", "positive"),
            dpi=float(data["dpi"]),
            stroke=stroke,
            size_pt=(float(data["size_pt"][0]), float(data["size_pt"][1])),
            arrangement=np.array(data.get("arrangement") or [], dtype=np.float64),
            orb=orb,
            orb_count=int(data.get("orb_count", 0)),
            geometry=SymbolGeometry.from_dict(data.get("geometry")),
            tags=list(data.get("tags") or []),
            ink=decode_png(base64.b64decode(data["ink_png"])).astype(np.float32) / 255.0 if data.get("ink_png") else None,
            context_px=int(data.get("context_px", 0)),
        )


def build_example(
    page: PageImage,
    bbox: list[float],
    *,
    example_id: str = "",
    polarity: str = "positive",
    vector: VectorPage | None = None,
) -> Example:
    """Create descriptors for the symbol in ``bbox`` (normalised, y up)."""
    if len(bbox) != 4:
        raise InvalidExample("A symbol boundary needs four coordinates.")
    if not all(0.0 <= float(v) <= 1.0 for v in bbox):
        raise InvalidExample("Symbol boundaries use normalised page coordinates between 0 and 1.")
    c0, r0, c1, r1 = page.norm_to_px(bbox)
    if c1 - c0 < MIN_SYMBOL_PX or r1 - r0 < MIN_SYMBOL_PX:
        raise InvalidExample("The selected boundary is too small. Draw a box around the whole symbol.")
    stroke = page.stroke()[r0:r1, c0:c1].astype(np.float32).copy()
    binary = (stroke >= 0.5).astype(np.uint8)
    if binary.mean() < 0.01 or binary.sum() < 12:
        raise InvalidExample("The selected boundary contains almost no linework.")
    if binary.mean() > 0.6:
        raise InvalidExample("The selected boundary is mostly solid fill; draw it around a symbol's lines.")
    # Context margin for elongated symbols, limited to what the page has.
    height_px, width_px = r1 - r0, c1 - c0
    context = 0
    if min(height_px, width_px) / max(height_px, width_px) < CONTEXT_ASPECT:
        page_h, page_w = page.shape
        context = int(round(CONTEXT_FRACTION * max(height_px, width_px)))
        context = max(0, min(context, c0, r0, page_w - c1, page_h - r1))
    if context:
        r0, r1, c0, c1 = r0 - context, r1 + context, c0 - context, c1 + context
        stroke = page.stroke()[r0:r1, c0:c1].astype(np.float32).copy()
        binary = (stroke >= 0.5).astype(np.uint8)
    width_pt = abs(bbox[2] - bbox[0]) * page.width_pt
    height_pt = abs(bbox[3] - bbox[1]) * page.height_pt
    geometry = None
    tags: list[str] = []
    if vector is not None and vector.is_vector:
        geometry = symbol_geometry(vector, bbox)
        tags = nearby_tags(vector, bbox)
    orb, count = orb_descriptors(stroke)
    return Example(
        example_id=example_id,
        polarity=polarity,
        dpi=page.dpi,
        stroke=stroke,
        size_pt=(width_pt, height_pt),
        arrangement=arrangement_features(binary, geometry),
        orb=orb,
        orb_count=count,
        geometry=geometry,
        tags=tags,
        ink=page.ink()[r0:r1, c0:c1].astype(np.float32).copy(),
        context_px=context,
    )


def saliency_weights(binary: np.ndarray) -> np.ndarray:
    """Weights for stroke pixels; long horizontal/vertical runs get ``GENERIC_WEIGHT``.

    A symbol made almost entirely of long straight lines (a window, say) keeps
    uniform weights, because those lines are what distinguishes it.
    """
    binary = (binary > 0).astype(np.uint8)
    h, w = binary.shape
    weights = binary.astype(np.float32)
    total = int(binary.sum())
    if total == 0:
        return weights
    horizontal = cv2.morphologyEx(
        binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(5, int(GENERIC_SPAN * w)), 1))
    )
    vertical = cv2.morphologyEx(
        binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(5, int(GENERIC_SPAN * h))))
    )
    generic = cv2.dilate(horizontal | vertical, np.ones((3, 3), np.uint8)) & binary
    if generic.sum() / total < GENERIC_LIMIT:
        weights[generic > 0] = GENERIC_WEIGHT
    return weights


# ---------------------------------------------------------------------------
# Relative geometric arrangement (rotation and mirror invariant)
# ---------------------------------------------------------------------------
def arrangement_features(binary: np.ndarray, geometry: SymbolGeometry | None = None) -> np.ndarray:
    """Invariant layout features: rings, sorted quadrants, orientation spread, relations."""
    h, w = binary.shape
    total = float(binary.sum()) or 1.0
    ys, xs = np.nonzero(binary)
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    half_diag = math.hypot(h, w) / 2.0 or 1.0
    radius = np.hypot(xs - cx, ys - cy) / half_diag
    rings = np.histogram(radius, bins=RING_COUNT, range=(0.0, 1.0))[0].astype(np.float64) / total
    quadrants = np.array(
        [
            ((xs < cx) & (ys < cy)).sum(),
            ((xs >= cx) & (ys < cy)).sum(),
            ((xs < cx) & (ys >= cy)).sum(),
            ((xs >= cx) & (ys >= cy)).sum(),
        ],
        dtype=np.float64,
    ) / total
    quadrants.sort()
    # Orientation spread from gradients of the blurred strokes; sorted so any
    # rotation (which shifts the histogram) gives the same signature.
    soft = cv2.GaussianBlur(binary.astype(np.float32), (0, 0), 1.0)
    gx = cv2.Sobel(soft, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(soft, cv2.CV_32F, 0, 1, ksize=3)
    magnitude = np.hypot(gx, gy)
    angles = (np.degrees(np.arctan2(gy, gx)) % 180.0)[magnitude > 0.05]
    weights = magnitude[magnitude > 0.05]
    orientation = np.histogram(angles, bins=6, range=(0, 180), weights=weights)[0].astype(np.float64)
    orientation = orientation / (orientation.sum() or 1.0)
    orientation = np.sort(orientation)[::-1]
    aspect = min(h, w) / max(h, w)
    density = min(1.0, binary.mean() * 4.0)
    if geometry is not None:
        relations = list(geometry.relations) + [geometry.curve_fraction]
    else:
        relations = list(_raster_relations(binary)) + [_raster_curvature(orientation)]
    return np.concatenate([rings, quadrants, orientation, [aspect, density], relations])


def _raster_relations(binary: np.ndarray) -> tuple[float, float, float]:
    h, w = binary.shape
    diag = math.hypot(h, w)
    lines = cv2.HoughLinesP(
        (binary * 255).astype(np.uint8), 1, np.pi / 180, threshold=max(6, int(diag * 0.12)),
        minLineLength=max(4, int(diag * 0.12)), maxLineGap=2,
    )
    if lines is None or len(lines) < 2:
        return 0.0, 0.0, 0.0
    segments = [tuple(float(v) for v in row) for row in np.asarray(lines).reshape(-1, 4)[:24]]
    angles = [math.degrees(math.atan2(s[3] - s[1], s[2] - s[0])) % 180.0 for s in segments]
    parallel = perpendicular = junction = pairs = 0
    tol = diag * 0.05
    for i in range(len(segments)):
        for j in range(i + 1, len(segments)):
            pairs += 1
            diff = abs(angles[i] - angles[j]) % 180.0
            diff = min(diff, 180.0 - diff)
            if diff < 8:
                parallel += 1
            elif abs(diff - 90) < 8:
                perpendicular += 1
            a, b = segments[i], segments[j]
            if any(
                math.hypot(p[0] - q[0], p[1] - q[1]) <= tol
                for p in ((a[0], a[1]), (a[2], a[3]))
                for q in ((b[0], b[1]), (b[2], b[3]))
            ):
                junction += 1
    return parallel / pairs, perpendicular / pairs, junction / pairs


def _raster_curvature(sorted_orientation: np.ndarray) -> float:
    """Flat orientation spread suggests curves (arcs) rather than straight lines."""
    if sorted_orientation.sum() <= 0:
        return 0.0
    return float(1.0 - sorted_orientation[0])


ARRANGEMENT_GROUPS = (
    (slice(0, RING_COUNT), 0.35),
    (slice(RING_COUNT, RING_COUNT + 4), 0.15),
    (slice(RING_COUNT + 4, RING_COUNT + 10), 0.2),
    (slice(RING_COUNT + 10, RING_COUNT + 12), 0.15),
    (slice(RING_COUNT + 12, RING_COUNT + 16), 0.15),
)


def arrangement_similarity(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) != len(b) or len(a) == 0:
        return None
    score = 0.0
    for group, weight in ARRANGEMENT_GROUPS:
        diff = float(np.abs(a[group] - b[group]).sum())
        score += weight * max(0.0, 1.0 - diff)
    return score


# ---------------------------------------------------------------------------
# Local feature descriptors
# ---------------------------------------------------------------------------
_ORB = None


def _orb():
    global _ORB
    if _ORB is None:
        _ORB = cv2.ORB_create(
            nfeatures=80, scaleFactor=1.25, nlevels=3, edgeThreshold=10,
            patchSize=15, fastThreshold=12,
        )
    return _ORB


def _orb_image(stroke: np.ndarray) -> np.ndarray:
    h, w = stroke.shape
    scale = 140.0 / max(h, w, 1)
    image = (np.clip(stroke, 0, 1) * 255).astype(np.uint8)
    image = cv2.resize(image, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_LINEAR)
    return cv2.copyMakeBorder(image, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=0)


def orb_descriptors(stroke: np.ndarray) -> tuple[np.ndarray | None, int]:
    _keypoints, descriptors = _orb().detectAndCompute(_orb_image(stroke), None)
    if descriptors is None or len(descriptors) < 4:
        return None, 0
    return descriptors, int(len(descriptors))


_MATCHER = None


def keypoint_similarity(template: np.ndarray | None, candidate_stroke: np.ndarray) -> float | None:
    """Share of template keypoints with a distinctive match in the candidate (ratio test)."""
    global _MATCHER
    if template is None or len(template) < 4:
        return None
    candidate, count = orb_descriptors(candidate_stroke)
    if candidate is None or count < 2:
        return 0.0
    if _MATCHER is None:
        _MATCHER = cv2.BFMatcher(cv2.NORM_HAMMING)
    pairs = _MATCHER.knnMatch(template, candidate, k=2)
    good = 0
    for pair in pairs:
        if len(pair) == 1 and pair[0].distance < 40:
            good += 1
        elif len(pair) == 2 and pair[0].distance < 0.8 * pair[1].distance and pair[0].distance < 50:
            good += 1
    return min(1.0, good / max(8.0, float(len(template))))


# ---------------------------------------------------------------------------
# Contour coverage (symmetric chamfer on binary strokes)
# ---------------------------------------------------------------------------
def contour_coverage(
    template_weights: np.ndarray,
    candidate_binary: np.ndarray,
    tolerance: float,
) -> tuple[float, float, float]:
    """Weighted (recall, precision, F1) of template strokes in the candidate and back.

    ``template_weights`` is the per-pixel weight map of the posed template
    (zero off-stroke). The candidate's own long straight runs are weighted the
    same way, so shared wall faces neither make nor break a match.
    """
    if template_weights.shape != candidate_binary.shape:
        return 0.0, 0.0, 0.0
    template_binary = (template_weights > 0).astype(np.uint8)
    candidate_binary = (candidate_binary > 0).astype(np.uint8)
    if template_binary.sum() == 0 or candidate_binary.sum() == 0:
        return 0.0, 0.0, 0.0
    candidate_weights = saliency_weights(candidate_binary)
    dist_c = cv2.distanceTransform((1 - candidate_binary).astype(np.uint8), cv2.DIST_L2, 3)
    dist_t = cv2.distanceTransform((1 - template_binary).astype(np.uint8), cv2.DIST_L2, 3)
    t_mask = template_binary > 0
    c_mask = candidate_binary > 0
    t_w = template_weights[t_mask]
    c_w = candidate_weights[c_mask]
    recall = float((t_w * (dist_c[t_mask] <= tolerance)).sum() / max(t_w.sum(), 1e-9))
    precision = float((c_w * (dist_t[c_mask] <= tolerance)).sum() / max(c_w.sum(), 1e-9))
    f1 = 2 * recall * precision / (recall + precision) if recall + precision else 0.0
    return recall, precision, f1


def descriptor_json(example: Example) -> str:
    return json.dumps(example.to_dict(), sort_keys=True)
