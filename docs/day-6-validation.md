# Grandee Day 6 — Prompt 2 validation: user-facing gaps and exports

Date: 2026-12-18. Scope: Prompt 2 of `docs/Grandee-Day-6.md`, working from the defects in
`docs/day-6-audit.md` (D1–D16). Base commit `069a1d13f1bd265a071d6b1ec073ea0b679c4958`; all changes
are uncommitted in the working tree. Nothing was deployed, published or submitted. All runs used isolated
SQLite databases and media roots under the session scratch directory. Run outputs (JSON, workbooks, PDFs)
are in the git-ignored `private/day6-validation/`.

## 0. Outcome

| Prompt 2 item | Status | Evidence |
| --- | --- | --- |
| 1. Complete UI path for the demo | **Done for the control.** Every former API workaround now has a UI control (table in §3). The browser run makes **no API mutations** | `scripts/day6-e2e.mjs --mode control`: 31/31; `--mode walls`: 3/3 |
| 2. Door/window section selector | **Fixed.** Doors only never generates windows (or unclassified openings); skipped categories are reported | 4 backend regressions; UI note in preview and toast |
| 3. Auditable price changes | **Done.** Preview of old/new rows, counts, quantities, invalidated approvals and rate status; explicit reuse/replace/leave-unpriced; zero rates kept; "Priced subtotal" + missing-rate count in UI and workbook; quantity-only reviewed issue; refresh without reload; undo/redo | 6 backend + 6 UI regressions; E2E steps 11–18 |
| 4. Precision, rounding order, workbook recalculation | **Server and pycel verified; LibreOffice UNVERIFIED** (not installed here; CI job provided). Control: NGN 620,422.00, then 626,932.00 after the blockwork rate edit | `test_day6_control`, `PrecisionTests`, validator 28/28 (pycel) |
| 5. Browser re-run, flags off, timings, busy/duplicates/timeouts | **Done.** Legacy flags-off run 6/6; cold/warm timings recorded; double-click sends one request; a timed-out request keeps the dialog and its choices | §6 |

Updated verdicts (compare `day-6-audit.md` §0): **local demo GO** (the control now runs end to end through
the UI); **reviewed workbook GO for a pycel-checked local demo, HOLD as a claim of spreadsheet parity**
until the LibreOffice job passes; **automatic extraction HOLD** (D3/D10/D11 untouched, see §8);
**public deployment HOLD** (unchanged).

## 1. Environment and commands

Linux (WSL2), Python 3.12.14, Node 24.19.0, Django 5.2.9, django-ninja 1.4.3, openpyxl 3.1.5, pycel 1.0b30,
Playwright 1.66.0 with its bundled Chromium. LibreOffice, PostgreSQL drivers and system Chrome are not
installed.

| Check | Command (from the repository root unless noted) | Result |
| --- | --- | --- |
| Backend suite | `cd backend && .venv/bin/python manage.py test core grids benchmarks similarity analysis` (isolated `GRANDEE_DB_PATH`/`GRANDEE_MEDIA_ROOT`) | **613 tests OK, 6 skipped, 430.8 s** (581 before; the 6 skips are the LibreOffice variants) |
| Migrations / checks | `manage.py makemigrations --check --dry-run`; `manage.py check` | No changes detected; no issues |
| Frontend unit | `cd frontend && npm test` | **22 files, 199 tests passed** (183 before) |
| Type check / lint / build | `npm run typecheck`, `npm run lint`, `npm run build` | exit 0; lint warnings only (same classes as before); build passes with the existing >500 kB chunk warning (1,245 kB) |
| Control, flags on | `node scripts/day6-e2e.mjs --mode control --pdf <synthetic-complete.pdf> --app http://127.0.0.1:5177 --api http://127.0.0.1:8010/api --backend backend --downloads private/day6-validation` | **31 passed, 0 failed**; 23 UI checks, 6 read-only verifications, 1 skipped (LibreOffice); browser API mutations from the script: **0** |
| Wall suggestion → classification (D1) | same with `--mode walls` | **3/3** |
| Legacy count path, four flags off | `--mode legacy --pdf samples/Grandee-demo.pdf --app http://127.0.0.1:5178 --api http://127.0.0.1:8011/api` | **6/6** |
| Timings | `--mode timing --project <control project id>` (after a backend restart, then again) | §6.3 |
| Workbook recalculation | `backend/.venv/bin/python scripts/validate_workbook.py --xlsx … --engine pycel --edit-rate <blockwork id>=13000 --expect-total 626932.00 --pdf <annotated.pdf>` | **28/28 (pycel)**; `--engine libreoffice` → "LibreOffice (soffice) is not installed" — **UNVERIFIED** |
| Day 5 script, unchanged control | `node scripts/day5-e2e.mjs …` | 31 passed, **2 failed by design**: its reviewed export has an unpriced painting row, which the new pricing gate refuses (409); step 19 then has no workbook to validate. Superseded by `day6-e2e.mjs` |

