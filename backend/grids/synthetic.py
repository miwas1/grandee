"""Synthetic architectural sheets with known grids, for tests and evaluation.

The generator writes PDF content streams directly (standard Helvetica, no
embedded fonts, no third-party writer) so every coordinate in the ground truth
is exact. Each scenario returns ``(pdf_bytes, truth)`` where ``truth`` is::

    {"pages": [{"width": .., "height": .., "axes": [
        {"label": "A" | None, "x0": .., "y0": .., "x1": .., "y1": .., "system": 0}
    ]}]}

Coordinates are PDF points on the unrotated page. ``label=None`` means the
axis exists but the drawing gives it no label.

These drawings are deliberately busy (walls, doors, dimension strings, title
block, schedules, section markers, furniture, leaders) so the classifier is
exercised against the usual look-alikes. They are still *synthetic*: results
on them are an upper bound for real drawings, not a substitute.
"""
from __future__ import annotations

import io
import math
import random
import zlib
from dataclasses import dataclass, field

# Helvetica advance widths (per 1000 em) for the characters we draw.
_HELV = {
    **{c: 667 for c in "ABEKPSVXY"},
    **{c: 722 for c in "CDHNRUw"},
    **{c: 611 for c in "FTZ"},
    "G": 778, "I": 278, "J": 500, "L": 556, "M": 833, "O": 778, "Q": 778, "W": 944,
    **{c: 556 for c in "0123456789"},
    "'": 191, "-": 333, "/": 278, ".": 278, " ": 278, ":": 278, "x": 500, "m": 833,
    "a": 556, "e": 556, "o": 556, "r": 333, "s": 500, "t": 278, "i": 222, "n": 556,
    "l": 222, "d": 556, "c": 500, "h": 556, "u": 556, "p": 556, "g": 556, "y": 500,
    "b": 556, "f": 278, "k": 500, "v": 500, "w": 722, "j": 222, "q": 556, "z": 500,
}


def text_width(text: str, size: float) -> float:
    return sum(_HELV.get(ch, 600) for ch in text) * size / 1000.0


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _num(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".") if value != int(value) else str(int(value))


@dataclass
class Canvas:
    width: float
    height: float
    ops: list[str] = field(default_factory=list)
    image: bytes | None = None  # raw 8-bit grey pixels for scanned pages
    image_size: tuple[int, int] = (0, 0)

    # -- state ---------------------------------------------------------------
    def push(self, a=1.0, b=0.0, c=0.0, d=1.0, e=0.0, f=0.0) -> None:
        self.ops.append(f"q {_num(a)} {_num(b)} {_num(c)} {_num(d)} {_num(e)} {_num(f)} cm")

    def pop(self) -> None:
        self.ops.append("Q")

    def style(self, width: float = 0.5, dash: tuple[float, ...] = (), grey: float = 0.0) -> None:
        dash_s = "[" + " ".join(_num(v) for v in dash) + "] 0 d"
        self.ops.append(f"{_num(width)} w {dash_s} {_num(grey)} G {_num(grey)} g")

    # -- shapes --------------------------------------------------------------
    def line(self, x0, y0, x1, y1, width=0.5, dash=(), grey=0.0) -> None:
        self.style(width, dash, grey)
        self.ops.append(f"{_num(x0)} {_num(y0)} m {_num(x1)} {_num(y1)} l S")

    def polyline(self, points, width=0.5, closed=False, dash=()) -> None:
        self.style(width, dash)
        head, *rest = points
        parts = [f"{_num(head[0])} {_num(head[1])} m"] + [f"{_num(x)} {_num(y)} l" for x, y in rest]
        self.ops.append(" ".join(parts) + (" h S" if closed else " S"))

    def rect(self, x, y, w, h, width=0.5, fill=False) -> None:
        self.style(width)
        self.ops.append(f"{_num(x)} {_num(y)} {_num(w)} {_num(h)} re {'f' if fill else 'S'}")

    def circle(self, cx, cy, r, width=0.5, fill_white=True) -> None:
        k = 0.5523 * r
        path = (
            f"{_num(cx + r)} {_num(cy)} m "
            f"{_num(cx + r)} {_num(cy + k)} {_num(cx + k)} {_num(cy + r)} {_num(cx)} {_num(cy + r)} c "
            f"{_num(cx - k)} {_num(cy + r)} {_num(cx - r)} {_num(cy + k)} {_num(cx - r)} {_num(cy)} c "
            f"{_num(cx - r)} {_num(cy - k)} {_num(cx - k)} {_num(cy - r)} {_num(cx)} {_num(cy - r)} c "
            f"{_num(cx + k)} {_num(cy - r)} {_num(cx + r)} {_num(cy - k)} {_num(cx + r)} {_num(cy)} c h"
        )
        self.style(width)
        self.ops.append(f"1 g {path} {'B' if fill_white else 'S'} 0 g")

    def arc(self, cx, cy, r, start_deg, sweep_deg, width=0.35) -> None:
        """Quarter-circle-ish arc (door swing) as one Bézier."""
        a0 = math.radians(start_deg)
        a1 = math.radians(start_deg + sweep_deg)
        k = 4 / 3 * math.tan((a1 - a0) / 4) * r
        p0 = (cx + r * math.cos(a0), cy + r * math.sin(a0))
        p3 = (cx + r * math.cos(a1), cy + r * math.sin(a1))
        p1 = (p0[0] - k * math.sin(a0), p0[1] + k * math.cos(a0))
        p2 = (p3[0] + k * math.sin(a1), p3[1] - k * math.cos(a1))
        self.style(width)
        self.ops.append(
            f"{_num(p0[0])} {_num(p0[1])} m {_num(p1[0])} {_num(p1[1])} {_num(p2[0])} {_num(p2[1])} "
            f"{_num(p3[0])} {_num(p3[1])} c S"
        )

    def text(self, x, y, text, size=8.0, angle=0.0, centre=False) -> None:
        rad = math.radians(angle)
        cos, sin = math.cos(rad), math.sin(rad)
        if centre:
            w = text_width(text, size)
            cap = 0.718 * size
            x = x - cos * w / 2 + sin * cap / 2
            y = y - sin * w / 2 - cos * cap / 2
        self.ops.append(
            f"BT /F1 {_num(size)} Tf {_num(cos)} {_num(sin)} {_num(-sin)} {_num(cos)} {_num(x)} {_num(y)} Tm "
            f"({_esc(text)}) Tj ET"
        )

    def content(self) -> bytes:
        body = "\n".join(self.ops)
        if self.image is not None:
            body = f"q {_num(self.width)} 0 0 {_num(self.height)} 0 0 cm /Im1 Do Q\n" + body
        return body.encode("latin-1")


