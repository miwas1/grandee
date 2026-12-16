# Day 3 acceptance run (Milestone 10) on a real drawing

This run used a real architectural drawing from the private dataset. It went
through the real API (Django test client, multipart upload) with the real
detector ensemble (A, B, C and D, merged by G). Nothing was monkeypatched, no
AI calls were made and no drawing content left the machine.

- **Driver:** `backend/analysis/tests/day3_acceptance.py`. It runs the whole
  sequence and records every expectation as a check instead of raising.
- **Test:** `backend/analysis/tests/test_day3_acceptance.py`. It is skipped
  when the private PDF is absent, so the committed suite passes without
  private data.
- **Machine-readable results:** `private/analysis/day3_acceptance_run.json`
  (git-ignored). The comparison runs are in
  `private/analysis/day3_acceptance_run_<file>.json`.
- **Visual check crops:** `private/rendered/acceptance/` (git-ignored).

Reproduce:

```bash
cd backend
GRANDEE_ACCEPTANCE_SURVEY=1 \
GRANDEE_ACCEPTANCE_OUT=../private/analysis/day3_acceptance_run.json \
  .venv/bin/python manage.py test analysis.tests.test_day3_acceptance -v 2
# another drawing: GRANDEE_ACCEPTANCE_PDF=01_Bungalow_C_Telford_P07-01.pdf
```

**Result: 128 of 128 checks passed on `01_Bungalow_B_Telford_BUNGALOW-01.pdf`.
The test reported `Ran 1 test … OK`.** The run passing means the workflow is
correct. It does **not** mean detection is accurate (see "Detection quality").

## Chosen drawing and the comparison

All four candidates were analysed (first run only, ensemble ABCD, door and
window). Survey numbers are from the same session:

| File | Format | Pages | Plan regions (source) | Candidates | Doors | Windows | Opening | Detection time |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 01_Bungalow_B_Telford_BUNGALOW-01.pdf | vector, /Rotate 270 | 1 | 2 (manifest) | **51** | 26 | 25 | 0 | 12.4–18.7 s |
| 01_Bungalow_C_Telford_P07-01.pdf | vector | 1 | 1 (manifest) | 21 | 12 | 9 | 0 | 1.9–2.0 s |
| 01_Bungalow_B_Haverhill_2BB.pdf | raster | 1 | 1 (manifest) | 14 | 4 | 9 | 1 | 1.9–2.1 s |
| 01_Bungalow_C_Haverhill_3BB.pdf | raster | 1 | 1 (manifest) | 14 | 2 | 11 | 1 | 2.0 s |

Telford BUNGALOW-01 was chosen as the primary drawing. It has the most
detections of both doors and windows, two floor plans on one sheet and real
door swing arcs. I also ran the **full** 12-step sequence on Telford P07-01
(128 of 128 checks passed) and Haverhill 2BB (126 of 126 checks passed).
Their results are summarised at the end. No sheet produced zero candidates
and no sheet errored.

## Step-by-step results (Telford BUNGALOW-01)

### 1. Upload

- Multipart upload returned HTTP 200: 1 drawing, **1 page**, 1684×2384 pt.
  The stored sheet rotation is 0; the PDF's /Rotate 270 is handled in the
  renderer.
- Analysis options listed **2 eligible plan regions** (both `manifest`):
  - ground floor: `[0.2951, 0.6603, 0.5665, 0.9896]`
  - first floor: `[0.3636, 0.4289, 0.4958, 0.6274]`
- Detectors A to E and G are available. F (Claude) is unavailable: "Claude
  detection is disabled (set GRANDEE_ALLOW_CLAUDE_DETECTION=1)".
- Grids: original-grid detection found **0 systems and 0 axes**, which matches
  Day 2. I generated a `REF` reference grid (1 system) so that occurrences
  carry grid references.

### 2. Analysis run

- Config: `auto_apply=true`, `generate_boq=false`, detectors
  `["A","B","C","D"]`, categories door and window, `ai_assisted=false`.
  - `auto_apply=true` is needed so step 6 onwards has entities. On a first run
    it applies every `new` change.
  - `generate_boq=false` lets step 4 call `POST /boq/generate` explicitly and
    time it.
- The run went `queued` → `completed` in **1 `advance` call**. The time budget
  is about 4 s with at least one sheet, so the single sheet ran to the end in
  one request.
