"""Review workspace: queues, completion, accuracy status and empty cells."""
from __future__ import annotations

from decimal import Decimal

from analysis.models import AnalysisRegion, AnalysisRun
from analysis.review import build_review, reviewed_export_blockers
from benchmarks.models import AnnotationObject, AnnotationPage, AnnotationSet
from core.models import BOQItem, Drawing, Entity, Project, Sheet
from core.tests.base import GrandeeAPITestCase
from grids.models import GridReference, GridSystem


class ReviewBase(GrandeeAPITestCase):
    def setUp(self):
        self.project = self.create_project("Review workspace")
        self.project_obj = Project.objects.get(id=self.project["id"])
        self.drawing = self.upload_blank(self.project["id"], pages=2)
        self.sheets = self.drawing["sheets"]
        self.sheet_ids = [sheet["id"] for sheet in self.sheets]
        self.sheet_objs = [Sheet.objects.get(id=sheet_id) for sheet_id in self.sheet_ids]
        self.types = self.entity_types()
        self.section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"code": "1", "title": "Openings"}
        ).json()
        self.item = self.create_item(
            self.section["id"], code="1.1", description="Door D01", rate="85000"
        )
        self.item_obj = BOQItem.objects.get(id=self.item["id"])

    def make_entity(self, sheet_index=0, type_code="D01", x=0.5, y=0.5, **fields):
        values = {
            "sheet": self.sheet_objs[sheet_index],
            "entity_type_id": self.types[type_code]["id"],
            "x": x,
            "y": y,
            "source": Entity.Source.MANUAL,
            "verification": Entity.Verification.UNVERIFIED,
        }
        values.update(fields)
        return Entity.objects.create(**values)

    def get_review(self):
        response = self.client.get(f"/api/projects/{self.project['id']}/review")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def entity_ids(self, items):
        return [row["entity_id"] for row in items]

    def pair_set(self, items):
        return {frozenset(row["entity_ids"]) for row in items}

    def add_grid_reference(self, entity, text="Grid A-1"):
        system = GridSystem.objects.create(
            sheet=entity.sheet,
            name="Original grid",
            status=GridSystem.Status.CONFIRMED,
            source=GridSystem.Source.DETECTED,
        )
        return GridReference.objects.create(
            entity=entity,
            system=system,
            sheet=entity.sheet,
            is_primary=True,
            geometry_kind="point",
            relation="inside",
            detail={"display": text},
            signature=f"sig-{entity.id}",
        )


