"""Stage 4B: opening host suggestions, ties, stale geometry and undo."""
from __future__ import annotations

import json
from decimal import Decimal

from django.test import override_settings

from core.models import (
    BOQEntityLink,
    Entity,
    OpeningHost,
    OpeningHostDecision,
    WallRun,
)
from core.services import host_suggestions
from core.tests.base import GrandeeAPITestCase

W, H = 595.0, 842.0


def nx(x_pt: float) -> float:
    return round(x_pt / W, 6)


def ny(y_pt: float) -> float:
    return round(y_pt / H, 6)


def pt(x_pt: float, y_pt: float) -> list[float]:
    return [nx(x_pt), ny(y_pt)]


def attr(value: str) -> dict:
    return {"value": value, "confirmed": True, "source": "user"}


def span_attr(points_pt) -> dict:
    return attr(json.dumps([pt(x, y) for x, y in points_pt]))


def bbox_pt(x0, y0, x1, y1) -> list[float]:
    return [nx(x0), ny(y0), nx(x1), ny(y1)]


@override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=True, GRANDEE_ENABLE_TYPED_BOQ_LINKS=True)
class HostSuggestionBase(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Host suggestion project")
        drawing = self.upload_blank(self.project["id"])
        self.sheet = drawing["sheets"][0]
        self.sheet_id = self.sheet["id"]
        self.json_patch(
            f"/api/sheets/{self.sheet_id}",
            {"sheet_number": "A101", "floor": "Ground Floor", "revision": "A"},
        )
        self.types = self.entity_types()

    def make_wall(self, points_pt, label="Wall", length_m="6.000", height_m="3.000"):
        payload = {
            "entity_type_id": self.types["WALL"]["id"],
            "points": [pt(x, y) for x, y in points_pt],
            "label": label,
        }
        wall = self.json_post(f"/api/sheets/{self.sheet_id}/entities", payload)
        self.assertEqual(wall.status_code, 200, wall.content)
        response = self.json_post(
            f"/api/sheets/{self.sheet_id}/wall-runs",
            {
                "source_entity_id": wall.json()["id"],
                "label": label,
                "length_m": length_m,
                "height_m": height_m,
                "confirmed": True,
                "confirmed_by": "QS",
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def make_opening(self, code, x_pt, y_pt, **extra):
        payload = {
            "entity_type_id": self.types[code]["id"],
            "x": nx(x_pt),
            "y": ny(y_pt),
            **extra,
        }
        response = self.json_post(f"/api/sheets/{self.sheet_id}/entities", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def suggest(self, **payload):
        return self.json_post(
            f"/api/sheets/{self.sheet_id}/host-suggestions",
            {"region": [0.0, 0.0, 1.0, 1.0], **payload},
        )

    def opening_row(self, payload: dict, occurrence_id: str) -> dict:
        return next(row for row in payload["openings"] if row["occurrence_id"] == occurrence_id)

    def confirm(self, run_id, occurrence_id, wall_run_id, **extra):
        return self.json_post(
            f"/api/host-suggestions/{run_id}/openings/{occurrence_id}/confirm",
            {"wall_run_id": wall_run_id, "confirmed_by": "QS", **extra},
        )


class HostScoringTests(HostSuggestionBase):
    def test_wall_proposal_cannot_vote_for_the_opening_that_created_it(self):
        wall = self.make_wall([(100, 400), (400, 400)])
        opening = self.make_opening("W01", 160, 400, attributes={
            "opening_span": span_attr([(140, 400), (180, 400)]),
        })
        before = self.opening_row(self.suggest().json(), opening["id"])["candidates"][0]
        WallRun.objects.filter(pk=wall["id"]).update(location_evidence={"proposal_evidence": {
            "openings": [{"occurrence_id": opening["id"]}],
            "gaps": [{"points": [pt(140, 400), pt(180, 400)]}],
        }})
        after = self.opening_row(self.suggest(refresh=True).json(), opening["id"])["candidates"][0]
        self.assertEqual(after["score"], before["score"])
        self.assertNotEqual(after["gap_score"], 1)

    def test_door_prefers_hinge_and_jamb_span_over_bbox_centre(self):
        wall_a = self.make_wall([(100, 400), (400, 400)], "Wall A")
        wall_b = self.make_wall([(100, 368), (400, 368)], "Wall B")
        # Bbox centre sits near Wall B, but hinge and opening span sit on Wall A.
        door = self.make_opening(
            "D01",
            134,
            368,
            tag="D01",
            bbox=bbox_pt(119, 330, 149, 400),
            attributes={
                "opening_span": span_attr([(119, 400), (149, 400)]),
                "hinge_point": attr(f"{nx(119)},{ny(400)}"),
                "width_mm": attr("900"),
                "height_mm": attr("2100"),
            },
        )
        before_boq = self.boq(self.project["id"])
        first = self.suggest()
        self.assertEqual(first.status_code, 200, first.content)
        self.assertFalse(first.json()["cached"])
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body["cached"])
        opening = self.opening_row(body, door["id"])
        self.assertEqual(opening["geometry"]["span_source"], "explicit_opening_span")
        self.assertEqual(opening["status"], "pending")
        self.assertEqual(opening["proposed_wall_run_id"], wall_a["id"])
        top = opening["candidates"][0]
        self.assertEqual(top["wall_run_id"], wall_a["id"])
        self.assertGreater(top["score"], opening["candidates"][1]["score"])
        self.assertEqual(top["anchor_source"], "explicit_hinge")
        self.assertEqual(top["distance_pt"], 0.0)
        self.assertTrue(any("hinge" in reason for reason in top["reasons"]))
        self.assertEqual(top["opening_span"][0][1], ny(400))
        self.assertTrue(top["evidence_version"])

        confirmed = self.confirm(
            body["run_id"], door["id"], wall_a["id"], evidence_version=top["evidence_version"]
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        host = OpeningHost.objects.get(occurrence_id=door["id"])
        self.assertEqual(host.status, OpeningHost.Status.ACTIVE)
        self.assertEqual(str(host.wall_run_id), wall_a["id"])
        self.assertEqual(host.evidence_version, top["evidence_version"])
        self.assertTrue(host.geometry_snapshot)
        decision = OpeningHostDecision.objects.get(opening_occurrence_id=door["id"])
        self.assertEqual(decision.action, OpeningHostDecision.Action.CONFIRMED)
        self.assertEqual(decision.evidence_version, top["evidence_version"])
        self.assertTrue(decision.geometry_snapshot)
        self.assertEqual(self.boq(self.project["id"])["total"], before_boq["total"])
        self.assertEqual(Entity.objects.count(), 3)  # 2 wall traces + 1 door

    def test_double_leaf_door_confirms_once_on_two_faces(self):
        wall = self.make_wall([(100, 400), (400, 400)], "Wall A")
        door = self.make_opening(
            "D01",
            200,
            400,
            tag="D01",
            subtype="double_leaf",
            bbox=bbox_pt(170, 360, 230, 400),
            attributes={
                "jamb_a": attr(f"{nx(170)},{ny(400)}"),
                "jamb_b": attr(f"{nx(230)},{ny(400)}"),
                "hinge_point": attr(f"{nx(170)},{ny(400)}"),
                "hinge_side": attr("left"),
                "width_mm": attr("1800"),
                "height_mm": attr("2100"),
            },
        )
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        opening = self.opening_row(response.json(), door["id"])
        self.assertEqual(opening["geometry"]["span_source"], "jamb_attributes")
        self.assertEqual(opening["proposed_wall_run_id"], wall["id"])
        candidate = opening["candidates"][0]
        confirmed = self.confirm(
            response.json()["run_id"],
            door["id"],
            wall["id"],
            affects_faces=["a", "b"],
            evidence_version=candidate["evidence_version"],
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        self.assertEqual(confirmed.json()["host"]["affects_faces"], ["a", "b"])
        breakdown = confirmed.json()["breakdown"]
        self.assertEqual(breakdown["opening_counts"]["total_distinct"], 1)
        self.assertEqual(breakdown["opening_counts"]["doors"], 1)
        self.assertEqual(len(breakdown["host_openings"]), 1)
        self.assertEqual(Entity.objects.filter(entity_type__category="door").count(), 1)

    def test_window_on_parallel_corridor_walls_stays_pending_tie(self):
        wall_a = self.make_wall([(100, 400), (400, 400)], "Corridor A")
        wall_b = self.make_wall([(100, 500), (400, 500)], "Corridor B")
        window = self.make_opening(
            "W01",
            250,
            450,
            tag="W01",
            bbox=bbox_pt(220, 440, 280, 460),
            attributes={"opening_span": span_attr([(220, 450), (280, 450)])},
        )
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        opening = self.opening_row(response.json(), window["id"])
        self.assertEqual(opening["status"], "pending_tie")
        self.assertEqual(opening["tie_reason"], "parallel_wall_tie")
        self.assertIsNone(opening["proposed_wall_run_id"])
        self.assertEqual(len(opening["candidates"]), 2)
        self.assertEqual({row["status"] for row in opening["candidates"]}, {"tied"})
        self.assertEqual(
            {row["wall_run_id"] for row in opening["candidates"]},
            {wall_a["id"], wall_b["id"]},
        )
        self.assertFalse(OpeningHost.objects.filter(occurrence_id=window["id"]).exists())

        run_id = response.json()["run_id"]
        chosen = opening["candidates"][0]
        first = self.confirm(
            run_id,
            window["id"],
            chosen["wall_run_id"],
            evidence_version=chosen["evidence_version"],
        )
        self.assertEqual(first.status_code, 200, first.content)
        host_id = first.json()["host"]["id"]
        self.assertEqual(first.json()["decision"]["action"], "confirmed")
        self.assertEqual(first.json()["run"]["openings"][0]["status"], "confirmed")

        # Change host to the alternative wall; still one active host.
        other = next(row for row in opening["candidates"] if row["wall_run_id"] != chosen["wall_run_id"])
        changed = self.confirm(
            run_id,
            window["id"],
            other["wall_run_id"],
            override_reason="surveyor checked jamb",
            evidence_version=other["evidence_version"],
        )
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(changed.json()["decision"]["action"], "changed")
        self.assertEqual(changed.json()["host"]["id"], host_id)
        active = OpeningHost.objects.filter(occurrence_id=window["id"]).exclude(status="detached")
        self.assertEqual(active.count(), 1)
        self.assertEqual(str(active.first().wall_run_id), other["wall_run_id"])
        self.assertEqual(OpeningHost.objects.filter(occurrence_id=window["id"]).count(), 1)

        # Undo change host restores the previous host relationship.
        undone = self.json_post(f"/api/host-suggestions/{run_id}/undo", {})
        self.assertEqual(undone.status_code, 200, undone.content)
        restored = OpeningHost.objects.filter(occurrence_id=window["id"]).exclude(status="detached")
        self.assertEqual(restored.count(), 1)
        self.assertEqual(str(restored.first().wall_run_id), chosen["wall_run_id"])
        self.assertEqual(str(restored.first().id), host_id)

        # Detach and undo detach.
        detached = self.json_post(
            f"/api/host-suggestions/{run_id}/openings/{window['id']}/detach",
            {"reason": "not on this wall"},
        )
        self.assertEqual(detached.status_code, 200, detached.content)
        self.assertEqual(
            OpeningHost.objects.filter(occurrence_id=window["id"], status="detached").count(), 1
        )
        self.assertFalse(
            OpeningHost.objects.filter(occurrence_id=window["id"])
            .exclude(status="detached")
            .exists()
        )
        self.assertEqual(detached.json()["run"]["openings"][0]["status"], "pending_tie")
        undone_detach = self.json_post(f"/api/host-suggestions/{run_id}/undo", {})
        self.assertEqual(undone_detach.status_code, 200, undone_detach.content)
        self.assertTrue(
            OpeningHost.objects.filter(occurrence_id=window["id"], status="active").exists()
        )

    def test_corner_tie_stays_pending(self):
        wall_h = self.make_wall([(100, 400), (400, 400)], "Horizontal")
        wall_v = self.make_wall([(300, 200), (300, 500)], "Vertical")
        opening = self.make_opening("W01", 295, 395, tag="W01")
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        row = self.opening_row(response.json(), opening["id"])
        self.assertEqual(row["status"], "pending_tie")
        self.assertEqual(row["tie_reason"], "corner_tie")
        self.assertIsNone(row["proposed_wall_run_id"])
        self.assertEqual({c["wall_run_id"] for c in row["candidates"]}, {wall_h["id"], wall_v["id"]})
        self.assertEqual(len(row["candidates"]), 2)
        self.assertTrue(all("corner tie" in " ".join(c["reasons"]) for c in row["candidates"]))

    def test_mirrored_swing_uses_hinge_evidence(self):
        wall = self.make_wall([(100, 400), (400, 400)], "Wall A")
        left = self.make_opening(
            "D01",
            130,
            400,
            tag="D01L",
            attributes={
                "opening_span": span_attr([(119, 400), (149, 400)]),
                "hinge_point": attr(f"{nx(119)},{ny(400)}"),
            },
        )
        right = self.make_opening(
            "D01",
            130,
            400,
            tag="D01R",
            attributes={
                "opening_span": span_attr([(149, 400), (119, 400)]),
                "hinge_point": attr(f"{nx(149)},{ny(400)}"),
                "swing": attr("mirrored"),
            },
        )
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        for opening in (left, right):
            row = self.opening_row(response.json(), opening["id"])
            self.assertEqual(row["proposed_wall_run_id"], wall["id"])
            candidate = row["candidates"][0]
            self.assertEqual(candidate["anchor_source"], "explicit_hinge")
            self.assertEqual(candidate["distance_pt"], 0.0)
            confirmed = self.confirm(
                response.json()["run_id"],
                opening["id"],
                wall["id"],
                evidence_version=candidate["evidence_version"],
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.content)

    def test_manual_override_change_host_repeated_confirmation_and_reload(self):
        wall_a = self.make_wall([(100, 400), (400, 400)], "Wall A")
        wall_b = self.make_wall([(100, 430), (400, 430)], "Wall B")
        door = self.make_opening(
            "D01",
            200,
            400,
            tag="D01",
            attributes={
                "opening_span": span_attr([(170, 400), (230, 400)]),
                "hinge_point": attr(f"{nx(170)},{ny(400)}"),
            },
        )
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        run_id = response.json()["run_id"]
        opening = self.opening_row(response.json(), door["id"])
        self.assertEqual(opening["proposed_wall_run_id"], wall_a["id"])

        # Manual override to Wall B (not the top proposal).
        override = self.confirm(
            run_id,
            door["id"],
            wall_b["id"],
            override_reason="site check shows door on Wall B",
            evidence_version=opening["evidence_version"],
        )
        self.assertEqual(override.status_code, 200, override.content)
        self.assertEqual(override.json()["decision"]["action"], "confirmed")
        self.assertEqual(
            override.json()["decision"]["evidence"]["override_reason"],
            "site check shows door on Wall B",
        )
        host_id = override.json()["host"]["id"]
        host = OpeningHost.objects.get(id=host_id)
        self.assertEqual(str(host.wall_run_id), wall_b["id"])
        self.assertIn("override_reason", host.location_evidence["host_decision"])

        # Repeated confirmation is idempotent (same host, no new decision/history).
        decisions_before = OpeningHostDecision.objects.count()
        repeated = self.confirm(
            run_id,
            door["id"],
            wall_b["id"],
            evidence_version=opening["evidence_version"],
        )
        self.assertEqual(repeated.status_code, 200, repeated.content)
        self.assertTrue(repeated.json()["idempotent"])
        self.assertEqual(repeated.json()["host"]["id"], host_id)
        self.assertEqual(OpeningHostDecision.objects.count(), decisions_before)
        self.assertEqual(OpeningHost.objects.filter(occurrence_id=door["id"]).count(), 1)

        # Reload (GET) preserves confirmed state and decision evidence version.
        reloaded = self.client.get(f"/api/host-suggestions/{run_id}")
        self.assertEqual(reloaded.status_code, 200, reloaded.content)
        reloaded_row = self.opening_row(reloaded.json(), door["id"])
        self.assertEqual(reloaded_row["status"], "confirmed")
        self.assertEqual(reloaded_row["proposed_wall_run_id"], wall_b["id"])
        self.assertEqual(reloaded_row["existing_host"]["id"], host_id)
        self.assertTrue(reloaded_row["existing_host"]["evidence_version"])
        self.assertTrue(reloaded_row["decisions"])

    def test_rejected_proposal_preserved_on_reanalysis_and_undo(self):
        wall_a = self.make_wall([(100, 400), (400, 400)], "Wall A")
        wall_b = self.make_wall([(100, 412), (400, 412)], "Wall B")
        window = self.make_opening(
            "W01",
            250,
            400,
            tag="W01",
            attributes={"opening_span": span_attr([(220, 400), (280, 400)])},
        )
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        run_id = response.json()["run_id"]
        opening = self.opening_row(response.json(), window["id"])
        rejected_candidate = opening["candidates"][0]
        rejected = self.json_post(
            f"/api/host-suggestions/{run_id}/openings/{window['id']}/reject",
            {"candidate_key": rejected_candidate["candidate_key"], "reason": "not this wall"},
        )
        self.assertEqual(rejected.status_code, 200, rejected.content)
        after = self.opening_row(rejected.json()["run"], window["id"])
        self.assertNotIn(
            rejected_candidate["candidate_key"], [row["candidate_key"] for row in after["candidates"]]
        )
        self.assertTrue(
            any(
                row["candidate_key"] == rejected_candidate["candidate_key"]
                for row in after["rejected_candidates"]
            )
        )
        refreshed = self.suggest(refresh=True)
        self.assertEqual(refreshed.status_code, 200, refreshed.content)
        refreshed_row = self.opening_row(refreshed.json(), window["id"])
        self.assertNotIn(
            rejected_candidate["candidate_key"],
            [row["candidate_key"] for row in refreshed_row["candidates"]],
        )
        undone = self.json_post(f"/api/host-suggestions/{run_id}/undo", {})
        self.assertEqual(undone.status_code, 200, undone.content)
        restored = self.opening_row(undone.json(), window["id"])
        self.assertIn(
            rejected_candidate["candidate_key"], [row["candidate_key"] for row in restored["candidates"]]
        )

    def test_unresolved_without_confirmed_walls(self):
        opening = self.make_opening("W01", 250, 400, tag="W01")
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        row = self.opening_row(body, opening["id"])
        self.assertEqual(row["status"], "unresolved")
        self.assertEqual(row["unresolved_reason"], "no_nearby_confirmed_wall")
        self.assertTrue(any("no_confirmed_wall_runs" in warning for warning in body["warnings"]))


class HostIntegrityTests(HostSuggestionBase):
    def test_cross_project_wall_run_is_rejected(self):
        wall = self.make_wall([(100, 400), (400, 400)], "Wall A")
        door = self.make_opening(
            "D01",
            200,
            400,
            tag="D01",
            attributes={"opening_span": span_attr([(170, 400), (230, 400)])},
        )
        other_project = self.create_project("Other project")
        other_drawing = self.upload_blank(other_project["id"])
        other_sheet = other_drawing["sheets"][0]
        other_wall_entity = self.json_post(
            f"/api/sheets/{other_sheet['id']}/entities",
            {
                "entity_type_id": self.types["WALL"]["id"],
                "points": [pt(100, 400), pt(400, 400)],
            },
        ).json()
        other_run = self.json_post(
            f"/api/sheets/{other_sheet['id']}/wall-runs",
            {"source_entity_id": other_wall_entity["id"], "length_m": "6.000", "height_m": "3.000", "confirmed": True},
        ).json()
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        rejected = self.confirm(response.json()["run_id"], door["id"], other_run["id"])
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("different project", rejected.json()["detail"])
        self.assertFalse(OpeningHost.objects.filter(occurrence_id=door["id"]).exists())
        # Existing manual hosting endpoint also rejects a cross-project wall run.
        manual = self.json_post(
            f"/api/wall-runs/{other_run['id']}/openings",
            {"opening_entity_id": door["id"]},
        )
        self.assertIn(manual.status_code, (400, 409))

    def test_split_across_host_retests_three_host_invariant(self):
        wall = self.make_wall([(250, 274), (250, 466)], "Wall B/2-4")
        openings = [
            self.make_opening(
                "D01",
                250,
                300,
                tag="D01",
                attributes={
                    "opening_span": span_attr([(250, 294), (250, 306)]),
                    "hinge_point": attr(f"{nx(250)},{ny(294)}"),
                },
            ),
            self.make_opening(
                "W01",
                250,
                370,
                tag="W01",
                attributes={"opening_span": span_attr([(250, 364), (250, 376)])},
            ),
            self.make_opening(
                "W01",
                250,
                430,
                tag="W02",
                attributes={"opening_span": span_attr([(250, 424), (250, 436)])},
            ),
        ]
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        run_id = response.json()["run_id"]
        for opening in openings:
            row = self.opening_row(response.json(), opening["id"])
            self.assertEqual(row["proposed_wall_run_id"], wall["id"])
            confirmed = self.confirm(
                run_id,
                opening["id"],
                wall["id"],
                evidence_version=row["candidates"][0]["evidence_version"],
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.content)
        # The wall midpoint (y=370) intersects the middle opening's span.
        split = self.json_post(f"/api/wall-runs/{wall['id']}/split", {"fraction": 0.5})
        self.assertEqual(split.status_code, 200, split.content)
        parts = split.json()["parts"]
        hosts = list(OpeningHost.objects.filter(wall_run_id__in=[part["id"] for part in parts]))
        self.assertEqual(len(hosts), 3)
        self.assertEqual({str(host.occurrence_id) for host in hosts}, {op["id"] for op in openings})
        self.assertEqual(
            sum(
                self.client.get(f"/api/wall-runs/{part['id']}/breakdown").json()["opening_counts"]["total_distinct"]
                for part in parts
            ),
            3,
        )
        self.assertEqual(sum(Decimal(part["length_m"]) for part in parts), Decimal("6.000"))
        # The intersected host is queued for resolution rather than assigned silently.
        pending_hosts = [host for host in hosts if host.location_evidence.get("split_resolution")]
        self.assertEqual(len(pending_hosts), 1)
        self.assertEqual(pending_hosts[0].location_evidence["split_resolution"]["status"], "pending")
        # An opening placed at the split point sees both split parts as tied candidates.
        near_split = self.make_opening(
            "W01",
            250,
            370,
            tag="W03",
            attributes={"opening_span": span_attr([(250, 365), (250, 375)])},
        )
        after_split = self.suggest(refresh=True)
        self.assertEqual(after_split.status_code, 200, after_split.content)
        row = self.opening_row(after_split.json(), near_split["id"])
        self.assertEqual(row["status"], "pending_tie")
        self.assertIn(row["tie_reason"], ("parallel_wall_tie", "close_scores", "corner_tie"))
        self.assertEqual({c["wall_run_id"] for c in row["candidates"]}, {part["id"] for part in parts})
        self.assertIsNone(row["proposed_wall_run_id"])

    def test_stale_geometry_invalidates_host_deductions_and_approvals(self):
        wall = self.make_wall([(100, 400), (400, 400)], "Wall A")
        door = self.make_opening(
            "D01",
            200,
            400,
            tag="D01",
            attributes={
                "opening_span": span_attr([(170, 400), (230, 400)]),
                "hinge_point": attr(f"{nx(170)},{ny(400)}"),
                "width_mm": attr("900"),
                "height_mm": attr("2100"),
            },
        )
        response = self.suggest()
        self.assertEqual(response.status_code, 200, response.content)
        run_id = response.json()["run_id"]
        opening = self.opening_row(response.json(), door["id"])
        candidate = opening["candidates"][0]
        confirmed = self.confirm(
            run_id,
            door["id"],
            wall["id"],
            evidence_version=candidate["evidence_version"],
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        host = OpeningHost.objects.get(occurrence_id=door["id"])
        # Simulate an explicit draft deduction approval, then move the opening.
        host.approval = {"approved": True, "approved_by": "QS"}
        host.save(update_fields=["approval"])
        breakdown = self.client.get(f"/api/wall-runs/{wall['id']}/breakdown").json()
        self.assertEqual(breakdown["draft_measurement"]["faces"][0]["approved_deduction_m2"], "1.89")
        self.assertEqual(breakdown["draft_measurement"]["faces"][0]["deductions"][0]["status"], "approved")

        moved = self.json_patch(
            f"/api/entities/{door['id']}",
            {"x": nx(210), "y": ny(405), "bbox": bbox_pt(180, 365, 240, 405)},
        )
        self.assertEqual(moved.status_code, 200, moved.content)
        host.refresh_from_db()
        self.assertEqual(host.status, OpeningHost.Status.STALE)
        self.assertEqual(host.stale_reason, "opening_moved")
        self.assertFalse(host.approval.get("approved"))
        self.assertEqual(host.approval.get("invalidated_reason"), "opening_moved")
        breakdown = self.client.get(f"/api/wall-runs/{wall['id']}/breakdown").json()
        face = breakdown["draft_measurement"]["faces"][0]
        self.assertEqual(face["approved_deduction_m2"], "0.00")
        self.assertEqual(face["status"], "stale_host_requires_review")
        self.assertEqual(face["deductions"][0]["status"], "stale_invalidated")
        self.assertFalse(face["deductions"][0]["approved"])
        # Saving against the stale evidence is refused.
        stale_confirm = self.confirm(
            run_id,
            door["id"],
            wall["id"],
            evidence_version=candidate["evidence_version"],
        )
        self.assertEqual(stale_confirm.status_code, 409)
        self.assertIn("geometry changed", stale_confirm.json()["detail"].lower())

        # Refresh proposals for the new geometry, confirm, then change only the label.
        refreshed = self.suggest(refresh=True)
        self.assertEqual(refreshed.status_code, 200, refreshed.content)
        new_row = self.opening_row(refreshed.json(), door["id"])
        self.assertEqual(new_row["status"], "stale")
        new_candidate = new_row["candidates"][0]
        reconfirmed = self.confirm(
            refreshed.json()["run_id"],
            door["id"],
            wall["id"],
            evidence_version=new_candidate["evidence_version"],
        )
        self.assertEqual(reconfirmed.status_code, 200, reconfirmed.content)
        host.refresh_from_db()
        self.assertEqual(host.status, OpeningHost.Status.ACTIVE)
        version_before_label = host.evidence_version
        snapshot_before = host.geometry_snapshot
        boq_before = self.boq(self.project["id"])
        label_change = self.json_patch(f"/api/entities/{door['id']}", {"label": "D01-RENAMED", "tag": "D99"})
        self.assertEqual(label_change.status_code, 200, label_change.content)
        host.refresh_from_db()
        self.assertEqual(host.status, OpeningHost.Status.ACTIVE)
        self.assertEqual(host.evidence_version, version_before_label)
        self.assertEqual(host.geometry_snapshot, snapshot_before)
        self.assertEqual(self.boq(self.project["id"])["total"], boq_before["total"])
        payload = self.client.get(f"/api/host-suggestions/{refreshed.json()['run_id']}").json()
        live_row = self.opening_row(payload, door["id"])
        self.assertEqual(live_row["reference"], "D01-RENAMED")
        self.assertEqual(live_row["tag"], "D99")
        self.assertEqual(live_row["existing_host"]["status"], "active")

        # Deleting the opening invalidates the host and its deductions.
        deleted = self.client.delete(f"/api/entities/{door['id']}")
        self.assertEqual(deleted.status_code, 200, deleted.content)
        host.refresh_from_db()
        self.assertEqual(host.status, OpeningHost.Status.STALE)
        self.assertEqual(host.stale_reason, "opening_deleted")
        breakdown = self.client.get(f"/api/wall-runs/{wall['id']}/breakdown").json()
        self.assertEqual(breakdown["draft_measurement"]["faces"][0]["deductions"][0]["status"], "stale_invalidated")

    def test_one_door_two_finish_faces_counted_once_and_boq_delta_zero(self):
        wall = self.make_wall([(100, 400), (400, 400)], "Wall A")
        section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"title": "Doors"}
        ).json()
        door_item = self.create_item(section["id"], code="D01", description="Door D01", rate="85000.00")
        finish_section = self.json_post(
            f"/api/projects/{self.project['id']}/sections", {"title": "Finishes"}
        ).json()
        plaster = self.create_item(
            finish_section["id"], code="P.01", description="Plaster", unit="m²", rate="4500.00"
        )
        door = self.make_opening(
            "D01",
            200,
            400,
            tag="D01",
            boq_item_id=door_item["id"],
            attributes={
                "opening_span": span_attr([(170, 400), (230, 400)]),
                "hinge_point": attr(f"{nx(170)},{ny(400)}"),
            },
        )
        before_boq = self.boq(self.project["id"])
        before_entities = Entity.objects.count()
        response = self.suggest()
        opening = self.opening_row(response.json(), door["id"])
        confirmed = self.confirm(
            response.json()["run_id"],
            door["id"],
            wall["id"],
            affects_faces=["a", "b"],
            evidence_version=opening["candidates"][0]["evidence_version"],
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        for face in ("a", "b"):
            link = self.json_post(
                "/api/boq-entity-links",
                {
                    "item_id": plaster["id"],
                    "occurrence_id": door["id"],
                    "role": "deduction",
                    "face": face,
                    "scope": "wall",
                },
            )
            self.assertEqual(link.status_code, 200, link.content)
        after_boq = self.boq(self.project["id"])
        row = next(
            item for section_row in after_boq["sections"] for item in section_row["items"] if item["id"] == door_item["id"]
        )
        self.assertEqual(row["linked_count"], 1)
        self.assertEqual(after_boq["total"], before_boq["total"])
        self.assertEqual(after_boq["sections"], before_boq["sections"])
        self.assertEqual(Entity.objects.count(), before_entities)
        self.assertEqual(BOQEntityLink.objects.filter(occurrence_id=door["id"]).count(), 2)
        breakdown = confirmed.json()["breakdown"]
        self.assertEqual(breakdown["opening_counts"]["total_distinct"], 1)
        self.assertEqual(breakdown["host_openings"][0]["affects_faces"], ["a", "b"])

    def test_feature_flag_off_refuses_host_suggestions(self):
        with override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=False):
            response = self.suggest()
        self.assertEqual(response.status_code, 409)
        self.assertIn("GRANDEE_ENABLE_WALL_MEASUREMENTS", response.json()["detail"])

    def test_day4_status_reports_host_flag(self):
        response = self.client.get("/api/day4/status")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["host_suggestions_enabled"])
        with override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=False):
            response = self.client.get("/api/day4/status")
        self.assertFalse(response.json()["host_suggestions_enabled"])
