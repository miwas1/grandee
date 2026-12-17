# Grandee Day 4 readiness

Date: 2026-12-17. Branch: `day-2-reference-grids`, HEAD `a2444e7` with the
uncommitted Day 3.5 Prompt 1, Prompt 2 and Prompt 3 changes preserved in the
worktree. Nothing was committed, pushed, deployed or published.

## 0. Integrity gate

Prompt 1 (`docs/day-3-5-integrity.md`) is complete and the bill-integrity
regression suite is green: the existing count-based bill remains on its
authoritative `Entity.boq_item` FK path, with the Prompt 1 eligibility,
non-negative, stale-version, conflict and export fixes intact. The Day 4 layer
is therefore implemented **additively and behind feature flags**, default off:

- `GRANDEE_ENABLE_WALL_MEASUREMENTS=0` (wall runs, host openings, draft
  measurement breakdown, split/corner helpers, Shapely topology endpoint)
- `GRANDEE_ENABLE_TYPED_BOQ_LINKS=0` (typed `BOQEntityLink` create/backfill/
  parity/rollback)
- `GRANDEE_PDFIUM_VECTOR_EXTRACTOR=0` (opt-in performance-trial extractor; old
  pdfminer path remains the default because parity fails on real/sample sheets)

No live BOQ row is written by the Day 4 wall path. Existing manual takeoff,
UUID occurrence IDs, Decimal money/quantities, coordinate transforms, frozen
GridVersion/ReferenceIssue, AnnotationSet and chunked analysis advance are
preserved.

## 1. Pass / fail / untested matrix

| Item | Result | Evidence |
| --- | --- | --- |
| 1. WallRun + OpeningHost with stable sheet-revision and location evidence; physical opening count distinct from wall relationship; one door affecting several finishes without increasing door count | **PASS** (manual/API path, feature-flagged) | Models + migration `core/0010_day4_wall_links.py`; `core/services/measurements.py`; `core/tests/test_day4_measurements.py` (`WallTraceTests`, `TypedLinkAndParityTests`). Wall snapshot keeps source occurrence UUID, points, sheet revision, drawing SHA-256 and location/grid evidence. Hosting never creates an Entity; a door linked to a count row and two finish-face deduction links still has one occurrence and `linked_count=1`. |
| 2. Typed `BOQEntityLink` (item, occurrence, role, face, scope), additive migration, idempotent backfill, before/after count + money parity, rollback path, role uniqueness, old FK retained, measured areas outside integer COUNTIFS | **PASS** | `BOQEntityLink` model with `UniqueConstraint(item, occurrence, role, face, scope)`; `backfill_typed_links` creates 2 then 0 on repeat; `parity_report` matches old/typed linked counts, effective quantities and amounts; `rollback_typed_links` removes only `origin=backfill` links and leaves the old FK and manual links intact; export still uses the old COUNTIFS path with no measured-area sheet. |
| 3. Wall on B/2–4 with one D01 door + two windows: path, two faces, grid, host openings; split; ambiguous corner; parallel walls; grid rename changes references alone; temporary closures never billable; Shapely `polygonize_full` dangles/invalid edges surfaced | **PASS** (manual wall; automatic wall tracing not implemented) | API test produces `Axis B between 2 and 4`, two faces, 3 distinct hosts (1 door/2 windows), 18.00 m² draft gross per face; split keeps 2 hosts and 6.000 m total length; grid rename B→B1 changes only grid text/references; `wall_geometry.py` uses Shapely 2.2.0 `polygonize_full`, returns non-billable temporary closures and repair issues for dangles and invalid/self-intersecting rings; ambiguous-corner/parallel-wall tests pass. |
| 4. Deliberately paired schedule fixture: 4 D01 × 3 repeated floors = 12 once; schedule 11 raises one discrepancy; blank = unknown; other project's D01 has no effect; no matching unrelated private PDFs by label alone | **PASS** (isolated fixture service; real PDF schedule parsing not implemented) | `core/services/schedules.py` + `TopologyAndScheduleTests.test_schedule_fixture_three_repeated_floors_and_discrepancy`: plan 12 vs schedule 11 → one discrepancy (+1); blank → `unknown`, no discrepancy; other-project and unpaired-document rows ignored; duplicate superseded floor observation not double-counted. |
| 5. F-15 bounded context cache + document release on eviction; eliminate repeat page parsing; feature-flagged pypdfium2 comparison with parity checks; PDFium serialised; cold/warm end-to-end vs extraction time; peak memory; keep old path if parity fails | **PARTIAL / old path retained** | `detector_service._ContextCache` LRU bounded by `GRANDEE_CONTEXT_CACHE_MAX_BYTES` (releases PDF bytes/vectors/rasters on eviction); `vector_geometry` single-pass page parse and bounded page-vector cache; all PDFium calls wrapped in `PDFIUM_LOCK`; `benchmark_vector_extraction` command + 9 tests. Synthetic fixtures pass parity (curves, text, rotation, CropBox offset, nested form, clipping, symbol recall A/B/C). Real sample/dense sheets fail parity (text grouping / curves / circles), so `GRANDEE_PDFIUM_VECTOR_EXTRACTOR` stays **off by default** and the old pdfminer path remains active. |
| 6. Day 5 test-only dimensions 6×3 m; deduct 0.9×2.1 door + two 1.2×1.2 windows once per face = 13.23 m²; 1 m door = 13.02 m²; missing height pending, never zero | **PASS** (test-only, not wired to live BOQ) | `core/services/day5_measurement.py`; `Day5MeasurementFixtureTests`: 13.23, 13.02, both faces independently 13.23, missing wall/opening height → `status=pending`, `net_area_m2=None`. |
| Browser workflow in a real Chrome/Chromium browser | **UNTESTED** | No Chrome/Chromium binary in this environment. A jsdom component test for the feature-flagged `Day4WallPanel` passes; reproducible browser steps are below. |
| PostgreSQL migration/parity | **UNTESTED** | SQLite is the installed engine; migrations are PostgreSQL-compatible by construction only. |

