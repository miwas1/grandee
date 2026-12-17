"""Synthetic dimensioned plans with exact ground truth (Day 5 tests and evaluation).

Drawn with the existing :mod:`grids.synthetic` PDF writer. ``SCALE`` is the
drawing scale denominator: one PDF point is ``SCALE * 25.4 / 72`` mm. Every
dimension text is placed at the middle of its span, above the dimension line,
with oblique ticks and perpendicular extension lines, as CAD exports do.
"""
from __future__ import annotations

import math

from grids.synthetic import Canvas, write_pdf

PT_MM = 25.4 / 72.0


def mm_to_pt(mm: float, scale: float) -> float:
    return mm / (scale * PT_MM)


def _dim_chain(canvas: Canvas, origin, angle_deg: float, values_mm: list[float], scale: float, offset_pt: float, *, text=None, size=5.5, arrows=False, truth=None, role="chain_segment"):
    """Draw a chain of dimensions along a direction; returns span truth rows."""
    rad = math.radians(angle_deg)
    ux, uy = math.cos(rad), math.sin(rad)
    nx, ny = -uy, ux
    ox, oy = origin[0] + nx * offset_pt, origin[1] + ny * offset_pt
    positions = [0.0]
    for value in values_mm:
        positions.append(positions[-1] + mm_to_pt(value, scale))
    start = (ox - ux * 6, oy - uy * 6)
    end = (ox + ux * (positions[-1] + 6), oy + uy * (positions[-1] + 6))
    canvas.line(start[0], start[1], end[0], end[1], 0.25)
    for pos in positions:
        px, py = ox + ux * pos, oy + uy * pos
        if arrows:
            for side in (-1, 1):
                for spread in (-1, 1):
                    a = rad + side * 0 + spread * math.radians(18)
                    tip_dir = side
                    canvas.line(px, py, px + tip_dir * 3.2 * math.cos(a) , py + tip_dir * 3.2 * math.sin(a), 0.25)
        else:
            t = math.radians(angle_deg + 45)
            canvas.line(px - 2.5 * math.cos(t), py - 2.5 * math.sin(t), px + 2.5 * math.cos(t), py + 2.5 * math.sin(t), 0.4)
        # extension (witness) line, perpendicular, from the object towards the line
        sign = 1.0 if offset_pt >= 0 else -1.0
        canvas.line(px - nx * (offset_pt - sign * 2), py - ny * (offset_pt - sign * 2), px + nx * sign * 3, py + ny * sign * 3, 0.2)
    rows = []
    for index, value in enumerate(values_mm):
        mid = (positions[index] + positions[index + 1]) / 2.0
        label = text[index] if text else f"{int(value)}"
        tx, ty = ox + ux * mid + nx * 4.0, oy + uy * mid + ny * 4.0
        canvas.text(tx, ty, label, size, angle=angle_deg, centre=True)
        rows.append(
            {
                "text": label,
                "value_mm": value,
                "length_pt": positions[index + 1] - positions[index],
                "angle": angle_deg % 180.0,
                "role": role if len(values_mm) > 1 else "single",
            }
        )
    if truth is not None:
        truth.extend(rows)
    return rows


