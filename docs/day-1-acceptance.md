# Grandee Day 1 — engineering review and acceptance report

**Date:** 15 December 2026
**Scope:** the Day 1 implementation on branch `day-1-foundation`, reviewed against [docs/day-1.md](day-1.md) and the Day 1 brief in `CLAUDE.md`.
**Method:** code review of every backend service, API endpoint and frontend component. Each suspected defect was reproduced against an isolated database or the running app before it was fixed, and every fix has a regression test. The running application (Django on `127.0.0.1:8000`, Vite on `127.0.0.1:5175`) was then driven end to end in Chromium with Playwright.

Status key: **PASS** = verified by an automated test and/or a recorded browser run · **FAIL** = does not meet the requirement · **UNTESTED** = not verified in this environment (reason given) · **PARTIAL** = meets the requirement with a stated limitation.

---

## 1. Summary

| | Before review | After review |
| --- | --- | --- |
| Backend tests | 27 passed | **58 passed** |
| Frontend unit tests | 6 passed | **24 passed** |
| Production build | passed | passed |
| Browser audit (37 checks, every button and shortcut) | not run | **37 / 37 passed** |
| Reproducible defects found | — | **37** (all fixed, all with regression coverage) |
| Day 1 requirements failing | — | **0** |
| Requirements untested | — | 2 (see §4) |

No placeholder functionality or mock data was found in application code. Search results: the only literal codes outside tests are the seeded `D01`/`W01`/`WALL` classifications in migration `0002`, and the sample's counts and rates appear only in tests, which read `samples/expected.json`. Every button and shortcut was exercised in the browser audit. Before the fixes, one button did nothing ("Try again" on a render error, D-11) and one was misleading (the inspector's "focus this row", D-31).

---

## 2. Requirements matrix (docs/day-1.md)

### 2.1 Upload and persistence

| Requirement | Status | Evidence |
| --- | --- | --- |
| Create a project | PASS | `test_documents`, browser audit "Create project" |
| Accept a local PDF through the real upload path | PASS | `upload_sample()` uses multipart; browser file chooser |
| Validate size and PDF structure | PASS | `test_non_pdf_and_empty_files_rejected`, `test_corrupt_upload_rejected_without_losing_existing_work` |
| Preserve original bytes | PASS | SHA-256 and byte-for-byte comparison in `test_upload_preserves_bytes_and_enumerates_pages` |
| Enumerate pages | PASS | 2 sheets of 792 × 600 pt; CropBox used (D-22) |
| Selectable thumbnails | PASS | browser audit "Thumbnails render drawing pixels" (187 / 236 dark pixels) |
| Editable sheet names and revisions | PASS | `test_sheet_names_and_revisions_persist`; browser audit, including Escape cancelling (D-26) |
| Reopening a project restores state | PASS | acceptance test (fresh client), browser reload and backend restart |
| Reject a corrupt file without losing earlier work | PASS | API test and browser audit "Corrupt PDF rejected" |

### 2.2 Viewer

| Requirement | Status | Evidence |
| --- | --- | --- |
| Render with PDF.js | PASS | browser audit; unit tests load real PDFs with PDF.js |
| Fit, zoom, pan, rotate, switch pages | PASS | browser audit: 100 → 120 → 144 → 120 %, ctrl+wheel, fit 100 %, rotate 0/90/180/270, previous/next, thumbnails, sheet chips |
| Place, move, remove labelled door and window markers | PASS | browser audit (tools, drag, Delete with confirmation); unique labels (D-2) |
| PDF viewport transforms in both directions | PASS | `normalisedToViewport` / `viewportToNormalised` wrap `convertToViewportPoint` / `convertToPdfPoint` |
| Store each marker against one page | PASS | `Entity.sheet` FK; cross-project linking refused |
| Round trips after zoom, 90° rotation and resize | PASS | `coordinates.test.ts`: 4 page geometries × 4 rotations × 2 stage sizes × 4 zooms × 4 points through real PDF.js viewports; browser check ≤ 1.2 px across rotation, zoom, resize and reload (§3.1) |

