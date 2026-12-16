"""Detector D — raster computer vision.

Thresholding, edge/contour work, morphology, LSD/Hough line and circle
transforms, arc fitting and bounded multi-scale template matching, run on
overlapping tiles of each eligible raster region. Pixel coordinates are mapped
back to normalised unrotated-page coordinates through the full-page render.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from .base import BaseDetector, Candidate, DetectorOutput, make_candidate
from .geometry import (
    angle_difference_deg,
    bbox_from_points,
    bbox_iou,
    bbox_union,
    fit_circle,
    point_distance,
    point_line_distance,
    project_point,
)


class RasterComputerVisionDetector(BaseDetector):
    key = "D"
    name = "Raster computer vision"
    version = "1.0"
    categories = ("door", "window")
    requires = ("raster",)

    def detect(self, region, options: dict | None = None) -> DetectorOutput:
        opts = options or {}
        dpi = int(opts.get("dpi", 150))
        tile_size = int(opts.get("tile_size_px", 900))
        overlap = int(opts.get("tile_overlap_px", 140))
        min_score = float(opts.get("min_score", 0.46))
        use_templates = bool(opts.get("use_templates", True))
        min_radius_fraction = float(opts.get("min_radius_fraction", 0.010))
        max_radius_fraction = float(opts.get("max_radius_fraction", 0.20))
        min_radius_px = float(opts.get("min_radius_px", 8.0))
        max_radius_px = float(opts.get("max_radius_px", 240.0))

        raster = region.raster(dpi)
        col0, row0, col1, row1 = region.region_pixel_box(raster)
        if col1 <= col0 or row1 <= row0:
            return DetectorOutput(
                detector_key=self.key,
                algorithm_version=self.version,
                candidates=[],
                diagnostics={"error": "empty region crop"},
            )
        grey_region = raster.grey[row0:row1, col0:col1]
        binary_region = raster.binary[row0:row1, col0:col1]
        page_h, page_w = raster.grey.shape[:2]
        region_h, region_w = grey_region.shape[:2]
        scale_factor = dpi / 150.0
        diagnostics = {
            "dpi": dpi,
            "page_pixels": [int(page_w), int(page_h)],
            "region_pixels": [int(region_w), int(region_h)],
            "tiles": 0,
            "hough_arcs": 0,
            "arcs_rejected": 0,
            "line_segments": 0,
            "raw_window_groups": 0,
            "template_peaks": 0,
            "template_candidates": 0,
            "door_candidates_raw": 0,
            "window_candidates_raw": 0,
        }

        door_pixel_candidates: list[dict] = []
        window_pixel_candidates: list[dict] = []
        for tile_index, (tx0, ty0, tx1, ty1) in enumerate(
            self._tiles(region_w, region_h, tile_size, overlap)
        ):
            diagnostics["tiles"] += 1
            tile_grey = grey_region[ty0:ty1, tx0:tx1]
            tile_binary = binary_region[ty0:ty1, tx0:tx1]
            if tile_grey.size == 0:
                continue
            tile_edges = cv2.Canny(tile_grey, 50, 150)
            tile_diag = math.hypot(tile_grey.shape[0], tile_grey.shape[1])
            tile_dist = cv2.distanceTransform(tile_binary, cv2.DIST_L2, 3)
            wall_mask = (tile_dist >= 2.4).astype(np.uint8) * 255
            segments = self._line_segments(tile_binary, tile_grey, tile_diag)
            diagnostics["line_segments"] += len(segments)

            page_offset = (col0 + tx0, row0 + ty0)
            tile_info = {
                "tile_index": tile_index,
                "tile_origin_px": [int(tx0), int(ty0)],
                "tile_size_px": [int(tile_grey.shape[1]), int(tile_grey.shape[0])],
                "page_offset_px": [int(page_offset[0]), int(page_offset[1])],
            }
            doors, arc_stats = self._detect_doors(
                tile_grey,
                tile_binary,
                tile_edges,
                segments,
                tile_diag,
                min_score,
                min_radius_fraction,
                max_radius_fraction,
                min_radius_px * scale_factor,
                max_radius_px * scale_factor,
            )
            diagnostics["hough_arcs"] += arc_stats["arcs"]
            diagnostics["arcs_rejected"] += arc_stats["rejected"]
            for item in doors:
                item["tile"] = tile_info
                self._shift_item(item, page_offset)
            door_pixel_candidates.extend(doors)

            windows, win_stats = self._detect_windows(
                tile_grey,
                tile_binary,
                wall_mask,
                segments,
                tile_diag,
                min_score,
            )
            diagnostics["raw_window_groups"] += win_stats["groups"]
            for item in windows:
                item["tile"] = tile_info
                self._shift_item(item, page_offset)
            window_pixel_candidates.extend(windows)

            if use_templates:
                template_peaks, template_candidates = self._template_pass(
                    tile_grey,
                    tile_binary,
                    tile_edges,
                    wall_mask,
                    segments,
                    tile_diag,
                    min_score,
                )
                diagnostics["template_peaks"] += template_peaks
                diagnostics["template_candidates"] += len(template_candidates)
                for item in template_candidates:
                    item["tile"] = tile_info
                    self._shift_item(item, page_offset)
                    if item["category"] == "door":
                        door_pixel_candidates.append(item)
                    else:
                        window_pixel_candidates.append(item)

        diagnostics["door_candidates_raw"] = len(door_pixel_candidates)
        diagnostics["window_candidates_raw"] = len(window_pixel_candidates)

        def convert(items: list[dict]) -> list[Candidate]:
            converted = []
            for index, item in enumerate(items):
                box_px = list(item["bbox_px"])
                if box_px[2] - box_px[0] < 1.5:
                    box_px[0] -= 0.75
                    box_px[2] += 0.75
                if box_px[3] - box_px[1] < 1.5:
                    box_px[1] -= 0.75
                    box_px[3] += 0.75
                bbox_norm = self._pixel_box_to_norm(
                    box_px, page_w, page_h
                )
                opening_norm = None
                if item.get("opening_px"):
                    opening_norm = [
                        list(self._pixel_point_to_norm(point, page_w, page_h))
                        for point in item["opening_px"]
                    ]
                orientation = None
                if item.get("opening_px"):
                    a, b = item["opening_px"]
                    orientation = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0
                evidence = dict(item.get("evidence", {}))
                evidence.update(
                    {
                        "dpi": dpi,
                        "tile_index": item["tile"]["tile_index"],
                        "tile_origin_px": item["tile"]["tile_origin_px"],
                        "tile_size_px": item["tile"]["tile_size_px"],
                        "page_offset_px": item["tile"]["page_offset_px"],
                        "page_size_px": [int(page_w), int(page_h)],
                        "pixel_to_norm": {
                            "x": "px / page_width_px",
                            "y": "1 - (py / page_height_px)",
                        },
                        "supporting_pixels": item.get("supporting_pixels", {}),
                    }
                )
                converted.append(
                    make_candidate(
                        detector_key=self.key,
                        algorithm_version=self.version,
                        region=region,
                        category=item["category"],
                        subtype=item["subtype"],
                        bbox=bbox_norm,
                        orientation_deg=orientation,
                        opening_segment=opening_norm,
                        supporting_primitives=item.get("primitives", []),
                        associated_text=[],
                        raw_score=item["score"],
                        supporting_evidence=evidence,
                        index=index,
                    )
                )
            return converted

        door_candidates = self._dedupe_norm(convert(door_pixel_candidates), 0.5)
        window_candidates = self._dedupe_norm(convert(window_pixel_candidates), 0.5)
        candidates = door_candidates + window_candidates
        return DetectorOutput(
            detector_key=self.key,
            algorithm_version=self.version,
            candidates=candidates,
            diagnostics=diagnostics,
        )

    # ------------------------------------------------------------------
    # Tiling and coordinate transforms
    # ------------------------------------------------------------------
    @staticmethod
    def _shift_item(item: dict, offset: tuple[int, int]) -> None:
        """Add the tile's page-pixel origin to every pixel coordinate."""
        ox, oy = offset

        def shift_point(point):
            return [point[0] + ox, point[1] + oy]

        if item.get("bbox_px"):
            b = item["bbox_px"]
            item["bbox_px"] = [b[0] + ox, b[1] + oy, b[2] + ox, b[3] + oy]
        if item.get("opening_px"):
            item["opening_px"] = [shift_point(point) for point in item["opening_px"]]
        if item.get("hinge_px"):
            item["hinge_px"] = shift_point(item["hinge_px"])
        if item.get("other_px"):
            item["other_px"] = shift_point(item["other_px"])
        for primitive in item.get("primitives", []):
            if primitive.get("segment_px"):
                primitive["segment_px"] = [shift_point(point) for point in primitive["segment_px"]]
            if primitive.get("centre_px"):
                primitive["centre_px"] = shift_point(primitive["centre_px"])

    def _tiles(self, width: int, height: int, tile_size: int, overlap: int):
        if width <= tile_size and height <= tile_size:
            yield (0, 0, width, height)
            return
        step = max(1, tile_size - overlap)
        for y0 in range(0, height, step):
            for x0 in range(0, width, step):
                x1 = min(width, x0 + tile_size)
                y1 = min(height, y0 + tile_size)
                yield (x0, y0, x1, y1)
                if x1 >= width:
                    break
            if y1 >= height:
                break

    @staticmethod
    def _pixel_point_to_norm(point, page_w: int, page_h: int) -> tuple[float, float]:
        return (
            min(1.0, max(0.0, float(point[0]) / max(page_w, 1))),
            min(1.0, max(0.0, 1.0 - float(point[1]) / max(page_h, 1))),
        )

    @staticmethod
    def _pixel_box_to_norm(box, page_w: int, page_h: int) -> list[float]:
        x0, y0 = RasterComputerVisionDetector._pixel_point_to_norm((box[0], box[1]), page_w, page_h)
        x1, y1 = RasterComputerVisionDetector._pixel_point_to_norm((box[2], box[3]), page_w, page_h)
        return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]

    # ------------------------------------------------------------------
    # Line extraction
    # ------------------------------------------------------------------
    def _line_segments(self, binary: np.ndarray, grey: np.ndarray, diag: float) -> list[dict]:
        min_len = max(7.0, 0.0035 * diag)
        raw = []
        try:
            detector = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
            for source_name, image in (("lsd", 255 - binary), ("lsd_grey", 255 - grey)):
                lines = detector.detect(image)[0]
                if lines is not None:
                    for x0, y0, x1, y1 in lines.reshape(-1, 4):
                        length = math.hypot(x1 - x0, y1 - y0)
                        if length >= min_len:
                            raw.append((float(x0), float(y0), float(x1), float(y1), source_name))
        except Exception:
            pass
        try:
            hough = cv2.HoughLinesP(
                binary,
                rho=1,
                theta=np.pi / 360,
                threshold=max(18, int(min_len)),
                minLineLength=min_len * 1.2,
                maxLineGap=max(3, int(0.003 * diag)),
            )
            if hough is not None:
                for x0, y0, x1, y1 in hough.reshape(-1, 4):
                    length = math.hypot(x1 - x0, y1 - y0)
                    if length >= min_len:
                        raw.append((float(x0), float(y0), float(x1), float(y1), "hough"))
        except Exception:
            pass
        # Deduplicate nearly identical segments using a spatial hash so dense
        # drawings stay linear instead of quadratic.
        deduped: list[tuple] = []
        buckets: dict[tuple[int, int], list[int]] = {}
        cell = max(8.0, min_len * 2.0)
        for item in sorted(raw, key=lambda row: -math.hypot(row[2] - row[0], row[3] - row[1])):
            mx = (item[0] + item[2]) / 2.0
            my = (item[1] + item[3]) / 2.0
            cx, cy = int(mx // cell), int(my // cell)
            tolerance = max(3.0, 0.02 * math.hypot(item[2] - item[0], item[3] - item[1]))
            duplicate = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for index in buckets.get((cx + dx, cy + dy), ()):
                        existing = deduped[index]
                        if (
                            point_distance(item[:2], existing[:2]) + point_distance(item[2:4], existing[2:4])
                            < tolerance
                            or point_distance(item[:2], existing[2:4]) + point_distance(item[2:4], existing[:2])
                            < tolerance
                        ):
                            duplicate = True
                            break
                    if duplicate:
                        break
                if duplicate:
                    break
            if not duplicate:
                buckets.setdefault((cx, cy), []).append(len(deduped))
                deduped.append(item)
        return [
            {
                "id": index,
                "x0": item[0],
                "y0": item[1],
                "x1": item[2],
                "y1": item[3],
                "length": math.hypot(item[2] - item[0], item[3] - item[1]),
                "angle": math.degrees(math.atan2(item[3] - item[1], item[2] - item[0])) % 180.0,
                "source": item[4],
            }
            for index, item in enumerate(deduped)
        ]

    # ------------------------------------------------------------------
    # Door detection: Hough circles + contour arcs + leaf lines
    # ------------------------------------------------------------------
    def _contour_arcs(self, edges: np.ndarray, min_r: float, max_r: float) -> list[dict]:
        """Find partial circular arcs from isolated edge contours.

        A door swing arc is usually an isolated thin curved contour; fitting a
        circle to the whole contour is stable, while short sliding windows on
        noisy pixel chains over-fit tiny radii.
        """
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        arcs: list[dict] = []
        max_bbox = 2.6 * max_r
        for contour in contours:
            if len(contour) < 8:
                continue
            x, y, w, h = cv2.boundingRect(contour)
            if max(w, h) > max_bbox or min(w, h) < 2:
                continue
            points = [(float(px), float(py)) for px, py in contour.reshape(-1, 2)]
            if len(points) > 1200:
                step = max(1, len(points) // 1200)
                points = points[::step]
            fit = fit_circle(points)
            if fit is None:
                continue
            radius = fit["radius"]
            if not (min_r <= radius <= max_r):
                continue
            if fit["rms"] > max(2.4, 0.12 * radius):
                continue
            if not (50.0 <= fit["sweep_deg"] <= 135.0):
                continue
            fit["bbox"] = bbox_from_points(points)
            arcs.append(fit)
        return arcs

    def _detect_doors(
        self,
        grey: np.ndarray,
        binary: np.ndarray,
        edges: np.ndarray,
        segments: list[dict],
        diag: float,
        min_score: float,
        min_radius_fraction: float,
        max_radius_fraction: float,
        min_radius_px: float,
        max_radius_px: float,
    ):
        min_r = max(min_radius_px, min_radius_fraction * diag)
        max_r = min(max_radius_px, max_radius_fraction * diag)
        if max_r <= min_r:
            return [], {"arcs": 0, "rejected": 0}
        stats = {"arcs": 0, "rejected": 0}
        blurred = cv2.GaussianBlur(grey, (5, 5), 1.2)
        circles = None
        try:
            circles = cv2.HoughCircles(
                blurred,
                cv2.HOUGH_GRADIENT,
                dp=1.2,
                minDist=max(8.0, min_r),
                param1=120,
                param2=30,
                minRadius=int(max(2, min_r)),
                maxRadius=int(max(3, max_r)),
            )
        except Exception:
            circles = None
        if circles is None:
            return [], stats
        arc_hypotheses: list[dict] = []
        seen_arcs: list[tuple[float, float, float]] = []
        if circles is not None:
            for cx, cy, radius in circles.reshape(-1, 3)[:80]:
                stats["arcs"] += 1
                arc = self._verify_arc(edges, float(cx), float(cy), float(radius))
                if arc is None:
                    stats["rejected"] += 1
                    continue
                if any(
                    point_distance(arc["centre"], (sx, sy)) <= 0.3 * max(arc["radius"], sr)
                    for sx, sy, sr in seen_arcs
                ):
                    continue
                seen_arcs.append((arc["centre"][0], arc["centre"][1], arc["radius"]))
                arc_hypotheses.append(arc)
        for arc in self._contour_arcs(edges, min_r, max_r):
            stats["arcs"] += 1
            if any(
                point_distance(arc["centre"], (sx, sy)) <= 0.3 * max(arc["radius"], sr)
                for sx, sy, sr in seen_arcs
            ):
                continue
            seen_arcs.append((arc["centre"][0], arc["centre"][1], arc["radius"]))
            arc_hypotheses.append(arc)
        results = []
        height, width = grey.shape[:2]
        for arc in arc_hypotheses:
            arc_centre = arc["centre"]
            r = arc["radius"]
            if not (min_r <= r <= max_r):
                stats["rejected"] += 1
                continue
            p1, p2 = arc["start_point"], arc["end_point"]
            hinge_tol = max(3.0, 0.22 * r)
            endpoint_tol = max(3.0, 0.25 * r)
            best_leaf = None
            for segment in segments:
                if segment["length"] < 0.55 * r or segment["length"] > 1.45 * r:
                    continue
                for hinge_pt, far_pt in (
                    ((segment["x0"], segment["y0"]), (segment["x1"], segment["y1"])),
                    ((segment["x1"], segment["y1"]), (segment["x0"], segment["y0"])),
                ):
                    hinge_dist = point_distance(hinge_pt, arc_centre)
                    if hinge_dist > hinge_tol:
                        continue
                    for open_endpoint, closed_endpoint in ((p1, p2), (p2, p1)):
                        open_dist = point_distance(far_pt, open_endpoint)
                        if open_dist > endpoint_tol:
                            continue
                        length_error = abs(segment["length"] - r) / max(r, 1e-6)
                        leaf_score = (
                            0.45 * (1.0 - min(1.0, length_error))
                            + 0.35 * (1.0 - min(1.0, open_dist / endpoint_tol))
                            + 0.20 * (1.0 - min(1.0, hinge_dist / hinge_tol))
                        )
                        if best_leaf is None or leaf_score > best_leaf["score"]:
                            best_leaf = {
                                "segment": segment,
                                "score": leaf_score,
                                "hinge": hinge_pt,
                                "open_endpoint": open_endpoint,
                                "closed_endpoint": closed_endpoint,
                                "length": segment["length"],
                            }
                        break
            leaf_missing = best_leaf is None
            if best_leaf is None:
                best_leaf = {
                    "segment": None,
                    "score": 0.0,
                    "hinge": arc_centre,
                    "open_endpoint": p2,
                    "closed_endpoint": p1,
                    "length": 0.0,
                }
                support1 = self._raster_wall_support(binary, arc_centre, p1, r)
                support2 = self._raster_wall_support(binary, arc_centre, p2, r)
                if support2 > support1:
                    best_leaf.update({"open_endpoint": p1, "closed_endpoint": p2})
            hinge = best_leaf["hinge"]
            closed_endpoint = best_leaf["closed_endpoint"]
            opening_length = point_distance(hinge, closed_endpoint)
            if opening_length <= 1e-6:
                stats["rejected"] += 1
                continue
            wall_support = self._raster_wall_support(binary, hinge, closed_endpoint, r)
            arc_quality = max(0.0, 1.0 - arc["rms"] / max(1.5, 0.10 * r))
            sweep_score = max(0.0, 1.0 - abs(arc["sweep_deg"] - 90.0) / 45.0)
            size_score = 1.0 if 0.015 <= r / max(diag, 1e-6) <= 0.30 else 0.35
            score = (
                0.22 * arc_quality
                + 0.12 * sweep_score
                + 0.30 * best_leaf["score"]
                + 0.22 * wall_support
                + 0.14 * size_score
            )
            if leaf_missing:
                score *= 0.78
            if score < min_score:
                stats["rejected"] += 1
                continue
            points = [
                (arc["bbox"][0], arc["bbox"][1]),
                (arc["bbox"][2], arc["bbox"][3]),
                hinge,
                closed_endpoint,
            ]
            if best_leaf["segment"] is not None:
                seg = best_leaf["segment"]
                points.extend([(seg["x0"], seg["y0"]), (seg["x1"], seg["y1"])])
            bbox = bbox_from_points(points)
            primitives = [
                {
                    "type": "raster_arc",
                    "role": "swing_arc",
                    "centre_px": [round(arc_centre[0], 2), round(arc_centre[1], 2)],
                    "radius_px": round(r, 2),
                    "sweep_deg": round(arc["sweep_deg"], 2),
                }
            ]
            if best_leaf["segment"] is not None:
                seg = best_leaf["segment"]
                primitives.append(
                    {
                        "type": "raster_line",
                        "role": "door_leaf",
                        "segment_px": [[round(seg["x0"], 2), round(seg["y0"], 2)], [round(seg["x1"], 2), round(seg["y1"], 2)]],
                        "source": seg["source"],
                    }
                )
            results.append(
                {
                    "category": "door",
                    "subtype": "single_swing",
                    "bbox_px": bbox,
                    "opening_px": [hinge, closed_endpoint],
                    "score": score,
                    "primitives": primitives,
                    "evidence": {
                        "arc_radius_px": round(r, 2),
                        "arc_sweep_deg": round(arc["sweep_deg"], 2),
                        "arc_rms_px": round(arc["rms"], 3),
                        "arc_quality": round(arc_quality, 4),
                        "leaf_length_px": round(best_leaf["length"], 2),
                        "leaf_score": round(best_leaf["score"], 4),
                        "leaf_missing": leaf_missing,
                        "wall_gap_support": round(wall_support, 4),
                        "size_fraction_of_tile": round(r / max(diag, 1e-6), 4),
                        "score_components": {
                            "arc_quality": round(arc_quality, 4),
                            "sweep": round(sweep_score, 4),
                            "leaf": round(best_leaf["score"], 4),
                            "wall_gap": round(wall_support, 4),
                            "size": round(size_score, 4),
                        },
                    },
                    "hinge_px": hinge,
                    "other_px": closed_endpoint,
                    "radius_px": r,
                    "opening_angle": math.degrees(
                        math.atan2(closed_endpoint[1] - hinge[1], closed_endpoint[0] - hinge[0])
                    )
                    % 180.0,
                }
            )
        # Pair double / mirrored doors within the tile.
        results = self._pair_double_doors(results)
        return results, stats

    def _verify_arc(self, edges: np.ndarray, cx: float, cy: float, radius: float):
        height, width = edges.shape[:2]
        if radius < 3:
            return None
        samples = 120
        hits = []
        for index in range(samples):
            angle = 360.0 * index / samples
            rad = math.radians(angle)
            col = cx + radius * math.cos(rad)
            row = cy + radius * math.sin(rad)
            if not (2 <= col < width - 2 and 2 <= row < height - 2):
                hits.append(False)
                continue
            window = edges[int(row) - 2 : int(row) + 3, int(col) - 2 : int(col) + 3]
            hits.append(bool(window.any()))
        # Longest circular run of edge hits.
        if not any(hits):
            return None
        doubled = hits + hits
        best_run = 0
        best_start = 0
        current = 0
        start = 0
        for index, hit in enumerate(doubled):
            if hit:
                if current == 0:
                    start = index
                current += 1
                if current > best_run and current <= samples:
                    best_run = current
                    best_start = start
            else:
                current = 0
        if best_run == 0:
            return None
        run_deg = 360.0 * best_run / samples
        if not (50.0 <= run_deg <= 135.0):
            return None
        # Collect edge points near the circle within the run and refine.
        points = []
        start_angle = 360.0 * best_start / samples
        for step in range(best_run + 1):
            angle = (start_angle + 360.0 * step / samples) % 360.0
            rad = math.radians(angle)
            col = cx + radius * math.cos(rad)
            row = cy + radius * math.sin(rad)
            if not (2 <= col < width - 2 and 2 <= row < height - 2):
                continue
            window = edges[int(row) - 2 : int(row) + 3, int(col) - 2 : int(col) + 3]
            ys, xs = np.nonzero(window)
            for y, x in zip(ys, xs):
                points.append((float(x + int(col) - 2), float(y + int(row) - 2)))
        if len(points) < 8:
            return None
        fit = fit_circle(points)
        if fit is None:
            return None
        if fit["rms"] > max(1.6, 0.10 * fit["radius"]):
            return None
        fit["bbox"] = bbox_from_points(points)
        return fit

    def _raster_wall_support(self, binary: np.ndarray, hinge, other, radius: float) -> float:
        """Check for thick ink continuing beyond both ends of an opening."""
        height, width = binary.shape[:2]
        length = point_distance(hinge, other)
        if length <= 1e-6:
            return 0.0
        ux = (other[0] - hinge[0]) / length
        uy = (other[1] - hinge[1]) / length
        probe_len = max(4.0, min(radius * 0.6, length * 0.6))
        thickness = max(3.0, min(radius * 0.35, 18.0))
        nx, ny = -uy, ux
        supports = []
        for origin, direction in ((hinge, -1), (other, 1)):
            dark = 0
            total = 0
            for t in (0.15, 0.5, 0.85):
                cx = origin[0] + direction * ux * probe_len * t
                cy = origin[1] + direction * uy * probe_len * t
                for offset in (-thickness, 0.0, thickness):
                    px = int(round(cx + nx * offset))
                    py = int(round(cy + ny * offset))
                    for dx in (-1, 0, 1):
                        for dy in (-1, 0, 1):
                            x, y = px + dx, py + dy
                            if 0 <= x < width and 0 <= y < height:
                                total += 1
                                if binary[y, x] > 0:
                                    dark += 1
            supports.append(dark / max(total, 1))
        return float(min(1.0, (supports[0] + supports[1]) / 2.0 * 1.8))

    def _pair_double_doors(self, results: list[dict]) -> list[dict]:
        if len(results) < 2:
            return results
        used: set[int] = set()
        pairs = []
        for i in range(len(results)):
            for j in range(i + 1, len(results)):
                a, b = results[i], results[j]
                ra, rb = a["radius_px"], b["radius_px"]
                if max(ra, rb) / max(min(ra, rb), 1e-6) > 1.35:
                    continue
                if point_distance(a["other_px"], b["other_px"]) > max(4.0, 0.4 * max(ra, rb)):
                    continue
                hinge_dist = point_distance(a["hinge_px"], b["hinge_px"])
                if not (0.65 * (ra + rb) <= hinge_dist <= 1.35 * (ra + rb)):
                    continue
                if angle_difference_deg(a["opening_angle"], b["opening_angle"]) > 14.0:
                    continue
                if point_line_distance(b["hinge_px"], a["hinge_px"], a["other_px"]) > max(4.0, 0.25 * max(ra, rb)):
                    continue
                pairs.append((1.0 - point_distance(a["other_px"], b["other_px"]) / max(4.0, 0.4 * ra), i, j))
        pairs.sort(reverse=True)
        output = list(results)
        for _score, i, j in pairs:
            if i in used or j in used:
                continue
            a, b = results[i], results[j]
            used.update({i, j})
            subtype = "double_swing"
            score = min(1.0, max(a["score"], b["score"]) + 0.08)
            output.append(
                {
                    "category": "door",
                    "subtype": subtype,
                    "bbox_px": bbox_union(a["bbox_px"], b["bbox_px"]),
                    "opening_px": [a["hinge_px"], b["hinge_px"]],
                    "score": score,
                    "primitives": a["primitives"] + b["primitives"],
                    "evidence": {
                        "paired_arcs": True,
                        "arc_radius_px": [round(a["radius_px"], 2), round(b["radius_px"], 2)],
                        "component_scores": [round(a["score"], 4), round(b["score"], 4)],
                    },
                    "hinge_px": a["hinge_px"],
                    "other_px": b["hinge_px"],
                    "radius_px": max(a["radius_px"], b["radius_px"]),
                    "opening_angle": math.degrees(
                        math.atan2(b["hinge_px"][1] - a["hinge_px"][1], b["hinge_px"][0] - a["hinge_px"][0])
                    )
                    % 180.0,
                }
            )
        return [item for index, item in enumerate(output) if index not in used]

    # ------------------------------------------------------------------
    # Window detection: parallel line groups + end caps + wall support
    # ------------------------------------------------------------------
    def _detect_windows(
        self,
        grey: np.ndarray,
        binary: np.ndarray,
        wall_mask: np.ndarray,
        segments: list[dict],
        diag: float,
        min_score: float,
    ):
        min_len = max(9.0, 0.006 * diag)
        max_len = min(0.32 * diag, 240.0)
        candidate_segments = [
            segment for segment in segments if min_len <= segment["length"] <= max_len
        ]
        if len(candidate_segments) < 2:
            return [], {"groups": 0}
        max_spread = max(4.0, 0.010 * diag)
        min_width = max(10.0, 0.012 * diag)
        max_width = min(0.30 * diag, 230.0)
        small_segments = [
            segment
            for segment in segments
            if 2.0 <= segment["length"] <= max(8.0, 2.4 * max_spread + 6.0)
        ]

        # Orientation clusters (greedy, longest first).
        clusters: list[dict] = []
        for segment in sorted(candidate_segments, key=lambda item: -item["length"]):
            placed = False
            for cluster in clusters:
                if angle_difference_deg(segment["angle"], cluster["angle"]) <= 4.0:
                    cluster["segments"].append(segment)
                    placed = True
                    break
            if not placed:
                clusters.append({"angle": segment["angle"], "segments": [segment]})

        raw_groups: list[dict] = []
        for cluster in clusters:
            members_list = cluster["segments"]
            if len(members_list) < 2:
                continue
            rad = math.radians(cluster["angle"])
            ux, uy = math.cos(rad), math.sin(rad)
            nx, ny = -uy, ux
            decorated = []
            for segment in members_list:
                mid = ((segment["x0"] + segment["x1"]) / 2, (segment["y0"] + segment["y1"]) / 2)
                along_values = sorted(
                    (segment["x0"] * ux + segment["y0"] * uy, segment["x1"] * ux + segment["y1"] * uy)
                )
                decorated.append(
                    {
                        "segment": segment,
                        "offset": mid[0] * nx + mid[1] * ny,
                        "start": along_values[0],
                        "end": along_values[1],
                        "length": along_values[1] - along_values[0],
                    }
                )
            decorated.sort(key=lambda item: item["offset"])
            seen: set[tuple[int, ...]] = set()
            for i, seed in enumerate(decorated):
                members = [seed]
                for j in range(i + 1, len(decorated)):
                    other = decorated[j]
                    if other["offset"] - seed["offset"] > max_spread:
                        break
                    if other["offset"] - seed["offset"] < 1.2:
                        continue
                    overlap = max(
                        0.0,
                        min(seed["end"], other["end"]) - max(seed["start"], other["start"]),
                    )
                    if overlap < 0.45 * min(seed["length"], other["length"]):
                        continue
                    members.append(other)
                if len(members) < 2 or len(members) > 6:
                    continue
                key = tuple(sorted(item["segment"]["id"] for item in members))
                if key in seen:
                    continue
                seen.add(key)
                start = min(item["start"] for item in members)
                end = max(item["end"] for item in members)
                width = end - start
                if not (min_width <= width <= max_width):
                    continue
                offsets = [item["offset"] for item in members]
                spread = max(offsets) - min(offsets)
                if spread <= 0.5 or spread / max(width, 1e-6) > 0.25:
                    continue
                coverage = sum(
                    max(0.0, min(end, item["end"]) - max(start, item["start"]))
                    for item in members
                ) / max(width * len(members), 1e-6)
                if coverage < 0.55:
                    continue
                mid_offset = (min(offsets) + max(offsets)) / 2.0
                point_a = (start * ux + mid_offset * nx, start * uy + mid_offset * ny)
                point_b = (end * ux + mid_offset * nx, end * uy + mid_offset * ny)
                gap_info = self._raster_wall_gap(
                    binary, wall_mask, point_a, point_b, width, spread
                )
                if not gap_info["accepted"]:
                    continue
                end_cap_support, caps = self._raster_end_caps(
                    small_segments,
                    {item["segment"]["id"] for item in members},
                    cluster["angle"],
                    point_a,
                    point_b,
                    width,
                    spread,
                )
                mullions = self._raster_mullions(
                    small_segments,
                    {item["segment"]["id"] for item in members},
                    cluster["angle"],
                    start,
                    end,
                    width,
                    mid_offset,
                    spread,
                    ux,
                    uy,
                    nx,
                    ny,
                )
                if end_cap_support < 0.5 and not mullions and len(members) < 3:
                    continue
                parallel_support = min(1.0, 0.35 + 0.22 * len(members))
                size_score = 1.0 if 0.015 <= width / max(diag, 1e-6) <= 0.42 else 0.35
                score = (
                    0.26 * parallel_support
                    + 0.26 * gap_info["score"]
                    + 0.18 * end_cap_support
                    + 0.10 * min(1.0, coverage)
                    + 0.08 * (1.0 if mullions else 0.0)
                    + 0.12 * size_score
                )
                if score < min_score:
                    continue
                bbox = bbox_from_points(
                    [(point_a[0], point_a[1]), (point_b[0], point_b[1])]
                    + [
                        point
                        for member in members
                        for point in (
                            (member["segment"]["x0"], member["segment"]["y0"]),
                            (member["segment"]["x1"], member["segment"]["y1"]),
                        )
                    ]
                )
                raw_groups.append(
                    {
                        "category": "window",
                        "subtype": "multi_panel"
                        if len(members) >= 4 or mullions or len(members) >= 3
                        else "window_assembly",
                        "bbox_px": bbox,
                        "opening_px": [point_a, point_b],
                        "score": score,
                        "angle": cluster["angle"],
                        "offset_mid": mid_offset,
                        "span": [start, end],
                        "width": width,
                        "spread": spread,
                        "u": [ux, uy],
                        "n": [nx, ny],
                        "primitives": [
                            {
                                "type": "raster_line",
                                "role": "window_frame",
                                "segment_px": [
                                    [round(m["segment"]["x0"], 2), round(m["segment"]["y0"], 2)],
                                    [round(m["segment"]["x1"], 2), round(m["segment"]["y1"], 2)],
                                ],
                                "source": m["segment"]["source"],
                            }
                            for m in members
                        ]
                        + [
                            {
                                "type": "raster_line",
                                "role": "end_cap",
                                "segment_px": [
                                    [round(cap["x0"], 2), round(cap["y0"], 2)],
                                    [round(cap["x1"], 2), round(cap["y1"], 2)],
                                ],
                                "source": cap["source"],
                            }
                            for cap in caps
                        ],
                        "evidence": {
                            "parallel_line_count": len(members),
                            "spacing_px": round(spread / max(len(members) - 1, 1), 2),
                            "frame_spread_px": round(spread, 2),
                            "opening_width_px": round(width, 2),
                            "coverage": round(coverage, 4),
                            "end_cap_support": round(end_cap_support, 4),
                            "mullion_count": mullions,
                            "wall_gap": gap_info,
                            "size_fraction_of_tile": round(width / max(diag, 1e-6), 4),
                            "score_components": {
                                "parallel": round(parallel_support, 4),
                                "wall_gap": round(gap_info["score"], 4),
                                "end_caps": round(end_cap_support, 4),
                                "coverage": round(min(1.0, coverage), 4),
                                "size": round(size_score, 4),
                            },
                        },
                    }
                )
        merged = self._merge_pixel_windows(raw_groups, max_spread)
        return merged, {"groups": len(raw_groups), "merged": len(merged)}

    def _raster_wall_gap(
        self,
        binary: np.ndarray,
        wall_mask: np.ndarray,
        point_a,
        point_b,
        width: float,
        spread: float,
    ) -> dict:
        """Check for a paper opening with thick wall continuing on both sides."""
        height, width_px = binary.shape[:2]
        length = point_distance(point_a, point_b)
        if length <= 1e-6:
            return {"accepted": False, "score": 0.0, "reason": "zero length"}
        ux = (point_b[0] - point_a[0]) / length
        uy = (point_b[1] - point_a[1]) / length
        nx, ny = -uy, ux
        half_thickness = max(2.0, min(6.0, spread * 0.7 + 1.5))
        probe_len = max(4.0, min(0.45 * width, 35.0))

        def density(mask: np.ndarray, cx: float, cy: float, half_along: float, half_perp: float) -> float:
            x0 = int(round(cx - abs(ux) * half_along - abs(nx) * half_perp))
            x1 = int(round(cx + abs(ux) * half_along + abs(nx) * half_perp))
            y0 = int(round(cy - abs(uy) * half_along - abs(ny) * half_perp))
            y1 = int(round(cy + abs(uy) * half_along + abs(ny) * half_perp))
            x0, x1 = max(0, x0), min(width_px, max(x0 + 1, x1 + 1))
            y0, y1 = max(0, y0), min(height, max(y0 + 1, y1 + 1))
            patch = mask[y0:y1, x0:x1]
            return float((patch > 0).mean()) if patch.size else 0.0

        # Inside the opening: thick wall should be mostly absent.
        inside_wall = 0.0
        inside_ink = 0.0
        samples = 7
        for index in range(samples):
            t = 0.15 + 0.70 * index / (samples - 1)
            cx = point_a[0] + (point_b[0] - point_a[0]) * t
            cy = point_a[1] + (point_b[1] - point_a[1]) * t
            inside_wall += density(wall_mask, cx, cy, length / (samples * 2.0), half_thickness)
            inside_ink += density(binary, cx, cy, length / (samples * 2.0), half_thickness)
        inside_wall /= samples
        inside_ink /= samples
        side_scores = []
        for origin, direction in ((point_a, -1.0), (point_b, 1.0)):
            cx = origin[0] + direction * ux * probe_len * 0.6
            cy = origin[1] + direction * uy * probe_len * 0.6
            side_scores.append(
                density(wall_mask, cx, cy, probe_len * 0.45, half_thickness + 1.5)
            )
        min_side = min(side_scores)
        max_side = max(side_scores)
        accepted = (
            min_side >= 0.10
            and inside_wall <= 0.22
            and inside_ink >= 0.005
            and max_side >= 0.15
        )
        score = max(
            0.0,
            min(
                1.0,
                0.55 * min(1.0, min_side / 0.30)
                + 0.25 * min(1.0, inside_ink / 0.08)
                + 0.20 * max(0.0, 1.0 - inside_wall / 0.30),
            ),
        )
        return {
            "accepted": accepted,
            "score": round(score, 4),
            "wall_density_inside": round(inside_wall, 4),
            "ink_density_inside": round(inside_ink, 4),
            "wall_density_sides": [round(value, 4) for value in side_scores],
        }

    def _raster_end_caps(
        self,
        small_segments: list[dict],
        member_ids: set[int],
        angle: float,
        point_a,
        point_b,
        width: float,
        spread: float,
    ):
        caps = []
        ends = set()
        tolerance = max(3.0, 0.35 * spread, 0.10 * width)
        for segment in small_segments:
            if segment["id"] in member_ids:
                continue
            if abs(angle_difference_deg(angle, segment["angle"]) - 90.0) > 18.0:
                continue
            mid = ((segment["x0"] + segment["x1"]) / 2, (segment["y0"] + segment["y1"]) / 2)
            for index, endpoint in enumerate((point_a, point_b)):
                if point_distance(mid, endpoint) <= tolerance:
                    caps.append(segment)
                    ends.add(index)
        return len(ends) / 2.0, caps

    def _raster_mullions(
        self,
        small_segments: list[dict],
        member_ids: set[int],
        angle: float,
        start: float,
        end: float,
        width: float,
        mid_offset: float,
        spread: float,
        ux: float,
        uy: float,
        nx: float,
        ny: float,
    ) -> int:
        count = 0
        for segment in small_segments:
            if segment["id"] in member_ids:
                continue
            if abs(angle_difference_deg(angle, segment["angle"]) - 90.0) > 18.0:
                continue
            mid = ((segment["x0"] + segment["x1"]) / 2, (segment["y0"] + segment["y1"]) / 2)
            along = mid[0] * ux + mid[1] * uy
            perp = mid[0] * nx + mid[1] * ny
            if (
                start + 0.12 * width < along < end - 0.12 * width
                and abs(perp - mid_offset) <= spread + 2.0
            ):
                count += 1
        return count

    def _merge_pixel_windows(self, groups: list[dict], max_spread: float) -> list[dict]:
        if not groups:
            return []
        n = len(groups)
        parent = list(range(n))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for i in range(n):
            for j in range(i + 1, n):
                a, b = groups[i], groups[j]
                if angle_difference_deg(a["angle"], b["angle"]) > 5.0:
                    continue
                ux, uy = a["u"]
                nx, ny = a["n"]
                b_mid = b["opening_px"][0]
                b_offset = b_mid[0] * nx + b_mid[1] * ny
                if abs(b_offset - a["offset_mid"]) > max_spread * 1.4:
                    continue
                b_points = b["opening_px"]
                b_along = sorted(
                    (point[0] * ux + point[1] * uy for point in b_points)
                )
                gap = max(a["span"][0], b_along[0]) - min(a["span"][1], b_along[1])
                if gap > max(3.0, 0.18 * max(a["width"], b["width"])):
                    continue
                merged_width = max(a["span"][1], b_along[1]) - min(a["span"][0], b_along[0])
                if merged_width > max(a["width"], b["width"]) * 2.3:
                    continue
                union(i, j)
        clusters: dict[int, list[dict]] = {}
        for index, group in enumerate(groups):
            clusters.setdefault(find(index), []).append(group)
        merged = []
        for members in clusters.values():
            if len(members) == 1:
                merged.append(members[0])
                continue
            reference = max(members, key=lambda item: item["width"])
            ux, uy = reference["u"]
            nx, ny = reference["n"]
            spans = []
            offsets = []
            primitives = []
            evidence_merge = []
            for member in members:
                spans.extend(
                    (point[0] * ux + point[1] * uy for point in member["opening_px"])
                )
                offsets.append(
                    member["opening_px"][0][0] * nx + member["opening_px"][0][1] * ny
                )
                primitives.extend(member.get("primitives", []))
                evidence_merge.append(member.get("evidence", {}))
            start, end = min(spans), max(spans)
            mid_offset = sum(offsets) / len(offsets)
            point_a = (start * ux + mid_offset * nx, start * uy + mid_offset * ny)
            point_b = (end * ux + mid_offset * nx, end * uy + mid_offset * ny)
            bbox = bbox_from_points(
                [(point_a[0], point_a[1]), (point_b[0], point_b[1])]
                + [
                    point
                    for member in members
                    for point in (
                        (member["bbox_px"][0], member["bbox_px"][1]),
                        (member["bbox_px"][2], member["bbox_px"][3]),
                        (member["bbox_px"][0], member["bbox_px"][3]),
                        (member["bbox_px"][2], member["bbox_px"][1]),
                    )
                ]
            )
            score = max(member["score"] for member in members) + 0.04 * min(1, len(members) - 1)
            merged.append(
                {
                    "category": "window",
                    "subtype": "multi_panel" if len(members) > 1 else reference["subtype"],
                    "bbox_px": bbox,
                    "opening_px": [point_a, point_b],
                    "score": min(1.0, score),
                    "angle": reference["angle"],
                    "offset_mid": mid_offset,
                    "span": [start, end],
                    "width": end - start,
                    "spread": reference["spread"],
                    "u": reference["u"],
                    "n": reference["n"],
                    "primitives": primitives,
                    "evidence": {
                        "merged_panels": len(members),
                        "panel_scores": [round(member["score"], 4) for member in members],
                        "panel_evidence": evidence_merge,
                    },
                }
            )
        return merged

    # ------------------------------------------------------------------
    # Multi-scale template matching
    # ------------------------------------------------------------------
    def _template_pass(
        self,
        grey: np.ndarray,
        binary: np.ndarray,
        edges: np.ndarray,
        wall_mask: np.ndarray,
        segments: list[dict],
        diag: float,
        min_score: float,
    ):
        """Bounded multi-scale templates for door arc/leaf and window frames."""
        peaks = 0
        candidates: list[dict] = []
        # Build synthetic templates at a base symbol size relative to tile.
        base = max(28.0, min(72.0, 0.045 * diag))
        for scale in (0.75, 1.0, 1.35):
            size = int(round(base * scale))
            if size < 18 or size > min(grey.shape) * 0.8:
                continue
            # Window template: parallel lines with end caps.
            win_tpl = np.zeros((max(8, size // 2), size), np.uint8)
            for row in (2, win_tpl.shape[0] // 2, win_tpl.shape[0] - 3):
                cv2.line(win_tpl, (2, row), (size - 3, row), 255, 1)
            cv2.line(win_tpl, (2, 2), (2, win_tpl.shape[0] - 3), 255, 1)
            cv2.line(win_tpl, (size - 3, 2), (size - 3, win_tpl.shape[0] - 3), 255, 1)
            win_edges = cv2.Canny(win_tpl, 50, 150)
            peaks += self._match_template(
                edges,
                win_edges,
                "window",
                size,
                scale,
                segments,
                binary,
                wall_mask,
                candidates,
                min_score,
                base,
            )
            # Door template: quarter arc + leaf.
            door_tpl = np.zeros((size, size), np.uint8)
            r = int(size * 0.72)
            origin = (int(size * 0.14), int(size * 0.86))
            cv2.ellipse(door_tpl, origin, (r, r), 0, 270, 360, 255, 1)
            cv2.line(door_tpl, origin, (origin[0], origin[1] - r), 255, 1)
            door_edges = cv2.Canny(door_tpl, 50, 150)
            peaks += self._match_template(
                edges,
                door_edges,
                "door",
                size,
                scale,
                segments,
                binary,
                wall_mask,
                candidates,
                max(0.55, min_score + 0.10),
                base,
            )
        return peaks, candidates

    def _match_template(
        self,
        edges: np.ndarray,
        template: np.ndarray,
        category: str,
        size: int,
        scale: float,
        segments: list[dict],
        binary: np.ndarray,
        wall_mask: np.ndarray,
        out: list[dict],
        threshold: float,
        base: float,
    ) -> int:
        if template.shape[0] >= edges.shape[0] or template.shape[1] >= edges.shape[1]:
            return 0
        try:
            result = cv2.matchTemplate(edges, template, cv2.TM_CCOEFF_NORMED)
        except Exception:
            return 0
        peaks = 0
        local = result.copy()
        h, w = template.shape[:2]
        while True:
            _min_val, max_val, _min_loc, max_loc = cv2.minMaxLoc(local)
            if max_val < threshold or peaks >= 6:
                break
            x, y = max_loc
            # Suppress neighbourhood.
            y0, y1 = max(0, y - h // 2), min(local.shape[0], y + h // 2 + 1)
            x0, x1 = max(0, x - w // 2), min(local.shape[1], x + w // 2 + 1)
            local[y0:y1, x0:x1] = -1.0
            peaks += 1
            bbox = [float(x), float(y), float(x + w), float(y + h)]
            if category == "window":
                parallel = 0
                for segment in segments:
                    mid = ((segment["x0"] + segment["x1"]) / 2, (segment["y0"] + segment["y1"]) / 2)
                    if bbox[0] <= mid[0] <= bbox[2] and bbox[1] <= mid[1] <= bbox[3]:
                        if abs(segment["angle"] - 0.0) <= 15.0 or abs(segment["angle"] - 180.0) <= 15.0:
                            parallel += 1
                if parallel < 2:
                    continue
                gap = self._raster_wall_gap(
                    binary,
                    wall_mask,
                    (bbox[0], (bbox[1] + bbox[3]) / 2),
                    (bbox[2], (bbox[1] + bbox[3]) / 2),
                    max(1.0, bbox[2] - bbox[0]),
                    max(2.0, (bbox[3] - bbox[1]) / 3.0),
                )
                if not gap["accepted"]:
                    continue
                subtype = "window_assembly"
                evidence = {
                    "method": "multi_scale_template",
                    "template": "window_frame",
                    "template_scale": scale,
                    "template_score": round(float(max_val), 4),
                    "validated_parallel_lines": parallel,
                }
                primitives = []
            else:
                # Require edge evidence in the arc region and a nearby leaf-like segment.
                leaf_support = 0
                for segment in segments:
                    mid = ((segment["x0"] + segment["x1"]) / 2, (segment["y0"] + segment["y1"]) / 2)
                    if bbox[0] <= mid[0] <= bbox[2] and bbox[1] <= mid[1] <= bbox[3]:
                        leaf_support += 1
                if leaf_support < 1:
                    continue
                edge_density = float((edges[y : y + h, x : x + w] > 0).mean())
                if edge_density < 0.02:
                    continue
                subtype = "single_swing"
                evidence = {
                    "method": "multi_scale_template",
                    "template": "door_arc_leaf",
                    "template_scale": scale,
                    "template_score": round(float(max_val), 4),
                    "validated_segments": leaf_support,
                    "edge_density": round(edge_density, 4),
                }
                primitives = []
            out.append(
                {
                    "category": category,
                    "subtype": subtype,
                    "bbox_px": bbox,
                    "opening_px": None,
                    "score": float(max_val) * 0.85,
                    "primitives": primitives,
                    "evidence": evidence,
                }
            )
        return peaks

    def _dedupe_norm(self, candidates: list[Candidate], iou_threshold: float) -> list[Candidate]:
        ordered = sorted(candidates, key=lambda item: -item.raw_score)
        kept = []
        for candidate in ordered:
            if any(
                existing.entity_category == candidate.entity_category
                and bbox_iou(existing.bbox, candidate.bbox) >= iou_threshold
                for existing in kept
            ):
                continue
            kept.append(candidate)
        return kept
