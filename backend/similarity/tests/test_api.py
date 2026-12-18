"""Find Similar API and service tests: selection, search, review, refinement,
duplicate protection, history, permission and failure paths."""
from __future__ import annotations

import atexit
import json
import shutil
import tempfile
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from core.models import Entity, EntityType, HistoryEntry, Sheet
from similarity import runtime
from similarity.engine.search import same_symbol
from similarity.models import MatchDecision, ProposalCache, SimilarityMatch, SymbolExample

from .synthetic import build_symbol_set, doors

TEST_MEDIA = tempfile.mkdtemp(prefix="grandee-similarity-media-")
PDF, TRUTH = build_symbol_set()
THRESHOLD = 0.6


# Removed when the test process exits, not in tearDownModule: parallel test
# workers are forked from one process and share this directory, so a worker that
# finishes first must not delete it under the others.
atexit.register(shutil.rmtree, TEST_MEDIA, ignore_errors=True)


@override_settings(MEDIA_ROOT=TEST_MEDIA, GRANDEE_SIMILARITY_CACHE_DIR=TEST_MEDIA + "/cache")
class FindSimilarBase(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        runtime.reset_caches()

    # -- helpers ---------------------------------------------------------------
    def post(self, path, payload):
        return self.client.post(path, data=json.dumps(payload), content_type="application/json")

    def patch(self, path, payload):
        return self.client.patch(path, data=json.dumps(payload), content_type="application/json")

    def ok(self, response, status=200):
        self.assertEqual(response.status_code, status, response.content[:500])
        return response.json() if response.content and response["Content-Type"].startswith("application/json") else None

    def make_project(self, name="Find similar test"):
        project = self.ok(self.post("/api/projects", {"name": name}))
        upload = SimpleUploadedFile("symbols.pdf", PDF, content_type="application/pdf")
        drawing = self.ok(self.client.post(f"/api/projects/{project['id']}/drawings", {"file": upload, "title": "Plans"}))
        sheets = drawing["sheets"]
        self.ok(self.patch(f"/api/sheets/{sheets[0]['id']}", {"floor": "Ground", "sheet_number": "A-101"}))
        self.ok(self.patch(f"/api/sheets/{sheets[1]['id']}", {"floor": "First", "sheet_number": "A-102"}))
        section = self.ok(self.post(f"/api/projects/{project['id']}/sections", {"title": "Doors"}))
        item = self.ok(self.post(f"/api/sections/{section['id']}/items", {"code": "D.1", "description": "Door D01", "unit": "No.", "rate": "250.00"}))
        other = self.ok(self.post(f"/api/sections/{section['id']}/items", {"code": "D.2", "description": "Door D02", "unit": "No.", "rate": "300.00"}))
        return project, drawing, sheets, item, other

    def types(self):
        return {row.code: row for row in EntityType.objects.all()}

    def template(self, project, sheet, truth=None, **extra):
        truth = truth or TRUTH[1][0]
        payload = {"source_kind": "rectangle", "sheet_id": sheet["id"], "bbox": truth["bbox"], "category": "door", **extra}
        return self.ok(self.post(f"/api/projects/{project['id']}/symbol-templates", payload))

    def run_search(self, template, scope="project", sheet=None, options=None, **params):
        body = {"scope": scope, "sheet_id": sheet["id"] if sheet else None, "options": options or {}, **params}
        search = self.ok(self.post(f"/api/symbol-templates/{template['id']}/searches", body))
        steps = 0
        while search["status"] == "running":
            search = self.ok(self.post(f"/api/similarity-searches/{search['id']}/advance", {"budget_s": 0.5}))
            steps += 1
            self.assertLess(steps, 20)
        return search

    def visible(self, search, threshold=THRESHOLD):
        return [m for m in search["matches"] if m["score"] >= threshold and m["status"] == "proposed" and m["kind"] in ("new", "example", "existing")]

    def decide(self, search, ids, action, preview=False, **extra):
        return self.ok(self.post(f"/api/similarity-searches/{search['id']}/decisions", {"match_ids": ids, "action": action, "preview": preview, **extra}))


class SearchWorkflowTests(FindSimilarBase):
    @classmethod
    def setUpTestData(cls):
        pass

    def setUp(self):
        self.project, self.drawing, self.sheets, self.item, self.other_item = self.make_project()
        types = self.types()
        self.tpl = self.template(self.project, self.sheets[0], entity_type_id=str(types["D01"].id), boq_item_id=self.item["id"])

    def test_template_stores_example_descriptors_and_source(self):
        self.assertEqual(self.tpl["positive_count"], 1)
        example = self.tpl["examples"][0]
        self.assertEqual(example["source_kind"], "rectangle")
        self.assertEqual(example["tags"], ["D01"])
        self.assertTrue(example["has_vector"])
        row = SymbolExample.objects.get(id=example["id"])
        for key in ("stroke_png", "geometry", "arrangement", "orb", "tags"):
            self.assertIn(key, row.descriptor)
        crop = self.client.get(f"/api/symbol-examples/{example['id']}/crop.png")
        self.assertEqual(crop.status_code, 200)
        self.assertEqual(crop["Content-Type"], "image/png")
        self.assertEqual(self.tpl["entity_type_code"], "D01")
        self.assertEqual(self.tpl["boq_item_code"], "D.1")

    def test_seed_is_excluded_from_results_and_quantity_preview(self):
        search = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        seed_box = self.tpl["examples"][0]["bbox"]
        self.assertFalse(any(same_symbol(row["bbox"], seed_box, 0.5) for row in search["matches"]))
        selection = [row["id"] for row in self.visible(search)]
        preview = self.decide(search, selection, "accept", preview=True)
        result = self.decide(search, selection, "accept")
        self.assertEqual(preview["items"][0]["count_delta"], len(result["created_entity_ids"]))
        repeat = self.decide(search, selection, "accept")
        self.assertEqual(repeat["created_entity_ids"], [])

    def test_project_search_progress_matches_floors_and_cache(self):
        search = self.ok(self.post(f"/api/symbol-templates/{self.tpl['id']}/searches", {"scope": "project", "sheet_id": self.sheets[0]["id"]}))
        self.assertEqual(search["status"], "running")
        self.assertEqual(search["progress"], {"sheets_total": 2, "sheets_done": 0, "fraction": 0.0, "current_sheet_id": self.sheets[0]["id"]})
        first = self.ok(self.post(f"/api/similarity-searches/{search['id']}/advance", {"budget_s": 0.5}))
        self.assertEqual(first["progress"]["sheets_done"], 1)
        self.assertEqual(first["status"], "running")
        done = self.ok(self.post(f"/api/similarity-searches/{search['id']}/advance", {"budget_s": 0.5}))
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["stats"]["proposals_computed"], 2)
        floors = {m["floor"] for m in self.visible(done)}
        self.assertEqual(floors, {"Ground", "First"})
        labels = {m["sheet_label"] for m in self.visible(done)}
        self.assertEqual(labels, {"A-101", "A-102"})
        for match in done["matches"]:
            for key in ("grid_reference", "existing", "score", "drawing_title", "components"):
                self.assertIn(key, match)
        # Every expected D01 door except the selected seed is visible.
        seed_box = self.tpl["examples"][0]["bbox"]
        for page, sheet in ((1, self.sheets[0]), (2, self.sheets[1])):
            for truth in doors(TRUTH[page], "D01"):
                if page == 1 and same_symbol(truth["bbox"], seed_box, 0.5):
                    continue
                self.assertTrue(
                    any(m["sheet_id"] == sheet["id"] and same_symbol(m["bbox"], truth["bbox"], 0.3) for m in self.visible(done)),
                    (page, truth),
                )
        # Repeating the search reuses stage-1 proposals (no recomputation).
        cache_rows = ProposalCache.objects.count()
        again = self.run_search(self.tpl, sheet=self.sheets[0], options={"floor": 0.5})
        self.assertEqual(again["stats"]["proposals_cached"], 2)
        self.assertEqual(again["stats"]["proposals_computed"], 0)
        self.assertEqual(ProposalCache.objects.count(), cache_rows)
        # Changing a proposal-affecting option recomputes.
        mirrored_off = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0], options={"mirror": False})
        self.assertEqual(mirrored_off["stats"]["proposals_computed"], 1)
        # A display threshold change is a read filter: no new work.
        filtered = self.ok(self.client.get(f"/api/similarity-searches/{done['id']}?min_score=0.8"))
        self.assertTrue(all(m["score"] >= 0.8 for m in filtered["matches"]))
        self.assertLess(len(filtered["matches"]), len(done["matches"]))
        self.assertEqual(ProposalCache.objects.count(), cache_rows + 1)

    def test_accept_visible_previews_quantity_then_creates_linked_occurrences(self):
        search = self.run_search(self.tpl, sheet=self.sheets[0])
        visible = [m for m in self.visible(search) if "different_tag" not in m["flags"]]
        ids = [m["id"] for m in visible]
        before_entities = Entity.objects.count()
        preview = self.decide(search, ids, "accept", preview=True)
        self.assertEqual(Entity.objects.count(), before_entities)  # preview changes nothing
        self.assertEqual(preview["summary"]["new_occurrences"], len(ids))
        impact = next(row for row in preview["items"] if row["item_id"] == self.item["id"])
        self.assertEqual(impact["count_delta"], len(ids))
        self.assertEqual(impact["effective_after"], str(Decimal(len(ids)).quantize(Decimal("0.001"))))
        self.assertEqual(Decimal(impact["amount_delta"]), Decimal("250.00") * len(ids))
        applied = self.decide(search, ids, "accept")
        self.assertEqual(applied["summary"], preview["summary"])
        self.assertEqual(Entity.objects.count(), before_entities + len(ids))
        created = Entity.objects.filter(id__in=applied["created_entity_ids"])
        for entity in created:
            self.assertEqual(entity.source, Entity.Source.DETECTED)
            self.assertEqual(entity.verification, Entity.Verification.VERIFIED)
            self.assertEqual(str(entity.boq_item_id), self.item["id"])
            self.assertEqual(entity.entity_type.code, "D01")
            self.assertEqual(len(entity.bbox), 4)
            self.assertAlmostEqual(entity.x, (entity.bbox[0] + entity.bbox[2]) / 2, places=5)
        boq = self.ok(self.client.get(f"/api/projects/{self.project['id']}/boq"))
        row = next(i for s in boq["sections"] for i in s["items"] if i["id"] == self.item["id"])
        self.assertEqual(row["linked_count"], len(ids))
        self.assertEqual(MatchDecision.objects.filter(action="accepted").count(), len(ids))
        self.assertTrue(all(m["status"] == "accepted" for m in applied["matches"]))

    def test_repeated_searches_and_overlapping_templates_create_no_duplicates(self):
        # The original seed is a physical opening the reviewer marked separately.
        # It is excluded from its own search but can be found by another seed.
        seed = self.tpl["examples"][0]["bbox"]
        self.ok(self.post(f"/api/sheets/{self.sheets[0]['id']}/entities", {
            "entity_type_id": str(self.types()["D01"].id),
            "x": (seed[0] + seed[2]) / 2, "y": (seed[1] + seed[3]) / 2,
        }))
        search = self.run_search(self.tpl, sheet=self.sheets[0])
        ids = [m["id"] for m in self.visible(search)]
        self.decide(search, ids, "accept")
        count = Entity.objects.count()
        # Same template again: every previously accepted door is "confirmed".
        again = self.run_search(self.tpl, sheet=self.sheets[0])
        confirmed = [m for m in again["matches"] if m["kind"] == "confirmed"]
        self.assertGreaterEqual(len(confirmed), len(ids))
        result = self.decide(again, [m["id"] for m in confirmed], "accept")
        self.assertEqual(result["summary"]["new_occurrences"], 0)
        self.assertEqual(Entity.objects.count(), count)
        # A second, overlapping template seeded from a mirrored door.
        mirrored = [t for t in doors(TRUTH[1], "D01") if t["mirrored"]][0]
        second = self.template(self.project, self.sheets[0], mirrored, name="Mirrored D01")
        third = self.run_search(second, sheet=self.sheets[0])
        result = self.decide(third, [m["id"] for m in third["matches"] if m["score"] >= THRESHOLD], "accept")
        self.assertEqual(result["summary"]["new_occurrences"], 0)
        self.assertEqual(Entity.objects.count(), count)
        # Each physical door is one occurrence with one stable id.
        sheet_entities = list(Entity.objects.filter(sheet_id=self.sheets[0]["id"]))
        for truth in doors(TRUTH[1]):
            covering = [e for e in sheet_entities if e.bbox and same_symbol(e.bbox, truth["bbox"], 0.3)]
            self.assertLessEqual(len(covering), 1, truth)

    def test_batch_duplicates_collapse_to_one_occurrence(self):
        search = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        match = SimilarityMatch.objects.get(id=self.visible(search)[0]["id"])
        shifted = [match.bbox[0] + 0.001, match.bbox[1], match.bbox[2] + 0.001, match.bbox[3]]
        twin = SimilarityMatch.objects.create(search=match.search, sheet=match.sheet, bbox=shifted, score=match.score - 0.01)
        before = Entity.objects.count()
        result = self.decide(search, [str(match.id), str(twin.id)], "accept")
        self.assertEqual(result["summary"]["new_occurrences"], 1)
        self.assertEqual(result["summary"]["duplicates_collapsed"], 1)
        self.assertEqual(Entity.objects.count(), before + 1)
        twin.refresh_from_db()
        self.assertEqual(twin.entity_id, Entity.objects.latest("created_at").id)

    def test_existing_manual_marker_is_confirmed_not_duplicated(self):
        truth = doors(TRUTH[1], "D01")[2]
        cx, cy = (truth["bbox"][0] + truth["bbox"][2]) / 2, (truth["bbox"][1] + truth["bbox"][3]) / 2
        marker = self.ok(self.post(f"/api/sheets/{self.sheets[0]['id']}/entities", {"entity_type_id": str(self.types()["D01"].id), "x": cx, "y": cy}))
        search = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        match = next(m for m in search["matches"] if m["existing"] and m["existing"]["id"] == marker["id"])
        self.assertEqual(match["kind"], "existing")
        self.assertIsNone(match["existing"]["boq_item_id"])
        preview = self.decide(search, [match["id"]], "accept", preview=True)
        self.assertEqual(preview["summary"]["existing_confirmed"], 1)
        self.assertEqual(preview["items"][0]["count_delta"], 1)  # fills the empty bill link
        before = Entity.objects.count()
        self.decide(search, [match["id"]], "accept")
        self.assertEqual(Entity.objects.count(), before)
        entity = Entity.objects.get(id=marker["id"])
        self.assertEqual(entity.verification, "verified")
        self.assertEqual(str(entity.boq_item_id), self.item["id"])
        self.assertEqual(len(entity.bbox), 4)
        self.assertEqual(MatchDecision.objects.get(match_id=match["id"]).action, "merged")

    def test_exclude_confirmed_flags_verified_occurrences(self):
        search = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        self.decide(search, [self.visible(search)[0]["id"]], "accept")
        again = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0], options={"exclude_confirmed": True})
        self.assertTrue(again["options"]["exclude_confirmed"])
        self.assertEqual(sum(1 for m in again["matches"] if m["kind"] == "confirmed"), 1)

    def test_reject_learns_negative_and_history_hides_repeat(self):
        search = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        target = next(m for m in search["matches"] if "different_tag" in m["flags"])  # the D02 door
        version = self.tpl["version"]
        result = self.decide(search, [target["id"]], "reject", learn=True)
        self.assertEqual(result["negatives_added"], 1)
        template = self.ok(self.client.get(f"/api/symbol-templates/{self.tpl['id']}"))
        self.assertEqual(template["negative_count"], 1)
        self.assertGreater(template["version"], version)
        decision = MatchDecision.objects.get(match_id=target["id"])
        self.assertEqual(decision.action, "rejected")
        again = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        repeat = [m for m in again["matches"] if same_symbol(m["bbox"], target["bbox"], 0.5)]
        self.assertTrue(all(m["status"] == "rejected" and m["kind"] == "previously_rejected" for m in repeat))
        # The negative example only re-runs verification: proposals are cached.
        self.assertEqual(again["stats"]["proposals_computed"], 0)
        history = self.ok(self.client.get(f"/api/projects/{self.project['id']}/match-decisions"))
        self.assertEqual(history["decisions"][0]["action"], "rejected")

    def test_reset_removes_created_occurrence_with_undo_history(self):
        search = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        match = self.visible(search)[0]
        applied = self.decide(search, [match["id"]], "accept")
        entity_id = applied["created_entity_ids"][0]
        preview = self.decide(search, [match["id"]], "reset", preview=True)
        self.assertEqual(preview["summary"]["occurrences_removed"], 1)
        self.assertEqual(preview["items"][0]["count_delta"], -1)
        self.decide(search, [match["id"]], "reset")
        self.assertFalse(Entity.objects.filter(id=entity_id).exists())
        self.assertTrue(HistoryEntry.objects.filter(action="entity.delete", entity_id=entity_id).exists())
        self.ok(self.post(f"/api/projects/{self.project['id']}/history/undo", {}))
        restored = Entity.objects.get(id=entity_id)
        self.assertEqual(len(restored.bbox), 4)  # the boundary survives undo
        self.assertEqual(SimilarityMatch.objects.get(id=match["id"]).status, "proposed")

    def test_change_classification_and_bill_row(self):
        types = self.types()
        search = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        d02 = next(m for m in search["matches"] if "different_tag" in m["flags"])
        updated = self.ok(self.patch(f"/api/similarity-matches/{d02['id']}", {"boq_item_id": self.other_item["id"]}))
        self.assertTrue(updated["proposed_boq_set"])
        result = self.decide(search, [d02["id"]], "accept")
        entity = Entity.objects.get(id=result["created_entity_ids"][0])
        self.assertEqual(str(entity.boq_item_id), self.other_item["id"])
        # Reclassify after acceptance updates the occurrence.
        window_type = EntityType.objects.create(code="D99", name="Door D99", category="door")
        self.ok(self.patch(f"/api/similarity-matches/{d02['id']}", {"entity_type_id": str(window_type.id)}))
        entity.refresh_from_db()
        self.assertEqual(entity.entity_type.code, "D99")
        # Bulk assignment of a bill row at decision time.
        others = [m["id"] for m in self.visible(search)[:2]]
        result = self.decide(search, others, "accept", boq_item_id=self.other_item["id"], entity_type_id=str(types["D01"].id))
        self.assertTrue(all(op.get("boq_item_id") == self.other_item["id"] for op in result["operations"] if op["op"] == "create"))
        # A window classification is refused for a door template.
        response = self.patch(f"/api/similarity-matches/{d02['id']}", {"entity_type_id": str(types["W01"].id)})
        self.assertEqual(response.status_code, 400)

    def test_scopes_region_floor_and_drawings(self):
        region = [0.05, 0.6, 0.3, 0.8]
        search = self.run_search(self.tpl, scope="region", sheet=self.sheets[0], region=region)
        self.assertTrue(search["matches"])
        for match in search["matches"]:
            cx = (match["bbox"][0] + match["bbox"][2]) / 2
            cy = (match["bbox"][1] + match["bbox"][3]) / 2
            self.assertTrue(region[0] <= cx <= region[2] and region[1] <= cy <= region[3])
        floor = self.run_search(self.tpl, scope="floor", sheet=self.sheets[0], floor="First")
        self.assertEqual({m["sheet_id"] for m in floor["matches"]}, {self.sheets[1]["id"]})
        drawings = self.run_search(self.tpl, scope="drawings", sheet=self.sheets[0], drawing_ids=[self.drawing["id"]])
        self.assertEqual(drawings["progress"]["sheets_total"], 2)

    def test_cancel_and_failure_paths(self):
        search = self.ok(self.post(f"/api/symbol-templates/{self.tpl['id']}/searches", {"scope": "project", "sheet_id": self.sheets[0]["id"]}))
        cancelled = self.ok(self.post(f"/api/similarity-searches/{search['id']}/cancel", {}))
        self.assertEqual(cancelled["status"], "cancelled")
        after = self.ok(self.post(f"/api/similarity-searches/{search['id']}/advance", {}))
        self.assertEqual(after["progress"]["sheets_done"], 0)
        bad = [
            ({"scope": "galaxy", "sheet_id": self.sheets[0]["id"]}, 400),
            ({"scope": "floor", "floor": "Roof"}, 400),
            ({"scope": "region", "sheet_id": self.sheets[0]["id"]}, 400),
            ({"scope": "drawings", "drawing_ids": ["00000000-0000-0000-0000-000000000000"]}, 400),
            ({"scope": "sheet", "sheet_id": self.sheets[0]["id"], "options": {"rotation": "sideways"}}, 400),
        ]
        for body, status in bad:
            response = self.post(f"/api/symbol-templates/{self.tpl['id']}/searches", body)
            self.assertEqual(response.status_code, status, (body, response.content))
        for body in (
            {"sheet_id": self.sheets[0]["id"], "bbox": [0.5, 0.5, 0.5005, 0.5005]},
            {"sheet_id": self.sheets[0]["id"], "bbox": [0.75, 0.15, 0.8, 0.2]},
            {"sheet_id": self.sheets[0]["id"], "bbox": [0.3, 0.2]},
            {"sheet_id": self.sheets[0]["id"], "bbox": TRUTH[1][0]["bbox"], "boq_item_id": "00000000-0000-0000-0000-000000000000"},
            {"sheet_id": self.sheets[0]["id"], "bbox": TRUTH[1][0]["bbox"], "entity_type_id": str(self.types()["W01"].id), "category": "door"},
        ):
            response = self.post(f"/api/projects/{self.project['id']}/symbol-templates", body)
            self.assertEqual(response.status_code, 400, (body, response.content))
        response = self.post(f"/api/similarity-searches/{search['id']}/decisions", {"match_ids": [], "action": "accept"})
        self.assertEqual(response.status_code, 400)
        response = self.post(f"/api/similarity-searches/{search['id']}/decisions", {"match_ids": ["x"], "action": "explode"})
        self.assertEqual(response.status_code, 400)
        # Removing the only positive example is refused.
        response = self.client.delete(f"/api/symbol-examples/{self.tpl['examples'][0]['id']}")
        self.assertEqual(response.status_code, 409)

    def test_rejecting_an_already_rejected_match_is_skipped(self):
        search = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        target = next(m for m in search["matches"] if "different_tag" in m["flags"])
        first = self.decide(search, [target["id"]], "reject", learn=False)
        self.assertEqual(first["summary"]["rejected"], 1)
        second = self.decide(search, [target["id"]], "reject", learn=False)
        self.assertEqual(second["summary"]["rejected"], 0)
        self.assertEqual(second["summary"]["skipped"], 1)
        self.assertEqual(second["summary"]["new_occurrences"], 0)

    def test_accepting_an_already_linked_verified_match_changes_no_count(self):
        search = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        first = self.decide(search, [self.visible(search)[0]["id"]], "accept")
        entity_id = first["created_entity_ids"][0]
        entity = Entity.objects.get(id=entity_id)
        self.assertEqual(entity.verification, "verified")
        self.assertEqual(str(entity.boq_item_id), self.item["id"])
        before_count = Entity.objects.count()
        before_linked = self.ok(self.client.get(f"/api/projects/{self.project['id']}/boq"))
        row_before = next(i for s in before_linked["sections"] for i in s["items"] if i["id"] == self.item["id"])
        again = self.run_search(self.tpl, scope="sheet", sheet=self.sheets[0])
        linked = next(
            m for m in again["matches"]
            if m["existing"] and m["existing"]["id"] == entity_id
        )
        preview = self.decide(again, [linked["id"]], "accept", preview=True)
        self.assertEqual(preview["summary"]["new_occurrences"], 0)
        self.assertEqual(preview["items"], [])
        result = self.decide(again, [linked["id"]], "accept")
        self.assertEqual(result["summary"]["new_occurrences"], 0)
        self.assertEqual(Entity.objects.count(), before_count)
        after = self.ok(self.client.get(f"/api/projects/{self.project['id']}/boq"))
        row_after = next(i for s in after["sections"] for i in s["items"] if i["id"] == self.item["id"])
        self.assertEqual(row_after["linked_count"], row_before["linked_count"])
        self.assertEqual(row_after["effective_quantity"], row_before["effective_quantity"])

    def test_missing_pdf_is_reported_per_sheet(self):
        search = self.ok(self.post(f"/api/symbol-templates/{self.tpl['id']}/searches", {"scope": "project", "sheet_id": self.sheets[0]["id"]}))
        drawing = Sheet.objects.get(id=self.sheets[0]["id"]).drawing
        stored = drawing.file.path
        shutil.move(stored, stored + ".bak")
        runtime.reset_caches()
        try:
            result = self.run_search(self.tpl, sheet=self.sheets[0], options={"mirror": False, "scale_max": 1.05})
        finally:
            shutil.move(stored + ".bak", stored)
            runtime.reset_caches()
        self.assertEqual(result["status"], "failed")
        self.assertIn("missing", result["error"])
        self.assertEqual(len(result["sheet_errors"]), 2)
        self.assertEqual(search["status"], "running")


