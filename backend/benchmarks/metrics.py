"""Benchmark engine: one-to-one matching and detection metrics.

The engine is pure Python and has no Django imports. It consumes reference
annotations (the export format described in :mod:`benchmarks.annotations`) and
a predictions document with the same ``documents -> pages -> objects`` shape,
optionally carrying run metadata:

* ``algorithm`` (object, page, document or payload level);
* ``processing_time_s``;
* ``inference_cost`` (numeric, in the run's currency);
* ``manual_corrections`` (integer count).

Matching rules
--------------
* Objects are only compared on the same drawing and page.
* Categories must match (a door prediction never matches a window reference).
* Bounding boxes match when IoU >= ``iou_threshold`` (default 0.50).
* Opening segments match when they have comparable direction (within 15°) and
  either their endpoints agree within ``segment_tolerance`` of the page, or
  they overlap by at least half of the shorter segment while staying within
  ``segment_tolerance`` perpendicular distance.
* Mixed geometry (bbox vs segment) is compared by the IoU of the segment's
  enclosing box against the bbox, and flagged in the match record.
* Matching is greedy by descending similarity, deterministic in tie-breaking,
  and strictly one-to-one. An unmatched prediction that still exceeds the
  threshold against any reference is counted as a **duplicate prediction**:
  it is a false positive and receives no credit for the same occurrence.

Counts are integers; rates are floats in [0, 1]. ``count_error`` is
``abs(predictions - references)`` for the group.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from .annotations import AnnotationError, validate_bbox, validate_segment

DEFAULT_IOU = 0.50


class IdentityError(AnnotationError):
    """A prediction or reference drawing cannot be reconciled by identity."""


def _alias_tokens(document: dict) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    drawing_id = str(document.get("drawing_id") or "").strip()
    sha256 = str(document.get("sha256") or "").strip()
    if drawing_id:
        tokens.append(("id", drawing_id))
    if sha256:
        tokens.append(("sha", sha256))
    return tokens


def _document_revision(document: dict) -> str:
    value = document.get("file_revision") or document.get("revision")
    if value:
        return str(value).strip()
    # The file content hash is the revision of the file itself when no explicit
    # revision label is supplied.
    return str(document.get("sha256") or "").strip()


class IdentityResolver:
    """Reconcile DB UUIDs and CLI SHA-256 identities through explicit aliases.

    Each document contributes its ``drawing_id`` and ``sha256`` aliases. Both
    aliases of one document are the same physical file, and ``identity_map``
    entries (document, page or region scoped) can link further aliases. The
    resolved scope key is ``(document_root, file_revision, page, region)`` so
    two drawings or two revisions of the same drawing never cross-match.
    """

    def __init__(self, reference_payload: dict, prediction_payload: dict):
        self._parent: dict[tuple[str, str], tuple[str, str]] = {}
        self._revision_by_token: dict[tuple[str, str], str] = {}

        def add(token):
            if token not in self._parent:
                self._parent[token] = token

        def find(token):
            add(token)
            while self._parent[token] != token:
                self._parent[token] = self._parent[self._parent[token]]
                token = self._parent[token]
            return token

        def union(a, b):
            add(a)
            add(b)
            ra, rb = find(a), find(b)
            if ra != rb:
                self._parent[rb] = ra

        def register_entry(entry: dict):
            if not isinstance(entry, dict):
                return
            tokens = _alias_tokens(entry)
            canonical = str(entry.get("canonical") or "").strip()
            if canonical:
                canonical_token = ("canonical", canonical)
                tokens.append(canonical_token)
            for token in tokens[1:]:
                union(tokens[0], token)
            revision = str(entry.get("file_revision") or "").strip()
            if revision:
                for token in tokens:
                    self._revision_by_token.setdefault(token, revision)

        for payload in (reference_payload, prediction_payload):
            if not isinstance(payload, dict):
                continue
            for entry in payload.get("identity_map") or []:
                register_entry(entry)
            for document in payload.get("documents") or []:
                if not isinstance(document, dict):
                    continue
                tokens = _alias_tokens(document)
                if tokens:
                    for token in tokens[1:]:
                        union(tokens[0], token)
                revision = _document_revision(document)
                if revision:
                    for token in tokens:
                        self._revision_by_token.setdefault(token, revision)
        self._reference_roots: set[tuple[str, str]] = set()
        for document in reference_payload.get("documents") or []:
            if not isinstance(document, dict):
                continue
            for token in _alias_tokens(document):
                self._reference_roots.add(find(token))
        self._find = find
        self._reference_document_tokens = [
            set(_alias_tokens(document))
            for document in (reference_payload.get("documents") or [])
            if isinstance(document, dict)
        ]
        # A mapping entry that only supplies a reference alias is considered
        # reference-side when it shares a root with a reference document.
        ref_roots = set()
        for document in reference_payload.get("documents") or []:
            if not isinstance(document, dict):
                continue
            for token in _alias_tokens(document):
                ref_roots.add(find(token))
        self._reference_roots = ref_roots

    def resolve_document(self, document: dict, *, role: str) -> tuple[tuple[str, str], str]:
        tokens = _alias_tokens(document)
        if not tokens:
            raise IdentityError(
                f"A {role} document has no drawing_id or sha256; identity is unknown."
            )
        roots = {self._find(token) for token in tokens}
        matching = [root for root in roots if root in self._reference_roots]
        if not matching:
            identifiers = ", ".join(f"{kind}={value}" for kind, value in tokens)
            raise IdentityError(
                f"Unknown {role} drawing identity ({identifiers}); add an explicit identity_map entry."
            )
        if len(matching) > 1:
            raise IdentityError(
                f"Ambiguous {role} drawing identity: aliases resolve to different reference drawings."
            )
        root = matching[0]
        revision = _document_revision(document)
        if not revision:
            for token in tokens:
                revision = self._revision_by_token.get(token, "")
                if revision:
                    break
        return root, revision

    def scope(self, document: dict, page: dict, obj: dict, *, role: str) -> tuple:
        root, revision = self.resolve_document(document, role=role)
        page_number = int(page.get("page_number") or 0)
        region = (
            obj.get("region")
            or obj.get("region_id")
            or page.get("region")
            or page.get("region_id")
            or document.get("region")
            or document.get("region_id")
            or ""
        )
        return (root, revision, page_number, str(region).strip())

DEFAULT_SEGMENT_TOLERANCE = 0.02
ANGLE_TOLERANCE_DEG = 15.0


def _load(source: str | Path | dict) -> dict:
    if isinstance(source, dict):
        return source
    path = Path(source)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise AnnotationError(f"Cannot read benchmark file {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise AnnotationError(f"Benchmark file {path} is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise AnnotationError("A benchmark document must be a JSON object.")
    return payload


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------
def bbox_iou(a: list[float], b: list[float]) -> float:
    """Intersection over union of two normalised ``[x0, y0, x1, y1]`` boxes."""
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax1 - ax0) * max(0.0, ay1 - ay0)
    area_b = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def segment_bbox(segment: list[list[float]]) -> list[float]:
    xs = [segment[0][0], segment[1][0]]
    ys = [segment[0][1], segment[1][1]]
    return [min(xs), min(ys), max(xs), max(ys)]


def _point_line_distance(point, a, b) -> float:
    ax, ay = a
    bx, by = b
    px, py = point
    dx, dy = bx - ax, by - ay
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return math.hypot(px - ax, py - ay)
    return abs(dx * (ay - py) - (ax - px) * dy) / length


def _segment_angle(segment) -> float:
    return math.degrees(
        math.atan2(segment[1][1] - segment[0][1], segment[1][0] - segment[0][0])
    ) % 180.0


def _angle_difference(a: float, b: float) -> float:
    diff = abs(a - b) % 180.0
    return min(diff, 180.0 - diff)


def _projection_overlap(a, b) -> tuple[float, float]:
    """Return (overlap_length, min_length) when projecting onto the longer segment."""
    la = math.hypot(a[1][0] - a[0][0], a[1][1] - a[0][1])
    lb = math.hypot(b[1][0] - b[0][0], b[1][1] - b[0][1])
    base, other = (a, b) if la >= lb else (b, a)
    dx = base[1][0] - base[0][0]
    dy = base[1][1] - base[0][1]
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return 0.0, min(la, lb)
    ux, uy = dx / length, dy / length

    def along(point):
        return (point[0] - base[0][0]) * ux + (point[1] - base[0][1]) * uy

    o0, o1 = sorted((along(other[0]), along(other[1])))
    b0, b1 = sorted((along(base[0]), along(base[1])))
    overlap = max(0.0, min(b1, o1) - max(b0, o0))
    return overlap, min(la, lb)


def segment_match_score(
    a: list[list[float]],
    b: list[list[float]],
    tolerance: float = DEFAULT_SEGMENT_TOLERANCE,
) -> float | None:
    """Similarity score in (0, 1] when two opening segments match, else None."""
    angle_diff = _angle_difference(_segment_angle(a), _segment_angle(b))
    if angle_diff > ANGLE_TOLERANCE_DEG:
        return None
    direct = max(
        math.hypot(a[0][0] - b[0][0], a[0][1] - b[0][1]),
        math.hypot(a[1][0] - b[1][0], a[1][1] - b[1][1]),
    )
    flipped = max(
        math.hypot(a[0][0] - b[1][0], a[0][1] - b[1][1]),
        math.hypot(a[1][0] - b[0][0], a[1][1] - b[0][1]),
    )
    endpoint_distance = min(direct, flipped)
    if endpoint_distance <= tolerance:
        return 1.0 - 0.5 * (endpoint_distance / max(tolerance, 1e-9))

    if (
        _point_line_distance(a[0], b[0], b[1]) <= tolerance * 0.5
        and _point_line_distance(a[1], b[0], b[1]) <= tolerance * 0.5
        and _point_line_distance(b[0], a[0], a[1]) <= tolerance * 0.5
        and _point_line_distance(b[1], a[0], a[1]) <= tolerance * 0.5
    ):
        overlap, min_length = _projection_overlap(a, b)
        if min_length > 0 and overlap / min_length >= 0.5:
            return 0.5 + 0.5 * min(1.0, overlap / min_length)
    return None


def geometry_match_score(
    ref_obj: dict,
    pred_obj: dict,
    *,
    iou_threshold: float = DEFAULT_IOU,
    segment_tolerance: float = DEFAULT_SEGMENT_TOLERANCE,
) -> tuple[float | None, str]:
    """Score a reference/prediction pair; return (score_or_None, match_type)."""
    ref_geom = ref_obj.get("geometry_type")
    pred_geom = pred_obj.get("geometry_type")
    if ref_geom == "bbox" and pred_geom == "bbox":
        iou = bbox_iou(validate_bbox(ref_obj.get("bbox")), validate_bbox(pred_obj.get("bbox")))
        return (iou, "iou") if iou >= iou_threshold else (None, "iou")
    if ref_geom == "segment" and pred_geom == "segment":
        score = segment_match_score(
            validate_segment(ref_obj.get("segment")),
            validate_segment(pred_obj.get("segment")),
            segment_tolerance,
        )
        return (score, "segment") if score is not None else (None, "segment")
    try:
        ref_box = (
            validate_bbox(ref_obj.get("bbox"))
            if ref_geom == "bbox"
            else segment_bbox(validate_segment(ref_obj.get("segment")))
        )
        pred_box = (
            validate_bbox(pred_obj.get("bbox"))
            if pred_geom == "bbox"
            else segment_bbox(validate_segment(pred_obj.get("segment")))
        )
    except AnnotationError:
        return None, "mixed"
    iou = bbox_iou(ref_box, pred_box)
    return (iou, "mixed") if iou >= iou_threshold else (None, "mixed")


# ---------------------------------------------------------------------------
# Payload walking
# ---------------------------------------------------------------------------
def _page_key(document: dict, page: dict) -> tuple[str, int]:
    drawing = (
        str(document.get("drawing_id") or "")
        or str(document.get("sha256") or "")
        or str(document.get("filename") or "")
    )
    return drawing, int(page.get("page_number") or 0)


def _resolve(payload: dict, document: dict, page: dict, obj: dict, key: str, default=None):
    for layer in (obj, page, document, payload):
        if isinstance(layer, dict) and key in layer and layer[key] is not None:
            return layer[key]
    return default


def _collect(
    payload: dict,
    role: str,
    *,
    include_unconfirmed: bool,
    include_ambiguous: bool,
    resolver: IdentityResolver | None = None,
):
    """Flatten objects with resolved grouping and metadata."""
    records = []
    for document in payload.get("documents") or []:
        if not isinstance(document, dict):
            continue
        if resolver is not None:
            # Validate identity even for documents with no scored objects.
            resolver.resolve_document(document, role=role)
        for page in document.get("pages") or []:
            if not isinstance(page, dict):
                continue
            key = _page_key(document, page)
            for obj in page.get("objects") or []:
                if not isinstance(obj, dict):
                    continue
                if role == "reference":
                    if obj.get("source") == "ai":
                        # AI output is never ground truth.
                        continue
                    if not include_unconfirmed and not obj.get("classification_confirmed", True):
                        continue
                    if not include_ambiguous and obj.get("ambiguous", False):
                        continue
                category = str(obj.get("category") or "").strip().lower()
                geometry_type = str(obj.get("geometry_type") or "").strip().lower()
                if category not in ("door", "window"):
                    continue
                if geometry_type not in ("bbox", "segment"):
                    continue
                algorithm = str(
                    _resolve(payload, document, page, obj, "algorithm", "unspecified")
                    or "unspecified"
                )
                if resolver is not None:
                    scope_key = resolver.scope(document, page, obj, role=role)
                    drawing_display = scope_key[0][1]
                    file_revision = scope_key[1]
                    region = scope_key[3]
                    page_number = scope_key[2]
                else:
                    scope_key = (key[0], "", key[1], "")
                    drawing_display = key[0]
                    file_revision = ""
                    region = ""
                    page_number = key[1]
                records.append(
                    {
                        "id": str(obj.get("id") or ""),
                        "role": role,
                        "drawing_id": drawing_display,
                        "scope_key": scope_key,
                        "file_revision": file_revision,
                        "region": region,
                        "page_number": page_number,
                        "filename": str(document.get("filename") or ""),
                        "sha256": str(document.get("sha256") or ""),
                        "project": str(document.get("project") or "unknown"),
                        "format": str(document.get("format") or "unknown").lower() or "unknown",
                        "category": category,
                        "geometry_type": geometry_type,
                        "bbox": obj.get("bbox") or [],
                        "segment": obj.get("segment") or [],
                        "tag": str(obj.get("tag") or ""),
                        "ambiguous": bool(obj.get("ambiguous", False)),
                        "confirmed": bool(obj.get("classification_confirmed", True)),
                        "algorithm": algorithm,
                        "object": obj,
                        "page": page,
                        "document": document,
                    }
                )
    return records


def _scope_metadata(payload: dict, documents: list[dict]) -> list[dict]:
    """Collect processing time, cost and correction counts once per scope.

    A value defined on a page applies to that page; on a document to that
    document; at payload level once per algorithm (a dataset-level run).
    """
    scopes = []

    def add(level: str, container: dict, document: dict | None, page: dict | None):
        algorithm = str(
            _resolve(payload, document or {}, page or {}, {}, "algorithm", "unspecified")
            or "unspecified"
        )
        entry = {
            "level": level,
            "algorithm": algorithm,
            "drawing_id": str((document or {}).get("drawing_id") or ""),
            "filename": str((document or {}).get("filename") or ""),
            "project": str((document or {}).get("project") or "unknown"),
            "format": str((document or {}).get("format") or "unknown").lower() or "unknown",
            "page_number": int((page or {}).get("page_number") or 0) if page else None,
            "processing_time_s": None,
            "inference_cost": None,
            "manual_corrections": None,
            "currency": str(
                container.get("currency")
                or (document or {}).get("currency")
                or payload.get("currency")
                or ""
            ),
        }
        for key in ("processing_time_s", "inference_cost", "manual_corrections"):
            if key in container and container[key] is not None:
                entry[key] = container[key]
        if any(
            entry[key] is not None
            for key in ("processing_time_s", "inference_cost", "manual_corrections")
        ):
            scopes.append(entry)

    for document in documents:
        if not isinstance(document, dict):
            continue
        add("document", document, document, None)
        for page in document.get("pages") or []:
            if isinstance(page, dict):
                add("page", page, document, page)
    add("payload", payload, None, None)
    payload_algos = set()
    collapsed = []
    for scope in scopes:
        if scope["level"] == "payload":
            if scope["algorithm"] in payload_algos:
                continue
            payload_algos.add(scope["algorithm"])
        collapsed.append(scope)
    return collapsed


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------
def _metrics(tp: int, fp: int, fn: int, duplicates: int, pred_count: int, ref_count: int) -> dict:
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "f1": round(f1, 6),
        "predicted_count": pred_count,
        "reference_count": ref_count,
        "count_error": abs(pred_count - ref_count),
        "signed_count_error": pred_count - ref_count,
        "duplicate_predictions": duplicates,
        "duplicate_rate": round(duplicates / pred_count, 6) if pred_count else 0.0,
        "duplicate_rate_among_matched": round(duplicates / tp, 6) if tp else 0.0,
    }


def _match_group(
    references: list[dict],
    predictions: list[dict],
    *,
    iou_threshold: float,
    segment_tolerance: float,
) -> dict:
    scores: dict[tuple[str, str], tuple[float, str]] = {}
    pairs = []
    for ref in references:
        for pred in predictions:
            if ref["category"] != pred["category"]:
                continue
            if ref.get("scope_key", (ref["drawing_id"], "", ref["page_number"], "")) != pred.get(
                "scope_key", (pred["drawing_id"], "", pred["page_number"], "")
            ):
                continue
            score, match_type = geometry_match_score(
                ref["object"],
                pred["object"],
                iou_threshold=iou_threshold,
                segment_tolerance=segment_tolerance,
            )
            if score is not None:
                scores[(ref["id"], pred["id"])] = (score, match_type)
                pairs.append((score, ref, pred, match_type))

    pairs.sort(
        key=lambda item: (
            -item[0],
            item[1]["drawing_id"],
            item[1]["page_number"],
            item[1]["category"],
            item[1]["id"],
            item[2]["id"],
        )
    )
    matched_refs: dict[str, dict] = {}
    matched_preds: dict[str, dict] = {}
    matches = []
    for score, ref, pred, match_type in pairs:
        if ref["id"] in matched_refs or pred["id"] in matched_preds:
            continue
        matched_refs[ref["id"]] = pred
        matched_preds[pred["id"]] = ref
        matches.append(
            {
                "reference_id": ref["id"],
                "prediction_id": pred["id"],
                "drawing_id": ref["drawing_id"],
                "filename": ref["filename"],
                "page_number": ref["page_number"],
                "category": ref["category"],
                "match_type": match_type,
                "similarity": round(score, 6),
                "algorithm": pred["algorithm"],
            }
        )

    duplicates = []
    for pred in predictions:
        if pred["id"] in matched_preds:
            continue
        if any(
            (ref["id"], pred["id"]) in scores
            for ref in references
            if ref["category"] == pred["category"]
            and ref.get("scope_key", (ref["drawing_id"], "", ref["page_number"], ""))
            == pred.get("scope_key", (pred["drawing_id"], "", pred["page_number"], ""))
        ):
            duplicates.append(pred)

    return {
        "matches": matches,
        "duplicates": duplicates,
        "unmatched_reference": [ref for ref in references if ref["id"] not in matched_refs],
        "unmatched_predictions": [pred for pred in predictions if pred["id"] not in matched_preds],
    }


def _object_summary(record: dict) -> dict:
    return {
        "id": record["id"],
        "drawing_id": record["drawing_id"],
        "filename": record["filename"],
        "page_number": record["page_number"],
        "category": record["category"],
        "geometry_type": record["geometry_type"],
        "bbox": record["bbox"],
        "segment": record["segment"],
        "tag": record["tag"],
        "algorithm": record["algorithm"],
        "ambiguous": record["ambiguous"],
    }


def _bucket():
    return {"tp": 0, "fp": 0, "fn": 0, "dup": 0, "pred": 0, "ref": 0}


def evaluate_documents(
    reference_payload: dict,
    prediction_payload: dict,
    *,
    iou_threshold: float = DEFAULT_IOU,
    segment_tolerance: float = DEFAULT_SEGMENT_TOLERANCE,
    include_unconfirmed: bool = False,
    include_ambiguous: bool = False,
) -> dict:
    """Evaluate predictions against reference annotations.

    When predictions carry several algorithms, each algorithm is scored
    independently against the same references and the dataset-level buckets
    are the sum of those independent evaluations. Use ``by_algorithm`` for the
    per-algorithm comparison.
    """
    resolver = IdentityResolver(reference_payload, prediction_payload)
    references = _collect(
        reference_payload,
        "reference",
        include_unconfirmed=include_unconfirmed,
        include_ambiguous=include_ambiguous,
        resolver=resolver,
    )
    predictions = _collect(
        prediction_payload,
        "prediction",
        include_unconfirmed=True,
        include_ambiguous=True,
        resolver=resolver,
    )

    ref_groups: dict[tuple, list[dict]] = defaultdict(list)
    for ref in references:
        ref_groups[ref["scope_key"]].append(ref)

    algorithms = sorted({pred["algorithm"] for pred in predictions}) or ["unspecified"]
    buckets: dict[str, dict[Any, dict]] = {
        "overall": {"all": _bucket()},
        "by_category": defaultdict(_bucket),
        "by_drawing": defaultdict(_bucket),
        "by_project": defaultdict(_bucket),
        "by_format": defaultdict(_bucket),
        "by_algorithm": defaultdict(_bucket),
        "by_page": defaultdict(_bucket),
    }
    all_matches: list[dict] = []
    all_duplicates: list[dict] = []
    all_unmatched_ref: list[dict] = []
    all_unmatched_pred: list[dict] = []

    def bump(group: str, key, field: str, amount: int = 1):
        buckets[group][key][field] += amount

    def bump_all(ref: dict | None, pred: dict | None, fields: dict[str, int], algorithm: str):
        for group, key in (
            ("overall", "all"),
            ("by_algorithm", algorithm),
        ):
            for field, amount in fields.items():
                bump(group, key, field, amount)
        if ref is not None:
            drawing_key = ref["filename"] or ref["drawing_id"] or "unknown"
            for group, key in (
                ("by_category", ref["category"]),
                ("by_drawing", drawing_key),
                ("by_project", ref["project"]),
                ("by_format", ref["format"]),
                ("by_page", f"{ref['drawing_id']}#{ref['page_number']}"),
            ):
                for field, amount in fields.items():
                    bump(group, key, field, amount)
        if pred is not None:
            drawing_key = pred["filename"] or pred["drawing_id"] or "unknown"
            for group, key in (
                ("by_category", pred["category"]),
                ("by_drawing", drawing_key),
                ("by_project", pred["project"]),
                ("by_format", pred["format"]),
                ("by_page", f"{pred['drawing_id']}#{pred['page_number']}"),
            ):
                for field, amount in fields.items():
                    bump(group, key, field, amount)

    for algorithm in algorithms:
        algo_preds = [pred for pred in predictions if pred["algorithm"] == algorithm]
        pred_groups: dict[tuple, list[dict]] = defaultdict(list)
        for pred in algo_preds:
            pred_groups[pred["scope_key"]].append(pred)
        for key in sorted(set(ref_groups) | set(pred_groups)):
            refs = ref_groups.get(key, [])
            preds = pred_groups.get(key, [])
            if not refs and not preds:
                continue
            result = _match_group(
                refs,
                preds,
                iou_threshold=iou_threshold,
                segment_tolerance=segment_tolerance,
            )
            matches = result["matches"]
            duplicates = result["duplicates"]
            unmatched_ref = result["unmatched_reference"]
            unmatched_pred = result["unmatched_predictions"]
            all_matches.extend(matches)
            all_duplicates.extend(duplicates)
            all_unmatched_ref.extend(unmatched_ref)
            all_unmatched_pred.extend(unmatched_pred)

            ref_by_id = {ref["id"]: ref for ref in refs}
            pred_by_id = {pred["id"]: pred for pred in preds}
            for match in matches:
                ref = ref_by_id[match["reference_id"]]
                pred = pred_by_id[match["prediction_id"]]
                # Count once per dimension, avoiding double-counting shared keys.
                seen = set()
                for group, key in (
                    ("overall", "all"),
                    ("by_algorithm", algorithm),
                    ("by_category", ref["category"]),
                    ("by_drawing", ref["filename"] or ref["drawing_id"] or "unknown"),
                    ("by_project", ref["project"]),
                    ("by_format", ref["format"]),
                    ("by_page", f"{ref['drawing_id']}#{ref['page_number']}"),
                ):
                    if (group, key) in seen:
                        continue
                    seen.add((group, key))
                    bump(group, key, "tp")
                    bump(group, key, "pred")
                    bump(group, key, "ref")
            dup_ids = {pred["id"] for pred in duplicates}
            for pred in unmatched_pred:
                fields = {"fp": 1, "pred": 1, "dup": 1 if pred["id"] in dup_ids else 0}
                seen = set()
                for group, key in (
                    ("overall", "all"),
                    ("by_algorithm", algorithm),
                    ("by_category", pred["category"]),
                    ("by_drawing", pred["filename"] or pred["drawing_id"] or "unknown"),
                    ("by_project", pred["project"]),
                    ("by_format", pred["format"]),
                    ("by_page", f"{pred['drawing_id']}#{pred['page_number']}"),
                ):
                    if (group, key) in seen:
                        continue
                    seen.add((group, key))
                    for field, amount in fields.items():
                        bump(group, key, field, amount)
            for ref in unmatched_ref:
                fields = {"fn": 1, "ref": 1}
                seen = set()
                for group, key in (
                    ("overall", "all"),
                    ("by_algorithm", algorithm),
                    ("by_category", ref["category"]),
                    ("by_drawing", ref["filename"] or ref["drawing_id"] or "unknown"),
                    ("by_project", ref["project"]),
                    ("by_format", ref["format"]),
                    ("by_page", f"{ref['drawing_id']}#{ref['page_number']}"),
                ):
                    if (group, key) in seen:
                        continue
                    seen.add((group, key))
                    for field, amount in fields.items():
                        bump(group, key, field, amount)

    # Metadata (time, cost, manual corrections) per scope.
    scopes = _scope_metadata(prediction_payload, prediction_payload.get("documents") or [])
    empty_meta = lambda: {"processing_time_s": 0.0, "inference_cost": 0.0, "manual_corrections": 0}
    metadata_groups: dict[str, Any] = {
        "overall": empty_meta(),
        "by_algorithm": defaultdict(empty_meta),
        "by_drawing": defaultdict(empty_meta),
        "by_project": defaultdict(empty_meta),
        "by_format": defaultdict(empty_meta),
    }
    currencies = set()

    def add_meta(bucket: dict, scope: dict):
        if scope.get("processing_time_s") is not None:
            bucket["processing_time_s"] += float(scope["processing_time_s"])
        if scope.get("inference_cost") is not None:
            bucket["inference_cost"] += float(scope["inference_cost"])
        if scope.get("manual_corrections") is not None:
            bucket["manual_corrections"] += int(scope["manual_corrections"])

    for scope in scopes:
        if scope.get("currency"):
            currencies.add(scope["currency"])
        add_meta(metadata_groups["overall"], scope)
        add_meta(metadata_groups["by_algorithm"][scope["algorithm"]], scope)
        if scope["level"] != "payload":
            add_meta(
                metadata_groups["by_drawing"][scope["filename"] or scope["drawing_id"] or "unknown"],
                scope,
            )
            add_meta(metadata_groups["by_project"][scope["project"]], scope)
            add_meta(metadata_groups["by_format"][scope["format"]], scope)
        elif len(prediction_payload.get("documents") or []) == 1:
            document = (prediction_payload.get("documents") or [])[0]
            add_meta(
                metadata_groups["by_drawing"][document.get("filename") or document.get("drawing_id") or "unknown"],
                scope,
            )
            add_meta(metadata_groups["by_project"][str(document.get("project") or "unknown")], scope)
            add_meta(metadata_groups["by_format"][str(document.get("format") or "unknown").lower()], scope)

    def finish(bucket: dict) -> dict:
        return _metrics(
            bucket["tp"], bucket["fp"], bucket["fn"], bucket["dup"], bucket["pred"], bucket["ref"]
        )

    report: dict[str, Any] = {
        "schema_version": 1,
        "kind": "grandee_benchmark_report",
        "parameters": {
            "iou_threshold": iou_threshold,
            "segment_tolerance": segment_tolerance,
            "include_unconfirmed": include_unconfirmed,
            "include_ambiguous": include_ambiguous,
            "match_rule": "one-to-one greedy by descending similarity, same drawing/page/category",
        },
        "overall": {
            **finish(buckets["overall"]["all"]),
            **metadata_groups["overall"],
            "currency": sorted(currencies)[0] if len(currencies) == 1 else "",
            "reference_objects_scored": len(references),
            "prediction_objects_scored": len(predictions),
            "algorithms": algorithms,
        },
        "by_category": {str(key): finish(value) for key, value in sorted(buckets["by_category"].items())},
        "by_drawing": {str(key): finish(value) for key, value in sorted(buckets["by_drawing"].items())},
        "by_project": {str(key): finish(value) for key, value in sorted(buckets["by_project"].items())},
        "by_format": {str(key): finish(value) for key, value in sorted(buckets["by_format"].items())},
        "by_algorithm": {
            str(key): {**finish(value), **metadata_groups["by_algorithm"][key]}
            for key, value in sorted(buckets["by_algorithm"].items())
        },
        "by_page": {
            str(key): finish(value) for key, value in sorted(buckets["by_page"].items())
        },
        "matches": all_matches,
        "duplicate_predictions": [
            {**_object_summary(pred), "reason": "matches a reference already credited or claimed"}
            for pred in all_duplicates
        ],
        "unmatched_reference": [_object_summary(ref) for ref in all_unmatched_ref],
        "unmatched_predictions": [_object_summary(pred) for pred in all_unmatched_pred],
    }
    for section in ("by_drawing", "by_project", "by_format"):
        for key, values in report[section].items():
            meta = metadata_groups[section].get(key)
            if meta:
                values.update(meta)
    return report


def evaluate_annotations(
    reference: str | Path | dict,
    candidate: str | Path | dict,
    *,
    iou_threshold: float = DEFAULT_IOU,
    segment_tolerance: float = DEFAULT_SEGMENT_TOLERANCE,
    include_unconfirmed: bool = False,
    include_ambiguous: bool = False,
) -> dict:
    """Convenience wrapper for comparing two annotation files."""
    reference_payload = _load(reference)
    candidate_payload = _load(candidate)
    return evaluate_documents(
        reference_payload,
        candidate_payload,
        iou_threshold=iou_threshold,
        segment_tolerance=segment_tolerance,
        include_unconfirmed=include_unconfirmed,
        include_ambiguous=include_ambiguous,
    )


def format_markdown_report(report: dict, title: str = "Benchmark report") -> str:
    """Render a compact factual markdown summary of a benchmark report."""
    overall = report.get("overall", {})
    lines = [
        f"# {title}",
        "",
        f"- IoU threshold: {report.get('parameters', {}).get('iou_threshold')}",
        f"- Segment tolerance: {report.get('parameters', {}).get('segment_tolerance')}",
        "",
        "## Overall",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
    ]
    for key in (
        "true_positives",
        "false_positives",
        "false_negatives",
        "precision",
        "recall",
        "f1",
        "predicted_count",
        "reference_count",
        "count_error",
        "duplicate_predictions",
        "duplicate_rate",
        "processing_time_s",
        "inference_cost",
        "manual_corrections",
    ):
        lines.append(f"| {key} | {overall.get(key)} |")
    for section, heading in (
        ("by_category", "By entity category"),
        ("by_drawing", "By drawing"),
        ("by_project", "By project"),
        ("by_format", "By drawing format"),
        ("by_algorithm", "By detection algorithm"),
    ):
        rows = report.get(section) or {}
        if not rows:
            continue
        lines += [
            "",
            f"## {heading}",
            "",
            "| Group | TP | FP | FN | Precision | Recall | F1 | Count error | Duplicates |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for name, row in rows.items():
            lines.append(
                f"| {name} | {row.get('true_positives')} | {row.get('false_positives')} | "
                f"{row.get('false_negatives')} | {row.get('precision')} | {row.get('recall')} | "
                f"{row.get('f1')} | {row.get('count_error')} | {row.get('duplicate_predictions')} |"
            )
    lines.append("")
    return "\n".join(lines)
