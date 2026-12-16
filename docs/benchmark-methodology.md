# Benchmark methodology (Day 3)

This document defines how Grandee creates independent ground-truth annotations,
matches detector predictions to them, and reports metrics. The implementation
is in `backend/benchmarks/` (`annotations.py`, `metrics.py`, `services.py`,
`api.py`) with commands `inspect_dataset` and `evaluate_benchmark`.

No performance numbers are reported here. The dataset has not yet been fully
annotated and no production entity detector has been run.

## 1. Ground-truth annotation model

Benchmark annotations are separate from takeoff markers (`core.Entity`). They
never feed a BOQ row.

- **AnnotationSet** — one independently versioned pass over a drawing
  (`version_label`, `reviewer`, `origin`, `is_ground_truth`, `status`).
  Multiple versions can exist for the same drawing (for example two reviewers
  or a revision after discussion). Versions are never merged automatically.
- **AnnotationPage** — status per sheet: `unannotated`, `in_progress` or
  `fully_annotated`.
- **AnnotationObject** — one door or window occurrence:
  - `category`: `door` or `window`;
  - `geometry_type`: `bbox` (bounding box `[x0,y0,x1,y1]`) or `segment`
    (opening segment `[[x0,y0],[x1,y1]]`);
  - optional `tag` (e.g. `D01`, `W03`);
  - `classification_confirmed` — reviewer confirmation of the classification;
  - `ambiguous` — symbol is uncertain (reported separately; excluded from
    scoring by default);
  - `source`: `manual`, `imported` or `ai`;
  - `notes`.
- **AnnotationRegion** — eligible or excluded rectangles: `eligible`,
  `excluded`, `legend`, `schedule`, `irrelevant`. Legends, schedules and
  irrelevant regions can be excluded from scoring.

All geometry is stored in normalised coordinates against the **unrotated**
page, independent of zoom, rotation and screen size, matching markers and grid
axes elsewhere in Grandee.

### Ground-truth safeguards

- **AI output is never ground truth automatically.** An `AnnotationSet` with
  `origin="ai"` is forced to `is_ground_truth=false`; marking it ground truth
  through the API returns HTTP 400. A human/imported set containing any
  AI-sourced object cannot be marked ground truth until a reviewer resolves
  it. AI-sourced objects cannot be created or updated with
  `classification_confirmed=true`.
- **Reviewer confirmation is explicit.** New objects start unconfirmed. A page
  cannot be marked `fully_annotated` while any object on that page is
  unconfirmed (HTTP 400).
- **Independent versions.** Creating a second version never overwrites the
  first; version labels are unique per drawing. A frozen version refuses edits.
- **Imported references stay separate.** Import validates the schema and the
  PDF SHA-256. Imported sets are created with `origin="imported"` and
  `is_ground_truth=false`; a reviewer must explicitly promote a reviewed
  import if it is to be used as ground truth.
- **Export.** `GET /api/annotation-sets/{id}/export` returns schema version 1
  JSON (`kind: grandee_reference_annotations`) containing drawing identity,
  SHA-256, format, page statuses, objects and regions. `load_annotation_file`
  validates files before benchmarking.

### Annotation workflow

1. Open a sheet in the viewer and click **Benchmark**.
2. Create an independent version (label, reviewer, origin).
3. Choose a tool (`V` select, `B` door box, `N` window box, `S` door segment,
   `M` window segment, `E` exclude region), drag on the drawing, then select
   the object to set/confirm classification, optional tag and ambiguity.
   `Esc` cancels; `Delete` removes the selected object.
4. Mark legends/schedules/irrelevant regions with the exclude tool.
5. Confirm every object, then **Mark fully annotated** for the page.
6. **Export JSON** downloads the reference file.

The same operations are available through the Ninja API (`/api/.../annotation-
sets`, `/annotation-objects`, `/annotation-regions`, `/pages`) and can be
scripted.

## 2. Matching

Matching is one-to-one and scoped to the same drawing, page and category. A
door prediction never matches a window reference.

### Geometry rules

- **Bounding box vs bounding box:** match when Intersection-over-Union (IoU)
  ≥ 0.50 by default (`--iou` configurable). IoU uses normalised page
  coordinates.
- **Opening segment vs opening segment:** segments match when their undirected
  directions differ by ≤ 15° and either:
  - corresponding endpoints are within `segment_tolerance` of the page
    (default 0.02), either orientation; or
  - both segments are collinear within `segment_tolerance / 2` and their
    projection overlap is at least 50% of the shorter segment.
- **Mixed geometry (bbox vs segment):** compared by IoU between the box and the
  segment's enclosing axis-aligned box, and the match is flagged
  `match_type="mixed"`. Degenerate segments (zero-width/height boxes) cannot
  score IoU and will not match.

### Assignment

1. Compute similarity for every compatible reference/prediction pair on the
   same page and category.
2. Sort pairs by descending similarity with deterministic tie-breaks
   (drawing, page, category, reference id, prediction id).
3. Greedily assign unmatched pairs until no candidates remain.

This guarantees that one reference can receive credit for at most one
prediction and one prediction can receive credit for at most one reference.

### Duplicate predictions

After assignment, any **unmatched prediction that still exceeds the match
threshold against any reference object** on the same page/category is counted
as a **duplicate prediction**. It remains a false positive (it receives no
credit) and is reported separately with its id and geometry. The primary
`duplicate_rate` is `duplicate_predictions / predicted_count`; the report also
includes `duplicate_rate_among_matched = duplicate_predictions / true_positives`
for a matched-occurrence view.

