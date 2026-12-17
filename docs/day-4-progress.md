# Grandee Day 4 progress — Stage 4.0 and Stage 4A

Date: 2026-12-17. Branch: `day-2-reference-grids` (base `90338d5`, worktree
additive; nothing committed, pushed, deployed or published). Stage 4B was not
started.

All existing Day 1–3.5 behaviour is preserved. `GRANDEE_ENABLE_WALL_MEASUREMENTS`,
`GRANDEE_ENABLE_TYPED_BOQ_LINKS` and `GRANDEE_PDFIUM_VECTOR_EXTRACTOR` remain
default off, and pdfminer remains the default extraction path. No measured wall
quantity is written to a live BOQ row; `Entity.boq_item` remains authoritative
for counts.

---

## 0. Independent baseline verification (before edits)

The worktree matched the readiness report's claims:

| Check | Command | Result |
| --- | --- | --- |
| Backend suite | `GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media> .venv/bin/python manage.py test core grids benchmarks similarity analysis -v 1` | **440 tests OK in 243.873 s** |
| Frontend unit suite | `cd frontend && npm test` | **14 files / 151 tests passed** |
| Migrations / checks | `manage.py makemigrations --check --dry-run`, `manage.py check` | `No changes detected`; `no issues` |

The readiness report's `docs/day-4-readiness.md` evidence was left intact.

---

## 1. Stage 4.0 — verify the existing workflow in a browser

### 1.1 Split investigation (readiness statement)

The readiness report's “split keeps 2 hosts” came from a fixture that started
with **two** hosts (one D01 door and one window) and split away from both; the
test asserted the union retained both, so there was no integrity defect in that
fixture. Two dedicated tests were added:

- `test_split_three_hosts_away_from_all_retains_each_exactly_once`: starts with
  three hosts, splits at a point away from all three; both children together
  retain all three distinct occurrence UUIDs exactly once, counts sum to 3, no
  pending resolution and lengths sum to 6.000 m.
- `test_split_intersecting_opening_queues_relationship_for_resolution`: starts
  with an opening whose footprint contains the split point. The relationship is
  assigned to the nearest child as a provisional host **and** explicitly queued
  in `location_evidence.split_resolution` (`status: pending`,
  `reason: split_intersects_opening`, parent and candidate part IDs, split
  point). `opening_host_payload` exposes
  `resolution_status: pending_split_resolution`; the Day 4 panel shows a review
  notice. The occurrence count is unchanged.

`split_wall_run` now also marks the parent run `superseded_by_split` and stores
`pending_host_resolutions` in its metadata. A deleted opening occurrence no
longer falls back to a guessed coordinate; it is queued for resolution.

### 1.2 Real-browser smoke test (Playwright + Chromium 160)

Playwright was already installed in an unrelated local project and its cached
Chromium was used; no browser dependency was added to the repository.
`scripts/day4-smoke.mjs` drives the real React UI against an isolated backend
and Vite dev server.

Servers (flags on):

```bash
cd backend
GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media> \
GRANDEE_ENABLE_WALL_MEASUREMENTS=1 GRANDEE_ENABLE_TYPED_BOQ_LINKS=1 \
  .venv/bin/python manage.py runserver 127.0.0.1:8000 --noreload
cd frontend && npm run dev
node scripts/day4-smoke.mjs --phase full --pdf <synthetic-complete.pdf> \
  --app http://127.0.0.1:5175 --api http://127.0.0.1:8000/api \
  --state <state.json> --out <full.json>
```

Result: **24 passed, 0 failed**. Driven through the real UI:

| Check | Result |
| --- | --- |
| Create project through **New** dialog | PASS |
| Upload synthetic PDF through **Upload PDF** | PASS (1190.55 × 841.89 pt) |
| Detect grids and confirm grid through Grids panel | PASS (axes A–F, 1–5) |
| Create bill section/rows and edit code, description, rate through the bill grid | PASS (D01 85,000; W01 75,000) |
| Place one D01 and two windows with the Door/Window tools linked to rows | PASS (D01 = 1, W01 = 2, total NGN 235,000.00) |
| Record stable occurrence UUIDs | PASS |
| Trace 6 m wall on B/2–4, confirm length 6.000 m and height 3.000 m | PASS (2 faces, 18.00 m² draft gross per face) |
| Host three openings and host one again through the same API | PASS (3 distinct hosts, 1 door, 2 windows; repeat POST idempotent) |
| Hosting changes no counts, money or occurrence rows | PASS (total unchanged, 3 opening entities) |
| Rename axis B → B1 through the Grid panel | PASS (`Axis B between 2 and 4` → `Axis B1 between 2 and 4`) |
| Rename leaves wall points, dimensions and opening counts unchanged | PASS |
| Zoom in ×2 and rotate 90° leave stored geometry unchanged | PASS |
| Reload restores project, renamed reference, dimensions and NGN 235,000 total | PASS |
| Select D01 row → click occurrence reference → drawing selects the occurrence | PASS |
| Excluded revision regression: add unverified D01 on second sheet, exclude → 235,000; include → 320,000; exclude again → 235,000 | PASS (API endpoints used by the UI) |
| Verify occurrences/rows and download `export.xlsx?mode=reviewed` | PASS (HTTP 200, 13,878-byte workbook; count-only path) |
| Browser console errors | none |

Flags-off phase (second backend on 8001 and Vite on 5176 against the same
isolated database):

```bash
node scripts/day4-smoke.mjs --phase flags-off --state <state.json> \
  --app http://127.0.0.1:5176 --api http://127.0.0.1:8001/api --out <flags-off.json>
```

Result: **5 passed, 0 failed**: server reports all Day 4 flags off; the Walls
toolbar action is hidden; the count bill still shows NGN 235,000.00; the D01
row still links one occurrence; the manual wall occurrence remains selectable
but the Day 4 wall panel is hidden.

Workbook formula recalculation in an actual spreadsheet engine was not run in
this environment (formula inspection and `openpyxl` reopening remain the
existing evidence); this is unchanged from the readiness report.

### 1.3 Stage 4.0 limitations / untested

- Browser smoke used a synthetic grid sheet, not a client drawing.
- PostgreSQL migration/parity remains untested (SQLite only).
- Reviewed workbook arithmetic was not recalculated in Excel/LibreOffice here.

---

## 2. Stage 4A — suggest architectural walls from vector lines

### 2.1 Implementation

Changed files:

- `backend/core/services/wall_detection.py` (new): pure geometry pipeline.
  Filters region, title/legend text blocks, short/furniture/frame strokes,
  dimension lines and confirmed original grid axes while preserving rejected
  primitive evidence; rescues a grid-axis-coincident stroke only when it forms
  a supported parallel wall pair; clusters nearly collinear fragments per
  orientation family (angles mod 180°); merges fragment gaps and opening-
  supported gaps; estimates separation bands from repeated parallel pairs;
  queries compatible neighbours with Shapely `STRtree`; pairs nearest parallel
  neighbours by perpendicular separation, shared projected length, extent
  agreement and junction support; resolves overlapping face pairs greedily;
  derives provisional centrelines and both faces; splits at genuine branch
  intersections; marks ambiguous runs with reasons; returns warnings for no
  vectors, curves, single-line plans and missing bands; implements trim,
  extend, split and merge edits.