The synthetic PDF is produced by `grids.synthetic.build("complete")` (the same fixture as Day 5). The script
loads Playwright from `PLAYWRIGHT_MODULE` (path to a `node_modules/playwright` with its Chromium installed)
or, by default, from the `playwright` package; it is not a frontend dependency.

## 2. Regressions (one per defect, written before the fix)

Backend `core/tests/test_day6_regressions.py` (30 tests, 5 LibreOffice-only skipped locally) and
`core/tests/test_day6_control.py` (2 tests, 1 LibreOffice-only). Frontend `src/components/day6.test.ts`
(16 tests). On the unmodified code 19 of the first 23 backend tests failed (the 4 passing ones document
behaviour that was already correct: rounding order, repeated deductions, no silent rate carry, preserved
priced rows); 12 of the first 13 frontend tests failed. The dimension-source and room-reject regressions were
confirmed failing against the old code before the fix.

| Defect | Regression | Fix |
| --- | --- | --- |
| D1 accepted wall run unclassifiable | UI: wall-runs list opens classification + junctions; browser `--mode walls` | `WallRunsSection` in the Walls panel; `Day4WallPanel` opens any wall run by id |
| D2 auto-apply, stale review badge | UI: default setup does not auto-apply; review/contributions keys refreshed | UI default off (server API default unchanged); `TAKEOFF_KEYS` includes review panel, contributions, measurement sheets, wall lists |
| D4 two size conventions | `OpeningSizeConventionTests` (2) | `width_m`/`height_m` read as aliases of `width_mm`/`height_mm` for grouping and descriptions |
| D5 partial sum shown as total | `PricingCompletenessTests` (3), `PricingFlagsOffContractTests`, UI `pricingLabel` | `pricing` block on the BOQ; live label and missing-rate count in the workbook; reviewed priced export refused with blank rates; quantity-only issue |
| D6 modal unreachable | UI CSS test; browser step 21 | `.modal` max-height + scroll; sticky actions |
| D7 Annotated PDF covered | UI CSS test; browser step 19 (link in viewport, clicked) | bill toolbar wraps |
| D8 no bulk completion | `BulkReviewTests` (2), UI bulk-approve test | approve-bulk (preview/apply), verify-bulk for measurements and rows, through the per-object services (each approval keeps its log entry) |
| D9 revision change silent | `RevisionChangeTests` | review panel lists walls confirmed under another revision; wall list shows it |
| D12 contributions stale | UI invalidation test; browser step 13 | as D2 |
| D13 dimension friction | `DimensionSourceTests` | confirming a dimension or association recalculates dependent measurements; target/role chosen from lists; stale copy replaced; "do not scale" note |
| D14 console 404 | browser step 22 (no console errors) | a removed row is never kept selected (undo/redo and regrouping) |
| D15 script overstated UI | — | Day 5 API steps relabelled `api`; `day6-e2e.mjs` has no API mutations |
| D16 junction/room paths | UI tests (junction review; derive refusal, accept/edit/reject) ; `RoomBoundaryRejectTests` | junction detect/confirm/reject UI; derive section on confirmed room proposals; boundary reject supersedes and excludes its measurements |
| §2 selector | `SectionSelectorTests` (4) | `generate_bill(categories=…)` |
| §3 rate decisions | `SpecificationChangeTests` (6), UI dialog tests (3) | `POST /entities/{id}/preview-change`; `rate_decision` on `PATCH /entities/{id}` |
| §4 precision | `PrecisionTests` (4), `ControlTests` | half-even emulated exactly in Excel formulas (was ROUND: 5.03 vs server 5.02) |

