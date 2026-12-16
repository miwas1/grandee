"""Evaluate Find Similar on the private drawing set against labelled references.

    .venv/bin/python manage.py evaluate_similarity \
        --reference ../private/annotations/similarity_reference.json [--dump] [--case ID]

Outputs stay in the git-ignored ``private/benchmarks/similarity/`` folder.
"""
from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from similarity.engine.raster import PageCache
from similarity.engine.vector import VectorCache
from similarity.evaluation import Runtime, load_reference, render_markdown, run_case


class Command(BaseCommand):
    help = "Measure Find Similar speed, correct/incorrect/missed matches, duplicates and user actions."

    def add_arguments(self, parser):
        private = Path(settings.BASE_DIR).resolve().parent / "private"
        parser.add_argument("--reference", default=str(private / "annotations" / "similarity_reference.json"))
        parser.add_argument("--private-dir", default=str(private))
        parser.add_argument("--output", default=str(private / "benchmarks" / "similarity"))
        parser.add_argument("--case", action="append", default=[])
        parser.add_argument("--dump", action="store_true", help="Write overlay images for visual audit.")

    def handle(self, *args, **options):
        reference_path = Path(options["reference"])
        if not reference_path.exists():
            raise CommandError(f"Reference file not found: {reference_path}")
        reference = load_reference(reference_path)
        output = Path(options["output"])
        output.mkdir(parents=True, exist_ok=True)
        runtime = Runtime(
            private_dir=Path(options["private_dir"]),
            pages=PageCache(disk_dir=output / "cache" / "pages"),
            vectors=VectorCache(disk_dir=output / "cache" / "vectors"),
        )
        results = []
        for case in reference.get("cases", []):
            if options["case"] and case["id"] not in options["case"]:
                continue
            self.stdout.write(f"· {case['id']}")
            result = run_case(runtime, case, output / "overlays" if options["dump"] else None)
            d = result["at_default"]
            self.stdout.write(
                f"  GT {result['ground_truth']} · correct {d['correct']} · incorrect {d['incorrect']} · missed {d['missed']}"
                f" · dup {d['duplicates_within_search']} · actions {d['user_actions']} vs {d['manual_actions']}"
            )
            results.append(result)
        (output / "report.json").write_text(json.dumps({"results": results}, indent=2), encoding="utf-8")
        (output / "report.md").write_text(render_markdown(results), encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(f"Wrote {output / 'report.json'}"))
