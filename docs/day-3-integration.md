# Day 3 integration — analyse drawings to verified BOQ

This is the engineering contract for the Day 3 integration. It joins automatic
door and window detection (`benchmarks/detectors`, ensemble G), Find Similar
(`similarity/`), grid references (`grids/`) and the editable bill (`core/`)
into one workflow:

**upload → Analyse Drawings → detected occurrences → draft BOQ → verify and
correct on the drawing → re-analyse safely → export.**

Wall reconstruction and detailed schedule reconciliation are out of scope.

## Ground rules

- Stable UUIDs everywhere. Coordinates stay normalised against the unrotated
  page (`x`, `y`, `bbox`).
- A door type or tag (`D01`) is never an occurrence ID. One `Entity` = one
  physical occurrence on one sheet.
- An occurrence feeds at most one bill row (`Entity.boq_item`), so it can't be
  double counted between rows.
- **Rejected occurrences never count.** `BOQItem.linked_count` counts linked
  entities whose `verification != "rejected"`. Rejected occurrences keep their
  `boq_item` link as evidence ("rejected candidates" in the breakdown), so
  nothing is silently detached.
- Quantities: integer counts plus an explicit decimal adjustment. Money is
  Decimal. Totals are recomputed on the server.
- Never invent descriptions, specifications or dimensions. A generated
  description only uses facts: category, subtype and tag, plus confirmed
  attributes. Unknown attributes are written as "to be confirmed".
- Rates stay blank (`null`) unless a user or an import supplies them.
- No runtime model calls unless AI assistance is explicitly authorised
  (`GRANDEE_ALLOW_CLAUDE_DETECTION=1` and an API key). If AI is requested but
  unavailable, the run records why and continues locally.
- Every failure path is tested.

## Data model changes

### `core` (migration `0006_takeoff_integration`)

`EntityType.Category` gains `OPENING = "opening"` ("Unclassified opening").
A data migration seeds a system type `OP`, "Unclassified opening", with
category `opening` and unit `No.`.

`Entity` gains:

| Field | Type | Meaning |
| --- | --- | --- |
| `tag` | Char(40), blank | Entity tag or mark read from the drawing or typed by the user (`D01`). Not an ID. |
| `subtype` | Char(40), blank | For example `single_swing`, `double_swing`, `sliding`, `window_assembly` or `multi_panel`. |
| `attributes` | JSON dict | `{name: {"value": str, "confirmed": bool, "source": "user"\|"drawing"\|"schedule"\|"detector"}}`. Unknown keys are preserved verbatim. Only `confirmed` attributes feed descriptions and grouping. Known names: `material`, `width_mm`, `height_mm`, `finish`, `fire_rating`. |
| `evidence` | JSON dict | Detection evidence summary: `detector`, `method`, `raw_score`, `algorithm_version`, `subtype`, `constituents` (ids and methods), `supporting_primitive_count`, `associated_text`, `class_conflict`, `run_id` and `candidate_id`. On merge, absorbed evidence goes into `merged` (a list). |
| `detection_key` | Char(64), blank, indexed | Candidate ID of the detection that created or last matched this entity. |
| `analysis_run` | FK `analysis.AnalysisRun`, null, SET_NULL | The run that proposed it. Declared as a string reference. `core` must not import `analysis`. |
| `duplicate_of` | FK self, null, SET_NULL | Set when merged into another occurrence (the absorbed entity is then `rejected`). |
| `rejection_reason` | Char(300), blank | |
| `boq_assignment` | Char(10), default `""` | `""` (none), `auto` (placed by bill generation) or `manual` (placed or moved by a user). Auto-generated grouping never moves `manual` links. |
| `verified_at` | DateTime, null | |

`Sheet` gains `counts_toward_quantities` (Bool, default True). A sheet marked
as a reference or duplicate view (an enlarged plan, or a superseded revision
of the same floor) is excluded from generation. Its occurrences are reported
as "excluded sheet", which prevents double counting across sheets.

`BOQSection` gains `generated_category` (Char(20), blank): `door`, `window`
or `opening` for sections owned by bill generation.

`BOQItem` gains:

| Field | Type | Meaning |
| --- | --- | --- |
| `origin` | Char(12), default `manual` | `manual` or `generated` |
| `group_key` | Char(300), blank, indexed | Grouping signature for generated rows |
| `description_source` | Char(12), default `user` | `generated` or `user`. Any PATCH of `description` sets `user`, and regeneration never rewrites it. |
| `flags` | JSON list | For example `["conflicting_specification", "empty", "contains_unverified"]` |

