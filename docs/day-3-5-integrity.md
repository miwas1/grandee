# Grandee Day 3.5 — Prompt 1 integrity repairs

**Date:** 2026-12-17  
**Branch / HEAD at start:** `day-2-reference-grids` @ `a2444e7`  
**Scope:** Prompt 1 only (F-01, F-03, F-04, F-07/08, F-11/16). No Day 4 bill integration.  
**Environment:** Python 3.12.14 (`.venv`), Django 5.2.9, SQLite (installed DB engine), isolated test DB/media under `/tmp/claude-1000/s/897824200184/scratchpad/`, `GRANDEE_ALLOW_CLAUDE_DETECTION=0`. User `backend/db.sqlite3`, `private/` drawings and annotations were not modified.

## 1. Worktree inspection before changes

- `git status --porcelain --untracked-files=all` showed **no modified tracked files** and only untracked documents: `Grandee-Review.md`, `docs/Grandee-Day-3.5.md`, `docs/Grandee-Pre-Day-4-Review.md`, `docs/Grandee-Research-Notes.md`, `docs/Grandee-Review.md`, `docs/Grandee-Review.md:Zone.Identifier`.
- The Day 3 implementation (`backend/analysis/`, `backend/benchmarks/`, `backend/similarity/`, `backend/core/api_takeoff.py`, `backend/core/services/takeoff.py`, `core/migrations/0005`–`0006`, Day 3 frontend files) is **tracked** in commits `62f14ff`–`a2444e7`, not untracked.
- A private manifest was written to `private/day-3-5-manifest.txt` (ignored by Git).
- Migrations before changes: `core` 0001–0006, `analysis` 0001, `benchmarks` 0001–0003, `grids` 0001–0002, `similarity` 0001. `makemigrations --check --dry-run` reported no changes.

## 2. Findings already resolved in the current checkout

Verified against current files before editing; regression coverage kept or added where relevant:

| Finding | Already resolved | Evidence |
| --- | --- | --- |
| F-03 UI (partial) | `TopBar` already renders **Export draft** and **Export reviewed**; `api.downloadExport` is wired and `ApiError.reasons` is used for 409 responses. | `frontend/src/components/TopBar.tsx:158–182`, `frontend/src/App.tsx:583–601` |
| F-03 export gate (partial) | `reviewed_export_blockers` already skips occurrences on excluded sheets (`sheet__counts_toward_quantities=True`). | `backend/analysis/review.py` (old lines 638–646) |
| F-04 summary persistence (partial) | `apply_changes` already re-applied and saved `summary["bill"]` after re-reading the run (commit `144a093`). | `backend/analysis/services.py` old lines 1359–1373 |
| F-01 sheet exclusion during generation (partial) | `generate_bill` already filtered `sheet__counts_toward_quantities=True`; `PATCH /sheets/{id}` already returned `affected_item_ids`. | `backend/core/services/takeoff.py:518`, `backend/core/api.py:354–372` |
| F-16 client totals (partial) | `QuantityImpact.amount_delta` etc. were already server strings; only the multi-row net total was still summed in JavaScript. | `backend/similarity/services.py`, `frontend/src/components/SimilarityPanel.tsx:717` |

## 3. Findings reproduced and fixed

### F-01 — Excluded sheet / rejected / duplicate eligibility (P0)

**Reproduced before fix:**
- `counted_entities_q()` only excluded `verification="rejected"`; `BOQItem.linked_count`, `count_annotations`, `item_summary`, `breakdown`, `classification`, `place_entity` and Excel `COUNTIFS` all counted occurrences on `counts_toward_quantities=False` sheets.
- `PATCH /sheets/{id}` only reported affected rows; it did not recompute flags or invalidate verification.
- Export `References!AG` said `"Yes"` for non-rejected occurrences on excluded sheets while `AF` said `"No"`.

