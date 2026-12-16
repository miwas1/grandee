"""Grid workflow through the HTTP API: detect, review, edit, undo, re-detect."""
from __future__ import annotations

from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile

from core.tests.base import GrandeeAPITestCase
from grids import synthetic
from grids.models import GridAxis, GridDetectionRun, GridLabel, GridSystem


class GridAPITests(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project()
        data, self.truth = synthetic.build("complete")
        upload = SimpleUploadedFile("grid.pdf", data, content_type="application/pdf")
        response = self.client.post(f"/api/projects/{self.project['id']}/drawings", {"file": upload})
        self.assertEqual(response.status_code, 200, response.content)
        self.sheet_id = response.json()["sheets"][0]["id"]

    # -- helpers ---------------------------------------------------------
    def detect(self, config=None):
        response = self.json_post(f"/api/sheets/{self.sheet_id}/grids/detect", {"config": config})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def grids(self):
        response = self.client.get(f"/api/sheets/{self.sheet_id}/grids")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def axis(self, label: str) -> dict:
        for system in self.grids()["systems"]:
            for axis in system["axes"]:
                if axis["normalised_label"] == label:
                    return axis
        raise AssertionError(f"no axis {label}")

    def system(self) -> dict:
        systems = self.grids()["systems"]
        self.assertEqual(len(systems), 1)
        return systems[0]

    # -- detection ---------------------------------------------------------
    def test_detect_creates_system_axes_intersections_and_bays(self):
        data = self.detect()
        self.assertEqual(data["run"]["status"], "completed")
        self.assertEqual(data["run"]["summary"]["created"], 11)
        system = data["systems"][0]
        self.assertEqual(system["counts"]["axes"], 11)
        self.assertEqual(system["counts"]["intersections"], 30)
        self.assertEqual(system["counts"]["bays"], 20)
        labels = sorted(a["normalised_label"] for a in system["axes"])
        self.assertEqual(labels, sorted(t["label"] for t in self.truth["pages"][0]["axes"]))
        axis = system["axes"][0]
        for key in ("start", "end", "original_label", "normalised_label", "angle_deg", "supporting_geometry",
                    "detection_method", "confidence", "verification", "source", "user_modified", "region"):
            self.assertIn(key, axis)
        self.assertEqual(axis["source"], "detected")
        self.assertTrue(axis["labels"])
        self.assertTrue(all(0 <= v <= 1 for v in axis["start"] + axis["end"]))

    def test_diagnostics_are_kept_per_run(self):
        run_id = self.detect()["run"]["id"]
        response = self.client.get(f"/api/grid-runs/{run_id}/diagnostics")
        self.assertEqual(response.status_code, 200)
        diagnostics = response.json()["diagnostics"]
        self.assertTrue(any(c["status"] == "rejected" for c in diagnostics["candidates"]))
        self.assertTrue(diagnostics["labels"])
        self.assertTrue(diagnostics["associations"])
        runs = self.client.get(f"/api/sheets/{self.sheet_id}/grids/runs").json()
        self.assertEqual(runs[0]["id"], run_id)

    def test_sheet_without_grids(self):
        project = self.create_project("Plain")
        drawing = self.upload_sample(project["id"])
        sheet_id = drawing["sheets"][0]["id"]
        response = self.json_post(f"/api/sheets/{sheet_id}/grids/detect", {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["systems"], [])

    # -- editing -----------------------------------------------------------
    def test_edit_label_keeps_original_text(self):
        self.detect()
        axis = self.axis("B")
        response = self.json_patch(f"/api/grid-axes/{axis['id']}", {"label": "b1"})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["normalised_label"], "B1")
        self.assertEqual(body["original_label"], "B")
        self.assertEqual(body["label_source"], "user")
        self.assertTrue(body["user_modified"])
        labels = {p["label"] for p in self.system()["intersections"]}
        self.assertIn("B1/1", labels)

    def test_confirm_locks_and_locked_axis_refuses_edits(self):
        self.detect()
        axis = self.axis("C")
        response = self.json_patch(f"/api/grid-axes/{axis['id']}", {"verification": "confirmed"})
        self.assertTrue(response.json()["locked"])
        blocked = self.json_patch(f"/api/grid-axes/{axis['id']}", {"start": [0.3, 0.2]})
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(self.client.delete(f"/api/grid-axes/{axis['id']}").status_code, 409)
        self.assertEqual(self.json_patch(f"/api/grid-axes/{axis['id']}", {"locked": False}).status_code, 200)
        moved = self.json_patch(f"/api/grid-axes/{axis['id']}", {"translate": [0.01, 0]})
        self.assertEqual(moved.status_code, 200)

    def test_move_rotate_and_intersections_follow(self):
        self.detect()
        axis = self.axis("A")
        before = {p["label"]: (p["x"], p["y"]) for p in self.system()["intersections"]}
        response = self.json_patch(f"/api/grid-axes/{axis['id']}", {"translate": [0.02, 0]})
        self.assertEqual(response.status_code, 200)
        after = {p["label"]: (p["x"], p["y"]) for p in self.system()["intersections"]}
        self.assertAlmostEqual(after["A/1"][0], before["A/1"][0] + 0.02, places=4)
        rotated = self.json_patch(f"/api/grid-axes/{axis['id']}", {"rotate_deg": 5}).json()
        self.assertAlmostEqual(rotated["angle_deg"], (axis["angle_deg"] + 5) % 180, places=1)
        off_page = self.json_patch(f"/api/grid-axes/{axis['id']}", {"translate": [2, 0]})
        self.assertEqual(off_page.status_code, 400)
        bad_point = self.json_patch(f"/api/grid-axes/{axis['id']}", {"start": [1.5, 0.2]})
        self.assertEqual(bad_point.status_code, 400)

    def test_delete_undo_redo_restores_same_axis_and_labels(self):
        self.detect()
        axis = self.axis("D")
        label_count = GridLabel.objects.filter(axis_id=axis["id"]).count()
        self.assertGreater(label_count, 0)
        self.assertEqual(self.client.delete(f"/api/grid-axes/{axis['id']}").status_code, 200)
        system = self.system()
        self.assertEqual(system["counts"]["axes"], 10)
        self.assertEqual(system["counts"]["intersections"], 25)
        undo = self.client.post(f"/api/sheets/{self.sheet_id}/grids/undo")
        self.assertEqual(undo.status_code, 200)
        restored = self.axis("D")
        self.assertEqual(restored["id"], axis["id"])
        self.assertEqual(GridLabel.objects.filter(axis_id=axis["id"]).count(), label_count)
        self.assertEqual(self.system()["counts"]["intersections"], 30)
        redo = self.client.post(f"/api/sheets/{self.sheet_id}/grids/redo")
        self.assertEqual(redo.status_code, 200)
        self.assertEqual(self.system()["counts"]["axes"], 10)
        self.assertEqual(self.client.post(f"/api/sheets/{self.sheet_id}/grids/redo").status_code, 409)

    def test_undo_of_label_edit_and_history_status(self):
        self.detect()
        self.assertFalse(self.grids()["history"]["undo_available"], "detection is not undoable")
        axis = self.axis("E")
        self.json_patch(f"/api/grid-axes/{axis['id']}", {"label": "Z"})
        self.assertEqual(self.grids()["history"]["last_action"], "rename axis")
        self.client.post(f"/api/sheets/{self.sheet_id}/grids/undo")
        self.assertEqual(self.axis("E")["id"], axis["id"])
        self.assertEqual(self.client.post(f"/api/sheets/{self.sheet_id}/grids/undo").status_code, 409)

    def test_add_manual_axis_joins_crossing_grid(self):
        self.detect()
        axis_a, axis_b = self.axis("A"), self.axis("B")
        x = (axis_a["start"][0] + axis_b["start"][0]) / 2
        response = self.json_post(
            f"/api/sheets/{self.sheet_id}/grid-axes",
            {"start": [x, axis_a["start"][1]], "end": [x, axis_a["end"][1]], "label": "A.5"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        created = response.json()
        self.assertEqual(created["source"], "manual")
        self.assertEqual(created["system_id"], self.system()["id"])
        self.assertEqual(self.system()["counts"]["intersections"], 35)
        # Undo removes it again.
        self.client.post(f"/api/sheets/{self.sheet_id}/grids/undo")
        self.assertEqual(self.system()["counts"]["axes"], 11)

    def test_manual_axis_validation(self):
        bad = self.json_post(f"/api/sheets/{self.sheet_id}/grid-axes", {"start": [0.1, 0.1], "end": [0.1005, 0.1]})
        self.assertEqual(bad.status_code, 400)
        outside = self.json_post(f"/api/sheets/{self.sheet_id}/grid-axes", {"start": [-0.1, 0.1], "end": [0.5, 0.1]})
        self.assertEqual(outside.status_code, 400)
        alone = self.json_post(f"/api/sheets/{self.sheet_id}/grid-axes", {"start": [0.8, 0.9], "end": [0.95, 0.9]})
        self.assertEqual(alone.status_code, 200)
        self.assertEqual(GridSystem.objects.get(id=alone.json()["system_id"]).source, "manual")

    def test_confirm_and_reject_system(self):
        self.detect()
        system = self.system()
        confirmed = self.client.post(f"/api/grid-systems/{system['id']}/confirm").json()
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertTrue(all(a["locked"] and a["verification"] == "confirmed" for a in confirmed["axes"]))
        blocked = self.client.post(f"/api/grid-systems/{system['id']}/reject")
        self.assertEqual(blocked.status_code, 409)
        self.client.post(f"/api/sheets/{self.sheet_id}/grids/undo")
        rejected = self.client.post(f"/api/grid-systems/{system['id']}/reject").json()
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["counts"]["axes"], 0)
        self.assertEqual(rejected["counts"]["intersections"], 0)

    def test_redetect_preserves_work_and_suppresses_rejections(self):
        self.detect()
        keep = self.axis("A")
        self.json_patch(f"/api/grid-axes/{keep['id']}", {"verification": "confirmed"})
        drop = self.axis("2")
        self.json_patch(f"/api/grid-axes/{drop['id']}", {"verification": "rejected"})
        moved = self.axis("C")
        self.json_patch(f"/api/grid-axes/{moved['id']}", {"translate": [0.003, 0]})
        untouched = self.axis("F")

        data = self.detect()
        summary = data["run"]["summary"]
        self.assertEqual(summary["preserved"], 2)  # confirmed A and moved C
        self.assertEqual(summary["suppressed"], 1)  # rejected 2 is not re-proposed
        self.assertEqual(summary["created"], 8)
        self.assertEqual(self.axis("A")["id"], keep["id"])
        self.assertEqual(self.axis("C")["id"], moved["id"])
        self.assertNotEqual(self.axis("F")["id"], untouched["id"])
        self.assertEqual(GridAxis.objects.filter(sheet_id=self.sheet_id, normalised_label="2").count(), 1)
        self.assertEqual(self.axis("2")["verification"], "rejected")
        self.assertEqual(len(self.grids()["systems"]), 1, "new detections join the preserved grid")

    def test_scanned_drawing_persists_through_the_api(self):
        """Raster detection produces numpy values; they must be stored as JSON."""
        data, _ = synthetic.build("scanned")
        upload = SimpleUploadedFile("scan.pdf", data, content_type="application/pdf")
        drawing = self.client.post(f"/api/projects/{self.project['id']}/drawings", {"file": upload}).json()
        sheet_id = drawing["sheets"][0]["id"]
        with mock.patch("grids.detection.ocr.available", return_value=False):
            response = self.json_post(f"/api/sheets/{sheet_id}/grids/detect", {})
        self.assertEqual(response.status_code, 200, response.content[:500])
        body = response.json()
        self.assertEqual(body["run"]["mode"], "raster")
        axes = [a for s in body["systems"] for a in s["axes"]]
        self.assertGreaterEqual(len(axes), 10)
        self.assertTrue(all(a["detection_status"] == "uncertain" for a in axes), "no OCR: nothing auto-accepted")
        self.assertTrue(all(a["detection_method"] == "raster" for a in axes))
        diagnostics = self.client.get(f"/api/grid-runs/{body['run']['id']}/diagnostics").json()["diagnostics"]
        self.assertFalse(diagnostics["ocr"]["available"])

    # -- failure paths -----------------------------------------------------
    def test_bad_config_is_rejected_before_running(self):
        response = self.json_post(f"/api/sheets/{self.sheet_id}/grids/detect", {"config": {"nonsense": 1}})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(GridDetectionRun.objects.count(), 0)

    def test_detector_failure_records_run_and_keeps_existing_grid(self):
        self.detect()
        before = {a["id"] for a in self.system()["axes"]}
        with mock.patch("grids.services.detect_grids", side_effect=RuntimeError("synthetic failure")):
            response = self.json_post(f"/api/sheets/{self.sheet_id}/grids/detect", {})
        self.assertEqual(response.status_code, 400)
        self.assertIn("failed", response.json()["detail"])
        failed = GridDetectionRun.objects.get(status="failed")
        self.assertIn("synthetic failure", failed.error)
        self.assertEqual({a["id"] for a in self.system()["axes"]}, before, "a failed run changes nothing")

    def test_missing_file_is_reported(self):
        from core.models import Sheet

        sheet = Sheet.objects.get(id=self.sheet_id)
        sheet.drawing.file.storage.delete(sheet.drawing.file.name)
        response = self.json_post(f"/api/sheets/{self.sheet_id}/grids/detect", {})
        self.assertEqual(response.status_code, 400)
        self.assertIn("could not be read", response.json()["detail"])

    def test_unknown_ids(self):
        missing = "00000000-0000-0000-0000-000000000000"
        self.assertEqual(self.client.get(f"/api/sheets/{missing}/grids").status_code, 404)
        self.assertEqual(self.json_patch(f"/api/grid-axes/{missing}", {"label": "A"}).status_code, 404)
        self.assertEqual(self.client.post(f"/api/sheets/{self.sheet_id}/grids/undo").status_code, 409)

    def test_axis_cannot_join_system_of_another_sheet(self):
        self.detect()
        other = self.create_project("Other")
        drawing = self.upload_blank(other["id"])
        response = self.json_post(
            f"/api/sheets/{drawing['sheets'][0]['id']}/grid-axes",
            {"start": [0.1, 0.1], "end": [0.5, 0.1], "system_id": self.system()["id"]},
        )
        self.assertEqual(response.status_code, 400)

    # -- review aids and integration ------------------------------------
    def test_label_crop_and_assist_hook(self):
        self.detect()
        label = GridLabel.objects.filter(sheet_id=self.sheet_id).first()
        response = self.client.get(f"/api/grid-labels/{label.id}/crop.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertTrue(response.content.startswith(b"\x89PNG"))
        assist = self.client.post(f"/api/grid-labels/{label.id}/assist")
        self.assertEqual(assist.status_code, 403)

    def test_label_crops_render_safely_from_many_threads(self):
        """pdfium is not thread-safe; concurrent crops once crashed the server."""
        from concurrent.futures import ThreadPoolExecutor

        from grids import services

        self.detect()
        labels = list(GridLabel.objects.filter(sheet_id=self.sheet_id).select_related("sheet__drawing")[:8])
        with ThreadPoolExecutor(max_workers=8) as pool:
            images = list(pool.map(services.label_crop_png, labels * 4))
        self.assertEqual(len(images), len(labels) * 4)
        self.assertTrue(all(image.startswith(b"\x89PNG") for image in images))

    def test_grid_config_endpoint(self):
        body = self.client.get("/api/grid-config").json()
        self.assertIn("accept_score", body["defaults"])
        self.assertIn("ocr_available", body)
        self.assertFalse(body["claude_label_review_authorised"])

    def test_bill_and_markers_are_unaffected(self):
        types = self.entity_types()
        door = self.json_post(f"/api/sheets/{self.sheet_id}/entities", {"entity_type_id": types["D01"]["id"], "x": 0.3, "y": 0.3})
        self.assertEqual(door.status_code, 200)
        before = self.boq(self.project["id"])
        self.detect()
        axis = self.axis("B")
        self.client.delete(f"/api/grid-axes/{axis['id']}")
        self.assertEqual(self.boq(self.project["id"]), before)
        self.assertEqual(len(self.client.get(f"/api/sheets/{self.sheet_id}/entities").json()), 1)
        # Project undo still acts on the marker, not on grid edits.
        status = self.client.get(f"/api/projects/{self.project['id']}/history/status").json()
        self.assertEqual(status["last_action"], "entity.create")

    def test_deleting_drawing_removes_grids(self):
        data = self.detect()
        drawing_id = self.client.get(f"/api/projects/{self.project['id']}").json()["drawings"][0]["id"]
        self.assertTrue(data["systems"])
        self.assertEqual(self.client.delete(f"/api/drawings/{drawing_id}").status_code, 200)
        self.assertEqual(GridSystem.objects.count(), 0)
        self.assertEqual(GridAxis.objects.count(), 0)
        self.assertEqual(GridDetectionRun.objects.count(), 0)
