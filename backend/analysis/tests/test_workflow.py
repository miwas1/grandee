"""End-to-end Day 3 workflow: analyse -> draft BOQ -> verify/correct -> re-analyse
-> export, plus the Find Similar -> generation seam.

Detection is monkeypatched with deterministic synthetic candidates on the
Git-tracked ``samples/Grandee-demo.pdf`` (two sheets). No model or network
calls happen.
"""
from __future__ import annotations

import atexit
import io
import json
import shutil
import tempfile
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from openpyxl import load_workbook

from analysis import services
from analysis.tests.test_matching import make_test_candidate
from benchmarks.detectors.context import RegionContext, frame_for
from core.tests.base import GrandeeAPITestCase
from similarity import runtime
from similarity.tests.synthetic import build_symbol_set

try:  # optional dev dependency; formula assertions are skipped without it
    from pycel import ExcelCompiler
except ImportError:  # pragma: no cover - exercised only without pycel
    ExcelCompiler = None

TERMINAL = ("awaiting_review", "completed", "failed", "cancelled", "partial")


def cand(
    candidate_id,
    *,
    category="door",
    bbox=(0.10, 0.10, 0.20, 0.20),
    score=0.8,
    subtype="single_swing",
    tag="",
    evidence=None,
):
    associated_text = [{"text": tag}] if tag else []
    return make_test_candidate(
        category=category,
        bbox=bbox,
        score=score,
        subtype=subtype,
        candidate_id=candidate_id,
        associated_text=associated_text,
        evidence=evidence,
    )


class WorkflowBase(GrandeeAPITestCase):
    def post(self, path, payload=None, expect=200):
        if payload is None:
            response = self.client.post(path)
        else:
            response = self.json_post(path, payload)
        self.assertEqual(response.status_code, expect, response.content)
        return response

    def patch(self, path, payload, expect=200):
        response = self.json_patch(path, payload)
        self.assertEqual(response.status_code, expect, response.content)
        return response

    def get(self, path, expect=200):
        response = self.client.get(path)
        self.assertEqual(response.status_code, expect, response.content)
        return response

    def advance_to_end(self, run_id, max_calls=10):
        payload = None
        for _ in range(max_calls):
            payload = self.post(f"/api/analysis/runs/{run_id}/advance").json()
            if payload["status"] in TERMINAL:
                return payload
        self.fail(f"Run did not finish after {max_calls} advance calls: {payload}")

    def boq_rows(self, project_id):
        boq = self.get(f"/api/projects/{project_id}/boq").json()
        rows = {}
        for section in boq["sections"]:
            for item in section["items"]:
                rows[item["code"]] = item
        return boq, rows

    def row_by_group(self, project_id, group_key):
        boq = self.get(f"/api/projects/{project_id}/boq").json()
        matches = [
            item
            for section in boq["sections"]
            for item in section["items"]
            if item["group_key"] == group_key
        ]
        self.assertLessEqual(len(matches), 1, group_key)
        return matches[0] if matches else None


