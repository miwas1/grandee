# Grandee architecture

Day 1 foundation for traceable manual takeoff and an editable bill of quantities.

## 1. System shape

```
Browser (React + PDF.js)
  ├─ BOQ panel ───────────────┐
  ├─ PDF canvas + SVG overlay │  fetch /api (Vite proxy in dev)
  └─ inspector               │
                             ▼
Django + Django Ninja API
  ├─ core.services.pdf       validation, bytes, page enumeration
  ├─ core.services.entities  occurrences and coordinates
  ├─ core.services.boq       quantities, links, adjustments, totals
  ├─ core.services.history   snapshot undo/redo
  ├─ core.services.export    Excel workbook
  ├─ grids.detection         vector/raster extraction, scoring, systems
  ├─ grids.services          grid persistence, edits, revisions
  └─ SQLite (PostgreSQL-compatible models)
       └─ private media outside static files
```

The backend owns arithmetic, validation, evidence links, verification state and exports. The frontend owns interaction, PDF rendering and viewport transforms; it never computes authoritative totals.

## 2. Entity relationship model

```
Project 1─* Drawing 1─* Sheet 1─* Entity *─1 EntityType
   │                                   │
   └─1─* BOQSection 1─* BOQItem ◀──────┘  (Entity.boq_item, nullable)
                          │
                          └─1─* QuantityAdjustment

Project 1─* HistoryEntry
```

Key decisions:

- **UUID primary keys** for projects, drawings, sheets, occurrences, sections and bill rows. Occurrence IDs are independent of classification codes.
- **EntityType is a classification**, not an occurrence. D01 may have many occurrences across sheets.
- **One nullable foreign key on Entity** for the bill link. A single occurrence therefore cannot be counted in two bill rows; a row can aggregate occurrences across any number of sheets and drawings.
- **`Entity.source`** (`manual`/`detected`) and **`Entity.confidence`** keep future detection separate from verified takeoff.
- **`Entity.verification`** records per-occurrence review; bill-row verification is stored separately as `verified_at` and `verified_quantity`.
- **`Entity.points`** stores normalised polylines for future wall runs; point markers use `x`/`y`.
- **`QuantityAdjustment`** is an append-only audit of adjustments and overrides with reasons.

## 3. Coordinate model

All marker coordinates are fractions of the **unrotated page box** — PDF.js `page.view`, i.e. the CropBox (which defaults to the MediaBox) in PDF user space:

- `x = (pdfX − box.x) / box.width`, `y = (pdfY − box.y) / box.height`, clamped to `[0, 1]` and rounded to 6 dp. Subtracting the box origin matters for PDFs whose box does not start at (0, 0).
- PDF user space has its origin at the bottom-left, so stored `y` runs bottom-up (the export header says so).
- Display rotation = the page's intrinsic `/Rotate` + the user's sheet rotation. Pages authored with `/Rotate 90` therefore open in their intended orientation.
- The viewer obtains the PDF.js viewport for that scale and rotation and converts in both directions through `src/lib/coordinates.ts` (`normalisedToViewport`, `viewportToNormalised`):

```
normalised ──(box origin + fraction × box size)──▶ PDF point
PDF point ──viewport.convertToViewportPoint()──▶ CSS px in the page
CSS px ──viewport.convertToPdfPoint()──▶ PDF point ──(− origin, ÷ size)──▶ normalised
```

Zoom, every quarter rotation, panning and window resize therefore never change stored evidence. Unit tests run these helpers against real PDF.js viewports for offset boxes, intrinsic rotation, all four sheet rotations, several zoom levels and stage sizes. A browser check measured markers within ~1 px of the drawn feature across rotation, zoom, resize and reload.

Rendering safety: each new render cancels the previous PDF.js render task on the same canvas, and the backing store is capped at 16.7 M pixels (`canvasPixelRatio`) so large sheets at high zoom stay renderable. CSS size, and so marker geometry, is unaffected by the cap.

The backend stores the CropBox size for initial fitting and API metadata.

## 4. Quantity derivation

