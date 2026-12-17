# Grandee Day 5 — acceptance

Date: 2026-12-17. Branch `day-2-reference-grids`, uncommitted working tree on
top of `a0c55c0`. Nothing was committed, pushed, deployed or published.

Scope: the deterministic measurement engine and its integration into the live,
editable BOQ, the Generate-BOQ workflow, review workflow, typed Excel export and
annotated PDF. All new behaviour is behind `GRANDEE_ENABLE_MEASURED_BOQ`
(default off); with the flag off every Day 1–4 count path is unchanged and
`/export.xlsx` still produces the legacy workbook.

Evidence types used below:

- **synthetic** — hand-calculable fixtures entered as confirmed values; exact
  arithmetic, not real-world detection or measurement accuracy;
- **ui** — driven through the React workspace in headless Chromium;
- **api** — the same HTTP endpoint the UI calls, called directly by the script.

## 1. Implemented functionality

| Area | What exists | Where |
| --- | --- | --- |
| Typed engine | count/length/area/volume; No., mm, m, mm², m², m³; exact Decimal conversions; restricted formula trees (no `eval`); versioned formulas; dependency order and cycle detection; rounding once | `backend/core/measurement/` |
| Records | `Measurement`, `MeasurementInput`, `MeasurementDependency`, `MeasurementAdjustment` (+ `Deduction` proxy), `DeductionApproval`, `MeasurementRevision` (extended), `MeasurementSnapshot`, `MeasurementProfile`, `RoomBoundary`, `WallJunction` | migration `0018_day5_measurement_engine` |
| Walls | centreline / face basis; internal/external faces; confirmed thickness and material only; explicit variable heights; L/T/X junction adjustments applied only when confirmed | `measurement_service.build_wall`, `measurement_setup` |
| Openings | deductions proposed from confirmed hosts; approve / reject / exclude / undo / modify (reason required) / manual; duplicates, > gross, overlaps refused or flagged; spanning openings deducted once; move/resize/remove/reassign returns approvals to review | `measurement_service` |
| Blockwork | grouped by material, thickness, floor, building, wall type, specification; unconfirmed material → *Items requiring review* | `measured_boq` |
| Finishes | internal plaster, external render, internal/external painting, user-defined face finishes; each face measured independently; reveals/soffits/jambs as independent additions when the reveal depth is confirmed | profile rules + `add_adjustment` |
| Rooms | confirmed internal boundary (manual dims / manual polygon / derived from faces under confirmed calibration); holes, voids, columns, courtyards, zones; ceiling only when confirmed; skirting less approved door interruptions (windows never automatic) | `measurement_setup`, `rooms.py` |
| Profiles | project-defined rules (basis, unit, deduction eligibility/threshold, rounding, surfaces, templates, formula version); BESMM4 provider is a refusing stub | `profile.py` |
| Live BOQ | quantity paths `count` (legacy, unchanged) / `length`·`area`·`volume` (sum of net measurements, rounded once) / `manual` (documented source); pending measured rows priced as *pending*, never zero; blank vs zero rate; NGN default | `models.BOQItem`, `boq.py` |
| Generate BOQ | drawings, building, floors, active revisions, profile, work sections, draft/confirmed; dry-run preview; idempotent; preserves user wording, rates and manual placements | `measured_boq.generate` |
| Descriptions | deterministic templates; optional AI wording suggestions validated against verified attributes (no invented numbers/materials/compliance), never auto-applied | `measured_boq.describe`, `description_ai.py` |
| Editing | insert rows/subheadings/notes, duplicate (never quantities), move, renumber, split/merge measured rows (incompatible refused), undo/redo through history, search/filter, spreadsheet paste and copy | `measured_boq`, `BOQPanel.tsx` |
| Verification | eight review statuses; central review panel (8 groups); draft vs reviewed export; reviewed export blocked on unresolved included quantities | `measured_boq.review_panel`, `analysis/review.py` |
| Bidirectional | bill quantity → measurement sheet → operand highlight on the drawing with sheet navigation; drawing element → contributions card (count, deductions per finish/face, skirting interruption) | `MeasurementSheet.tsx`, `MeasuredBoqPanels.tsx` |
| Recalculation | change → affected measurements (dependency order) → bill rows → amounts → totals; approvals invalidated; revisions kept; preview by savepoint rollback; optimistic `expected_version` | `measurement_service.recalculate_many`, `preview` |
| Excel | 10 sheets: Project Summary, Bill of Quantities, Measurement Sheets, Opening Deductions, Room Measurements, Drawing Register, Quantity References, Discrepancies, Manual Adjustments, Verification Summary; live formulas; hyperlinks; frozen headers; print areas/titles; currency formats; yellow input cells; literal user text | `workbook.py` |
| Annotated PDF | rectangles/polylines and labelled markers (bill code, reference, id prefix) for counted occurrences, measured walls and approved deductions | `annotated_pdf.py` |
| Migration safety | additive migration; parity report and command; forward/back/repeat tested | `quantity_parity.py`, `manage.py day5_quantity_parity` |

