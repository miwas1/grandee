# Grandee Day 6 — Prompt 1 independent audit

Date: 2026-12-18. Auditor role: release engineer / construction-technology reviewer / QS.
Scope: Prompt 1 of `docs/Grandee-Day-6.md` only. **No application file was modified, nothing was
committed, pushed, deployed or submitted.** Private evidence (drawing crops, overlays, screenshots,
browser action log, test logs, exported workbooks/PDFs, working-tree manifest) is kept outside Git in
`private/day6-audit/` (git-ignored). Drawing names are replaced below by neutral labels **R1** (real
vector plan), **R2** (raster plan) and **S1** (schedule sheet).

## 0. Verdicts

| Question | Verdict | Basis |
| --- | --- | --- |
| Local demo (synthetic control, four flags on) | **GO with conditions** | Control reproduced 33/33 and the correction loop works in the UI (section 3, 5.9). Conditions: the Day 5 script is not pure UI (D15); the bill toolbar overflows and hides **Annotated PDF** at the default panel width (D7); the "Exclude sheet" confirmation is unreachable at 1050 px height (D6). |
| Reviewed workbook | **HOLD** | Recalculated only by `pycel` (no LibreOffice/Excel here); the reviewed workbook presents a partial total as the grand total with no missing-rate count on Project Summary (D5); reviewed export is permitted with an unpriced row. |
| Automatic extraction claim | **HOLD** | On R1 the analysis auto-applied 94 occurrences: doors on the ground-floor plan are largely real, but windows are split per pane (62 "windows" for ~25–30 openings) and the first-floor roof/wardrobes/stairs produced ~10 false "doors" (section 5.2, D3). On R2 only 2 of 6 reference single doors were matched (section 7). Schedule extraction on S1 splits headers mid-word and auto-maps nothing but the mark column (section 6). |
| Public deployment | **HOLD** | Loopback single-user, no auth, PostgreSQL and LibreOffice parity unverified, synchronous generation, and the UI gaps above. Not in scope to deploy. |

## 1. Method, environment, versions