- `backend/core/services/wall_suggestions.py` (new): cache/run persistence,
  reviewer decisions, acceptance into confirmed `WallRun` (no Entity, no BOQ
  write), rejection, editable proposals, undo history, live sheet/grid
  references, existing wall-run conflict protection.
- `backend/core/models.py` + `backend/core/migrations/0011_wall_suggestions.py`:
  `WallSuggestionRun` (unique cache key: sheet, drawing SHA-256, page, sheet
  revision, region key, settings key; result + edit history) and
  `WallSuggestionDecision` (unique accepted/rejected decision per sheet, drawing
  hash and stable candidate key).
- `backend/core/services/measurements.py`: added
  `create_wall_run_from_points` (reuses the existing confirmation path for
  proposal acceptance, preserves proposal evidence, no source occurrence) and
  split-resolution queueing.
- `backend/core/api_day4.py`: Stage 4A endpoints and `wall_suggestions_enabled`
  in `/api/day4/status`:
  - `POST /api/sheets/{sheet_id}/wall-suggestions` (`region`, `settings`,
    `refresh`)
  - `GET /api/wall-suggestions/{run_id}`
  - `POST /api/wall-suggestions/{run_id}/candidates/{candidate_id}/accept`
  - `POST /api/wall-suggestions/{run_id}/candidates/{candidate_id}/reject`
  - `POST /api/wall-suggestions/{run_id}/candidates/{candidate_id}/edit`
    (`trim`, `extend`, `split`, `merge`)
  - `POST /api/wall-suggestions/{run_id}/undo`
- Frontend: `useWallWorkspace.ts`, `WallSuggestionPanel.tsx`,
  `WallSuggestionOverlay.tsx`, `CanvasStage.tsx` (region drag + dashed overlay),
  `DrawingViewer.tsx`, `ViewerToolbar.tsx` (Walls action only when server flag
  is on), `api/client.ts`, `api/types.ts`, `Day4WallPanel.tsx` (pending split
  notice), `day35.test.ts` toolbar props, `wallSuggestions.test.ts` (3 tests).
- Tests/scripts: `backend/core/tests/test_wall_detection.py` (19 tests),
  `backend/core/tests/test_day4_measurements.py` (+2 split tests),
  `scripts/day4-smoke.mjs` (repeatable 4.0 and 4A browser checks),
  `scripts/eval_wall_suggestions.py` (anonymised private evaluation).

Key invariants:

- Candidate geometry is normalised against the unrotated page; detection runs
  in PDF points (aspect-correct). Separation is reported in **paper points** and
  `physical_thickness_m` is always `null`; no calibration from grids or
  uncalibrated thickness is performed.
- Accepting a proposal creates a confirmed `WallRun` only. It never creates an
  `Entity`, never writes `Entity.boq_item`, never creates a `BOQEntityLink` and
  never changes bill counts or money. Missing confirmed dimensions stay
  pending (`pending_dimensions`), never zero.
- Decisions are keyed by a stable geometry key; rejected and accepted proposals
  stay excluded after `refresh` reanalysis. Existing manual wall runs are never
  overwritten; an overlapping proposal is flagged and acceptance returns 409.
- Cache lookup uses drawing SHA-256 + page + sheet revision + region + detector
  settings; the vector primitive cache is reused on reanalysis.

### 2.2 Backend tests (synthetic fixtures)

`GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media>
.venv/bin/python manage.py test core.tests.test_wall_detection
core.tests.test_day4_measurements -v 2` → **32 tests OK** (19 new wall
suggestion tests + 13 wall/split/schedule/Day 5 fixture tests).

Covered synthetic scenarios: rectangle (4 paired walls), L junction (2 runs, no
branch split), T junction (parent split at branch, shared parent key), X
junction (both runs split), staggered corridor (distinct walls, no cross-corridor
pairing), rotated wing at 30° (aspect-correct 30°/120°), wall interrupted by D01
(parent run spans opening with opening gap evidence and opening ID), overlapping
grid axes (crossing grid axis rejected; grid-coincident wall face rescued; no
vertical grid candidate), no-wall legend (text block rejected, no candidates),
empty/scanned page (`no_vectors` warning, not silent “no walls”), single-line
plan and curves warnings, proposal trim/extend/split/merge, cache hit,
accept/reject/reanalyse preservation, edit split/merge/undo, manual edit count
stored on acceptance, existing manual wall run conflict, feature flag off 409,
and BOQ count/money unchanged before and after all operations.

Frontend: `npm test` → **15 files / 154 tests passed** (3 new wall suggestion
panel/overlay tests); `npm run typecheck`, `npm run lint` (0 errors, warnings
only) and `npm run build` pass.

### 2.3 Real-browser Stage 4A check

`node scripts/day4-smoke.mjs --phase walls --pdf <synthetic-walls.pdf> ...` →
**13 passed, 0 failed**: select plan region by dragging on the canvas; Suggest
walls returns 5 proposals; dashed overlay renders 5; ambiguous filter works;
selected proposal shows primitive evidence and “not a physical thickness”;
split adds a proposal and enables Undo; undo restores count; accept creates a
confirmed wall run with pending dimensions, 2 faces, no occurrence and no bill
change; reject records a decision; reanalyse preserves accepted and rejected
decisions; no console errors.

### 2.4 Evaluation on private drawings (anonymised, unlabelled)

Command (from `backend/`):

```bash
.venv/bin/python ../scripts/eval_wall_suggestions.py \
  --manifest ../private/analysis/dataset_manifest.json \
  --private-dir ../private --output ../private/benchmarks/wall_eval.json
```

Each row uses the manifest's first plan region (or whole page when none), page
1, pdfminer path, no grid axes (standalone evaluation), and one warm repeat.
Raw file names and content stay under git-ignored `private/`.

| Sheet | Class | Vector lines | Status | Candidates | Ambiguous | Cold extract s | Cold detect s | Warm detect s |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| P01 | vector plan | 7,134 | ok | 5 | 2 | 1.46 | 1.28 | 1.39 |
| P03 | vector plan (dense) | 35,395 | ok | 35 | 6 | 6.73 | 3.52 | 2.68 |
| P05 | vector plan | 3,368 | ok | 199 | 10 | 1.09 | 1.36 | 1.81 |
| P08 | hybrid plan | 2,894 | ok | 61 | 3 | 1.43 | 0.39 | 0.31 |
| P09 | vector grid plan | 22,613 | ok | 9 | 4 | 4.38 | 2.65 | 2.59 |
| P10 | vector schedule | 1,192 | no_candidates | 0 | 0 | 4.12 | 0.27 | 0.32 |
| P11 | vector schedule | 972 | ok | 10 | 7 | 6.80 | 1.10 | 0.92 |
| P12 | vector schedule | 3,747 | ok | 44 | 10 | 4.00 | 2.28 | 1.99 |
| P13 | raster/scanned | 0 | no_vectors | 0 | 0 | 0.04 | 0.00 | 0.03 |

