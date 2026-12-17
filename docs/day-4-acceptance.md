# Grandee Day 4 acceptance record

Date: 2026-12-17. Covers Stages 4.0, 4A, 4B, 4C, 4D and 4E. Stage detail,
commands and per-stage tests are in `docs/day-4-progress.md`.

## 1. Worktree revision

- Branch `day-2-reference-grids`, HEAD `90338d54f220f96189132b91a13a6da048779acb`
  ("Harden frontend review workflows and add Day 4 wall panel").
- Base: HEAD `90338d5` before Day 4 work. Verification in section 2 ran on
  the uncommitted worktree (20 modified tracked files, +3,799 / −55 lines,
  46 untracked paths) that was then committed unchanged on the same branch
  as function-grouped commits `28ef46e`..`c64a9ac` plus this docs commit:
  - `28ef46e` walls and opening hosts (Stages 4.0–4B, migrations 0011–0012)
  - `ad7ea06` room proposals (4C, migration 0013)
  - `d50bf5a` schedule extraction (4D, migration 0014)
  - `3fa09f6` schedule reconciliation (4E, migrations 0015–0016)
  - `2b81ce9`..`c901dce` frontend API layer and per-function panels
  - `08632d7` viewer wiring, `c64a9ac` browser smoke script
  Each intermediate commit was checked from an exported snapshot (Django
  check, migrations in sync, stage tests; frontend typecheck, lint, tests).
  Nothing was pushed, deployed or published.
- `docs/Grandee-Day-4.md:Zone.Identifier` (a Windows download marker) was
  left out of Git.
- Flags are unchanged and default off: `GRANDEE_ENABLE_WALL_MEASUREMENTS=0`,
  `GRANDEE_ENABLE_TYPED_BOQ_LINKS=0`, `GRANDEE_PDFIUM_VECTOR_EXTRACTOR=0`.
  pdfminer is still the default extractor.

## 2. Verification at the final revision

All runs used an isolated SQLite database and media root under the session
scratch directory, never the working database.

| Check | Result |
| --- | --- |
| Backend suite (`manage.py test`) | **504 tests OK** in 283.4 s. The baseline was 440. |
| `manage.py check` | No issues |
| `makemigrations --check --dry-run` | No changes detected |
| Frontend tests (`vitest run`) | **19 files / 165 tests passed**. The baseline was 14 / 151. |
| `npm run typecheck` | Pass |
| `npm run lint` | Exit 0, no errors, 48 warnings. Most are the existing `set-state-in-effect` pattern. |
| `npm run build` | Pass. The main JS chunk is 1.12 MB, which triggers the existing size warning. |
| Browser 4.0 full workflow | 24 / 24 |
| Browser 4A walls | 13 / 13 |
| Browser 4B hosts | 12 / 12 |
| Browser 4C rooms | 10 / 10 |
| Browser 4D schedules | 10 / 10 |
| Browser 4E reconciliation | 11 / 11 |
| Browser flags-off | 5 / 5. Walls, Hosts, Rooms, Schedules and Reconcile are hidden and the count bill is intact. |

Browser checks used Playwright with Chromium 160 against Vite (127.0.0.1:5175)
and Django (127.0.0.1:8000), both bound to loopback, with synthetic PDFs only.

## 3. Counts

New backend tests by stage:

| Stage | Tests |
| --- | ---: |
| 4.0 split integrity | 2 |
| 4A wall detection | 19 |
| 4B host suggestions | 14 |
| 4C room topology | 13 |
| 4D schedule extraction | 10 |
| 4E schedule reconciliation | 6 |
| **Total new** | **64** (440 → 504) |

Private drawing checks used anonymised sheets P01 to P13, which stay under the
git-ignored `private/` folder. These checks measured run time and output
volume, not accuracy:

- **4A walls:** 9 sheets run.
  - 7 returned candidates, from 5 to 199 per sheet.
  - P10 returned no candidates because its schedule table was rejected as a text block.
  - P13 (raster) returned `no_vectors`.
  - Repeat runs were deterministic.
  - The dense P03 sheet (35,395 lines) took 6.7 s for a cold extract and 2.7 s for a warm detect.
- **4D schedules:**
  - P10, P11 and P12 extracted 22, 47 and 28 rows. All are `type_only`.
  - Header mapping is imperfect on all three.
- **4B, 4C, 4E:** not run on private drawings for accuracy, because no labels exist.

## 4. Ground-truth status