For each bill row:

```
linkedCount       = count(distinct Entity where boq_item = row)
derivedQuantity   = linkedCount + quantity_adjustment
effectiveQuantity = override_quantity if set else derivedQuantity
amount            = round(rate × effectiveQuantity, 2) if rate is set else blank
```

- Counts are integers; quantities and rates use `Decimal`.
- Adjustments may be positive or negative and require a reason in the UI.
- An override requires a non-empty reason at the API boundary and is shown alongside linked and derived values.
- Every change to adjustment, override or links writes an audit row and invalidates bill-row verification when the effective quantity moves.
- Section subtotals and project totals are recomputed on the server on every read; they are never cached in a mutable total field.

## 5. Linking and bidirectional selection

- The inspector links an existing occurrence to a bill row (`PATCH /entities/{id}` with `boq_item_id`) or unlinks it.
- With a row active, new markers are created already linked (`POST /sheets/{id}/entities` with `boq_item_id`).
- Selecting a row in the bill highlights only linked markers and dims others; the row detail requests `GET /items/{id}/summary` for sheet-by-sheet counts.
- Selecting a marker selects its linked row, so the two panels stay in sync.
- The API rejects linking an occurrence that already belongs to a different row with `409`, while an explicit reassignment through the entity endpoint is allowed and undoable.

## 6. Verification

- `POST /items/{id}/verify` stores the current effective quantity and timestamp.
- `BOQItem.verification_state` is `verified`, `unverified` or `stale`.
- Any mutation that changes the effective count clears `verified_at` / `verified_quantity`, so a verified count cannot silently survive new evidence.
- Verification is separate from an occurrence's own verification state, which records that the marker itself was checked.

## 7. Undo and redo

`HistoryEntry` stores JSON snapshots of the affected occurrence and/or bill row:

```
entity_before / entity_after : id, sheet, type, x/y/points, label, notes,
                               source, verification, boq_item_id
item_before / item_after     : id, section, code, description, unit, rate,
                               adjustment + reason, override + reason,
                               verification fields, sort order
```

- Mutations call `history.record()` inside the same database transaction as the change.
- Undo finds the newest non-undone entry, replays the `before` state, and marks it undone.
- Redo replays the `after` state of the most recently undone entry.
- Any new edit deletes the abandoned redo branch.
- Deleting a drawing, section or row discards snapshots that refer to removed records so undo cannot resurrect dangling links.
- Scope today: occurrence create/move/edit/delete, link/unlink, and bill-field edits. Section/row creation and deletion and sheet metadata are outside the undo stack.

## 8. PDF ingestion

- Extension, size, `%PDF` header, parseability, encryption and page count are validated before any database write.
- The exact uploaded bytes are hashed with SHA-256 and written to a private per-drawing path; `pypdf` enumerates page sizes.
- `create_drawing()` runs in a transaction; a failure removes the stored file and rolls back the drawing/sheets, so a corrupt upload cannot damage existing work.
- Files are served only through `GET /api/drawings/{id}/file`, not from static media.

## 9. Excel export

Workbook tabs:

1. **BOQ** — project metadata, section rows, bill rows, subtotals and total.
   - Quantity: `=IF(I<row>="",G<row>+H<row>,I<row>)`
   - Amount: `=IF(OR(D<row>="",E<row>=""),"",ROUND(D<row>*E<row>,2))`
   - Subtotal: `=SUM(F<first>:F<last>)`
   - Total: `=SUM(<subtotal cells>)`
   - Evidence column links to the matching References range.
2. **References** — one row per linked occurrence: bill item, entity UUID, label, type, drawing, sheet number, revision, page, normalised X/Y, source, verification.
3. **Adjustments** — audit rows for adjustments and overrides with reasons.

All user-supplied text is forced to a literal string cell type so a value beginning with `=` cannot become a formula. `fullCalcOnLoad` is set. Tests reopen the file with `openpyxl` to verify formulas/references and check arithmetic independently with `Decimal`.

## 10. Architectural grids