def write_pdf(pages: list[Canvas]) -> bytes:
    """Serialise canvases as a minimal, valid PDF with an xref table."""
    objects: list[bytes] = []

    def add(payload: bytes) -> int:
        objects.append(payload)
        return len(objects)

    font_id = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    pages_id = len(objects) + 1
    objects.append(b"")  # placeholder for /Pages
    page_ids = []
    for canvas in pages:
        stream = zlib.compress(canvas.content())
        content_id = add(
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream"
        )
        xobjects = b""
        if canvas.image is not None:
            w, h = canvas.image_size
            data = zlib.compress(canvas.image)
            image_id = add(
                b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray "
                b"/BitsPerComponent 8 /Filter /FlateDecode /Length %d >>\nstream\n" % (w, h, len(data))
                + data
                + b"\nendstream"
            )
            xobjects = b" /XObject << /Im1 %d 0 R >>" % image_id
        page_ids.append(
            add(
                (
                    "<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %s %s] "
                    "/Resources << /Font << /F1 %d 0 R >>" % (pages_id, _num(canvas.width), _num(canvas.height), font_id)
                ).encode()
                + xobjects
                + b" >> /Contents %d 0 R >>" % content_id
            )
        )
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode()
    catalog_id = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode())

    out = io.BytesIO()
    out.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, payload in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + payload + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


# ---------------------------------------------------------------------------
# Drawing a plan
# ---------------------------------------------------------------------------
GRID_DASH = (12.0, 3.0, 2.0, 3.0)  # centre line: long dash, gap, dot, gap


@dataclass
class GridSpec:
    """A plan's grid in *local* plan coordinates (origin = plan origin)."""

    xs: list[float]  # offsets of vertical axes
    ys: list[float]  # offsets of horizontal axes
    x_labels: list[str | None]
    y_labels: list[str | None]
    extend: float = 30.0  # how far axes run past the outermost perpendicular axis
    bubble_r: float = 7.0
    bubbles_x: str = "both"  # both | start | end | none
    bubbles_y: str = "both"
    label_shape_x: str = "circle"  # circle | rectangle
    label_shape_y: str = "circle"
    dash: tuple[float, ...] = GRID_DASH
    fragmented: bool = False  # draw axes as separate short pieces instead of a dash pattern
    gaps: dict = field(default_factory=dict)  # axis key -> (start, end) gap along the axis
    missing_bubbles: set = field(default_factory=set)  # {("x", i, "start"), ...}
    text_size: float = 8.0