No independent human-labelled ground truth exists in the repository for:

- wall runs (precision, recall, false splits and false merges are unmeasured),
- opening-to-wall hosts,
- room boundaries and room labels,
- schedule cells and fields,
- plan-to-schedule reconciliation on a real project.

All pass/fail results above come from synthetic fixtures. They are not accuracy
claims. Opening annotations were not used as wall truth. The frozen test split
was not used for tuning.

The eight-sheet human door/window labelling queue was not advanced in this
session. It remains an independent human task.

## 5. Manual, suggested and confirmed behaviour

| Area | Manual (always available) | Suggested (provisional, no quantity effect) | Confirmed (reviewer action) |
| --- | --- | --- | --- |
| Count occurrences | Place, tag, verify, reject and move markers. They link to bill rows. | — | Verified markers count through `Entity.boq_item`. |
| Walls (4A) | Draw, split, merge, trim and extend wall runs. | Dashed vector candidates, cached by drawing hash, region, revision and settings. | Accepting a candidate creates a wall run. There is no BOQ quantity effect. |
| Hosts (4B) | Assign a host by hand. | Scored host proposals and ties. | Accepting a proposal sets the host. A revision change invalidates it. |
| Rooms (4C) | — | Room previews from confirmed walls. | Accepting a preview stores the room. No area is exported or priced. |
| Schedules (4D) | Correct a record, add a manual row, edit guides and column mapping. | Extracted rows from ruled or text-aligned strategies. | Corrections are stored with history. No count is written to the BOQ. |
| Reconciliation (4E) | Add the missing marker on the plan, change a mark, reject a detection. | Pairing preview with aliases and unit conversions. | A confirmed pairing produces discrepancies. Each resolution is recorded with reviewer, note and time. Any source change invalidates it. |

A schedule value never creates an occurrence or a count. Only a located plan
marker changes a bill quantity.

## 6. Stage 4E acceptance cases

| Case | Status | Evidence |
| --- | --- | --- |
| 4 D01 × 3 typical floors = 12 once | Pass | Backend test: plan count 12 and `linked_count` 12 |
| Schedule 11 → exactly one +1 issue | Pass | Backend test: one discrepancy, difference +1, `open` |
| Blank schedule quantity → unknown | Pass | Backend test: schedule count and difference are null, status `unknown` |
| Second building, unrelated schedule or superseded revision has no effect | Pass | Backend test: Block C pairing, revision 0 run refused with 400, revision 0 plan sheet ignored |
| Typical-floor multiplier not silently combined | Pass | Backend test: `ambiguous` and `scope_overlap`; resolved only through a documented governing source |
| Plan 11 vs schedule 12, add the missing marker in the UI → +1 quantity, issue closed, rate kept, evidence updated | Pass | Browser trace and backend test |
| Correct after reload and reanalysis | Pass | Browser trace |
| Workbook contains exactly the 12 sources | Pass | Independent workbook check: the References sheet has 12 occurrence rows matching the 12 project occurrence IDs, with no extra occurrence. |
| Unresolved material discrepancy visible in draft and blocks reviewed export with a reason | Pass | Backend test (409 and reason); browser trace (blocked, then 200 after resolution) |
| Schedule value alone cannot create an unlocated door | Pass | Backend 409; browser "Try add from schedule" refused |
| Decisions invalidated on source change | Pass | Backend test (plan entity change and schedule record correction) |

## 7. Browser trace: actual user actions and timings

Synthetic case: a plan PDF and a schedule PDF generated in the scratch
directory. The schedule has D01 with an explicit quantity of 12; the plan has 11
D01 markers. The final run passed 11 / 11.

| Step | How it was done | Time |
| --- | --- | ---: |
| Create the project, upload the plan PDF and the schedule PDF | UI | 11.1 s |
| Create bill row D01 at NGN 85,000 | UI | 6.7 s (with the next step) |
| Seed 11 verified D01 plan markers | **API fixture** (not clicked) | (included above) |
| Drag the schedule region and extract | UI | 6.6 s |
| Pair the schedule with Block A / Ground Floor / rev A. Result: plan 11 vs schedule 12, difference −1, open. | UI | 3.8 s |
| Check the panel: counts, signed difference, sources and history. Check that reviewed export is blocked. | UI and API check | — |
| "Try add from schedule" → refused | UI | — |
| "Add missing occurrence on plan" → the plan opens with the Door tool armed and the D01 row selected | UI | 3.0 s (with the next step) |
| Click the plan to place the 12th D01 marker | UI | (included above) |
| Confirm the new marker as tag D01, verified | **API**, equivalent to the inspector edit | (included above) |
| Reanalyse the pairing → plan 12 = schedule 12, `matched`, 12 linked, rate 85000.00, total 1,020,000.00 | UI | 2.2 s |
| Reload the app and reanalyse → state unchanged | UI and API | 2.7 s |
| Download the reviewed workbook → 200 | API | 0.2 s |

