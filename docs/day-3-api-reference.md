# Day 3 API reference

Generated from the backend integration pass. All paths are under `/api`.

All Day 3 mutating endpoints return `affected_item_ids: string[]` (bill row UUIDs touched, including created/removed rows). Invalid payloads are 400, unknown IDs 404, state conflicts 409.

### Analysis
- `GET /projects/{id}/analysis/options?sheet_id=` → `{project_id, drawings:[{id,title,original_filename,page_count,sheets:[sheetRow]}], sheets:[sheetRow], pending_region_sheets, categories:["door","window"], category_labels:{door,window}, detectors:[{key,name,version,categories,requires,available,unavailable_reason,description}], default_detectors:["A","B","C","D"], ensemble:{key,name,version,always}, min_score_default, auto_apply_default, generate_boq_default, ai:{available,reason,detector:"F"}}`. `sheetRow` = `{id,drawing_id,drawing_title,page_number,sheet_number,title,revision,floor,width_pt,height_pt,display_name,full_label,counts_toward_quantities,regions:[{bbox,region_id,source}],regions_error,regions_pending}`. Finding a page's plan regions takes seconds the first time, so the call spends a bounded time on pages it has not seen (the optional `sheet_id` first, at least one per call) and returns the rest with `regions_pending: true` and empty `regions`. `pending_region_sheets` counts them; call again until it is 0. Results are kept per PDF content hash, so later calls answer immediately. A pending sheet can still be analysed: its regions are found when the run reaches it.
- `POST /projects/{id}/analysis/runs` body `{sheet_ids:[...], regions?:{sheet_id:[[x0,y0,x1,y1],...]}, categories?:["door","window"], detectors?:["A","B","C","D"], min_score?:0.5, ai_assisted?:false, auto_apply?:true, generate_boq?:true}` → run payload (no `changes`).
- `GET /projects/{id}/analysis/runs` → `{project_id, runs:[run payload without changes]}`.
- `GET /analysis/runs/{id}?kind=&status=&sheet_id=` → run payload + `changes:[change]`.
  - run payload: `{id, project_id, status (queued|running|awaiting_review|completed|failed|cancelled|partial), config, progress:{sheets_total,sheets_done,current_sheet_id,sheets:{sheet_id:{status,candidates,duration_s,error,regions:int}}}, summary:{by_kind,by_category,status_counts,ai:{requested,available,reason,calls,cost_usd},timings:{started_at,total_s,detection_s,apply_s,bill_s},auto_applied,changes_total,sheets_done,sheets_errored,bill?}, previous_run_id, created_at, finished_at, error, regions:[region], region_count}`.
  - change: `{id, run_id, sheet_id, kind (new|unchanged|suppressed_rejected|kept_manual|class_change|missing), candidate, category, subtype, bbox, score, entity_id, status (proposed|applied|dismissed), reason, decided_at, created_at}`.
  - region: `{id, run_id, sheet_id, bbox, source (detected|user|manifest), status (unreviewed|reviewed|no_entities), reviewed_at, note, created_at}`.
- `POST /analysis/runs/{id}/advance` optional body `{budget_s?:number}` → run payload (no changes) + `affected_item_ids`. Terminal run → 409.
- `POST /analysis/runs/{id}/cancel` (no body) → run payload + `affected_item_ids`.
- `POST /analysis/runs/{id}/apply` body `{change_ids?:[uuid], kinds?:[string], generate_boq?:bool}` → `{run (no changes), summary, applied_change_ids, skipped:[{change_id,reason}], skipped_change_ids, bill_impact:{generated,reason?,...generate_bill summary,duration_s}, affected_item_ids}`.
- `POST /analysis/runs/{id}/dismiss` body `{change_ids:[uuid]}` → `{run, summary, dismissed_change_ids, skipped, skipped_change_ids, affected_item_ids:[]}`.
- `POST /analysis/regions/{id}` body `{status:"unreviewed"|"reviewed"|"no_entities", note?}` → region payload + `affected_item_ids:[]`.

### Review
- `GET /projects/{id}/review` → `{project_id, generated_at, queues:{unverified, possible_duplicates, unclassified, missing_references, conflicting_classifications, unreviewed_regions, empty_cells}, counts:{queue:number}, completion:{occurrences_total, verified, rejected, unverified, regions_total, regions_reviewed, percent_verified, accuracy}}`.
  - Queue item common keys: `entity_id, item_id, sheet_id, reason, label`.
  - `unverified`: + `score, category, tag, source`. `possible_duplicates`: + `other_entity_id, entity_ids:[a,b], sheet_ids:[...]`. `unclassified`: + `category, tag, subtype`. `missing_references`: entities + `has_grid_reference, has_bill_row`; bill rows have `item_id` + `item_code`. `conflicting_classifications`: entities + `tag, category`; rows + `item_code, flags`. `unreviewed_regions`: + `region_id, run_id, bbox, source`. `empty_cells`: + `region_id, run_id, cell:[row,col], cell_row, cell_col, bbox`.
  - `accuracy`: `{status:"unmeasured", reason}` or `{status:"measured", precision, recall, f1, true_positives, false_positives, false_negatives, predicted_count, reference_count, iou_threshold, sheets_measured, sheets_total, reference_sets, note?}`.

