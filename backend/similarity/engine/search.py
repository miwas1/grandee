"""Two-stage symbol similarity search on one page.

Stage 1 — proposals (expensive, cached per example and page)
    The example's stroke crop is turned into variants (rotation, mirroring,
    scale). Each variant is correlated with a downsampled stroke map of the
    page (normalised cross-correlation). Flat windows are masked out, local
    maxima are collected and merged across variants, and each survivor is
    re-located at full template resolution.

Stage 2 — verification (cheap, rerun whenever examples change)
    Every proposal is compared with every positive and negative example using
    raster correlation, contour coverage, vector geometry, relative
    arrangement, local keypoints and supporting text. A candidate's score is
    its best match to a positive example (nearest exemplar), reduced when it
    resembles a rejected example more than any positive one.

Scores are heuristic similarities in [0, 1], not probabilities. Stage 2 keeps
every candidate above a low floor so the display threshold can move freely
without rerunning either stage.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import asdict, dataclass, field

import cv2
import numpy as np

from .features import (
    Example,
    arrangement_features,
    arrangement_similarity,
    contour_coverage,
    keypoint_similarity,
)
from .raster import ENGINE_VERSION, PageImage, soften
from .vector import VectorPage, coverage_f, nearby_tags, symbol_geometry, tag_family, transform_points

ROTATION_MODES = ("none", "orthogonal", "any")

WEIGHTS = {
    "contour": 0.36,
    "raster": 0.30,
    "vector": 0.22,
    "arrangement": 0.07,
    "keypoints": 0.05,
}
INK_WEIGHT_MIN = 0.06
INK_WEIGHT_MAX = 0.45
NEGATIVE_MARGIN = 0.08
POSE_MARGIN = 0.12
NEGATIVE_STRENGTH = 0.9


class SearchError(ValueError):
    pass


@dataclass
class SearchOptions:
    rotation: str = "orthogonal"
    rotation_step: float = 15.0
    mirror: bool = True
    scale_min: float = 0.9
    scale_max: float = 1.1
    scale_step: float = 0.05
    proposal_floor: float = 0.32
    coarse_floor: float = 0.28
    floor: float = 0.30
    max_proposals: int = 300
    use_vector: bool = True
    use_text: bool = True

    @classmethod
    def from_dict(cls, data: dict | None) -> "SearchOptions":
        data = dict(data or {})
        options = cls()
        for key, value in data.items():
            if hasattr(options, key) and value is not None:
                setattr(options, key, type(getattr(options, key))(value))
        options.validate()
        return options

    def validate(self) -> None:
        if self.rotation not in ROTATION_MODES:
            raise SearchError("Rotation must be none, orthogonal or any.")
        if not 5.0 <= self.rotation_step <= 90.0:
            raise SearchError("Rotation step must be between 5 and 90 degrees.")
        if not 0.5 <= self.scale_min <= self.scale_max <= 2.0:
            raise SearchError("Scale range must lie between 0.5 and 2.0, minimum first.")
        if not 0.01 <= self.scale_step <= 0.5:
            raise SearchError("Scale step must be between 0.01 and 0.5.")
        if not 0.0 <= self.floor <= 1.0:
            raise SearchError("The score floor must be between 0 and 1.")

    def to_dict(self) -> dict:
        return asdict(self)

    def rotations(self) -> list[float]:
        if self.rotation == "none":
            return [0.0]
        if self.rotation == "orthogonal":
            return [0.0, 90.0, 180.0, 270.0]
        count = max(1, int(round(360.0 / self.rotation_step)))
        return [round(i * 360.0 / count, 3) for i in range(count)]

    def scales(self) -> list[float]:
        values = []
        value = self.scale_min
        while value <= self.scale_max + 1e-9:
            values.append(round(value, 3))
            value += self.scale_step
        if 1.0 not in values and self.scale_min <= 1.0 <= self.scale_max:
            values.append(1.0)
        return sorted(set(values))

    def coarse_scales(self) -> list[float]:
        """Scales for the coarse pass, about 0.2 apart; refinement sweeps the rest.

        At coarse resolution a template is ~24 px, so a ±10 % scale error moves
        its edges by about one pixel of an already blurred image.
        """
        low, high = self.scale_min, self.scale_max
        if high - low <= 0.25:
            return [round(min(max(1.0, low), high), 3)]
        count = int(math.ceil((high - low) / 0.2)) + 1
        return sorted({round(low + i * (high - low) / (count - 1), 3) for i in range(count)})

    def proposal_key(self) -> str:
        """Hash of only the options that change stage-1 proposals."""
        payload = {
            "engine": ENGINE_VERSION,
            "rotations": self.rotations(),
            "mirror": self.mirror,
            "scales": self.scales(),
            "proposal_floor": self.proposal_floor,
            "coarse_floor": self.coarse_floor,
            "max_proposals": self.max_proposals,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]


@dataclass
class Variant:
    rotation: float
    mirrored: bool
    scale: float
    image: np.ndarray  # weighted stroke, for correlation
    weights: np.ndarray  # per-pixel stroke weights, for contour coverage
    mask: np.ndarray | None = None
    factor: np.ndarray | None = None  # posed attenuation map (full resolution only)
    ink: np.ndarray | None = None  # posed raw-ink crop (full resolution only)

    @property
    def size(self) -> tuple[int, int]:
        return int(self.image.shape[1]), int(self.image.shape[0])


@dataclass
class Proposal:
    bbox: list[float]
    rotation: float
    mirrored: bool
    scale: float
    cc: float
    example_id: str
    coarse: float = 0.0

    def to_dict(self) -> dict:
        return {
            "bbox": [round(v, 6) for v in self.bbox],
            "rotation": self.rotation,
            "mirrored": self.mirrored,
            "scale": self.scale,
            "cc": round(self.cc, 4),
            "example_id": self.example_id,
            "coarse": round(self.coarse, 4),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Proposal":
        return cls(
            bbox=[float(v) for v in data["bbox"]],
            rotation=float(data["rotation"]),
            mirrored=bool(data["mirrored"]),
            scale=float(data["scale"]),
            cc=float(data["cc"]),
            example_id=str(data.get("example_id", "")),
            coarse=float(data.get("coarse", 0.0)),
        )


@dataclass
class Match:
    bbox: list[float]
    rotation: float
    mirrored: bool
    scale: float
    score: float
    positive_score: float
    components: dict
    flags: list[str] = field(default_factory=list)
    example_id: str = ""
    negative_id: str = ""
    negative_score: float = 0.0
    tags: list[str] = field(default_factory=list)

    @property
    def centre(self) -> list[float]:
        return [round((self.bbox[0] + self.bbox[2]) / 2, 6), round((self.bbox[1] + self.bbox[3]) / 2, 6)]

    def to_dict(self) -> dict:
        return {
            "bbox": [round(v, 6) for v in self.bbox],
            "centre": self.centre,
            "rotation": self.rotation,
            "mirrored": self.mirrored,
            "scale": self.scale,
            "score": round(self.score, 4),
            "positive_score": round(self.positive_score, 4),
            "components": {k: (None if v is None else round(float(v), 4)) for k, v in self.components.items()},
            "flags": list(self.flags),
            "example_id": self.example_id,
            "negative_id": self.negative_id,
            "negative_score": round(self.negative_score, 4),
            "tags": list(self.tags),
        }


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------
def bbox_iou(a: list[float], b: list[float]) -> float:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    if inter <= 0:
        return 0.0
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def same_symbol(a: list[float], b: list[float], iou: float = 0.3) -> bool:
    """Two boxes describe one physical symbol (overlap, or one centred inside the other)."""
    if bbox_iou(a, b) >= iou:
        return True
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    small, large = (a, b) if area_a <= area_b else (b, a)
    cx, cy = (small[0] + small[2]) / 2, (small[1] + small[3]) / 2
    inside = large[0] <= cx <= large[2] and large[1] <= cy <= large[3]
    return inside and min(area_a, area_b) / max(area_a, area_b, 1e-12) >= 0.45


def _transform(image: np.ndarray, rotation: float, mirrored: bool, scale: float, interpolation=cv2.INTER_AREA) -> tuple[np.ndarray, np.ndarray | None]:
    """Mirror, scale, then rotate counter-clockwise (as displayed, page y up)."""
    out = cv2.flip(image, 1) if mirrored else image
    if scale != 1.0:
        h, w = out.shape
        out = cv2.resize(out, (max(2, int(round(w * scale))), max(2, int(round(h * scale)))), interpolation=interpolation)
    quarter = rotation / 90.0
    if abs(quarter - round(quarter)) < 1e-6:
        return np.ascontiguousarray(np.rot90(out, int(round(quarter)) % 4)), None
    h, w = out.shape
    theta = math.radians(rotation)
    nw = int(math.ceil(abs(w * math.cos(theta)) + abs(h * math.sin(theta))))
    nh = int(math.ceil(abs(w * math.sin(theta)) + abs(h * math.cos(theta))))
    matrix = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), rotation, 1.0)
    matrix[0, 2] += nw / 2.0 - w / 2.0
    matrix[1, 2] += nh / 2.0 - h / 2.0
    rotated = cv2.warpAffine(out, matrix, (nw, nh), flags=cv2.INTER_LINEAR, borderValue=0)
    mask = cv2.warpAffine(np.ones_like(out, dtype=np.float32), matrix, (nw, nh), flags=cv2.INTER_NEAREST, borderValue=0)
    return rotated, mask


def make_variant(example: Example, rotation: float, mirrored: bool, scale: float, factor: float = 1.0) -> Variant:
    weighted = example.weighted_stroke()
    weights = example.weights()
    if factor < 0.999:
        h, w = weighted.shape
        size = (max(3, int(round(w * factor))), max(3, int(round(h * factor))))
        weighted = cv2.resize(weighted, size, interpolation=cv2.INTER_AREA)
        weights = cv2.resize(weights, size, interpolation=cv2.INTER_NEAREST)
    image, mask = _transform(weighted, rotation, mirrored, scale)
    posed_weights, _mask = _transform(weights, rotation, mirrored, scale, cv2.INTER_NEAREST)
    attenuation = None
    posed_ink = None
    if factor >= 0.999:
        image = soften(image)
        posed_factor, _mask = _transform(example.attenuation(), rotation, mirrored, scale, cv2.INTER_NEAREST)
        attenuation = posed_factor.astype(np.float32)
        if example.ink is not None:
            posed_ink = _transform(example.ink, rotation, mirrored, scale)[0].astype(np.float32)
    return Variant(rotation, mirrored, scale, image.astype(np.float32), posed_weights.astype(np.float32), mask, attenuation, posed_ink)


def build_variants(example: Example, rotations, mirrors, scales, factor: float = 1.0) -> list[Variant]:
    """All requested transforms, dropping ones that duplicate another (symmetric symbols)."""
    variants: list[Variant] = []
    for scale in scales:
        group: list[Variant] = []
        for mirrored in mirrors:
            for rotation in rotations:
                candidate = make_variant(example, rotation, mirrored, scale, factor)
                if candidate.image.shape[0] < 3 or candidate.image.shape[1] < 3:
                    continue
                if candidate.mask is None and any(
                    v.mask is None and v.image.shape == candidate.image.shape and _near_identical(v.image, candidate.image)
                    for v in group
                ):
                    continue
                group.append(candidate)
        variants.extend(group)
    return variants


def _near_identical(a: np.ndarray, b: np.ndarray) -> bool:
    if float(a.std()) < 1e-6 or float(b.std()) < 1e-6:
        return False
    return float(cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0]) > 0.97


def _local_match(window: np.ndarray, variant: Variant) -> tuple[float, tuple[int, int]] | None:
    """Best normalised correlation of a variant inside a small window."""
    vw, vh = variant.size
    if window.shape[0] < vh or window.shape[1] < vw:
        return None
    if float(window.max()) - float(window.min()) < 1e-4:
        return None
    if variant.mask is not None:
        result = cv2.matchTemplate(window, variant.image, cv2.TM_CCOEFF_NORMED, mask=variant.mask)
    else:
        result = cv2.matchTemplate(window, variant.image, cv2.TM_CCOEFF_NORMED)
    result[~np.isfinite(result)] = -1.0
    _min, value, _minloc, loc = cv2.minMaxLoc(result)
    return float(value), (int(loc[0]), int(loc[1]))


def _correlate(image: np.ndarray, variant: Variant) -> np.ndarray:
    """Normalised cross-correlation with flat or implausible windows suppressed."""
    template = variant.image
    th, tw = template.shape
    if image.shape[0] < th or image.shape[1] < tw:
        return np.zeros((0, 0), np.float32)
    if variant.mask is not None:
        result = cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED, mask=variant.mask)
    else:
        result = cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED)
    mean = cv2.boxFilter(image, -1, (tw, th), normalize=True, borderType=cv2.BORDER_CONSTANT)
    oy, ox = th // 2, tw // 2
    mean = mean[oy:oy + result.shape[0], ox:ox + result.shape[1]]
    t_mean = float(template.mean()) or 1e-6
    sq = cv2.boxFilter(image * image, -1, (tw, th), normalize=True, borderType=cv2.BORDER_CONSTANT)
    var = sq[oy:oy + result.shape[0], ox:ox + result.shape[1]] - mean * mean
    t_var = float(template.var()) or 1e-6
    invalid = (~np.isfinite(result)) | (var < 0.15 * t_var) | (mean < 0.35 * t_mean) | (mean > 3.0 * t_mean)
    result[invalid] = 0.0
    return result


def _peaks(result: np.ndarray, threshold: float, window: int, limit: int) -> list[tuple[float, int, int]]:
    if result.size == 0:
        return []
    window = max(3, window | 1)
    dilated = cv2.dilate(result, np.ones((window, window), np.uint8))
    ys, xs = np.nonzero((result >= dilated) & (result >= threshold))
    if len(xs) == 0:
        return []
    values = result[ys, xs]
    order = np.argsort(-values)[: limit * 2]
    return [(float(values[i]), int(xs[i]), int(ys[i])) for i in order]


def _overlap_matrix(box: np.ndarray, boxes: np.ndarray, iou: float) -> np.ndarray:
    """Vectorised :func:`same_symbol` of one box against many."""
    if len(boxes) == 0:
        return np.zeros(0, dtype=bool)
    x0 = np.maximum(box[0], boxes[:, 0])
    y0 = np.maximum(box[1], boxes[:, 1])
    x1 = np.minimum(box[2], boxes[:, 2])
    y1 = np.minimum(box[3], boxes[:, 3])
    inter = np.clip(x1 - x0, 0, None) * np.clip(y1 - y0, 0, None)
    area = (box[2] - box[0]) * (box[3] - box[1])
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    union = area + areas - inter
    overlap = np.where(union > 0, inter / np.maximum(union, 1e-12), 0.0) >= iou
    # Small box centred inside a larger one of comparable size.
    small_is_box = area <= areas
    sx = np.where(small_is_box, (box[0] + box[2]) / 2, (boxes[:, 0] + boxes[:, 2]) / 2)
    sy = np.where(small_is_box, (box[1] + box[3]) / 2, (boxes[:, 1] + boxes[:, 3]) / 2)
    lx0 = np.where(small_is_box, boxes[:, 0], box[0])
    ly0 = np.where(small_is_box, boxes[:, 1], box[1])
    lx1 = np.where(small_is_box, boxes[:, 2], box[2])
    ly1 = np.where(small_is_box, boxes[:, 3], box[3])
    inside = (lx0 <= sx) & (sx <= lx1) & (ly0 <= sy) & (sy <= ly1)
    ratio = np.minimum(area, areas) / np.maximum(np.maximum(area, areas), 1e-12)
    return overlap | (inside & (ratio >= 0.45))


def _nms(items: list, key_box, key_score, iou: float = 0.35) -> list:
    """Greedy suppression; boxes are (x0, y0, x1, y1) in any consistent unit."""
    if not items:
        return []
    order = sorted(range(len(items)), key=lambda i: -key_score(items[i]))
    boxes = np.array([key_box(items[i]) for i in order], dtype=np.float64)
    alive = np.ones(len(order), dtype=bool)
    kept: list = []
    for position in range(len(order)):
        if not alive[position]:
            continue
        kept.append(items[order[position]])
        rest = slice(position + 1, None)
        alive[rest] &= ~_overlap_matrix(boxes[position], boxes[rest], iou)
    return kept


# ---------------------------------------------------------------------------
# Stage 1: proposals
# ---------------------------------------------------------------------------
def _shrink(px: float, py: float, vw: float, vh: float, context: int, scale: float) -> tuple[float, float, float, float]:
    """Footprint of a posed (context-padded) template -> symbol box in pixels."""
    m = int(round(context * scale))
    m = min(m, int(vw // 3), int(vh // 3))
    return px + m, py + m, px + vw - m, py + vh - m


def coarse_factor(example: Example) -> float:
    long_px = max(example.stroke.shape)
    return 1.0 if long_px <= 30 else max(0.25, min(1.0, 24.0 / long_px))


def propose(page: PageImage, example: Example, options: SearchOptions, region: list[float] | None = None) -> tuple[list[Proposal], dict]:
    """Candidate locations for one example on one page (at the example's DPI)."""
    if abs(page.dpi - example.dpi) > 0.5:
        raise SearchError("Page and example must be rendered at the same resolution.")
    started = time.perf_counter()
    stroke = page.stroke()
    height, width = stroke.shape
    long_px = max(example.stroke.shape)
    factor = coarse_factor(example)
    r0, r1, c0, c1 = 0, height, 0, width
    if region is not None:
        rc0, rr0, rc1, rr1 = page.norm_to_px(region)
        margin = int(long_px * options.scale_max)
        c0, r0 = max(0, rc0 - margin), max(0, rr0 - margin)
        c1, r1 = min(width, rc1 + margin), min(height, rr1 + margin)
    rotations = options.rotations()
    mirrors = [False, True] if options.mirror else [False]
    coarse_image = page.coarse(factor)
    cr0, cr1 = int(r0 * factor), int(math.ceil(r1 * factor))
    cc0, cc1 = int(c0 * factor), int(math.ceil(c1 * factor))
    coarse_view = np.ascontiguousarray(coarse_image[cr0:cr1, cc0:cc1])
    coarse_variants = build_variants(example, rotations, mirrors, options.coarse_scales(), factor)
    peaks: list[tuple[float, list[float], Variant]] = []
    floor = options.coarse_floor if factor < 1.0 else options.proposal_floor
    for variant in coarse_variants:
        result = _correlate(coarse_view, variant)
        vw, vh = variant.size
        for score, x, y in _peaks(result, floor, int(min(vw, vh) * 0.5), options.max_proposals):
            peaks.append((score, [x, y, x + vw, y + vh], variant))
    coarse_s = time.perf_counter() - started
    clusters = _nms(peaks, lambda p: p[1], lambda p: p[0], 0.4)[: options.max_proposals]
    # Poses that scored within POSE_MARGIN of each cluster's winner are all
    # re-tested at full resolution (coarse correlation can prefer the wrong one).
    pose_sets: list[dict] = []
    if peaks:
        all_boxes = np.array([p[1] for p in peaks], dtype=np.float64)
        all_scores = np.array([p[0] for p in peaks], dtype=np.float64)
    for score, box, _variant in clusters:
        near = _overlap_matrix(np.array(box, dtype=np.float64), all_boxes, 0.4) & (all_scores >= score - POSE_MARGIN)
        competitive: dict[tuple, tuple[float, float]] = {}
        for index in np.nonzero(near)[0]:
            s2, _b2, v = peaks[int(index)]
            key = (v.rotation, v.mirrored)
            if key not in competitive or s2 > competitive[key][0]:
                competitive[key] = (s2, v.scale)
        pose_sets.append({key: value[1] for key, value in competitive.items()})
    peaks = clusters
    if factor >= 0.999:
        proposals = [
            Proposal(
                bbox=page.px_to_norm(*_shrink(c0 + box[0], r0 + box[1], box[2] - box[0], box[3] - box[1], example.context_px, variant.scale)),
                rotation=variant.rotation,
                mirrored=variant.mirrored,
                scale=variant.scale,
                cc=score,
                example_id=example.example_id,
            )
            for score, box, variant in peaks
        ]
    else:
        proposals = _refine(page, example, options, peaks, factor, (r0, c0), pose_sets)
    proposals = _nms(proposals, lambda p: p.bbox, lambda p: p.cc, 0.35)[: options.max_proposals]
    return proposals, {
        "coarse_factor": round(factor, 3),
        "coarse_variants": len(coarse_variants),
        "coarse_peaks": len(peaks),
        "proposals": len(proposals),
        "coarse_s": round(coarse_s, 3),
        "total_s": round(time.perf_counter() - started, 3),
    }


def _refine(page: PageImage, example: Example, options: SearchOptions, peaks, factor: float, origin: tuple[int, int], pose_sets: list[dict] | None = None) -> list[Proposal]:
    """Re-locate coarse peaks at full template resolution (pose kept, scale refined)."""
    stroke = page.soft()
    height, width = stroke.shape
    r_origin, c_origin = origin
    fine_scales = options.scales()
    cache: dict[tuple, Variant] = {}

    def variant_for(rotation: float, mirrored: bool, scale: float) -> Variant:
        key = (rotation, mirrored, scale)
        if key not in cache:
            cache[key] = make_variant(example, rotation, mirrored, scale)
        return cache[key]

    margin = max(int(math.ceil(1.5 / factor)) + 2, int(0.3 * max(example.stroke.shape)))
    all_poses = [(r, m) for m in ([False, True] if options.mirror else [False]) for r in options.rotations()]
    proposals: list[Proposal] = []
    for index, (coarse_score, box, variant) in enumerate(peaks):
        poses = pose_sets[index] if pose_sets else {pose: variant.scale for pose in all_poses}
        # Centre of the coarse hit in full-resolution pixels; every pose is
        # re-tested there because coarse correlation can prefer the wrong one.
        cx = c_origin + (box[0] + box[2]) / 2.0 / factor
        cy = r_origin + (box[1] + box[3]) / 2.0 / factor
        def attempt(rotation: float, mirrored: bool, scale: float):
            fv = variant_for(rotation, mirrored, scale)
            vw, vh = fv.size
            ax0 = int(max(0, round(cx - vw / 2.0) - margin))
            ay0 = int(max(0, round(cy - vh / 2.0) - margin))
            ax1 = int(min(width, ax0 + vw + 2 * margin))
            ay1 = int(min(height, ay0 + vh + 2 * margin))
            found = _local_match(stroke[ay0:ay1, ax0:ax1], fv)
            if found is None:
                return None
            value, loc = found
            return (value, ax0 + loc[0], ay0 + loc[1], vw, vh, rotation, mirrored, scale)

        # Each competitive pose at its own best coarse scale, then a scale
        # sweep for the two strongest poses.
        tried = []
        for (rotation, mirrored), coarse_scale in poses.items():
            start = min(fine_scales, key=lambda value: abs(value - coarse_scale))
            found = attempt(rotation, mirrored, start)
            if found is not None:
                tried.append(found)
        tried.sort(key=lambda row: -row[0])
        best = tried[0] if tried else None
        for seed in tried[:2]:
            for scale in fine_scales:
                if scale == seed[7] or abs(scale - seed[7]) > max(0.13, options.scale_step) + 1e-9:
                    continue
                found = attempt(seed[5], seed[6], scale)
                if found is not None and found[0] > best[0]:
                    best = found
        if best is None or best[0] < options.proposal_floor:
            continue
        value, px, py, vw, vh, rotation, mirrored, scale = best
        proposals.append(
            Proposal(
                bbox=page.px_to_norm(*_shrink(px, py, vw, vh, example.context_px, scale)),
                rotation=rotation,
                mirrored=mirrored,
                scale=scale,
                cc=value,
                example_id=example.example_id,
                coarse=coarse_score,
            )
        )
    return proposals


# ---------------------------------------------------------------------------
# Stage 2: verification and scoring
# ---------------------------------------------------------------------------
class _PoseCache:
    """Posed variants of one example, built on demand during verification."""

    def __init__(self, example: Example, options: SearchOptions):
        self.example = example
        self.options = options
        self.scales = options.scales()
        self.dihedral = [(r, m) for m in ([False, True] if options.mirror else [False]) for r in options.rotations()]
        self._items: dict[tuple, Variant] = {}

    def get(self, rotation: float, mirrored: bool, scale: float) -> Variant:
        key = (rotation, mirrored, scale)
        if key not in self._items:
            self._items[key] = make_variant(self.example, rotation, mirrored, scale)
        return self._items[key]

    def nearest_scales(self, scale: float, count: int = 3) -> list[float]:
        return sorted(self.scales, key=lambda s: abs(s - scale))[:count]

    def candidate_poses(self, box_size: tuple[int, int], hint: tuple | None) -> list[tuple[float, bool, float]]:
        """Poses worth testing for a candidate box (the proposing pose if known)."""
        cw, ch = box_size[0] + 2 * self.example.context_px, box_size[1] + 2 * self.example.context_px
        ew, eh = self.example.stroke.shape[1], self.example.stroke.shape[0]
        poses = []
        if hint is not None:
            rotation, mirrored, scale = hint
            for s in self.nearest_scales(scale, 3):
                poses.append((rotation, mirrored, s))
        for rotation, mirrored in self.dihedral:
            quarter = int(round(rotation / 90.0)) % 2
            if abs(rotation / 90.0 - round(rotation / 90.0)) > 1e-6:
                rw, rh = ew, eh  # free rotation: footprint check is loose
            else:
                rw, rh = (eh, ew) if quarter else (ew, eh)
            estimate = math.sqrt((cw / max(rw, 1)) * (ch / max(rh, 1)))
            if not 0.6 <= estimate <= 1.6:
                continue
            for s in self.nearest_scales(estimate, 1):
                if (rotation, mirrored, s) not in poses:
                    poses.append((rotation, mirrored, s))
        return poses


def _score_against(
    cand_pad: np.ndarray,
    cand_bin_pad: np.ndarray,
    poses: _PoseCache,
    box_size: tuple[int, int],
    geometry_for,
    arrangement: np.ndarray,
    tight: np.ndarray,
    hint: tuple | None = None,
    full: bool = True,
    origin: tuple[int, int] = (0, 0),
    cand_stroke_pad: np.ndarray | None = None,
    cand_ink_pad: np.ndarray | None = None,
) -> tuple[float, dict, tuple, tuple] | None:
    """Score one candidate window against one example.

    ``geometry_for(px_box)`` returns (geometry, extent) for a page-pixel box,
    or (None, None) without vector content; each tested pose is compared at
    the box it actually occupies in the window.
    """
    ranked = []
    for rotation, mirrored, scale in poses.candidate_poses(box_size, hint):
        variant = poses.get(rotation, mirrored, scale)
        found = _local_match(cand_pad, variant)
        if found is None:
            continue
        loc = found[1]
        vw, vh = variant.size
        # Rank by the symmetric (attenuated) correlation, which is exactly 1.0
        # for an identical symbol in the identical pose.
        wcc = _weighted_correlation(variant, cand_pad[loc[1]:loc[1] + vh, loc[0]:loc[0] + vw])
        ranked.append((wcc, variant, loc))
    if not ranked:
        return None
    ranked.sort(key=lambda row: -row[0])
    example = poses.example
    use_vector = example.geometry is not None and geometry_for is not None
    # Best scale per distinct pose; with vector geometry every pose is
    # checked (symbols that are nearly symmetric fool correlation alone).
    distinct: dict[tuple, tuple] = {}
    for row in ranked:
        key = (row[1].rotation, row[1].mirrored)
        if key not in distinct:
            distinct[key] = row
    shortlist = list(distinct.values())[: (8 if use_vector else 3)]
    best = None
    for cc, variant, loc in shortlist:
        vw, vh = variant.size
        window = cand_bin_pad[loc[1]:loc[1] + vh, loc[0]:loc[0] + vw]
        if variant.mask is not None:
            window = window * (variant.mask > 0).astype(np.uint8)
        tolerance = max(1.5, 0.035 * math.hypot(vw, vh))
        recall, precision, f1 = contour_coverage(variant.weights, window, tolerance)
        shrunk = _shrink(origin[0] + loc[0], origin[1] + loc[1], vw, vh, example.context_px, variant.scale)
        px_box = tuple(int(round(v)) for v in shrunk)
        vector_f = None
        if use_vector:
            geometry, extent = geometry_for(px_box)
            if geometry is not None:
                moved = transform_points(example.geometry.points, variant.rotation, variant.mirrored)
                vector_f = coverage_f(moved, geometry.points, b_extent=extent)[2]
        quick = fuse({"contour": f1, "raster": cc, "vector": vector_f})
        if best is None or quick > best[0]:
            best = (quick, variant, cc, recall, precision, f1, vector_f, px_box, loc)
    _quick, variant, cc, recall, precision, f1, vector_f, px_box, loc = best
    vw, vh = variant.size
    pose_binary = cand_bin_pad[loc[1]:loc[1] + vh, loc[0]:loc[0] + vw]
    pose_stroke = cand_stroke_pad[loc[1]:loc[1] + vh, loc[0]:loc[0] + vw] if cand_stroke_pad is not None else tight
    pose_geometry = geometry_for(px_box)[0] if geometry_for is not None else None
    arrangement = arrangement_features(pose_binary, pose_geometry) if pose_binary.sum() >= 6 else arrangement
    components: dict = {"raster": max(0.0, cc), "contour": f1, "recall": recall, "precision": precision}
    ink_weight = None
    if variant.ink is not None and cand_ink_pad is not None:
        window_ink = cand_ink_pad[loc[1]:loc[1] + vh, loc[0]:loc[0] + vw]
        components["ink"] = _pearson(variant.ink, window_ink, variant.mask)
        # Fill pattern matters when the symbol sits in solid poche (windows,
        # filled frames); for line-drawn doors it is a minor cue.
        ink_weight = INK_WEIGHT_MIN + (INK_WEIGHT_MAX - INK_WEIGHT_MIN) * min(1.0, example.solid_fraction / 0.2)
    arrangement_score = arrangement_similarity(example.arrangement, arrangement)
    components["arrangement"] = None if arrangement_score is None else max(0.0, (arrangement_score - 0.5) / 0.5)
    components["keypoints"] = keypoint_similarity(example.orb, pose_stroke) if full else None
    components["vector"] = vector_f
    weights = {"ink": ink_weight} if ink_weight is not None else None
    return fuse(components, weights), components, (variant.rotation, variant.mirrored, variant.scale), px_box


def _weighted_correlation(variant: Variant, window: np.ndarray) -> float:
    """Correlation of template and window after the same saliency attenuation.

    The template's generic straight runs were attenuated when it was built;
    the window is attenuated at the same pixels, so an exact copy scores 1.0
    while differing wall context costs little and arcs/leaves dominate.
    """
    template = variant.image
    if window.shape != template.shape:
        return 0.0
    candidate = window * variant.factor if variant.factor is not None else window
    t = template.astype(np.float64)
    c = candidate.astype(np.float64)
    if variant.mask is not None:
        keep = variant.mask > 0
        t, c = t[keep], c[keep]
    t = t - t.mean()
    c = c - c.mean()
    denominator = math.sqrt(float((t * t).sum()) * float((c * c).sum()))
    if denominator <= 1e-12:
        return 0.0
    return float(max(0.0, (t * c).sum() / denominator))


def _symbol_extent(vector: VectorPage, bbox: list[float]) -> tuple[float, float]:
    box = vector.box_pt(bbox)
    diag = max(math.hypot(box[2] - box[0], box[3] - box[1]), 1e-6)
    return ((box[2] - box[0]) / 2 / diag, (box[3] - box[1]) / 2 / diag)


def _pearson(a: np.ndarray, b: np.ndarray, mask: np.ndarray | None = None) -> float:
    if a.shape != b.shape:
        return 0.0
    x = a.astype(np.float64)
    y = b.astype(np.float64)
    if mask is not None:
        keep = mask > 0
        x, y = x[keep], y[keep]
    x = x - x.mean()
    y = y - y.mean()
    denominator = math.sqrt(float((x * x).sum()) * float((y * y).sum()))
    return float(max(0.0, (x * y).sum() / denominator)) if denominator > 1e-12 else 0.0


def fuse(components: dict, extra_weights: dict | None = None) -> float:
    total = 0.0
    weight = 0.0
    table = {**WEIGHTS, **(extra_weights or {})}
    for key, value in table.items():
        component = components.get(key)
        if component is None:
            continue
        total += value * float(component)
        weight += value
    return total / weight if weight else 0.0


def _text_adjust(score: float, template_tags: list[str], candidate_tags: list[str]) -> tuple[float, float | None, list[str]]:
    if not template_tags or not candidate_tags:
        return score, None, []
    if set(template_tags) & set(candidate_tags):
        return min(1.0, score + 0.06), 1.0, ["same_tag"]
    families = {tag_family(t) for t in template_tags}
    if any(tag_family(t) in families for t in candidate_tags):
        return score * 0.75, 0.0, ["different_tag"]
    return score, None, []


def verify(
    page: PageImage,
    proposals: list[Proposal],
    positives: list[Example],
    negatives: list[Example],
    options: SearchOptions,
    vector: VectorPage | None = None,
) -> tuple[list[Match], dict]:
    started = time.perf_counter()
    if not positives:
        raise SearchError("A search needs at least one positive example.")
    stroke = page.stroke()
    soft = page.soft()
    ink = page.ink()
    binary = page.binary()
    height, width = stroke.shape
    pos_caches = [_PoseCache(e, options) for e in positives]
    neg_caches = [_PoseCache(e, options) for e in negatives]
    template_tags = sorted({tag for e in positives for tag in e.tags}) if options.use_text else []
    max_context = max([e.context_px for e in [*positives, *negatives]] or [0])
    use_vector = options.use_vector and vector is not None and vector.is_vector
    merged = _nms(proposals, lambda p: p.bbox, lambda p: p.cc, 0.35)[: options.max_proposals]
    matches: list[Match] = []
    for proposal in merged:
        c0, r0, c1, r1 = page.norm_to_px(proposal.bbox)
        cw, ch = c1 - c0, r1 - r0
        if cw < 3 or ch < 3:
            continue
        pad = max(3, int(0.2 * max(cw, ch))) + int(math.ceil(max_context * options.scale_max))
        pr0, pc0 = max(0, r0 - pad), max(0, c0 - pad)
        pr1, pc1 = min(height, r1 + pad), min(width, c1 + pad)
        cand_pad = np.ascontiguousarray(soft[pr0:pr1, pc0:pc1])
        cand_bin_pad = binary[pr0:pr1, pc0:pc1]
        cand_stroke = stroke[pr0:pr1, pc0:pc1]
        cand_ink = ink[pr0:pr1, pc0:pc1]
        tight = stroke[r0:r1, c0:c1]
        tight_bin = binary[r0:r1, c0:c1]
        if tight_bin.sum() < 6:
            continue
        geometry_for = None
        if use_vector:
            geometry_cache: dict = {}

            def geometry_for(px_box, _cache=geometry_cache):
                if px_box not in _cache:
                    box = page.px_to_norm(*px_box)
                    found = symbol_geometry(vector, box, margin=0.12)
                    _cache[px_box] = (found, _symbol_extent(vector, box) if found is not None else None)
                return _cache[px_box]

        arrangement = arrangement_features(tight_bin, None)
        best = None
        for cache in pos_caches:
            own = cache.example.example_id == proposal.example_id
            hint = (proposal.rotation, proposal.mirrored, proposal.scale) if own else None
            scored = _score_against(cand_pad, cand_bin_pad, cache, (cw, ch), geometry_for, arrangement, tight, hint, origin=(pc0, pr0), cand_stroke_pad=cand_stroke, cand_ink_pad=cand_ink)
            if scored is not None and (best is None or scored[0] > best[0]):
                best = (scored[0], scored[1], scored[2], cache.example.example_id, scored[3])
        if best is None:
            continue
        score, components, pose, example_id, px_box = best
        bbox = page.px_to_norm(*px_box)
        flags: list[str] = []
        candidate_tags = nearby_tags(vector, bbox) if (options.use_text and vector is not None and vector.is_vector) else []
        score, text_component, text_flags = _text_adjust(score, template_tags, candidate_tags)
        components["text"] = text_component
        flags += text_flags
        positive_score = score
        negative_score, negative_id = 0.0, ""
        for cache in neg_caches:
            scored = _score_against(cand_pad, cand_bin_pad, cache, (cw, ch), geometry_for, arrangement, tight, full=False, origin=(pc0, pr0), cand_ink_pad=cand_ink)
            if scored is None:
                continue
            # A rejected symbol carries its own tag: a D01 candidate is not
            # "like" a rejected D02 even though the drawn symbols are identical.
            neg_value, _component, _flags = _text_adjust(scored[0], cache.example.tags if options.use_text else [], candidate_tags)
            if neg_value > negative_score:
                negative_score, negative_id = neg_value, cache.example.example_id
        if negative_id and negative_score > positive_score - NEGATIVE_MARGIN:
            score = max(0.0, positive_score - NEGATIVE_STRENGTH * (negative_score - positive_score + NEGATIVE_MARGIN))
            flags.append("resembles_rejected")
        if score < options.floor:
            continue
        matches.append(
            Match(
                bbox=bbox,
                rotation=pose[0],
                mirrored=pose[1],
                scale=pose[2],
                score=score,
                positive_score=positive_score,
                components=components,
                flags=flags,
                example_id=example_id,
                negative_id=negative_id,
                negative_score=negative_score,
                tags=candidate_tags,
            )
        )
    matches = _nms(matches, lambda m: m.bbox, lambda m: m.score, 0.3)
    matches.sort(key=lambda m: -m.score)
    return matches, {
        "verified": len(merged),
        "matches": len(matches),
        "verify_s": round(time.perf_counter() - started, 3),
    }
