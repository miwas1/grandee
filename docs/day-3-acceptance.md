# Day 3 acceptance — one workflow from drawing to verified BOQ

Day 3 integrates automatic door and window detection, Find Similar,
architectural grids / reference grids and the editable bill into one workflow:

**upload → Analyse Drawings → detected occurrences → draft BOQ → verify and
correct on the drawing → re-analyse safely → export.**

The binding engineering contract is [day-3-integration.md](day-3-integration.md),
the endpoint reference is [day-3-api-reference.md](day-3-api-reference.md), and
the measured real-drawing run is [day-3-acceptance-run.md](day-3-acceptance-run.md).

Wall reconstruction and detailed schedule reconciliation were explicitly out
of scope and are not implemented.

---

## 1. Milestone-by-milestone status

| # | Milestone | Status | Where |
| --- | --- | --- | --- |
| 1 | Analyse drawings | Implemented | `analysis/` app, `AnalysisPanel.tsx` |
| 2 | Entity classification | Implemented (API + inspector/breakdown UI; dedicated browser not built) | `Entity` fields, `GET /projects/{id}/classification`, `EntityInspector.tsx` |
| 3 | Automatic bill creation | Implemented | `core/services/takeoff.py`, `BOQPanel.tsx` |
| 4 | Quantity breakdown | Implemented | `GET /boq/items/{id}/breakdown`, `ItemBreakdown.tsx` |
| 5 | Bidirectional verification | Implemented | `BOQPanel.tsx`, `DrawingViewer.tsx`, `CanvasStage.tsx`, `EntityInspector.tsx` |
| 6 | Correction workflow | Implemented | `takeoff.py`, `EntityInspector.tsx`, `CorrectionBar.tsx`, `useReviewShortcuts.ts` |
| 7 | Coverage and review | Implemented | `analysis/review.py`, `ReviewPanel.tsx`, `ReviewOverlay.tsx` |
| 8 | Reprocessing | Implemented | `analysis/matching.py`, `analysis/services.py` |
| 9 | Excel export | Implemented | `core/services/export.py`, TopBar "Export draft" / "Export reviewed" |
| 10 | Acceptance test | Passed on real drawings | `analysis/tests/day3_acceptance.py`, `test_day3_acceptance.py` |

### Milestone 1 — Analyse Drawings

- Selection of drawings and sheets, per-sheet plan regions (auto-detected
  eligible regions, individually toggled, plus user-drawn custom regions on a
  real PDF thumbnail), entity categories (door, window), processing
  configuration (detector set with per-detector availability and reasons,
  minimum score, auto-apply, generate bill) and AI-assisted processing
  (disabled with a visible reason when no API key / flag is present).
- Cooperative execution: `POST /analysis/runs/{id}/advance` processes sheets
  within a time budget and returns progress; the UI polls and shows sheet *n*
  of *N*, current sheet, candidates, duration and errors as intermediate
  results. Cancel keeps processed sheets (`partial`).
- Results: counts by change kind and category, filterable change list, apply
  recommended (`new` + `missing`) / all / selected, dismiss, bill-impact
  summary with skipped reasons, region coverage status.
- Run history reopens any previous run.

### Milestone 2 — Entity classification

- Every occurrence carries category, subtype, drawing/sheet, floor (from the
  sheet), grid location (existing grid reference system), tag, confirmed
  attributes (`material`, `width_mm`, `height_mm`, `finish`, `fire_rating`;
  each with `value`, `confirmed`, `source`) and detection evidence.
- Unknown attributes are preserved verbatim and never filled in. Generated
  descriptions say "to be confirmed" for unknown material and size.
- `GET /projects/{id}/classification` groups occurrences by any ordered subset
  of `category, subtype, drawing, floor, grid, tag, material, dimensions`;
  unknown values are grouped under "Not recorded". The endpoint is wired in
  the client but no dedicated classification browser screen was built — the
  same fields are visible in the inspector and the bill breakdown.

### Milestone 3 — Automatic bill creation