class ReviewQueueTests(ReviewBase):
    def test_unknown_project_returns_404(self):
        response = self.client.get("/api/projects/00000000-0000-0000-0000-000000000000/review")
        self.assertEqual(response.status_code, 404)

    def test_empty_project_has_empty_queues_and_unmeasured_accuracy(self):
        payload = self.get_review()
        self.assertEqual(
            set(payload["queues"]),
            {
                "unverified",
                "possible_duplicates",
                "unclassified",
                "missing_references",
                "conflicting_classifications",
                "unreviewed_regions",
                "empty_cells",
            },
        )
        for name, rows in payload["queues"].items():
            if name == "missing_references":
                # The fixture bill row exists but has no occurrences.
                self.assertEqual(len(rows), 1, rows)
                self.assertEqual(rows[0]["item_id"], self.item["id"])
                self.assertEqual(rows[0]["reason"], "Bill row has no occurrences")
            else:
                self.assertEqual(rows, [], name)
            self.assertEqual(payload["counts"][name], len(rows))
        completion = payload["completion"]
        self.assertEqual(completion["occurrences_total"], 0)
        self.assertEqual(completion["percent_verified"], 0.0)
        self.assertEqual(completion["regions_total"], 0)
        self.assertEqual(completion["accuracy"]["status"], "unmeasured")
        self.assertTrue(completion["accuracy"]["reason"])
        self.assertNotIn("precision", completion["accuracy"])

    def test_unverified_queue_is_highest_score_first_and_ignores_rejected(self):
        low = self.make_entity(source="detected", confidence=0.2)
        high = self.make_entity(source="detected", confidence=0.9)
        middle = self.make_entity(source="detected", evidence={"raw_score": 0.5})
        rejected = self.make_entity(
            source="detected", verification="rejected", rejection_reason="Not a door"
        )
        verified = self.make_entity(source="detected", verification="verified")
        wall_type = self.json_post(
            "/api/entity-types", {"code": "WL1", "name": "Wall", "category": "wall"}
        ).json()
        self.types["WL1"] = wall_type
        wall = self.make_entity(type_code="WL1", points=[[0.1, 0.1], [0.2, 0.2]])
        payload = self.get_review()
        queue = payload["queues"]["unverified"]
        self.assertEqual(
            self.entity_ids(queue), [str(high.id), str(middle.id), str(low.id)]
        )
        self.assertEqual([row["score"] for row in queue], [0.9, 0.5, 0.2])
        self.assertNotIn(str(rejected.id), self.entity_ids(queue))
        self.assertNotIn(str(verified.id), self.entity_ids(queue))
        self.assertNotIn(str(wall.id), self.entity_ids(queue))
        completion = payload["completion"]
        self.assertEqual(completion["occurrences_total"], 5)
        self.assertEqual(completion["verified"], 1)
        self.assertEqual(completion["rejected"], 1)
        self.assertEqual(completion["unverified"], 3)
        self.assertEqual(completion["percent_verified"], 40.0)

    def test_possible_duplicates_same_sheet(self):
        first = self.make_entity(bbox=[0.1, 0.1, 0.2, 0.2])
        overlap = self.make_entity(bbox=[0.12, 0.12, 0.22, 0.22])
        far = self.make_entity(bbox=[0.7, 0.7, 0.8, 0.8])
        rejected = self.make_entity(bbox=[0.1, 0.1, 0.2, 0.2], verification="rejected")
        key_a = self.make_entity(bbox=[0.4, 0.1, 0.45, 0.15], detection_key="same-key")
        key_b = self.make_entity(bbox=[0.4, 0.8, 0.45, 0.85], detection_key="same-key")
        point_a = self.make_entity(x=0.3, y=0.3)
        point_b = self.make_entity(x=0.305, y=0.3)
        payload = self.get_review()
        pairs = payload["queues"]["possible_duplicates"]
        found = self.pair_set(pairs)
        self.assertEqual(
            found,
            {
                frozenset({str(first.id), str(overlap.id)}),
                frozenset({str(key_a.id), str(key_b.id)}),
                frozenset({str(point_a.id), str(point_b.id)}),
            },
        )
        for row in pairs:
            self.assertEqual(row["sheet_id"], self.sheet_ids[0])
            self.assertEqual(len(row["entity_ids"]), 2)
            self.assertTrue(row["reason"])
            self.assertTrue(row["label"])
            self.assertNotIn(str(rejected.id), row["entity_ids"])
            self.assertNotIn(str(far.id), row["entity_ids"])
        key_pair = next(
            row for row in pairs if row["entity_ids"] == [str(key_a.id), str(key_b.id)]
        )
        self.assertIn("detection key", key_pair["reason"])
        self.assertEqual(payload["counts"]["possible_duplicates"], 3)

    def test_possible_duplicates_cross_sheet_same_tag_and_floor(self):
        self.json_patch(f"/api/sheets/{self.sheet_ids[0]}", {"floor": "Ground Floor"})
        self.json_patch(f"/api/sheets/{self.sheet_ids[1]}", {"floor": "Ground Floor"})
        first = self.make_entity(0, tag="D01", bbox=[0.2, 0.2, 0.3, 0.3])
        second = self.make_entity(1, tag="d01", bbox=[0.21, 0.2, 0.31, 0.3])
        other_tag_a = self.make_entity(0, tag="D02", bbox=[0.6, 0.6, 0.7, 0.7])
        other_tag_b = self.make_entity(1, tag="D02", bbox=[0.1, 0.1, 0.2, 0.2])
        payload = self.get_review()
        pairs = payload["queues"]["possible_duplicates"]
        found = self.pair_set(pairs)
        self.assertIn(frozenset({str(first.id), str(second.id)}), found)
        self.assertNotIn(frozenset({str(other_tag_a.id), str(other_tag_b.id)}), found)
        self.assertEqual(len(pairs), 1)
        pair = pairs[0]
        self.assertEqual(pair["sheet_ids"], [self.sheet_ids[0], self.sheet_ids[1]])
        self.assertIn("Same tag D01", pair["reason"])

    def test_cross_sheet_pair_requires_same_floor(self):
        self.json_patch(f"/api/sheets/{self.sheet_ids[0]}", {"floor": "Ground Floor"})
        self.json_patch(f"/api/sheets/{self.sheet_ids[1]}", {"floor": "First Floor"})
        self.make_entity(0, tag="D01", bbox=[0.2, 0.2, 0.3, 0.3])
        self.make_entity(1, tag="D01", bbox=[0.2, 0.2, 0.3, 0.3])
        payload = self.get_review()
        self.assertEqual(payload["queues"]["possible_duplicates"], [])

    def test_cross_sheet_pair_ignored_when_a_sheet_is_excluded(self):
        self.json_patch(f"/api/sheets/{self.sheet_ids[0]}", {"floor": "Ground Floor"})
        self.json_patch(f"/api/sheets/{self.sheet_ids[1]}", {"floor": "Ground Floor"})
        self.json_patch(
            f"/api/sheets/{self.sheet_ids[1]}", {"counts_toward_quantities": False}
        )
        first = self.make_entity(0, tag="D01", bbox=[0.2, 0.2, 0.3, 0.3])
        second = self.make_entity(1, tag="D01", bbox=[0.2, 0.2, 0.3, 0.3])
        self.assertTrue(first.id and second.id)
        payload = self.get_review()
        self.assertEqual(payload["queues"]["possible_duplicates"], [])

    def test_unclassified_queue(self):
        opening = self.make_entity(type_code="OP")
        bare_door = self.make_entity(type_code="D01")
        tagged = self.make_entity(type_code="D01", tag="D01")
        subtyped = self.make_entity(type_code="D01", subtype="single_swing")
        bare_window = self.make_entity(type_code="W01")
        rejected = self.make_entity(type_code="OP", verification="rejected")
        payload = self.get_review()
        queue = payload["queues"]["unclassified"]
        ids = self.entity_ids(queue)
        self.assertEqual(
            set(ids),
            {str(opening.id), str(bare_door.id), str(bare_window.id)},
        )
        self.assertNotIn(str(tagged.id), ids)
        self.assertNotIn(str(subtyped.id), ids)
        self.assertNotIn(str(rejected.id), ids)
        by_id = {row["entity_id"]: row for row in queue}
        self.assertIn("Unclassified opening", by_id[str(opening.id)]["reason"])
        self.assertIn("without a subtype or tag", by_id[str(bare_door.id)]["reason"])

    def test_missing_references(self):
        complete = self.make_entity(boq_item=self.item_obj)
        self.add_grid_reference(complete)
        no_grid = self.make_entity(0, boq_item=self.item_obj)
        with_grid = self.make_entity(0)
        self.add_grid_reference(with_grid)
        neither = self.make_entity(1)
        rejected = self.make_entity(0, boq_item=self.item_obj, verification="rejected")
        rejected_item = self.create_item(
            self.section["id"], code="1.2", description="Rejected only"
        )
        rejected_only = self.make_entity(
            0, boq_item_id=rejected_item["id"], verification="rejected"
        )
        payload = self.get_review()
        queue = payload["queues"]["missing_references"]
        by_entity = {row["entity_id"]: row for row in queue if row["entity_id"]}
        self.assertNotIn(str(complete.id), by_entity)
        self.assertNotIn(str(rejected.id), by_entity)
        self.assertNotIn(str(rejected_only.id), by_entity)
        self.assertEqual(by_entity[str(no_grid.id)]["reason"], "No grid reference")
        self.assertEqual(by_entity[str(with_grid.id)]["reason"], "No bill row")
        self.assertIn("No grid reference", by_entity[str(neither.id)]["reason"])
        self.assertIn("No bill row", by_entity[str(neither.id)]["reason"])
        rows = {row["item_id"]: row for row in queue if row["item_id"]}
        # The main row has counting occurrences, so it is not listed.
        self.assertNotIn(self.item["id"], rows)
        self.assertEqual(
            rows[rejected_item["id"]]["reason"], "Bill row has only rejected occurrences"
        )
        # A second row with no occurrences at all is also listed.
        empty_item = self.create_item(self.section["id"], code="1.3", description="Empty row")
        queue = self.get_review()["queues"]["missing_references"]
        rows = {row["item_id"]: row for row in queue if row["item_id"]}
        self.assertEqual(rows[empty_item["id"]]["reason"], "Bill row has no occurrences")
        self.assertEqual(
            rows[rejected_item["id"]]["reason"], "Bill row has only rejected occurrences"
        )

    def test_conflicting_classifications(self):
        conflict = self.make_entity(evidence={"class_conflict": True})
        wrong_prefix = self.make_entity(0, type_code="D01", tag="W01")
        window_d = self.make_entity(0, type_code="W01", tag="D01")
        fine = self.make_entity(0, type_code="D01", tag="D01")
        rejected = self.make_entity(
            0, type_code="D01", tag="W01", verification="rejected"
        )
        self.json_patch(
            f"/api/items/{self.item['id']}", {"description": "Conflicting row"}
        )
        BOQItem.objects.filter(id=self.item["id"]).update(
            flags=["conflicting_specification"]
        )
        payload = self.get_review()
        queue = payload["queues"]["conflicting_classifications"]
        by_entity = {row["entity_id"]: row for row in queue if row["entity_id"]}
        self.assertIn("class conflict", by_entity[str(conflict.id)]["reason"].lower())
        self.assertIn("contradicts door", by_entity[str(wrong_prefix.id)]["reason"])
        self.assertIn("contradicts window", by_entity[str(window_d.id)]["reason"])
        self.assertNotIn(str(fine.id), by_entity)
        self.assertNotIn(str(rejected.id), by_entity)
        row_items = [row for row in queue if row["item_id"]]
        self.assertEqual(len(row_items), 1)
        self.assertEqual(row_items[0]["item_id"], self.item["id"])
        self.assertIn("conflicting specification", row_items[0]["reason"])

    def test_regions_empty_cells_and_review_progress(self):
        run = AnalysisRun.objects.create(
            project=self.project_obj, status=AnalysisRun.Status.COMPLETED
        )
        region = AnalysisRegion.objects.create(
            run=run,
            sheet=self.sheet_objs[0],
            bbox=[0.0, 0.0, 0.4, 0.4],
            source=AnalysisRegion.Source.DETECTED,
        )
        # Occupies cell row 0, col 0.
        self.make_entity(0, x=0.05, y=0.05)
        # Rejected occurrences never fill a cell.
        self.make_entity(0, x=0.35, y=0.35, verification="rejected")
        reviewed_region = AnalysisRegion.objects.create(
            run=run,
            sheet=self.sheet_objs[0],
            bbox=[0.5, 0.5, 0.9, 0.9],
            status=AnalysisRegion.Status.REVIEWED,
        )
        payload = self.get_review()
        regions = payload["queues"]["unreviewed_regions"]
        self.assertEqual([row["region_id"] for row in regions], [str(region.id)])
        self.assertEqual(regions[0]["sheet_id"], self.sheet_ids[0])
        cells = payload["queues"]["empty_cells"]
        self.assertEqual(len(cells), 15)
        positions = {tuple(row["cell"]) for row in cells}
        self.assertNotIn((0, 0), positions)
        self.assertIn((3, 3), positions)
        for row in cells:
            self.assertEqual(row["region_id"], str(region.id))
            self.assertEqual(row["sheet_id"], self.sheet_ids[0])
            self.assertEqual(row["reason"], "Empty cell")
            x0, y0, x1, y1 = row["bbox"]
            self.assertTrue(0.0 <= x0 < x1 <= 0.4)
            self.assertTrue(0.0 <= y0 < y1 <= 0.4)
            self.assertNotEqual(row["region_id"], str(reviewed_region.id))
        completion = payload["completion"]
        self.assertEqual(completion["regions_total"], 2)
        self.assertEqual(completion["regions_reviewed"], 1)
        # Marking the region reviewed clears both its region row and its cells.
        region.status = AnalysisRegion.Status.REVIEWED
        region.save(update_fields=["status"])
        payload = self.get_review()
        self.assertEqual(payload["queues"]["unreviewed_regions"], [])
        self.assertEqual(payload["queues"]["empty_cells"], [])
        self.assertEqual(payload["completion"]["regions_reviewed"], 2)

    def test_region_without_bbox_is_listed_without_cells(self):
        run = AnalysisRun.objects.create(project=self.project_obj, status="completed")
        region = AnalysisRegion.objects.create(
            run=run, sheet=self.sheet_objs[0], bbox=[]
        )
        payload = self.get_review()
        self.assertEqual(
            [row["region_id"] for row in payload["queues"]["unreviewed_regions"]],
            [str(region.id)],
        )
        self.assertEqual(payload["queues"]["empty_cells"], [])


