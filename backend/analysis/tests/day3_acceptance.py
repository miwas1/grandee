"""Day 3 Milestone 10 acceptance driver (real detectors, real API).

Drives the whole Day 3 workflow through the Django test client exactly as the
UI would: upload → analyse → draft bill → select a row → reject / add missing /
reclassify → re-analyse → export draft → reviewed export. No detector or
service is monkeypatched.

The driver never raises on a failed expectation: every check is recorded in
``results["checks"]`` (``{"step", "name", "passed", "detail"}``) so a run on a
real drawing documents exactly what held and what did not. The calling test
asserts that every check passed.

It is used by ``analysis.tests.test_day3_acceptance``; the private drawings it
runs on are never committed.
"""
from __future__ import annotations

import io
import json
import re
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

TERMINAL = ("awaiting_review", "completed", "failed", "cancelled", "partial")
DETECTORS = ["A", "B", "C", "D"]


def _dec(value) -> Decimal:
    return Decimal(str(value)) if value not in (None, "") else Decimal("0")


# ---------------------------------------------------------------------------
# Minimal formula evaluator for the formulas the exporter writes
# (IF, OR, COUNTIFS, ROUND, SUM, + and cell references). Used when pycel is
# not installed; pycel is preferred when available.
# ---------------------------------------------------------------------------
class WorkbookEvaluator:
    def __init__(self, workbook):
        self.wb = workbook
        self.cache: dict[tuple[str, str], object] = {}

    def value(self, sheet: str, ref: str):
        ref = ref.replace("$", "").upper()
        key = (sheet, ref)
        if key in self.cache:
            return self.cache[key]
        raw = self.wb[sheet][ref].value
        if isinstance(raw, str) and raw.startswith("="):
            result = self._eval(sheet, raw[1:])
        else:
            result = raw
        self.cache[key] = result
        return result

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def _split_args(text: str) -> list[str]:
        args, depth, current, quoted = [], 0, "", False
        for char in text:
            if char == '"':
                quoted = not quoted
            if not quoted and char == "(":
                depth += 1
            elif not quoted and char == ")":
                depth -= 1
            if not quoted and depth == 0 and char == ",":
                args.append(current.strip())
                current = ""
                continue
            current += char
        if current.strip():
            args.append(current.strip())
        return args

    def _range(self, sheet: str, text: str) -> list:
        if "!" in text:
            sheet, text = text.split("!", 1)
            sheet = sheet.strip("'")
        text = text.replace("$", "")
        start, end = text.split(":")
        col_s, row_s = re.match(r"([A-Z]+)(\d+)", start).groups()
        col_e, row_e = re.match(r"([A-Z]+)(\d+)", end).groups()
        values = []
        ws = self.wb[sheet]
        for row in ws.iter_rows(min_row=int(row_s), max_row=int(row_e)):
            for cell in row:
                if col_s <= cell.column_letter <= col_e and len(cell.column_letter) == len(col_s):
                    values.append(self.value(sheet, cell.coordinate))
        return values

    def _criteria(self, value, criterion) -> bool:
        criterion = "" if criterion is None else str(criterion)
        value = "" if value is None else str(value)
        if criterion.startswith("<>"):
            return value != criterion[2:]
        if criterion.startswith("="):
            criterion = criterion[1:]
        return value == criterion

    def _eval(self, sheet: str, expr: str):
        expr = expr.strip()
        match = re.fullmatch(r"([A-Z]+)\((.*)\)", expr, re.S)
        if match and self._balanced(match.group(2)):
            name, inner = match.group(1), match.group(2)
            args = self._split_args(inner)
            if name == "IF":
                cond = self._eval(sheet, args[0])
                return self._eval(sheet, args[1] if cond else args[2])
            if name == "OR":
                return any(self._eval(sheet, arg) for arg in args)
            if name == "ROUND":
                return round(float(self._eval(sheet, args[0])), int(self._eval(sheet, args[1])))
            if name == "SUM":
                total = 0.0
                for arg in args:
                    if ":" in arg:
                        total += sum(float(v) for v in self._range(sheet, arg) if isinstance(v, (int, float)))
                    else:
                        v = self._eval(sheet, arg)
                        total += float(v) if isinstance(v, (int, float)) else 0.0
                return total
            if name == "COUNTIFS":
                pairs = [(args[i], args[i + 1]) for i in range(0, len(args), 2)]
                columns = [self._range(sheet, rng) for rng, _ in pairs]
                criteria = [self._eval(sheet, crit) for _, crit in pairs]
                count = 0
                for index in range(len(columns[0])):
                    if all(self._criteria(col[index], crit) for col, crit in zip(columns, criteria)):
                        count += 1
                return count
            raise ValueError(f"Unsupported function {name}")
        # comparison  X=""
        top = self._split_top(expr, "=")
        if top is not None:
            left, right = top
            lv, rv = self._eval(sheet, left), self._eval(sheet, right)
            return ("" if lv is None else lv) == ("" if rv is None else rv)
        top = self._split_top(expr, "+")
        if top is not None:
            left, right = top
            return float(self._eval(sheet, left) or 0) + float(self._eval(sheet, right) or 0)
        top = self._split_top(expr, "*")
        if top is not None:
            left, right = top
            return float(self._eval(sheet, left) or 0) * float(self._eval(sheet, right) or 0)
        if expr.startswith('"') and expr.endswith('"'):
            return expr[1:-1]
        if re.fullmatch(r"-?\d+(\.\d+)?", expr):
            return float(expr)
        if re.fullmatch(r"\$?[A-Z]+\$?\d+", expr):
            v = self.value(sheet, expr)
            return "" if v is None else v
        if "!" in expr:
            other, ref = expr.split("!", 1)
            return self.value(other.strip("'"), ref)
        raise ValueError(f"Unsupported expression {expr!r}")

    @staticmethod
    def _balanced(text: str) -> bool:
        depth, quoted = 0, False
        for char in text:
            if char == '"':
                quoted = not quoted
            elif not quoted and char == "(":
                depth += 1
            elif not quoted and char == ")":
                depth -= 1
                if depth < 0:
                    return False
        return depth == 0

    @staticmethod
    def _split_top(expr: str, op: str):
        depth, quoted = 0, False
        for index, char in enumerate(expr):
            if char == '"':
                quoted = not quoted
            elif not quoted and char == "(":
                depth += 1
            elif not quoted and char == ")":
                depth -= 1
            elif not quoted and depth == 0 and char == op and index > 0:
                return expr[:index], expr[index + 1 :]
        return None


