"""Simple spatial hash grid for candidate filtering in PDF points."""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable


class SpatialGrid:
    def __init__(self, cell_size: float):
        self.cell_size = max(1.0, float(cell_size))
        self.cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        self.items: list[Any] = []
        self.boxes: list[list[float]] = []

    def _cells_for(self, box: list[float]) -> Iterable[tuple[int, int]]:
        x0 = int(box[0] // self.cell_size)
        x1 = int(box[2] // self.cell_size)
        y0 = int(box[1] // self.cell_size)
        y1 = int(box[3] // self.cell_size)
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                yield (cx, cy)

    def insert(self, item: Any, box: list[float]) -> int:
        index = len(self.items)
        self.items.append(item)
        self.boxes.append(list(box))
        for cell in self._cells_for(box):
            self.cells[cell].append(index)
        return index

    def query(self, box: list[float]) -> list[int]:
        found: set[int] = set()
        for cell in self._cells_for(box):
            found.update(self.cells.get(cell, ()))
        return sorted(found)

    def query_items(self, box: list[float]) -> list[Any]:
        return [self.items[index] for index in self.query(box)]