class AccuracyTests(ReviewBase):
    def test_accuracy_unmeasured_without_ground_truth(self):
        self.make_entity(0, source="detected", bbox=[0.1, 0.1, 0.2, 0.2])
        drawing_obj = Drawing.objects.get(id=self.drawing["id"])
        draft = AnnotationSet.objects.create(
            drawing=drawing_obj,
            version_label="draft-v1",
            origin=AnnotationSet.Origin.HUMAN,
            is_ground_truth=False,
        )
        AnnotationObject.objects.create(
            annotation_set=draft,
            sheet=self.sheet_objs[0],
            category="door",
            bbox=[0.1, 0.1, 0.2, 0.2],
            classification_confirmed=True,
        )
        payload = self.get_review()
        accuracy = payload["completion"]["accuracy"]
        self.assertEqual(accuracy["status"], "unmeasured")
        self.assertIn("ground-truth", accuracy["reason"])
        self.assertNotIn("precision", accuracy)
        self.assertNotIn("recall", accuracy)

    def test_ai_annotation_set_can_never_be_ground_truth(self):
        drawing_obj = Drawing.objects.get(id=self.drawing["id"])
        ai_set = AnnotationSet.objects.create(
            drawing=drawing_obj,
            version_label="ai-v1",
            origin=AnnotationSet.Origin.AI,
            is_ground_truth=True,
        )
        self.assertFalse(ai_set.is_ground_truth)
        payload = self.get_review()
        self.assertEqual(payload["completion"]["accuracy"]["status"], "unmeasured")

    def test_accuracy_measured_from_benchmark_matcher(self):
        matched_door = self.make_entity(
            0, type_code="D01", source="detected", bbox=[0.1, 0.1, 0.2, 0.2]
        )
        matched_window = self.make_entity(
            0, type_code="W01", source="detected", bbox=[0.5, 0.5, 0.6, 0.6]
        )
        false_positive = self.make_entity(
            0, type_code="D01", source="detected", bbox=[0.8, 0.8, 0.9, 0.9]
        )
        rejected = self.make_entity(
            0,
            type_code="D01",
            source="detected",
            verification="rejected",
            bbox=[0.3, 0.3, 0.4, 0.4],
        )
        # Manual occurrences and occurrences on the uncovered sheet are not scored.
        self.make_entity(0, type_code="D01", source="manual", bbox=[0.1, 0.1, 0.2, 0.2])
        self.make_entity(
            1, type_code="D01", source="detected", bbox=[0.1, 0.1, 0.2, 0.2]
        )
        drawing_obj = Drawing.objects.get(id=self.drawing["id"])
        annotation_set = AnnotationSet.objects.create(
            drawing=drawing_obj,
            version_label="gt-v1",
            origin=AnnotationSet.Origin.HUMAN,
            is_ground_truth=True,
            status=AnnotationSet.Status.FROZEN,
        )
        AnnotationPage.objects.create(
            annotation_set=annotation_set,
            sheet=self.sheet_objs[0],
            status=AnnotationPage.Status.FULLY_ANNOTATED,
        )
        for category, bbox in [
            ("door", [0.1, 0.1, 0.2, 0.2]),
            ("window", [0.5, 0.5, 0.6, 0.6]),
            ("door", [0.3, 0.3, 0.4, 0.4]),
        ]:
            AnnotationObject.objects.create(
                annotation_set=annotation_set,
                sheet=self.sheet_objs[0],
                category=category,
                geometry_type=AnnotationObject.Geometry.BBOX,
                bbox=bbox,
                classification_confirmed=True,
                source=AnnotationObject.Source.MANUAL,
            )
        payload = self.get_review()
        accuracy = payload["completion"]["accuracy"]
        self.assertEqual(accuracy["status"], "measured")
        self.assertEqual(accuracy["true_positives"], 2)
        self.assertEqual(accuracy["false_positives"], 1)
        self.assertEqual(accuracy["false_negatives"], 1)
        self.assertAlmostEqual(accuracy["precision"], 2 / 3, places=5)
        self.assertAlmostEqual(accuracy["recall"], 2 / 3, places=5)
        self.assertAlmostEqual(accuracy["f1"], 2 / 3, places=5)
        self.assertEqual(accuracy["predicted_count"], 3)
        self.assertEqual(accuracy["reference_count"], 3)
        self.assertEqual(accuracy["sheets_measured"], [self.sheet_ids[0]])
        self.assertEqual(accuracy["sheets_total"], 2)
        self.assertIn("1 of 2", accuracy["note"])
        self.assertEqual(accuracy["reference_sets"][0]["id"], str(annotation_set.id))
        self.assertTrue(matched_door.id and matched_window.id and false_positive.id and rejected.id)

    def test_accuracy_with_fully_annotated_empty_sheet_is_zero_not_unmeasured(self):
        drawing_obj = Drawing.objects.get(id=self.drawing["id"])
        annotation_set = AnnotationSet.objects.create(
            drawing=drawing_obj,
            version_label="gt-empty",
            origin=AnnotationSet.Origin.HUMAN,
            is_ground_truth=True,
        )
        AnnotationPage.objects.create(
            annotation_set=annotation_set,
            sheet=self.sheet_objs[0],
            status=AnnotationPage.Status.FULLY_ANNOTATED,
        )
        accuracy = self.get_review()["completion"]["accuracy"]
        self.assertEqual(accuracy["status"], "measured")
        self.assertEqual(accuracy["reference_count"], 0)
        self.assertEqual(accuracy["precision"], 0.0)
        self.assertEqual(accuracy["recall"], 0.0)