- Wall time was **18.72 s**: detection 17.79 s, apply 0.87 s. An earlier
  identical run took 12.9 s (12.39 s detection). The difference is machine
  load.
- AI: requested false, 0 calls, $0.

### 3. Detection

**51 candidates.** All are `new`, all were auto-applied, and 51 entities were
created. Scores range from min 0.629 to max 1.0, with a median of 0.915.

| Category / subtype | Count |
| --- | ---: |
| door / single_swing | 12 |
| door / mirrored_swing | 1 |
| door / sliding | 13 |
| window / multi_panel | 14 |
| window / window_assembly | 11 |
| **door total / window total** | **26 / 25** |

Detector support, counting every detector that contributed to an ensemble
candidate:

| Detector | Candidates supported |
| --- | ---: |
| A | 26 |
| B | 8 |
| C | 33 |
| D | 0 |

By combination: A+C 13, A only 13, B+C 3, B only 5, C only 17. D (raster CV)
contributed nothing on this vector sheet. No door or window tags were read
(`tags_found` is empty), so every row is "untagged".

### 4. Draft bill (`POST /projects/{id}/boq/generate`)

- Took 0.26 s: `created_items=5`, `assigned=51`, `conflicts=0`.
- Rates are blank after generation, as the contract requires. This run then
  set every row's rate to 125,000.00 via `PATCH /items/{id}` so that amounts
  and totals are exercised.

| Section | Row | Group key | Quantity | Amount |
| --- | --- | --- | ---: | ---: |
| D Doors | D.01 Door, single swing, untagged | `door\|untagged\|single_swing\|` | 12 | 1,500,000.00 |
| | D.02 Door, mirrored swing, untagged | `door\|untagged\|mirrored_swing\|` | 1 | 125,000.00 |
| | D.03 Door, sliding, untagged | `door\|untagged\|sliding\|` | 13 | 1,625,000.00 |
| W Windows | W.01 Window, window assembly, untagged | `window\|untagged\|window_assembly\|` | 11 | 1,375,000.00 |
| | W.02 Window, multi panel, untagged | `window\|untagged\|multi_panel\|` | 14 | 1,750,000.00 |
| X Unclassified openings | (none) | | | |

The bill had **5 rows, a total quantity of 51 and a total of 6,375,000.00**.
Descriptions read "Material: to be confirmed. Size: to be confirmed." Nothing
is invented.

### 5. Select an item

The driver selected the door row with the most occurrences: **D.03 (sliding,
13)**. On the rendered plan, this row is mostly false positives (see
"Detection quality"), which makes it a realistic correction target.

### 6. Highlight, breakdown and linked entities

These checks passed for D.03:

- The breakdown `occurrences` set (the IDs the UI highlights) equals the 13
  linked non-rejected entities from `/projects/{id}/entities`.
- `by_drawing` total is 13 (Page 1: 13), and `by_floor` total is 13 (all
  "Not recorded", because no floor was set on the sheet). Both equal
  `linked_count`.
- confirmed 0 + pending 13 = 13.
- `effective_quantity` = `linked_count` + adjustment.
- The breakdown's `linked_count` equals the bill row's `linked_count`.

The same invariants were re-checked after steps 7, 8 and 9, on every affected
row.

### 7. Reject one incorrect detection

- I rejected the lowest-confidence D.03 member (confidence 0.902, bbox
  `[0.3826, 0.4686, 0.4025, 0.4696]`).
- On the render it is a thin wall edge beside a first-floor roof-light box,
  not a door.
- D.03 went **13 → 12**, and `affected_item_ids=[D.03]`.
- The rejected occurrence left `occurrences` and appears in
  `rejected_candidates`, still linked to D.03 as evidence.
- The row amount fell by 125,000.00.

### 8. Add a missing manual verified entity

- The ensemble missed the **front entrance door off the hall**. I checked this
  by eye on `private/rendered/acceptance/manual.png`.
- I added it with `POST /sheets/{id}/entities`: door type,
  `verification=verified`, `subtype=single_swing`, point
  `[0.3565, 0.8326]`, bbox ±0.007.
- It was auto-placed (`boq_assignment=auto`) on **D.01**, matching group key
  `door|untagged|single_swing|`. D.01 went **12 → 13**, and
  `affected_item_ids=[D.01]`.
