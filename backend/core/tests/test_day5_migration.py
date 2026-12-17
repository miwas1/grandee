"""Day 5 migration 0018: additive, repeatable and reversible with identical totals.

Creates count-based bill data at migration 0017 (historical models), applies
0018, checks every quantity and amount through the typed path, rolls back to
0017 and checks the legacy totals again.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("core", "0017_day5_dimension_evidence")]
AFTER = [("core", "0018_day5_measurement_engine")]


def legacy_totals(apps) -> dict:
    """Legacy count rule computed with historical models only."""
    BOQItem = apps.get_model("core", "BOQItem")
    Entity = apps.get_model("core", "Entity")
    totals = {}
    for item in BOQItem.objects.all():
        counted = Entity.objects.filter(boq_item=item, sheet__counts_toward_quantities=True, duplicate_of__isnull=True).exclude(
            verification="rejected"
        ).count()
        if item.override_quantity is not None:
            quantity = item.override_quantity.quantize(Decimal("0.001"))
        else:
            quantity = max(Decimal("0.000"), (Decimal(counted) + item.quantity_adjustment).quantize(Decimal("0.001")))
        amount = (item.rate * quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if item.rate is not None else None
        totals[str(item.id)] = (quantity, amount)
    return totals


class MigrationParityTests(TransactionTestCase):
    def setUp(self):
        self.executor = MigrationExecutor(connection)
        self.executor.migrate(BEFORE)
        apps = self.executor.loader.project_state(BEFORE).apps
        Project = apps.get_model("core", "Project")
        Drawing = apps.get_model("core", "Drawing")
        Sheet = apps.get_model("core", "Sheet")
        EntityType = apps.get_model("core", "EntityType")
        Entity = apps.get_model("core", "Entity")
        BOQSection = apps.get_model("core", "BOQSection")
        BOQItem = apps.get_model("core", "BOQItem")
        project = Project.objects.create(name="Migration parity", currency="NGN")
        drawing = Drawing.objects.create(project=project, original_filename="a.pdf", file="drawings/a.pdf", sha256="x" * 64, page_count=2)
        active = Sheet.objects.create(drawing=drawing, page_number=1, sheet_number="A101", width_pt=1000, height_pt=700)
        superseded = Sheet.objects.create(drawing=drawing, page_number=2, sheet_number="A101", revision="old", width_pt=1000,
                                          height_pt=700, counts_toward_quantities=False)
        door_type = EntityType.objects.filter(category="door").first() or EntityType.objects.create(code="DX", name="Door", category="door")
        section = BOQSection.objects.create(project=project, title="Doors", code="D")
        self.door = BOQItem.objects.create(section=section, code="D.01", description="Door", unit="No.", rate=Decimal("85000.00"))
        self.adjusted = BOQItem.objects.create(section=section, code="D.02", description="Door", unit="No.", rate=Decimal("90000.50"),
                                               quantity_adjustment=Decimal("2"))
        self.overridden = BOQItem.objects.create(section=section, code="D.03", description="Door", unit="No.", rate=Decimal("1.33"),
                                                 override_quantity=Decimal("7.5"), override_reason="site")
        self.unpriced = BOQItem.objects.create(section=section, code="D.04", description="Door", unit="No.")
        for x, item, sheet, verification in (
            (0.1, self.door, active, "verified"),
            (0.2, self.door, active, "unverified"),
            (0.3, self.door, active, "rejected"),
            (0.4, self.door, superseded, "verified"),
            (0.5, self.adjusted, active, "verified"),
            (0.6, self.unpriced, active, "verified"),
        ):
            Entity.objects.create(sheet=sheet, entity_type=door_type, x=x, y=0.5, boq_item=item, verification=verification)
        self.before = legacy_totals(apps)

    def tearDown(self):
        self.executor.loader.build_graph()
        self.executor.migrate(self.executor.loader.graph.leaf_nodes())

    def test_forward_backward_and_repeat_preserve_totals(self):
        self.assertEqual(self.before[str(self.door.id)], (Decimal("2.000"), Decimal("170000.00")))
        self.assertEqual(self.before[str(self.adjusted.id)], (Decimal("3.000"), Decimal("270001.50")))
        self.executor.loader.build_graph()
        self.executor.migrate(AFTER)
        apps_after = self.executor.loader.project_state(AFTER).apps
        BOQItem = apps_after.get_model("core", "BOQItem")
        self.assertEqual(set(BOQItem.objects.values_list("quantity_type", flat=True)), {"count"})
        self.assertEqual(legacy_totals(apps_after), self.before)
        # Current models: the typed path reproduces the legacy computation.
        from core.models import BOQItem as LiveItem
        from core.models import Project
        from core.services import quantity_parity

        live = {str(i.id): (i.effective_quantity, i.amount) for i in LiveItem.objects.all()}
        self.assertEqual(live, self.before)
        report = quantity_parity.report(Project.objects.get())
        self.assertTrue(report["count_rows_match"])
        self.assertEqual(report["legacy_count_total"], report["typed_count_total"])
        # 170,000.00 + 270,001.50 + (7.5 x 1.33 = 9.975 -> 9.98 half-up); the unpriced row adds nothing.
        self.assertEqual(report["legacy_count_total"], "440011.48")
        # Rollback to 0017: the additive columns go, the data and totals stay.
        self.executor.loader.build_graph()
        self.executor.migrate(BEFORE)
        apps_back = self.executor.loader.project_state(BEFORE).apps
        self.assertEqual(legacy_totals(apps_back), self.before)
        # Repeat the forward migration: still identical.
        self.executor.loader.build_graph()
        self.executor.migrate(AFTER)
        self.assertEqual(legacy_totals(self.executor.loader.project_state(AFTER).apps), self.before)