## 3. Item 1 — the demo through the UI

| Former workaround (Day 5 script) | UI path now used (browser step) |
| --- | --- |
| `PATCH /entities` with `width_m` | Inspector Width/Height (mm), value + Confirmed (4) |
| Wall-suggestion API call | Walls → Select plan region → Suggest walls → Accept; classify in "Wall runs on this sheet" (walls W1–W2) |
| `POST /sheets/{id}/measurements` + `/confirm` + `/recalculate` | Dimensions → Measure → Manual entry 3000 mm → Associate: wall run chosen from a list, role "height" → Confirm. Dependent measurements recalculate immediately; the measurement shows input `height` from `dimension`, gross 18 m² (6) |
| Approve remaining deductions by API | Review → "Approve N deductions…" → preview → Apply approvals (10, 15) |
| Width change by API | Inspector width 900 → 1000 → specification-change dialog → replacement rate → Apply (13) |
| Verify measurements/occurrences/rows by API | Review → Verify measurements / Confirm N occurrences / Verify ready bill rows (16) |
| Reviewed workbook and PDF by `fetch` | Export reviewed dialog (quantity-only, then priced) and the Annotated PDF / Export draft links (18–19) |

The measurement sheet shows each operand's value, unit, source and status with a "show on drawing"
highlight (12). Missing values stay "pending" (never zero); manual entry remains available when detection
fails. A derived room boundary needs a confirmed calibration covering the room and the confirmed thickness of
each adjoining wall; otherwise the endpoint refuses with the reason and the area stays pending. The new
section on a confirmed room proposal offers Derive, Accept, Edit (confirmed internal L × W) and Reject.
Rooms with voids are refused by the endpoint and must be entered as a corrected manual boundary.

## 4. Items 2 and 3 — selector and auditable pricing

- **Selector.** `doors` → door rows only; `windows` → window rows only; both → doors, windows and unclassified
  openings; neither → no count rows. Regeneration with doors only keeps an existing priced window row, its
  user wording, rate and quantity. The preview and the toast say what was not generated, e.g.
  "2 windows not generated (Windows not selected)."
- **Specification change.** Before saving a size/class/tag edit on a linked occurrence the UI calls
  `POST /entities/{id}/preview-change` (savepoint, rolled back). If the occurrence would move to another row
  the dialog shows the old row (code, description, count 1 → 0, rate) and the proposed row (count 0 → 1,
  rate status priced/zero/unpriced), the bill quantities and amounts that change, the priced sum before/after
  and each approved deduction that returns to review. Apply stays disabled until the QS chooses *reuse the
  old rate*, *enter a replacement* or *leave unpriced*. Without a decision no rate is ever carried. The edit,
  regrouping and rate decision are one undo step; undo and redo were exercised in the browser (14).
- **Zero rates.** A 0.00 rate is priced: it is reused like any other rate, never counted as missing, and
  turns the label into "Total" when it is the last unpriced row (18).
- **Labels.** The bill header, footer and workbook say **"Priced subtotal"** with "n rows without a rate"
  (and pending quantities) until every priced row has a rate. The workbook label is a live formula, so
  entering rates in Excel turns it into GRAND TOTAL; Project Summary carries the count and the label.
- **Reviewed issue.** A reviewed *priced* workbook is refused while any priced row has a blank rate (reason
  lists the rows). The Export reviewed dialog then disables "Priced" and requires an explicit "Quantity-only"
  choice; that workbook has blank rates and is marked "QUANTITY-ONLY (rates not issued)" in the title and
  Project Summary. The same gate applies to the legacy (flags-off) workbook, whose `TOTAL` row keeps its
  cell and gains a live "PRICED SUBTOTAL — n row(s) without a rate" note.
