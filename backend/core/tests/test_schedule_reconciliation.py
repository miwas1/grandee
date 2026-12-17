"""Stage 4E: explicit schedule pairing, discrepancies, resolutions and BOQ links."""
from __future__ import annotations

import io

from django.test import override_settings
from openpyxl import load_workbook

from core.models import Entity, ScheduleDiscrepancy, ScheduleExtractionRun, SchedulePair, ScheduleRecord, Sheet
from core.services import schedules
from core.tests.base import GrandeeAPITestCase


@override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=True, GRANDEE_ENABLE_TYPED_BOQ_LINKS=True)
class ReconciliationBase(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Schedule reconciliation project")
        self.types = self.entity_types()

    def make_sheet(self, floor: str, revision: str = "A", sheet_number: str = "A101", building: str = "Block A") -> dict:
        drawing = self.upload_blank(self.project["id"])
        sheet = drawing["sheets"][0]
        self.json_patch(
            f"/api/sheets/{sheet['id']}",
            {"sheet_number": sheet_number, "floor": floor, "revision": revision, "building": building},
        )
        return self.client.get(f"/api/projects/{self.project['id']}").json()["drawings"][-1]["sheets"][0]

    def make_occurrences(self, sheet: dict, marks: list[str], *, type_code="D01", item=None, verified=False):
        created = []
        for index, mark in enumerate(marks):
            payload = {
                "entity_type_id": self.types[type_code]["id"],
                "x": 0.2 + 0.02 * (index % 10),
                "y": 0.3 + 0.02 * (index // 10),
                "tag": mark,
            }
            if item is not None:
                payload["boq_item_id"] = item["id"]
            if verified:
                payload["verification"] = "verified"
            response = self.json_post(f"/api/sheets/{sheet['id']}/entities", payload)
            self.assertEqual(response.status_code, 200, response.content)
            created.append(response.json())
        return created

    def make_item(self, code="D01", rate="85000.00") -> dict:
        section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"title": "Doors"}
        ).json()
        return self.create_item(section["id"], code=code, description=f"{code} doors", rate=rate)

    def make_schedule_run(self, sheet: dict, rows: list[dict], revision: str = "A") -> ScheduleExtractionRun:
        sheet_model = Sheet.objects.select_related("drawing").get(id=sheet["id"])
        run = ScheduleExtractionRun.objects.create(
            sheet=sheet_model,
            drawing_sha256=sheet_model.drawing.sha256 or "test",
            page_number=sheet["page_number"],
            sheet_revision=revision,
            floor=sheet_model.floor,
            region=[0.1, 0.1, 0.6, 0.6],
            region_key="test",
            settings={},
            settings_key="test",
            detector_version="schedule-extract-1",
            strategy="ruled",
            result={"status": "ok", "tables": []},
        )
        for index, row in enumerate(rows):
            qty = row.get("qty")
            explicit = row.get("qty_explicit", qty is not None)
            original = str(row.get("mark", ""))
            from core.services import schedule_extraction

            proposed, key = schedule_extraction.normalize_mark(original)
            ScheduleRecord.objects.create(
                sheet=sheet_model,
                run=run,
                source="extracted",
                drawing_sha256=run.drawing_sha256,
                page_number=sheet["page_number"],
                sheet_revision=revision,
                floor=sheet_model.floor,
                region=run.region,
                region_key="test",
                table_index=0,
                row_index=index,
                table_box=[0.1, 0.1, 0.6, 0.6],
                row_box=[0.1, 0.4 + 0.02 * index, 0.6, 0.42 + 0.02 * index],
                cell_boxes={"mark": [0.1, 0.4, 0.25, 0.42], "qty": [0.4, 0.4, 0.5, 0.42]},
                source_text={"mark": original, "qty": "" if qty is None else str(qty)},
                original_text=original,
                original_mark=original,
                proposed_mark=proposed,
                normalised_mark=key,
                mark_key=key,
                qty=qty,
                qty_raw="" if qty is None else str(qty),
                qty_explicit=explicit,
                width_raw=str(row.get("width", "")),
                height_raw=str(row.get("height", "")),
                width_value=str(row.get("width", "")) if row.get("width") else "",
                height_value=str(row.get("height", "")) if row.get("height") else "",
                units=str(row.get("units", "")),
                material=str(row.get("material", "")),
                floor_scope=str(row.get("floor_scope", "")),
                schedule_type=row.get("schedule_type", "counted" if explicit else "type_only"),
                status="proposed",
            )
        return run

    def pair(self, run, *, building="Block A", floor_scope="Ground Floor", revision="A", **extra):
        return self.json_post(
            f"/api/projects/{self.project['id']}/schedule-pairs",
            {
                "schedule_run_id": str(run.id),
                "building": building,
                "floor_scope": floor_scope,
                "sheet_revision": revision,
                "confirmed": True,
                "confirmed_by": "QS",
                **extra,
            },
        )