class FullDay3WorkflowTests(WorkflowBase):
    def region_context(self, sheet, bbox, index):
        width = sheet.width_pt or 595.0
        height = sheet.height_pt or 842.0
        return RegionContext(
            document_filename=sheet.drawing.original_filename,
            document_sha256=sheet.drawing.sha256,
            drawing_id=str(sheet.drawing_id),
            page_number=sheet.page_number,
            width_pt=width,
            height_pt=height,
            frame=frame_for(width, height),
            region_id=f"{sheet.drawing.original_filename}#p{sheet.page_number}#r{index}",
            bbox_norm=list(bbox),
            page_format="vector",
            drawing_types=["floor_plan"],
            pdf_path="/nonexistent.pdf",
            metadata={"project": "workflow"},
        )

    def synthetic_candidates(self, sheet):
        """Deterministic candidates per page, including a duplicate and a conflict."""
        if sheet.page_number == 1:
            return [
                cand(
                    "p1-door-d01",
                    category="door",
                    bbox=(0.10, 0.10, 0.18, 0.18),
                    score=0.90,
                    subtype="single_swing",
                    tag="D01",
                ),
                cand(
                    "p1-door-d02-a",
                    category="door",
                    bbox=(0.30, 0.10, 0.38, 0.18),
                    score=0.90,
                    subtype="single_swing",
                    tag="D02",
                ),
                # Same symbol seen by the overlapping second region: must count once.
                cand(
                    "p1-door-d02-b",
                    category="door",
                    bbox=(0.30, 0.10, 0.38, 0.18),
                    score=0.84,
                    subtype="single_swing",
                    tag="D02",
                ),
                cand(
                    "p1-win-w01",
                    category="window",
                    bbox=(0.50, 0.10, 0.60, 0.16),
                    score=0.85,
                    subtype="window_assembly",
                    tag="W01",
                ),
                cand(
                    "p1-conflict",
                    category="door",
                    bbox=(0.75, 0.10, 0.83, 0.18),
                    score=0.90,
                    subtype="",
                    tag="",
                    evidence={"class_conflicts": [{"suppressed_category": "window"}]},
                ),
            ]
        return [
            cand(
                "p2-door-d01",
                category="door",
                bbox=(0.10, 0.30, 0.18, 0.38),
                score=0.90,
                subtype="single_swing",
                tag="D01",
            ),
            cand(
                "p2-win-w02",
                category="window",
                bbox=(0.50, 0.30, 0.60, 0.36),
                score=0.85,
                subtype="sliding",
                tag="W02",
            ),
        ]

    @contextmanager
    def fake_detection(self, calls=None):
        def fake_contexts(sheet):
            # Two overlapping plan regions, so the duplicate below is a
            # genuine "same symbol seen by two regions" case.
            return [
                self.region_context(sheet, [0.0, 0.0, 1.0, 1.0], 1),
                self.region_context(sheet, [0.0, 0.0, 0.6, 0.6], 2),
            ]

        def fake_detect(sheet, detector_keys, contexts, use_service=False, options=None):
            if calls is not None:
                calls.append(
                    {
                        "sheet_id": str(sheet.id),
                        "contexts": [[float(v) for v in ctx.bbox_norm] for ctx in contexts],
                    }
                )
            return {
                "candidates": [dict(item) for item in self.synthetic_candidates(sheet)],
                "ai_calls": 0,
                "ai_cost_usd": 0.0,
                "duration_s": 0.01,
            }

        with patch.object(services, "contexts_for_sheet", fake_contexts), patch.object(
            services, "detect_candidates_for_sheet", fake_detect
        ):
            yield

    def test_analyse_bill_correct_rerun_export_undo_redo(self):
        project = self.create_project("Day 3 workflow")
        pid = project["id"]
        drawing = self.upload_sample(pid)
        self.assertEqual(len(drawing["sheets"]), 2)
        sheets = drawing["sheets"]
        sheet_ids = [sheet["id"] for sheet in sheets]
        types = self.entity_types()

        # ------------------------------------------------------------------
        # 1. Start analysis, advance, apply, generate the draft bill.
        # ------------------------------------------------------------------
        calls = []
        with self.fake_detection(calls):
            run1 = self.post(
                f"/api/projects/{pid}/analysis/runs",
                {"sheet_ids": sheet_ids, "auto_apply": False, "generate_boq": False},
            ).json()
            self.assertEqual(run1["status"], "queued")
            finished1 = self.advance_to_end(run1["id"])
        self.assertEqual(finished1["status"], "awaiting_review", finished1)
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertEqual(call["contexts"], [[0.0, 0.0, 1.0, 1.0], [0.0, 0.0, 0.6, 0.6]])
        # Overlapping regions deduplicated the duplicate door: 4 candidates on
        # page 1 and 2 on page 2.
        self.assertEqual(
            finished1["progress"]["sheets"][sheet_ids[0]]["candidates"], 4
        )
        self.assertEqual(
            finished1["progress"]["sheets"][sheet_ids[1]]["candidates"], 2
        )
        self.assertEqual(
            finished1["progress"]["sheets"][sheet_ids[0]]["regions"], 2
        )

        detail1 = self.get(f"/api/analysis/runs/{run1['id']}").json()
        self.assertEqual(len(detail1["changes"]), 6)
        self.assertTrue(all(c["kind"] == "new" for c in detail1["changes"]))
        self.assertTrue(all(c["status"] == "proposed" for c in detail1["changes"]))
        self.assertEqual(len(detail1["regions"]), 4)

        applied1 = self.post(
            f"/api/analysis/runs/{run1['id']}/apply", {"kinds": ["new", "missing"], "generate_boq": False}
        ).json()
        self.assertEqual(len(applied1["applied_change_ids"]), 6)
        self.assertEqual(applied1["run"]["status"], "completed")
        self.assertEqual(applied1["affected_item_ids"], [])

        entities = {}
        for sheet_id in sheet_ids:
            for entity in self.get(f"/api/sheets/{sheet_id}/entities").json():
                entities[entity["detection_key"]] = entity
        self.assertEqual(
            set(entities),
            {
                "p1-door-d01",
                "p1-door-d02-a",
                "p1-win-w01",
                "p1-conflict",
                "p2-door-d01",
                "p2-win-w02",
            },
        )
        e_d01_a101 = entities["p1-door-d01"]
        e_d02_a101 = entities["p1-door-d02-a"]
        e_w01_a101 = entities["p1-win-w01"]
        e_op_a101 = entities["p1-conflict"]
        e_d01_a102 = entities["p2-door-d01"]
        e_w02_a102 = entities["p2-win-w02"]
        self.assertEqual(e_op_a101["type_code"], "OP")
        self.assertEqual(e_op_a101["category"], "opening")
        self.assertEqual(e_op_a101["evidence"]["class_conflict"], True)
        for entity in entities.values():
            self.assertEqual(entity["source"], "detected")
            self.assertEqual(entity["verification"], "unverified")
            self.assertIsNone(entity["boq_item_id"])
            self.assertEqual(entity["boq_assignment"], "")

        generated = self.post(f"/api/projects/{pid}/boq/generate", {}).json()
        self.assertEqual(generated["created_items"], 5)
        self.assertEqual(generated["assigned"], 6)
        self.assertEqual(generated["removed_items"], 0)
        self.assertEqual(generated["conflicts"], 0)
        self.assertEqual(len(generated["affected_item_ids"]), 5)

        boq, rows = self.boq_rows(pid)
        self.assertEqual(
            [(s["code"], s["title"], s["generated_category"]) for s in boq["sections"]],
            [
                ("D", "Doors", "door"),
                ("W", "Windows", "window"),
                ("X", "Unclassified openings", "opening"),
            ],
        )
        self.assertEqual(set(rows), {"D.01", "D.02", "W.01", "W.02", "X.01"})

        d01 = rows["D.01"]
        self.assertEqual(d01["group_key"], "door|D01|single_swing|")
        self.assertEqual(
            d01["description"],
            "Door, single swing, type D01. Material: to be confirmed. Size: to be confirmed.",
        )
        self.assertEqual(d01["origin"], "generated")
        self.assertEqual(d01["description_source"], "generated")
        self.assertEqual(d01["unit"], "No.")
        self.assertIsNone(d01["rate"])
        self.assertEqual(d01["linked_count"], 2)
        self.assertEqual(d01["confirmed_count"], 0)
        self.assertEqual(d01["pending_count"], 2)
        self.assertEqual(d01["rejected_count"], 0)
        self.assertEqual(d01["effective_quantity"], "2.000")
        self.assertEqual(d01["flags"], ["contains_unverified"])
        self.assertIn("references", d01)

        self.assertEqual(rows["D.02"]["group_key"], "door|D02|single_swing|")
        self.assertEqual(rows["D.02"]["linked_count"], 1)
        self.assertEqual(rows["W.01"]["group_key"], "window|W01|window_assembly|")
        self.assertEqual(
            rows["W.01"]["description"],
            "Window, window assembly, type W01. Material: to be confirmed. Size: to be confirmed.",
        )
        self.assertEqual(rows["W.02"]["group_key"], "window|W02|sliding|")
        self.assertEqual(rows["X.01"]["group_key"], "opening|untagged|unknown|")
        self.assertEqual(
            rows["X.01"]["description"],
            "Unclassified opening, untagged. Material: to be confirmed. Size: to be confirmed.",
        )
        self.assertEqual(rows["X.01"]["linked_count"], 1)

        # ------------------------------------------------------------------
        # 2. Review workspace reads the analysis regions and occurrences.
        # ------------------------------------------------------------------
        review = self.get(f"/api/projects/{pid}/review").json()
        self.assertEqual(
            set(review["queues"]),
            {
                "unverified",
                "possible_duplicates",
                "unclassified",
                "missing_references",
                "conflicting_classifications",
                "unreviewed_regions",
                "empty_cells",
            },
        )
        self.assertEqual(review["counts"]["unverified"], 6)
        self.assertEqual(review["counts"]["possible_duplicates"], 0)
        self.assertIn(e_op_a101["id"], {row["entity_id"] for row in review["queues"]["unclassified"]})
        region_ids = {row["region_id"] for row in review["queues"]["unreviewed_regions"]}
        self.assertEqual(len(region_ids), 4)
        self.assertEqual(review["completion"]["occurrences_total"], 6)
        self.assertEqual(review["completion"]["verified"], 0)
        self.assertEqual(review["completion"]["rejected"], 0)
        self.assertEqual(review["completion"]["unverified"], 6)
        self.assertEqual(review["completion"]["regions_total"], 4)
        self.assertEqual(review["completion"]["regions_reviewed"], 0)
        self.assertEqual(review["completion"]["percent_verified"], 0.0)
        self.assertEqual(review["completion"]["accuracy"]["status"], "unmeasured")
        self.assertTrue(review["completion"]["accuracy"]["reason"])

        first_region = detail1["regions"][0]
        marked = self.post(
            f"/api/analysis/regions/{first_region['id']}",
            {"status": "reviewed", "note": "Checked the plan area"},
        ).json()
        self.assertEqual(marked["status"], "reviewed")
        self.assertEqual(marked["note"], "Checked the plan area")
        self.assertEqual(marked["affected_item_ids"], [])
        review_after = self.get(f"/api/projects/{pid}/review").json()
        self.assertEqual(review_after["completion"]["regions_reviewed"], 1)
        self.assertEqual(review_after["counts"]["unreviewed_regions"], 3)

        # ------------------------------------------------------------------
        # 3. QS edits a description + rate and an adjustment on two rows.
        # ------------------------------------------------------------------
        updated_d01 = self.patch(
            f"/api/items/{d01['id']}",
            {"description": "Fire door D01 (QS)", "rate": "1250.00"},
        ).json()
        self.assertEqual(updated_d01["description"], "Fire door D01 (QS)")
        self.assertEqual(updated_d01["description_source"], "user")
        self.assertEqual(updated_d01["rate"], "1250.00")
        w01_id = rows["W.01"]["id"]
        updated_w01 = self.patch(
            f"/api/items/{w01_id}",
            {"rate": "800.00", "quantity_adjustment": "1.500", "adjustment_reason": "spare"},
        ).json()
        self.assertEqual(updated_w01["rate"], "800.00")
        self.assertEqual(updated_w01["quantity_adjustment"], "1.500")
        self.assertEqual(updated_w01["effective_quantity"], "2.500")
        self.assertEqual(updated_w01["amount"], "2000.00")

        # ------------------------------------------------------------------
        # 4. Corrections: confirm, reject, add manual, reclassify, undo/redo.
        # ------------------------------------------------------------------
        confirmed = self.post(f"/api/entities/{e_d02_a101['id']}/confirm", {}).json()
        self.assertEqual(confirmed["affected_item_ids"], [rows["D.02"]["id"]])
        self.assertEqual(confirmed["updated_entity_ids"], [e_d02_a101["id"]])
        _, rows = self.boq_rows(pid)
        self.assertEqual(rows["D.02"]["confirmed_count"], 1)
        self.assertEqual(rows["D.02"]["pending_count"], 0)
        self.assertEqual(rows["D.02"]["flags"], [])

        rejected = self.post(
            f"/api/entities/{e_d01_a101['id']}/reject",
            {"reason": "Not on the drawing"},
        ).json()
        self.assertEqual(rejected["affected_item_ids"], [d01["id"]])
        _, rows = self.boq_rows(pid)
        self.assertEqual(rows["D.01"]["linked_count"], 1)  # quantity dropped 2 -> 1
        self.assertEqual(rows["D.01"]["pending_count"], 1)
        self.assertEqual(rows["D.01"]["rejected_count"], 1)
        self.assertEqual(rows["D.01"]["effective_quantity"], "1.000")
        # The rejected occurrence keeps its link as evidence.
        rejected_entity = next(
            e
            for e in self.get(f"/api/sheets/{sheet_ids[0]}/entities").json()
            if e["id"] == e_d01_a101["id"]
        )
        self.assertEqual(rejected_entity["verification"], "rejected")
        self.assertEqual(rejected_entity["rejection_reason"], "Not on the drawing")
        self.assertEqual(rejected_entity["boq_item_id"], d01["id"])

        # Add a missing occurrence: manual + verified, auto-placed into D.01.
        manual = self.post(
            f"/api/sheets/{sheet_ids[1]}/entities",
            {
                "entity_type_id": types["D01"]["id"],
                "x": 0.84,
                "y": 0.64,
                "bbox": [0.80, 0.60, 0.88, 0.68],
                "tag": "D01",
                "subtype": "single_swing",
                "verification": "verified",
                "source": "manual",
                "label": "M-D01",
            },
        ).json()
        self.assertEqual(manual["source"], "manual")
        self.assertEqual(manual["verification"], "verified")
        self.assertEqual(manual["boq_assignment"], "auto")
        self.assertEqual(manual["boq_item_id"], d01["id"])
        self.assertEqual(manual["affected_item_ids"], [d01["id"]])
        _, rows = self.boq_rows(pid)
        self.assertEqual(rows["D.01"]["linked_count"], 2)  # quantity increased 1 -> 2
        self.assertEqual(rows["D.01"]["confirmed_count"], 1)
        self.assertEqual(rows["D.01"]["pending_count"], 1)
        self.assertEqual(rows["D.01"]["rejected_count"], 1)
        self.assertEqual(rows["D.01"]["effective_quantity"], "2.000")

        # Reclassify the A102 D01 door as a window: both rows update.
        reclassified = self.patch(
            f"/api/entities/{e_d01_a102['id']}",
            {"entity_type_id": types["W01"]["id"]},
        ).json()
        self.assertEqual(reclassified["category"], "window")
        self.assertEqual(reclassified["type_code"], "W01")
        self.assertEqual(reclassified["boq_assignment"], "auto")
        new_window_row_id = reclassified["boq_item_id"]
        self.assertNotEqual(new_window_row_id, d01["id"])
        self.assertEqual(
            sorted(reclassified["affected_item_ids"]),
            sorted([d01["id"], new_window_row_id]),
        )
        boq, rows = self.boq_rows(pid)
        self.assertEqual(rows["D.01"]["linked_count"], 1)
        self.assertEqual(rows["D.01"]["confirmed_count"], 1)
        self.assertEqual(rows["D.01"]["pending_count"], 0)
        self.assertEqual(rows["D.01"]["rejected_count"], 1)
        self.assertEqual(rows["D.01"]["description"], "Fire door D01 (QS)")
        self.assertEqual(rows["D.01"]["description_source"], "user")
        self.assertEqual(rows["D.01"]["rate"], "1250.00")
        self.assertEqual(rows["D.01"]["flags"], [])
        new_window_row = self.row_by_group(pid, "window|D01|single_swing|")
        self.assertIsNotNone(new_window_row)
        self.assertEqual(new_window_row["id"], new_window_row_id)
        self.assertEqual(new_window_row["code"], "W.03")
        self.assertEqual(new_window_row["linked_count"], 1)
        self.assertEqual(new_window_row["pending_count"], 1)
        self.assertEqual(new_window_row["flags"], ["contains_unverified"])
        self.assertEqual(
            new_window_row["description"],
            "Window, single swing, type D01. Material: to be confirmed. Size: to be confirmed.",
        )
        windows = next(s for s in boq["sections"] if s["generated_category"] == "window")
        self.assertEqual(len(windows["items"]), 3)

        # Undo the reclassify: one step reverts the edit and both rows.
        self.post(f"/api/projects/{pid}/history/undo", {}).json()
        reverted_entity = next(
            e
            for e in self.get(f"/api/sheets/{sheet_ids[1]}/entities").json()
            if e["id"] == e_d01_a102["id"]
        )
        self.assertEqual(reverted_entity["type_code"], "D01")
        self.assertEqual(reverted_entity["category"], "door")
        self.assertEqual(reverted_entity["boq_item_id"], d01["id"])
        self.assertEqual(reverted_entity["boq_assignment"], "auto")
        self.assertIsNone(self.row_by_group(pid, "window|D01|single_swing|"))
        boq, rows = self.boq_rows(pid)
        self.assertEqual(rows["D.01"]["linked_count"], 2)
        self.assertEqual(rows["D.01"]["confirmed_count"], 1)
        self.assertEqual(rows["D.01"]["pending_count"], 1)
        self.assertEqual(rows["D.01"]["rejected_count"], 1)
        self.assertEqual(rows["D.01"]["description"], "Fire door D01 (QS)")
        self.assertEqual(rows["D.01"]["rate"], "1250.00")
        windows = next(s for s in boq["sections"] if s["generated_category"] == "window")
        self.assertEqual(len(windows["items"]), 2)

        # Redo the reclassify: back to the window row.
        self.post(f"/api/projects/{pid}/history/redo", {}).json()
        redone_entity = next(
            e
            for e in self.get(f"/api/sheets/{sheet_ids[1]}/entities").json()
            if e["id"] == e_d01_a102["id"]
        )
        self.assertEqual(redone_entity["type_code"], "W01")
        self.assertEqual(redone_entity["category"], "window")
        redone_window_row = self.row_by_group(pid, "window|D01|single_swing|")
        self.assertIsNotNone(redone_window_row)
        self.assertEqual(redone_window_row["linked_count"], 1)
        self.assertEqual(redone_entity["boq_item_id"], redone_window_row["id"])
        boq, rows = self.boq_rows(pid)
        self.assertEqual(rows["D.01"]["linked_count"], 1)
        self.assertEqual(rows["D.01"]["effective_quantity"], "1.000")

        # ------------------------------------------------------------------
        # 5. Re-run analysis with the same synthetic candidates.
        # ------------------------------------------------------------------
        with self.fake_detection():
            run2 = self.post(
                f"/api/projects/{pid}/analysis/runs",
                {"sheet_ids": sheet_ids, "generate_boq": True},
            ).json()
            finished2 = self.advance_to_end(run2["id"])
        self.assertEqual(finished2["status"], "awaiting_review", finished2)
        detail2 = self.get(f"/api/analysis/runs/{run2['id']}").json()
        by_kind = {}
        for change in detail2["changes"]:
            by_kind.setdefault(change["kind"], []).append(change)
        self.assertEqual(set(by_kind), {"suppressed_rejected", "kept_manual", "unchanged", "class_change"})
        self.assertEqual(len(by_kind["suppressed_rejected"]), 1)
        self.assertEqual(by_kind["suppressed_rejected"][0]["entity_id"], e_d01_a101["id"])
        self.assertEqual(len(by_kind["kept_manual"]), 1)
        self.assertEqual(by_kind["kept_manual"][0]["entity_id"], e_d02_a101["id"])
        self.assertEqual(len(by_kind["unchanged"]), 3)
        self.assertEqual(
            {c["entity_id"] for c in by_kind["unchanged"]},
            {e_w01_a101["id"], e_op_a101["id"], e_w02_a102["id"]},
        )
        self.assertEqual(len(by_kind["class_change"]), 1)
        self.assertEqual(by_kind["class_change"][0]["entity_id"], e_d01_a102["id"])
        self.assertTrue(all(c["status"] == "proposed" for c in detail2["changes"]))
        self.assertNotIn("new", by_kind)
        self.assertNotIn("missing", by_kind)
        # Nothing was auto-created on the re-run: 6 detected + 1 manual only.
        self.assertEqual(
            sum(
                len(self.get(f"/api/sheets/{sheet_id}/entities").json())
                for sheet_id in sheet_ids
            ),
            7,
        )

        boq_before, rows_before = self.boq_rows(pid)
        expected_quantities = {
            code: (row["linked_count"], row["effective_quantity"], row["amount"])
            for code, row in rows_before.items()
        }
        self.assertEqual(rows_before["D.01"]["linked_count"], 1)
        self.assertEqual(rows_before["D.01"]["rejected_count"], 1)
        self.assertEqual(rows_before["W.01"]["effective_quantity"], "2.500")
        self.assertEqual(rows_before["W.01"]["amount"], "2000.00")

        # Applying the unchanged set refreshes evidence only; bill regenerated.
        applied2 = self.post(
            f"/api/analysis/runs/{run2['id']}/apply",
            {"kinds": ["unchanged"], "generate_boq": True},
        ).json()
        self.assertEqual(len(applied2["applied_change_ids"]), 3)
        self.assertEqual(applied2["skipped"], [])
        self.assertEqual(applied2["run"]["status"], "awaiting_review")  # class_change open
        self.assertEqual(applied2["bill_impact"]["generated"], True)
        self.assertEqual(applied2["bill_impact"]["assigned"], 0)
        self.assertEqual(applied2["bill_impact"]["created_items"], 0)
        self.assertEqual(applied2["bill_impact"]["removed_items"], 0)

        boq_after, rows_after = self.boq_rows(pid)
        self.assertEqual(set(rows_after), set(rows_before))
        for code, expected in expected_quantities.items():
            row = rows_after[code]
            self.assertEqual(
                (row["linked_count"], row["effective_quantity"], row["amount"]),
                expected,
                code,
            )
        # Corrections and QS edits survived the re-run and regeneration.
        self.assertEqual(rows_after["D.01"]["description"], "Fire door D01 (QS)")
        self.assertEqual(rows_after["D.01"]["description_source"], "user")
        self.assertEqual(rows_after["D.01"]["rate"], "1250.00")
        self.assertEqual(rows_after["D.01"]["rejected_count"], 1)
        self.assertEqual(rows_after["D.02"]["confirmed_count"], 1)
        self.assertEqual(rows_after["W.01"]["rate"], "800.00")
        self.assertEqual(rows_after["W.01"]["quantity_adjustment"], "1.500")
        entity_state = {
            e["id"]: e
            for sheet_id in sheet_ids
            for e in self.get(f"/api/sheets/{sheet_id}/entities").json()
        }
        self.assertEqual(len(entity_state), 7)
        self.assertEqual(entity_state[e_d01_a101["id"]]["verification"], "rejected")
        self.assertEqual(entity_state[e_d01_a101["id"]]["rejection_reason"], "Not on the drawing")
        self.assertEqual(entity_state[e_d02_a101["id"]]["verification"], "verified")
        self.assertEqual(entity_state[manual["id"]]["verification"], "verified")
        self.assertEqual(entity_state[manual["id"]]["boq_assignment"], "auto")
        self.assertEqual(entity_state[e_d01_a102["id"]]["category"], "window")
        self.assertEqual(
            entity_state[e_d01_a102["id"]]["boq_item_id"],
            redone_window_row["id"],
        )

        # ------------------------------------------------------------------
        # 6. Export: draft formulas recompute to server totals; reviewed refused.
        # ------------------------------------------------------------------
        reviewed = self.client.get(f"/api/projects/{pid}/export.xlsx?mode=reviewed")
        self.assertEqual(reviewed.status_code, 409, reviewed.content)
        refusal = json.loads(reviewed.content)
        self.assertIn("Reviewed export refused", refusal["detail"])
        self.assertTrue(refusal["reasons"])
        self.assertTrue(all(reason in refusal["detail"] for reason in refusal["reasons"]))

        draft = self.client.get(f"/api/projects/{pid}/export.xlsx")
        self.assertEqual(draft.status_code, 200, draft.content)
        self.assertIn(
            "spreadsheetml.sheet", draft["Content-Type"]
        )
        self.assertEqual(Decimal(boq_after["total"]), Decimal("3250.00"))
        workbook = load_workbook(io.BytesIO(draft.content), data_only=False)
        self.assertIn("DRAFT", workbook["BOQ"]["A1"].value)
        if ExcelCompiler is not None:
            tmp_dir = tempfile.mkdtemp(prefix="grandee-workflow-export-")
            try:
                path = f"{tmp_dir}/workflow.xlsx"
                with open(path, "wb") as handle:
                    handle.write(draft.content)
                compiler = ExcelCompiler(filename=path)
                boq_sheet = workbook["BOQ"]
                found = {}
                total_row = None
                for row in range(1, boq_sheet.max_row + 1):
                    code = boq_sheet.cell(row=row, column=1).value
                    if code in rows_after:
                        found[code] = row
                    if boq_sheet.cell(row=row, column=2).value == "TOTAL":
                        total_row = row
                self.assertEqual(set(found), set(rows_after))
                self.assertIsNotNone(total_row)
                for code, row_index in found.items():
                    row = rows_after[code]
                    quantity = compiler.evaluate(f"BOQ!D{row_index}")
                    self.assertAlmostEqual(
                        float(quantity),
                        float(row["effective_quantity"]),
                        places=6,
                        msg=code,
                    )
                    amount = compiler.evaluate(f"BOQ!F{row_index}")
                    if row["amount"] is None:
                        self.assertIn(amount, ("", None), code)
                    else:
                        self.assertEqual(
                            Decimal(str(amount)).quantize(Decimal("0.01")),
                            Decimal(row["amount"]),
                            code,
                        )
                excel_total = Decimal(str(compiler.evaluate(f"BOQ!F{total_row}"))).quantize(
                    Decimal("0.01")
                )
                self.assertEqual(excel_total, Decimal(boq_after["total"]))
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)


