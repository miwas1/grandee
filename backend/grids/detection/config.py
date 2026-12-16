"""Configurable thresholds and weights for grid detection.

Every number here is a *heuristic* tuning knob. Scores produced with these
weights rank candidates; they are **not calibrated probabilities**, and the
API/UI call them "scores" for that reason.

Distances are expressed as fractions of the page diagonal unless the name says
otherwise, so the same settings work for A4 sketches and A0 sheets.

Override globally with ``settings.GRANDEE_GRID_DETECTION`` (a dict with any of
these keys) or per run through the detection API's ``config`` field.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields


@dataclass
class ScoreWeights:
    # Positive evidence
    bubble: float = 0.30
    label: float = 0.18
    pattern: float = 0.12
    continuity: float = 0.08
    parallel: float = 0.08
    extension: float = 0.10
    crossing: float = 0.08
    stroke: float = 0.06
    # Negative evidence (subtracted)
    dimension_penalty: float = 0.45
    wall_penalty: float = 0.30
    border_penalty: float = 0.60
    leader_penalty: float = 0.30
    section_penalty: float = 0.45
    table_penalty: float = 0.40
    short_penalty: float = 0.35


@dataclass
class GridDetectionConfig:
    # --- classification thresholds (score, not probability) -------------
    accept_score: float = 0.55
    review_score: float = 0.33  # between review and accept => "uncertain"
    # A line without any associated label can never be auto-accepted.
    require_label_to_accept: bool = True

    # --- extraction --------------------------------------------------------
    extraction_mode: str = "auto"  # auto | vector | raster
    raster_dpi: int = 200
    raster_max_pixels: int = 40_000_000
    # Treat a page as scanned when images cover this much of it and there is
    # little vector line work.
    raster_image_coverage: float = 0.5
    raster_min_vector_segments: int = 40
    raster_methods: tuple[str, ...] = ("lsd", "hough", "morph")
    adaptive_block_px: int = 31
    adaptive_c: int = 12
    ocr_enabled: bool = True
    # OCR'd labels below this engine confidence can be proposed but never
    # auto-accepted.
    ocr_accept_confidence: float = 0.6
    # An OCR'd label is auto-accepted only when bubbles at both ends were read
    # and agree; a single reading goes to review.
    ocr_require_corroboration: bool = True
    # Raster lines closer than this (pixels) are the same stroke.
    raster_collinear_px: float = 6.0

    # --- line grouping -----------------------------------------------------
    min_segment_length: float = 0.004  # pieces shorter than this are ignored
    orientation_bin_deg: float = 1.0
    orientation_peak_min_share: float = 0.04  # share of total line length
    orientation_tolerance_deg: float = 2.0
    collinear_offset_pt: float = 0.4  # vector lines closer than this are one stroke
    merge_gap: float = 0.008  # dash-sized gaps, always bridged
    meaningful_gap: float = 0.12  # interruptions up to this are bridged and recorded; larger split
    substantial_run: float = 0.03  # both sides of an interruption must be at least this long
    min_axis_length: float = 0.025  # merged candidate must be at least this long ...
    min_axis_length_pt: float = 40.0  # ... and at least this many points

    # --- labels and bubbles -----------------------------------------------
    # Bubble sizes are set by drafting standards on paper, so they are in
    # points (1 pt = 0.353 mm), not relative to the sheet.
    bubble_min_radius_pt: float = 2.5
    bubble_max_radius_pt: float = 36.0
    label_max_chars: int = 4
    association_distance: float = 0.035  # bubble/label to line end, along line
    association_offset_bubbles: float = 1.2  # perpendicular, in bubble radii
    association_offset_text: float = 0.006  # perpendicular, free text labels

    # --- systems -----------------------------------------------------------
    intersection_tolerance: float = 0.01  # extension allowed when intersecting
    min_axes_per_family: int = 2

    weights: ScoreWeights = field(default_factory=ScoreWeights)

    @classmethod
    def from_overrides(cls, *layers: dict | None) -> "GridDetectionConfig":
        config = cls()
        known = {f.name for f in fields(cls)}
        weight_names = {f.name for f in fields(ScoreWeights)}
        for layer in layers:
            if not layer:
                continue
            for key, value in layer.items():
                if key == "weights" and isinstance(value, dict):
                    for wkey, wvalue in value.items():
                        if wkey not in weight_names:
                            raise ValueError(f"Unknown score weight: {wkey}")
                        setattr(config.weights, wkey, float(wvalue))
                    continue
                if key not in known:
                    raise ValueError(f"Unknown grid detection setting: {key}")
                current = getattr(config, key)
                if isinstance(current, bool):
                    value = bool(value)
                elif isinstance(current, int):
                    value = int(value)
                elif isinstance(current, float):
                    value = float(value)
                elif isinstance(current, tuple):
                    value = tuple(value)
                setattr(config, key, value)
        if config.extraction_mode not in ("auto", "vector", "raster"):
            raise ValueError("extraction_mode must be auto, vector or raster.")
        if not 0 <= config.review_score <= config.accept_score <= 1.5:
            raise ValueError("Thresholds must satisfy 0 <= review_score <= accept_score.")
        return config

    def to_dict(self) -> dict:
        data = asdict(self)
        data["raster_methods"] = list(self.raster_methods)
        return data
