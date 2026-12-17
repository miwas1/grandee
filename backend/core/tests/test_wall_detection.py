"""Stage 4A: vector wall suggestions, editable proposals and caching."""
from __future__ import annotations

import math

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings

from benchmarks.detectors.vector_geometry import extract_page_vector
from core.models import Entity, WallRun, WallSuggestionDecision, WallSuggestionRun
from core.services import wall_detection
from core.tests.base import GrandeeAPITestCase
from grids.synthetic import A3, Canvas, write_pdf

W, H = A3


def _pdf(canvas: Canvas) -> bytes:
    return write_pdf([canvas])


def _extract(canvas: Canvas):
    return extract_page_vector(_pdf(canvas), 1)


def _rect_walls(canvas: Canvas, x0, y0, x1, y1, thickness=6.0, angle=0.0, origin=(300.0, 300.0)):
    """Draw a closed double-line rectangle (optionally rotated about origin)."""

    def rotate(points):
        if not angle:
            return points
        rad = math.radians(angle)
        cos, sin = math.cos(rad), math.sin(rad)
        ox, oy = origin
        return [
            (ox + (x - ox) * cos - (y - oy) * sin, oy + (x - ox) * sin + (y - oy) * cos)
            for x, y in points
        ]

    outer = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    inner = [
        (x0 + thickness, y0 + thickness),
        (x1 - thickness, y0 + thickness),
        (x1 - thickness, y1 - thickness),
        (x0 + thickness, y1 - thickness),
    ]
    canvas.polyline(rotate(outer), width=0.7, closed=True)
    canvas.polyline(rotate(inner), width=0.7, closed=True)


def _wall_pair(canvas: Canvas, start, end, thickness=6.0):
    """Draw two parallel face lines separated by ``thickness`` (perpendicular)."""
    x0, y0 = start
    x1, y1 = end
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / length, dx / length
    half = thickness / 2.0
    for sign in (-1.0, 1.0):
        ox, oy = nx * half * sign, ny * half * sign
        canvas.line(x0 + ox, y0 + oy, x1 + ox, y1 + oy, 0.6)


