"""End-to-end evaluation of grid generation and entity-to-grid assignment.

Every sheet is built with known geometry, uploaded through the HTTP API, given
a grid (original grids are detected and confirmed; grid-less sheets get a
generated reference grid), and marked with doors, windows, wall polylines and
area polygons at known positions. The expected reference of each entity is
computed independently in the plan's own coordinates from the ground-truth
lines, then compared with the primary reference the API reports.

An assignment counts as correct when the relationship class (on intersection /
on axis / in bay / outside, or along an axis for walls) and the bounding axes
in both directions match the truth exactly.

The whole run happens inside a transaction that is rolled back, with uploads
in a temporary media folder, so it never touches real projects.
"""
from __future__ import annotations

import json
import math
import random
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from django.db import transaction
from django.test import Client, override_settings

from core.models import Entity

from . import synthetic
from .detection.reference import LETTERS

SAMPLE_PDF = Path(__file__).resolve().parents[2] / "samples" / "Grandee-demo.pdf"
CLEAR = 9.0  # entities meant to be "between" axes start this far (plan units) from any axis


class _Rollback(Exception):
    pass


@dataclass
class TruthSheet:
    name: str
    pdf: bytes
    page: int
    width: float
    height: float
    origin: tuple[float, float]
    angle: float
    scale: float
    xs: list[float]  # local positions of lines of constant x (the "across" family)
    ys: list[float]
    x_labels: list[str]
    y_labels: list[str]
    has_grid: bool
    floor: str = "Ground Floor"
    seed: int = 0

    def to_page(self, x: float, y: float) -> tuple[float, float]:
        c, s = math.cos(math.radians(self.angle)), math.sin(math.radians(self.angle))
        x, y = x * self.scale, y * self.scale
        return (self.origin[0] + c * x - s * y, self.origin[1] + s * x + c * y)

    def tolerances(self) -> tuple[float, float]:
        """On-axis and wall-alignment tolerances in plan units (the documented rule)."""
        diag = math.hypot(self.width, self.height)
        return max(2.0, 0.0025 * diag) / self.scale, max(3.0, 0.004 * diag) / self.scale

    def norm(self, x: float, y: float) -> list[float]:
        px, py = self.to_page(x, y)
        return [round(px / self.width, 6), round(py / self.height, 6)]


@dataclass
class Placement:
    code: str  # D01 | W01 | WALL | AREA
    points: list[tuple[float, float]]  # local plan coordinates
    intent: str
    expected: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Sheets
# ---------------------------------------------------------------------------
def _labels_numeric(n):
    return [str(i + 1) for i in range(n)]


def _building_lines(xs, ys):
    """Wall centrelines drawn by synthetic.draw_building: outer + alternate interior."""
    return sorted({xs[0], xs[-1], *xs[1:-1:2]}), sorted({ys[0], ys[-1], *ys[1:-1:2]})


def grid_sheet(seed: int, angle: float = 0.0, scale: float = 1.0) -> TruthSheet:
    rng = random.Random(seed)
    canvas = synthetic.Canvas(*synthetic.A3)
    synthetic.draw_title_block(canvas)
    nx, ny = rng.randint(5, 6), rng.randint(4, 5)
    xs = [0.0]
    for _ in range(nx - 1):
        xs.append(xs[-1] + rng.choice([72, 84, 96, 108, 120]))
    ys = [0.0]
    for _ in range(ny - 1):
        ys.append(ys[-1] + rng.choice([72, 84, 96, 108]))
    x_labels = LETTERS[:nx]
    y_labels = _labels_numeric(ny)
    spec = synthetic.GridSpec(xs=xs, ys=ys, x_labels=x_labels, y_labels=y_labels)
    ox, oy = (150, 190) if angle == 0 else (380, 140)
    plan = synthetic.Plan(canvas, ox, oy, angle, scale)
    synthetic.draw_grid(plan, spec)
    synthetic.draw_building(plan, xs, ys, rng)
    synthetic.draw_dimensions(plan, xs, -60)
    if angle == 0:
        synthetic.draw_schedule(canvas, 860, 520)
    return TruthSheet(
        f"grid-{seed}{'-rot' if angle else ''}", synthetic.write_pdf([canvas]), 1, *synthetic.A3,
        (ox, oy), angle, scale, xs, ys, x_labels, y_labels, True, seed=seed,
    )


