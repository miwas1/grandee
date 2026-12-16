# Find Similar — interactive symbol search and correction (Day 3)

Find Similar lets a QS pick one door, window or other symbol and find its
other occurrences across a region, a sheet, a floor, selected drawings or the
whole project. Every proposed match is reviewed in a gallery before it becomes
a takeoff occurrence. Bulk decisions show their quantity impact first.

Everything runs locally: OpenCV, NumPy, pypdfium2 and pdfminer. There are no
model calls, no network access and no training. Feedback is stored per
project and used only at query time.

---

## 1. Workflow

1. **Select a symbol** (panel section 1). Open **Find similar** in the viewer
   toolbar, then choose the example in one of these ways:
   - **Draw box** (`B`): drag a box around the symbol.
   - **Pick marker** (`P`): click an existing door or window marker. Grandee
     suggests a boundary from a detector candidate, then from connected
     strokes, then a default box.
   - **Detected symbol**: click a candidate from the active detector run, or use
     **Find similar** on a candidate in the Detector lab.
   - **Reuse template**: pick a saved template.

   Then adjust the boundary: drag the box or its corners, use the arrow keys to
   nudge it, and `Shift`+arrows to resize it. Set the category (door, window or
   other symbol), an optional type reference (for example D01) and an optional
   bill row.
2. **Choose a scope** (section 2): drawing region, this sheet, a floor, the
   selected drawings or the entire project. Then choose the rotation (as drawn,
   90° steps, or any angle in 15° steps), mirrored poses, the scale variation
   (none, ±10% or ±25%) and whether to exclude occurrences that are already
   confirmed. **Find similar** starts the search, and a progress bar shows
   sheet *n* of *N*. **Cancel** keeps the results found so far, and **Resume**
   continues an interrupted search.
3. **Review** (section 3): a thumbnail gallery. Each card shows:
   - the cropped symbol with its boundary;
   - the drawing number and title, and the floor;
   - the grid reference;
   - the similarity score;
   - the transform (rotation, mirrored, scale);
   - the existing classification and bill row, or the proposed ones;
   - flags such as "same tag nearby", "different type tag nearby" and
     "resembles a rejected example".

   The threshold slider only filters what is shown; it never re-runs the
   search. Use the filters to switch between to review, accepted, rejected and
   all, and to limit the gallery to this sheet. Actions:
   - accept or reject one match;
   - accept selected, reject selected or accept visible;
   - view on drawing, which opens the sheet and zooms to the match;
   - change the classification or the bill row;
   - reopen (undo) a decision.

   Bulk decisions, and any decision that changes the bill, first open a
   **quantity impact** dialog. It shows each affected bill row's quantity
   before and after, the change in amount, any override in place, and whether
   the row's verification will be cleared. These figures are recomputed on the
   server.

   Keyboard: arrows move between cards, `Space` selects, `A` accepts, `R`
   rejects, `Enter` or `V` shows the match on the drawing, and `Esc` cancels
   the current tool or clears focus.
4. **Refine** (section 4): add more positive examples, by drawing them or with
   **Use as example** on a card. Mark recurring false matches as negative
   examples, either while rejecting or with **Recurring false match**. Then
   **Search with feedback**. Searching again reuses the cached proposals for
   unchanged examples, so only verification runs.
5. **Automatic suggestion**: selecting a door, window or other marker shows a
   quiet "Find similar D01 doors — this drawing / whole project" action in
   the inspector. It opens the panel already seeded with that marker. Nothing
   is added until the matches have been reviewed.

---

## 2. Matching engine (`backend/similarity/engine/`)

### Templates (`features.py`)

Every example is stored with its source sheet, box and source reference:
rectangle, existing occurrence, detector candidate (`run:candidate`) or search
result. Its descriptors are stored too:

| Descriptor | Contents |
| --- | --- |
| Raster crop | Stroke-map crop at the template resolution, plus a raw-ink crop that includes solid fill. |
| Vector geometry | Points sampled along PDF lines, Béziers and circles in a symbol frame (centred, scaled by the box diagonal); line/curve counts and line relations. |
| Relative arrangement | Rotation- and mirror-invariant ring and quadrant ink distribution, sorted orientation spread, aspect, density, parallel/perpendicular/junction ratios and curvature. |
| Local descriptors | ORB keypoints and binary descriptors of the crop. |
| Supporting text | Door/window tags near the symbol (`D01`, `W03`, `FD1`, `DR-01`). |

The **stroke map** is what makes raster matching work on architectural
sheets. Without it, solid wall poche dominates any correlation: in the first
prototype every wall scored above 0.9 against a door. The map keeps two
things:

