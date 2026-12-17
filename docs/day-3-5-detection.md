# Grandee Day 3.5 — detection measurement, safety and annotation queue

Date: 2026-12-17. Scope: Prompt 2 of `docs/Grandee-Day-3.5.md` (F-05, F-02/13,
F-09/10/14/16, F-06, annotation queue and reporting). No paid calls, no model
training, no network requests; manual takeoff is unchanged. Private drawings,
renders and annotations stay under the git-ignored `private/` directory.

## Verification commands (exact)

All backend commands used an isolated SQLite database and media root:

```bash
cd backend
GRANDEE_DB_PATH=/tmp/claude-1000/s/897824200184/scratchpad/day35p2.sqlite3 \
GRANDEE_MEDIA_ROOT=/tmp/claude-1000/s/897824200184/scratchpad/day35p2-media \
.venv/bin/python manage.py test -v 1

GRANDEE_DB_PATH=/tmp/claude-1000/s/897824200184/scratchpad/day35p2.sqlite3 \
.venv/bin/python manage.py makemigrations --check --dry-run
GRANDEE_DB_PATH=/tmp/claude-1000/s/897824200184/scratchpad/day35p2.sqlite3 \
.venv/bin/python manage.py check

# Synthetic detection fixture (standalone script, local only)
GRANDEE_DB_PATH=/tmp/claude-1000/s/897824200184/scratchpad/day35p2.sqlite3 \
GRANDEE_MEDIA_ROOT=/tmp/claude-1000/s/897824200184/scratchpad/day35p2-media \
.venv/bin/python /tmp/claude-1000/s/897824200184/scratchpad/day35_synth_bench.py

# Fresh raw detector counts on the development split (no human GT)
GRANDEE_DB_PATH=/tmp/claude-1000/s/897824200184/scratchpad/day35p2.sqlite3 \
GRANDEE_MEDIA_ROOT=/tmp/claude-1000/s/897824200184/scratchpad/day35p2-media \
.venv/bin/python manage.py evaluate_detectors --split development \
  --output-dir ../private/benchmarks/detector_evaluation-day35 --no-crops --quiet

# Find Similar on the assistant-labelled reference (seed excluded in code)
GRANDEE_DB_PATH=/tmp/claude-1000/s/897824200184/scratchpad/day35p2.sqlite3 \
GRANDEE_MEDIA_ROOT=/tmp/claude-1000/s/897824200184/scratchpad/day35p2-media \
.venv/bin/python manage.py evaluate_similarity \
  --output ../private/benchmarks/similarity-day35 --case <case-id>
```

Frontend checks:

```bash
cd frontend
npm test
npm run typecheck
npm run lint
npm run build
```

Final results: backend full suite **419 tests OK in 500.855 s** (two small
regression tests added immediately afterwards — adjacent windows in detector B
and incompatible-centre Bezier chaining — were also run focused and passed);
frontend **13 files / 149 tests passed**, typecheck passed, lint 0 errors
(pre-existing warnings only), production build passed. Migrations check: `No
changes detected`; Django check: `no issues`.

## 1. F-05 — identity reconciliation (UUID ↔ SHA-256)

Implemented in `backend/benchmarks/metrics.py` (`IdentityResolver`,
`IdentityError`), `backend/benchmarks/annotations.py` (preserves/validates
`identity_map` and `file_revision`) and `backend/benchmarks/services.py`
(export writes `identity_map` with `drawing_id`, `sha256`, `file_revision`,
`page_number`, `region`, plus document `file_revision`; import keeps existing
annotations and the map).

- Identity is resolved through explicit aliases: each document contributes its
  `drawing_id` and `sha256`, and `identity_map` entries can link further aliases
  at document, page or region scope.
- The match scope is `(document_root, file_revision, page, region)`. A different
  page, revision or region does not cross-match.
- Unknown prediction identity raises `IdentityError` visibly instead of
  silently scoring 0 TP.
- Tested: DB UUID export vs CLI SHA-256 prediction gives **TP=1, FP=0, FN=0**;
  different page gives **TP=0, FP=1, FN=1**; unknown identity raises; revision
  and region mismatches do not match; export→import preserves annotations.