def building_sheet(seed: int, angle: float = 0.0, wall: float = 6.0, scanned: bool = False) -> TruthSheet:
    """A plan with walls, doors, furniture, dimensions and a schedule — and no grid."""
    rng = random.Random(seed)
    canvas = synthetic.Canvas(*synthetic.A3)
    synthetic.draw_title_block(canvas, "FIRST FLOOR PLAN")
    nx, ny = rng.randint(4, 6), rng.randint(3, 5)
    xs = [0.0]
    for _ in range(nx - 1):
        xs.append(xs[-1] + rng.choice([90, 110, 130, 150]))
    ys = [0.0]
    for _ in range(ny - 1):
        ys.append(ys[-1] + rng.choice([80, 100, 120]))
    ox, oy = (170, 200) if angle == 0 else (420, 150)
    plan = synthetic.Plan(canvas, ox, oy, angle)
    synthetic.draw_building(plan, xs, ys, rng, wall=wall)
    synthetic.draw_dimensions(plan, xs, -55)
    synthetic.draw_dimensions(plan, ys, -55, horizontal=False)
    if angle == 0:
        synthetic.draw_schedule(canvas, 880, 470, 7)
        synthetic.draw_leaders(canvas, 760, 330)
    wx, wy = _building_lines(xs, ys)
    if scanned:
        canvas = synthetic.rasterise(canvas, seed=seed)
    suffix = ("-rot" if angle else "") + ("-scan" if scanned else "")
    return TruthSheet(
        f"no-grid-{seed}{suffix}", synthetic.write_pdf([canvas]), 1, *synthetic.A3,
        (ox, oy), angle, 1.0, wx, wy, [f"REF-{i + 1}" for i in range(len(wx))],
        [f"REF-{LETTERS[i]}" for i in range(len(wy))], False, floor="First Floor", seed=seed,
    )


def demo_sheet(page: int) -> TruthSheet:
    return TruthSheet(
        f"demo-p{page}", SAMPLE_PDF.read_bytes(), page, 792.0, 600.0, (0.0, 0.0), 0.0, 1.0,
        # Wall centrelines read from the PDF: page 2's plan sits 40 pt further right.
        [80.0, 360.0, 640.0] if page == 1 else [120.0, 400.0, 680.0],
        [120.0, 450.0], ["REF-1", "REF-2", "REF-3"], ["REF-A", "REF-B"], False,
        floor="Ground Floor" if page == 1 else "First Floor", seed=page,
    )


# ---------------------------------------------------------------------------
# Placements and truth
# ---------------------------------------------------------------------------
def _between(rng, lines, outside_ok=False):
    """A coordinate strictly inside a random interval, clear of every line."""
    k = rng.randrange(len(lines) - 1)
    lo, hi = lines[k] + CLEAR, lines[k + 1] - CLEAR
    return rng.uniform(lo, hi) if hi > lo else (lines[k] + lines[k + 1]) / 2