## 2. Regression proof (exact commands and results)

Isolated test DB/media:

```bash
cd backend
GRANDEE_DB_PATH=/tmp/claude-1000/s/897824200184/scratchpad/day35p2.sqlite3 \
GRANDEE_MEDIA_ROOT=/tmp/claude-1000/s/897824200184/scratchpad/day35p2-media \
.venv/bin/python manage.py test -v 1

GRANDEE_DB_PATH=/tmp/claude-1000/s/897824200184/scratchpad/day35p2.sqlite3 \
.venv/bin/python manage.py makemigrations --check --dry-run
GRANDEE_DB_PATH=/tmp/claude-1000/s/897824200184/scratchpad/day35p2.sqlite3 \
.venv/bin/python manage.py check
```

- Full backend suite: **440 tests OK in 333.962 s** (run log
  `/tmp/claude-1000/s/897824200184/scratchpad/day4_full_backend.log`).
- Focused Day 4 + performance + related regression run: **132 tests OK in
  45.115 s**.
- Migrations check: `No changes detected`; Django check: `no issues`.
- Frontend: **14 files / 151 tests passed**; `npm run typecheck`, `npm run
  lint` (0 errors, pre-existing warnings) and `npm run build` completed.
- New regression tests: `core/tests/test_day4_measurements.py` (11 tests),
  `benchmarks/tests/test_performance_trial.py` (9 tests),
  `frontend/src/components/day4.test.ts` (2 tests).

## 3. Anonymised F-15 performance figures

Command:

```bash
cd backend
.venv/bin/python manage.py benchmark_vector_extraction \
  --pdf <sheet.pdf> --page 1 --label <label> --output <report.json>
```

Figures below are wall-clock seconds on the local CPU, with tracemalloc enabled
for the cold-extraction peak column (tracemalloc slows cold extraction; the
`cache_miss_s` column is the same path without tracemalloc). “End-to-end” is
region/detector work after extraction, separate from extraction time.

| Sheet | Path | Cold extraction (tracemalloc) s | Cache miss s | Warm hit s | End-to-end s | Peak tracemalloc MB | RSS delta MB |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Public sample (`Grandee-demo.pdf`, 2 KB) | old pdfminer | 0.1124 | 0.0148 | 0.0000 | 0.0056 | 0.181 | 0.70 |
| Public sample | pypdfium2 flag | 0.3883 | 0.0014 | 0.0000 | 0.0046 | 1.627 | — |
| Dense vector sheet (anonymised, 263 KB) | old pdfminer | 45.2121 | 5.2067 | 0.0008 | 16.8662 | 15.600 | 48.60 |
| Dense vector sheet | pypdfium2 flag | 8.4992 | 1.0786 | 0.0005 | 16.7679 | 10.755 | — |

