"""Command-level tests for the benchmark evaluator."""
from __future__ import annotations

import io
import json
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase


def _payload(objects, **document_extra):
    return {
        "schema_version": 1,
        "documents": [
            {
                "drawing_id": "d1",
                "filename": "plan.pdf",
                "sha256": "abc",
                "project": "Project",
                "format": "vector",
                "pages": [{"page_number": 1, "objects": objects, "regions": []}],
                **document_extra,
            }
        ],
    }


class EvaluateBenchmarkCommandTests(SimpleTestCase):
    def test_command_writes_json_and_markdown_reports(self):
        reference = _payload(
            [
                {
                    "id": "r1",
                    "category": "door",
                    "geometry_type": "bbox",
                    "bbox": [0.1, 0.1, 0.2, 0.2],
                    "classification_confirmed": True,
                    "ambiguous": False,
                    "source": "manual",
                }
            ]
        )
        predictions = _payload(
            [
                {
                    "id": "p1",
                    "category": "door",
                    "geometry_type": "bbox",
                    "bbox": [0.1, 0.1, 0.2, 0.2],
                }
            ],
            algorithm="test-algo",
            processing_time_s=1.5,
        )
        with tempfile.TemporaryDirectory() as tmp:
            ref_path = Path(tmp) / "reference.json"
            pred_path = Path(tmp) / "predictions.json"
            out_dir = Path(tmp) / "out"
            ref_path.write_text(json.dumps(reference), encoding="utf-8")
            pred_path.write_text(json.dumps(predictions), encoding="utf-8")
            call_command(
                "evaluate_benchmark",
                predictions=str(pred_path),
                references=str(ref_path),
                output_dir=str(out_dir),
                name="smoke",
                stdout=io.StringIO(),
            )
            report = json.loads((out_dir / "smoke.json").read_text(encoding="utf-8"))
            markdown = (out_dir / "smoke.md").read_text(encoding="utf-8")
        self.assertEqual(report["overall"]["true_positives"], 1)
        self.assertEqual(report["by_algorithm"]["test-algo"]["processing_time_s"], 1.5)
        self.assertIn("# smoke", markdown)
