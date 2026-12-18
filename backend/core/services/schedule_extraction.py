"""Stage 4D: door/window schedule extraction from a selected PDF region.

Pure extraction helpers reuse the cached pdfminer vector page (embedded
characters, words and ruled lines) and never send sheets externally. Two
strategies are compared on the same cached primitives: ruled-line grids and
text-alignment rows/columns. PDFplumber is used only if it is importable; the
installed environment lacks it, so the compatibility result is recorded and the
internal strategies are used. Local OCR is attempted only for empty/unreadable
cells when a local Tesseract binary is available.
"""
from __future__ import annotations

import bisect
import io
import math
import re
import time
from collections import defaultdict
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

from core.services import opening_geometry

DETECTOR_VERSION = "schedule-extract-4"

DEFAULT_SETTINGS: dict = {
    "version": DETECTOR_VERSION,
    "rule_axis_tolerance_deg": 2.0,
    "rule_cluster_tolerance_pt": 2.0,
    "min_rule_length_pt": 8.0,
    "row_tolerance_pt": 4.0,
    "column_gap_pt": 5.0,
    "header_scan_rows": 8,
    "min_cell_area_pt2": 4.0,
    "ocr_min_cell_pt2": 24.0,
}

HEADER_ALIASES = {
    "mark": (
        "mark",
        "id",
        "doorid",
        "windowid",
        "type",
        "code",
        "ref",
        "reference",
        "symbol",
        "tag",
        "doortype",
        "windowtype",
        "typemark",
        "scheduremark",
        "doorno",
        "windowno",
        "dcode",
        "wcode",
        "d mark",
        "w mark",
        "door",
        "window",
    ),
    "qty": (
        "qty",
        "quantity",
        "count",
        "total",
        "totalqty",
        "totalquantity",
        "nos",
        "numberrequired",
        "norequired",
        "no required",
        "number",
        "nooff",
        "no of",
    ),
    "width": ("width", "wide", "w", "widthmm", "wmm", "openingwidth", "width mm", "width (mm)", "width (m)"),
    "height": ("height", "high", "h", "heightmm", "hmm", "openingheight", "height mm", "height (mm)", "height (m)"),
    "units": ("units", "unit", "uom", "unitofmeasure", "unit of measure", "units of measure", "measurementunits", "dimensionunits"),
    "material": (
        "material",
        "materials",
        "finish",
        "finishes",
        "frame",
        "doorframe",
        "windowframe",
        "doormaterial",
        "windowmaterial",
        "construction",
        "type of material",
    ),
    "description": (
        "description",
        "desc",
        "doordescription",
        "windowdescription",
        "specification",
        "spec",
    ),
    "floor_scope": (
        "floor",
        "floors",
        "home story",
        "home storey",
        "level",
        "storey",
        "story",
        "building",
        "location",
        "scope",
        "area",
        "floorlevel",
        "floor level",
    ),
}

# Separate ruled frames tried as schedules when a region may hold several
# tables. The largest frames are kept; a region with more rule crossings than
# the pair limit is a drawing, not a schedule, and is left unsplit.
MAX_FRAMES = 24
MAX_FRAME_RULE_PAIRS = 4_000_000
FRAME_PAD_PT = 3.0

MARK_VALUE = re.compile(r"^[A-Za-z]{0,4}[\s._/-]?\d{1,4}[A-Za-z]?$")
NUMBER_VALUE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")
CONTINUATION_TEXT = re.compile(r"(continued|cont\.?d|cont'd|continuation|sheet\s+\d+\s+of\s+\d+)", re.IGNORECASE)


def resolve_settings(overrides: dict | None) -> dict:
    merged = dict(DEFAULT_SETTINGS)
    if overrides:
        for key, value in overrides.items():
            if key == "version" or key not in merged:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if not math.isfinite(float(value)) or float(value) <= 0:
                continue
            merged[key] = float(value)
    return merged


def _round(value: float, places: int = 6) -> float:
    return round(float(value), places)


def _norm_box(box_pt, width, height) -> list[float]:
    x0, y0, x1, y1 = box_pt
    return [
        _round(min(x0, x1) / width),
        _round(min(y0, y1) / height),
        _round(max(x0, x1) / width),
        _round(max(y0, y1) / height),
    ]


def _norm_point(point, width, height) -> list[float]:
    return [_round(point[0] / width), _round(point[1] / height)]


def _page_box(region, width, height):
    return (
        float(region[0]) * width,
        float(region[1]) * height,
        float(region[2]) * width,
        float(region[3]) * height,
    )


def _crop_local_vector(vector):
    """Use the unrotated CropBox origin for table geometry and OCR cells."""
    frame = getattr(vector, "frame", None)
    if frame is None or (frame.x == 0 and frame.y == 0):
        return vector
    return SimpleNamespace(
        lines=[replace(line, x0=line.x0 - frame.x, y0=line.y0 - frame.y,
                       x1=line.x1 - frame.x, y1=line.y1 - frame.y) for line in vector.lines],
        chars=[replace(char, cx=char.cx - frame.x, cy=char.cy - frame.y) for char in vector.chars],
        texts=[replace(word, cx=word.cx - frame.x, cy=word.cy - frame.y) for word in vector.texts],
        image_coverage=vector.image_coverage,
    )


def normalize_header(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (text or "").lower())).strip()


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


_HEADER_FIELDS = {_compact(alias): field for field, aliases in HEADER_ALIASES.items() for alias in aliases}


# CAD schedules clip a heading that is wider than its column and mark the cut
# with dots ("QUANTI.."). Such a stem maps only when every heading it could
# abbreviate names the same field, so an ambiguous stem stays unmapped.
_TRUNCATED_HEADER = re.compile(r"(?:\.{2,}|\u2026)\s*$")
_MIN_TRUNCATED_STEM = 4


def map_header_phrase(text: str) -> str | None:
    compact = _compact(text)
    field = _HEADER_FIELDS.get(compact)
    if field is not None or len(compact) < _MIN_TRUNCATED_STEM or not _TRUNCATED_HEADER.search(text or ""):
        return field
    candidates = {mapped for alias, mapped in _HEADER_FIELDS.items() if alias.startswith(compact)}
    return candidates.pop() if len(candidates) == 1 else None


def normalize_mark(raw: str) -> tuple[str, str]:
    """Return (display proposed mark, canonical key) from raw mark text."""
    cleaned = re.sub(r"\s+", " ", (raw or "").strip()).upper()
    canonical = re.sub(r"[^A-Z0-9]+", "", cleaned)
    return cleaned, canonical


def _chars_in_region(vector_data, region_box_pt, width, height) -> list[dict]:
    x0, y0, x1, y1 = region_box_pt
    rows = []
    for char in getattr(vector_data, "chars", []) or []:
        if not char.text:
            continue
        if not (x0 - 2 <= char.cx <= x1 + 2 and y0 - 2 <= char.cy <= y1 + 2):
            continue
        rows.append(
            {
                "text": char.text,
                "cx": float(char.cx),
                "cy": float(char.cy),
                "width": float(char.width or 0),
                "height": float(char.height or 0),
                "x0": float(char.cx - (char.width or 0) / 2),
                "x1": float(char.cx + (char.width or 0) / 2),
                "y0": float(char.cy - (char.height or 0) / 2),
                "y1": float(char.cy + (char.height or 0) / 2),
            }
        )
    return rows


def _words_in_region(vector_data, region_box_pt, chars) -> list[dict]:
    x0, y0, x1, y1 = region_box_pt
    words = []
    for item in getattr(vector_data, "texts", []) or []:
        text = (item.text or "").strip()
        if not text:
            continue
        if not (x0 - 2 <= item.cx <= x1 + 2 and y0 - 2 <= item.cy <= y1 + 2):
            continue
        words.append(
            {
                "text": text,
                "cx": float(item.cx),
                "cy": float(item.cy),
                "width": float(item.width or 0),
                "height": float(item.height or 0),
                "x0": float(item.cx - (item.width or 0) / 2),
                "x1": float(item.cx + (item.width or 0) / 2),
                "y0": float(item.cy - (item.height or 0) / 2),
                "y1": float(item.cy + (item.height or 0) / 2),
                "source": item.source,
            }
        )
    if len(words) >= 2:
        return words
    # Fallback: build words from embedded characters when word grouping is poor.
    if not chars:
        return words
    ordered = sorted(chars, key=lambda c: (-c["cy"], c["cx"]))
    groups: list[list[dict]] = []
    for char in ordered:
        placed = False
        for group in groups:
            ref = group[-1]
            tolerance = max(3.0, 0.5 * max(ref["height"], char["height"], 1.0))
            if abs(char["cy"] - ref["cy"]) <= tolerance:
                gap = char["x0"] - ref["x1"]
                if -1.0 <= gap <= max(4.0, 0.9 * max(ref["height"], char["height"], 1.0)):
                    group.append(char)
                    placed = True
                    break
        if not placed:
            groups.append([char])
    built = []
    for group in groups:
        group.sort(key=lambda c: c["x0"])
        text = "".join(c["text"] for c in group)
        if not text.strip():
            continue
        bx0 = min(c["x0"] for c in group)
        bx1 = max(c["x1"] for c in group)
        by0 = min(c["y0"] for c in group)
        by1 = max(c["y1"] for c in group)
        built.append(
            {
                "text": text.strip(),
                "cx": (bx0 + bx1) / 2,
                "cy": (by0 + by1) / 2,
                "width": bx1 - bx0,
                "height": by1 - by0,
                "x0": bx0,
                "x1": bx1,
                "y0": by0,
                "y1": by1,
                "source": "embedded_chars",
            }
        )
    return built


