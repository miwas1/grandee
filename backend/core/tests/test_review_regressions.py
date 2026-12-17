"""Regression tests for defects found in the Day 1 engineering review.

Each test names the defect it guards (see docs/day-1-acceptance.md).
"""
from __future__ import annotations

import io
import json
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from openpyxl import load_workbook
from pypdf import PdfWriter
from pypdf.generic import NameObject, NumberObject, RectangleObject

from core.models import BOQItem, Entity, HistoryEntry, Project, QuantityAdjustment
from core.tests.base import GrandeeAPITestCase

try:  # Test-only dependency from requirements-dev.txt.
    from pycel import ExcelCompiler
except ImportError:  # pragma: no cover
    ExcelCompiler = None


class ReviewFixtureMixin:
    def build(self):
        self.project = self.create_project("Review")
        self.drawing = self.upload_sample(self.project["id"])
        self.sheets = self.drawing["sheets"]
        self.section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"code": "1", "title": "Openings"}
        ).json()
        self.item = self.create_item(self.section["id"], code="1.1", rate="85000")


class DecimalValidationTests(ReviewFixtureMixin, GrandeeAPITestCase):
    """B1/B12: money and quantity inputs."""

    def setUp(self):
        self.build()

    def test_non_finite_and_oversized_rates_are_rejected_not_500(self):
        for raw in ["NaN", "nan", "Infinity", "-Infinity", "1e30", "99999999999999999"]:
            response = self.json_patch(f"/api/items/{self.item['id']}", {"rate": raw})
            self.assertEqual(response.status_code, 400, (raw, response.content))
        # The bill is still readable afterwards.
        self.assertEqual(self.boq(self.project["id"])["sections"][0]["items"][0]["rate"], "85000.00")

    def test_extra_decimal_places_are_rejected_not_truncated(self):
        response = self.json_patch(f"/api/items/{self.item['id']}", {"rate": "12.345"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("2 decimal places", response.json()["detail"])
        response = self.json_patch(
            f"/api/items/{self.item['id']}",
            {"override_quantity": "1.2345", "override_reason": "x"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("3 decimal places", response.json()["detail"])

    def test_negative_zero_is_normalised_and_trailing_zeros_allowed(self):
        response = self.json_patch(f"/api/items/{self.item['id']}", {"rate": "-0"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["rate"], "0.00")
        response = self.json_patch(f"/api/items/{self.item['id']}", {"rate": "1,250.500"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["rate"], "1250.50")

    def test_create_item_rejects_bad_numbers(self):
        for payload in [{"rate": "nan"}, {"rate": "-5"}, {"quantity_adjustment": "-1"}]:
            response = self.json_post(f"/api/sections/{self.section['id']}/items", payload)
            self.assertEqual(response.status_code, 400, payload)

    def test_integer_json_rates_are_accepted_and_floats_refused(self):
        response = self.json_patch(f"/api/items/{self.item['id']}", {"rate": 90000})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["rate"], "90000.00")
        response = self.json_patch(f"/api/items/{self.item['id']}", {"rate": 0.1})
        self.assertEqual(response.status_code, 422)

    def test_adjustment_cannot_make_quantity_negative(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2, boq_item_id=self.item["id"])
        self.assertTrue(marker["boq_item_id"])
        response = self.json_patch(
            f"/api/items/{self.item['id']}",
            {"quantity_adjustment": "-2", "adjustment_reason": "x"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("negative", response.json()["detail"])
        ok = self.json_patch(
            f"/api/items/{self.item['id']}",
            {"quantity_adjustment": "-1", "adjustment_reason": "Shared door"},
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["effective_quantity"], "0.000")

    def test_blank_unit_rejected(self):
        response = self.json_patch(f"/api/items/{self.item['id']}", {"unit": "  "})
        self.assertEqual(response.status_code, 400)


class OverrideAndHistoryTests(ReviewFixtureMixin, GrandeeAPITestCase):
    """B6 and override semantics."""

    def setUp(self):
        self.build()

    def test_noop_quantity_save_does_not_add_history_or_audit(self):
        before_history = HistoryEntry.objects.count()
        before_audit = QuantityAdjustment.objects.count()
        response = self.json_patch(
            f"/api/items/{self.item['id']}",
            {
                "quantity_adjustment": "0",
                "adjustment_reason": "",
                "override_quantity": None,
                "override_reason": "",
                "reason": "",
                "description": self.item["description"],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(HistoryEntry.objects.count(), before_history)
        self.assertEqual(QuantityAdjustment.objects.count(), before_audit)

    def test_failed_override_writes_nothing(self):
        before_audit = QuantityAdjustment.objects.count()
        response = self.json_patch(
            f"/api/items/{self.item['id']}",
            {"quantity_adjustment": "2", "adjustment_reason": "x", "override_quantity": "5"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(QuantityAdjustment.objects.count(), before_audit)
        item = BOQItem.objects.get(id=self.item["id"])
        self.assertEqual(item.quantity_adjustment, Decimal("0"))

    def test_override_shows_linked_and_entered_and_clearing_is_audited(self):
        self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2, boq_item_id=self.item["id"])
        response = self.json_patch(
            f"/api/items/{self.item['id']}",
            {"override_quantity": "5", "override_reason": "Schedule says 5"},
        )
        payload = response.json()
        self.assertEqual((payload["linked_count"], payload["derived_quantity"], payload["override_quantity"]), (1, "1.000", "5.000"))
        cleared = self.json_patch(
            f"/api/items/{self.item['id']}",
            {"override_quantity": None, "override_reason": "", "reason": "Back to measured"},
        ).json()
        self.assertIsNone(cleared["override_quantity"])
        self.assertEqual(cleared["effective_quantity"], "1.000")
        self.assertEqual(cleared["adjustments"][0]["reason"], "Back to measured")

    def test_undoing_an_override_restores_previous_quantity(self):
        self.json_patch(
            f"/api/items/{self.item['id']}",
            {"override_quantity": "7", "override_reason": "Count from schedule"},
        )
        self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        item = BOQItem.objects.get(id=self.item["id"])
        self.assertIsNone(item.override_quantity)
        self.assertEqual(item.effective_quantity, Decimal("0.000"))


class EntityValidationTests(ReviewFixtureMixin, GrandeeAPITestCase):
    """B2-B5."""

    def setUp(self):
        self.build()

    def test_auto_labels_are_never_reused_on_a_sheet(self):
        sheet = self.sheets[0]["id"]
        first = self.mark(sheet, "D01", 0.1, 0.1)
        second = self.mark(sheet, "D01", 0.2, 0.1)
        self.client.delete(f"/api/entities/{first['id']}")
        third = self.mark(sheet, "D01", 0.3, 0.1)
        self.assertEqual([first["label"], second["label"], third["label"]], ["D01-1", "D01-2", "D01-3"])
        labels = list(Entity.objects.filter(sheet_id=sheet).values_list("label", flat=True))
        self.assertEqual(len(labels), len(set(labels)))

    def test_null_coordinates_cannot_erase_a_marker(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.6)
        for patch in ({"x": None}, {"y": None}):
            response = self.json_patch(f"/api/entities/{marker['id']}", patch)
            self.assertEqual(response.status_code, 400)
        stored = Entity.objects.get(id=marker["id"])
        self.assertEqual((stored.x, stored.y), (0.4, 0.6))

    def test_blank_label_rejected(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.6)
        response = self.json_patch(f"/api/entities/{marker['id']}", {"label": "   "})
        self.assertEqual(response.status_code, 400)

    def test_unknown_source_rejected(self):
        types = self.entity_types()
        response = self.json_post(
            f"/api/sheets/{self.sheets[0]['id']}/entities",
            {"entity_type_id": types["D01"]["id"], "x": 0.5, "y": 0.5, "source": "banana"},
        )
        self.assertEqual(response.status_code, 400)
        detected = self.json_post(
            f"/api/sheets/{self.sheets[0]['id']}/entities",
            {"entity_type_id": types["D01"]["id"], "x": 0.5, "y": 0.5, "source": "detected"},
        )
        self.assertEqual(detected.status_code, 200)
        self.assertEqual(detected.json()["source"], "detected")

    def test_point_marker_cannot_become_a_wall(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.6)
        types = self.entity_types()
        response = self.json_patch(
            f"/api/entities/{marker['id']}", {"entity_type_id": types["WALL"]["id"]}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Entity.objects.get(id=marker["id"]).entity_type.code, "D01")
        window = self.json_patch(
            f"/api/entities/{marker['id']}", {"entity_type_id": types["W01"]["id"]}
        )
        self.assertEqual(window.status_code, 200)

    def test_noop_entity_save_does_not_add_history(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.4, 0.6)
        before = HistoryEntry.objects.count()
        self.json_patch(f"/api/entities/{marker['id']}", {"label": marker["label"], "x": 0.4})
        self.assertEqual(HistoryEntry.objects.count(), before)


class VerificationIntegrityTests(ReviewFixtureMixin, GrandeeAPITestCase):
    """B8/B9: any change in count clears verification."""

    def setUp(self):
        self.build()

    def verified(self) -> bool:
        return BOQItem.objects.get(id=self.item["id"]).verified_at is not None

    def test_deleting_a_drawing_invalidates_verification(self):
        self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2, boq_item_id=self.item["id"])
        other = self.upload_sample(self.project["id"])
        self.mark(other["sheets"][0]["id"], "D01", 0.2, 0.2, boq_item_id=self.item["id"])
        self.client.post(f"/api/items/{self.item['id']}/verify")
        self.assertTrue(self.verified())
        self.client.delete(f"/api/drawings/{other['id']}")
        item = BOQItem.objects.get(id=self.item["id"])
        self.assertEqual(item.linked_count, 1)
        self.assertIsNone(item.verified_at)
        self.assertEqual(item.verification_state, "unverified")

    def test_undo_and_redo_invalidate_verification(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2, boq_item_id=self.item["id"])
        self.mark(self.sheets[0]["id"], "D01", 0.3, 0.2, boq_item_id=self.item["id"])
        self.client.delete(f"/api/entities/{marker['id']}")
        self.client.post(f"/api/items/{self.item['id']}/verify")
        self.assertTrue(self.verified())
        self.client.post(f"/api/projects/{self.project['id']}/history/undo")
        self.assertFalse(self.verified())
        self.client.post(f"/api/items/{self.item['id']}/verify")
        self.client.post(f"/api/projects/{self.project['id']}/history/redo")
        self.assertFalse(self.verified())

    def test_verification_survives_edits_that_do_not_change_count(self):
        self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2, boq_item_id=self.item["id"])
        self.client.post(f"/api/items/{self.item['id']}/verify")
        self.json_patch(f"/api/items/{self.item['id']}", {"description": "Single leaf door"})
        self.assertTrue(self.verified())


class LinkingTests(ReviewFixtureMixin, GrandeeAPITestCase):
    """B11 and duplicate prevention."""

    def setUp(self):
        self.build()

    def test_malformed_ids_return_400(self):
        for ids in (["zzz"], [""], ["123"]):
            response = self.json_post(f"/api/items/{self.item['id']}/links", {"entity_ids": ids})
            self.assertEqual(response.status_code, 400, ids)
            response = self.json_post(f"/api/items/{self.item['id']}/unlink", {"entity_ids": ids})
            self.assertEqual(response.status_code, 400, ids)

    def test_duplicate_ids_in_one_request_count_once(self):
        marker = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2)
        response = self.json_post(
            f"/api/items/{self.item['id']}/links",
            {"entity_ids": [marker["id"], marker["id"], marker["id"].upper()]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["item"]["linked_count"], 1)

    def test_cross_project_occurrences_cannot_be_linked(self):
        other_project = self.create_project("Other")
        other = self.upload_sample(other_project["id"])
        foreign = self.mark(other["sheets"][0]["id"], "D01", 0.2, 0.2)
        response = self.json_post(f"/api/items/{self.item['id']}/links", {"entity_ids": [foreign["id"]]})
        self.assertEqual(response.status_code, 400)
        types = self.entity_types()
        response = self.json_post(
            f"/api/sheets/{other['sheets'][0]['id']}/entities",
            {"entity_type_id": types["D01"]["id"], "x": 0.1, "y": 0.1, "boq_item_id": self.item["id"]},
        )
        self.assertEqual(response.status_code, 400)

    def test_reassignment_moves_the_count_and_never_double_counts(self):
        second = self.create_item(self.section["id"], code="1.2", rate="75000")
        marker = self.mark(self.sheets[0]["id"], "D01", 0.2, 0.2, boq_item_id=self.item["id"])
        response = self.json_patch(f"/api/entities/{marker['id']}", {"boq_item_id": second["id"]})
        self.assertEqual(response.status_code, 200)
        rows = {row["code"]: row for row in self.boq(self.project["id"])["sections"][0]["items"]}
        self.assertEqual((rows["1.1"]["linked_count"], rows["1.2"]["linked_count"]), (0, 1))
        self.assertEqual(Decimal(self.boq(self.project["id"])["total"]), Decimal("75000.00"))


class OriginGuardTests(ReviewFixtureMixin, GrandeeAPITestCase):
    """B10: cross-site writes to the loopback API."""

    def setUp(self):
        self.build()

    def test_cross_origin_writes_are_refused(self):
        response = self.client.generic(
            "POST", "/api/projects", '{"name":"csrf"}', content_type="text/plain",
            HTTP_ORIGIN="https://evil.example",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Project.objects.filter(name="csrf").exists())
        response = self.client.post(
            f"/api/projects/{self.project['id']}/history/undo", HTTP_ORIGIN="null"
        )
        self.assertEqual(response.status_code, 403)

    def test_loopback_origins_and_reads_are_allowed(self):
        for origin in ("http://127.0.0.1:5175", "http://localhost:5173", "http://[::1]:8000"):
            response = self.client.post(
                "/api/projects", data=json.dumps({"name": f"ok {origin}"}),
                content_type="application/json", HTTP_ORIGIN=origin,
            )
            self.assertEqual(response.status_code, 200, origin)
        response = self.client.get("/api/projects", HTTP_ORIGIN="https://evil.example")
        self.assertEqual(response.status_code, 200)


class PerformanceTests(ReviewFixtureMixin, GrandeeAPITestCase):
    """P1-P3: query counts must not grow with sheets, rows or occurrences."""

    def setUp(self):
        self.build()

    def populate(self, extra_drawings: int, items: int, markers_per_sheet: int):
        for _ in range(extra_drawings):
            self.upload_sample(self.project["id"])
        project = Project.objects.get(id=self.project["id"])
        sheets = list(project.drawings.all().values_list("sheets__id", flat=True))
        item_rows = [self.item["id"]] + [
            self.create_item(self.section["id"], code=f"1.{n + 2}", rate="10")["id"]
            for n in range(items)
        ]
        types = self.entity_types()
        bulk = []
        for index, sheet_id in enumerate(sheets):
            for n in range(markers_per_sheet):
                bulk.append(
                    Entity(
                        sheet_id=sheet_id,
                        entity_type_id=types["D01"]["id"],
                        label=f"D01-{n + 1}",
                        x=0.1,
                        y=0.1,
                        boq_item_id=item_rows[(index + n) % len(item_rows)],
                    )
                )
        Entity.objects.bulk_create(bulk)
        for item_id in item_rows[:3]:
            self.json_patch(
                f"/api/items/{item_id}",
                {"quantity_adjustment": "1", "adjustment_reason": "allowance"},
            )

    def query_count(self, url: str) -> int:
        with CaptureQueriesContext(connection) as context:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return len(context.captured_queries)

    def test_query_counts_are_constant(self):
        pid = self.project["id"]
        urls = [
            "/api/projects",
            f"/api/projects/{pid}",
            f"/api/projects/{pid}/boq",
            f"/api/projects/{pid}/export.xlsx",
        ]
        self.populate(extra_drawings=0, items=2, markers_per_sheet=2)
        small = [self.query_count(url) for url in urls]
        self.populate(extra_drawings=3, items=12, markers_per_sheet=6)
        large = [self.query_count(url) for url in urls]
        self.assertEqual(small, large, dict(zip(urls, zip(small, large))))
        # The export adds three constant queries for grid references, axis
        # labels and issued references (Day 2); none grows with the project.
        # Day 5: the bill prefetches typed measurements once (one constant
        # query, never per row), so its cap is 11.
        caps = {urls[2]: 11, urls[3]: 12}
        for url, count in zip(urls, large):
            self.assertLessEqual(count, caps.get(url, 10), url)

    def test_project_counts_are_correct_with_many_relations(self):
        self.populate(extra_drawings=2, items=4, markers_per_sheet=3)
        project = self.client.get(f"/api/projects/{self.project['id']}").json()
        listing = next(row for row in self.client.get("/api/projects").json() if row["id"] == self.project["id"])
        expected_entities = Entity.objects.filter(sheet__drawing__project_id=self.project["id"]).count()
        for payload in (project, listing):
            self.assertEqual(payload["drawing_count"], 3)
            self.assertEqual(payload["sheet_count"], 6)
            self.assertEqual(payload["entity_count"], expected_entities)
            self.assertEqual(payload["item_count"], 5)
        sheet_total = sum(sheet["entity_count"] for d in project["drawings"] for sheet in d["sheets"])
        self.assertEqual(sheet_total, expected_entities)


class WorkbookAccuracyTests(ReviewFixtureMixin, GrandeeAPITestCase):
    """Excel formulas recalculated by an independent engine match server arithmetic."""

    def setUp(self):
        self.build()

    def export(self):
        response = self.client.get(f"/api/projects/{self.project['id']}/export.xlsx")
        self.assertEqual(response.status_code, 200)
        return response.content

    def test_formulas_recalculate_to_server_amounts(self):
        if ExcelCompiler is None:
            self.skipTest("pycel is not installed (pip install -r requirements-dev.txt)")
        a101, a102 = self.sheets[0]["id"], self.sheets[1]["id"]
        doors = [self.mark(a101, "D01", 0.1 * n, 0.2, boq_item_id=self.item["id"]) for n in range(1, 4)]
        self.assertEqual(len(doors), 3)
        cents = self.create_item(self.section["id"], code="1.2", description="Ironmongery", unit="set", rate="1234.56")
        for n in range(2):
            self.mark(a102, "W01", 0.1 * (n + 1), 0.7, boq_item_id=cents["id"])
        self.json_patch(f"/api/items/{cents['id']}", {"quantity_adjustment": "0.333", "adjustment_reason": "Part set"})
        overridden = self.create_item(self.section["id"], code="1.3", description="Frames", rate="999.99")
        self.json_patch(f"/api/items/{overridden['id']}", {"override_quantity": "4.5", "override_reason": "Schedule"})
        self.create_item(self.section["id"], code="1.4", description="Unpriced", rate=None)
        second_section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"code": "2", "title": "Empty"}
        ).json()
        self.assertTrue(second_section["id"])

        server = self.boq(self.project["id"])
        server_rows = {row["code"]: row for s in server["sections"] for row in s["items"]}

        path = f"{self.tmp_dir()}/boq.xlsx"
        with open(path, "wb") as handle:
            handle.write(self.export())
        workbook = load_workbook(path)
        sheet = workbook["BOQ"]
        compiler = ExcelCompiler(filename=path)

        found = {}
        total_row = None
        for row in range(1, sheet.max_row + 1):
            code = sheet.cell(row=row, column=1).value
            if code in server_rows:
                found[code] = row
            if sheet.cell(row=row, column=2).value == "TOTAL":
                total_row = row
        self.assertEqual(set(found), set(server_rows))
        for code, row in found.items():
            quantity = compiler.evaluate(f"BOQ!D{row}")
            amount = compiler.evaluate(f"BOQ!F{row}")
            expected = server_rows[code]
            self.assertAlmostEqual(float(quantity), float(expected["effective_quantity"]), places=6, msg=code)
            if expected["amount"] is None:
                self.assertIn(amount, ("", None), code)
            else:
                self.assertEqual(Decimal(str(amount)).quantize(Decimal("0.01")), Decimal(expected["amount"]), code)
        excel_total = Decimal(str(compiler.evaluate(f"BOQ!F{total_row}"))).quantize(Decimal("0.01"))
        self.assertEqual(excel_total, Decimal(server["total"]))
        # 3 x 85000 + (2.333 x 1234.56 = 2880.23) + (4.5 x 999.99 = 4499.96)
        self.assertEqual(Decimal(server["total"]), Decimal("262380.19"))

    def test_references_are_grouped_by_sheet_and_label(self):
        a101, a102 = self.sheets[0]["id"], self.sheets[1]["id"]
        created = [
            self.mark(a102, "D01", 0.1, 0.1),
            self.mark(a101, "D01", 0.2, 0.1),
            self.mark(a102, "D01", 0.3, 0.1),
            self.mark(a101, "D01", 0.4, 0.1),
        ]
        self.json_patch(f"/api/sheets/{a101}", {"sheet_number": "A101"})
        self.json_patch(f"/api/sheets/{a102}", {"sheet_number": "A102"})
        self.json_post(f"/api/items/{self.item['id']}/links", {"entity_ids": [m["id"] for m in created]})
        workbook = load_workbook(io.BytesIO(self.export()))
        refs = workbook["References"]
        order = [(refs.cell(row=r, column=8).value, refs.cell(row=r, column=4).value) for r in range(2, refs.max_row + 1)]
        self.assertEqual(order, [("A101", "D01-1"), ("A101", "D01-2"), ("A102", "D01-1"), ("A102", "D01-2")])
        boq = workbook["BOQ"]
        counts = next(
            boq.cell(row=r, column=11).value for r in range(1, boq.max_row + 1)
            if boq.cell(row=r, column=1).value == "1.1"
        )
        self.assertTrue(counts.startswith("A101"), counts)
        self.assertIn("bottom", refs.cell(row=1, column=12).value)

    def tmp_dir(self) -> str:
        import tempfile

        directory = tempfile.mkdtemp(prefix="grandee-xlsx-")
        self.addCleanup(__import__("shutil").rmtree, directory, True)
        return directory


class PdfBoxTests(GrandeeAPITestCase):
    """Sheet dimensions follow the box PDF.js displays (CropBox)."""

    def test_cropbox_dimensions_are_stored(self):
        writer = PdfWriter()
        page = writer.add_blank_page(width=800, height=600)
        page.cropbox = RectangleObject([50, 50, 650, 450])
        page[NameObject("/Rotate")] = NumberObject(90)
        buffer = io.BytesIO()
        writer.write(buffer)
        project = self.create_project()
        upload = SimpleUploadedFile("cropped.pdf", buffer.getvalue(), content_type="application/pdf")
        response = self.client.post(f"/api/projects/{project['id']}/drawings", {"file": upload})
        self.assertEqual(response.status_code, 200, response.content)
        sheet = response.json()["sheets"][0]
        self.assertEqual((sheet["width_pt"], sheet["height_pt"]), (600.0, 400.0))
