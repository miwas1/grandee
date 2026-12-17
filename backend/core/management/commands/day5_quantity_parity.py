"""Print the Day 5 count-path parity report for every project (read-only)."""
import json

from django.core.management.base import BaseCommand

from core.models import Project
from core.services import quantity_parity


class Command(BaseCommand):
    help = "Compare legacy count quantities and amounts with the typed quantity path (read-only)."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", help="Print the full JSON report.")

    def handle(self, *args, **options):
        failures = 0
        reports = []
        for project in Project.objects.order_by("created_at"):
            report = quantity_parity.report(project)
            reports.append(report)
            failures += report["mismatches"]
            if not options["json"]:
                self.stdout.write(
                    f"{project.name}: count rows match={report['count_rows_match']} "
                    f"legacy={report['legacy_count_total']} typed={report['typed_count_total']} "
                    f"measured/manual={report['typed_measured_and_manual_total']} types={report['rows_by_quantity_type']}"
                )
        if options["json"]:
            self.stdout.write(json.dumps(reports, indent=2))
        if failures:
            raise SystemExit(1)