All evaluated sheets were deterministic (same candidate IDs on repeat). P13
correctly returns `no_vectors` with the scanned-sheet warning. P10's schedule
table is rejected as text block. P11/P12 were run with no plan region (whole
page), so repeated table rules can produce proposals — the UI requires selecting
one plan region, which is the intended workflow.

Peak memory (`tracemalloc`, cold extraction + detection, `--memory`):

| Sheet | Lines | Candidates | Cold extract s | Cold detect s | Warm detect s | Peak tracemalloc MB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| P03 (dense) | 35,395 | 35 | 44.082 | 12.395 | 3.073 | 41.776 |
| P05 | 3,368 | 199 | 14.607 | 8.889 | 1.696 | 6.727 |

Synthetic fixture metrics are covered by unit tests; **human-labelled wall
ground truth does not exist yet**, so real-drawing wall precision, recall,
false splits and false merges are **unmeasured**. Opening annotations are not
used as wall truth. A split convention for future human scoring must be frozen
before scoring (one-to-one match by floor/region, reversed direction allowed,
endpoints within one annotated wall thickness and substantial longitudinal
overlap; targets ≥80% precision/recall as provisional).

### 2.5 Stage 4A limitations / untested

- Candidate volume is high on dense CAD sheets (P05 199, P08 61, P03 35 with no
  labels to distinguish real walls from repeated cabinetry, hatching or
  multi-layer line work). The UI marks ambiguous runs and requires review;
  accuracy is unmeasured.
- Curved walls and single-line plans are not proposed; the UI warns and keeps
  the manual tracing tool as the fallback.
- Title/legend/schedule rejection uses dense text-block masks and dimension-text
  proximity heuristics; a legend close to the plan could be masked or missed.
  Manual region selection mitigates this.
- Separation bands are paper-point heuristics, not physical thickness; no scale
  calibration is performed and no dimensions are assumed.
- Branch splitting splits at perpendicular centreline intersections; material or
  specification changes are not detected automatically.
- Automatic raster wall detection is not implemented; scanned sheets return a
  warning and rely on manual tracing.
- Real-drawing accuracy is unmeasured without human-labelled wall samples.
- Stage 4B (opening-host suggestions, revision invalidation) was not started.
- PostgreSQL migration parity remains untested.

---

## 3. Regression proof after Stage 4.0 + 4A

Commands and outcomes:

```bash
cd backend
GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media>   .venv/bin/python manage.py test core grids benchmarks similarity analysis -v 1
GRANDEE_DB_PATH=<isolated>.sqlite3 .venv/bin/python manage.py makemigrations --check --dry-run
GRANDEE_DB_PATH=<isolated>.sqlite3 .venv/bin/python manage.py check
cd ../frontend && npm test && npm run typecheck && npm run lint && npm run build
```

- Full backend suite: **461 tests OK in 266.254 s** (440 baseline + 19 wall
  suggestion + 2 split-integrity tests).
- Frontend: **15 files / 154 tests passed**; `npm run typecheck` passed;
  `npm run lint` exited 0 (warnings only, no errors); production build passed.
- Migrations: `No changes detected`; Django check: `no issues`.
- Browser smoke: 4.0 full **24/24**, flags-off **5/5**, 4A walls **13/13**.

## 4. Readiness statement (Stages 4.0 and 4A only)

- **Manual wall workflow (4.0):** verified in a real browser with flags on and
  off, including split integrity, grid rename, zoom/rotate/reload, excluded
  revision and reviewed count-only export. Ready for local single-user use.
- **Vector wall proposals (4A):** implemented, tested on synthetic fixtures and
  exercised in a real browser; cached, editable and isolated from the live BOQ.
  **Accuracy on real drawings is unmeasured** (no human wall labels) and
  candidate volume is high on dense sheets, so proposals remain provisional
  review aids, not approved quantities.
- **Stage 4B:** not started, as instructed.
- **Deployment/publication:** none performed.

---

# Stage 4B — suggest opening hosts and preserve revisions

Date: 2026-12-17. Stage 4B is additive on top of Stages 4.0 and 4A. Stage 4C,
4D and 4E were not started. Existing flags remain default off and
`GRANDEE_PDFIUM_VECTOR_EXTRACTOR=0`; pdfminer remains the default extractor.
No live BOQ row is written and no occurrence is created by hosting.

## 4B.1 Implementation

Changed/added files:

- `backend/core/models.py` + `backend/core/migrations/0012_host_suggestions.py`:
  - `OpeningHost` gains `status` (`active` / `stale` / `detached`),
    `evidence_version`, `geometry_snapshot`, `stale_reason` and a draft
    `approval` JSON field.
  - `HostSuggestionRun` caches host suggestions by sheet, drawing SHA-256,
    page, sheet revision, floor, region key and settings key, with an undo
    history stack.
  - `OpeningHostDecision` is an append-only audit record for confirmed,
    changed, detached and rejected host proposals, storing candidate key,
    wall run, action, evidence version, opening geometry snapshot and evidence.
- `backend/core/services/opening_geometry.py` (new): opening geometry snapshots,
  geometry-only fingerprints (labels, tags, notes and non-geometric attributes
  excluded), wall geometry fingerprints, evidence versions and parsing of exact
  opening span / hinge / jamb attributes (`opening_span`, `jamb_a`, `jamb_b`,
  `hinge_point`, `hinge_x`, `hinge_y`, `hinge_side`, `swing`).
- `backend/core/services/host_suggestions.py` (new): suggestion cache,
  scoring, tie handling, confirm/change host/detach/reject/undo, cross-project
  and revision validation, stale-geometry checks and host invalidation.
- `backend/core/services/measurements.py`: `upsert_opening_host` shared by the
  manual hosting endpoint and suggestion confirmation; project, sheet revision,
  floor and superseded-split validation; geometry snapshot/version storage;
  `opening_host_payload` exposes status/stale/evidence version/approval; draft
  measurement marks stale deductions `stale_invalidated`, counts approved
  deductions only for active approved hosts, and clears approvals when stale;
  split reassignment skips detached hosts, refreshes evidence versions and
  detects split-intersected openings from exact opening evidence (bbox, span or
  point).
- `backend/core/services/entities.py`: moving/geometry-changing an opening marks
  affected hosts stale (`opening_moved` / `opening_geometry_changed`) and
  invalidates approvals; deleting an opening marks hosts stale
  (`opening_deleted`). A label/tag change does not change the geometry
  fingerprint and does not stale the host.
- `backend/core/api_day4.py`: `host_suggestions_enabled` in `/api/day4/status`
  and endpoints:
  - `POST /api/sheets/{sheet_id}/host-suggestions` (`region`, `settings`,
    `refresh`)
  - `GET /api/host-suggestions/{run_id}`
  - `POST /api/host-suggestions/{run_id}/openings/{occurrence_id}/confirm`
  - `POST /api/host-suggestions/{run_id}/openings/{occurrence_id}/reject`
  - `POST /api/host-suggestions/{run_id}/openings/{occurrence_id}/detach`
  - `POST /api/host-suggestions/{run_id}/undo`