## 2. Rendering and per-page scan evidence

- `benchmarks/rendering.py`: `render_page_bgr` no longer double-swaps channels.
  pypdfium2 returns BGR on this build; RGB/RGBA modes are converted only when
  reported. Test with a red/blue patch: red BGR `(0,0,255)`, blue BGR
  `(255,0,0)`; saved PNG decoded back is still red/blue, matching PDF.js
  browser RGB display; `crop_region_from_pdf` agrees.
- Replaced `page_count > 5` scanned-book shortcut in
  `benchmarks/discovery.py` and `benchmarks/detector_service.py` with
  per-page `scan_evidence` (mode, vector segments/text, image coverage, blue
  background/ink/line fractions from that page alone). `inspect_page` never
  renders other pages to classify one page.
- Tested: six-page vector CAD set → all pages vector, not scan, floor-plan
  regions present; seven-page scan → all pages scan; mixed 5 vector + 1 scan
  file → each page classified on its own evidence; vector page in a six-page
  book does not invoke scan visual rendering.

## 3. F-02/13 — window boxes, Bezier doors and ensemble

- Detector B (`detector_b.py`): candidate bbox is bounded by local frame
  evidence only (glazing lines, end caps, mullions); wall continuation lines
  are context evidence and never inflate the bbox. Assembly merging now requires
  the same frame line count and tighter gaps, keeping adjacent windows distinct.
  On the original synthetic fixture B's bbox changed from wall-spanning
  `[0.133, 0.362, 0.717, 0.388]` to local `[0.55, 0.3625, 0.7167, 0.3875]`.
- Bezier chaining (`vector_geometry.py: chain_curves`): adjacent cubic Bezier
  runs are chained only when endpoints agree (reversed directions supported),
  joint tangents are within 35°, and fitted circle centres/radii are compatible.
  This fixes the audited two-segment Bezier case where A and C scored **0/5**.
  Current result on the same five-door two-segment fixture: **A 5/5, C 5/5**
  (recorded separately below). Rotated (90°/180°), mirrored, reversed and
  double-leaf (`mirrored_swing`) cases pass; closed-circle and rounded-corner
  furniture negatives produce no door candidates.
- Detector C (`detector_c.py`): leaf score is now
  `max(0, 1 - abs(leaf_length - 1.0)/0.45)` instead of the inverted
  `1 - leaf_length/1.35`.
- Ensemble G (`detector_g.py`): shared-evidence comparison now checks values,
  not just key names; diversity/agreement bonuses use distinct detection
  methods (a single-detector duplicate cluster gets **0** bonus). Cluster bbox
  is taken from the most specific strong member and huge outlier boxes are
  ignored for bbox union (listed in `bbox_outliers_ignored`), preserving a
  strong small candidate when another detector emits a very large box. A
  reversible switch exists: `options={"exclude_detector_keys": ["B"]}` disables
  B's contribution; removing it restores the original ensemble.
- Synthetic fixture re-test at `IoU >= 0.50` (5 doors including 2-seg
  rotated/mirrored/reversed arcs, 4 windows):

| Detector | Category | TP | FP | FN | Precision | Recall | F1 | Duplicates | Time (s) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | door | 5 | 0 | 0 | 1.000 | 1.000 | 1.000 | 0 | 0.157 |
| A | window | 0 | 0 | 4 | 0.000 | 0.000 | 0.000 | 0 | — |
| B | window | 4 | 0 | 0 | 1.000 | 1.000 | 1.000 | 0 | 0.049 |
| B | door | 0 | 0 | 5 | 0.000 | 0.000 | 0.000 | 0 | — |
| C | door | 5 | 0 | 0 | 1.000 | 1.000 | 1.000 | 0 | 0.036 |
| C | window | 4 | 0 | 0 | 1.000 | 1.000 | 1.000 | 0 | — |
| G (A+B+C) | door | 5 | 0 | 0 | 1.000 | 1.000 | 1.000 | 0 | 0.057 |
| G (A+B+C) | window | 4 | 0 | 0 | 1.000 | 1.000 | 1.000 | 0 | — |

