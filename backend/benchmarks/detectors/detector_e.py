"""Detector E — text-assisted detection (native PDF text + optional OCR).

Finds door/window tags and keywords on eligible floor-plan regions, then
requires nearby geometric evidence before emitting a candidate. A text label on
its own is never counted as a physical occurrence, and schedule/legend/
elevation pages are skipped.
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
from pathlib import Path

from .base import BaseDetector, Candidate, DetectorOutput, make_candidate
from .common import (
    DOOR_TAG_RE,
    DOOR_WORD_RE,
    WINDOW_TAG_RE,
    WINDOW_WORD_RE,
    normalise_curve_record,
    normalise_line_record,
)
from .geometry import bbox_from_points, bbox_union, point_distance

TAG_PATTERNS = [
    ("door", "tag", re.compile(r"(?<![A-Za-z])D\s?0?(\d{1,3})(?![0-9])")),
    ("window", "tag", re.compile(r"(?<![A-Za-z])W\s?0?(\d{1,3})(?![0-9])")),
]
WORD_PATTERNS = [
    ("door", re.compile(r"\b(door|doors|hinged\s+door|sliding\s+door|pocket\s+door)\b", re.I)),
    ("window", re.compile(r"\b(window|windows|casement|fixed\s+window|awning\s+window)\b", re.I)),
]
SKIP_TYPES = {"schedule", "legend", "elevation", "section"}


class TextAssistedDetector(BaseDetector):
    key = "E"
    name = "Text-assisted detection"
    version = "1.0"
    categories = ("door", "window")
    requires = ("text",)

    def detect(self, region, options: dict | None = None) -> DetectorOutput:
        opts = options or {}
        min_score = float(opts.get("min_score", 0.42))
        use_ocr = bool(opts.get("use_ocr", True))
        association_fraction = float(opts.get("association_fraction", 0.10))
        diagnostics = {
            "page_types": list(region.drawing_types),
            "native_texts": 0,
            "ocr_texts": 0,
            "ocr_available": False,
            "tag_hits": 0,
            "keyword_hits": 0,
            "tags_rejected_without_geometry": 0,
            "skipped_reason": "",
        }
        if any(kind in SKIP_TYPES for kind in region.drawing_types) and "floor_plan" not in region.drawing_types:
            diagnostics["skipped_reason"] = "non-plan page type"
            return DetectorOutput(
                detector_key=self.key,
                algorithm_version=self.version,
                candidates=[],
                diagnostics=diagnostics,
            )
        if "floor_plan" not in region.drawing_types and region.drawing_types:
            diagnostics["skipped_reason"] = "not a floor plan"
            return DetectorOutput(
                detector_key=self.key,
                algorithm_version=self.version,
                candidates=[],
                diagnostics=diagnostics,
            )

        frame = region.frame
        diag = region.diagonal_pt
        radius_pt = max(18.0, association_fraction * diag)
        vector = region.region_vector()
        text_items = self._native_texts(vector.texts)
        diagnostics["native_texts"] = len(text_items)
        if use_ocr:
            ocr_items, ocr_available = self._ocr_texts(region)
            diagnostics["ocr_available"] = ocr_available
            diagnostics["ocr_texts"] = len(ocr_items)
            if not text_items:
                text_items = ocr_items
            else:
                text_items.extend(ocr_items)

        candidates: list[Candidate] = []
        for item in text_items:
            text = item["text"].strip()
            if not text or len(text) > 60:
                continue
            category = None
            match_kind = ""
            tag_text = ""
            for cat, kind, pattern in TAG_PATTERNS:
                match = pattern.search(text)
                if match:
                    category = cat
                    match_kind = kind
                    tag_text = match.group(0).replace(" ", "")
                    break
            if category is None:
                for cat, pattern in WORD_PATTERNS:
                    if pattern.search(text):
                        category = cat
                        match_kind = "keyword"
                        tag_text = text
                        break
            if category is None:
                continue
            if match_kind == "tag":
                diagnostics["tag_hits"] += 1
            else:
                diagnostics["keyword_hits"] += 1
            geometry = self._nearby_geometry(region, item, radius_pt, vector)
            if geometry is None:
                diagnostics["tags_rejected_without_geometry"] += 1
                continue
            primitives = geometry["primitives"]
            bbox_pdf = geometry["bbox"]
            # Include the tag's own text bbox only if it is close, keeping the
            # candidate anchored on geometry.
            if geometry["distance"] <= 0.5 * radius_pt:
                bbox_pdf = bbox_union(
                    bbox_pdf,
                    [
                        item["cx"] - item["width"] / 2,
                        item["cy"] - item["height"] / 2,
                        item["cx"] + item["width"] / 2,
                        item["cy"] + item["height"] / 2,
                    ],
                )
            bbox_norm = frame.normalise_box(bbox_pdf)
            opening_norm = None
            orientation = None
            if geometry.get("segment_pdf"):
                a, b = geometry["segment_pdf"]
                opening_norm = [list(frame.normalise(*a)), list(frame.normalise(*b))]
                orientation = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0
            proximity_score = max(0.0, 1.0 - geometry["distance"] / max(radius_pt, 1e-6))
            geometry_score = geometry["score"]
            tag_score = 1.0 if match_kind == "tag" else 0.65
            raw_score = 0.42 * tag_score + 0.30 * proximity_score + 0.28 * geometry_score
            if raw_score < min_score:
                continue
            subtype = "tag_assisted" if match_kind == "tag" else "keyword_assisted"
            associated = [
                {
                    "text": text,
                    "bbox": [
                        round(frame.normalise(item["cx"] - item["width"] / 2, item["cy"] - item["height"] / 2)[0], 6),
                        round(frame.normalise(item["cx"] - item["width"] / 2, item["cy"] - item["height"] / 2)[1], 6),
                        round(frame.normalise(item["cx"] + item["width"] / 2, item["cy"] + item["height"] / 2)[0], 6),
                        round(frame.normalise(item["cx"] + item["width"] / 2, item["cy"] + item["height"] / 2)[1], 6),
                    ],
                    "distance_pt": round(geometry["distance"], 2),
                    "confidence": item.get("confidence"),
                    "source": item["source"],
                    "tag_kind": category,
                }
            ]
            evidence = {
                "text": text,
                "match_kind": match_kind,
                "tag_kind": category,
                "geometry_support": geometry["kind"],
                "geometry_score": round(geometry_score, 4),
                "tag_distance_pt": round(geometry["distance"], 2),
                "geometry_primitive_count": len(primitives),
                "text_alone_never_emitted": True,
                "score_components": {
                    "tag": round(tag_score, 4),
                    "proximity": round(proximity_score, 4),
                    "geometry": round(geometry_score, 4),
                },
            }
            candidates.append(
                make_candidate(
                    detector_key=self.key,
                    algorithm_version=self.version,
                    region=region,
                    category=category,
                    subtype=subtype,
                    bbox=bbox_norm,
                    orientation_deg=orientation,
                    opening_segment=opening_norm,
                    supporting_primitives=primitives,
                    associated_text=associated,
                    raw_score=raw_score,
                    supporting_evidence=evidence,
                    index=len(candidates),
                )
            )
        return DetectorOutput(
            detector_key=self.key,
            algorithm_version=self.version,
            candidates=candidates,
            diagnostics=diagnostics,
        )

    def _native_texts(self, texts) -> list[dict]:
        return [
            {
                "text": text.text,
                "cx": text.cx,
                "cy": text.cy,
                "width": max(text.width, text.height, 1.0),
                "height": max(text.height, 1.0),
                "confidence": text.confidence,
                "source": "pdf_text",
            }
            for text in texts
        ]

    def _ocr_texts(self, region) -> tuple[list[dict], bool]:
        """Optional local Tesseract OCR on the region crop (no network)."""
        from grids.detection.ocr import tesseract_command

        command = tesseract_command()
        if not command:
            return [], False
        try:
            crop, transform = region.crop_bgr(dpi=200, max_side=2400)
            import cv2

            ok, encoded = cv2.imencode(".png", crop)
            if not ok:
                return [], True
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
                handle.write(encoded.tobytes())
                temp_path = handle.name
            try:
                env = dict(os.environ, OMP_THREAD_LIMIT="1")
                completed = subprocess.run(
                    [command, temp_path, "stdout", "--psm", "11", "tsv"],
                    capture_output=True,
                    timeout=30,
                    check=False,
                    env=env,
                    text=True,
                )
            finally:
                Path(temp_path).unlink(missing_ok=True)
            if completed.returncode != 0:
                return [], True
            crop_w, crop_h = crop.shape[1], crop.shape[0]
            box = transform["crop_bbox_norm"]
            items = []
            lines = completed.stdout.splitlines()
            if not lines:
                return [], True
            header = lines[0].split("\t")
            index = {name: position for position, name in enumerate(header)}
            for line in lines[1:]:
                parts = line.split("\t")
                if len(parts) < len(header):
                    continue
                try:
                    conf = float(parts[index.get("conf", 10)])
                    left = float(parts[index.get("left", 6)])
                    top = float(parts[index.get("top", 7)])
                    width = float(parts[index.get("width", 8)])
                    height = float(parts[index.get("height", 9)])
                except (ValueError, IndexError):
                    continue
                text = parts[index.get("text", 11)].strip()
                if conf < 40 or not text:
                    continue
                # Crop pixel -> normalised page -> PDF points.
                nx = box[0] + ((left + width / 2) / max(crop_w, 1)) * (box[2] - box[0])
                ny = box[3] - ((top + height / 2) / max(crop_h, 1)) * (box[3] - box[1])
                px, py = region.frame.denormalise(nx, ny)
                nw = (width / max(crop_w, 1)) * (box[2] - box[0]) * region.frame.width
                nh = (height / max(crop_h, 1)) * (box[3] - box[1]) * region.frame.height
                items.append(
                    {
                        "text": text,
                        "cx": px,
                        "cy": py,
                        "width": max(nw, 1.0),
                        "height": max(nh, 1.0),
                        "confidence": round(conf / 100.0, 3),
                        "source": "ocr",
                    }
                )
            return items, True
        except Exception:
            return [], True

    def _nearby_geometry(self, region, text_item: dict, radius_pt: float, vector):
        """Find actual geometric evidence near a tag; None means text alone."""
        cx, cy = text_item["cx"], text_item["cy"]
        candidates = []
        for line in vector.lines:
            mid = ((line.x0 + line.x1) / 2, (line.y0 + line.y1) / 2)
            distance = min(
                point_distance((cx, cy), (line.x0, line.y0)),
                point_distance((cx, cy), (line.x1, line.y1)),
                point_distance((cx, cy), mid),
            )
            if distance <= radius_pt:
                candidates.append(
                    {
                        "kind": "line",
                        "distance": distance,
                        "bbox": [
                            min(line.x0, line.x1),
                            min(line.y0, line.y1),
                            max(line.x0, line.x1),
                            max(line.y0, line.y1),
                        ],
                        "primitive": normalise_line_record(line, region.frame, role="tag_context"),
                        "segment_pdf": [(line.x0, line.y0), (line.x1, line.y1)],
                        "score": 0.5 + 0.5 * max(0.0, 1.0 - distance / radius_pt),
                    }
                )
        for curve in vector.curves:
            bx = curve.bbox
            distance = min(
                point_distance((cx, cy), (bx[0], bx[1])),
                point_distance((cx, cy), (bx[2], bx[3])),
                point_distance((cx, cy), ((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2)),
            )
            if distance <= radius_pt:
                candidates.append(
                    {
                        "kind": "curve",
                        "distance": distance,
                        "bbox": list(bx),
                        "primitive": normalise_curve_record(curve, region.frame, role="tag_context"),
                        "segment_pdf": [curve.points[0], curve.points[-1]],
                        "score": 0.55 + 0.45 * max(0.0, 1.0 - distance / radius_pt),
                    }
                )
        if not candidates:
            # For raster-only regions, require ink evidence near the tag.
            if region.page_format in ("raster", "hybrid") and not vector.lines and not vector.curves:
                raster = region.raster(150)
                col0, row0, col1, row1 = region.region_pixel_box(raster)
                crop = raster.binary[row0:row1, col0:col1]
                if crop.size:
                    import cv2
                    import numpy as np

                    height, width = crop.shape[:2]
                    px, py = region.frame.denormalise(cx, cy)
                    norm_x = (px - region.frame.x) / max(region.frame.width, 1e-6)
                    norm_y = (py - region.frame.y) / max(region.frame.height, 1e-6)
                    col = int(region.bbox_norm[0] * width + (norm_x - region.bbox_norm[0]) * width)
                    row = int((1.0 - norm_y) * height)
                    radius_px = max(6, int(radius_pt * (width / max(region.bbox_width_pt, 1e-6))))
                    y0, y1 = max(0, row - radius_px), min(height, row + radius_px)
                    x0, x1 = max(0, col - radius_px), min(width, col + radius_px)
                    if y1 > y0 and x1 > x0:
                        ink = float((crop[y0:y1, x0:x1] > 0).mean())
                        if ink >= 0.02:
                            return {
                                "kind": "raster_ink",
                                "distance": 0.0,
                                "bbox": [
                                    region.frame.x + (cx - radius_pt),
                                    region.frame.y + (cy - radius_pt),
                                    region.frame.x + (cx + radius_pt),
                                    region.frame.y + (cy + radius_pt),
                                ],
                                "primitives": [
                                    {
                                        "type": "raster_ink",
                                        "role": "tag_context",
                                        "ink_fraction": round(ink, 4),
                                    }
                                ],
                                "segment_pdf": None,
                                "score": min(1.0, 0.4 + ink),
                            }
            return None
        candidates.sort(key=lambda item: item["distance"])
        nearest = candidates[0]
        # Keep nearby evidence within a local neighbourhood, not the whole room.
        local = [item for item in candidates if item["distance"] <= nearest["distance"] + radius_pt * 0.45]
        bbox = nearest["bbox"]
        for item in local:
            bbox = bbox_union(bbox, item["bbox"])
        return {
            "kind": nearest["kind"],
            "distance": nearest["distance"],
            "bbox": bbox,
            "primitives": [item["primitive"] for item in local[:8]],
            "segment_pdf": nearest.get("segment_pdf"),
            "score": nearest["score"],
        }
