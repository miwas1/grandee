# Grandee final extraction experiment

Date: 2026-12-18. Scope: optional AI-assisted visual verification and missed-opening
detection layered on the existing deterministic pipeline. **Nothing was deployed, published
or submitted.** The existing detection pipeline, measurement engine, Excel export,
PostgreSQL-compatible schema and manual takeoff are unchanged; the experiment is behind a
disabled-by-default flag (`GRANDEE_ENABLE_AI_REVIEW=1`).

## 1. Recommendation

**Keep the feature flag off by default. Do not enable it for the submission as an accuracy
claim.** On the evidence collected here:

* Deterministic detection and the local spatial grouping are measured; the R1 bedroom region
  still produces **8 door and 31 window proposals**, and the grouping only prepares review
  regions — it does not establish which proposals are physical openings.
* **No live Anthropic evaluation (arms B and C) was executed.** This environment has no
  Anthropic API key configured (`key_present=False`), and paid requests were not authorised.
  A live comparison therefore has no measured accuracy, cost or correction-count result yet.
* The feature is functionally complete and tested end to end with a local mock transport
  (18/18 browser checks) and 19 new backend tests plus the existing detector F tests, including consent, spending limits, caching,
  structured output, coordinate transforms, validation, reviewer decisions, undo and audit.
  It is ready for a controlled live trial once a key and spend authorisation are supplied.

Recommendation for the next step: run the evaluation harness with an authorised key on the
public-domain HABS sample and independently labelled development regions, with explicit
spending limits, before deciding whether to enable the flag. Do not hard-code expected counts
or tune to individual drawings.

## 2. What was implemented

### 2.1 Feature flag, consent and privacy

* `GRANDEE_ENABLE_AI_REVIEW=1` (default `0`). When off, the API returns 404, the AI Review
  tab is hidden and no model client is constructed.
* Project-level consent (`Project.ai_enabled`, already exposed by the API) is required on
  every invocation. Without it the run is refused (409) before any crop or transport call.
  The AI Review tab lets the reviewer grant or revoke consent explicitly.
* Server-owned configuration only: endpoint, model, pricing, cache directory, call cap,
  token cap, timeout and cost cap come from Django settings/environment, never from client
  request options.
* Reuses `benchmarks.detectors.detector_f.ClaudeClient`: bounded concurrency, call/cost
  budget, fail-closed unknown pricing, and cache keyed by model, prompt, image bytes,
  max tokens, response schema and an explicit cache context (drawing SHA-256, sheet id, crop
  bbox, prompt version, group/tile id).
* Crops are stored in private media (`MEDIA_ROOT/ai-review/<run-id>/`), never static files,
  and served through a run-scoped endpoint that rejects traversal.
* `scripts/local-demo.sh` unsets the key and keeps AI flags off; the local workflow stays
  functional when AI is unavailable.

### 2.2 Candidate preparation

* Reuses existing opening detections: either the changes of a chosen analysis run for the
  sheet (excluding dismissed/suppressed changes) or the sheet's existing non-rejected,
  non-duplicate door/window/opening occurrences. Candidate ids are stable (`change:<uuid>`
  or `entity:<uuid>`).
* Groups nearby candidates locally (union-find in page points with an adaptive distance,
  then recursive split of oversized clusters by median centre so each local region has at
  most 8 candidates and a bounded page span).
* Produces, per spatial group, a **clean context crop** and a **numbered candidate overlay**
  (primary candidates coloured and numbered; adjacent context candidates grey and numbered).
  Context expansion includes adjacent candidates, nearby printed labels and supporting wall
  lines (long vector segments) as prompt context.
* Coordinate transforms are preserved and tested: crop pixels ↔ normalised unrotated page
  coordinates, with normalised y bottom-up and crop y top-down.

### 2.3 Spatial grouping hints

Deterministic hints (never conclusions) are attached to each group: possible multiple panes
in one frame, adjacent independent openings, repeated sliding-door components, wall-line-like
elongated boxes, large wardrobe/furniture-like boxes, parallel thin stair-like sequences,
diagonal roof-like orientation, and overlap with long wall lines.

