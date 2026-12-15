"""Milestone 4/5: bill rows, derived quantities, adjustments, links, verification."""
from __future__ import annotations

from decimal import Decimal

from core.models import BOQItem
from core.tests.base import GrandeeAPITestCase


class BillOfQuantitiesTests(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project()
        self.drawing = self.upload_sample(self.project["id"])
        self.sheets = self.drawing["sheets"]
        response = self.json_post(
            f"/api/projects/{self.project['id']}/sections",
            {"code": "1", "title": "Doors and windows"},
        )
        self.section = response.json()

    def test_section_and_item_crud(self):
        item = self.create_item(
            self.section["id"],
            code="1.1",
            description="Single door",
            unit="No.",
            rate="85000.00",
        )
        self.assertEqual(item["rate"], "85000.00")
        self.assertEqual(item["effective_quantity"], "0.000")
        self.assertEqual(item["amount"], "0.00")

        patched = self.json_patch(
            f"/api/items/{item['id']}",
            {"description": "Single door, 900mm", "rate": "90000"},
        )
        self.assertEqual(patched.status_code, 200, patched.content)
        self.assertEqual(patched.json()["description"], "Single door, 900mm")

        boq = self.boq(self.project["id"])
        self.assertEqual(boq["item_count"], 1)
        self.assertEqual(boq["total"], "0.00")

    def test_quantity_derives_from_unique_links_across_sheets(self):
        item = self.create_item(self.section["id"], code="1.1", rate="85000")
        doors = [
            self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2),
            self.mark(self.sheets[0]["id"], "D01", 0.3, 0.2),
            self.mark(self.sheets[1]["id"], "D01", 0.2, 0.2),
            self.mark(self.sheets[1]["id"], "D01", 0.3, 0.2),
        ]
        ids = [door["id"] for door in doors]
        response = self.json_post(f"/api/items/{item['id']}/links", {"entity_ids": ids})
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()["item"]
        self.assertEqual(payload["linked_count"], 4)
        self.assertEqual(payload["derived_quantity"], "4.000")
        self.assertEqual(payload["amount"], "340000.00")

        # Re-linking the same occurrences cannot double count.
        again = self.json_post(f"/api/items/{item['id']}/links", {"entity_ids": ids})
        self.assertEqual(again.json()["item"]["effective_quantity"], "4.000")

        summary = self.client.get(f"/api/items/{item['id']}/summary").json()
        self.assertEqual(summary["linked_count"], 4)
        self.assertEqual(len(summary["sheets"]), 2)
        self.assertEqual([row["count"] for row in summary["sheets"]], [2, 2])

    def test_occurrence_cannot_be_counted_on_two_rows(self):
        doors = self.create_item(self.section["id"], code="1.1", rate="85000")
        windows = self.create_item(self.section["id"], code="1.2", rate="75000")
        marker = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        self.json_post(f"/api/items/{doors['id']}/links", {"entity_ids": [marker["id"]]})
        conflict = self.json_post(
            f"/api/items/{windows['id']}/links", {"entity_ids": [marker["id"]]}
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertIn("Already linked", conflict.json()["detail"])

    def test_adjustment_and_override_require_reason_and_are_audited(self):
        item = self.create_item(self.section["id"], code="1.1", rate="85000")
        marker = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        self.json_post(f"/api/items/{item['id']}/links", {"entity_ids": [marker["id"]]})

        adjusted = self.json_patch(
            f"/api/items/{item['id']}",
            {"quantity_adjustment": "1", "adjustment_reason": "Door frame allowance"},
        )
        self.assertEqual(adjusted.status_code, 200, adjusted.content)
        self.assertEqual(adjusted.json()["derived_quantity"], "2.000")
        self.assertEqual(adjusted.json()["effective_quantity"], "2.000")

        no_reason = self.json_patch(
            f"/api/items/{item['id']}", {"override_quantity": "10"}
        )
        self.assertEqual(no_reason.status_code, 400)
        self.assertIn("reason", no_reason.json()["detail"].lower())

        overridden = self.json_patch(
            f"/api/items/{item['id']}",
            {"override_quantity": "10", "override_reason": "Measured from schedule"},
        )
        self.assertEqual(overridden.status_code, 200, overridden.content)
        payload = overridden.json()
        self.assertEqual(payload["linked_count"], 1)
        self.assertEqual(payload["derived_quantity"], "2.000")
        self.assertEqual(payload["effective_quantity"], "10.000")
        self.assertEqual(payload["amount"], "850000.00")
        kinds = {row["kind"] for row in payload["adjustments"]}
        self.assertEqual(kinds, {"adjustment", "override"})
        reasons = {row["reason"] for row in payload["adjustments"]}
        self.assertIn("Door frame allowance", reasons)
        self.assertIn("Measured from schedule", reasons)

    def test_changed_count_invalidates_verification(self):
        item = self.create_item(self.section["id"], code="1.1", rate="85000")
        marker = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        self.json_post(f"/api/items/{item['id']}/links", {"entity_ids": [marker["id"]]})
        verified = self.client.post(f"/api/items/{item['id']}/verify")
        self.assertEqual(verified.status_code, 200)
        self.assertEqual(verified.json()["verification_state"], "verified")

        self.client.delete(f"/api/entities/{marker['id']}")
        refreshed = BOQItem.objects.get(id=item["id"])
        self.assertEqual(refreshed.verification_state, "unverified")
        self.assertIsNone(refreshed.verified_at)

    def test_missing_rate_leaves_amount_blank_and_total_incomplete(self):
        item = self.create_item(self.section["id"], code="1.1", rate=None)
        marker = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        self.json_post(f"/api/items/{item['id']}/links", {"entity_ids": [marker["id"]]})
        boq = self.boq(self.project["id"])
        row = boq["sections"][0]["items"][0]
        self.assertIsNone(row["amount"])
        self.assertTrue(boq["incomplete"])
        self.assertEqual(Decimal(boq["total"]), Decimal("0.00"))

    def test_unlink_and_undo_restore_quantities(self):
        item = self.create_item(self.section["id"], code="1.1", rate="85000")
        marker = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        self.json_post(f"/api/items/{item['id']}/links", {"entity_ids": [marker["id"]]})
        unlinked = self.json_post(
            f"/api/items/{item['id']}/unlink", {"entity_ids": [marker["id"]]}
        )
        self.assertEqual(unlinked.status_code, 200, unlinked.content)
        self.assertEqual(self.boq(self.project["id"])["total"], "0.00")
        self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        self.assertEqual(self.boq(self.project["id"])["total"], "85000.00")

    def test_quantities_aggregate_across_separate_drawings(self):
        item = self.create_item(self.section["id"], code="1.1", rate="85000")
        other = self.upload_blank(self.project["id"], pages=1)
        other_sheet = other["sheets"][0]
        first = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        second = self.mark(other_sheet["id"], "D01", 0.3, 0.3)
        self.json_post(
            f"/api/items/{item['id']}/links",
            {"entity_ids": [first["id"], second["id"]]},
        )
        summary = self.client.get(f"/api/items/{item['id']}/summary").json()
        self.assertEqual(summary["linked_count"], 2)
        self.assertEqual(len(summary["sheets"]), 2)
        self.assertEqual(len({row["drawing_id"] for row in summary["sheets"]}), 2)
        boq = self.boq(self.project["id"])
        self.assertEqual(boq["sections"][0]["items"][0]["effective_quantity"], "2.000")

    def test_deleting_item_keeps_occurrences_on_drawing(self):
        item = self.create_item(self.section["id"], code="1.1", rate="85000")
        marker = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        self.json_post(f"/api/items/{item['id']}/links", {"entity_ids": [marker["id"]]})
        self.client.delete(f"/api/items/{item['id']}")
        entities = self.client.get(f"/api/projects/{self.project['id']}/entities").json()
        self.assertEqual(len(entities), 1)
        self.assertIsNone(entities[0]["boq_item_id"])