- The D.01 breakdown shows 1 confirmed and 12 pending, 13 in total.

### 9. Reclassify door → window

- I reclassified the next lowest-confidence unverified D.03 member (another
  edge beside a roof-light box) with `PATCH /entities/{id}`, setting
  `entity_type_id` to the window type. A roof window is at least a plausible
  class for it, but it is uncertain; it was chosen to exercise the path.
- The entity was auto-regrouped:
  - **D.03 went 12 → 11.**
  - A new row, **W.03 "window | untagged | sliding"**, was created with
    quantity 1.
  - `affected_item_ids=[D.03, W.03]`.
- W.03 has no rate, because rates are never invented. It counts in the
  quantity but its amount is blank, so the bill total became 6,250,000.00.
  Section W is marked incomplete. This is correct behaviour, and it is the
  reason the export total below is 6,250,000.00 and not 6,375,000.00.
- Breakdown invariants held for both rows.
- I then confirmed one more detected D.03 member, so the re-run could show
  `kept_manual`.

### 10. Re-run detection on the same sheet

- Status was **`awaiting_review`**, with `previous_run_id` set to the first
  run. Detection took 2.45 s (wall 2.55 s, 1 advance); the detector service
  reuses the sheet's prepared extraction.
- It produced 51 candidates, the same count as the first run.

| Kind | Count | Notes |
| --- | ---: | --- |
| unchanged | 48 | |
| kept_manual | 1 | the confirmed occurrence |
| class_change | 1 | the door→window reclassified occurrence; proposal only |
| suppressed_rejected | 1 | the rejected occurrence |
| **new** | **0** | no duplicate proposals |
| missing | 0 | |

The manual front door received no change of any kind. No candidate matched
it, because the detector does not find it, and manual occurrences are never
proposed as `missing`.

Applying the recommended set (`POST /apply` with no kinds, which means new +
missing, plus `generate_boq=true`):

- 0 changes applied and 0 skipped.
- Bill regeneration: created 0, updated 0, removed 0, assigned 0.
- **Every row quantity was unchanged:** D.01 13, D.02 1, D.03 11, W.01 11,
  W.02 14, W.03 1.
- The entity count was unchanged at 52.
- The corrections survived:
  - the rejected occurrence is still rejected;
  - the manual occurrence is still verified on D.01;
  - the reclassified occurrence is still a window on W.03;
  - the confirmed occurrence is still verified.
- The run stays `awaiting_review`, because the class_change proposal is left
  undecided.

### 11. Draft export

`GET export.xlsx?mode=draft` returned 200 (29,386 bytes) with the tabs `BOQ`,
`Breakdown`, `References`, `Adjustments`, `History` and `Issued references`.
A1 reads "BILL OF QUANTITIES — DRAFT".

Formulas were recalculated with **pycel 1.0b30** (from
`requirements-dev.txt`) and cross-checked with the driver's own small
evaluator (IF, OR, COUNTIFS, ROUND, SUM); the two agreed. These checks
passed:

- All 6 server rows are exported.
- Each quantity formula (`IF(override="", COUNTIFS(References…,"<>rejected") + adj, override)`)
  equals the server `effective_quantity`.
- Each amount formula equals the server amount, and the blank W.03 amount is
  blank in both.
- Section subtotals equal the server subtotals.
- The **TOTAL formula is 6,250,000.0, which equals the server total of
  6,250,000.00**.
- The References tab has **52 rows**: 51 counting occurrences plus 1 rejected
  row kept as evidence.
  - Every row has stable entity, bill-row and sheet UUIDs.
  - Verification and bill-row link match the server: 49 unverified,
    2 verified, 1 rejected.
  - **All 52 rows carry a grid reference** from the generated REF grid, for
    example `REF-B to REF-C/REF-2 to REF-3`, with the source "Generated
    reference grid (REF)".
  - No formulas appear in user-text cells.
- The **Breakdown tab has 6 rows** (row × sheet). Its confirmed, pending,
  total and rejected `COUNTIFS` all equal the server counts.
- The History tab has 128 entries. The Adjustments tab is present with 0 rows
  (no adjustments were made).

### 12. Reviewed export