Checks on the dense sheet: frame pass; lines 22,613 vs 22,613 exact; symbol
recall parity A 18/18, B 61/61, C 35/35; curves 307 vs 271 and circles 558 vs
58 fail parity; text content/grouping differs. Public sample: lines/curves/
circles/frame pass, text grouping fails parity. Because parity fails on real
and sample sheets, the pypdfium2 path remains **feature-flagged off** and the
old path stays default. On the synthetic fixtures (curves, text, rotation,
CropBox offset, nested form, clipping, symbol recall) parity passes.

## 4. Remaining blockers

1. **Human ground truth:** the eight-sheet blind queue in
   `private/annotations/queue/` is still pending human annotation and separate
   completion review; automatic detection accuracy remains unknown.
2. **Automatic wall detection:** only manually traced walls are supported; no
   automated wall-face pairing/detection was added.
3. **pypdfium2 parity:** curves/circles/text grouping fail on real/sample
   sheets; old pdfminer path stays default until parity is fixed and measured.
4. **Live bill integration:** measured wall areas and opening deductions are
   draft-only; typed links are backfilled/parity-checked but the old
   `Entity.boq_item` FK remains authoritative. No deduction approvals or
   measured-area export are wired into live BOQ rows.
5. **Schedule PDF extraction:** only the isolated paired-fixture reconciliation
   service exists; no schedule PDF/table parser or private-file matching.
6. **Browser/DB coverage:** real-browser execution and PostgreSQL migration
   parity are untested.

## 5. Readiness statement

- **Confirmed wall work:** **CONDITIONALLY READY** behind
  `GRANDEE_ENABLE_WALL_MEASUREMENTS=1` for a manually traced/confirmed wall
  through to a draft measurement breakdown and distinct host openings. Not ready
  for automatic wall tracing, live bill writes or approved measured quantities.
- **Automatic detection:** **NOT READY**. No human ground truth; detector
  accuracy remains unknown; pypdfium2 parity trial failed on real/sample sheets
  and the old path is retained.
- **Reviewed export:** **NOT READY for Day 4 measurements.** The existing
  count-based reviewed export remains covered by the Prompt 1 integrity suite,
  but measured wall areas/deductions are deliberately outside the live BOQ and
  COUNTIFS export.
- **Public demo:** **NOT READY / not deployed.** Only a local reproducible
  browser demo and a jsdom component test are provided; no publishing occurred.

## 6. Reproducible local browser demo (manual wall → draft breakdown)

1. Start backend with both Day 4 flags enabled and the frontend:

   ```bash
   cd backend
   GRANDEE_ENABLE_WALL_MEASUREMENTS=1 GRANDEE_ENABLE_TYPED_BOQ_LINKS=1 \
     .venv/bin/python manage.py runserver 127.0.0.1:8000
   # separate terminal
   cd frontend && npm run dev
   ```

2. Open `http://127.0.0.1:5173`, create a project and upload a PDF (for example
   `samples/Grandee-demo.pdf`). Open the sheet and use **Grids → Detect grids**
   (and confirm the grid if needed).
3. Choose the wall tool (**L**) and trace a wall polyline on the drawing; press
   **Esc** / switch to Select and click the wall marker.
4. In the right-hand **Wall measurement (draft)** panel enter confirmed
   `length_m` and `height_m` (e.g. `6.000` and `3.000`) and click **Create &
   confirm wall run**. The panel shows the grid reference, two faces, distinct
   opening count and draft gross area per face (deductions pending approval).
5. Click **Host on wall** next to a D01 door and windows. The distinct opening
   count increases once per occurrence; the same door can be linked to several
   finishes without creating another door.
6. Optional typed-link parity/rollback demo from another terminal:

   ```bash
   curl -X POST http://127.0.0.1:8000/api/projects/<project-id>/boq-links/backfill
   curl http://127.0.0.1:8000/api/projects/<project-id>/boq-links/parity
   curl -X POST http://127.0.0.1:8000/api/projects/<project-id>/boq-links/rollback
   ```

   The old bill total and legacy FK remain unchanged before and after rollback.