The final run took about 36 s end to end. The first run's setup took 7.2 s
rather than 11.1 s; the difference is cold-start variance. The browser
console showed no unexpected errors. The expected 409 refusals were filtered
out of that check.

The trace is not fully UI-driven: the 11 seed markers and the tag/verify
confirmation of the new marker went through the API.

## 8. Known issues

1. **Building has no UI editor.** `Sheet.building` can only be set through
   `PATCH /api/sheets/{id}`. The pairing form pre-fills "Block A". When no
   sheet has a building, plan occurrences are not filtered by building.
2. **One schedule per scope.** Each building/floor/revision scope takes one
   schedule. Continuation pages or split schedules for one scope are not
   combined.
3. **Blockers persist when the flag is off.** Once pairings exist, schedule
   blockers still apply to reviewed export after the flag is turned off, but
   the panel to resolve them is hidden. This is conservative by design.
4. **Real schedule headers.** Header detection and column mapping on P10–P12
   need manual guides and mapping. Their schedules are type-only, so
   reconciling them would show `unknown`.
5. **Wall candidate volume.** Dense real sheets produce many wall candidates
   (up to 199 per region), and accuracy is unmeasured.
6. **Tools not installed.** pdfplumber and Tesseract are not installed, so
   their paths were probed or mocked but not run live.
7. **Lint and bundle.** Lint shows 48 warnings and the main JS chunk is
   1.12 MB.
8. **PostgreSQL untested.** Migration parity was only checked on SQLite.

## 9. Readiness, stated independently

| Capability | Readiness |
| --- | --- |
| **Wall proposals (4A)** | Ready as a local, flag-gated review aid. Accuracy is unmeasured, so they are not a quantity source. |
| **Host suggestions (4B)** | Ready as a local, flag-gated review aid on synthetic cases. Real accuracy is unmeasured. Confirmations survive revisions with invalidation. |
| **Room previews (4C)** | Preview only. They are not exported or priced. Real accuracy is unmeasured. |
| **Schedule extraction (4D)** | Works on synthetic schedules. Real schedules need manual guides, mapping and correction. Field accuracy is unmeasured. |
| **Reconciliation (4E)** | Ready for local, flag-gated use on synthetic data. All required cases pass in tests and the browser. It has not been tried on a real counted schedule. |
| **Count export** | Ready for local single-user use. Reviewed export is protected by the existing blockers plus schedule-discrepancy blockers. Count export works with flags off. |
| **Measured export** | **Not ready.** Measured wall quantities stay isolated from the live BOQ, behind a flag that is off by default. No approved typed measurement is exported. |
| **Public demo** | **Not ready / not authorised.** Nothing has been deployed or published. The prototype is a loopback-only, single-user build, and the work is uncommitted. |

## 10. Exact remaining Day 5 blockers

1. **Push and review the Day 4 commits.** They are local on
   `day-2-reference-grids` only; nothing has been pushed or merged.
2. **First Day 5 task: approved, source-linked typed measurement on one
   confirmed face.** This is not implemented. It needs `GRANDEE_ENABLE_TYPED_BOQ_LINKS`
   and the measurement path to be wired to approval and export. The 13.23 m²
   and 13.02 m² examples must stay isolated tests until the live dependencies,
   approval and export are verified.
3. **Measured export path.** It has to be designed, tested and gated before
   any measured quantity reaches a workbook.
4. **Human ground truth.** Labelled walls, hosts, rooms and schedule cells, plus
   the eight-sheet door/window queue, are needed before any accuracy claim or
   threshold tuning.
5. **Real counted schedule.** At least one real counted schedule needs a
   reconciliation pass, with manual mapping, before reconciliation is treated
   as more than synthetic-verified.
6. **Building editor.** A UI editor for `Sheet.building` is needed for
   multi-building projects.
7. **PostgreSQL migration check.** Migrations 0011–0016 need checking on
   PostgreSQL.