class Plan:
    """Draws into a canvas through a rotation + translation."""

    def __init__(self, canvas: Canvas, ox: float, oy: float, angle: float = 0.0, scale: float = 1.0):
        self.canvas = canvas
        self.ox, self.oy, self.angle, self.scale = ox, oy, angle, scale
        rad = math.radians(angle)
        self.cos, self.sin = math.cos(rad), math.sin(rad)

    def to_page(self, x: float, y: float) -> tuple[float, float]:
        x, y = x * self.scale, y * self.scale
        return (self.ox + self.cos * x - self.sin * y, self.oy + self.sin * x + self.cos * y)

    def line(self, x0, y0, x1, y1, width=0.5, dash=()):
        a, b = self.to_page(x0, y0), self.to_page(x1, y1)
        self.canvas.line(a[0], a[1], b[0], b[1], width, tuple(d * self.scale for d in dash))

    def polyline(self, points, width=0.5, closed=False):
        self.canvas.polyline([self.to_page(x, y) for x, y in points], width, closed)

    def circle(self, x, y, r, width=0.5):
        cx, cy = self.to_page(x, y)
        self.canvas.circle(cx, cy, r * self.scale, width)

    def text(self, x, y, text, size=8.0, centre=True, angle=0.0):
        px, py = self.to_page(x, y)
        self.canvas.text(px, py, text, size * self.scale, angle=self.angle + angle, centre=centre)

    def arc(self, x, y, r, start, sweep):
        cx, cy = self.to_page(x, y)
        self.canvas.arc(cx, cy, r * self.scale, start + self.angle, sweep)

    def label_box(self, x, y, r, width=0.5):
        h = r * 0.9
        pts = [(x - r, y - h), (x + r, y - h), (x + r, y + h), (x - r, y + h)]
        self.polyline(pts, width, closed=True)


def _draw_axis(plan: Plan, a, b, spec: GridSpec, key):
    """Axis from a to b (plan coords) with optional gap and fragmentation."""
    (x0, y0), (x1, y1) = a, b
    length = math.hypot(x1 - x0, y1 - y0)
    ux, uy = (x1 - x0) / length, (y1 - y0) / length
    pieces = [(0.0, length)]
    if key in spec.gaps:
        g0, g1 = spec.gaps[key]
        pieces = [(0.0, g0), (g1, length)]
    for s0, s1 in pieces:
        if spec.fragmented:
            t = s0
            while t < s1:
                t1 = min(s1, t + 14.0)
                plan.line(x0 + ux * t, y0 + uy * t, x0 + ux * t1, y0 + uy * t1, 0.3)
                t = t1 + 4.0
        else:
            plan.line(x0 + ux * s0, y0 + uy * s0, x0 + ux * s1, y0 + uy * s1, 0.3, spec.dash)


def _bubble(plan: Plan, x, y, label, spec: GridSpec, shape: str):
    r = spec.bubble_r
    if shape == "rectangle":
        plan.label_box(x, y, r)
    else:
        plan.circle(x, y, r)
    if label:
        plan.text(x, y, label, spec.text_size)


def draw_grid(plan: Plan, spec: GridSpec, system: int = 0) -> list[dict]:
    """Draw axes and bubbles; return page-space ground truth."""
    truth = []
    ymin, ymax = min(spec.ys) - spec.extend, max(spec.ys) + spec.extend
    xmin, xmax = min(spec.xs) - spec.extend, max(spec.xs) + spec.extend
    r = spec.bubble_r
    for i, (x, label) in enumerate(zip(spec.xs, spec.x_labels)):
        _draw_axis(plan, (x, ymin), (x, ymax), spec, ("x", i))
        for end, by in (("start", ymin - r), ("end", ymax + r)):
            if spec.bubbles_x in (end, "both") and ("x", i, end) not in spec.missing_bubbles:
                _bubble(plan, x, by, label, spec, spec.label_shape_x)
        p0, p1 = plan.to_page(x, ymin), plan.to_page(x, ymax)
        truth.append({"label": label, "x0": p0[0], "y0": p0[1], "x1": p1[0], "y1": p1[1], "system": system})
    for j, (y, label) in enumerate(zip(spec.ys, spec.y_labels)):
        _draw_axis(plan, (xmin, y), (xmax, y), spec, ("y", j))
        for end, bx in (("start", xmin - r), ("end", xmax + r)):
            if spec.bubbles_y in (end, "both") and ("y", j, end) not in spec.missing_bubbles:
                _bubble(plan, bx, y, label, spec, spec.label_shape_y)
        p0, p1 = plan.to_page(xmin, y), plan.to_page(xmax, y)
        truth.append({"label": label, "x0": p0[0], "y0": p0[1], "x1": p1[0], "y1": p1[1], "system": system})
    return truth