def placements(sheet: TruthSheet, rng: random.Random) -> list[Placement]:
    xs, ys = sheet.xs, sheet.ys
    out: list[Placement] = []
    # 10 doors: 6 in bays, 3 on an axis, 1 outside the grid.
    for i in range(10):
        if i < 6:
            out.append(Placement("D01", [(_between(rng, xs), _between(rng, ys))], "in bay"))
        elif i < 9:
            if rng.random() < 0.5:
                out.append(Placement("D01", [(rng.choice(xs), _between(rng, ys))], "on axis"))
            else:
                out.append(Placement("D01", [(_between(rng, xs), rng.choice(ys))], "on axis"))
        else:
            out.append(Placement("D01", [(xs[-1] + 25, _between(rng, ys))], "outside"))
    # 10 windows: on outer walls (on axis), one at a grid intersection.
    for i in range(10):
        if i == 9:
            out.append(Placement("W01", [(rng.choice(xs), rng.choice(ys))], "on intersection"))
            continue
        side = rng.choice(["x0", "x1", "y0", "y1"])
        if side in ("x0", "x1"):
            out.append(Placement("W01", [(xs[0] if side == "x0" else xs[-1], _between(rng, ys))], "on axis"))
        else:
            out.append(Placement("W01", [(_between(rng, xs), ys[0] if side == "y0" else ys[-1])], "on axis"))
    # 10 walls: 5 along axes across intervals, 2 between axes, 2 diagonal, 1 L-shaped.
    for i in range(10):
        if i < 5:
            if rng.random() < 0.5:
                a, b = sorted(rng.sample(range(len(ys)), 2))
                x = rng.choice(xs)
                out.append(Placement("WALL", [(x, ys[a]), (x, ys[b])], "along axis"))
            else:
                a, b = sorted(rng.sample(range(len(xs)), 2))
                y = rng.choice(ys)
                out.append(Placement("WALL", [(xs[a], y), (xs[b], y)], "along axis"))
        elif i < 7:
            y = _between(rng, ys)
            x0, x1 = sorted([_between(rng, xs), _between(rng, xs)])
            if x1 - x0 < 10:
                x1 = x0 + 10
            out.append(Placement("WALL", [(x0, y), (x1, y)], "between axes"))
        elif i < 9:
            for _ in range(50):
                p, q = (_between(rng, xs), _between(rng, ys)), (_between(rng, xs), _between(rng, ys))
                if abs(p[0] - q[0]) >= 20 and abs(p[1] - q[1]) >= 20:
                    break
            out.append(Placement("WALL", [p, q], "diagonal"))
        else:
            p0 = (_between(rng, xs), _between(rng, ys))
            p2 = (_between(rng, xs), _between(rng, ys))
            out.append(Placement("WALL", [p0, (p2[0], p0[1]), p2], "L-shaped"))
    # 2 areas over whole bays.
    for _ in range(2):
        a, b = sorted(rng.sample(range(len(xs)), 2))
        c, d = sorted(rng.sample(range(len(ys)), 2))
        out.append(Placement("AREA", [(xs[a], ys[c]), (xs[b], ys[c]), (xs[b], ys[d]), (xs[a], ys[d])], "area"))
    return out


def _locate(value: float, lines: list[float], tol: float) -> tuple[str, int, int]:
    nearest = min(range(len(lines)), key=lambda k: abs(value - lines[k]))
    if abs(value - lines[nearest]) <= tol:
        return ("on", nearest, nearest)
    if value < lines[0]:
        return ("outside", 0, 0)
    if value > lines[-1]:
        return ("outside", len(lines) - 1, len(lines) - 1)
    k = max(i for i, line in enumerate(lines) if line < value)
    return ("between", k, k + 1)


def expected(sheet: TruthSheet, placement: Placement) -> dict:
    """Truth in the plan frame. Letters first, then numbers (as references read)."""
    on_tol, align_tol = sheet.tolerances()
    xs_loc = [_locate(x, sheet.xs, on_tol) for x, _ in placement.points]
    ys_loc = [_locate(y, sheet.ys, on_tol) for _, y in placement.points]

    def span(locs, labels):
        return (labels[min(l[1] for l in locs)], labels[max(l[2] for l in locs)])

    x_span, y_span = span(xs_loc, sheet.x_labels), span(ys_loc, sheet.y_labels)
    aligned = None
    if placement.code == "WALL":
        px = [p[0] for p in placement.points]
        py = [p[1] for p in placement.points]
        for values, lines, labels, index in ((px, sheet.xs, sheet.x_labels, 0), (py, sheet.ys, sheet.y_labels, 1)):
            if max(values) - min(values) > 1e-6:
                continue  # not parallel to this family's axes
            k = min(range(len(lines)), key=lambda i: abs(values[0] - lines[i]))
            if abs(values[0] - lines[k]) <= align_tol:
                aligned = labels[k]
                if index == 0:
                    x_span = (labels[k], labels[k])
                else:
                    y_span = (labels[k], labels[k])
    outside = any(l[0] == "outside" for l in xs_loc + ys_loc)
    if placement.code in ("D01", "W01"):
        states = (xs_loc[0][0], ys_loc[0][0])
        relation = "outside" if outside else "on_intersection" if states == ("on", "on") else "on_axis" if "on" in states else "in_bay"
    elif placement.code == "AREA":
        relation = "covers_bays"
    else:
        relation = "along_axis" if aligned else "outside" if outside else "linear"
    letters, numbers = (x_span, y_span) if not sheet.x_labels[0][-1:].isdigit() else (y_span, x_span)
    return {
        "relation": relation,
        "letters": list(letters),
        "numbers": list(numbers),
        "aligned": aligned,
        "diagonal": placement.intent == "diagonal",
    }


