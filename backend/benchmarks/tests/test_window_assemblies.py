from django.test import SimpleTestCase

from benchmarks.detectors.base import make_candidate
from benchmarks.detectors.context import build_context_from_pdf
from benchmarks.detectors.detector_g import EnsembleDetector
from grids.synthetic import Canvas, write_pdf


class PhysicalWindowTests(SimpleTestCase):
    def test_shared_rails_group_three_and_four_lights_without_crossing_frames(self):
        canvas = Canvas(700, 500)
        frames = [(60, 150, 3), (156, 276, 4), (295, 385, 3), (410, 500, 3)]
        for left, right, count in frames:
            for y in (198, 202):
                canvas.line(left, y, right, y, 0.4)
            for index in range(count + 1):
                x = left + (right - left) * index / count
                canvas.line(x, 198, x, 202, 0.4)
        # The façade continues past the frames and meets a perpendicular window.
        canvas.line(30, 193, 550, 193, 0.4)
        canvas.line(30, 208, 550, 208, 0.4)
        canvas.line(502, 202, 502, 240, 0.4)
        canvas.line(498, 202, 498, 240, 0.4)
        region = build_context_from_pdf(pdf_bytes=write_pdf([canvas]), width_pt=700, height_pt=500)
        panels = []
        for left, right, count in frames:
            for index in range(count):
                width = (right - left) / count
                x = left + width * index
                span = [[x / 700, .4], [(x + width) / 700, .4]]
                panels.append(make_candidate(
                    detector_key="B", algorithm_version="1", region=region, category="window",
                    subtype="window_assembly", bbox=[x / 700, .396, (x + width) / 700, .404],
                    raw_score=.85, orientation_deg=0, opening_segment=span, index=len(panels),
                ).to_dict())
        panels.append(make_candidate(
            detector_key="B", algorithm_version="1", region=region, category="window", subtype="window_assembly",
            bbox=[498 / 700, .404, 502 / 700, .48], raw_score=.85, orientation_deg=90,
            opening_segment=[[500 / 700, .404], [500 / 700, .48]], index=len(panels),
        ).to_dict())
        result = EnsembleDetector().merge(
            [{"detector_key": "B", "candidates": panels}], region=region,
            options={"group_window_lights": True},
        )
        self.assertEqual(len(result.candidates), 5)
        self.assertEqual(
            sorted(len(c.supporting_evidence.get("physical_components", [])) for c in result.candidates),
            [0, 3, 3, 3, 4],
        )


class SlidingDoorTests(SimpleTestCase):
    def test_remote_collinear_lines_are_not_sliding_door_jambs(self):
        from benchmarks.detectors.registry import get_detector

        for connected in (True, False):
            with self.subTest(connected=connected):
                canvas = Canvas(500, 400)
                canvas.line(160, 200, 220, 200, 0.4)
                canvas.line(175, 205, 235, 205, 0.4)
                ends = (160, 235) if connected else (90, 302)
                canvas.line(35, 202, ends[0], 202, 0.4)
                canvas.line(ends[1], 202, 395, 202, 0.4)
                region = build_context_from_pdf(pdf_bytes=write_pdf([canvas]), width_pt=500, height_pt=400)
                output = get_detector("A").run(region)
                self.assertEqual(len([c for c in output.candidates if c.proposed_subtype == "sliding"]), int(connected))