def draw_building(plan: Plan, xs: list[float], ys: list[float], rng: random.Random, wall=6.0):
    """Walls along the outer grid lines plus some internal walls, doors, furniture."""
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    half = wall / 2
    for off in (-half, half):
        plan.polyline(
            [(x0 + off, y0 + off), (x1 - off, y0 + off), (x1 - off, y1 - off), (x0 + off, y1 - off)],
            width=0.7,
            closed=True,
        )
    # Internal walls on alternate interior grid lines, stopping short of the edge.
    for x in xs[1:-1:2]:
        for off in (-half * 0.6, half * 0.6):
            plan.line(x + off, y0 + half, x + off, y1 - half - 20, 0.6)
    for y in ys[1:-1:2]:
        for off in (-half * 0.6, half * 0.6):
            plan.line(x0 + half + 15, y + off, x1 - half, y + off, 0.6)
    # Doors: leaf + swing arc.
    for _ in range(4):
        cx = rng.uniform(x0 + 20, x1 - 40)
        cy = y0 + half
        plan.line(cx, cy, cx, cy + 22, 0.4)
        plan.arc(cx, cy, 22, 0, 90)
    # Furniture: tables and chairs inside the first bay.
    fx, fy = x0 + 18, y1 - 50
    plan.polyline([(fx, fy), (fx + 24, fy), (fx + 24, fy + 14), (fx, fy + 14)], 0.3, closed=True)
    for k in range(3):
        plan.circle(fx + 4 + k * 8, fy - 5, 2.5, 0.3)
    # Room names.
    plan.text((x0 + x1) / 2, (y0 + y1) / 2 + 9, "LIVING ROOM", 6.5)
    plan.text((x0 + x1) / 2, (y0 + y1) / 2, "12.5 m2", 5.5)


def draw_dimensions(plan: Plan, xs: list[float], y: float, horizontal=True):
    """Dimension string with ticks, extension lines and values (looks grid-like)."""
    if horizontal:
        plan.line(xs[0] - 8, y, xs[-1] + 8, y, 0.25)
        for x in xs:
            plan.line(x - 2.5, y - 2.5, x + 2.5, y + 2.5, 0.4)  # oblique tick
            plan.line(x, y - 6, x, y + 4, 0.2)  # extension line
        for a, b in zip(xs, xs[1:]):
            plan.text((a + b) / 2, y + 5, f"{int(round((b - a) * 25))}", 5.5)
    else:
        plan.line(y, xs[0] - 8, y, xs[-1] + 8, 0.25)
        for x in xs:
            plan.line(y - 2.5, x - 2.5, y + 2.5, x + 2.5, 0.4)
            plan.line(y - 6, x, y + 4, x, 0.2)
        for a, b in zip(xs, xs[1:]):
            plan.text(y - 5, (a + b) / 2, f"{int(round((b - a) * 25))}", 5.5, angle=90)


def draw_title_block(canvas: Canvas, title: str = "GROUND FLOOR PLAN"):
    w, h = canvas.width, canvas.height
    canvas.rect(18, 18, w - 36, h - 36, 1.2)  # drawing border
    tb_x = w - 18 - 170
    canvas.line(tb_x, 18, tb_x, 120, 0.8)
    canvas.line(tb_x, 120, w - 18, 120, 0.8)
    for k, yy in enumerate((40, 62, 84)):
        canvas.line(tb_x, yy, w - 18, yy, 0.4)
    canvas.text(tb_x + 8, 100, title, 8)
    canvas.text(tb_x + 8, 70, "DRAWING NO. A-101", 6)
    canvas.text(tb_x + 8, 48, "REV C   SCALE 1:100", 6)
    canvas.text(tb_x + 8, 26, "SYNTHETIC TEST SHEET", 5)


