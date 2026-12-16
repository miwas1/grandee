"""Inspect every PDF in the private dataset and build the local manifest."""
from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from benchmarks import discovery
from grids.detection.config import GridDetectionConfig


class Command(BaseCommand):
    help = (
        "Inspect every PDF in private/, write the dataset manifest and render "
        "local contact sheets and plan-region crops for visual analysis."
    )

    def add_arguments(self, parser):
        repo_root = Path(settings.BASE_DIR).resolve().parent
        parser.add_argument(
            "--private-dir",
            default=str(repo_root / "private"),
            help="Directory containing the private PDFs (default: <repo>/private).",
        )
        parser.add_argument(
            "--output-dir",
            default=None,
            help="Analysis output directory (default: <private>/analysis).",
        )
        parser.add_argument(
            "--rendered-dir",
            default=None,
            help="Rendered derivative directory (default: <private>/rendered).",
        )
        parser.add_argument(
            "--annotations-dir",
            default=None,
            help="Exported reference annotation directory (default: <private>/annotations).",
        )
        parser.add_argument("--no-render", action="store_true", help="Skip image rendering.")
        parser.add_argument(
            "--no-grid",
            action="store_true",
            help="Skip Day 2 grid detection during discovery.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Ignore the page-analysis cache and re-inspect every page.",
        )
        parser.add_argument(
            "--raster-dpi",
            type=int,
            default=120,
            help="Raster analysis DPI for discovery (default: 120).",
        )

    def handle(self, *args, **options):
        private_dir = Path(options["private_dir"]).resolve()
        if not private_dir.exists():
            raise CommandError(f"Private dataset directory not found: {private_dir}")
        pdfs = sorted(private_dir.glob("*.pdf"))
        if not pdfs:
            raise CommandError(f"No PDF files found in {private_dir}")

        output_dir = Path(options["output_dir"]).resolve() if options["output_dir"] else private_dir / "analysis"
        rendered_dir = Path(options["rendered_dir"]).resolve() if options["rendered_dir"] else private_dir / "rendered"
        annotations_dir = (
            Path(options["annotations_dir"]).resolve()
            if options["annotations_dir"]
            else private_dir / "annotations"
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        rendered_dir.mkdir(parents=True, exist_ok=True)
        annotations_dir.mkdir(parents=True, exist_ok=True)

        cache_path = output_dir / "discovery_cache.json"
        cache: dict = {}
        if cache_path.exists() and not options["force"]:
            try:
                cache = json.loads(cache_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                cache = {}

        config = GridDetectionConfig(
            raster_dpi=options["raster_dpi"], ocr_enabled=False
        )

        def progress(message: str):
            self.stdout.write(message)

        manifest = discovery.discover_dataset(
            private_dir,
            config=config,
            include_grid=not options["no_grid"],
            cache=cache,
            annotations_dir=annotations_dir,
            progress=progress,
        )
        if not options["no_render"]:
            manifest["rendered_assets"] = discovery.render_manifest_assets(
                manifest, private_dir, rendered_dir, progress=progress
            )

        manifest_path = output_dir / "dataset_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        cache_path.write_text(json.dumps(cache), encoding="utf-8")
        summary_path = output_dir / "dataset_summary.md"
        summary_path.write_text(
            discovery.manifest_summary_markdown(manifest), encoding="utf-8"
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Inspected {len(manifest['documents'])} documents "
                f"({manifest['dataset']['page_count']} pages). "
                f"Manifest: {manifest_path}"
            )
        )
        for document in manifest["documents"]:
            self.stdout.write(
                f"  {document['filename']}: {document['page_count']} page(s), "
                f"{document['classification']['primary']}, split={document['split']}, "
                f"types={','.join(document['drawing_types'][:4])}"
            )
