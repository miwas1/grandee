# Grandee | Independent review before Day 4

Act as the independent technical reviewer for Grandee, an Indie Track project built with Fireworks Nexus for Nigerian quantity surveyors. Execute the audit now. Return evidence and a ranked decision on what to fix, reuse or defer before adding walls. You have the repository. Establish what actually ships. Treat the plan, previous agents’ reports and green tests as claims to verify.

## Scope and operating rules

The core promise is an editable bill of quantities (BOQ). A QS can click a quantity, locate every contributing object on its drawing and grid, fix a mistake, and trust the revised total in Excel. Days 1–3 cover manual takeoff, document intelligence, grids, automated doors/windows, Find Similar, verification and export. Day 4 adds walls, host openings, rooms and schedule reconciliation. Day 5 adds measurements and deductions. Day 6 covers release and demonstration. BESMM4 integration is owner-deferred. Do not count later features as current defects.

1. Read repository instructions, manifests, migrations, tests and day logs. Record commit, relevant uncommitted changes, OS, CPU/GPU, package and model versions, database and enabled features. Locate the actual framework and entry points. Trace one BOQ item from PDF through backend, UI, storage and export with exact file paths, symbols and line numbers.
2. Review only. Keep source, dependencies, customer data and existing worktree changes intact. Use a disposable local database, temporary test scripts and isolated media directory. Do not deploy, commit, overwrite annotations or start Day 4. Run migrations in isolation. Record commands and compare source status before and after.
3. Keep PDFs, OCR text, image crops, browser traces, tokens and Nexus dashboard evidence private. Use project-local anonymised IDs in the report. No paid requests or external drawing uploads without explicit authorisation. Exercise offline operation and mock provider failures. Label mocked runs. Keep untested live behaviours visible.
4. Run existing tests, type checks, lint and production build. Start the actual application and test it through a browser where available. Independently test APIs, data persistence and exported files. If a dependency blocks a test, record the error, continue independent checks and give the shortest reproduction command.
5. For each feature distinguish verified end-to-end, partially working, failed, absent and untested. Report severity separately. An unimplemented button, disconnected backend, hard-coded response or fixture-only path cannot pass. Avoid broad rewrites. Prefer the smallest fix with a regression test.

## A. Prove the money and evidence path first

Run these cases with a fresh project. Use the Day 1 synthetic PDF if present, otherwise create an isolated equivalent. Repeat the essential path on an unrelated drawing.

- A1. Upload two sheets, place two D01 doors and two W01 windows on each. Set rates of NGN 85,000 and 75,000 respectively. Expect 4 doors, 4 windows and NGN 640,000. Select D01. Verify four unique occurrences, two per sheet. Click each marker back to the correct row.
- A2. Remove one ground-floor door. Expect three doors and NGN 555,000 overall. Undo and expect NGN 640,000. Move a door to D02 at the same rate. Expect D01 = 3, D02 = 1 and unchanged total. Reload and restart. Inspect persisted records.
- A3. Enter 6 against 4 linked doors. Check that the difference of 2 is visible and justified or unresolved. Mark a fifth door and test how the override reconciles. Verify no silent double counting. Check that editing a rate, description, unit or link preserves unrelated evidence.
- A4. Test blank versus zero rates, fractional rates, rounding, section totals, copying rows, renumbering, undo and delete. Reassign an opening, refresh, repeat detection twice and confirm accepted, rejected and manually added records remain consistent.
- A5. Export, inspect workbook relationships, references, IDs and formulas. Recalculate a copy in Excel or headless LibreOffice if available. Change a rate and confirm totals change. If only openpyxl is available mark actual recalculation unverified. Check offline references remain usable. Compare every contributor ID and adjustment with the database, including across similarly named sheets.
- A6. Retry a save and analysis job, simulate two stale browser tabs and interrupt a processing run. Check for duplicate occurrences, stale approvals, partial results shown as zero, lost edits and silent overwrites. Test access isolation using two disposable projects and ordinary supported interfaces.

## B. Prove coordinates, document scope and grid behaviour

- B1. Exercise native vector, scanned, hybrid, non-zero CropBox, rotated pages at 0/90/180/270 degrees, high-DPI rendering, 400% zoom, resized panes and reload. Use known landmarks and compare against an independent rendered reference. Record worst overlay error in screen pixels at a stated zoom. Proposed goal ≤2 px. A transform and its own inverse can both share the same error.
- B2. Follow a box through PDF, raster, deskew, tile overlap, model resize/padding and viewport. Check that persisted geometry refers to the correct sheet revision. Include two plan regions at different scales on one sheet.
- B3. Show that details, title blocks, legends, schedules and superseded drawings do not add occurrences. Check failed OCR, blank sheets and unknown scale. Distinguish missing, zero and excluded.
- B4. Test original, partial, gridless, skewed and repeated grids. Include a wall on B between 2 and 4, one in bay B–C, a diagonal, and an opening near an intersection. Renaming or moving an axis must update references without moving objects or changing quantities. Generated references must be clearly identified and never create a physical measurement. Check whether historical exports remain stable.
- B5. Inspect per-project AI permission, credential handling, cache invalidation by crop, revision, model and prompt version, limits and cancellation. Test disabled AI, timeout, malformed output, fabricated candidate ID and ambiguous label. Check whether a saved correction survives reprocessing.

## C. Establish whether extraction works on unfamiliar drawings

