# Grandee reference

The [README](../README.md) covers what Grandee is, how to run the demo and how to reproduce the checks. This page is the full reference: every capability, manual setup on each platform, the evaluation commands, the architecture and all configuration.

## Product capabilities

Grandee provides:

- a working Django API and React workspace;
- persistent projects and PDF pages;
- manual door and window markers;
- a spreadsheet-style bill, with highlighting between bill rows and markers;
- undo/redo;
- an editable Excel export;
- detected, editable grids;
- benchmark ground-truth annotation versions for doors and windows, with JSON export/import and a one-to-one matching benchmark engine;
- seven experimental competing detector strategies (geometric, vector template, raster CV, text-assisted, Claude-assisted, ensemble) with a detector lab for visual debugging.

The default build makes no model calls and needs no cloud service, Docker, Redis or sign-in. The app binds to loopback for a single user. Four optional model-assisted paths exist (Detector F, description wording, figured-dimension reading and AI Review). Each stays off unless its flag, an API key and project consent are all set; see [Environment variables](#environment-variables).

---

## What works

**Projects and drawings**
- Create projects, upload PDFs, preserve the original bytes, record SHA-256 and page count.
- Validate PDF structure and size; reject corrupt, empty, non-PDF and password-protected files without touching existing work.
- Enumerate every page as a sheet with editable sheet number, title and revision.
- Reopen projects from the project switcher; state is stored in SQLite and private local media.

**Drawing viewer**
- PDF.js rendering with fit, zoom (buttons, ctrl+wheel), pan (drag), 90° rotation and page navigation.
- Client-rendered sheet thumbnails with marker counts.
- Markers stored as normalised coordinates against the unrotated PDF page, so zoom, rotation, resize and reload never move them.
- Place, drag, reclassify, annotate, verify and delete door/window markers.
- SVG overlay for markers. Wall polylines (`L`) and area polygons (`P`) are traced by clicking points; `Enter` or double-click finishes, `Backspace` removes a point, `Esc` cancels. Lengths and areas are not inferred.
- Each sheet has an editable floor or level, used in references.

**Architectural grids** (full guide: [docs/grid-detection.md](grid-detection.md))
- Detects grid axes from native PDF geometry and text. Scanned sheets are analysed as images instead: adaptive threshold, morphology, LSD and Hough lines, and circle and contour bubbles, with optional local OCR.
- Handles circular and rectangular bubbles and labels at one or both ends. Labels can be letters, numbers, `A1`, `1A` or `A'`.
- Handles dashed, continuous, fragmented and interrupted lines, and rotated and nonuniform grids.
- Keeps several plans on one sheet as separate systems.
- Deterministic, configurable scoring tells grids apart from dimension lines, wall faces, borders, leaders, section markers, furniture and tables. Scores are heuristics, not probabilities.
- The server computes intersections and bays. Missing axes are never fabricated.
- The overlay stays aligned through zoom, pan, rotation and resizing. Confirmed, detected and needs-review axes look different.
- Every editing tool has a keyboard shortcut: select, highlight, edit label, move, rotate, add, delete, confirm or reject an axis or a whole grid, lock, undo and redo.
- A debug overlay shows raw lines, candidates, rejected candidates, bubbles, label links, score components and bays.
- Re-detection keeps confirmed, locked, edited and manual axes, and never re-proposes rejected ones.
- Measured against labelled synthetic sheets: [docs/grid-evaluation.md](grid-evaluation.md).

**Reference grids and grid references** (full guide: [docs/reference-grids.md](reference-grids.md))
- Classifies each plan region as having a complete, partial, unusable or no existing grid. The panel shows the evidence: usable axes, directions, labels, plan coverage, intersections and uncertainty. You can override it, with a reason.
- Generates a reference grid from the plan when there is no usable grid. Sources are used in priority order:
  1. confirmed original axes;
  2. dominant wall alignments;
  3. repeated alignments;
  4. the building boundary;
  5. a configurable uniform grid as the fallback.
- Generation settings: method, counts, spacing (paper mm), origin, orientation, extent, region and label direction.
- Generated axes are always labelled `REF-…`, drawn in violet with a "not an original grid" tag, and never treated as measurements.
- Every door, window, wall and area gets structured references to the grids it lies on: bay, axis, intersection, along-axis span, crossed bays, outside or diagonal. Display text such as `A101 | Ground Floor | Grid B-C/2-3` is generated from those relationships. Entity geometry is never snapped.
- Selecting a bill row lists each contributing entity's drawing, floor, grid reference and quantity, and highlights its axes. Clicking a reference opens that drawing, zooms to the entity and selects it.
- Moving or renaming an axis recomputes references, flags the changed ones for review and keeps the previous text in history. Quantities and coordinates are unchanged.
- Numbered grid versions record every change. **Issue refs** freezes references for an issue.
- Measured end to end: [docs/reference-evaluation.md](reference-evaluation.md) (1,056 of 1,056 synthetic entities assigned correctly on held-out seeds).


**Benchmark annotations and evaluation** (guides: [docs/day-3.md](day-3.md), [docs/benchmark-methodology.md](benchmark-methodology.md), [docs/detection-strategy.md](detection-strategy.md))
- Independent annotation versions per drawing, separate from takeoff markers. AI-generated sets can never be ground truth.
- Draw door/window bounding boxes or opening segments, confirm classifications, add optional tags, mark ambiguous symbols, exclude legends/schedules/irrelevant regions, and mark a page fully annotated.
- Export reference annotations to schema-versioned JSON; import validates the PDF SHA-256; compare two annotation versions.
- Benchmark engine with one-to-one matching (IoU ≥ 0.50 for boxes, tolerance/overlap rules for opening segments), duplicate detection, precision/recall/F1, count error, processing time, AI cost and manual corrections, grouped by category, drawing, project, format and algorithm.
- Dataset discovery command reuses the Day 2 extraction stack to inspect every private PDF, write a manifest with a family-safe development/evaluation split, and render local contact sheets and plan crops under git-ignored `private/` directories.


**Competing detectors and detector lab** (report: [docs/detection-benchmark.md](detection-benchmark.md))
- Common detector interface with standardised candidates (ID, category, subtype, bounding geometry, centre, orientation, source document/page/region, supporting primitives, associated text, method, raw score, algorithm version, evidence).
- **A** geometric vector doors (arcs/Bezier fits, leaf lines, hinges, wall gaps, double/mirrored/sliding); **B** geometric vector windows (parallel lines, frames, end caps, wall interruptions); **C** rotation/translation/reflection/scale-invariant vector symbol matching with a spatial hash grid; **D** raster CV with overlapping tiles, thresholding, morphology, LSD/Hough, circle/arc fitting and bounded multi-scale template matching; **E** text-assisted detection requiring geometry (never a label alone); **F** Claude-assisted candidate classification and independent visual detection (cache, spending limit, bounded concurrency, fast model first with escalation; disabled by default); **G** evidence-based ensemble fusion that merges duplicates without losing evidence and resolves class conflicts.
- Detector lab in the viewer: run selected detectors, switch between runs, overlay candidates and missed references, filter by category/status and inspect supporting evidence.
- `manage.py evaluate_detectors` runs detectors and ensemble combinations on a dataset split, writes private reports/predictions/crops and reports raw counts, duration, memory, AI calls/cost, internal duplicate proxy and accuracy status (accuracy is marked unmeasured until reference annotations exist).
- No custom neural network; no runtime AI calls unless Detector F is explicitly authorised with an API key.

**Find Similar** (guide and results: [docs/find-similar.md](find-similar.md))
- Select one symbol by drawing a box, picking a marker or using a detected candidate. Adjust its boundary, set the category, an optional type reference and an optional bill row.
- Search a drawing region, a sheet, a floor, selected drawings or the whole project, with rotation (90° steps or any angle), mirroring and scale variation. Searches show live progress and can be cancelled or resumed.
- Templates combine a raster stroke crop, vector geometry, relative arrangement, ORB descriptors and nearby tag text. Stage-1 proposals are cached, so changing the display threshold or adding a negative example never re-runs detection.
- Review matches in a thumbnail gallery showing the drawing, floor, grid reference, score and existing classification or bill row. Accept or reject one, selected or all visible matches, with a quantity-impact preview computed on the server. Change the classification or bill row, or reopen a decision.
- Add positive and negative examples to refine matching. Feedback stays in its project and is never used for training unless permission is enabled explicitly.
- Duplicate protection keeps one stable entity per physical symbol across repeated searches and overlapping templates. Every decision is kept in history.
- Selecting a door or window marker offers "Find similar … in this drawing / whole project".

**Bill of quantities**
- Sections and bill rows with editable number, description, unit, rate and amount.
- Quantities derived from unique linked occurrences plus an explicit adjustment.
- Overrides require a reason and show linked vs entered values.
- One occurrence can only feed one bill row, preventing double counting.
- Selecting a row lists its sheet counts and highlights only its markers; selecting a marker selects its row.
- Verification badge; any changed count invalidates verification.
- Undo/redo for marker changes, links and bill field edits.
- Confirmation for destructive actions.

**Excel export**
- Editable `.xlsx` with **BOQ**, **References**, **Adjustments** and **Issued references** tabs.
- Grid reference, floor, drawing reference and revision, reference source (original or generated) and review status per entity; a grid-reference column on each bill row.
- Quantity, amount, subtotal and total formulas; blank amount when a rate is missing.
- Evidence tab records marker UUIDs, labels, sheet numbers, revisions, pages and normalised coordinates.
- Each bill row links to its evidence range; adjustment history is visible.
- User text is written as literal text, never executed as a formula.

---

## Day 5: measured quantities and the typed BOQ (feature-flagged)

Enable with `GRANDEE_ENABLE_WALL_MEASUREMENTS=1 GRANDEE_ENABLE_TYPED_BOQ_LINKS=1
GRANDEE_ENABLE_MEASURED_BOQ=1` (add `GRANDEE_ENABLE_DIMENSIONS=1` for dimension
evidence). With the flags off, every Day 1–4 count path is unchanged.

- **Measurement engine** (`backend/core/measurement/`): Decimal, unit-typed
  (No., mm, m, mm², m², m³), versioned formulas as restricted operation trees
  (no `eval`), dependency ordering with cycle detection, explicit rounding
  applied once. A missing input leaves a measurement *pending*; it is never
  zero.
- **Walls**: confirmed length/height (or explicit height segments), confirmed
  thickness and material, internal/external faces; centreline or face basis;
  confirmed L/T/X junction adjustments so corners are not double counted.
  Thickness is never inferred from line spacing.
- **Openings**: deductions proposed from confirmed hosts and applied only when
  approved; duplicates, deductions above gross, overlaps and moved/resized
  openings are refused or returned to review. One door stays one occurrence
  while affecting several finishes.
- **Rooms**: confirmed internal boundaries (not centreline previews) with holes,
  zones, ceiling only when confirmed, skirting less approved door interruptions
  (windows are never deducted automatically).
- **Bill**: one quantity path per row type — `count` (legacy), `length` /
  `area` / `volume` (sum of contributing measurements), `manual` (documented
  source required). *Generate BOQ* groups by specification, never merges
  incompatible materials/thicknesses and keeps unidentified walls in an
  *Items requiring review* section. Rates use the project currency (NGN by
  default); a blank rate is not a zero rate.
- **Review**: eight row statuses, a central review panel and reviewed-export
  blockers. Application-level review only — not professional certification.
- **Exports**: 10-sheet editable workbook with live formulas (count rows use
  `COUNTIFS`, measured rows `SUMIFS` over measurement lines, never `COUNTIFS`)
  and an annotated PDF with markers for referenced elements.
- Measurement rules are a neutral **project-defined** profile; Grandee is not
  described as BESMM4 compliant.

Details: [day-5-acceptance.md](day-5-acceptance.md), [day-5-measurement-validation.md](day-5-measurement-validation.md),
[day-6-readiness.md](day-6-readiness.md).

---

## Requirements

- Python **3.12**
- Node.js **20+** (developed on Node 24)
- npm 10+
- Optional: [`uv`](https://docs.astral.sh/uv/) for faster virtualenv setup

No PDF system binaries are required.

- Page parsing uses `pypdf`.
- Rendering in the browser uses PDF.js.
- Grid detection uses `pdfminer.six`, `pypdfium2`, OpenCV (headless) and NumPy. All are pip wheels for Windows, macOS and Linux.
- Optional: [Tesseract](https://github.com/tesseract-ocr/tesseract) reads grid labels on **scanned** sheets. Without it, those labels are left for you to type; nothing is guessed. On Windows, install the UB Mannheim build and set `GRANDEE_TESSERACT_CMD`. See [docs/grid-detection.md §5](grid-detection.md#5-setup).

---

## Setup and run

### 1. Backend (Django API)

Linux, macOS or WSL:

```bash
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver 127.0.0.1:8000
```

Without `uv`:

```bash
cd backend
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver 127.0.0.1:8000
```

Windows PowerShell:

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

The API is at `http://127.0.0.1:8000/api/`; interactive docs at `http://127.0.0.1:8000/api/docs`. Private uploads are written to `backend/media/` (git-ignored) and are served only through the authenticated-by-locality API file endpoint.

### 2. Frontend (React workspace)

```bash
cd frontend
npm ci
npm run dev
```

Open **http://127.0.0.1:5175**.

Vite proxies `/api` to `http://127.0.0.1:8000`. If either port is taken, set `GRANDEE_WEB_PORT` and `GRANDEE_API_PORT` before starting both servers; the proxy follows `GRANDEE_API_PORT`.

### First run

1. **New** → create a project.
2. **Upload PDF** → choose an architectural PDF.
3. Edit the sheet number/title/revision in the viewer toolbar.
4. Add a section, then a bill row (e.g. D01 door, rate 85000).
5. Select the row, choose **Door** or **Window**, and click the drawing.
6. Click a marker to inspect, move or link it. Click a row to highlight its evidence.
7. **Export** downloads the workbook.

---

## Tests

The backend suite has 688 tests across five apps (18 December 2026: 688 run, 679 passed, 9 skipped, 0 failed, serially and with `--parallel`). The nine skips are three PostgreSQL row-lock tests, which need PostgreSQL, and six LibreOffice workbook cases, which need LibreOffice.

- `core` (353): API, BOQ, export, measurement engine, measured bill, review, migrations, the Day 1 acceptance run and review regressions;
- `grids` (78): label rules, geometry, detection on synthetic sheets, coverage, reference-grid generation, entity-to-grid assignment, review flags, history, issues, export columns and the HTTP workflows, including failure paths;
- `benchmarks` (105): matching geometry, one-to-one assignment and duplicate detection, metric grouping and metadata, AI/ground-truth safeguards, the annotation version/export/import/compare API, discovery splits and rendering helpers, detectors A–G on synthetic fixtures, the model client's cache, budget, concurrency, escalation and validation, and the detector-lab API;
- `analysis` (110): the Analyse Drawings workflow, schedule extraction and reconciliation, wall and room proposals, and the optional AI Review (consent, spending limits, caching, structured output, validation, reviewer decisions, undo and audit, all against a local mock transport);
- `similarity` (42): the Find Similar engine on synthetic plans with exact ground truth (rotated, mirrored and scaled doors, other floors, nearby symbols, distractors, tags, negative examples), plus the API: progress, proposal caching, preview equals apply, duplicate protection, history and undo, scopes, failure paths and the training-consent gate.

Day 5 adds `core.tests.test_day5_measurement_engine` (mandatory measurement acceptance tests 1–8 and engine unit tests), `core.tests.test_day5_measured_boq` (generation, recalculation, review, workbook evaluated with `pycel`, annotated PDF, AI-suggestion validation) and `core.tests.test_day5_migration` (0017 ↔ 0018 parity and rollback). The full suite count and timing are recorded in `docs/day-5-acceptance.md`. The Day 5 browser workflow is `node scripts/day5-e2e.mjs` and the workbook check is `scripts/validate_workbook.py` (uses LibreOffice when installed, otherwise `pycel`, and says which).

Install the test-only extras first. `pycel` recalculates exported Excel formulas, so the workbook arithmetic is checked by an independent engine:

```bash
cd backend
uv pip install --python .venv/bin/python -r requirements-dev.txt   # or: .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python manage.py test              # about 5 minutes; add --parallel on a multi-core machine
```

Dataset discovery (private PDFs in `private/`; writes `private/analysis/dataset_manifest.json` and local derivatives under `private/rendered/`):

```bash
.venv/bin/python manage.py inspect_dataset
```

Benchmark a predictions JSON file against an independent reference export or saved annotation set:

```bash
.venv/bin/python manage.py evaluate_benchmark --predictions predictions.json --references reference.json --name run-1
```

Both commands keep confidential outputs inside git-ignored `private/` directories.

Detector evaluation on the development split (raw counts, timing, memory, duplicate proxy, AI stats; accuracy is unmeasured until reference annotations exist):

```bash
.venv/bin/python manage.py evaluate_detectors --split development
```

Reports and candidate crops are written under `private/benchmarks/`. Detector F requires `GRANDEE_ALLOW_CLAUDE_DETECTION=1` and an API key; it is disabled by default.

Grid precision and recall against labelled sheets (about 4 minutes; writes `docs/grid-evaluation.md`):

```bash
.venv/bin/python manage.py evaluate_grids
```

Reference-grid generation and entity-to-grid assignment end to end. This takes about a minute, runs in a rolled-back transaction with temporary uploads, and writes `docs/reference-evaluation.md`:

```bash
.venv/bin/python manage.py evaluate_references --seed 5050
```

Find Similar against labelled references on the private drawings (speed, correct, incorrect and missed matches, duplicates, user actions). `--dump` writes overlay images for checking. Outputs go to `private/benchmarks/similarity/`:

```bash
.venv/bin/python manage.py evaluate_similarity [--dump]
```

Without `requirements-dev.txt` the suite still runs; only the Excel recalculation test is skipped.

Frontend unit tests cover:

- coordinate round trips through real PDF.js viewports;
- canvas limits;
- editable-cell keyboard behaviour;
- grid overlay alignment at every zoom and rotation;
- snapping and nudging;
- focus-to-entity zoom and pan, wall and area trace rules, and reference display;
- Find Similar review filtering, boundary editing, gallery keyboard navigation and impact formatting.

Run them, and the production build, with:

```bash
cd frontend
npm test
npm run build
```

The acceptance test uploads `samples/Grandee-demo.pdf` through the same multipart API used by the UI, reads counts and rates from `samples/expected.json`, and verifies:

- 4 doors + 4 windows across A101/A102 → **NGN 640,000**
- D01 = 4 × 85,000 = **NGN 340,000**
- removing one ground-floor door → **3 doors, NGN 255,000 D01, NGN 555,000 total**
- undo → **NGN 640,000**
- rotation/zoom do not alter stored coordinates
- reopening in a fresh client restores state
- a second unrelated PDF uploads with no invented quantities
- the workbook reopens in `openpyxl` with formulas, evidence IDs, sheet names and revisions

---

## Architecture

```
backend/
  grandee/            Django settings, URLs, WSGI
  grids/              grid models, API, services, synthetic sheets, evaluation
    detection/        vector + raster extraction, lines, labels, OCR, scoring, systems
  benchmarks/         dataset discovery, annotations, benchmark engine, detectors/ (A–G), detector lab API
  similarity/         Find Similar: templates, staged search engine, review decisions, evaluation
  analysis/           Analyse Drawings: runs, proposed changes, schedules, reconciliation, optional AI Review
  core/
    models.py         Project, Drawing, Sheet, EntityType, Entity,
                      BOQSection, BOQItem, QuantityAdjustment, HistoryEntry
    api.py            Django Ninja endpoints
    schemas.py        Request/response schemas
    services/
      pdf.py          validation, byte preservation, page enumeration
      entities.py     manual occurrences, classifications, coordinates
      boq.py          derived quantities, adjustments, links, totals
      history.py      snapshot undo/redo and stale-history cleanup
      export.py       formula-bearing Excel workbook
    tests/            API, BOQ, export and acceptance tests
  media/              private uploads (git-ignored)
  db.sqlite3          local database (git-ignored)
frontend/
  src/api/            typed client, TanStack Query hooks
  src/components/     BOQ panel, viewer, canvas overlay, inspector, dialogs
  src/lib/            coordinate maths, PDF.js loader
  src/hooks/          resizable split
docs/                 briefs, acceptance and evaluation reports, build log, architecture notes
samples/              synthetic two-page demo PDF, expected counts and the public-domain HABS plan
```

**Data model.** Every project, drawing, sheet, occurrence, section and bill row has a UUID. A classification (`D01` door, `W01` window, `WALL`) is separate from an occurrence. A bill row aggregates occurrences across any number of sheets/drawings through a nullable foreign key on the occurrence; this makes double counting across rows impossible by construction.

**Coordinates.** Markers store `x` and `y` as fractions of the unrotated PDF page (0–1). The frontend converts through PDF.js viewport transforms in both directions; stored values never contain zoom, pan or screen pixels. Sheet rotation is persisted separately.

**Quantities.** `derived = unique linked occurrences + quantity adjustment`. `effective = override if present, else derived`. Amounts use `Decimal` and are quantised to two decimal places. An override or adjustment writes an audit row with its reason. Any quantity change clears verification.

**Undo.** Mutations write before/after snapshots of the affected occurrence or bill row. Undo replays the before state; redo replays the after state. A new edit clears the redo branch. Destructive row/section/drawing deletes discard snapshots that would no longer be applicable.

**Export.** The workbook is built server-side with `openpyxl`, includes live Excel formulas and `fullCalcOnLoad`, and is verified by reopening with `openpyxl` and checking arithmetic independently in Python.

**Grids.** The `grids` app is separate from `core`:

- models for systems, axes, labels, intersections, bays, revisions and detection runs;
- a pure-Python detection pipeline under `grids/detection`;
- services for persistence and editing;
- its own Ninja router.

Grid edits have their own per-sheet undo stack. See [docs/grid-detection.md](grid-detection.md).

**Future extension points.**

- Detected entities can set `source="detected"` and `confidence` without a schema change.
- Geometry is already JSON-compatible for polylines.
- Services are separated, so CV detection, schedule interpretation, wall reconstruction, grid references for markers and Claude-assisted label review can be added without redesigning BOQ or evidence records.

The local extraction, reconstruction and review paths use deterministic code. Optional provider-backed suggestions require their individual gates.

### Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `GRANDEE_SECRET_KEY` | dev key | Set for any non-local use |
| `GRANDEE_DEBUG` | `1` | Set `0` to disable debug |
| `GRANDEE_DB_PATH` | `backend/db.sqlite3` | SQLite file |
| `GRANDEE_MEDIA_ROOT` | `backend/media` | Private uploads |
| `GRANDEE_MAX_PDF_BYTES` | 50 MB | Upload limit |
| `GRANDEE_DB_ENGINE` | unset | Set `postgres` with the `GRANDEE_DB_*` variables for PostgreSQL |
| `GRANDEE_TESSERACT_CMD` | `tesseract` on PATH | Optional OCR binary for scanned grid labels |
| `GRANDEE_ALLOW_CLAUDE_LABEL_REVIEW` | `0` | Authorises the assisted label-review hook (no model client ships in this build) |
| `GRANDEE_ALLOW_CLAUDE_DETECTION` | `0` | Authorises Detector F (Claude-assisted detection); off by default |
| `GRANDEE_ANTHROPIC_API_KEY` / `ANTHROPIC_API_KEY` | unset | API key for Detector F; never stored in the repository |
| `GRANDEE_CLAUDE_FAST_MODEL` / `GRANDEE_CLAUDE_REASONING_MODEL` | `claude-haiku-5-5` / `claude-opus-5-5` | Detector F fast and escalation models |
| `GRANDEE_CLAUDE_CACHE_DIR` | `private/benchmarks/claude_cache` | Detector F request cache |
| `GRANDEE_CLAUDE_PRICING_JSON` | built-in estimate | Overrides Detector F per-million-token pricing |
| `GRANDEE_SIMILARITY_CACHE_DIR` | `MEDIA_ROOT/similarity-cache` | Private cache for Find Similar page renders and vector primitives |
| `GRANDEE_ANALYSIS_CACHE_DIR` | `MEDIA_ROOT/analysis-cache` | Private cache of the plan regions found on each page, keyed by the PDF's content hash, so a page is inspected once |
| `GRANDEE_WEB_PORT` / `GRANDEE_API_PORT` | `5175` / `8000` | Vite dev server port and API proxy target, if the defaults are taken |
| `GRANDEE_ENABLE_WALL_MEASUREMENTS` / `GRANDEE_ENABLE_TYPED_BOQ_LINKS` | `0` | Day 4 wall runs, opening hosts and typed links |
| `GRANDEE_ENABLE_DIMENSIONS` | `0` | Day 5 dimension evidence, calibration and measuring tools |
| `GRANDEE_ENABLE_MEASURED_BOQ` | `0` | Day 5 measurement engine, measured bill rows, Generate BOQ, review panel, typed workbook |
| `GRANDEE_ALLOW_CLAUDE_DESCRIPTIONS` | `0` | Optional AI wording suggestions for generated descriptions (also needs a key and project AI consent; never auto-applied) |
| `GRANDEE_ALLOW_CLAUDE_DIMENSIONS` | `0` | Optional AI reading of figured dimensions (also needs a key and project AI consent; proposals only) |
| `GRANDEE_ENABLE_AI_REVIEW` | `0` | Optional AI-assisted visual verification and missed-opening review experiment; needs a key and explicit project consent, and only proposes changes for human confirmation |
| `GRANDEE_AI_REVIEW_MODEL` | empty (uses `GRANDEE_CLAUDE_REASONING_MODEL`) | Server-owned model id for the AI review experiment |
| `GRANDEE_AI_REVIEW_MAX_TOKENS` / `GRANDEE_AI_REVIEW_MAX_TILES` | `2000` / `4` | Per-call output token cap and overlapping omission tiles for AI review |
| `GRANDEE_AI_REVIEW_CROP_DPI` / `GRANDEE_AI_REVIEW_MAX_SIDE` | `150` / `1400` | Contextual crop render resolution and longest side |

---

## Final extraction experiment (optional AI review, off by default)

The final extraction experiment adds an optional **AI Review** tab to Analyse Drawings. It reuses existing opening detections (a chosen analysis run or the current sheet's occurrences), groups nearby candidates into local regions, renders a clean context crop and a numbered overlay, and asks the configured Anthropic model to classify candidates, propose physical opening groups, flag likely false positives and suggest reviewer actions. An optional independent mode scans overlapping plan crops for missed openings and validates them against local geometry and existing entities. Results are proposals only: nothing is created, verified, merged, rejected or deleted until the reviewer accepts a suggestion, and every decision is audited and undoable. Crops stay in private media; requests use the existing cache and spending limits.

Enable it only deliberately with `GRANDEE_ENABLE_AI_REVIEW=1`, an Anthropic key in the environment and explicit project AI consent (the AI Review tab has the consent checkbox). The local demo leaves it off. See [docs/final-extraction-experiment.md](final-extraction-experiment.md) for the measured results, estimated costs, limitations and the recommendation (keep the flag off until a live, independently labelled evaluation is authorised). The offline evaluation harness is `scripts/eval_ai_review.py`; the browser check with a local mock model endpoint is `scripts/ai-review-e2e.mjs`.

## Historical Day 1 acceptance (15 December 2026)

Browser workflow, driven through the real UI with Playwright against the running app:

| Check | Result |
| --- | --- |
| Upload `samples/Grandee-demo.pdf` through the UI | 2 sheets, thumbnails rendered |
| Rename sheets A101/A102, revisions 01 | persisted |
| Mark 2 D01 + 2 W01 on each floor | 8 markers, no double counting |
| D01 4 × NGN 85,000; W01 4 × NGN 75,000 | NGN 340,000 + NGN 300,000 = **NGN 640,000** |
| Select D01 | sheet chips A101: 2, A102: 2; linked markers highlighted |
| Click a marker | its bill row selected |
| Remove one ground-floor door | 3 doors, **NGN 255,000**, total **NGN 555,000** |
| Undo | total restored to **NGN 640,000** |
| Drag marker, then undo | coordinates changed then restored |
| Rotate 90°, zoom, fit, reload | 4 markers remained on the sheet, aligned |
| Override D01 to 5 with reason | **NGN 725,000**, linked vs entered shown; clearing restored 640,000 |
| Corrupt PDF upload | rejected with an error toast; existing sheets/totals intact |
| Second unrelated PDF | accepted, no invented markers or quantities |
| Backend restart | project, 2 sheets, 8 markers, total 640,000 restored |
| Export workbook | 8,884-byte `.xlsx`, reopened with formulas and all 8 marker UUIDs |

Backend suite: **27 passed** at the Day 1 build; **58 passed** after the engineering review. Frontend unit suite: **6 → 24 passed**. Production build: **passed**. The engineering review and its results are in [docs/day-1-acceptance.md](day-1-acceptance.md).

Excel formulas were verified structurally by reopening the workbook with `openpyxl` and by independent Python arithmetic. This environment has no Excel/LibreOffice engine, so the formulas were not recalculated by a spreadsheet application; `fullCalcOnLoad` is set so Excel recalculates on open.

---

## Known limitations

- Single-user, no authentication or authorisation; intended for loopback only.
- Opening, wall and schedule extraction are assisted workflows. The QS verifies proposals and supplies missing evidence.
- Reference-grid generation assumes rectilinear plans (two orthogonal directions per region) and has been measured on synthetic sheets and the demo PDF only. See [docs/reference-grids.md §9](reference-grids.md#9-limitations).
- Scanned-sheet grid labels fall short of the 90% target (about 84% precision and 81% recall on held-out scans). See [docs/grid-detection.md §7](grid-detection.md#7-known-limitations).
- Sheet numbers and revisions are entered manually; text is not extracted from the PDF.
- Thumbnails are rendered client-side each session; there is no server thumbnail cache.
- Undo covers occurrences, links and bill-field edits. Creating/deleting sections or rows and editing sheet metadata are not in the undo stack; deletes require confirmation.
- Linking several markers in one request records one undo step per marker.
- Coordinates stored for PDFs with an offset page box before the review fix (none in this repository) are not migrated.
- Project/drawing delete and project rename exist in the API but are not exposed in the UI.
- The viewer is desktop-first (minimum ~980 px wide); there is no mobile layout.
- Rotated and cropped plans are covered by coordinate regressions. Confirm drawn extents on unfamiliar export layouts.
- Openings on real plans still require review. The strict common-frame grouping trial is disabled in the demo.

## Notes

- `samples/Grandee-demo.pdf` is a synthetic schematic for interaction testing, not a construction document.
- No client drawings, credentials, dashboards or prior proprietary source are included.
- Development decisions, commands and test results are recorded in [docs/build-log.md](build-log.md); the data model and extension points are described in [docs/architecture.md](architecture.md).
