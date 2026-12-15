# Grandee

Grandee turns architectural drawings into an editable bill of quantities (BOQ) where every quantity stays traceable to the drawing, sheet and marker that produced it. Built for quantity surveyors in Nigeria, starting with manual takeoff of architectural PDFs.

This repository is the Day 1 foundation: a working Django API and React workspace, persistent projects, PDF pages, manual door/window markers, a spreadsheet-style bill, bidirectional highlighting, undo/redo and an editable Excel export.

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
- SVG overlay for markers; wall polylines are stored and rendered but the tracing tool is not exposed yet.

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
- Editable `.xlsx` with **BOQ**, **References** and **Adjustments** tabs.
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

No PDF system binaries are required; page parsing uses `pypdf` and rendering uses PDF.js in the browser.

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

Backend (58 tests: API, BOQ, export, the full Day 1 acceptance run and review regressions). Install the test-only extras first; `pycel` recalculates exported Excel formulas so the workbook arithmetic is checked by an independent engine:

```bash
cd backend
uv pip install --python .venv/bin/python -r requirements-dev.txt   # or: .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python manage.py test core -v 2
```

Without `requirements-dev.txt` the suite still runs; only the Excel recalculation test is skipped.

Frontend unit tests (coordinate round trips through real PDF.js viewports, canvas limits, editable-cell keyboard behaviour) and production build:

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

**Future extension points.** Detected entities can set `source="detected"` and `confidence` without a schema change; geometry is already JSON-compatible for polylines; services are separated so grid detection, CV, schedule interpretation, wall reconstruction and Claude-assisted review can be added without redesigning BOQ or evidence records. None of these run today.

### Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `GRANDEE_SECRET_KEY` | dev key | Set for any non-local use |
| `GRANDEE_DEBUG` | `1` | Set `0` to disable debug |
| `GRANDEE_DB_PATH` | `backend/db.sqlite3` | SQLite file |
| `GRANDEE_MEDIA_ROOT` | `backend/media` | Private uploads |
| `GRANDEE_MAX_PDF_BYTES` | 50 MB | Upload limit |
| `GRANDEE_DB_ENGINE` | unset | Set `postgres` with the `GRANDEE_DB_*` variables for PostgreSQL |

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
- Manual takeoff only: no automatic grid/entity detection, schedule extraction, wall reconstruction or AI calls.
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
