"""Standardised drawing-region inputs for detectors.

A :class:`RegionContext` is one eligible region (typically a floor-plan core)
on one PDF page. It carries document/page/region metadata and lazily provides
vector primitives, text, raster renders and crop images. All coordinates
returned to detectors' callers are normalised against the unrotated page.
"""
from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from grids.detection.config import GridDetectionConfig
from grids.detection.primitives import PageFrame
from grids.detection.raster import RasterPage, render_page

from .vector_geometry import PageVectorData, extract_page_vector


@dataclass
class RegionContext:
    document_filename: str
    document_sha256: str
    drawing_id: str
    page_number: int
    width_pt: float
    height_pt: float
    frame: PageFrame
    region_id: str
    bbox_norm: list[float]
    page_format: str = "vector"
    drawing_types: list[str] = field(default_factory=list)
    family: str = ""
    split: str = ""
    pdf_path: str | None = None
    pdf_bytes_data: bytes | None = None
    excluded_regions: list[dict] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    _pdf_bytes: bytes | None = field(default=None, init=False, repr=False)
    _page_vector: PageVectorData | None = field(default=None, init=False, repr=False)
    _region_vector: PageVectorData | None = field(default=None, init=False, repr=False)
    _raster_cache: dict = field(default_factory=dict, init=False, repr=False)
    _color_cache: dict = field(default_factory=dict, init=False, repr=False)

    @property
    def bbox_pt(self) -> list[float]:
        x0, y0, x1, y1 = self.bbox_norm
        return [
            self.frame.x + x0 * self.frame.width,
            self.frame.y + y0 * self.frame.height,
            self.frame.x + x1 * self.frame.width,
            self.frame.y + y1 * self.frame.height,
        ]

    @property
    def bbox_width_pt(self) -> float:
        return max(1.0, (self.bbox_norm[2] - self.bbox_norm[0]) * self.frame.width)

    @property
    def bbox_height_pt(self) -> float:
        return max(1.0, (self.bbox_norm[3] - self.bbox_norm[1]) * self.frame.height)

    @property
    def diagonal_pt(self) -> float:
        return float(np.hypot(self.bbox_width_pt, self.bbox_height_pt))

    @property
    def diagonal_norm(self) -> float:
        return float(
            np.hypot(
                self.bbox_norm[2] - self.bbox_norm[0],
                self.bbox_norm[3] - self.bbox_norm[1],
            )
        )

    def pdf_bytes(self) -> bytes:
        if self._pdf_bytes is None:
            if self.pdf_bytes_data is not None:
                self._pdf_bytes = self.pdf_bytes_data
            elif self.pdf_path:
                self._pdf_bytes = Path(self.pdf_path).read_bytes()
            else:
                raise FileNotFoundError("RegionContext has no PDF path or bytes.")
        return self._pdf_bytes

    def vector(self) -> PageVectorData:
        if self._page_vector is None:
            self._page_vector = extract_page_vector(self.pdf_bytes(), self.page_number)
            # The extraction frame is authoritative (handles non-zero CropBox).
            if (
                self._page_vector.frame.x != self.frame.x
                or self._page_vector.frame.y != self.frame.y
            ):
                self.frame = self._page_vector.frame
        return self._page_vector

    def estimated_bytes(self) -> int:
        """Approximate retained memory so caches can evict by memory."""
        total = len(self._pdf_bytes or b"") + len(self.pdf_bytes_data or b"")
        for vector in (self._page_vector, self._region_vector):
            if vector is not None:
                total += 256 + len(vector.lines) * 160 + len(vector.circles) * 96
                total += sum(len(curve.points) * 32 + 96 for curve in vector.curves)
                total += len(vector.texts) * 128 + len(vector.chars) * 96
        for raster in self._raster_cache.values():
            total += getattr(raster.grey, "nbytes", 0) + getattr(raster.binary, "nbytes", 0)
        for image in self._color_cache.values():
            total += getattr(image, "nbytes", 0)
        return int(total)

    def release(self) -> None:
        """Drop cached bytes/rasters/vectors when evicted from a bounded cache."""
        self._pdf_bytes = None
        self._page_vector = None
        self._region_vector = None
        self._raster_cache.clear()
        self._color_cache.clear()

    def region_vector(self, margin_fraction: float = 0.08, min_margin_pt: float = 6.0) -> PageVectorData:
        if self._region_vector is None:
            full = self.vector()
            margin = max(min_margin_pt, margin_fraction * self.diagonal_pt)
            self._region_vector = full.filter_bbox(self.bbox_pt, margin_pt=margin)
        return self._region_vector

    def all_texts(self) -> list:
        return self.vector().texts

    def region_texts(self, margin_fraction: float = 0.08) -> list:
        return self.region_vector(margin_fraction=margin_fraction).texts

    def raster(self, dpi: int = 150) -> RasterPage:
        if dpi not in self._raster_cache:
            config = GridDetectionConfig(raster_dpi=dpi, ocr_enabled=False)
            self._raster_cache[dpi] = render_page(self.pdf_bytes(), self.page_number, config)
        return self._raster_cache[dpi]

    def color_page(self, dpi: int = 150) -> np.ndarray:
        """BGR unrotated page render (cached) for crop images and colour analysis."""
        if dpi not in self._color_cache:
            from ..rendering import render_page_bgr

            self._color_cache[dpi] = render_page_bgr(
                self.pdf_bytes(), self.page_number, dpi, upright=False
            )
        return self._color_cache[dpi]

    def crop_bgr(
        self,
        bbox_norm: list[float] | None = None,
        *,
        dpi: int = 150,
        padding: float = 0.0,
        max_side: int = 1200,
    ) -> tuple[np.ndarray, dict]:
        """Crop the region (or a sub-box) and return (BGR image, transform info).

        The transform maps crop pixel coordinates to normalised page
        coordinates: ``norm_x = (crop_x / crop_w) * (x1 - x0) + x0`` and
        ``norm_y = y1 - (crop_y / crop_h) * (y1 - y0)`` (image rows are
        top-down while normalised y is bottom-up).
        """
        box = list(bbox_norm or self.bbox_norm)
        if padding:
            dx = (box[2] - box[0]) * padding
            dy = (box[3] - box[1]) * padding
            box = [
                max(0.0, box[0] - dx),
                max(0.0, box[1] - dy),
                min(1.0, box[2] + dx),
                min(1.0, box[3] + dy),
            ]
        page_image = self.color_page(dpi)
        height, width = page_image.shape[:2]
        col0 = max(0, int(round(box[0] * width)))
        col1 = min(width, int(round(box[2] * width)))
        row0 = max(0, int(round((1.0 - box[3]) * height)))
        row1 = min(height, int(round((1.0 - box[1]) * height)))
        if col1 <= col0 or row1 <= row0:
            crop = page_image[:1, :1].copy()
        else:
            crop = page_image[row0:row1, col0:col1].copy()
        scale_down = 1.0
        if max(crop.shape[:2]) > max_side:
            scale_down = max_side / float(max(crop.shape[:2]))
            crop = _resize_bgr(crop, scale_down)
        transform = {
            "crop_bbox_norm": [round(v, 6) for v in box],
            "crop_size_px": [int(crop.shape[1]), int(crop.shape[0])],
            "scale_down": round(scale_down, 6),
            "dpi": dpi,
            "page_size_px": [int(width), int(height)],
        }
        return crop, transform

    def crop_png(self, bbox_norm: list[float] | None = None, **kwargs) -> tuple[bytes, dict]:
        crop, transform = self.crop_bgr(bbox_norm, **kwargs)
        import cv2

        ok, buffer = cv2.imencode(".png", crop)
        if not ok:
            raise RuntimeError("Could not encode crop as PNG.")
        return bytes(buffer.tobytes()), transform

    def region_pixel_box(self, raster: RasterPage) -> tuple[int, int, int, int]:
        """Region bbox as (col0, row0, col1, row1) in a full-page raster."""
        height, width = raster.grey.shape[:2]
        x0, y0, x1, y1 = self.bbox_norm
        col0 = max(0, int(round(x0 * width)))
        col1 = min(width, int(round(x1 * width)))
        row0 = max(0, int(round((1.0 - y1) * height)))
        row1 = min(height, int(round((1.0 - y0) * height)))
        return col0, row0, col1, row1

    def normalise_pdf_point(self, px: float, py: float) -> tuple[float, float]:
        return self.frame.normalise(px, py)

    def normalise_pdf_box(self, box: list[float]) -> list[float]:
        return self.frame.normalise_box(tuple(box))

    def to_dict(self) -> dict:
        return {
            "region_id": self.region_id,
            "document": self.document_filename,
            "sha256": self.document_sha256,
            "page_number": self.page_number,
            "bbox": self.bbox_norm,
            "format": self.page_format,
            "drawing_types": self.drawing_types,
            "family": self.family,
            "split": self.split,
        }