- Frontend: `useHostWorkspace.ts`, `HostSuggestionPanel.tsx`,
  `HostSuggestionOverlay.tsx`, `CanvasStage.tsx` (host region drag and overlay),
  `DrawingViewer.tsx`, `ViewerToolbar.tsx` (Hosts action only when server flag
  is on), `api/client.ts`, `api/types.ts`, `day35.test.ts` toolbar props,
  `hostSuggestions.test.ts` (3 tests).
- Tests/scripts: `backend/core/tests/test_host_suggestions.py` (14 tests) and
  `scripts/day4-smoke.mjs --phase hosts`.

### Scoring and tie rules

- Openings are physical occurrences (door/window/opening) queried by stable
  UUID. Wall candidates are confirmed `WallRun`s in the same project, sheet,
  sheet revision and floor, optionally filtered by the selected region.
  Superseded split parents are excluded; split parts are separate candidates.
- Exact opening evidence priority: `opening_span` attribute → `jamb_a`/`jamb_b`
  attributes → entity opening points (if present) → bbox projection → point-only.
  A door swing bbox centre is never the primary anchor: doors prefer an explicit
  `hinge_point` (or `hinge_side` with bbox corners), otherwise jamb-span
  distance; windows/openings use the exact span midpoint (sill proxy). Bbox and
  point-only fallbacks lower the score and add explicit reasons.
- Score components (heuristic, not a probability): hinge/sill distance (0.35),
  opening-span overlap with the wall segment (0.25), alignment of opening span
  with wall direction (0.15), compatible wall gap/opening evidence (0.15), wall
  context (0.10). All reasons and components are returned with every candidate.
- Competing candidates are retained. A close tie (score gap within the tie
  margin, or similar distances with near scores) stays `pending_tie` with
  `proposed_wall_run_id = null`: corner ties (`corner_tie`) and parallel corridor
  wall ties (`parallel_wall_tie`) are never forced to the nearest wall.
- Confirm/change host/detach/reject/undo are explicit decisions. Rejected
  proposals are excluded on reanalysis; undo removes the decision. Confirming a
  proposal stores an `OpeningHost` with evidence version and geometry snapshot;
  repeated confirmation of the same active wall is idempotent (same host id, no
  new decision or history entry). Changing host updates the host relationship in
  place (stable host id) and records `changed` with previous wall IDs.
- Stale geometry: confirm compares the current opening fingerprint and wall
  fingerprint/evidence version against the proposal; mismatch returns 409
  before saving. Moving/deleting an opening marks the host stale, clears any
  draft approval with an invalidation reason, and the draft breakdown reports
  `stale_invalidated` deductions and `stale_host_requires_review` faces. A label
  or tag change updates live references only; geometry version, quantities and
  bill totals are unchanged.
- One door attached to faces `a` and `b` remains one counted occurrence; live
  counts and money delta from hosting is zero.

## 4B.2 Tests

Focused backend tests:

```bash
cd backend
GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media> \
  .venv/bin/python manage.py test \
  core.tests.test_host_suggestions core.tests.test_day4_measurements \
  core.tests.test_wall_detection -v 1
```

Result: **46 tests OK** (14 new host-suggestion tests + 13 wall/split/schedule
tests + 19 wall-suggestion tests).

Full backend regression suite after Stage 4B:

```bash
GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media> \
  .venv/bin/python manage.py test core grids benchmarks similarity analysis -v 1
```

Result: **475 tests OK in 396.888 s** (461 after Stage 4A + 14 host tests).
Migrations check: `No changes detected`; Django check: `no issues`.

Synthetic scenarios covered and passing:

| Requirement | Test evidence |
| --- | --- |
| Double-leaf door | `test_double_leaf_door_confirms_once_on_two_faces` (jamb attributes, one host, faces a/b, one door counted) |
| Window on parallel corridor walls | `test_window_on_parallel_corridor_walls_stays_pending_tie` (two tied candidates, no forced host, change host, undo, detach, undo) |
| Corner tie | `test_corner_tie_stays_pending` (`corner_tie`, two tied candidates) |
| Mirrored swing | `test_mirrored_swing_uses_hinge_evidence` (hinge points at opposite jambs both match the wall) |
| Bbox centre is a poor proxy | `test_door_prefers_hinge_and_jamb_span_over_bbox_centre` (bbox near Wall B, hinge/span on Wall A; Wall A wins) |
| Confirmed manual override, change host, repeated confirmation, reload | `test_manual_override_change_host_repeated_confirmation_and_reload` (override reason recorded, idempotent repeat, GET reload preserves decision/evidence version) |
| Cross-project rejection | `test_cross_project_wall_run_is_rejected` (suggestion confirm 400; manual hosting rejects too) |
| Split across a host and 4.0 three-host invariant | `test_split_across_host_retests_three_host_invariant` (three hosts retained once, sum counts 3, lengths 6.000, intersected host pending resolution, opening at split sees both parts tied) |
| Rejected proposal preserved on reanalysis and undo | `test_rejected_proposal_preserved_on_reanalysis_and_undo` |
| Stale geometry, deduction/approval invalidation, label-only change, delete | `test_stale_geometry_invalidates_host_deductions_and_approvals` (409 stale confirm, approval cleared, `stale_invalidated`, label keeps host active and updates reference, delete marks stale) |
| One door on two finish faces, zero BOQ delta | `test_one_door_two_finish_faces_counted_once_and_boq_delta_zero` |
| Unresolved opening / flag off / status flag | `test_unresolved_without_confirmed_walls`, `test_feature_flag_off_refuses_host_suggestions`, `test_day4_status_reports_host_flag` |

Frontend: **16 files / 157 tests passed** (3 new host panel/overlay tests);
`npm run typecheck` passes; `npm run lint` exits 0 (warnings only, no errors);
production build passes.

Real-browser Stage 4B check:

```bash
node scripts/day4-smoke.mjs --phase hosts --pdf <synthetic-walls.pdf> \
  --app http://127.0.0.1:5175 --api http://127.0.0.1:8000/api \
  --out <hosts.json>
```

Result: **12 passed, 0 failed**: region drag; host suggestions for a door and a
corridor window; hinge-matched door proposed; corridor window pending tie with
two alternatives and reasons; overlay shows opening span, hinge and candidate
walls together; keyboard ArrowDown + Enter confirms one host; no occurrence
created; detach + undo; label change updates reference without staling host;
moving the opening marks host stale and invalidates its draft deduction; no bill
money change; no console errors.

Full 4.0/4A regression browser phases were re-run on the 4B build:

- 4.0 full workflow: **24/24 passed**.
- 4A walls workflow: **13/13 passed**.
- Flags-off phase: **5/5 passed** (Walls and Hosts actions hidden, count bill
  intact, Day 4 panels hidden).

## 4B.3 Labelled-set reporting

No independent human-labelled opening-to-wall host set exists in this
repository. Correct, incorrect and unresolved real-drawing assignments are
therefore **unmeasured**; the synthetic fixtures above are unit-test pass/fail
evidence, not accuracy claims. When a labelled host set is available, report
confirmed assignments (correct / incorrect), rejected proposals, unresolved
openings and pending ties separately, with the evidence version and scoring
settings recorded.