- **Refresh.** Entity, dimension, room and review actions refresh the bill, review badge, contributions,
  measurement sheets and wall lists without a reload (13: badge 18 = server 18; contributions show
  "proposed").

## 5. Item 4 — precision and rounding order

Rounding order (server `core.models.BOQItem` / `core.measurement.rounding`, mirrored in
`core.services.workbook`):

1. **Calculation layer — 9 dp.** Measurement gross, deductions, additions and net are Decimals stored to
   9 dp; nothing is rounded inside a calculation.
2. **Bill layer — once, then 3 dp.** A measured row sums its contributing nets in the row unit and rounds
   **once** with the row policy (default 2 dp for m and m², 3 dp for m³; modes half-up, half-even, up,
   down); the adjustment is added and the bill quantity is held at 3 dp. Count rows are integers plus the
   adjustment. An override replaces the derived quantity.
3. **Money layer — 2 dp per row.** Amount = bill quantity × rate, rounded half-up to 2 dp per row. Blank
   rate → no amount (missing); zero rate → 0.00. Section subtotals and the total are plain sums of row
   amounts.

The workbook uses the same order (`ROUND(SUMIFS(net lines), places)` + adjustment, then
`ROUND(quantity × rate, 2)`). Half-even had no Excel equivalent and was written as `ROUND`, giving 5.03 where
the server gives 5.02 for a 5.025 m² tie; it is now emulated exactly (half-up, minus one unit when the
scaled value is an exact .5 tie on an even digit, with a 1e-9 tolerance).

Tests: 3.333 × 2.777 = 9.255741 (9 dp) → 9.26 m² → × 1,234.57 = NGN 11,432.12; half-even ties 5.025 → 5.02
and 5.055 → 5.06; blank vs zero rate; USD project (payload currency and workbook number formats); a deduction
approved/undone three times leaves exactly one deduction.

**Unchanged Day 5 control** (`ControlTests`, and the browser run):
619,043.00 → door 0.90 → 1.00 m with a replacement rate of 90,000 for its new row, approvals re-approved →
blockwork 13.020 m² (NGN 162,750.00), plaster 26.040 m² → **priced subtotal NGN 620,422.00** with 1 row
without a rate (painting). Workbook (pycel): 10 worksheets in order, label "PRICED SUBTOTAL — 1 row(s) without
a rate", blockwork rate edited 12,500 → 13,000 → **NGN 626,932.00** (blockwork 169,260.00). In the browser
the painting row was then priced at 0.00 (label "Total", sum unchanged) and the reviewed priced workbook was
validated: 28/28 checks including every row quantity/amount, internal hyperlinks, the live missing-rate count,
the label, the 626,932.00 total after the edit and 24 annotated-PDF marker labels that all reference existing
bill rows.

**LibreOffice:** not installed on this machine and not installable without administrator rights, so the
real-engine recalculation is **UNVERIFIED**. `.github/workflows/workbook-libreoffice.yml` installs headless
LibreOffice on `ubuntu-24.04`, runs `test_day6_control`, `PrecisionTests`, `PricingCompletenessTests` and
`LibreOfficePrecisionTests`, and fails if any LibreOffice test is skipped. The validator now runs LibreOffice
with a throw-away profile that forces recalculation on load. The job has not run (nothing was pushed).

## 6. Item 5 — browser workflow, flags off, timings

### 6.1 Control (flags on), 1680 × 1050, fresh project