`HistoryEntry` gains `group_id` (UUID, null, indexed), `section_before` and
`section_after` (JSON, null). Undo and redo act on the **whole group** of the
newest entry. Entries are applied in reverse id order for undo and forward id
order for redo. Item snapshots now support create and delete: `item_before`
None with `item_after` set means undo deletes the row. The reverse recreates
it from the snapshot. Sections work the same way. Services must record in
natural order: create section, then create item, then link entities. For
deletion: unlink entities, then delete the item, then delete the section.
`history.group()` is a context manager that assigns a shared `group_id` to
every `record()` call inside it.

### New app `analysis` (depends on core, benchmarks and grids)

`AnalysisRun`:

- `id`, `project`, `status`: `queued`, `running`, `awaiting_review`,
  `completed`, `failed`, `cancelled` or `partial`.
- `config` JSON:
  - `sheet_ids`
  - `regions`: `{sheet_id: [[x0, y0, x1, y1], …]}`. Empty means the eligible
    plan regions are detected automatically.
  - `categories`: a subset of `["door", "window"]`
  - `detectors`: default `["A", "B", "C", "D"]` and always the ensemble
  - `min_score`
  - `ai_assisted`: bool
  - `auto_apply`: bool, default true
  - `generate_boq`: bool, default true
- `progress` JSON: `sheets_total`, `sheets_done`, `current_sheet_id` and a
  per-sheet `{status, candidates, duration_s, error, regions}`.
- `summary` JSON: counts by change kind and by category, `ai`
  (`requested`, `available`, `reason`, `calls`, `cost_usd`) and timings.
- `previous_run` FK self, `created_at`, `finished_at`, `error`.

`AnalysisRegion`: `run`, `sheet`, `bbox`, `source` (`detected`, `user` or
`manifest`), `status` (`unreviewed`, `reviewed` or `no_entities`),
`reviewed_at` and `note`. These are the plan regions analysed. Coverage review
uses them.

`AnalysisChange`, one row per proposed change produced by a run:

- `run`, `sheet`, `kind`, `candidate` JSON (the standard detector candidate),
  `category`, `subtype`, `bbox`, `score`, `entity` FK (null, SET_NULL: the
  matched or created entity), `status` (`proposed`, `applied` or
  `dismissed`), `reason` and `decided_at`.
- `kind` is one of:
  - `new`: no matching occurrence;
  - `unchanged`: matches an existing occurrence of the same category;
  - `suppressed_rejected`: matches a rejected occurrence and is never
    re-proposed;
  - `kept_manual`: matches a manual or verified occurrence;
  - `class_change`: matches an occurrence of another category;
  - `missing`: an unverified detected occurrence from a previous run that the
    new run did not find.

Matching between a candidate and existing occurrences on the same sheet uses
`detection_key` equality first. Failing that, it uses bbox IoU ≥ 0.30, or the
centre inside the other bbox, or a centre distance ≤ 0.6 × the smaller bbox
diagonal. Points-only occurrences get a default box of 0.012 × 0.012 page
units. Within a run, overlapping regions are deduplicated by the same rule, so
a symbol seen by two regions counts once.

Applying changes:

- `new` → creates an Entity: `source=detected`, `verification=unverified`,
  type from category (door → `D` system type, window → `W`, unclassified →
  `OP`), `bbox`, `x`/`y` = bbox centre, `tag` from associated text matching
  `^[DW]\d+[A-Z]?$`, `subtype`, `evidence`, `detection_key`, `analysis_run`
  and `confidence` = raw_score clamped to [0, 1].
- `unchanged` → refreshes `evidence` and `detection_key` only. Position,
  class, tag and verification are untouched.
- `missing` → if applied, rejects the occurrence with reason "Not found by
  re-analysis". It is never deleted. Verified and manual occurrences are never
  proposed as `missing`.
- `class_change` → proposal only. It is never auto-applied, and never applied
  to verified or user-reclassified occurrences.
- `suppressed_rejected` and `kept_manual` → informational only.

A candidate whose ensemble evidence contains a resolved class conflict, or
whose score is below `min_score` but above `min_score / 2`, becomes an
**unclassified opening** (`OP`) instead of a door or window.

On the first run for a sheet (no prior detected occurrences), `auto_apply`
applies all `new` changes. On re-runs, the run stops at `awaiting_review`. The
user applies all or a selection; applying `new` plus `missing` is the default
recommended set. Then, if `generate_boq` is set, the bill is regenerated.