def draw_schedule(canvas: Canvas, x: float, y: float, rows: int = 6):
    """A door schedule table: a dense grid of short lines with text cells."""
    cols = [0, 40, 110, 150]
    row_h = 11
    for r in range(rows + 1):
        canvas.line(x, y + r * row_h, x + cols[-1], y + r * row_h, 0.3)
    for c in cols:
        canvas.line(x + c, y, x + c, y + rows * row_h, 0.3)
    canvas.text(x + 2, y + rows * row_h + 3, "DOOR SCHEDULE", 6)
    for r in range(rows):
        yy = y + (rows - r - 1) * row_h + 3
        canvas.text(x + 3, yy, f"D{r + 1:02d}", 5.5)
        canvas.text(x + 43, yy, "TIMBER FLUSH", 5.5)
        canvas.text(x + 113, yy, "900", 5.5)


def draw_section_marker(canvas: Canvas, x: float, y: float, label="1", sheet="A301", length=180.0):
    """Section cut: heavy line with divided circles at both ends."""
    canvas.line(x, y, x + length, y, 0.9, (18, 4, 4, 4))
    for cx in (x - 8, x + length + 8):
        canvas.circle(cx, y, 7.5, 0.5)
        canvas.line(cx - 7.5, y, cx + 7.5, y, 0.4)
        canvas.text(cx, y + 3.2, label, 5.5, centre=True)
        canvas.text(cx, y - 3.6, sheet, 3.8, centre=True)


def draw_leaders(canvas: Canvas, x: float, y: float):
    canvas.line(x, y, x + 55, y + 38, 0.3)
    canvas.line(x + 55, y + 38, x + 80, y + 38, 0.3)
    canvas.text(x + 82, y + 36, "150 BLOCKWORK", 5.5, centre=False)


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------
A3 = (1190.55, 841.89)


def _letters(n, skip_io=True):
    out = []
    code = ord("A")
    while len(out) < n:
        ch = chr(code)
        code += 1
        if skip_io and ch in "IO":
            continue
        out.append(ch)
    return out


def scenario_complete(seed: int = 1, angle: float = 0.0) -> tuple[Canvas, list[dict]]:
    rng = random.Random(seed)
    canvas = Canvas(*A3)
    draw_title_block(canvas)
    xs = [0, 96, 168, 264, 336, 456]  # nonuniform spacing
    ys = [0, 84, 192, 276, 360]
    spec = GridSpec(xs=xs, ys=ys, x_labels=_letters(6), y_labels=[str(i) for i in range(1, 6)])
    cx = 150 if angle == 0 else 330
    cy = 190 if angle == 0 else 150
    plan = Plan(canvas, cx, cy, angle)
    truth = draw_grid(plan, spec)
    draw_building(plan, xs, ys, rng)
    draw_dimensions(plan, xs, -60)
    draw_dimensions(plan, ys, -60, horizontal=False)
    draw_dimensions(plan, [xs[0], xs[-1]], -75)
    if angle == 0:
        draw_schedule(canvas, 850, 520)
        draw_section_marker(canvas, 720, 200, "1", "A301")
        draw_leaders(canvas, 700, 400)
    return canvas, truth


def scenario_partial(seed: int = 2) -> tuple[Canvas, list[dict]]:
    """Missing bubbles, an unlabelled axis, an interrupted axis, fragments,
    alphanumeric and primed labels, rectangular labels."""
    rng = random.Random(seed)
    canvas = Canvas(*A3)
    draw_title_block(canvas, "FIRST FLOOR PLAN")
    xs = [0, 110, 150, 270, 390, 470]
    ys = [0, 120, 230, 340]
    spec = GridSpec(
        xs=xs,
        ys=ys,
        x_labels=["A", "A'", "B", "C", None, "D"],
        y_labels=["1", "1A", "2", "3"],
        bubbles_x="both",
        bubbles_y="start",
        label_shape_y="rectangle",
        gaps={("x", 3): (150.0, 260.0)},
        missing_bubbles={("x", 0, "end"), ("x", 2, "start"), ("x", 4, "start"), ("x", 4, "end")},
    )
    plan = Plan(canvas, 180, 200)
    truth = draw_grid(plan, spec)
    draw_building(plan, xs, ys, rng)
    draw_dimensions(plan, xs, -58)
    # A second family drawn as separate pieces (no dash pattern), with B1/B2 labels.
    spec2 = GridSpec(
        xs=[0, 70, 160],
        ys=[0, 90],
        x_labels=["E1", "E2", "E3"],
        y_labels=["5", "6"],
        fragmented=True,
        extend=24,
    )
    plan2 = Plan(canvas, 820, 460)
    truth += draw_grid(plan2, spec2, system=1)
    draw_building(plan2, spec2.xs, spec2.ys, rng, wall=5)
    return canvas, truth


