"""Synthetic architectural sheets with known door/window symbols.

Each door is a hinge, a leaf, a quarter-circle swing and short wall stubs on
both sides of the opening; each window is three parallel frame lines with end
caps in a wall gap. Symbols are placed with every rotation, mirrored, at a
second scale and as an adjacent pair, plus distractors (a leaf without a
swing, dimension bubbles) and D01/D02 tags. Ground truth boxes are normalised
against the unrotated page like every stored coordinate.
"""
from __future__ import annotations

import math

from grids.synthetic import Canvas, write_pdf

PAGE_W, PAGE_H = 1191.0, 842.0
DOOR_W = 26.0
WALL = 4.0


def _xf(point, origin, rotation, mirrored, scale):
    x, y = point
    if mirrored:
        x = -x
    x *= scale
    y *= scale
    t = math.radians(rotation)
    return (origin[0] + x * math.cos(t) - y * math.sin(t), origin[1] + x * math.sin(t) + y * math.cos(t))


def _bbox(points) -> list[float]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return [min(xs) / PAGE_W, min(ys) / PAGE_H, max(xs) / PAGE_W, max(ys) / PAGE_H]


def draw_door(canvas: Canvas, origin, rotation=0.0, mirrored=False, scale=1.0, *, swing=True, tag: str | None = None) -> dict:
    w = DOOR_W

    def line(a, b, width=0.5):
        p, q = _xf(a, origin, rotation, mirrored, scale), _xf(b, origin, rotation, mirrored, scale)
        canvas.line(p[0], p[1], q[0], q[1], width=width)

    # Wall stubs either side of the opening (double lines) and jambs.
    for x0, x1 in ((-10.0, 0.0), (w, w + 10.0)):
        line((x0, 0), (x1, 0))
        line((x0, -WALL), (x1, -WALL))
    line((0, 0), (0, -WALL))
    line((w, 0), (w, -WALL))
    # Leaf (open at 90 degrees) and swing arc centred on the hinge.
    line((0, 0), (0, w), width=0.6)
    if swing:
        steps = 12
        arc = [(w * math.cos(math.radians(90 * i / steps)), w * math.sin(math.radians(90 * i / steps))) for i in range(steps + 1)]
        for a, b in zip(arc[:-1], arc[1:]):
            line(a, b, width=0.35)
    if tag:
        tx, ty = _xf((w * 0.55, w * 0.45), origin, rotation, mirrored, scale)
        canvas.text(tx, ty, tag, size=5.0, centre=True)
    corners = [_xf(p, origin, rotation, mirrored, scale) for p in ((0, -WALL), (w, -WALL), (w, w), (0, w))]
    return {
        "category": "door" if swing else "leaf_only",
        "bbox": _bbox(corners),
        "rotation": rotation,
        "mirrored": mirrored,
        "scale": scale,
        "tag": tag or "",
    }


def draw_window(canvas: Canvas, origin, rotation=0.0, length=30.0) -> dict:
    def line(a, b, width=0.5):
        p, q = _xf(a, origin, rotation, False, 1.0), _xf(b, origin, rotation, False, 1.0)
        canvas.line(p[0], p[1], q[0], q[1], width=width)

    for x0, x1 in ((-10.0, 0.0), (length, length + 10.0)):
        line((x0, 0), (x1, 0))
        line((x0, -WALL), (x1, -WALL))
    for y in (0.0, -WALL / 2, -WALL):
        line((0, y), (length, y), width=0.4)
    line((0, 0), (0, -WALL))
    line((length, 0), (length, -WALL))
    corners = [_xf(p, origin, rotation, False, 1.0) for p in ((0, -WALL - 1), (length, -WALL - 1), (length, 1), (0, 1))]
    return {"category": "window", "bbox": _bbox(corners), "rotation": rotation, "mirrored": False, "scale": 1.0, "tag": ""}


def _room_outline(canvas: Canvas, x, y, w, h) -> None:
    canvas.rect(x, y, w, h, width=0.6)


def ground_floor() -> tuple[Canvas, list[dict]]:
    canvas = Canvas(PAGE_W, PAGE_H)
    canvas.text(60, 40, "GROUND FLOOR PLAN", size=10)
    _room_outline(canvas, 40, 60, 1100, 740)
    truth: list[dict] = []
    # Template door (D01) and its rotated / mirrored / scaled repeats.
    truth.append(draw_door(canvas, (120, 600), 0, False, tag="D01"))
    truth.append(draw_door(canvas, (260, 600), 90, False, tag="D01"))
    truth.append(draw_door(canvas, (400, 600), 180, False, tag="D01"))
    truth.append(draw_door(canvas, (540, 600), 270, False, tag="D01"))
    truth.append(draw_door(canvas, (120, 420), 0, True, tag="D01"))
    truth.append(draw_door(canvas, (260, 420), 90, True, tag="D01"))
    truth.append(draw_door(canvas, (400, 420), 0, False, 1.1, tag="D01"))
    # Two doors side by side (nearby symbols that must stay separate).
    truth.append(draw_door(canvas, (620, 420), 0, False, tag="D01"))
    truth.append(draw_door(canvas, (620 + DOOR_W + 22, 420), 0, True, tag="D01"))
    # A D02 door: same symbol, different type tag.
    truth.append(draw_door(canvas, (800, 600), 0, False, tag="D02"))
    # Windows and distractors.
    truth.append(draw_window(canvas, (120, 240), 0))
    truth.append(draw_window(canvas, (300, 240), 90))
    truth.append(draw_window(canvas, (480, 240), 0))
    truth.append(draw_window(canvas, (660, 240), 0))
    truth.append(draw_door(canvas, (900, 420), 0, False, swing=False))
    truth.append(draw_door(canvas, (1000, 420), 90, False, swing=False))
    for i, label in enumerate(["A", "B", "C"]):
        canvas.circle(900 + i * 60, 240, 9)
        canvas.text(900 + i * 60, 240, label, size=7, centre=True)
    return canvas, truth


def first_floor() -> tuple[Canvas, list[dict]]:
    canvas = Canvas(PAGE_W, PAGE_H)
    canvas.text(60, 40, "FIRST FLOOR PLAN", size=10)
    _room_outline(canvas, 40, 60, 1100, 740)
    truth = [
        draw_door(canvas, (200, 500), 0, False, tag="D01"),
        draw_door(canvas, (420, 500), 180, True, tag="D01"),
        draw_door(canvas, (640, 500), 270, False, tag="D01"),
        draw_window(canvas, (200, 300), 0),
        draw_window(canvas, (420, 300), 90),
    ]
    return canvas, truth


def build_symbol_set() -> tuple[bytes, dict[int, list[dict]]]:
    ground, ground_truth = ground_floor()
    first, first_truth = first_floor()
    return write_pdf([ground, first]), {1: ground_truth, 2: first_truth}


def doors(truth: list[dict], tag: str | None = None) -> list[dict]:
    return [t for t in truth if t["category"] == "door" and (tag is None or t["tag"] == tag)]