### 2.4 Anthropic visual verification

* Uses the existing Anthropic integration (stdlib Messages client) with official
  structured output (`output_config.format.type = json_schema`) and image input blocks
  (clean + numbered overlay PNGs in one user message).
* Model id is server-configured (`GRANDEE_AI_REVIEW_MODEL`, defaulting to the configured
  reasoning model `claude-opus-5-5`; the configured fast model is `claude-haiku-5-5`).
* The schema requests candidate assessments (candidate id, likely type, false-positive flag,
  proposed physical group, confidence, visual evidence, ambiguity and reasons, recommended
  action) and proposed physical groups (assembly type, likely type, evidence, ambiguity,
  action). No physical dimension fields exist; the prompt forbids inventing dimensions.
* Server-side validation rejects unknown/adjacent candidate ids in assessments, drops
  unknown ids from groups, clamps confidence, normalises enums, records warnings, fills
  missing assessments honestly as `unclear`, and keeps every non-false-positive candidate in
  some proposed group (fallback singleton when the model omits one).
* **No automatic mutation:** a run never creates, verifies, rejects, merges or deletes an
  occurrence. Everything is displayed as a proposal for human confirmation.

### 2.5 Independent missed-entity detection

Optional `omissions` or `both` mode tiles each region into overlapping crops (default 4
tiles, 25% overlap), sends clean crops with the existing candidate boxes listed in the
prompt, and asks only for door/window openings missing from existing detections. Returned
boxes are mapped from crop to page coordinates, checked for bounds/plausible area, rejected
when they match an existing candidate or an already-accepted omission from an overlapping
tile, checked against excluded regions, and validated against local geometry using the same
ink/edge/vector/arc/parallel-line validation as Detector F. Validated omissions are stored
separately as `proposed`; invalid ones are recorded with a rejection reason. Nothing is added
until the reviewer accepts an omission (which creates an **unverified** occurrence).

### 2.6 User interface and audit/undo

* New **AI Review** tab in Analyse Drawings, shown only when the flag is on.
* Shows original candidate count, suggested physical assembly count, likely false positives,
  potential missed openings, estimated API cost before the run (plan), actual calls/cost/time
  after, original-vs-proposed comparison table, spatial groups with clean/overlay crops and
  heuristic hints, proposed groups, candidate classifications and a separate potential
  omissions section.
* Reviewer actions: accept/reject a group (accept merges occurrences into one unverified
  opening; verified occurrences are never absorbed), accept/reject a candidate (accept may
  reclassify without verifying; verified occurrences cannot be rejected), accept/reject a
  missed opening, split a group, merge groups.
* Every decision is an append-only `AIReviewDecision` audit row with its before-result
  snapshot. Entity changes go through the normal entity services/takeoff merge and form one
  project undo group per decision. The latest live decision can be undone from the panel
  (restores the result and entity state; the audit row is kept with `undone` and timestamp).

## 3. Measured results

### 3.1 Environment and commands

Linux (WSL2), Python 3.12.14, Node 24.19.0, Django 5.2.9, django-ninja 1.4.3, openpyxl 3.1.5,
Playwright 1.66.0 bundled Chromium. No Anthropic API key was configured; no paid call was
made. Private inputs and outputs stay under `private/` (git-ignored).

