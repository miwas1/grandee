"""Evaluate reference grid generation and entity-to-grid assignment.

    python manage.py evaluate_references                 # writes docs/reference-evaluation.md
    python manage.py evaluate_references --seed 3030 --output -

Runs entirely inside a rolled-back transaction with a temporary media folder.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

from django.core.management.base import BaseCommand

from grids.reference_evaluation import evaluate

DEFAULT_OUTPUT = Path(__file__).resolve().parents[4] / "docs" / "reference-evaluation.md"


def pct(a: int, b: int) -> str:
    return f"{100 * a / b:.1f}%" if b else "—"


class Command(BaseCommand):
    help = "Evaluate reference grids and entity-to-grid assignment end to end."

    def add_arguments(self, parser):
        parser.add_argument("--seed", type=int, default=2026)
        parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Markdown path, or - for stdout only")
        parser.add_argument("--json", action="store_true", help="Also print the raw JSON report")

    def handle(self, *args, **options):
        report = evaluate(options["seed"])
        if options["json"]:
            self.stdout.write(json.dumps(report, indent=2))
        lines = [
            "# Reference grid and grid assignment evaluation",
            "",
            f"Generated {dt.datetime.now().strftime('%d %B %Y %H:%M')} by `manage.py evaluate_references --seed {report['seed']}`.",
            "",
            "Each sheet is uploaded through the API. Sheets with a grid are detected and confirmed; sheets without",
            "one get a generated reference grid. Doors, windows, wall polylines and area polygons are placed at known",
            "positions and each primary reference is compared with ground truth computed independently in plan",
            "coordinates. A reference is correct when its relationship and its bounding axes in both directions match.",
            "",
            "## Assignment accuracy (initial grid)",
            "",
            "| Sheet | Grid | Coverage | Entities | Correct | Doors | Windows | Walls | Areas |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|",
        ]
        total = correct = 0
        kinds: dict = {}
        for row in report["sheets"]:
            total += row["entities"]
            correct += row["correct"]
            cells = []
            for code in ("D01", "W01", "WALL", "AREA"):
                n, ok = row["by_kind"].get(code, [0, 0])
                agg = kinds.setdefault(code, [0, 0])
                agg[0] += n
                agg[1] += ok
                cells.append(f"{ok}/{n}")
            lines.append(
                f"| {row['sheet']} | {row['grid']} | {row['coverage']} | {row['entities']} | {pct(row['correct'], row['entities'])} | "
                + " | ".join(cells)
                + " |"
            )
        lines.append(
            f"| **All** | | | **{total}** | **{pct(correct, total)}** | "
            + " | ".join(f"{kinds[c][1]}/{kinds[c][0]}" for c in ("D01", "W01", "WALL", "AREA"))
            + " |"
        )
        lines += ["", "## Generated reference grids against drawn wall centrelines", "",
                  "| Sheet | True wall lines | Generated axes | Matched (±3 pt) | Spurious |", "|---|---:|---:|---:|---:|"]
        for row in report["sheets"]:
            g = row["generation"]
            if g:
                lines.append(f"| {row['sheet']} | {g['truth_lines']} | {g['generated']} | {g['matched']} | {g['spurious']} |")
        lines += ["", "## After renaming and moving axes", "",
                  "| Sheet | Renamed | Moved | Correct after | Coordinates unchanged | BOQ unchanged | Flagged for review | History rows | Grid versions | BOQ focus boxes |",
                  "|---|---|---|---:|---|---|---:|---:|---:|---|"]
        for c in report["changes"]:
            lines.append(
                f"| {c['sheet']} | {c['renamed']} | {c['moved'] or '—'} | {c['correct_after']}/{c['entities']} | "
                f"{'yes' if c['coordinates_unchanged'] else '**no**'} | {'yes' if c['boq_unchanged'] else '**no**'} | "
                f"{c['flagged_for_review']} | {c['history_rows']} | {c['versions']} | {'ok' if c['focus_boxes_ok'] else '**wrong**'} |"
            )
        failures = [f"- {row['sheet']}: {f}" for row in report["sheets"] for f in row["failures"]]
        lines += ["", "## Incorrect assignments", ""] + (failures or ["None."])
        text = "\n".join(lines) + "\n"
        if options["output"] != "-":
            Path(options["output"]).write_text(text)
            self.stdout.write(f"Wrote {options['output']}")
        sys.stdout.write(text)