class TypicalFloorTests(ReconciliationBase):
    def test_four_per_typical_floor_is_12_once_and_schedule_11_is_one_plus_one_issue(self):
        item = self.make_item()
        floors = ["Floor 1", "Floor 2", "Floor 3"]
        entities = []
        for floor in floors:
            sheet = self.make_sheet(floor, sheet_number=f"A-{floor[-1]}")
            entities.extend(self.make_occurrences(sheet, ["D01"] * 4, item=item, verified=True))
        schedule_sheet = self.make_sheet("Schedules", sheet_number="A-SCH")
        run = self.make_schedule_run(
            schedule_sheet,
            [
                {"mark": "D01", "qty": 4, "floor_scope": "Floor 1"},
                {"mark": "D01", "qty": 4, "floor_scope": "Floor 2"},
                {"mark": "D01", "qty": 3, "floor_scope": "Floor 3"},
            ],
        )
        response = self.pair(run, floor_scope="Floor 1,Floor 2,Floor 3")
        self.assertEqual(response.status_code, 200, response.content)
        pair = response.json()
        self.assertEqual(pair["counts"]["discrepancies"], 1)
        row = pair["discrepancies"][0]
        self.assertEqual(row["plan_count"], 12)
        self.assertEqual(row["schedule_count"], 11)
        self.assertEqual(row["delta"], 1)
        self.assertEqual(row["status"], "open")
        self.assertEqual(len(row["plan_sources"]), 12)
        self.assertEqual(len(row["schedule_sources"]), 3)
        self.assertEqual(row["affected_item_ids"], [item["id"]])
        # Draft BOQ keeps the discrepancy visible and the count is 12 once.
        boq = self.boq(self.project["id"])
        self.assertEqual(boq["schedule_discrepancies"]["open_material"], 1)
        door_row = next(
            row_item
            for section in boq["sections"]
            for row_item in section["items"]
            if row_item["id"] == item["id"]
        )
        self.assertEqual(door_row["linked_count"], 12)
        # Reviewed export is blocked with an actionable schedule reason.
        self.json_post(f"/api/items/{item['id']}/verify", {})
        blocked = self.client.get(f"/api/projects/{self.project['id']}/export.xlsx?mode=reviewed")
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("unresolved material schedule discrepancy", blocked.json()["detail"])
        # Blank schedule stays unknown, never zero.
        blank_run = self.make_schedule_run(
            self.make_sheet("Schedules 2", sheet_number="A-SCH2"),
            [{"mark": "D01", "qty": None, "qty_explicit": False}],
        )
        blank = self.pair(blank_run, building="Block B", floor_scope="Floor 1,Floor 2,Floor 3")
        self.assertEqual(blank.status_code, 200, blank.content)
        blank_row = blank.json()["discrepancies"][0]
        self.assertEqual(blank_row["status"], "unknown")
        self.assertIsNone(blank_row["schedule_count"])
        self.assertIsNone(blank_row["delta"])
        # A second building, unrelated schedule and superseded revision have no effect.
        other_sheet = self.make_sheet("Other", sheet_number="A-OTHER")
        unrelated_run = self.make_schedule_run(other_sheet, [{"mark": "D01", "qty": 99}])
        self.pair(unrelated_run, building="Block C", floor_scope="Floor 1,Floor 2,Floor 3")
        pair_row = ScheduleDiscrepancy.objects.filter(pair__building="Block A", mark_key="D01").get()
        self.assertEqual(pair_row.plan_count, 12)
        self.assertEqual(pair_row.schedule_count, 11)
        # Superseded revision schedule cannot pair against revision A.
        superseded_sheet = self.make_sheet("Schedules old", revision="0", sheet_number="A-SCH0")
        superseded_run = self.make_schedule_run(superseded_sheet, [{"mark": "D01", "qty": 99}], revision="0")
        refused = self.pair(superseded_run, revision="A")
        self.assertEqual(refused.status_code, 400)
        # Plan sheets on a superseded revision never contribute to a pairing.
        old_sheet = self.make_sheet("Floor 1 old", revision="0", sheet_number="A-OLD")
        self.make_occurrences(old_sheet, ["D01"] * 5, item=item)
        refreshed = self.client.get(f"/api/schedule-pairs/{pair['id']}")
        self.assertEqual(refreshed.status_code, 200)
        refreshed_row = next(
            row_item
            for row_item in refreshed.json()["discrepancies"]
            if row_item["mark_key"] == "D01"
        )
        self.assertEqual(refreshed_row["plan_count"], 12)

    def test_typical_floor_multiplier_overlap_is_flagged_not_combined(self):
        item = self.make_item()
        floors = ["Floor 1", "Floor 2", "Floor 3"]
        for floor in floors:
            sheet = self.make_sheet(floor, sheet_number=f"A-{floor[-1]}")
            self.make_occurrences(sheet, ["D01"] * 4, item=item, verified=True)
        schedule_sheet = self.make_sheet("Schedules", sheet_number="A-SCH")
        run = self.make_schedule_run(schedule_sheet, [{"mark": "D01", "qty": 4, "floor_scope": "All"}])
        response = self.pair(run, floor_scope="Floor 1,Floor 2,Floor 3")
        self.assertEqual(response.status_code, 200, response.content)
        row = response.json()["discrepancies"][0]
        self.assertTrue(row["scope_overlap"])
        self.assertEqual(row["status"], "ambiguous")
        self.assertEqual(row["schedule_count"], 4)
        self.assertEqual(row["plan_count"], 12)
        # Documenting a governing source resolves the ambiguity deliberately.
        discrepancy_id = row["id"]
        resolved = self.json_post(
            f"/api/schedule-discrepancies/{discrepancy_id}/resolve",
            {"action": "governing_source", "source": "plan", "note": "Schedule qty is per typical floor; plan counts each floor."},
        )
        self.assertEqual(resolved.status_code, 200, resolved.content)
        resolved_row = next(
            row_item
            for row_item in resolved.json()["discrepancies"]
            if row_item["mark_key"] == "D01"
        )
        self.assertEqual(resolved_row["status"], "resolved")
        self.assertEqual(resolved_row["resolution"], "governing_source")
        self.assertTrue(resolved_row["events"])

    def test_preview_aliases_and_unit_conversions(self):
        schedule_sheet = self.make_sheet("Schedules", sheet_number="A-SCH")
        run = self.make_schedule_run(
            schedule_sheet,
            [{"mark": "D-01", "qty": 2, "width": "900", "height": "2100", "units": "mm"}],
        )
        preview = self.json_post(
            f"/api/projects/{self.project['id']}/schedule-pairs",
            {
                "schedule_run_id": str(run.id),
                "building": "Block A",
                "floor_scope": "Ground Floor",
                "sheet_revision": "A",
                "preview_only": True,
            },
        )
        self.assertEqual(preview.status_code, 200, preview.content)
        body = preview.json()
        alias = body["aliases"][0]
        self.assertEqual(alias["schedule_mark"], "D-01")
        self.assertEqual(alias["normalised_mark"], "D01")
        self.assertIn("D01", alias["entity_type_codes"])
        self.assertEqual(alias["status"], "matched")
        conversions = body["unit_conversions"]
        self.assertTrue(any(c["field"] == "width" and c["to_value"] == "0.9" for c in conversions))
        self.assertTrue(any(c["field"] == "height" and c["to_value"] == "2.1" for c in conversions))