Grid detection lives in its own Django app, `grids`, and adds no columns to `core` tables. The full design is in [grid-detection.md](grid-detection.md).

```
Sheet 1─* GridDetectionRun            (config, summary, diagnostics)
Sheet 1─* GridSystem 1─* GridAxis 1─* GridLabel
                    1─* GridIntersection (axis_a, axis_b)
                    1─* GridBay (a_start, a_end, b_start, b_end)
Sheet 1─* GridRevision                 (per-sheet undo/redo snapshots)
```

- `grids.detection` is pure Python with no Django dependency. Its stages run in order: vector and raster extraction, lines, labels and OCR, scoring, then systems.
- `grids.services` persists results and applies the rules:
  - preserve confirmed, locked, edited and manual work;
  - suppress rejected detections;
  - recompute intersections and bays on every change;
  - record revisions.
- Axis coordinates use the same normalised, unrotated page-box convention as markers. The frontend draws them through the same PDF.js viewport transforms.
- Detection scores are heuristics stored in `GridAxis.confidence`. They are labelled as scores, never as probabilities.
- pdfium is called only under a process-wide lock, because it is not thread-safe.

### Day 2: coverage, reference grids and grid references

Full design in [reference-grids.md](reference-grids.md).

```
Sheet 1─1 SheetPlanProfile             (plan regions, dominant orientation)
Sheet 1─* GridCoverage                 (classification, metrics, user override)
GridSystem.source = generated          (REF reference grid; settings, report)
GridAxis.source = generated, basis, derived_from → original axis
Entity 1─* GridReference *─1 GridSystem (a_start/a_end/b_start/b_end/aligned → GridAxis, detail, status)
Sheet 1─* GridVersion                  (numbered after every grid change)
GridReferenceHistory                   (superseded references; entity id kept without FK)
Project 1─* ReferenceIssue 1─* IssuedReference (frozen, never edited)
```

- `grids.detection.reference` (plan regions, generation) and `grids.detection.assignment` (point, linear and polygon location) are pure Python.
- `grids.planning` persists coverage and generated grids. `grids.references` computes references, primary choice, review flags, history, versions and issues.
- Every grid service mutation ends with `references.grid_changed(sheet, action)`. Entity saves trigger `recalculate_entity` through a `post_save` signal, which covers undo and redo.
- `core` does not import `grids` at module level. The bill summary and the export call `grids.references` lazily.
- References never feed quantities.

## 11. Extension points (not implemented today)
- **CV entity detection**: create `Entity` rows with `source="detected"`, `confidence` and, later, a model/version field. The verification workflow already separates detected from accepted.
- **Claude-assisted schedule interpretation and label reading**: a service can propose descriptions, rates and quantities, or read flagged label crops. The `/grid-labels/{id}/assist` hook is disabled unless authorised, and ships without a client. Persistence stays in the existing tables, with an adjustment audit for anything applied.
- **Wall reconstruction and measurements**: `Entity.points` is ready. A measurement service can derive lengths and areas and feed adjustments, without inferring values in the viewer.
- **Discrepancy detection and standards**: compare sheet revisions and entity sets; add rule or standard metadata to items.
- **Multi-user**: replace loopback-only access with auth and per-project permissions. UUIDs and server-side arithmetic already avoid client-authoritative totals.

## 12. Security and privacy

- Single-user prototype, bound to `127.0.0.1`.
- `core.middleware.LoopbackOriginMiddleware` refuses state-changing `/api/` requests carrying a non-loopback `Origin` header (cross-site POSTs from other web pages). Requests without `Origin` — curl, scripts, tests — are allowed.
- Money and quantity input must be finite, fit the column (16 digits) and respect its decimal places (2 for money, 3 for quantities). Values are rejected rather than silently rounded.
- No credentials are stored in the repository; private drawings and local media are git-ignored.
- Upload validation rejects encrypted files; uploads are never executed.
- No external services or model calls are made at runtime. Optional OCR runs a local Tesseract binary on the user's machine.
- The sample PDF is synthetic and explicitly not a construction document.