### 2.3 Bidirectional BOQ

| Requirement | Status | Evidence |
| --- | --- | --- |
| Create section and item records | PASS | `test_section_and_item_crud`; browser audit |
| Select an active row before marking | PASS | browser audit "Door tool … creates a linked marker for the active row" |
| Assign existing markers | PASS | inspector "Link this marker", bill-row dropdown, `/links` API |
| Persist item number, description, unit, rate, linked IDs, adjustment history | PASS | API tests; browser reload |
| Default to No. for counts | PASS | model default, `create_item`, blank unit refused (D-7) |
| Quantity = unique links + explicit adjustments | PASS | `test_quantity_derives_from_unique_links_across_sheets`, `test_duplicate_ids_in_one_request_count_once` |
| Row click lists sheet counts and highlights only its markers | PASS | browser audit: chips "A101 2, A102 2", 2 highlighted / 2 dimmed |
| Marker click selects the row | PASS | browser audit; the selected row now scrolls into view (D-31) |
| Prevent double counting | PASS | single FK, 409 on conflicting link, row locks (D-14), reassignment moves the count |
| Confirm destructive changes | PASS | marker, row and section deletes confirmed; cancel verified in browser |
| Support undo | PASS | delete/move/link/edit undo and redo; Ctrl+Z / Ctrl+Shift+Z / Ctrl+Y (D-33) |
| Override shows linked vs entered and requires a reason | PASS | API 400 without reason; UI shows "4 linked … Override 5"; failed saves keep input (D-28) |
| Adjustments visible in export | PASS | Adjustments tab; `test_workbook_structure_and_formulas` |
| A changed count invalidates verification | PASS | links, deletes, drawing deletion (D-8), undo/redo (D-9) |

### 2.4 Workbook

| Requirement | Status | Evidence |
| --- | --- | --- |
| Editable .xlsx with BOQ and References tabs | PASS | plus an Adjustments tab |
| Excel amount formulas; blank for missing rates | PASS | `=IF(OR(D="",E=""),"",ROUND(D*E,2))` |
| Subtotal formulas | PASS | `=SUM(F…)` per section; total `=SUM(subtotals)` |
| Sheet names, revisions and marker IDs | PASS | References tab; grouped by sheet and label (D-23) |
| Link each bill row to its evidence location | PASS | hyperlink to the References range |
| User text is literal | PASS | `=SUM(A1:A2)` descriptions and labels stay strings |
| Reopen with openpyxl to verify formulas and references | PASS | export tests |
| Verify arithmetic separately | PASS | Decimal arithmetic in tests, **plus** formulas recalculated by `pycel`, matching server amounts to the cent (`test_formulas_recalculate_to_server_amounts`: NGN 262,380.19 with cents, fractional adjustment, override, missing rate, empty section) |

### 2.5 Acceptance run (samples/Grandee-demo.pdf)

| Step | Status | Observed |
| --- | --- | --- |
| Upload the sample through the real path | PASS | 2 sheets |
| Mark each door and window once on each floor | PASS | 8 markers on the drawn swings and double lines |
| Use expected.json rates | PASS | read from the file in tests; entered in the UI |
| Select D01 and check both sheets | PASS | A101: 2, A102: 2 |
| Remove one ground-floor door | PASS | 3 doors, **NGN 255,000** for D01, **NGN 555,000** overall |
| Undo | PASS | **NGN 640,000** |
| Rotate, zoom, reload and confirm alignment | PASS | §3.1 |
| Try a second unrelated PDF | PASS | accepted; no quantities invented |
| No prefilled quantities | PASS | new rows start at 0; no seeded bill |

### 2.6 Stop boundary

Automatic extraction, grid generation, measurements, pricing suggestions, standards, authentication and deployment are not implemented, as required. Wall polylines exist in the model, API and overlay with stable references and no inferred lengths. The tracing tool is not exposed in the UI (optional item).

