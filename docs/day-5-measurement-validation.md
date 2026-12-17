# Grandee Day 5 — measurement validation

Date: 2026-12-17. Branch `day-2-reference-grids` (uncommitted working tree).
All figures below come from automated tests on **synthetic, independently
verifiable fixtures** (hand-calculable dimensions entered as confirmed values).
They prove the arithmetic, units, rules and invalidation behaviour of the
measurement engine. They are **not** real-world detection or measurement
accuracy figures: no client drawing was measured for this report.

Measurement rules are a neutral, project-defined profile. Grandee does not
claim BESMM4 (or any other standard) compliance; the `besmm4` provider is an
extension point that refuses to supply rules until authorised, validated rules
are provided by the product owner.

## How to reproduce

```bash
cd backend
GRANDEE_DB_PATH=<isolated>.sqlite3 GRANDEE_MEDIA_ROOT=<isolated-media> \
  .venv/bin/python manage.py test core.tests.test_day5_measurement_engine \
  core.tests.test_day5_measured_boq core.tests.test_day5_migration -v 2
```

Fixture (`core/tests/day5_measure_fixtures.py`): one confirmed wall run on the
synthetic grid sheet, axis B between grids 2 and 4, confirmed length 6.000 m and
height 3.000 m; a door 0.900 × 2.100 m and two windows 1.200 × 1.200 m with
confirmed size attributes, hosted on the wall through the Day 4 host endpoint.
The wall is classified internal, Sandcrete blockwork (confirmed), 0.225 m thick
(confirmed).

## Mandatory acceptance tests (measurement engine)

| # | Scenario | Expected | Actual (test) | Result |
| --- | --- | --- | --- | --- |
| 1 | Wall 6 m × 3 m | gross 18 m² | `gross = 18`, unit `m2`, formula `wall.gross_area_adjusted@1`, inputs length 6 (wall run), height 3, junction adjustment 0; three deductions *proposed* (not applied): net 18, projected 13.23 (`test_1_wall_gross_area`) | PASS |
| 2 | Door 0.9 × 2.1, two windows 1.2 × 1.2 | door 1.89, windows 2.88, total 4.77, net 13.23 | door adjustment 1.89; windows 1.44 + 1.44 = 2.88; approved deductions 4.77; net 13.23; rounded net 13.23; three `approve` decisions logged (`test_2_opening_deductions`) | PASS |
| 3 | Door width → 1.0 m | net 13.02 | changing the occurrence's confirmed width returns the door's approval to review (`invalidate` logged), deduction 2.10, projected 13.02; after re-approval net 13.02 and a `recalculate` revision recorded (`test_3_recalculation_after_door_width_change`). Editing the deduction in the measurement sheet with a documented reason also gives 13.02, status *manually adjusted* (`test_3b_modify_deduction_in_measurement_sheet`) | PASS |
| 4 | Two confirmed finish faces | 13.23 per face, 26.46 total, one door | internal plaster face A 13.23, face B 13.23, sum 26.46; the door has two face deductions but one occurrence and one host; no external finish generated for an internal wall (`test_4_two_confirmed_finish_faces`) | PASS |
| 5 | Room 5 × 4 m, one door interruption 0.9 m | floor 20 m², perimeter 18 m, skirting 17.1 m | floor 20, perimeter 18; only the door is proposed as an interruption (windows never), 0.9; skirting 17.1 after approval; no ceiling measurement without confirmed ceiling geometry (`test_5_room_measurements`) | PASS |
| 6 | Remove wall height | pending, no fabricated quantity, no zero | status *pending measurement*; gross, net and rounded net are `None`; `height` listed as missing; explanation says pending (not zero); verification refused (`test_6_missing_height_is_pending_not_zero`). At bill level the row shows "Pending", amount blank, pricing flagged incomplete (`test_pending_measured_row_is_never_priced_as_zero`) | PASS |
| 7 | Duplicate deduction, deduction > gross, incompatible units, circular dependency | all rejected or resolved | duplicate door deduction → 409 `duplicate`; 18.5 m² deduction on 18 m² gross → 409 `exceeds_gross`, net stays 18; `m` adjustment on an `m²` measurement → `incompatible_units`; formula `a + b` with m and m² → measurement *conflicting evidence*, net `None`; A→B→A dependency → 409 `circular_dependency`, rolled back (A still 36); `__import__(...)` formula refused (`test_7_negative_duplicate_units_and_cycles_rejected`) | PASS |
| 8 | Move a confirmed door after issue | approved measurement back to review; issued snapshot kept | snapshot net 13.23 / status verified issued; moving the door marks its host stale, the approved deduction becomes *stale*, verification cleared, status *pending verification*, net 15.12 (stale door no longer deducted until re-reviewed); the issued snapshot still reads 13.23 / verified; re-hosting proposes the deduction again (`test_8_revision_invalidation_preserves_issued_snapshots`) | PASS |

## Additional engine checks

