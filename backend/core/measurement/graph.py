"""Measurement dependency graph: cycle detection and recalculation order."""
from __future__ import annotations

from collections import defaultdict, deque


class CycleError(ValueError):
    def __init__(self, cycle: list[str]):
        self.cycle = cycle
        super().__init__("Circular dependency: " + " -> ".join(cycle))


class DependencyGraph:
    """Directed graph ``dependent -> depends_on`` over measurement ids."""

    def __init__(self, edges=()):
        self.deps: dict[str, set[str]] = defaultdict(set)
        self.dependents: dict[str, set[str]] = defaultdict(set)
        for dependent, dependency in edges:
            self._add(str(dependent), str(dependency))

    def _add(self, dependent: str, dependency: str) -> None:
        self.deps[dependent].add(dependency)
        self.dependents[dependency].add(dependent)

    def path(self, start: str, goal: str) -> list[str] | None:
        """A dependency path ``start -> ... -> goal`` if one exists."""
        queue = deque([[start]])
        seen = {start}
        while queue:
            route = queue.popleft()
            node = route[-1]
            if node == goal:
                return route
            for nxt in sorted(self.deps.get(node, ())):
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(route + [nxt])
        return None

    def add_edge(self, dependent, dependency) -> None:
        dependent, dependency = str(dependent), str(dependency)
        if dependent == dependency:
            raise CycleError([dependent, dependency])
        back = self.path(dependency, dependent)
        if back is not None:
            raise CycleError([dependent] + back)
        self._add(dependent, dependency)

    def downstream(self, roots) -> list[str]:
        """Every measurement that (transitively) depends on ``roots``, excluding roots."""
        seen: set[str] = set()
        queue = deque(str(r) for r in roots)
        while queue:
            node = queue.popleft()
            for dep in self.dependents.get(node, ()):
                if dep not in seen:
                    seen.add(dep)
                    queue.append(dep)
        return sorted(seen - {str(r) for r in roots})

    def order(self, nodes) -> list[str]:
        """Topological order (dependencies first) of ``nodes``; raises on cycles."""
        nodes = {str(n) for n in nodes}
        indegree = {n: len(self.deps.get(n, set()) & nodes) for n in nodes}
        ready = sorted(n for n, d in indegree.items() if d == 0)
        result = []
        while ready:
            node = ready.pop(0)
            result.append(node)
            for dep in sorted(self.dependents.get(node, set()) & nodes):
                indegree[dep] -= 1
                if indegree[dep] == 0:
                    ready.append(dep)
            ready.sort()
        if len(result) != len(nodes):
            remaining = sorted(nodes - set(result))
            raise CycleError(remaining)
        return result