class SelectionSourceTests(FindSimilarBase):
    def setUp(self):
        self.project, self.drawing, self.sheets, self.item, _other = self.make_project()

    def test_template_from_existing_marker_suggests_boundary(self):
        truth = TRUTH[1][0]
        cx, cy = (truth["bbox"][0] + truth["bbox"][2]) / 2, (truth["bbox"][1] + truth["bbox"][3]) / 2
        types = {t.code: t for t in EntityType.objects.all()}
        marker = self.ok(self.post(f"/api/sheets/{self.sheets[0]['id']}/entities", {"entity_type_id": str(types["D01"].id), "x": cx, "y": cy, "boq_item_id": self.item["id"]}))
        suggestion = self.ok(self.post(f"/api/sheets/{self.sheets[0]['id']}/symbol-boundary", {"x": cx, "y": cy, "category": "door"}))
        box = suggestion["bbox"]
        self.assertIn(suggestion["method"], ("strokes", "detector", "default"))
        self.assertTrue(box[0] <= cx <= box[2] and box[1] <= cy <= box[3])
        template = self.ok(self.post(f"/api/projects/{self.project['id']}/symbol-templates", {"source_kind": "entity", "entity_id": marker["id"], "bbox": truth["bbox"]}))
        self.assertEqual(template["category"], "door")
        self.assertEqual(template["entity_type_code"], "D01")
        self.assertEqual(template["boq_item_id"], self.item["id"])  # inherits the marker's bill row
        self.assertEqual(template["examples"][0]["entity_id"], marker["id"])

    def test_template_from_detected_candidate(self):
        from benchmarks.models import DetectionRun

        run = DetectionRun.objects.create(
            sheet_id=self.sheets[0]["id"], detector_key="A",
            candidates=[{"candidate_id": "c1", "entity_category": "door", "bbox": TRUTH[1][0]["bbox"]}],
        )
        template = self.ok(self.post(f"/api/projects/{self.project['id']}/symbol-templates", {"source_kind": "candidate", "run_id": str(run.id), "candidate_id": "c1", "category": "door"}))
        self.assertEqual(template["examples"][0]["source_ref"], f"{run.id}:c1")
        response = self.post(f"/api/projects/{self.project['id']}/symbol-templates", {"source_kind": "candidate", "run_id": str(run.id), "candidate_id": "missing"})
        self.assertEqual(response.status_code, 404)
        # The boundary suggestion prefers a detector candidate under the point.
        cx = (TRUTH[1][0]["bbox"][0] + TRUTH[1][0]["bbox"][2]) / 2
        cy = (TRUTH[1][0]["bbox"][1] + TRUTH[1][0]["bbox"][3]) / 2
        suggestion = self.ok(self.post(f"/api/sheets/{self.sheets[0]['id']}/symbol-boundary", {"x": cx, "y": cy}))
        self.assertEqual(suggestion["method"], "detector")

    def test_positive_examples_from_matches_and_rectangles(self):
        template = self.template(self.project, self.sheets[0])
        rotated = [t for t in doors(TRUTH[1]) if t["rotation"] == 270][0]
        added = self.ok(self.post(f"/api/symbol-templates/{template['id']}/examples", {"sheet_id": self.sheets[0]["id"], "bbox": rotated["bbox"]}))
        self.assertTrue(added["created"])
        self.assertEqual(added["template"]["positive_count"], 2)
        again = self.ok(self.post(f"/api/symbol-templates/{template['id']}/examples", {"sheet_id": self.sheets[0]["id"], "bbox": rotated["bbox"]}))
        self.assertFalse(again["created"])  # same box twice is one example
        removed = self.ok(self.client.delete(f"/api/symbol-examples/{added['example']['id']}"))
        self.assertEqual(removed["positive_count"], 1)

    def test_entity_bbox_round_trips_through_undo(self):
        types = {t.code: t for t in EntityType.objects.all()}
        from core.services import entities as entity_service

        sheet = Sheet.objects.get(id=self.sheets[0]["id"])
        entity = entity_service.create_entity(sheet, types["D01"], x=0.2, y=0.2, bbox=[0.19, 0.19, 0.21, 0.21])
        payload = self.ok(self.client.get(f"/api/sheets/{sheet.id}/entities"))
        self.assertEqual(payload[0]["bbox"], [0.19, 0.19, 0.21, 0.21])
        self.ok(self.client.delete(f"/api/entities/{entity.id}"))
        self.ok(self.post(f"/api/projects/{self.project['id']}/history/undo", {}))
        self.assertEqual(Entity.objects.get(id=entity.id).bbox, [0.19, 0.19, 0.21, 0.21])
        with self.assertRaises(entity_service.InvalidEntity):
            entity_service.create_entity(sheet, types["D01"], x=0.2, y=0.2, bbox=[0.3, 0.3, 0.2, 0.2])