class SheetExclusionContractTests(WorkflowBase):
    def test_sheet_exclusion_flag_returns_affected_rows_and_validates(self):
        project = self.create_project("Sheet exclusion")
        pid = project["id"]
        drawing = self.upload_blank(pid, pages=1)
        sheet_id = drawing["sheets"][0]["id"]
        entity = self.mark(sheet_id, "D01", 0.5, 0.5, tag="D01", subtype="single_swing")
        section = self.post(f"/api/projects/{pid}/sections", {"title": "Doors"}).json()
        item = self.create_item(section["id"], code="D.01", description="Door D01")
        link = self.post(f"/api/items/{item['id']}/links", {"entity_ids": [entity["id"]]})
        self.assertEqual(link.status_code, 200, link.content)

        excluded = self.patch(
            f"/api/sheets/{sheet_id}", {"counts_toward_quantities": False}
        ).json()
        self.assertFalse(excluded["counts_toward_quantities"])
        self.assertEqual(excluded["affected_item_ids"], [item["id"]])

        # Re-patching the same value does not move any row.
        unchanged = self.patch(
            f"/api/sheets/{sheet_id}", {"counts_toward_quantities": False}
        ).json()
        self.assertEqual(unchanged["affected_item_ids"], [])

        bad = self.json_patch(f"/api/sheets/{sheet_id}", {"counts_toward_quantities": None})
        self.assertEqual(bad.status_code, 400, bad.content)

        # A sheet excluded from quantities is not picked up by generation.
        unlinked = self.mark(sheet_id, "D01", 0.7, 0.7, tag="D02", subtype="single_swing")
        generated = self.post(f"/api/projects/{pid}/boq/generate", {}).json()
        self.assertEqual(generated["assigned"], 0)
        self.assertEqual(generated["created_items"], 0)
        refreshed = next(
            e
            for e in self.get(f"/api/sheets/{sheet_id}/entities").json()
            if e["id"] == unlinked["id"]
        )
        self.assertIsNone(refreshed["boq_item_id"])