def scenario_missing_labels(seed: int = 3) -> tuple[Canvas, list[dict]]:
    """A complete set of grid lines but no bubbles or labels at all."""
    rng = random.Random(seed)
    canvas = Canvas(*A3)
    draw_title_block(canvas)
    xs = [0, 120, 240, 360, 480]
    ys = [0, 110, 220, 330]
    spec = GridSpec(xs=xs, ys=ys, x_labels=[None] * 5, y_labels=[None] * 4, bubbles_x="none", bubbles_y="none")
    plan = Plan(canvas, 180, 200)
    truth = draw_grid(plan, spec)
    draw_building(plan, xs, ys, rng)
    draw_dimensions(plan, xs, -55)
    return canvas, truth


def scenario_dimension_decoys(seed: int = 4) -> tuple[Canvas, list[dict]]:
    """No grid: long dimension strings, centre lines, a section cut, tables."""
    rng = random.Random(seed)
    canvas = Canvas(*A3)
    draw_title_block(canvas, "SITE PLAN")
    xs = [0, 140, 260, 400, 520]
    ys = [0, 150, 300]
    plan = Plan(canvas, 180, 220)
    draw_building(plan, xs, ys, rng)
    for k, yy in enumerate((-50, -70, 330, 350)):
        draw_dimensions(plan, xs if k % 2 == 0 else [xs[0], xs[-1]], yy)
    draw_dimensions(plan, ys, -60, horizontal=False)
    draw_dimensions(plan, ys, 560, horizontal=False)
    # Long centre lines (road / boundary) without bubbles, with numeric texts at ends.
    canvas.line(60, 680, 1100, 680, 0.3, GRID_DASH)
    canvas.text(52, 678, "2", 6, centre=True)
    canvas.text(1108, 678, "2", 6, centre=True)
    canvas.line(1000, 140, 1000, 760, 0.3, GRID_DASH)
    draw_section_marker(canvas, 200, 630, "2", "A302", 500)
    draw_schedule(canvas, 850, 300, 8)
    draw_leaders(canvas, 700, 520)
    return canvas, []


def scenario_multiple(seed: int = 5) -> tuple[Canvas, list[dict]]:
    """Two independent plans on one sheet, different grids and scales."""
    rng = random.Random(seed)
    canvas = Canvas(*A3)
    draw_title_block(canvas, "GROUND AND FIRST FLOOR")
    spec_a = GridSpec(xs=[0, 100, 200, 300], ys=[0, 90, 200, 290], x_labels=list("ABCD"), y_labels=list("1234"))
    plan_a = Plan(canvas, 90, 230)
    truth = draw_grid(plan_a, spec_a, 0)
    draw_building(plan_a, spec_a.xs, spec_a.ys, rng)
    draw_dimensions(plan_a, spec_a.xs, -55)
    spec_b = GridSpec(
        xs=[0, 140, 260], ys=[0, 120, 240], x_labels=list("ABC"), y_labels=list("123"), bubble_r=8.0, text_size=9
    )
    plan_b = Plan(canvas, 560, 260, 0.0, 0.85)
    truth += draw_grid(plan_b, spec_b, 1)
    draw_building(plan_b, spec_b.xs, spec_b.ys, rng)
    draw_dimensions(plan_b, spec_b.xs, -55)
    return canvas, truth


def scenario_no_grid(seed: int = 6) -> tuple[Canvas, list[dict]]:
    rng = random.Random(seed)
    canvas = Canvas(*A3)
    draw_title_block(canvas, "ROOF PLAN")
    plan = Plan(canvas, 200, 200)
    draw_building(plan, [0, 200, 400], [0, 150, 300], rng)
    draw_dimensions(plan, [0, 200, 400], -50)
    draw_schedule(canvas, 800, 450, 7)
    draw_leaders(canvas, 680, 300)
    return canvas, []


# -- scanned (raster) variants ---------------------------------------------
def rasterise(canvas: Canvas, dpi: int = 150, seed: int = 7, noise: float = 18.0, speckle: float = 0.0015) -> Canvas:
    """Render a vector canvas and return a canvas holding only a noisy scan."""
    import numpy as np
    import pypdfium2 as pdfium

    from .detection.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(write_pdf([canvas]))
        try:
            bitmap = pdf[0].render(scale=dpi / 72.0, grayscale=True)
            pixels = np.array(bitmap.to_numpy(), dtype=np.float32)
        finally:
            pdf.close()
    if pixels.ndim == 3:
        pixels = pixels[..., 0]
    rng = np.random.default_rng(seed)
    # Scanner softness, paper noise and dust.
    import cv2

    pixels = cv2.GaussianBlur(pixels, (3, 3), 0.7)
    pixels += rng.normal(0, noise, pixels.shape)
    dust = rng.random(pixels.shape) < speckle
    pixels[dust] = rng.uniform(0, 90, int(dust.sum()))
    pixels = 235 - (235 - pixels) * 0.92  # greyish paper, slightly faded ink
    pixels = np.clip(pixels, 0, 255).astype(np.uint8)
    h, w = pixels.shape
    scan = Canvas(canvas.width, canvas.height)
    scan.image = pixels.tobytes()
    scan.image_size = (w, h)
    return scan