def _resize_bgr(image: np.ndarray, scale: float) -> np.ndarray:
    import cv2

    height, width = image.shape[:2]
    return cv2.resize(
        image,
        (max(1, int(width * scale)), max(1, int(height * scale))),
        interpolation=cv2.INTER_AREA,
    )


def frame_for(width_pt: float, height_pt: float) -> PageFrame:
    return PageFrame(x=0.0, y=0.0, width=float(width_pt), height=float(height_pt))


def build_manifest_contexts(
    manifest_path: str | Path,
    private_dir: str | Path,
    *,
    split: str | None = None,
    document_filenames: list[str] | None = None,
    page_numbers: list[int] | None = None,
    max_documents: int | None = None,
    max_pages: int | None = None,
) -> list[RegionContext]:
    """Build region contexts from the Day 3 dataset manifest."""
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    private = Path(private_dir).resolve()
    contexts: list[RegionContext] = []
    doc_count = 0
    for document in manifest.get("documents", []):
        if split and document.get("split") != split:
            continue
        if document_filenames and document.get("filename") not in document_filenames:
            continue
        doc_count += 1
        if max_documents is not None and doc_count > max_documents:
            break
        pdf_path = private / document["relative_path"]
        for page in document.get("pages", []):
            if page_numbers and int(page["page_number"]) not in page_numbers:
                continue
            regions = page.get("eligible_detection_regions") or []
            if not regions:
                continue
            if max_pages is not None:
                existing_pages = {(c.document_filename, c.page_number) for c in contexts}
                if (document["filename"], int(page["page_number"])) not in existing_pages:
                    if len({p for _f, p in existing_pages}) >= max_pages and len(existing_pages) >= max_pages:
                        continue
            for index, bbox in enumerate(regions):
                width = float(page["width_pt"])
                height = float(page["height_pt"])
                contexts.append(
                    RegionContext(
                        document_filename=document["filename"],
                        document_sha256=document["sha256"],
                        drawing_id=str(document.get("drawing_id") or ""),
                        page_number=int(page["page_number"]),
                        width_pt=width,
                        height_pt=height,
                        frame=frame_for(width, height),
                        region_id=f"{document['filename']}#p{page['page_number']}#r{index + 1}",
                        bbox_norm=[float(v) for v in bbox],
                        page_format=page.get("classification") or document["classification"]["primary"],
                        drawing_types=list(page.get("drawing_types") or []),
                        family=document.get("family", ""),
                        split=document.get("split", ""),
                        pdf_path=str(pdf_path),
                        excluded_regions=list(page.get("excluded_regions") or []),
                        metadata={
                            "project": document.get("project", ""),
                            "suitability": page.get("suitability", {}),
                            "plan_regions": page.get("plan_regions", []),
                        },
                    )
                )
    return contexts


def build_context_from_pdf(
    *,
    pdf_path: str | Path | None = None,
    pdf_bytes: bytes | None = None,
    filename: str = "drawing.pdf",
    sha256: str = "",
    drawing_id: str = "",
    page_number: int = 1,
    width_pt: float,
    height_pt: float,
    region_id: str = "r1",
    bbox_norm: list[float] | None = None,
    page_format: str = "vector",
    drawing_types: list[str] | None = None,
    family: str = "",
    split: str = "",
) -> RegionContext:
    return RegionContext(
        document_filename=filename,
        document_sha256=sha256,
        drawing_id=drawing_id,
        page_number=page_number,
        width_pt=width_pt,
        height_pt=height_pt,
        frame=frame_for(width_pt, height_pt),
        region_id=region_id,
        bbox_norm=bbox_norm or [0.0, 0.0, 1.0, 1.0],
        page_format=page_format,
        drawing_types=drawing_types or ["floor_plan"],
        family=family,
        split=split,
        pdf_path=str(pdf_path) if pdf_path else None,
        pdf_bytes_data=pdf_bytes,
    )
