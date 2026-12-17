"""Day 3.5 integrity regressions (F-01, F-03, F-04, F-11).

Each test names the audit finding it guards. These tests run against the
installed SQLite test database and isolated test media.
"""
from __future__ import annotations

import io
import json
import shutil
import tempfile
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from openpyxl import load_workbook

from core.models import BOQItem, Entity, EntityType, HistoryEntry, Project, Sheet
from core.services import history as history_service
from core.tests.base import GrandeeAPITestCase, blank_pdf

try:  # Test-only dependency from requirements-dev.txt.
    from pycel import ExcelCompiler
except ImportError:  # pragma: no cover
    ExcelCompiler = None


class IntegrityBase(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project("Integrity")
        self.pid = self.project["id"]
        self.drawing = self.upload_sample(self.pid)
        self.sheets = self.drawing["sheets"]
        self.section = self.json_post(
            f"/api/projects/{self.pid}/sections", {"code": "1", "title": "Openings"}
        ).json()
        self.doors = self.create_item(
            self.section["id"], code="D.01", description="Door D01", rate="85000"
        )
        self.windows = self.create_item(
            self.section["id"], code="W.01", description="Window W01", rate="75000"
        )
        self.types = self.entity_types()

    def mark(self, sheet_id, code, x, y, **extra):
        payload = {"entity_type_id": self.types[code]["id"], "x": x, "y": y, **extra}
        response = self.json_post(f"/api/sheets/{sheet_id}/entities", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def link(self, item_id, entity_ids):
        response = self.json_post(
            f"/api/items/{item_id}/links", {"entity_ids": [e if isinstance(e, str) else e["id"] for e in entity_ids]}
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def row(self, code):
        boq = self.boq(self.pid)
        for section in boq["sections"]:
            for item in section["items"]:
                if item["code"] == code:
                    return item
        self.fail(f"row {code} not found")

    def breakdown(self, item_id):
        response = self.client.get(f"/api/boq/items/{item_id}/breakdown")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def upload_blank_titled(self, title, filename="plan.pdf", pages=1):
        upload = SimpleUploadedFile(filename, blank_pdf(pages), content_type="application/pdf")
        response = self.client.post(
            f"/api/projects/{self.pid}/drawings", {"file": upload, "title": title}
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def export_workbook(self, mode="draft"):
        response = self.client.get(f"/api/projects/{self.pid}/export.xlsx?mode={mode}")
        self.assertEqual(response.status_code, 200, response.content)
        return response.content

    def recalculate(self, content):
        if ExcelCompiler is None:
            self.skipTest("pycel is not installed (pip install -r requirements-dev.txt)")
        directory = tempfile.mkdtemp(prefix="grandee-integrity-xlsx-")
        self.addCleanup(shutil.rmtree, directory, True)
        path = f"{directory}/boq.xlsx"
        with open(path, "wb") as handle:
            handle.write(content)
        return load_workbook(path), ExcelCompiler(filename=path)


class CountEligibilityTests(IntegrityBase):
    """F-01: excluded sheets, rejected and duplicate occurrences never count."""

    def setUp(self):
        super().setUp()
        self.third = self.upload_blank_titled("Revision B", "revision-b.pdf")
        self.excluded_sheet = self.third["sheets"][0]
        self.doors_eligible = [
            self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2, verification="verified"),
            self.mark(self.sheets[1]["id"], "D01", 0.3, 0.2, verification="verified"),
        ]
        self.windows_eligible = [
            self.mark(self.sheets[0]["id"], "W01", 0.4, 0.6, verification="verified"),
            self.mark(self.sheets[1]["id"], "W01", 0.5, 0.6, verification="verified"),
        ]
        self.link(self.doors["id"], self.doors_eligible)
        self.link(self.windows["id"], self.windows_eligible)

    def test_excluded_sheet_occurrence_is_evidence_only_everywhere(self):
        excluded_door = self.mark(
            self.excluded_sheet["id"], "D01", 0.6, 0.2, verification="unverified"
        )
        self.link(self.doors["id"], [excluded_door])
        response = self.json_patch(
            f"/api/sheets/{self.excluded_sheet['id']}",
            {"counts_toward_quantities": False},
        )
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertIn(self.doors["id"], payload["affected_item_ids"])
        self.assertEqual(len(payload["affected_items"]), 1)
        self.assertEqual(payload["affected_items"][0]["effective_before"], "3.000")
        self.assertEqual(payload["affected_items"][0]["effective_after"], "2.000")

        # API / DB totals: only the two eligible sheets count.
        boq = self.boq(self.pid)
        self.assertEqual(Decimal(boq["total"]), Decimal("320000.00"))
        door_row = self.row("D.01")
        self.assertEqual(door_row["linked_count"], 2)
        self.assertEqual(door_row["effective_quantity"], "2.000")
        self.assertEqual(door_row["excluded_count"], 1)
        item = BOQItem.objects.get(id=self.doors["id"])
        self.assertEqual(item.linked_count, 2)
        self.assertEqual(item.effective_quantity, Decimal("2.000"))

        # Summary lists the excluded occurrence separately.
        summary = self.client.get(f"/api/items/{self.doors['id']}/summary").json()
        self.assertEqual(summary["linked_count"], 2)
        self.assertEqual(summary["excluded_count"], 1)
        self.assertIn(excluded_door["id"], summary["excluded_entity_ids"])

        # Breakdown keeps the evidence with an explicit marker but never
        # counts it in totals, floor, drawing or grid aggregates.
        breakdown = self.breakdown(self.doors["id"])
        self.assertEqual(breakdown["linked_count"], 2)
        self.assertEqual(breakdown["effective_quantity"], "2.000")
        self.assertEqual([row["id"] for row in breakdown["excluded"]], [excluded_door["id"]])
        excluded_row = next(
            row for row in breakdown["by_drawing"] if row["sheet_id"] == self.excluded_sheet["id"]
        )
        self.assertFalse(excluded_row["counts_toward_quantities"])
        self.assertEqual((excluded_row["confirmed"], excluded_row["pending"], excluded_row["total"]), (0, 0, 0))
        self.assertEqual(excluded_row["excluded"], 1)
        self.assertEqual(sum(row["total"] for row in breakdown["by_drawing"]), 2)

        # Workbook formulas (recalculated independently by pycel) exclude it.
        content = self.export_workbook()
        workbook, compiler = self.recalculate(content)
        boq_sheet = workbook["BOQ"]
        row_index = next(
            row for row in range(1, boq_sheet.max_row + 1)
            if boq_sheet.cell(row=row, column=1).value == "D.01"
        )
        self.assertEqual(Decimal(str(compiler.evaluate(f"BOQ!D{row_index}"))), Decimal("2"))
        self.assertEqual(Decimal(str(compiler.evaluate(f"BOQ!G{row_index}"))), Decimal("2"))
        self.assertEqual(Decimal(str(compiler.evaluate(f"BOQ!F{row_index}"))), Decimal("170000"))
        refs = workbook["References"]
        headers = [refs.cell(row=1, column=col).value for col in range(1, 34)]
        entity_col = headers.index("Entity ID") + 1
        counts_col = headers.index("Counts in quantity") + 1
        sheet_counts_col = headers.index("Sheet counts toward quantities") + 1
        excluded_ref = next(
            row for row in range(2, refs.max_row + 1)
            if refs.cell(row=row, column=entity_col).value == excluded_door["id"]
        )
        self.assertEqual(refs.cell(row=excluded_ref, column=sheet_counts_col).value, "No")
        self.assertEqual(refs.cell(row=excluded_ref, column=counts_col).value, "No")

        # Reviewed export: the excluded unverified door does not block it.
        for entity in self.doors_eligible + self.windows_eligible:
            self.assertEqual(
                self.json_patch(f"/api/entities/{entity['id']}", {"verification": "verified"}).status_code,
                200,
            )
        for item in (self.doors, self.windows):
            self.assertEqual(self.client.post(f"/api/items/{item['id']}/verify").status_code, 200)
        reviewed = self.client.get(f"/api/projects/{self.pid}/export.xlsx?mode=reviewed")
        self.assertEqual(reviewed.status_code, 200, reviewed.content)

    def test_duplicate_occurrence_never_counts(self):
        duplicate = self.mark(self.sheets[0]["id"], "D01", 0.7, 0.2)
        self.link(self.doors["id"], [duplicate])
        Entity.objects.filter(id=duplicate["id"]).update(duplicate_of_id=self.doors_eligible[0]["id"])
        self.assertEqual(self.row("D.01")["linked_count"], 2)
        self.assertEqual(self.breakdown(self.doors["id"])["linked_count"], 2)

    def test_place_entity_does_not_auto_link_on_excluded_sheet(self):
        # Generated sections must exist for the add-missing auto-placement path.
        self.json_post(f"/api/projects/{self.pid}/boq/generate", {})
        self.json_patch(
            f"/api/sheets/{self.excluded_sheet['id']}", {"counts_toward_quantities": False}
        )
        created = self.mark(self.excluded_sheet["id"], "D01", 0.1, 0.1, tag="D99")
        self.assertIsNone(created["boq_item_id"])
        self.assertEqual(created["boq_assignment"], "")

    def test_sheet_scope_preview_flags_manual_override_and_invalidates_approval(self):
        self.json_patch(
            f"/api/items/{self.doors['id']}",
            {"override_quantity": "5", "override_reason": "Schedule count"},
        )
        self.assertEqual(self.client.post(f"/api/items/{self.doors['id']}/verify").status_code, 200)
        preview = self.client.get(
            f"/api/sheets/{self.sheets[0]['id']}/scope-preview?counts_toward_quantities=false"
        )
        self.assertEqual(preview.status_code, 200, preview.content)
        data = preview.json()
        row = next(r for r in data["items"] if r["item_id"] == self.doors["id"])
        self.assertTrue(row["overridden"])
        self.assertEqual(row["effective_before"], "5.000")
        self.assertEqual(row["effective_after"], "5.000")
        self.assertTrue(row["will_invalidate_verification"])

        response = self.json_patch(
            f"/api/sheets/{self.sheets[0]['id']}", {"counts_toward_quantities": False}
        )
        self.assertEqual(response.status_code, 200, response.content)
        item = BOQItem.objects.get(id=self.doors["id"])
        self.assertIn("override_scope_changed", item.flags)
        self.assertIsNone(item.verified_at)
        self.assertEqual(item.verification_state, "unverified")


class AcceptanceCaseTests(IntegrityBase):
    """Prompt 1 acceptance case: NGN 640,000 -> 725,000 -> 640,000."""

    def test_acceptance_case(self):
        # Two eligible sheets, 2 D01 at 85,000 and 2 W01 at 75,000 on each.
        for sheet in self.sheets:
            doors = [self.mark(sheet["id"], "D01", 0.2, 0.2), self.mark(sheet["id"], "D01", 0.3, 0.2)]
            windows = [self.mark(sheet["id"], "W01", 0.4, 0.6), self.mark(sheet["id"], "W01", 0.5, 0.6)]
            self.link(self.doors["id"], doors)
            self.link(self.windows["id"], windows)
        boq = self.boq(self.pid)
        self.assertEqual(Decimal(boq["total"]), Decimal("640000.00"))
        self.assertEqual(self.row("D.01")["linked_count"], 4)
        self.assertEqual(self.row("W.01")["linked_count"], 4)

        # One unverified door on an excluded revision.
        revision = self.upload_blank_titled("Revision B", "rev-b.pdf")
        revision_sheet = revision["sheets"][0]
        extra = self.mark(revision_sheet["id"], "D01", 0.6, 0.2)
        self.link(self.doors["id"], [extra])
        self.json_patch(
            f"/api/sheets/{revision_sheet['id']}", {"counts_toward_quantities": False}
        )
        # Still 4 counted doors and NGN 640,000 in UI/DB/API/Excel.
        boq = self.boq(self.pid)
        self.assertEqual(Decimal(boq["total"]), Decimal("640000.00"))
        self.assertEqual(self.row("D.01")["linked_count"], 4)
        self.assertEqual(BOQItem.objects.get(id=self.doors["id"]).linked_count, 4)
        content = self.export_workbook()
        workbook, compiler = self.recalculate(content)
        boq_sheet = workbook["BOQ"]
        total_row = next(
            row for row in range(1, boq_sheet.max_row + 1)
            if boq_sheet.cell(row=row, column=2).value == "TOTAL"
        )
        self.assertEqual(Decimal(str(compiler.evaluate(f"BOQ!F{total_row}"))), Decimal("640000"))

        # Include the revision: 5 doors -> NGN 725,000 draft, reviewed blocked.
        self.json_patch(
            f"/api/sheets/{revision_sheet['id']}", {"counts_toward_quantities": True}
        )
        boq = self.boq(self.pid)
        self.assertEqual(Decimal(boq["total"]), Decimal("725000.00"))
        self.assertEqual(self.row("D.01")["linked_count"], 5)
        draft = self.export_workbook("draft")
        workbook, compiler = self.recalculate(draft)
        boq_sheet = workbook["BOQ"]
        total_row = next(
            row for row in range(1, boq_sheet.max_row + 1)
            if boq_sheet.cell(row=row, column=2).value == "TOTAL"
        )
        self.assertEqual(Decimal(str(compiler.evaluate(f"BOQ!F{total_row}"))), Decimal("725000"))
        blocked = self.client.get(f"/api/projects/{self.pid}/export.xlsx?mode=reviewed")
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("unverified", blocked.json()["detail"].lower())

        # Exclude again, reapprove affected rows: NGN 640,000 reviewed.
        self.json_patch(
            f"/api/sheets/{revision_sheet['id']}", {"counts_toward_quantities": False}
        )
        self.assertEqual(Decimal(self.boq(self.pid)["total"]), Decimal("640000.00"))
        all_entities = list(
            Entity.objects.filter(
                sheet__drawing__project_id=self.pid, sheet__counts_toward_quantities=True
            )
        )
        for entity in all_entities:
            self.assertEqual(
                self.json_patch(f"/api/entities/{entity.id}", {"verification": "verified"}).status_code,
                200,
            )
        for item in (self.doors, self.windows):
            self.assertEqual(self.client.post(f"/api/items/{item['id']}/verify").status_code, 200)
        reviewed = self.client.get(f"/api/projects/{self.pid}/export.xlsx?mode=reviewed")
        self.assertEqual(reviewed.status_code, 200, reviewed.content)
        workbook, compiler = self.recalculate(reviewed.content)
        boq_sheet = workbook["BOQ"]
        total_row = next(
            row for row in range(1, boq_sheet.max_row + 1)
            if boq_sheet.cell(row=row, column=2).value == "TOTAL"
        )
        self.assertEqual(Decimal(str(compiler.evaluate(f"BOQ!F{total_row}"))), Decimal("640000"))


class ConflictResolutionTests(IntegrityBase):
    """F-03: immutable evidence, explicit persisted resolution, live siblings."""

    def _conflict_entity(self):
        entity = self.mark(self.sheets[0]["id"], "OP", 0.2, 0.2, source="detected")
        Entity.objects.filter(id=entity["id"]).update(
            evidence={
                "detector": "G",
                "method": "ensemble",
                "raw_score": 0.9,
                "class_conflict": True,
                "run_id": "run-1",
                "candidate_id": "cand-1",
            }
        )
        self.link(self.doors["id"], [entity])
        return entity

    def test_class_conflict_resolution_unblocks_reviewed_export_and_new_evidence_reopens(self):
        entity = self._conflict_entity()
        # Resolve by explicit reclassification, then confirm and verify.
        reclassified = self.json_patch(
            f"/api/entities/{entity['id']}",
            {"entity_type_id": self.types["D01"]["id"], "verification": "verified"},
        )
        self.assertEqual(reclassified.status_code, 200, reclassified.content)
        body = reclassified.json()
        self.assertTrue(body["conflict_resolution"]["resolved"])
        self.assertEqual(body["conflict_resolution"]["evidence_version"], "cand-1@run-1")
        # Original detection evidence is unchanged.
        self.assertTrue(body["evidence"]["class_conflict"])
        self.assertEqual(body["evidence"]["candidate_id"], "cand-1")
        self.assertEqual(self.client.post(f"/api/items/{self.doors['id']}/verify").status_code, 200)
        self.assertEqual(self.client.post(f"/api/items/{self.windows['id']}/verify").status_code, 200)
        reviewed = self.client.get(f"/api/projects/{self.pid}/export.xlsx?mode=reviewed")
        self.assertEqual(reviewed.status_code, 200, reviewed.content)

        # New conflicting evidence with a new version reopens review.
        stored = Entity.objects.get(id=entity["id"])
        stored.latest_evidence = {
            "detector": "G",
            "class_conflict": True,
            "run_id": "run-2",
            "candidate_id": "cand-2",
        }
        stored.save(update_fields=["latest_evidence", "updated_at"])
        blocked = self.client.get(f"/api/projects/{self.pid}/export.xlsx?mode=reviewed")
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("conflict", blocked.json()["detail"].lower())
        self.assertIn("D01", blocked.json()["detail"])
        self.assertIn("on", blocked.json()["detail"])

        # Confirming the new evidence version resolves it again.
        confirmed = self.json_post(f"/api/entities/{entity['id']}/confirm", {})
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        self.assertEqual(self.client.post(f"/api/items/{self.doors['id']}/verify").status_code, 200)
        self.assertEqual(self.client.post(f"/api/items/{self.windows['id']}/verify").status_code, 200)
        reviewed = self.client.get(f"/api/projects/{self.pid}/export.xlsx?mode=reviewed")
        self.assertEqual(reviewed.status_code, 200, reviewed.content)

    def test_empty_rejected_sibling_does_not_poison_active_row(self):
        timber = self.mark(
            self.sheets[0]["id"], "D01", 0.2, 0.2, tag="D01", subtype="single_swing",
            attributes={"material": {"value": "timber", "confirmed": True, "source": "user"}},
        )
        steel = self.mark(
            self.sheets[0]["id"], "D01", 0.4, 0.2, tag="D01", subtype="single_swing",
            attributes={"material": {"value": "steel", "confirmed": True, "source": "user"}},
        )
        first = self.json_post(f"/api/projects/{self.pid}/boq/generate", {})
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(first.json()["conflicts"], 2)
        # Reject the steel candidate; its generated row is kept as empty evidence.
        self.assertEqual(self.json_post(f"/api/entities/{steel['id']}/reject", {}).status_code, 200)
        second = self.json_post(f"/api/projects/{self.pid}/boq/generate", {})
        self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(second.json()["conflicts"], 0)
        generated = [
            row
            for section in self.boq(self.pid)["sections"]
            for row in section["items"]
            if row["origin"] == "generated"
        ]
        timber_row = next(row for row in generated if row["linked_count"] == 1)
        self.assertNotIn("conflicting_specification", timber_row["flags"])
        steel_row = next(row for row in generated if row["linked_count"] == 0)
        self.assertIn("empty", steel_row["flags"])
        self.assertNotIn("conflicting_specification", steel_row["flags"])
        self.assertTrue(timber["id"] and steel["id"])


class BulkAndNegativeQuantityTests(IntegrityBase):
    """F-04: mixed bulk rejection, non-negative quantities, stale versions."""

    def test_cross_project_bulk_edit_rejected_without_writing(self):
        local = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        other_project = self.create_project("Other")
        other_drawing = self.upload_blank(other_project["id"], pages=1)
        other = self.mark(other_drawing["sheets"][0]["id"], "D01", 0.2, 0.2)
        response = self.json_post(
            "/api/entities/bulk",
            {"entity_ids": [local["id"], other["id"]], "action": "confirm"},
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("same project", response.json()["detail"])
        self.assertEqual(Entity.objects.get(id=local["id"]).verification, "unverified")
        self.assertEqual(Entity.objects.get(id=other["id"]).verification, "unverified")

    def test_negative_final_quantity_is_blocked_on_every_path(self):
        a = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        b = self.mark(self.sheets[1]["id"], "D01", 0.3, 0.2)
        self.link(self.doors["id"], [a, b])
        response = self.json_patch(
            f"/api/items/{self.doors['id']}",
            {"quantity_adjustment": "-2", "adjustment_reason": "allowance"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["effective_quantity"], "0.000")

        # Delete, reject and unlink all refuse with an explanation.
        delete = self.client.delete(f"/api/entities/{a['id']}")
        self.assertEqual(delete.status_code, 409, delete.content)
        self.assertIn("negative quantity", delete.json()["detail"])
        reject = self.json_post(f"/api/entities/{a['id']}/reject", {})
        self.assertEqual(reject.status_code, 409, reject.content)
        unlink = self.json_post(
            f"/api/items/{self.doors['id']}/unlink", {"entity_ids": [a["id"]]}
        )
        self.assertEqual(unlink.status_code, 409, unlink.content)
        # Excluding a sheet with linked occurrences would also go negative.
        exclude = self.json_patch(
            f"/api/sheets/{self.sheets[1]['id']}", {"counts_toward_quantities": False}
        )
        self.assertEqual(exclude.status_code, 409, exclude.content)
        self.assertTrue(Sheet.objects.get(id=self.sheets[1]["id"]).counts_toward_quantities)
        item = BOQItem.objects.get(id=self.doors["id"])
        self.assertEqual(item.linked_count, 2)
        self.assertEqual(item.effective_quantity, Decimal("0.000"))
        self.assertEqual(Entity.objects.get(id=a["id"]).verification, "unverified")

    def test_undo_refuses_to_create_negative_quantity(self):
        a = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        b = self.mark(self.sheets[1]["id"], "D01", 0.3, 0.2)
        self.link(self.doors["id"], [a, b])
        self.json_patch(
            f"/api/items/{self.doors['id']}",
            {"quantity_adjustment": "-2", "adjustment_reason": "allowance"},
        )
        # Simulate a newer history entry whose undo would remove both links.
        project_obj = Project.objects.get(id=self.pid)
        item_obj = BOQItem.objects.get(id=self.doors["id"])
        with history_service.group():
            for entity_id in (a["id"], b["id"]):
                entity = Entity.objects.get(id=entity_id)
                after = history_service.entity_snapshot(entity)
                before = {**after, "boq_item_id": None, "boq_assignment": ""}
                history_service.record(
                    project_obj, "bill.link", entity_before=before, entity_after=after
                )
        response = self.client.post(f"/api/projects/{self.pid}/history/undo")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertIn("negative", response.json()["detail"].lower())
        item_obj.refresh_from_db()
        self.assertEqual(item_obj.linked_count, 2)
        self.assertEqual(item_obj.effective_quantity, Decimal("0.000"))

    def test_stale_updated_at_returns_409(self):
        item = BOQItem.objects.get(id=self.doors["id"])
        stale = item.updated_at.isoformat()
        first = self.json_patch(
            f"/api/items/{self.doors['id']}", {"description": "First tab", "updated_at": stale}
        )
        self.assertEqual(first.status_code, 200, first.content)
        second = self.json_patch(
            f"/api/items/{self.doors['id']}", {"description": "Second tab", "updated_at": stale}
        )
        self.assertEqual(second.status_code, 409, second.content)
        self.assertIn("changed since it was loaded", second.json()["detail"])
        self.assertEqual(BOQItem.objects.get(id=self.doors["id"]).description, "First tab")
        fresh = second.json()["detail"]
        self.assertIn("current updated_at", fresh)

        entity = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        stale_entity = entity["updated_at"]
        self.assertEqual(
            self.json_patch(f"/api/entities/{entity['id']}", {"tag": "D01"}).status_code, 200
        )
        stale = self.json_patch(
            f"/api/entities/{entity['id']}", {"tag": "D02", "updated_at": stale_entity}
        )
        self.assertEqual(stale.status_code, 409, stale.content)

        sheet = self.sheets[0]
        stale_sheet = sheet["updated_at"]
        self.assertEqual(
            self.json_patch(f"/api/sheets/{sheet['id']}", {"floor": "Ground"}).status_code, 200
        )
        stale = self.json_patch(
            f"/api/sheets/{sheet['id']}", {"floor": "First", "updated_at": stale_sheet}
        )
        self.assertEqual(stale.status_code, 409, stale.content)

    def test_repeated_bill_generation_is_idempotent(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2, tag="D01", subtype="single_swing")
        first = self.json_post(f"/api/projects/{self.pid}/boq/generate", {}).json()
        self.assertEqual(first["created_items"], 1)
        counts = (
            BOQItem.objects.filter(section__project_id=self.pid).count(),
            Sheet.objects.filter(drawing__project_id=self.pid).count(),
        )
        second = self.json_post(f"/api/projects/{self.pid}/boq/generate", {}).json()
        self.assertEqual(second["created_items"], 0)
        self.assertEqual(second["assigned"], 0)
        self.assertEqual(
            BOQItem.objects.filter(section__project_id=self.pid).count(), counts[0]
        )
        self.assertEqual(
            Entity.objects.get(id=door["id"]).boq_item_id,
            BOQItem.objects.get(section__generated_category="door").id,
        )


class ExportHygieneTests(IntegrityBase):
    """F-11: currency headers, literal text, full evidence range, sheet keys."""

    def test_export_currency_literals_control_chars_range_and_sheet_disambiguation(self):
        self.assertEqual(
            self.json_patch(f"/api/projects/{self.pid}", {"currency": "USD"}).status_code, 200
        )
        patched = self.json_patch(
            f"/api/items/{self.doors['id']}",
            {"code": "1.1", "description": "=1+1\x07", "rate": "12345678901234.56"},
        )
        self.assertEqual(patched.status_code, 200, patched.content)
        item = patched.json()
        drawing_a = self.upload_blank_titled("Block A", "block-a.pdf")
        drawing_b = self.upload_blank_titled("Block B", "block-b.pdf")
        for drawing, name in ((drawing_a, "A101"), (drawing_b, "A101")):
            sheet = drawing["sheets"][0]
            self.json_patch(
                f"/api/sheets/{sheet['id']}",
                {"sheet_number": name, "title": "Plan", "revision": "01"},
            )
            marker = self.mark(sheet["id"], "D01", 0.2, 0.2)
            self.link(item["id"], [marker])

        response = self.client.get(f"/api/projects/{self.pid}/export.xlsx")
        self.assertEqual(response.status_code, 200, response.content)
        workbook = load_workbook(io.BytesIO(response.content), data_only=False)
        boq = workbook["BOQ"]
        headers = [boq.cell(row=10, column=col).value for col in range(1, 20)]
        self.assertIn("Rate (USD)", headers)
        self.assertIn("Amount (USD)", headers)
        self.assertNotIn("Rate (NGN)", headers)
        row = next(
            row for row in range(1, boq.max_row + 1)
            if boq.cell(row=row, column=1).value == "1.1"
        )
        description = boq.cell(row=row, column=2)
        self.assertEqual(description.value, "=1+1")
        self.assertEqual(description.data_type, "s")
        self.assertTrue(description.quotePrefix)
        self.assertTrue(str(boq.cell(row=row, column=12).value).startswith("References!A2:"))
        self.assertTrue(str(boq.cell(row=row, column=12).value).endswith("AG3"))
        sheet_counts = boq.cell(row=row, column=11).value
        self.assertIn("Block A · A101 · Plan · Rev 01", sheet_counts)
        self.assertIn("Block B · A101 · Plan · Rev 01", sheet_counts)
        # The rate cell matches the stored Decimal (no export-side float()).
        stored_rate = BOQItem.objects.get(id=item["id"]).rate
        self.assertEqual(Decimal(str(boq.cell(row=row, column=5).value)), stored_rate)
