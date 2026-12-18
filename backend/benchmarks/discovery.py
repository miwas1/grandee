"""Dataset discovery for Day 3: inspect every PDF in the private dataset.

The inspector reuses the Day 2 extraction stack (pdfminer vector extraction,
pdfium rendering, OpenCV raster extraction, plan-region detection and grid
detection) and adds dataset-specific classification, scale/tag/schedule
evidence, suitability ratings, split assignment and manifest generation.

Nothing here transmits document content off the machine.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

from . import annotations as annotation_schema

# Drawing families: near-identical drawings or revisions of the same project
# must never be split across development and evaluation.
FAMILY_RULES: list[tuple[str, str]] = [
    ("wandsworth", "wandsworth_bungalow_a"),
    ("haverhill_2bb", "haverhill_bungalow_bc"),
    ("haverhill_3bb", "haverhill_bungalow_bc"),
    ("haverhill_hampstead", "haverhill_twostorey_ab"),
    ("haverhill_cambridge", "haverhill_twostorey_ab"),
    ("telford_bungalow-01", "telford_bungalow_b"),
    ("telford_p07-01", "telford_bungalow_c"),
    ("stalbans", "stalbans_twostorey"),
    ("hk-bd", "hk_module_grid"),
    ("pan-386179", "nsw_schedule_padstow"),
    ("yagoona", "nsw_schedule_yagoona"),
    ("ppsswc", "nsw_schedule_liverpool"),
    ("cmhc", "cmhc_scanned_book"),
]

PROJECT_NAMES = {
    "wandsworth_bungalow_a": "Wandsworth · Minstead Gardens bungalow (KSR Architects)",
    "haverhill_bungalow_bc": "Haverhill · Parcel A7 2BB/3BB bungalows (Pegasus Group)",
    "haverhill_twostorey_ab": "Haverhill · Parcel A7 Hampstead/Cambridge two-storey (Pegasus Group)",
    "telford_bungalow_b": "Church Aston · Tessant House bungalow (White Ridge Architecture)",
    "telford_bungalow_c": "Telford · Snedshill Phase 2 Perton (Lovell Partnerships)",
    "stalbans_twostorey": "Burston · Burston Garden Retirement Type B (PRP)",
    "hk_module_grid": "Hong Kong · Modular housing general layout plan (Wilson & Associates)",
    "nsw_schedule_padstow": "Padstow NSW · Dual occupancy door/window schedule (Campbell Hill)",
    "nsw_schedule_yagoona": "Yagoona NSW · Door/window schedule (Platform 5)",
    "nsw_schedule_liverpool": "Liverpool NSW · Eight-storey housing door/window schedule (iDraft)",
    "cmhc_scanned_book": "CMHC 1978 · Modest House Designs (metric edition, scanned)",
}

SPLIT_RULES = {
    "development": {
        "wandsworth_bungalow_a",
        "haverhill_bungalow_bc",
        "telford_bungalow_b",
        "nsw_schedule_padstow",
        "nsw_schedule_yagoona",
    },
    "evaluation": {
        "telford_bungalow_c",
        "haverhill_twostorey_ab",
        "stalbans_twostorey",
        "hk_module_grid",
        "nsw_schedule_liverpool",
        "cmhc_scanned_book",
    },
}

ROOM_KEYWORDS = (
    "bedroom",
    "bed",
    "master",
    "dress",
    "kitchen",
    "living",
    "lounge",
    "dining",
    "bathroom",
    "bath",
    "ensuite",
    "en-suite",
    "hall",
    "utility",
    "store",
    "storage",
    "study",
    "family",
    "garage",
    "closet",
    "cloak",
    "landing",
    "stairs",
    "laundry",
    "washroom",
    "carport",
    "porch",
    "entry",
    "office",
    "reception",
    "pantry",
    "dressing",
    "wc",
    "séjour",
    "cuisine",
    "chambre",
    "salle",
    "toilette",
)

SCALE_RATIO_RE = re.compile(r"1\s*:\s*(\d{1,4})")
PAPER_SIZE_RE = re.compile(r"@\s*(A[0-4])", re.IGNORECASE)
DOOR_TAG_RE = re.compile(r"(?<![A-Za-z])D\s?0?(\d{1,3})(?![0-9])")
WINDOW_TAG_RE = re.compile(r"(?<![A-Za-z])W\s?0?(\d{1,3})(?![0-9])")


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return value


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def family_for(filename: str) -> str:
    lower = filename.lower()
    for needle, family in FAMILY_RULES:
        if needle in lower:
            return family
    stem = re.sub(r"[^a-z0-9]+", "_", Path(filename).stem.lower()).strip("_")
    return stem or "unknown"


def split_for(family: str) -> tuple[str, str]:
    for split, families in SPLIT_RULES.items():
        if family in families:
            if split == "development":
                return split, "Family assigned to development; no page or near-identical revision is shared with evaluation."
            return split, "Held-out project family reserved for final evaluation; separated from development families."
    return "unassigned", "New document family: review and assign before benchmarking."


def _slug(filename: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).stem)


# ---------------------------------------------------------------------------
# Low-level PDF feature extraction
# ---------------------------------------------------------------------------
def _path_stats(pdf_bytes: bytes, page_number: int) -> dict:
    """Count painted paths, line/curve operators and embedded images."""
    from pdfminer.converter import PDFPageAggregator
    from pdfminer.layout import LTFigure, LTImage
    from pdfminer.pdfdocument import PDFDocument
    from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
    from pdfminer.pdfpage import PDFPage
    from pdfminer.pdfparser import PDFParser

    class _StatsDevice(PDFPageAggregator):
        def __init__(self, rsrcmgr):
            super().__init__(rsrcmgr, laparams=None)
            self.stats = Counter()
            self.paths = 0
            self.stroked = 0
            self.filled = 0

        def paint_path(self, gstate, stroke, fill, evenodd, path):
            self.paths += 1
            self.stroked += 1 if stroke else 0
            self.filled += 1 if fill else 0
            for op in path:
                self.stats[op[0]] += 1

    try:
        parser = PDFParser(io.BytesIO(pdf_bytes))
        document = PDFDocument(parser)
        page = None
        for index, candidate in enumerate(PDFPage.create_pages(document), start=1):
            if index == page_number:
                page = candidate
                break
        if page is None:
            return {"error": "page not found"}
        page.rotate = 0
        rsrcmgr = PDFResourceManager(caching=True)
        device = _StatsDevice(rsrcmgr)
        interpreter = PDFPageInterpreter(rsrcmgr, device)
        interpreter.process_page(page)
        layout = device.get_result()

        images = 0
        image_area = 0.0

        def walk(node):
            nonlocal images, image_area
            for child in node:
                if isinstance(child, LTImage):
                    images += 1
                    image_area += max(0.0, child.width) * max(0.0, child.height)
                elif isinstance(child, LTFigure):
                    walk(child)

        walk(layout)
        stats = device.stats
        return {
            "paths": device.paths,
            "stroked_paths": device.stroked,
            "filled_paths": device.filled,
            "line_ops": stats.get("l", 0),
            "curve_ops": stats.get("c", 0) + stats.get("v", 0) + stats.get("y", 0),
            "rect_ops": stats.get("re", 0),
            "close_ops": stats.get("h", 0),
            "move_ops": stats.get("m", 0),
            "images": images,
            "image_area_pt2": round(image_area, 1),
        }
    except Exception as exc:  # pdfminer raises a variety of parse errors
        return {"error": f"{type(exc).__name__}: {exc}"}


def _classify_mode(geometry) -> str:
    if geometry.image_coverage >= 0.5 and len(geometry.segments) < 40:
        return "raster"
    if geometry.image_coverage >= 0.5:
        return "hybrid"
    return "vector"


def _relaxed_plan_regions(geometry, min_share: float = 0.25, min_area_share: float = 0.01) -> list[tuple[tuple[float, float, float, float], float, int]]:
    """Fallback plan-region finder when Day 2's threshold rejects a plan.

    Day 2 measures component length against the largest component on the
    sheet, which can be a title block or border. This fallback drops corner /
    title-block components first, then applies the same relative thresholds.
    """
    import cv2

    from grids.detection.reference import usable_segments

    width, height = geometry.frame.width, geometry.frame.height
    ox, oy = geometry.frame.x, geometry.frame.y
    segments = usable_segments(geometry, ())
    if not segments:
        return []
    scale = min(1.0, 2000.0 / max(width, height))
    w_px = max(1, int(math.ceil(width * scale)) + 1)
    h_px = max(1, int(math.ceil(height * scale)) + 1)
    image = np.zeros((h_px, w_px), np.uint8)

    def px(x, y):
        return (
            int(round((x - ox) * scale)),
            int(round((height - (y - oy)) * scale)),
        )

    for seg in segments:
        cv2.line(
            image,
            px(seg.x0, seg.y0),
            px(seg.x1, seg.y1),
            255,
            max(1, int(round(seg.width * scale))),
        )
    kernel = max(3, int(round(8 * scale)) | 1)
    image = cv2.dilate(image, np.ones((kernel, kernel), np.uint8))
    _, labels = cv2.connectedComponents(image, connectivity=8)
    members: dict[int, list] = {}
    totals: dict[int, float] = {}
    for seg in segments:
        mx, my = px(*seg.midpoint)
        mx = min(max(mx, 0), w_px - 1)
        my = min(max(my, 0), h_px - 1)
        label = int(labels[my, mx])
        if label == 0:
            continue
        members.setdefault(label, []).append(seg)
        totals[label] = totals.get(label, 0.0) + seg.length  # type: ignore[syntax]
    page_area = width * height
    candidates = []
    for label, total in totals.items():
        segs = members[label]
        xs = [v for s in segs for v in (s.x0, s.x1)]
        ys = [v for s in segs for v in (s.y0, s.y1)]
        box = (min(xs), min(ys), max(xs), max(ys))
        area = max((box[2] - box[0]) * (box[3] - box[1]), 1.0)
        if area < 0.005 * page_area:
            continue
        near_left = box[0] - ox <= 0.08 * width
        near_right = ox + width - box[2] <= 0.08 * width
        near_bottom = box[1] - oy <= 0.08 * height
        near_top = oy + height - box[3] <= 0.08 * height
        corner = (near_left or near_right) and (near_bottom or near_top)
        if corner and area < 0.25 * page_area:
            continue
        texts = [
            t for t in geometry.texts if box[0] <= t.cx <= box[2] and box[1] <= t.cy <= box[3]
        ]
        if len(texts) >= 8 and len(texts) / area > 6e-4:
            continue
        candidates.append((box, total, len(texts)))
    if not candidates:
        return []
    largest = max(total for _box, total, _texts in candidates)
    kept = [
        item
        for item in candidates
        if item[1] >= min_share * largest
        and (item[0][2] - item[0][0]) * (item[0][3] - item[0][1]) >= min_area_share * page_area
    ]
    return kept


def _room_label_regions(geometry) -> list[dict]:
    """Cluster room-name labels to locate the actual floor-plan core."""
    width, height = geometry.frame.width, geometry.frame.height
    if width <= 0 or height <= 0:
        return []
    labels = []
    for text in geometry.texts:
        raw = (text.text or "").strip()
        if not raw or len(raw) > 32:
            continue
        lower = raw.lower().replace(" ", "")
        if any(keyword.replace(" ", "") in lower for keyword in ROOM_KEYWORDS if len(keyword) >= 3):
            labels.append(text)
        elif lower in ("wc", "w.c."):
            labels.append(text)
    if len(labels) < 2:
        return []
    threshold = 0.14 * max(width, height)
    remaining = list(labels)
    clusters = []
    while remaining:
        seed = remaining.pop()
        cluster = [seed]
        changed = True
        while changed:
            changed = False
            for candidate in list(remaining):
                if any(
                    math.hypot(candidate.cx - member.cx, candidate.cy - member.cy) <= threshold
                    for member in cluster
                ):
                    cluster.append(candidate)
                    remaining.remove(candidate)
                    changed = True
        if len(cluster) < 2:
            continue
        xs = [item.cx for item in cluster]
        ys = [item.cy for item in cluster]
        span_x = max(xs) - min(xs)
        span_y = max(ys) - min(ys)
        margin = 0.35 * max(span_x, span_y, 0.05 * min(width, height))
        box = (
            max(geometry.frame.x, min(xs) - margin),
            max(geometry.frame.y, min(ys) - margin),
            min(geometry.frame.x + width, max(xs) + margin),
            min(geometry.frame.y + height, max(ys) + margin),
        )
        clusters.append(
            {
                "bbox": geometry.frame.normalise_box(box),
                "labels": len(cluster),
                "keywords": [item.text for item in cluster[:12]],
            }
        )
    return clusters


def _box_area_norm(box: list[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _overlap_area(a: list[float], b: list[float]) -> float:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def _region_wall_hint(raster, bbox: list[float]) -> dict:
    """Cheap raster hint distinguishing thick-walled plans from elevations."""
    if raster is None:
        return {}
    import cv2

    grey = raster.grey
    height, width = grey.shape[:2]
    x0, y0, x1, y1 = bbox
    col0, col1 = max(0, int(x0 * width)), min(width, int(x1 * width))
    row0, row1 = max(0, int((1.0 - y1) * height)), min(height, int((1.0 - y0) * height))
    if col1 <= col0 or row1 <= row0:
        return {}
    crop = (grey[row0:row1, col0:col1] < 100).astype(np.uint8)
    if crop.size == 0:
        return {}
    distance = cv2.distanceTransform(crop, cv2.DIST_L2, 3)
    p99 = float(np.percentile(distance, 99))
    # At 120 DPI, plan wall poche and furniture stay below ~13 px; elevation
    # ground bands, title labels and dense hatching exceed ~18 px.
    likely = "floor_plan_likely" if p99 <= 15.0 else "elevation_or_title_likely"
    return {"wall_thickness_p99_px": round(p99, 2), "likely_kind": likely}


def _detect_plan_regions(geometry, mode: str, raster=None) -> tuple[list[dict], str]:
    from grids.detection.reference import plan_regions

    regions = []
    source = "plan_regions"
    try:
        found = plan_regions(geometry)
    except Exception:
        found = []
    boxes: list[tuple[tuple[float, float, float, float], float, int]] = [
        (tuple(region.box), float(region.total_length), int(region.text_count))
        for region in found
    ]
    if not boxes or mode in ("raster", "hybrid"):
        try:
            relaxed = _relaxed_plan_regions(geometry, min_share=0.25, min_area_share=0.04)
        except Exception:
            relaxed = []
        for box, total, text_count in relaxed:
            normalized = geometry.frame.normalise_box(box)
            duplicate = False
            for existing_box, _length, _texts in boxes:
                existing_norm = geometry.frame.normalise_box(existing_box)
                if bbox_iou_local(normalized, existing_norm) >= 0.5:
                    duplicate = True
                    break
                if _overlap_area(normalized, existing_norm) >= 0.8 * _box_area_norm(normalized):
                    duplicate = True
                    break
            if not duplicate:
                boxes.append((box, total, text_count))
        if not found and boxes:
            source = "plan_regions_relaxed"
        elif len(boxes) > len(found):
            source = "plan_regions+relaxed"
    for index, (box, total, text_count) in enumerate(boxes):
        normalized_box = geometry.frame.normalise_box(tuple(box))
        entry = {
            "id": f"r{index + 1}",
            "bbox": normalized_box,
            "kind": "plan_sheet_region",
            "source": source,
            "line_length_pt": round(float(total), 1),
            "text_count": int(text_count),
        }
        entry.update(_region_wall_hint(raster, normalized_box))
        regions.append(entry)
    sheet_regions = list(regions)
    core_regions = _room_label_regions(geometry)
    grouped_cores: dict[int | None, list[dict]] = {}
    for core in core_regions:
        bbox = core["bbox"]
        if _box_area_norm(bbox) < 0.004:
            continue
        parent = None
        best_overlap = 0.0
        for index, sheet_region in enumerate(sheet_regions):
            overlap = _overlap_area(bbox, sheet_region["bbox"])
            if overlap > best_overlap:
                best_overlap = overlap
                parent = index if overlap >= 0.5 * _box_area_norm(bbox) else None
        grouped_cores.setdefault(parent, []).append(core)
    core_index = 0
    for _parent, cores in grouped_cores.items():
        core_index += 1
        boxes_core = [core["bbox"] for core in cores]
        merged = [
            min(box[0] for box in boxes_core),
            min(box[1] for box in boxes_core),
            max(box[2] for box in boxes_core),
            max(box[3] for box in boxes_core),
        ]
        regions.append(
            {
                "id": f"core{core_index}",
                "bbox": merged,
                "kind": "floor_plan_core",
                "source": "room_labels",
                "line_length_pt": 0.0,
                "text_count": sum(core["labels"] for core in cores),
                "labels": [kw for core in cores for kw in core["keywords"]][:12],
            }
        )
    return regions, source


def bbox_iou_local(a: list[float], b: list[float]) -> float:
    inter = _overlap_area(a, b)
    if inter <= 0:
        return 0.0
    union = _box_area_norm(a) + _box_area_norm(b) - inter
    return inter / union if union > 0 else 0.0


def _scale_info(texts: list[str]) -> dict:
    joined = " ".join(texts)
    compact = "".join(texts)
    ratios = sorted({match.group(0).replace(" ", "") for match in SCALE_RATIO_RE.finditer(joined)})
    paper = sorted({match.group(1).upper() for match in PAPER_SIZE_RE.finditer(joined + " " + compact)})
    strings = []
    for token in texts:
        lower = token.lower()
        if "scale" in lower or SCALE_RATIO_RE.search(token) or "@a" in lower or "noted" in lower:
            if len(token) <= 40 and token not in strings:
                strings.append(token)
    return {
        "ratios": ratios[:10],
        "paper_sizes": paper[:5],
        "strings": strings[:12],
        "has_scale_information": bool(ratios or paper or strings),
    }


def _schedule_info(texts: list[str], regions: list[dict], geometry, drawing_types: list[str]) -> list[dict]:
    lower = " ".join(texts).lower()
    compact = lower.replace(" ", "")
    schedules = []
    if not any(
        phrase in lower or phrase in compact
        for phrase in (
            "schedule",
            "windowlist",
            "doorlist",
            "window list",
            "door list",
        )
    ):
        return schedules
    kinds = []
    if any(
        phrase in lower or phrase in compact
        for phrase in (
            "door schedule",
            "doorschedule",
            "doorlist",
            "door list",
            "window & door schedule",
            "window&doorschedule",
            "window and door schedule",
            "windowanddoorschedule",
            "window schedule",
            "windowschedule",
            "windowlist",
            "window list",
        )
    ):
        if any(
            phrase in lower or phrase in compact
            for phrase in ("door schedule", "doorschedule", "doorlist", "door list", "window & door schedule", "window&doorschedule", "window and door schedule", "windowanddoorschedule")
        ):
            kinds.append("door")
        if any(
            phrase in lower or phrase in compact
            for phrase in ("window schedule", "windowschedule", "windowlist", "window list", "window & door schedule", "window&doorschedule", "window and door schedule", "windowanddoorschedule")
        ):
            kinds.append("window")
    if ("materials schedule" in lower or "materialsschedule" in compact) and "materials" not in kinds:
        kinds.append("materials")
    if not kinds:
        kinds = ["unknown"]
    # Bounding boxes of text words that name the schedule or its table headings.
    if any(kind in ("door", "window") for kind in kinds):
        terms = ("schedule", "windowlist", "doorlist", "quantity", "width", "height", "elevation")
    else:
        terms = ("materials", "schedule")
    anchors = [t for t in geometry.texts if any(term in t.text.lower() for term in terms)]
    bbox = None
    if anchors:
        xs = [t.cx for t in anchors]
        ys = [t.cy for t in anchors]
        frame = geometry.frame
        pad_x, pad_y = 0.04 * frame.width, 0.04 * frame.height
        bbox = frame.normalise_box(
            (
                max(frame.x, min(xs) - pad_x),
                max(frame.y, min(ys) - pad_y),
                min(frame.x + frame.width, max(xs) + pad_x),
                min(frame.y + frame.height, max(ys) + pad_y),
            )
        )
    for kind in kinds:
        schedules.append(
            {
                "kind": kind,
                "bbox": bbox or (regions[0]["bbox"] if regions else [0.0, 0.0, 1.0, 1.0]),
                "evidence": [token for token in texts if "schedule" in token.lower() or "list" in token.lower()][:10],
            }
        )
    return schedules


def _tags_info(texts: list[str]) -> dict:
    joined = " ".join(texts)
    doors = sorted({f"D{int(match.group(1)):02d}" for match in DOOR_TAG_RE.finditer(joined)})
    windows = sorted({f"W{int(match.group(1)):02d}" for match in WINDOW_TAG_RE.finditer(joined)})
    lower = joined.lower()
    return {
        "doors": doors[:60],
        "windows": windows[:60],
        "door_tag_count": len(doors),
        "window_tag_count": len(windows),
        "door_mentions": lower.count("door"),
        "window_mentions": lower.count("window"),
    }


def _drawing_types(
    texts: list[str],
    regions: list[dict],
    schedules: list[dict],
    tags: dict,
    mode: str,
    page_count_doc: int,
    *,
    is_scan_document: bool = False,
    visual_features: dict | None = None,
) -> tuple[list[str], str]:
    lower = " ".join(texts).lower()
    types: list[str] = []
    if is_scan_document:
        visual = visual_features or {}
        tint = _paper_tint(visual)
        ink = float(visual.get("ink_fraction", 0.0))
        ratio = float(visual.get("long_line_ratio", 0.0))
        if tint >= 0.35 and ink < 0.10 and ratio >= 0.45:
            return ["floor_plan"], "floor_plan"
        if tint >= 0.35 and ink >= 0.5:
            return ["cover"], "cover"
        compact_lower = lower.replace(" ", "")
        if any(
            term in lower
            for term in (
                "introduction",
                "avant-propos",
                "contents",
                "working drawings",
                "part one",
                "part two",
                "table des mati",
            )
        ):
            return ["document_text"], "document_text"
        if (
            any(term in lower for term in ("legend", "symbols", "drawing legend"))
            or (
                ("hingeddoo" in compact_lower or "foldingdoo" in compact_lower or "accordiondoor" in compact_lower)
                and "window" in compact_lower
            )
            or ("hot water tank" in lower and "sink" in lower)
            or ("furnace" in lower and "refrigerator" in lower)
        ):
            return ["legend"], "legend"
        if "design/mod" not in lower and "design/modele" not in lower and "lotplan" not in lower and ink < 0.012:
            return ["document_text"], "document_text"
        if "design/mod" in lower or "design/modele" in lower or "lotplan" in lower or "design/" in lower:
            return ["design_page"], "design_page"
        if tags.get("door_tag_count", 0) + tags.get("window_tag_count", 0) >= 2:
            return ["schedule"], "schedule"
        # The rules above describe a book on tinted paper. A plan scanned on
        # white paper has no such background and no text layer, but its line work
        # still forms plan regions. A region that reads as a floor plan makes
        # the page a floor plan, as it does for every other raster page;
        # otherwise detection would fall back to the whole sheet, elevations
        # and title block included.
        if tint < 0.35 and any(
            region.get("kind") == "floor_plan_core" or region.get("likely_kind") == "floor_plan_likely"
            for region in regions
        ):
            return ["floor_plan"], "floor_plan"
        return ["document_page"], "document_page"

    page_is_schedule_doc = any(item["kind"] in ("door", "window") for item in schedules)
    if schedules or "schedule" in lower or "windowlist" in lower or "doorlist" in lower:
        types.append("schedule")
    if "elevation" in lower:
        types.append("elevation")
    if "section" in lower and "section" not in types:
        types.append("section")
    if any(term in lower for term in ("site plan", "location plan", "key plan", "block plan", "siteplan")):
        types.append("site_plan")
    if any(
        term in lower
        for term in ("legend", "symbols", "drawing legend", "materials key")
    ) or (
        "hinged door" in lower and "window" in lower and "folding door" in lower
    ):
        types.append("legend")
    has_plan = bool(regions) and not page_is_schedule_doc
    plan_keywords = any(
        term in lower
        for term in ("floor plan", "floorplan", "ground floor", "first floor", "layout plan", "module plan", "plan")
    )
    if has_plan and (
        plan_keywords
        or any(r["kind"] == "floor_plan_core" for r in regions)
        or (mode in ("raster", "hybrid") and not texts and regions)
    ):
        types.append("floor_plan")
    if "roof plan" in lower:
        types.append("roof_plan")
    if not types:
        if is_scan_document and mode == "raster":
            if "introduction" in lower or "contents" in lower or "designs" in lower:
                types.append("document_text")
            elif "working drawings" in lower:
                types.append("document_text")
            elif tags.get("door_tag_count", 0) + tags.get("window_tag_count", 0) >= 2:
                types.append("schedule")
            else:
                types.append("document_page")
        else:
            types.append("other")
    # Primary type in priority order.
    priority = [
        "floor_plan",
        "schedule",
        "legend",
        "site_plan",
        "roof_plan",
        "elevation",
        "section",
        "document_text",
        "design_page",
        "document_page",
        "cover",
        "other",
    ]
    primary = next((kind for kind in priority if kind in types), types[0])
    return types, primary


def _excluded_regions(page_regions: list[dict], geometry, schedules: list[dict]) -> list[dict]:
    """Regions that should not be scored as floor-plan entity detections."""
    excluded = []
    frame = geometry.frame
    eligible = [region["bbox"] for region in page_regions if region["kind"] in ("floor_plan_core", "plan_sheet_region")]
    # Title-block strips at sheet edges (heuristic; never a floor plan).
    for name, box in (
        ("bottom_title_strip", [0.0, 0.0, 1.0, 0.12]),
        ("right_title_strip", [0.86, 0.0, 1.0, 1.0]),
        ("top_title_strip", [0.0, 0.9, 1.0, 1.0]),
    ):
        if not any(_overlap_area(box, region) > 0.5 * _box_area_norm(box) for region in eligible):
            excluded.append({"bbox": box, "reason": name})
    for schedule in schedules:
        excluded.append({"bbox": schedule["bbox"], "reason": f"{schedule['kind']}_schedule"})
    return excluded


def _grid_information(pdf_bytes: bytes, page_number: int, config, geometry, drawing_types: list[str]) -> dict:
    evidence = {
        "vector_circles": len(geometry.circles),
        "short_labels": len(
            [
                t
                for t in geometry.texts
                if 1 <= len(t.text.strip()) <= 3 and re.fullmatch(r"[A-Za-z0-9']+", t.text.strip())
            ]
        ),
    }
    should_run = "floor_plan" in drawing_types or "grid_plan" in drawing_types
    if not should_run:
        return {
            "status": "not_run",
            "reason": "Page is not a floor plan; grid detection was not run.",
            "evidence": evidence,
            "axes": [],
            "systems": [],
        }
    started = time.perf_counter()
    try:
        from grids.detection.pipeline import detect_grids

        result = detect_grids(pdf_bytes, page_number, config)
        frame = result.frame
        axes = []
        for axis in result.axes:
            axes.append(
                {
                    "label": axis.normalised_label or axis.original_label,
                    "status": axis.status,
                    "score": round(float(axis.score), 4),
                    "angle": axis.angle,
                    "family": axis.family,
                    "method": axis.detection_method,
                    "start": frame.normalise(*axis.start),
                    "end": frame.normalise(*axis.end),
                }
            )
        systems = []
        for system in result.systems:
            systems.append(
                {
                    "axis_count": len(system.axis_keys),
                    "family_angles": system.family_angles,
                    "region": frame.normalise_box(system.region),
                    "missing_corners": system.missing_corners,
                    "duplicate_labels": system.duplicate_labels,
                }
            )
        labels = [axis["label"] for axis in axes if axis["label"]]
        return {
            "status": "completed",
            "mode": result.mode,
            "duration_s": round(time.perf_counter() - started, 2),
            "axis_count": len(axes),
            "system_count": len(systems),
            "accepted_axes": sum(1 for axis in axes if axis["status"] == "accepted"),
            "uncertain_axes": sum(1 for axis in axes if axis["status"] == "uncertain"),
            "labels": labels[:40],
            "axes": axes,
            "systems": systems,
            "evidence": evidence,
            "notes": "Grid detector run with OCR disabled at 120 DPI; scores are heuristic, not probabilities.",
        }
    except Exception as exc:
        return {
            "status": "failed",
            "error": f"{type(exc).__name__}: {exc}",
            "duration_s": round(time.perf_counter() - started, 2),
            "evidence": evidence,
            "axes": [],
            "systems": [],
        }


def _rating(reasons: list[str], rating: str) -> dict:
    return {"rating": rating, "reasons": reasons}


def _suitability(
    *,
    mode: str,
    drawing_types: list[str],
    regions: list[dict],
    geometry,
    grid_info: dict,
    schedules: list[dict],
    is_scan_document: bool,
    page_count_doc: int,
    path_stats: dict,
) -> dict:
    plan_present = "floor_plan" in drawing_types
    cores = [r for r in regions if r["kind"] == "floor_plan_core"]
    plan_area = sum(_box_area_norm(r["bbox"]) for r in cores or regions)
    site_only = "site_plan" in drawing_types and not cores
    small_plan = plan_area < 0.02
    is_schedule = any(item["kind"] in ("door", "window") for item in schedules)
    has_any_schedule = bool(schedules)
    is_legend = "legend" in drawing_types
    vector_curves = int(path_stats.get("curve_ops", 0)) if isinstance(path_stats, dict) else 0
    segments = len(geometry.segments)

    door_reasons: list[str] = []
    window_reasons: list[str] = []
    if not plan_present:
        door_reasons.append("No floor-plan region was found on this page.")
        window_reasons.append("No floor-plan region was found on this page.")
        door_rating = "not_suitable"
        window_rating = "not_suitable"
    else:
        if mode == "vector":
            door_reasons.append(f"Vector geometry available ({segments} segments, {vector_curves} curve operators).")
            window_reasons.append(f"Vector geometry available ({segments} segments).")
            if vector_curves >= 20:
                door_reasons.append("Curved swing arcs are present as vector curves.")
                door_rating = "high"
            else:
                door_reasons.append("Few vector curve operators; door swings may be polylines or absent.")
                door_rating = "medium"
            window_rating = "high" if segments >= 500 else "medium"
            if is_scan_document:
                door_reasons.append("Scanned book page: low resolution, scan noise and simplified door symbols (often no swing arc).")
                window_reasons.append("Scanned book page: low resolution, scan noise and varying window symbol conventions.")
                door_rating = "low"
                window_rating = "low"
        elif mode == "hybrid":
            door_reasons.append("Hybrid page: vector text/annotation plus rasterised linework.")
            window_reasons.append("Hybrid page: vector text/annotation plus rasterised linework.")
            door_rating = "medium"
            window_rating = "medium"
            if is_scan_document:
                door_reasons.append("Scanned book page: low resolution, scan noise and simplified door symbols (often no swing arc).")
                window_reasons.append("Scanned book page: low resolution, scan noise and varying window symbol conventions.")
                door_rating = "low"
                window_rating = "low"
        else:
            door_reasons.append("Raster page: symbols must be detected from rendered pixels.")
            window_reasons.append("Raster page: symbols must be detected from rendered pixels.")
            if is_scan_document:
                door_reasons.append("Scanned book page: low resolution, scan noise and simplified door symbols (often no swing arc).")
                window_reasons.append("Scanned book page: low resolution, scan noise and varying window symbol conventions.")
                door_rating = "low"
                window_rating = "low"
            else:
                door_reasons.append("Clean digital raster export; swing arcs and wall gaps are visible.")
                window_reasons.append("Clean digital raster export; window frames use parallel lines within wall openings.")
                door_rating = "medium"
                window_rating = "medium"
        if site_only:
            door_reasons.append("Plan sits inside a site plan; only the building core is eligible.")
            window_reasons.append("Plan sits inside a site plan; only the building core is eligible.")
            door_rating = "medium" if door_rating == "high" else door_rating
            window_rating = "medium" if window_rating == "high" else window_rating
        if small_plan:
            door_reasons.append(f"Eligible plan area is small ({plan_area:.1%} of the page).")
            window_reasons.append(f"Eligible plan area is small ({plan_area:.1%} of the page).")
            if door_rating == "high":
                door_rating = "medium"
            if window_rating == "high":
                window_rating = "medium"

    if is_schedule:
        schedule_rating = "high"
        schedule_reasons = ["Door/window schedule text and tables are present; suited to schedule parsing."]
    elif has_any_schedule:
        schedule_rating = "low"
        schedule_reasons = ["A materials schedule is present, not a door/window schedule."]
    else:
        schedule_rating = "not_suitable"
        schedule_reasons = ["No door/window schedule detected on this page."]

    if is_legend or not plan_present:
        grid_rating = "not_suitable"
        grid_reasons = ["Grid detection is only relevant on floor-plan pages."]
    elif grid_info.get("status") == "completed" and grid_info.get("axis_count", 0) >= 2:
        grid_rating = "high" if mode == "vector" else "medium"
        grid_reasons = [
            f"Day 2 detector found {grid_info.get('axis_count', 0)} candidate axes in {grid_info.get('system_count', 0)} system(s)."
        ]
        if mode != "vector":
            grid_reasons.append("Raster grid evidence is less reliable; verify labels and axes.")
    else:
        grid_rating = "low" if is_scan_document else "medium"
        grid_reasons = [
            "No existing grid was detected; reference-grid generation may be needed."
        ]

    return {
        "door_detection": _rating(door_reasons, door_rating),
        "window_detection": _rating(window_reasons, window_rating),
        "schedule_extraction": _rating(schedule_reasons, schedule_rating),
        "grid_detection": _rating(grid_reasons, grid_rating),
    }


def _combine_suitability(pages: list[dict]) -> dict:
    order = {"not_suitable": 0, "low": 1, "medium": 2, "high": 3}
    tasks = ("door_detection", "window_detection", "schedule_extraction", "grid_detection")
    result = {}
    for task in tasks:
        best_rating = "not_suitable"
        best_pages = []
        reasons = []
        for page in pages:
            entry = page["suitability"][task]
            rating = entry["rating"]
            if order.get(rating, 0) > order.get(best_rating, 0):
                best_rating = rating
                best_pages = [page["page_number"]]
                reasons = list(entry["reasons"])
            elif rating == best_rating and rating != "not_suitable":
                best_pages.append(page["page_number"])
        result[task] = {
            "rating": best_rating,
            "pages": best_pages,
            "reasons": reasons or [f"No page is suitable for {task.replace('_', ' ')}."],
        }
    return result


def _scan_visual_features(pdf_bytes: bytes, page_number: int) -> dict:
    """Cheap page-layout features for scanned book pages (no OCR/model)."""
    import cv2

    from . import rendering

    image = rendering.render_page_bgr(pdf_bytes, page_number, 100.0, upright=True)
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    blue, green, red = cv2.split(image.astype(np.int16))
    blue_fraction = float(
        (((blue > red + 12) & (green > red + 4) & (blue > 140) & (red < 235))).mean()
    )
    # Scanned books are printed on tinted stock. The thresholds were first
    # tuned while the renderer swapped red and blue, so the "blue" paper they
    # matched was really cream. Both hues are measured; either marks a scan.
    warm_fraction = float(
        (((red > blue + 12) & (green > blue + 4) & (red > 140) & (blue < 235))).mean()
    )
    ink = (grey < 140).astype(np.uint8) * 255
    height, width = ink.shape
    kernel_h = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, width // 25), 1))
    kernel_v = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, height // 25)))
    long_lines = cv2.bitwise_or(
        cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel_h),
        cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel_v),
    )
    ink_fraction = float((ink > 0).mean())
    line_fraction = float((long_lines > 0).mean())
    return {
        "blue_background_fraction": round(blue_fraction, 4),
        "warm_background_fraction": round(warm_fraction, 4),
        "tinted_background_fraction": round(max(blue_fraction, warm_fraction), 4),
        "ink_fraction": round(ink_fraction, 4),
        "long_line_fraction": round(line_fraction, 4),
        "long_line_ratio": round(line_fraction / max(ink_fraction, 1e-6), 4),
    }


def _paper_tint(visual_features: dict | None) -> float:
    """Share of the page that is tinted paper, cool or warm."""
    visual = visual_features or {}
    return max(
        float(visual.get("tinted_background_fraction", 0.0) or 0.0),
        float(visual.get("blue_background_fraction", 0.0) or 0.0),
    )


def _scan_page_evidence(
    pdf_bytes: bytes,
    page_number: int,
    vector,
    mode: str,
    path_stats: dict,
) -> dict:
    """Per-page scan evidence; never depends on how many pages the book has."""
    visual_features = None
    tint = 0.0
    ink = 0.0
    ratio = 0.0
    vector_segments = len(vector.segments)
    text_items = len(vector.texts)
    image_coverage = float(getattr(vector, "image_coverage", 0.0) or 0.0)
    if mode in ("raster", "hybrid"):
        try:
            visual_features = _scan_visual_features(pdf_bytes, page_number)
            tint = _paper_tint(visual_features)
            ink = float(visual_features.get("ink_fraction", 0.0))
            ratio = float(visual_features.get("long_line_ratio", 0.0))
        except Exception:
            visual_features = None
    if mode == "vector":
        is_scan = False
        reason = "This page has vector line work and text; not a scan."
    elif tint >= 0.35 and ink < 0.5:
        is_scan = True
        reason = "Tinted-paper scan background detected on this page."
    elif vector_segments < 5 and text_items < 5 and image_coverage >= 0.5:
        is_scan = True
        reason = "Raster image page with no vector line or text layer."
    elif tint >= 0.35 and ink >= 0.5:
        is_scan = True
        reason = "Tinted-paper cover scan detected on this page."
    else:
        is_scan = False
        reason = "Digital raster/hybrid page with its own vector evidence."
    return {
        "is_scan_page": is_scan,
        "reason": reason,
        "mode": mode,
        "vector_segments": vector_segments,
        "text_items": text_items,
        "image_coverage": round(image_coverage, 4),
        "blue_background_fraction": round(float((visual_features or {}).get("blue_background_fraction", 0.0)), 4),
        "tinted_background_fraction": round(tint, 4),
        "ink_fraction": round(ink, 4),
        "long_line_ratio": round(ratio, 4),
        "visual_features": visual_features,
    }


def _eligible_regions(regions: list[dict]) -> list[list[float]]:
    cores = [region["bbox"] for region in regions if region["kind"] == "floor_plan_core"]
    if cores:
        return cores
    likely = [
        region["bbox"]
        for region in regions
        if region["kind"] == "plan_sheet_region" and region.get("likely_kind") == "floor_plan_likely"
    ]
    if likely:
        return likely
    return [
        region["bbox"] for region in regions if region["kind"] == "plan_sheet_region"
    ]


# ---------------------------------------------------------------------------
# Page inspection
# ---------------------------------------------------------------------------
def inspect_page(
    pdf_bytes: bytes,
    page_number: int,
    *,
    config,
    is_scan_document: bool | None = None,
    page_count_doc: int = 1,
    include_grid: bool = True,
) -> dict:
    """Inspect one page; returns a JSON-serialisable dictionary.

    Scan classification uses evidence from this page alone. The legacy
    ``is_scan_document`` argument is accepted for callers that explicitly
    override it; no caller passes a book-level page count any more.
    """
    from grids.detection.raster import extract_raster, render_page
    from grids.detection.vector import extract_vector

    started = time.perf_counter()
    vector = extract_vector(
        pdf_bytes, page_number, config.bubble_min_radius_pt, config.bubble_max_radius_pt
    )
    mode = _classify_mode(vector)
    path_stats = _path_stats(pdf_bytes, page_number)
    texts = [item.text for item in vector.texts]
    sample_text = texts[:30]

    geometry_for_regions = vector
    raster_info = None
    raster = None
    scan_evidence = _scan_page_evidence(pdf_bytes, page_number, vector, mode, path_stats)
    if is_scan_document is not None:
        scan_evidence["is_scan_page"] = bool(is_scan_document)
        scan_evidence["reason"] = "Explicitly supplied by caller."
    is_scan_page = bool(scan_evidence["is_scan_page"])
    visual_features = scan_evidence.get("visual_features")
    if mode in ("raster", "hybrid"):
        raster = render_page(pdf_bytes, page_number, config)
        raster_geometry = extract_raster(raster, config)
        raster_info = {
            "segments": len(raster_geometry.segments),
            "circles": len(raster_geometry.circles),
            "total_line_length_pt": round(
                sum(seg.length for seg in raster_geometry.segments), 1
            ),
        }
        if mode == "raster" or is_scan_page:
            geometry_for_regions = raster_geometry
            geometry_for_regions.frame = vector.frame
            geometry_for_regions.image_coverage = 1.0
            if not is_scan_page:
                # A text layer on a single-page raster export helps schedule detection.
                geometry_for_regions.texts = vector.texts
                geometry_for_regions.chars = vector.chars

    regions, region_source = _detect_plan_regions(geometry_for_regions, mode, raster)
    scale = _scale_info(texts)
    schedules = _schedule_info(texts, regions, geometry_for_regions, [])
    tags = _tags_info(texts)
    drawing_types, primary_type = _drawing_types(
        texts,
        regions,
        schedules,
        tags,
        mode,
        page_count_doc,
        is_scan_document=is_scan_page,
        visual_features=visual_features,
    )
    grid_info = (
        _grid_information(pdf_bytes, page_number, config, vector, drawing_types)
        if include_grid
        else {
            "status": "not_run",
            "reason": "Grid detection skipped by command option.",
            "evidence": {"vector_circles": len(vector.circles), "short_labels": 0},
            "axes": [],
            "systems": [],
        }
    )
    if "floor_plan" not in drawing_types:
        regions = []
    suitability = _suitability(
        mode=mode,
        drawing_types=drawing_types,
        regions=regions,
        geometry=geometry_for_regions,
        grid_info=grid_info,
        schedules=schedules,
        is_scan_document=is_scan_page,
        page_count_doc=page_count_doc,
        path_stats=path_stats,
    )
    excluded = _excluded_regions(regions, geometry_for_regions, schedules)
    eligible_boxes = _eligible_regions(regions) if "floor_plan" in drawing_types else []
    for region in regions:
        if region["kind"] != "plan_sheet_region":
            continue
        if region["bbox"] in eligible_boxes:
            continue
        if region.get("likely_kind") == "elevation_or_title_likely":
            excluded.append(
                {"bbox": region["bbox"], "reason": "likely_elevation_or_title"}
            )

    segments = vector.segments
    horizontal = sum(1 for seg in segments if seg.angle < 2 or seg.angle > 178)
    vertical = sum(1 for seg in segments if 88 <= seg.angle <= 92)
    other = len(segments) - horizontal - vertical
    rotation = 0
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes), strict=False)
        rotation = int(reader.pages[page_number - 1].get("/Rotate", 0) or 0) % 360
    except Exception:
        rotation = 0
    visual_landscape = (
        vector.frame.width > vector.frame.height
        if rotation in (0, 180)
        else vector.frame.height > vector.frame.width
    )
    orientation = "landscape" if visual_landscape else "portrait" if vector.frame.height > vector.frame.width else "square"

    result = {
        "page_number": page_number,
        "width_pt": round(vector.frame.width, 3),
        "height_pt": round(vector.frame.height, 3),
        "rotation_deg": rotation,
        "orientation": orientation,
        "classification": mode,
        "text_layer": bool(texts),
        "text_elements": len(vector.texts),
        "character_count": len(vector.chars),
        "text_sample": sample_text,
        "geometric_primitives": {
            "vector_paths": path_stats.get("paths", 0) if "error" not in path_stats else 0,
            "line_segments": len(segments),
            "circles": len(vector.circles),
            "vector_curves": path_stats.get("curve_ops", 0) if "error" not in path_stats else 0,
            "rectangles": path_stats.get("rect_ops", 0) if "error" not in path_stats else 0,
            "raster_segments": raster_info["segments"] if raster_info else 0,
        },
        "line_segments": {
            "count": len(segments),
            "total_length_pt": round(sum(seg.length for seg in segments), 1),
            "horizontal": horizontal,
            "vertical": vertical,
            "other": other,
            "dashed": sum(1 for seg in segments if seg.dash),
        },
        "curves_arcs": {
            "vector_curve_ops": path_stats.get("curve_ops", 0) if "error" not in path_stats else 0,
            "detected_circles": len(vector.circles),
            "raster_circles": raster_info["circles"] if raster_info else 0,
        },
        "embedded_images": {
            "count": path_stats.get("images", 0) if "error" not in path_stats else 0,
            "coverage": round(float(vector.image_coverage), 4),
        },
        "raster_analysis": raster_info,
        "scale": scale,
        "drawing_types": drawing_types,
        "primary_type": primary_type,
        "plan_regions": regions,
        "eligible_detection_regions": _eligible_regions(regions)
        if "floor_plan" in drawing_types
        else [],
        "excluded_regions": excluded,
        "schedules": schedules,
        "door_window_tags": tags,
        "grid_information": grid_info,
        "suitability": suitability,
        "scan_evidence": {
            key: value for key, value in scan_evidence.items() if key != "visual_features"
        },
        "processing_s": round(time.perf_counter() - started, 2),
    }
    if visual_features is not None:
        result["visual_features"] = visual_features
    if "error" in path_stats:
        result["path_stats_error"] = path_stats["error"]
    return _jsonable(result)


# ---------------------------------------------------------------------------
# Document inspection and manifest
# ---------------------------------------------------------------------------
def _load_annotation_index(annotations_dir: Path) -> dict:
    """Index exported reference annotation files by (sha256, page)."""
    index: dict[tuple[str, int], dict] = {}
    if not annotations_dir.exists():
        return index
    for path in sorted(annotations_dir.glob("*.json")):
        try:
            payload = annotation_schema.load_annotation_file(path)
        except annotation_schema.AnnotationError:
            continue
        for document in payload.get("documents", []):
            sha = document.get("sha256", "")
            for page in document.get("pages", []):
                key = (sha, int(page.get("page_number", 0)))
                entry = index.setdefault(
                    key,
                    {"files": [], "object_count": 0, "fully_annotated": False, "sets": []},
                )
                entry["files"].append(path.name)
                entry["object_count"] += len(page.get("objects", []))
                entry["sets"].append(payload.get("annotation_set", {}).get("version_label", path.stem))
                if page.get("annotation_status") == "fully_annotated":
                    entry["fully_annotated"] = True
    return index


def _annotation_status(index: dict, sha256: str, page_number: int) -> str:
    entry = index.get((sha256, page_number))
    if not entry:
        return "unannotated"
    if entry["fully_annotated"]:
        return "fully_annotated"
    if entry["object_count"] > 0:
        return "annotated"
    return "unannotated"


def inspect_document(
    path: Path,
    *,
    private_dir: Path,
    config,
    include_grid: bool = True,
    cache: dict | None = None,
    cache_key: str | None = None,
) -> dict:
    from pypdf import PdfReader

    started = time.perf_counter()
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    reader = PdfReader(io.BytesIO(data), strict=False)
    page_count = len(reader.pages)
    metadata = {}
    try:
        metadata = {str(k): str(v) for k, v in (reader.metadata or {}).items() if k}
    except Exception:
        metadata = {}
    family = family_for(path.name)
    split, split_reason = split_for(family)
    pages = []
    for page_number in range(1, page_count + 1):
        cached = None
        if cache is not None and cache_key:
            cached = cache.get(f"{cache_key}:{page_number}")
        if cached is not None:
            page_info = cached
        else:
            page_info = inspect_page(
                data,
                page_number,
                config=config,
                page_count_doc=page_count,
                include_grid=include_grid,
            )
            if cache is not None and cache_key:
                cache[f"{cache_key}:{page_number}"] = page_info
        pages.append(page_info)
    classes = Counter(page["classification"] for page in pages)
    types = sorted({kind for page in pages for kind in page["drawing_types"]})
    document_suitability = _combine_suitability(pages)
    scales = {
        "ratios": sorted({ratio for page in pages for ratio in page["scale"]["ratios"]}),
        "paper_sizes": sorted({size for page in pages for size in page["scale"]["paper_sizes"]}),
    }
    tags_doors = sorted({tag for page in pages for tag in page["door_window_tags"]["doors"]})
    tags_windows = sorted({tag for page in pages for tag in page["door_window_tags"]["windows"]})
    return {
        "filename": path.name,
        "relative_path": str(path.relative_to(private_dir)) if private_dir in path.parents else path.name,
        "sha256": digest,
        "size_bytes": len(data),
        "page_count": page_count,
        "metadata": metadata,
        "family": family,
        "project": PROJECT_NAMES.get(family, family),
        "split": split,
        "split_reason": split_reason,
        "classification": {
            "vector_pages": classes.get("vector", 0),
            "raster_pages": classes.get("raster", 0),
            "hybrid_pages": classes.get("hybrid", 0),
            "primary": classes.most_common(1)[0][0] if classes else "unknown",
        },
        "drawing_types": types,
        "scale": scales,
        "door_window_tags": {"doors": tags_doors[:80], "windows": tags_windows[:80]},
        "suitability": document_suitability,
        "pages": pages,
        "processing_s": round(time.perf_counter() - started, 2),
    }


class _LightGeometry:
    """Adapter so the suitability helper can be re-run without geometry."""

    def __init__(self, regions):
        self.segments = []
        self.frame = type("_Frame", (), {"width": 1, "height": 1, "x": 0, "y": 0})()


def discover_dataset(
    private_dir: str | Path,
    *,
    config=None,
    include_grid: bool = True,
    cache: dict | None = None,
    annotations_dir: str | Path | None = None,
    progress=None,
) -> dict:
    """Inspect every PDF in ``private_dir`` and return the manifest."""
    from grids.detection.config import GridDetectionConfig

    private = Path(private_dir).resolve()
    if config is None:
        config = GridDetectionConfig(raster_dpi=120, ocr_enabled=False)
    annotation_index = _load_annotation_index(
        Path(annotations_dir) if annotations_dir else private / "annotations"
    )
    documents = []
    for path in sorted(private.glob("*.pdf")):
        if progress:
            progress(f"Inspecting {path.name}")
        document = inspect_document(
            path,
            private_dir=private,
            config=config,
            include_grid=include_grid,
            cache=cache,
            cache_key=hashlib.sha256(path.read_bytes()).hexdigest()[:16],
        )
        # Annotation status comes from exported reference files on disk.
        for page in document["pages"]:
            page["annotation_status"] = _annotation_status(
                annotation_index, document["sha256"], page["page_number"]
            )
        statuses = [page["annotation_status"] for page in document["pages"]]
        if statuses and all(status == "fully_annotated" for status in statuses):
            document["annotation_status"] = "fully_annotated"
        elif any(status != "unannotated" for status in statuses):
            document["annotation_status"] = "annotated"
        else:
            document["annotation_status"] = "unannotated"
        for page in document["pages"]:
            page["split"] = document["split"]
            page["family"] = document["family"]
        documents.append(document)

    manifest = {
        "schema_version": 1,
        "kind": "grandee_dataset_manifest",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "dataset": {
            "document_count": len(documents),
            "page_count": sum(doc["page_count"] for doc in documents),
            "total_bytes": sum(doc["size_bytes"] for doc in documents),
            "classification": dict(
                Counter(doc["classification"]["primary"] for doc in documents)
            ),
            "splits": {
                split: sorted({doc["family"] for doc in documents if doc["split"] == split})
                for split in ("development", "evaluation", "unassigned")
            },
            "split_policy": (
                "Split by project/drawing family. Near-identical drawings and revisions of "
                "the same project stay in one split. Evaluation families are held out from "
                "algorithm tuning and used for final measurement."
            ),
        },
        "documents": documents,
    }
    return _jsonable(manifest)


def render_manifest_assets(
    manifest: dict,
    private_dir: str | Path,
    rendered_dir: str | Path,
    *,
    dpi_preview: float = 110.0,
    dpi_crop: float = 200.0,
    progress=None,
) -> dict:
    """Render representative pages, contact sheets and plan-region crops."""
    from . import rendering

    private = Path(private_dir).resolve()
    rendered = Path(rendered_dir).resolve()
    rendered.mkdir(parents=True, exist_ok=True)
    pages_dir = rendered / "pages"
    contacts_dir = rendered / "contact_sheets"
    crops_dir = rendered / "crops"
    for directory in (pages_dir, contacts_dir, crops_dir):
        directory.mkdir(parents=True, exist_ok=True)

    assets = {"pages": [], "contact_sheets": [], "crops": [], "overview": None}
    overview_tiles = []
    for document in manifest["documents"]:
        path = private / document["relative_path"]
        slug = _slug(document["filename"])
        if progress:
            progress(f"Rendering {document['filename']}")
        # Representative page previews: first page, plus any plan pages for
        # multi-page documents (limited to the first 12 plan pages).
        representative = [1]
        if document["page_count"] > 1:
            plan_pages = [
                page["page_number"]
                for page in document["pages"]
                if "floor_plan" in page["drawing_types"]
            ][:12]
            representative = sorted(set(representative + plan_pages))
        for page_number in representative:
            out = pages_dir / f"{slug}_p{page_number}.png"
            try:
                rendering.render_preview(
                    path, page_number, out, dpi=dpi_preview, upright=True
                )
                assets["pages"].append(
                    {"filename": document["filename"], "page_number": page_number, "path": str(out.relative_to(rendered))}
                )
            except Exception as exc:
                assets["pages"].append(
                    {"filename": document["filename"], "page_number": page_number, "error": f"{type(exc).__name__}: {exc}"}
                )
        # Contact sheet (all pages for multi-page; first page tile for single).
        contact_out = contacts_dir / f"{slug}.png"
        try:
            page_numbers = list(range(1, document["page_count"] + 1)) if document["page_count"] > 1 else [1]
            rendering.contact_sheet_for_pdf(
                path,
                contact_out,
                page_numbers=page_numbers,
                dpi=40.0,
                columns=5 if document["page_count"] > 1 else 1,
                cell_width=220,
                cell_height=285,
                upright=True,
            )
            assets["contact_sheets"].append(
                {"filename": document["filename"], "path": str(contact_out.relative_to(rendered))}
            )
            if document["page_count"] == 1:
                tile = rendering.render_page_bgr(path, 1, dpi=45, upright=True)
                overview_tiles.append((tile, document["filename"][:28]))
        except Exception as exc:
            assets["contact_sheets"].append(
                {"filename": document["filename"], "error": f"{type(exc).__name__}: {exc}"}
            )
        # Plan-region crops (eligible cores first, then sheet regions).
        for page in document["pages"]:
            regions = [
                region
                for region in page["plan_regions"]
                if region["kind"] in ("floor_plan_core", "plan_sheet_region")
            ]
            if "schedule" in page["drawing_types"]:
                regions = regions[:2]
            for index, region in enumerate(regions[:4]):
                out = crops_dir / f"{slug}_p{page['page_number']}_{region['kind']}_{index + 1}.png"
                try:
                    crop = rendering.crop_region_from_pdf(
                        path,
                        page["page_number"],
                        region["bbox"],
                        dpi=dpi_crop,
                        margin=0.015,
                        max_width=2000,
                    )
                    if page.get("rotation_deg"):
                        crop = _rotate_crop(crop, int(page["rotation_deg"]))
                    rendering.save_png(out, crop)
                    assets["crops"].append(
                        {
                            "filename": document["filename"],
                            "page_number": page["page_number"],
                            "region_id": region["id"],
                            "kind": region["kind"],
                            "bbox": region["bbox"],
                            "path": str(out.relative_to(rendered)),
                        }
                    )
                except Exception as exc:
                    assets["crops"].append(
                        {
                            "filename": document["filename"],
                            "page_number": page["page_number"],
                            "region_id": region["id"],
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
    if overview_tiles:
        overview_out = contacts_dir / "overview_document_first_pages.png"
        try:
            rendering.make_contact_sheet(
                overview_tiles,
                columns=4,
                cell_width=260,
                cell_height=340,
                out_path=overview_out,
            )
            assets["overview"] = str(overview_out.relative_to(rendered))
        except Exception as exc:
            assets["overview_error"] = f"{type(exc).__name__}: {exc}"
    return assets


def _rotate_crop(image: np.ndarray, degrees_clockwise: int) -> np.ndarray:
    import cv2

    degrees = degrees_clockwise % 360
    if degrees == 90:
        return cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
    if degrees == 180:
        return cv2.rotate(image, cv2.ROTATE_180)
    if degrees == 270:
        return cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return image


def manifest_summary_markdown(manifest: dict) -> str:
    """Factual markdown summary of a dataset manifest."""
    lines = [
        "# Dataset discovery summary",
        "",
        f"- Documents: {manifest['dataset']['document_count']}",
        f"- Pages: {manifest['dataset']['page_count']}",
        f"- Primary classifications: {manifest['dataset']['classification']}",
        "",
        "## Documents",
        "",
        "| File | Pages | Primary format | Types | Split | Doors | Windows | Scale |",
        "| --- | ---: | --- | --- | --- | --- | --- | --- |",
    ]
    for doc in manifest["documents"]:
        lines.append(
            f"| {doc['filename']} | {doc['page_count']} | {doc['classification']['primary']} | "
            f"{', '.join(doc['drawing_types'][:4])} | {doc['split']} | "
            f"{doc['suitability']['door_detection']['rating']} | "
            f"{doc['suitability']['window_detection']['rating']} | "
            f"{', '.join(doc['scale']['ratios']) or '—'} |"
        )
    lines += [
        "",
        "## Split",
        "",
    ]
    for split, families in manifest["dataset"]["splits"].items():
        lines.append(f"- **{split}**: {', '.join(families) or '—'}")
    lines.append("")
    return "\n".join(lines)
