# Grandee

Grandee turns architectural drawings into an editable bill of quantities (BOQ) where every quantity stays traceable to the drawing, sheet and marker that produced it. Built for quantity surveyors in Nigeria, starting with manual takeoff of architectural PDFs.

This repository is the Day 1 foundation, plus automatic architectural grid detection. It provides:

- a working Django API and React workspace;
- persistent projects and PDF pages;
- manual door and window markers;
- a spreadsheet-style bill, with highlighting between bill rows and markers;
- undo/redo;
- an editable Excel export;
- detected, editable grids.

No runtime AI calls, cloud services, Docker, Redis or authentication are required. The app binds to loopback for a single user.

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

**Architectural grids** (full guide: [docs/grid-detection.md](docs/grid-detection.md))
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
- Measured against labelled synthetic sheets: [docs/grid-evaluation.md](docs/grid-evaluation.md).

**Reference grids and grid references** (full guide: [docs/reference-grids.md](docs/reference-grids.md))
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
- Measured end to end: [docs/reference-evaluation.md](docs/reference-evaluation.md) (1,056 of 1,056 synthetic entities assigned correctly on held-out seeds).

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

## Requirements

- Python **3.12**
- Node.js **20+** (developed on Node 24)
- npm 10+
- Optional: [`uv`](https://docs.astral.sh/uv/) for faster virtualenv setup

No PDF system binaries are required.

- Page parsing uses `pypdf`.
- Rendering in the browser uses PDF.js.
- Grid detection uses `pdfminer.six`, `pypdfium2`, OpenCV (headless) and NumPy. All are pip wheels for Windows, macOS and Linux.
- Optional: [Tesseract](https://github.com/tesseract-ocr/tesseract) reads grid labels on **scanned** sheets. Without it, those labels are left for you to type; nothing is guessed. On Windows, install the UB Mannheim build and set `GRANDEE_TESSERACT_CMD`. See [docs/grid-detection.md §5](docs/grid-detection.md#5-setup).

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

Vite proxies `/api` to `http://127.0.0.1:8000`. If port 5175 is occupied, change `server.port` in `frontend/vite.config.ts`; the backend target must stay 8000 unless you also update the proxy.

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

The backend has 128 tests:

- `core` (58): API, BOQ, export, the full Day 1 acceptance run and review regressions;
- `grids` (70): label rules, geometry, detection on synthetic sheets, coverage, reference-grid generation, entity-to-grid assignment, review flags, history, issues, export columns, and the HTTP workflows, including failure paths.

Install the test-only extras first. `pycel` recalculates exported Excel formulas, so the workbook arithmetic is checked by an independent engine:

```bash
cd backend
uv pip install --python .venv/bin/python -r requirements-dev.txt   # or: .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python manage.py test core grids -v 2
```

Grid precision and recall against labelled sheets (about 4 minutes; writes `docs/grid-evaluation.md`):

```bash
.venv/bin/python manage.py evaluate_grids
```

Reference-grid generation and entity-to-grid assignment end to end. This takes about a minute, runs in a rolled-back transaction with temporary uploads, and writes `docs/reference-evaluation.md`:

```bash
.venv/bin/python manage.py evaluate_references --seed 5050
```

Without `requirements-dev.txt` the suite still runs; only the Excel recalculation test is skipped.

Frontend unit tests (41) cover:

- coordinate round trips through real PDF.js viewports;
- canvas limits;
- editable-cell keyboard behaviour;
- grid overlay alignment at every zoom and rotation;
- snapping and nudging;
- focus-to-entity zoom and pan, wall and area trace rules, and reference display.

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
docs/                 Day 1 brief, build log, architecture notes
samples/              synthetic two-page demo PDF and expected counts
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

Grid edits have their own per-sheet undo stack. See [docs/grid-detection.md](docs/grid-detection.md).

**Future extension points.**

- Detected entities can set `source="detected"` and `confidence` without a schema change.
- Geometry is already JSON-compatible for polylines.
- Services are separated, so CV detection, schedule interpretation, wall reconstruction, grid references for markers and Claude-assisted label review can be added without redesigning BOQ or evidence records.

None of these run today. The assisted-review endpoint exists but is disabled.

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
| `GRANDEE_WEB_PORT` / `GRANDEE_API_PORT` | `5175` / `8000` | Vite dev server port and API proxy target, if the defaults are taken |

---

## Acceptance results (15 December 2026)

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

Backend suite: **27 passed** at the Day 1 build; **58 passed** after the engineering review. Frontend unit suite: **6 → 24 passed**. Production build: **passed**. The engineering review and its results are in [docs/day-1-acceptance.md](docs/day-1-acceptance.md).

Excel formulas were verified structurally by reopening the workbook with `openpyxl` and by independent Python arithmetic. This environment has no Excel/LibreOffice engine, so the formulas were not recalculated by a spreadsheet application; `fullCalcOnLoad` is set so Excel recalculates on open.

---

## Known limitations

- Single-user, no authentication or authorisation; intended for loopback only.
- Grid detection is automatic, but every other takeoff step is manual. There is no entity detection, schedule extraction, wall reconstruction or AI call.
- Grids are not yet linked to markers or bill rows.
- Reference-grid generation assumes rectilinear plans (two orthogonal directions per region) and has been measured on synthetic sheets and the demo PDF only. See [docs/reference-grids.md §9](docs/reference-grids.md#9-limitations).
- Scanned-sheet grid labels fall short of the 90% target (about 84% precision and 81% recall on held-out scans). See [docs/grid-detection.md §7](docs/grid-detection.md#7-known-limitations).
- Sheet numbers and revisions are entered manually; text is not extracted from the PDF.
- Thumbnails are rendered client-side each session; there is no server thumbnail cache.
- Wall polylines exist in the API/overlay, but there is no wall-tracing tool in the UI yet.
- Undo covers occurrences, links and bill-field edits. Creating/deleting sections or rows and editing sheet metadata are not in the undo stack; deletes require confirmation.
- Linking several markers in one request records one undo step per marker.
- Coordinates stored for PDFs with an offset page box before the review fix (none in this repository) are not migrated.
- Project/drawing delete and project rename exist in the API but are not exposed in the UI.
- The viewer is desktop-first (minimum ~980 px wide); there is no mobile layout.
- Page dimensions come from the PDF MediaBox; unusual CropBox-based PDFs may need adjustment.
- The workbook formulas were not evaluated by Excel/LibreOffice in this environment (see above).
- No deployment, container, cloud account or CI is configured; the app is not published.

## Remaining Day 1 requirements

All required Day 1 behaviours in `docs/day-1.md` are implemented and exercised. The optional wall-polyline drawing tool (explicitly deferred by the stop boundary) is the main non-essential gap; backend storage and overlay rendering are ready for it.

## Notes

- `samples/Grandee-demo.pdf` is a synthetic schematic for interaction testing, not a construction document.
- No client drawings, credentials, dashboards or prior proprietary source are included.
- Development decisions, commands and test results are recorded in [docs/build-log.md](docs/build-log.md); the data model and extension points are described in [docs/architecture.md](docs/architecture.md).
