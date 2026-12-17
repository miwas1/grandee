# Grandee | Day 4 implementation prompts
17 December 2026 · Indie Track · Architectural PDFs

Run these prompts sequentially in the repository-connected coding session. Keep the session context or supply this file to each fresh session. No extra audit files are required. The readiness report describes a worktree based on a2444e7 with uncommitted changes. Recheck what is present before editing. These are proposed tests and tasks, not measured results.

## Shared instructions for every stage

Read repository instructions and available Day 3.5 and readiness notes. Preserve local work, untracked files, migrations and customer data. Use an isolated DB and media root. Do not publish or deploy. Implement and test rather than stopping at a plan. Keep raw file names, customer data, browser traces and crops private. No external AI calls without project authorisation. Retain manual workflows and record actual Nexus contributions and measured results.

Use the current core/services/measurements.py, wall_geometry.py, schedules.py, Day4WallPanel, core/0010_day4_wall_links.py and existing APIs where present. Preserve UUIDs, Decimal amounts, revision snapshots and reference versioning. Never create a second physical opening to represent its relationship to a wall. Entity.boq_item remains authoritative for counts. Typed links are additive. Do not promote measured areas into integer COUNTIFS, reviewed exports or live bill rows. Keep all existing flags default off and GRANDEE_PDFIUM_VECTOR_EXTRACTOR=0 throughout. Enable wall and typed-link flags locally only for relevant tests. No assumed dimensions, calibration from generated grids, automatic engineering approval or invented accuracy claims.

For each stage run focused regression tests and write its results to docs/day-4-progress.md. Include changed files, actual commands and outcomes, demo steps, limitations, and pass/fail/untested. Keep previous stage evidence intact. If blocked, isolate the failure and finish independent work.

## 4.0 | Verify the existing workflow in a browser

Implement a repeatable end-to-end smoke test before extending the wall UI. Check git status, untracked migrations and frontend files. Confirm the active database is disposable. Re-run relevant count, reviewed-export, typed-link, wall and analysis tests. Verify the frontend feature visibility follows server settings. Inspect existing browser tooling first. If Playwright is available but a browser is missing, try its matching Chromium headless shell or an installed supported browser. Document missing dependencies and a reproducible CI command if execution is blocked.

Use a synthetic or authorised PDF through the normal upload UI. Create and confirm a reference grid including B/2–4. Place one D01 and two windows. Record bill counts, prices and IDs. Trace a 6 m wall with manually confirmed 3 m height and confirm the two draft faces show 18 m² each. Host the three openings and try hosting one twice. Expect three distinct hosts and unchanged counts. Rename B to B1, zoom, rotate, reload and check that only the reference changes. Verify the correct path from the panel back to the drawing. Reload with flags off and verify the count bill still works. Exercise the excluded-revision regression and a reviewed count-only export. Recalculation in an actual spreadsheet engine is separate from formula inspection.

Investigate the readiness statement that a split kept two hosts. Inspect the test inputs. In a dedicated test start with three hosts and split away from all three. The union across both children must retain all three exactly once. If a split intersects an opening, explicitly queue that relationship for resolution. Confirm what the original report measured before labelling any defect. Fix reproducible integrity regressions before enabling affected UI. If real browser execution is blocked, continue isolated 4A work and report the UI as untested.

## 4A | Suggest architectural walls from vector lines

Implement a user-triggered Suggest walls action on one selected architectural plan region. Start with the existing pdfminer path. Reuse cached primitives and the current manual confirmation API. Keep raster manual fallback available. Do not silently interpret no usable vectors as no walls.

1. Filter out title blocks, legends, dimensions, furniture candidates and confirmed grid axes using provenance, line families and region masks. Preserve evidence for rejected candidates. Avoid deleting coincident wall strokes simply because a grid crosses them.
2. Convert normalised coordinates into an aspect-correct local plane. Compare directions modulo 180 degrees. Cluster nearly collinear fragments, keeping original primitive IDs and any inferred gaps. Use Shapely STRtree to query nearby compatible lines. Estimate plausible separation bands from repeated parallel pairs on this view. Pair by perpendicular separation, shared projected length, consistent spacing and junction support. Never use an uncalibrated separation as physical thickness.
3. Derive candidate centrelines and both faces. Reject rail-like and frame-like short pairs without sufficient wall context. Resolve overlapping face pairs conservatively. Preserve distinct corridor walls. Maintain parent runs across supported openings. Split at genuine branches or specification changes, not at every grid crossing. Internal/external is provisional until confirmed. Mark unsupported curves or single-line plans for manual tracing.
4. Render dashed candidates with filters for ambiguous runs. Allow accept, reject, trim, extend, split, merge and undo. Reuse the existing edit tools. Persist confirmed runs only on acceptance. Cache by drawing hash, region, revision and detector settings. Never overwrite locked manual work. Provide clickable grid and sheet references.
5. Test a rectangle, L/T/X junctions, staggered corridor, rotated wing, wall interrupted by D01, overlapping grids and a no-wall legend. Verify no quantity changes before or after acceptance. Compare pre/post counts and monetary totals. Profile candidate counts, cold and warm wall time and peak memory including the dense vector page if available. Record manual edits per accepted wall.

For a human-labelled wall sample freeze a split convention before scoring. Match runs one-to-one by floor and region, allowing reversed direction, with endpoints within one annotated wall thickness and substantial longitudinal overlap. Report precision, recall, false splits and merges. Use ≥80% for each as a provisional target. Without independent labels report unmeasured. Do not use opening annotations as wall truth.

## 4B | Suggest opening hosts and preserve revisions