- `POST /projects/{id}/boq/generate` creates generated sections **Doors**
  (code `D`), **Windows** (`W`) and **Unclassified openings** (`X`).
- Compatible physical occurrences are grouped by category, tag, subtype and
  confirmed attributes. Conflicting specifications (same tag, different
  confirmed attributes) stay on separate rows and every row of that tag is
  flagged `conflicting_specification`.
- Rows carry item number (`D.01`…), description, unit, quantity, rate, amount,
  drawing references, grid references, verification status and flags. Rates
  stay blank unless supplied.
- Merge rows, split a row by selected occurrences, and reassign occurrences
  between rows. Manual assignments are never moved by regeneration.

### Milestone 4 — Quantity breakdown

- `GET /boq/items/{id}/breakdown` and the expanded bill row show:
  contributing occurrences, drawing-by-drawing counts, floor-by-floor counts,
  grid locations, confirmed and pending quantities, adjustments, and rejected
  candidates.
- Double counting is prevented by construction and by matching:
  - an occurrence links to at most one row;
  - rejected occurrences never count (the link is kept as evidence);
  - sheets marked `counts_toward_quantities = false` are excluded from
    generation and reported under `excluded`;
  - overlapping plan regions in one run are deduplicated;
  - re-runs match existing occurrences by detection key or spatial overlap
    and never create a second occurrence for one symbol.
- Invariant tested: `linked_count == confirmed + pending` and
  `effective_quantity == linked_count + adjustment` unless overridden.

### Milestone 5 — Bidirectional verification

- Clicking a bill row or quantity highlights its contributing occurrences on
  the drawing, highlights the relevant grid axes, opens the first contributing
  sheet, offers previous/next contributing-sheet navigation and shows the
  detection evidence (detector, method, score, constituents).
- Clicking a drawing entity selects its bill row (scrolling it into view),
  shows its classification, tag, confirmed attributes, evidence and the
  correction actions.

### Milestone 6 — Correction workflow

Confirm, reject (with reason), restore, add missing entity (verified and
auto-placed), reclassify, change tag / subtype / confirmed attributes, move
(drag and arrow-key nudge), merge entities, split entity, Find Similar, undo
and redo. Each correction is one undoable history group; the server returns
`affected_item_ids` and recomputes all quantities, amounts and totals.

### Milestone 7 — Coverage and review

- `GET /projects/{id}/review` and the Review workspace show: unverified
  detections, possible duplicates, unclassified entities, missing references,
  conflicting classifications, unreviewed regions and empty 4×4 cells inside
  analysed regions. Any region or cell can be zoomed to, inspected on the
  drawing (region outline overlay) and marked reviewed / no entities.
- Keyboard shortcuts: `J`/`K` next/previous, `C`/`Enter` confirm, `X`/`Delete`
  reject, `U` restore, `T` tag, `1`/`2`/`3` reclassify, `F` Find Similar,
  `M` mark region reviewed, `Ctrl+Z`/`Ctrl+Shift+Z` undo/redo, `Esc` cancel —
  ignored while typing in an input.
- Verification progress is labelled as review completion and shown separately
  from detection accuracy. Accuracy is `unmeasured` unless a ground-truth
  annotation set exists, in which case precision/recall/F1 come from the
  benchmark matcher.

### Milestone 8 — Reprocessing

- Re-running preserves manual entities, confirmed/verified corrections,
  rejected detections (never re-proposed), user reclassifications, tags and
  attributes, user-written BOQ descriptions and rates.
- A re-run stops at `awaiting_review` and classifies each candidate as `new`,
  `unchanged`, `suppressed_rejected`, `kept_manual`, `class_change` or
  `missing` (an unverified previous detection no longer found). The user
  applies all or a selection; applying creates no duplicate quantities.

### Milestone 9 — Excel export

- `GET /projects/{id}/export.xlsx?mode=draft|reviewed`; the UI offers
  **Export draft** and **Export reviewed**.