def _chars_to_text(chars: list[dict]) -> str:
    if not chars:
        return ""
    ordered = sorted(chars, key=lambda c: (-c["cy"], c["cx"]))
    lines: list[list[dict]] = []
    for char in ordered:
        if not lines:
            lines.append([char])
            continue
        ref = lines[-1][-1]
        tolerance = max(2.5, 0.45 * max(ref["height"], char["height"], 1.0))
        if abs(char["cy"] - ref["cy"]) <= tolerance:
            lines[-1].append(char)
        else:
            lines.append([char])
    parts = []
    for line in lines:
        line.sort(key=lambda c: c["cx"])
        text = ""
        prev = None
        for char in line:
            if prev is not None:
                gap = char["x0"] - prev["x1"]
                if gap > max(1.0, 0.35 * max(char["height"], prev["height"], 1.0)):
                    text += " "
            text += char["text"]
            prev = char
        if text.strip():
            parts.append(text.strip())
    return " ".join(parts).strip()


def _text_in_box(box_pt, chars, words) -> tuple[str, str]:
    x0, y0, x1, y1 = box_pt
    inside_chars = [
        c
        for c in chars
        if x0 - 0.5 <= c["cx"] <= x1 + 0.5 and y0 - 0.5 <= c["cy"] <= y1 + 0.5
    ]
    if inside_chars and (text := _chars_to_text(inside_chars)):
        return text, "embedded_chars"
    inside_words = [
        w
        for w in words
        if x0 - 0.5 <= w["cx"] <= x1 + 0.5 and y0 - 0.5 <= w["cy"] <= y1 + 0.5
    ]
    if inside_words:
        inside_words.sort(key=lambda w: (-w["cy"], w["cx"]))
        return " ".join(w["text"] for w in inside_words).strip(), "embedded_words"
    return "", "empty"


def _rule_segments(vector_data, region_box_pt, settings: dict) -> tuple[list[dict], list[dict]]:
    """Axis-aligned strokes inside the region, clipped to it, before any merging."""
    x0, y0, x1, y1 = region_box_pt
    axis_tol = math.radians(settings["rule_axis_tolerance_deg"])
    min_len = settings["min_rule_length_pt"]
    horizontals = []
    verticals = []
    for line in getattr(vector_data, "lines", []) or []:
        lx0, lx1 = sorted((float(line.x0), float(line.x1)))
        ly0, ly1 = sorted((float(line.y0), float(line.y1)))
        if lx1 < x0 - 2 or lx0 > x1 + 2 or ly1 < y0 - 2 or ly0 > y1 + 2:
            continue
        dx, dy = float(line.x1 - line.x0), float(line.y1 - line.y0)
        length = math.hypot(dx, dy)
        if length < min_len:
            continue
        if abs(dy) <= abs(dx) * math.tan(axis_tol):
            cy = (float(line.y0) + float(line.y1)) / 2
            if not (y0 - 2 <= cy <= y1 + 2):
                continue
            horizontals.append({"y": cy, "x0": max(x0, lx0), "x1": min(x1, lx1), "length": length})
        elif abs(dx) <= abs(dy) * math.tan(axis_tol):
            cx = (float(line.x0) + float(line.x1)) / 2
            if not (x0 - 2 <= cx <= x1 + 2):
                continue
            verticals.append({"x": cx, "y0": max(y0, ly0), "y1": min(y1, ly1), "length": length})
    return horizontals, verticals


def _rules_in_region(vector_data, region_box_pt, settings: dict) -> tuple[list[dict], list[dict]]:
    horizontals, verticals = _rule_segments(vector_data, region_box_pt, settings)
    cluster_tol = settings["rule_cluster_tolerance_pt"]
    return _cluster_rules(horizontals, "y", cluster_tol), _cluster_rules(verticals, "x", cluster_tol)


def _cluster_rules(rules: list[dict], axis: str, tolerance: float) -> list[dict]:
    if not rules:
        return []
    rules = sorted(rules, key=lambda row: row[axis])
    clusters = []
    for rule in rules:
        if clusters and abs(rule[axis] - clusters[-1]["pos"]) <= tolerance:
            cluster = clusters[-1]
            weight = cluster["weight"] + rule["length"]
            cluster["pos"] = (cluster["pos"] * cluster["weight"] + rule[axis] * rule["length"]) / max(weight, 1e-9)
            cluster["weight"] = weight
            if axis == "y":
                cluster["lo"] = min(cluster["lo"], rule["x0"])
                cluster["hi"] = max(cluster["hi"], rule["x1"])
            else:
                cluster["lo"] = min(cluster["lo"], rule["y0"])
                cluster["hi"] = max(cluster["hi"], rule["y1"])
            cluster["count"] += 1
        else:
            clusters.append(
                {
                    "pos": rule[axis],
                    "weight": rule["length"],
                    "lo": rule["x0"] if axis == "y" else rule["y0"],
                    "hi": rule["x1"] if axis == "y" else rule["y1"],
                    "count": 1,
                }
            )
    return clusters


def _rule_runs(segments: list[tuple[float, float, float]], tolerance: float) -> list[tuple[float, float, float]]:
    """Join collinear ``(position, low, high)`` strokes that touch into runs.

    ``_cluster_rules`` merges every stroke at one position, so the top rules of
    two tables drawn side by side become a single rule spanning both. Here a
    gap ends the run, which is what keeps separate tables separate.
    """
    runs: list[tuple[float, float, float]] = []
    band: list[tuple[float, float, float]] = []

    def close_band():
        current = None
        for position, low, high in sorted(band, key=lambda stroke: stroke[1]):
            if current is not None and low <= current[2] + tolerance:
                current[2] = max(current[2], high)
                current[3].append(position)
                continue
            if current is not None:
                runs.append((sum(current[3]) / len(current[3]), current[1], current[2]))
            current = [position, low, high, [position]]
        if current is not None:
            runs.append((sum(current[3]) / len(current[3]), current[1], current[2]))

    for stroke in sorted(segments):
        if band and stroke[0] - band[-1][0] > tolerance:
            close_band()
            band = []
        band.append(stroke)
    close_band()
    return runs


