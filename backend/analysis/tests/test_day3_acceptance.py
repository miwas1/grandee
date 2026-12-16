"""Day 3 Milestone 10 acceptance run on a real architectural drawing.

Drives the real API (Django test client, multipart upload) with the real
detector ensemble (A, B, C, D; no monkeypatching) through the full sequence in
``analysis.tests.day3_acceptance``. The drawings are private and never
committed, so every test here is skipped when they are absent and the committed
suite passes without private data.

Environment switches (all optional):

* ``GRANDEE_ACCEPTANCE_PDF`` — another file (name in ``private/`` or a path).
* ``GRANDEE_ACCEPTANCE_OUT`` — write the machine-readable results there, e.g.
  ``../private/analysis/day3_acceptance_run.json``.
* ``GRANDEE_ACCEPTANCE_SURVEY=1`` — also analyse the other candidate drawings
  (first run only) and record the comparison in the results file.

Run::

    cd backend
    GRANDEE_ACCEPTANCE_OUT=../private/analysis/day3_acceptance_run.json \\
      .venv/bin/python manage.py test analysis.tests.test_day3_acceptance -v 2
"""
from __future__ import annotations

import json
import os
import platform
import unittest
from datetime import datetime, timezone
from pathlib import Path

from analysis.tests.day3_acceptance import Day3AcceptanceDriver, survey_drawing
from core.tests.base import GrandeeAPITestCase

REPO = Path(__file__).resolve().parents[3]
PRIVATE = REPO / "private"
DEFAULT_PDF = PRIVATE / "01_Bungalow_B_Telford_BUNGALOW-01.pdf"
SURVEY_FILES = [
    "01_Bungalow_B_Telford_BUNGALOW-01.pdf",
    "01_Bungalow_C_Telford_P07-01.pdf",
    "01_Bungalow_B_Haverhill_2BB.pdf",
    "01_Bungalow_C_Haverhill_3BB.pdf",
]


def _chosen_pdf() -> Path:
    raw = os.environ.get("GRANDEE_ACCEPTANCE_PDF", "").strip()
    if not raw:
        return DEFAULT_PDF
    path = Path(raw)
    return path if path.is_absolute() else PRIVATE / raw


PDF = _chosen_pdf()

# Real openings the ensemble misses, confirmed by eye on the rendered plan
# (normalised, unrotated page, y measured from the bottom). Used for step 8.
KNOWN_MISSED = {
    "01_Bungalow_B_Telford_BUNGALOW-01.pdf": {
        "point": [0.3565, 0.8326],
        "subtype": "single_swing",
        "half": 0.007,
        "note": "Acceptance: front entrance door off the hall, missed by detectors A-D",
    },
}


@unittest.skipUnless(PDF.exists(), "private dataset drawing is not present")
class Day3AcceptanceRunTests(GrandeeAPITestCase):
    maxDiff = None

    def test_acceptance_sequence_on_real_drawing(self):
        results = Day3AcceptanceDriver(self, PDF, missing=KNOWN_MISSED.get(PDF.name)).run()
        results["generated_at"] = datetime.now(timezone.utc).isoformat()
        results["python"] = platform.python_version()
        if os.environ.get("GRANDEE_ACCEPTANCE_SURVEY") == "1":
            results["survey"] = [
                survey_drawing(self, PRIVATE / name)
                for name in SURVEY_FILES
                if (PRIVATE / name).exists()
            ]
        out = os.environ.get("GRANDEE_ACCEPTANCE_OUT", "").strip()
        if out:
            path = Path(out)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(results, indent=2, default=str))
        failed = [
            f"[{row['step']}] {row['name']}: {row['detail']}" for row in results["failed_checks"]
        ]
        self.assertFalse(results.get("aborted"), results.get("aborted"))
        self.assertEqual(failed, [], "\n".join(failed))
        self.assertTrue(results["passed"])