Window F1 for B alone, C alone and ensemble G is **1.000** (target ≥ 0.90).
This is a clean synthetic fixture, not real-drawing accuracy. Sheet:
`synthetic_fixture.pdf` page 1 (single synthetic sheet); manual edits 0.

Old audited case recorded separately: before the chaining fix, five doors drawn
as two connected 45° cubic Bezier segments scored **0/5 for both A and C**;
after chaining the same geometry scores **5/5** for both (0 FP).

## 4. F-05/09/10/14/16 — interaction, polling and grid geometry

- Find Similar gallery (`SimilarityPanel.tsx`) consumes its arrow/Space/A/R/
  Enter keys (`preventDefault`, `stopPropagation`, native
  `stopImmediatePropagation`) and still consumes A/R on accepted/rejected rows
  without re-deciding. App-level A/R is ignored while focus is inside the
  similarity, grid, analysis or review panel.
- Marker nudging (`DrawingViewer.tsx`, `lib/takeoff.ts: MARKER_ARROWS`) now maps
  `ArrowUp` to `[0, +1]` in stored PDF coordinates (y up) and `ArrowDown` to
  `[0, -1]`. `movedEntityPatch` translates `entity.bbox` by the same delta;
  backend `entities.update_entity` also translates bbox when only x/y move
  (clamped at page edges; explicit bbox still wins). Tested in Vitest and API.
- `App.tsx` now respects `selectedItemId` when adding an occurrence even after
  generated sections exist (explicit selected row wins over auto-placement).
- Find Similar server tests added: rejecting an already rejected match is
  skipped; accepting an already linked verified match changes no count and
  creates no duplicate. Existing rerun/no-duplicate tests remain.
- Cache invalidation: `useSimilarityWorkspace` now uses
  `useInvalidateTakeoff` (refreshes bill, breakdown, review, classification,
  analysis and references). Vitest proves breakdown/review/item-summary keys
  are invalidated.
- Polling cleanup: closing Find Similar cancels its advance loop; `startFromEntity`
  / `startFromCandidate` cancel a prior loop; `useAnalysisWorkspace.openRun`
  re-checks its token after `getAnalysisRun` so a stale response cannot win.
  Vitest covers the stale openRun race and panel-close cancellation.
- Grid geometry: family angle uses doubled-angle circular mean
  (`references.py:_circular_mean_deg`) so 0.15°/179.85° axes are ~0° (not 90°);
  `_segment_cells` samples interior points clear of the endpoint tolerance, so
  a wall from axis 2 to 3 inside bay B-C has exactly one bay; rotated-plan
  local frame assignment works with reversed axis directions; `_is_border`
  respects non-zero CropBox origin; `delete_axis` undo restores original axes
  before derived axes so `derived_from` survives.
- Manual reference correction: `GridPanel` now shows a manual fallback when
  detection fails or finds no grid (draw axes with Add axis, type labels;
  references recompute). API test proves manual axes produce
  `Grid A-B/1-2` references when automatic detection returned no systems.

## 5. F-06 — Detector F safety and budget

- Server-owned policy in `grandee/settings.py` and
  `benchmarks/detectors/detector_f.py: claude_config`: endpoint, API key,
  models, pricing (`GRANDEE_CLAUDE_PRICING_JSON`), cache path, max calls, max
  cost, workers, token cap and timeout come from Django settings/environment.
  Client options are allowlisted (`SAFE_CLIENT_OPTIONS`); malicious
  `base_url`, `cache_dir`, `max_cost_usd`, `max_calls`, `pricing` and `api_key`
  options are ignored (tested).
- Unknown model pricing returns `None` and fails closed with
  `error="unknown_pricing"` before any outbound call.
- Project consent: `Project.ai_enabled` (default **False**, migration
  `core/0009_project_ai_enabled.py`) is checked on every Detector F invocation
  in both `detector_service` and `detect()`; contexts carry `project_id`.
  Denied/revoked consent makes **0** outbound calls and returns `ai_calls=0`.