SCENARIOS = {
    "complete": lambda: scenario_complete(),
    "partial": lambda: scenario_partial(),
    "scanned": lambda: (lambda c, t: (rasterise(c), t))(*scenario_complete(seed=11)),
    "rotated": lambda: scenario_complete(seed=12, angle=25.0),
    "missing_labels": lambda: scenario_missing_labels(),
    "dimension_decoys": lambda: scenario_dimension_decoys(),
    "multiple_plans": lambda: scenario_multiple(),
    "no_grid": lambda: scenario_no_grid(),
    "scanned_rotated": lambda: (lambda c, t: (rasterise(c, seed=9), t))(*scenario_complete(seed=13, angle=-12.0)),
}


def build(name: str) -> tuple[bytes, dict]:
    canvas, axes = SCENARIOS[name]()
    return write_pdf([canvas]), {"pages": [{"width": canvas.width, "height": canvas.height, "axes": axes}]}


# ---------------------------------------------------------------------------
# Held-out randomised sheets
# ---------------------------------------------------------------------------
SHEETS = {"A1": (2383.94, 1683.78), "A2": (1683.78, 1190.55), "A3": A3, "A4": (841.89, 595.28)}


def _label_series(kind: str, n: int, rng: random.Random) -> list[str]:
    if kind == "letters":
        return _letters(n)
    if kind == "numbers":
        start = rng.choice([1, 1, 1, 10])
        return [str(start + i) for i in range(n)]
    if kind == "alnum":
        prefix = rng.choice("ABCGM")
        return [f"{prefix}{i + 1}" for i in range(n)]
    if kind == "numalpha":
        return [f"{i + 1}{rng.choice('AB')}" if i % 3 == 2 else str(i + 1) for i in range(n)]
    return _letters(n)


