"""Detector F — Claude-assisted detection (two separate experiments).

1. ``candidate_classification`` — local detectors propose geometry; cropped
   images are sent to the model for door/window classification.
2. ``independent_visual_detection`` — overlapping drawing crops are sent to the
   model to find entities missed locally; returned locations are transformed
   back to page coordinates and validated against local evidence.

The client uses only the Python standard library (no SDK dependency). It is
disabled unless ``GRANDEE_ALLOW_CLAUDE_DETECTION=1`` and an API key is present.
Requests are cached, concurrency is bounded and a spending limit is enforced.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .base import BaseDetector, Candidate, DetectorOutput, make_candidate
from .geometry import bbox_iou

DEFAULT_PRICING = {
    # USD per million tokens (Anthropic first-party list prices).
    # Configurable via GRANDEE_CLAUDE_PRICING_JSON; unknown models fail closed.
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00},
}

CLASSIFY_PROMPT = """You are reviewing a small crop from an architectural floor plan.
Decide whether the symbol inside the crop is a DOOR, a WINDOW, or NEITHER.
Return only JSON with keys: category ("door"|"window"|"neither"),
subtype (short string), confidence (0..1), ambiguous (true|false),
bbox (optional [x0,y0,x1,y1] normalised 0..1 relative to the crop, origin top-left),
notes (short string). Do not invent entities; if unsure use "neither" or low confidence."""

VISUAL_PROMPT = """You are reviewing a crop from an architectural floor plan.
Identify every DOOR and WINDOW symbol visible in this crop. Return only JSON:
{"objects":[{"category":"door"|"window","subtype":"short string",
"bbox":[x0,y0,x1,y1],"confidence":0..1,"ambiguous":true|false,"label":"optional text"}]}
bbox coordinates are normalised 0..1 relative to this image, origin top-left.
Include one box per opening/assembly (do not split a door leaf and its swing arc,
and do not split a multi-panel window assembly into glazing panels).
Do not include schedules, legends or elevation drawings as floor-plan entities."""


@dataclass
class ClaudeConfig:
    api_key: str = ""
    base_url: str = "https://api.anthropic.com/v1/messages"
    fast_model: str = "claude-haiku-5-5"
    reasoning_model: str = "claude-opus-5-5"
    max_workers: int = 2
    max_calls: int = 12
    max_cost_usd: float = 0.25
    max_tokens: int = 600
    timeout_s: float = 45.0
    cache_dir: str = ""
    escalate_confidence: float = 0.55
    pricing: dict = field(default_factory=lambda: dict(DEFAULT_PRICING))
    # Server-enforced project consent. Detector F sets this only after checking
    # Project.ai_enabled; direct low-level clients default to allowed for tests.
    consent_granted: bool = True


SAFE_CLIENT_OPTIONS = frozenset(
    {
        "experiment",
        "min_confidence",
        "max_source_candidates",
        "max_visual_tiles",
        "crop_dpi",
        "visual_dpi",
        "visual_overlap",
        "local_source_detectors",
        "local_options",
        "source_candidates",
        "escalate_confidence",
    }
)


def claude_config(options: dict | None = None) -> ClaudeConfig:
    """Build the Claude client config from server-owned settings only.

    Client request options may tune safe, non-security behaviour (experiment,
    thresholds, tile count). Endpoint, API key, models, pricing, cache path,
    call/cost budget, workers, token cap and timeout come from Django settings
    or the environment. Unknown pricing stays unknown: ``_price`` fails closed.
    """
    from django.conf import settings

    opts = options or {}
    pricing = dict(DEFAULT_PRICING)
    raw_pricing = getattr(settings, "GRANDEE_CLAUDE_PRICING_JSON", "") or os.environ.get(
        "GRANDEE_CLAUDE_PRICING_JSON", ""
    )
    if raw_pricing:
        try:
            configured = json.loads(raw_pricing)
            if isinstance(configured, dict):
                pricing.update(configured)
        except json.JSONDecodeError:
            pass
    cache_dir = getattr(settings, "GRANDEE_CLAUDE_CACHE_DIR", "")
    if not cache_dir:
        cache_dir = str(Path(settings.BASE_DIR).resolve().parent / "private" / "benchmarks" / "claude_cache")
    try:
        escalate = float(opts.get("escalate_confidence", getattr(settings, "GRANDEE_CLAUDE_ESCALATE_CONFIDENCE", 0.55)))
    except (TypeError, ValueError):
        escalate = 0.55
    escalate = min(0.99, max(0.0, escalate))
    return ClaudeConfig(
        api_key=str(
            getattr(settings, "GRANDEE_ANTHROPIC_API_KEY", "")
            or os.environ.get("GRANDEE_ANTHROPIC_API_KEY")
            or os.environ.get("ANTHROPIC_API_KEY")
            or ""
        ),
        base_url=str(
            getattr(settings, "GRANDEE_CLAUDE_BASE_URL", "")
            or "https://api.anthropic.com/v1/messages"
        ),
        fast_model=str(getattr(settings, "GRANDEE_CLAUDE_FAST_MODEL", "claude-haiku-5-5")),
        reasoning_model=str(getattr(settings, "GRANDEE_CLAUDE_REASONING_MODEL", "claude-opus-5-5")),
        max_workers=max(1, int(getattr(settings, "GRANDEE_CLAUDE_MAX_WORKERS", 2))),
        max_calls=max(0, int(getattr(settings, "GRANDEE_CLAUDE_MAX_CALLS", 12))),
        max_cost_usd=max(0.0, float(getattr(settings, "GRANDEE_CLAUDE_MAX_COST_USD", 0.25))),
        max_tokens=max(1, int(getattr(settings, "GRANDEE_CLAUDE_MAX_TOKENS", 600))),
        timeout_s=max(0.1, float(getattr(settings, "GRANDEE_CLAUDE_TIMEOUT_S", 45.0))),
        cache_dir=str(cache_dir),
        escalate_confidence=escalate,
        pricing=pricing,
        consent_granted=False,
    )


def project_consent(region, options: dict | None = None) -> tuple[bool, str]:
    """Every invocation must belong to a project that explicitly enabled AI."""
    metadata = dict(getattr(region, "metadata", None) or {})
    project_id = metadata.get("project_id")
    try:
        from core.models import Project

        if not project_id:
            drawing_id = str(getattr(region, "drawing_id", "") or "")
            if drawing_id:
                project_id = (
                    Project.objects.filter(drawings__id=drawing_id)
                    .values_list("id", flat=True)
                    .first()
                )
        if not project_id:
            return False, "No project is associated with this detection context."
        enabled = (
            Project.objects.filter(id=project_id)
            .values_list("ai_enabled", flat=True)
            .first()
        )
        if not enabled:
            return False, "AI detection needs explicit project consent (Project.ai_enabled is off)."
        return True, ""
    except Exception as exc:  # fail closed if consent cannot be verified
        return False, f"Project consent could not be verified ({type(exc).__name__})."

def _default_transport(url: str, headers: dict, payload: dict, timeout: float):
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return response.status, json.loads(body)
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
        except Exception:
            body = {"error": str(exc)}
        return exc.code, body
    except Exception as exc:
        return 0, {"error": f"{type(exc).__name__}: {exc}"}


def extract_json(text: str):
    """Extract the first JSON object/array from a model response."""
    if not text:
        return None
    cleaned = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.S)
    if fenced:
        cleaned = fenced.group(1).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = cleaned.find(opener)
        if start < 0:
            continue
        depth = 0
        for index in range(start, len(cleaned)):
            if cleaned[index] == opener:
                depth += 1
            elif cleaned[index] == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(cleaned[start : index + 1])
                    except json.JSONDecodeError:
                        break
    return None


class ClaudeClient:
    """Cached, bounded-concurrency, budget-limited Messages API client."""

    def __init__(self, config: ClaudeConfig, transport=None):
        self.config = config
        self.transport = transport or _default_transport
        self.lock = threading.Lock()
        self.calls = 0
        self.cache_hits = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cost_usd = 0.0
        self.errors = 0
        self.escalated = 0
        self.stopped_reason = ""
        self.models_used: dict[str, int] = {}
        if config.cache_dir:
            Path(config.cache_dir).mkdir(parents=True, exist_ok=True)

    def _price(self, model: str) -> dict | None:
        price = self.config.pricing.get(model)
        if not isinstance(price, dict):
            return None
        try:
            input_price = float(price.get("input"))
            output_price = float(price.get("output"))
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(input_price) and math.isfinite(output_price)):
            return None
        if input_price < 0 or output_price < 0:
            return None
        return {"input": input_price, "output": output_price}

    def _cache_path(self, key: str) -> Path | None:
        if not self.config.cache_dir:
            return None
        return Path(self.config.cache_dir) / f"{key}.json"

    @staticmethod
    def _image_tokens(image_bytes: bytes) -> float:
        pixels = 0
        if len(image_bytes) >= 24 and image_bytes[:8] == b"\x89PNG\r\n\x1a\n":
            try:
                width = int.from_bytes(image_bytes[16:20], "big")
                height = int.from_bytes(image_bytes[20:24], "big")
                pixels = max(0, width * height)
            except Exception:
                pixels = 0
        return 85.0 + (pixels / 750.0 if pixels else len(image_bytes) / 1800.0)

    def _estimate_cost(
        self,
        model: str,
        prompt: str,
        images: bytes | list[bytes],
        max_tokens: int | None = None,
    ) -> float | None:
        price = self._price(model)
        if price is None:
            return None
        # Preflight estimate only: text ~4 chars/token; image tokens scale with
        # pixel area (~1 token per 750 px) parsed from the PNG header when
        # available. Actual usage from the API is billed.
        image_list = images if isinstance(images, list) else [images]
        prompt_tokens = len(prompt) / 4.0
        image_tokens = sum(self._image_tokens(blob) for blob in image_list if blob)
        input_est = prompt_tokens + image_tokens
        output_tokens = int(max_tokens or self.config.max_tokens)
        return (input_est * price["input"] + output_tokens * price["output"]) / 1_000_000.0

    def estimate_cost(
        self,
        model: str,
        prompt: str,
        images: bytes | list[bytes] | None = None,
        max_tokens: int | None = None,
    ) -> float | None:
        """Public preflight estimate for a planned call (None when pricing unknown)."""
        blobs = images or []
        if isinstance(blobs, (bytes, bytearray)):
            blobs = [bytes(blobs)]
        return self._estimate_cost(model, prompt, list(blobs), max_tokens)

    def call(
        self,
        model: str,
        prompt: str,
        image_png: bytes | None = None,
        max_tokens: int | None = None,
        *,
        images: list[bytes] | None = None,
        cache_context: dict | None = None,
        response_format: dict | None = None,
    ):
        if not self.config.consent_granted:
            return {"ok": False, "error": "project_consent_required", "model": model}
        price = self._price(model)
        if price is None:
            with self.lock:
                self.stopped_reason = self.stopped_reason or "unknown_pricing"
            return {"ok": False, "error": "unknown_pricing", "model": model}
        max_tokens = max_tokens or self.config.max_tokens
        image_list = list(images) if images is not None else ([image_png] if image_png else [])
        digest = hashlib.sha256()
        digest.update(model.encode())
        digest.update(prompt.encode())
        for blob in image_list:
            digest.update(blob)
        digest.update(str(max_tokens).encode())
        if cache_context:
            digest.update(json.dumps(cache_context, sort_keys=True, default=str).encode())
        if response_format:
            digest.update(json.dumps(response_format, sort_keys=True, default=str).encode())
        key = digest.hexdigest()
        cache_path = self._cache_path(key)
        if cache_path and cache_path.exists():
            try:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                with self.lock:
                    self.cache_hits += 1
                return {
                    "ok": True,
                    "text": cached.get("text", ""),
                    "usage": cached.get("usage", {}),
                    "model": model,
                    "cached": True,
                }
            except (OSError, json.JSONDecodeError):
                pass
        estimate = self._estimate_cost(model, prompt, image_list, max_tokens)
        if estimate is None:
            with self.lock:
                self.stopped_reason = self.stopped_reason or "unknown_pricing"
            return {"ok": False, "error": "unknown_pricing", "model": model}
        with self.lock:
            if self.calls >= self.config.max_calls:
                self.stopped_reason = self.stopped_reason or "max_calls"
                return {"ok": False, "error": "max_calls", "model": model}
            if self.cost_usd + estimate > self.config.max_cost_usd:
                self.stopped_reason = self.stopped_reason or "max_cost_usd"
                return {"ok": False, "error": "max_cost_usd", "model": model}
            self.calls += 1
        content: list[dict] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": base64.b64encode(blob).decode("ascii"),
                },
            }
            for blob in image_list
        ]
        content.append({"type": "text", "text": prompt})
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": content}],
        }
        if response_format:
            payload["output_config"] = {
                "format": {"type": "json_schema", "schema": response_format}
            }
        headers = {
            "content-type": "application/json",
            "x-api-key": self.config.api_key,
            "anthropic-version": "2023-06-01",
        }
        started = time.perf_counter()
        try:
            status, body = self.transport(
                self.config.base_url, headers, payload, self.config.timeout_s
            )
        except (TimeoutError, OSError) as exc:
            duration = time.perf_counter() - started
            with self.lock:
                self.errors += 1
                self.stopped_reason = self.stopped_reason or "timeout"
            return {
                "ok": False,
                "error": f"timeout: {type(exc).__name__}",
                "status": 0,
                "model": model,
                "duration_s": round(duration, 3),
            }
        except Exception as exc:
            duration = time.perf_counter() - started
            with self.lock:
                self.errors += 1
                self.stopped_reason = self.stopped_reason or "request_error"
            return {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "status": 0,
                "model": model,
                "duration_s": round(duration, 3),
            }
        duration = time.perf_counter() - started
        if status != 200 or not isinstance(body, dict) or "content" not in body:
            with self.lock:
                self.errors += 1
                self.stopped_reason = self.stopped_reason or "request_error"
            return {
                "ok": False,
                "error": (body or {}).get("error", f"HTTP {status}") if isinstance(body, dict) else f"HTTP {status}",
                "status": status,
                "model": model,
                "duration_s": round(duration, 3),
            }
        text = "".join(
            block.get("text", "")
            for block in body.get("content", [])
            if isinstance(block, dict) and block.get("type") == "text"
        )
        usage = body.get("usage", {}) or {}
        input_tokens = int(usage.get("input_tokens", 0) or 0)
        output_tokens = int(usage.get("output_tokens", 0) or 0)
        price = self._price(model) or {"input": 0.0, "output": 0.0}
        cost = (input_tokens * price["input"] + output_tokens * price["output"]) / 1_000_000.0
        with self.lock:
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            self.cost_usd += cost
            self.models_used[model] = self.models_used.get(model, 0) + 1
        result = {
            "ok": True,
            "text": text,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cost_usd": round(cost, 6),
            },
            "model": model,
            "cached": False,
            "duration_s": round(duration, 3),
        }
        if cache_path:
            try:
                cache_path.write_text(
                    json.dumps({"text": text, "usage": result["usage"]}), encoding="utf-8"
                )
            except OSError:
                pass
        return result

    def call_many(self, requests: list[dict]) -> list[dict]:
        if not requests:
            return []
        workers = max(1, min(self.config.max_workers, len(requests)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(
                    self.call,
                    request["model"],
                    request["prompt"],
                    request.get("image_png"),
                    request.get("max_tokens"),
                    images=request.get("images"),
                    cache_context=request.get("cache_context"),
                    response_format=request.get("response_format"),
                )
                for request in requests
            ]
            return [future.result() for future in futures]

    def stats(self) -> dict:
        return {
            "ai_calls": self.calls,
            "cache_hits": self.cache_hits,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "ai_cost_usd": round(self.cost_usd, 6),
            "errors": self.errors,
            "escalated": self.escalated,
            "stopped_reason": self.stopped_reason,
            "models_used": dict(self.models_used),
        }


def validate_visual_geometry(region, page_bbox: list[float], category: str) -> dict:
    """Validate model-proposed geometry against local drawing evidence."""
    frame = region.frame
    box_pt = [
        frame.x + page_bbox[0] * frame.width,
        frame.y + page_bbox[1] * frame.height,
        frame.x + page_bbox[2] * frame.width,
        frame.y + page_bbox[3] * frame.height,
    ]
    margin = max(2.0, 0.08 * max(box_pt[2] - box_pt[0], box_pt[3] - box_pt[1]))
    vector = region.region_vector()
    primitives = []
    arc_present = False
    parallel_count = 0
    line_angles = []
    for line in vector.lines:
        lbox = [
            min(line.x0, line.x1),
            min(line.y0, line.y1),
            max(line.x0, line.x1),
            max(line.y0, line.y1),
        ]
        if not (
            lbox[2] < box_pt[0] - margin
            or lbox[0] > box_pt[2] + margin
            or lbox[3] < box_pt[1] - margin
            or lbox[1] > box_pt[3] + margin
        ):
            primitives.append(
                {"type": "line", "id": line.id, "role": "visual_validation", "length_pt": round(line.length, 2)}
            )
            line_angles.append(line.angle)
    for curve in vector.curves:
        cbox = curve.bbox
        if not (
            cbox[2] < box_pt[0] - margin
            or cbox[0] > box_pt[2] + margin
            or cbox[3] < box_pt[1] - margin
            or cbox[1] > box_pt[3] + margin
        ):
            arc_present = True
            primitives.append(
                {"type": "curve", "id": curve.id, "role": "visual_validation", "point_count": len(curve.points)}
            )
    if len(line_angles) >= 2:
        for angle in line_angles:
            diff = min(abs(angle - line_angles[0]) % 180.0, 180.0 - abs(angle - line_angles[0]) % 180.0)
            if diff <= 5.0:
                parallel_count += 1
    # Raster ink/edge validation when no vector primitives exist.
    ink_fraction = 0.0
    edge_density = 0.0
    try:
        crop_grey = region.raster(150).grey
        height, width = crop_grey.shape[:2]
        col0 = max(0, int(page_bbox[0] * width))
        col1 = min(width, int(page_bbox[2] * width))
        row0 = max(0, int((1.0 - page_bbox[3]) * height))
        row1 = min(height, int((1.0 - page_bbox[1]) * height))
        if col1 > col0 and row1 > row0:
            patch = crop_grey[row0:row1, col0:col1]
            import cv2

            ink_fraction = float((patch < 150).mean())
            edges = cv2.Canny(patch, 50, 150)
            edge_density = float((edges > 0).mean())
    except Exception:
        pass
    support = 0
    if primitives:
        support += 1
    if arc_present:
        support += 1
    if parallel_count >= 2:
        support += 1
    if ink_fraction >= 0.01:
        support += 1
    if edge_density >= 0.02:
        support += 1
    accepted = support >= 2 and (ink_fraction >= 0.005 or bool(primitives))
    factor = 0.55 + 0.45 * min(1.0, support / 4.0)
    if category == "door" and arc_present:
        factor = min(1.0, factor + 0.10)
    elif category == "window" and parallel_count >= 2:
        factor = min(1.0, factor + 0.10)
    return {
        "accepted": accepted,
        "factor": round(factor, 4),
        "support_signals": support,
        "vector_primitives": len(primitives),
        "arc_present": arc_present,
        "parallel_lines": parallel_count,
        "ink_fraction": round(ink_fraction, 4),
        "edge_density": round(edge_density, 4),
        "primitives": primitives[:8],
    }

class ClaudeAssistedDetector(BaseDetector):
    key = "F"
    name = "Claude-assisted detection"
    version = "1.0"
    categories = ("door", "window")
    requires = ("ai",)

    def available(self) -> tuple[bool, str]:
        from django.conf import settings

        if not getattr(settings, "GRANDEE_ALLOW_CLAUDE_DETECTION", False):
            return False, "Claude detection is disabled (set GRANDEE_ALLOW_CLAUDE_DETECTION=1)."
        config = claude_config()
        if not config.api_key:
            return False, "No Anthropic API key is configured (GRANDEE_ANTHROPIC_API_KEY / ANTHROPIC_API_KEY)."
        return True, ""

    def detect(self, region, options: dict | None = None) -> DetectorOutput:
        opts = options or {}
        experiment = str(opts.get("experiment", "both"))
        available, reason = self.available()
        if not available:
            return DetectorOutput(
                detector_key=self.key,
                algorithm_version=self.version,
                candidates=[],
                diagnostics={"experiment": experiment, "unavailable_reason": reason},
                metadata={
                    "available": False,
                    "unavailable_reason": reason,
                    "ai_calls": 0,
                    "cache_hits": 0,
                    "ai_cost_usd": 0.0,
                    "escalated": 0,
                    "stopped_reason": "unavailable",
                },
            )
        consented, consent_reason = project_consent(region, opts)
        if not consented:
            return DetectorOutput(
                detector_key=self.key,
                algorithm_version=self.version,
                candidates=[],
                diagnostics={"experiment": experiment, "unavailable_reason": consent_reason},
                metadata={
                    "available": False,
                    "unavailable_reason": consent_reason,
                    "ai_calls": 0,
                    "cache_hits": 0,
                    "ai_cost_usd": 0.0,
                    "escalated": 0,
                    "stopped_reason": "project_consent_required",
                },
            )
        config = claude_config(opts)
        config.consent_granted = True
        client = opts.get("client") or ClaudeClient(config, opts.get("transport"))
        min_confidence = float(opts.get("min_confidence", 0.5))
        max_source = int(opts.get("max_source_candidates", 8))
        max_tiles = int(opts.get("max_visual_tiles", 4))
        diagnostics = {
            "experiment": experiment,
            "classification_requests": 0,
            "classification_accepted": 0,
            "classification_rejected": 0,
            "visual_tiles": 0,
            "visual_proposed": 0,
            "visual_accepted": 0,
            "visual_rejected_validation": 0,
            "visual_rejected_excluded": 0,
            "escalated": 0,
        }
        candidates: list[Candidate] = []
        if experiment in ("candidate_classification", "both"):
            source_candidates = opts.get("source_candidates")
            if source_candidates is None:
                source_candidates = self._local_source_candidates(region, opts)
            source_candidates = list(source_candidates or [])[:max_source]
            diagnostics["classification_requests"] = len(source_candidates)
            classified, class_diag = self._classify_candidates(
                region, client, source_candidates, min_confidence, opts
            )
            candidates.extend(classified)
            diagnostics.update(class_diag)
        if experiment in ("independent_visual_detection", "both"):
            visual, visual_diag = self._visual_detection(
                region, client, min_confidence, max_tiles, opts
            )
            candidates.extend(visual)
            diagnostics.update(visual_diag)
        candidates = self._dedupe(candidates)
        metadata = {"available": True, **client.stats(), **diagnostics}
        return DetectorOutput(
            detector_key=self.key,
            algorithm_version=self.version,
            candidates=candidates,
            diagnostics=diagnostics,
            metadata=metadata,
        )

    def _local_source_candidates(self, region, opts: dict) -> list[dict]:
        """Run local detectors to obtain crops for the classification experiment."""
        from .registry import get_detector

        keys = opts.get("local_source_detectors")
        if keys is None:
            keys = ["A", "B", "C"] if region.page_format == "vector" else ["D"]
        results = []
        for key in keys:
            detector = get_detector(key)
            if detector is None:
                continue
            try:
                output = detector.run(region, opts.get("local_options"))
            except Exception:
                continue
            for candidate in output.candidates:
                results.append(candidate.to_dict())
        results.sort(key=lambda item: -float(item.get("raw_score", 0.0)))
        return results

    def _classify_candidates(self, region, client, source_candidates, min_confidence, opts):
        diagnostics = {"classification_accepted": 0, "classification_rejected": 0, "escalated": 0}
        requests = []
        meta = []
        for candidate in source_candidates:
            bbox = candidate.get("bbox")
            if not bbox or len(bbox) != 4:
                continue
            try:
                image_png, transform = region.crop_png(
                    bbox, dpi=int(opts.get("crop_dpi", 150)), padding=0.25, max_side=900
                )
            except Exception:
                continue
            requests.append(
                {
                    "model": client.config.fast_model,
                    "prompt": CLASSIFY_PROMPT,
                    "image_png": image_png,
                }
            )
            meta.append((candidate, transform, image_png))
        responses = client.call_many(requests)
        candidates: list[Candidate] = []
        for (source, transform, image_png), response in zip(meta, responses):
            if not response.get("ok"):
                diagnostics["classification_rejected"] += 1
                continue
            parsed = extract_json(response.get("text", ""))
            model_used = response.get("model", client.config.fast_model)
            # Escalate difficult cases to the reasoning model when beneficial.
            if (
                parsed is None
                or str(parsed.get("category", "")).lower() not in ("door", "window", "neither")
                or float(parsed.get("confidence", 0.0) or 0.0) < client.config.escalate_confidence
                or parsed.get("ambiguous")
            ) and model_used != client.config.reasoning_model:
                escalated_response = client.call(
                    client.config.reasoning_model, CLASSIFY_PROMPT, image_png
                )
                if escalated_response.get("ok"):
                    escalated_parsed = extract_json(escalated_response.get("text", ""))
                    if escalated_parsed is not None:
                        parsed = escalated_parsed
                        model_used = escalated_response.get("model", client.config.reasoning_model)
                        response = escalated_response
                        with client.lock:
                            client.escalated += 1
                        diagnostics["escalated"] += 1
            if not isinstance(parsed, dict):
                diagnostics["classification_rejected"] += 1
                continue
            category = str(parsed.get("category", "")).strip().lower()
            if category not in ("door", "window"):
                diagnostics["classification_rejected"] += 1
                continue
            try:
                confidence = float(parsed.get("confidence", 0.0) or 0.0)
            except (TypeError, ValueError):
                confidence = 0.0
            if not 0.0 <= confidence <= 1.0 or confidence < min_confidence:
                diagnostics["classification_rejected"] += 1
                continue
            # Validate an optional refined bbox; reject if it does not overlap
            # the local proposal or falls outside the crop.
            source_bbox = [float(v) for v in source["bbox"]]
            final_bbox = source_bbox
            refined = parsed.get("bbox")
            refined_note = None
            if isinstance(refined, list) and len(refined) == 4:
                try:
                    values = [float(v) for v in refined]
                    if all(0.0 <= value <= 1.0 for value in values) and values[2] > values[0] and values[3] > values[1]:
                        box = transform["crop_bbox_norm"]
                        mapped = [
                            box[0] + values[0] * (box[2] - box[0]),
                            box[3] - values[3] * (box[3] - box[1]),
                            box[0] + values[2] * (box[2] - box[0]),
                            box[3] - values[1] * (box[3] - box[1]),
                        ]
                        if bbox_iou(mapped, source_bbox) >= 0.25:
                            final_bbox = [round(v, 6) for v in mapped]
                            refined_note = "accepted"
                        else:
                            refined_note = "rejected_low_overlap"
                    else:
                        refined_note = "rejected_invalid"
                except (TypeError, ValueError):
                    refined_note = "rejected_invalid"
            score = min(1.0, max(0.0, confidence))
            evidence = {
                "experiment": "candidate_classification",
                "model": model_used,
                "model_confidence": round(confidence, 4),
                "model_subtype": str(parsed.get("subtype") or ""),
                "ambiguous": bool(parsed.get("ambiguous", False)),
                "notes": str(parsed.get("notes") or "")[:300],
                "source_candidate_id": source.get("candidate_id"),
                "source_method": source.get("detection_method"),
                "source_bbox": source_bbox,
                "crop_transform": transform,
                "refined_bbox": refined_note,
                "usage": response.get("usage", {}),
                "validation": {"geometry_kept_from_local": refined_note in (None, "rejected_low_overlap", "rejected_invalid")},
            }
            candidates.append(
                make_candidate(
                    detector_key=self.key,
                    algorithm_version=self.version,
                    region=region,
                    category=category,
                    subtype=str(parsed.get("subtype") or "claude_classified")[:40],
                    bbox=final_bbox,
                    orientation_deg=source.get("orientation_deg"),
                    opening_segment=source.get("opening_segment"),
                    supporting_primitives=source.get("supporting_primitives", []),
                    associated_text=source.get("associated_text", []),
                    raw_score=score,
                    supporting_evidence=evidence,
                    index=len(candidates),
                    method="claude_candidate_classification",
                )
            )
            diagnostics["classification_accepted"] += 1
        return candidates, diagnostics

    def _visual_detection(self, region, client, min_confidence, max_tiles, opts):
        diagnostics = {
            "visual_tiles": 0,
            "visual_proposed": 0,
            "visual_accepted": 0,
            "visual_rejected_validation": 0,
            "visual_rejected_excluded": 0,
        }
        tiles = self._visual_tiles(region.bbox_norm, max_tiles, overlap=float(opts.get("visual_overlap", 0.25)))
        requests = []
        tile_meta = []
        for index, tile_bbox in enumerate(tiles):
            try:
                image_png, transform = region.crop_png(
                    tile_bbox, dpi=int(opts.get("visual_dpi", 150)), padding=0.0, max_side=1200
                )
            except Exception:
                continue
            requests.append(
                {
                    "model": client.config.fast_model,
                    "prompt": VISUAL_PROMPT,
                    "image_png": image_png,
                }
            )
            tile_meta.append((index, tile_bbox, transform, image_png))
        diagnostics["visual_tiles"] = len(requests)
        responses = client.call_many(requests)
        candidates: list[Candidate] = []
        for (index, tile_bbox, transform, image_png), response in zip(tile_meta, responses):
            if not response.get("ok"):
                continue
            parsed = extract_json(response.get("text", ""))
            model_used = response.get("model", client.config.fast_model)
            objects = []
            if isinstance(parsed, dict) and isinstance(parsed.get("objects"), list):
                objects = parsed["objects"]
            elif isinstance(parsed, list):
                objects = parsed
            if not objects:
                continue
            # Escalate if the response could not be parsed at all.
            if parsed is None and model_used != client.config.reasoning_model:
                escalated = client.call(client.config.reasoning_model, VISUAL_PROMPT, image_png)
                if escalated.get("ok"):
                    escalated_parsed = extract_json(escalated.get("text", ""))
                    if isinstance(escalated_parsed, dict) and isinstance(
                        escalated_parsed.get("objects"), list
                    ):
                        objects = escalated_parsed["objects"]
                        model_used = escalated.get("model", client.config.reasoning_model)
                        response = escalated
                        with client.lock:
                            client.escalated += 1
                        diagnostics["escalated"] = diagnostics.get("escalated", 0) + 1
            diagnostics["visual_proposed"] += len(objects)
            box = tile_bbox
            for obj in objects:
                if not isinstance(obj, dict):
                    continue
                category = str(obj.get("category", "")).strip().lower()
                if category not in ("door", "window"):
                    diagnostics["visual_rejected_validation"] += 1
                    continue
                try:
                    confidence = float(obj.get("confidence", 0.0) or 0.0)
                except (TypeError, ValueError):
                    confidence = 0.0
                if confidence < min_confidence or not 0.0 <= confidence <= 1.0:
                    diagnostics["visual_rejected_validation"] += 1
                    continue
                bbox_crop = obj.get("bbox")
                if not isinstance(bbox_crop, list) or len(bbox_crop) != 4:
                    diagnostics["visual_rejected_validation"] += 1
                    continue
                try:
                    x0, y0, x1, y1 = [float(v) for v in bbox_crop]
                except (TypeError, ValueError):
                    diagnostics["visual_rejected_validation"] += 1
                    continue
                if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
                    diagnostics["visual_rejected_validation"] += 1
                    continue
                # Crop coordinates are top-left origin; page normalised y is
                # bottom-up. Map through the tile transform.
                page_bbox = [
                    round(box[0] + x0 * (box[2] - box[0]), 6),
                    round(box[3] - y1 * (box[3] - box[1]), 6),
                    round(box[0] + x1 * (box[2] - box[0]), 6),
                    round(box[3] - y0 * (box[3] - box[1]), 6),
                ]
                area = (page_bbox[2] - page_bbox[0]) * (page_bbox[3] - page_bbox[1])
                if area < 0.00001 or area > 0.35 * (box[2] - box[0]) * (box[3] - box[1]) * 2:
                    diagnostics["visual_rejected_validation"] += 1
                    continue
                if any(
                    bbox_iou(page_bbox, excluded["bbox"]) > 0.5
                    for excluded in region.excluded_regions
                    if excluded.get("bbox")
                ):
                    diagnostics["visual_rejected_excluded"] += 1
                    continue
                validation = self._validate_visual(region, page_bbox, category)
                if not validation["accepted"]:
                    diagnostics["visual_rejected_validation"] += 1
                    continue
                score = confidence * validation["factor"]
                evidence = {
                    "experiment": "independent_visual_detection",
                    "model": model_used,
                    "model_confidence": round(confidence, 4),
                    "model_subtype": str(obj.get("subtype") or ""),
                    "model_label": str(obj.get("label") or "")[:80],
                    "ambiguous": bool(obj.get("ambiguous", False)),
                    "tile_index": index,
                    "tile_bbox_norm": tile_bbox,
                    "crop_transform": transform,
                    "crop_bbox_norm": obj.get("bbox"),
                    "coordinate_mapping": "x=box.x0+u*(x1-x0); y=box.y1-v*(y1-y0)",
                    "validation": validation,
                    "usage": response.get("usage", {}),
                }
                candidates.append(
                    make_candidate(
                        detector_key=self.key,
                        algorithm_version=self.version,
                        region=region,
                        category=category,
                        subtype=str(obj.get("subtype") or "claude_visual")[:40],
                        bbox=page_bbox,
                        supporting_primitives=validation.get("primitives", []),
                        associated_text=[
                            {"text": str(obj.get("label")), "source": "claude_model"}
                        ]
                        if obj.get("label")
                        else [],
                        raw_score=score,
                        supporting_evidence=evidence,
                        index=len(candidates),
                        method="claude_visual_detection",
                    )
                )
                diagnostics["visual_accepted"] += 1
        return candidates, diagnostics

    def _visual_tiles(self, bbox: list[float], max_tiles: int, overlap: float) -> list[list[float]]:
        max_tiles = max(1, min(max_tiles, 9))
        cols = 1 if max_tiles == 1 else 2 if max_tiles <= 4 else 3
        rows = 1 if max_tiles == 1 else 2 if max_tiles <= 4 else 3
        width = bbox[2] - bbox[0]
        height = bbox[3] - bbox[1]
        cell_w = width / cols
        cell_h = height / rows
        pad_x = cell_w * overlap
        pad_y = cell_h * overlap
        tiles = []
        for row in range(rows):
            for col in range(cols):
                if len(tiles) >= max_tiles:
                    break
                x0 = bbox[0] + col * cell_w - pad_x
                x1 = bbox[0] + (col + 1) * cell_w + pad_x
                y0 = bbox[1] + row * cell_h - pad_y
                y1 = bbox[1] + (row + 1) * cell_h + pad_y
                tiles.append(
                    [
                        round(max(bbox[0], x0), 6),
                        round(max(bbox[1], y0), 6),
                        round(min(bbox[2], x1), 6),
                        round(min(bbox[3], y1), 6),
                    ]
                )
        return tiles

    def _validate_visual(self, region, page_bbox: list[float], category: str) -> dict:
        return validate_visual_geometry(region, page_bbox, category)

    def _dedupe(self, candidates: list[Candidate]) -> list[Candidate]:
        ordered = sorted(candidates, key=lambda item: -item.raw_score)
        kept = []
        for candidate in ordered:
            if any(
                existing.entity_category == candidate.entity_category
                and bbox_iou(existing.bbox, candidate.bbox) >= 0.5
                for existing in kept
            ):
                continue
            kept.append(candidate)
        return kept
