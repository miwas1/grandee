"""Day 3 foundation: data model, counting rule, grouped history and payloads.

See docs/day-3-integration.md ("Data model changes").
"""
from __future__ import annotations

import io
from decimal import Decimal

from django.db import connection
from openpyxl import load_workbook

from core.models import BOQItem, BOQSection, Entity, EntityType, HistoryEntry, Project
from core.services import boq as boq_service
from core.services import history
from core.tests.base import GrandeeAPITestCase


class FoundationBase(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project()
        self.drawing = self.upload_blank(self.project["id"], pages=2)
        self.sheets = self.drawing["sheets"]
        response = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"code": "1", "title": "Doors"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.section = response.json()
        self.project_obj = Project.objects.get(id=self.project["id"])

    def undo(self):
        return self.client.post(f"/api/projects/{self.project['id']}/history/undo")

    def redo(self):
        return self.client.post(f"/api/projects/{self.project['id']}/history/redo")

    def item_row(self, item_id: str) -> dict:
        for section in self.boq(self.project["id"])["sections"]:
            for item in section["items"]:
                if item["id"] == item_id:
                    return item
        self.fail(f"item {item_id} not in the bill")


class MigrationTests(FoundationBase):
    def test_opening_type_seeded(self):
        opening = EntityType.objects.get(code="OP")
        self.assertEqual(opening.name, "Unclassified opening")
        self.assertEqual(opening.category, EntityType.Category.OPENING)
        self.assertEqual(opening.category, "opening")
        self.assertEqual(opening.default_unit, "No.")
        self.assertTrue(opening.is_system)
        self.assertEqual(self.entity_types()["OP"]["category"], "opening")

    def test_new_columns_exist_with_defaults(self):
        with connection.cursor() as cursor:
            columns = {
                col.name for col in connection.introspection.get_table_description(cursor, "core_entity")
            }
        for name in (
            "tag", "subtype", "attributes", "evidence", "detection_key", "analysis_run_id",
            "duplicate_of_id", "rejection_reason", "boq_assignment", "verified_at",
        ):
            self.assertIn(name, columns)
        item = BOQItem.objects.create(section_id=self.section["id"])
        self.assertEqual(item.origin, "manual")
        self.assertEqual(item.description_source, "user")
        self.assertEqual(item.flags, [])
        self.assertEqual(item.group_key, "")


class CountingRuleTests(FoundationBase):
    def setUp(self):
        super().setUp()
        self.item = self.create_item(self.section["id"], code="1.1", rate="100.00")
        self.doors = [
            self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1),
            self.mark(self.sheets[0]["id"], "D01", 0.2, 0.1),
            self.mark(self.sheets[1]["id"], "D01", 0.3, 0.1),
        ]
        response = self.json_post(
            f"/api/items/{self.item['id']}/links", {"entity_ids": [d["id"] for d in self.doors]}
        )
        self.assertEqual(response.status_code, 200, response.content)

    def reject(self, entity_id: str):
        response = self.json_patch(f"/api/entities/{entity_id}", {"verification": "rejected"})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_rejected_entity_does_not_count(self):
        rejected = self.reject(self.doors[2]["id"])
        # The link is kept as evidence.
        self.assertEqual(rejected["boq_item_id"], self.item["id"])
        self.assertEqual(rejected["verified_at"], None)

        row = self.item_row(self.item["id"])
        self.assertEqual(row["linked_count"], 2)
        self.assertEqual(row["derived_quantity"], "2.000")
        self.assertEqual(row["effective_quantity"], "2.000")
        self.assertEqual(row["amount"], "200.00")
        self.assertEqual(row["rejected_count"], 1)
        self.assertEqual(row["pending_count"], 2)
        self.assertEqual(row["confirmed_count"], 0)
        self.assertEqual(self.boq(self.project["id"])["total"], "200.00")
        self.assertEqual(self.boq(self.project["id"])["sections"][0]["subtotal"], "200.00")

        model_item = BOQItem.objects.get(id=self.item["id"])
        self.assertEqual(model_item.linked_count, 2)
        self.assertEqual(model_item.amount, Decimal("200.00"))

        summary = self.client.get(f"/api/items/{self.item['id']}/summary").json()
        self.assertEqual(summary["linked_count"], 2)
        self.assertEqual(sum(s["count"] for s in summary["sheets"]), 2)
        self.assertEqual([s["sheet_id"] for s in summary["sheets"]], [self.sheets[0]["id"]])
        self.assertEqual(summary["rejected_entity_ids"], [self.doors[2]["id"]])
        self.assertEqual(summary["derived_quantity"], "2.000")

        sheet = self.client.get(f"/api/drawings/{self.drawing['id']}").json()["sheets"][1]
        self.assertEqual(sheet["linked_count"], 0)

    def test_confirmed_and_pending_split(self):
        response = self.json_patch(f"/api/entities/{self.doors[0]['id']}", {"verification": "verified"})
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.json()["verified_at"])
        self.reject(self.doors[1]["id"])
        row = self.item_row(self.item["id"])
        self.assertEqual((row["confirmed_count"], row["pending_count"], row["rejected_count"]), (1, 1, 1))
        self.assertEqual(row["linked_count"], row["confirmed_count"] + row["pending_count"])
        # A freshly built payload (no annotation) agrees with the annotated one.
        fresh = boq_service.item_payload(BOQItem.objects.get(id=self.item["id"]))
        self.assertEqual(
            (fresh["confirmed_count"], fresh["pending_count"], fresh["rejected_count"], fresh["linked_count"]),
            (1, 1, 1, 2),
        )

    def test_restore_counts_again_and_undo_reverts(self):
        self.reject(self.doors[0]["id"])
        self.assertEqual(self.item_row(self.item["id"])["linked_count"], 2)
        restored = self.json_patch(f"/api/entities/{self.doors[0]['id']}", {"verification": "unverified"})
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(self.item_row(self.item["id"])["linked_count"], 3)
        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(self.item_row(self.item["id"])["linked_count"], 2)

    def test_verified_row_goes_stale_when_entity_rejected(self):
        self.client.post(f"/api/items/{self.item['id']}/verify")
        self.assertEqual(self.item_row(self.item["id"])["verification_state"], "verified")
        self.reject(self.doors[0]["id"])
        self.assertEqual(self.item_row(self.item["id"])["verification_state"], "unverified")

    def test_export_excludes_rejected_from_quantity(self):
        self.reject(self.doors[0]["id"])
        response = self.client.get(f"/api/projects/{self.project['id']}/export.xlsx")
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(io.BytesIO(response.content))
        sheet = workbook["BOQ"]
        rows = [row for row in sheet.iter_rows(values_only=True) if row[0] == "1.1"]
        self.assertEqual(len(rows), 1)
        # "Linked" column is a live COUNTIFS over the References evidence sheet.
        self.assertTrue(str(rows[0][6]).startswith("=COUNTIFS("), rows[0][6])
        # The rejected occurrence is still listed as evidence.
        refs = [row for row in workbook["References"].iter_rows(values_only=True)]
        self.assertIn("rejected", [row[13] for row in refs])

    def test_negative_adjustment_validated_against_counting_links(self):
        self.reject(self.doors[0]["id"])
        response = self.json_patch(f"/api/items/{self.item['id']}", {"quantity_adjustment": "-3"})
        self.assertEqual(response.status_code, 400)
        response = self.json_patch(f"/api/items/{self.item['id']}", {"quantity_adjustment": "-2"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["effective_quantity"], "0.000")


class GroupedHistoryTests(FoundationBase):
    def test_multi_entry_group_with_section_and_item_create(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        project = self.project_obj
        entity = Entity.objects.get(id=door["id"])
        with history.group() as group_id:
            section = BOQSection.objects.create(project=project, code="D", title="Doors", generated_category="door")
            history.record(project, "takeoff.section.create", section_after=history.section_snapshot(section))
            item = BOQItem.objects.create(section=section, code="D.01", origin="generated", description_source="generated", group_key="door|D01|unknown|")
            history.record(project, "takeoff.item.create", item_after=history.item_snapshot(item))
            before = history.entity_snapshot(entity)
            entity.boq_item = item
            entity.boq_assignment = "auto"
            entity.save()
            history.record(project, "takeoff.link", entity_before=before, entity_after=history.entity_snapshot(entity))
        entries = list(HistoryEntry.objects.filter(group_id=group_id))
        self.assertEqual(len(entries), 3)
        self.assertEqual(history.current_group_id(), None)

        # One undo reverts the whole group: link, item and section are gone.
        self.assertEqual(self.undo().status_code, 200)
        self.assertFalse(BOQSection.objects.filter(id=section.id).exists())
        self.assertFalse(BOQItem.objects.filter(id=item.id).exists())
        entity.refresh_from_db()
        self.assertIsNone(entity.boq_item_id)
        self.assertEqual(entity.boq_assignment, "")
        # The marker created before the group is still there.
        self.assertTrue(Entity.objects.filter(id=door["id"]).exists())

        # One redo recreates all three with the same IDs and fields.
        self.assertEqual(self.redo().status_code, 200)
        section = BOQSection.objects.get(id=section.id)
        self.assertEqual(section.generated_category, "door")
        item = BOQItem.objects.get(id=item.id)
        self.assertEqual((item.origin, item.description_source, item.group_key), ("generated", "generated", "door|D01|unknown|"))
        entity.refresh_from_db()
        self.assertEqual(entity.boq_item_id, item.id)
        self.assertEqual(entity.boq_assignment, "auto")
        self.assertEqual(self.item_row(str(item.id))["linked_count"], 1)

        # Undo the group again, then undo the earlier ungrouped marker create.
        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(self.undo().status_code, 200)
        self.assertFalse(Entity.objects.filter(id=door["id"]).exists())
        self.assertEqual(self.undo().status_code, 409)

    def test_group_with_item_and_section_delete(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        section = BOQSection.objects.create(project=self.project_obj, code="X", title="Openings", generated_category="opening")
        item = BOQItem.objects.create(section=section, code="X.01", description="Opening", rate=Decimal("12.50"), flags=["empty"])
        self.json_post(f"/api/items/{item.id}/links", {"entity_ids": [door["id"]]})
        project = self.project_obj
        entity = Entity.objects.get(id=door["id"])
        section_id, item_id = section.id, item.id  # delete() clears instance pks
        with history.group():
            before = history.entity_snapshot(entity)
            entity.boq_item = None
            entity.boq_assignment = ""
            entity.save()
            history.record(project, "takeoff.unlink", entity_before=before, entity_after=history.entity_snapshot(entity))
            history.record(project, "takeoff.item.delete", item_before=history.item_snapshot(item))
            item.delete()
            history.record(project, "takeoff.section.delete", section_before=history.section_snapshot(section))
            section.delete()

        self.assertEqual(self.undo().status_code, 200)
        restored_section = BOQSection.objects.get(id=section_id)
        self.assertEqual((restored_section.title, restored_section.generated_category), ("Openings", "opening"))
        restored = BOQItem.objects.get(id=item_id)
        self.assertEqual((restored.code, restored.rate, restored.flags), ("X.01", Decimal("12.50"), ["empty"]))
        entity.refresh_from_db()
        self.assertEqual(entity.boq_item_id, item_id)
        self.assertEqual(entity.boq_assignment, "manual")
        self.assertEqual(self.item_row(str(item_id))["amount"], "12.50")

        self.assertEqual(self.redo().status_code, 200)
        self.assertFalse(BOQSection.objects.filter(id=section_id).exists())
        self.assertFalse(BOQItem.objects.filter(id=item_id).exists())
        entity.refresh_from_db()
        self.assertIsNone(entity.boq_item_id)

    def test_nested_groups_share_the_outer_id(self):
        with history.group() as outer:
            with history.group() as inner:
                self.assertEqual(outer, inner)
            self.assertEqual(history.current_group_id(), outer)
        self.assertIsNone(history.current_group_id())

    def test_failed_group_undo_rolls_back_everything(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        other = self.mark(self.sheets[0]["id"], "D01", 0.6, 0.4)
        project = self.project_obj
        with history.group():
            for entity_id in (door["id"], other["id"]):
                entity = Entity.objects.get(id=entity_id)
                before = history.entity_snapshot(entity)
                entity.tag = "D01"
                entity.save()
                history.record(project, "takeoff.tag", entity_before=before, entity_after=history.entity_snapshot(entity))
        # Make the oldest entry's snapshot unusable: its classification vanishes.
        first = HistoryEntry.objects.filter(group_id__isnull=False).order_by("id").first()
        first.entity_before = {**first.entity_before, "entity_type_id": "00000000-0000-0000-0000-000000000000"}
        first.save()
        self.assertEqual(self.undo().status_code, 409)
        # Nothing was half undone.
        self.assertEqual(set(Entity.objects.filter(id__in=[door["id"], other["id"]]).values_list("tag", flat=True)), {"D01"})
        self.assertFalse(HistoryEntry.objects.filter(undone=True).exists())

    def test_discarding_stale_entry_discards_its_whole_group(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        other = self.mark(self.sheets[0]["id"], "D01", 0.6, 0.4)
        project = self.project_obj
        with history.group() as group_id:
            for entity_id in (door["id"], other["id"]):
                entity = Entity.objects.get(id=entity_id)
                before = history.entity_snapshot(entity)
                entity.subtype = "single_swing"
                entity.save()
                history.record(project, "takeoff.subtype", entity_before=before, entity_after=history.entity_snapshot(entity))
        history.discard_for_entities(project, [door["id"]])
        self.assertFalse(HistoryEntry.objects.filter(group_id=group_id).exists())
        # The other marker's ungrouped create entry survives.
        self.assertTrue(HistoryEntry.objects.filter(entity_id=other["id"], group_id__isnull=True).exists())

    def test_discard_for_items_discards_whole_group(self):
        project = self.project_obj
        with history.group() as group_id:
            section = BOQSection.objects.create(project=project, title="S")
            history.record(project, "s.create", section_after=history.section_snapshot(section))
            item = BOQItem.objects.create(section=section)
            history.record(project, "i.create", item_after=history.item_snapshot(item))
        response = self.client.delete(f"/api/sections/{section.id}")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(HistoryEntry.objects.filter(group_id=group_id).exists())

    def test_item_update_on_deleted_row_is_unavailable(self):
        item = self.create_item(self.section["id"], code="1.1")
        self.json_patch(f"/api/items/{item['id']}", {"description": "Changed"})
        BOQItem.objects.filter(id=item["id"]).delete()  # bypasses discard on purpose
        response = self.undo()
        self.assertEqual(response.status_code, 409)


class UngroupedHistoryTests(FoundationBase):
    def test_each_ungrouped_entry_is_its_own_step(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        self.json_patch(f"/api/entities/{door['id']}", {"x": 0.5})
        self.json_patch(f"/api/entities/{door['id']}", {"tag": "D01"})
        self.assertFalse(HistoryEntry.objects.filter(group_id__isnull=False).exists())
        self.assertEqual(self.undo().status_code, 200)
        entity = Entity.objects.get(id=door["id"])
        self.assertEqual((entity.x, entity.tag), (0.5, ""))
        self.assertEqual(self.undo().status_code, 200)
        entity.refresh_from_db()
        self.assertEqual(entity.x, 0.4)
        self.assertEqual(self.redo().status_code, 200)
        entity.refresh_from_db()
        self.assertEqual((entity.x, entity.tag), (0.5, ""))
        self.assertEqual(self.redo().status_code, 200)
        entity.refresh_from_db()
        self.assertEqual(entity.tag, "D01")
        self.assertEqual(self.redo().status_code, 409)

    def test_snapshots_carry_new_fields(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        attrs = {"material": {"value": "Timber", "confirmed": True, "source": "user"}}
        self.json_patch(f"/api/entities/{door['id']}", {"tag": "D02", "subtype": "single_swing", "attributes": attrs, "verification": "verified"})
        entity = Entity.objects.get(id=door["id"])
        snap = history.entity_snapshot(entity)
        for key in (
            "tag", "subtype", "attributes", "evidence", "detection_key", "analysis_run_id",
            "duplicate_of_id", "rejection_reason", "boq_assignment", "verified_at",
        ):
            self.assertIn(key, snap)
        self.assertEqual(self.undo().status_code, 200)
        entity.refresh_from_db()
        self.assertEqual((entity.tag, entity.subtype, entity.attributes, entity.verified_at), ("", "", {}, None))
        self.assertEqual(self.redo().status_code, 200)
        entity.refresh_from_db()
        self.assertEqual((entity.tag, entity.subtype, entity.verification), ("D02", "single_swing", "verified"))
        self.assertEqual(entity.attributes["material"]["value"], "Timber")
        self.assertIsNotNone(entity.verified_at)

    def test_legacy_snapshot_without_new_fields_still_applies(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        self.json_patch(f"/api/entities/{door['id']}", {"x": 0.7})
        entry = HistoryEntry.objects.order_by("-id").first()
        for key in ("tag", "subtype", "attributes", "verified_at", "boq_assignment"):
            entry.entity_before.pop(key, None)
        entry.save()
        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=door["id"]).x, 0.4)


class PayloadTests(FoundationBase):
    def test_entity_payload_fields(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        for key in (
            "tag", "subtype", "attributes", "evidence", "detection_key", "analysis_run_id",
            "duplicate_of_id", "rejection_reason", "boq_assignment", "verified_at",
        ):
            self.assertIn(key, door)
        self.assertEqual(door["boq_assignment"], "")
        listed = self.client.get(f"/api/sheets/{self.sheets[0]['id']}/entities").json()
        self.assertIn("detection_key", listed[0])

    def test_item_and_section_payload_fields(self):
        item = self.create_item(self.section["id"], code="1.1")
        for key in ("origin", "group_key", "description_source", "flags", "confirmed_count", "pending_count", "rejected_count"):
            self.assertIn(key, item)
        self.assertEqual((item["origin"], item["description_source"], item["flags"]), ("manual", "user", []))
        boq = self.boq(self.project["id"])
        self.assertIn("generated_category", boq["sections"][0])
        self.assertIn("references", boq["sections"][0]["items"][0])

    def test_link_sets_manual_assignment_and_unlink_clears(self):
        item = self.create_item(self.section["id"], code="1.1")
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        self.json_post(f"/api/items/{item['id']}/links", {"entity_ids": [door["id"]]})
        self.assertEqual(Entity.objects.get(id=door["id"]).boq_assignment, "manual")
        self.json_post(f"/api/items/{item['id']}/unlink", {"entity_ids": [door["id"]]})
        self.assertEqual(Entity.objects.get(id=door["id"]).boq_assignment, "")

    def test_description_patch_sets_user_source(self):
        item = self.create_item(self.section["id"], code="1.1", description="Door")
        BOQItem.objects.filter(id=item["id"]).update(description_source="generated", origin="generated")
        response = self.json_patch(f"/api/items/{item['id']}", {"rate": "10"})
        self.assertEqual(response.json()["description_source"], "generated")
        response = self.json_patch(f"/api/items/{item['id']}", {"description": "Door, hardwood"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["description_source"], "user")
        self.assertEqual(response.json()["origin"], "generated")
        # Undo restores the generated description and its source.
        self.assertEqual(self.undo().status_code, 200)
        restored = BOQItem.objects.get(id=item["id"])
        self.assertEqual((restored.description, restored.description_source), ("Door", "generated"))

    def test_counts_toward_quantities_patch(self):
        sheet = self.sheets[1]
        self.assertTrue(sheet["counts_toward_quantities"])
        response = self.json_patch(f"/api/sheets/{sheet['id']}", {"counts_toward_quantities": False})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["counts_toward_quantities"])
        project = self.client.get(f"/api/projects/{self.project['id']}").json()
        self.assertFalse(project["drawings"][0]["sheets"][1]["counts_toward_quantities"])
        # Other fields untouched; omitting the flag keeps it.
        response = self.json_patch(f"/api/sheets/{sheet['id']}", {"floor": "Ground"})
        self.assertFalse(response.json()["counts_toward_quantities"])
        bad = self.json_patch(f"/api/sheets/{sheet['id']}", {"counts_toward_quantities": None})
        self.assertEqual(bad.status_code, 400)
        missing = self.json_patch("/api/sheets/00000000-0000-0000-0000-000000000000", {"counts_toward_quantities": True})
        self.assertEqual(missing.status_code, 404)

    def test_entity_patch_tag_subtype_attributes_bbox(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        attrs = {
            "material": {"value": " Timber ", "confirmed": True, "source": "user", "note": "kept"},
            "hardware_set": {"value": "HS-2", "confirmed": False, "source": "schedule"},
        }
        response = self.json_patch(
            f"/api/entities/{door['id']}",
            {"tag": " D01 ", "subtype": "single_swing", "attributes": attrs, "bbox": [0.38, 0.38, 0.42, 0.42]},
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["tag"], "D01")
        self.assertEqual(body["subtype"], "single_swing")
        self.assertEqual(body["attributes"]["material"], {"value": "Timber", "confirmed": True, "source": "user", "note": "kept"})
        self.assertEqual(body["attributes"]["hardware_set"]["source"], "schedule")
        self.assertEqual(body["bbox"], [0.38, 0.38, 0.42, 0.42])
        # Defaults for omitted confirmed/source.
        response = self.json_patch(f"/api/entities/{door['id']}", {"attributes": {"finish": {"value": "Paint"}}})
        self.assertEqual(response.json()["attributes"], {"finish": {"value": "Paint", "confirmed": False, "source": "user"}})
        # Clearing.
        response = self.json_patch(f"/api/entities/{door['id']}", {"attributes": None, "tag": None, "bbox": []})
        self.assertEqual((response.json()["attributes"], response.json()["tag"], response.json()["bbox"]), ({}, "", []))

    def test_invalid_attributes_rejected(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        bad_payloads = [
            ["material"],
            "Timber",
            {"material": "Timber"},
            {"material": {"confirmed": True}},
            {"material": {"value": 900}},
            {"material": {"value": "x", "confirmed": "yes"}},
            {"material": {"value": "x", "source": "guess"}},
            {"": {"value": "x"}},
            {"material": {"value": "x" * 301}},
        ]
        for payload in bad_payloads:
            response = self.json_patch(f"/api/entities/{door['id']}", {"attributes": payload})
            self.assertEqual(response.status_code, 400, (payload, response.content))
        self.assertEqual(Entity.objects.get(id=door["id"]).attributes, {})
        too_long = self.json_patch(f"/api/entities/{door['id']}", {"tag": "T" * 41})
        self.assertEqual(too_long.status_code, 400)
        bad_box = self.json_patch(f"/api/entities/{door['id']}", {"bbox": [0.5, 0.5, 0.4, 0.6]})
        self.assertEqual(bad_box.status_code, 400)
        missing = self.json_patch("/api/entities/00000000-0000-0000-0000-000000000000", {"tag": "D01"})
        self.assertEqual(missing.status_code, 404)

    def test_verified_at_set_and_cleared(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.4)
        verified = self.json_patch(f"/api/entities/{door['id']}", {"verification": "verified"}).json()
        self.assertIsNotNone(verified["verified_at"])
        again = self.json_patch(f"/api/entities/{door['id']}", {"verification": "verified", "notes": "ok"}).json()
        self.assertEqual(again["verified_at"], verified["verified_at"])
        cleared = self.json_patch(f"/api/entities/{door['id']}", {"verification": "unverified"}).json()
        self.assertIsNone(cleared["verified_at"])
        bad = self.json_patch(f"/api/entities/{door['id']}", {"verification": "maybe"})
        self.assertEqual(bad.status_code, 400)


class MountTests(FoundationBase):
    def test_routers_mounted(self):
        from analysis.api import router as analysis_router
        from core.api import api
        from core.api_takeoff import router as takeoff_router

        routers = [router for _, router in api._routers]
        self.assertIn(analysis_router, routers)
        self.assertIn(takeoff_router, routers)

    def test_core_does_not_import_analysis_at_module_level(self):
        import ast
        from pathlib import Path

        core_dir = Path(__file__).resolve().parents[1]
        for path in core_dir.rglob("*.py"):
            if "tests" in path.parts or "migrations" in path.parts:
                continue
            tree = ast.parse(path.read_text())
            for node in tree.body:  # module level only
                if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("analysis"):
                    self.fail(f"{path} imports analysis at module level")
                if isinstance(node, ast.Import) and any(a.name.startswith("analysis") for a in node.names):
                    self.fail(f"{path} imports analysis at module level")