class MissingOccurrenceTests(ReconciliationBase):
    def test_plan_11_schedule_12_add_missing_marker_closes_issue_and_workbook_has_12_sources(self):
        item = self.make_item()
        sheet = self.make_sheet("Ground Floor", sheet_number="A101")
        occurrences = self.make_occurrences(sheet, ["D01"] * 11, item=item, verified=True)
        schedule_sheet = self.make_sheet("Schedules", sheet_number="A-SCH")
        run = self.make_schedule_run(schedule_sheet, [{"mark": "D01", "qty": 12, "floor_scope": "Ground Floor"}])
        response = self.pair(run)
        self.assertEqual(response.status_code, 200, response.content)
        pair = response.json()
        row = pair["discrepancies"][0]
        self.assertEqual(row["plan_count"], 11)
        self.assertEqual(row["schedule_count"], 12)
        self.assertEqual(row["delta"], -1)
        self.assertEqual(row["status"], "open")
        # A schedule value alone cannot create an occurrence.
        refused = self.json_post(
            f"/api/schedule-discrepancies/{row['id']}/resolve",
            {"action": "add_missing_occurrence", "note": "add it"},
        )
        self.assertEqual(refused.status_code, 409)
        self.assertIn("cannot create an occurrence", refused.json()["detail"])
        self.assertEqual(Entity.objects.filter(sheet=sheet["id"]).count(), 11)
        # Add the missing marker through the normal marker API the UI uses.
        added = self.json_post(
            f"/api/sheets/{sheet['id']}/entities",
            {
                "entity_type_id": self.types["D01"]["id"],
                "x": 0.5,
                "y": 0.5,
                "tag": "D01",
                "boq_item_id": item["id"],
                "verification": "verified",
            },
        )
        self.assertEqual(added.status_code, 200, added.content)
        reconciled = self.json_post(f"/api/schedule-pairs/{pair['id']}/reconcile", {})
        self.assertEqual(reconciled.status_code, 200, reconciled.content)
        after = reconciled.json()
        closed = after["discrepancies"][0]
        self.assertEqual(closed["plan_count"], 12)
        self.assertEqual(closed["schedule_count"], 12)
        self.assertEqual(closed["delta"], 0)
        self.assertEqual(closed["status"], "matched")
        self.assertEqual(after["counts"]["open"], 0)
        self.assertEqual(len(closed["plan_sources"]), 12)
        # Quantity incremented by exactly one, rate preserved, evidence updated.
        self.json_post(f"/api/items/{item['id']}/verify", {})
        boq = self.boq(self.project["id"])
        door_row = next(
            row_item
            for section in boq["sections"]
            for row_item in section["items"]
            if row_item["id"] == item["id"]
        )
        self.assertEqual(door_row["linked_count"], 12)
        self.assertEqual(door_row["effective_quantity"], "12.000")
        self.assertEqual(door_row["rate"], "85000.00")
        self.assertEqual(boq["total"], "1020000.00")
        # Correct state after reload and reanalysis.
        reloaded = self.client.get(f"/api/schedule-pairs/{pair['id']}")
        self.assertEqual(reloaded.status_code, 200)
        reloaded_row = reloaded.json()["discrepancies"][0]
        self.assertEqual(reloaded_row["status"], "matched")
        reanalysed = self.json_post(f"/api/schedule-pairs/{pair['id']}/reconcile", {})
        self.assertEqual(reanalysed.json()["counts"]["open"], 0)
        # Reviewed export now succeeds and the workbook has exactly 12 sources.
        reviewed = self.client.get(f"/api/projects/{self.project['id']}/export.xlsx?mode=reviewed")
        self.assertEqual(reviewed.status_code, 200)
        wb = load_workbook(io.BytesIO(reviewed.content), data_only=False)
        references = wb["References"]
        uuids = {str(entity["id"]) for entity in occurrences} | {added.json()["id"]}
        found = 0
        for reference_row in references.iter_rows(values_only=True):
            for cell in reference_row:
                if cell is None:
                    continue
                if str(cell) in uuids:
                    found += 1
        self.assertEqual(found, 12)

    def test_resolutions_change_mark_reject_correct_governing_and_invalidate(self):
        item = self.make_item()
        sheet = self.make_sheet("Ground Floor", sheet_number="A101")
        entities = self.make_occurrences(sheet, ["D01", "D01", "W01"], item=item, verified=True)
        schedule_sheet = self.make_sheet("Schedules", sheet_number="A-SCH")
        run = self.make_schedule_run(schedule_sheet, [{"mark": "D01", "qty": 2, "floor_scope": "Ground Floor"}])
        # W01 is not in the schedule: leave it open first.
        pair = self.pair(run).json()
        w01 = next(row for row in pair["discrepancies"] if row["mark_key"] == "W01")
        left = self.json_post(
            f"/api/schedule-discrepancies/{w01['id']}/resolve",
            {"action": "leave_open", "note": "checking supplier schedule"},
        )
        self.assertEqual(left.status_code, 200, left.content)
        left_row = next(row for row in left.json()["discrepancies"] if row["mark_key"] == "W01")
        self.assertEqual(left_row["status"], "no_schedule")
        self.assertTrue(any(event["action"] == "leave_open" for event in left_row["events"]))
        # Correct a schedule transcription (qty 2 -> 3) and check it closes.
        d01 = next(row for row in pair["discrepancies"] if row["mark_key"] == "D01")
        record_id = d01["schedule_sources"][0]["record_id"]
        corrected = self.json_post(
            f"/api/schedule-discrepancies/{d01['id']}/resolve",
            {"action": "correct_transcription", "schedule_record_id": record_id, "qty": 2, "note": "typo"},
        )
        self.assertEqual(corrected.status_code, 200, corrected.content)
        corrected_row = next(
            row for row in corrected.json()["discrepancies"] if row["mark_key"] == "D01"
        )
        self.assertEqual(corrected_row["plan_count"], 2)
        self.assertEqual(corrected_row["schedule_count"], 2)
        self.assertEqual(corrected_row["status"], "matched")
        self.assertEqual(corrected_row["resolution"], "correct_transcription")
        self.assertFalse(corrected_row["stale"])
        # Changing the schedule record later invalidates the decision.
        record = ScheduleRecord.objects.get(id=record_id)
        self.json_patch(f"/api/schedule-records/{record_id}", {"qty": 5})
        invalidated = self.json_post(f"/api/schedule-pairs/{pair['id']}/reconcile", {})
        invalidated_row = next(
            row for row in invalidated.json()["discrepancies"] if row["mark_key"] == "D01"
        )
        self.assertEqual(invalidated_row["status"], "open")
        self.assertEqual(invalidated_row["delta"], -3)
        self.assertTrue(any(event["action"] == "invalidated" for event in invalidated_row["events"]))
        # Reject a false detection (extra D01 marker) closes the gap.
        extra_sheet = self.make_sheet("Ground Floor", sheet_number="A102")
        extra = self.make_occurrences(extra_sheet, ["D01"], item=item, verified=True)[0]
        pair = self.client.get(f"/api/schedule-pairs/{pair['id']}").json()
        d01 = next(row for row in pair["discrepancies"] if row["mark_key"] == "D01")
        rejected = self.json_post(
            f"/api/schedule-discrepancies/{d01['id']}/resolve",
            {"action": "reject_false_detection", "entity_id": extra["id"], "note": "not on this plan"},
        )
        self.assertEqual(rejected.status_code, 200, rejected.content)
        rejected_row = next(
            row for row in rejected.json()["discrepancies"] if row["mark_key"] == "D01"
        )
        self.assertEqual(rejected_row["resolution"], "reject_false_detection")
        self.assertEqual(
            Entity.objects.get(id=extra["id"]).verification, Entity.Verification.REJECTED
        )
        # Change a mark: the W01 marker becomes D01 so the plan matches.
        sheet2 = self.make_sheet("Ground Floor", sheet_number="A103", building="Block B")
        w01_entity = self.make_occurrences(sheet2, ["W01"], item=item, verified=True)[0]
        run2 = self.make_schedule_run(
            self.make_sheet("Schedules 2", sheet_number="A-SCH2"),
            [{"mark": "D01", "qty": 1, "floor_scope": "Ground Floor"}],
        )
        pair2 = self.pair(run2, building="Block B").json()
        d01b = next(row for row in pair2["discrepancies"] if row["mark_key"] == "D01")
        changed = self.json_post(
            f"/api/schedule-discrepancies/{d01b['id']}/resolve",
            {"action": "change_mark", "entity_id": w01_entity["id"], "tag": "D01", "note": "misread tag"},
        )
        self.assertEqual(changed.status_code, 200, changed.content)
        changed_row = next(
            row for row in changed.json()["discrepancies"] if row["mark_key"] == "D01"
        )
        self.assertEqual(changed_row["plan_count"], 1)
        self.assertEqual(changed_row["resolution"], "change_mark")
        self.assertEqual(Entity.objects.get(id=w01_entity["id"]).tag, "D01")
        # Governing source documents a decision without changing sources.
        block_c_sheet = self.make_sheet("Ground Floor", sheet_number="A-C1", building="Block C")
        block_c_w01 = self.make_occurrences(block_c_sheet, ["W01"], item=item, verified=True)[0]
        pair3 = self.pair(
            self.make_schedule_run(
                self.make_sheet("Schedules 3", sheet_number="A-SCH3"),
                [{"mark": "W01", "qty": 9, "floor_scope": "Ground Floor"}],
            ),
            building="Block C",
        ).json()
        w01c = next(row for row in pair3["discrepancies"] if row["mark_key"] == "W01")
        governing = self.json_post(
            f"/api/schedule-discrepancies/{w01c['id']}/resolve",
            {"action": "governing_source", "source": "plan", "note": "issued plan governs"},
        )
        self.assertEqual(governing.status_code, 200, governing.content)
        governing_row = next(
            row for row in governing.json()["discrepancies"] if row["mark_key"] == "W01"
        )
        self.assertEqual(governing_row["status"], "resolved")
        self.assertEqual(governing_row["resolution"], "governing_source")
        # Moving an occurrence later invalidates that governing decision.
        self.json_patch(f"/api/entities/{block_c_w01['id']}", {"x": 0.6, "y": 0.6})
        invalidated3 = self.json_post(f"/api/schedule-pairs/{pair3['id']}/reconcile", {})
        row3 = next(
            row for row in invalidated3.json()["discrepancies"] if row["mark_key"] == "W01"
        )
        self.assertTrue(any(event["action"] == "invalidated" for event in row3["events"]))