---

## 3. Focus areas

### 3.1 Drawing coordinate transformations

Three generated PDFs test geometry the sample cannot: an offset MediaBox `[100 200 700 600]`, an intrinsic `/Rotate 90`, and an A1 sheet. Each has a red square at normalised (0.25, 0.75). In Chromium the script clicked the square's rendered centre, then measured the distance from the marker to the square after each change:

| PDF | Stored (x, y) | Initial | rot 90 | rot 180 | zoom 2× | resize | reload | rot 270 | rot 0 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `/Rotate 90` | 0.25, 0.7509 | 0 px | 0.5 | 1.0 | 1.2 | 0.7 | 0.5 | 0.7 | 0 |
| offset box | 0.2496, 0.75 | 0 px | 0.6 | 0 | 0.4 | 0.8 | 0.8 | 0.4 | 0 |
| A1 | 0.2496, 0.7494 | 0 px | 1.1 | 0.5 | 0.4 | 1.2 | 0.4 | 0.6 | 0 |

Before the fix, the offset PDF stored (0.451, **1.0**) — clamped and wrong — and drifted 77–237 px. The `/Rotate 90` page was displayed sideways. A reload also triggered "Cannot use the same canvas during multiple render() operations" and blanked the viewer (D-10, D-12, D-13).

### 3.2 Annotation persistence

Markers survive reload and backend restart. Null coordinates, unknown sources and point↔wall reclassification are refused (D-3, D-4, D-5). Labels are never reused on a sheet (D-2). A failed inspector edit no longer leaves a select showing the rejected value (D-30).

### 3.3 Bidirectional BOQ synchronisation

The inspector reflects the saved marker as soon as the PATCH returns (D-32). Selecting a marker scrolls its row into view (D-31). Undo/redo apply the server's history status immediately, so a fast Ctrl+Z → Ctrl+Shift+Z is no longer dropped (D-33).

### 3.4 Duplicate quantity prevention

Structural (one FK per occurrence), plus 409 on conflicting links, de-duplicated IDs within a request, row locks during the check (D-14), cross-project refusal, and reassignment that moves the count. All covered by `LinkingTests`.

### 3.5 Manual quantity overrides

A reason is required; linked, derived and entered values are all shown; clearing is audited; undo restores the previous quantity. A failed override writes nothing (all-or-nothing validation, D-6). The quantity editor keeps the user's input and shows the server message when a save is refused (D-28). Negative adjustments are allowed down to zero effective quantity (D-7, D-29).

### 3.6 Excel formula accuracy

Formulas were recalculated by `pycel` (an independent Excel formula engine, test-only dependency) and compared with server Decimal amounts to the cent, including 2.333 × NGN 1,234.56 = 2,880.23, 4.5 × NGN 999.99 = 4,499.96, a blank amount for a missing rate, and an empty section.

### 3.7 Database integrity

Money and quantity input is validated before any write. NaN, Infinity, out-of-range and over-precision values previously caused 500s, silent truncation, or a stored value that made **every later BOQ read fail** (D-1). No-op saves no longer pollute the undo stack and audit trail (D-6, D-15). Deleting a drawing clears verification on affected rows and discards stale undo snapshots (D-8). `makemigrations --check` reports no drift.

### 3.8 Error handling

| Case | Result |
| --- | --- |
| Corrupt / empty / non-PDF / encrypted upload | 400 with a plain message; existing work intact |
| Bad numbers, malformed IDs, invalid geometry | 400 with a field-specific message (no 500s, D-1, D-11) |
| Cross-site write from another origin | 403 (D-16) |
| Server unreachable | "Cannot reach the Grandee server" with a working Try again |
| Page render failure | Try again now clears the error and re-renders (D-11) |
| Rejected cell edit | toast, and the cell reverts to the saved value (D-25) |

### 3.9 Frontend usability