**Changes implemented:**
- Centralised count eligibility in `core.models.counted_entities_q()` = sheet counts toward quantities **and** not rejected **and** not a duplicate (`duplicate_of` null). Added Python twins `is_counted_entity()` and reviewed-only `is_reviewed_eligible_entity()` / `verified_counted_entities_q()`.
- `BOQItem.linked_count`, `derived_quantity` (non-negative defensive clamp), `raw_derived_quantity`, `count_annotations` (`linked_total`, `confirmed_total`, `pending_total`, `excluded_total`), `verification_counts`, `item_summary`, `item_payload` (`excluded_count`) use the central rule.
- `takeoff.compute_item_flags`, `generate_bill`, `place_entity` (no auto-link on excluded sheets), `regroup_entity`, `breakdown` (aggregates/floor/grid counts exclude excluded evidence; `excluded` list and `by_drawing.excluded` preserve it), `classification` use the central rule.
- `analysis.review._scope_entities` and `reviewed_export_blockers` use count eligibility; reviewed checks add the separate verified requirement. Excluded evidence is never deleted or auto-rejected.
- Excel `References` columns `AF`/`AG`; `_reference_countifs` now requires `References!$AF$... = "Yes"` for quantity, linked, breakdown and reviewed calculations; `AG` is `"Yes"` only for counted occurrences.
- `PATCH /sheets/{id}` is transactional: computes an affected-item preview (`effective_before/after`, amount delta, override/approval flags), rejects a toggle that would produce a negative quantity (409), flags manual overrides with `override_scope_changed`, force-invalidates affected row approvals, and recomputes flags. Added `GET /sheets/{id}/scope-preview?counts_toward_quantities=...`.
- Frontend: sheet toggle + exclusion state in `ViewerToolbar` with a server-Decimal affected-row preview modal; `SheetRail` shows an **Excluded** badge; `useInvalidateTakeoff` refreshes breakdown/review/bill.
- `similarity.services` preview/removal counting uses the same eligibility rule.

**Before → after:**
- Before: 2 eligible doors + 1 unverified door on an excluded sheet produced `linked_count=3`, `total=NGN 255,000`, `References!AG="Yes"`, and reviewed export could return `200`.
- After: `linked_count=2`, total unchanged, `References!AF="No"`, `AG="No"`, pycel-evaluated `BOQ!D`/`F`/`G` exclude it, and reviewed export is not blocked by that excluded unverified occurrence.

### F-03 — Conflict resolution, immutable evidence, empty siblings (P0)

**Reproduced before fix:**
- `_entity_conflicts` always blocked when `evidence["class_conflict"]` existed; no code persisted a resolution, so reviewed export stayed `409` forever.
- Re-analysis `_refresh_entity_evidence` overwrote original `entity.evidence`.
- `compute_item_flags` treated an empty generated row (only rejected evidence) as a live conflicting sibling, poisoning the active row with `conflicting_specification`.
- 409 reasons did not identify the conflicting occurrence/item.

**Changes implemented:**
- Added `Entity.latest_evidence` and `Entity.conflict_resolution` JSON fields (migration `core/0007_entity_evidence_resolution.py`), history snapshots/restore support and API payload fields.
- `core/services/conflicts.py`: original `evidence` stays immutable; re-analysis writes `latest_evidence` with its candidate/run version. Active conflicts check original + latest evidence and tag/category. An explicit reviewer **reclassify** or **confirm** persists `{resolved, evidence_version, category, tag, action, resolved_at}`; resolution applies only to the matching evidence version/category/tag. New evidence version reopens the conflict.
- Empty generated rows (no counted occurrences) are ignored when checking sibling conflicts, and an empty row itself no longer receives `conflicting_specification`.
- `reviewed_export_blockers` reasons now name occurrence codes/labels/sheets and bill row codes; unresolved active conflicts still return `409`.
- Frontend `App.tsx` now shows a **Reviewed export blocked** modal listing the actionable 409 reasons; `TopBar` already exposed Draft/Reviewed actions.
- New conflict evidence from re-analysis is stored without mutating the original detection evidence.

**Before → after:**
- Before: reclassify + confirm + verify a `class_conflict` occurrence still returned `409`; rejecting a conflicting sibling left the active row `conflicting_specification`.
- After: explicit resolution records `conflict_resolution` and reviewed export transitions `409 → 200` once all other blockers clear; a new conflicting evidence version returns to `409`; rejecting the steel sibling leaves the active timber row unconflicted.

### F-04 — Bulk validation, negative quantities, concurrency/stale versions, idempotency (P0)