class PairingValidationTests(ReconciliationBase):
    def test_pairing_validation_duplicates_and_flags(self):
        schedule_sheet = self.make_sheet("Schedules", sheet_number="A-SCH")
        run = self.make_schedule_run(schedule_sheet, [{"mark": "D01", "qty": 1}])
        missing_building = self.json_post(
            f"/api/projects/{self.project['id']}/schedule-pairs",
            {"schedule_run_id": str(run.id), "building": "", "floor_scope": "Ground Floor", "sheet_revision": "A"},
        )
        self.assertEqual(missing_building.status_code, 400)
        missing_floor = self.json_post(
            f"/api/projects/{self.project['id']}/schedule-pairs",
            {"schedule_run_id": str(run.id), "building": "Block A", "floor_scope": "", "sheet_revision": "A"},
        )
        self.assertEqual(missing_floor.status_code, 400)
        missing_revision = self.json_post(
            f"/api/projects/{self.project['id']}/schedule-pairs",
            {"schedule_run_id": str(run.id), "building": "Block A", "floor_scope": "Ground Floor", "sheet_revision": ""},
        )
        self.assertEqual(missing_revision.status_code, 400)
        first = self.pair(run)
        self.assertEqual(first.status_code, 200, first.content)
        duplicate = self.pair(run)
        self.assertEqual(duplicate.status_code, 409)
        with override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=False):
            refused = self.pair(run)
            self.assertEqual(refused.status_code, 409)
            status = self.client.get("/api/day4/status")
            self.assertFalse(status.json()["schedule_reconciliation_enabled"])
        status = self.client.get("/api/day4/status")
        self.assertTrue(status.json()["schedule_reconciliation_enabled"])