class ProjectFeedbackTests(FindSimilarBase):
    def test_feedback_is_per_project_and_training_needs_consent(self):
        project, _drawing, sheets, _item, _other = self.make_project("Project A")
        other, _d2, other_sheets, _i2, _o2 = self.make_project("Project B")
        template = self.template(project, sheets[0])
        settings = self.ok(self.client.get(f"/api/projects/{project['id']}/similarity-settings"))
        self.assertFalse(settings["training_consent"])
        self.assertEqual(settings["feedback"]["positive_examples"], 1)
        other_settings = self.ok(self.client.get(f"/api/projects/{other['id']}/similarity-settings"))
        self.assertEqual(other_settings["feedback"]["positive_examples"], 0)
        # Training export is refused until permission is given explicitly.
        response = self.client.get(f"/api/projects/{project['id']}/similarity-feedback/export")
        self.assertEqual(response.status_code, 403)
        self.ok(self.patch(f"/api/projects/{project['id']}/similarity-settings", {"training_consent": True, "note": "Client approved"}))
        exported = self.ok(self.client.get(f"/api/projects/{project['id']}/similarity-feedback/export"))
        self.assertEqual(len(exported["examples"]), 1)
        self.assertEqual(self.client.get(f"/api/projects/{other['id']}/similarity-feedback/export").status_code, 403)
        # A template cannot search, or take examples from, another project's sheets.
        response = self.post(f"/api/symbol-templates/{template['id']}/searches", {"scope": "sheet", "sheet_id": other_sheets[0]["id"]})
        self.assertEqual(response.status_code, 404)
        response = self.post(f"/api/symbol-templates/{template['id']}/examples", {"sheet_id": other_sheets[0]["id"], "bbox": TRUTH[1][0]["bbox"]})
        self.assertEqual(response.status_code, 404)