## 2. Test results (actual)

| Suite | Command | Result |
| --- | --- | --- |
| Backend baseline before Day 5 measurement work | `manage.py test core grids benchmarks similarity analysis` (serial) | 540 tests OK in 206 s |
| Backend full regression after | same, serial, isolated DB/media, `--durations 15` | **581 tests OK in 522 s** (540 previous + 22 engine + 18 BOQ + 1 migration) |
| Day 5 engine acceptance | `core.tests.test_day5_measurement_engine` | 22 tests OK |
| Day 5 BOQ integration + workbook | `core.tests.test_day5_measured_boq` | 18 tests OK |
| Migration parity/rollback | `core.tests.test_day5_migration` | 1 test OK |
| Migration / Django checks | `makemigrations --check --dry-run`, `check` | `No changes detected`; `System check identified no issues` |
| Frontend unit | `npm test` | **21 files / 183 tests passed** (7 new in `day5measure.test.ts`) |
| Type check | `npm run typecheck` | passes |
| Lint | `npm run lint` (oxlint) | exit 0, no errors; warnings only in pre-existing files (none in Day 5 files) |
| Production build | `npm run build` | passes (existing >500 kB chunk warning) |
| Browser E2E (Day 5) | `node scripts/day5-e2e.mjs …` | **33 passed, 0 failed** (21 ui, 9 api, 2 documented not-exercised notes, 1 script) |
| Workbook recalculation | `scripts/validate_workbook.py` (pycel) inside the E2E | 24 checks passed, 0 failed — **pycel only; not verified in LibreOffice/Excel** |

Slowest backend tests (s): Day 3 acceptance on the real sample 38.4; Day 5
migration forward/back/repeat 31.5; similarity duplicate searches 31.1; the
remaining top-15 are similarity, grid and analysis tests from earlier days.
The first post-change full run (968 s) ran while a frontend type check and
tests competed for CPU; the 522 s run overlapped the frontend checks for a few
minutes only. Neither is a controlled benchmark.

Note on the parallel test runner: `manage.py test --parallel` aborts with
`TypeError: cannot pickle 'traceback' object` already on the baseline; all
results here are serial runs.

### One regression found and fixed

`core.tests.test_review_regressions.PerformanceTests.test_query_counts_are_constant`
failed once (11 > 10 queries for `GET /projects/{id}/boq`). The bill now
prefetches measurements in one constant query (the same test proves the count
does not grow with project size). The cap for that URL was raised to 11 with
the reason recorded in the test.

## 3. Browser end-to-end workflow (synthetic grid sheet)

Servers: isolated SQLite and media, backend on 127.0.0.1:8010 with
`GRANDEE_ENABLE_WALL_MEASUREMENTS=1 GRANDEE_ENABLE_TYPED_BOQ_LINKS=1
GRANDEE_ENABLE_MEASURED_BOQ=1 GRANDEE_ENABLE_DIMENSIONS=1`, Vite on
127.0.0.1:5177 (`GRANDEE_WEB_PORT=5177 GRANDEE_API_PORT=8010`). Input:
`grids.synthetic.build("complete")` written to a PDF and uploaded through the
UI.