- Timeouts/transport exceptions are caught in `ClaudeClient.call` and returned
  as a failed result (`timeout: ...`), never uncaught. Preflight image-token
  estimate uses PNG pixel dimensions (~1 token/750 px) when the header is
  present.
- Tests use only local mock transports and assert disallowed requests make no
  outbound calls: unknown pricing, disabled detector, no project consent,
  revoked consent, API request without consent with unsafe options.

## 6. Private annotation queue

Prepared outside Git at `private/annotations/queue/day35-queue.json` with blank
per-sheet templates in `private/annotations/queue/templates/` and guide
`docs/annotation-guide.md`.

- 8 suitable real floor-plan sheets: 4 development (families wandsworth,
  haverhill_bungalow_bc ×2, telford_bungalow_b) and 4 held out (telford_bungalow_c,
  haverhill_twostorey_ab, stalbans_twostorey, hk_module_grid). No project family
  crosses the split. CMHC scanned pages were not selected (low suitability; prior
  assistant similarity boxes on pages 14/16).
- Prior development exposure reported in the queue file: all four development
  sheets were used in prior local detector debugging/predictions; DEV-02,
  DEV-03 and DEV-04 (Haverhill 2BB p1, Telford BUNGALOW-01 p1, Haverhill 3BB
  p1) were previously inspected by an assistant for
  `private/annotations/similarity_reference.json`. Held-out selected sheets
  have no prior assistant annotation exposure. The similarity reference is
  **assistant-labelled, not human truth**.
- Queue is blind (no predictions), requires reviewers to mark every eligible
  opening, exclusions and ambiguous regions before seeing predictions, never
  auto-confirms model output, and requires a separate reviewer for completion.
  Held-out sheets are not for tuning.

## 7. Results

### Synthetic (clean synthetic fixture, exact GT)

See the table in section 3: A door F1 1.000, B window F1 1.000, C door/window
F1 1.000, G door/window F1 1.000; 0 false positives, 0 duplicates, 0 manual
edits. These numbers describe the synthetic fixture only.

### Assistant-labelled real sheets (Find Similar)

These are assistant visual-inspection labels, **not independent human
verification**; real-sheet accuracy is **unknown** until the human queue is
completed. Find Similar seed example is excluded from both ground truth and
predictions (`exclude_seed_from_page`), so each case's GT is one lower than the
raw file. Threshold 0.6; one-to-one assignment IoU ≥ 0.30. `manual_actions` is
the script's estimate (2 per GT object), not measured human editing time.

| Case (class) | Sheet/page | GT after seed exclusion | TP | FP | FN | Precision | Recall | F1 | Dup | Manual actions (est.) | Cold s | Warm s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| haverhill_2bb_single_doors (door, raster) | Haverhill 2BB p1 | 5 | 5 | 0 | 0 | 1.000 | 1.000 | 1.000 | 0 | 10 (user 4) | 3.11 | 1.34 |
| haverhill_3bb_cross_drawing (door, raster) | Haverhill 3BB p1 | 9 | 7 | 1 | 2 | 0.875 | 0.778 | 0.824 | 0 | 18 (user 9) | 3.77 | 1.88 |
| telford_b_two_floors (door, vector) | Telford B p1 | 11 | 9 | 5 | 2 | 0.643 | 0.818 | 0.720 | 0 | 22 (user 13) | 15.11 | 16.31 |
| haverhill_2bb_windows (window, raster) | Haverhill 2BB p1 | 1 | 1 | 1 | 0 | 0.500 | 1.000 | 0.667 | 0 | 2 (user 5) | 4.79 | 1.94 |
| haverhill_2bb_windows_plan_region (window, raster) | Haverhill 2BB p1 | 1 | 1 | 2 | 0 | 0.333 | 1.000 | 0.500 | 0 | 2 (user 6) | 6.12 | 1.81 |
| cmhc_scanned_windows (window, scanned) | CMHC p14 | 3 | 3 | 12 | 0 | — | — | — | 0 | 10 total (user 33) | 5.72 | 2.20 |
| cmhc_scanned_windows (window, scanned) | CMHC p16 | 2 | 1 | 15 | 1 | — | — | — | 0 | (above) | 4.39 | 1.96 |
| cmhc_scanned_windows_plan_region (window, scanned) | CMHC p14 | 3 | 3 | 14 | 0 | — | — | — | 0 | 10 total (user 33) | 3.98 | 1.30 |
| cmhc_scanned_windows_plan_region (window, scanned) | CMHC p16 | 2 | 2 | 15 | 0 | — | — | — | 0 | (above) | 4.80 | 1.20 |

