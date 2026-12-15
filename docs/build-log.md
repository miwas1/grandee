# Grandee development record

## Disclosure

- Prior work: earlier Apstrog product concept and planning, disclosed in the starter brief.
- The starter brief and synthetic test fixture (`samples/Grandee-demo.pdf`, `samples/expected.json`) were prepared with ChatGPT and supplied with the repository.
- Nexus dashboard usage: **none claimed**. No Nexus dashboard session or usage metric was used to produce this work. The implementation session was Claude Code running locally on 15 December 2026; any future Nexus session should be recorded here separately with date, task, decision, files/commit, command tested, observed result and limitation.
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
