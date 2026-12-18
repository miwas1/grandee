# Grandee development record

## Disclosure

- Prior work: earlier Apstrog product concept and planning, disclosed in the starter brief.
- The starter brief and synthetic test fixture (`samples/Grandee-demo.pdf`, `samples/expected.json`) were prepared with ChatGPT and supplied with the repository.
- Nexus dashboard usage: **none claimed**. No Nexus dashboard session or usage metric was used to produce this work. The implementation session was Claude Code running locally on 15 December 2026; any future Nexus session should be recorded here separately with date, task, decision, files/commit, command tested, observed result and limitation.
- Update, 18 December 2026: a session that ran in Claude Code connected to Fireworks Nexus is recorded under [18 December 2026 — Rubric review and hardening (Nexus session)](#18-december-2026--rubric-review-and-hardening-nexus-session). The line above was written on 15 December and describes what that session could establish about itself. The builder's Nexus **Analytics → Usage** page is the record of which earlier sessions went through Nexus.
- No client drawings, credentials, private dashboards or prior proprietary source were added. `private/` remained empty.
- Third-party open-source packages only: Django, Django Ninja, pypdf, openpyxl, React, Vite, TypeScript, PDF.js, Tailwind CSS, lucide-react, TanStack Query, Vitest, jsdom. Playwright was used from an existing local installation for browser verification; it was not added to the project dependencies.

## Environment inspected (15 Dec 2026)

- WSL2 Linux, working directory `/home/devnexx/hackathons/Grandee`.
- System Python 3.14.4 without `pip`; `uv` available; Python 3.12.14 installed via `uv` and used for the backend venv for library compatibility.
- Node.js v24.19.0, npm 12.2.1.
- No `pdfinfo`, `pdftoppm`, `pdftotext` or Poppler tools installed. PDF parsing uses `pypdf`; rendering uses PDF.js in the browser.
- Ports 5173 and 5174 were already occupied by unrelated local projects, so the Vite dev server was configured to `127.0.0.1:5175` with `strictPort: true`.
- The sample PDF is a two-page 792 × 600 pt synthetic schematic.

## Plan adopted

1. Backend: Django 5.2 + Django Ninja on SQLite, UUID models, services for PDF ingestion, entities, BOQ, history and export.
2. Frontend: Vite + React 19 + TypeScript + Tailwind v4 + PDF.js + lucide + TanStack Query.
3. Milestones 1–6 in order with tests after each; full acceptance run through the real upload workflow; browser exercise; documentation.

## Implementation log

### Milestone 1 — projects, PDF upload, pages, persistence

Decisions:
- `Project → Drawing → Sheet`; uploaded bytes are stored under `backend/media/drawings/<drawing-uuid>/source.pdf` and never in static files.
- Validation: extension, size limit (50 MB), `%PDF` header, `pypdf` parse, encryption rejection, non-zero page count, valid page sizes.
- `create_drawing()` is transactional and deletes the stored file if anything fails, so a rejected upload cannot disturb existing project work.
- Thumbnails are rendered client-side by PDF.js from the same file endpoint; no server rendering dependency (Poppler/PyMuPDF) was added.
- Sheet numbers/titles/revisions are editable metadata; text is not auto-extracted from the PDF.

Commands and results:
- `uv venv --python 3.12 .venv`, `uv pip install Django==5.2.9 django-ninja==1.4.3 pypdf==6.4.0 openpyxl==3.1.5` — installed cleanly.
- `manage.py makemigrations core`, `manage.py migrate` — initial schema plus `0002_seed_entity_types` (D01, W01, WALL) applied.
- `manage.py test core.tests.test_documents -v 2` — 8 passed.

### Milestone 2 — interactive viewer

Decisions:
- Marker geometry stored as normalised fractions of the unrotated PDF page. Conversion uses PDF.js `PageViewport.convertToViewportPoint` / `convertToPdfPoint`, so rotation, zoom, pan and resize are view-only.
- Sheet rotation (0/90/180/270) is persisted on the sheet and applied through the PDF.js viewport rotation parameter.
- Canvas is re-rendered at `fitScale × zoom × devicePixelRatio`; the SVG overlay shares the same viewport dimensions and page wrapper transform.
- Pan by dragging the sheet; zoom by buttons and ctrl+wheel around the cursor; Fit resets to the centred fit scale.
- Sheet rail thumbnails are rendered by shared cached PDF.js documents.
- Wall polylines are stored (`Entity.points`) and drawn by the overlay; no tracing tool was exposed.

### Milestone 3 — manual annotation

Decisions:
- Tools: Select, Door, Window. Marking uses the classification whose category matches the tool (D01/W01 in the seeded data).
- New markers auto-link to the active bill row when one is selected; otherwise they are created unlinked and can be linked from the inspector.
- Markers can be dragged (pointer events with normalised preview), reclassified, labelled, annotated, verified and deleted with confirmation.
- Undo/redo implemented as per-project before/after JSON snapshots (`HistoryEntry`) covering occurrence create/move/edit/delete and link/unlink.
- Test written for invalid coordinates, rotation stability, move/undo, delete/undo/redo, redo-branch clearing, classification changes and wall point validation.

Command and result:
- `manage.py test core.tests.test_entities -v 2` — 7 passed.

### Milestone 4 — editable BOQ

Decisions:
- `BOQSection → BOQItem`; quantity is never hand-stored.
- `derived = unique linked entities + quantity_adjustment`; `effective = override if present else derived`; `amount = rate × effective` with `Decimal` rounding to 2 dp.
- Override requires a reason at the API boundary. Adjustments and overrides write `QuantityAdjustment` audit rows with previous/new values and reason.
- Rates are nullable: a missing rate leaves the amount blank and marks the project total incomplete.
- Inline editing commits on blur/Enter; Escape reverts the local draft. Quantity editing opens an inline editor showing linked, derived and effective values.
- Destructive row/section deletion requires a confirmation dialog.

Commands and results:
- `manage.py test core.tests.test_boq -v 2` — 9 passed (including cross-drawing aggregation added during review).
- One test initially failed because the test helper sent form-encoded data to a JSON endpoint; corrected the helper usage, not the application.

### Milestone 5 — bidirectional integration

Decisions:
- A single nullable FK on `Entity` is the link; unique counting is structural. Attempting to link an occurrence already counted elsewhere returns HTTP 409.
- Selecting a bill row highlights its linked markers on the current sheet and dims others; the row detail shows sheet chips with counts and jumps to a sheet.
- Selecting a marker selects its linked row; the inspector can link/unlink/reassign.
- Any count change invalidates bill-row verification (`verified_at`/`verified_quantity` cleared).
- Verification and adjustments are separate from BOQ quantities; adjustment history is shown in the inspector and included in exports.

### Milestone 6 — Excel export

Decisions:
- Workbook has BOQ, References and Adjustments tabs.
- BOQ quantity uses `=IF(I<row>="",G<row>+H<row>,I<row>)`; amount uses `=IF(OR(D<row>="",E<row>=""),"",ROUND(D<row>*E<row>,2))`; section subtotals and grand total use `SUM` formulas.
- References lists each linked occurrence with entity UUID, label, type, drawing, sheet number, revision, page and normalised coordinates; each BOQ row links to its References range.
- All user-supplied strings are forced to literal string cells to prevent formula injection.
- `fullCalcOnLoad` is set.
- Export tests reopen the workbook with `openpyxl` and verify formulas, references, literal text and independent Python arithmetic.

Commands and results:
- `manage.py test core.tests.test_export -v 1` — 2 passed (later extended to assert a literal marker label beginning with `=`).

### Acceptance test and fixes

- `core/tests/test_acceptance.py` reads counts/rates from `samples/expected.json`, uploads `samples/Grandee-demo.pdf` through the multipart API, marks occurrences, links them and asserts the full expected sequence.
- One test expectation was corrected after rotation (the sheet-level endpoint returns both doors and windows, not only doors).
- Full backend suite after fixes: `manage.py test core -v 1` — **27 tests passed**.
- Frontend unit tests (`npx vitest run`) — **6 passed** (normalisation round trip across zoom, clamping, rotated dimensions, fit scale, cursor-anchored zoom, formatting).
- Frontend production build (`npm run build`) — **passed** (Vite warns only about the PDF.js/React chunk size).

## Browser exercise (Playwright, real running app)

Servers:
- Backend: `.venv/bin/python manage.py runserver 127.0.0.1:8000`
- Frontend: `npm run dev` → `http://127.0.0.1:5175`

Workflow executed through the UI, not the API:
1. Created project "Grandee demo" via the New project dialog.
2. Uploaded `samples/Grandee-demo.pdf` via the file input; 2 sheet thumbnails rendered.
3. Renamed sheets to A101/Ground floor/01 and A102/First floor/01.
4. Added section "Doors and windows", rows 1.1 "Single door D01" @ 85000 and 1.2 "Window W01" @ 75000.
5. Marked 2 doors and 2 windows on each floor with the Door/Window tools.
6. Observed total **NGN 640,000.00** (D01 340,000.00, W01 300,000.00); D01 row showed sheet chips A101: 2 and A102: 2.
7. Clicked a marker → its bill row became selected.
8. Pressed Delete on a ground-floor door, confirmed the dialog → D01 quantity 3, D01 amount 255,000.00, total 555,000.00.
9. Clicked Undo → total 640,000.00.
10. Rotated the sheet 90°, zoomed 100% → 120%, fitted back to 100%; all 4 markers stayed on the sheet.
11. Overrode D01 to 5 with reason "Measured from door schedule" → total 725,000.00; cleared override → 640,000.00.
12. Reloaded the page → total 640,000.00, sheet A101, 4 markers on the current sheet.
13. Exported the workbook (8,884 bytes) and reopened it with `openpyxl`: formulas present, 8 marker UUIDs, sheet numbers A101/A102, revisions 01, adjustment history present.
14. Dragged a door marker 24 px; X changed from 0.5379 to 0.547492; Undo restored 0.5379 (verified via API).
15. Uploaded a corrupt PDF → error toast "The PDF could not be read. It may be corrupt or incomplete."; sheets/total/markers unchanged.
16. Uploaded a second unrelated blank PDF → accepted as a third sheet; totals and markers unchanged. The unrelated drawing was then removed through the API.
17. Restarted the backend process and reloaded the UI → project, 2 sheets, 8 markers, 4 on A101, total 640,000.00 intact.

Browser console/page errors: none.

Layout review and fixes:
- The first browser screenshot showed the rate column clipping the last digit; the rate input was changed from `type=number` to text and the column widened.
- At 1280 px the viewer toolbar overflowed; the sheet-title field and page index were hidden below 1360 px and spacing tightened. Recheck: toolbar `scrollWidth == clientWidth` at 1280 px.
- Markers used for the demo were repositioned onto the actual door swings and window double lines in the sample so the final screenshots show a faithful takeoff.

## Lockfiles and reproducibility

- Backend: `backend/requirements.txt` (frozen pins), `backend/pyproject.toml`, `backend/uv.lock`.
- Frontend: `frontend/package.json` (exact pins), `frontend/package-lock.json`; `npm ci --dry-run --offline` validated the lockfile.
- Python 3.12; Node 24 used during development; README documents Windows PowerShell setup.

## Remaining limitations / not done

- No authentication; loopback single-user only.
- Manual takeoff only; no CV/grid/schedule/Claude integration (deferred by brief).
- Wall polyline tracing tool not exposed in the UI.
- Undo excludes section/row creation/deletion and sheet metadata edits; deletes are confirmed.
- Project/drawing deletion and project rename exist in the API but not the UI.
- Excel formulas were checked structurally and by independent arithmetic, not recalculated by Excel/LibreOffice (not installed).
- No deployment, push or publication; repository remote remains unset.

## Actual test summary (final run)

| Suite | Command | Result |
| --- | --- | --- |
| Backend API, BOQ, export, acceptance | `.venv/bin/python manage.py test core -v 1` | 27 passed |
| Frontend unit | `npm test` | 6 passed |
| Frontend build | `npm run build` | passed |
| Browser acceptance | Playwright against `127.0.0.1:5175` | all steps above passed, no console errors |

## Repository state

- Branch: `day-1-foundation` (created from `master`).
- One implementation commit on that branch, dated 15 December 2026. See `git log`.
- Working tree clean after the commit; ignored local files are `backend/.venv/`, `backend/db.sqlite3`, `backend/media/`, `frontend/node_modules/` and `frontend/dist/`.
- No remote is configured; nothing was pushed, published or deployed.

## Engineering review (15 December 2026)

Task: review the Day 1 implementation against `docs/day-1.md`, test every workflow in the running app, fix every reproducible defect within Day 1 scope, and add regression tests. Full report: [docs/day-1-acceptance.md](day-1-acceptance.md).

Method:
- Probed every API edge case against throwaway SQLite databases (`GRANDEE_DB_PATH` / `GRANDEE_MEDIA_ROOT` in the scratch directory). One early probe ran against the dev database by mistake; its `probe` project was deleted through the API immediately.
- Generated test PDFs (offset MediaBox, intrinsic `/Rotate 90`, A1) and measured marker-to-feature alignment in Chromium.
- Drove a 37-check Playwright audit of every button, shortcut, empty state and error state against the live servers.
- Measured API query counts and latency on a dataset of 3 drawings, 60 sheets, 3,000 markers and 300 rows.

Decisions:
- Coordinates are now normalised against the PDF.js page box (`page.view`, i.e. the CropBox), and display rotation includes the page's intrinsic `/Rotate`. Sample-like PDFs (box origin 0,0, no `/Rotate`) are unaffected, so no data migration was needed.
- Money and quantity input that doesn't fit the column is rejected, not rounded. Floats in JSON are refused; strings and integers are accepted.
- Cross-origin writes are refused by `LoopbackOriginMiddleware` (the API has no auth and must not be writable from other web pages).
- `pycel` added as a pinned **test-only** dependency (`requirements-dev.txt`, `[dependency-groups] dev`) so Excel formulas are recalculated by an independent engine. No Excel/LibreOffice is available here.
- The browser audit scripts stay outside the repository; they depend on live servers and a local Playwright install.

Results:
- 37 defects fixed (D-1 … D-37 in the report), including Escape saving instead of cancelling, a dropped redo, overlapping PDF.js renders blanking the viewer, a "Try again" button that did nothing, CSRF against the loopback API, 500s on non-finite numbers, and N+1 queries (131 → 4 on project detail, 308 → 8 on export).
- Backend: `manage.py test core` → **58 passed** (was 27).
- Frontend: `npm test` → **24 passed** (was 6); `npx tsc -b` clean; `npm run build` passed.
- Browser: final audit **37/37 passed**; the Day 1 §5 script rerun gives 640,000 → 555,000 (D01 255,000) → undo 640,000; exported workbook recalculated by pycel to 640,000.

Untested: Excel/LibreOffice recalculation (pycel used instead), PostgreSQL, Windows setup.

## Architectural grid detection (15 December 2026)

Task: detect existing architectural grids and represent them as editable geometry (data model, candidate lines, labels, classification, intersections and bays, an interactive viewer, diagnostics), test it on labelled sheets, and report precision and recall. Design and usage are in [grid-detection.md](grid-detection.md); measured results are in [grid-evaluation.md](grid-evaluation.md).

Starting point: the brief referred to an existing document-intelligence and geometric-extraction pipeline. There was none in the repository; the backend only enumerated pages with `pypdf`. The extraction layer was therefore built as part of this work, in `grids/detection`.

Decisions:
- A separate `grids` Django app (one migration), so BOQ and evidence tables are unchanged.
- New pinned runtime dependencies, all pip wheels with no system libraries:
  - `pdfminer.six` reads native paths, dash state and glyph matrices;
  - `pypdfium2` renders pages for raster analysis and label crops;
  - `opencv-python-headless` does threshold, morphology, LSD, Hough and contours;
  - `numpy`.
- OCR is an optional local Tesseract binary (`GRANDEE_TESSERACT_CMD`). A Python OCR package that downloads models at runtime was rejected because the app must stay offline. Without OCR, labels on scans stay unread and are never guessed.
- Claude-assisted label reading is only a hook. The endpoint returns 403 unless authorised, and 501 otherwise; no model is called at runtime.
- Scores are deterministic heuristics. They are stored as `confidence` but labelled as scores everywhere.
- Re-detection preserves confirmed, locked, edited and manual axes, and suppresses rejected ones. It is not undoable, and it clears the sheet's grid history.
- Grid edits have their own per-sheet undo stack. `Ctrl+Z` acts on it only while the grid panel is open.

Method:
- Wrote a synthetic sheet generator (`grids/synthetic.py`) that emits raw PDF content streams with exact ground truth, plus noisy raster versions for scans. It covers nine development scenarios, from complete grids to sheets with no grid.
- Wrote a randomised generator for held-out sheets: size, grid counts, spacing, label styles, bubble shapes, line styles, rotation, one or two plans, scanning.
- Tuned only on the development scenarios and seeds 100–129. Froze the detector, then measured on unseen seeds 1000–1059 (vector) and 6000–6009 (scanned).
- After seeing the scanned results, added one safety rule: an OCR-read label is auto-accepted only when both ends agree. Scans were then re-measured on fresh seeds 7000–7011. Both scanned runs are reported.
- Drove the full workflow in headless Chromium against throwaway SQLite and media folders on ports 8010/5185. The usual ports were in use by other processes, which were left alone. The Playwright MCP browser could not start because it needs a system Chrome, so a script using the cached Playwright library was used instead.

Defects found by running the real app, and fixed:
- **Segfault** when the panel requested several label crops at once: pdfium is not thread-safe. Every pdfium call now goes through one process-wide lock. A script showed the unguarded code crashing 3 out of 3 times and the guarded code succeeding 5 out of 5 times; a threaded regression test was added.
- **HTTP 500 on scanned sheets**: OpenCV's numpy `float32` values reached a JSON field. They are now cast to plain floats at the source, every payload is sanitised before saving, and an API test persists a scanned drawing.

Results:
- Held-out vector sheets (584 axes):
  - auto-accepted axes: labelled precision **100%**, recall **96.2%**;
  - all proposed axes: **100%** precision, **99.1%** recall.
- Held-out scanned sheets: below target.
  - Seeds 6000–6009, before the corroboration rule: labelled 68.8% precision, 68.0% recall (proposed); 5 of 45 auto-accepted axes carried a wrong label.
  - Seeds 7000–7011, after the rule: labelled 56.7% precision, 47.8% recall (proposed); auto-accepted labelled precision 93.3% on 15 axes. Lines alone were found at 90.7% precision, 76.5% recall.
- Backend: `manage.py test core grids` → 103 passed (58 `core` + 45 `grids`).
- Frontend: `npm test` → 34 passed; `npx tsc -b` clean; `npm run build` passed. Lint shows no new warnings from grid code.
- Browser checks:
  - detect, rename, undo, confirm-locks, locked-edit refusal, unlock, nudge, Shift-snapped add, delete and undo, debug overlay;
  - hide/show (`G`), confirm grid;
  - two-plan sheet → 2 systems; scanned sheet → 13 axes, 8 flagged for review;
  - overlay aligned at 90° rotation, at zoom and after a window resize;
  - no console errors.

Untested:
- real client drawings, because none are in the repository by policy;
- Windows setup;
- PostgreSQL for the new migration;
- very large CAD PDFs;
- Tesseract versions other than 5.5.

### Follow-up: scanned-sheet label accuracy (16 December 2026)

Task: improve grid label reading on scanned sheets, the one target missed above. Tuned on a separate scanned set (seeds 8000–8011) and a 152-bubble OCR benchmark; the headline numbers come from fresh unseen seeds 9000–9011.

Findings and changes:
- **Enlarge before thresholding.** The old OCR preparation binarised a small bubble crop and then enlarged it, which thickened strokes (B→8, G→0, 5→S). The grey crop is now enlarged first. Single-bubble exact reads on the benchmark rose from 55% to 74%.
- **Two readings and a vote.** An enlarged grey image and a binarised copy are both read. When they disagree, the majority text wins and confidence is lowered so the axis goes to review. Three preparations scored 0.7 points higher and cost 50% more time, so two are used.
- **Punctuation clean-up.** Stray dots and dashes from line stubs at the bubble edge are stripped before validation.
- **One thread per OCR call.** Tesseract's default multi-threading made parallel reads contend for CPU; on a busy machine this caused 15 s timeouts. `OMP_THREAD_LIMIT=1` is set per call and the timeout raised to 30 s.
- **Reverted:** erasing long lines before bubble detection, to stop axis lines merging with box outlines. It cut box outlines apart instead and dropped geometric recall from 77% to 41% on the tuning set.

Results (held-out, fresh seeds 9000–9011, 101 true axes):
- Proposed axes: labelled precision **83.7%**, labelled recall **81.2%** (previous held-out set: 56.7% / 47.8%).
- Auto-accepted axes: 32, all labelled correctly.
- Lines alone: 89.8% precision, 87.1% recall.
- Vector sheets unchanged: 100% / 99.1% labelled on proposed axes.
- Backend: `manage.py test core grids` → 106 passed. Frontend: 34 passed (no frontend change).

Still below the 90% target on scans. Remaining errors are OCR confusions on tiny bubbles and bubbles merged with a nearby dimension line.

## Day 2: reference grids and entity-to-grid assignment (16 December 2026)

Task: assess existing grid coverage, generate reference grids where there is no usable grid, assign every manually created entity to grid axes and bays, carry references into the bill, the history and the Excel export, and measure assignment accuracy. Design and usage are in [reference-grids.md](reference-grids.md); results are in [reference-evaluation.md](reference-evaluation.md).

Decisions:
- Everything new lives in the `grids` app. The new tables are `SheetPlanProfile`, `GridCoverage`, `GridReference`, `GridReferenceHistory`, `GridVersion`, `ReferenceIssue` and `IssuedReference`; generated grids reuse `GridSystem`/`GridAxis` with `source = generated`, plus `basis` and `derived_from`. `core` gains `Sheet.floor` and an `area` category, with an AREA type seeded. Four additive migrations; no new dependencies.
- **References are relationships.** Display text is rebuilt on every read from axis foreign keys and current labels. A copy of the text at computation time is kept only for history.
- **Generated axes are always `REF-`.** A rename to `C` stores `REF-C`. A generated axis that mirrors a confirmed original axis follows it and refuses direct edits.
- **Review flags** are raised only when a grid change alters a reference's structure, and are cleared automatically when the structure returns to the accepted one (for example on undo). Moving a marker updates its reference without a flag.
- **Wall and area tracing** was added to the UI (`L`, `P`), because the brief requires ten traced walls and Day 1 only stored them.
- Floor is free text on each sheet, set from the toolbar.

Method:
- Built `manage.py evaluate_references`. It drives the real HTTP API inside a rolled-back transaction, with temporary uploads.
  - Sheets: synthetic grid sheets (plain, scaled, rotated 25°), building-only sheets (vector, rotated 15°, wall thicknesses 4–8 pt, scanned) and both pages of the demo PDF.
  - Each sheet gets 10 doors, 10 windows, 10 walls (along axes, between axes, diagonal, L-shaped) and 2 areas.
  - Ground truth is computed independently in plan coordinates from the drawn lines.
  - It then renames and moves axes, and checks that coordinates and the bill are unchanged, that every reference is right against the moved truth, and that history and versions were recorded.
- Tuned on seeds 2026/3030/4040, then froze the code and measured seeds 5050/6060/7070.

Defects found and fixed:
- A 22 pt door leaf next to an interior wall face was paired with it as a wall, shifting that REF axis by 8 pt. Wall faces must now have similar lengths, and the face that overlaps most wins.
- A leader line touching the building pushed the envelope out, adding spurious boundary axes. The envelope is now a length-weighted extent trimmed by 2%.
- My ground truth for demo page 2 was wrong: its plan sits 40 pt to the right. The generator was correct.
- On scans, which have no text layer, a door schedule became a second plan region. Room-name glyph strokes and paired door leaves also made weak alignments. Fixes:
  - regions must be at least 30% of the largest region's area;
  - walls need at least 30% coverage;
  - repeated alignments must spread over at least 50% of the plan.
  
  Scanned no-grid sheets went from 47–97% to 100%.
- An entity outside every grid was given the *smallest* grid's reference rather than the *nearest*. It is now ranked by distance.
- **Browser:** a generated axis lying on a wall swallowed the clicks used to trace that wall, selecting the axis instead. Grid axes now ignore clicks while a marking or tracing tool is active.
- The export gained three constant queries (references, axis labels, issues). The query-count test now allows 12 for the export URL; its constant-size check is unchanged.

Results:
- Held-out assignment: **1,056 of 1,056 correct (100%)** over 33 sheets. Every generated axis matched a drawn wall centreline within 3 pt, with no spurious axes. Before the fixes, tuning seeds gave 94.9% and 96.3%.
- After renaming and moving axes: all references were correct against the moved truth, coordinates and bill quantities were unchanged, and changes were flagged with history kept.
- Backend: `manage.py test core grids` → **128 passed** (58 + 70; 22 new in `grids/tests/test_references.py`).
- Frontend: `npm test` → **41 passed** (7 new); `npx tsc -b` clean; `npm run build` passed; oxlint shows only the same `set-state-in-effect` warnings as existing code.
- Browser (headless Chromium against throwaway SQLite and media on ports 8010/5185): **25/25 checks passed**, with no console errors. Checked:
  - coverage reports no existing grid, and generation produces 5 REF axes with REF labels;
  - a wall traced with clicks + Enter, an area traced with double-click, and Esc cancelling a trace;
  - the inspector shows `Axis REF-A between REF-1 and REF-2`;
  - the bill breakdown shows drawing, floor, reference and quantity, and the row summary and axis highlighting appear;
  - clicking the A102 reference opens A102, zooms from 100% to 350% and centres the selected door to within 6 px;
  - renaming REF-2 stores REF-X, flags the reference while the quantity stays 2, and accepting clears the flag;
  - versions are listed, and references can be issued.
- The local `backend/db.sqlite3` was migrated (additive). A copy from before the migration was kept in the session scratchpad.

Untested:
- real drawings, because none are allowed in the repository;
- PostgreSQL;
- Windows;
- sheets with thousands of entities, where recomputation is synchronous per sheet;
- non-orthogonal or curved plans (documented limitation).

---

## 17 December 2026 — Day 5: measurement engine and measured BOQ

Session: Claude Code, local, on branch `day-2-reference-grids` (uncommitted;
nothing pushed, deployed or published). No Nexus dashboard session or metric was
used.

Task: deterministic construction measurement engine and its integration into
the live editable BOQ (Generate BOQ, review workflow, 10-sheet typed workbook,
annotated PDF), feature-flagged with `GRANDEE_ENABLE_MEASURED_BOQ`.

Decisions:
- Formulas are restricted JSON operation trees (text formulas parsed with an
  `ast` whitelist); no `eval`. Every result records formula id and version.
- Only confirmed evidence feeds a measurement; missing → pending (never zero);
  disagreeing confirmed sources → conflicting.
- Deductions are proposed, then applied only when approved; moves/resizes
  return approvals to review; issued snapshots are immutable.
- One quantity path per bill row type; measured rows never use COUNTIFS in the
  workbook; pending measured rows are never priced as zero.
- Measurement rules are a neutral project profile; BESMM4 is an extension stub.

Files: `backend/core/measurement/*`, `core/services/{measurement_service,
measurement_setup, measurement_sources, measured_boq, workbook, annotated_pdf,
description_ai, quantity_parity}.py`, `core/api_measure.py`, migration
`0018_day5_measurement_engine`, hooks in `entities.py`, `measurements.py`,
`host_suggestions.py`, `history.py`, `boq.py`, `export.py`,
`analysis/review.py`; frontend `MeasurementSheet.tsx`,
`MeasuredBoqPanels.tsx`, `WallClassification.tsx`, `lib/measure.ts`,
`BOQPanel.tsx`, `App.tsx`, `CanvasStage.tsx`, `DrawingViewer.tsx`; scripts
`day5-e2e.mjs`, `validate_workbook.py`, `perf_day5.py`.

Commands tested and observed results: see `docs/day-5-acceptance.md`
(backend/frontend suites, browser E2E 33/33, pycel workbook check 24/24,
performance probe) and `docs/day-5-measurement-validation.md` (acceptance tests
1–8 with expected vs actual values).

Limitations: workbook recalculation verified with pycel only (LibreOffice not
installable here); PostgreSQL untested; synthetic drawings only; synchronous
processing; several Day 5 features are API-only (junction review, profile
editing, custom measurements, derived room boundaries).

## 18 December 2026 — Private drawing pass and fixes

Session: Claude Code, local (nothing pushed, deployed or published). No model was called at runtime: the test servers ran with every
Claude flag off and no API key in their environment.

Task: put each of the 13 PDFs in `private/` through the product one after the
other and fix what broke. Each pass used an isolated SQLite database and media
directory on spare ports. The files went through as they are, then as
byte-altered copies (a trailing comment changes the SHA-256) so every file took
the path of an upload the private dataset manifest has never seen. Each file
went through upload, grids, coverage, reference grids, dimensions, calibration,
wall, host and room suggestions, schedule extraction, manual markers, Analyse
(run, apply, re-run), Find Similar, Generate BOQ, measured build, review,
undo/redo, both workbooks and the annotated PDF, then through the browser with
Playwright.

Found and fixed:
- **Annotated PDF labels were invisible in Chrome and Edge.** The free-text
  labels had no appearance stream, and PDFium draws nothing for those, so each
  label showed as an empty 170 pt box. On sheets with `/Rotate` the boxes also
  ran sideways across the drawing. Every annotation now carries its own
  appearance stream; labels are sized to their text and drawn upright for the
  page rotation. Marker coordinates now use the CropBox, as the viewer and the
  stored sheet size do, instead of the MediaBox.
- **Opening Analyse on a large set blocked for minutes, every time.** Finding a
  page's plan regions costs 0.5–7 s, the options call did it for every sheet,
  and the context cache holds 32 pages, so a 65-page set was never cached:
  114 s per call, first and repeat. Regions are now stored once per page by PDF
  content hash (memory plus a private JSON file under
  `MEDIA_ROOT/analysis-cache`), the manifest is parsed once per change, and the
  options call spends a bounded time on unseen pages and returns the rest as
  `regions_pending`. The dialog shows those sheets as "Finding plan regions…"
  and refetches until none are left. On the 65-page scan the first call now
  answers in 5–10 s and a repeat call in 0.05 s.
- **Scanned plans lost their plan regions.** Commit `0dd4817` corrected a
  red/blue swap in the page renderer. The scan heuristic had been tuned on the
  swapped image, so the "blue paper" it looked for was really the cream paper
  of the scanned book; after the correction it never fired on real scans and
  the book's plan pages came back as `other` with no region. Paper tint is now
  measured for either hue. Separately, an image-only plan on white paper was
  sent down the book's rules and ended as `document_page`; a plan-like region
  now makes such a page a floor plan. Both cases previously fell back to
  analysing the whole sheet, elevations and title block included: 26 proposed
  windows instead of 9 on one bungalow sheet. The private manifest predates the
  renderer fix and still held the earlier regions, which is why the known files
  looked right and only a fresh upload showed the problem. All 12 single-sheet
  files now get the same regions from a fresh upload as from the manifest.
- **A clipped schedule heading lost the quantity column.** One schedule prints
  `QUANTI..` because the heading is wider than its column; it was not
  recognised, so 21 windows came back type-only with no quantities. A heading
  that ends in clipping dots now maps when its stem can only mean one field.
- **A schedule row could be dropped as a "repeated heading".** Any row sharing
  two cell texts with the heading row, anywhere in the row, was skipped. With
  two schedules side by side in one region that silently removed doors D04 and
  D09. The check is now per column, and a row that carries a real mark is
  always kept.
- **A schedule's total row is reported, not turned into a record.** A row
  holding only the sum of the quantities above it is listed on the table as an
  ignored total instead of becoming a record with a missing mark.
- **A long drawing filename spilled across the Generate BOQ dialog.** The
  Drawings column grew to the width of the filename and covered "Floors and
  building". The columns now hold their width and the name wraps.

Files: `backend/core/services/{annotated_pdf,schedule_extraction}.py`,
`backend/benchmarks/{detector_service,discovery}.py`,
`backend/analysis/{services,api}.py`, `backend/grandee/settings.py`; frontend
`api/{client,queries,types}.ts`, `lib/analysis.ts`,
`hooks/useAnalysisWorkspace.ts`, `components/{AnalysisPanel,SchedulePanel}.tsx`;
tests `core/tests/test_annotated_pdf.py`,
`analysis/tests/test_region_options.py`, additions to
`core/tests/test_schedule_extraction.py`, `benchmarks/tests/test_discovery.py`
and `lib/analysis.test.ts`.

Commands tested and observed results: `manage.py test` 660 tests, OK, 9
skipped (PostgreSQL and LibreOffice checks that need those installed);
`tsc -b` clean; `vitest run` 200 passed; `vite build` succeeds. Driver runs:
13 files as stored and 13 as never-seen copies, 2,928 API calls in all, no 5xx
response and no traceback in the server log. Browser runs on the never-seen
copies: 13 files, every step passed, no console error and no failed API call.
The 65-page scan was analysed whole through the UI (2,144 proposals, 6.4
minutes) and applied.

Not fixed, observed on these drawings:
- Detection still over-proposes. The analysis proposed 37 windows on one
  bungalow plan and 70 on another; many are wall lines. The UI stops for review
  before anything is applied, and the README already says extraction accuracy
  is unverified on whole real drawings.
- A schedule region that covers two tables returns one of them. The intended
  "more than one schedule was found" warning does not fire because rules are
  clustered by position alone, so lines from the second table merge into the
  first. Selecting each table on its own extracts all six tables on the three
  schedule sheets correctly.
- White pages of the scanned book that carry an OCR text layer (design
  descriptions with a perspective and a lot plan) are read as digital pages,
  and a region is drawn around the sketch. They are not plan sheets either way.
- `private/analysis/dataset_manifest.json` still supplies plan regions for the
  13 known files by content hash, so results on those files do not show what a
  new upload gets. It was generated before the renderer fix; regenerate it or
  compare against byte-altered copies when judging detection.

## 18 December 2026 — Regions holding more than one schedule

Session: Claude Code, local. No model was called at runtime.

Task: the item left open above — a schedule region that covers two tables
returned one of them, with rows blanked or missing and no warning.

Cause: every strategy built one grid from all the rules in the region. Rules
were merged by position alone, so two tables side by side shared one set of row
guides and two stacked tables shared one set of column guides. The existing
"more than one schedule" check only counted column-per-opening candidates, and
the merged rules stopped the second candidate from being recognised.

Fix:
- Rules that cross or touch are grouped into ruled frames
  (`_ruled_frames`), using runs that end at a gap (`_rule_runs`). Each frame is
  extracted on its own, exactly as if it had been selected, and kept when it
  reads as a schedule: a mark column, a size or quantity column, and real
  marks. A frame that encloses a schedule already found, such as a sheet
  border, is not counted, and neither is a revision table or a diagram.
- When two or more schedules are found the region is not extracted, for any
  strategy: status `no_table`, no records, and a warning that says how many
  were found. The response carries `schedule_regions`, one entry per schedule
  with its region, row count and lowest and highest mark.
- The Schedules panel shows one button per schedule found, for example
  "Extract W01 to W21 (21 rows)". It selects that schedule on the drawing and
  extracts it.
- `DETECTOR_VERSION` is now `schedule-extract-4`, so results cached before this
  change and before the schedule fixes above are extracted again.

Files: `backend/core/services/{schedule_extraction,schedule_service}.py`,
`backend/core/tests/test_schedule_extraction.py`; frontend
`api/types.ts`, `hooks/useScheduleWorkspace.ts`,
`components/SchedulePanel.tsx`, `components/scheduleExtraction.test.ts`,
`index.css`.

Not covered: schedules with no ruled frame of their own. Two borderless
tables, or two tables that share a rule, are still read as one region.

## 18 December 2026 — Rubric review and hardening (Nexus session)

**Agent and routing.** Claude Code, connected to Fireworks Nexus. The agent's configuration pointed its model endpoint at Fireworks and loaded the buildathon's Nexus plugin. The Nexus command-line tools were installed on this machine on 15 December 2026 at 09:17, before the first commit. The registered model option is the builder's to state in the submission.

**Task.** Score the project against the published [judging rubric](https://ultra-fast-buildathon.fireworks.ai/rubrics), then fix what the scoring found.

| Finding | Decision | Files | Command tested | Observed result |
| --- | --- | --- | --- | --- |
| `manage.py test --parallel` crashed with `cannot pickle 'traceback' object`. The hidden failure was `409 … stored PDF for symbols.pdf is missing` in `similarity`. Three test modules created one media directory at import and deleted it in `tearDownModule`; parallel workers are forked from one process, so the first worker to finish deleted the directory under the others. | Remove the directory when the test process exits (`atexit`) instead of in `tearDownModule`. | `backend/core/tests/base.py`, `backend/core/tests/test_annotated_pdf.py`, `backend/similarity/tests/test_api.py`, `backend/analysis/tests/test_workflow.py` | `manage.py test` and `manage.py test --parallel 4` | Both: 688 run, 9 skipped, 0 failed. Before: serial passed, parallel aborted. |
| The control browser run failed 1 of 30 checks while the machine was busy: the script read the bill total label before the UI re-rendered after a rate edit. | Wait for the label instead of reading at once. Product code unchanged. | `scripts/day6-e2e.mjs` | `node scripts/day6-e2e.mjs --mode control` and `--mode walls` on a separate instance | Control 30 of 30 (twice), walls 3 of 3. |
| The optional AI Review feature was uncommitted and had only its own report as evidence. | Re-run its browser check before committing it. | none | `node scripts/ai-review-e2e.mjs` against its local mock endpoint | 18 of 18. No live model call was made. |
| The README was 522 lines, mixed current and historical results and contradicted itself about model use. It stated no quantified benefit. | Move the reference material to `docs/reference.md` and correct it. Rewrite the README around the problem, a quantified benefit with stated assumptions, the demo, reproducible checks, model configuration and limitations. | `README.md`, `docs/reference.md` | Link check over the README and reference | All relative links resolve. |
| `Grandee-Review.md` was tracked twice. | Keep the copy in `docs/`. | `Grandee-Review.md` (removed) | `cmp` | The two files were identical. |

**Other checks re-run.** Frontend: 209 unit tests passed, type check and production build passed. Django system check and `makemigrations --check`: clean.

**Limitations.** LibreOffice and PostgreSQL were not available in this session, so six workbook tests and three row-lock tests were skipped; the release pass earlier the same day ran both. The manual-side times in the README's benefit estimate are assumptions, not measurements. AI Review still has no live evaluation. The lint run reports warnings only (`set-state-in-effect` in `CanvasStage.tsx`); they were left alone this close to the deadline.