## 4B.4 Limitations / untested

- Without recorded `opening_span` or jamb/hinge attributes, doors fall back to
  bbox projection (with `hinge_side` when present) and point-only openings are
  explicitly penalised and marked ambiguous in reasons; exact opening spans
  should be recorded for production use.
- Multi-segment wall runs score the best segment; wall runs are assumed
  straight per segment, and curved walls remain unsupported (manual tracing).
- Draft deduction approvals are a placeholder field on `OpeningHost`; there is
  no Day 5 approval workflow or live BOQ deduction integration yet. Moving or
  deleting an opening clears that placeholder approval and invalidates draft
  deductions as required, but no measured area is exported or priced.
- Host suggestions do not create occurrences or BOQ links; existing manual
  hosting remains available.
- PostgreSQL migration/parity remains untested (SQLite only).
- No deployment, publication, commit or push was performed.

---

# Stage 4C — recover editable rooms from confirmed geometry

Date: 2026-12-17. Stage 4C extends the existing topology service additively on
top of Stages 4.0, 4A and 4B. Stage 4D and 4E were not started. Existing flags
remain default off and `GRANDEE_PDFIUM_VECTOR_EXTRACTOR=0`.

## 4C.1 Implementation

Changed/added files:

- `backend/core/services/wall_geometry.py`: `polygonize_room_topology` now also
  returns polygon `holes` and `has_holes` (exterior coordinates, diagnostics and
  non-billable closures unchanged).
- `backend/core/services/room_topology.py` (new):
  - derived-copy linework from confirmed wall-run centrelines (superseded split
    parents excluded; other wall runs/faces/occurrences untouched);
  - local endpoint snapping only for compatible endpoints (parallel segments
    snap only when collinear, so parallel offset walls never collapse) plus
    endpoint-to-segment snapping for small T-junction gaps; snap evidence with
    original/snapped points and move distance;
  - intersections noded with `unary_union` before `polygonize_full`;
  - eligible opening gaps closed with temporary closures only when an opening
    span/point or Stage 4A wall gap evidence covers the gap; every closure is
    marked `billable: false` and `billable_closures` is always empty;
  - room polygons with holes, centroid, paper-area preview (`pt^2`, no physical
    m²), exterior spaces (bbox minus room union, marked `space_type: exterior`,
    `is_room: false`), `touches_exterior` flag, clickable repair issues
    (dangles, cuts, invalid rings) with repair location and focus box;
  - contained-text room labels with `single` / `multiple` / `absent` status,
    numeric/area text filtered out;
  - room-to-wall-face adjacency (wall run, face A/B, side, face points, shared
    length, distance, grid reference, pending offset scale flag);
  - manual boundary parsing, split (axis/fraction or line) and merge helpers.
- `backend/core/services/room_proposals.py` (new): cache/run persistence
  (`RoomTopologyRun`), review confirmation, manual boundary correction, rename,
  split/merge, undo history, approved versions (`RoomPlanVersion`), and rebuild
  when wall geometry fingerprint changes while preserving prior approved
  versions.
- `backend/core/models.py` + `backend/core/migrations/0013_room_topology.py`:
  `RoomTopologyRun` (unique cache key by sheet, drawing hash, page, revision,
  floor, region, settings; result, wall fingerprint, history) and
  `RoomPlanVersion` (per-sheet version number, wall fingerprint, confirmed room
  snapshot, approver, note).
- `backend/core/api_day4.py`: `room_suggestions_enabled` in `/api/day4/status`
  and endpoints:
  - `POST /api/sheets/{sheet_id}/room-proposals` (`region`, `settings`,
    `refresh`)
  - `GET /api/room-proposals/{run_id}` (rebuilds if wall geometry changed)
  - `POST /api/room-proposals/{run_id}/rooms/{room_id}/correct`
  - `POST /api/room-proposals/{run_id}/rooms/{room_id}/rename`
  - `POST /api/room-proposals/{run_id}/rooms/{room_id}/review`
  - `POST /api/room-proposals/{run_id}/rooms/{room_id}/split`
  - `POST /api/room-proposals/{run_id}/rooms/{room_id}/merge`
  - `POST /api/room-proposals/{run_id}/undo`
  - `POST /api/room-proposals/{run_id}/approve`
  - `GET /api/room-plan-versions/{version_id}`
- Frontend: `useRoomWorkspace.ts`, `RoomProposalPanel.tsx`,
  `RoomProposalOverlay.tsx`, `CanvasStage.tsx` (room region drag and overlay),
  `DrawingViewer.tsx`, `ViewerToolbar.tsx` (Rooms action only when server flag
  is on), `api/client.ts`, `api/types.ts`, `day35.test.ts` toolbar props,
  `roomProposals.test.ts` (3 tests).
- Tests/scripts: `backend/core/tests/test_room_topology.py` (13 tests) and
  `scripts/day4-smoke.mjs --phase rooms`.

Invariants:

- Work is on derived copies; wall run points, wall faces, occurrences and the
  count bill are never modified. No temporary closure is billable, priced,
  persisted as a wall or counted.
- Centreline polygons are labelled as topology previews (`is_topology_preview`,
  `area_unit: pt^2`, `physical_floor_area_m2: null`).
- Approved room-plan versions are preserved in `RoomPlanVersion` when wall
  geometry changes; the run is rebuilt and reports
  `rebuilt` / `wall_geometry_changed`.

## 4C.2 Tests

Focused backend tests:

```bash
cd backend
GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media> \
  .venv/bin/python manage.py test \
  core.tests.test_room_topology core.tests.test_host_suggestions \
  core.tests.test_day4_measurements core.tests.test_wall_detection -v 1
```

Result: **59 tests OK** (13 new room-topology tests + 46 previous Day 4 tests).

Full backend regression suite after Stage 4C:

```bash
GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media> \
  .venv/bin/python manage.py test core grids benchmarks similarity analysis -v 1
```

Result: **488 tests OK in 463.298 s** (475 after Stage 4B + 13 room tests).
Migrations check: `No changes detected`; Django check: `no issues`.

Synthetic scenarios covered and passing:

| Requirement | Test evidence |
| --- | --- |
| Two rooms separated by one doorway | `test_two_rooms_separated_by_one_doorway` (2 rooms, 1 temporary closure `billable: false`, billable closures empty, opening ID, no entity/wall/bill change, exterior distinguished) |
| Open-plan space | `test_open_plan_space_is_one_room` (1 room, no closures) |
| Courtyard / holes / exterior | `test_courtyard_holes_and_exterior` (inner room without hole, outer room with hole, exterior spaces, `touches_exterior` only on outer) |
| Incomplete boundary | `test_incomplete_boundary_returns_repair_issues_with_locations` (no rooms, dangles, clickable repair location and focus box) |
| T junction, snapping and noding | `test_t_junction_snaps_local_endpoint_and_nodes_intersections` (local 2 pt snap, snap evidence ≤ tolerance, 2 rooms, divider adjacency on faces A/B, stored wall points unchanged) |
| Local snap tolerance | `test_snap_only_within_local_tolerance` (far endpoint not snapped; repair issues remain) |
| Eligible opening gap closure | `test_opening_gap_only_closed_when_opening_evidence_exists` (no door → no closure; door → closure and 2 rooms) |
| Manual correction, split, merge, undo | `test_manual_edit_split_merge_and_undo` (boundary correction, invalid boundary 400, split areas sum, merge, three undos) |
| Review, approve version, wall move rebuild, preserve prior version | `test_review_approve_version_rebuild_and_preserve_prior_version` (approve refused with no confirmed room; version 1 preserved after new divider and rebuild; version endpoint returns old rooms) |
| Labels single/multiple/absent/rename | `RoomLabelTests.test_single_and_multiple_absent_labels_and_manual_rename`, `RoomAmbiguousLabelTests.test_multiple_and_absent_labels_are_flagged` (area text ignored; multiple and absent flagged; manual rename and undo) |
| No priced wall / count bill change | `test_no_room_operation_changes_bill_or_creates_walls` |
| Flag off / status | `test_feature_flag_off_and_status` |