Case-level totals for the scanned cases: `cmhc_scanned_windows` P 0.129 / R
0.800 / F1 0.222 (4 TP, 27 FP, 1 FN); `cmhc_scanned_windows_plan_region` P
0.147 / R 1.000 / F1 0.256 (5 TP, 29 FP, 0 FN). Duplicate matches within search
were 0 for every completed case. No repeated-search overlap case exists in the
reference (not measured).

### Detector raw counts on real development sheets (no human GT)

Fresh `evaluate_detectors --split development` run. These are raw counts and an
internal duplicate proxy only; **precision, recall and F1 are unmeasured /
unknown** because no human reference annotations exist. Manual corrections are
unmeasured.

| Detector | Door count | Window count | Duplicate proxy | Duration s | Accuracy status |
| --- | ---: | ---: | ---: | ---: | --- |
| A | 43 | 0 | 2 (4.7%) | 1.56 | unmeasured_no_reference_annotations |
| B | 0 | 96 | 0 (0.0%) | 1.63 | unmeasured_no_reference_annotations |
| C | 14 | 60 | 0 (0.0%) | 2.71 | unmeasured_no_reference_annotations |
| D | 7 | 21 | 0 (0.0%) | 5.89 | unmeasured_no_reference_annotations |
| E | 0 | 0 | 0 (0.0%) | 0.08 | unmeasured_no_reference_annotations |
| F | 0 | 0 | 0 (0.0%) | 0.00 | unmeasured_no_reference_annotations (disabled) |
| G AB | 42 | 93 | 1 (0.7%) | 4.07 | unmeasured_no_reference_annotations |
| G ABC | 42 | 113 | 1 (0.6%) | 7.23 | unmeasured_no_reference_annotations |
| G ABCD | 49 | 134 | 1 (0.5%) | 13.22 | unmeasured_no_reference_annotations |

By sheet: A produced 12 on Wandsworth p1 and 31 on Telford B p1; B produced 29
on Wandsworth p1 and 67 on Telford B p1; C produced 28 on Wandsworth p1 and 46
on Telford B p1; D produced 14 on Haverhill 2BB p1 and 14 on Haverhill 3BB p1.
Report: `private/benchmarks/detector_evaluation-day35/detector_evaluation.json`.
Held-out split was deliberately **not** run.

### Human-verified

None. All 77 private pages remain `unannotated`; the eight-sheet queue is
pending human annotation and independent completion review. Therefore real
detector and Find Similar accuracy is reported as **unknown**.

## Failures / untested paths

- Full `evaluate_similarity` run (all 8 cases) exceeded a 280 s timeout and was
  terminated (exit 143); per-case runs completed 7 of 8 cases. The
  `telford_b_any_rotation` case (any-angle rotation search) exceeded its 100 s
  per-case timeout and was terminated; its metrics are **not measured**.
- Real human ground truth does not exist; all real-sheet metrics above are
  assistant-labelled or raw counts only.
- Held-out evaluation was not run (kept untouched for the final human-labelled
  evaluation).
- Detector F live Anthropic API behavior remains **untested** by design; only
  local mocks were used, with zero outbound calls on all disallowed paths.
- `evaluate_similarity` reference has no overlapping-template
  `overlap_example`, so repeated-search duplicate occurrences could not be
  measured in this run.
- The provider PNG red/blue agreement was tested in Python (pypdfium2 render,
  crop and PNG round-trip); a pixel comparison against a live PDF.js browser
  canvas was not run (no Chrome/Chromium binary in this environment). The PNG
  check confirms the provider output uses standard RGB for display, matching
  PDF.js's convention.