| # | Step | Via | Result |
| --- | --- | --- | --- |
| 1 | Create a project | ui | PASS |
| 2 | Upload an architectural drawing (1190.55 × 841.89 pt) | ui | PASS |
| 3 | Detect and confirm grids (A–F, 1–5) | ui | PASS |
| 4 | Doors and windows | ui | PASS — placed with the Door/Window tools; **automatic detection not exercised** (the synthetic sheet has no door symbols). Sizes confirmed via the entity endpoint (api) |
| 5 | Suggest and confirm walls | api + ui | suggestion run returned 2 candidates (api); the 6.000 × 3.000 m wall was traced and confirmed in the UI |
| 6 | Associate openings with walls | ui | PASS — 3 distinct hosts (1 door, 2 windows); wall classified through the new form (internal, Sandcrete blockwork, 0.225 m, both faces internal): gross 18 m² |
| 7 | Confirm dimensions | api | PASS — a confirmed 3000 mm height dimension associated with the wall became the height operand's source (`dimension`), gross still 18 |
| 8 | Reconcile schedules | — | **Not exercised** (no schedule on the synthetic plan; Day 4 reconcile phase 11/11 covers it) |
| 9 | Generate blockwork and finish measurements | ui | PASS — room 5 × 4 m entered in the Room dialog: floor 20 m², perimeter 18 m |
| 10 | Generate an editable BOQ | ui | PASS — Doors, Windows, Masonry and blockwork, Internal plastering, Painting, Floor finishes, Skirting; deductions approved in the measurement sheet with preview → blockwork 13.23 m²; plaster 26.46, skirting 17.1, floor 20 (remaining approvals via api) |
| 11 | Enter rates | ui | PASS — blockwork NGN 165,375.00; total NGN 619,043.00 |
| 12 | Select a measured quantity | ui | PASS — plain-English formula shown |
| 13 | Navigate to the source drawing | ui | PASS — operand highlight drawn on the wall; door contributions: count, blockwork, 2 plaster faces, 2 paint faces, skirting (api) |
| 14 | Correct a door width (0.9 → 1.0 m) | api | PASS — approval back to review, projected 13.02 |
| 15 | Dependent measurements recalculate | ui | PASS — re-approved with preview (15.12 → 13.02); blockwork 13.02, plaster 26.04 |
| 16 | Monetary amounts update | ui | PASS — blockwork NGN 162,750.00; total 619,043.00 → 530,422.00 = −2,625.00 blockwork −756.00 plaster −240.00 skirting (interruption 0.9 → 1.0 m at 2,400/m) −85,000.00 (the 1.0 m door regroups into a new, unpriced door-size row); UI total equals server after reload; after rating the new row 90,000 the total is 620,422.00 |
| 17 | Resolve review issues | ui + api | PASS — panel lists issues in the UI; reviewed export blocked (409) with reasons; after rating and verification all blocking groups 0 |
| 18 | Export the Excel BOQ | ui | PASS — draft workbook downloaded from the UI (26,663 B); reviewed export 200; annotated PDF 16,660 B |
| 19 | Independently verify workbook calculations | script | PASS with pycel (24/24, rate edited to 13,000 → grand total 626,932.00 = server 620,422.00 + 6,510.00); **not verified in a real spreadsheet engine** |
| 20 | Reload and confirm persistence | ui | PASS — total NGN 620,422.00 in UI and server; blockwork 13.02; no console errors |

The table reports the final run (fresh isolated database, after the
performance optimisations in section 4): 33 passed, 0 failed. An identical run
before those optimisations also passed 33/33. The first two attempts failed on
script problems, both fixed and
re-run from scratch: the Window tool was toggled off by a second click; the
"Review" locator matched the existing Day 3 Review button (the new button now
has an explicit accessible name). One check compared the UI total before the
page had refetched changes made through the API; the script now reloads first.

## 4. Performance measurements (this machine, SQLite, WSL2, 8 cores)

Synthetic project from `scripts/perf_day5.py` (each wall: 6 × 3 m, 1 door +
2 windows hosted, classified; one 5 × 4 m room per wall):