- Sheets: **BOQ** (item number, description, unit, quantity formula, rate,
  amount formula, drawing references, grid references, verification status,
  flags, subtotal and total formulas, DRAFT/REVIEWED header), **Breakdown**
  (`COUNTIFS` per row × sheet with confirmed/pending/total and floor),
  **References** (one row per occurrence with stable UUID, tag, type,
  verification, source, sheet/drawing/revision/page, floor, grid reference,
  normalised coordinates, bill row code and UUID), **Adjustments**,
  **History** and **Issued references**.
- Reviewed export is refused (409 with the list of blockers) while any
  counting occurrence or bill row is unverified or stale, or a conflict is
  open. User text is always written as literal text.

### Milestone 10 — Acceptance test

The full sequence (upload, analyse, detect doors and windows, generate draft
BOQ, select an item, verify highlighted entities, delete an incorrect
detection, confirm quantity falls, add a missing entity, confirm quantity
rises, reclassify, confirm rows update, run detection again, confirm
corrections preserved, export workbook, verify formulas and references) was
run through the real API with the real ensemble detectors on
`01_Bungalow_B_Telford_BUNGALOW-01.pdf`: **128 of 128 checks passed**. The
same sequence passed on `01_Bungalow_C_Telford_P07-01.pdf` (128/128) and
`01_Bungalow_B_Haverhill_2BB.pdf` (126/126). Full numbers are in
[day-3-acceptance-run.md](day-3-acceptance-run.md).

---

## 2. Measured results

### Automated tests

| Suite | Result |
| --- | --- |
| Backend (`manage.py test core grids benchmarks similarity analysis`) | **358 tests, OK** |
| Backend acceptance (`analysis.tests.test_day3_acceptance`, private PDF present) | **1 test, OK — 128/128 checks**; skipped without the private file |
| Frontend (`npm test`, vitest) | **139 tests, OK** |
| Frontend `npm run typecheck` | OK |
| Frontend `npm run build` | OK |
| Frontend `npm run lint` (oxlint) | 0 errors, 22 pre-existing warnings |

New backend coverage includes: foundation (rejected-excluded counting, grouped
undo/redo, migration seed), takeoff (generation, merge/split/reassign,
corrections, breakdown invariants, undo/redo per operation), analysis API and
matching, review queues and export (pycel formula recalculation), and an
end-to-end workflow test on `samples/Grandee-demo.pdf`.

New frontend tests cover pure helpers: analysis run inputs/counts/filters,
takeoff breakdown and bill helpers, review shortcut mapping and queue helpers.

### Real-drawing run (Telford BUNGALOW-01, ensemble ABCD, no AI)

- 51 candidates (26 doors, 25 windows) in 12.4–18.7 s; 5 draft rows
  (D.01 12, D.02 1, D.03 13, W.01 11, W.02 14).
- Reject: D.03 13 → 12. Add missing: D.01 12 → 13. Reclassify door → window:
  D.03 12 → 11 and new W.03 (1).
- Re-run: 48 unchanged, 1 kept_manual, 1 class_change, 1 suppressed_rejected,
  0 new, 0 missing; applying changed no quantities; 52 entities stayed 52.
- Draft export: pycel-recomputed quantities, amounts, subtotals and total
  (6,250,000.00) matched the server; Breakdown COUNTIFS matched; 52 References
  rows with stable UUIDs and grid references; History (128 entries) present.
- Reviewed export: 409 while 49 occurrences and 6 rows were unverified; 200
  with REVIEWED header after confirming them.

### Browser walkthrough

The UI was driven against the real backend and `Telford BUNGALOW-01` using
Playwright (scratch database and media outside the repo): project creation,
upload, first and second analysis runs, progress, results, apply, dismiss,
region review, cancel, history reopen, rate editing, breakdown, occurrence
navigation, merge, verify, regenerate, inspector confirm/reject/restore/tag,
add marker, review shortcuts, overlay toggle and 100 % verification state.
Layout defects found at 1440/1280/1024 px were fixed (bill column overflow,
breakdown clipping, toolbar clipping, duplicate reference table, shortcut
focus bug, 404 refetch after row merge).