| Requirement | Evidence | Result |
| --- | --- | --- |
| Exact unit conversions (mm↔m, mm²↔m², m³), refusal of unknown/incompatible units | `EngineUnitTests.test_units_and_conversions_are_exact` | PASS |
| Restricted formulas: no calls, attributes, division, powers, subscripts, comparisons, lambdas | `test_restricted_expressions_refuse_code` | PASS |
| Versioned formula registry; missing input → pending | `test_formula_registry_versions_and_pending` | PASS |
| Dependency order, downstream recalculation, cycle detection | `test_graph_cycles_and_order` | PASS |
| Duplicate/limit rules; elevation overlap detection | `test_deduction_rules` | PASS |
| L corner: centrelines unchanged, inner face −t/2, outer +t/2; T junction: stem −t/2, through face −t_stem; pending when a thickness is unconfirmed | `test_junction_adjustments` | PASS |
| T junction on the live fixture: 4 m stem into the 225 mm wall: (4 − 0.1125) × 3 = 11.6625 m² (rounded 11.66); only one face of the through wall interrupted by 0.150 m (17.55 vs 18); unconfirmed junction blocks verification | `test_junction_avoids_double_counting_at_t` | PASS |
| Room holes: column (skirting) and void (no skirting): floor 20 − 1.16 = 18.84; skirting 18 + 1.6 − 0.9 = 18.7; overlapping hole refused; inward offset geometry | `test_room_quantities_with_holes` | PASS |
| Profile validation; template injection refused; BESMM4 provider refuses | `test_profile_validation_and_besmm4_extension` | PASS |
| Material not confirmed → `masonry_unclassified` review measurement, never blockwork; default 0.100 thickness never used; reclassification supersedes (no double totals) | `test_unclassified_material_is_not_blockwork_and_thickness_never_inferred` | PASS |
| Overlapping openings → conflicting evidence | `test_overlapping_openings_are_conflicting` | PASS |
| Opening hosted on two walls deducted once (second host excluded with reason) | `test_opening_spanning_two_walls_is_deducted_once` | PASS |
| Explicit variable heights: 2 × 3 + 4 × 2.7 = 16.8 m²; segments not summing to the wall length → conflicting | `test_variable_wall_heights` | PASS |

## BOQ integration and workbook checks

| Requirement | Evidence | Result |
| --- | --- | --- |
| Generated sections, typed rows, grouping by specification | blockwork 13.230 m², plaster 26.460 m², floor 20.000 m², skirting 17.100 m, doors 1 No., windows 2 No.; no external render or ceiling rows when unsupported; idempotent regeneration (`test_generate_bill_sections_and_typed_quantities`) | PASS |
| 150 mm and 225 mm blockwork never merged; unclassified walls in "Items requiring review"; incompatible merge 409 | `test_specifications_never_merge_and_unclassified_goes_to_review` | PASS |
| Door correction flows to money only where it should | blockwork 13.23 → 13.02 m², NGN 165,375.00 → 162,750.00 at 12,500/m²; plaster 26.46 → 26.04, NGN 47,628.00 → 46,872.00; floor finish unchanged; door stays one physical occurrence; preview before apply writes nothing (`test_door_width_correction_flows_to_money_without_touching_unrelated_rows`) | PASS |
| Optimistic concurrency on measurement edits | stale `expected_version` → 409; 2700 mm manual height (documented source) → gross 16.2, manually adjusted (`test_stale_version_is_refused`) | PASS |
| Workbook formulas recalculated by an independent evaluator match the server; edits recalculate | `pycel` evaluates the exported `.xlsx`: blockwork 13.23, plaster 26.46, doors 1, windows 2 (zero rate → 0.00); after editing the door width in *Opening Deductions* to 1.0 and the blockwork rate to 13,000: blockwork 13.02, amount 169,260.00, plaster 26.04 (`test_workbook_formulas_match_server_and_stay_editable`) | PASS (pycel) |
| Migration 0018 additive, reversible, repeatable with identical totals | 0017 → 0018 → 0017 → 0018: every count row quantity/amount equal; legacy and typed totals both NGN 440,011.48 (`test_forward_backward_and_repeat_preserve_totals`) | PASS |

## Spreadsheet engine status

Recalculation in a **real spreadsheet engine was not performed**: LibreOffice is
not installed on this machine, there is no `sudo`, and the sandbox has no
network access to download it (an unsandboxed download attempt was refused by
the session's permission policy). Workbook formulas were evaluated with `pycel`
(an independent Python formula evaluator, pinned as a dev dependency). Treat
the workbook recalculation as **unverified in Excel/LibreOffice**.

Reproducible command once LibreOffice is installed (`soffice` on PATH):

```bash
cd backend
.venv/bin/python ../scripts/validate_workbook.py --engine libreoffice \
  --xlsx <exported>.xlsx --api http://127.0.0.1:8000/api --project <project-uuid> \
  --edit-rate <item-uuid>=13000 --json validation.json
```

The script recalculates a copy headlessly (`soffice --headless --convert-to
xlsx`), reads the cached values and compares every bill quantity, amount and the
grand total with the server; with `--engine auto` it falls back to `pycel` and
labels the result "NOT verified in a real spreadsheet engine".
