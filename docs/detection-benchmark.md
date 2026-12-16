# Detection benchmark — competing strategies (Day 3, stage 2)

This report records the detector interface, seven detection strategies, the
evaluation run on the development split, and the measured results. **No
confirmed human reference annotations exist for these drawings yet, so
precision, recall, F1, count error against ground truth and manual
corrections are unmeasured.** No performance figure below is an accuracy
claim; the numbers are raw candidate counts, internal duplicate proxies,
timings, memory, AI calls/cost and ensemble merge statistics.

Private outputs are under `private/benchmarks/`:

- `detector_evaluation.json` / `detector_evaluation.md` — the generated report;
- `predictions/<detector or ensemble>.json` — prediction-schema exports;
- `runs/<detector>.json` — full per-region runs and evidence;
- `crops/<detector>/` — private candidate crops for visual inspection;
- `claude_cache/` — request cache used when Detector F is enabled.

---

## 1. Common detector interface

`backend/benchmarks/detectors/base.py` defines:

- **Region input (`RegionContext`)**: one eligible plan region on one PDF page,
  with document identity/hash, page number, format, drawing types, family,
  split, excluded regions, normalised bbox, PDF frame and lazy vector/raster/
  crop access. Coordinates are normalised against the **unrotated** page.
- **Candidate** (standardised output):
  - `candidate_id` (deterministic UUID from detector/document/page/region/
    category/bbox);
  - `entity_category` (`door`/`window`);
  - `proposed_subtype` (e.g. `single_swing`, `double_swing`, `mirrored_swing`,
    `sliding`, `window_assembly`, `multi_panel`, `tag_assisted`);
  - `bbox` (normalised bounding geometry) and optional `opening_segment`;
  - `centre`, `orientation_deg`;
  - `source_document`, `source_document_sha256`, `source_page`, `source_region`;
  - `supporting_primitives`, `associated_text`;
  - `detection_method`, `raw_score` (heuristic, not a probability),
    `algorithm_version`, `supporting_evidence`.
- **Detector interface**: `available() -> (bool, reason)` and
  `detect(region, options) -> DetectorOutput` (candidates, diagnostics,
  metadata, duration, memory). `BaseDetector.run` times execution.

Region inputs come from the Day 3 manifest's `eligible_detection_regions`
(plan cores where available, otherwise eligible plan sheet regions). Schedule,
legend, elevation and other non-plan pages produce no eligible regions and are
therefore not scored by spatial detectors.

---

## 2. Implemented strategies

| Key | Strategy | Method |
| --- | --- | --- |
| A | Geometric door detection (vector) | Fits circles to Bezier curve polylines and to short-line chains; requires sweep 55–125°, radius bounds and low RMS; matches leaf lines at the hinge/arc endpoint; checks wall-gap continuation; groups double/mirrored arcs; conservative sliding-door pass with parallel-leaf/stagger/end-cap checks. Rejects arcs without a leaf by default. |
| B | Geometric window detection (vector) | Orientation clustering, parallel-line groups with bounded spread/spacing, overlap/coverage checks, end caps and mullions, wall-gap support; merges adjacent glazing panels into one assembly; suppresses overlapping duplicates. |
| C | Vector symbol matching | Normalises primitive clusters (translate to hinge/origin, rotate to primary axis, reflect to canonical side, scale by radius/width) and matches against `door_single_swing_v1`, `door_double_swing_v1`, `door_mirrored_swing_v1` and `window_assembly_v1` templates using relative lengths, angles, endpoints, connectivity and arc sweep. A spatial hash grid limits comparisons (115,551 comparisons in the run). |
| D | Raster computer vision | Renders at 150 DPI, crops the eligible region, tiles with overlap (900 px tile, 140 px overlap), adaptive threshold/ink and wall mask via distance transform, Canny edges, contours, LSD (binary and grey) + HoughLinesP, HoughCircles + contour circle/arc fitting, parallel-line window grouping with wall-gap validation, end caps/mullions, and bounded multi-scale template matching (window frame + door arc/leaf, 3 scales). Pixel coordinates map back through the full-page raster to normalised page coordinates; tile offsets are applied before conversion. |
| E | Text-assisted detection | Native PDF text plus optional local Tesseract OCR (unavailable here); detects `D\d+`/`W\d+` tags and door/window keywords; requires nearby geometric evidence (line/curve/raster ink) before emitting a candidate. A text label alone is never emitted; schedule/legend/elevation pages are skipped. |
| F | Claude-assisted detection | Two experiments: (1) candidate classification on crops from local detectors; (2) independent visual detection on overlapping region crops. Uses a standard-library Messages API client with cache, spending limit (preflight cost estimate + max calls), bounded thread-pool concurrency, fast model first and escalation to the reasoning model for low-confidence/ambiguous/invalid results. Visual responses are transformed through the crop/tile transform and validated against local vector/raster evidence and excluded regions. Disabled unless `GRANDEE_ALLOW_CLAUDE_DETECTION=1` and an API key is configured. |
| G | Ensemble detection | Evidence-based fusion using spatial overlap/centre distance, orientation compatibility, shared primitive/evidence signatures, class compatibility/conflict resolution, wall-gap evidence and supporting text. Greedy union-find merging; keeps adjacent distinct openings separate; preserves all constituents and supporting primitives; fuses score as best constituent score + agreement bonus + evidence diversity bonus (never an average of unrelated scores). |

