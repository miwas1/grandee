"""Day 3 takeoff: bill generation, item operations, corrections, breakdown and classification.

See docs/day-3-integration.md.
"""
from __future__ import annotations

from decimal import Decimal

from core.models import BOQItem, BOQSection, Entity, EntityType, HistoryEntry, Project, Sheet
from core.tests.base import GrandeeAPITestCase
from grids.models import GridAxis, GridSystem
from grids.references import recalculate_sheet


class TakeoffBase(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project()
        self.drawing = self.upload_blank(self.project["id"], pages=2)
        self.sheets = self.drawing["sheets"]
        self.types = self.entity_types()
        self.project_obj = Project.objects.get(id=self.project["id"])

    # -- helpers ---------------------------------------------------------
    def generate(self, sheet_ids=None, expect=200):
        payload = {} if sheet_ids is None else {"sheet_ids": sheet_ids}
        response = self.json_post(f"/api/projects/{self.project['id']}/boq/generate", payload)
        self.assertEqual(response.status_code, expect, response.content)
        return response.json() if response.status_code == 200 else response

    def undo(self):
        return self.client.post(f"/api/projects/{self.project['id']}/history/undo")

    def redo(self):
        return self.client.post(f"/api/projects/{self.project['id']}/history/redo")

    def bill(self):
        return self.boq(self.project["id"])

    def flat_items(self):
        return [item for section in self.bill()["sections"] for item in section["items"]]

    def item_row(self, item_id):
        for item in self.flat_items():
            if item["id"] == item_id:
                return item
        self.fail(f"item {item_id} not in the bill")

    def section_by_category(self, category):
        for section in self.bill()["sections"]:
            if section["generated_category"] == category:
                return section
        self.fail(f"no generated section for {category}")

    def manual_section(self, title="Manual", code="M"):
        response = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"code": code, "title": title}
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def link(self, item_id, entity_ids, expect=200):
        response = self.json_post(
            f"/api/items/{item_id}/links", {"entity_ids": entity_ids}
        )
        self.assertEqual(response.status_code, expect, response.content)
        return response.json()

    def patch_item(self, item_id, payload, expect=200):
        response = self.json_patch(f"/api/items/{item_id}", payload)
        self.assertEqual(response.status_code, expect, response.content)
        return response.json()

    def patch_entity(self, entity_id, payload, expect=200):
        response = self.json_patch(f"/api/entities/{entity_id}", payload)
        self.assertEqual(response.status_code, expect, response.content)
        return response.json()

    def confirm(self, entity_id):
        response = self.client.post(f"/api/entities/{entity_id}/confirm")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def reject(self, entity_id, reason="not on plan"):
        response = self.json_post(f"/api/entities/{entity_id}/reject", {"reason": reason})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def restore(self, entity_id):
        response = self.client.post(f"/api/entities/{entity_id}/restore")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def breakdown(self, item_id, expect=200):
        response = self.client.get(f"/api/boq/items/{item_id}/breakdown")
        self.assertEqual(response.status_code, expect, response.content)
        return response.json() if response.status_code == 200 else response

    def classification(self, group_by=None, expect=200):
        path = f"/api/projects/{self.project['id']}/classification"
        if group_by is not None:
            path += f"?group_by={group_by}"
        response = self.client.get(path)
        self.assertEqual(response.status_code, expect, response.content)
        return response.json() if response.status_code == 200 else response

    def add_grid(self, sheet_id):
        sheet = Sheet.objects.get(id=sheet_id)
        system = GridSystem.objects.create(
            sheet=sheet,
            name="Grid",
            status=GridSystem.Status.CONFIRMED,
            source=GridSystem.Source.MANUAL,
            region=[0, 0, 1, 1],
            family_angles=[0, 90],
        )
        for index, label in enumerate("ABCD"):
            GridAxis.objects.create(
                system=system,
                sheet=sheet,
                original_label=label,
                angle_deg=0,
                family=0,
                x0=0.0,
                y0=index * 0.25,
                x1=1.0,
                y1=index * 0.25,
                sort_order=index,
                verification=GridAxis.Verification.CONFIRMED,
                source=GridAxis.Source.MANUAL,
            )
        for index, label in enumerate("1234"):
            GridAxis.objects.create(
                system=system,
                sheet=sheet,
                original_label=label,
                angle_deg=90,
                family=1,
                x0=index * 0.25,
                y0=0.0,
                x1=index * 0.25,
                y1=1.0,
                sort_order=index,
                verification=GridAxis.Verification.CONFIRMED,
                source=GridAxis.Source.MANUAL,
            )
        recalculate_sheet(sheet)
        return system

    def add_unlinked_entity(self, sheet_id, code, x, y, **fields):
        """Create an occurrence without going through the POST create route."""
        entity = Entity.objects.create(
            sheet_id=sheet_id,
            entity_type=EntityType.objects.get(code=code),
            x=x,
            y=y,
            label=fields.pop("label", f"{code}-{Entity.objects.count() + 1}"),
            **fields,
        )
        return entity