class ReviewedExportBlockerTests(ReviewBase):
    def test_blockers_list_unverified_occurrences_rows_and_conflicts(self):
        entity = self.make_entity(0, source="detected", boq_item=self.item_obj)
        self.make_entity(0, type_code="D01", tag="W01")
        BOQItem.objects.filter(id=self.item["id"]).update(flags=["conflicting_specification"])
        reasons = reviewed_export_blockers(self.project_obj)
        self.assertEqual(len(reasons), 3, reasons)
        self.assertTrue(any("unverified counting occurrence" in r for r in reasons))
        self.assertTrue(any("bill row" in r for r in reasons))
        self.assertTrue(any("conflict" in r for r in reasons))
        self.assertTrue(entity.id)

    def test_blockers_ignore_rejected_and_excluded_sheet_occurrences(self):
        self.make_entity(0, source="detected", verification="rejected")
        self.json_patch(
            f"/api/sheets/{self.sheet_ids[1]}", {"counts_toward_quantities": False}
        )
        self.make_entity(1, source="detected", verification="unverified")
        # Remove the unverified bill row by verifying it.
        item = BOQItem.objects.get(id=self.item["id"])
        item.verify()
        self.assertEqual(reviewed_export_blockers(self.project_obj), [])

    def test_blocker_for_stale_row(self):
        from django.utils import timezone

        item = BOQItem.objects.get(id=self.item["id"])
        item.verified_at = timezone.now()
        item.verified_quantity = Decimal("99.000")
        item.save(update_fields=["verified_at", "verified_quantity"])
        reasons = reviewed_export_blockers(self.project_obj)
        self.assertEqual(len(reasons), 1)
        self.assertIn("stale", reasons[0])

    def test_build_review_does_not_present_progress_as_accuracy(self):
        self.make_entity(0, verification="verified")
        completion = build_review(self.project_obj)["completion"]
        self.assertEqual(completion["percent_verified"], 100.0)
        self.assertEqual(completion["accuracy"]["status"], "unmeasured")
