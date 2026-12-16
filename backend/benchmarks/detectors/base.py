"""Common detector interface and standardised candidate schema.

Every detector accepts a :class:`RegionContext` (one eligible plan region on
one PDF page) and returns a :class:`DetectorOutput` containing standardised
:class:`Candidate` objects. Coordinates in candidates are normalised fractions
of the **unrotated** page (origin bottom-left, same as markers, grid axes and
benchmark annotations). Detectors may work internally in PDF points or pixels
but must convert before returning candidates.
"""
from __future__ import annotations

import hashlib
import math
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


def stable_candidate_id(
    detector_key: str,
    document_sha256: str,
    page_number: int,
    region_id: str,
    category: str,
    bbox: list[float],
    index: int = 0,
) -> str:
    """Deterministic UUID for a candidate so re-runs keep stable IDs."""
    rounded = ",".join(f"{value:.4f}" for value in bbox)
    name = f"{detector_key}|{document_sha256}|{page_number}|{region_id}|{category}|{rounded}|{index}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"grandee-detection:{name}"))


@dataclass
class Candidate:
    candidate_id: str
    entity_category: str  # door | window
    proposed_subtype: str
    bbox: list[float]  # normalised [x0, y0, x1, y1]
    centre: list[float]  # normalised [x, y]
    orientation_deg: float | None
    source_document: str
    source_page: int
    source_region: dict
    supporting_primitives: list[dict] = field(default_factory=list)
    associated_text: list[dict] = field(default_factory=list)
    detection_method: str = ""
    raw_score: float = 0.0
    algorithm_version: str = ""
    supporting_evidence: dict = field(default_factory=dict)
    detector_key: str = ""
    source_document_sha256: str = ""
    opening_segment: list[list[float]] | None = None
    status: str = "candidate"

    def to_dict(self) -> dict:
        return {
            "candidate_id": self.candidate_id,
            "entity_category": self.entity_category,
            "proposed_subtype": self.proposed_subtype,
            "bbox": self.bbox,
            "centre": self.centre,
            "orientation_deg": self.orientation_deg,
            "source_document": self.source_document,
            "source_document_sha256": self.source_document_sha256,
            "source_page": self.source_page,
            "source_region": self.source_region,
            "supporting_primitives": self.supporting_primitives,
            "associated_text": self.associated_text,
            "detection_method": self.detection_method,
            "raw_score": round(float(self.raw_score), 6),
            "algorithm_version": self.algorithm_version,
            "supporting_evidence": self.supporting_evidence,
            "detector_key": self.detector_key,
            "opening_segment": self.opening_segment,
            "status": self.status,
        }


@dataclass
class DetectorOutput:
    detector_key: str
    algorithm_version: str
    candidates: list[Candidate] = field(default_factory=list)
    diagnostics: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)
    duration_s: float = 0.0
    memory: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "detector_key": self.detector_key,
            "algorithm_version": self.algorithm_version,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "diagnostics": self.diagnostics,
            "metadata": self.metadata,
            "duration_s": round(self.duration_s, 4),
            "memory": self.memory,
        }


class BaseDetector:
    """Interface implemented by every detection strategy."""

    key: str = "base"
    name: str = "Base detector"
    version: str = "0.1"
    categories: tuple[str, ...] = ("door", "window")
    requires: tuple[str, ...] = ("vector",)

    def available(self) -> tuple[bool, str]:
        return True, ""

    def detect(self, region: Any, options: dict | None = None) -> DetectorOutput:
        raise NotImplementedError

    def run(self, region: Any, options: dict | None = None) -> DetectorOutput:
        """Time and execute the detector, normalising metadata."""
        started = time.perf_counter()
        output = self.detect(region, options or {})
        output.detector_key = self.key
        output.algorithm_version = self.version
        output.duration_s = time.perf_counter() - started
        return output


def make_candidate(
    *,
    detector_key: str,
    algorithm_version: str,
    region: Any,
    category: str,
    subtype: str,
    bbox: list[float],
    orientation_deg: float | None = None,
    opening_segment: list[list[float]] | None = None,
    supporting_primitives: list[dict] | None = None,
    associated_text: list[dict] | None = None,
    raw_score: float = 0.0,
    supporting_evidence: dict | None = None,
    index: int = 0,
    method: str | None = None,
) -> Candidate:
    x0, y0, x1, y1 = [min(max(float(v), 0.0), 1.0) for v in bbox[:2]] + [
        min(max(float(v), 0.0), 1.0) for v in bbox[2:4]
    ]
    x0, x1 = min(x0, x1), max(x0, x1)
    y0, y1 = min(y0, y1), max(y0, y1)
    bbox = [round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6)]
    centre = [round((x0 + x1) / 2, 6), round((y0 + y1) / 2, 6)]
    candidate_id = stable_candidate_id(
        detector_key,
        getattr(region, "document_sha256", ""),
        int(getattr(region, "page_number", 0)),
        getattr(region, "region_id", ""),
        category,
        bbox,
        index,
    )
    return Candidate(
        candidate_id=candidate_id,
        entity_category=category,
        proposed_subtype=subtype,
        bbox=bbox,
        centre=centre,
        orientation_deg=(
            None if orientation_deg is None else round(float(orientation_deg) % 180.0, 3)
        ),
        source_document=getattr(region, "document_filename", ""),
        source_document_sha256=getattr(region, "document_sha256", ""),
        source_page=int(getattr(region, "page_number", 0)),
        source_region={
            "id": getattr(region, "region_id", ""),
            "bbox": list(getattr(region, "bbox_norm", [0, 0, 1, 1])),
        },
        supporting_primitives=supporting_primitives or [],
        associated_text=associated_text or [],
        detection_method=method or detector_key,
        raw_score=round(float(raw_score), 6),
        algorithm_version=algorithm_version,
        supporting_evidence=supporting_evidence or {},
        detector_key=detector_key,
        opening_segment=opening_segment,
    )


def primitive_record(kind: str, **values) -> dict:
    """Compact serialisable record for supporting primitive evidence."""
    record = {"type": kind}
    for key, value in values.items():
        if isinstance(value, float):
            record[key] = round(value, 4)
        elif isinstance(value, (list, tuple)):
            record[key] = [
                round(float(item), 4) if isinstance(item, (int, float)) else item for item in value
            ]
        else:
            record[key] = value
    return record


def angle_difference_deg(a: float | None, b: float | None) -> float:
    if a is None or b is None:
        return 90.0
    diff = abs(float(a) - float(b)) % 180.0
    return min(diff, 180.0 - diff)


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def euclidean(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])
