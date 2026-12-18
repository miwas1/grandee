"""Exercise measured quantity write races on a disposable PostgreSQL database."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

from django.db import connections
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature

from core.models import BOQItem, DeductionApproval, Drawing, Entity, EntityType, Project, Sheet
from core.services import measured_boq
from core.services import measurement_service as ms
from core.tests.day5_measure_fixtures import FLAGS


@skipUnlessDBFeature("has_select_for_update", "has_select_for_no_key_update")
@override_settings(**FLAGS)
class PostgreSQLWriteTests(TransactionTestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Concurrent takeoff")
        self.measurement = ms.create_custom_measurement(
            self.project,
            {"label": "Figured length", "unit": "m", "formula": "length",
             "inputs": [{"name": "length", "unit": "m", "value": "6", "note": "Test dimension"}]},
        )

    def concurrently(self, operation, *values):
        ready = Barrier(len(values))

        def run(value):
            try:
                ready.wait(timeout=10)
                return operation(value)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(values)) as workers:
            return list(workers.map(run, values))

    def test_two_edits_to_same_version_only_commit_once(self):
        def edit(value):
            try:
                ms.set_manual_input(
                    self.measurement, "length",
                    {"value": value, "unit": "m", "note": "Test amendment", "expected_version": self.measurement.version},
                )
                return 200
            except ms.MeasurementServiceError as error:
                self.assertEqual(error.code, "stale_version")
                return error.status

        self.assertCountEqual(self.concurrently(edit, "7", "8"), [200, 409])
        self.measurement.refresh_from_db()
        self.assertIn(self.measurement.net, {Decimal("7"), Decimal("8")})

    def test_duplicate_approval_records_one_decision_and_one_deduction(self):
        ms.add_adjustment(self.measurement, {"kind": "deduction", "unit": "m", "quantity": "1", "reason": "Test return"})
        deduction = self.measurement.adjustments.get()
        results = self.concurrently(lambda by: ms.approve_adjustment(deduction, by=by), "QS1", "QS2")
        self.assertEqual([row["status"] for row in results], ["approved", "approved"])
        self.assertEqual(DeductionApproval.objects.filter(adjustment=deduction, action="approve").count(), 1)
        self.measurement.refresh_from_db()
        self.assertEqual(self.measurement.net, Decimal("5"))

    def test_concurrent_generation_keeps_one_opening_and_one_bill_row(self):
        drawing = Drawing.objects.create(
            project=self.project, file="fixture.pdf", original_filename="fixture.pdf", page_count=1, sha256="x" * 64,
        )
        sheet = Sheet.objects.create(drawing=drawing, page_number=1, width_pt=600, height_pt=800)
        door_type, _ = EntityType.objects.get_or_create(code="D01", defaults={"name": "Door", "category": "door"})
        door = Entity.objects.create(sheet=sheet, entity_type=door_type, x=0.3, y=0.4)
        self.concurrently(
            lambda by: measured_boq.generate(self.project, {"categories": ["doors"]}, by=by), "QS1", "QS2",
        )
        item = BOQItem.objects.get(section__project=self.project, quantity_type="count")
        self.assertEqual(item.effective_quantity, Decimal("1"))
        door.refresh_from_db()
        self.assertEqual(door.boq_item_id, item.id)
