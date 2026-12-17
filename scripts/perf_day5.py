#!/usr/bin/env python3
"""Day 5 performance probe on a synthetic project (isolated database).

Creates N confirmed 6 m x 3 m walls with one door and two windows each, a
room per wall, classifies the walls, approves every proposed deduction, then
times: bill generation, a single opening resize (dependency recalculation),
the BOQ payload, the typed workbook and the annotated PDF.

Run from backend/ with an isolated database:

    GRANDEE_DB_PATH=/tmp/perf.sqlite3 GRANDEE_MEDIA_ROOT=/tmp/perf-media \
      .venv/bin/python ../scripts/perf_day5.py --walls 40
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "grandee.settings")
os.environ["GRANDEE_ENABLE_WALL_MEASUREMENTS"] = "1"
os.environ["GRANDEE_ENABLE_TYPED_BOQ_LINKS"] = "1"
os.environ["GRANDEE_ENABLE_MEASURED_BOQ"] = "1"
sys.path.insert(0, os.getcwd())

import django  # noqa: E402

django.setup()

from django.core.files.base import ContentFile  # noqa: E402
from django.core.management import call_command  # noqa: E402

timings: dict[str, float] = {}


def timed(label):
    class _T:
        def __enter__(self):
            self.t = time.perf_counter()

        def __exit__(self, *exc):
            timings[label] = round(time.perf_counter() - self.t, 3)
    return _T()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--walls", type=int, default=40)
    args = parser.parse_args()
    call_command("migrate", verbosity=0)
    from core.models import Drawing, Entity, EntityType, MeasurementAdjustment, Project, Sheet
    from core.services import entities as entity_service
    from core.services import measured_boq, measurements, measurement_service as ms, measurement_setup as setup, workbook, annotated_pdf
    from core.services.boq import project_boq
    from grids import synthetic

    data, _truth = synthetic.build("complete")
    project = Project.objects.create(name=f"perf {args.walls} walls")
    drawing = Drawing(project=project, original_filename="perf.pdf", sha256="p" * 64, page_count=1, size_bytes=len(data))
    drawing.file.save("perf.pdf", ContentFile(data), save=True)
    sheet = Sheet.objects.create(drawing=drawing, page_number=1, sheet_number="A101", floor="Ground Floor", width_pt=1190.55, height_pt=841.89)
    wall_type = EntityType.objects.get(code="WALL")
    door_type = EntityType.objects.filter(category="door").first()
    window_type = EntityType.objects.filter(category="window").first()

    def confirmed(v):
        return {"value": v, "confirmed": True, "source": "user"}

    walls = []
    with timed("setup_walls_hosts_classify_s"):
        for i in range(args.walls):
            x = 0.05 + 0.9 * (i / max(1, args.walls))
            wall_entity = Entity.objects.create(sheet=sheet, entity_type=wall_type, points=[[x, 0.2], [x, 0.8]], source="manual")
            run = measurements.create_wall_run(sheet, wall_entity.id, label=f"W{i + 1}", length_m="6.000", height_m="3.000", confirmed=True)
            for kind, y, w, h in ((door_type, 0.3, "0.900", "2.100"), (window_type, 0.5, "1.200", "1.200"), (window_type, 0.7, "1.200", "1.200")):
                e = Entity.objects.create(sheet=sheet, entity_type=kind, x=x, y=y, bbox=[x - 0.003, y - 0.01, x + 0.003, y + 0.01],
                                          attributes={"width_m": confirmed(w), "height_m": confirmed(h)})
                measurements.host_opening(run, e.id)
            setup.classify_wall(run, {"position": "internal", "material": "Sandcrete blockwork", "material_confirmed": True,
                                      "thickness_m": "0.225", "thickness_confirmed": True}, by="perf")
            setup.create_room_boundary(project, {"name": f"Room {i + 1}", "sheet_id": str(sheet.id), "length": "5", "width": "4",
                                                 "confirm": True, "adjacent_wall_run_ids": [str(run.id)]}, by="perf")
            walls.append(run)
    with timed("approve_all_deductions_s"):
        for adj in MeasurementAdjustment.objects.filter(measurement__project=project, status="proposed"):
            ms.approve_adjustment(adj, by="perf")
    with timed("generate_boq_s"):
        summary = measured_boq.generate(project, {}, by="perf")
    door = Entity.objects.filter(sheet=sheet, entity_type=door_type).first()
    with timed("resize_one_door_recalculate_s"):
        entity_service.update_entity(door, attributes={"width_m": confirmed("1.000"), "height_m": confirmed("2.100")})
    with timed("boq_payload_s"):
        boq = project_boq(project)
    with timed("workbook_build_s"):
        book, _name = workbook.build(project, mode="draft")
    with timed("annotated_pdf_s"):
        pdf, _name = annotated_pdf.build(project)
    result = {
        "walls": args.walls,
        "openings": args.walls * 3,
        "rooms": args.walls,
        "measurements": project.measurements.count(),
        "adjustments": MeasurementAdjustment.objects.filter(measurement__project=project).count(),
        "bill_rows": sum(len(s["items"]) for s in boq["sections"]),
        "workbook_bytes": len(book),
        "annotated_pdf_bytes": len(pdf),
        "created_items": len(summary["created_items"]),
        "timings_s": timings,
    }
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