1. Discover the actual private dataset locally. Earlier inventory suggested about 13 PDFs. Verify page roles and project families. Some schedules may belong to unrelated projects. Never pair a schedule with a plan merely because both use D01. Keep related Haverhill or Telford variants together unless independence is established. Explain which files were already used for development. Do not call those blind tests.
2. Inventory independent human annotations and their coverage. No verified labels means accuracy unknown. Never use algorithm output or expected quantities alone as location ground truth. Run deterministic synthetic fixtures anyway. State the minimum annotation work to close the gap.
3. Test mirrored and rotated doors, double-leaf assemblies, adjacent windows, multiple panes, repeated symbols, negative pages, tiny labels, identical marks on different floors, tile boundaries and duplicate manual/automatic markers. One physical opening counts once.
4. Find Similar. Select a single example, reject one false match, accept the remainder, repeat and rerun analysis. Check duplicate protection, rejected-match persistence, scope, threshold changes and preservation of rates. Measure manual clicks and elapsed time against marking the same set manually on comparable sheets.
5. Score raw detections before any correction. Use one-to-one same-class, same-page and same-region matching at IoU ≥0.50 for bounding boxes. Document distance and overlap rules for line annotations before scoring. Count extra matches as false positives, missed references as false negatives and abstentions on real objects as misses. Report TP, FP, FN, precision, recall, F1 and sample counts by class, project and scan/vector type. Leave undefined metrics undefined. Separate classification, tag correctness, grid location, evidence correctness and human-reviewed quantities.
6. Compare available configurations on identical pages. Start with local geometry, then add templates, OCR and authorised Claude where supported. Record cold and cached timings, peak memory, page resolution, calls, cost where known and corrections per 100 openings. Use medians and show raw timings for small samples. Identify bottlenecks from profiles. Missing baselines are evidence gaps.
7. Assess current goals of ≥80% raw precision AND recall separately for doors and windows, ≥90% grid assignment and 100% reviewed quantity traceability. Report sample limitations. Traceability requires every contribution to resolve to the right object or documented adjustment. A hyperlink alone does not pass. Report count error by floor and type so opposing errors cannot cancel.

## D. Review readiness for Days 4–6

- Day 4. Can existing geometry represent a wall run across openings, junction splits, two wall faces, stable IDs, confirmed hosts, ambiguous host choices and separate wall versus reference grid geometry? Can rooms use temporary closures without creating extra masonry? Identify the smallest schema change. Test a T junction, parallel corridor walls and one door at a corner with isolated fixtures if possible.
- Coordination. Check whether scope supports building, floor, active revision, type-only schedules, quantities, typical-floor multipliers and ambiguous aliases. Four D01 openings on three repeated floors should reconcile to 12 once. A schedule of 11 creates a difference of 1. A blank count is unknown. An unrelated schedule must never change the bill.
- Day 5. Check for typed units, source boxes for both printed value and measured element, per-view calibration, conflicting dimensions, explicit deduction approvals and dependency invalidation. With a 6 × 3 m face and approved deductions for one 0.9 × 2.1 m door and two 1.2 × 1.2 m windows, expect 13.23 m². Changing the door width to 1 m yields 13.02 m². Missing height blocks the calculation. Assess readiness only where these are future capabilities.
- Day 6. Check clean installation, migrations, private file handling, document size limits, disabled-provider fallback, usable demo data, public repository hygiene, dependency and model licences, prior-work disclosure and reproducible Nexus contributions. Check the official rules for changes. Separate measured results from estimates. Do not expose private proof.

## E. Research against the implementation

Read Grandee-Research-Notes.md if available. Refresh primary sources on the review date. Compare the installed versions to official documentation and release notes. Focus on PDF geometry reuse, scanned OCR, schedule structure, symbol matching, topology repair, reference grounding, Claude vision coordinates and spreadsheet recalculation. For each recommendation give URL, evidence date, applicability, licence and hardware constraints, integration cost and one comparison that could disprove the benefit. Distinguish papers from runnable packages. Prefer a smaller dependency footprint when results are equivalent. No new model adoption based on a paper score alone.

## F. Return one shareable report

Write Grandee-Review.md in a separate local review directory outside the tracked project and print its path. Include a concise handoff in the final response. Keep raw private evidence separate. The report must contain the following in order.

1. Verdict — GO, CONDITIONAL GO or HOLD for Day 4, with evidence. Distinguish blocked work from independent work that can proceed.
2. The five most consequential findings, then remaining issues. For each give ID, severity, file and line or symbol, exact reproduction, expected and observed result, consequence for a QS, smallest fix, effort and regression test. Label unproven concerns as hypotheses.
3. Feature matrix for Days 1–3 and case results A1–C7. Include actual commands, exit codes, untested paths, aggregate metrics, sample sizes, evidence links and limitations.
4. Architecture map of the current source of truth for sheets, transforms, entities, grids, adjustments, quantities and Excel. List duplicated logic and components to preserve.
5. Prioritised work for before Day 4, Day 4, Day 5, Day 6 and after the competition. Use P0 for data loss, silent wrong bills, exposure or a broken core workflow. P1 is a major recoverable error. P2 is secondary. Give a testable completion condition and dependency for each task.
6. Three highest-value experiments with baseline, inputs, metric, time limit and adoption rule. Include a short list of unnecessary work to skip.
7. End with a paste-ready handoff of at most 400 words including commit, verdict, measured scores, blockers, immediate fixes, reusable code paths, evidence gaps and recommended first Day 4 engineering task.

Execute the review now. If time is constrained, prioritise A1–A5, B1–B4, real extraction results and the handoff. List everything skipped.