### Claude client safeguards

- No SDK dependency; requests use `urllib` against the Messages API.
- Caching keyed by SHA-256 of model + prompt + image bytes + max tokens.
- Bounded concurrency (`max_workers`, default 2) via `ThreadPoolExecutor`.
- Spending limit (`max_cost_usd`, default 0.25 per client) with a preflight
  estimate and call cap (`max_calls`, default 12); pricing is configurable via
  `GRANDEE_CLAUDE_PRICING_JSON`.
- Fast model default `claude-haiku-5-5`; escalation default `claude-opus-5-5`.
- No API key or network access is present in this environment; **no real
  Claude requests were made**. The client was exercised with a mocked
  transport in tests (cache hit, call cap, cost cap, bounded concurrency,
  escalation, coordinate mapping, validation rejection).

---

## 3. Evaluation setup

- Split: **development** (`--split development`), 4 documents, 5 eligible
  regions:
  - Wandsworth bungalow site-plan core (vector);
  - Telford BUNGALOW-01 ground and first floor cores (vector);
  - Haverhill 2BB floor-plan region (raster);
  - Haverhill 3BB floor-plan region (raster).
- Evaluation families remain held out and were not used for tuning.
- Shared preparation (vector extraction with curves and raster rendering) is
  cached on contexts and reported separately: **11.31 s** total (vector
  10.10 s, raster 1.21 s). Detector durations below exclude this shared
  preparation.
- Detector D is raster/hybrid-only by default; it skipped the 3 vector
  contexts and ran on the 2 raster contexts.
- Memory is process RSS (`VmRSS`/`VmHWM`); peak RSS includes the Python
  interpreter and shared preloaded contexts. `tracemalloc` is available but
  off by default because it distorts timings.
- Reference annotations: none (`private/annotations/` empty). Accuracy status
  for every configuration is `unmeasured_no_reference_annotations`.
- Manual corrections required: unmeasured (no human review session).

---

## 4. Base detector results (development split)

| Key | Doors | Windows | Subtypes | Internal duplicate proxy | Duration (s) | Process peak RSS (MB) | RSS delta (MB) | AI calls | AI cost (USD) | Accuracy |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| A | 43 | 0 | 21 single_swing, 21 sliding, 1 mirrored_swing | 2 (4.65%) | 0.40 | 453.75 | 152.62 | 0 | 0.00 | unmeasured |
| B | 0 | 23 | 13 window_assembly, 10 multi_panel | 2 (8.70%) | 0.68 | 453.75 | 0.31 | 0 | 0.00 | unmeasured |
| C | 14 | 60 | 13 single_swing, 1 mirrored_swing, 28 window_assembly, 32 multi_panel | 0 (0%) | 0.76 | 453.75 | 0.00 | 0 | 0.00 | unmeasured |
| D | 7 | 21 | 7 single_swing, 5 window_assembly, 16 multi_panel | 0 (0%) | 2.30 | 471.66 | 68.15 | 0 | 0.00 | unmeasured |
| E | 0 | 0 | — | 0 | 0.02 | 471.66 | 0.00 | 0 | 0.00 | unmeasured |
| F | 0 | 0 | — (unavailable: disabled, no API key) | 0 | 0.00 | 471.66 | 0.00 | 0 | 0.00 | unmeasured |

Per-drawing raw counts:

