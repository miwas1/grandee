"""Synthetic fixtures for detector tests (no private drawings in Git)."""
from __future__ import annotations

import cv2
import numpy as np

from grids.detection.primitives import PageFrame
from grids.detection.raster import RasterPage

from benchmarks.detectors.context import RegionContext, frame_for


def build_pdf(content: str, width: int = 600, height: int = 400) -> bytes:
    stream = content.encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
            "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ).encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode())
        output.extend(obj)
        output.extend(b"\nendobj\n")
    xref_pos = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return bytes(output)


DOOR_WINDOW_CONTENT = """
q
1 w
80 146 m 150 146 l S
80 154 m 150 154 l S
200 146 m 270 146 l S
200 154 m 270 154 l S
150 150 m 150 200 l S
200 150 m 200 177.614 177.614 200 150 200 c S
280 145 m 330 145 l S
280 155 m 330 155 l S
430 145 m 480 145 l S
430 155 m 480 155 l S
330 147 m 430 147 l S
330 150 m 430 150 l S
330 153 m 430 153 l S
330 145 m 330 155 l S
430 145 m 430 155 l S
Q
BT /F1 8 Tf 160 160 Td (D01) Tj ET
"""

TAG_ONLY_CONTENT = """
q
1 w
80 146 m 150 146 l S
150 150 m 150 200 l S
Q
BT /F1 8 Tf 500 350 Td (W99) Tj ET
"""


def synthetic_region(pdf_bytes: bytes | None = None, *, drawing_types=None) -> RegionContext:
    data = pdf_bytes or build_pdf(DOOR_WINDOW_CONTENT)
    return RegionContext(
        document_filename="synthetic.pdf",
        document_sha256="synthetic-sha",
        drawing_id="synthetic-drawing",
        page_number=1,
        width_pt=600,
        height_pt=400,
        frame=frame_for(600, 400),
        region_id="synthetic.pdf#p1#r1",
        bbox_norm=[0.0, 0.0, 1.0, 1.0],
        page_format="vector",
        drawing_types=drawing_types or ["floor_plan"],
        pdf_path=None,
        pdf_bytes_data=data,
    )


class FakeRasterRegion:
    """Minimal region interface backed by a synthetic raster image."""

    def __init__(self, grey: np.ndarray):
        self.grey = grey
        self.binary = ((grey < 150).astype(np.uint8) * 255)
        self.height, self.width = grey.shape[:2]
        self.frame = PageFrame(0.0, 0.0, float(self.width), float(self.height))
        self.document_filename = "synthetic_raster.pdf"
        self.document_sha256 = "synthetic-raster-sha"
        self.drawing_id = "synthetic-raster"
        self.page_number = 1
        self.region_id = "synthetic_raster.pdf#p1#r1"
        self.bbox_norm = [0.0, 0.0, 1.0, 1.0]
        self.page_format = "raster"
        self.drawing_types = ["floor_plan"]
        self.family = ""
        self.split = ""
        self.excluded_regions = []
        self.metadata = {"project": "Synthetic"}

    def raster(self, dpi: int = 150) -> RasterPage:
        return RasterPage(
            grey=self.grey,
            binary=self.binary,
            scale=1.0,
            frame=self.frame,
        )

    def region_pixel_box(self, raster: RasterPage):
        return (0, 0, self.width, self.height)


def synthetic_raster_image() -> np.ndarray:
    image = np.full((300, 400), 255, np.uint8)
    # Door: thick wall with a gap, quarter arc and leaf line.
    cv2.rectangle(image, (40, 143), (120, 157), 0, -1)
    cv2.rectangle(image, (165, 143), (240, 157), 0, -1)
    cv2.ellipse(image, (120, 150), (45, 45), 0, 270, 360, 0, 2)
    cv2.line(image, (120, 150), (120, 105), 0, 2)
    # Window: thick wall gap with parallel frame lines and end caps.
    cv2.rectangle(image, (250, 143), (290, 157), 0, -1)
    cv2.rectangle(image, (350, 143), (390, 157), 0, -1)
    for y in (146, 150, 154):
        cv2.line(image, (290, y), (350, y), 0, 1)
    cv2.line(image, (290, 144), (290, 156), 0, 1)
    cv2.line(image, (350, 144), (350, 156), 0, 1)
    return image