Frontend: **17 files / 160 tests passed** (3 new room panel/overlay tests);
`npm run typecheck` passes; `npm run lint` exits 0 (warnings only); production
build passes.

Real-browser Stage 4C check:

```bash
node scripts/day4-smoke.mjs --phase rooms --pdf <synthetic-rooms.pdf> \
  --app http://127.0.0.1:5175 --api http://127.0.0.1:8000/api \
  --out <rooms.json>
```

Result: **10 passed, 0 failed**: region drag; two rooms recovered with one
non-billable doorway closure; contained labels LIVING/KITCHEN associated;
overlay/panel show rooms, exterior, closure and wall-face adjacency; confirm and
approve version 1; split and undo; new wall triggers rebuild while preserving
approved version 1; no occurrence/wall/bill change from room operations; no
console errors.

Full browser regression phases on the 4C build:

- 4.0 full workflow: **24/24 passed**.
- 4A walls workflow: **13/13 passed**.
- 4B hosts workflow: **12/12 passed**.
- Flags-off phase: **5/5 passed** (Walls, Hosts and Rooms actions hidden; count
  bill intact).

## 4C.3 Labelled-set reporting

No independent human-labelled room-boundary set exists in this repository.
Real-drawing room recovery accuracy, false splits/merges and label-association
accuracy are **unmeasured**; synthetic tests are unit-test pass/fail evidence,
not accuracy claims.

## 4C.4 Limitations / untested

- Room polygons are centreline topology previews in paper points; physical floor
  areas require verified internal boundaries, calibration and measurement
  inputs (Day 5+).
- Exterior space is derived from the padded bounding box of the confirmed wall
  linework minus room polygons; complex open boundaries may produce more than
  one exterior polygon and are shown as non-room spaces.
- Room label association uses contained PDF text and simple numeric/area
  filtering; multiple/absent labels are flagged for manual rename.
- Wall-face adjacency uses the wall run's offset faces when scale/length is
  available and flags pending face offset scale otherwise; curved walls remain
  unsupported.
- Rebuild after a wall change recomputes all proposals for the run; approved
  prior versions are preserved, while unapproved manual room edits are reset by
  the rebuild.
- No room area is exported, priced or written to the BOQ; no temporary closure
  becomes a wall.
- PostgreSQL migration/parity remains untested (SQLite only).
- No deployment, publication, commit or push was performed.

---

# Stage 4D — parse real door and window schedules

Date: 2026-12-17. Stage 4D is additive on top of Stages 4.0–4C. Stage 4E
(plan reconciliation) was not started. Existing flags remain default off and
`GRANDEE_PDFIUM_VECTOR_EXTRACTOR=0`. No private sheet is sent externally.

## 4D.1 Implementation

Changed/added files:

- `backend/core/services/schedule_extraction.py` (new): pure extraction on the
  cached pdfminer vector page (embedded characters, words and ruled lines).
  - **Ruled-line strategy**: clusters horizontal/vertical rules in the region,
    builds row/column guides and cells.
  - **Text-alignment strategy**: groups words into row bands, derives columns
    from the header phrases and builds cells without ruled lines.
  - **Comparison**: both strategies run on the same cached primitives; a
    heuristic score chooses the strategy (mapped columns/mark rows weighted)
    and the full comparison, timings and diagnostics are returned.
  - **Guides**: editable normalised row/column guides rebuild cells.
  - **Manual mapping**: field-to-column mapping can be overridden and rows
    rebuilt with exact cell boxes derived from row box + column guides.
  - **Headers/layout**: header scan skips diagram rows above columns, supports
    multi-row headers, skips repeated heading rows, flags continuation pages,
    reports merged-cell candidates, preserves cell boxes/row box/table box and
    source text.
  - **Fields**: original mark, proposed/normalised mark, explicit quantity or
    null (zero vs blank preserved), width/height raw + numeric value, units
    (column or inferred from header), material, floor scope, schedule type
    (`counted` vs `type_only`), issues and collisions (D01 / D-01).
  - **OCR**: callback only for empty/unreadable image-heavy cells; local
    Tesseract is used only when available (`grids.detection.ocr`); otherwise
    cells are flagged `image_only_cell_ocr_unavailable`.
  - **pdfplumber**: compatibility probe on the crop when importable; records
    `available/tested/error` in diagnostics. It is not installed here
    (`ModuleNotFoundError`), so the internal strategies are used.
- `backend/core/services/schedule_service.py` (new): cache/run persistence,
  record syncing, guide edits, column mapping, record corrections with
  correction history, collision recomputation across sheet records, manual
  record creation and source highlight payloads.
- `backend/core/models.py` + `backend/core/migrations/0014_schedule_extraction.py`:
  `ScheduleExtractionRun` (unique cache key by sheet, drawing hash, page,
  revision, floor, region, settings + strategy) and `ScheduleRecord` (source
  revision/page/region/table/row/cell boxes, original/proposed/normalised mark,
  explicit qty/null, dimensions/units/material/floor scope, schedule type,
  status, issues, corrections).
- `backend/core/api_day4.py`: `schedule_extraction_enabled` in
  `/api/day4/status` and endpoints:
  - `POST /api/sheets/{sheet_id}/schedule-extractions`
  - `GET /api/schedule-extractions/{run_id}`
  - `PATCH /api/schedule-extractions/{run_id}/guides`
  - `PATCH /api/schedule-extractions/{run_id}/mapping`
  - `GET /api/sheets/{sheet_id}/schedule-records`
  - `PATCH /api/schedule-records/{record_id}`
  - `POST /api/sheets/{sheet_id}/schedule-records` (manual input path)
- Frontend: `useScheduleWorkspace.ts`, `SchedulePanel.tsx`,
  `ScheduleOverlay.tsx`, `CanvasStage.tsx` (schedule region drag/overlay),
  `DrawingViewer.tsx`, `ViewerToolbar.tsx` (Schedules action only when server
  flag is on), `api/client.ts`, `api/types.ts`, `day35.test.ts` toolbar props,
  `scheduleExtraction.test.ts` (3 tests).