- thin strokes: ink minus a roughly 2 pt morphological opening, contrast
  normalised so a grey swing arc and a black frame count alike while light
  furniture hatching drops out;
- a one-pixel edge for solid fills.

Inside a template, long straight runs such as wall faces are down-weighted to
0.3 by **saliency weighting**, so arcs and leaves dominate. A template made
almost entirely of long lines, such as a window, keeps uniform weights.

**Elongated symbols** (aspect below 0.4, for example windows) are matched with
context: the crop is extended by 12% of the long side so the solid wall ends
either side become part of the template. The resolution is also chosen so the
short side is at least 16 px. Without this, a window box was a 9 px strip of
parallel lines that matched every wall, and window precision collapsed.

### Two-stage search (`search.py`)

1. **Proposals** (expensive; cached per example, page and proposal options).
   - Normalised cross-correlation runs on a downsampled stroke map, with the
     template about 24 px long, for each rotation and mirror variant.
     Duplicate variants of symmetric symbols are dropped, and flat or
     implausible windows are masked.
   - Peaks are merged across variants with vectorised greedy suppression.
   - Each survivor is re-located at full resolution: every pose that was
     competitive at coarse resolution is re-tested at its own best coarse
     scale, then the two strongest poses get a scale sweep.
2. **Verification** (cheap; re-run whenever examples change). Each candidate
   is compared with every positive and negative example. For each example the
   best-scale pose is found for every distinct rotation/mirror pose, and the
   pose is chosen by fused score, because nearly symmetric doors fool
   correlation alone. The components are:

   | Component | Weight | Meaning |
   | --- | ---: | --- |
   | contour | 0.36 | Saliency-weighted symmetric chamfer coverage (recall × precision F1) of template and candidate strokes. |
   | raster | 0.30 | Correlation after applying the template's attenuation to both sides, so an identical symbol scores 1.0. |
   | vector | 0.22 | Point coverage of PDF geometry in the matched pose, with one alignment step (vector pages only). |
   | ink | 0.06–0.45 | Raw-ink (fill pattern) correlation. The weight grows with the example's solid-fill share, so it matters for windows in poche walls. |
   | arrangement | 0.07 | Invariant layout similarity. |
   | keypoints | 0.05 | Share of ORB descriptors with a distinctive match (ratio test). |
   | text | ± | Same tag: +0.06. Different tag of the same family (D02 against D01): ×0.75, flagged. |

   A candidate's score is its best match to any positive example (nearest
   exemplar). If it is closer to a negative example than to every positive
   one, minus a margin, it is penalised and flagged. Negative examples are
   text-adjusted against their own tags, so rejecting a D02 does not suppress
   D01s that are drawn identically.

Scores are heuristic similarities, not probabilities. Every candidate at or
above 0.40 is stored, up to 150 per sheet. The default display threshold is
0.60.

### Speed and caching

- **Rendered pages**: cached in memory (LRU, byte-bounded) and on disk as
  greyscale PNG under `MEDIA_ROOT/similarity-cache/`. This is private media,
  never static files.
- **Vector primitives**: extracted with pdfminer, cached as numpy archives
  with no pickles. A pdfium path-count check skips extraction on scanned pages.
- **Stage-1 proposals**: stored in `ProposalCache`, keyed by the example
  descriptor hash, document hash, page, proposal options, region and engine
  version. Changing the display threshold, the store floor, text or vector use,
  or adding a negative example never recomputes proposals. Adding a positive
  example computes proposals for that example only.
- Searches are stepped by the browser: each `advance` call processes sheets
  until about 3 s have passed. This gives live progress and simple
  cancellation without Redis, Celery or threads.

---

## 3. Data, identity and duplicate protection (`backend/similarity/`)

| Model | Role |
| --- | --- |
| `SymbolTemplate` | Project, name, category, optional type reference (`EntityType`) and bill row, template DPI, version. A template is a classification aid, never an occurrence. |
| `SymbolExample` | A positive or negative example: sheet, box, source kind and reference, descriptors and descriptor hash. |
| `SimilaritySearch` | Scope, parameters, options, ordered sheet queue, progress, per-sheet errors, timings and cache statistics. |
| `ProposalCache` | Stage-1 proposals per example and sheet. |
| `SimilarityMatch` | Box, pose, score, components, flags, tags, kind (new / existing / confirmed / previously rejected / template example), status, the existing entity it overlaps, the resulting entity, and the proposed classification and bill row. |
| `MatchDecision` | Append-only history of accepted, merged, rejected and reset decisions. It keeps the entity id even after deletion and survives search deletion. |
| `SimilaritySettings` | Per-project training consent, off by default. |