| Check | Result |
| --- | --- |
| Targeted backend tests (analysis + detectors + detector F security) | **146 passed** (including 19 new AI review tests) |
| Full backend suite (`core grids benchmarks similarity analysis`) | **687 tests OK, 9 skipped** in 479.5 s (PostgreSQL-only and LibreOffice-only cases skipped as before) |
| Frontend unit tests | **24 files, 209 tests passed** (10 new AI review tests) |
| Typecheck / lint / production build | pass; lint warnings only (existing class, including new set-state-in-effect warnings in the panel); build 1.28 MB chunk warning unchanged |
| Migrations / system check | `makemigrations --check --dry-run`: no changes; `check`: no issues |
| Browser E2E with local mock Anthropic endpoint (`scripts/ai-review-e2e.mjs`) | **18 passed, 0 failed** (0 console errors, 0 failed API responses) |
| Existing Day 6 control browser regression (`scripts/day6-e2e.mjs --mode control`) | **30 passed, 0 failed**, 1 skipped (LibreOffice not installed); 0 direct script API writes; 91.2 s |
| Offline extraction evaluation (`scripts/eval_ai_review.py`) | R1 ground/first/bedroom and R2 measured (below) |
| Find Similar evaluation (`manage.py evaluate_similarity`) | 8 reference cases measured (below) |

### 3.2 Arm A — deterministic detection, spatial grouping and preflight cost

Commands: `backend/.venv/bin/python scripts/eval_ai_review.py --keys R1-ground,R1-first,R1-bedroom,R2 --mode both --output private/final-extraction/eval.json`.
The detector pipeline is unchanged (A–D, ensemble G, threshold 0.50). Times are one local
run; crop preparation is separate and excludes the model call. Estimated cost is the
preflight estimate for `claude-opus-5-5` at $4/$20 per million input/output tokens, 2000
max output tokens per call, clean+overlay images for verification and one image per
omission tile (4 tiles).

| Region | A doors / windows / unclassified | Detection s | Spatial groups (sizes) | Multi-candidate groups | Planned verify + omission calls | Estimated cost (USD) | Crop prep s |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: |
| R1 ground, vector | 10 / 66 / 0 | 8.84 | 15 (4–8 each) | 15 | 15 + 4 | 0.9723 | 0.90 |
| R1 first, vector | 3 / 11 / 0 | 5.13 | 3 (3, 5, 6) | 3 | 3 + 4 | 0.3314 | 0.38 |
| R1 bedroom subset, vector | 8 / 31 / 0 | 5.53 | 11 (1, 4, 5, 4, 1, 1, 5, 5, 4, 5, 4) | 8 | 11 + 4 | 0.7312 | 0.45 |
| R2 plan, raster | 4 / 9 / 1 | 1.81 | 6 (1, 2, 1, 3, 1, 6) | 3 | 6 + 4 | 0.4360 | 0.63 |

**Budget interaction (important):** the existing defaults are
`GRANDEE_CLAUDE_MAX_CALLS=12` and `GRANDEE_CLAUDE_MAX_COST_USD=0.25`. With the configured
reasoning model, R1 ground, R1 bedroom and R2 exceed one or both defaults. The plan now
warns before running, the UI shows the estimate and limits, and a run stops gracefully with
partial proposals and `stopped_reason`. An operator must raise the server limits (or select
the cheaper configured model via `GRANDEE_AI_REVIEW_MODEL=claude-haiku-5-5`) after
authorising spend.

Heuristic hint counts (a candidate group can have several hints):

| Region | Wall-line-like | Adjacent independent | Multiple panes | Sliding-door components | Stair-like | Large wardrobe/furniture | Diagonal roof-like |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| R1 ground | 7 | 13 | 12 | 8 | 7 | 3 | 0 |
| R1 first | 3 | 1 | 0 | 0 | 3 | 0 | 0 |
| R1 bedroom | 7 | 7 | 4 | 0 | 2 | 1 | 0 |
| R2 | 4 | 1 | 2 | 0 | 1 | 0 | 0 |

### 3.3 R1 bedroom investigation (31 window proposals)

The existing detector produced **8 door and 31 window proposals** in the R1 bedroom subset,
reproducing the reported 31-window figure. There is **no independently verified
opening-level ground truth** for this subset; the earlier visual diagnostic for the wider
bedroom-wing region (6 doors / 6 windows) is a diagnostic, not a verified label, and pier
versus shared-frame decisions need a person. No precision/recall is claimed.

Measured characteristics of the 31 window proposals (page 1684 × 2384 pt):