- Tests/scripts: `backend/core/tests/test_schedule_extraction.py` (10 tests),
  `scripts/day4-smoke.mjs --phase schedules`,
  `scripts/eval_schedule_extraction.py` (anonymised private schedule check).

## 4D.2 Tests

Focused backend tests:

```bash
cd backend
GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media> \
  .venv/bin/python manage.py test core.tests.test_schedule_extraction -v 1
```

Result: **10 tests OK**.

Full backend regression suite after Stage 4D:

```bash
GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media> \
  .venv/bin/python manage.py test core grids benchmarks similarity analysis -v 1
```

Result: **498 tests OK in 426.662 s** (488 after Stage 4C + 10 schedule tests).
Migrations check: `No changes detected`; Django check: `no issues`.

Covered synthetic fixtures:

| Requirement | Test evidence |
| --- | --- |
| Ruled table fields and explicit zero vs blank | `test_ruled_table_fields_explicit_zero_and_blank` (qty 0 explicit, blank qty null, width/height/units/material/floor scope, source revision/page/region/table/row/cell boxes, cached repeat, no entity/wall/BOQ change) |
| Borderless table / strategy comparison | `test_borderless_table_uses_text_alignment` (ruled unavailable `insufficient_rules`, text alignment chosen) |
| Type-only schedule never infers count | `test_type_only_schedule_never_infers_count` (3 rows, all qty null, `type_only`) |
| D01 / D-01 collision | `test_d01_and_d_minus_01_collision_flagged_not_merged` (both normalised `D01`, collision flagged, original marks kept, rows not merged) |
| Merged cells, multi-row header, diagram above columns, repeated headings, editable guides | `test_merged_cells_multi_row_header_diagram_repeated_heading_and_guides` (merged candidates detected, diagrams ignored, repeated heading skipped, data rows correct, guides rebuild cells) |
| Continuation page flagged unsupported | `test_continuation_page_flagged_unsupported` (feature flagged, records marked unsupported) |
| Manual column mapping | `test_manual_column_mapping_rebuilds_records_with_source_boxes` (mapping applied, width/qty fields rebuilt, cell boxes present, invalid mapping 400) |
| Correction, manual input, source highlight, collision recompute | `test_patch_record_correction_and_collision_recompute`, `test_manual_record_validation_and_flag_off` |
| OCR only for unreadable cells | `test_ocr_only_attempted_for_unreadable_cells` (fake OCR callback fills empty cells; without OCR cells flagged `image_only_cell_ocr_unavailable`) |

Frontend: **18 files / 163 tests passed** (3 new schedule panel/overlay
tests); `npm run typecheck` passes; `npm run lint` exits 0 (warnings only);
production build passes.

Real-browser Stage 4D check:

```bash
node scripts/day4-smoke.mjs --phase schedules --pdf <synthetic-schedule.pdf> \
  --app http://127.0.0.1:5175 --api http://127.0.0.1:8000/api \
  --out <schedules.json>
```

Result: **10 passed, 0 failed**: region drag; ruled extraction of 3 rows with
strategy comparison; explicit zero vs blank and D01/D-01 collision; pdfplumber
unavailable and OCR unavailable diagnostics; source fields/boxes; overlay table
guides/rows/selected cells; select W01 and correct qty to 2 (persisted with
source highlight); apply editable guides and column mapping; add manual row M01
with blank qty preserved; no occurrence or bill change; no console errors.

Full browser regression phases on the 4D build:

- 4.0 full workflow: **24/24 passed**.
- 4A walls workflow: **13/13 passed**.
- 4B hosts workflow: **12/12 passed**.
- 4C rooms workflow: **10/10 passed**.
- Flags-off phase: **5/5 passed** (Walls, Hosts, Rooms and Schedules hidden;
  count bill intact).

## 4D.3 Private schedule extraction check (extraction only)

Command (from `backend/`):

```bash
.venv/bin/python ../scripts/eval_schedule_extraction.py \
  --manifest ../private/analysis/dataset_manifest.json \
  --private-dir ../private --output ../private/benchmarks/schedule_eval.json
```

Anonymised results (page 1, schedule bbox from the private manifest, strategy
auto, extraction only):

| Sheet | Status | Chosen strategy | Rows | Columns | Mapped fields | Schedule type | Flags/issues | Time s |
| --- | --- | --- | ---: | ---: | --- | --- | --- | ---: |
| P10 | ok | ruled | 22 | 27 | mark | type_only | diagrams ignored, repeated headings skipped, merged cells detected | 0.34 |
| P11 | ok | text_alignment | 47 | 5 | width, height, mark | type_only | diagrams ignored, merged cells detected | 0.22 |
| P12 | ok | ruled | 28 | 26 | mark | type_only | multi-row header, repeated headings skipped, merged cells detected | 0.49 |

P11 text alignment extracted 20 rows with width/height values and 43 rows with
a mark cell; P10/P12 ruled extraction mapped the mark column but header
detection on these real drawings is imperfect (header/legend rows appear in
extracted rows and several columns are unmapped). **Field accuracy is
unmeasured** because no independently checked cell set exists for these private
schedules; no plan reconciliation is claimed or attempted. Real schedules
require strategy selection, editable guides/column mapping and manual
correction.

pdfplumber compatibility: import failed on the installed environment
(`ModuleNotFoundError: No module named pdfplumber`), recorded in diagnostics as
`available: false, tested: true`. Local OCR (Tesseract) is also unavailable
here, so OCR execution is untested live and unreadable image cells are flagged
for manual input.

## 4D.4 Limitations / untested

- pdfplumber is not installed in this environment; the optional crop probe is
  implemented and gracefully reported unavailable, but its tablefinder path was
  not exercised live.
- Local Tesseract is not installed; OCR is invoked only through the existing
  local OCR hook for empty image-heavy cells and was tested with a mocked
  callback, not on a real scanned schedule.
- One schedule table per selected region; multiple tables or continuation
  pages require separate region selections and manual review (continuation
  markers are flagged unsupported).
- Real private schedules P10–P12 extracted rows but header detection/mapping is
  imperfect; no independently checked cell accuracy exists. Do not use these
  results for plan reconciliation.
- Field accuracy on labelled schedules is unmeasured; synthetic pass/fail
  fixtures are not accuracy claims.
- No schedule quantity is written to the BOQ, no occurrences are created and no
  plan reconciliation is implemented (Stage 4E not started).
- PostgreSQL migration/parity remains untested (SQLite only).
- No deployment, publication, commit or push was performed.

---

# Stage 4E — connect schedules to the editable BOQ

Date: 2026-12-17. Stage 4E is additive on top of Stages 4.0–4D. The fixture
`reconcile_schedule` service in `core/services/schedules.py` is kept unchanged;
Stage 4E is appended to the same module. All Day 4 flags remain default off
and reconciliation is only available when `GRANDEE_ENABLE_WALL_MEASUREMENTS=1`
(`schedule_reconciliation_enabled` in `/api/day4/status`). No private sheet was
sent externally and no reconciliation was run on private drawings.

## 4E.1 Implementation