**Reproduced before fix:**
- `POST /entities/bulk` with entities from two projects returned `200` and mutated both.
- Deleting/unlinking/rejecting/excluding a sheet could leave `derived_quantity=-1/-2` and negative amount.
- No optimistic version check on PATCH item/entity/sheet; stale tab overwrote silently.
- Repeated/stale run calls were not guarded inside a transaction; duplicate generated sections/items had no DB uniqueness constraint.

**Changes implemented:**
- `_apply_verification` validates the **whole batch before writing**: all entities must share one project and any linked bill row must belong to that project; mixed requests return `400` with no mutation.
- Added `BillIntegrityConflict` (409) and non-negative checks (`raw_derived_quantity`) on unlink, delete occurrence, reject/merge/restore corrections, split/reassign/regroup, merge items, sheet scope toggle, drawing deletion and undo/redo. `BOQItem.derived_quantity` also defensively clamps at zero; the raw value drives the guard/explanation.
- Optimistic concurrency: `updated_at` (body or `If-Match` header) accepted by PATCH item/entity/sheet; stale value returns `409` with current `updated_at`. `SheetOut` now includes `updated_at`.
- `advance_run` and `apply_changes` re-read the run with `select_for_update()` inside `transaction.atomic()` and reject terminal/cancelled stale callers; `apply_changes` saves the final summary inside the transaction; `generate_bill` remains atomic and now has partial unique constraints for generated sections (`project, generated_category`) and generated items (`section, group_key`) via `core/0008_generated_uniqueness.py`.
- Explicit empty `change_ids` skips bill generation; repeat apply skips already-applied changes.

**Before → after:**
- Before: mixed-project bulk returned `200`; deleting linked doors with `-2` adjustment produced `effective_quantity=-2.000`, amount `-2000.00`.
- After: mixed-project bulk returns `400` and leaves both entities unverified; delete/reject/unlink/sheet-exclude/undo return `409` with an explanation naming the row and required adjustment; stale PATCH returns `409`; repeated generate/apply/advance leave counts and coverage unchanged.

### F-07 / F-08 — Analysis scope, empty selection, grouping, coverage (P1)

**Reproduced before fix:**
- A sub-region run marked every unverified detected entity outside the region `MISSING`; a single-category run marked `OPENING` entities `MISSING`.
- `classify_kind` proposed an un-applyable `class_change` for verified/manual occurrences.
- `POST /apply {"change_ids": []}` fell through to the default `new+missing` set.
- First-run auto-apply created one history entry per entity (not one undo group).
- `AnalysisRegion` coverage accumulated across all historical/cancelled runs; `empty_cells` considered wall/area boxes.
- Repeat advance/apply lacked an in-transaction stale re-read.

**Changes implemented:**
- `MISSING` is scoped to entities whose box intersects the analysed region boxes **and** whose category is in the run's requested categories.
- `classify_kind` checks manual/verified before category mismatch (returns `kept_manual`).
- `_select_changes` treats `change_ids is not None`; an explicit empty list returns `[]` and applies zero changes.
- `_budgeted_advance` wraps each sheet's processing in one `history.group()`; auto-applied entities undo in one action.
- Review coverage uses `_active_regions(project)` — the latest non-cancelled/non-failed run per sheet; `empty_cells` considers only door/window/opening boxes.
- `advance_run`/`apply_changes` transactional stale re-reads; repeated advance/apply verified unchanged.

**Before → after:**
- Before: re-analysing the left half with no detections rejected right-half unverified doors; `{"change_ids": []}` created entities; a first run needed one undo per detection; `regions_total` doubled on re-run.
- After: right-half and `OPENING`/window entities stay untouched; empty selection applies 0; one undo reverts a batch auto-apply; `regions_total` stays constant; repeat calls leave counts/coverage unchanged.

### F-11 / F-16 — Export hygiene and server Decimal totals (P1)

**Reproduced before fix:**
- Export headers hardcoded `Rate (NGN)` / `Amount (NGN)`; evidence hyperlink text ended at column `V`; `_literal` left `quotePrefix=False` and crashed with `IllegalCharacterError` on `\x07`; identical sheet labels collided in `BOQ!K`; `BOQ!G` was a static integer; `float()` was used for money/quantity cells.
- `SimilarityPanel` summed multi-row net money in JavaScript `Number()` and treated `null` rates as `0`.