1. First attempt returned **409**:
   - "49 unverified counting occurrence(s) remain on sheets that count toward
     quantities."
   - "6 bill row(s) are unverified or stale (D.01, D.02, D.03, W.01, W.02,
     W.03)."
2. I confirmed the 49 remaining occurrences with `POST /entities/bulk`
   (`confirm`) and verified all 6 rows with `POST /items/{id}/verify`.
3. Second attempt returned **200** (31,829 bytes), with the header "BILL OF
   QUANTITIES — REVIEWED".
   - The same formula, References and Breakdown checks all pass. References
     now show 51 verified and 1 rejected.
   - TOTAL is 6,250,000.00, equal to the server total.
   - History has 183 entries.
   - No open conflicts remained (the bill generation reported 0 conflicts).

## Detection quality (visual inspection only — accuracy unmeasured)

No reference annotations exist, so precision and recall are **not measured**.
This is my own visual judgement from overlays of all 51 candidates on the
rendered plan (`private/rendered/acceptance/region0.png` and `region1.png`):

- **Swing doors (D.01 single swing, 12; D.02 mirrored swing, 1):** they look
  like real doors. Each box sits on a drawn door leaf and arc, including the
  lounge double doors (mirrored swing).
- **Sliding doors (D.03, 13):** I could not identify any as a real sliding
  door. They are short wall or edge segments beside the first-floor roof-light
  "X" boxes, a wardrobe front in Bed 2, and similar line work. This is the
  ensemble's main false-positive class on this sheet.
- **Windows (25):** these are mixed.
  - Several boxes span whole façades or rooms (e.g. the full east and west
    walls, the dining glazing run). These are not individual windows.
  - Others sit on furniture or line work: the stair balustrade on the landing,
    a bed headboard and a desk run.
  - Some boxes on the garden-room and lounge glazing are plausible.
- **Missed openings:** the front entrance door (added manually in step 8) and
  the garden-room French doors were not detected.

The workflow handles all of this as designed: each wrong detection can be
rejected or reclassified, missed openings can be added, and the corrections
survive re-analysis. But a QS would have to review almost every sliding-door
and window candidate on this drawing. The draft bill must not be used without
that review.

## Other drawings (full sequence)

| File | Checks | Candidates (D/W/OP) | Rows after generation | Reject (row) | Add missing (row) | Reclassify | Re-run kinds | Reviewed export |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Telford P07-01 | 128/128 pass | 12/9/0 | D.01 6, D.02 2, D.03 4, W.01 5, W.02 4 | D.01 6→5 | D.01 5→6 | D.01 6→5, new window row 0→1 | unchanged 18, kept_manual 1, class_change 1, suppressed_rejected 1, new 0, missing 0 | 409 then 200 |
| Haverhill 2BB (raster) | 126/126 pass | 4/9/1 | D.01 4, W.01 8, W.02 1, X.01 1 | D.01 4→3 | D.01 3→4 | D.01 4→3, new window row 0→1 | unchanged 11, kept_manual 1, class_change 1, suppressed_rejected 1, new 0, missing 0 | 409 then 200 |

Both runs carried grid references on 100% of References rows (22 of 22 and 15
of 15), from a generated REF grid. Original grid detection found 2 and 4
uncertain axes, and none were accepted.

On these two drawings, step 8 places the manual occurrence on an empty spot of
the analysed region, using the selected row's subtype. I did not identify a
real missed opening for them, and the rejected detection was the
lowest-confidence row member without a visual check.

## Honest caveats

- **Detection accuracy is unmeasured.** The judgements above are visual only.
  The "incorrect" detection rejected on Telford B was checked by eye; on the
  other two drawings the choice was heuristic.
- **One `advance` call can block for 13–19 s** on Telford B: the time budget
  only applies between sheets, and this drawing is a single sheet. The UI
  progress view sees no intermediate state for this sheet.
- **Reclassifying keeps the subtype.** A door/sliding occurrence reclassified
  as a window lands in a new "window | untagged | sliding" row. This follows
  the group-key contract, but the QS may want to reset the subtype as well.
- **New rows created by a correction have no rate.** The total excludes them
  until a rate is entered, and the section is marked incomplete.
- **The floor is "Not recorded"** in `by_floor` because the run did not set
  sheet floors. The totals still sum correctly.
