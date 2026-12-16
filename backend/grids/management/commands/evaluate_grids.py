"""Measure grid detection precision/recall and write a Markdown report.

    python manage.py evaluate_grids                       # dev + held-out, writes docs/grid-evaluation.md
    python manage.py evaluate_grids --vector 60 --scanned 10 --seed 1000
    python manage.py evaluate_grids --output -            # print only

The *development* scenarios are the hand-built sheets used while building the
detector. The *held-out* sheets are randomised from seeds that were not used
for tuning; report those as the headline numbers.
"""
from __future__ import annotations

import datetime as dt
import sys
from collections import defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand

from grids import synthetic
from grids.detection import ocr
from grids.evaluation import Counts, evaluate, fmt
from grids.services import ENGINE_VERSION

DEFAULT_OUTPUT = Path(__file__).resolve().parents[4] / "docs" / "grid-evaluation.md"


def _row(name: str, accepted: Counts, proposed: Counts, extra: str = "") -> str:
    return (
        f"| {name} | {accepted.truth} | {accepted.predicted} | {fmt(accepted.labelled_precision)} | "
        f"{fmt(accepted.labelled_recall)} | {proposed.predicted} | {fmt(proposed.precision)} | {fmt(proposed.recall)} | "
        f"{fmt(proposed.labelled_precision)} | {fmt(proposed.labelled_recall)} |{extra}"
    )


HEADER = (
    "| Set | True axes | Accepted | Accepted labelled P | Accepted labelled R | Proposed | Proposed P | "
    "Proposed R | Proposed labelled P | Proposed labelled R |\n"
    "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
)