Fixed: Escape saving instead of cancelling (D-26), double saves on Enter/arrow + blur (D-27), new rows opening the quantity editor instead of the description (D-19, D-34), duplicate rows from repeated clicks (D-35), blank section titles and units (D-20), unlabelled inputs (D-21), arrow-key row navigation (D-24), Escape/Enter in the quantity editor (D-29), Ctrl+Z with nothing to undo showing an error (D-33).

### 3.10 Performance

Measured on an isolated database with 3 drawings, 60 sheets, 3,000 markers and 300 bill rows (warm requests):

| Endpoint | Before | After |
| --- | --- | --- |
| Project detail | 131 queries, 159 ms | **4 queries, 9–11 ms** |
| Project list | 5 queries; cartesian join (992 ms on first call) | **1 query, 4 ms** |
| BOQ | loads every marker; 105–205 ms | **5 queries, 25 ms** |
| Export | **308 queries**, 1,006 ms | **8 queries**, 750 ms (openpyxl write time) |

`PerformanceTests.test_query_counts_are_constant` fails if any of these endpoints' query counts grow with data. The canvas backing store is capped at 16.7 M pixels so A1 sheets at 6× on 2× displays stay renderable (D-12).

### 3.11 Test coverage

| Suite | Count | Covers |
| --- | --- | --- |
| `test_documents` | 8 | upload, validation, persistence, sheets |
| `test_entities` | 7 | markers, rotation independence, undo/redo |
| `test_boq` | 9 | rows, derivation, links, overrides, verification |
| `test_export` | 2 | workbook structure, formulas, literal text |
| `test_acceptance` | 1 | full docs/day-1.md §5 run from expected.json |
| `test_review_regressions` | 31 | every backend defect below, performance, pycel recalculation |
| `coordinates.test.ts` | 14 | real PDF.js round trips, page box, rotation, canvas cap |
| `ui.test.ts` | 10 | editable-cell keyboard and failure behaviour, item numbering |
| Browser audit (Playwright, not committed) | 37 | every button, shortcut and state in the running app |

---

### 3.12 Browser runs (final)

Final full audit (`ui-audit.js`, fresh project, Chromium 1600 × 950): **37 / 37 passed**, with no uncaught console errors. The 10 network-level console entries came from intentional 400 responses and aborted requests. The original Day 1 §5 script was rerun after the fixes:

| Step | Observed |
| --- | --- |
| Mark 4 D01 + 4 W01 across A101/A102 | **NGN 640,000.00** (340,000 + 300,000) |
| Select D01 | A101: 2, A102: 2; marker click selects its row |
| Delete one ground-floor door | 3 doors, **255,000.00**, total **555,000.00** |
| Undo | **640,000.00** |
| Rotate 90°, zoom 120 %, fit | 4 markers still on the sheet |
| Override D01 to 5 with reason; clear | 725,000.00 → 640,000.00 |
| Reload | 640,000.00, 4 markers, sheet A101 |
| Export, then recalculate with pycel | 340,000 / 300,000 / subtotal 640,000 / total 640,000; 8 references grouped by sheet |

Audit history, for transparency: the first audit runs failed several checks. Those failures exposed D-26 (Escape saving), D-33 (dropped redo), D-34/D-35 (new-row focus race and duplicate rows) and D-30/D-32. Two other failures were script artefacts: clicking the row centre hits the Qty button, and clicking an input makes the next `d` keypress type into the cell. The script was corrected to click the row's padding. Each defect fix was confirmed by a later run and has a unit or API regression test where one is practical.

## 4. Untested

| Item | Reason |
| --- | --- |
| Formula recalculation in Microsoft Excel or LibreOffice | Neither is installed. Formulas were recalculated with `pycel` instead, and `fullCalcOnLoad` is set |
| PostgreSQL | Migrations are PostgreSQL-compatible and `select_for_update` is used, but only SQLite was run |

Windows setup (documented in the README) was also not executed in this Linux/WSL environment.

---

## 5. Defects found and fixed

