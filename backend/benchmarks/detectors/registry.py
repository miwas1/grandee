"""Detector registry and combination presets."""
from __future__ import annotations

from .base import BaseDetector
from .detector_a import GeometricDoorDetector
from .detector_b import GeometricWindowDetector
from .detector_c import VectorSymbolMatcher
from .detector_d import RasterComputerVisionDetector
from .detector_e import TextAssistedDetector
from .detector_f import ClaudeAssistedDetector
from .detector_g import EnsembleDetector

_DETECTORS: dict[str, BaseDetector] = {
    "A": GeometricDoorDetector(),
    "B": GeometricWindowDetector(),
    "C": VectorSymbolMatcher(),
    "D": RasterComputerVisionDetector(),
    "E": TextAssistedDetector(),
    "F": ClaudeAssistedDetector(),
    "G": EnsembleDetector(),
}

DETECTOR_INFO = {
    "A": "Geometric door detection (vector arcs, leaves, hinges, walls)",
    "B": "Geometric window detection (vector parallel lines, frames, walls)",
    "C": "Vector symbol matching (normalised templates, spatial index)",
    "D": "Raster computer vision (tiles, Hough/LSD, arcs, templates)",
    "E": "Text-assisted detection (tags/keywords + geometry)",
    "F": "Claude-assisted detection (classification + visual experiments)",
    "G": "Ensemble fusion (evidence-based merging)",
}

# Development combinations to compare. Each entry is a list of base detector
# keys merged through G.
ENSEMBLE_COMBINATIONS = {
    "AB": ["A", "B"],
    "ABC": ["A", "B", "C"],
    "ABCD": ["A", "B", "C", "D"],
    "ABCDE": ["A", "B", "C", "D", "E"],
    "ABCDEF": ["A", "B", "C", "D", "E", "F"],
}


def get_detector(key: str) -> BaseDetector | None:
    return _DETECTORS.get(str(key).upper())


def detector_catalog() -> list[dict]:
    rows = []
    for key, detector in _DETECTORS.items():
        available, reason = detector.available()
        rows.append(
            {
                "key": key,
                "name": detector.name,
                "version": detector.version,
                "categories": list(detector.categories),
                "requires": list(detector.requires),
                "available": available,
                "unavailable_reason": reason,
                "description": DETECTOR_INFO[key],
            }
        )
    return rows
