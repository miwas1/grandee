"""Evaluate detection predictions against independent reference annotations."""
from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from benchmarks import metrics, services
from benchmarks.annotations import AnnotationError, load_annotation_file
from benchmarks.models import AnnotationSet


class Command(BaseCommand):
    help = (
        "Compare a predictions JSON document with an independent reference "
        "annotation export (file or saved annotation set) and write the report "
        "under private/benchmarks/."
    )

    def add_arguments(self, parser):
        repo_root = Path(settings.BASE_DIR).resolve().parent
        parser.add_argument("--predictions", required=True, help="Predictions JSON file.")
        parser.add_argument(
            "--references",
            help="Reference annotation JSON file (exported from a benchmark annotation set).",
        )
        parser.add_argument(
            "--annotation-set",
            help="UUID of a saved AnnotationSet to use as reference instead of --references.",
        )
        parser.add_argument(
            "--output-dir",
            default=str(repo_root / "private" / "benchmarks"),
            help="Directory for the JSON and markdown reports.",
        )
        parser.add_argument("--name", default="benchmark", help="Report file stem.")
        parser.add_argument("--iou", type=float, default=metrics.DEFAULT_IOU)
        parser.add_argument(
            "--segment-tolerance", type=float, default=metrics.DEFAULT_SEGMENT_TOLERANCE
        )
        parser.add_argument("--include-unconfirmed", action="store_true")
        parser.add_argument("--include-ambiguous", action="store_true")

    def handle(self, *args, **options):
        predictions_path = Path(options["predictions"])
        if not predictions_path.exists():
            raise CommandError(f"Predictions file not found: {predictions_path}")
        if bool(options["references"]) == bool(options["annotation_set"]):
            raise CommandError("Give exactly one of --references or --annotation-set.")
        try:
            if options["annotation_set"]:
                annotation_set = AnnotationSet.objects.select_related(
                    "drawing__project"
                ).get(pk=options["annotation_set"])
                reference_payload = services.export_payload(annotation_set)
            else:
                reference_path = Path(options["references"])
                if not reference_path.exists():
                    raise CommandError(f"Reference file not found: {reference_path}")
                reference_payload = load_annotation_file(reference_path)
            prediction_payload = json.loads(predictions_path.read_text(encoding="utf-8"))
            report = metrics.evaluate_documents(
                reference_payload,
                prediction_payload,
                iou_threshold=options["iou"],
                segment_tolerance=options["segment_tolerance"],
                include_unconfirmed=options["include_unconfirmed"],
                include_ambiguous=options["include_ambiguous"],
            )
        except AnnotationError as exc:
            raise CommandError(str(exc)) from exc
        except AnnotationSet.DoesNotExist as exc:
            raise CommandError("Annotation set not found.") from exc
        except json.JSONDecodeError as exc:
            raise CommandError(f"Predictions file is not valid JSON: {exc}") from exc

        output_dir = Path(options["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        json_path = output_dir / f"{options['name']}.json"
        md_path = output_dir / f"{options['name']}.md"
        json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        md_path.write_text(
            metrics.format_markdown_report(report, title=options["name"]), encoding="utf-8"
        )
        overall = report["overall"]
        self.stdout.write(
            self.style.SUCCESS(
                f"TP {overall['true_positives']} · FP {overall['false_positives']} · "
                f"FN {overall['false_negatives']} · precision {overall['precision']:.3f} · "
                f"recall {overall['recall']:.3f} · F1 {overall['f1']:.3f}"
            )
        )
        self.stdout.write(f"Report: {json_path}")