def _make_evaluator(data: bytes):
    """Prefer pycel (requirements-dev.txt) when installed; else the minimal evaluator."""
    try:
        from pycel import ExcelCompiler
    except ImportError:
        evaluator = WorkbookEvaluator(load_workbook(io.BytesIO(data)))
        evaluator.engine = "builtin (pycel not installed)"
        return evaluator
    import tempfile

    handle = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    handle.write(data)
    handle.close()
    compiler = ExcelCompiler(filename=handle.name)

    class _Pycel:
        engine = "pycel"

        def value(self, sheet, ref):
            return compiler.evaluate(f"{sheet}!{ref.replace('$', '')}")

    return _Pycel()


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------
class Day3AcceptanceDriver:
    def __init__(
        self,
        testcase,
        pdf_path: Path,
        *,
        title: str | None = None,
        rate: str = "125000.00",
        missing: dict | None = None,
    ):
        """``missing``: optional ``{"point": [x, y], "subtype": str, "tag": str,
        "half": float, "note": str}`` placing step 8's manual occurrence on a
        real opening the detectors missed (normalised, unrotated, y from
        bottom). Without it the occurrence copies the selected row's
        tag/subtype and is placed on an empty spot of the analysed region."""
        self.missing = missing
        self.tc = testcase
        self.client = testcase.client
        self.pdf = Path(pdf_path)
        self.title = title or self.pdf.stem
        self.rate = rate
        self.results: dict = {"file": self.pdf.name, "checks": [], "steps": {}}

    # -- recording -------------------------------------------------------
    def check(self, step: str, name: str, passed: bool, detail=None) -> bool:
        self.results["checks"].append(
            {"step": step, "name": name, "passed": bool(passed), "detail": detail}
        )
        return bool(passed)

    def step(self, key: str) -> dict:
        return self.results["steps"].setdefault(key, {})

    # -- http ------------------------------------------------------------
    def get(self, path: str):
        return self.client.get(path)

    def post(self, path: str, payload: dict | None = None):
        return self.client.post(path, data=json.dumps(payload or {}), content_type="application/json")

    def patch(self, path: str, payload: dict):
        return self.client.patch(path, data=json.dumps(payload), content_type="application/json")

    def ok(self, response, step: str, name: str):
        passed = response.status_code == 200
        if not passed or step != "read":
            self.check(step, name, passed, None if passed else f"{response.status_code}: {response.content[:400]!r}")
        if not passed:
            raise AcceptanceAbort(f"{step} {name}: HTTP {response.status_code} {response.content[:400]!r}")
        return response.json()

    # -- read helpers ----------------------------------------------------
    def boq(self) -> dict:
        return self.ok(self.get(f"/api/projects/{self.project_id}/boq"), "read", "GET boq")

    def items(self) -> dict[str, dict]:
        return {item["id"]: item for section in self.boq()["sections"] for item in section["items"]}

    def item_quantities(self) -> dict[str, str]:
        return {item_id: item["effective_quantity"] for item_id, item in self.items().items()}

    def entities(self) -> list[dict]:
        return self.ok(self.get(f"/api/projects/{self.project_id}/entities"), "read", "GET entities")

    def breakdown(self, item_id: str) -> dict:
        return self.ok(self.get(f"/api/boq/items/{item_id}/breakdown"), "read", "GET breakdown")

    def types(self) -> dict[str, dict]:
        """System door/window types keyed "D"/"W" (seeded as D01/W01 or D/W)."""
        rows = self.ok(self.get("/api/entity-types"), "read", "GET types")
        out: dict[str, dict] = {}
        for key, category in (("D", "door"), ("W", "window")):
            matches = [r for r in rows if r.get("category") == category]
            matches.sort(key=lambda r: (r["code"] not in (key, key + "01"), not r.get("is_system"), r["code"]))
            if matches:
                out[key] = matches[0]
        return out

    def run_until_terminal(self, config: dict, step: str) -> tuple[dict, float, int]:
        response = self.post(f"/api/projects/{self.project_id}/analysis/runs", config)
        run = self.ok(response, step, "start analysis run")
        started = time.perf_counter()
        payload, advances = run, 0
        for _ in range(60):
            payload = self.ok(self.post(f"/api/analysis/runs/{run['id']}/advance"), step, "advance run")
            advances += 1
            if payload["status"] in TERMINAL:
                break
        wall = time.perf_counter() - started
        detail = self.ok(self.get(f"/api/analysis/runs/{run['id']}"), step, "GET run detail")
        return detail, wall, advances

    # -- the sequence ------------------------------------------------------
    def run(self) -> dict:
        try:
            self._run()
        except AcceptanceAbort as exc:
            self.results["aborted"] = str(exc)
        self.results["passed"] = all(row["passed"] for row in self.results["checks"]) and not self.results.get("aborted")
        self.results["failed_checks"] = [row for row in self.results["checks"] if not row["passed"]]
        return self.results

    def _run(self):
        tc = self.tc
        # 1. Upload ------------------------------------------------------------
        project = self.ok(self.post("/api/projects", {"name": f"Acceptance {self.title}", "location": "Acceptance"}), "1", "create project")
        self.project_id = project["id"]
        with self.pdf.open("rb") as handle:
            drawing = self.ok(
                self.client.post(
                    f"/api/projects/{self.project_id}/drawings", {"file": handle, "title": self.title}
                ),
                "1",
                "multipart upload",
            )
        sheets = drawing["sheets"]
        s1 = self.step("1_upload")
        s1.update(
            drawing_id=drawing["id"],
            page_count=drawing["page_count"],
            sheets=[
                {"id": s["id"], "page": s["page_number"], "width_pt": s.get("width_pt"), "height_pt": s.get("height_pt"), "rotation": s.get("rotation")}
                for s in sheets
            ],
        )
        options = self.ok(self.get(f"/api/projects/{self.project_id}/analysis/options"), "1", "analysis options")
        s1["regions_per_sheet"] = {
            row["id"]: {"count": len(row.get("regions") or []), "error": row.get("regions_error") or "", "regions": row.get("regions")}
            for row in options["sheets"]
        }
        s1["detectors"] = [
            {"key": d["key"], "available": d["available"], "reason": d.get("unavailable_reason", "")}
            for d in options["detectors"]
        ]
        s1["ai"] = options.get("ai")
        sheet_ids = [s["id"] for s in sheets]

        # 1b. Grids: detect original grids; generate a REF reference grid when
        # none is accepted, so every occurrence can carry a grid reference.
        grids = []
        for sid in sheet_ids:
            entry = {"sheet_id": sid}
            resp = self.post(f"/api/sheets/{sid}/grids/detect", {})
            entry["detect_status"] = resp.status_code
            if resp.status_code == 200:
                data = resp.json()
                systems = data.get("systems") or []
                entry["detected_systems"] = len(systems)
                entry["detected_axes"] = sum(len(sys.get("axes") or []) for sys in systems)
                entry["accepted_systems"] = sum(1 for sys in systems if sys.get("status") in ("accepted", "confirmed"))
            if not entry.get("accepted_systems"):
                resp = self.post(f"/api/sheets/{sid}/reference-grids", {})
                entry["reference_grid_status"] = resp.status_code
                if resp.status_code == 200:
                    entry["reference_grid_systems_generated"] = len(resp.json().get("generated") or [])
                else:
                    entry["reference_grid_error"] = resp.content[:300].decode(errors="replace")
            grids.append(entry)
        s1["grids"] = grids

        # 2/3. Analyse with auto_apply=true, generate_boq=false ------------------
        config = {
            "sheet_ids": sheet_ids,
            "categories": ["door", "window"],
            "detectors": DETECTORS,
            "auto_apply": True,
            "generate_boq": False,
            "ai_assisted": False,
        }
        detail, wall, advances = self.run_until_terminal(config, "2")
        s2 = self.step("2_analysis")
        s2.update(
            config=config,
            run_id=detail["id"],
            status=detail["status"],
            advance_calls=advances,
            wall_clock_s=round(wall, 3),
            timings=detail["summary"].get("timings"),
            progress=detail["progress"],
            region_count=detail.get("region_count"),
            regions=[{"sheet_id": r["sheet_id"], "bbox": r["bbox"], "source": r["source"]} for r in detail["regions"]],
            summary_by_kind=detail["summary"].get("by_kind"),
            ai=detail["summary"].get("ai"),
        )
        self.check("2", "first run terminal status is completed", detail["status"] == "completed", detail["status"])
        changes = detail["changes"]
        by_category = Counter(c["category"] for c in changes)
        by_subtype = Counter(f"{c['category']}/{c['subtype'] or 'unknown'}" for c in changes)
        by_detector = Counter()
        support = Counter()
        for c in changes:
            cand = c["candidate"] or {}
            constituents = (cand.get("supporting_evidence") or {}).get("constituents") or []
            keys = sorted({str(m.get("detector_key")) for m in constituents if isinstance(m, dict) and m.get("detector_key")})
            if not keys:
                keys = [str(cand.get("detector_key") or "?")]
            for key in keys:
                by_detector[key] += 1
            support["+".join(keys)] += 1
        scores = sorted(float(c["score"] or 0) for c in changes)
        s3 = self.step("3_detection")
        s3.update(
            candidates_total=len(changes),
            candidates_per_sheet={sid: p.get("candidates") for sid, p in detail["progress"]["sheets"].items()},
            detection_duration_per_sheet_s={sid: p.get("duration_s") for sid, p in detail["progress"]["sheets"].items()},
            by_category=dict(by_category),
            by_subtype=dict(by_subtype),
            by_detector_support=dict(by_detector),
            by_detector_combination=dict(support),
            score_min=scores[0] if scores else None,
            score_median=scores[len(scores) // 2] if scores else None,
            score_max=scores[-1] if scores else None,
            tags_found=sorted({t for c in changes for t in ((c["candidate"] or {}).get("associated_text") or []) if isinstance(t, str)})[:40],
            change_kinds=dict(Counter(c["kind"] for c in changes)),
            applied=sum(1 for c in changes if c["status"] == "applied"),
            candidates=[
                {
                    "change_id": c["id"],
                    "entity_id": c["entity_id"],
                    "category": c["category"],
                    "subtype": c["subtype"],
                    "score": c["score"],
                    "bbox": c["bbox"],
                    "method": (c["candidate"] or {}).get("detection_method"),
                    "detectors": sorted({str(m.get("detector_key")) for m in ((c["candidate"] or {}).get("supporting_evidence") or {}).get("constituents") or [] if isinstance(m, dict) and m.get("detector_key")}) or [str((c["candidate"] or {}).get("detector_key") or "?")],
                }
                for c in changes
            ],
        )
        self.check("3", "doors detected", by_category.get("door", 0) > 0, dict(by_category))
        self.check("3", "windows detected", by_category.get("window", 0) > 0, dict(by_category))
        self.check("3", "all first-run changes are new and auto-applied", all(c["kind"] == "new" and c["status"] == "applied" for c in changes), dict(Counter(f"{c['kind']}/{c['status']}" for c in changes)) if changes else {})
        entities = self.entities()
        self.check("3", "entities created == applied new changes", len(entities) == s3["applied"], {"entities": len(entities), "applied": s3["applied"]})

        # 4. Generate the draft bill -----------------------------------------
        t0 = time.perf_counter()
        gen = self.ok(self.post(f"/api/projects/{self.project_id}/boq/generate", {}), "4", "POST boq/generate")
        gen_s = time.perf_counter() - t0
        # Price every generated row so amounts and totals are exercised.
        for item_id in list(self.items()):
            self.ok(self.patch(f"/api/items/{item_id}", {"rate": self.rate}), "4", "set rate")
        boq = self.boq()
        s4 = self.step("4_bill")
        s4.update(
            generate_response={k: (len(v) if isinstance(v, list) else v) for k, v in gen.items()},
            duration_s=round(gen_s, 3),
            rate_applied_to_every_row=self.rate,
            sections=[
                {
                    "code": sec["code"],
                    "title": sec["title"],
                    "generated_category": sec["generated_category"],
                    "rows": [
                        {
                            "id": it["id"],
                            "code": it["code"],
                            "description": it["description"],
                            "group_key": it["group_key"],
                            "linked_count": it["linked_count"],
                            "effective_quantity": it["effective_quantity"],
                            "amount": it["amount"],
                            "flags": it["flags"],
                        }
                        for it in sec["items"]
                    ],
                    "subtotal": sec["subtotal"],
                }
                for sec in boq["sections"]
            ],
            total=boq["total"],
        )
        rows = [it for sec in boq["sections"] for it in sec["items"]]
        s4["rows_total"] = len(rows)
        s4["quantity_total"] = str(sum((_dec(it["effective_quantity"]) for it in rows), Decimal("0")))
        self.check("4", "bill rows generated", len(rows) > 0, len(rows))
        linked = sum(it["linked_count"] for it in rows)
        self.check("4", "every non-rejected detected occurrence is on a row", linked == len(entities), {"linked": linked, "entities": len(entities)})
        self.check("4", "rates stay blank until supplied (rate set explicitly by this run)", all(it["rate"] == self.rate for it in rows))

        # 5. Select a bill item ----------------------------------------------
        door_rows = [it for sec in boq["sections"] if sec["generated_category"] == "door" for it in sec["items"]]
        candidates_rows = door_rows or rows
        selected = max(candidates_rows, key=lambda it: (it["linked_count"], it["code"]))
        item_id = selected["id"]
        self.step("5_select").update(member_entity_ids=[o["id"] for o in self.breakdown(item_id)["occurrences"]], item_id=item_id, code=selected["code"], description=selected["description"], group_key=selected["group_key"], linked_count=selected["linked_count"], effective_quantity=selected["effective_quantity"])
        self.check("5", "selected row has >= 3 occurrences (needed for reject + reclassify)", selected["linked_count"] >= 3, selected["linked_count"])

        # 6. Highlight == breakdown == linked non-rejected entities -----------
        self._verify_breakdown(item_id, "6")

        # 7. Reject one detection --------------------------------------------
        bd = self.breakdown(item_id)
        occ = sorted(bd["occurrences"], key=lambda o: (o["confidence"] or 0, o["id"]))
        reject = occ[0]
        before = _dec(self.items()[item_id]["effective_quantity"])
        resp = self.ok(self.post(f"/api/entities/{reject['id']}/reject", {"reason": "Acceptance: lowest-score detection treated as incorrect"}), "7", "reject")
        after = _dec(self.items()[item_id]["effective_quantity"])
        bd = self.breakdown(item_id)
        s7 = self.step("7_reject")
        s7.update(entity_id=reject["id"], confidence=reject["confidence"], subtype=reject["subtype"], bbox=reject["bbox"], quantity_before=str(before), quantity_after=str(after), affected_item_ids=resp["affected_item_ids"], rejected_candidates=[o["id"] for o in bd["rejected_candidates"]])
        self.check("7", "quantity decreases by 1", after == before - 1, {"before": str(before), "after": str(after)})
        self.check("7", "affected_item_ids includes selected row", item_id in resp["affected_item_ids"], resp["affected_item_ids"])
        self.check("7", "rejected occurrence appears in rejected_candidates", reject["id"] in s7["rejected_candidates"])
        self.check("7", "rejected occurrence keeps its bill link (evidence)", reject["id"] not in {o["id"] for o in bd["occurrences"]} and any(o["boq_item_id"] == item_id for o in bd["rejected_candidates"]))
        self._verify_breakdown(item_id, "7")

        # 8. Add a missing manual verified entity ----------------------------
        types = self.types()
        door_type = types["D"]
        template = bd["occurrences"][0]
        sheet_id = template["sheet_id"]
        missing = self.missing or {}
        point = list(missing.get("point") or self._empty_point(sheet_id, detail))
        half = float(missing.get("half", 0.004))
        payload = {
            "entity_type_id": door_type["id"],
            "x": point[0],
            "y": point[1],
            "bbox": [point[0] - half, point[1] - half, point[0] + half, point[1] + half],
            "verification": "verified",
            "source": "manual",
            "tag": missing.get("tag", template["tag"] or ""),
            "subtype": missing.get("subtype", template["subtype"] or ""),
            "notes": missing.get("note", "Acceptance: missing opening added by QS"),
        }
        expected_key = f"door|{payload['tag'] or 'untagged'}|{payload['subtype'] or 'unknown'}|"
        before_items = self.items()
        target_row = next((it for it in before_items.values() if it["group_key"] == expected_key), None)
        before = _dec(target_row["effective_quantity"]) if target_row else Decimal("0")
        created = self.ok(self.post(f"/api/sheets/{sheet_id}/entities", payload), "8", "add missing entity")
        self.manual_item_id = created.get("boq_item_id")
        after_items = self.items()
        after = _dec((after_items.get(self.manual_item_id) or {}).get("effective_quantity"))
        s8 = self.step("8_add_missing")
        s8.update(expected_group_key=expected_key, row_code=(after_items.get(self.manual_item_id) or {}).get("code"), subtype=payload["subtype"], note=payload["notes"], entity_id=created["id"], sheet_id=sheet_id, point=point, boq_item_id=created.get("boq_item_id"), boq_assignment=created.get("boq_assignment"), verification=created.get("verification"), quantity_before=str(before), quantity_after=str(after), affected_item_ids=created.get("affected_item_ids"))
        self.manual_id = created["id"]
        self.check("8", "manual entity auto-placed on the row with its group key", (after_items.get(self.manual_item_id) or {}).get("group_key") == expected_key, (after_items.get(self.manual_item_id) or {}).get("group_key"))
        self.check("8", "affected_item_ids includes that row", self.manual_item_id in (created.get("affected_item_ids") or []), created.get("affected_item_ids"))
        self.check("8", "quantity increases by 1", after == before + 1, {"before": str(before), "after": str(after)})
        self.check("8", "manual entity is verified", created.get("verification") == "verified")
        self._verify_breakdown(self.manual_item_id, "8")

        # 9. Reclassify door -> window ---------------------------------------
        bd = self.breakdown(item_id)
        target = next(o for o in sorted(bd["occurrences"], key=lambda o: (o["confidence"] or 0, o["id"])) if o["source"] == "detected" and o["verification"] == "unverified")
        before_items = self.item_quantities()
        resp = self.ok(self.patch(f"/api/entities/{target['id']}", {"entity_type_id": types["W"]["id"]}), "9", "reclassify door->window")
        after_items = self.item_quantities()
        new_item_id = resp.get("boq_item_id")
        changed = {k: {"before": before_items.get(k), "after": after_items.get(k)} for k in set(before_items) | set(after_items) if before_items.get(k) != after_items.get(k)}
        s9 = self.step("9_reclassify")
        s9.update(entity_id=target["id"], from_type="D", to_type="W", new_boq_item_id=new_item_id, new_row_code=(self.items().get(new_item_id) or {}).get("code"), new_row_group_key=(self.items().get(new_item_id) or {}).get("group_key"), affected_item_ids=resp.get("affected_item_ids"), rows_changed=changed)
        self.reclassified_id = target["id"]
        self.check("9", "entity moved off the door row", new_item_id and new_item_id != item_id, new_item_id)
        self.check("9", "door row quantity decreased by 1", _dec(after_items[item_id]) == _dec(before_items[item_id]) - 1, changed.get(item_id))
        self.check("9", "window row quantity increased by 1", new_item_id in after_items and _dec(after_items[new_item_id]) == _dec(before_items.get(new_item_id) or 0) + 1, changed.get(new_item_id))
        self.check("9", "affected_item_ids covers both rows", {item_id, new_item_id} <= set(resp.get("affected_item_ids") or []), resp.get("affected_item_ids"))
        self._verify_breakdown(item_id, "9")
        if new_item_id:
            self._verify_breakdown(new_item_id, "9")

        # Confirm one detected occurrence so the re-run can show kept_manual.
        bd = self.breakdown(item_id)
        confirm = next(o for o in bd["occurrences"] if o["source"] == "detected" and o["verification"] == "unverified")
        resp = self.ok(self.post(f"/api/entities/{confirm['id']}/confirm"), "9", "confirm one detection")
        self.confirmed_id = confirm["id"]
        self.step("9_reclassify")["confirmed_entity_id"] = confirm["id"]

        # 10. Re-run on the same sheets --------------------------------------
        pre_quantities = self.item_quantities()
        pre_entities = {e["id"]: e for e in self.entities()}
        detail2, wall2, advances2 = self.run_until_terminal(config, "10")
        changes2 = detail2["changes"]
        kinds2 = Counter(c["kind"] for c in changes2)
        by_entity = {}
        for c in changes2:
            if c["entity_id"]:
                by_entity.setdefault(c["entity_id"], []).append(c["kind"])
        s10 = self.step("10_rerun")
        s10.update(run_id=detail2["id"], status=detail2["status"], previous_run_id=detail2.get("previous_run_id"), wall_clock_s=round(wall2, 3), advance_calls=advances2, timings=detail2["summary"].get("timings"), change_kinds=dict(kinds2), candidates_total=len(changes2), rejected_entity_kinds=by_entity.get(reject["id"]), manual_entity_kinds=by_entity.get(self.manual_id), reclassified_entity_kinds=by_entity.get(self.reclassified_id), confirmed_entity_kinds=by_entity.get(self.confirmed_id))
        self.check("10", "re-run stops at awaiting_review", detail2["status"] == "awaiting_review", detail2["status"])
        self.check("10", "no duplicate new changes", kinds2.get("new", 0) == 0, dict(kinds2))
        self.check("10", "rejected occurrence -> suppressed_rejected", "suppressed_rejected" in (by_entity.get(reject["id"]) or []), by_entity.get(reject["id"]))
        self.check("10", "confirmed occurrence -> kept_manual", "kept_manual" in (by_entity.get(self.confirmed_id) or []), by_entity.get(self.confirmed_id))
        self.check("10", "reclassified occurrence -> class_change (proposal only)", "class_change" in (by_entity.get(self.reclassified_id) or []), by_entity.get(self.reclassified_id))
        self.check("10", "manual occurrence never proposed missing", "missing" not in (by_entity.get(self.manual_id) or []), by_entity.get(self.manual_id))
        self.check("10", "no missing proposals for deterministic re-run", kinds2.get("missing", 0) == 0, dict(kinds2))
        self.check("10", "candidate count identical to first run", len(changes2) == len(changes), {"first": len(changes), "second": len(changes2)})
        applied = self.ok(self.post(f"/api/analysis/runs/{detail2['id']}/apply", {"kinds": ["new", "missing"], "generate_boq": True}), "10", "apply recommended")
        post_quantities = self.item_quantities()
        post_entities = {e["id"]: e for e in self.entities()}
        s10["apply"] = {"applied_change_ids": len(applied["applied_change_ids"]), "skipped": len(applied["skipped"]), "bill_impact": {k: (len(v) if isinstance(v, list) else v) for k, v in (applied.get("bill_impact") or {}).items()}, "affected_item_ids": applied.get("affected_item_ids"), "run_status_after": applied["run"]["status"]}
        self.check("10", "quantities unchanged after applying recommended changes", pre_quantities == post_quantities, {k: (pre_quantities.get(k), post_quantities.get(k)) for k in set(pre_quantities) | set(post_quantities) if pre_quantities.get(k) != post_quantities.get(k)})
        self.check("10", "entity count unchanged", len(pre_entities) == len(post_entities), {"before": len(pre_entities), "after": len(post_entities)})
        self.check("10", "rejected kept rejected", post_entities[reject["id"]]["verification"] == "rejected")
        self.check("10", "manual kept verified on its row", post_entities[self.manual_id]["verification"] == "verified" and post_entities[self.manual_id]["boq_item_id"] == self.manual_item_id)
        self.check("10", "reclassification preserved", post_entities[self.reclassified_id]["entity_type_id"] == types["W"]["id"] and post_entities[self.reclassified_id]["boq_item_id"] == new_item_id)
        self.check("10", "confirmation preserved", post_entities[self.confirmed_id]["verification"] == "verified")

        # 11. Draft export ----------------------------------------------------
        self._verify_export("draft", "11")

        # 12. Reviewed export -------------------------------------------------
        s12 = self.step("12_reviewed_export")
        resp = self.get(f"/api/projects/{self.project_id}/export.xlsx?mode=reviewed")
        s12["first_attempt_status"] = resp.status_code
        s12["first_attempt_reasons"] = resp.json().get("reasons") if resp.status_code == 409 else None
        self.check("12", "reviewed export refused (409) while unverified remain", resp.status_code == 409, resp.status_code)
        pending = [e["id"] for e in self.entities() if e["verification"] == "unverified"]
        bulk = self.ok(self.post("/api/entities/bulk", {"entity_ids": pending, "action": "confirm"}), "12", "bulk confirm")
        s12["confirmed_count"] = bulk.get("count")
        # Day 6: rows created by later corrections (e.g. a reclassification) are
        # unpriced; a reviewed priced issue needs their rates first.
        unpriced = [i["id"] for sec in self.boq()["sections"] for i in sec["items"] if i["rate"] is None]
        s12["rows_priced_before_issue"] = len(unpriced)
        for row_id in unpriced:
            self.ok(self.patch(f"/api/items/{row_id}", {"rate": self.rate}), "12", "price new row")
        for row_id in self.items():
            self.ok(self.post(f"/api/items/{row_id}/verify"), "12", "verify row")
        resp = self.get(f"/api/projects/{self.project_id}/export.xlsx?mode=reviewed")
        s12["second_attempt_status"] = resp.status_code
        if resp.status_code == 409:
            s12["second_attempt_reasons"] = resp.json().get("reasons")
            review = self.ok(self.get(f"/api/projects/{self.project_id}/review"), "12", "review queues")
            s12["conflict_queue"] = review["queues"].get("conflicting_classifications")
        self.check("12", "reviewed export succeeds after confirming everything and verifying rows", resp.status_code == 200, s12.get("second_attempt_reasons"))
        if resp.status_code == 200:
            self._verify_export("reviewed", "12", response=resp)

    # -- step helpers ------------------------------------------------------
    def _empty_point(self, sheet_id: str, run_detail: dict) -> list[float]:
        """A point inside an analysed region far from any occurrence."""
        regions = [r["bbox"] for r in run_detail["regions"] if r["sheet_id"] == sheet_id]
        boxes = [e.get("bbox") or [e["x"], e["y"], e["x"], e["y"]] for e in self.entities() if e["sheet_id"] == sheet_id and e.get("x") is not None]
        best, best_d = None, -1.0
        for x0, y0, x1, y1 in regions:
            for i in range(1, 10):
                for j in range(1, 10):
                    x = x0 + (x1 - x0) * i / 10
                    y = y0 + (y1 - y0) * j / 10
                    d = min(
                        (max(b[0] - x, 0, x - b[2]) ** 2 + max(b[1] - y, 0, y - b[3]) ** 2) ** 0.5
                        for b in boxes
                    ) if boxes else 1.0
                    if d > best_d:
                        best, best_d = [round(x, 6), round(y, 6)], d
        return best or [0.5, 0.5]

    def _verify_breakdown(self, item_id: str, step: str) -> None:
        bd = self.breakdown(item_id)
        item = self.items()[item_id]
        db_linked = {e["id"] for e in self.entities() if e.get("boq_item_id") == item_id and e["verification"] != "rejected"}
        occ_ids = {o["id"] for o in bd["occurrences"]}
        drawing_total = sum(row["total"] for row in bd["by_drawing"])
        floor_total = sum(row["total"] for row in bd["by_floor"])
        code = item["code"]
        self.check(step, f"{code}: highlighted occurrences == linked non-rejected entities", occ_ids == db_linked, {"breakdown": len(occ_ids), "linked": len(db_linked)})
        self.check(step, f"{code}: by_drawing totals sum to linked_count", drawing_total == bd["linked_count"], {"by_drawing": drawing_total, "linked_count": bd["linked_count"]})
        self.check(step, f"{code}: by_floor totals sum to linked_count", floor_total == bd["linked_count"], {"by_floor": floor_total, "linked_count": bd["linked_count"]})
        self.check(step, f"{code}: confirmed + pending == linked_count", bd["confirmed_quantity"] + bd["pending_quantity"] == bd["linked_count"] if isinstance(bd["confirmed_quantity"], int) else _dec(bd["confirmed_quantity"]) + _dec(bd["pending_quantity"]) == _dec(bd["linked_count"]))
        self.check(step, f"{code}: effective == linked + adjustment", _dec(bd["effective_quantity"]) == _dec(bd["linked_count"]) + _dec(bd["quantity_adjustment"]) or bd["override_quantity"] is not None)
        self.check(step, f"{code}: breakdown linked_count == bill row linked_count", bd["linked_count"] == item["linked_count"], {"breakdown": bd["linked_count"], "row": item["linked_count"]})
        self.results.setdefault("breakdowns", []).append(
            {"step": step, "item": code, "linked_count": bd["linked_count"], "confirmed": bd["confirmed_quantity"], "pending": bd["pending_quantity"], "rejected": len(bd["rejected_candidates"]), "by_drawing": [{"sheet": r["sheet_label"], "total": r["total"], "confirmed": r["confirmed"], "pending": r["pending"]} for r in bd["by_drawing"]], "by_floor": bd["by_floor"], "grid_locations": len(bd["grid_locations"])}
        )

    def _verify_export(self, mode: str, step: str, response=None) -> None:
        resp = response or self.get(f"/api/projects/{self.project_id}/export.xlsx?mode={mode}")
        self.check(step, f"{mode} export HTTP 200", resp.status_code == 200, resp.status_code)
        if resp.status_code != 200:
            return
        data = b"".join(resp.streaming_content) if getattr(resp, "streaming", False) else resp.content
        wb = load_workbook(io.BytesIO(data))
        ev = _make_evaluator(data)
        out = self.step(f"{step}_export_{mode}")
        out["bytes"] = len(data)
        out["sheets"] = wb.sheetnames
        out["formula_engine"] = getattr(ev, "engine", "builtin")
        self.check(step, f"{mode}: tabs present", {"BOQ", "Breakdown", "References", "Adjustments", "History", "Issued references"} <= set(wb.sheetnames), wb.sheetnames)
        header = str(wb["BOQ"]["A1"].value)
        out["header"] = header
        self.check(step, f"{mode}: header states {mode.upper()}", mode.upper() in header, header)

        server = self.items()
        boq_ws = wb["BOQ"]
        builtin = WorkbookEvaluator(wb)
        qty_ok, amount_ok, seen, cross = [], [], set(), []
        mismatches = []
        for row in boq_ws.iter_rows(min_row=1):
            item_cell = row[18].value if len(row) > 18 else None
            if not item_cell or item_cell not in server:
                continue
            r = row[0].row
            seen.add(item_cell)
            qty = ev.value("BOQ", f"D{r}")
            amount = ev.value("BOQ", f"F{r}")
            cross.append(_dec(builtin.value("BOQ", f"D{r}")) == _dec(qty) and str(builtin.value("BOQ", f"F{r}")) in (str(amount), str(float(amount)) if amount not in ("", None) else ""))
            srv = server[item_cell]
            q_ok = _dec(qty) == _dec(srv["effective_quantity"])
            a_ok = (srv["amount"] is None and amount in ("", None)) or (srv["amount"] is not None and _dec(round(float(amount), 2)) == _dec(srv["amount"]))
            qty_ok.append(q_ok)
            amount_ok.append(a_ok)
            if not (q_ok and a_ok):
                mismatches.append({"row": r, "item": srv["code"], "xlsx_qty": qty, "server_qty": srv["effective_quantity"], "xlsx_amount": amount, "server_amount": srv["amount"]})
        out["builtin_evaluator_agrees_with_engine"] = all(cross)
        self.check(step, f"{mode}: every server row exported", seen == set(server), {"exported": len(seen), "server": len(server)})
        self.check(step, f"{mode}: quantity formulas == server effective quantities", all(qty_ok), mismatches[:5])
        self.check(step, f"{mode}: amount formulas == server amounts", all(amount_ok), mismatches[:5])
        total_row = next((row[0].row for row in boq_ws.iter_rows() if row[1].value == "TOTAL"), None)
        total = ev.value("BOQ", f"F{total_row}") if total_row else None
        server_total = self.boq()["total"]
        out["total_formula_value"] = total
        out["server_total"] = server_total
        self.check(step, f"{mode}: TOTAL formula == server total", total is not None and _dec(round(float(total), 2)) == _dec(server_total), {"xlsx": total, "server": server_total})
        sections = self.boq()["sections"]
        sub_ok = []
        for row in boq_ws.iter_rows():
            label = row[1].value
            if isinstance(label, str) and label.startswith("Subtotal — "):
                title = label[len("Subtotal — "):]
                sec = next((s for s in sections if s["title"] == title), None)
                value = ev.value("BOQ", f"F{row[0].row}")
                sub_ok.append(sec is not None and _dec(round(float(value or 0), 2)) == _dec(sec["subtotal"]))
        self.check(step, f"{mode}: section subtotals == server subtotals", sub_ok and all(sub_ok), sub_ok)

        # References / Evidence
        refs = wb["References"]
        headers = [c.value for c in refs[1]]
        col = {name: index for index, name in enumerate(headers)}
        ref_rows = [r for r in refs.iter_rows(min_row=2, values_only=True) if r[col["Entity ID"]]]
        entities = {e["id"]: e for e in self.entities()}
        linked_ids = {eid for eid, e in entities.items() if e.get("boq_item_id")}
        exported_ids = [r[col["Entity ID"]] for r in ref_rows]
        uuid_re = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
        self.check(step, f"{mode}: References rows == linked occurrences (incl. rejected evidence)", set(exported_ids) == linked_ids and len(exported_ids) == len(linked_ids), {"rows": len(exported_ids), "linked": len(linked_ids)})
        self.check(step, f"{mode}: References carry stable entity/bill/sheet UUIDs", all(uuid_re.match(str(r[col["Entity ID"]])) and uuid_re.match(str(r[col["Bill row ID"]])) and uuid_re.match(str(r[col["Sheet ID"]])) for r in ref_rows))
        self.check(step, f"{mode}: References verification matches server", all(r[col["Entity verification"]] == entities[r[col["Entity ID"]]]["verification"] for r in ref_rows))
        self.check(step, f"{mode}: References bill row matches server link", all(r[col["Bill row ID"]] == entities[r[col["Entity ID"]]]["boq_item_id"] for r in ref_rows))
        grid_counts = Counter("grid" if r[col["Grid reference"]] else "none" for r in ref_rows)
        out["references_rows"] = len(ref_rows)
        out["references_with_grid_reference"] = grid_counts.get("grid", 0)
        out["references_reference_source"] = dict(Counter(r[col["Reference source"]] for r in ref_rows))
        out["references_verification"] = dict(Counter(r[col["Entity verification"]] for r in ref_rows))
        out["references_sample"] = [
            {h: r[col[h]] for h in ("Entity ID", "Bill item", "Type", "Subtype", "Entity verification", "Grid reference", "Reference source", "Bill row ID")}
            for r in ref_rows[:3]
        ]
        if any(g.get("reference_grid_systems_generated") or g.get("accepted_systems") for g in self.results["steps"]["1_upload"].get("grids", [])):
            self.check(step, f"{mode}: References rows carry grid references", grid_counts.get("grid", 0) == len(ref_rows), dict(grid_counts))
        self.check(step, f"{mode}: every References row has a grid reference column value or explicit 'No grid reference'", all(r[col["Grid reference"]] or r[col["Reference source"]] == "No grid reference" for r in ref_rows))

        # Breakdown COUNTIFS
        bd_ws = wb["Breakdown"]
        bd_ok, bd_detail = [], []
        for row in bd_ws.iter_rows(min_row=2):
            item_uuid = row[2].value
            sheet_uuid = row[4].value
            if not item_uuid:
                continue
            r = row[0].row
            got = {k: int(ev.value("Breakdown", f"{c}{r}") or 0) for k, c in (("confirmed", "G"), ("pending", "H"), ("total", "I"), ("rejected", "J"))}
            members = [e for e in entities.values() if e.get("boq_item_id") == item_uuid and e["sheet_id"] == sheet_uuid]
            want = {
                "confirmed": sum(1 for e in members if e["verification"] == "verified"),
                "pending": sum(1 for e in members if e["verification"] == "unverified"),
                "total": sum(1 for e in members if e["verification"] != "rejected"),
                "rejected": sum(1 for e in members if e["verification"] == "rejected"),
            }
            bd_ok.append(got == want)
            if got != want:
                bd_detail.append({"row": r, "got": got, "want": want})
        out["breakdown_rows"] = len(bd_ok)
        self.check(step, f"{mode}: Breakdown COUNTIFS == server counts", bd_ok and all(bd_ok), bd_detail[:5])
        out["history_rows"] = max(0, wb["History"].max_row - 1)
        out["adjustment_rows"] = max(0, wb["Adjustments"].max_row - 1)
        self.check(step, f"{mode}: History tab has entries", out["history_rows"] > 0, out["history_rows"])
        formulas_as_text = [
            c.coordinate
            for ws in (wb["References"],)
            for row in ws.iter_rows(min_row=2)
            for c in row
            if isinstance(c.value, str) and c.value.startswith("=")
        ]
        self.check(step, f"{mode}: no formulas in References user text", not formulas_as_text, formulas_as_text[:5])


class AcceptanceAbort(Exception):
    pass


def survey_drawing(testcase, pdf_path: Path) -> dict:
    """Upload + first analysis only: candidate counts for drawing comparison."""
    driver = Day3AcceptanceDriver(testcase, pdf_path)
    out: dict = {"file": Path(pdf_path).name}
    try:
        project = driver.ok(driver.post("/api/projects", {"name": f"Survey {Path(pdf_path).stem}"}), "s", "project")
        driver.project_id = project["id"]
        with Path(pdf_path).open("rb") as handle:
            drawing = driver.ok(driver.client.post(f"/api/projects/{driver.project_id}/drawings", {"file": handle, "title": Path(pdf_path).stem}), "s", "upload")
        sheet_ids = [s["id"] for s in drawing["sheets"]]
        detail, wall, _ = driver.run_until_terminal(
            {"sheet_ids": sheet_ids, "categories": ["door", "window"], "detectors": DETECTORS, "auto_apply": True, "generate_boq": False},
            "s",
        )
        changes = detail["changes"]
        out.update(
            pages=drawing["page_count"],
            status=detail["status"],
            regions=detail.get("region_count"),
            region_sources=dict(Counter(r["source"] for r in detail["regions"])),
            candidates=len(changes),
            by_category=dict(Counter(c["category"] for c in changes)),
            by_subtype=dict(Counter(f"{c['category']}/{c['subtype'] or 'unknown'}" for c in changes)),
            wall_clock_s=round(wall, 3),
            detection_s=detail["summary"].get("timings", {}).get("detection_s"),
            sheet_errors={sid: p.get("error") for sid, p in detail["progress"]["sheets"].items() if p.get("error")},
        )
    except AcceptanceAbort as exc:
        out["error"] = str(exc)
    return out