class WallDetectionGeometryTests(SimpleTestCase):
    def detect(self, canvas, **kwargs):
        vector = _extract(canvas)
        return wall_detection.detect_wall_candidates(vector, frame=vector.frame, **kwargs)

    def test_rectangle_produces_four_paired_wall_candidates(self):
        canvas = Canvas(W, H)
        _rect_walls(canvas, 100, 100, 400, 300)
        result = self.detect(canvas)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["counts"]["candidates"], 4)
        orientations = sorted(round(row["orientation_deg"]) for row in result["candidates"])
        self.assertEqual(orientations, [0, 0, 90, 90])
        self.assertTrue(all(abs(row["separation_pt"] - 6.0) < 0.2 for row in result["candidates"]))
        for candidate in result["candidates"]:
            self.assertEqual(candidate["classification"], "provisional")
            self.assertEqual(candidate["internal_external"], "unclassified")
            self.assertIsNone(candidate["physical_thickness_m"])
            self.assertEqual(len(candidate["faces"]["a"]), 2)
            self.assertEqual(len(candidate["faces"]["b"]), 2)
            self.assertEqual(len(candidate["centerline"]), 2)
            # Normalised geometry stays inside the page.
            for point in candidate["centerline"]:
                self.assertTrue(0.0 <= point[0] <= 1.0 and 0.0 <= point[1] <= 1.0)
        # No false candidates from the shorter closed frame lines.
        self.assertFalse(any(row["length_pt"] < 100 for row in result["candidates"]))

    def test_l_junction_stays_two_runs_without_branch_split(self):
        canvas = Canvas(W, H)
        _wall_pair(canvas, (100, 203), (400, 203))
        _wall_pair(canvas, (103, 200), (103, 400))
        result = self.detect(canvas)
        self.assertEqual(result["counts"]["candidates"], 2)
        self.assertFalse(any(row["evidence"].get("split_reason") == "branch" for row in result["candidates"]))

    def test_t_junction_splits_parent_at_branch(self):
        canvas = Canvas(W, H)
        _wall_pair(canvas, (100, 203), (400, 203))
        _wall_pair(canvas, (250, 203), (250, 400))
        result = self.detect(canvas)
        self.assertEqual(result["counts"]["candidates"], 3)
        branch_parts = [row for row in result["candidates"] if row["evidence"].get("split_reason") == "branch"]
        self.assertEqual(len(branch_parts), 2)
        self.assertTrue_shared_parent(branch_parts)

    def assertTrue_shared_parent(self, parts):
        parents = {row["evidence"].get("parent_candidate_id") for row in parts}
        self.assertEqual(len(parents), 1)
        self.assertTrue(next(iter(parents)))

    def test_x_junction_splits_both_parent_runs(self):
        canvas = Canvas(W, H)
        _wall_pair(canvas, (100, 203), (400, 203))
        _wall_pair(canvas, (250, 100), (250, 400))
        result = self.detect(canvas)
        self.assertEqual(result["counts"]["candidates"], 4)
        self.assertTrue(all(row["evidence"].get("split_reason") == "branch" for row in result["candidates"]))

    def test_staggered_corridor_keeps_distinct_walls(self):
        canvas = Canvas(W, H)
        _wall_pair(canvas, (103, 100), (103, 400))
        _wall_pair(canvas, (303, 120), (303, 420))
        result = self.detect(canvas)
        self.assertEqual(result["counts"]["candidates"], 2)
        self.assertEqual(sorted(round(row["orientation_deg"]) for row in result["candidates"]), [90, 90])
        lengths = sorted(round(row["length_pt"]) for row in result["candidates"])
        self.assertEqual(lengths, [300, 300])

    def test_rotated_wing_uses_aspect_correct_angles(self):
        canvas = Canvas(W, H)
        _rect_walls(canvas, 100, 100, 400, 300, angle=30.0)
        result = self.detect(canvas)
        self.assertEqual(result["counts"]["candidates"], 4)
        orientations = sorted(round(row["orientation_deg"]) for row in result["candidates"])
        self.assertEqual(orientations, [30, 30, 120, 120])
        self.assertTrue(all(abs(row["separation_pt"] - 6.0) < 0.3 for row in result["candidates"]))

    def test_wall_interrupted_by_d01_spans_opening_with_evidence(self):
        canvas = Canvas(W, H)
        for y in (200.0, 206.0):
            canvas.line(100, y, 240, y, 0.6)
            canvas.line(280, y, 400, y, 0.6)
        openings = [{"id": "door-1", "category": "door", "tag": "D01", "bbox": [240, 198, 280, 208]}]
        result = self.detect(canvas, openings=openings)
        self.assertEqual(result["counts"]["candidates"], 1)
        candidate = result["candidates"][0]
        self.assertAlmostEqual(candidate["length_pt"], 300.0, places=0)
        gaps = candidate["evidence"]["gaps"]
        self.assertTrue(any(gap["kind"] == "opening" and "door-1" in gap["opening_ids"] for gap in gaps))
        self.assertTrue(any(row["occurrence_id"] == "door-1" for row in candidate["evidence"]["openings"]))
        self.assertEqual(len(candidate["evidence"]["primitive_ids"]), 4)

    def test_grid_axis_crossing_wall_is_filtered_but_coincident_wall_face_rescued(self):
        canvas = Canvas(W, H)
        # Wall pair at y=200/206; a second pair gives a repeated 6 pt band.
        _wall_pair(canvas, (100, 203), (400, 203))
        _wall_pair(canvas, (100, 303), (400, 303))
        # Grid axes: one crosses the wall, one is coincident with the y=200 face.
        canvas.line(250, 50, 250, 450, 0.3)
        canvas.line(50, 200, 450, 200, 0.3)
        grid_axes = [
            {"id": "gx", "label": "B", "x0": 250, "y0": 50, "x1": 250, "y1": 450},
            {"id": "gy", "label": "2", "x0": 50, "y0": 200, "x1": 450, "y1": 200},
        ]
        result = self.detect(canvas, grid_axes=grid_axes)
        # Two horizontal walls remain; the coincident face was rescued.
        self.assertEqual(result["counts"]["candidates"], 2)
        rescued = [
            row
            for row in result["candidates"]
            if "grid_axis" in row["evidence"].get("rescued_flags", [])
        ]
        self.assertEqual(len(rescued), 1)
        # The crossing vertical grid axis never becomes a wall.
        self.assertFalse(any(abs(row["orientation_deg"] - 90) < 5 for row in result["candidates"]))
        rejected = {row["primitive_id"]: row["reason"] for row in result["rejected_lines"]}
        self.assertTrue(any(reason == "grid_axis" for reason in rejected.values()))

    def test_no_wall_legend_returns_no_candidates_with_evidence(self):
        canvas = Canvas(W, H)
        canvas.rect(800, 300, 200, 160, 0.5)
        for index, label in enumerate(
            ["LEGEND", "D01 TIMBER DOOR", "W01 ALUMINIUM WINDOW", "WALL 150 BLOCKWORK", "REFER NOTES", "NTS"]
        ):
            canvas.text(810, 440 - index * 22, label, 7)
        for y in (330, 370, 410, 450):
            canvas.line(805, y, 995, y, 0.3)
        result = self.detect(canvas)
        self.assertEqual(result["status"], "no_candidates")
        self.assertEqual(result["candidates"], [])
        reasons = {row["reason"] for row in result["rejected_lines"]}
        self.assertIn("text_block", reasons)

    def test_no_vectors_is_not_silently_no_walls(self):
        canvas = Canvas(W, H)
        result = self.detect(canvas)
        self.assertEqual(result["status"], "no_vectors")
        self.assertTrue(any("no_vectors_in_region" in warning for warning in result["warnings"]))

    def test_single_line_plan_is_flagged_for_manual_tracing(self):
        canvas = Canvas(W, H)
        canvas.line(100, 300, 600, 300, 0.5)
        result = self.detect(canvas)
        self.assertEqual(result["status"], "no_candidates")
        self.assertTrue(any("single_line_plan_needs_manual_tracing" in warning for warning in result["warnings"]))

    def test_curves_are_flagged_unsupported(self):
        canvas = Canvas(W, H)
        canvas.arc(300, 300, 60, 0, 90)
        result = self.detect(canvas)
        self.assertEqual(result["status"], "no_candidates")
        self.assertTrue(any("curves_unsupported" in warning for warning in result["warnings"]))

    def test_proposal_edit_operations(self):
        canvas = Canvas(W, H)
        _rect_walls(canvas, 100, 100, 400, 300)
        vector = _extract(canvas)
        result = wall_detection.detect_wall_candidates(vector, frame=vector.frame)
        frame = vector.frame
        region = (0.0, 0.0, W, H)
        cfg = wall_detection.resolve_settings(None)
        candidate = result["candidates"][0]
        trimmed = wall_detection.trim_candidate(candidate, frame, region, cfg, {"start_fraction": 0.1})
        self.assertLess(trimmed["length_pt"], candidate["length_pt"])
        self.assertEqual(trimmed["manual_edits"], 1)
        extended = wall_detection.extend_candidate(trimmed, frame, region, cfg, {"start_pt": 5.0})
        self.assertGreater(extended["length_pt"], trimmed["length_pt"])
        parts = wall_detection.split_candidate(candidate, frame, region, cfg, {"fraction": 0.5})
        self.assertEqual(len(parts), 2)
        self.assertAlmostEqual(
            sum(part["length_pt"] for part in parts), candidate["length_pt"], places=2
        )
        merged = wall_detection.merge_candidates(parts[0], parts[1], frame, region, cfg)
        self.assertAlmostEqual(merged["length_pt"], candidate["length_pt"], places=1)
        self.assertEqual(merged["manual_edits"], candidate["manual_edits"] + 3)