| Detector | Wandsworth (vector) | Telford B ground (vector) | Telford B first (vector) | Haverhill 2BB (raster) | Haverhill 3BB (raster) |
| --- | ---: | ---: | ---: | ---: | ---: |
| A | 12 doors | 13 doors | 18 doors | — | — |
| B | 7 windows | 12 windows | 4 windows | — | — |
| C | 28 (doors+windows) | 37 | 9 | — | — |
| D | skipped (vector) | skipped (vector) | skipped (vector) | 14 (4 doors, 10 windows raw) | 14 (3 doors, 11 windows raw) |
| E | 0 | 0 | 0 | 0 | 0 |

Diagnostics worth noting:

- A: 31 arc hypotheses, 23 single candidates, 1 double/mirrored candidate and
  24 sliding candidates before dedupe (21 sliding remain in the final 43).
  Sliding candidates account for about half of A's raw door count; they are the
  main precision risk and should be validated against annotations before
  enabling by default in production.
- B: 306 raw parallel groups → 205 merged assemblies → 23 candidates after
  wall/end-cap/duplicate filtering.
- C: 15 door template matches and 144 window template matches before dedupe;
  60 window candidates remain — likely still over-generating on furniture and
  wall details, which the ensemble partially reduces.
- D: 235 Hough/contour arc hypotheses, 4,956 line segments, 56 raw window
  groups, 7 template peaks (2 template candidates) across 3 tiles on the two
  raster regions. Door recall on Haverhill appears low relative to visible
  symbols, but this is not quantified without reference annotations.
- E: 51 native text items inspected on vector regions; no `D…`/`W…` tags on
  development floor plans, so 0 candidates. OCR unavailable (no Tesseract).
- F: unavailable; no calls, no cost. Implementation verified by mocked tests.

---

## 5. Ensemble combinations (development split)

| Combination | Members | Doors | Windows | Internal duplicate proxy | Duration (s) | Merge time (s) | Clusters / merged | Adjacent kept separate | Class conflicts resolved | AI calls / cost | Accuracy |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- | --- |
| AB | A+B | 42 | 23 | 3 (4.62%) | 1.11 | 0.03 | 65 / 1 | 374 | 0 | 0 / 0.00 | unmeasured |
| ABC | A+B+C | 42 | 72 | 3 (2.63%) | 2.02 | 0.19 | 114 / 25 | 1,763 | 1 | 0 / 0.00 | unmeasured |
| ABCD | A+B+C+D | 49 | 93 | 3 (2.11%) | 4.30 | 0.17 | 142 / 25 | 1,872 | 1 | 0 / 0.00 | unmeasured |
| ABCDE | A+B+C+D+E | 49 | 93 | 3 (2.11%) | 4.32 | 0.18 | 142 / 25 | 1,872 | 1 | 0 / 0.00 | unmeasured |
| ABCDEF | A+B+C+D+E+F | 49 | 93 | 3 (2.11%) | 4.32 | 0.17 | 142 / 25 | 1,872 | 1 | 0 / 0.00 | unmeasured |

Observations:

- Adding C to AB merges 25 duplicate clusters and lowers the internal duplicate
  proxy from 4.62% to 2.63%, while adding window candidates.
- Adding D extends coverage to the two raster development sheets; the ensemble
  merges 25 clusters and lowers the proxy to 2.11%.
- E and F add no candidates on this run (E has no tags; F unavailable), so
  ABCDE/ABCDEF are operationally identical to ABCD in these measurements.
- One cross-category conflict (door vs window overlap) was resolved in
  ABC/ABCD by keeping the stronger-evidence class and recording the conflict.
- Scores are evidence-fused (best score + agreement/diversity bonuses), not
  averaged; constituent candidate IDs, methods, scores and primitives are
  preserved in each merged candidate's `supporting_evidence.constituents`.

### Measured shortlist and provisional recommendation

Because accuracy is unmeasured, the shortlist ranks configurations only by
measured operational metrics (internal duplicate proxy, duration, AI cost)
among configurations that produced candidates:

| Configuration | Doors | Windows | Duplicate proxy | Duration (s) | AI cost (USD) |
| --- | ---: | ---: | ---: | ---: | ---: |
| C | 14 | 60 | 0.00 | 0.76 | 0.00 |
| D | 7 | 21 | 0.00 | 2.30 | 0.00 |
| ABCD | 49 | 93 | 0.021 | 4.30 | 0.00 |
| ABC | 42 | 72 | 0.026 | 2.02 | 0.00 |
| AB | 42 | 23 | 0.046 | 1.11 | 0.00 |
| A | 43 | 0 | 0.047 | 0.40 | 0.00 |
| B | 0 | 23 | 0.087 | 0.68 | 0.00 |