Execution is cooperative and synchronous (no Celery or Redis), like the
similarity search. `POST /analysis/runs/{id}/advance` processes sheets until a
time budget (about 4 s, at least one sheet) is used, then returns progress.
The UI polls `advance` until the run is terminal. Cancel keeps the sheets
already processed (`partial`).

## Bill generation (`core/services/takeoff.py`)

`generate_bill(project, *, sheet_ids=None)`:

1. Gets or creates generated sections: "Doors" (`generated_category=door`,
   code `D`), "Windows" (`W`) and "Unclassified openings" (`X`).
2. Selects eligible occurrences: category in door, window or opening;
   `verification != rejected`; sheet `counts_toward_quantities`;
   `boq_item IS NULL`. Occurrences already linked (auto or manual) stay where
   they are, so user reassignments survive.
3. Computes `group_key = category | tag or "untagged" | subtype or "unknown" |`
   followed by the sorted confirmed attributes `name=value`.
4. Assigns each occurrence to the generated item with the same `group_key`
   (creating it if absent) with `boq_assignment=auto`.
5. **Conflicting specifications stay separate:** occurrences with the same
   tag but different confirmed attributes produce different group keys. Every
   row of that tag is flagged `conflicting_specification`.
6. Item number: section code plus a running number (`D.01`, `D.02`, …),
   assigned only to new rows. Existing codes are kept.
7. Description, only when `description_source == generated`: for example
   "Door, single swing, type D01. Material: to be confirmed. Size: to be
   confirmed." Confirmed attributes replace "to be confirmed". Untagged rows
   say "untagged". Unit "No.". Rate untouched.
8. Recomputes flags (`empty`, `contains_unverified` and
   `conflicting_specification`). Empty generated rows (no counting
   occurrences, no adjustment, no override, generated description, no rate)
   are removed. Every other row is kept and flagged `empty`.
9. Everything happens in one history group, so a single undo reverts the
   whole generation. Returns a summary: created, updated and removed items,
   assigned occurrences and conflicts.

**Re-grouping after a correction.** When an occurrence with
`boq_assignment=auto` is reclassified, retagged or has its confirmed
attributes changed, it is unlinked and re-assigned through the same
group-key logic (in the same history group as the edit). Rows on both sides
update immediately. `manual` links are never moved automatically; instead the
row is flagged `conflicting_specification` when its members no longer share
one group key.

### Bill item operations

- `merge_items(target, sources)` moves every occurrence of the sources to the
  target (`boq_assignment=manual`). Adjustments are summed with a
  `QuantityAdjustment` audit row. A source override blocks the merge with a
  clear error. Sources are then deleted. One history group.
- `split_item(item, entity_ids, description=None)` creates a new row in the
  same section (copying unit and rate, and description + " (split)" unless a
  description is supplied) and moves the given occurrences (`manual`). Both
  rows have their verification invalidated.
- `reassign(entity_ids, target_item)` moves occurrences between rows
  (`manual`), invalidating verification on both rows.

## Corrections (`core/services/takeoff.py`)

Each correction is one history group, and each returns the affected bill row
IDs:

- **Confirm:** `verification=verified` and `verified_at`.
- **Reject:** `verification=rejected` with a `rejection_reason`. The link is
  kept as evidence and the quantity drops.
- **Restore:** a rejected occurrence goes back to unverified.
- **Add missing entity:** the existing create, with `source=manual` and
  `verification=verified`. If no `boq_item_id` is given, it is placed through
  generation grouping (`auto`).
- **Reclassify:** change type, which may change category. Auto links are
  re-grouped.
- **Change tag, subtype and attributes:** auto links are re-grouped.
- **Move:** `x`/`y` and `bbox`. Grid references recompute through the
  existing grids signal.
- **Merge entities** `(keep_id, absorb_ids)`: the absorbed occurrences become
  `rejected` with `duplicate_of=keep` and reason "Merged into …". Their
  evidence is appended to `keep.evidence.merged`. The quantity drops by the
  absorbed count.
- **Split entity** `(entity_id, parts=N or bboxes=[…])`: creates N−1 new
  occurrences that copy class, tag and assignment. With `bboxes`, the
  original's bbox is split, or the given boxes are used. The bill row
  quantity grows by N−1.
- **Find Similar** reuses the existing similarity workflow. Accepted matches
  become occurrences and then flow through generation grouping when
  unassigned.

## Breakdown (`GET /boq/items/{id}/breakdown`)

Returns:

- `occurrences`: each with id, tag, label, type code, category, subtype,
  sheet, drawing, page, floor, grid reference text, verification, source,
  confidence, `boq_assignment`, `x`/`y`/`bbox`, evidence summary and
  attributes. Rejected occurrences are listed separately under
  `rejected_candidates`.
- `by_drawing`: per sheet, `confirmed`, `pending` and `total`, in drawing and
  page order. Includes `sheet_id` for navigation.
- `by_floor`: `confirmed`, `pending` and `total`.
- `grid_locations`: the distinct grid reference texts with counts and axis
  IDs, for highlighting.
- `confirmed_quantity`, `pending_quantity`, `linked_count`,
  `quantity_adjustment`, `override_quantity`, `effective_quantity`, `rate` and
  `amount`.
- `adjustments`: the audit rows.
- `excluded`: occurrences on sheets that don't count toward quantities.
- `flags`.

Invariant (tested): `linked_count == confirmed + pending` and
`effective_quantity == linked_count + adjustment` unless overridden.

## Classification (`GET /projects/{id}/classification`)

Takes `?group_by=category,subtype,drawing,floor,grid,tag,material,dimensions`
(any order; default `category,subtype`). Returns a nested tree of
`{key, label, count, confirmed, pending, entity_ids, children}` over
non-rejected door, window and opening occurrences. Unknown values are grouped
under "Not recorded" and are never guessed.

## Review workspace (`GET /projects/{id}/review`)

The queues, each a list of items with `entity_id` or `item_id`, `sheet_id`,
`reason` and a short label:

- `unverified`: detected occurrences that are still unverified, highest
  score first;
- `possible_duplicates`: pairs on the same sheet that overlap by the matching
  rule, both non-rejected; plus cross-sheet pairs with the same tag and floor
  whose bboxes coincide (IoU ≥ 0.5) on sheets that both count;
- `unclassified`: category `opening`, or door/window with neither a subtype
  nor a tag;
- `missing_references`: occurrences with no grid reference or no bill row;
  bill rows with no occurrences;
- `conflicting_classifications`: an evidence `class_conflict`; a tag prefix
  contradicting the category (`W…` tagged on a door); rows flagged
  `conflicting_specification`;
- `unreviewed_regions`: analysed regions with status `unreviewed`, plus
  `empty_cells`. Each analysed region is split into a 4×4 grid, and the cells
  with no non-rejected occurrence are listed so the user can inspect them.

`completion`:

- `occurrences_total`, `verified`, `rejected` and `unverified`, and
  `regions_total` and `regions_reviewed`;
- `percent_verified`, the share of occurrences reviewed: (verified +
  rejected) / total;
- `accuracy`: `{status: "unmeasured", reason}`, unless a ground-truth
  annotation set exists for the sheet. In that case precision, recall and F1
  come from the existing benchmark matcher, comparing non-rejected detected
  occurrences against the reference.

**Verification completion is never presented as accuracy.**

`POST /analysis/regions/{id}` sets the region status and note.

## Excel export

`GET /projects/{id}/export.xlsx?mode=draft|reviewed`. The default is
`draft`. A `reviewed` export is refused (409, with the reasons listed) while
any of these remain: unverified counting occurrences, unverified or stale bill
rows, or open conflicts. The workbook contains:

- **BOQ:** item number, description, unit, quantity (a formula over the
  Breakdown or Evidence rows plus the adjustment, or the override value),
  rate, amount (`=IF(rate="","",qty*rate)`), drawing references, grid
  references, verification status and flags. Subtotal and total formulas.
  The header states DRAFT or REVIEWED and the generation time.
- **Breakdown:** one row per row × sheet, with confirmed, pending and total
  counts as `COUNTIFS` formulas over the Evidence sheet, and floor.
- **References / Evidence:** one row per occurrence with its stable UUID,
  tag, type, category, subtype, verification, source, sheet, drawing,
  revision, page, floor, grid reference, normalised x/y and bbox, and bill
  row code and UUID.
- **Adjustments:** the existing audit trail.
- **History:** HistoryEntry actions with timestamps and object IDs.
- The existing **Issued references** sheet is kept.

User text is always written as literal text, never as a formula.