class DecisionNetDeltaTests(FindSimilarBase):
    """F-16: the preview net change is a server-computed Decimal total."""

    def test_preview_net_delta_is_server_decimal_and_null_when_unpriced(self):
        project, _drawing, sheets, item, _other = self.make_project("Decimal preview")
        types = self.types()
        template = self.template(
            project,
            sheets[0],
            entity_type_id=str(types["D01"].id),
            boq_item_id=item["id"],
        )
        search = self.run_search(template, sheet=sheets[0])
        ids = [m["id"] for m in self.visible(search) if "different_tag" not in m["flags"]]
        preview = self.decide(search, ids, "accept", preview=True)
        self.assertEqual(
            Decimal(preview["net_amount_delta"]), Decimal("250.00") * len(ids)
        )

        # An unpriced row makes the net undefined rather than treating null as 0.
        unpriced = self.ok(
            self.post(
                f"/api/sections/{item['section_id']}/items",
                {"code": "D.3", "description": "Unpriced", "unit": "No.", "rate": None},
            )
        )
        template2 = self.template(
            project,
            sheets[0],
            truth=TRUTH[1][1],
            entity_type_id=str(types["D01"].id),
            boq_item_id=unpriced["id"],
            name="Unpriced",
        )
        search2 = self.run_search(template2, sheet=sheets[0])
        ids2 = [m["id"] for m in self.visible(search2) if "different_tag" not in m["flags"]]
        preview2 = self.decide(search2, ids2, "accept", preview=True)
        self.assertIsNone(preview2["net_amount_delta"])