def random_scenario(seed: int, scanned: bool | None = None) -> tuple[Canvas, list[dict], dict]:
    """A randomised sheet for held-out evaluation. Returns (canvas, truth, description)."""
    rng = random.Random(seed)
    size_name = rng.choice(["A1", "A2", "A3", "A3", "A4"])
    width, height = SHEETS[size_name]
    canvas = Canvas(width, height)
    draw_title_block(canvas, rng.choice(["GROUND FLOOR PLAN", "LEVEL 2 PLAN", "BASEMENT PLAN"]))
    plans = 2 if rng.random() < 0.25 else 1
    truth: list[dict] = []
    described = {"seed": seed, "sheet": size_name, "plans": []}
    usable_w = (width - 260) / plans
    for index in range(plans):
        nx = rng.randint(2, 7)
        ny = rng.randint(2, 6)
        spacing = [rng.uniform(60, 150) for _ in range(max(nx, ny))]
        xs = [0.0]
        for k in range(nx - 1):
            xs.append(xs[-1] + spacing[k])
        ys = [0.0]
        for k in range(ny - 1):
            ys.append(ys[-1] + rng.uniform(60, 150))
        bubble_r = rng.uniform(5.0, 9.5)
        extend = rng.uniform(20, 45)
        span_w = xs[-1] + 2 * (extend + 2 * bubble_r) + 40
        span_h = ys[-1] + 2 * (extend + 2 * bubble_r) + 40
        angle = rng.choice([0.0, 0.0, 0.0, rng.uniform(-35, 35)])
        rad = math.radians(abs(angle))
        rot_w = span_w * math.cos(rad) + span_h * math.sin(rad)
        rot_h = span_w * math.sin(rad) + span_h * math.cos(rad)
        scale = min(1.0, (usable_w - 40) / rot_w, (height - 200) / rot_h)
        if scale < 0.35:
            # Too many bays for this sheet: shrink the grid instead of the drawing.
            xs = xs[: max(2, len(xs) // 2)]
            ys = ys[: max(2, len(ys) // 2)]
            nx, ny = len(xs), len(ys)
            span_w = xs[-1] + 2 * (extend + 2 * bubble_r) + 40
            span_h = ys[-1] + 2 * (extend + 2 * bubble_r) + 40
            rot_w = span_w * math.cos(rad) + span_h * math.sin(rad)
            rot_h = span_w * math.sin(rad) + span_h * math.cos(rad)
            scale = min(1.0, (usable_w - 40) / rot_w, (height - 200) / rot_h)
        swap = rng.random() < 0.3
        kind_x, kind_y = ("numbers", "letters") if swap else ("letters", "numbers")
        if rng.random() < 0.2:
            kind_x = rng.choice(["alnum", "numalpha"]) if kind_x == "numbers" else kind_x
        x_labels: list[str | None] = _label_series(kind_x, nx, rng)
        y_labels: list[str | None] = _label_series(kind_y, ny, rng)
        if rng.random() < 0.15:
            k = rng.randrange(len(x_labels))
            x_labels[k] = (x_labels[k] or "A") + "'"
        style = rng.choice(["dashdot", "dashdot", "dashed", "continuous", "fragmented"])
        dash = {"dashdot": GRID_DASH, "dashed": (8.0, 4.0), "continuous": (), "fragmented": ()}[style]
        bubbles_x = rng.choice(["both", "both", "start", "end"])
        bubbles_y = rng.choice(["both", "both", "start", "end"])
        missing = set()
        unlabelled_x = set()
        if rng.random() < 0.3:
            for _ in range(rng.randint(1, 2)):
                missing.add(("x", rng.randrange(nx), rng.choice(["start", "end"])))
        if rng.random() < 0.15:
            k = rng.randrange(nx)
            x_labels[k] = None
            unlabelled_x.add(k)
            missing.update({("x", k, "start"), ("x", k, "end")})
        # An axis whose only bubbles were removed is unlabelled on the drawing.
        for k in range(nx):
            ends = {"both": ["start", "end"], "start": ["start"], "end": ["end"]}[bubbles_x]
            if x_labels[k] is not None and all(("x", k, e) in missing for e in ends):
                x_labels[k] = None
        spec = GridSpec(
            xs=xs,
            ys=ys,
            x_labels=x_labels,
            y_labels=y_labels,
            extend=extend,
            bubble_r=bubble_r,
            bubbles_x=bubbles_x,
            bubbles_y=bubbles_y,
            label_shape_x=rng.choice(["circle", "circle", "rectangle"]),
            label_shape_y=rng.choice(["circle", "circle", "rectangle"]),
            dash=dash,
            fragmented=style == "fragmented",
            missing_bubbles=missing,
            text_size=bubble_r * rng.uniform(0.95, 1.2),
        )
        # Place the plan centre in its slot.
        slot_cx = 60 + usable_w * (index + 0.5)
        slot_cy = height / 2 + 30
        cx_local, cy_local = xs[-1] / 2 * scale, ys[-1] / 2 * scale
        cos, sin = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        ox = slot_cx - (cos * cx_local - sin * cy_local)
        oy = slot_cy - (sin * cx_local + cos * cy_local)
        plan = Plan(canvas, ox, oy, angle, scale)
        truth += draw_grid(plan, spec, system=index)
        draw_building(plan, xs, ys, rng, wall=rng.uniform(4, 8))
        if rng.random() < 0.8:
            draw_dimensions(plan, xs, -extend * 0.6 - 10)
        if rng.random() < 0.5:
            draw_dimensions(plan, ys, -extend * 0.6 - 10, horizontal=False)
        described["plans"].append(
            {"axes": f"{nx}x{ny}", "angle": round(angle, 1), "style": style, "labels": f"{kind_x}/{kind_y}", "scale": round(scale, 2)}
        )
    if rng.random() < 0.5:
        draw_schedule(canvas, width - 230, height - 220, rng.randint(4, 8))
    if rng.random() < 0.4:
        draw_section_marker(canvas, 80, 70, "1", "A301", min(400.0, width * 0.3))
    is_scanned = scanned if scanned is not None else rng.random() < 0.2
    described["scanned"] = is_scanned
    if is_scanned:
        canvas = rasterise(canvas, dpi=rng.choice([150, 200]), seed=seed, noise=rng.uniform(8, 20))
    return canvas, truth, described


def build_random(seed: int, scanned: bool | None = None) -> tuple[bytes, dict, dict]:
    canvas, axes, described = random_scenario(seed, scanned)
    return write_pdf([canvas]), {"pages": [{"width": canvas.width, "height": canvas.height, "axes": axes}]}, described
