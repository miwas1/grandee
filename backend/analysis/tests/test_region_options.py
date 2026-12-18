"""Plan-region discovery is done once per page and never blocks the options call.

Inspecting a page takes seconds. A drawing set larger than the in-memory
context cache used to be re-inspected on every options call, so opening the
Analyse dialog on a 65-page set took minutes each time.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from unittest.mock import patch

from django.test import override_settings

from analysis import services
from benchmarks import detector_service, discovery
from core.models import Sheet
from core.tests.base import GrandeeAPITestCase


class RegionStoreBase(GrandeeAPITestCase):
    def setUp(self):
        self.cache_dir = tempfile.mkdtemp(prefix="grandee-analysis-cache-")
        self.addCleanup(shutil.rmtree, self.cache_dir, ignore_errors=True)
        override = override_settings(GRANDEE_ANALYSIS_CACHE_DIR=self.cache_dir)
        override.enable()
        self.addCleanup(override.disable)
        self.reset()
        self.addCleanup(self.reset)
        self.project = self.create_project("Region options")

    def reset(self):
        detector_service.clear_context_cache()
        detector_service.clear_page_info_memory()

    def sheets(self, pages: int) -> list[Sheet]:
        drawing = self.upload_blank(self.project["id"], pages=pages)
        ids = [row["id"] for row in drawing["sheets"]]
        return list(Sheet.objects.filter(id__in=ids).order_by("page_number").select_related("drawing", "drawing__project"))

    def inspector(self, calls: list, regions=None, fail=False):
        def fake(data, page_number, **kwargs):
            calls.append(page_number)
            if fail:
                raise RuntimeError("unreadable page")
            return {
                "eligible_detection_regions": regions if regions is not None else [[0.1, 0.2, 0.6, 0.7]],
                "drawing_types": ["floor_plan"],
                "classification": "vector",
            }

        return patch.object(discovery, "inspect_page", fake)

    def options(self, query: str = "") -> dict:
        response = self.client.get(f"/api/projects/{self.project['id']}/analysis/options{query}")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()


class PageRegionStoreTests(RegionStoreBase):
    def test_page_is_inspected_once_even_after_context_eviction(self):
        sheet = self.sheets(1)[0]
        calls: list = []
        with self.inspector(calls):
            first = detector_service.contexts_for_sheet(sheet)
            detector_service.clear_context_cache()
            second = detector_service.contexts_for_sheet(sheet)
        self.assertEqual(calls, [1])
        self.assertEqual(first[0].bbox_norm, [0.1, 0.2, 0.6, 0.7])
        self.assertEqual(second[0].bbox_norm, first[0].bbox_norm)
        self.assertEqual(second[0].region_id, first[0].region_id)

    def test_regions_survive_a_restart_through_the_private_file(self):
        sheet = self.sheets(1)[0]
        calls: list = []
        with self.inspector(calls):
            detector_service.contexts_for_sheet(sheet)
            self.reset()  # a new process has neither memory cache
            self.assertTrue(detector_service.page_regions_ready(sheet))
            contexts = detector_service.contexts_for_sheet(sheet)
        self.assertEqual(calls, [1])
        self.assertEqual(contexts[0].bbox_norm, [0.1, 0.2, 0.6, 0.7])
        stored = json.loads((detector_service._PAGE_INFO.directory() / f"{sheet.drawing.sha256}.json").read_text())
        self.assertEqual(stored["version"], detector_service.PAGE_INFO_VERSION)
        self.assertEqual(stored["pages"]["1"]["regions"], [[0.1, 0.2, 0.6, 0.7]])

    def test_more_sheets_than_the_context_cache_are_not_reinspected(self):
        sheets = self.sheets(5)
        calls: list = []
        with override_settings(GRANDEE_CONTEXT_CACHE_MAX_ENTRIES=2), self.inspector(calls):
            for _ in range(3):
                for sheet in sheets:
                    detector_service.contexts_for_sheet(sheet)
        self.assertEqual(sorted(calls), [1, 2, 3, 4, 5])

    def test_failed_inspection_falls_back_to_the_page_and_is_not_persisted(self):
        sheet = self.sheets(1)[0]
        calls: list = []
        with self.inspector(calls, fail=True):
            contexts = detector_service.contexts_for_sheet(sheet)
        self.assertEqual(contexts[0].bbox_norm, [0.0, 0.0, 1.0, 1.0])
        self.reset()
        with self.inspector(calls):
            retried = detector_service.contexts_for_sheet(sheet)
        self.assertEqual(calls, [1, 1])
        self.assertEqual(retried[0].bbox_norm, [0.1, 0.2, 0.6, 0.7])

    def test_corrupt_or_outdated_file_is_ignored(self):
        sheet = self.sheets(1)[0]
        directory = detector_service._PAGE_INFO.directory()
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{sheet.drawing.sha256}.json"
        calls: list = []
        for content in ("{not json", json.dumps({"version": -1, "pages": {"1": {"regions": [[0, 0, 1, 1]], "drawing_types": [], "page_format": "vector"}}}),
                        json.dumps({"version": detector_service.PAGE_INFO_VERSION, "pages": {"1": {"regions": "nope"}}})):
            with self.subTest(content=content[:20]):
                self.reset()
                target.write_text(content)
                self.assertFalse(detector_service.page_regions_ready(sheet))
                with self.inspector(calls):
                    contexts = detector_service.contexts_for_sheet(sheet)
                self.assertEqual(contexts[0].bbox_norm, [0.1, 0.2, 0.6, 0.7])
        self.assertEqual(calls, [1, 1, 1])

    def test_empty_inspection_is_kept_and_means_the_whole_page(self):
        sheet = self.sheets(1)[0]
        calls: list = []
        with self.inspector(calls, regions=[]):
            first = detector_service.contexts_for_sheet(sheet)
            self.reset()
            second = detector_service.contexts_for_sheet(sheet)
        self.assertEqual(calls, [1])
        self.assertEqual(first[0].bbox_norm, [0.0, 0.0, 1.0, 1.0])
        self.assertEqual(second[0].bbox_norm, [0.0, 0.0, 1.0, 1.0])


class BudgetedOptionsTests(RegionStoreBase):
    def test_spent_budget_returns_pending_sheets_and_later_calls_finish(self):
        sheets = self.sheets(4)
        calls: list = []
        with self.inspector(calls), patch.object(services, "OPTIONS_REGION_BUDGET_S", 0.0):
            first = self.options()
            # No time left, but one unseen sheet is still inspected per call.
            self.assertEqual(calls, [1])
            self.assertEqual(first["pending_region_sheets"], 3)
            rows = {row["id"]: row for row in first["sheets"]}
            self.assertFalse(rows[str(sheets[0].id)]["regions_pending"])
            self.assertEqual(rows[str(sheets[0].id)]["regions"][0]["bbox"], [0.1, 0.2, 0.6, 0.7])
            for sheet in sheets[1:]:
                self.assertTrue(rows[str(sheet.id)]["regions_pending"])
                self.assertEqual(rows[str(sheet.id)]["regions"], [])
                self.assertEqual(rows[str(sheet.id)]["regions_error"], "")
            pending = [first["pending_region_sheets"]]
            for _ in range(3):
                pending.append(self.options()["pending_region_sheets"])
        self.assertEqual(pending, [3, 2, 1, 0])
        self.assertEqual(sorted(calls), [1, 2, 3, 4])

    def test_priority_sheet_is_inspected_first(self):
        sheets = self.sheets(3)
        calls: list = []
        with self.inspector(calls), patch.object(services, "OPTIONS_REGION_BUDGET_S", 0.0):
            payload = self.options(f"?sheet_id={sheets[2].id}")
        self.assertEqual(calls, [3])
        rows = {row["id"]: row for row in payload["sheets"]}
        self.assertFalse(rows[str(sheets[2].id)]["regions_pending"])
        # The response keeps page order whatever was inspected first.
        self.assertEqual([row["page_number"] for row in payload["sheets"]], [1, 2, 3])

    def test_known_sheets_are_answered_without_spending_the_budget(self):
        sheets = self.sheets(3)
        calls: list = []
        with self.inspector(calls):
            for sheet in sheets:
                detector_service.contexts_for_sheet(sheet)
            self.reset()
            with patch.object(services, "OPTIONS_REGION_BUDGET_S", 0.0):
                payload = self.options()
        self.assertEqual(payload["pending_region_sheets"], 0)
        self.assertEqual(sorted(calls), [1, 2, 3])
        self.assertTrue(all(row["regions"] for row in payload["sheets"]))

    def test_generous_budget_answers_every_sheet_in_one_call(self):
        self.sheets(3)
        calls: list = []
        with self.inspector(calls):
            payload = self.options()
        self.assertEqual(payload["pending_region_sheets"], 0)
        self.assertEqual(sorted(calls), [1, 2, 3])

    def test_pending_sheet_can_still_be_analysed(self):
        sheets = self.sheets(2)
        calls: list = []
        with self.inspector(calls), patch.object(services, "OPTIONS_REGION_BUDGET_S", 0.0):
            payload = self.options()
            pending = next(row for row in payload["sheets"] if row["regions_pending"])
            response = self.json_post(
                f"/api/projects/{self.project['id']}/analysis/runs", {"sheet_ids": [pending["id"]]}
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(str(sheets[1].id), pending["id"])