`core.Entity` gains a `bbox` field: an optional symbol boundary, normalised
against the unrotated page. It is written by accepted matches, included in
history snapshots so it survives undo and redo, and returned by the entity API.

**Stable occurrence identifier.** The `Entity` UUID is the physical
occurrence. Accepting a match either creates a new entity (source `detected`,
verification `verified`, confidence equal to the score, the box stored) or
links the match to the entity that already covers that symbol. The existing
entity is found by boundary overlap, or by its marker point falling inside the
box enlarged by 10%.

**Duplicate protection.**

- **Within a search**: suppression across variants, examples and scales.
- **Within a decision batch**: overlapping matches collapse onto one new
  occurrence.
- **Against existing occurrences**: a match becomes a *merge*. It confirms the
  occurrence and only fills an empty bill link, unless a classification or bill
  row is chosen explicitly.
- **Across repeated searches and overlapping templates**: earlier acceptances
  are existing occurrences, so the same physical door never gets a second
  entity.

**Repeat suppression.** A location rejected earlier for the same template
comes back pre-rejected ("rejected before"), and it can be reopened.

**Preview equals apply.** `plan_decisions` computes the exact operations
(create, merge, duplicate, reject, reset, skip) and the bill-row impacts using
`Decimal`. `apply_decisions` executes that same plan in one transaction
through the existing entity service, so history, undo and verification
invalidation all behave as they do for manual edits. Undoing an accepted match
deletes only the entity that the match itself created, and the deletion is
recorded in history so it can be undone.

**Privacy and permission.** Examples and decisions belong to one project and
are used only for that project's searches. The export endpoint for model
training (`/projects/{id}/similarity-feedback/export`) returns **403** unless
training permission has been enabled explicitly in the panel. That switch is
off by default and records when it was changed.

### API

| Method and path | Purpose |
| --- | --- |
| `GET/POST /projects/{id}/symbol-templates` | List templates; create one from a rectangle, an entity, a detector candidate or a match. |
| `GET/PATCH/DELETE /symbol-templates/{id}` | Read, rename, reclassify or delete a template. Occurrences are never deleted with it. |
| `POST /symbol-templates/{id}/examples`, `DELETE /symbol-examples/{id}` | Add or remove positive and negative examples. Removing the last positive example is refused. |
| `GET /symbol-examples/{id}/crop.png`, `GET /similarity-matches/{id}/crop.png` | Thumbnails. |
| `POST /sheets/{id}/symbol-boundary` | Suggest a boundary around a marker point. |
| `POST /symbol-templates/{id}/searches` | Start a search (scope, parameters, options). |
| `GET /similarity-searches/{id}[?min_score=]`, `POST …/advance`, `POST …/cancel`, `DELETE` | Progress and results; step, cancel or delete a search. |
| `POST /similarity-searches/{id}/decisions` | `accept`, `reject` or `reset` with `preview: true` (plan only) or `false` (apply); optional `entity_type_id`, `boq_item_id` and `learn`. |
| `PATCH /similarity-matches/{id}` | Change a match's classification or bill row. If the match is already accepted, the occurrence is updated too. |
| `GET /projects/{id}/match-decisions` | Decision history. |
| `GET/PATCH /projects/{id}/similarity-settings`, `GET …/similarity-feedback/export` | Feedback counts and training permission; consent-gated export. |

Frontend files: `components/SimilarityPanel.tsx`,
`components/SimilarityOverlay.tsx`, `hooks/useSimilarityWorkspace.ts` and
`lib/similarity.ts`. The panel is wired into `DrawingViewer`, `CanvasStage`,
`ViewerToolbar`, `EntityInspector` (the suggestion) and `DetectorPanel` (Find
similar on a candidate).

---

## 4. Testing on real drawings

### Method

- `manage.py evaluate_similarity` runs the engine on the private PDFs and
  compares the results with `private/annotations/similarity_reference.json`.
  Matching is one-to-one, and a match counts when its box IoU with a reference
  box is at least 0.3, or when its centre lies inside the reference box.
- **The reference boxes were labelled by the assistant (Claude) by visual
  inspection of 120–250 DPI renders. A QS has not verified them.** Where a box
  could not be read from the renders, it was taken from the visually confirmed
  matching candidate.