class BillGenerationTests(TakeoffBase):
    def test_generate_groups_by_category_tag_subtype_and_confirmed_attributes(self):
        d1 = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01", subtype="single_swing")
        d2 = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.1, tag="D01", subtype="single_swing")
        d3 = self.mark(self.sheets[1]["id"], "D01", 0.3, 0.1, tag="D01", subtype="single_swing")
        w1 = self.mark(self.sheets[0]["id"], "W01", 0.4, 0.1, tag="W01", subtype="sliding")
        op = self.mark(self.sheets[0]["id"], "OP", 0.5, 0.1)
        wall = self.json_post(
            f"/api/sheets/{self.sheets[0]['id']}/entities",
            {
                "entity_type_id": self.types["WALL"]["id"],
                "points": [[0.1, 0.5], [0.4, 0.5]],
            },
        )
        self.assertEqual(wall.status_code, 200, wall.content)

        summary = self.generate()
        self.assertEqual(summary["created_items"], 3)
        self.assertEqual(summary["updated_items"], 0)
        self.assertEqual(summary["removed_items"], 0)
        self.assertEqual(summary["assigned"], 5)
        self.assertEqual(summary["conflicts"], 0)
        self.assertEqual(len(summary["affected_item_ids"]), 3)

        doors = self.section_by_category("door")
        windows = self.section_by_category("window")
        openings = self.section_by_category("opening")
        self.assertEqual((doors["code"], doors["title"]), ("D", "Doors"))
        self.assertEqual((windows["code"], windows["title"]), ("W", "Windows"))
        self.assertEqual((openings["code"], openings["title"]), ("X", "Unclassified openings"))

        door_item = doors["items"][0]
        self.assertEqual(door_item["code"], "D.01")
        self.assertEqual(door_item["unit"], "No.")
        self.assertIsNone(door_item["rate"])
        self.assertEqual(door_item["origin"], "generated")
        self.assertEqual(door_item["description_source"], "generated")
        self.assertEqual(door_item["group_key"], "door|D01|single_swing|")
        self.assertEqual(
            door_item["description"],
            "Door, single swing, type D01. Material: to be confirmed. Size: to be confirmed.",
        )
        self.assertEqual(door_item["linked_count"], 3)
        self.assertEqual(door_item["flags"], ["contains_unverified"])
        self.assertEqual(door_item["confirmed_count"], 0)
        self.assertEqual(door_item["pending_count"], 3)

        window_item = windows["items"][0]
        self.assertEqual(window_item["code"], "W.01")
        self.assertEqual(window_item["group_key"], "window|W01|sliding|")
        self.assertEqual(
            window_item["description"],
            "Window, sliding, type W01. Material: to be confirmed. Size: to be confirmed.",
        )

        opening_item = openings["items"][0]
        self.assertEqual(opening_item["code"], "X.01")
        self.assertEqual(opening_item["group_key"], "opening|untagged|unknown|")
        self.assertEqual(
            opening_item["description"],
            "Unclassified opening, untagged. Material: to be confirmed. Size: to be confirmed.",
        )

        for entity in (d1, d2, d3, w1, op):
            stored = Entity.objects.get(id=entity["id"])
            self.assertEqual(stored.boq_assignment, "auto")
            self.assertIsNotNone(stored.boq_item_id)
        self.assertIsNone(Entity.objects.get(id=wall.json()["id"]).boq_item_id)

        # Regenerating is idempotent.
        second = self.generate()
        self.assertEqual(
            (second["created_items"], second["updated_items"], second["removed_items"], second["assigned"]),
            (0, 0, 0, 0),
        )
        self.assertEqual(self.item_row(door_item["id"])["id"], door_item["id"])

    def test_confirmed_attributes_feed_description_and_keep_conflicts_separate(self):
        attrs = {
            "material": {"value": "Timber", "confirmed": True, "source": "user"},
            "width_mm": {"value": "900", "confirmed": True, "source": "schedule"},
            "height_mm": {"value": "2100", "confirmed": True, "source": "schedule"},
            "finish": {"value": "Paint", "confirmed": True, "source": "user"},
            "fire_rating": {"value": "FD30", "confirmed": False, "source": "schedule"},
        }
        self.mark(
            self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01", subtype="single_swing", attributes=attrs
        )
        # Same tag and class on another sheet joins the same row.
        self.mark(
            self.sheets[1]["id"], "D01", 0.2, 0.1, tag="D01", subtype="single_swing", attributes=attrs
        )
        # Same tag but only an *unconfirmed* material: different group key.
        self.mark(
            self.sheets[0]["id"],
            "D01",
            0.3,
            0.1,
            tag="D01",
            subtype="single_swing",
            attributes={"material": {"value": "Oak", "confirmed": False, "source": "detector"}},
        )
        summary = self.generate()
        self.assertEqual(summary["created_items"], 2)
        self.assertEqual(summary["conflicts"], 2)

        door_items = self.section_by_category("door")["items"]
        by_key = {item["group_key"]: item for item in door_items}
        self.assertIn("door|D01|single_swing|finish=Paint|height_mm=2100|material=Timber|width_mm=900", by_key)
        self.assertIn("door|D01|single_swing|", by_key)
        rich = by_key["door|D01|single_swing|finish=Paint|height_mm=2100|material=Timber|width_mm=900"]
        self.assertEqual(rich["linked_count"], 2)
        self.assertEqual(
            rich["description"],
            "Door, single swing, type D01. Material: Timber. Size: 900 x 2100 mm. Finish: Paint.",
        )
        self.assertNotIn("FD30", rich["description"])
        poor = by_key["door|D01|single_swing|"]
        self.assertEqual(
            poor["description"],
            "Door, single swing, type D01. Material: to be confirmed. Size: to be confirmed.",
        )
        self.assertIn("conflicting_specification", rich["flags"])
        self.assertIn("conflicting_specification", poor["flags"])

    def test_user_description_and_rate_survive_regenerate_and_new_occurrence_joins(self):
        first = self.mark(
            self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01", subtype="single_swing"
        )
        self.generate()
        item_id = self.section_by_category("door")["items"][0]["id"]
        self.patch_item(
            item_id, {"description": "Door, hardwood, 900mm", "rate": "150.50"}
        )
        row = self.item_row(item_id)
        self.assertEqual(row["description_source"], "user")
        self.assertEqual(row["rate"], "150.50")

        # A new occurrence in the same group joins the existing row on regeneration.
        self.add_unlinked_entity(
            self.sheets[1]["id"], "D01", 0.4, 0.4, tag="D01", subtype="single_swing"
        )
        summary = self.generate()
        self.assertEqual(summary["created_items"], 0)
        self.assertEqual(summary["assigned"], 1)
        row = self.item_row(item_id)
        self.assertEqual(row["linked_count"], 2)
        self.assertEqual(row["description"], "Door, hardwood, 900mm")
        self.assertEqual(row["description_source"], "user")
        self.assertEqual(row["rate"], "150.50")

        # A new group gets the next running code; the existing code is kept.
        self.patch_item(item_id, {"code": "DOOR-1"})
        self.add_unlinked_entity(
            self.sheets[1]["id"], "D01", 0.5, 0.4, tag="D02", subtype="single_swing"
        )
        summary = self.generate()
        self.assertEqual(summary["created_items"], 1)
        items = self.section_by_category("door")["items"]
        codes = sorted(item["code"] for item in items)
        self.assertEqual(codes, ["D.01", "DOOR-1"])
        new_item = next(item for item in items if item["code"] == "D.01")
        self.assertEqual(new_item["group_key"], "door|D02|single_swing|")
        self.assertEqual(new_item["rate"], None)
        self.assertEqual(self.item_row(item_id)["code"], "DOOR-1")

    def test_manual_links_never_moved_rejected_and_excluded_sheets_not_counted(self):
        section = self.manual_section()
        manual_item = self.create_item(section["id"], code="M.01")
        manual_door = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01")
        self.link(manual_item["id"], [manual_door["id"]])

        eligible = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.1, tag="D01")
        rejected = self.mark(self.sheets[0]["id"], "D01", 0.3, 0.1, tag="D01")
        self.reject(rejected["id"], "duplicate")
        excluded = self.mark(self.sheets[1]["id"], "D01", 0.4, 0.1, tag="D01")
        response = self.json_patch(
            f"/api/sheets/{self.sheets[1]['id']}", {"counts_toward_quantities": False}
        )
        self.assertEqual(response.status_code, 200, response.content)

        summary = self.generate()
        self.assertEqual(summary["assigned"], 1)
        generated = self.section_by_category("door")["items"][0]
        self.assertEqual(generated["linked_count"], 1)

        manual_after = self.item_row(manual_item["id"])
        self.assertEqual(manual_after["linked_count"], 1)
        self.assertEqual(Entity.objects.get(id=manual_door["id"]).boq_assignment, "manual")
        self.assertEqual(str(Entity.objects.get(id=manual_door["id"]).boq_item_id), manual_item["id"])
        self.assertEqual(str(Entity.objects.get(id=eligible["id"]).boq_item_id), generated["id"])
        self.assertIsNone(Entity.objects.get(id=rejected["id"]).boq_item_id)
        self.assertIsNone(Entity.objects.get(id=excluded["id"]).boq_item_id)

    def test_generate_sheet_ids_scope_and_failures(self):
        a = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01")
        b = self.mark(self.sheets[1]["id"], "D01", 0.2, 0.1, tag="D01")
        summary = self.generate(sheet_ids=[self.sheets[0]["id"]])
        self.assertEqual(summary["assigned"], 1)
        row_id = summary["affected_item_ids"][0]
        self.assertEqual(self.item_row(row_id)["linked_count"], 1)
        self.assertIsNone(Entity.objects.get(id=b["id"]).boq_item_id)
        self.generate()
        self.assertEqual(self.item_row(row_id)["linked_count"], 2)

        self.generate(sheet_ids=["not-a-uuid"], expect=400)
        self.generate(sheet_ids="not-a-list", expect=400)
        self.generate(sheet_ids=["00000000-0000-0000-0000-000000000000"], expect=400)
        other = self.create_project("Other")
        other_drawing = self.upload_blank(other["id"], pages=1)
        self.generate(sheet_ids=[other_drawing["sheets"][0]["id"]], expect=400)

        missing = self.json_post(
            "/api/projects/00000000-0000-0000-0000-000000000000/boq/generate", {}
        )
        self.assertEqual(missing.status_code, 404)
        bad_json = self.client.post(
            f"/api/projects/{self.project['id']}/boq/generate",
            data="{",
            content_type="application/json",
        )
        self.assertEqual(bad_json.status_code, 400)

    def test_empty_generated_rows_removed_and_evidence_kept(self):
        # Generate once on an empty project to create the three generated sections.
        self.generate()
        doors = BOQSection.objects.get(
            project=self.project_obj, generated_category="door"
        )
        removable = BOQItem.objects.create(
            section=doors,
            code="D.90",
            description="Door, untagged.",
            origin="generated",
            description_source="generated",
            group_key="door|ZZZ|unknown|",
        )
        rated = BOQItem.objects.create(
            section=doors,
            code="D.91",
            description="Door, untagged.",
            rate=Decimal("10.00"),
            origin="generated",
            description_source="generated",
            group_key="door|YYY|unknown|",
        )
        door = self.add_unlinked_entity(self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01")
        summary = self.generate()
        self.assertEqual(summary["removed_items"], 1)
        self.assertIn(str(removable.id), summary["affected_item_ids"])
        self.assertFalse(BOQItem.objects.filter(id=removable.id).exists())
        door.refresh_from_db()
        row_id = str(door.boq_item_id)
        self.assertIsNotNone(door.boq_item_id)
        self.reject(str(door.id), "not a door")

        summary = self.generate()
        self.assertEqual(summary["removed_items"], 0)
        rated_after = self.item_row(str(rated.id))
        self.assertEqual(rated_after["flags"], ["empty"])
        kept = self.item_row(str(row_id))
        self.assertEqual(kept["linked_count"], 0)
        self.assertEqual(kept["rejected_count"], 1)
        self.assertIn("empty", kept["flags"])
        self.assertEqual(str(Entity.objects.get(id=door.id).boq_item_id), row_id)

        # A row emptied by deleting its occurrence has no evidence to keep and is removed.
        other = self.add_unlinked_entity(self.sheets[0]["id"], "D01", 0.5, 0.5, tag="DEL")
        self.generate()
        other.refresh_from_db()
        other_row = str(other.boq_item_id)
        self.assertIsNotNone(other.boq_item_id)
        response = self.client.delete(f"/api/entities/{other.id}")
        self.assertEqual(response.status_code, 200)
        summary = self.generate()
        self.assertEqual(summary["removed_items"], 1)
        self.assertFalse(BOQItem.objects.filter(id=other_row).exists())

    def test_generate_undo_and_redo_is_one_group(self):
        self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01", subtype="single_swing")
        self.mark(self.sheets[1]["id"], "W01", 0.2, 0.1, tag="W01")
        self.generate()
        item_ids = {item["id"] for item in self.flat_items()}
        section_ids = {section["id"] for section in self.bill()["sections"]}
        entity_ids = set(Entity.objects.values_list("id", flat=True))

        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(BOQItem.objects.filter(section__project=self.project_obj).count(), 0)
        self.assertEqual(BOQSection.objects.filter(project=self.project_obj).count(), 0)
        for entity in Entity.objects.filter(id__in=entity_ids):
            self.assertIsNone(entity.boq_item_id)
            self.assertEqual(entity.boq_assignment, "")

        self.assertEqual(self.redo().status_code, 200)
        self.assertEqual({item["id"] for item in self.flat_items()}, item_ids)
        self.assertEqual({section["id"] for section in self.bill()["sections"]}, section_ids)
        for entity in Entity.objects.filter(id__in=entity_ids):
            self.assertIsNotNone(entity.boq_item_id)
            self.assertEqual(entity.boq_assignment, "auto")
        self.assertEqual(self.redo().status_code, 409)

    def test_existing_generated_section_survives_undo(self):
        section = BOQSection.objects.create(
            project=self.project_obj,
            code="D",
            title="Doors",
            generated_category="door",
            sort_order=0,
        )
        self.add_unlinked_entity(self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01")
        summary = self.generate()
        self.assertEqual(summary["created_items"], 1)
        self.assertEqual(self.undo().status_code, 200)
        self.assertTrue(BOQSection.objects.filter(id=section.id).exists())
        self.assertEqual(BOQItem.objects.filter(section=section).count(), 0)


class ItemOperationTests(TakeoffBase):
    def setUp(self):
        super().setUp()
        self.section = self.manual_section()

    def test_merge_items_moves_occurrences_sums_adjustments_and_undo_redo(self):
        target = self.create_item(self.section["id"], code="M.01", rate="100.00")
        source1 = self.create_item(self.section["id"], code="M.02")
        source2 = self.create_item(self.section["id"], code="M.03")
        e1 = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1)
        e2 = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.1)
        e3 = self.mark(self.sheets[0]["id"], "D01", 0.3, 0.1)
        e4 = self.mark(self.sheets[1]["id"], "D01", 0.4, 0.1)
        self.link(source1["id"], [e1["id"], e2["id"]])
        self.link(source2["id"], [e3["id"], e4["id"]])
        self.reject(e4["id"], "duplicate")
        self.patch_item(target["id"], {"quantity_adjustment": "1", "adjustment_reason": "Existing"})
        self.patch_item(source1["id"], {"quantity_adjustment": "2", "adjustment_reason": "Spare"})
        self.patch_item(source2["id"], {"quantity_adjustment": "1"})
        self.client.post(f"/api/items/{target['id']}/verify")

        response = self.json_post(
            "/api/boq/items/merge",
            {"target_id": target["id"], "source_ids": [source1["id"], source2["id"]]},
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(
            body["affected_item_ids"], [target["id"], source1["id"], source2["id"]]
        )
        self.assertEqual(body["item"]["id"], target["id"])
        self.assertFalse(BOQItem.objects.filter(id__in=[source1["id"], source2["id"]]).exists())

        row = self.item_row(target["id"])
        self.assertEqual(row["linked_count"], 3)
        self.assertEqual(row["rejected_count"], 1)
        self.assertEqual(row["quantity_adjustment"], "4.000")
        self.assertEqual(row["effective_quantity"], "7.000")
        self.assertEqual(row["verification_state"], "unverified")
        audit = [a for a in row["adjustments"] if a["kind"] == "adjustment"]
        self.assertEqual(audit[0]["previous_value"], "1.000")
        self.assertEqual(audit[0]["new_value"], "4.000")
        self.assertIn("Merged from M.02, M.03", audit[0]["reason"])
        self.assertIn("Spare", audit[0]["reason"])
        for entity_id in (e1["id"], e2["id"], e3["id"], e4["id"]):
            stored = Entity.objects.get(id=entity_id)
            self.assertEqual(str(stored.boq_item_id), target["id"])
            self.assertEqual(stored.boq_assignment, "manual")

        # Undo restores the source rows, their occurrences and the target adjustment.
        self.assertEqual(self.undo().status_code, 200)
        self.assertTrue(BOQItem.objects.filter(id=source1["id"]).exists())
        self.assertTrue(BOQItem.objects.filter(id=source2["id"]).exists())
        self.assertEqual(self.item_row(target["id"])["quantity_adjustment"], "1.000")
        self.assertEqual(self.item_row(source1["id"])["linked_count"], 2)
        self.assertEqual(self.item_row(source2["id"])["linked_count"], 1)
        self.assertEqual(str(Entity.objects.get(id=e1["id"]).boq_item_id), source1["id"])
        self.assertEqual(str(Entity.objects.get(id=e4["id"]).boq_item_id), source2["id"])
        # Redo merges again.
        self.assertEqual(self.redo().status_code, 200)
        self.assertFalse(BOQItem.objects.filter(id__in=[source1["id"], source2["id"]]).exists())
        self.assertEqual(self.item_row(target["id"])["linked_count"], 3)

    def test_merge_items_failure_paths(self):
        target = self.create_item(self.section["id"], code="M.01")
        source = self.create_item(self.section["id"], code="M.02")
        door = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1)
        self.link(source["id"], [door["id"]])
        self.patch_item(source["id"], {"override_quantity": "5", "override_reason": "measured"})

        override = self.json_post(
            "/api/boq/items/merge", {"target_id": target["id"], "source_ids": [source["id"]]}
        )
        self.assertEqual(override.status_code, 409, override.content)
        self.assertIn("override", override.json()["detail"].lower())
        self.assertEqual(str(Entity.objects.get(id=door["id"]).boq_item_id), source["id"])

        self.assertEqual(
            self.json_post(
                "/api/boq/items/merge", {"target_id": target["id"], "source_ids": [target["id"]]}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.json_post("/api/boq/items/merge", {"target_id": target["id"], "source_ids": []}).status_code,
            400,
        )
        self.assertEqual(
            self.json_post("/api/boq/items/merge", {"target_id": "nope", "source_ids": [source["id"]]}).status_code,
            400,
        )
        self.assertEqual(
            self.json_post(
                "/api/boq/items/merge",
                {"target_id": target["id"], "source_ids": ["00000000-0000-0000-0000-000000000000"]},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.json_post(
                "/api/boq/items/merge",
                {"target_id": "00000000-0000-0000-0000-000000000000", "source_ids": [source["id"]]},
            ).status_code,
            404,
        )

        other = self.create_project("Other")
        other_drawing = self.upload_blank(other["id"], pages=1)
        other_section = self.json_post(
            f"/api/projects/{other['id']}/sections", {"code": "O", "title": "Other"}
        ).json()
        other_item = self.create_item(other_section["id"], code="O.01")
        cross = self.json_post(
            "/api/boq/items/merge", {"target_id": target["id"], "source_ids": [other_item["id"]]}
        )
        self.assertEqual(cross.status_code, 400)
        self.assertEqual(other_drawing["page_count"], 1)

    def test_split_item_creates_row_moves_occurrences_and_undo_redo(self):
        item = self.create_item(
            self.section["id"], code="M.01", description="Door", unit="No.", rate="20.00"
        )
        e1 = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1)
        e2 = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.1)
        e3 = self.mark(self.sheets[0]["id"], "D01", 0.3, 0.1)
        self.link(item["id"], [e1["id"], e2["id"], e3["id"]])
        self.client.post(f"/api/items/{item['id']}/verify")
        self.assertEqual(self.item_row(item["id"])["verification_state"], "verified")

        response = self.json_post(
            f"/api/boq/items/{item['id']}/split",
            {"entity_ids": [e1["id"], e2["id"]]},
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        new_id = body["new_item_id"]
        self.assertEqual(body["affected_item_ids"], [item["id"], new_id])
        new_row = body["new_item"]
        self.assertEqual(new_row["section_id"], item["section_id"])
        self.assertEqual(new_row["description"], "Door (split)")
        self.assertEqual((new_row["unit"], new_row["rate"]), ("No.", "20.00"))
        self.assertEqual(new_row["origin"], "manual")
        self.assertEqual(new_row["description_source"], "user")
        self.assertEqual(new_row["group_key"], "")
        self.assertEqual(new_row["linked_count"], 2)
        original = self.item_row(item["id"])
        self.assertEqual(original["linked_count"], 1)
        self.assertEqual(original["verification_state"], "unverified")
        for entity_id in (e1["id"], e2["id"]):
            stored = Entity.objects.get(id=entity_id)
            self.assertEqual(str(stored.boq_item_id), new_id)
            self.assertEqual(stored.boq_assignment, "manual")
        self.assertEqual(str(Entity.objects.get(id=e3["id"]).boq_item_id), item["id"])

        # Undo removes the new row and moves the occurrences back.
        self.assertEqual(self.undo().status_code, 200)
        self.assertFalse(BOQItem.objects.filter(id=new_id).exists())
        self.assertEqual(self.item_row(item["id"])["linked_count"], 3)
        self.assertEqual(str(Entity.objects.get(id=e1["id"]).boq_item_id), item["id"])
        self.assertEqual(self.redo().status_code, 200)
        self.assertTrue(BOQItem.objects.filter(id=new_id).exists())
        self.assertEqual(self.item_row(new_id)["linked_count"], 2)

        # A supplied description is used verbatim.
        second = self.json_post(
            f"/api/boq/items/{item['id']}/split",
            {"entity_ids": [e3["id"]], "description": "Door, side entrance"},
        )
        self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(second.json()["new_item"]["description"], "Door, side entrance")

    def test_split_item_failure_paths(self):
        item = self.create_item(self.section["id"], code="M.01")
        other_item = self.create_item(self.section["id"], code="M.02")
        door = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1)
        self.link(other_item["id"], [door["id"]])
        unlinked = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.1)

        self.assertEqual(
            self.json_post(f"/api/boq/items/{item['id']}/split", {}).status_code, 400
        )
        self.assertEqual(
            self.json_post(f"/api/boq/items/{item['id']}/split", {"entity_ids": []}).status_code, 400
        )
        self.assertEqual(
            self.json_post(
                f"/api/boq/items/{item['id']}/split", {"entity_ids": [door["id"]]}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.json_post(
                f"/api/boq/items/{item['id']}/split", {"entity_ids": [unlinked["id"]]}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.json_post(
                "/api/boq/items/00000000-0000-0000-0000-000000000000/split",
                {"entity_ids": [door["id"]]},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.json_post(
                f"/api/boq/items/{item['id']}/split", {"entity_ids": ["bad"]}
            ).status_code,
            400,
        )
        other = self.create_project("Other")
        other_drawing = self.upload_blank(other["id"], pages=1)
        other_door = self.mark(other_drawing["sheets"][0]["id"], "D01", 0.1, 0.1)
        self.assertEqual(
            self.json_post(
                f"/api/boq/items/{item['id']}/split", {"entity_ids": [other_door["id"]]}
            ).status_code,
            400,
        )

    def test_reassign_moves_occurrences_between_rows_and_undo_redo(self):
        target = self.create_item(self.section["id"], code="M.01", rate="50.00")
        source = self.create_item(self.section["id"], code="M.02", rate="50.00")
        e1 = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1)
        e2 = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.1)
        self.link(source["id"], [e1["id"], e2["id"]])
        self.client.post(f"/api/items/{source['id']}/verify")
        self.client.post(f"/api/items/{target['id']}/verify")

        response = self.json_post(
            f"/api/boq/items/{target['id']}/reassign", {"entity_ids": [e1["id"]]}
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["affected_item_ids"], [target["id"], source["id"]])
        self.assertEqual(self.item_row(source["id"])["linked_count"], 1)
        self.assertEqual(self.item_row(target["id"])["linked_count"], 1)
        self.assertEqual(self.item_row(source["id"])["verification_state"], "unverified")
        self.assertEqual(self.item_row(target["id"])["verification_state"], "unverified")
        stored = Entity.objects.get(id=e1["id"])
        self.assertEqual((str(stored.boq_item_id), stored.boq_assignment), (target["id"], "manual"))

        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(self.item_row(source["id"])["linked_count"], 2)
        self.assertEqual(self.item_row(target["id"])["linked_count"], 0)
        self.assertEqual(str(Entity.objects.get(id=e1["id"]).boq_item_id), source["id"])
        self.assertEqual(self.redo().status_code, 200)
        self.assertEqual(self.item_row(target["id"])["linked_count"], 1)

        self.assertEqual(
            self.json_post(
                f"/api/boq/items/{target['id']}/reassign", {"entity_ids": []}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.json_post(
                "/api/boq/items/00000000-0000-0000-0000-000000000000/reassign",
                {"entity_ids": [e2["id"]]},
            ).status_code,
            404,
        )
        other = self.create_project("Other")
        other_drawing = self.upload_blank(other["id"], pages=1)
        other_door = self.mark(other_drawing["sheets"][0]["id"], "D01", 0.1, 0.1)
        self.assertEqual(
            self.json_post(
                f"/api/boq/items/{target['id']}/reassign", {"entity_ids": [other_door["id"]]}
            ).status_code,
            400,
        )


class CorrectionTests(TakeoffBase):
    def test_confirm_reject_restore_endpoints_and_undo_redo(self):
        section = self.manual_section()
        item = self.create_item(section["id"], code="M.01", rate="10.00")
        e1 = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1)
        e2 = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.1)
        self.link(item["id"], [e1["id"], e2["id"]])

        rejected = self.reject(e1["id"], "not on plan")
        self.assertEqual(rejected["affected_item_ids"], [item["id"]])
        stored = Entity.objects.get(id=e1["id"])
        self.assertEqual(stored.verification, "rejected")
        self.assertEqual(stored.rejection_reason, "not on plan")
        self.assertIsNone(stored.verified_at)
        self.assertEqual(str(stored.boq_item_id), item["id"])  # evidence kept
        row = self.item_row(item["id"])
        self.assertEqual((row["linked_count"], row["rejected_count"], row["pending_count"]), (1, 1, 1))
        self.assertEqual(row["derived_quantity"], "1.000")
        self.assertEqual(row["amount"], "10.00")

        confirmed = self.confirm(e2["id"])
        self.assertEqual(confirmed["affected_item_ids"], [item["id"]])
        stored = Entity.objects.get(id=e2["id"])
        self.assertEqual(stored.verification, "verified")
        self.assertIsNotNone(stored.verified_at)
        row = self.item_row(item["id"])
        self.assertEqual((row["confirmed_count"], row["pending_count"], row["rejected_count"]), (1, 0, 1))
        self.assertNotIn("contains_unverified", row["flags"])

        restored = self.restore(e1["id"])
        self.assertEqual(restored["affected_item_ids"], [item["id"]])
        stored = Entity.objects.get(id=e1["id"])
        self.assertEqual(stored.verification, "unverified")
        self.assertEqual(stored.rejection_reason, "")
        self.assertEqual(self.item_row(item["id"])["linked_count"], 2)

        # One undo reverts the restore; one undo reverts the confirm.
        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=e1["id"]).verification, "rejected")
        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=e2["id"]).verification, "unverified")
        self.assertEqual(self.redo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=e2["id"]).verification, "verified")
        self.assertEqual(self.redo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=e1["id"]).verification, "unverified")

        # Rejecting through the endpoint keeps verified_at clear and clears on confirm.
        self.reject(e2["id"], "changed mind")
        self.confirm(e2["id"])
        stored = Entity.objects.get(id=e2["id"])
        self.assertEqual(stored.verification, "verified")
        self.assertEqual(stored.rejection_reason, "")

    def test_bulk_actions_and_failure_paths(self):
        section = self.manual_section()
        item = self.create_item(section["id"], code="M.01")
        doors = [self.mark(self.sheets[0]["id"], "D01", 0.1 + i * 0.1, 0.1) for i in range(3)]
        self.link(item["id"], [d["id"] for d in doors])

        response = self.json_post(
            "/api/entities/bulk",
            {"entity_ids": [doors[0]["id"], doors[1]["id"]], "action": "confirm"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["affected_item_ids"], [item["id"]])
        self.assertEqual(response.json()["count"], 2)
        self.assertEqual(
            set(Entity.objects.filter(id__in=[doors[0]["id"], doors[1]["id"]]).values_list("verification", flat=True)),
            {"verified"},
        )

        response = self.json_post(
            "/api/entities/bulk",
            {"entity_ids": [doors[0]["id"]], "action": "reject", "reason": "bulk reject"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        stored = Entity.objects.get(id=doors[0]["id"])
        self.assertEqual((stored.verification, stored.rejection_reason), ("rejected", "bulk reject"))

        response = self.json_post(
            "/api/entities/bulk",
            {"entity_ids": [doors[0]["id"]], "action": "restore"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Entity.objects.get(id=doors[0]["id"]).verification, "unverified")

        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=doors[0]["id"]).verification, "rejected")
        self.assertEqual(self.redo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=doors[0]["id"]).verification, "unverified")

        # Failure paths.
        self.assertEqual(
            self.json_post("/api/entities/bulk", {"entity_ids": [doors[0]["id"]], "action": "bogus"}).status_code,
            400,
        )
        self.assertEqual(
            self.json_post("/api/entities/bulk", {"entity_ids": [], "action": "confirm"}).status_code,
            400,
        )
        self.assertEqual(
            self.json_post("/api/entities/bulk", {"action": "confirm"}).status_code, 400
        )
        self.assertEqual(
            self.json_post(
                "/api/entities/bulk",
                {"entity_ids": ["00000000-0000-0000-0000-000000000000"], "action": "confirm"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.json_post("/api/entities/bulk", {"entity_ids": ["nope"], "action": "confirm"}).status_code,
            400,
        )
        for path in ("confirm", "restore"):
            self.assertEqual(
                self.client.post(f"/api/entities/00000000-0000-0000-0000-000000000000/{path}").status_code,
                404,
            )
        self.assertEqual(
            self.json_post(
                "/api/entities/00000000-0000-0000-0000-000000000000/reject", {"reason": "x"}
            ).status_code,
            404,
        )

    def test_merge_entities_rejects_absorbed_keeps_evidence_and_undo_redo(self):
        section = self.manual_section()
        item = self.create_item(section["id"], code="M.01", rate="100.00")
        keep = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1)
        absorbed = self.mark(self.sheets[0]["id"], "D01", 0.12, 0.1)
        absorbed2 = self.mark(self.sheets[0]["id"], "D01", 0.14, 0.1)
        Entity.objects.filter(id=absorbed["id"]).update(evidence={"detector": "A", "raw_score": 0.8})
        Entity.objects.filter(id=absorbed2["id"]).update(evidence={"detector": "B", "raw_score": 0.6})
        self.link(item["id"], [keep["id"], absorbed["id"], absorbed2["id"]])
        self.client.post(f"/api/items/{item['id']}/verify")

        response = self.json_post(
            "/api/entities/merge",
            {"keep_id": keep["id"], "absorb_ids": [absorbed["id"], absorbed2["id"]]},
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["affected_item_ids"], [item["id"]])
        self.assertEqual(body["merged_count"], 2)
        self.assertEqual(self.item_row(item["id"])["linked_count"], 1)
        self.assertEqual(self.item_row(item["id"])["rejected_count"], 2)
        self.assertEqual(self.item_row(item["id"])["verification_state"], "unverified")

        keep_obj = Entity.objects.get(id=keep["id"])
        self.assertEqual(len(keep_obj.evidence["merged"]), 2)
        self.assertEqual(keep_obj.evidence["merged"][0]["detector"], "A")
        for eid in (absorbed["id"], absorbed2["id"]):
            obj = Entity.objects.get(id=eid)
            self.assertEqual(obj.verification, "rejected")
            self.assertEqual(obj.duplicate_of_id, keep_obj.id)
            self.assertIn("Merged into", obj.rejection_reason)
            self.assertEqual(str(obj.boq_item_id), item["id"])

        self.assertEqual(self.undo().status_code, 200)
        for eid in (absorbed["id"], absorbed2["id"]):
            obj = Entity.objects.get(id=eid)
            self.assertEqual(obj.verification, "unverified")
            self.assertIsNone(obj.duplicate_of_id)
            self.assertEqual(obj.rejection_reason, "")
        keep_obj.refresh_from_db()
        self.assertNotIn("merged", keep_obj.evidence)
        self.assertEqual(self.item_row(item["id"])["linked_count"], 3)
        self.assertEqual(self.redo().status_code, 200)
        self.assertEqual(self.item_row(item["id"])["linked_count"], 1)

    def test_merge_entities_failure_paths(self):
        keep = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1)
        other = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.1)
        self.assertEqual(
            self.json_post(
                "/api/entities/merge", {"keep_id": keep["id"], "absorb_ids": [keep["id"]]}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.json_post("/api/entities/merge", {"keep_id": keep["id"], "absorb_ids": []}).status_code,
            400,
        )
        self.assertEqual(
            self.json_post("/api/entities/merge", {"keep_id": "bad", "absorb_ids": [other["id"]]}).status_code,
            400,
        )
        self.assertEqual(
            self.json_post(
                "/api/entities/merge",
                {"keep_id": "00000000-0000-0000-0000-000000000000", "absorb_ids": [other["id"]]},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.json_post(
                "/api/entities/merge",
                {"keep_id": keep["id"], "absorb_ids": ["00000000-0000-0000-0000-000000000000"]},
            ).status_code,
            404,
        )
        other_project = self.create_project("Other")
        other_drawing = self.upload_blank(other_project["id"], pages=1)
        cross = self.mark(other_drawing["sheets"][0]["id"], "D01", 0.1, 0.1)
        self.assertEqual(
            self.json_post(
                "/api/entities/merge", {"keep_id": keep["id"], "absorb_ids": [cross["id"]]}
            ).status_code,
            400,
        )

    def test_split_entity_parts_and_bboxes_with_undo_redo(self):
        section = self.manual_section()
        item = self.create_item(section["id"], code="M.01", rate="25.00")
        attrs = {"material": {"value": "Timber", "confirmed": True, "source": "user"}}
        door = self.mark(
            self.sheets[0]["id"],
            "D01",
            0.3,
            0.3,
            tag="D01",
            subtype="single_swing",
            attributes=attrs,
            bbox=[0.2, 0.2, 0.4, 0.4],
        )
        self.link(item["id"], [door["id"]])
        self.client.post(f"/api/items/{item['id']}/verify")

        response = self.json_post(f"/api/entities/{door['id']}/split", {"parts": 3})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["split_count"], 2)
        self.assertEqual(body["affected_item_ids"], [item["id"]])
        self.assertEqual(len(body["new_entities"]), 2)
        self.assertEqual(self.item_row(item["id"])["linked_count"], 3)
        self.assertEqual(self.item_row(item["id"])["verification_state"], "unverified")
        self.assertAlmostEqual(body["entity"]["bbox"][0], 0.2)
        self.assertAlmostEqual(body["entity"]["bbox"][2], 0.266667)
        self.assertAlmostEqual(body["entity"]["x"], (0.2 + 0.266667) / 2, places=5)
        for new in body["new_entities"]:
            self.assertEqual(new["entity_type_id"], door["entity_type_id"])
            self.assertEqual(new["tag"], "D01")
            self.assertEqual(new["subtype"], "single_swing")
            self.assertEqual(new["attributes"]["material"]["value"], "Timber")
            self.assertEqual(new["boq_item_id"], item["id"])
            self.assertEqual(new["boq_assignment"], "manual")
            self.assertEqual(new["source"], "manual")
            self.assertEqual(new["verification"], "unverified")
            self.assertEqual(len(new["bbox"]), 4)
        self.assertEqual(len({e["label"] for e in [body["entity"], *body["new_entities"]]}), 3)
        self.assertAlmostEqual(body["new_entities"][0]["bbox"][0], 0.266667)
        self.assertAlmostEqual(body["new_entities"][1]["bbox"][2], 0.4)

        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(self.item_row(item["id"])["linked_count"], 1)
        original = Entity.objects.get(id=door["id"])
        self.assertEqual(original.bbox, [0.2, 0.2, 0.4, 0.4])
        self.assertEqual(Entity.objects.filter(sheet_id=self.sheets[0]["id"]).count(), 1)
        self.assertEqual(self.redo().status_code, 200)
        self.assertEqual(self.item_row(item["id"])["linked_count"], 3)
        self.assertEqual(Entity.objects.filter(sheet_id=self.sheets[0]["id"]).count(), 3)

        # Explicit boxes are used as given: first box for the original, rest for new parts.
        door2 = self.mark(self.sheets[1]["id"], "D01", 0.5, 0.5, tag="D01")
        response = self.json_post(
            f"/api/entities/{door2['id']}/split",
            {"bboxes": [[0.1, 0.1, 0.2, 0.2], [0.2, 0.1, 0.3, 0.2]]},
        )
        self.assertEqual(response.status_code, 200, response.content)
        split = response.json()
        self.assertEqual(split["entity"]["bbox"], [0.1, 0.1, 0.2, 0.2])
        self.assertEqual(split["new_entities"][0]["bbox"], [0.2, 0.1, 0.3, 0.2])
        self.assertEqual(split["affected_item_ids"], [])

    def test_split_entity_failure_paths(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.3, 0.3, bbox=[0.2, 0.2, 0.4, 0.4])
        rejected = self.mark(self.sheets[0]["id"], "D01", 0.5, 0.5)
        self.reject(rejected["id"])
        wall = self.json_post(
            f"/api/sheets/{self.sheets[0]['id']}/entities",
            {"entity_type_id": self.types["WALL"]["id"], "points": [[0.1, 0.1], [0.4, 0.1]]},
        ).json()

        for payload in (
            {},
            {"parts": 1},
            {"parts": 0},
            {"parts": "three"},
            {"parts": True},
            {"bboxes": [[0.1, 0.1, 0.2, 0.2]]},
            {"bboxes": [[0.5, 0.5, 0.4, 0.6], [0.1, 0.1, 0.2, 0.2]]},
            {"parts": 3, "bboxes": [[0.1, 0.1, 0.2, 0.2], [0.2, 0.1, 0.3, 0.2]]},
            {"bboxes": [[0.1, 0.1, 0.2, 0.2], [0.1, 0.1, 0.2, 0.2]]},
        ):
            response = self.json_post(f"/api/entities/{door['id']}/split", payload)
            self.assertEqual(response.status_code, 400, (payload, response.content))
        self.assertEqual(
            self.json_post(f"/api/entities/{rejected['id']}/split", {"parts": 2}).status_code, 400
        )
        self.assertEqual(
            self.json_post(f"/api/entities/{wall['id']}/split", {"parts": 2}).status_code, 400
        )
        self.assertEqual(
            self.json_post(
                "/api/entities/00000000-0000-0000-0000-000000000000/split", {"parts": 2}
            ).status_code,
            404,
        )


class RegroupAndAddMissingTests(TakeoffBase):
    def test_retag_reclassify_and_attribute_change_regroup_auto_links(self):
        a = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01", subtype="single_swing")
        b = self.mark(self.sheets[1]["id"], "D01", 0.2, 0.1, tag="D01", subtype="single_swing")
        self.generate()
        door_section = self.section_by_category("door")
        old_item_id = door_section["items"][0]["id"]
        self.assertEqual(self.item_row(old_item_id)["linked_count"], 2)

        # Retag one occurrence: it moves to a new row; the old row stays.
        self.patch_entity(a["id"], {"tag": "D02"})
        items = {item["group_key"]: item for item in self.section_by_category("door")["items"]}
        self.assertEqual(set(items), {"door|D01|single_swing|", "door|D02|single_swing|"})
        self.assertEqual(items["door|D01|single_swing|"]["id"], old_item_id)
        self.assertEqual(items["door|D01|single_swing|"]["linked_count"], 1)
        new_row = items["door|D02|single_swing|"]
        self.assertEqual(new_row["linked_count"], 1)
        self.assertEqual(
            new_row["description"],
            "Door, single swing, type D02. Material: to be confirmed. Size: to be confirmed.",
        )
        self.assertEqual(str(Entity.objects.get(id=a["id"]).boq_item_id), new_row["id"])
        self.assertEqual(Entity.objects.get(id=a["id"]).boq_assignment, "auto")

        # One undo reverts both the tag edit and the move (and deletes the new row).
        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=a["id"]).tag, "D01")
        self.assertEqual(str(Entity.objects.get(id=a["id"]).boq_item_id), old_item_id)
        self.assertFalse(BOQItem.objects.filter(id=new_row["id"]).exists())
        self.assertEqual(self.item_row(old_item_id)["linked_count"], 2)
        self.assertEqual(self.redo().status_code, 200)
        self.assertEqual(str(Entity.objects.get(id=a["id"]).boq_item_id), new_row["id"])

        # Retag the second occurrence too: the old row is now empty and removed.
        self.patch_entity(b["id"], {"tag": "D02"})
        self.assertEqual(
            {item["group_key"] for item in self.section_by_category("door")["items"]},
            {"door|D02|single_swing|"},
        )
        self.assertFalse(BOQItem.objects.filter(id=old_item_id).exists())
        self.assertEqual(str(Entity.objects.get(id=b["id"]).boq_item_id), new_row["id"])
        self.assertEqual(self.item_row(new_row["id"])["linked_count"], 2)
        self.assertEqual(self.undo().status_code, 200)
        self.assertTrue(BOQItem.objects.filter(id=old_item_id).exists())
        self.assertEqual(str(Entity.objects.get(id=b["id"]).boq_item_id), old_item_id)
        self.assertEqual(self.item_row(new_row["id"])["linked_count"], 1)
        self.assertEqual(self.redo().status_code, 200)
        self.assertFalse(BOQItem.objects.filter(id=old_item_id).exists())
        self.assertEqual(self.item_row(new_row["id"])["linked_count"], 2)

        # Confirmed attribute change: a different specification row; same tag conflicts.
        attrs = {"material": {"value": "Timber", "confirmed": True, "source": "user"}}
        self.patch_entity(a["id"], {"attributes": attrs})
        items = {item["group_key"]: item for item in self.section_by_category("door")["items"]}
        timber_key = "door|D02|single_swing|material=Timber"
        self.assertIn(timber_key, items)
        self.assertEqual(items[timber_key]["linked_count"], 1)
        self.assertIn("Material: Timber", items[timber_key]["description"])
        for item in items.values():
            self.assertIn("conflicting_specification", item["flags"])
        self.assertEqual(str(Entity.objects.get(id=a["id"]).boq_item_id), items[timber_key]["id"])

        # Clearing the attribute moves it back to the plain row and clears conflicts.
        self.patch_entity(a["id"], {"attributes": None})
        items = {item["group_key"]: item for item in self.section_by_category("door")["items"]}
        self.assertNotIn(timber_key, items)
        self.assertEqual(items["door|D02|single_swing|"]["linked_count"], 2)
        for item in items.values():
            self.assertNotIn("conflicting_specification", item["flags"])

        # Reclassifying to a window moves the occurrence into the Windows section.
        self.patch_entity(a["id"], {"entity_type_id": self.types["W01"]["id"]})
        windows = self.section_by_category("window")
        self.assertEqual(len(windows["items"]), 1)
        window_item = windows["items"][0]
        self.assertEqual(window_item["group_key"], "window|D02|single_swing|")
        self.assertEqual(str(Entity.objects.get(id=a["id"]).boq_item_id), window_item["id"])
        self.assertEqual(Entity.objects.get(id=a["id"]).boq_assignment, "auto")
        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=a["id"]).entity_type.code, "D01")
        self.assertFalse(BOQItem.objects.filter(id=window_item["id"]).exists())
        self.assertEqual(str(Entity.objects.get(id=a["id"]).boq_item_id), items["door|D02|single_swing|"]["id"])

    def test_manual_links_never_moved_but_row_flagged_on_divergence(self):
        section = self.manual_section()
        item = self.create_item(section["id"], code="M.01")
        a = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01")
        b = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.1, tag="D01")
        self.link(item["id"], [a["id"], b["id"]])

        self.patch_entity(a["id"], {"tag": "D02"})
        stored = Entity.objects.get(id=a["id"])
        self.assertEqual((str(stored.boq_item_id), stored.boq_assignment), (item["id"], "manual"))
        row = self.item_row(item["id"])
        self.assertEqual(row["linked_count"], 2)
        self.assertIn("conflicting_specification", row["flags"])
        self.assertEqual(len(self.flat_items()), 1)

        self.patch_entity(b["id"], {"tag": "D02"})
        row = self.item_row(item["id"])
        self.assertNotIn("conflicting_specification", row["flags"])
        self.assertEqual(str(Entity.objects.get(id=b["id"]).boq_item_id), item["id"])

        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=b["id"]).tag, "D01")
        self.assertIn("conflicting_specification", self.item_row(item["id"])["flags"])

    def test_add_missing_entity_auto_places_when_generated_sections_exist(self):
        first = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01", subtype="single_swing")
        self.generate()
        row_id = self.section_by_category("door")["items"][0]["id"]

        added = self.mark(
            self.sheets[0]["id"],
            "D01",
            0.5,
            0.5,
            tag="D01",
            subtype="single_swing",
            verification="verified",
            attributes={"material": {"value": "Timber", "confirmed": False, "source": "user"}},
        )
        self.assertEqual(added["boq_item_id"], row_id)
        self.assertEqual(added["boq_assignment"], "auto")
        self.assertEqual(added["verification"], "verified")
        self.assertIsNotNone(added["verified_at"])
        self.assertEqual(added["attributes"]["material"]["value"], "Timber")
        row = self.item_row(row_id)
        self.assertEqual(row["linked_count"], 2)
        self.assertEqual((row["confirmed_count"], row["pending_count"]), (1, 1))

        # One undo removes the added occurrence and its link.
        self.assertEqual(self.undo().status_code, 200)
        self.assertFalse(Entity.objects.filter(id=added["id"]).exists())
        self.assertEqual(self.item_row(row_id)["linked_count"], 1)
        self.assertEqual(self.redo().status_code, 200)
        self.assertTrue(Entity.objects.filter(id=added["id"]).exists())

        # A new group creates its own generated row; undo removes both in one step.
        new_group = self.mark(self.sheets[1]["id"], "D01", 0.6, 0.5, tag="D99")
        self.assertEqual(new_group["boq_assignment"], "auto")
        self.assertNotEqual(new_group["boq_item_id"], row_id)
        self.assertEqual(new_group["verification"], "unverified")
        new_item_id = new_group["boq_item_id"]
        self.assertEqual(self.undo().status_code, 200)
        self.assertFalse(Entity.objects.filter(id=new_group["id"]).exists())
        self.assertFalse(BOQItem.objects.filter(id=new_item_id).exists())
        self.assertTrue(BOQItem.objects.filter(id=row_id).exists())
        self.assertEqual(self.redo().status_code, 200)
        self.assertEqual(self.item_row(new_item_id)["linked_count"], 1)

        # Invalid verification is rejected.
        bad = self.json_post(
            f"/api/sheets/{self.sheets[0]['id']}/entities",
            {"entity_type_id": self.types["D01"]["id"], "x": 0.7, "y": 0.7, "verification": "maybe"},
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(first["verification"], "unverified")

    def test_manual_add_without_generated_sections_stays_unlinked(self):
        door = self.mark(self.sheets[0]["id"], "D01", 0.1, 0.1, tag="D01")
        self.assertIsNone(door["boq_item_id"])
        self.assertEqual(door["boq_assignment"], "")
        self.assertEqual(door["verification"], "unverified")
        self.assertFalse(HistoryEntry.objects.filter(group_id__isnull=False).exists())

        verified = self.mark(
            self.sheets[0]["id"], "D01", 0.2, 0.1, tag="D01", verification="verified"
        )
        self.assertEqual(verified["verification"], "verified")
        self.assertIsNotNone(verified["verified_at"])
        self.assertIsNone(verified["boq_item_id"])

        # A manual bill row chosen explicitly is still a manual link.
        section = self.manual_section()
        item = self.create_item(section["id"], code="M.01")
        linked = self.mark(
            self.sheets[0]["id"], "D01", 0.3, 0.1, boq_item_id=item["id"]
        )
        self.assertEqual(linked["boq_item_id"], item["id"])
        self.assertEqual(linked["boq_assignment"], "manual")


class BreakdownTests(TakeoffBase):
    def setUp(self):
        super().setUp()
        self.drawing = self.upload_blank(self.project["id"], pages=3)
        self.sheets = self.drawing["sheets"]
        for sheet, floor in zip(self.sheets, ("Ground", "First", "First")):
            response = self.json_patch(f"/api/sheets/{sheet['id']}", {"floor": floor})
            self.assertEqual(response.status_code, 200)
        self.add_grid(self.sheets[0]["id"])
        self.section = self.manual_section()
        self.item = self.create_item(
            self.section["id"], code="M.01", description="Door", rate="100.00"
        )
        self.patch_item(
            self.item["id"], {"quantity_adjustment": "1", "adjustment_reason": "spare"}
        )

    def test_breakdown_payload_and_invariants(self):
        e1 = self.mark(
            self.sheets[0]["id"], "D01", 0.375, 0.375, tag="D01", subtype="single_swing",
            attributes={"material": {"value": "Timber", "confirmed": True, "source": "user"}},
            evidence={"detector": "A", "raw_score": 0.9},
        )
        e2 = self.mark(self.sheets[0]["id"], "D01", 0.125, 0.125, tag="D01")
        e3 = self.mark(self.sheets[1]["id"], "D01", 0.4, 0.4, tag="D02")
        e4 = self.mark(self.sheets[1]["id"], "D01", 0.6, 0.4, tag="D02")
        e5 = self.mark(self.sheets[2]["id"], "D01", 0.8, 0.4, tag="D02")
        Entity.objects.filter(id=e1["id"]).update(evidence={"detector": "A", "raw_score": 0.9})
        ids = [e1["id"], e2["id"], e3["id"], e4["id"], e5["id"]]
        self.link(self.item["id"], ids)
        self.confirm(e1["id"])
        self.confirm(e3["id"])
        self.reject(e4["id"], "duplicate")
        response = self.json_patch(
            f"/api/sheets/{self.sheets[2]['id']}", {"counts_toward_quantities": False}
        )
        self.assertEqual(response.status_code, 200)

        data = self.breakdown(self.item["id"])
        self.assertEqual(data["item_id"], self.item["id"])
        self.assertEqual(
            [row["id"] for row in data["occurrences"]],
            [e1["id"], e2["id"], e3["id"], e5["id"]],
        )
        self.assertEqual([row["id"] for row in data["rejected_candidates"]], [e4["id"]])
        self.assertEqual([row["id"] for row in data["excluded"]], [e5["id"]])

        first = data["occurrences"][0]
        for key in (
            "id", "tag", "label", "type_code", "category", "subtype", "sheet", "drawing",
            "page", "floor", "grid_reference", "verification", "source", "confidence",
            "boq_assignment", "x", "y", "bbox", "evidence", "attributes",
        ):
            self.assertIn(key, first)
        self.assertEqual(first["tag"], "D01")
        self.assertEqual(first["type_code"], "D01")
        self.assertEqual(first["category"], "door")
        self.assertEqual(first["subtype"], "single_swing")
        self.assertEqual(first["floor"], "Ground")
        self.assertEqual(first["page"], 1)
        self.assertEqual(first["grid_reference"], "Grid B-C/2-3")
        self.assertEqual(first["verification"], "verified")
        self.assertEqual(first["boq_assignment"], "manual")
        self.assertEqual(first["evidence"]["detector"], "A")
        self.assertEqual(first["attributes"]["material"]["value"], "Timber")
        self.assertEqual(first["drawing"], "Other")
        self.assertEqual(first["x"], 0.375)
        self.assertEqual(first["y"], 0.375)
        self.assertIsInstance(first["bbox"], list)
        self.assertFalse(first["excluded"])
        self.assertTrue(data["excluded"][0]["excluded"])
        self.assertEqual(data["rejected_candidates"][0]["verification"], "rejected")
        self.assertEqual(data["rejected_candidates"][0]["rejection_reason"], "duplicate")

        by_drawing = data["by_drawing"]
        self.assertEqual([row["sheet_id"] for row in by_drawing], [s["id"] for s in self.sheets])
        self.assertEqual(
            [(row["confirmed"], row["pending"], row["total"]) for row in by_drawing],
            [(1, 1, 2), (1, 0, 1), (0, 0, 0)],
        )
        self.assertFalse(by_drawing[2]["counts_toward_quantities"])
        self.assertEqual(by_drawing[2]["excluded"], 1)
        self.assertEqual(
            [(row["floor"], row["confirmed"], row["pending"], row["total"]) for row in data["by_floor"]],
            [("First", 1, 0, 1), ("Ground", 1, 1, 2)],
        )

        self.assertEqual(len(data["grid_locations"]), 2)
        locations = {row["text"]: row for row in data["grid_locations"]}
        self.assertEqual(locations["Grid B-C/2-3"]["count"], 1)
        self.assertEqual(locations["Grid B-C/2-3"]["confirmed"], 1)
        self.assertTrue(locations["Grid B-C/2-3"]["axis_ids"])
        self.assertEqual(locations["Grid A-B/1-2"]["count"], 1)
        self.assertEqual(locations["Grid A-B/1-2"]["pending"], 1)

        self.assertEqual(data["confirmed_quantity"], "2.000")
        self.assertEqual(data["pending_quantity"], "1.000")
        self.assertEqual(data["linked_count"], 3)
        self.assertEqual(data["linked_count"], 2 + 1)
        self.assertEqual(data["quantity_adjustment"], "1.000")
        self.assertEqual(data["effective_quantity"], "4.000")
        self.assertEqual(Decimal(data["effective_quantity"]), Decimal(data["linked_count"]) + Decimal(data["quantity_adjustment"]))
        self.assertEqual(data["rate"], "100.00")
        self.assertEqual(data["amount"], "400.00")
        self.assertEqual(data["rejected_count"], 1)
        self.assertEqual(data["adjustments"][0]["new_value"], "1.000")
        self.assertIn("contains_unverified", data["flags"])

        # Moving an occurrence recomputes its grid reference through the grids signal.
        self.patch_entity(e1["id"], {"x": 0.125, "y": 0.125})
        moved = self.breakdown(self.item["id"])
        moved_first = next(row for row in moved["occurrences"] if row["id"] == e1["id"])
        self.assertEqual(moved_first["grid_reference"], "Grid A-B/1-2")

        # Override replaces the effective quantity unless removed.
        self.patch_item(
            self.item["id"], {"override_quantity": "10", "override_reason": "measured"}
        )
        overridden = self.breakdown(self.item["id"])
        self.assertEqual(overridden["override_quantity"], "10.000")
        self.assertEqual(overridden["effective_quantity"], "10.000")
        self.assertEqual(overridden["amount"], "1000.00")
        self.assertEqual(overridden["linked_count"], 3)

        missing = self.client.get("/api/boq/items/00000000-0000-0000-0000-000000000000/breakdown")
        self.assertEqual(missing.status_code, 404)

    def test_breakdown_floor_not_recorded(self):
        response = self.json_patch(f"/api/sheets/{self.sheets[0]['id']}", {"floor": ""})
        self.assertEqual(response.status_code, 200)
        door = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        self.link(self.item["id"], [door["id"]])
        data = self.breakdown(self.item["id"])
        self.assertEqual(data["by_floor"], [{"floor": "Not recorded", "confirmed": 0, "pending": 1, "total": 1}])


class ClassificationTests(TakeoffBase):
    def setUp(self):
        super().setUp()
        for sheet, floor in zip(self.sheets, ("Ground", "First")):
            response = self.json_patch(f"/api/sheets/{sheet['id']}", {"floor": floor})
            self.assertEqual(response.status_code, 200)
        self.add_grid(self.sheets[0]["id"])

    def test_default_category_subtype_tree(self):
        d1 = self.mark(
            self.sheets[0]["id"], "D01", 0.375, 0.375, tag="D01", subtype="single_swing",
            attributes={"material": {"value": "Timber", "confirmed": True, "source": "user"},
                        "width_mm": {"value": "900", "confirmed": True, "source": "user"},
                        "height_mm": {"value": "2100", "confirmed": True, "source": "user"}},
        )
        d2 = self.mark(self.sheets[1]["id"], "D01", 0.2, 0.2, tag="D02")
        w1 = self.mark(self.sheets[0]["id"], "W01", 0.2, 0.2, subtype="sliding")
        op = self.mark(self.sheets[0]["id"], "OP", 0.3, 0.2)
        rejected = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.2, tag="D99")
        self.reject(rejected["id"])
        wall = self.json_post(
            f"/api/sheets/{self.sheets[0]['id']}/entities",
            {"entity_type_id": self.types["WALL"]["id"], "points": [[0.1, 0.1], [0.4, 0.1]]},
        )
        self.assertEqual(wall.status_code, 200)
        self.confirm(d1["id"])
        self.confirm(w1["id"])

        tree = self.classification()
        self.assertIsInstance(tree, list)
        self.assertEqual([node["key"] for node in tree], ["door", "window", "opening"])
        self.assertEqual([node["label"] for node in tree], ["Door", "Window", "Unclassified opening"])
        doors, windows, openings = tree
        self.assertEqual((doors["count"], doors["confirmed"], doors["pending"]), (2, 1, 1))
        self.assertEqual(set(doors["entity_ids"]), {d1["id"], d2["id"]})
        self.assertEqual(doors["children"][0]["key"], "single_swing")
        self.assertEqual(doors["children"][0]["label"], "single_swing")
        self.assertEqual(doors["children"][0]["confirmed"], 1)
        self.assertEqual(doors["children"][1]["key"], "not_recorded")
        self.assertEqual(doors["children"][1]["label"], "Not recorded")
        self.assertEqual(doors["children"][1]["count"], 1)
        self.assertEqual(windows["children"][0]["key"], "sliding")
        self.assertEqual(windows["children"][0]["confirmed"], 1)
        self.assertEqual(openings["children"][0]["label"], "Not recorded")
        all_ids = {eid for node in tree for eid in node["entity_ids"]}
        self.assertNotIn(rejected["id"], all_ids)
        self.assertEqual(all_ids, {d1["id"], d2["id"], w1["id"], op["id"]})

    def test_custom_group_by_order_and_not_recorded(self):
        d1 = self.mark(
            self.sheets[0]["id"], "D01", 0.375, 0.375, tag="D01",
            attributes={
                "material": {"value": "Timber", "confirmed": True, "source": "user"},
                "width_mm": {"value": "900", "confirmed": True, "source": "user"},
                "height_mm": {"value": "2100", "confirmed": True, "source": "user"},
            },
        )
        d2 = self.mark(
            self.sheets[1]["id"], "D01", 0.2, 0.2, tag="D02",
            attributes={"material": {"value": "Oak", "confirmed": False, "source": "detector"}},
        )
        self.confirm(d2["id"])

        tree = self.classification("floor,tag,material,dimensions")
        self.assertEqual([node["key"] for node in tree], ["First", "Ground"])
        first = tree[0]
        self.assertEqual(first["children"][0]["key"], "D02")
        material = first["children"][0]["children"][0]
        self.assertEqual((material["key"], material["label"]), ("not_recorded", "Not recorded"))
        self.assertEqual(material["children"][0]["label"], "Not recorded")
        self.assertEqual(material["confirmed"], 1)
        self.assertEqual(material["entity_ids"], [d2["id"]])

        ground = tree[1]
        dims = ground["children"][0]["children"][0]["children"][0]
        self.assertEqual(dims["label"], "900 x 2100 mm")
        self.assertEqual(dims["key"], "900 x 2100 mm")
        self.assertEqual(dims["count"], 1)
        self.assertEqual(dims["entity_ids"], [d1["id"]])

        grid_tree = self.classification("grid")
        self.assertEqual(grid_tree[0]["key"], "Grid B-C/2-3")
        self.assertEqual(grid_tree[0]["entity_ids"], [d1["id"]])
        self.assertEqual(grid_tree[1]["key"], "not_recorded")
        self.assertEqual(grid_tree[1]["entity_ids"], [d2["id"]])

        drawing_tree = self.classification("drawing")
        self.assertEqual(len(drawing_tree), 1)
        self.assertEqual(drawing_tree[0]["key"], self.drawing["id"])
        self.assertEqual(drawing_tree[0]["label"], "Other")
        self.assertEqual(drawing_tree[0]["count"], 2)

        # A subtype-only split still carries parents' aggregate entity_ids.
        parents = self.classification("category,tag")
        door_node = parents[0]
        self.assertEqual(door_node["count"], 2)
        self.assertEqual(len(door_node["entity_ids"]), 2)
        self.assertEqual({child["key"] for child in door_node["children"]}, {"D01", "D02"})

    def test_classification_failure_paths(self):
        self.classification("bogus", expect=400)
        self.classification("", expect=400)
        self.classification("category,,subtype", expect=400)
        response = self.client.get(
            "/api/projects/00000000-0000-0000-0000-000000000000/classification"
        )
        self.assertEqual(response.status_code, 404)
        # No occurrences: empty tree.
        self.assertEqual(self.classification(), [])