## 3. Reference filtering

By default a reference object is scored only when:

- `classification_confirmed` is true;
- `ambiguous` is false;
- `source` is not `ai`.

The evaluation API/CLI can include unconfirmed or ambiguous references
explicitly (`--include-unconfirmed`, `--include-ambiguous`) for version
comparison or sensitivity checks. AI reference objects are always excluded as
ground truth.

## 4. Metrics

For each group (`tp`, `fp`, `fn`, duplicate count, prediction count `P`,
reference count `R`):

| Metric | Definition |
| --- | --- |
| True positives (TP) | matched reference/prediction pairs |
| False positives (FP) | predictions not matched to a reference (including duplicates) |
| False negatives (FN) | references not matched to a prediction |
| Precision | `TP / (TP + FP)`, 0 when there are no predictions |
| Recall | `TP / (TP + FN)`, 0 when there are no references |
| F1 | harmonic mean of precision and recall |
| Count error | `abs(P - R)` (signed error also reported) |
| Duplicate predictions / rate | see above |
| Processing time | sum of resolved `processing_time_s` scopes |
| AI inference cost | sum of resolved `inference_cost` scopes, with currency |
| Manual corrections | sum of resolved `manual_corrections` scopes |

### Run metadata scoping

Prediction objects may carry `algorithm`; pages, documents and the payload may
carry `algorithm`, `processing_time_s`, `inference_cost` and
`manual_corrections`. A value defined on a page applies to that page, a
document-level value once per document, and a payload-level value **once per
algorithm** (a dataset-level run), never once per page. Local CV runs report
zero AI cost unless a cost is supplied; no model calls are made in this build.

### Grouping

The report includes:

- **overall**;
- **by_category** (`door`, `window`);
- **by_drawing** (filename, falling back to drawing id);
- **by_project** (document `project` field — the manifest family/project name);
- **by_format** (`vector`, `raster`, `hybrid`);
- **by_algorithm** (algorithm name; when a payload contains several algorithms
  each is scored independently against the same references and the dataset
  buckets are the sum of those independent evaluations);
- **by_page** (`drawing_id#page_number`).

Each report also lists matches with similarity and match type, unmatched
references, unmatched predictions and duplicate predictions.

## 5. Development and evaluation split

The manifest assigns each document family to `development` or `evaluation`.
Related drawings and near-identical variants stay together:

- **Development:** Wandsworth bungalow; Haverhill 2BB/3BB bungalow family;
  Telford BUNGALOW-01; NSW Padstow and Yagoona schedules.
- **Evaluation (held out):** Telford P07-01; Haverhill Hampstead/Cambridge
  two-storey family; StAlbans two-storey hybrid; Hong Kong module plan; NSW
  Liverpool schedule; CMHC scanned book (all 65 pages, 25 plan pages).

No family appears in both splits. The evaluation families cover vector, raster,
hybrid, scanned, grid-heavy and schedule formats. New families default to
`unassigned` until reviewed. Tuning thresholds on development data and
reporting on evaluation data should be kept separate; the evaluation split is
reserved for final measurement.

## 6. Running an evaluation

```bash
cd backend
# Reference annotations exported from a saved set or a JSON file:
.venv/bin/python manage.py evaluate_benchmark \
  --predictions path/to/predictions.json \
  --references path/to/reference_annotations.json \
  --output-dir ../private/benchmarks --name doors-v0
# Or use a saved annotation set as reference:
.venv/bin/python manage.py evaluate_benchmark \
  --predictions path/to/predictions.json \
  --annotation-set <annotation-set-uuid> \
  --name doors-v0
```

The command writes `private/benchmarks/<name>.json` and `.md`. The pure Python
API is `benchmarks.metrics.evaluate_documents(reference, predictions, ...)` and
`benchmarks.annotations.compare_annotation_sets(reference, candidate, ...)`
for comparing two annotation versions.

Prediction JSON uses the same `documents -> pages -> objects` shape as the
annotation export, plus optional `algorithm`, `processing_time_s`,
`inference_cost` and `manual_corrections` metadata at object, page, document
or payload level.

## 7. Limitations and open questions

- Matching is greedy by similarity rather than globally optimal assignment; on
  well-separated detections the difference is negligible, but dense overlapping
  predictions may produce a different pairing than a Hungarian solver.
- Normalised coordinates do not encode page aspect ratio; segment tolerances
  are in normalised page units. This is acceptable for page-relative matching
  but should be revisited if mixed page sizes are matched in one group.
- IoU 0.50 is the starting rule for boxes, as specified; small door/window
  boxes can be sensitive to a few pixels of annotation disagreement. Sensitivity
  at other thresholds should be reported once real annotations exist.
- Ambiguous symbols are excluded by default; the report should state how many
  were excluded and sensitivity runs should include them explicitly.
- Annotation completeness is reviewer-dependent. A page is only usable as
  ground truth when marked fully annotated and every object confirmed.
- Schedule sheets are not spatial occurrences; the benchmark engine currently
  scores spatial objects only. Schedule interpretation will need its own
  reference schema or an extension.
- No ground-truth annotations or detector predictions have been produced yet
  for this dataset, so no precision/recall/F1 figures are claimed.