* 10 are very elongated wall-line-like boxes (aspect ratio ≥ 8; max 33.2).
* 9 more have aspect ratio 3–8; 12 are less elongated.
* Several are narrow vertical strips at the same x (e.g. 7 boxes at x≈0.364 across
  y≈0.724–0.799) and several are thin horizontal bars along walls; the grouping hints flag
  7 wall-line-like candidates, 7 adjacent-independent pairs, 4 possible multi-pane clusters
  and 2 stair-like parallel sequences.
* Local grouping splits the dense field into 11 review crops (8 with more than one
  candidate), so a reviewer/model sees local context instead of one crowded crop. The
  grouping does not itself decide which proposals are true openings or how many physical
  openings exist.

### 3.4 Arms B and C — not executed live

* **B (deterministic + AI verification)** and **C (independent AI omissions)** were not run
  against the Anthropic API: no key is configured in this environment and paid calls were
  not authorised. Therefore there are **no measured live precision, recall, false-positive,
  false-negative, correction-count, latency or cost results** for B or C.
* The full path was exercised with a local mock Messages endpoint: structured-output
  requests (`output_config.format.type=json_schema`), two image blocks per verification
  call, one per omission tile, caching, validation, UI display, decisions, split/merge,
  reject, undo and audit (18/18 browser checks; 25 backend tests). Mock results are plumbing
  evidence only, not accuracy evidence. Backend AI review tests: 19; existing detector F security tests: 7.
* The evaluation harness (`scripts/eval_ai_review.py`) supports optional independently
  verified ground-truth boxes with one-to-one IoU ≥ 0.50 matching per class and reports
  precision/recall per category, false positives/negatives, counts, time and cost. It
  refuses live calls unless both `--live` and `--authorise-paid-calls` are given; live runs
  are intended through the app with project consent so the server flag, key, pricing, cache
  and budget policy apply.

### 3.5 Arm D — human-assisted Find Similar

`manage.py evaluate_similarity` against `private/annotations/similarity_reference.json`
(assistant-labelled, **not QS-verified**; private). Default threshold 0.6, one-to-one
matching at IoU ≥ 0.30; "actions" is the Find Similar workflow count versus marking every
occurrence manually.

| Case | Category | Format | Ground truth | Correct | Incorrect | Missed | Precision | Recall | Actions vs manual |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| haverhill_2bb_single_doors | door | raster | 5 | 5 | 0 | 0 | 1.000 | 1.000 | 4 vs 10 |
| haverhill_3bb_cross_drawing | door | raster | 9 | 7 | 1 | 2 | 0.875 | 0.778 | 9 vs 18 |
| telford_b_two_floors | door | vector | 11 | 9 | 5 | 2 | 0.643 | 0.818 | 13 vs 22 |
| telford_b_any_rotation | door | vector | 11 | 10 | 5 | 1 | 0.667 | 0.909 | 11 vs 22 |
| haverhill_2bb_windows | window | raster | 1 | 1 | 1 | 0 | 0.500 | 1.000 | 5 vs 2 |
| haverhill_2bb_windows_plan_region | window | raster | 1 | 1 | 2 | 0 | 0.333 | 1.000 | 6 vs 2 |
| cmhc_scanned_windows | window | raster | 5 | 4 | 27 | 1 | 0.129 | 0.800 | 33 vs 10 |
| cmhc_scanned_windows_plan_region | window | raster | 5 | 5 | 29 | 0 | 0.147 | 1.000 | 33 vs 10 |

These are engine-level Find Similar results on a small assistant-labelled reference, not a
comparison on one shared ground-truth set with arms A–C; they show the method works well for
repeated single doors on one drawing and poorly for the scanned-window examples. The
reference includes the example seed handling added earlier (the seed is excluded from the
denominator at runtime).

### 3.6 Corrections, processing time and cost

* Manual corrections: not measured for B/C (no live run); deterministic proposals are not
  applied automatically (review-first default from Day 6.5). D reports action counts above.