class ServiceAPITests(TakeoffBase):
    """The public Python API the analysis workflow calls directly."""

    def test_generate_breakdown_and_corrections_with_instances(self):
        from core.services import takeoff

        door = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2, tag="D01", subtype="single_swing")
        window = self.mark(self.sheets[1]["id"], "W01", 0.3, 0.2, tag="W01")
        summary = takeoff.generate_bill(self.project_obj)
        self.assertEqual(summary["created_items"], 2)
        self.assertEqual(summary["assigned"], 2)
        self.assertIn("affected_item_ids", summary)

        entity = Entity.objects.select_related("boq_item").get(id=door["id"])
        item = BOQItem.objects.get(id=entity.boq_item_id)
        data = takeoff.breakdown(item)
        self.assertEqual(data["linked_count"], 1)
        self.assertEqual(data["occurrences"][0]["id"], door["id"])
        self.assertEqual(data["occurrences"][0]["tag"], "D01")
        self.assertEqual(takeoff.breakdown(str(item.id))["item_id"], str(item.id))

        rejected = takeoff.reject_entities([door["id"]], reason="wrong type")
        self.assertEqual(rejected["affected_item_ids"], [str(item.id)])
        self.assertEqual(Entity.objects.get(id=door["id"]).verification, "rejected")
        self.assertEqual(takeoff.breakdown(item)["linked_count"], 0)

        restored = takeoff.restore_entities([entity])
        self.assertEqual(restored["affected_item_ids"], [str(item.id)])
        self.assertEqual(Entity.objects.get(id=door["id"]).verification, "unverified")

        confirmed = takeoff.confirm_entities([str(door["id"])])
        self.assertEqual(confirmed["affected_item_ids"], [str(item.id)])
        self.assertEqual(Entity.objects.get(id=door["id"]).verification, "verified")
        self.assertEqual(takeoff.breakdown(item)["confirmed_quantity"], "1.000")

        # Each call was one history group; undo reverts the confirm.
        self.assertEqual(self.undo().status_code, 200)
        self.assertEqual(Entity.objects.get(id=door["id"]).verification, "unverified")
        self.assertEqual(Entity.objects.get(id=window["id"]).verification, "unverified")

    def test_regroup_entity_and_after_entity_change_hooks(self):
        from core.services import takeoff

        door = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2, tag="D01", subtype="single_swing")
        takeoff.generate_bill(self.project_obj)
        entity = Entity.objects.select_related("entity_type", "sheet").get(id=door["id"])
        old_item_id = entity.boq_item_id

        # Standalone regroup after a direct tag change moves the auto link.
        entity.tag = "D02"
        entity.save(update_fields=["tag", "updated_at"])
        result = takeoff.regroup_entity(entity)
        self.assertEqual(len(result["affected_item_ids"]), 2)  # old and new rows
        self.assertIn(str(old_item_id), result["affected_item_ids"])
        entity.refresh_from_db()
        self.assertNotEqual(entity.boq_item_id, old_item_id)
        self.assertEqual(entity.boq_assignment, "auto")
        self.assertEqual(self.undo().status_code, 200)
        entity.refresh_from_db()
        self.assertEqual(entity.boq_item_id, old_item_id)
        self.assertEqual(entity.tag, "D02")

        # after_entity_change with a non-grouping field does not move the link.
        entity.refresh_from_db()
        result = takeoff.after_entity_change(entity, {"x"})
        self.assertEqual(result["affected_item_ids"], [])
        entity.refresh_from_db()
        self.assertEqual(entity.boq_item_id, old_item_id)
