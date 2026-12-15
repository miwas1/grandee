"""Day 1 acceptance run against samples/Grandee-demo.pdf through the API.

Counts and rates are read from samples/expected.json; nothing about the
fixture is hard-coded in the application.
"""
from __future__ import annotations

from decimal import Decimal

from core.models import Entity
from core.tests.base import GrandeeAPITestCase, expected


class AcceptanceRunTests(GrandeeAPITestCase):
    def setUp(self):
        self.expected = expected()
        self.project = self.create_project("Grandee demo")
        self.drawing = self.upload_sample(self.project["id"])
        self.sheets = self.drawing["sheets"]
        self.sheet_by_number: dict[str, dict] = {}
        expected_sheets = list(self.expected["sheets"].keys())
        for index, sheet in enumerate(self.sheets):
            number = expected_sheets[index]
            response = self.json_patch(
                f"/api/sheets/{sheet['id']}",
                {
                    "sheet_number": number,
                    "title": "Ground floor" if index == 0 else "First floor",
                    "revision": "01",
                },
            )
            self.assertEqual(response.status_code, 200, response.content)
            self.sheet_by_number[number] = response.json()

        self.section = self.json_post(
            f"/api/projects/{self.project['id']}/sections",
            {"code": "1", "title": "Doors and windows"},
        ).json()
        rates = self.expected["rates_NGN"]
        self.doors = self.create_item(
            self.section["id"],
            code="1.1",
            description="Single door D01",
            unit="No.",
            rate=str(rates["D01"]),
        )
        self.windows = self.create_item(
            self.section["id"],
            code="1.2",
            description="Window W01",
            unit="No.",
            rate=str(rates["W01"]),
        )

    def mark_all_occurrences(self) -> dict[str, list[dict]]:
        marked: dict[str, list[dict]] = {"D01": [], "W01": []}
        for sheet_number, counts in self.expected["sheets"].items():
            sheet = self.sheet_by_number[sheet_number]
            for code in ("D01", "W01"):
                for index in range(counts[code]):
                    x = 0.15 + 0.1 * index
                    y = 0.25 if code == "D01" else 0.7
                    marker = self.mark(sheet["id"], code, x, y)
                    marked[code].append(marker)
        return marked

    def test_full_acceptance_run(self):
        rates = self.expected["rates_NGN"]
        expected_total = Decimal(str(self.expected["total_NGN"]))

        # 1. No prefilled quantities before any evidence is linked.
        initial = self.boq(self.project["id"])
        for row in initial["sections"][0]["items"]:
            self.assertEqual(row["effective_quantity"], "0.000")
            self.assertEqual(row["linked_count"], 0)
        self.assertEqual(Decimal(initial["total"]), Decimal("0.00"))

        # 2. Mark each swing once on each floor.
        marked = self.mark_all_occurrences()
        door_ids = [row["id"] for row in marked["D01"]]
        window_ids = [row["id"] for row in marked["W01"]]
        expected_doors = sum(
            counts["D01"] for counts in self.expected["sheets"].values()
        )
        expected_windows = sum(
            counts["W01"] for counts in self.expected["sheets"].values()
        )
        self.assertEqual(len(door_ids), expected_doors)
        self.assertEqual(len(window_ids), expected_windows)

        self.json_post(f"/api/items/{self.doors['id']}/links", {"entity_ids": door_ids})
        self.json_post(
            f"/api/items/{self.windows['id']}/links", {"entity_ids": window_ids}
        )

        boq = self.boq(self.project["id"])
        door_row = next(
            row for row in boq["sections"][0]["items"] if row["code"] == "1.1"
        )
        self.assertEqual(Decimal(door_row["effective_quantity"]), Decimal(expected_doors))
        self.assertEqual(
            Decimal(door_row["amount"]),
            Decimal(expected_doors) * Decimal(str(rates["D01"])),
        )
        self.assertEqual(Decimal(boq["total"]), expected_total)

        # 3. Selecting D01 reports both sheets with their counts.
        summary = self.client.get(f"/api/items/{self.doors['id']}/summary").json()
        self.assertEqual(len(summary["sheets"]), 2)
        by_sheet = {row["sheet_number"]: row["count"] for row in summary["sheets"]}
        for sheet_number, counts in self.expected["sheets"].items():
            self.assertEqual(by_sheet[sheet_number], counts["D01"])

        # 4. Remove one ground-floor door; amounts fall by one door rate.
        ground_floor = self.sheet_by_number["A101"]
        ground_doors = [
            entity
            for entity in Entity.objects.filter(sheet_id=ground_floor["id"], boq_item=self.doors["id"])
        ]
        self.assertTrue(ground_doors)
        self.client.delete(f"/api/entities/{ground_doors[0].id}")

        after_delete = self.boq(self.project["id"])
        door_row = next(
            row for row in after_delete["sections"][0]["items"] if row["code"] == "1.1"
        )
        self.assertEqual(door_row["effective_quantity"], "3.000")
        self.assertEqual(Decimal(door_row["amount"]), Decimal("255000.00"))
        self.assertEqual(Decimal(after_delete["total"]), Decimal("555000.00"))
        self.assertEqual(
            Decimal(after_delete["total"]), expected_total - Decimal(str(rates["D01"]))
        )

        # 5. Undo restores the deleted occurrence and the original total.
        undo = self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        self.assertEqual(undo.status_code, 200, undo.content)
        restored = self.boq(self.project["id"])
        self.assertEqual(Decimal(restored["total"]), expected_total)
        door_row = next(
            row for row in restored["sections"][0]["items"] if row["code"] == "1.1"
        )
        self.assertEqual(door_row["effective_quantity"], "4.000")

        # 6. Rotate a sheet: stored evidence is unchanged.
        self.json_patch(f"/api/sheets/{ground_floor['id']}", {"rotation": 90})
        doors_after_rotation = self.client.get(
            f"/api/sheets/{ground_floor['id']}/entities"
        ).json()
        self.assertEqual(
            len(doors_after_rotation),
            self.expected["sheets"]["A101"]["D01"]
            + self.expected["sheets"]["A101"]["W01"],
        )
        for entity in doors_after_rotation:
            self.assertIsNotNone(entity["x"])
            self.assertIsNotNone(entity["y"])

        # 7. Reload the workspace in a fresh client (application restart).
        from django.test import Client

        fresh = Client()
        reopened = fresh.get(f"/api/projects/{self.project['id']}").json()
        self.assertEqual(len(reopened["drawings"]), 1)
        self.assertEqual(reopened["sheet_count"], 2)
        self.assertEqual(reopened["entity_count"], expected_doors + expected_windows)
        reopened_boq = fresh.get(f"/api/projects/{self.project['id']}/boq").json()
        self.assertEqual(Decimal(reopened_boq["total"]), expected_total)

        # 8. A second, unrelated PDF uploads cleanly and invents no quantities.
        other = self.upload_blank(self.project["id"], pages=1)
        self.assertEqual(other["page_count"], 1)
        other_entities = fresh.get(f"/api/projects/{self.project['id']}/entities").json()
        self.assertEqual(len(other_entities), expected_doors + expected_windows)
        unchanged = fresh.get(f"/api/projects/{self.project['id']}/boq").json()
        self.assertEqual(Decimal(unchanged["total"]), expected_total)