## API surface (all under `/api`)

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/projects/{id}/analysis/options` | drawings, sheets, eligible plan regions per sheet (from manifest/discovery, cached), categories, detectors (availability), AI availability and reason |
| POST | `/projects/{id}/analysis/runs` | start a run (config above) → run payload |
| GET | `/projects/{id}/analysis/runs` | list runs (reopen results) |
| GET | `/analysis/runs/{id}` | run, progress, summary, regions, changes (filterable `?kind=&status=&sheet_id=`) |
| POST | `/analysis/runs/{id}/advance` | process the next sheets within the budget |
| POST | `/analysis/runs/{id}/cancel` | |
| POST | `/analysis/runs/{id}/apply` | `{change_ids?: [], kinds?: [], generate_boq: bool}` → applies; returns summary + bill impact |
| POST | `/analysis/runs/{id}/dismiss` | `{change_ids}` |
| POST | `/analysis/regions/{id}` | `{status, note}` |
| POST | `/projects/{id}/boq/generate` | regenerate draft bill |
| POST | `/boq/items/merge` | `{target_id, source_ids}` |
| POST | `/boq/items/{id}/split` | `{entity_ids, description?}` |
| POST | `/boq/items/{id}/reassign` | `{entity_ids}` (move occurrences here) |
| GET | `/boq/items/{id}/breakdown` | |
| POST | `/entities/{id}/confirm` · `/reject` `{reason}` · `/restore` | |
| POST | `/entities/merge` | `{keep_id, absorb_ids}` |
| POST | `/entities/{id}/split` | `{parts?: int, bboxes?: [[…]]}` |
| PATCH | `/entities/{id}` | existing, plus `tag`, `subtype`, `attributes` and `bbox` |
| POST | `/entities/bulk` | `{entity_ids, action: confirm\|reject\|restore, reason?}` |
| GET | `/projects/{id}/classification` | |
| GET | `/projects/{id}/review` | |
| PATCH | `/sheets/{id}` | existing, plus `counts_toward_quantities` |

Every mutating endpoint returns `affected_item_ids`, and the BOQ payload items
carry `origin`, `group_key`, `description_source`, `flags`,
`confirmed_count`, `pending_count`, `rejected_count` and `references`. The
frontend invalidates the bill, the sheet entities and the breakdown after
every mutation.

## Frontend

- **Analyse Drawings** (top bar button, shortcut `A`) is a panel or dialog
  with four steps:
  1. choose drawings and sheets (checkbox tree), plan regions per sheet
     (thumbnails with region boxes; toggle each, or draw a custom region on
     the current sheet), categories, processing configuration (detector set,
     minimum score, auto-apply, generate bill) and AI assistance (shown
     disabled with a reason unless available);
  2. progress: sheet *n* of *N*, the current sheet, and per-sheet
     candidates, duration and errors as they arrive (intermediate results);
  3. results: counts by kind and category, a change list with filters, and
     apply all, apply selected or dismiss;
  4. run history, to reopen previous runs.
- **Bill (left):** generated sections; columns for item number,
  description, unit, quantity (confirmed/pending chip), rate, amount, drawing
  references, grid references and verification status. Each row expands to
  the Breakdown: occurrences, per drawing (with navigation buttons), per
  floor, grid locations, confirmed, pending, adjustments and rejected
  candidates. Row actions: merge (select rows), split (select occurrences),
  move occurrences to another row, regenerate bill.
- **Bidirectional:**
  - Clicking a quantity or row highlights its contributing occurrences and
    grid axes, opens the first contributing sheet, and shows prev/next sheet
    navigation and the detection evidence.
  - Clicking a marker selects its bill row, scrolls to it and shows the
    classification, tag, attributes, evidence and correction actions in the
    inspector.
- **Inspector corrections:** confirm, reject (with reason), restore,
  reclassify, tag, subtype, confirmed attributes, move (drag; arrow nudge),
  merge with another occurrence (pick), split, find similar, undo and redo.
- **Review workspace** (top bar button, shortcut `R`): the queues as tabs
  with counts; the completion meter (labelled "Verification progress", not
  accuracy) with the accuracy status shown separately; and a region
  inspector that zooms to an unreviewed region or empty cell and marks it
  reviewed.
- **Keyboard while reviewing:**
  - `J` / `K`: next / previous
  - `C` or `Enter`: confirm
  - `X` or `Delete`: reject
  - `U`: restore
  - `T`: tag
  - `1` / `2` / `3`: reclassify as door / window / opening
  - `F`: find similar
  - `M`: mark region reviewed
  - `Ctrl+Z` / `Ctrl+Shift+Z`: undo / redo
  - `Esc`: cancel

  Shortcuts are ignored while typing in inputs.
- Empty, loading and error states for every new panel; accessible labels; no
  marketing UI.