def _ruled_frames(vector_data, region_box_pt, settings: dict) -> list[tuple[float, float, float, float]]:
    """Boxes of the separately ruled frames inside a region, smallest first.

    Rules that cross or touch belong to one frame. Two tables drawn apart share
    no rule, so each comes back as its own frame. So does a sheet border, a
    title block or a diagram: the caller decides which frames are schedules.
    A frame needs three rules each way, the least a header and one row can have.
    """
    horizontals, verticals = _rule_segments(vector_data, region_box_pt, settings)
    tolerance = settings["rule_cluster_tolerance_pt"]
    rows = _rule_runs([(rule["y"], rule["x0"], rule["x1"]) for rule in horizontals], tolerance)
    columns = sorted(_rule_runs([(rule["x"], rule["y0"], rule["y1"]) for rule in verticals], tolerance))
    if len(rows) < 3 or len(columns) < 3 or len(rows) * len(columns) > MAX_FRAME_RULE_PAIRS:
        return []
    parent = list(range(len(rows) + len(columns)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    column_positions = [column[0] for column in columns]
    for row_index, (y, x_low, x_high) in enumerate(rows):
        first = bisect.bisect_left(column_positions, x_low - tolerance)
        last = bisect.bisect_right(column_positions, x_high + tolerance)
        for column_index in range(first, last):
            _, y_low, y_high = columns[column_index]
            if y_low - tolerance <= y <= y_high + tolerance:
                parent[root(row_index)] = root(len(rows) + column_index)
    members: dict[int, tuple[list, list]] = defaultdict(lambda: ([], []))
    for index in range(len(parent)):
        if index < len(rows):
            members[root(index)][0].append(rows[index])
        else:
            members[root(index)][1].append(columns[index - len(rows)])
    frames = [
        (
            min(row[1] for row in frame_rows),
            min(column[1] for column in frame_columns),
            max(row[2] for row in frame_rows),
            max(column[2] for column in frame_columns),
        )
        for frame_rows, frame_columns in members.values()
        if len(frame_rows) >= 3 and len(frame_columns) >= 3
    ]

    def area(box) -> float:
        return (box[2] - box[0]) * (box[3] - box[1])

    return sorted(sorted(frames, key=area, reverse=True)[:MAX_FRAMES], key=area)


def _make_cell_text(box_pt, chars, words, ocr_fn=None, image_coverage=0.0, settings=None):
    text, source = _text_in_box(box_pt, chars, words)
    if text:
        return text, source, None
    width = max(box_pt[2] - box_pt[0], 0.0)
    height = max(box_pt[3] - box_pt[1], 0.0)
    area = width * height
    if ocr_fn is not None and area >= (settings or DEFAULT_SETTINGS)["ocr_min_cell_pt2"] and image_coverage >= 0.35:
        result = ocr_fn(box_pt)
        if result and (result.get("text") or "").strip():
            return result["text"].strip(), "ocr", None
        return "", "ocr_unreadable", "ocr_unreadable_cell"
    if image_coverage >= 0.35 and area >= DEFAULT_SETTINGS["ocr_min_cell_pt2"]:
        return "", "empty_image_cell", "image_only_cell_ocr_unavailable"
    return "", "empty", None


def _grid_table(
    strategy: str,
    row_guides_pt: list[float],
    col_guides_pt: list[float],
    chars,
    words,
    sheet,
    region_box_pt,
    image_coverage,
    ocr_fn,
    settings,
):
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    rows_sorted = sorted(set(round(v, 3) for v in row_guides_pt))
    cols_sorted = sorted(set(round(v, 3) for v in col_guides_pt))
    if len(rows_sorted) < 2 or len(cols_sorted) < 2:
        return None
    # Rows run top to bottom (descending y in PDF user space).
    row_bands = [(rows_sorted[index], rows_sorted[index + 1]) for index in range(len(rows_sorted) - 1)][::-1]
    col_bands = [(cols_sorted[index], cols_sorted[index + 1]) for index in range(len(cols_sorted) - 1)]
    grid = []
    cell_issues = []
    for row_index, (y_bottom, y_top) in enumerate(row_bands):
        cells = []
        row_chars = [char for char in chars if y_bottom - 0.5 <= char["cy"] <= y_top + 0.5]
        row_words = [word for word in words if y_bottom - 0.5 <= word["cy"] <= y_top + 0.5]
        for col_index, (x_left, x_right) in enumerate(col_bands):
            box_pt = (x_left, y_bottom, x_right, y_top)
            text, source, issue = _make_cell_text(
                box_pt, row_chars, row_words, ocr_fn=ocr_fn, image_coverage=image_coverage, settings=settings
            )
            cell = {
                "row_index": row_index,
                "column_index": col_index,
                "box": _norm_box(box_pt, width, height),
                "box_pt": [_round(v, 3) for v in box_pt],
                "text": text,
                "source": source,
            }
            cells.append(cell)
            if issue:
                cell_issues.append(
                    {
                        "kind": issue,
                        "row_index": row_index,
                        "column_index": col_index,
                        "box": cell["box"],
                        "message": "Cell has no readable embedded text; OCR is unavailable or failed.",
                    }
                )
        grid.append({"row_index": row_index, "box": _norm_box((col_bands[0][0], y_bottom, col_bands[-1][1], y_top), width, height), "cells": cells})
    table_box = _norm_box((cols_sorted[0], rows_sorted[0], cols_sorted[-1], rows_sorted[-1]), width, height)
    return {
        "strategy": strategy,
        "box": table_box,
        "row_guides": [_round(v / height) for v in rows_sorted],
        "column_guides": [_round(v / width) for v in cols_sorted],
        "row_guides_pt": [_round(v, 3) for v in rows_sorted],
        "column_guides_pt": [_round(v, 3) for v in cols_sorted],
        "grid": grid,
        "cell_issues": cell_issues,
    }


def _detect_header(grid: list[dict], settings: dict) -> tuple[list[int], dict[int, str]]:
    scan_limit = min(len(grid), int(settings["header_scan_rows"]))
    best_index = None
    best_score = 0
    for index in range(scan_limit):
        cells = [cell["text"].strip() for cell in grid[index]["cells"] if cell["text"].strip()]
        mapped = [map_header_phrase(text) for text in cells]
        score = sum(1 for field in mapped if field)
        if score > best_score:
            best_score = score
            best_index = index
    if best_index is None or best_score < 2:
        # Fallback: first non-empty row with at least two cells.
        for index in range(scan_limit):
            non_empty = [cell for cell in grid[index]["cells"] if cell["text"].strip()]
            if len(non_empty) >= 2:
                best_index = index
                break
    if best_index is None:
        return [], {}
    header_rows = [best_index]
    for index in range(best_index + 1, min(len(grid), best_index + 4)):
        cells = [cell["text"].strip() for cell in grid[index]["cells"] if cell["text"].strip()]
        if not cells:
            continue
        mapped = [map_header_phrase(text) for text in cells]
        keyword_count = sum(1 for field in mapped if field)
        looks_like_mark = any(MARK_VALUE.match(text) for text in cells)
        if keyword_count >= 1 and not looks_like_mark:
            header_rows.append(index)
        else:
            break
    return header_rows, {"best_index": best_index, "score": best_score}


def _map_columns(grid: list[dict], header_rows: list[int]) -> tuple[dict[int, str], dict[int, str]]:
    column_count = len(grid[0]["cells"]) if grid else 0
    column_labels = {}
    for col_index in range(column_count):
        labels = []
        for row_index in header_rows:
            if row_index < len(grid):
                text = grid[row_index]["cells"][col_index]["text"].strip()
                if text and text not in labels:
                    labels.append(text)
        column_labels[col_index] = " ".join(labels).strip()
    mapping: dict[int, str] = {}
    for col_index, label in column_labels.items():
        field = map_header_phrase(label)
        if field and field not in mapping.values():
            mapping[col_index] = field
    # Fallback mark column: first column whose data values look like marks.
    if "mark" not in mapping.values():
        for col_index in range(column_count):
            if col_index in mapping:
                continue
            values = []
            for row_index in range((max(header_rows) + 1) if header_rows else 0, len(grid)):
                text = grid[row_index]["cells"][col_index]["text"].strip()
                if text:
                    values.append(text)
            if values and sum(1 for value in values if MARK_VALUE.match(value)) >= max(1, len(values) // 2):
                mapping[col_index] = "mark"
                break
    return mapping, column_labels


def _parse_qty(raw: str) -> tuple[int | None, bool, str | None]:
    text = (raw or "").strip()
    if not text:
        return None, False, None
    compact = text.replace(",", "")
    if re.fullmatch(r"\d+", compact):
        return int(compact), True, None
    if re.fullmatch(r"\d+\.0+", compact):
        return int(compact.split(".", 1)[0]), True, None
    return None, False, "qty_not_numeric"


def _numeric_value(raw: str, units: str = "") -> str:
    match = re.search(r"[+-]?\d+(?:[.,]\d+)*", (raw or "").strip())
    if not match:
        return ""
    value = match.group(0)
    # A declared metre dimension can use a decimal comma (1,200 m).
    # Otherwise recognise conventionally grouped positive integers (2,400).
    metres = (units or "").strip().lower() == "m" or bool(re.search(r"\d\s*m\b", raw, re.IGNORECASE))
    if not metres and re.fullmatch(r"[+-]?[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?", value):
        value = value.replace(",", "")
    else:
        value = value.replace(",", ".")
    if not NUMBER_VALUE.fullmatch(value):
        return ""
    return format(Decimal(value).normalize(), "f")


def _infer_units(column_labels: dict[int, str], mapping: dict[int, str], rows_raw: list[dict]) -> str:
    for col_index, field in mapping.items():
        if field == "units":
            values = [row["cells"][col_index]["text"].strip() for row in rows_raw]
            values = [value for value in values if value]
            if values:
                return values[0]
    for col_index, label in column_labels.items():
        lower = label.lower()
        if mapping.get(col_index) in ("width", "height"):
            if "mm" in lower:
                return "mm"
            if "(m)" in lower or lower.endswith(" m") or " m " in lower:
                return "m"
    return ""


def _merged_cell_candidates(grid: list[dict], words, sheet) -> list[dict]:
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    if not grid:
        return []
    col_guides = []
    for cell in grid[0]["cells"]:
        col_guides.append(cell["box"][0] * width)
    if grid[0]["cells"]:
        col_guides.append(grid[0]["cells"][-1]["box"][2] * width)
    candidates = []
    for word in words:
        spanned = []
        for col_index in range(len(col_guides) - 1):
            left, right = col_guides[col_index], col_guides[col_index + 1]
            overlap = max(0.0, min(word["x1"], right) - max(word["x0"], left))
            if overlap > 0.25 * max(word["width"], 1e-6):
                spanned.append(col_index)
        if len(spanned) > 1:
            candidates.append(
                {
                    "text": word["text"],
                    "columns": spanned,
                    "box": _norm_box((word["x0"], word["y0"], word["x1"], word["y1"]), width, height),
                    "reason": "text crosses column guides",
                }
            )
    return candidates


def _table_from_grid(
    strategy: str,
    grid_table: dict,
    sheet,
    words,
    settings: dict,
    source_revision: str,
    floor: str,
) -> dict:
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    grid = grid_table["grid"]
    transposed = bool(grid_table.get("transposed"))
    header_rows, header_diag = ([0], {}) if transposed else _detect_header(grid, settings)
    mapping, column_labels = _map_columns(grid, header_rows)
    field_to_col = {field: col for col, field in mapping.items()}
    header_by_column = {col: normalize_header(text) for col, text in column_labels.items() if text.strip()}
    mark_col = field_to_col.get("mark")
    repeated_headings = []
    diagrams_ignored = []
    data_rows = []
    for row_index, row in enumerate(grid):
        if row_index in header_rows:
            continue
        cells = row["cells"]
        texts = [cell["text"].strip() for cell in cells]
        non_empty = [(index, text) for index, text in enumerate(texts) if text]
        if not non_empty:
            continue
        if row_index < (min(header_rows) if header_rows else 0):
            diagrams_ignored.append({"row_index": row_index, "texts": [text for _, text in non_empty]})
            continue
        # A repeated heading restates the headings in their own columns. A row
        # that carries a real mark is data even when other cells happen to
        # read like headings or match text elsewhere in the header row;
        # dropping it would lose a schedule entry without a trace.
        keyword_hits = sum(1 for _, text in non_empty if map_header_phrase(text))
        restated = sum(1 for index, text in non_empty if header_by_column.get(index) == normalize_header(text))
        mark_text = texts[mark_col] if mark_col is not None and mark_col < len(texts) else ""
        carries_mark = bool(mark_text) and not map_header_phrase(mark_text) and (
            header_by_column.get(mark_col) != normalize_header(mark_text)
        )
        if not carries_mark and (keyword_hits >= 2 or restated >= 2):
            repeated_headings.append({"row_index": row_index, "texts": [text for _, text in non_empty]})
            continue
        data_rows.append((row_index, row))
    merged_cells = [] if transposed else _merged_cell_candidates(grid, words, sheet)
    # Continuation marker detection in all region text.
    continuation = any(
        CONTINUATION_TEXT.search(word["text"]) for word in words
    ) or any(
        CONTINUATION_TEXT.search(cell["text"])
        for row in grid
        for cell in row["cells"]
    )
    units_inferred = _infer_units(column_labels, mapping, [row for _, row in data_rows])
    records = []
    for data_index, (row_index, row) in enumerate(data_rows):
        cells = row["cells"]

        def cell_text(field: str) -> str:
            col = field_to_col.get(field)
            if col is None or col >= len(cells):
                return ""
            return cells[col]["text"].strip()

        mark_raw = cell_text("mark")
        proposed_mark, mark_key = normalize_mark(mark_raw)
        qty_raw = cell_text("qty")
        qty, qty_explicit, qty_issue = _parse_qty(qty_raw)
        width_raw = cell_text("width")
        height_raw = cell_text("height")
        units = cell_text("units") or units_inferred
        material = cell_text("material")
        description = cell_text("description")
        # Never inherit the schedule sheet's own floor: blank means the row is
        # unscoped and applies to the explicit pairing scope.
        floor_scope = cell_text("floor_scope")
        issues = []
        if not mark_raw:
            issues.append({"kind": "missing_mark", "message": "Row has no mark/type value."})
        if qty_issue:
            issues.append({"kind": qty_issue, "message": f"Quantity cell {qty_raw!r} is not an explicit integer."})
        source_text = {
            "mark": mark_raw,
            "qty": qty_raw,
            "width": width_raw,
            "height": height_raw,
            "units": cell_text("units"),
            "material": material,
            "description": description,
            "floor_scope": cell_text("floor_scope"),
            "all": [cell["text"] for cell in cells],
        }
        cell_boxes = {
            "mark": cells[field_to_col["mark"]]["box"] if "mark" in field_to_col else [],
            "qty": cells[field_to_col["qty"]]["box"] if "qty" in field_to_col else [],
            "width": cells[field_to_col["width"]]["box"] if "width" in field_to_col else [],
            "height": cells[field_to_col["height"]]["box"] if "height" in field_to_col else [],
            "units": cells[field_to_col["units"]]["box"] if "units" in field_to_col else [],
            "material": cells[field_to_col["material"]]["box"] if "material" in field_to_col else [],
            "description": cells[field_to_col["description"]]["box"] if "description" in field_to_col else [],
            "floor_scope": cells[field_to_col["floor_scope"]].get("source_box", cells[field_to_col["floor_scope"]]["box"])
            if "floor_scope" in field_to_col else [],
        }
        records.append(
            {
                "table_index": 0,
                "row_index": data_index,
                "source_row_index": row_index,
                "row_box": row["box"],
                "cell_boxes": cell_boxes,
                "source_text": source_text,
                "original_text": " | ".join(text for text in [mark_raw, cell_text("qty"), width_raw, height_raw] if text),
                "original_mark": mark_raw,
                "proposed_mark": proposed_mark,
                "normalised_mark": mark_key,
                "mark_key": mark_key,
                "qty": qty,
                "qty_raw": qty_raw,
                "qty_explicit": qty_explicit,
                "width_raw": width_raw,
                "height_raw": height_raw,
                "width_value": _numeric_value(width_raw, units),
                "height_value": _numeric_value(height_raw, units),
                "units": units,
                "material": material,
                "description": description,
                "floor_scope": floor_scope,
                "issues": issues,
                "column_mapping": {field: col for col, field in mapping.items()},
                "source_revision": source_revision,
                "page_number": sheet.page_number,
                "floor": floor,
                "cells": [cell["text"] for cell in cells],
                "source_cell_boxes": [cell.get("source_box", cell["box"]) for cell in cells],
            }
        )
    records, total_rows = _without_total_rows(records)
    # Mark collisions: same canonical key with differing proposed/original marks or duplicate rows.
    by_key: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        if record["mark_key"]:
            by_key[record["mark_key"]].append(record)
    collisions = []
    for key, group in by_key.items():
        if len(group) > 1:
            distinct = {row["proposed_mark"] for row in group}
            if len(distinct) > 1 or len(group) > 1:
                collisions.append({"mark_key": key, "rows": [row["row_index"] for row in group], "marks": sorted({row["original_mark"] for row in group})})
                for row in group:
                    row["mark_collision"] = True
                    row["collision_with"] = sorted(
                        {
                            other["original_mark"]
                            for other in group
                            if other is not row and other["original_mark"] != row["original_mark"]
                        }
                    ) or sorted({other["original_mark"] for other in group if other is not row})
                    row["issues"] = [
                        *row["issues"],
                        {
                            "kind": "mark_collision",
                            "message": f"Normalised mark {key} collides with other rows: {', '.join(sorted({r['original_mark'] for r in group}))}.",
                        },
                    ]
    for record in records:
        record.setdefault("mark_collision", False)
        record.setdefault("collision_with", [])
    schedule_type = "counted" if ("qty" in field_to_col or any(row["qty_explicit"] for row in records)) else "type_only"
    unsupported_features = []
    if continuation:
        unsupported_features.append("continuation_page")
    issues = []
    if header_rows and len(header_rows) > 1:
        issues.append({"kind": "multi_row_header_supported", "message": f"Combined {len(header_rows)} header rows."})
    if diagrams_ignored:
        issues.append({"kind": "diagrams_above_columns_ignored", "message": f"Ignored {len(diagrams_ignored)} row(s) above the header."})
    if repeated_headings:
        issues.append({"kind": "repeated_headings_skipped", "message": f"Skipped {len(repeated_headings)} repeated heading row(s)."})
    if total_rows:
        issues.append({
            "kind": "total_rows_ignored",
            "message": f"Ignored {len(total_rows)} total row(s) that only sum the quantities above: "
                       + ", ".join(str(row["qty"]) for row in total_rows) + ".",
        })
    if merged_cells:
        issues.append({"kind": "merged_cells_detected", "message": f"{len(merged_cells)} cell(s) cross column guides; adjust guides or map manually."})
    if continuation:
        issues.append({"kind": "continuation_page_unsupported", "message": "Continuation marker detected; this page is extracted alone and continuation rows need manual review."})
    issues.extend(grid_table.get("cell_issues", []))
    if not records:
        issues.append({"kind": "no_data_rows", "message": "No data rows were detected below the header."})
    return {
        "table_index": 0,
        "strategy": strategy,
        "transposed": transposed,
        "box": grid_table["box"],
        "row_guides": grid_table["row_guides"],
        "column_guides": grid_table["column_guides"],
        "header_rows": header_rows,
        "header_labels": [column_labels[index] for index in sorted(column_labels)],
        "column_mapping": {field: col for col, field in mapping.items()},
        "column_labels": {str(col): label for col, label in column_labels.items()},
        "schedule_type": schedule_type,
        "unsupported_features": unsupported_features,
        "issues": issues,
        "merged_cells": merged_cells,
        "repeated_headings": repeated_headings,
        "total_rows": total_rows,
        "diagrams_above_columns_ignored": diagrams_ignored,
        "collisions": collisions,
        "units": units_inferred,
        "rows": records,
        "header_diagnostics": header_diag,
    }


def _without_total_rows(records: list[dict]) -> tuple[list[dict], list[dict]]:
    """Separate rows that only total the quantity column from schedule rows.

    A schedule often closes with a row holding nothing but the sum of the
    quantities above it. It describes no opening, so it is reported on the
    table instead of becoming a record with a missing mark. The row must have a
    quantity and no other mapped value, and that quantity must equal the sum of
    at least two marked rows before it; anything else stays a record.
    """
    kept: list[dict] = []
    totals: list[dict] = []
    for record in records:
        other_values = any(
            record[field] for field in ("width_raw", "height_raw", "material", "description", "floor_scope")
        )
        quantities = [
            row["qty"] for row in kept
            if row["original_mark"] and row["qty_explicit"] and row["qty"] is not None
        ]
        if (
            not record["original_mark"]
            and not other_values
            and record["qty_explicit"]
            and record["qty"] is not None
            and len(quantities) >= 2
            and sum(quantities) == record["qty"]
        ):
            totals.append({
                "row_index": record["source_row_index"],
                "qty": record["qty"],
                "texts": [text for text in record["cells"] if text.strip()],
                "row_box": record["row_box"],
            })
            continue
        kept.append(record)
    if totals:
        for index, record in enumerate(kept):
            record["row_index"] = index
    return kept, totals


def _transpose_grid(grid_table):
    grid = []
    for index, items in enumerate(zip(*(row["cells"] for row in grid_table["grid"]))):
        cells = list(items)
        boxes = [cell["box"] for cell in cells]
        box = [min(b[0] for b in boxes), min(b[1] for b in boxes),
               max(b[2] for b in boxes), max(b[3] for b in boxes)]
        grid.append({"row_index": index, "box": box, "cells": cells})
    return {**grid_table, "transposed": True, "grid": grid}


def _read_merged_floor_headings(grid, vector, chars, words, sheet):
    for row in grid["grid"]:
        label, *data_cells = row["cells"]
        if map_header_phrase(label["text"]) != "floor_scope" or not data_cells:
            continue
        left, bottom, _, top = data_cells[0]["box_pt"]
        right = data_cells[-1]["box_pt"][2]
        guides = [left, right]
        for line in vector.lines:
            min_y, max_y = sorted((line.y0, line.y1))
            x = (line.x0 + line.x1) / 2
            if abs(line.x0 - line.x1) <= 0.5 and left + 1 < x < right - 1 and min_y <= bottom + 1 and max_y >= top - 1:
                guides.append(x)
        guides = sorted(set(guides))
        for start, end in zip(guides, guides[1:]):
            box = (start, bottom, end, top)
            text, source = _text_in_box(box, chars, words)
            if not text:
                continue
            source_box = _norm_box(box, sheet.width_pt, sheet.height_pt)
            for cell in data_cells:
                x0, _, x1, _ = cell["box_pt"]
                if start - 1 <= x0 and x1 <= end + 1:
                    cell.update(text=text, source=source, source_box=source_box)


def _column_schedule_candidates(vector, sheet, box, chars, words, coverage, ocr, settings):
    """Find schedules with field labels down the first physical column.

    A shared ruled span across an ID row and at least two other field rows
    establishes the table. Vertical rules must cross that text band, so strokes
    that begin in the elevation drawings cannot split its data columns.
    """
    horizontal, vertical = _rules_in_region(vector, box, settings)
    candidates = {}
    for word in words:
        if map_header_phrase(word["text"]) != "mark":
            continue
        x, y = word["cx"], word["cy"]
        cross = [
            rule for rule in horizontal
            if rule["lo"] < x < rule["hi"] and rule["hi"] - rule["lo"] > 2 * (x - rule["lo"])
        ]
        below = max((rule for rule in cross if rule["pos"] < y), key=lambda r: r["pos"], default=None)
        above = min((rule for rule in cross if rule["pos"] > y), key=lambda r: r["pos"], default=None)
        if not below or not above:
            continue
        left, right = above["lo"], above["hi"]
        height = above["pos"] - below["pos"]
        same_span = [
            rule["pos"] for rule in cross
            if abs(rule["lo"] - left) <= 3 and abs(rule["hi"] - right) <= 3
            and y - 10 * height < rule["pos"] < y + 4 * height
        ]
        if len(same_span) < 4:
            continue
        separators = sorted(rule["pos"] for rule in vertical if left - 3 <= rule["pos"] <= right + 3
                            and rule["lo"] <= below["pos"] + 2 and rule["hi"] >= above["pos"] - 2)
        if len(separators) < 3 or not separators[0] < x < separators[1]:
            continue
        source_rows = []
        for low, high in zip(same_span, same_span[1:]):
            if high - low > height * 2.5:
                continue
            label, _ = _text_in_box((separators[0], low, separators[1], high), chars, words)
            field = map_header_phrase(label)
            if field:
                source_rows.append((field, low, high))
        fields = {row[0] for row in source_rows}
        if "mark" not in fields or len(fields & {"qty", "width", "height", "description", "material"}) < 2:
            continue
        bottom, top = min(row[1] for row in source_rows), max(row[2] for row in source_rows)
        data_top = max(row[2] for row in source_rows if row[0] != "floor_scope")
        cols = sorted(rule["pos"] for rule in vertical if left - 3 <= rule["pos"] <= right + 3
                      and rule["lo"] <= bottom + 2 and rule["hi"] >= data_top - 2)
        if len(cols) < 3:
            continue
        rows = [pos for pos in same_span if bottom <= pos <= top]
        key = (round(cols[0]), round(bottom), round(cols[-1]), round(top))
        if key in candidates:
            continue
        grid = _grid_table("column_schedule", rows, cols, chars, words, sheet, box, coverage, ocr, settings)
        _read_merged_floor_headings(grid, vector, chars, words, sheet)
        table = _table_from_grid("column_schedule", _transpose_grid(grid), sheet, words, settings, sheet.revision, sheet.floor)
        if table["rows"] and all(MARK_VALUE.fullmatch(row["original_mark"]) for row in table["rows"]):
            candidates[key] = table
    return list(candidates.values())


def _ruled_candidate(vector_data, sheet, region_box_pt, chars, words, image_coverage, ocr_fn, settings):
    start = time.perf_counter()
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    horizontals, verticals = _rules_in_region(vector_data, region_box_pt, settings)
    diagnostics = {
        "horizontal_rules": [
            {"y": _round(rule["pos"], 3), "x0": _round(rule["lo"], 3), "x1": _round(rule["hi"], 3), "count": rule["count"]}
            for rule in horizontals
        ],
        "vertical_rules": [
            {"x": _round(rule["pos"], 3), "y0": _round(rule["lo"], 3), "y1": _round(rule["hi"], 3), "count": rule["count"]}
            for rule in verticals
        ],
    }
    if len(horizontals) < 2 or len(verticals) < 2:
        diagnostics["error"] = "insufficient_rules"
        return None, diagnostics, (time.perf_counter() - start) * 1000.0
    row_guides = [rule["pos"] for rule in horizontals]
    col_guides = [rule["pos"] for rule in verticals]
    # Keep only guides spanning a meaningful part of the table region.
    region_width = max(region_box_pt[2] - region_box_pt[0], 1.0)
    region_height = max(region_box_pt[3] - region_box_pt[1], 1.0)
    row_guides = [
        rule["pos"] for rule in horizontals if (rule["hi"] - rule["lo"]) >= max(settings["min_rule_length_pt"], 0.15 * region_width)
    ] or row_guides
    col_guides = [
        rule["pos"] for rule in verticals if (rule["hi"] - rule["lo"]) >= max(settings["min_rule_length_pt"], 0.08 * region_height)
    ] or col_guides
    grid_table = _grid_table(
        "ruled",
        row_guides,
        col_guides,
        chars,
        words,
        sheet,
        region_box_pt,
        image_coverage,
        ocr_fn,
        settings,
    )
    if grid_table is None:
        diagnostics["error"] = "empty_grid"
        return None, diagnostics, (time.perf_counter() - start) * 1000.0
    table = _table_from_grid(
        "ruled", grid_table, sheet, words, settings, sheet.revision, sheet.floor
    )
    table["diagnostics"] = {**diagnostics, "row_guides": grid_table["row_guides_pt"], "column_guides": grid_table["column_guides_pt"]}
    return table, diagnostics, (time.perf_counter() - start) * 1000.0


def _group_rows(words: list[dict], tolerance: float) -> list[dict]:
    ordered = sorted(words, key=lambda w: -w["cy"])
    bands = []
    for word in ordered:
        placed = False
        for band in bands:
            if abs(word["cy"] - band["cy"]) <= max(tolerance, 0.55 * max(word["height"], band["height"], 1.0)):
                band["words"].append(word)
                band["cy"] = sum(w["cy"] for w in band["words"]) / len(band["words"])
                band["y0"] = min(band["y0"], word["y0"])
                band["y1"] = max(band["y1"], word["y1"])
                band["height"] = max(band["height"], word["height"])
                placed = True
                break
        if not placed:
            bands.append(
                {
                    "cy": word["cy"],
                    "y0": word["y0"],
                    "y1": word["y1"],
                    "height": word["height"],
                    "words": [word],
                }
            )
    for band in bands:
        band["words"].sort(key=lambda w: w["x0"])
    bands.sort(key=lambda band: -band["cy"])
    return bands


def _phrases_in_band(band: dict, gap_pt: float) -> list[dict]:
    phrases = []
    for word in band["words"]:
        if phrases:
            prev = phrases[-1]
            gap = word["x0"] - prev["x1"]
            if gap <= max(gap_pt, 0.75 * max(word["height"], prev["height"], 1.0)):
                prev["words"].append(word)
                prev["text"] = f"{prev['text']} {word['text']}".strip()
                prev["x1"] = max(prev["x1"], word["x1"])
                prev["x0"] = min(prev["x0"], word["x0"])
                prev["cx"] = (prev["x0"] + prev["x1"]) / 2
                prev["height"] = max(prev["height"], word["height"])
                continue
        phrases.append(
            {
                "text": word["text"],
                "words": [word],
                "x0": word["x0"],
                "x1": word["x1"],
                "cx": word["cx"],
                "height": word["height"],
            }
        )
    return phrases


def _text_alignment_candidate(vector_data, sheet, region_box_pt, chars, words, image_coverage, ocr_fn, settings):
    start = time.perf_counter()
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    diagnostics = {"word_count": len(words)}
    if len(words) < 2:
        diagnostics["error"] = "insufficient_text"
        return None, diagnostics, (time.perf_counter() - start) * 1000.0
    bands = _group_rows(words, settings["row_tolerance_pt"])
    if len(bands) < 2:
        diagnostics["error"] = "insufficient_rows"
        return None, diagnostics, (time.perf_counter() - start) * 1000.0
    band_phrases = [_phrases_in_band(band, settings["column_gap_pt"]) for band in bands]
    # Primary header row: row with most mapped header phrases (scan early rows).
    scan_limit = min(len(bands), int(settings["header_scan_rows"]))
    best_row = None
    best_score = 0
    for index in range(scan_limit):
        score = sum(1 for phrase in band_phrases[index] if map_header_phrase(phrase["text"]))
        if score > best_score:
            best_score = score
            best_row = index
    if best_row is None or best_score < 2:
        best_row = max(range(scan_limit), key=lambda index: len(band_phrases[index]))
    header_phrases = band_phrases[best_row]
    diagnostics["header_row_index"] = best_row
    diagnostics["header_phrases"] = [phrase["text"] for phrase in header_phrases]
    diagnostics["row_bands"] = [
        {"y0": _round(band["y0"], 3), "y1": _round(band["y1"], 3), "words": [w["text"] for w in band["words"]]}
        for band in bands
    ]
    if len(header_phrases) < 2:
        diagnostics["error"] = "insufficient_columns"
        return None, diagnostics, (time.perf_counter() - start) * 1000.0
    xs = [phrase["x0"] for phrase in header_phrases] + [phrase["x1"] for phrase in header_phrases]
    table_x0 = min(xs) - 2.0
    table_x1 = max(xs) + 2.0
    # Expand to all word extents so wide data cells remain inside the table.
    for word in words:
        table_x0 = min(table_x0, word["x0"] - 1.0)
        table_x1 = max(table_x1, word["x1"] + 1.0)
    col_guides = [table_x0]
    for index in range(len(header_phrases) - 1):
        prev, nxt = header_phrases[index], header_phrases[index + 1]
        boundary = (prev["x1"] + nxt["x0"]) / 2.0
        if boundary <= col_guides[-1] + 1.0:
            boundary = (prev["cx"] + nxt["cx"]) / 2.0
        col_guides.append(boundary)
    col_guides.append(table_x1)
    # Row guides: midpoints between band extents plus top/bottom.
    row_guides = []
    band_tops = [band["y1"] for band in bands]
    band_bottoms = [band["y0"] for band in bands]
    row_guides.append(band_bottoms[-1] - 1.0)
    for index in range(len(bands) - 1):
        lower = band_tops[index + 1]
        upper = band_bottoms[index]
        row_guides.append((lower + upper) / 2.0)
    row_guides.append(band_tops[0] + 1.0)
    row_guides = sorted(row_guides)
    grid_table = _grid_table(
        "text_alignment",
        row_guides,
        col_guides,
        chars,
        words,
        sheet,
        region_box_pt,
        image_coverage,
        ocr_fn,
        settings,
    )
    if grid_table is None:
        diagnostics["error"] = "empty_grid"
        return None, diagnostics, (time.perf_counter() - start) * 1000.0
    table = _table_from_grid(
        "text_alignment", grid_table, sheet, words, settings, sheet.revision, sheet.floor
    )
    table["diagnostics"] = {
        **diagnostics,
        "row_guides": grid_table["row_guides_pt"],
        "column_guides": grid_table["column_guides_pt"],
    }
    return table, diagnostics, (time.perf_counter() - start) * 1000.0


def _score_table(table: dict | None) -> int:
    if not table:
        return -1000
    rows = table.get("rows", [])
    mapping = table.get("column_mapping", {})
    mapped = len(mapping)
    mark_rows = sum(1 for row in rows if (row.get("original_mark") or "").strip())
    empty_mark_rows = len(rows) - mark_rows
    explicit_rows = sum(1 for row in rows if row.get("qty_explicit"))
    score = mapped * 15 + min(mark_rows, 60) * 2 + min(explicit_rows, 60) * 2
    if "mark" in mapping:
        score += 10
    if "qty" in mapping:
        score += 5
    score -= empty_mark_rows
    score -= len(table.get("issues", [])) * 3
    return score


def _reads_as_schedule(table: dict | None) -> bool:
    """True when a table has a mark column, a size or quantity, and real marks.

    This is what separates a door or window schedule from the other ruled
    frames on a sheet, such as a revision table or a title block.
    """
    if not table:
        return False
    mapping = table.get("column_mapping") or {}
    if "mark" not in mapping or not {"qty", "width", "height"} & set(mapping):
        return False
    rows = table.get("rows") or []
    marked = sum(1 for row in rows if MARK_VALUE.fullmatch((row.get("original_mark") or "").strip()))
    return marked >= 1 and marked * 2 >= len(rows)


def _frame_region(box_pt, width: float, height: float) -> list[float]:
    """A normalised region around a frame, with room for its outer rules."""
    padded = (box_pt[0] - FRAME_PAD_PT, box_pt[1] - FRAME_PAD_PT, box_pt[2] + FRAME_PAD_PT, box_pt[3] + FRAME_PAD_PT)
    return [min(max(value, 0.0), 1.0) for value in _norm_box(padded, width, height)]


def _schedule_region(table: dict, region: list[float]) -> dict:
    """Describe one schedule found inside a larger region, for re-selection.

    The marks are the lowest and highest in the table, not the first and last
    rows, so a schedule that lists W03 before W01 still reads "W01 to W05".
    """
    marks = sorted(
        (row["mark_key"], row["original_mark"])
        for row in table.get("rows") or []
        if (row.get("original_mark") or "").strip()
    )
    return {
        "region": region,
        "rows": len(table.get("rows") or []),
        "first_mark": marks[0][1] if marks else "",
        "last_mark": marks[-1][1] if marks else "",
        "strategy": table.get("strategy", ""),
    }


def _separate_schedules(vector_data, sheet, region_box_pt, settings: dict) -> list[dict]:
    """Find the schedules that sit in their own ruled frames inside a region.

    Each frame is extracted on its own, exactly as if it had been selected, and
    kept when the result reads as a schedule. A frame that encloses a schedule
    already found, such as the sheet border, is the container and not a table.
    """
    frames = _ruled_frames(vector_data, region_box_pt, settings)
    if len(frames) < 2:
        return []
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    found: list[tuple[tuple, dict]] = []
    for frame in frames:
        if any(
            frame[0] <= box[0] + 1 and frame[1] <= box[1] + 1 and frame[2] >= box[2] - 1 and frame[3] >= box[3] - 1
            for box, _ in found
        ):
            continue
        region = _frame_region(frame, width, height)
        table = extract_schedule_region(vector_data, sheet, region, settings=settings, _split=False)["table"]
        if _reads_as_schedule(table):
            found.append((frame, _schedule_region(table, region)))
    # Reading order: top of the sheet first, then left to right.
    found.sort(key=lambda item: (-item[0][3], item[0][0]))
    return [described for _, described in found]


def extract_schedule_region(
    vector_data,
    sheet,
    region,
    *,
    settings: dict | None = None,
    strategy: str = "auto",
    ocr_fn=None,
    pdfplumber_info: dict | None = None,
    guides: dict | None = None,
    _split: bool = True,
) -> dict:
    """Extract one schedule table from a selected region.

    A region that holds more than one schedule is not extracted: merging two
    tables into one grid loses rows without a trace. The result then carries no
    table, a warning, and ``schedule_regions`` with a region for each schedule
    found so that each can be extracted on its own.

    ``vector_data`` is the cached ``PageVectorData`` for the sheet page.
    ``region`` is a normalised ``[x0, y0, x1, y1]`` box. Both strategies run on
    the same cached primitives unless ``guides`` supplies manual row/column
    guides (normalised page coordinates).
    """
    cfg = resolve_settings(settings)
    vector_data = _crop_local_vector(vector_data)
    width = max(float(sheet.width_pt), 1.0)
    height = max(float(sheet.height_pt), 1.0)
    region_box_pt = _page_box(region, width, height)
    chars = _chars_in_region(vector_data, region_box_pt, width, height)
    words = _words_in_region(vector_data, region_box_pt, chars)
    image_coverage = float(getattr(vector_data, "image_coverage", 0.0) or 0.0)
    diagnostics_common = {
        "detector_version": cfg["version"],
        "region": region,
        "chars_in_region": len(chars),
        "words_in_region": len(words),
        "image_coverage": round(image_coverage, 4),
        "pdfplumber": pdfplumber_info
        or {"available": False, "tested": True, "error": "not attempted"},
    }
    if guides and guides.get("row_guides") and guides.get("column_guides"):
        row_guides = [float(value) * height for value in guides["row_guides"]]
        col_guides = [float(value) * width for value in guides["column_guides"]]
        grid_table = _grid_table(
            "manual_guides",
            row_guides,
            col_guides,
            chars,
            words,
            sheet,
            region_box_pt,
            image_coverage,
            ocr_fn,
            cfg,
        )
        if grid_table is None:
            return {
                "detector_version": cfg["version"],
                "status": "no_table",
                "strategy": "manual_guides",
                "table": None,
                "tables": [],
                "schedule_regions": [],
                "strategy_comparison": [],
                "diagnostics": {**diagnostics_common, "error": "invalid_guides"},
                "warnings": ["Row and column guides need at least two positions each."],
                "note": "No schedule table was extracted.",
            }
        if guides.get("transposed"):
            _read_merged_floor_headings(grid_table, vector_data, chars, words, sheet)
            grid_table = _transpose_grid(grid_table)
        table = _table_from_grid(
            "manual_guides", grid_table, sheet, words, cfg, sheet.revision, sheet.floor
        )
        table["diagnostics"] = {
            "row_guides": grid_table["row_guides_pt"],
            "column_guides": grid_table["column_guides_pt"],
            "manual_guides": True,
        }
        return {
            "detector_version": cfg["version"],
            "status": "ok" if table["rows"] else "no_rows",
            "strategy": "manual_guides",
            "table": table,
            "tables": [table],
            "schedule_regions": [],
            "strategy_comparison": [
                {
                    "strategy": "manual_guides",
                    "ok": True,
                    "rows": len(table["rows"]),
                    "columns": len(table["column_labels"]),
                    "mapped_columns": list(table["column_mapping"]),
                    "score": _score_table(table),
                    "issues": len(table["issues"]),
                }
            ],
            "diagnostics": {**diagnostics_common, "manual_guides": True},
            "warnings": [],
            "note": "Cells rebuilt from editable row/column guides.",
        }
    ruled_table, ruled_diag, ruled_ms = _ruled_candidate(
        vector_data, sheet, region_box_pt, chars, words, image_coverage, ocr_fn, cfg
    )
    text_table, text_diag, text_ms = _text_alignment_candidate(
        vector_data, sheet, region_box_pt, chars, words, image_coverage, ocr_fn, cfg
    )
    comparison = [
        {
            "strategy": "ruled",
            "ok": ruled_table is not None,
            "rows": len(ruled_table["rows"]) if ruled_table else 0,
            "columns": len(ruled_table["column_labels"]) if ruled_table else 0,
            "mapped_columns": list(ruled_table["column_mapping"]) if ruled_table else [],
            "score": _score_table(ruled_table),
            "issues": len(ruled_table["issues"]) if ruled_table else 0,
            "elapsed_ms": round(ruled_ms, 2),
            "error": ruled_diag.get("error"),
        },
        {
            "strategy": "text_alignment",
            "ok": text_table is not None,
            "rows": len(text_table["rows"]) if text_table else 0,
            "columns": len(text_table["column_labels"]) if text_table else 0,
            "mapped_columns": list(text_table["column_mapping"]) if text_table else [],
            "score": _score_table(text_table),
            "issues": len(text_table["issues"]) if text_table else 0,
            "elapsed_ms": round(text_ms, 2),
            "error": text_diag.get("error"),
        },
    ]
    requested = (strategy or "auto").lower()
    if requested not in ("auto", "ruled", "text_alignment"):
        requested = "auto"
    if requested == "ruled":
        chosen = ruled_table
        chosen_strategy = "ruled"
    elif requested == "text_alignment":
        chosen = text_table
        chosen_strategy = "text_alignment"
    else:
        if ruled_table is not None and (text_table is None or _score_table(ruled_table) >= _score_table(text_table)):
            chosen = ruled_table
            chosen_strategy = "ruled"
        elif text_table is not None:
            chosen = text_table
            chosen_strategy = "text_alignment"
        else:
            chosen = None
            chosen_strategy = "none"
    schedule_regions = _separate_schedules(vector_data, sheet, region_box_pt, cfg) if _split else []
    multiple_tables = len(schedule_regions) > 1
    if not multiple_tables:
        schedule_regions = []
    if requested == "auto" and not multiple_tables:
        column_start = time.perf_counter()
        column_tables = _column_schedule_candidates(vector_data, sheet, region_box_pt, chars, words, image_coverage, ocr_fn, cfg)
        multiple_tables = len(column_tables) > 1
        if multiple_tables:
            schedule_regions = [
                _schedule_region(table, _frame_region(_page_box(table["box"], width, height), width, height))
                for table in column_tables
            ]
        if len(column_tables) == 1:
            column_table, = column_tables
            comparison.append({
                "strategy": "column_schedule", "ok": True, "rows": len(column_table["rows"]),
                "columns": len(column_table["column_labels"]), "mapped_columns": list(column_table["column_mapping"]),
                "score": _score_table(column_table), "issues": len(column_table["issues"]),
                "elapsed_ms": round((time.perf_counter() - column_start) * 1000, 2),
            })
            if _score_table(column_table) >= _score_table(chosen):
                chosen, chosen_strategy = column_table, "column_schedule"
    if multiple_tables:
        chosen, chosen_strategy = None, "none"
    for row in comparison:
        row["chosen"] = row["strategy"] == chosen_strategy
    warnings = []
    if multiple_tables:
        warnings.append(
            f"{len(schedule_regions)} schedules were found in this region, so none was extracted. "
            "Extract each schedule on its own."
        )
    elif chosen is None:
        warnings.append("No schedule table could be extracted with ruled or text-alignment strategies. Use manual row/column guides or manual entry.")
    elif chosen_strategy == "text_alignment" and ruled_table is None:
        warnings.append(f"Ruled-line strategy unavailable ({ruled_diag.get('error', 'no rules')}); using text alignment.")
    if chosen and not {"mark", "width", "height"}.issubset(chosen["column_mapping"]):
        warnings.append("Check the mapped fields and use manual mapping where printed headings were unreadable. Leave absent fields blank.")
    if image_coverage >= 0.35:
        warnings.append("This region is image-heavy; embedded text may be missing and OCR is used only for empty cells when locally available.")
    if chosen and chosen.get("unsupported_features"):
        warnings.append("Unsupported layout features detected: " + ", ".join(chosen["unsupported_features"]))
    diagnostics = {
        **diagnostics_common,
        "ruled": ruled_diag,
        "text_alignment": text_diag,
        "chosen_strategy": chosen_strategy,
    }
    return {
        "detector_version": cfg["version"],
        "status": ("ok" if chosen["rows"] else "no_rows") if chosen else "no_table",
        "strategy": chosen_strategy,
        "table": chosen,
        "tables": [chosen] if chosen else [],
        "schedule_regions": schedule_regions,
        "strategy_comparison": comparison,
        "diagnostics": diagnostics,
        "warnings": warnings,
        "note": (
            "Schedule extraction only. Quantities are explicit cells or null (blank is never zero; zero is explicit). "
            "Rows are never counted as quantities; type-only schedules remain type-only. No plan reconciliation is performed here."
        ),
    }


def pdfplumber_diagnostics(pdf_bytes: bytes, sheet, region) -> dict:
    """Report pdfplumber compatibility and crop debug info when installed."""
    try:
        import pdfplumber  # type: ignore
    except Exception as exc:  # ModuleNotFoundError on the installed environment
        return {
            "available": False,
            "tested": True,
            "error": f"{type(exc).__name__}: {exc}",
            "note": "pdfplumber is not installed; internal ruled-line and text-alignment strategies are used.",
        }
    try:
        width = max(float(sheet.width_pt), 1.0)
        height = max(float(sheet.height_pt), 1.0)
        x0, y0, x1, y1 = _page_box(region, width, height)
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            page = pdf.pages[sheet.page_number - 1]
            crop = page.crop((x0, height - y1, x1, height - y0))
            finder = crop.debug_tablefinder()
            return {
                "available": True,
                "tested": True,
                "page": sheet.page_number,
                "crop_bbox": [round(x0, 3), round(height - y1, 3), round(x1, 3), round(height - y0, 3)],
                "edges": len(getattr(finder, "edges", []) or []),
                "tables": len(getattr(finder, "tables", []) or []),
                "settings": getattr(finder, "settings", None).__dict__ if hasattr(getattr(finder, "settings", None), "__dict__") else {},
            }
    except Exception as exc:
        return {"available": True, "tested": True, "error": f"{type(exc).__name__}: {exc}"}


def rebuild_table_with_mapping(table: dict, mapping_override: dict, sheet, settings: dict) -> dict:
    """Rebuild schedule records from existing row cells with a manual column mapping.

    ``mapping_override`` maps field names (mark, qty, width, height, units,
    material, floor_scope) to zero-based column indices. Cell boxes are
    recomputed from the row box and column guides so source highlighting stays
    exact after remapping.
    """
    if not table:
        raise ValueError("No schedule table is available for remapping.")
    allowed = ("mark", "qty", "width", "height", "units", "material", "description", "floor_scope")
    column_labels = {int(k): v for k, v in (table.get("column_labels") or {}).items()}
    rows = table.get("rows") or []
    column_count = len(column_labels)
    if column_count == 0 and rows:
        column_count = len(rows[0].get("cells") or [])
    field_to_col: dict[str, int] = {}
    for field, col in (mapping_override or {}).items():
        if field not in allowed:
            raise ValueError(f"Unknown mapping field {field!r}.")
        if col is None or col == "":
            continue
        try:
            index = int(col)
        except (TypeError, ValueError):
            raise ValueError(f"Mapping for {field} must be a column index.")
        if index < 0 or index >= column_count:
            raise ValueError(f"Mapping for {field} is outside the table columns.")
        field_to_col[field] = index
    col_guides = table.get("column_guides") or []
    rows_raw = [{"cells": [{"text": text} for text in (row.get("cells") or [])]} for row in rows]
    units_inferred = _infer_units(column_labels, {col: field for field, col in field_to_col.items()}, rows_raw)
    new_rows = []
    for row_index, row in enumerate(rows):
        cells = list(row.get("cells") or [])
        row_box = row.get("row_box") or []

        def cell_text(field: str) -> str:
            col = field_to_col.get(field)
            if col is None or col >= len(cells):
                return ""
            return (cells[col] or "").strip()

        def cell_box(field: str):
            col = field_to_col.get(field)
            if col is None:
                return []
            source_boxes = row.get("source_cell_boxes") or []
            if col < len(source_boxes):
                return source_boxes[col]
            if not row_box or len(col_guides) <= col + 1:
                return []
            return [col_guides[col], row_box[1], col_guides[col + 1], row_box[3]]

        mark_raw = cell_text("mark")
        proposed_mark, mark_key = normalize_mark(mark_raw)
        qty_raw = cell_text("qty")
        qty, qty_explicit, qty_issue = _parse_qty(qty_raw)
        width_raw = cell_text("width")
        height_raw = cell_text("height")
        units = cell_text("units") or units_inferred
        material = cell_text("material")
        description = cell_text("description")
        # Never inherit the schedule sheet's own floor: blank means the row is
        # unscoped and applies to the explicit pairing scope.
        floor_scope = cell_text("floor_scope")
        issues = [
            issue
            for issue in (row.get("issues") or [])
            if issue.get("kind") not in ("missing_mark", "qty_not_numeric", "mark_collision")
        ]
        if not mark_raw:
            issues.append({"kind": "missing_mark", "message": "Row has no mark/type value."})
        if qty_issue:
            issues.append({"kind": qty_issue, "message": f"Quantity cell {qty_raw!r} is not an explicit integer."})
        new_rows.append(
            {
                **row,
                "row_index": row_index,
                "cell_boxes": {field: cell_box(field) for field in allowed},
                "source_text": {
                    "mark": mark_raw,
                    "qty": qty_raw,
                    "width": width_raw,
                    "height": height_raw,
                    "units": cell_text("units"),
                    "material": material,
                    "description": description,
                    "floor_scope": cell_text("floor_scope"),
                    "all": cells,
                },
                "original_text": " | ".join(
                    text for text in [mark_raw, qty_raw, width_raw, height_raw] if text
                ),
                "original_mark": mark_raw,
                "proposed_mark": proposed_mark,
                "normalised_mark": mark_key,
                "mark_key": mark_key,
                "qty": qty,
                "qty_raw": qty_raw,
                "qty_explicit": qty_explicit,
                "width_raw": width_raw,
                "height_raw": height_raw,
                "width_value": _numeric_value(width_raw, units),
                "height_value": _numeric_value(height_raw, units),
                "units": units,
                "material": material,
                "description": description,
                "floor_scope": floor_scope,
                "issues": issues,
                "column_mapping": {field: col for field, col in field_to_col.items()},
                "mark_collision": False,
                "collision_with": [],
                "source_revision": sheet.revision,
                "page_number": sheet.page_number,
                "floor": sheet.floor,
            }
        )
    by_key: dict[str, list[dict]] = defaultdict(list)
    for record in new_rows:
        if record["mark_key"]:
            by_key[record["mark_key"]].append(record)
    for key, group in by_key.items():
        if len(group) > 1:
            for record in group:
                record["mark_collision"] = True
                record["collision_with"] = sorted(
                    {
                        other["original_mark"]
                        for other in group
                        if other is not record
                    }
                )
                record["issues"] = [
                    *record["issues"],
                    {
                        "kind": "mark_collision",
                        "message": f"Normalised mark {key} collides with other rows: {', '.join(sorted({r['original_mark'] for r in group}))}.",
                    },
                ]
    schedule_type = "counted" if ("qty" in field_to_col or any(row["qty_explicit"] for row in new_rows)) else "type_only"
    issues = [
        issue
        for issue in (table.get("issues") or [])
        if issue.get("kind") != "no_data_rows"
    ]
    if not new_rows:
        issues.append({"kind": "no_data_rows", "message": "No data rows were detected below the header."})
    return {
        **table,
        "column_mapping": {field: col for field, col in field_to_col.items()},
        "schedule_type": schedule_type,
        "rows": new_rows,
        "issues": issues,
    }