**Provisional configuration: ABCD** — the multi-format ensemble (vector
geometric + vector symbol matching + raster CV) has the lowest duplicate proxy
among multi-format ensembles, covers both vector and raster development
sheets, uses no AI calls/cost, and preserves evidence from every constituent.
This is a provisional choice based on measured operational metrics only; it
must be re-ranked by precision/recall once development reference annotations
are completed. C alone shows 0% internal overlap but its much higher window
count (60) is a precision risk that cannot be judged without labels.

---

## 6. Visual debugging interface

- Toolbar **Detectors** opens the Detector lab panel in the viewer.
- The panel lists detectors A–G (with availability reasons), runs selected
  detectors and optionally merges them through G.
- Run history for the current sheet allows switching between detector results;
  each run shows counts, duration, status and diagnostics.
- The overlay shows candidate boxes/segments coloured by category and review
  status (matched, false positive, duplicate, unreviewed) and dashed boxes for
  missed references when a confirmed reference annotation version exists.
- Filters: category (all/doors/windows), review status, show/hide candidates,
  show/hide missed references.
- Selecting a candidate inspects its subtype, raw score, orientation, centre,
  bbox, candidate ID, associated text, supporting evidence JSON and supporting
  primitives; ensemble constituents are included in the evidence.
- `POST /api/detection-runs/{id}/review` matches a run against the latest
  reference annotation version for the drawing (or a specified one) and
  returns TP/FP/FN plus per-candidate status and missed references. With no
  reference version it returns `unmeasured_no_reference_annotations`.

---

## 7. Commands and tests

```bash
cd backend
# Run all base detectors and ensembles on the development split:
.venv/bin/python manage.py evaluate_detectors --split development
# With reference annotations (once confirmed/exported):
.venv/bin/python manage.py evaluate_detectors --split development \
  --references ../private/annotations/my_reference.json
```

Optional detector options can be passed as JSON via `--options-json`, for
example `'{"dpi": 150, "raster_on_vector": false}'`. Detector F requires
`GRANDEE_ALLOW_CLAUDE_DETECTION=1` and an API key in the environment.

Tests added: detector unit tests for A–G on synthetic non-private fixtures
(including rotated/scaled/reflected door matching, raster tiling/coordinate
mapping, text-alone rejection, ensemble merge/conflict/adjacent behaviour,
Claude cache/budget/concurrency/escalation/validation) and detector-lab API
tests. The full backend suite is 186 tests (benchmarks: 58) and all pass;
frontend unit tests (41) and the production build pass. All existing manual
takeoff, grid, reference and benchmark tests are preserved.

---

## 8. Limitations and next steps

- **Accuracy is unmeasured.** Complete development reference annotations
  using the Benchmark panel (confirm classifications, mark fully annotated,
  export JSON) and rerun `evaluate_detectors --references ...` to obtain door
  and window precision, recall, F1, count error and duplicate rate against
  ground truth. Do not tune on the held-out evaluation split.
- Raw candidate counts are sensitive to heuristic thresholds; scores are
  rankings, not calibrated probabilities.
- Detector A's sliding-door pass and Detector C's window template pass
  over-generate on dense vector sheets; both are candidates for tighter
  evidence requirements after annotation-based evaluation.
- Detector D is evaluated only on raster/hybrid pages by default; running it
  on dense vector sheets is possible with `raster_on_vector` but is slow and
  not recommended for the baseline.
- Detector E has no OCR binary in this environment and no door/window tags on
  the development floor plans, so its contribution is unmeasured on this
  dataset (it is covered by synthetic tests).
- Detector F was not run against private drawings: no API key is configured and
  the feature flag is off. Its cost/quality on real drawings is therefore
  unknown; the client, caching, budget, concurrency, escalation and coordinate
  validation are unit-tested with a mock transport only.
- Memory figures are process-level RSS, including shared contexts and the
  interpreter; they are not isolated per-algorithm heap measurements.
- Manual corrections required by a surveyor are unmeasured until a review
  session is run against reference annotations.
- No custom neural network was trained; all baseline detectors are CPU-only
  OpenCV/NumPy/geometry algorithms.