* Processing time: A detection 1.8–8.8 s per region; crop/group preparation 0.38–0.90 s per
  region; mock E2E run completed in ~0.1 s (local mock, not a model latency measurement).
* API cost: only preflight estimates are measured (section 3.2). No actual spend occurred.
  Cache hits are recorded and reduce cost on repeated identical crops/prompts/models.

## 4. Limitations and risks

* **Unmeasured model accuracy.** The central question — whether visual verification reduces
  false positives and corrections — is unanswered without a live, independently labelled
  evaluation.
* **No verified ground truth.** R1/R2/S1 lack independently boxed full-page opening
  references. R2's reference is assistant-labelled and limited to single doors; the
  R1 bedroom diagnostic is not a label set.
* **Model output is advisory.** The model can misgroup independent openings or accept
  wall/wardrobe/roof candidates. Server validation only checks ids, enums, bounds,
  duplicates and local ink/edge/vector support for omissions; it cannot judge architectural
  intent. Every suggestion stays proposed until a person decides.
* **Heuristic grouping is geometry-only.** It flags suspicious patterns and creates local
  review regions; it is not a physical-opening classifier and does not split or merge
  detections itself.
* **Default budget is tight for the reasoning model.** Preflight estimates exceed the
  existing $0.25/call-12 defaults on larger regions; runs stop gracefully and warn. Raise
  limits deliberately or choose the configured fast model.
* **Structured output availability.** The request uses `output_config.format` with
  `json_schema`; if a configured endpoint/model does not support it, the call fails and the
  run reports the error/warning without changing data. The local mock validates the request
  shape, not the live API.
* **Caching** stores model responses under the configured private cache directory keyed by
  drawing/crop/prompt/model/schema; cached content is still untrusted and re-validated on
  read (validation happens on every run).
* **No PostgreSQL/Windows/LibreOffice re-run in this experiment.** The new model uses
  standard `UUIDField`, `JSONField`, `ForeignKey` and indexes; migrations check clean on
  SQLite and are PostgreSQL-compatible by construction. Existing PostgreSQL/LibreOffice
  evidence stands; not re-executed here.
* **Synchronous request.** A review run executes in the request (like analysis), bounded by
  the call cap, cost cap, per-call timeout and the UI's 120 s client timeout. Large regions
  may stop early on budget or time out on the client; the plan warns about budget before
  running.
* **Scope.** No deployment, publishing or submission was performed; no credentials or
  private drawings were added to Git.

## 5. Regression and release protection

* Existing detector pipeline, measurement engine, Excel export, manual takeoff and
  PostgreSQL-compatible schema were not modified. The only change to existing shared code:
  `detector_f.ClaudeClient` gained optional multi-image / structured-output / cache-context
  parameters (backward-compatible; existing calls unchanged) and current default pricing
  values; visual validation was extracted to a module-level function reused by the new
  module. Existing detector F tests pass (one expected default pricing value updated).
* Full backend suite: **687 tests OK, 9 skipped** in 479.5 s (the full sweep ran before the
  last two small AI-review-only patches; the targeted analysis/detector suite was re-run on
  the final source: **146 passed**, including 19 AI review tests, and the AI review tests were
  also run individually: 19 passed). The 9 skips are the pre-existing PostgreSQL-only and
  LibreOffice-only cases.
* Existing Day 6 control browser workflow re-run on the final UI: **30 passed, 0 failed**,
  1 skipped (LibreOffice not installed), 0 direct script API writes, 91.2 s. The AI Review
  tab is hidden when the flag is off.
* Browser E2E: `scripts/ai-review-e2e.mjs` 18/18 (mock endpoint), covering consent,
  plan/estimate, verification, crops, accept/merge, reject, split, merge, undo, audit and
  omissions mode, with no automatic occurrence changes.
* Frontend unit tests 209 passed; typecheck/lint/build pass.
* The feature remains behind `GRANDEE_ENABLE_AI_REVIEW=1` (off by default); the AI Review tab
  is hidden and endpoints return 404 when off.