- **What counts as the same type.** Only symbols of the same type as the
  example are ground truth. Double and French door leaves, double cupboard
  leaves, and windows more than about 25% wider or narrower than the example
  count as different types, so matching them is an **incorrect** match.
- **User actions** for the Find Similar workflow are counted as: select (1),
  search (1), accept visible plus confirm (2), one per incorrect match to
  reject it, and two per missed occurrence to place and link it. The manual
  baseline is two actions per occurrence: place the marker and link it.
- **Duplicate occurrences** are measured two ways:
  - within one search;
  - after a repeated search with an overlapping second template, where every
    visible match from both runs is accepted, once with the service's
    duplicate rule and once without it.
- **Timings** are wall-clock on the WSL development machine. Page renders and
  vector extraction were served from the disk cache in this run; their cold
  costs are listed separately below.
- **Development and evaluation files.** Haverhill 2BB/3BB and Telford B
  belong to the development family. The CMHC scanned book belongs to the
  evaluation family, but the window context fix was made after seeing window
  results on 2BB **and** CMHC, so CMHC is **not** a clean held-out result.

### Results at the default threshold (0.60)

| Case | Format | Reference | Correct | Incorrect | Missed | Precision | Recall | Duplicates | Actions (manual) | Search time (cached proposals) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| Haverhill 2BB single doors, same sheet | raster | 6 | 6 | 0 | 0 | 1.00 | 1.00 | 0 | 4 (12) | 1.0 s (0.6 s) |
| Haverhill 3BB, example from 2BB (other drawing) | raster | 9 | 7 | 1 | 2 | 0.88 | 0.78 | 0 | 9 (18) | 1.2 s (0.8 s) |
| Telford B, ground and first floor on one sheet | vector | 12 | 10 | 5 | 2 | 0.67 | 0.83 | 0 | 13 (24) | 6.3 s (4.8 s) |
| Telford B, any rotation (15° steps) | vector | 12 | 11 | 5 | 1 | 0.69 | 0.92 | 0 | 11 (24) | 23.2 s (12.3 s) |
| Haverhill 2BB windows, whole sheet | raster | 2 | 2 | 1 | 0 | 0.67 | 1.00 | 0 | 5 (4) | 2.5 s (0.8 s) |
| Haverhill 2BB windows, plan region | raster | 2 | 2 | 2 | 0 | 0.50 | 1.00 | 0 | 6 (4) | 1.9 s (0.7 s) |
| CMHC scanned windows, pages 14 and 16 | scanned | 6 | 5 | 27 | 1 | 0.16 | 0.83 | 0 | 33 (12) | 4.9 s (1.6 s) |
| CMHC scanned windows, plan regions | scanned | 6 | 6 | 29 | 0 | 0.17 | 1.00 | 0 | 33 (12) | 4.3 s (1.5 s) |

**Variants (doors, default threshold).**

- Mirrored doors: 2 of 2 found on 2BB, 6 of 6 on Telford B, 4 of 5 on 3BB.
- Rotated doors (90° multiples): 2 of 2 on 2BB, 6 of 6 on Telford B, 5 of 6
  on 3BB.
- Doors on other floors: the Telford B first floor found 2 of 3; its
  bathroom door in a thin partition was missed.
- Another drawing of the same development (3BB): 7 of 9.
- The door on a 45° wall: missed with 90° steps (0.58), found with any-angle
  rotation, at about 3.7× the search time.
- Nearby symbols: the two adjacent bedroom doors on 2BB were found as two
  separate matches.

**Missed and incorrect matches, by cause.**

- **3BB**: the two missed doors are narrow store-cupboard doors scoring 0.58.
  The incorrect match is a French-door leaf at 0.60. At a threshold of 0.55,
  3BB gets 9 of 9 correct with 3 incorrect.
- **Telford B**: the incorrect matches are two double-door leaves into the
  lounge, two partial boxes straddling neighbouring doors, and one title-block
  mark. At a threshold of 0.80 Telford B has 10 correct, 0 incorrect and 2
  missed.
- **Scanned windows**: recall is fine, but the plain wall segments of a 1978
  scan look too much like thin window frames, so precision is poor. The best
  trade-off on this case is a threshold of 0.70, with 4 correct, 3 incorrect
  and 2 missed. Adding negative examples is the intended correction here; its
  effect on these pages has not been measured.

**Duplicates.**

| Case | Within a search | Repeated search, with protection | Repeated search, without protection |
| --- | ---: | --- | --- |
| Haverhill 2BB (bedroom 2 door as the second template) | 0 | 7 occurrences, 0 duplicates | 13 occurrences, 6 duplicates |
| Telford B (second utility-style door as the second template) | 0 | 15 occurrences, 0 duplicates | 29 occurrences, 10 duplicates |

