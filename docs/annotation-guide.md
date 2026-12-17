# Grandee blind annotation guide (Day 3.5 queue)

The private queue lives at `private/annotations/queue/day35-queue.json` with blank
per-sheet templates in `private/annotations/queue/templates/`. Drawings, queue
files and annotations stay under `private/` and are never committed to Git.

## Sample prepared

Eight real floor-plan sheets are queued, split by project family:

| Queue ID | Split | Family | Sheet |
| --- | --- | --- | --- |
| DEV-01 | development | wandsworth_bungalow_a | 01_Bungalow_A_Wandsworth_P1-170.pdf p1 |
| DEV-02 | development | haverhill_bungalow_bc | 01_Bungalow_B_Haverhill_2BB.pdf p1 |
| DEV-03 | development | telford_bungalow_b | 01_Bungalow_B_Telford_BUNGALOW-01.pdf p1 |
| DEV-04 | development | haverhill_bungalow_bc | 01_Bungalow_C_Haverhill_3BB.pdf p1 |
| HELD-01 | evaluation (held out) | telford_bungalow_c | 01_Bungalow_C_Telford_P07-01.pdf p1 |
| HELD-02 | evaluation (held out) | haverhill_twostorey_ab | 02_TwoStorey_A_Haverhill_Hampstead.pdf p1 |
| HELD-03 | evaluation (held out) | stalbans_twostorey | 02_TwoStorey_candidate_StAlbans_CD2.18.pdf p1 |
| HELD-04 | evaluation (held out) | hk_module_grid | 03_Grids_A_HK-BD_MIC_module_plan.pdf p1 |

No family crosses the split. The CMHC scanned book was not selected because its
pages are rated low suitability for detection, and pages 14/16 already have
assistant-labelled similarity boxes. If fewer sheets are ever suitable, record
the smaller sample in the queue file rather than substituting a held-out sheet.

## Prior development exposure

- All four development sheets were used in prior local detector debugging.
- DEV-01, DEV-02, DEV-03 and DEV-04 also appear in local detector prediction
  outputs; DEV-02, DEV-03 and DEV-04 were previously inspected by an assistant
  for `private/annotations/similarity_reference.json` (assistant boxes, **not**
  human ground truth).
- The four held-out sheets have no prior assistant annotation exposure. Do not
  inspect, tune on, or read them until the evaluation protocol is frozen.

## Labelling rules

1. **Blind first.** Label every eligible opening, excluded region and ambiguous
   symbol before viewing any detector, Find Similar or model output. The queue
   templates contain no predictions.
2. **Eligible openings.** Mark every door and window symbol inside the eligible
   floor-plan region with a tight normalised bbox (`[x0, y0, x1, y1]`, unrotated
   page, origin bottom-left) or an opening segment. One box per physical opening
   or window assembly; do not split a door leaf from its swing arc or a window
   assembly into glazing panels.
3. **Exclusions.** Mark schedules, legends, title blocks, elevations, site
   plans and detail callouts as regions with the appropriate `kind` (`excluded`,
   `legend`, `schedule`, `irrelevant`). Do not use exclusions to hide missed
   openings.
4. **Ambiguity.** Set `ambiguous: true` and a short note when a symbol's type or
   extent is genuinely unclear. Ambiguous objects are reported separately and
   never silently treated as confirmed truth.
5. **Confirmation.** `classification_confirmed` becomes true only after a human
   reviewer checks the object. `source` is `manual`. Never mark `source: ai`
   output as confirmed human truth and never auto-confirm model output.
6. **Completion.** A page is `fully_annotated` only when every eligible opening
   has been marked, exclusions are recorded and ambiguous items are noted. A
   **separate reviewer** must check completion before the set is frozen as
   ground truth.
7. **Metrics.** Report raw one-to-one precision, recall, F1, false positives,
   duplicate count, manual edits and time by class and sheet. Exclude the Find
   Similar seed example from both predictions and ground truth. Keep synthetic,
   assistant-labelled and human-verified results separate; without independent
   human labels, report accuracy as **unknown**.