Implement host suggestions using existing OpeningHost. Begin with confirmed wall runs and physical opening IDs. Query nearby walls in the same project, sheet revision, region and floor. Score by sill or hinge position, overlap of the actual opening span, alignment with wall direction and compatible gaps. A door swing bounding-box centre is a poor proxy for its opening. Prefer hinge and jamb evidence. Retain competing candidates and expose the reasons. A close tie at a corner or between parallel walls must stay pending. No forced nearest-wall assignment.

Show the proposed wall, exact opening and alternatives together. Support confirm, change host, detach, undo and keyboard navigation. Preserve rejected proposals on reanalysis. Store the decision and evidence version. Detect stale geometry before saving. If an opening moves or is deleted, invalidate affected draft deductions and related approvals. A changed label alone should update references without changing geometry or quantities.

Test a double-leaf door, window on parallel corridor walls, corner tie, mirrored swing, confirmed manual override, cross-project rejection, split across a host, repeated confirmation, reload and undo. One door attached to two finish faces remains one counted door. Delta in live counts and money from hosting must be zero. Retest the three-host split invariant from 4.0. Report correct, incorrect and unresolved assignments separately on any labelled set.

## 4C | Recover editable rooms from confirmed geometry

Extend the existing topology service. Work on a derived copy. Snap only nearby compatible endpoints using local tolerances. Node intersections before polygonize_full. Close eligible opening gaps temporarily and mark every closure non-billable. Keep actual wall faces and centrelines unchanged. Return polygons, cut edges, dangles and invalid rings with clickable repair locations. A centreline polygon is a topology preview. Physical floor areas require verified internal boundaries and measurement inputs later.

Support review, manual boundary correction, split, merge and undo. Associate room names with contained text, flag multiple or absent labels, handle holes and distinguish exterior space. Show room-to-wall-face adjacency. Rebuild affected proposals when walls move and preserve approved prior versions. Test two rooms separated by one doorway, open-plan space, courtyard, incomplete boundary and T junction. No temporary closure may become a priced wall or change the count bill. If time is tight, ship repair overlays and manual room confirmation first.

## 4D | Parse real door and window schedules

Implement schedule-region selection on a real architectural PDF, with a manual crop fallback. Reuse embedded characters and existing text geometry. Test pdfplumber on the crop if compatible with installed dependencies. Compare ruled-line and text-alignment strategies, inspect debug_tablefinder results and expose editable row/column guides for merged or irregular tables. Avoid a repeated full-document parse. Use existing local OCR only on image-only or unreadable cells. Keep a manual input path.

Store source revision, page, region, table, row and cell boxes, original text, proposed normalised mark, explicit qty or null, width, height, units, material and floor scope. Distinguish type-only schedules from counted schedules. Preserve zero versus blank. Support diagrams above columns, multi-row headers, repeated headings and continuation pages or flag them unsupported. Never infer count from rows or repeated details. Allow manual mapping and correction with a direct source highlight. Do not send private sheets externally.

Test at least one actual schedule if accessible, plus synthetic ruled and borderless tables, explicit zero, merged cells and D01/D-01 collision. Measure field accuracy against independently checked cells where available. Unpaired private schedules can test extraction alone. Do not claim real plan reconciliation from them.

## 4E | Connect schedules to the editable BOQ

Extend core/services/schedules.py rather than replacing the fixture service. Require explicit project, building, sheet revision and floor scope pairing. Preview aliases and unit conversions. Associate a schedule type with many occurrences, never additional physical counts. Do not silently combine typical-floor multipliers and individual floor plans covering the same scope.

Add a discrepancy panel linked to the BOQ. Display plan count, schedule count, signed difference, two source highlights, affected markers, grid references and resolution history. Let the reviewer change a mark, add a missing occurrence, reject a false detection, correct a schedule transcription, document a governing source or leave an issue open. A schedule value alone cannot create unlocated doors. Invalidate affected decisions after source changes. Keep unresolved material discrepancies visible in drafts and block relevant reviewed issue with an actionable reason.

Test four D01 per typical floor across three floors. Expect 12 once. Schedule 11 produces one +1 issue. Blank gives unknown. A second building, unrelated schedule or superseded revision has no effect. Separately use a plan with 11 real markers against a schedule of 12. Add the missing marker in the UI. Expect one quantity increment, one issue closed, rate preserved, evidence updated and correct state after reload and reanalysis. Confirm the workbook contains exactly those 12 sources. Prefer a deliberately paired public synthetic fixture if no authorised matched set exists.

Finish with a clean backend suite, frontend tests, typecheck, lint, production build and browser trace for a shareable synthetic case. Record docs/day-4-acceptance.md with counts, ground-truth status, issues, actual user actions and timings, worktree revision and exact remaining Day 5 blockers. Separate manual, suggested and confirmed behaviour. State readiness for wall proposals, host suggestions, room previews, schedule extraction, reconciliation, count export, measured export and public demo independently.

## Release priority

If time runs short, complete 4.0, 4A and 4B, then 4D and 4E before advanced room work. Keep the eight-sheet human door/window queue moving independently. Do not train or tune on the frozen test split. The first Day 5 task is approved, source-linked typed measurement on one confirmed face. Keep the 13.23 and 13.02 m² examples as isolated tests until live dependencies, approval and export are verified.

Engineering references for the coding session
- [Shapely STRtree](https://shapely.readthedocs.io/en/stable/strtree.html)
- [Shapely polygonize_full](https://shapely.readthedocs.io/en/stable/reference/shapely.polygonize_full.html)
- [pdfplumber table settings](https://github.com/jsvine/pdfplumber/blob/stable/README.md)
- [Playwright browsers](https://playwright.dev/docs/browsers)