**User actions.**

- Doors: Find Similar needed 4–13 actions against 12–24 for manual marking, a
  reduction of 46–67%.
- Windows on the clean raster sheet: about the same as manual, because there
  are only two windows of that type.
- Scanned windows: worse than manual (33 against 12) at the default threshold.

**Cold costs** not included in the table above:

- first render of a page: about 1–2 s (A1, 110–120 DPI);
- first vector extraction of a dense A1 vector sheet (Telford B): about
  15–20 s;
- extraction on scanned pages: skipped by the path-count check.

Both are cached on disk afterwards. A display-threshold change costs no
server work. In the browser, a project-wide search over three sheets took
13.4 s, with two sheets served from cache.

### Automated tests

- **Engine** (`similarity/tests/test_engine.py`, 19 tests). Synthetic two-page
  plans with exact ground truth cover:
  - repeated, rotated (all four quarters), mirrored and 1.1× doors;
  - doors on a second floor;
  - windows and leaf-only distractors staying below the threshold;
  - an adjacent pair of doors kept separate;
  - no duplicate matches per symbol;
  - D02 tag flagging;
  - "as drawn" rotation missing rotated doors;
  - negative examples, with and without tags;
  - second positive examples and region restriction;
  - validation of tiny, blank and off-page boxes, options, the proposal-cache
    key and resolution mismatch;
  - vector transforms and the saliency rules.
- **Services and API** (`similarity/tests/test_api.py`, 18 tests):
  - template descriptors and thumbnails;
  - project-scope progress, floors and sheet labels;
  - proposal caching on repeated searches, with recomputation only when
    proposal options change;
  - threshold as a read filter;
  - preview equals apply with `Decimal` quantity and amount impact;
  - created entities with boundaries, bill links and history;
  - repeated searches and overlapping templates creating no duplicates;
  - batch-duplicate collapse;
  - existing manual markers merged and not duplicated;
  - exclude-confirmed;
  - reject-and-learn with repeat suppression;
  - reset with undo restoring the boundary;
  - classification and bill-row changes;
  - region, floor and drawing scopes;
  - cancel and invalid requests;
  - a missing PDF reported per sheet;
  - templates from markers and detector candidates;
  - boundary suggestion;
  - examples from rectangles, with dedupe;
  - project isolation and the consent gate.
- **Frontend** (`src/lib/similarity.test.ts`, 14 tests): visible filtering and
  counts, sorting, boundary drag/move/nudge/clamp rules, gallery keyboard
  navigation, and formatting of scores, money and plan summaries.
- **In the browser**: a headless Chromium run against a scratch database with
  three real drawings exercised the following, with no console errors:
  - drawing a box;
  - linking a bill row;
  - a project scope search with live progress;
  - the gallery;
  - the accept-visible preview (8 new occurrences, D.1 0 → 8, +NGN
    1,480,000.00);
  - applying it, with the bill updated and markers placed;
  - re-searching with confirmed occurrences hidden and proposals cached;
  - View on drawing switching sheets and zooming;
  - keyboard selection in the gallery.

---

## 5. Limitations and next steps

- **Scanned windows** (thin frames in noisy walls) give poor precision. The
  next steps are a wall-continuity check (solid wall on both sides of the
  opening), using plan regions from the dataset manifest automatically, and
  measuring how negative examples change the numbers.
- **Doors in thin partitions**, and doors whose jambs differ from the example,
  can be missed. Adding a second positive example is the in-product fix.
  Automatic exemplar suggestions from rejected or missed corrections are not
  implemented.
- **Any-angle rotation** finds diagonal-wall doors but costs about 3.7× the
  search time. Rotations snapped to dominant wall angles (from the Day 2 grid
  families) would be cheaper.
- **Different drawing scales.** The template resolution is fixed per template
  in points, so a set mixing 1:50 and 1:100 drawings needs the ±25% range or a
  second example drawn at the other scale.
- **Partial boxes.** Matches straddling two adjacent real symbols ("partial
  boxes") still occur at 0.6–0.7 on dense vector sheets.
- **Unverified references.** The reference annotations are assistant-labelled
  and few: 27 doors and 8 windows, with only one clean held-out family (CMHC),
  and that was not untouched. A QS should label references in the Benchmark
  panel before these figures are relied on.
- **Search execution needs the panel open.** Searches advance only while the
  panel drives them, though they can be resumed. There is no background
  worker.
