"""Shared synthetic fixture for Day 5 measurement acceptance tests.

One 6.000 m x 3.000 m confirmed wall on the synthetic grid sheet with a
0.90 x 2.10 door and two 1.20 x 1.20 windows hosted on it. Every value is
explicitly confirmed; nothing is inferred from the drawing graphics. These
are exact arithmetic fixtures, not detection-accuracy evidence.
"""
from __future__ import annotations

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from core.models import Entity, WallRun
from core.tests.base import GrandeeAPITestCase
from grids import synthetic

A3 = synthetic.A3

FLAGS = dict(
    GRANDEE_ENABLE_WALL_MEASUREMENTS=True,
    GRANDEE_ENABLE_TYPED_BOQ_LINKS=True,
    GRANDEE_ENABLE_MEASURED_BOQ=True,
)


def confirmed(value: str) -> dict:
    return {"value": value, "confirmed": True, "source": "user"}


@override_settings(**FLAGS)
class MeasureBase(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Day 5 measurement project")
        data, _truth = synthetic.build("complete")
        upload = SimpleUploadedFile("plan.pdf", data, content_type="application/pdf")
        response = self.client.post(f"/api/projects/{self.project['id']}/drawings", {"file": upload})
        self.assertEqual(response.status_code, 200, response.content)
        self.sheet = response.json()["sheets"][0]
        self.sheet_id = self.sheet["id"]
        self.json_patch(f"/api/sheets/{self.sheet_id}", {"sheet_number": "A101", "floor": "Ground Floor"})
        self.types = self.entity_types()

    # -- drawing helpers ---------------------------------------------------
    def mark_pt(self, code, x_pt, y_pt, **extra):
        payload = {"entity_type_id": self.types[code]["id"], "x": x_pt / A3[0], "y": y_pt / A3[1], **extra}
        response = self.json_post(f"/api/sheets/{self.sheet_id}/entities", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def trace_wall(self, points_pt, **extra):
        payload = {"entity_type_id": self.types["WALL"]["id"], "points": [[x / A3[0], y / A3[1]] for x, y in points_pt], **extra}
        response = self.json_post(f"/api/sheets/{self.sheet_id}/entities", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def wall_run(self, points_pt, length="6.000", height="3.000", label="W1"):
        wall = self.trace_wall(points_pt, label=label)
        response = self.json_post(
            f"/api/sheets/{self.sheet_id}/wall-runs",
            {"source_entity_id": wall["id"], "length_m": length, "height_m": height, "label": label},
        )
        self.assertEqual(response.status_code, 200, response.content)
        run = response.json()
        response = self.json_post(f"/api/wall-runs/{run['id']}/confirm", {"confirmed_by": "QS"})
        self.assertEqual(response.status_code, 200, response.content)
        return WallRun.objects.get(id=run["id"]), wall

    def opening(self, code, x_pt, y_pt, width, height, tag):
        return self.mark_pt(
            code, x_pt, y_pt, tag=tag,
            bbox=[(x_pt - 4) / A3[0], (y_pt - 8) / A3[1], (x_pt + 4) / A3[0], (y_pt + 8) / A3[1]],
            attributes={"width_m": confirmed(width), "height_m": confirmed(height)},
        )

    def host(self, wall_run, opening):
        response = self.json_post(f"/api/wall-runs/{wall_run.id}/openings", {"opening_entity_id": opening["id"]})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def standard_wall(self):
        """6 m x 3 m wall on axis B between 2 and 4, one door and two windows."""
        self.wall, self.wall_entity = self.wall_run([(246, 274), (246, 466)])
        self.door = self.opening("D01", 246, 300, "0.900", "2.100", "D01")
        self.window1 = self.opening("W01", 246, 360, "1.200", "1.200", "W01")
        self.window2 = self.opening("W01", 246, 430, "1.200", "1.200", "W01")
        for opening in (self.door, self.window1, self.window2):
            self.host(self.wall, opening)
        return self.wall

    def door_count(self) -> int:
        return Entity.objects.filter(sheet_id=self.sheet_id, entity_type__category="door").count()
