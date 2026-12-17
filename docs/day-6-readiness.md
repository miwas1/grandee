# Grandee — Day 6 readiness

Date: 2026-12-17. State: Day 5 measurement engine and measured BOQ implemented
in the working tree of `day-2-reference-grids` (nothing committed, pushed,
deployed or published). Results referenced here are in
`docs/day-5-acceptance.md` and `docs/day-5-measurement-validation.md`.

## What Day 6 can build on

- A deterministic, Decimal, unit-typed measurement engine
  (`backend/core/measurement/`) with versioned formulas, restricted formula
  trees, dependency ordering, cycle detection and explicit rounding.
- Persisted measurements with inputs, sources, deductions/additions,
  append-only decision log, calculation revisions and issued snapshots
  (migration `0018_day5_measurement_engine`, additive).
- One quantity path per bill row type (`count`, `length`/`area`/`volume`,
  `manual`), feature-flagged with `GRANDEE_ENABLE_MEASURED_BOQ`.
- Generate-BOQ workflow, review panel, element ↔ bill contributions,
  10-sheet editable workbook with live formulas and an annotated PDF.

## Database readiness

| Item | Status |
| --- | --- |
| Migration 0018 additive (new tables, nullable/defaulted columns) | Yes |
| Forward / backward / repeat on SQLite with identical count totals | Tested (`test_day5_migration`) |
| Existing count rows default to `quantity_type = count`; no data rewrite needed | Yes (`manage.py day5_quantity_parity` reports count-path parity per project) |
| Unique constraints for measurement scope, adjustment scope, junction key | Yes (partial unique indexes; supported by PostgreSQL) |
| `select_for_update` on measurement/adjustment edits | Present; **no effect on SQLite** (single-writer); effective on PostgreSQL |
| PostgreSQL run | **Not tested** (no PostgreSQL server in this environment) |
| Decimal precision | Measurements `DECIMAL(24,9)`; bill quantities `DECIMAL(16,3)`; money `DECIMAL(16,2)` |

Before enabling on a shared database: run the full suite on PostgreSQL,
run `manage.py day5_quantity_parity` on a copy of production data before and
after `migrate`, and keep a backup for `migrate core 0017` rollback.

## Deployment prerequisites (not done)

- PostgreSQL parity run of the full backend suite.
- LibreOffice (or Excel) recalculation of exported workbooks with
  `scripts/validate_workbook.py --engine libreoffice` (unverified here).
- Authentication/authorisation: the prototype binds to loopback for a single
  user; there are no user accounts, so `by` fields are free text.
- Background execution for large projects: recalculation and generation run
  synchronously inside the request.
- Windows setup re-check (README documents it; not re-run for Day 5).
- Flags to enable deliberately: `GRANDEE_ENABLE_WALL_MEASUREMENTS`,
  `GRANDEE_ENABLE_TYPED_BOQ_LINKS`, `GRANDEE_ENABLE_MEASURED_BOQ` (and
  `GRANDEE_ENABLE_DIMENSIONS` for dimension evidence). All default off.

## Recommended Day 6 priorities

1. Run the Day 5 workflow on a real (private) architectural drawing end to end
   and record where manual input is still needed (wall material, thickness,
   face sides, room boundaries).
2. Replace manual room entry with the derived-boundary path on calibrated
   sheets (`POST /sheets/{id}/room-boundaries/derive`), which exists but has
   no UI and no real-drawing evidence yet.
3. Junction review UI (detection and confirmation endpoints exist; the UI only
   shows the blocking issue).
4. Authorised measurement rules from the product owner through a profile
   provider (the `besmm4` provider is a deliberate stub).
5. PostgreSQL and LibreOffice validation before any deployment.