Every defect was reproduced before fixing. "Test" names the regression test (backend tests are in `core/tests/test_review_regressions.py`; frontend tests in `src/lib/coordinates.test.ts` and `src/components/ui.test.ts`). "Audit" means the browser audit check.

| # | Area | Defect (reproduction) | Fix | Regression test |
| --- | --- | --- | --- | --- |
| D-1 | Integrity | `NaN`, `Infinity`, `1e30` rates → 500; a stored `1e30` made every BOQ read 500; `12.345` silently truncated; `-0` shown as `-0.00` | `parse_decimal`: finite, column range, decimal places, −0 → 0, validated before writes | `DecimalValidationTests` (4) |
| D-2 | Annotation | Auto-labels reused after a delete (`D01-2` twice on one sheet) | next unused suffix per sheet | `test_auto_labels_are_never_reused_on_a_sheet` |
| D-3 | Annotation | `PATCH {"x": null}` erased a marker's position | null coordinates refused for point markers; blank labels refused | `test_null_coordinates_cannot_erase_a_marker`, `test_blank_label_rejected` |
| D-4 | Integrity | Any `source` accepted (`"banana"`) | validated against choices | `test_unknown_source_rejected` |
| D-5 | Annotation | A door could be reclassified as a WALL, leaving no geometry | point↔wall changes refused | `test_point_marker_cannot_become_a_wall`; audit |
| D-6 | Undo | No-op bill saves created undo entries; a failed override could leave a half-applied adjustment in memory | validate all first; compare snapshots | `test_noop_quantity_save_does_not_add_history_or_audit`, `test_failed_override_writes_nothing` |
| D-7 | BOQ | Negative adjustments produced negative quantities and amounts; a blank unit was accepted | effective quantity must stay ≥ 0; unit required | `test_adjustment_cannot_make_quantity_negative`, `test_blank_unit_rejected` |
| D-8 | Verification | Deleting a drawing changed counts but left rows verified | invalidate affected rows | `test_deleting_a_drawing_invalidates_verification` |
| D-9 | Verification | Undo/redo changed counts but kept verification | invalidate rows referenced by the snapshot | `test_undo_and_redo_invalidate_verification` |
| D-10 | Viewer | Overlapping PDF.js renders on one canvas blanked the viewer ("Cannot use the same canvas…") | cancel and await the previous render task | browser coordinate run, audit (no render errors) |
| D-11 | Errors | "Try again" on a render error did nothing (error never cleared; canvas unmounted). Malformed IDs in `/links` → 500 | retry clears state and re-renders; IDs validated → 400 | `test_malformed_ids_return_400`; audit |
| D-12 | Performance | Unbounded canvas size at high zoom on large sheets | 16.7 M pixel cap | `caps the canvas backing store…` |
| D-13 | Coordinates | Offset page boxes stored wrong coordinates; intrinsic `/Rotate` ignored in viewer and thumbnails | normalise against `page.view`; rotation = page + sheet | 6 PDF.js round-trip tests; §3.1 |
| D-14 | Duplicates | Link check not locked (race on PostgreSQL); duplicate IDs in one request | `select_for_update` and de-duplication | `test_duplicate_ids_in_one_request_count_once` |
| D-15 | Undo | No-op marker saves created undo entries | snapshot comparison | `test_noop_entity_save_does_not_add_history` |
| D-16 | Security | Cross-origin `text/plain` POST created a project (CSRF against the loopback API) | `LoopbackOriginMiddleware` | `OriginGuardTests` (2) |
| D-17 | Performance | Project detail: 131 queries (eager `getattr` defaults ran count queries per sheet) | subquery annotations | `test_query_counts_are_constant` |
| D-18 | Performance | Project list: multiplying joins; export: 308 queries (`order_by` defeated the prefetch); BOQ loaded every marker | subqueries, in-memory sort, annotated counts | `test_query_counts_are_constant`, `test_project_counts_are_correct_with_many_relations` |
| D-19 | Usability | Adding a row opened the quantity editor instead of the description | focus the description | audit "Add row focuses its description" |
| D-20 | Usability | A blank section title was silently ignored but left the field empty | required cells revert | `does not save a blank required value…` |
| D-21 | Accessibility | Inspector "Reference label" `<label>` not associated with its input | `id` on the cell | `associates with an external label through id` |
| D-22 | Viewer | Sheet size from MediaBox while PDF.js shows the CropBox | store CropBox | `test_cropbox_dimensions_are_stored` |
| D-23 | Export | References and sheet counts in link-creation order (A101, A102, A102, A101) | group by drawing, page, type, label | `test_references_are_grouped_by_sheet_and_label` |
| D-24 | Usability | No arrow-key movement between bill rows | ArrowUp/ArrowDown move within a column | `arrow keys commit and move…` |
| D-25 | Usability | A rejected cell edit (`abc`) stayed on screen as if saved | revert on rejected save | `reverts to the saved value…`; audit |
| D-26 | Usability | **Escape saved instead of cancelling** (blur committed the stale draft) — cells and notes | cancel flag | `escape cancels the edit … even though it blurs`; audit |
| D-27 | Usability | Enter/arrow followed by blur saved twice | pending-draft guard | `blur saves an edit once` |
| D-28 | Overrides | The quantity editor closed before the save resolved, losing input on a server error | await the save, show the error, keep the input | audit "too-negative stays open with error" |
| D-29 | Overrides | The editor rejected all negative adjustments despite its "+ / −" label; no Escape/Enter | allow negatives (server bounds them); keyboard support | audit |
| D-30 | Annotation | A rejected select change kept showing the rejected option | restore the DOM value | audit "classification change … refused" |
| D-31 | Sync | Selecting a marker could select an off-screen row; the inspector's "focus row" button did nothing visible | scroll the selected row into view | audit "Marker click selects its bill row" |
| D-32 | Sync | The inspector showed stale values until the full workspace refetch | apply mutation responses to the cache | audit "label, notes, verification persist" |
| D-33 | Undo | Ctrl+Shift+Z right after Ctrl+Z was ignored (stale history status); Ctrl+Z with nothing to undo raised an error toast | apply returned status; empty stack is a quiet no-op; Ctrl+Y redo | audit "Ctrl+Z undo and Ctrl+Shift+Z redo", "nothing to undo" |
| D-34 | Usability | New-row focus raced React rendering, so typing could hit tool shortcuts | the row focuses itself on mount | `takes focus when mounted with autoFocus…`; audit |
| D-35 | Integrity | Repeated clicks or Enter on "Add bill row" created duplicate rows numbered `1.2` | button disabled while pending; unique next number | `never proposes an item number that already exists` |
| D-36 | Errors | Unlink with malformed IDs → 500 | caught → 400 | `test_malformed_ids_return_400` |
| D-37 | Build | Test files compiled with app types (no Node types) | separate `tsconfig.test.json` | `tsc -b` |

---

## 6. Known limitations (not defects within Day 1 scope)

- Single-user, loopback only; no authentication.
- Undo excludes section and row creation/deletion and sheet metadata; those deletes are confirmed instead. Linking several markers in one request records one undo step per marker.
- An unlink or delete after a negative adjustment can still lower the effective quantity below zero. The adjustment is validated when it is entered, not on later evidence changes.
- Keyboard tool shortcuts (V/D/W) are ignored while a text cell has focus, as in spreadsheets. Press Escape or click the drawing first.
- The wall-tracing tool is not exposed (optional item).
- Coordinates stored before this review for PDFs with offset page boxes are not migrated. No such PDFs exist in this repository.
- The browser audit script lives outside the repository. It runs against live servers and is not part of CI.

## 7. Commands

```bash
# backend tests (58)
cd backend
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python manage.py test core

# frontend tests (24), typecheck and build
cd frontend
npm test
npx tsc -b
npm run build
```
