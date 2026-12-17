# Grandee Day 5 progress — dimension evidence, calibration and Stage 4E completion

Date: 2026-12-17. Branch: `day-2-reference-grids` (base `a0c55c0`). Day 5 is
additive: Day 1–4 behaviour, the pdfminer default vector extractor and every
existing geometry, grid, detection and annotation system are unchanged.

No live measured BOQ calculation is introduced. Dimension evidence,
calibrations and measurements never write a bill quantity.

## Implementation checklist

Status: `[x]` done and tested, `[~]` partial (see limitations), `[ ]` not done.

### Milestone 1 — dimension evidence architecture
- [ ] `DimensionEvidence`, `MeasurementSource`, `ScaleCalibration`,
      `DimensionAssociation`, `MeasurementRevision` models and migration
- [ ] Source kinds: explicit printed, schedule, manual, calibrated geometric,
      AI proposed, missing, conflicting (+ derived)
- [ ] Unknown value stays `null`, never zero
- [ ] Version history on every change

### Milestone 2 — printed dimension extraction
- [ ] Text parser for `3600`, `3,600`, `3600mm`, `3.6m`, `3.600`, `900 x 2100`,
      `1200 × 1500`, `225mm`, `150 mm`
- [ ] Non-dimension classifier (grid labels, opening refs, drawing numbers,
      room numbers, dates, scales, levels, areas, quantities)
- [ ] Spatial index association with dimension lines, extension lines, ticks,
      arrowheads
- [ ] Horizontal, vertical, rotated; chains with shared extension lines;
      overall dimensions; role hints

### Milestone 3 — OCR and AI-assisted interpretation
- [ ] OCR dependency evaluation (RapidOCR / PaddleOCR / ONNX Runtime / Tesseract)
- [ ] Selective OCR adapter (image-heavy regions only)
- [ ] AI interpretation through the existing Claude client: consent, cache,
      budget, timeout, fast model first, validated structured output, no
      fabricated values

### Milestone 4 — scale calibration
- [ ] Method A: automatic from printed dimensions with robust consensus
- [ ] Method B: manual two-point with preview and confirmation
- [ ] Method C: printed scale with paper/page validation
- [ ] Per drawing/revision/region/viewport; mixed scales; X/Y inconsistency
- [ ] Independent check dimensions; 2 % default tolerance; blocking

### Milestone 5 — interactive measurement tools
- [ ] Distance, polyline, area, perimeter, horizontal, vertical, wall length,
      wall thickness, opening width/height, manual entry
- [ ] Snapping (wall endpoints/intersections, grid intersections, opening
      jambs, vector endpoints) with indicator and toggle
- [ ] Edit, move endpoints, delete, confirm, reject, replace source, assign

### Milestone 6 — dimension association
- [ ] Associations to walls, segments, faces, doors, windows, rooms, grid
      intervals
- [ ] Constraint graph: derive a missing chain segment, cycle prevention,
      inconsistency flags

### Milestone 7 — Stage 4E completion
- [ ] Explicit plan / door schedule / window schedule / building / floor /
      revision association
- [ ] Editable column mapping incl. description, field confirmation
- [ ] Discrepancies: counts, missing references, unmatched entities,
      conflicting dimensions, duplicates, missing specifications, revisions
- [ ] Interactive side-by-side discrepancy panel with decision history

### Acceptance
- [ ] Tests 1–12
- [ ] Real drawing evaluation and browser tests
- [ ] Accuracy report

---

# Day 5 (continued) — measurement engine and measured BOQ

Date: 2026-12-17. Additive on top of the dimension-evidence work above. Detailed
results: `docs/day-5-measurement-validation.md` (measured values) and
`docs/day-5-acceptance.md` (full acceptance, E2E, regression, limitations).

Note on the checklist above: it was written before the dimension-evidence work
and was not ticked by that session. That code (`dimension_*` services,
calibration, migration 0017, `test_day5_dimensions` 29 tests,
`test_day5_schedules` 7 tests) is present and its tests pass in the full
regression run, but its milestones were not re-audited in this session.

## Implemented in this session

Status: `[x]` done and tested, `[~]` partial, `[ ]` not done.

### Measurement engine (`backend/core/measurement/`, pure Python)
- [x] Typed quantities (count, length, area, volume) and units (No., mm, m, mm², m², m³) with exact conversions (`units.py`)
- [x] Restricted formula trees (JSON) and text formulas parsed with `ast` whitelist; no `eval` (`expressions.py`)
- [x] Versioned formula registry; results keep formula id/version, inputs, steps (`formulas.py`)
- [x] Dependency graph, downstream recalculation order, cycle detection (`graph.py`)
- [x] Deduction rules: duplicates, limit to gross + additions, elevation overlap (`deductions.py`)
- [x] Junction detection (L, T, X, collinear) and per-basis length adjustments (`junctions.py`)
- [x] Room boundary area/perimeter/skirting with holes; inward offset by per-edge thickness (`rooms.py`)
- [x] Rounding policies applied once (`rounding.py`); project profile rules with BESMM4 extension stub (`profile.py`)

### Persistence and services
- [x] Models (migration 0018): `MeasurementProfile`, `Measurement`, `MeasurementInput`, `MeasurementDependency`, `MeasurementAdjustment` (+ `Deduction` proxy), `DeductionApproval`, `MeasurementSnapshot`, `RoomBoundary`, `WallJunction`; `MeasurementRevision` extended to measurements; `WallRun` classification fields; `BOQItem` typed-quantity fields
- [x] `measurement_sources.py`: confirmed evidence only; disagreeing confirmed sources → conflicting
- [x] `measurement_service.py`: builders (walls, variable heights, rooms, zones, custom), recalculation, proposals, approve/reject/exclude/undo/modify/manual, verification, issue snapshots, savepoint preview, hooks on opening/host/wall changes
- [x] `measurement_setup.py`: wall classification, junction detection/review, room boundaries (manual dims, manual polygon, derived from faces under confirmed calibration)
- [x] `measured_boq.py`: Generate-BOQ workflow, grouping by specification, review section, descriptions, typed row editing, insert/duplicate/move/renumber, split/merge measured rows, contributions, review panel, reviewed-export blockers
- [x] `description_ai.py`: optional, consent-gated wording suggestions with number/term validation; never auto-applied
- [x] `workbook.py` (10-sheet typed workbook) and `annotated_pdf.py`; legacy export keeps COUNTIFS off measured rows
- [x] `quantity_parity.py` + `manage.py day5_quantity_parity`
- [x] API `core/api_measure.py` (flag `GRANDEE_ENABLE_MEASURED_BOQ`)

### Frontend
- [x] Measured rows in the bill (unit from measurements, "Pending" instead of zero, review status, measurement counts)
- [x] Measurement sheet: drawing/grid/entity refs, No./length/width/height/gross/deduct/add/net/unit/status; editable operands with documented source; deduction decisions; preview before apply; plain-English formula; calculation history
- [x] Operand highlight on the drawing (wall/opening/room/dimension) with sheet navigation
- [x] Generate BOQ dialog (drawings, floors, building, sections, draft/confirmed, preview), central review panel, selected-element contributions card, room dialog, wall classification form
- [x] Search/filter, subheadings, duplicate, move, renumber, spreadsheet paste and copy
- [~] Junction review, profile editing, custom measurement creation, manual measurement attach/split: API only (no UI)