def dimensioned_plan(scale: float = 100.0, *, page=(1190.0, 842.0), rotate_deg: float = 0.0, include_decoys=True, chain_override=None, overall_mm: float = 10000.0, segments=(3000.0, 4000.0, 3000.0), chain_text=None, scale_note: str | None = None) -> tuple[bytes, dict]:
    """One A3 plan: a 10 m x 6 m building with chains, overall, vertical and decoys.

    ``rotate_deg`` rotates the whole plan on the page (a rotated drawing).
    """
    canvas = Canvas(page[0], page[1])
    truth: list[dict] = []
    cx, cy = 300.0, 260.0
    rad = math.radians(rotate_deg)

    def rot(x, y):
        dx, dy = x - cx, y - cy
        return cx + dx * math.cos(rad) - dy * math.sin(rad), cy + dx * math.sin(rad) + dy * math.cos(rad)

    width_pt = mm_to_pt(overall_mm, scale)
    height_pt = mm_to_pt(6000.0, scale)
    x0, y0 = 200.0, 200.0
    corners = [rot(x0, y0), rot(x0 + width_pt, y0), rot(x0 + width_pt, y0 + height_pt), rot(x0, y0 + height_pt)]
    # Walls: heavy outline (two faces 225 mm apart).
    canvas.polyline(corners, width=0.7, closed=True)
    inner_off = mm_to_pt(225.0, scale)
    inner = [rot(x0 + inner_off, y0 + inner_off), rot(x0 + width_pt - inner_off, y0 + inner_off), rot(x0 + width_pt - inner_off, y0 + height_pt - inner_off), rot(x0 + inner_off, y0 + height_pt - inner_off)]
    canvas.polyline(inner, width=0.7, closed=True)
    # Internal walls at 3 m and 7 m.
    for along in (3000.0, 7000.0):
        x = x0 + mm_to_pt(along, scale)
        a, b = rot(x, y0 + inner_off), rot(x, y0 + height_pt - inner_off)
        canvas.line(a[0], a[1], b[0], b[1], 0.7)
    chain_values = list(chain_override or segments)
    _dim_chain(canvas, rot(x0, y0), rotate_deg, chain_values, scale, -30.0, truth=truth, text=chain_text)
    _dim_chain(canvas, rot(x0, y0), rotate_deg, [overall_mm], scale, -48.0, truth=truth, role="overall")
    truth[-1]["role"] = "overall"
    _dim_chain(canvas, rot(x0 + width_pt, y0), rotate_deg + 90.0, [2400.0, 3600.0], scale, -30.0, truth=truth)
    if include_decoys:
        # Grid bubbles with numeric labels, room numbers, levels, areas, title block.
        for i, label in enumerate(["1", "2", "3"]):
            bx, by = rot(x0 + mm_to_pt(i * 5000.0, scale), y0 + height_pt + 40)
            canvas.circle(bx, by, 7)
            canvas.text(bx, by, label, 7, centre=True)
        rx, ry = rot(x0 + mm_to_pt(1500.0, scale), y0 + mm_to_pt(3000.0, scale))
        canvas.text(rx, ry, "G.01", 6, centre=True)
        canvas.text(rx, ry - 10, "12.5 m²".replace("²", "2"), 5, centre=True)
        lx, ly = rot(x0 + mm_to_pt(5000.0, scale), y0 + mm_to_pt(3000.0, scale))
        canvas.text(lx, ly, "FFL +0.150", 5, centre=True)
        dx, dy = rot(x0 + mm_to_pt(8500.0, scale), y0 + mm_to_pt(1200.0, scale))
        canvas.text(dx, dy, "D01", 5, centre=True)
        canvas.text(dx, dy - 8, "900 x 2100", 4.5, centre=True)
        canvas.text(page[0] - 200, 60, "A-101", 8)
        canvas.text(page[0] - 200, 45, "12/03/2026", 6)
        canvas.text(page[0] - 200, 30, scale_note or f"SCALE 1:{int(scale)} @ A3", 6)
        canvas.text(page[0] - 200, 15, "ALL DIMENSIONS IN MM", 5)
    pdf = write_pdf([canvas])
    return pdf, {
        "scale": scale,
        "mm_per_pt": scale * PT_MM,
        "dimensions": truth,
        "decoys": ["1", "2", "3", "G.01", "12.5 m2", "FFL +0.150", "D01", "A-101", "12/03/2026", f"SCALE 1:{int(scale)} @ A3"],
        "size_tags": ["900 x 2100"],
        "page": page,
        "plan_box_pt": [x0, y0, x0 + width_pt, y0 + height_pt],
    }


def mixed_scale_sheet() -> tuple[bytes, dict]:
    """Two viewports on one sheet: a 1:100 plan (left) and a 1:20 detail (right)."""
    canvas = Canvas(1190.0, 842.0)
    truth = []
    _dim_chain(canvas, (120.0, 300.0), 0.0, [3000.0, 3000.0], 100.0, -20.0, truth=truth)
    _dim_chain(canvas, (120.0, 500.0), 0.0, [6000.0], 100.0, -20.0, truth=truth)
    _dim_chain(canvas, (120.0, 300.0), 90.0, [2400.0], 100.0, 20.0, truth=truth)
    _dim_chain(canvas, (700.0, 300.0), 0.0, [900.0, 900.0], 20.0, -20.0, truth=truth)
    _dim_chain(canvas, (700.0, 500.0), 0.0, [1500.0], 20.0, -20.0, truth=truth)
    _dim_chain(canvas, (700.0, 300.0), 90.0, [600.0], 20.0, 20.0, truth=truth)
    canvas.text(150, 150, "PLAN 1:100", 7)
    canvas.text(720, 150, "DETAIL 1:20", 7)
    return write_pdf([canvas]), {
        "regions": {
            "plan": [0.0, 0.0, 0.5, 1.0],
            "detail": [0.5, 0.0, 1.0, 1.0],
        },
        "mm_per_pt": {"plan": 100.0 * PT_MM, "detail": 20.0 * PT_MM},
        "dimensions": truth,
    }


def anisotropic_sheet(sx: float = 100.0, sy: float = 110.0) -> tuple[bytes, dict]:
    """A plan whose X and Y scales differ (a stretched print or bad export)."""
    canvas = Canvas(1190.0, 842.0)
    truth = []
    _dim_chain(canvas, (150.0, 200.0), 0.0, [3000.0, 4000.0], sx, -25.0, truth=truth)
    _dim_chain(canvas, (150.0, 420.0), 0.0, [5000.0], sx, -25.0, truth=truth)
    _dim_chain(canvas, (600.0, 200.0), 90.0, [3000.0, 2000.0], sy, 25.0, truth=truth)
    _dim_chain(canvas, (800.0, 200.0), 90.0, [4000.0], sy, 25.0, truth=truth)
    return write_pdf([canvas]), {"mm_per_pt_x": sx * PT_MM, "mm_per_pt_y": sy * PT_MM, "dimensions": truth}
