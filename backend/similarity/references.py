"""Grid reference text for proposed match locations (display only).

Reuses the Day 2 grid assignment so a proposed match shows the same kind of
reference an accepted occurrence will get, without creating GridReference
rows for symbols nobody has accepted yet.
"""
from __future__ import annotations

import math

from core.models import Sheet


def grid_texts(sheet: Sheet, points: list[tuple[float, float]]) -> list[str | None]:
    if not points:
        return []
    try:
        from grids.detection.assignment import assign_point, describe
        from grids.references import _labels, _live_systems, _rank, _unusable_systems
    except ImportError:  # grids app unavailable
        return [None] * len(points)
    systems = _live_systems(sheet)
    if not systems:
        return [None] * len(points)
    unusable = _unusable_systems(sheet)
    width, height = max(sheet.width_pt, 1.0), max(sheet.height_pt, 1.0)
    diagonal = math.hypot(width, height)
    texts: list[str | None] = []
    for x, y in points:
        ranked = []
        for system, geometry in systems:
            assignment = assign_point(geometry, x * width, y * height, diagonal)
            region = system.region or [0, 0, 1, 1]
            area = max((region[2] - region[0]) * (region[3] - region[1]), 0.0) if len(region) == 4 else 1.0
            ranked.append((_rank(system, assignment, unusable, area), assignment, geometry))
        ranked.sort(key=lambda row: row[0])
        _rank_key, assignment, geometry = ranked[0]
        text = describe(assignment, _labels(geometry), geometry.generated)
        if assignment.outside:
            text = f"{text} (outside grid)"
        texts.append(text)
    return texts