| Operation | 10 walls | 40 walls (before optimisation) | 40 walls (after) |
| --- | --- | --- | --- |
| Measurements / adjustments | 80 / 160 | 320 / 640 | 320 / 640 |
| Setup: walls, hosts, classify, rooms | 20.1 s | 81.8 s | 30.9 s |
| Generate BOQ (all sections) | 16.2 s | 67.7 s | **6.5 s** |
| One door resize → full dependent recalculation | 1.9 s | 1.5 s | 2.2 s |
| `GET` bill payload | 0.08 s | 0.18 s | 0.18 s |
| Typed workbook build | 3.2 s | 9.6 s | 11.1 s |
| Annotated PDF | 1.5 s | 3.0 s | 4.6 s |
| One deduction approval (incl. recalculation) | — | ~0.30 s, 81 queries | **~0.19 s, 48 queries** (measured after the opening-dimension change; the other "after" rows were measured just before it) |

Optimisations applied after the first probe: generation recalculates only new
measurements (existing ones are kept current by change hooks and only get their
grouping specification refreshed), one undo snapshot per bill row instead of
per measurement, bulk creation of derived typed links, one query for an
opening's width and height, a per-recalculation dimension cache and skipping
unchanged input writes. E2E timings (final run): upload 2.1 s, Generate BOQ dialog (preview +
generate) 2.2 s (7.7 s before the optimisations), door correction request
1.0 s; pycel recalculation of the exported workbook 1.1 s.

Generation and recalculation run synchronously inside the request; projects
with hundreds of walls will need background execution (Day 6+).

## 5. AI usage and cost

- **Runtime**: no AI model was called. Optional description suggestions are
  off by default (`GRANDEE_ALLOW_CLAUDE_DESCRIPTIONS=0`), need a key and project
  consent, and were tested only with a fake transport: 0 API calls, cost 0.
- **Development**: implemented in a Claude Code session; token usage/cost for
  the session was not available to measure from inside the session.

## 6. Failed tests

None outstanding in the final runs reported above (see section 2 for the one
regression that was found and fixed).

## 7. Untested functionality

- Real spreadsheet recalculation (LibreOffice/Excel) — unavailable here.
- PostgreSQL migration and `select_for_update` behaviour.
- Real (private) drawings through the measured workflow; all measured values
  are synthetic.
- Automatic door/window detection and schedule reconciliation inside the Day 5
  E2E (covered by Day 3/4 evidence only).
- Derived room boundaries from wall faces through the UI (API exists, tested
  only at the geometry level), junction review UI, profile editing UI, custom
  measurement UI, reveal/soffit/jamb additions in the UI.
- AI description suggestions against the real API.
- Windows setup for the Day 5 additions.
- Concurrency under true parallel writers (only the optimistic version check is
  tested).

## 8. Known limitations

- Wall material, thickness, face sides and room dimensions are user inputs; no
  automatic material classification or thickness inference (by design).
- Junction detection works on straight centreline segments; curved walls are
  unsupported.
- Generation, recalculation, workbook and PDF builds are synchronous.
- Bulk approval is ~0.2 s per deduction on SQLite.
- `Door/window` section generation calls the Day 3 count generator, which
  processes doors and windows together when either is selected.
- Changing a door's confirmed width regroups it into a separate door-size row
  (Day 3 grouping by confirmed attributes); that row needs its own rate.
- The legacy workbook (flag off) carries measured quantities as values; the
  typed workbook holds the formulas.
- Review status is an application-level state, not professional certification;
  measurement rules are project-defined, not BESMM4.

## 9. Remaining critical defects

None known that produce a wrong quantity or amount in the tested paths. Open
risks: unverified spreadsheet-engine parity outside pycel, no PostgreSQL run,
and synchronous processing for large projects.

## 10. Recommended demonstration workflow

1. Start the backend and frontend with the four Day 5 flags (section 3).
2. New project → upload a plan → set sheet number and floor → Grids → Detect →
   Confirm.
3. Place or detect doors/windows; set confirmed width/height in the inspector.
4. Wall tool → trace → *Create & confirm wall run* (length, height) → *Host on
   wall* for each opening → *Measurement classification* (position, material,
   thickness, faces) → Save.
5. Bill toolbar: **Room** (confirmed internal dimensions, adjoining walls) →
   **Generate BOQ** → *Preview changes* → *Generate bill*.
6. Expand the blockwork row → open the measurement → approve deductions
   (preview, apply) → click an operand to see it on the drawing.
7. Enter rates; change a door width; re-approve; watch quantities, amounts and
   totals update.
8. **Review** → resolve → *Export draft* (and reviewed) → open the workbook;
   **Annotated PDF**.