def _is_letter(label: str) -> bool:
    core = label[4:] if label.upper().startswith("REF-") else label
    return core[:1].isalpha()


def actual(ref: dict | None, labels: dict[str, str]) -> dict:
    if not ref:
        return {"relation": "missing"}
    axes = ref["axes"]
    a = [labels.get(axes["a_start"], "?"), labels.get(axes["a_end"], "?")]
    b = [labels.get(axes["b_start"], "?"), labels.get(axes["b_end"], "?")] if axes["b_start"] else ["?", "?"]
    letters, numbers = (a, b) if _is_letter(a[0]) else (b, a)
    relation = ref["relation"]
    if relation in ("across_bays", "in_bay") and ref["geometry_kind"] == "linear":
        relation = "linear"
    return {
        "relation": relation,
        "letters": letters,
        "numbers": numbers,
        "aligned": labels.get(axes["aligned"]) if axes["aligned"] else None,
        "diagonal": ref["diagonal"],
    }


def correct(exp: dict, act: dict) -> bool:
    if act.get("relation") == "missing":
        return False
    for key in ("relation", "letters", "numbers", "aligned"):
        if exp[key] != act[key]:
            return False
    return exp["diagonal"] == act["diagonal"] or not exp["diagonal"]


# ---------------------------------------------------------------------------
# Running through the API
# ---------------------------------------------------------------------------
class Api:
    def __init__(self):
        self.client = Client()

    def _check(self, response, what):
        if response.status_code != 200:
            raise RuntimeError(f"{what} failed ({response.status_code}): {response.content[:300]!r}")
        return response.json()

    def get(self, path):
        return self._check(self.client.get(f"/api{path}"), path)

    def post(self, path, body=None):
        return self._check(self.client.post(f"/api{path}", data=json.dumps(body or {}), content_type="application/json"), path)

    def patch(self, path, body):
        return self._check(self.client.patch(f"/api{path}", data=json.dumps(body), content_type="application/json"), path)

    def upload(self, project_id, data, name):
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile(name, data, content_type="application/pdf")
        return self._check(self.client.post(f"/api/projects/{project_id}/drawings", {"file": upload}), "upload")


@dataclass
class SheetResult:
    name: str
    grid: str  # original | generated
    coverage: str
    generation: dict
    entities: int = 0
    correct: int = 0
    by_kind: dict = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)


def _labels(api: Api, sheet_id: str) -> dict[str, str]:
    return {a["id"]: a["label"] for s in api.get(f"/sheets/{sheet_id}/grids")["systems"] for a in s["axes"]}


def _generation_quality(sheet: TruthSheet, grids: dict) -> dict:
    """Generated axes vs the drawn wall centrelines (in plan units)."""
    found = {"across": [], "up": []}
    c, s = math.cos(math.radians(-sheet.angle)), math.sin(math.radians(-sheet.angle))
    for system in grids["systems"]:
        if system["source"] != "generated":
            continue
        for axis in system["axes"]:
            mx = (axis["start"][0] + axis["end"][0]) / 2 * sheet.width - sheet.origin[0]
            my = (axis["start"][1] + axis["end"][1]) / 2 * sheet.height - sheet.origin[1]
            lx, ly = (c * mx - s * my) / sheet.scale, (s * mx + c * my) / sheet.scale
            family = "across" if axis["label"][4:].isdigit() else "up"
            found[family].append(lx if family == "across" else ly)
    truth = {"across": sheet.xs, "up": sheet.ys}
    matched = sum(1 for fam in truth for t in truth[fam] if any(abs(t - f) <= 3.0 for f in found[fam]))
    spurious = sum(1 for fam in found for f in found[fam] if not any(abs(t - f) <= 3.0 for t in truth[fam]))
    total_truth = len(sheet.xs) + len(sheet.ys)
    return {"truth_lines": total_truth, "generated": len(found["across"]) + len(found["up"]), "matched": matched, "spurious": spurious}