class Command(BaseCommand):
    help = "Evaluate grid detection against labelled synthetic sheets."

    def add_arguments(self, parser):
        parser.add_argument("--vector", type=int, default=60, help="held-out vector sheets")
        parser.add_argument("--scanned", type=int, default=10, help="held-out scanned sheets")
        parser.add_argument("--seed", type=int, default=1000, help="first held-out vector seed")
        parser.add_argument("--scanned-seed", type=int, default=None, help="first held-out scanned seed (default seed + 5000)")
        parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="report path, or - for stdout only")
        parser.add_argument("--skip-dev", action="store_true")

    def handle(self, *args, **options):
        lines: list[str] = []
        log = self.stdout.write
        failures: list[str] = []
        ocr_state = "available (local Tesseract)" if ocr.available() else "not available: raster labels stay unread"

        dev_rows = []
        dev_acc, dev_prop = Counts(), Counts()
        if not options["skip_dev"]:
            for name in synthetic.SCENARIOS:
                data, truth = synthetic.build(name)
                result = evaluate(name, data, truth)
                dev_acc.add(result.accepted)
                dev_prop.add(result.proposed)
                dev_rows.append(_row(f"{name} ({result.mode}, {result.seconds}s)", result.accepted, result.proposed,
                                     f" {result.systems_found}/{result.systems_expected} |"))
                failures += [f"dev/{name}: {e}" for e in result.errors]
                log(f"dev {name}: {fmt(result.proposed.labelled_precision)} / {fmt(result.proposed.labelled_recall)}")

        groups: dict[str, tuple[Counts, Counts]] = defaultdict(lambda: (Counts(), Counts()))
        start = options["seed"]
        plan = [(seed, False) for seed in range(start, start + options["vector"])]
        scan_start = options["scanned_seed"] if options["scanned_seed"] is not None else start + 5000
        plan += [(seed, True) for seed in range(scan_start, scan_start + options["scanned"])]
        seconds = 0.0
        for seed, scanned in plan:
            data, truth, described = synthetic.build_random(seed, scanned=scanned)
            result = evaluate(f"seed {seed}", data, truth)
            seconds += result.seconds
            keys = ["held-out scanned" if scanned else "held-out vector"]
            if not scanned:
                plans = described["plans"]
                keys.append("  rotated plans" if any(p["angle"] for p in plans) else "  orthogonal plans")
                keys.append("  two plans on one sheet" if len(plans) > 1 else "  one plan")
                for style in sorted({p["style"] for p in plans}):
                    keys.append(f"  line style: {style}")
                keys.append(f"  sheet {described['sheet']}")
            for key in keys:
                groups[key][0].add(result.accepted)
                groups[key][1].add(result.proposed)
            failures += [f"seed {seed}{' (scanned)' if scanned else ''}: {e}" for e in result.errors]
            log(f"seed {seed}{' scanned' if scanned else ''}: {result.proposed.labelled}/{result.proposed.truth} labelled")

        today = dt.date.today().isoformat()
        lines.append("# Grid detection evaluation\n")
        lines.append(f"Generated by `python manage.py evaluate_grids` on {today}. Engine `{ENGINE_VERSION}`. OCR: {ocr_state}.\n")
        lines.append("## How to read this\n")
        lines.append(
            "* **Matching**: a detected axis matches a true axis when the directions differ by at most 2°, the lines are "
            "within 0.4% of the sheet diagonal, and the detection covers at least half of the true axis (one-to-one).\n"
            "* **Labelled** precision/recall additionally require the normalised label to equal the true label. "
            "A true axis that has no label on the drawing must come back *without* a label; an invented label counts as wrong.\n"
            "* **Accepted** = axes the detector auto-accepts. **Proposed** = accepted + uncertain, i.e. everything put in "
            "front of the surveyor for review.\n"
            "* Scores are deterministic heuristics. These figures describe this detector on these sheets; they are not "
            "probabilities and are not a claim about real drawings.\n"
        )
        lines.append("## Held-out randomised sheets (headline)\n")
        lines.append(
            f"Seeds {start}–{start + options['vector'] - 1} (vector) and {scan_start}–{scan_start + options['scanned'] - 1} "
            "(scanned) were not used while tuning. Each sheet randomises size (A1–A4), number of axes, nonuniform spacing, "
            "label style (letters, numbers, A1, 1A, primes), bubble shape and size, bubbles at one or both ends, missing "
            "bubbles and unlabelled axes, line style (dash-dot, dashed, continuous, fragmented), rotation, one or two plans "
            "at different scales, walls, doors, dimension strings, schedules and section markers. Scanned sheets are "
            "rendered at 150–200 dpi with blur, noise and dust.\n"
        )
        lines.append(HEADER)
        for key in sorted(groups, key=lambda k: (not k.startswith("held-out vector"), k.startswith("held-out scanned"), k)):
            accepted, proposed = groups[key]
            lines.append(_row(key.replace("  ", "&nbsp;&nbsp;"), accepted, proposed))
        lines.append(f"\nTotal detection time for held-out sheets: {seconds:.0f}s.\n")
        if not options["skip_dev"]:
            lines.append("## Development scenarios\n")
            lines.append(
                "Hand-built sheets used while developing the detector (complete, partial, scanned, rotated, missing "
                "labels, dimension-line decoys, multiple plans, no grid, scanned + rotated). Because thresholds were "
                "tuned against these, treat them as regression checks rather than evidence of accuracy.\n"
            )
            lines.append(HEADER.replace("|---:|---:|---:|---:|---:|---:|---:|---:|---:|", "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
                         .replace("Proposed labelled R |", "Proposed labelled R | Systems |", 1))
            lines.extend(dev_rows)
            lines.append(_row("**all development**", dev_acc, dev_prop, " |"))
            lines.append("")
        lines.append("## Errors\n")
        if failures:
            lines.append("Every mismatch, so failures can be studied:\n")
            lines.extend(f"* {failure}" for failure in failures[:400])
            if len(failures) > 400:
                lines.append(f"* … {len(failures) - 400} more")
        else:
            lines.append("None.")
        report = "\n".join(lines) + "\n"
        if options["output"] == "-":
            sys.stdout.write(report)
        else:
            Path(options["output"]).write_text(report)
            log(self.style.SUCCESS(f"Wrote {options['output']}"))