- Branch `main`, HEAD `069a1d13f1bd265a071d6b1ec073ea0b679c4958` ("Add Day 5 dimension evidence,
  measurement engine and measured BOQ"). Working tree clean; only the two pre-existing untracked files
  (`Grandee-Review.md`, `docs/Grandee-Day-6.md`). (The Day 6 brief described "uncommitted work on
  a0c55c0"; the actual state is the commit above.) Manifest: `private/day6-audit/manifest.txt`.
- Linux 6.18.33.2-microsoft-standard-WSL2, 8 cores, 15 GB RAM. Python 3.12.14; Node 24.19.0; npm 12.2.1.
- Backend: Django 5.2.9, django-ninja 1.4.3, openpyxl 3.1.5, pypdf 6.4.0, pycel 1.0b30,
  pdfminer.six 20260107, pypdfium2 5.15.2, opencv-python-headless 5.1.0.95, numpy 2.5.5.
- Browser: Playwright 1.66.0 driving the bundled Chromium (build 1259) over CDP; the Playwright MCP
  server could not start because it wants a system Chrome that is not installed.
- Isolated storage: flags-on backend on 127.0.0.1:8010 with `GRANDEE_ENABLE_WALL_MEASUREMENTS`,
  `GRANDEE_ENABLE_TYPED_BOQ_LINKS`, `GRANDEE_ENABLE_MEASURED_BOQ`, `GRANDEE_ENABLE_DIMENSIONS` = 1
  (`GRANDEE_PDFIUM_VECTOR_EXTRACTOR` unset/off), Vite on 5177; a second flags-off backend on 8011 and
  Vite on 5178; separate SQLite files and media roots for both. All actions are recorded in
  `private/day6-audit/actions.jsonl` (UI) and screenshots `private/day6-audit/r*.png`.
- Not available here: LibreOffice (`soffice`), `pdfplumber`, `psycopg`/`psycopg2`, system Chrome.
  PostgreSQL server is listening but no role/credentials are usable and the driver is not installed,
  so the PostgreSQL run was **skipped**.

## 2. Reported test state reproduced

| Check | Command | Result |
| --- | --- | --- |
| Backend suite (serial, isolated DB/media) | `manage.py test core grids benchmarks similarity analysis` | **581 tests OK in 457.0 s** (matches the reported 581) |
| Migration / system checks | `makemigrations --check --dry-run`, `check` | No changes detected; no issues |
| Frontend unit | `npm test` | **21 files / 183 tests passed** (matches) |
| Type check | `npm run typecheck` | passes |
| Lint | `npm run lint` | exit 0, warnings only (CanvasStage `set-state-in-effect` and similar, pre-existing files) |
| Production build | `npm run build` | passes; 1,221.67 kB JS chunk warning (>500 kB) |
| Workbook recalculation | `scripts/validate_workbook.py` (pycel) | 24/24 in the E2E; **still unverified in Excel/LibreOffice** |

## 3. Day 5 synthetic control reproduced (flags on)

`node scripts/day5-e2e.mjs` against the synthetic grid sheet: **33 passed, 0 failed in 72.5 s**
(21 "ui", 9 "api", 2 notes). Timings: upload 1.84 s, generate dialog 2.91 s, door correction 0.50 s,
pycel recalculation 0.85 s. `private/day6-audit/day5-e2e.json`, `day5-e2e-validation.json`.

Arithmetic independently confirmed from the resulting bill (`day5-control-boq.json`):
gross 18.000 m², door 1.89 + windows 2.88 = 4.77, blockwork 13.230 → 13.020 m², plaster 26.460 →
26.040 m², skirting 17.100 → 17.000 m, floor 20.000 m², windows 2 No. Rates actually used by the
script: blockwork 12,500; plaster 1,800; floor 6,500; skirting 2,400; door 85,000; window 75,000.
Money: 619,043.00 → 530,422.00 = −2,625.00 blockwork −756.00 plaster −240.00 skirting −85,000.00
removed door price (painting was unpriced, so its −756 m² side has no money effect); rating the new
1.0 m door row at 90,000 gives 620,422.00. Changing the blockwork rate to 13,000 in the workbook gives
626,932.00 (+6,510.00 = 13.02 × 500). No double counting found: the door is one occurrence feeding
blockwork, two plaster/paint faces and the skirting interruption.

**How the script really executed (D15).** Several actions reported as `ui` were API calls made inside
the same step: lines 277–280 (approve all remaining deductions), 336–339 (approve remaining
deductions after the resize), 364–371 (verify measurements, entities and bill rows), 382–389
(reviewed workbook and annotated PDF fetched with `fetch`, not the UI). Step 16 relies on a reload
after those API writes. The 20-row acceptance table in `day-5-acceptance.md` therefore overstates UI
coverage for steps 10, 15, 16, 17 and 18.

**Control findings.**
- `D.01` (0 No., rate 85,000.00, amount 0.00) and `D.02` (1 No., rate 90,000.00) carry **identical
  descriptions** "Door, untagged. Material: to be confirmed. Size: to be confirmed." The script wrote
  `width_m`/`height_m`; the description template reads `width_mm`/`height_mm` (D4).
- The reviewed workbook (`day5-e2e-reviewed.xlsx`) is headed "REVIEWED — verified quantities only" and
  shows GRAND TOTAL 620,422.00 while `PT.01` painting (26.04 m²) has a blank rate. Only the per-section
  column I cell says "Incomplete pricing"; Project Summary has **no missing-rate count and no "priced
  subtotal" label** (D5).
- The reviewed export was allowed with the unpriced painting row (409 only checks verification).

## 4. Count-only path, flags off

Separate flags-off backend/Vite, new project, `samples/Grandee-demo.pdf` uploaded through the UI
(2.25 s): Day 5 controls (Generate BOQ, Room, Walls, Hosts, Rooms, Dimensions, Schedules, Reconcile,
Annotated PDF) are hidden; only "Issue refs" from Day 3 remains. Section added, row added, description
"D01 single door", rate 85,000, one door placed with the Door tool → total **NGN 85,000.00**, row
"Unverified / Contains unverified", 1 linked occurrence. Export draft downloaded
`grandee-boq-…xlsx` with the legacy 6 sheets (BOQ, Breakdown, References, Adjustments, History,
Issued references) and live COUNTIFS formulas. **PASS.** (The second marker click landed on the first
marker and did not create a second occurrence; not a defect, a test artefact.)

## 5. Real-drawing rehearsal — R1 (real vector A1 sheet)

R1 is a development-split vector architectural sheet (1684 × 2384 pt, `/Rotate 270`): four elevations,
a ground-floor plan and a first-floor plan, **no printed grid, no dimension strings, a 1:100 @ A1 scale
note, and a printed instruction "DO NOT SCALE FROM THE DRAWING — ONLY USE FIGURED DIMENSIONS"**.
Independent reference (visual count on 400 dpi crops, `private/day6-audit/gf_plan.png`,
`gf_bedwing.png`): bedroom-wing region = **6 door openings and 6 window openings**; whole ground-floor
plan ≈ 11–13 door openings and ≈ 25–30 window openings (each framed window is one opening; multi-light
windows are one opening).

### 5.1 Step log (all UI unless marked)

| # | Step | Result | Elapsed | Notes |
| --- | --- | --- | --- | --- |
| 1 | New project | pass | 1.2 s | |
| 2 | Upload PDF | pass | 0.79 s to canvas / 3.3 s settled | sheet number/title/revision/floor all blank — typed manually |
| 3 | Grids → Detect | **0 axes proposed** | 9.6 s server / 13.0 s wall | coverage text says "No building line work was found on this sheet" although ~35 k vector segments exist (D10) |
| 4 | Reference grid → Generate from plan | pass, fallback | 8.1 s | **Uniform spacing (fallback) 9 axes** over the whole sheet (covers elevations and title block); no "from plan geometry" result |
| 5 | Reference grid with typed extent `4.5,32.5,30,57.5` | **wrong plan** | 9.5 s | landed on the **first-floor** plan, not the ground floor; the label option reads "REF-1, REF-2 across · REF-A, REF-B up" but produced letters across and numbers up (D10) |
| 6 | Analyse → Start (defaults: A–D, auto-apply on first run, generate draft bill) | pass, **94 auto-applied** | 6.5 s server / 8.2 s wall | 24 doors, 68 windows, 2 unclassified openings; no review step shown before applying; review count stayed "Review 0" until reload (D2) |
| 7 | Walls → Select region → Suggest walls | 63 proposals | 5.9 s | 17 ambiguous; all fragments (10–309 pt), separation 2.2–27 pt; opening evidence listed (e.g. "D01-2, W01-18, W01-63") |
| 8 | Accept longest proposal with manual length 10.9 m, height 2.4 m, thickness 0.3 m | pass | 4.0 s | accepted wall run has `source_entity_id = null`; **no UI to classify it** — it goes to *Items requiring review* (D1) |
| 9 | Hosts → Suggest hosts | 20 proposed on the 10.9 m wall, 52 unresolved | 0.55 s server | confirmed D01-2 (score 0.49, "wall gap not aligned") |
| 10 | Opening size: inspector Width (mm) 900 → confirm, Height (mm) 2100 → confirm | pass | 1.7 s + 3.5 s | attributes stored as `width_mm`/`height_mm`; door regrouped to a new row (D.05) with description "Size: 900 x 2100 mm"; deduction 1.89 m² proposed |
| 11 | Dimensions → Extract printed dimensions | 0 dimensions | 28 ms server / 6.2 s wall | expected (no printed dimensions); panel still says "Measurements never write bill quantities (Day 5: no live measured BOQ)" (D13) |
| 12 | Calibrate → printed scale | pass after typing `1:100` and `A1` by hand | 3.6 s | not auto-read from the title block; "0 check(s), 0 passed"; confirmed by QS; no warning that the sheet says "DO NOT SCALE" (D13) |
| 13 | Room dialog (manual 9.2 × 3.6 m, adjoining W-EXT-1) | pass | 0.34 s | floor 33.12 m², perimeter 25.6 m; no "derive from wall faces" option |
| 14 | Rooms → Recover rooms | 0 rooms, 18 repair issues | 5.9 s | expected with one wall run; no junction-review UI (D16) |
| 15 | Generate BOQ → Preview → Generate | pass | 1.1 s preview / 0.96 s generate | 3 measured rows (FF.01, SK.01, RV.01 unclassified wall 26.16 m²) |
| 16 | Measurement sheet → Approve D01-2 deduction (preview → apply) | pass | 0.3–0.6 s | preview "26.16 → 24.27"; bill RV.01 24.270 m² |
| 17 | Rates FF.01 6,500 / SK.01 2,400 / RV.01 12,500 | pass | 7.7 s | total 580,095.00; header "Pricing incomplete", footer "Incomplete rates" |
| 18 | Change width to 1000 mm in inspector | pass | 6.1 s | deduction returned to proposed, RV.01 back to 26.16 (total 603,720.00) — invalidation works; **contributions card still showed "−1.89 m² approved"** until reload (D12); row regrouped to D.06 |
| 19 | Re-approve deduction (preview → apply) | pass | 0.6 s apply | preview "26.16 → 24.06, 327,000 → 300,750, total 603,720 → 577,470"; applied; total 577,470.00 |
| 20 | Export draft (UI link) | pass | 32,143 B | 10 sheets; Measurement Sheets, Opening Deductions (0.9 × 2.1 approved), Room Measurements, Quantity References (95 rows), Drawing Register (rev "-") all populated |
| 21 | Export reviewed (UI button) | blocked with reasons | 3.5 s | 409 shown as a readable alert: 94 unverified occurrences, 10 rows, 2 class conflicts |
| 22 | Annotated PDF | **link not clickable** | — | "Annotated PDF" and "Issue refs" sit under the viewer toolbar (link spans x 684–808 px; viewer toolbar starts at x 685) (D7). Fetched by URL for inspection: 354,622 B, 96 FreeText labels + 95 squares + 1 polyline; labels match current state (`D.06 · D01-2`, `W.01 · W01-1`, `RV.01 · W-EXT-1`, `− RV.01 masonry unclassified · bfc6f30e`); wall polyline coordinates equal the wall run (x 0.425 × 1684 = 715.8 pt, y 0.7168–0.8464 × 2384 = 1709–2018 pt) — **correct objects and positions** |
| 23 | Change sheet revision "-" → "A" | pass, but silent | 4.4 s | wall run flag `sheet_revision_changed = True`; review panel, measurement status and bill unchanged — stale state not surfaced (D9) |
| 24 | Exclude sheet ("Counts in quantities") | **confirmation unreachable** | — | dialog lists 7 rows in a 430 px column; "Exclude sheet" is below the 1050 px viewport; `.modal` has no max-height/overflow (D6). Escaped; sheet stayed included. |
| 25 | Find Similar (draw box on a door, this sheet, 90° steps, ±10%, mirrored) | pass, 1 match | 0.9 s | only the template example itself (99%); 3 below threshold; the other ~9 single doors on the plan were not proposed |

### 5.2 Automatic extraction accuracy on R1 (measured)

Overlay of the 94 stored detections on a 300 dpi render: `private/day6-audit/r12-det-gf.png`,
`r12-det-ff.png`, `r12-overview.png`.

| Region | Doors | Windows | Assessment |
| --- | --- | --- | --- |
| Ground-floor plan | 10 | 62 | Doors: 10 of ~11–13 openings; the double doors were boxed once (good); 1–2 boxes overlap one opening. Windows: **each light of a multi-light window became its own "window"** (e.g. 4–5 detections on one 5-light front window) plus clear false positives on walls, a sofa and a kitchen counter. True window openings ≈ 25–30 → 62 detections ≈ **2–2.5× over-count**. |
| First-floor plan | 14 | 6 | **Most doors are false**: roof valleys and ridges, two wardrobes, the staircase, chimney/roof lights. About 4–5 are real door swings. Windows: mostly small wardrobe/roof marks; few real windows. |

All 94 were applied without review and linked to bill rows (D.01 12, D.02 1, D.03 11, W.01 44,
W.02 24, X.01 2) — the QS's first task is to reject dozens of false rows one by one (D8).

## 6. Schedule extraction — S1 (paired fixture, separate project)

S1 is a development-split door/window schedule sheet uploaded to its own project (clearly labelled
"schedule fixture (separate)"; no marks combined with R1). Schedules → Select region → Extract:
2.4 s server / 9 s wall; strategy "ruled": **23 rows, 26 columns**; 23 blank-qty rows; 30 merged-cell
candidates; 4 repeated headings skipped; column headers split mid-word ("DoorN", "ame", "Door19",
"Door1", "9"); **auto mapping: mark only; qty, width, height and all other columns unmapped**;
"pdfplumber: unavailable (ModuleNotFoundError) · OCR: unavailable". A user must hand-map every column
before the rows are usable (D11). No plan with matching marks exists, so **plan↔schedule reconciliation
was not verified on real drawings**; the Day 4 "11/11 reconcile phase" remains the only evidence.

## 7. Raster fallback — R2 (development raster plan, 1.2 MB, 1 page)

Analyse on the manifest plan region: **2.6 s server / 4.2 s wall**; 14 detections auto-applied
(4 doors, 9 windows, 1 unclassified opening). Against the private assistant-labelled reference for 6
single-swing doors on this plan (`private/annotations/similarity_reference.json`, not QS-verified):

- matched: 2/6 (WC door, hall-to-living door) — bboxes overlap the reference boxes;
- missed: 4/6 (Bedroom 1, Bedroom 2, Bathroom, Entrance); the entrance door was classified as a
  **window** (W01-5);
- two boxes (D01-1, D01-3) overlap the same double patio door; W01-9 on an internal wall is doubtful;
- 5 of the 9 windows are real (Bedroom 1, Bedroom 2, kitchen ×2, right side), the rest are duplicates
  or the misclassified door.

Overlay: `private/day6-audit/r04-raster-overlay-flipped.png`.

## 8. Performance measured (this machine, SQLite, WSL2, 8 cores)

| Operation (real R1 unless stated) | Time |
| --- | --- |
| Upload vector A1 plan (0.3 MB) → first canvas | 0.79 s (3.3 s settled) |
| Grid detection | 9.6 s server / 13.0 s wall |
| Reference grid generate (fallback) | 8.1 s |
| Wall suggestion (63 proposals) | 5.9 s |
| Host suggestion (72 openings) | 0.55 s server / 1.6 s wall |
| Analysis, vector sheet (94 detections) | 6.5 s server / 8.2 s wall |
| Analysis, raster sheet (14 detections) | 2.6 s server / 4.2 s wall |
| BOQ preview / generate | 1.1 s / 0.96 s |
| Deduction approve (preview + apply) | 0.3–0.6 s |
| Draft workbook download | 32 KB, sub-second |
| Annotated PDF (1 sheet, 192 annotations) | 355 KB, sub-second |
| Find Similar (this sheet, 1 template) | 0.9 s |
| Schedule extract (ruled) | 2.4 s server / 9 s wall |
| Synthetic control E2E (all 20 steps) | 72.5 s wall |

Synchronous requests were all well under 10 s on this single-sheet project; nothing here justifies
background infrastructure yet, but the 40-wall synthetic profile (6.5 s generate, 11 s workbook) in
`day-5-acceptance.md` still stands as the scale limit.

## 9. Prioritised defects

Severity: **P1** blocks a normal user's workflow or produces a misleading result on a real drawing;
**P2** a clear friction or wrong-state display with a workaround; **P3** minor.

### D1 — P1 — Wall reconstruction output cannot be classified or used in the measured BOQ from the UI
- **Where:** `frontend/src/components/Day4WallPanel.tsx:49` (finds a wall run only by
  `source_entity_id === entity.id`), `frontend/src/components/EntityInspector.tsx:125` (only render
  site of `WallClassification`), `WallSuggestionPanel.tsx` (no accepted-run list or edit).
- **Expected:** after "Accept as wall run" the QS can classify material/thickness/faces, host openings
  and see the wall in a list.
- **Observed:** a suggestion-accepted run has `source_entity_id = null`; there is no UI to select it
  again, classify it or host openings from it; Generate BOQ places it in *Items requiring review*
  (`RV.01 … material not classified`) and the only route to a measured wall is the manual Wall-tool
  trace from a door/window entity. On R1 the whole wall-suggestion path therefore ends in an
  unclassifiable row.
- **Smallest regression test:** UI test that accepts a wall suggestion and asserts the classification
  form (material, thickness, faces) is reachable and that Generate BOQ produces a blockwork row, not
  an *Items requiring review* row.

### D2 — P1 — Analysis auto-applies unverified detections and the review count is stale
- **Where:** `frontend/src/components/AnalysisPanel.tsx` (default "Auto-apply new detections on a
  sheet's first analysis" + "Generate the draft bill after applying changes" both checked); review-panel
  query not invalidated after the run.
- **Expected:** a first analysis on a real sheet stops for review, or at least the review badge
  updates immediately.
- **Observed:** 94 occurrences applied and linked to 6 bill rows with no confirmation; the Review
  button read "Review 0" (API total 94) until a page reload showed "Review 94".
- **Smallest regression test:** after an analysis run that applies changes, the review-panel count in
  the UI equals `GET /projects/{id}/review-panel.total` without reload; and a UI test that the default
  auto-apply is off (or requires an explicit confirmation naming the count).

### D3 — P1 — Window detection splits multi-light windows and fires on non-openings (real vector plan)
- **Where:** detectors A–G (`benchmarks/detectors/`), ensemble merge.
- **Expected:** one detection per framed opening; no detections on roof lines, wardrobes, stairs.
- **Observed:** R1 ground floor 62 "windows" for ≈ 25–30 openings; first floor 14 "doors" mostly roof
  valleys/wardrobes/stairs; R2 2/6 reference single doors (entrance misclassified as a window).
- **Smallest regression test:** a benchmark test using the dev-split R1 with independent counts per
  plan region asserting opening-level precision/recall (not symbol-level), and a duplicate/overlap
  merge for adjacent lights within one frame.

### D4 — P1 — Two opening-size attribute conventions; descriptions ignore `width_m`/`height_m`
- **Where:** `backend/core/services/takeoff.py:234` (`width_mm`/`height_mm` only) versus
  `backend/core/services/measurements.py:522` (reads `width_m` first, then `width_mm`); the UI writes
  `width_mm`; the Day 5 E2E writes `width_m`.
- **Expected:** one convention; a confirmed size appears in the generated description and groups the row.
- **Observed:** in the control, `D.01` and `D.02` are separate rows (grouped by `width_m`) with
  identical text "Size: to be confirmed" — the QS cannot tell which row is the 1.0 m door. The UI path
  (`width_mm`) works and shows "Size: 1000 x 2100 mm".
- **Smallest regression test:** confirming `width_m`/`height_m` produces a description containing
  "Size: 1000 x 2100 mm" and both keys group to the same row as the `width_mm` equivalent.

### D5 — P2 (HOLD for reviewed workbook) — Reviewed workbook presents a partial total without a missing-rate count
- **Where:** `backend/core/services/workbook.py` (Project Summary / GRAND TOTAL), review/export gate.
- **Expected (Day 6 Prompt 2 §3):** interim sum labelled "priced subtotal" with a missing-rate count in
  UI and workbook; a partial sum never presented as a completed priced bill; quantity-only issue only
  when explicitly selected and marked.
- **Observed:** `day5-e2e-reviewed.xlsx` is headed "REVIEWED — verified quantities only", GRAND TOTAL
  620,422.00, painting unpriced; no missing-rate count in Project Summary; reviewed export returned
  200 with the blank-rate row.
- **Smallest regression test:** export reviewed with one blank-rate row → summary shows "priced
  subtotal" and missing-rate count 1; reviewed mode either refuses or marks the workbook explicitly.

### D6 — P2 — "Exclude sheet" confirmation dialog cannot be completed at 1050 px height
- **Where:** `frontend/src/index.css:1319` (`.modal` has no `max-height`/overflow),
  `frontend/src/components/ViewerToolbar.tsx` (scope preview list).
- **Expected:** the Cancel / Exclude sheet buttons are reachable with a scrollable list.
- **Observed:** with 7 affected rows the dialog is taller than the viewport and the buttons are
  outside it; the list description column is ~90 px wide, making each row ~90 px tall.
- **Smallest regression test:** render the dialog with 8 rows in a 1050 px viewport and assert the
  primary action is visible/clickable.

### D7 — P2 — Bill toolbar overflows under the viewer toolbar; Annotated PDF unreachable by pointer
- **Where:** `frontend/src/components/BOQPanel.tsx` toolbar (now 8 controls when measured BOQ is on).
- **Expected:** all toolbar controls visible or wrapped inside the bill panel.
- **Observed:** at the default split (bill panel 693 px) the "Annotated PDF" link spans x 684–808 and
  the viewer toolbar covers x 685–1680, y 52–165; clicks hit the viewer toolbar. "Issue refs" is also
  covered. Workaround: drag the split separator wider.
- **Smallest regression test:** E2E click on "Annotated PDF" at 1680 × 1050 with the four flags on.

### D8 — P2 — No bulk verification in the Day 5 review panel
- **Where:** `frontend/src/components/ReviewPanel.tsx` (issues list) vs `hooks/useReviewWorkspace.ts`
  (bulk confirm exists for the Day 3 workspace).
- **Expected:** a QS can confirm/reject many verified occurrences from the issues list.
- **Observed:** the issues list has 94 per-item buttons and no bulk action; the Day 3 Review workspace
  confirms one card at a time. With auto-applied detections (D2) this is 94+ clicks before a reviewed
  export is possible.
- **Smallest regression test:** ReviewPanel exposes a bulk confirm for the visible unverified group
  and it calls `POST /entities/bulk`.

### D9 — P2 — Sheet revision change does not surface stale measurements
- **Where:** wall-run `sheet_revision_changed` flag (`backend/core/services/...` breakdown) is not
  consumed by `analysis/review.py` or the measurement status.
- **Expected:** changing the sheet revision flags affected wall runs/measurements for review.
- **Observed:** after changing the revision to "A", `GET /wall-runs/{id}/breakdown` shows
  `sheet_revision_changed: true`, but the review panel counts are unchanged, the measurement stays
  `pending_verification` with no flag and the bill is not marked stale.
- **Smallest regression test:** change the sheet revision after a confirmed wall run and assert the
  review panel reports it (or the measurement status becomes stale).

### D10 — P2 — Grid/reference-grid problems on a plan without a printed grid
- **Where:** `grids/detection` (coverage text), `grids` reference-grid generation (extent),
  `frontend/src/components/ReferenceGridSections.tsx` (label option).
- **Expected:** coverage recognises the building line work; "from plan geometry" finds walls;
  extent selects the intended plan; the chosen label arrangement is honoured.
- **Observed:** "No building line work was found on this sheet" with ~35 k segments; fallback uniform
  4 × 5 grid over the whole sheet; typed extent `[4.5, 32.5, 30, 57.5]` landed on the first-floor plan
  instead of the ground-floor plan (display-vs-unrotated frame); "REF-1, REF-2 across · REF-A, REF-B
  up" produced letters across and numbers up; most entity references read "beyond REF-D/beyond REF-5
  (outside grid)".
- **Smallest regression test:** reference-grid extent test on a `/Rotate 270` sheet asserting the
  resulting axes' bounding box lies inside the requested display region; label-order test.

### D11 — P2 — Schedule extraction on a real schedule sheet is fragmented and unmapped
- **Where:** `analysis` schedule extraction (`pdfplumber` absent → ruled-line fallback) and column
  auto-mapping.
- **Expected:** one column per heading; mark/qty/width/height mapped automatically when headings are
  legible; explicit "pdfplumber missing" warning before extraction.
- **Observed:** 23 rows × 26 columns, headings split mid-word, only mark mapped, 30 merged-cell
  candidates, qty/width/height unmapped; reconciliation not exercisable without a matched plan.
- **Smallest regression test:** extract S1 and assert the column count and that mark/qty/width/height
  map without manual input (or that the UI states manual mapping is required).

### D12 — P2 — Contributions card stale after an opening-width change
- **Where:** entity PATCH in `EntityInspector.tsx` does not invalidate the bill/contributions queries.
- **Expected:** after changing width, the card shows "proposed −2.1 m²" immediately.
- **Observed:** card still showed "−1.89 m² · approved" until reload; the bill row and total were
  already updated on the server.
- **Smallest regression test:** after editing `width_mm`, the contributions text contains "proposed"
  and the new area without reload.

### D13 — P3 — Dimension tooling friction
- Printed scale and paper size are typed manually although the title block prints "1:100 @ A1"; no
  warning when the sheet says "DO NOT SCALE FROM THE DRAWING"; association to a wall run requires
  typing the wall-run UUID ("Target id / labels"); the panel still says "Measurements never write bill
  quantities (Day 5: no live measured BOQ)", which is now false with the flag on.
- **Regression test:** after confirming a printed-scale calibration, a manual height dimension
  associated through a selectable list becomes the wall-height source.

### D14 — P3 — Console 404 for auto-generated rows
- `GET /items/{id}/references` returns 404 for rows that have no grid references (e.g. a newly
  regrouped door row); the UI logs "Failed to load resource: 404". No visible impact.

### D15 — P3 — Day 5 E2E script overstates UI coverage
- `scripts/day5-e2e.mjs` lines 277–280, 336–339, 364–371, 382–389 perform API writes inside steps
  recorded as `ui`. Either record them as `api` or replace them with UI actions (the UI now has the
  controls: inspector size, measurement-sheet approve, Review workspace confirm, Export reviewed button).

### D16 — P3 — Room/junction paths
- "Recover rooms" returns 0 rooms and 18 repair issues with one wall run (expected); there is no UI
  for junction confirmation or for `room-boundaries/derive`; the Room dialog is manual dimensions only.

## 10. What was not exercised (and why)

- PostgreSQL migration/suite (`psycopg` not installed, no credentials) — **skipped**.
- LibreOffice/Excel recalculation — **skipped** (not installed); pycel only.
- Windows setup — not re-run.
- Multi-sheet revision supersession (R1 has one sheet) — only the single-sheet revision change and
  the exclude dialog were tested.
- AI description suggestions — off by design.
- Schedule reconciliation with a matched plan — no authorised matching pair; extraction tested alone.

## 11. Recommendations (for Prompt 2, in order)

1. Expose the accepted wall-suggestion run: list accepted runs in the Walls panel, open
   `WallClassification` and hosting for any confirmed wall run (D1). This is the single largest gap
   between "wall reconstruction works" and "a user can use it".
2. Change the analysis defaults on a first run on a real sheet: stop at review with a count, or make
   auto-apply an explicit, counted confirmation; invalidate the review-panel query after the run (D2).
3. Merge adjacent window lights into one opening and add opening-level precision/recall checks against
   independent counts (D3); show a per-region preview count before applying.
4. Unify opening-size attributes on `width_mm`/`height_mm` (accept `width_m` as an alias for reading
   and grouping) so descriptions and rows agree (D4).
5. Make the reviewed workbook honest about missing rates: priced subtotal + missing-rate count in
   Project Summary and bill header, explicit "quantity-only" mode (D5).
6. Fix the two layout defects: modal max-height/scroll (D6) and bill-toolbar wrap/overflow (D7).
7. Add bulk confirm in the Day 5 review panel (D8); surface `sheet_revision_changed` in the review
   panel (D9); fix the reference-grid extent frame and label order (D10).
8. Schedule extraction: detect/install `pdfplumber` or report its absence before extraction, and map
   mark/qty/width/height from headings; otherwise state clearly that manual mapping is required (D11).
9. Invalidate bill/contributions queries after entity edits (D12); fix the stale copy and add a
   DO-NOT-SCALE warning in calibration (D13); replace the UUID association input with a list (D13).
10. Correct the Day 5 E2E labels and replace the API writes with the UI controls now available (D15).

## 12. Evidence index (private, git-ignored `private/day6-audit/`)

`manifest.txt`, `actions.jsonl`, `backend-tests.log`, `frontend-checks.log`, `day5-e2e.json`,
`day5-e2e-validation.json`, `day5-control-boq.json`, `dl/day5-e2e-reviewed.xlsx`, `R1-draft.xlsx`,
`R1-annotated.pdf`, `R1-reviewed.json`, `off-legacy-draft.xlsx`, `r01…r69-*.png`, `s01…s02-*.png`,
`off01…off04-*.png`, `gf_plan.png`, `gf_bedwing.png`, `r12-det-*.png`, `r04-raster-overlay-flipped.png`.