def run_sheet(api: Api, project_id: str, sheet: TruthSheet, items: dict[str, str], rng: random.Random) -> tuple[SheetResult, dict]:
    drawing = api.upload(project_id, sheet.pdf, f"{sheet.name}.pdf")
    sheet_row = drawing["sheets"][sheet.page - 1]
    sid = sheet_row["id"]
    api.patch(f"/sheets/{sid}", {"sheet_number": sheet.name.upper()[:12], "floor": sheet.floor})
    if sheet.has_grid:
        detected = api.post(f"/sheets/{sid}/grids/detect")
        for system in detected["systems"]:
            api.post(f"/grid-systems/{system['id']}/confirm")
    coverage = api.get(f"/sheets/{sid}/grid-coverage")["regions"]
    classes = ",".join(r["classification"] for r in coverage)
    generation: dict = {}
    if not sheet.has_grid:
        api.post(f"/sheets/{sid}/reference-grids", {"settings": None})
        generation = _generation_quality(sheet, api.get(f"/sheets/{sid}/grids"))
    types = {t["code"]: t for t in api.get("/entity-types")}
    result = SheetResult(sheet.name, "original" if sheet.has_grid else "generated", classes, generation)
    created: list[tuple[str, Placement]] = []
    for index, placement in enumerate(placements(sheet, rng)):
        body = {"entity_type_id": types[placement.code]["id"]}
        if placement.code in ("D01", "W01"):
            body["x"], body["y"] = sheet.norm(*placement.points[0])
        else:
            body["points"] = [sheet.norm(x, y) for x, y in placement.points]
        if index % 2 == 0:
            body["boq_item_id"] = items[placement.code]
        entity = api.post(f"/sheets/{sid}/entities", body)
        placement.expected = expected(sheet, placement)
        created.append((entity["id"], placement))
    check(api, sid, created, result)
    return result, {"sheet_id": sid, "created": created}


def check(api: Api, sheet_id: str, created, result: SheetResult) -> None:
    labels = _labels(api, sheet_id)
    refs = {row["entity_id"]: row for row in api.get(f"/sheets/{sheet_id}/references")["entities"]}
    result.entities = result.correct = 0
    result.by_kind = {}
    result.failures = []
    for entity_id, placement in created:
        act = actual(refs[entity_id]["primary"], labels)
        ok = correct(placement.expected, act)
        kind = result.by_kind.setdefault(placement.code, [0, 0])
        kind[0] += 1
        result.entities += 1
        if ok:
            kind[1] += 1
            result.correct += 1
        else:
            result.failures.append(
                f"{placement.code} {placement.intent}: expected {placement.expected} got {act} ({refs[entity_id]['grid_text']})"
            )


def change_grid(api: Api, sheet: TruthSheet, ctx: dict, result: SheetResult, items: dict[str, str], project_id: str) -> dict:
    """Rename one axis and move another, then re-check every entity against updated truth."""
    sid = ctx["sheet_id"]
    before_entities = {str(e.id): (e.x, e.y, json.dumps(e.points)) for e in Entity.objects.filter(sheet_id=sid)}
    before_boq = {i["id"]: (i["effective_quantity"], i["amount"]) for s in api.get(f"/projects/{project_id}/boq")["sections"] for i in s["items"]}
    systems = api.get(f"/sheets/{sid}/grids")["systems"]
    system = next(s for s in systems if (s["source"] == "generated") != sheet.has_grid)
    axes = {a["label"]: a for a in system["axes"]}
    # Rename the second across-family axis.
    rename_from = sheet.x_labels[1]
    rename_to = "REF-20" if not sheet.has_grid else "Z"
    axis = axes[rename_from]
    if axis["locked"]:
        api.patch(f"/grid-axes/{axis['id']}", {"locked": False})
    api.patch(f"/grid-axes/{axis['id']}", {"label": rename_to})
    sheet.x_labels = [rename_to if l == rename_from else l for l in sheet.x_labels]
    # Move the second up-family axis by 12 plan units (no rotation sheets only).
    moved = None
    if sheet.angle == 0 and len(sheet.ys) >= 3:
        up_axis = axes[sheet.y_labels[1]]
        if up_axis["locked"]:
            api.patch(f"/grid-axes/{up_axis['id']}", {"locked": False})
        delta = 12.0
        api.patch(f"/grid-axes/{up_axis['id']}", {"translate": [0, delta * sheet.scale / sheet.height]})
        sheet.ys = [y + delta if i == 1 else y for i, y in enumerate(sheet.ys)]
        moved = sheet.y_labels[1]
    for _, placement in ctx["created"]:
        placement.expected = expected(sheet, placement)
    check(api, sid, ctx["created"], result)
    after_entities = {str(e.id): (e.x, e.y, json.dumps(e.points)) for e in Entity.objects.filter(sheet_id=sid)}
    after_boq = {i["id"]: (i["effective_quantity"], i["amount"]) for s in api.get(f"/projects/{project_id}/boq")["sections"] for i in s["items"]}
    refs = api.get(f"/sheets/{sid}/references")["entities"]
    flagged = sum(1 for r in refs if r["status"] == "review")
    history = sum(len(api.get(f"/entities/{r['entity_id']}/references")["history"]) for r in refs)
    focus_ok = all(_focus_ok(r) for code in items for r in api.get(f"/items/{items[code]}/references")["entities"])
    versions = api.get(f"/sheets/{sid}/grid-versions")
    return {
        "renamed": f"{rename_from} → {rename_to}",
        "moved": moved,
        "coordinates_unchanged": before_entities == after_entities,
        "boq_unchanged": before_boq == after_boq,
        "flagged_for_review": flagged,
        "history_rows": history,
        "versions": len(versions),
        "focus_boxes_ok": focus_ok,
        "correct_after": result.correct,
        "entities": result.entities,
    }


