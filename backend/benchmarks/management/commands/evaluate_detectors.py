"""Run competing detectors and ensemble combinations on a dataset split."""
from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from benchmarks.detectors.runner import evaluate_detector_suite
from benchmarks.detectors.registry import ENSEMBLE_COMBINATIONS


class Command(BaseCommand):
    help = (
        "Run detectors A-G on an eligible-region split, measure raw counts, "
        "duration, memory, AI calls/cost and duplicate proxies, and write "
        "private reports under private/benchmarks/."
    )

    def add_arguments(self, parser):
        repo_root = Path(settings.BASE_DIR).resolve().parent
        parser.add_argument(
            "--manifest",
            default=str(repo_root / "private" / "analysis" / "dataset_manifest.json"),
        )
        parser.add_argument(
            "--private-dir", default=str(repo_root / "private")
        )
        parser.add_argument("--split", default="development")
        parser.add_argument(
            "--detectors", default="A,B,C,D,E,F", help="Comma-separated base detector keys."
        )
        parser.add_argument(
            "--combinations",
            default=",".join(ENSEMBLE_COMBINATIONS.keys()),
            help="Comma-separated ensemble combination names (default: all).",
        )
        parser.add_argument(
            "--output-dir", default=str(repo_root / "private" / "benchmarks")
        )
        parser.add_argument(
            "--references",
            nargs="*",
            default=None,
            help="Reference annotation JSON files (default: auto-detect private/annotations/*.json).",
        )
        parser.add_argument("--no-crops", action="store_true")
        parser.add_argument(
            "--options-json",
            default="",
            help="JSON string with detector options (e.g. '{\"dpi\": 120}').",
        )
        parser.add_argument(
            "--quiet", action="store_true", help="Suppress per-region progress output."
        )

    def handle(self, *args, **options):
        manifest = Path(options["manifest"])
        if not manifest.exists():
            raise CommandError(
                f"Dataset manifest not found: {manifest}. Run inspect_dataset first."
            )
        detector_keys = [key.strip().upper() for key in options["detectors"].split(",") if key.strip()]
        combination_names = [
            name.strip().upper()
            for name in options["combinations"].split(",")
            if name.strip()
        ]
        suite_options = {}
        if options["options_json"]:
            try:
                suite_options = json.loads(options["options_json"])
            except json.JSONDecodeError as exc:
                raise CommandError(f"--options-json is not valid JSON: {exc}") from exc

        def progress(message: str):
            if not options["quiet"]:
                self.stdout.write(message)

        report = evaluate_detector_suite(
            manifest,
            options["private_dir"],
            output_dir=options["output_dir"],
            split=options["split"],
            detector_keys=detector_keys,
            combination_names=combination_names,
            options=suite_options,
            reference_paths=options["references"],
            save_crops=not options["no_crops"],
            progress=progress,
        )
        self.stdout.write(self.style.SUCCESS("Detector evaluation complete."))
        for key, row in report["detectors"].items():
            self.stdout.write(
                f"  {key}: doors={row['counts']['doors']} windows={row['counts']['windows']} "
                f"dup={row['duplicates']['duplicate_rate']:.3f} "
                f"time={row['duration_s']:.2f}s "
                f"rss={row['memory']['process_peak_rss_mb']:.0f}MB "
                f"ai_calls={row['ai'].get('ai_calls', 0)} "
                f"ai_cost={row['ai'].get('ai_cost_usd', 0.0)} "
                f"accuracy={row['accuracy']['status']}"
            )
        for name, row in report["ensembles"].items():
            self.stdout.write(
                f"  ensemble {name}: doors={row['counts']['doors']} windows={row['counts']['windows']} "
                f"dup={row['duplicates']['duplicate_rate']:.3f} time={row['duration_s']:.2f}s"
            )
        self.stdout.write(f"Report: {Path(options['output_dir']) / 'detector_evaluation.json'}")