**Changes implemented:**
- Export uses `project.currency` in Rate/Amount headers; `_literal_cell` strips XML-illegal control characters and sets `quotePrefix=True` for `= + - @ \t \r` leading text; evidence range spans `References!A:AG`; sheet-count keys disambiguate identical labels with the drawing title; `BOQ!G` is a live `COUNTIFS`; rates/adjustments/overrides write `Decimal` directly; workbook title sanitised.
- `plan_decisions` returns server-computed `net_amount_delta` (Decimal string) or `null` when any affected row has no rate; `SimilarityPanel` displays it directly and shows “includes unpriced rows” instead of treating null as zero.
- Added frontend tests for TopBar Draft/Reviewed actions and sheet exclusion preview.

**Before → after:**
- Before: USD project printed `(NGN)`, `=CMD()` lacked quote protection, control characters returned `500`, evidence link stopped at `V`, net preview was client float.
- After: headers show `(USD)`, risky text is quoted/sanitised, `\x07` stripped, link ends `AG`, duplicate `A101` labels stay distinct, net delta is server Decimal.

## 4. Acceptance case results

Executed with the isolated script `/tmp/claude-1000/s/897824200184/scratchpad/acceptance_day35.py` against a fresh SQLite DB (`accept.sqlite3`) and media directory using the Django test client:

```json
{
  "initial_total": "640000.00",
  "excluded_total_api": "640000.00",
  "excluded_doors_linked": 4,
  "formula_inspection": {
    "linked_formula": "=COUNTIFS(References!$AE$2:$AE$10,$S12,References!$AF$2:$AF$10,\"Yes\",References!$N$2:$N$10,\"<>rejected\")",
    "quantity_formula_has_AF_Yes": true,
    "evidence_range": "References!A2:AG6"
  },
  "pycel_excluded": {"doors_qty": "4.000", "doors_amount": "340000.00"},
  "included_total_api": "725000.00",
  "included_doors_linked": 5,
  "included_reviewed_status": 409,
  "included_reviewed_detail": "Reviewed export refused: 9 unverified counting occurrence(s) remain on sheets that count toward quantities (D01 D01-1 on Page 1, D01 D01-2 on Page 1, W01 W01-1 on Page 1, W01 W01-2 on Page 1, D01 D01-1 on Page 2 and 4 more). 2 bill row(s) are unverified or stale (D.01 (unverified), W.01 (unverified)).",
  "re_excluded_total_api": "640000.00",
  "re_excluded_reviewed_status": 200,
  "pycel_reviewed_total": "640000.00",
  "pycel_after_rate_change": {"doors_amount": "400000.00", "total": "700000.00"},
  "spreadsheet_engine": {"binary": null, "status": "not installed (soffice/libreoffice unavailable)"}
}
```

- **Formula inspection:** openpyxl read the exported formulas; `BOQ!D`/`G` contain `COUNTIFS` with the `AF="Yes"` eligibility criterion; evidence range ends `AG`.
- **pycel recalculation:** independent formula engine confirms NGN 640,000 excluded, NGN 725,000 included, NGN 640,000 reviewed after re-approval; changing D.01 rate 85,000 → 100,000 recalculates D.01 to 400,000 and total to 700,000.
- **Spreadsheet engine:** LibreOffice/Excel not installed (`soffice`/`libreoffice` absent); real spreadsheet-engine recalculation remains **untested**.
- Class-conflict acceptance is covered by `ConflictResolutionTests.test_class_conflict_resolution_unblocks_reviewed_export_and_new_evidence_reopens` (409 → 200 after explicit resolution; 409 again after new evidence version).

## 5. Tests executed (exact commands and results)

All backend commands ran from `backend/` with an isolated DB/media and `GRANDEE_ALLOW_CLAUDE_DETECTION=0`:

| Command | Result |
| --- | --- |
| `.venv/bin/python manage.py test core.tests.test_day35_integrity -v 1` | **13 tests OK** |
| `.venv/bin/python manage.py test analysis.tests.test_day35_analysis -v 1` | **8 tests OK** |
| `.venv/bin/python manage.py test similarity.tests.test_api.DecisionNetDeltaTests -v 1` | **1 test OK** |
| `.venv/bin/python manage.py test core grids benchmarks similarity analysis -v 1` (full suite, final run) | **380 tests OK in 140.4 s** |
| `.venv/bin/python manage.py migrate --no-input` (fresh scratch DB) | All migrations applied, including `core.0007`, `core.0008` |
| `.venv/bin/python manage.py makemigrations --check --dry-run` | `No changes detected` |
| `.venv/bin/python manage.py check` | `System check identified no issues` |

Frontend from `frontend/`:

| Command | Result |
| --- | --- |
| `npm test` (`vitest run`) | **11 files, 141/141 tests passed** (including `src/components/day35.test.ts`) |
| `npm run typecheck` (`tsc -b`) | Passed, 0 errors |
| `npm run lint` (`oxlint`) | Passed, 0 errors, pre-existing warnings only |
| `npm run build` (`tsc -b && vite build`) | Built successfully (4.56 s; existing >500 kB chunk warning) |

Existing tests updated where they encoded the defective behaviour:
- `core/tests/test_takeoff.py` breakdown expectations now exclude the excluded sheet occurrence from counts/quantities.
- `core/tests/test_export.py`, `test_export_day3.py`, `test_foundation.py` now assert `BOQ!G` is a live `COUNTIFS` formula rather than a static integer.
- `analysis/tests/test_analysis_api.py` now asserts original detection evidence is immutable and re-analysis evidence is in `latest_evidence`.

## 6. Remaining failures / untested paths

- **Real browser workflow: untested in this session.** Isolated Django (`127.0.0.1:8011`) and Vite (`127.0.0.1:5179`) servers started and returned `200` for `/` and `/api/projects` (Vite proxy also `200`), but the Playwright MCP browser failed to start: `Chromium distribution 'chrome' is not found at /opt/google/chrome/chrome`. Frontend UI is covered by jsdom component tests, not a live browser.
- **Excel / LibreOffice recalculation: untested** — no `soffice`/`libreoffice` binary; only openpyxl formula inspection and pycel evaluation were run.
- **PostgreSQL: untested** — only the installed SQLite engine was exercised. Migrations remain PostgreSQL-compatible; partial unique constraints use standard conditional unique indexes supported by PostgreSQL and SQLite.
- **SQLite 16-digit Decimal storage note:** SQLite's numeric affinity/round-trip rounded `12345678901234.56` to `12345678901234.60` before export. The export no longer calls `float()` (writes `Decimal` directly); exact 16-digit Decimal persistence was not re-verified on PostgreSQL.
- **Concurrent multi-process requests:** idempotency/stale checks were tested sequentially with stale callers and in-transaction re-reads, not with multiple OS processes hitting SQLite simultaneously (SQLite serialises writers; `select_for_update` is a no-op on SQLite, hence the added status/version checks and unique constraints).
- **Live AI:** disabled throughout; no paid calls.
- **Day 4:** not started, per instruction.

## 7. Changed files

Backend implementation: `analysis/matching.py`, `analysis/review.py`, `analysis/services.py`, `core/api.py`, `core/api_takeoff.py`, `core/models.py`, `core/schemas.py`, `core/services/boq.py`, `core/services/conflicts.py` (new), `core/services/entities.py`, `core/services/export.py`, `core/services/history.py`, `core/services/takeoff.py`, `core/migrations/0007_entity_evidence_resolution.py` (new), `core/migrations/0008_generated_uniqueness.py` (new), `similarity/services.py`.

Tests: `core/tests/test_day35_integrity.py` (new), `analysis/tests/test_day35_analysis.py` (new), `core/tests/test_export.py`, `core/tests/test_export_day3.py`, `core/tests/test_foundation.py`, `core/tests/test_takeoff.py`, `analysis/tests/test_analysis_api.py`, `similarity/tests/test_api.py`, `frontend/src/components/day35.test.ts` (new).

Frontend: `App.tsx`, `api/client.ts`, `api/types.ts`, `components/SheetRail.tsx`, `components/SimilarityPanel.tsx`, `components/ViewerToolbar.tsx`.

No commits, pushes, resets, cleans or staging were performed. Existing untracked documents and `private/` user data were preserved.