---

## 3. Failed tests

None in the final state. During development the following were found and
fixed rather than left failing:

- a stale 404 refetch storm after merging/deleting bill rows (frontend
  invalidation order);
- review shortcuts dying after clicking a checkbox in the review panel;
- bill impact not persisting on a reopened analysis run (`summary.bill` was
  set in memory and lost on reload);
- `apply_changes` and cancel/advance races with stale summaries.

One pre-existing harmless message (`EOF marker not found`) appears in the
backend test output from an existing corrupt-PDF test.

---

## 4. Untested features

- **Claude-assisted detection (Detector F)** — no API key or network was
  available. Availability reporting, the disabled UI state and the mocked
  client tests are verified; live calls and live cost are untested. No real
  Claude request was made anywhere in Day 3.
- **Tesseract OCR** — not installed; the OCR path of text-assisted detection
  and grid label reading remains untested live.
- **Detection accuracy** — no ground-truth annotations exist, so precision,
  recall and F1 are `unmeasured`. Review completion is not accuracy.
- **Committed browser automation** — the Playwright walkthrough was run
  manually from a scratch script; there is no browser E2E suite in the repo.
- **PostgreSQL** — tests and the acceptance run use SQLite; migrations are
  PostgreSQL-compatible by construction but were not run against PostgreSQL.
- **Windows setup** — documented, not re-verified on Windows in this pass.
- **Sheet exclusion toggle in the UI** — `PATCH /sheets/{id}`
  `counts_toward_quantities` is implemented and tested on the backend, and
  the Analyse panel badges excluded sheets, but there is no UI control to
  toggle it.
- **Classification browser** — the grouping endpoint is tested but no screen
  consumes it.
- **Cancel while an advance request is in flight** — the UI now disables
  apply/dismiss for cancelled runs; the backend race itself is only covered
  by partial-run tests, not by a live concurrent request.

---

## 5. Limitations

- **Detection quality is not production-ready.** On Telford BUNGALOW-01 the
  13 single-swing doors look right, but by eye none of the 13 "sliding door"
  candidates is a real door, many of the 25 window candidates are furniture
  or wall edges, and the front door and French doors were missed. The draft
  bill needs full review. The ensemble's provisional ranking is based on
  operational metrics only until annotations exist.
- **Single-sheet advance latency.** A one-sheet drawing can block one
  `advance` call for 13–19 s (the time budget applies between sheets), so the
  UI receives no intermediate progress during that call.
- **Rows created by a correction have no rate.** Reclassifying into a new
  row or splitting a row copies the rate for splits; a newly created
  reclassification row starts blank, so the total drops until a rate is set.
- **Reclassify keeps the subtype**, so a reclassified door can appear as
  "window, sliding"; the user can change the subtype separately.
- **Review "restore" shortcut** restores the last rejection in the current
  panel session only; the breakdown list can restore any rejected candidate.
- **Arrow-key nudge** moves the marker position (`x`/`y`) but not the bbox.
- **Move for points-only occurrences** uses a default symbol box for
  duplicate matching; a moved marker without a bbox is matched by centre
  proximity.
- **Undo recreates a deleted bill row but not its `QuantityAdjustment` audit
  rows**, which were deleted with it.
- **AI-assisted processing** is local-first and opt-in only; when
  unavailable the run records why and continues with local detectors.
- **Performance** is single-user, loopback-bound, with a synchronous
  cooperative runner (no Celery/Redis); large multi-sheet runs are limited by
  the advance budget and per-sheet detection time.
- **Lint** still reports 22 pre-existing warnings in untouched Day 1–2 files.

---

## 6. How to reproduce

```bash
# Backend
cd backend
.venv/bin/python manage.py makemigrations --check --dry-run
.venv/bin/python manage.py test core grids benchmarks similarity analysis

# Real-drawing acceptance (requires private dataset)
.venv/bin/python manage.py test analysis.tests.test_day3_acceptance -v 2

# Frontend
cd ../frontend
npm run typecheck && npm test && npm run build && npm run lint
```
