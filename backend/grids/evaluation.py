"""Precision/recall of grid detection against labelled ground truth.

Matching rule (one-to-one, greedy by distance):

* direction within 2 degrees;
* perpendicular distance between the lines <= 0.4% of the page diagonal;
* the detected axis covers at least 50% of the true axis length.

Two measures are reported:

* **geometric** — the axis was found;
* **labelled** — the axis was found *and* its normalised label equals the
  true label (an unlabelled true axis must be returned without a label: an
  invented label counts as wrong).

Each is reported for *accepted* axes only and for all *proposed* axes
(accepted + uncertain, i.e. everything shown to the surveyor for review).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .detection.config import GridDetectionConfig
from .detection.labels import normalise_label
from .detection.pipeline import DetectionResult, detect_grids
from .detection.primitives import angle_difference


@dataclass
class Counts:
    truth: int = 0
    predicted: int = 0
    matched: int = 0
    labelled: int = 0

    def add(self, other: "Counts") -> None:
        self.truth += other.truth
        self.predicted += other.predicted
        self.matched += other.matched
        self.labelled += other.labelled

    @staticmethod
    def _ratio(num: int, den: int) -> float | None:
        return None if den == 0 else num / den

    @property
    def precision(self) -> float | None:
        return self._ratio(self.matched, self.predicted)

    @property
    def recall(self) -> float | None:
        return self._ratio(self.matched, self.truth)

    @property
    def labelled_precision(self) -> float | None:
        return self._ratio(self.labelled, self.predicted)

    @property
    def labelled_recall(self) -> float | None:
        return self._ratio(self.labelled, self.truth)


@dataclass
class ScenarioResult:
    name: str
    accepted: Counts
    proposed: Counts
    systems_expected: int
    systems_found: int
    mode: str
    seconds: float
    errors: list[str] = field(default_factory=list)


def _angle(x0, y0, x1, y1) -> float:
    return math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0


def _match_cost(det, truth, diag) -> float | None:
    (dx0, dy0), (dx1, dy1) = det.start, det.end
    tx0, ty0, tx1, ty1 = truth["x0"], truth["y0"], truth["x1"], truth["y1"]
    if angle_difference(_angle(dx0, dy0, dx1, dy1), _angle(tx0, ty0, tx1, ty1)) > 2.0:
        return None
    length = math.hypot(tx1 - tx0, ty1 - ty0)
    ux, uy = (tx1 - tx0) / length, (ty1 - ty0) / length
    mx, my = (dx0 + dx1) / 2, (dy0 + dy1) / 2
    distance = abs(-uy * (mx - tx0) + ux * (my - ty0))
    if distance > 0.004 * diag:
        return None
    a = ux * (dx0 - tx0) + uy * (dy0 - ty0)
    b = ux * (dx1 - tx0) + uy * (dy1 - ty0)
    overlap = min(max(a, b), length) - max(min(a, b), 0.0)
    if overlap < 0.5 * length:
        return None
    return distance


def score_page(result: DetectionResult, truth_axes: list[dict], statuses: tuple[str, ...]) -> tuple[Counts, list[str]]:
    diag = result.frame.diagonal
    predicted = [a for a in result.axes if a.status in statuses]
    pairs = []
    for i, det in enumerate(predicted):
        for j, truth in enumerate(truth_axes):
            cost = _match_cost(det, truth, diag)
            if cost is not None:
                pairs.append((cost, i, j))
    pairs.sort()
    used_det, used_truth = set(), set()
    counts = Counts(truth=len(truth_axes), predicted=len(predicted))
    errors: list[str] = []
    for _, i, j in pairs:
        if i in used_det or j in used_truth:
            continue
        used_det.add(i)
        used_truth.add(j)
        counts.matched += 1
        expected = normalise_label(truth_axes[j]["label"] or "")
        got = predicted[i].normalised_label
        if expected == got:
            counts.labelled += 1
        else:
            errors.append(f"label {got or '(none)'} != expected {expected or '(none)'}")
    for j, truth in enumerate(truth_axes):
        if j not in used_truth:
            errors.append(f"missed axis {truth['label'] or '(unlabelled)'}")
    for i, det in enumerate(predicted):
        if i not in used_det:
            errors.append(f"false axis {det.normalised_label or '(unlabelled)'} [{det.status} {det.score:.2f}]")
    return counts, errors


def evaluate(name: str, pdf_bytes: bytes, truth: dict, config: GridDetectionConfig | None = None) -> ScenarioResult:
    import time

    accepted, proposed = Counts(), Counts()
    errors: list[str] = []
    systems_expected = systems_found = 0
    mode = ""
    started = time.perf_counter()
    for number, page in enumerate(truth["pages"], start=1):
        result = detect_grids(pdf_bytes, number, config)
        mode = result.mode
        a, _ = score_page(result, page["axes"], ("accepted",))
        p, errs = score_page(result, page["axes"], ("accepted", "uncertain"))
        accepted.add(a)
        proposed.add(p)
        errors.extend(errs)
        systems_expected += len({axis["system"] for axis in page["axes"]})
        systems_found += sum(1 for s in result.systems if len(s.axis_keys) >= 2)
    return ScenarioResult(
        name=name,
        accepted=accepted,
        proposed=proposed,
        systems_expected=systems_expected,
        systems_found=systems_found,
        mode=mode,
        seconds=round(time.perf_counter() - started, 2),
        errors=errors,
    )


def fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"