@override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=True, GRANDEE_ENABLE_TYPED_BOQ_LINKS=True)
class WallSuggestionAPITests(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Wall suggestion project")
        canvas = Canvas(W, H)
        _rect_walls(canvas, 100, 100, 400, 300)
        upload = SimpleUploadedFile("walls.pdf", _pdf(canvas), content_type="application/pdf")
        response = self.client.post(f"/api/projects/{self.project['id']}/drawings", {"file": upload})
        self.assertEqual(response.status_code, 200, response.content)
        self.sheet = response.json()["sheets"][0]
        self.sheet_id = self.sheet["id"]
        self.json_patch(f"/api/sheets/{self.sheet_id}", {"sheet_number": "A101", "floor": "Ground Floor"})
        self.types = self.entity_types()
        self.section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"title": "Doors"}
        ).json()
        self.door_item = self.create_item(
            self.section["id"], code="D01", description="Door D01", rate="85000.00"
        )

    def suggest(self, **payload):
        response = self.json_post(
            f"/api/sheets/{self.sheet_id}/wall-suggestions",
            {"region": [0.05, 0.05, 0.45, 0.45], **payload},
        )
        return response

    def test_suggest_cache_accept_reject_and_boq_unchanged(self):
        # Count-based BOQ baseline with one linked door.
        door = self.mark(
            self.sheet_id,
            "D01",
            x=250 / W,
            y=200 / H,
            tag="D01",
            boq_item_id=self.door_item["id"],
        )
        before_boq = self.boq(self.project["id"])
        before_entities = Entity.objects.count()
        before_wall_runs = WallRun.objects.count()

        first = self.suggest()
        self.assertEqual(first.status_code, 200, first.content)
        body = first.json()
        self.assertFalse(body["cached"])
        self.assertEqual(body["status"], "ok")
        self.assertEqual(len(body["candidates"]), 4)
        self.assertEqual(body["counts"]["candidates"], 4)
        self.assertTrue(body["rejected_lines"] is not None)
        self.assertIn("extraction_ms", body["timings_ms"])
        self.assertIn("detection_ms", body["timings_ms"])
        for candidate in body["candidates"]:
            self.assertEqual(candidate["sheet_id"], self.sheet_id)
            self.assertIn("A101", candidate["sheet_reference"])
            self.assertIn("grid_reference", candidate)
            self.assertIsNone(candidate["physical_thickness_m"])
        self.assertEqual(WallRun.objects.count(), before_wall_runs)
        self.assertEqual(Entity.objects.count(), before_entities)
        self.assertEqual(self.boq(self.project["id"])["total"], before_boq["total"])

        second = self.suggest()
        self.assertEqual(second.status_code, 200, second.content)
        self.assertTrue(second.json()["cached"])
        self.assertEqual(second.json()["run_id"], body["run_id"])
        self.assertEqual(WallSuggestionRun.objects.count(), 1)

        run_id = body["run_id"]
        accept_key = body["candidates"][0]["candidate_id"]
        reject_key = body["candidates"][1]["candidate_id"]

        accepted = self.json_post(
            f"/api/wall-suggestions/{run_id}/candidates/{accept_key}/accept",
            {"label": "Proposed wall", "length_m": "6.000", "height_m": "3.000", "confirmed_by": "QS"},
        )
        self.assertEqual(accepted.status_code, 200, accepted.content)
        accepted_body = accepted.json()
        self.assertEqual(accepted_body["wall_run"]["status"], "confirmed")
        self.assertEqual(accepted_body["wall_run"]["source_entity_id"], None)
        self.assertEqual(accepted_body["breakdown"]["draft_measurement"]["gross_area_per_face_m2"], "18.00")
        self.assertEqual(len(accepted_body["breakdown"]["faces"]), 2)
        self.assertEqual(WallRun.objects.count(), before_wall_runs + 1)
        self.assertEqual(Entity.objects.count(), before_entities)
        self.assertEqual(self.boq(self.project["id"])["total"], before_boq["total"])
        self.assertEqual(self.boq(self.project["id"])["sections"], before_boq["sections"])
        self.assertEqual(accepted_body["wall_run"]["location_evidence"]["source"], "vector_wall_suggestion")
        self.assertEqual(
            accepted_body["wall_run"]["location_evidence"]["proposal_evidence"]["primitive_ids"],
            body["candidates"][0]["evidence"]["primitive_ids"],
        )
        # Repeat acceptance is refused.
        again = self.json_post(
            f"/api/wall-suggestions/{run_id}/candidates/{accept_key}/accept",
            {"length_m": "6.000", "height_m": "3.000"},
        )
        self.assertEqual(again.status_code, 409)

        rejected = self.json_post(
            f"/api/wall-suggestions/{run_id}/candidates/{reject_key}/reject", {"reason": "not a wall"}
        )
        self.assertEqual(rejected.status_code, 200, rejected.content)
        listed = self.client.get(f"/api/wall-suggestions/{run_id}").json()
        active_keys = {row["candidate_id"] for row in listed["candidates"]}
        self.assertNotIn(accept_key, active_keys)
        self.assertNotIn(reject_key, active_keys)
        self.assertIn(accept_key, listed["accepted_keys"])
        self.assertIn(reject_key, listed["rejected_keys"])
        self.assertEqual(len(listed["candidates"]), 2)

        # Reanalysis preserves rejected and accepted decisions.
        refreshed = self.suggest(refresh=True)
        self.assertEqual(refreshed.status_code, 200, refreshed.content)
        refreshed_keys = {row["candidate_id"] for row in refreshed.json()["candidates"]}
        self.assertNotIn(accept_key, refreshed_keys)
        self.assertNotIn(reject_key, refreshed_keys)
        self.assertEqual(WallSuggestionDecision.objects.filter(sheet_id=self.sheet_id).count(), 2)
        # The linked door count and money are untouched.
        row = next(
            item
            for section in self.boq(self.project["id"])["sections"]
            for item in section["items"]
            if item["id"] == self.door_item["id"]
        )
        self.assertEqual(row["linked_count"], 1)
        self.assertEqual(str(Entity.objects.get(id=door["id"]).boq_item_id), self.door_item["id"])

    def test_edit_split_merge_trim_extend_undo(self):
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        run_id = body["run_id"]
        candidate = body["candidates"][0]
        key = candidate["candidate_id"]

        trimmed = self.json_post(
            f"/api/wall-suggestions/{run_id}/candidates/{key}/edit",
            {"operation": "trim", "params": {"start_fraction": 0.1}},
        )
        self.assertEqual(trimmed.status_code, 200, trimmed.content)
        trimmed_row = next(row for row in trimmed.json()["candidates"] if row["manual_edits"] == 1)
        self.assertLess(trimmed_row["length_pt"], candidate["length_pt"])
        trimmed_key = trimmed_row["candidate_id"]

        extended = self.json_post(
            f"/api/wall-suggestions/{run_id}/candidates/{trimmed_key}/edit",
            {"operation": "extend", "params": {"end_pt": 5.0}},
        )
        self.assertEqual(extended.status_code, 200, extended.content)
        self.assertTrue(extended.json()["undo_available"])

        undone = self.json_post(f"/api/wall-suggestions/{run_id}/undo", {})
        self.assertEqual(undone.status_code, 200, undone.content)
        self.assertTrue(any(row["candidate_id"] == trimmed_key for row in undone.json()["candidates"]))
        # Undo again restores the original candidate.
        undone2 = self.json_post(f"/api/wall-suggestions/{run_id}/undo", {})
        self.assertEqual(undone2.status_code, 200, undone2.content)
        self.assertTrue(any(row["candidate_id"] == key for row in undone2.json()["candidates"]))

        split = self.json_post(
            f"/api/wall-suggestions/{run_id}/candidates/{key}/edit",
            {"operation": "split", "params": {"fraction": 0.5}},
        )
        self.assertEqual(split.status_code, 200, split.content)
        split_body = split.json()
        self.assertEqual(len(split_body["candidates"]), len(body["candidates"]) + 1)
        new_parts = [row for row in split_body["candidates"] if row["evidence"].get("split_reason") == "manual_split"]
        self.assertEqual(len(new_parts), 2)
        merged = self.json_post(
            f"/api/wall-suggestions/{run_id}/candidates/{new_parts[0]['candidate_id']}/edit",
            {"operation": "merge", "params": {"other_candidate_id": new_parts[1]["candidate_id"]}},
        )
        self.assertEqual(merged.status_code, 200, merged.content)
        self.assertEqual(len(merged.json()["candidates"]), len(body["candidates"]))

    def test_manual_edit_count_recorded_on_accepted_wall(self):
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        run_id = body["run_id"]
        key = body["candidates"][0]["candidate_id"]
        trimmed = self.json_post(
            f"/api/wall-suggestions/{run_id}/candidates/{key}/edit",
            {"operation": "trim", "params": {"start_fraction": 0.1}},
        )
        self.assertEqual(trimmed.status_code, 200, trimmed.content)
        edited = next(row for row in trimmed.json()["candidates"] if row["manual_edits"] == 1)
        accepted = self.json_post(
            f"/api/wall-suggestions/{run_id}/candidates/{edited['candidate_id']}/accept",
            {"length_m": "6.000", "height_m": "3.000", "confirmed_by": "QS"},
        )
        self.assertEqual(accepted.status_code, 200, accepted.content)
        accepted_body = accepted.json()
        self.assertEqual(accepted_body["wall_run"]["location_evidence"]["manual_edits"], 1)
        wall = WallRun.objects.get(id=accepted_body["wall_run"]["id"])
        self.assertEqual(wall.metadata["manual_edits"], 1)
        self.assertEqual(wall.metadata["origin"], "vector_wall_suggestion")
        decision = WallSuggestionDecision.objects.get(candidate_key=edited["candidate_id"])
        self.assertEqual(decision.evidence["manual_edits"], 1)

    def test_existing_manual_wall_run_is_not_overwritten(self):
        # Create a manual wall occurrence and confirmed wall run matching one
        # rectangle side's candidate centreline (y = 103 pt, x 106..394 pt).
        payload = {
            "entity_type_id": self.types["WALL"]["id"],
            "points": [[106 / W, 103 / H], [394 / W, 103 / H]],
        }
        wall = self.json_post(f"/api/sheets/{self.sheet_id}/entities", payload).json()
        created = self.json_post(
            f"/api/sheets/{self.sheet_id}/wall-runs",
            {"source_entity_id": wall["id"], "length_m": "6.000", "height_m": "3.000", "confirmed": True},
        )
        self.assertEqual(created.status_code, 200, created.content)
        manual_run_id = created.json()["id"]
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        overlapping = [row for row in response.json()["candidates"] if row["existing_wall_run_id"]]
        self.assertTrue(overlapping)
        self.assertEqual(overlapping[0]["existing_wall_run_id"], manual_run_id)
        conflict = self.json_post(
            f"/api/wall-suggestions/{response.json()['run_id']}/candidates/{overlapping[0]['candidate_id']}/accept",
            {"length_m": "6.000", "height_m": "3.000"},
        )
        self.assertEqual(conflict.status_code, 409)
        manual = WallRun.objects.get(id=manual_run_id)
        self.assertEqual(str(manual.source_entity_id), wall["id"])
        self.assertEqual(manual.status, "confirmed")

    def test_feature_flag_off_refuses_suggestions(self):
        with override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=False):
            response = self.suggest()
        self.assertEqual(response.status_code, 409)
        self.assertIn("GRANDEE_ENABLE_WALL_MEASUREMENTS", response.json()["detail"])
        self.assertEqual(WallSuggestionRun.objects.count(), 0)

    def test_day4_status_reports_suggestion_flag(self):
        response = self.client.get("/api/day4/status")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["wall_suggestions_enabled"])
        with override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=False):
            response = self.client.get("/api/day4/status")
        self.assertFalse(response.json()["wall_suggestions_enabled"])