SIMILARITY_MEDIA = tempfile.mkdtemp(prefix="grandee-workflow-similarity-")
SIMILARITY_PDF, _SIMILARITY_TRUTH = build_symbol_set()


# Removed when the test process exits, not in tearDownModule: parallel test
# workers are forked from one process and share this directory, so a worker that
# finishes first must not delete it under the others.
atexit.register(shutil.rmtree, SIMILARITY_MEDIA, ignore_errors=True)


@override_settings(
    MEDIA_ROOT=SIMILARITY_MEDIA,
    GRANDEE_SIMILARITY_CACHE_DIR=SIMILARITY_MEDIA + "/cache",
)
class FindSimilarToGenerationTests(WorkflowBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        runtime.reset_caches()

    def test_accepted_match_flows_through_generation_grouping(self):
        project = self.create_project("Find similar seam")
        pid = project["id"]
        upload = SimpleUploadedFile("symbols.pdf", SIMILARITY_PDF, content_type="application/pdf")
        response = self.client.post(
            f"/api/projects/{pid}/drawings", {"file": upload, "title": "Plans"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        sheets = response.json()["sheets"]
        types = self.entity_types()

        template = self.post(
            f"/api/projects/{pid}/symbol-templates",
            {
                "source_kind": "rectangle",
                "sheet_id": sheets[0]["id"],
                "bbox": _SIMILARITY_TRUTH[1][0]["bbox"],
                "category": "door",
                "entity_type_id": types["D01"]["id"],
            },
        ).json()
        self.assertIsNone(template.get("boq_item_id"))

        search = self.post(
            f"/api/symbol-templates/{template['id']}/searches",
            {"scope": "sheet", "sheet_id": sheets[0]["id"]},
        ).json()
        steps = 0
        while search["status"] == "running":
            search = self.post(
                f"/api/similarity-searches/{search['id']}/advance", {"budget_s": 0.5}
            ).json()
            steps += 1
            self.assertLess(steps, 20)
        visible = [
            m
            for m in search["matches"]
            if m["score"] >= 0.6
            and m["status"] == "proposed"
            and m["kind"] in ("new", "example", "existing")
            and "different_tag" not in m.get("flags", [])
        ]
        self.assertTrue(visible)
        accepted = self.post(
            f"/api/similarity-searches/{search['id']}/decisions",
            {"match_ids": [m["id"] for m in visible], "action": "accept"},
        ).json()
        created_ids = accepted["created_entity_ids"]
        self.assertEqual(len(created_ids), len(visible))

        # Accepted occurrences start unassigned (no bill row chosen).
        sheet_entities = self.get(f"/api/sheets/{sheets[0]['id']}/entities").json()
        by_id = {e["id"]: e for e in sheet_entities}
        for entity_id in created_ids:
            entity = by_id[entity_id]
            self.assertEqual(entity["source"], "detected")
            self.assertEqual(entity["verification"], "verified")
            self.assertEqual(entity["category"], "door")
            self.assertIsNone(entity["boq_item_id"])
            self.assertEqual(entity["boq_assignment"], "")

        # Generation groups the accepted occurrences into a generated door row.
        generated = self.post(f"/api/projects/{pid}/boq/generate", {}).json()
        self.assertEqual(generated["assigned"], len(created_ids))
        self.assertGreaterEqual(generated["created_items"], 1)
        row = self.row_by_group(pid, "door|untagged|unknown|")
        self.assertIsNotNone(row)
        self.assertEqual(row["origin"], "generated")
        self.assertEqual(row["code"], "D.01")
        self.assertEqual(row["linked_count"], len(created_ids))
        self.assertEqual(row["confirmed_count"], len(created_ids))
        self.assertEqual(row["pending_count"], 0)
        self.assertEqual(row["flags"], [])
        self.assertEqual(
            row["description"],
            "Door, untagged. Material: to be confirmed. Size: to be confirmed.",
        )
        for entity_id in created_ids:
            entity = next(
                e
                for e in self.get(f"/api/sheets/{sheets[0]['id']}/entities").json()
                if e["id"] == entity_id
            )
            self.assertEqual(entity["boq_item_id"], row["id"])
            self.assertEqual(entity["boq_assignment"], "auto")