def _focus_ok(row: dict) -> bool:
    """The BOQ reference opens the entity's own sheet and frames all of it."""
    points = row["points"] or [[row["x"], row["y"]]]
    x0, y0, x1, y1 = row["focus_box"]
    inside = all(x0 - 1e-9 <= p[0] <= x1 + 1e-9 and y0 - 1e-9 <= p[1] <= y1 + 1e-9 for p in points)
    return inside and Entity.objects.filter(id=row["entity_id"], sheet_id=row["sheet_id"]).exists()


def evaluate(seed: int = 2026) -> dict:
    media = tempfile.mkdtemp(prefix="grandee-eval-")
    report: dict = {}
    try:
        with override_settings(MEDIA_ROOT=media):
            try:
                with transaction.atomic():
                    report = _evaluate(seed)
                    raise _Rollback()
            except _Rollback:
                pass
    finally:
        shutil.rmtree(media, ignore_errors=True)
    return report


def _evaluate(seed: int) -> dict:
    api = Api()
    rng = random.Random(seed)
    project = api.post("/projects", {"name": "Reference evaluation"})
    section = api.post(f"/projects/{project['id']}/sections", {"title": "Evaluation"})
    items = {}
    for code in ("D01", "W01", "WALL", "AREA"):
        items[code] = api.post(f"/sections/{section['id']}/items", {"code": code, "description": code, "rate": "100"})["id"]
    sheets = [
        grid_sheet(seed + 1),
        grid_sheet(seed + 2, scale=0.85),
        grid_sheet(seed + 3, angle=25.0),
        building_sheet(seed + 4),
        building_sheet(seed + 5, wall=8.0),
        building_sheet(seed + 6, angle=15.0),
        building_sheet(seed + 7, wall=4.0),
        building_sheet(seed + 8, scanned=True),
        building_sheet(seed + 9, wall=8.0, scanned=True),
        demo_sheet(1),
        demo_sheet(2),
    ]
    results, contexts = [], []
    for sheet in sheets:
        result, ctx = run_sheet(api, project["id"], sheet, items, rng)
        results.append(result)
        contexts.append((sheet, ctx, result))
    initial = [
        {
            "sheet": r.name,
            "grid": r.grid,
            "coverage": r.coverage,
            "generation": r.generation,
            "entities": r.entities,
            "correct": r.correct,
            "by_kind": dict(r.by_kind),
            "failures": list(r.failures),
        }
        for r in results
    ]
    changes = []
    for sheet, ctx, result in (contexts[0], contexts[3], contexts[7]):
        changes.append({"sheet": sheet.name, **change_grid(api, sheet, ctx, result, items, project["id"])})
    return {"seed": seed, "sheets": initial, "changes": changes}
