"""Day 5 / Stage 4E completion: explicit plan–schedule association, column
mapping with description and field confirmation, non-count discrepancies and
decision history. Acceptance tests 9 and 10.
"""
from __future__ import annotations

from django.test import override_settings

from core.models import DimensionAssociation, DimensionEvidence, Entity, ScheduleIssue, ScheduleRecord, Sheet
from core.services import schedule_extraction
from core.tests.test_schedule_reconciliation import ReconciliationBase


@override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=True, GRANDEE_ENABLE_TYPED_BOQ_LINKS=True, GRANDEE_ENABLE_DIMENSIONS=True)
class Day5ScheduleTests(ReconciliationBase):
    def issues(self, pair_payload, kind=None):
        rows = [row for row in pair_payload["issues"] if row["active"]]
        return [row for row in rows if kind is None or row["kind"] == kind]

    def test_acceptance_9_plan_12_doors_vs_schedule_11(self):
        item = self.make_item()
        plan = self.make_sheet("Ground Floor", sheet_number="A-101")
        self.make_occurrences(plan, ["D01"] * 12, item=item, verified=True)
        schedule_sheet = self.make_sheet("Schedules", sheet_number="A-601")
        run = self.make_schedule_run(schedule_sheet, [{"mark": "D01", "qty": 11, "width": "900", "height": "2100", "units": "mm", "material": "Hardwood"}])
        response = self.pair(run, schedule_kind="door", plan_sheet_ids=[plan["id"]])
        self.assertEqual(response.status_code, 200, response.content)
        pair = response.json()
        self.assertEqual(pair["schedule_kind"], "door")
        self.assertEqual([s["id"] for s in pair["plan_sheets"]], [plan["id"]])
        row = [d for d in pair["discrepancies"] if d["mark_key"] == "D01"][0]
        self.assertEqual((row["plan_count"], row["schedule_count"], row["delta"], row["status"]), (12, 11, 1, "open"))
        self.assertEqual(len(row["plan_sources"]), 12)
        export = self.client.get(f"/api/projects/{self.project['id']}/export.xlsx?mode=reviewed")
        self.assertEqual(export.status_code, 409)
        self.assertIn("D01 +1", export.content.decode())
        # A schedule value alone never creates an occurrence.
        add = self.json_post(f"/api/schedule-discrepancies/{row['id']}/resolve", {"action": "add_missing_occurrence", "by": "QS"})
        self.assertEqual(add.status_code, 409)
        self.assertEqual(Entity.objects.filter(sheet_id=plan["id"]).count(), 12)
        boq = self.boq(self.project["id"])
        self.assertEqual(boq["schedule_discrepancies"]["open_material"], 1)
        self.assertIn("issues", boq["schedule_discrepancies"])

    def test_acceptance_10_unrelated_project_with_identical_refs(self):
        item = self.make_item()
        plan = self.make_sheet("Ground Floor", sheet_number="A-101")
        self.make_occurrences(plan, ["D01"] * 12, item=item)
        schedule_sheet = self.make_sheet("Schedules", sheet_number="A-601")
        run = self.make_schedule_run(schedule_sheet, [{"mark": "D01", "qty": 12, "width": "900", "height": "2100", "material": "Hardwood"}])
        # An unrelated project with the same D01 marks, sheet numbers and its own schedule.
        mine = self.project
        self.project = self.create_project("Unrelated project")
        other_plan = self.make_sheet("Ground Floor", sheet_number="A-101")
        self.make_occurrences(other_plan, ["D01"] * 5)
        other_schedule = self.make_sheet("Schedules", sheet_number="A-601")
        other_run = self.make_schedule_run(other_schedule, [{"mark": "D01", "qty": 3}])
        self.project = mine
        pair = self.pair(run).json()
        row = [d for d in pair["discrepancies"] if d["mark_key"] == "D01"][0]
        self.assertEqual((row["plan_count"], row["schedule_count"], row["status"]), (12, 12, "matched"))
        self.assertTrue(all(src["sheet_id"] == plan["id"] for src in row["plan_sources"]))
        # Pairing with the other project's schedule or plan sheet is refused.
        self.assertEqual(self.pair(other_run, floor_scope="Ground Floor").status_code, 400)
        refused = self.pair(run, schedule_kind="window", plan_sheet_ids=[other_plan["id"]])
        self.assertEqual(refused.status_code, 400)
        self.assertIn("different project", refused.json()["detail"])
        # Revision conflicts never look across projects either.
        self.assertEqual(self.issues(pair, "revision_conflict"), [])

    def test_door_and_window_schedules_share_a_scope_without_crosstalk(self):
        plan = self.make_sheet("Ground Floor", sheet_number="A-101")
        self.make_occurrences(plan, ["D01"] * 3, type_code="D01")
        self.make_occurrences(plan, ["W01"] * 4, type_code="W01")
        doors = self.make_schedule_run(self.make_sheet("Schedules", sheet_number="A-601"), [{"mark": "D01", "qty": 3, "width": 900, "height": 2100, "material": "Timber"}])
        windows = self.make_schedule_run(self.make_sheet("Schedules", sheet_number="A-602"), [{"mark": "W01", "qty": 4, "width": 1200, "height": 1500, "material": "Aluminium"}])
        door_pair = self.pair(doors, schedule_kind="door").json()
        window_pair = self.pair(windows, schedule_kind="window").json()
        self.assertEqual({d["mark_key"]: d["status"] for d in door_pair["discrepancies"]}, {"D01": "matched"})
        self.assertEqual({d["mark_key"]: d["status"] for d in window_pair["discrepancies"]}, {"W01": "matched"})
        self.assertEqual(self.issues(window_pair, "missing_schedule_reference"), [])
        # Two door schedules for the same scope still conflict.
        dup = self.make_schedule_run(self.make_sheet("Schedules", sheet_number="A-603"), [{"mark": "D01", "qty": 3}])
        self.assertEqual(self.pair(dup, schedule_kind="door").status_code, 409)
        self.assertEqual(self.pair(dup, schedule_kind="lift").status_code, 400)

    def test_plan_sheet_association_validation(self):
        plan = self.make_sheet("Ground Floor", sheet_number="A-101", revision="A")
        old = self.make_sheet("Ground Floor", sheet_number="A-101", revision="0")
        first = self.make_sheet("First Floor", sheet_number="A-102")
        other_building = self.make_sheet("Ground Floor", sheet_number="B-101", building="Block B")
        run = self.make_schedule_run(self.make_sheet("Schedules", sheet_number="A-601"), [{"mark": "D01", "qty": 1}])
        for bad in (old, first, other_building):
            response = self.pair(run, plan_sheet_ids=[bad["id"]])
            self.assertEqual(response.status_code, 400, bad)
        self.assertEqual(self.pair(run, plan_sheet_ids=[str(run.sheet_id)]).status_code, 400)
        preview = self.pair(run, plan_sheet_ids=[plan["id"]], preview_only=True)
        self.assertEqual(preview.status_code, 200)

    def test_issue_kinds_side_by_side_and_history(self):
        plan = self.make_sheet("Ground Floor", sheet_number="A-101")
        doors = self.make_occurrences(plan, ["D01", "D01", "D02"])
        generic = self.json_post(f"/api/sheets/{plan['id']}/entities", {"entity_type_id": self.types["DOOR"]["id"] if "DOOR" in self.types else self.types["D01"]["id"], "x": 0.7, "y": 0.7}).json()
        Entity.objects.filter(id=generic["id"]).update(tag="")
        self.make_occurrences(plan, ["D09"])
        # A superseded revision of the plan that still counts → revision conflict.
        self.make_sheet("Ground Floor", sheet_number="A-101", revision="0")
        schedule_sheet = self.make_sheet("Schedules", sheet_number="A-601")
        run = self.make_schedule_run(
            schedule_sheet,
            [
                {"mark": "D01", "qty": 2, "width": "900", "height": "2100", "units": "mm", "material": "Hardwood"},
                {"mark": "D02", "qty": 1, "width": "", "height": "2100", "units": "mm", "material": ""},
                {"mark": "D-02", "qty": 1, "width": "1000", "height": "2100", "units": "mm", "material": "Steel"},
            ],
        )
        # Plan-side evidence: a size tag next to the first D01 reads 1000 x 2100.
        sheet_model = Sheet.objects.get(id=plan["id"])
        dim = DimensionEvidence.objects.create(
            project_id=self.project["id"], drawing=sheet_model.drawing, sheet=sheet_model, sheet_revision="A",
            source_kind="explicit_printed", measurement_kind="size_pair", original_text="1000 x 2100",
            value_mm="1000", secondary_value_mm="2100", status="confirmed", text_box=[0.2, 0.28, 0.25, 0.29],
        )
        DimensionAssociation.objects.create(dimension=dim, target_kind="door", target_id=doors[0]["id"], role="size", status="confirmed")
        pair = self.pair(run, schedule_kind="door").json()
        kinds = {row["kind"] for row in self.issues(pair)}
        self.assertTrue({"conflicting_dimension", "duplicate_definition", "missing_specification", "missing_schedule_reference", "revision_conflict"} <= kinds, kinds)
        if "DOOR" in self.types:
            self.assertIn("unmatched_plan_entity", kinds)
        conflict = self.issues(pair, "conflicting_dimension")[0]
        self.assertEqual(conflict["severity"], "blocking")
        self.assertEqual(conflict["plan_side"]["dimensions"][0]["plan_mm"], "1000")
        self.assertEqual(conflict["plan_side"]["dimensions"][0]["schedule_mm"], "900")
        self.assertTrue(conflict["schedule_side"]["records"][0]["highlight_box"])
        self.assertTrue(conflict["plan_side"]["occurrences"][0]["highlight_box"])
        missing = [row for row in self.issues(pair, "missing_specification") if "width" in row["schedule_side"]["missing_fields"]][0]
        self.assertIsNone(missing["schedule_side"]["records"][0]["width_mm"])  # unknown, not zero
        missing_ref = self.issues(pair, "missing_schedule_reference")[0]
        self.assertEqual(missing_ref["mark_key"], "D09")
        # Blocking issues block the reviewed export with an actionable reason.
        export = self.client.get(f"/api/projects/{self.project['id']}/export.xlsx?mode=reviewed")
        self.assertEqual(export.status_code, 409)
        self.assertIn("blocking schedule issue", export.content.decode())
        # Decisions need a note; history is preserved; source changes reopen.
        url = f"/api/schedule-issues/{conflict['id']}/resolve"
        self.assertEqual(self.json_post(url, {"action": "accept_plan"}).status_code, 400)
        self.assertEqual(self.json_post(url, {"action": "launch"}).status_code, 400)
        resolved = self.json_post(url, {"action": "accept_plan", "note": "Door widened in Rev A plan", "by": "QS"}).json()
        row = [r for r in resolved["issues"] if r["id"] == conflict["id"]][0]
        self.assertEqual((row["status"], row["resolution"]), ("resolved", "accept_plan"))
        self.assertEqual([e["action"] for e in row["events"]], ["detected", "accept_plan"])
        d01 = ScheduleRecord.objects.get(run=run, original_mark="D01")
        corrected = self.json_post(url, {"action": "correct_schedule", "schedule_record_id": str(d01.id), "width_raw": "950", "note": "Transcription", "by": "QS"}).json()
        row = [r for r in corrected["issues"] if r["id"] == conflict["id"]][0]
        self.assertEqual(row["status"], "open")
        self.assertTrue(row["stale"])
        self.assertEqual([e["action"] for e in row["events"]][-2:], ["correct_schedule", "invalidated"])
        dismissed = self.json_post(url, {"action": "dismiss", "note": "Accept tolerance", "by": "QS"}).json()
        self.assertEqual([r for r in dismissed["issues"] if r["id"] == conflict["id"]][0]["status"], "dismissed")
        reopened = self.json_post(url, {"action": "reopen", "note": "Recheck", "by": "QS"}).json()
        self.assertEqual([r for r in reopened["issues"] if r["id"] == conflict["id"]][0]["status"], "open")
        # Issues that disappear are deactivated, not deleted.
        D02 = ScheduleRecord.objects.get(run=run, original_mark="D-02")
        self.json_post(f"/api/schedule-issues/{self.issues(pair, 'duplicate_definition')[0]['id']}/resolve", {"action": "correct_schedule", "schedule_record_id": str(D02.id), "original_mark": "D03", "by": "QS"})
        issue = ScheduleIssue.objects.get(pair_id=pair["id"], kind="duplicate_definition")
        self.assertFalse(issue.active)
        self.assertEqual(issue.events[-1]["action"], "no_longer_detected")

    def test_blank_quantity_stays_unknown_and_never_creates_occurrences(self):
        plan = self.make_sheet("Ground Floor", sheet_number="A-101")
        self.make_occurrences(plan, ["D01"] * 2)
        run = self.make_schedule_run(self.make_sheet("Schedules", sheet_number="A-601"), [{"mark": "D01", "qty": None, "width": 900, "height": 2100, "material": "Timber"}])
        pair = self.pair(run).json()
        row = pair["discrepancies"][0]
        self.assertIsNone(row["schedule_count"])
        self.assertIsNone(row["delta"])
        self.assertEqual(row["status"], "unknown")
        record = ScheduleRecord.objects.get(run=run)
        confirmed = self.json_post(f"/api/schedule-records/{record.id}/confirm-fields", {"fields": ["qty", "mark", "width", "floor_scope"], "by": "QS"}).json()
        self.assertIsNone(confirmed["confirmed_fields"]["qty"]["value"])
        self.assertEqual(confirmed["confirmed_fields"]["mark"]["value"], "D01")
        self.assertEqual(self.json_post(f"/api/schedule-records/{record.id}/confirm-fields", {"fields": ["colour"]}).status_code, 400)
        self.assertEqual(Entity.objects.filter(sheet_id=plan["id"]).count(), 2)
        # A correction supersedes the earlier confirmation of that field.
        patched = self.json_patch(f"/api/schedule-records/{record.id}", {"width_raw": "926", "description": "Flush door"}).json()
        self.assertNotIn("width", patched["confirmed_fields"])
        self.assertIn("mark", patched["confirmed_fields"])
        self.assertEqual(patched["description"], "Flush door")


class DescriptionMappingTests(ReconciliationBase):
    def test_description_header_and_manual_mapping(self):
        self.assertEqual(schedule_extraction.map_header_phrase("DESCRIPTION"), "description")
        self.assertEqual(schedule_extraction.map_header_phrase("Door type"), "mark")
        table = {
            "column_labels": {"0": "MARK", "1": "DESC", "2": "W", "3": "H", "4": "QTY"},
            "column_guides": [0.1, 0.2, 0.4, 0.5, 0.6, 0.7],
            "rows": [{"cells": ["D01", "Flush timber door", "900", "2100", ""], "row_box": [0.1, 0.5, 0.7, 0.52], "issues": []}],
        }
        sheet = Sheet.objects.get(id=self.make_sheet("Schedules", sheet_number="A-601")["id"])
        rebuilt = schedule_extraction.rebuild_table_with_mapping(table, {"mark": 0, "description": 1, "width": 2, "height": 3, "qty": 4}, sheet, {})
        row = rebuilt["rows"][0]
        self.assertEqual(row["description"], "Flush timber door")
        self.assertEqual(row["cell_boxes"]["description"], [0.2, 0.5, 0.4, 0.52])
        self.assertIsNone(row["qty"])
        self.assertFalse(row["qty_explicit"])