All 31 checks passed; zero console errors and zero failed API responses. Steps: project, upload, grid
detect/confirm, openings placed and sized in the inspector, wall traced/confirmed/hosted/classified, height
dimension from a list, room, **timeout** (request limit set to 1.5 s and the generate request delayed 4 s:
the dialog stayed open with "Painting" still unchecked and showed "The server did not answer in time. Your
entries here are kept…"), generate (a **double click sent one request**), bulk approval with preview, rates,
measurement sheet with highlight, specification change with replacement rate, undo/redo, re-approval
(620,422.00 shown without reload), review completion, reviewed export quantity-only then priced, draft and
annotated PDF by clicking the links, pycel validation, LibreOffice skipped, exclude-sheet dialog buttons inside
the viewport, reload persistence.

### 6.2 Legacy (four flags off)

6/6: Day 5 controls hidden; door placed with the Door tool and the draft bill regenerated; rate 85,000 →
"Total NGN 85,000.00"; draft workbook with the six legacy sheets; reviewed export refused with readable
reasons while the occurrence is unverified (the browser's own log line for that handled 409 is the only
console message).

### 6.3 Timings (this machine, SQLite, Vite dev server)

| Operation | First | Second / warm |
| --- | --- | --- |
| Open the demonstration project, fresh browser cache, after a backend restart (bill rows + canvas) | 1.02 s | warm reloads 0.96 / 1.08 / 1.15 s (median 1.08 s) |
| Same, second session | 1.42 s | median 1.23 s |
| Export draft workbook (download) | 0.57 s | 0.22–0.25 s |
| Annotated PDF (download) | 0.07–0.09 s | 0.12–0.15 s |
| Generate preview (dry run) | 0.21–0.27 s | 0.19–0.20 s |
| Generate bill | 1.69 s | — |
| Bulk approve (preview + apply, 16 deductions) | 3.2 s | — |
| Width-change preview → dialog | 0.52 s | — |
| App cold load (empty cache, before a project) | 1.1–2.2 s | — |
| Upload (synthetic sheet) | 1.4–1.5 s | — |
| Whole control run | 72.5 s | — |

All synchronous requests completed in well under the 120 s client limit, so no background worker was
introduced. Busy states: generate, bulk review, specification change, export reviewed and the room derive
section show a busy label and disable their buttons; each also guards against re-entry.

## 7. Contract changes to note

- Reviewed **priced** exports now require every priced row to have a rate; `?pricing=quantity_only` issues a
  marked quantity-only bill. Four existing tests that exported reviewed bills with blank rates now either
  assert the refusal and use quantity-only, or price the new rows first (`day3_acceptance` step 12 prices the
  row created by a later reclassification).
- The analysis panel no longer auto-applies by default (UI only; the API default is unchanged).
- Opening groups use millimetres: `width_m: 0.900` and `width_mm: 900` now share a row.
- A user-chosen dimension association is created confirmed.
- The legacy workbook keeps its `TOTAL` cell; the honesty note is in the adjacent cell.

## 8. Remaining limitations

- **LibreOffice/Excel parity is unverified** until the CI job runs; pycel is an independent evaluator, not a
  spreadsheet application.
- **Detection and extraction quality were not changed** (D3 window splitting and false doors on real plans;
  D10 grid coverage text, reference-grid extent on rotated sheets and label order; D11 schedule headings and
  column mapping). The automatic-extraction claim stays HOLD.
- The real-drawing rehearsal (R1/R2) was **not re-run** after these fixes; the Day 6 browser evidence is the
  synthetic control, the wall-suggestion path on the synthetic sheet and the legacy sample.
- Room derivation is unit-tested in the UI (refusal, accept/edit/reject) and the reject path in the backend;
  a successful derivation on a calibrated real room topology was **not** exercised in the browser. The
  overlay shows the centreline proposal, not the offset internal boundary; rooms with voids are refused by the
  endpoint.
- Junction review is unit-tested; the control has one wall, so no junction was reviewed in the browser.
- Bulk "Confirm N occurrences" confirms what the review panel lists; it is labelled as a decision to take only
  after checking the drawing, but it cannot judge detection quality.
- PostgreSQL was not run (no driver/credentials); Windows setup not re-run.
- Generating with all sections still creates empty Doors/Windows/Unclassified-openings sections when a
  project has no openings (pre-existing).
- The production JS bundle is still a single 1.25 MB chunk.