- `backend/core/models.py` + migrations `0015_schedule_pairs`,
  `0016_sheet_building`:
  - `Sheet.building` (blank by default; set with `PATCH /api/sheets/{id}`).
  - `SchedulePair`: one extraction run paired to an explicit project, building,
    floor scope and sheet revision; `proposed`/`confirmed`; unique per scope.
  - `ScheduleDiscrepancy`: one row per mark key with plan count, schedule count
    (null = unknown), signed difference (plan − schedule, null when unknown),
    status (`open`, `matched`, `unknown`, `ambiguous`, `resolved`, `no_plan`,
    `no_schedule`), resolution, note, reviewer, timestamp, source fingerprint,
    stale flag/reason, scope overlap, plan sources, schedule sources, affected
    bill item IDs and an append-only event history.
- `backend/core/services/schedules.py` (Stage 4E section):
  - Pairing requires building, floor scope and revision; the run's revision must
    match (superseded revision → 400); duplicate scope → 409; one schedule per
    scope → 409. `preview_only` returns aliases (`D-01` → `D01`, entity type
    codes) and unit conversions (mm → m) without persisting.
  - Plan side: same project and revision, `counts_toward_quantities`,
    door/window/opening entities, not rejected/duplicate, building filter (when
    any sheet carries a building) and floor scope. Schedule side: explicit
    quantities only; blank quantities stay unknown, never zero.
  - A schedule *type* row associates with any number of plan occurrences; it is
    never turned into extra counts. A schedule quantity that equals
    per-floor qty × floors with fewer explicit rows than floors is flagged
    `scope_overlap` and `ambiguous`; it is not silently multiplied or combined.
  - Reconciliation fingerprints both sources; any change to a plan occurrence
    (update/delete via `entities.py`) or a schedule record (`patch_record`)
    marks matching rows stale and invalidates earlier decisions with an
    `invalidated` event.
  - Reviewer actions: `change_mark` (via `entities.update_entity`),
    `add_missing_occurrence` (refused with 409 — a schedule value alone cannot
    create an unlocated door; the UI opens the plan instead),
    `reject_false_detection` (via `takeoff.reject_entities`),
    `correct_transcription` (via `schedule_service.patch_record`),
    `governing_source` (requires `plan`|`schedule` and a note) and
    `leave_open`. Each action is recorded in the row history.
  - `reviewed_export_blocker_reasons` adds an actionable reason for open or
    ambiguous material discrepancies; `project_boq` adds a
    `schedule_discrepancies` summary so drafts keep them visible.
- `backend/analysis/review.py`: reviewed export appends schedule blockers.
- `backend/core/api_day4.py`: `POST/GET /api/projects/{id}/schedule-pairs`,
  `GET /api/projects/{id}/schedule-discrepancies`,
  `GET /api/projects/{id}/schedule-extractions`,
  `GET /api/schedule-pairs/{id}`, `POST /api/schedule-pairs/{id}/reconcile`,
  `POST /api/schedule-pairs/{id}/confirm`,
  `POST /api/schedule-discrepancies/{id}/resolve`.
- `backend/core/services/schedule_extraction.py`: an extracted row's floor
  scope now comes only from the schedule's floor column, not from the schedule
  sheet's own floor label.
- Frontend: `ReconcilePanel.tsx` (run select, building/floor/revision inputs,
  pairing list, discrepancy list, selected row with plan count, schedule count,
  signed difference, plan and schedule source highlight buttons, affected
  markers, grid references, resolution history and all reviewer actions);
  `BOQPanel.tsx` "Reconcile N" action, shown only when the server flag is on;
  `App.tsx` hand-off for "Add missing occurrence on plan" (selects the affected
  bill row, opens the plan sheet and arms the Door tool); `api/client.ts`,
  `api/types.ts`; `reconcile.test.ts` (2 tests).
- `scripts/day4-smoke.mjs --phase reconcile` (synthetic UI trace with timings)
  and flags-off phase now also asserts Reconcile is hidden.

## 4E.2 Tests

`core.tests.test_schedule_reconciliation` — **6 tests OK**:

| Requirement | Test evidence |
| --- | --- |
| 4 D01 on each of 3 typical floors = 12 counted once; schedule 11 → one +1 issue; draft BOQ shows it; reviewed export blocked with actionable reason | `test_four_per_typical_floor_is_12_once_and_schedule_11_is_one_plus_one_issue` |
| Blank schedule quantity → unknown (null count, null difference) | same test (Block B pairing) |
| Second building, unrelated schedule and superseded revision have no effect | same test (Block C pairing, revision 0 run refused 400, revision 0 plan sheet ignored) |
| Typical-floor multiplier not silently combined | `test_typical_floor_multiplier_overlap_is_flagged_not_combined` (ambiguous + scope overlap; governing source resolves with note) |
| Preview aliases and unit conversions | `test_preview_aliases_and_unit_conversions` |
| Plan 11 vs schedule 12; add the missing marker → one qty increment, issue closed, rate kept, evidence updated, workbook has exactly 12 sources | `test_plan_11_schedule_12_add_missing_marker_closes_issue_and_workbook_has_12_sources` |
| Change mark, reject false detection, correct transcription, governing source, leave open; invalidation on source change | `test_resolutions_change_mark_reject_correct_governing_and_invalidate` |
| Pairing validation, duplicates, flag off | `test_pairing_validation_duplicates_and_flags` |

Schedule records in these backend tests are created directly as synthetic
records; the browser trace below exercises real extraction from a synthetic
PDF.

Full backend suite (isolated DB/media):
**504 tests OK in 283.373 s** (498 after 4D + 6). `manage.py check`: no
issues. `makemigrations --check --dry-run`: no changes detected.

Frontend: **19 files / 165 tests passed**; `npm run typecheck` passes;
`npm run lint` exits 0 (warnings only, no errors); `npm run build` passes.

## 4E.3 Real-browser reconciliation trace

```bash
node scripts/day4-smoke.mjs --phase reconcile --pdf <synthetic-schedule.pdf> \
  --plan <synthetic-plan.pdf> --app http://127.0.0.1:5175 \
  --api http://127.0.0.1:8000/api --out <reconcile.json>
```

Result: **11 passed, 0 failed** (final run after the last frontend change).
Details, user actions and timings are in `docs/day-4-acceptance.md`.

Browser regression phases on the 4E build: full **24/24**, walls **13/13**,
hosts **12/12**, rooms **10/10**, schedules **10/10**, flags-off **5/5**
(Walls, Hosts, Rooms, Schedules and Reconcile hidden; count bill intact).

## 4E.4 Limitations / untested

- Reconciliation was not run on private schedules. P10–P12 are `type_only`
  with imperfect header mapping (4D.3), so they would reconcile as `unknown`;
  no real counted schedule has been reconciled.
- `Sheet.building` has no UI editor yet (API only). When no sheet has a
  building, the building filter is not applied to plan occurrences.
- One schedule per building/floor/revision scope; continuation pages or split
  schedules for one scope are not combined.
- Once pairings exist, schedule blockers apply to reviewed export even if the
  flag is later turned off, while the panel to resolve them is hidden. This is
  deliberately conservative.
- PostgreSQL migration parity remains untested (SQLite only).
- No deployment, publication, commit or push was performed.
