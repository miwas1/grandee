"""F-15 performance/parity trial: old pdfminer path vs opt-in pypdfium2 path."""
from __future__ import annotations

import json
import resource
import time
import tracemalloc
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from benchmarks.detectors.context import RegionContext, frame_for
from benchmarks.detectors.registry import get_detector
from benchmarks.detectors.vector_geometry import (
    clear_page_vector_cache,
    compare_vector_extractions,
    extract_page_vector,
    extract_page_vector_pdfium,
)


def _rss_mb() -> float:
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)


def _run_detectors(data, pdf_bytes: bytes, page_number: int):
    width, height = data.frame.width, data.frame.height
    context = RegionContext(
        document_filename="trial.pdf",
        document_sha256="trial",
        drawing_id="trial",
        page_number=page_number,
        width_pt=width,
        height_pt=height,
        frame=data.frame,
        region_id="trial#p1#r1",
        bbox_norm=[0.0, 0.0, 1.0, 1.0],
        page_format="vector",
        drawing_types=["floor_plan"],
        pdf_path=None,
        pdf_bytes_data=pdf_bytes,
    )
    context._page_vector = data
    started = time.perf_counter()
    candidates = {}
    for key in ("A", "B", "C"):
        detector = get_detector(key)
        if detector is None:
            continue
        output = detector.run(context, {})
        candidates[key] = [
            {
                "category": candidate.entity_category,
                "bbox": [round(float(v), 4) for v in candidate.bbox],
                "score": round(float(candidate.raw_score), 4),
            }
            for candidate in output.candidates
        ]
    elapsed = time.perf_counter() - started
    return elapsed, candidates


class Command(BaseCommand):
    help = "Measure cold/warm extraction, end-to-end detector time, peak memory and parity."

    def add_arguments(self, parser):
        repo = Path(settings.BASE_DIR).resolve().parent
        parser.add_argument("--pdf", default=str(repo / "samples" / "Grandee-demo.pdf"))
        parser.add_argument("--page", type=int, default=1)
        parser.add_argument("--output", default="")
        parser.add_argument("--label", default="sample")

    def handle(self, *args, **options):
        pdf_path = Path(options["pdf"])
        if not pdf_path.exists():
            raise CommandError(f"PDF not found: {pdf_path}")
        pdf_bytes = pdf_path.read_bytes()
        page = int(options["page"])
        clear_page_vector_cache()

        # Old path: cold (no cache) and warm (bounded page cache hit).
        rss_before = _rss_mb()
        tracemalloc.start()
        started = time.perf_counter()
        old_data = extract_page_vector(pdf_bytes, page, use_cache=False)
        old_cold_extraction = time.perf_counter() - started
        _current, old_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        rss_after = _rss_mb()
        clear_page_vector_cache()
        started = time.perf_counter()
        extract_page_vector(pdf_bytes, page)
        old_miss = time.perf_counter() - started
        started = time.perf_counter()
        extract_page_vector(pdf_bytes, page)
        old_warm = time.perf_counter() - started

        # Opt-in pypdfium2 path: cold extraction and cache-warm hit.
        tracemalloc.start()
        started = time.perf_counter()
        new_data = extract_page_vector_pdfium(pdf_bytes, page)
        new_cold_extraction = time.perf_counter() - started
        _current, new_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        previous_flag = getattr(settings, "GRANDEE_PDFIUM_VECTOR_EXTRACTOR", False)
        clear_page_vector_cache()
        try:
            setattr(settings, "GRANDEE_PDFIUM_VECTOR_EXTRACTOR", True)
            started = time.perf_counter()
            extract_page_vector(pdf_bytes, page)
            new_miss = time.perf_counter() - started
            started = time.perf_counter()
            extract_page_vector(pdf_bytes, page)
            new_warm = time.perf_counter() - started
        finally:
            setattr(settings, "GRANDEE_PDFIUM_VECTOR_EXTRACTOR", previous_flag)
            clear_page_vector_cache()

        old_e2e, old_candidates = _run_detectors(old_data, pdf_bytes, page)
        new_e2e, new_candidates = _run_detectors(new_data, pdf_bytes, page)
        parity = compare_vector_extractions(old_data, new_data)
        recall = {}
        for key in sorted(set(old_candidates) | set(new_candidates)):
            old_rows = old_candidates.get(key, [])
            new_rows = new_candidates.get(key, [])
            recall[key] = {
                "old_count": len(old_rows),
                "new_count": len(new_rows),
                "same_count": len(old_rows) == len(new_rows),
                "old": old_rows,
                "new": new_rows,
            }
        report = {
            "label": options["label"],
            "page": page,
            "pdf_bytes": len(pdf_bytes),
            "old_path": {
                "cold_extraction_s": round(old_cold_extraction, 4),
                "cache_miss_s": round(old_miss, 4),
                "warm_extraction_s": round(old_warm, 4),
                "end_to_end_s": round(old_e2e, 4),
                "peak_tracemalloc_mb": round(old_peak / (1024 * 1024), 3),
                "rss_delta_mb": round(rss_after - rss_before, 2),
            },
            "pdfium_path": {
                "cold_extraction_s": round(new_cold_extraction, 4),
                "cache_miss_s": round(new_miss, 4),
                "warm_extraction_s": round(new_warm, 4),
                "end_to_end_s": round(new_e2e, 4),
                "peak_tracemalloc_mb": round(new_peak / (1024 * 1024), 3),
            },
            "parity": parity,
            "symbol_recall": recall,
            "note": "End-to-end time is region/detector work on the extracted page, separate from extraction time.",
        }
        text = json.dumps(report, indent=2)
        if options["output"]:
            Path(options["output"]).write_text(text, encoding="utf-8")
        self.stdout.write(text)