### Bill / takeoff
- `POST /projects/{id}/boq/generate` optional body `{sheet_ids?:[...]}` → `{created_items, updated_items, removed_items, assigned, conflicts, affected_item_ids}`.
- `POST /boq/items/merge` body `{target_id, source_ids:[...]}` → `{affected_item_ids:[target,...sources], target_id, merged_source_ids, moved_entity_ids, item}` (source with override → 409).
- `POST /boq/items/{id}/split` body `{entity_ids:[...], description?}` → `{affected_item_ids:[item,new], item_id, new_item_id, moved_entity_ids, item, new_item}`.
- `POST /boq/items/{id}/reassign` body `{entity_ids:[...]}` → `{affected_item_ids:[target,...previous], target_id, moved_entity_ids, item}`.
- `GET /boq/items/{id}/breakdown` → `{item_id, code, description, unit, origin, group_key, description_source, occurrences:[occ], rejected_candidates:[occ], by_drawing:[{sheet_id, sheet, sheet_number, sheet_label, sheet_title, revision, drawing_id, drawing, page, floor, counts_toward_quantities, confirmed, pending, total}], by_floor:[{floor, confirmed, pending, total}], grid_locations:[{text, count, confirmed, pending, axis_ids}], confirmed_quantity, pending_quantity, linked_count, rejected_count, quantity_adjustment, override_quantity, derived_quantity, effective_quantity, rate, amount, adjustments:[...], excluded:[occ], flags, verification_state}`.
  - `occ`: `{id, label, reference, tag, type_code, type_name, category, subtype, sheet_id, sheet, sheet_number, sheet_title, revision, drawing_id, drawing, page, floor, grid_reference, grid_reference_full, grid_axis_ids, verification, source, confidence, boq_item_id, boq_assignment, x, y, bbox, evidence, attributes, notes, rejection_reason, counts_toward_quantities, excluded}`.
- `POST /entities/{id}/confirm` (no body) · `/reject` body `{reason?}` · `/restore` (no body) → `{action:"confirm"|"reject"|"restore", affected_item_ids, updated_entity_ids, count}`.
- `POST /entities/bulk` body `{entity_ids:[...], action:"confirm"|"reject"|"restore", reason?}` → same shape as the chosen action.
- `POST /entities/merge` body `{keep_id, absorb_ids:[...]}` → `{affected_item_ids, keep_id, absorbed_ids, merged_count, keep:<entity>}`.
- `POST /entities/{id}/split` body `{parts?:int, bboxes?:[[x0,y0,x1,y1],...]}` → `{affected_item_ids, entity_id, new_entity_ids, split_count, entity:<entity>, new_entities:[<entity>]}`.
- `GET /projects/{id}/classification?group_by=category,subtype,...` (fields: category,subtype,drawing,floor,grid,tag,material,dimensions; default `category,subtype`) → JSON **list** of root nodes `{key, label, count, confirmed, pending, entity_ids, children:[...]}` (children sorted alphabetically, `Not recorded` last).
- `POST /sheets/{id}/entities` (add missing entity) body `EntityIn` → entity payload + `affected_item_ids`. Send `verification:"verified"` for the add-missing flow; when the project already has generated sections and no `boq_item_id` is given it is auto-placed (`boq_assignment:"auto"`).
- `PATCH /entities/{id}` body any of `{entity_type_id, x, y, points, label, notes, verification, boq_item_id, tag, subtype, attributes:{name:{value,confirmed,source}}, bbox}` → entity payload + `affected_item_ids` (includes regrouped old/new rows and siblings whose flags changed).
- `PATCH /sheets/{id}` body any of `{sheet_number, title, revision, floor, rotation, counts_toward_quantities}` → sheet payload + `affected_item_ids` (linked rows on the sheet when `counts_toward_quantities` changes).
- `GET /projects/{id}/export.xlsx?mode=draft|reviewed` → xlsx (`BOQ`, `Breakdown`, `References`, `Adjustments`, `History`, `Issued references`); `mode=reviewed` returns 409 `{detail, reasons:[...]}` while blockers remain; unknown mode 400.

### Payload field additions
- **Entity** (`GET /sheets/{id}/entities`, `GET /projects/{id}/entities`, create/PATCH responses): existing fields plus `tag, subtype, attributes, evidence, detection_key, analysis_run_id, duplicate_of_id, rejection_reason, boq_assignment ("", "auto", "manual"), verified_at`, and response-only `affected_item_ids` (`[]` on reads).
- **Sheet** (`GET /projects/{id}`, drawings, `PATCH /sheets/{id}`): plus `counts_toward_quantities: bool`, and response-only `affected_item_ids`.
- **BOQ item** (`GET /projects/{id}/boq` sections[].items and takeoff item responses): existing fields plus `origin ("manual"|"generated"), group_key, description_source ("generated"|"user"), flags:[string], confirmed_count, pending_count, rejected_count, references:{texts, review, missing, generated}`. Section payload gains `generated_category ("", "door", "window", "opening")`.

## Deviations / decisions
1. Undo/redo of the reclassify is exercised immediately after the reclassify (before the re-run), because history undo targets the newest group; the rest of the walk order matches the task.
2. "Every mutating endpoint returns `affected_item_ids`" was applied to the Day 3 API surface plus add-missing-entity create. Legacy Day 1 endpoints (`POST /sections`, `PATCH /items/{id}`, `/items/{id}/links|unlink|verify`, deletes, undo/redo) are unchanged.
3. `PATCH /sheets/{id}` with `counts_toward_quantities` returns the linked rows on that sheet as affected but does not unlink existing occurrences or regenerate; excluded sheets only affect future generation (consistent with the contract wording and breakdown `excluded` list).
4. Add-missing-entity auto-placement happens only once the project has generated sections; otherwise it keeps the Day 1 unlinked-manual behaviour (so pre-bill projects don't sprout bill sections).
5. `GET /projects/{id}/classification` returns a JSON list of root nodes (no wrapper object).
6. `EntityOut`/`SheetOut` include `affected_item_ids: []` on read endpoints too, to keep one consistent response schema.
7. Pre-existing agent decisions documented in their reports (e.g. `D01`/`W01`/`OP` system type fallback, reviewed-export blocker wording, review scope door/window/opening, `References` tab name kept) are unchanged.