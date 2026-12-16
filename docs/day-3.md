# Day 3 — dataset discovery and benchmark infrastructure

Day 3 prepares Grandee for automated door and window extraction without
claiming detector performance. It delivers:

- dataset discovery over every PDF in `private/` (manifest, classification,
  plan regions, scale/tag/schedule/grid evidence, suitability and a
  family-safe split);
- local visual inspection assets under git-ignored `private/rendered/`
  (page previews, contact sheets, plan-region crops);
- versioned ground-truth annotation models, API and viewer UI, with JSON
  export/import and version comparison;
- a pure-Python benchmark engine with one-to-one matching, duplicate
  detection and grouped metrics;
- `docs/detection-strategy.md` and `docs/benchmark-methodology.md`.

**No production entity detector was started. No reference annotations have
been completed and no benchmark numbers are reported.** The manifest currently
marks every page `unannotated`. No runtime AI calls were made and no private
PDF content left the machine.

Confidential outputs live in git-ignored directories:

- `private/analysis/dataset_manifest.json` and `dataset_summary.md`
- `private/rendered/pages/`, `contact_sheets/`, `crops/`
- `private/annotations/` (exported reference JSON, when created)
- `private/benchmarks/` (evaluation reports, when created)

Regenerate the manifest and derivatives with:

```bash
cd backend
.venv/bin/python manage.py inspect_dataset --force
```

---

## 1. Actual dataset characteristics

There are **13 PDFs, 77 pages, 10,295,780 bytes**. Filenames were not trusted:
contents were determined by extraction and rendering.

| File | Pages | Page size (pt) / rotation | Format | Text | Vector segments | Curves / circles | Embedded images | Scale | Drawing types | Split |
| --- | ---: | --- | --- | ---: | ---: | --- | --- | --- | --- | --- |
| 01_Bungalow_A_Wandsworth_P1-170.pdf | 1 | 1684×2384, /Rotate 90 | vector | 85 | 7,134 | 17 curves, 1 circle | 0 (0%) | 1:100 @A1 | floor_plan (site plan with house core) | development |
| 01_Bungalow_B_Haverhill_2BB.pdf | 1 | 1191×842, 0° | raster | 0 | 0 (raster: 4,089) | 0 / 33 raster | 1 (100%) | none extractable (scale bar in pixels) | floor_plan | development |
| 01_Bungalow_B_Telford_BUNGALOW-01.pdf | 1 | 1684×2384, /Rotate 270 | vector | 55 | 35,395 | 1,039 curves, 25 circles | 0 (0%) | 1:100 @A1 | floor_plan, elevation | development |
| 01_Bungalow_C_Haverhill_3BB.pdf | 1 | 1191×842, 0° | raster | 0 | 0 (raster: 4,187) | 0 / 28 raster | 1 (100%) | none extractable | floor_plan | development |
| 01_Bungalow_C_Telford_P07-01.pdf | 1 | 1191×842, 0° | vector | 132 | 3,368 | 220 curves, 9 circles | 0 (0%) | 1:100 @A3 | floor_plan, elevation, materials schedule | evaluation |
| 02_TwoStorey_A_Haverhill_Hampstead.pdf | 1 | 1191×842, 0° | raster | 0 | 0 (raster: 2,879) | 0 / 16 raster | 1 (100%) | none extractable | floor_plan (two plans) | evaluation |
| 02_TwoStorey_B_Haverhill_Cambridge.pdf | 1 | 1191×842, 0° | raster | 0 | 0 (raster: 4,764) | 0 / 36 raster | 1 (100%) | none extractable | floor_plan (two plans) | evaluation |
| 02_TwoStorey_candidate_StAlbans_CD2.18.pdf | 1 | 1684×2384, /Rotate 90 | hybrid | 112 | 2,894 | 80 curves, 41 circles | 21 (100%) | 1:100 @A1 | floor_plan, elevation | evaluation |
| 03_Grids_A_HK-BD_MIC_module_plan.pdf | 1 | 1684×2384, /Rotate 270 | vector | 458 | 22,613 | 561 curves, 558 circles | 1 (0.3%) | 1:50 @A1 | floor_plan (three plans) | evaluation |
| 05_DoorWindowSchedule_A_NSW_PAN-386179.pdf | 1 | 1191×842, 0° | vector | 230 | 1,192 | 16 curves, 3 circles | 2 (0.9%) | "As noted" | schedule, legend, elevation, section | development |
| 05_DoorWindowSchedule_B_NSW_Yagoona.pdf | 1 | 2384×1684, 0° | vector | 286 | 972 | 62 curves, 3 circles | 2 (3.1%) | "As shown" | schedule, legend, section | development |
| 05_DoorWindowSchedule_C_NSW_PPSSWC-224.pdf | 1 | 2384×1684, 0° | vector | 394 | 3,747 | 12 curves, 0 circles | 1 (1.1%) | A2/1:1 | schedule, elevation | evaluation |
| 06_Scanned_A_CMHC_Modest_House_Designs_1978_metric.pdf | 65 | 612×792, 0° | raster (46 pages raster, 19 hybrid by Day 2 rule) | 0–242 per page (OCR layer) | 0–311 per page | 0 / 0–24 raster | 1 per page (100%) | OCR noise ("1:1111") | 25 floor_plan, 3 legend, 25 design_page, 8 document_text, 2 document_page, 2 cover | evaluation |

Document-level format counts: **7 vector, 5 raster (including the scanned
book), 1 hybrid**.

### Page-level details worth noting

- **Scanned book (65 pages).** The 25 floor-plan pages are 14, 16, 18, 20, 22,
  24, 26, 28, 30, 32, 34, 36, 38, 40, 43, 45, 47, 49, 51, 53, 55, 57, 59, 61,
  63. They alternate with 25 design-description pages that contain a
  photograph/elevation and a small site-plan diagram (not a floor plan). Pages
  8–10 are the symbol/room legend; pages 12 and 41 are blue part-title/contents
  pages; pages 1 and 65 are covers. The OCR text layer exists on most pages but
  is noisy and missing on some (e.g. pages 1 and 65).
- **Plan regions.** Vector pages yield room-label cores:
  - Wandsworth: site-plan region plus one floor-plan core (building only);
  - Telford B: two floor-plan cores (ground and first floor) inside a sheet
    with elevations and title block;
  - Telford C: one floor-plan core on the left of the sheet, with elevations
    and a materials schedule on the same page;
  - Hong Kong module plan: three floor-plan cores (two upper plans and one
    lower plan);
  - StAlbans: two floor-plan cores in the plan column beside elevations and a
    materials key.
  Raster pages have no text layer, so regions come from raster line work plus
  a greyscale wall-thickness hint:
  - Haverhill 2BB: floor-plan region isolated from elevation regions;
  - Haverhill 3BB: floor-plan region isolated from three elevation regions;
  - Hampstead and Cambridge: two floor-plan regions each (ground and first
    floor), with elevation strips excluded.
  The 25 scanned plan pages each yield one or two plan regions (two for
  two-storey pages such as 61 and 63).
- **Schedules.** The three NSW sheets are door/window schedules: A has
  D00–D07/W01–W05, B has D01–D10/D12 and W01–W21, C has D01–D05 and
  W01–W10. Telford C has a materials schedule only. No door/window schedule
  was found in the scanned book (its legend pages define symbols, not
  quantities).
- **Door/window tags.** Only the schedule sheets have reliable tags. Plans
  mostly have room names/numbers; the Hong Kong page's four `D…` matches
  (`D01`, `D02`, `D04`, `D600`) are not trusted as opening tags without
  review. The scanned book's two `D…` matches are OCR noise.
- **Existing grid information.** Day 2 grid detection was run on floor-plan
  pages with OCR disabled at 120 DPI:
  - Hong Kong module plan: 66 candidate axes in 10 systems, 9 accepted, 57
    uncertain; labels include dimension values (`384`, `140`, `170`, …) from
    the many bubbles — the detector is confusing dimension bubbles with grid
    labels.
  - Telford C: 2 uncertain axes, label `3`, despite visible numbered/lettered
    bubbles around the plan (the sheet has few drawn grid lines crossing the
    plan).
  - StAlbans: 21 axes in 16 systems, 6 accepted, with material key letters
    (`A`, `B`, `K`, `L`, `O`, `I`, `C`, `D`) mistaken for grid labels.
  - Wandsworth and Telford B: 0 axes. Haverhill raster pages produced 0–14
    uncertain axes with no labels (mostly wall/dimension lines).
  - Scanned book plan pages: 0–16 candidate axes per page, 0–1 accepted; OCR
    is disabled and there is no Tesseract binary, so labels are unread.
  These are Day 2 grid limitations, not door/window detector results.

---

## 2. Architectural symbol patterns discovered

Full detail and examples are in `docs/detection-strategy.md`; the main
observations from the rendered crops are:

- **Vector plans** draw walls as paired parallel lines or thick filled
  outlines; windows as a wall gap containing 2–4 parallel frame lines with end
  caps; doors as a wall gap with a leaf line and a quarter-circle swing arc
  (paired arcs for double doors). Telford C includes a Window Opening Key
  distinguishing opening and dummy casements.
- **Clean raster plans** (Haverhill family) show thick black wall poche with
  white openings. Doors have clear leaf + swing arc symbols; windows have
  parallel lines inside the wall break. Bay windows repeat the convention on
  angled wall segments. Room names and dimensions are embedded in the raster
  and are not extractable as text.
- **Scanned book plans** use simpler symbols: many doors are a gap plus a
  perpendicular/diagonal leaf line with **no swing arc**; windows are gaps
  with thin parallel lines. The book's own legend (page 10) defines folding,
  hinged, patio, pocket sliding and accordion doors, and the window symbol.
  Walls are thick black bands; dimensions are printed around rooms; there are
  no door/window IDs.
- **Schedule sheets** contain symbol elevations and plan symbols in table
  cells alongside tags, dimensions and quantities. They are not spatial floor
  plans and must be excluded from spatial detection scoring.
- **False-positive traps** observed: grid/dimension/room-number circles,
  furniture and fixture curves (baths, toilets, sinks, stairs), trees and cars
  on the Wandsworth site plan, material-key letters that look like grid
  labels, elevation ground bands that look like thick walls, and small
  site-plan diagrams on the scanned design-description pages.

Representative local derivatives were generated under `private/rendered/`
(25 representative page previews, 13 contact sheets, 70 plan-region crops and
an overview contact sheet). No private image is committed to Git.

---

## 3. Which files are suitable for each detection task

Ratings come from the manifest (`suitability`), based on format, plan-region
availability, symbol evidence and scan quality. They are engineering
judgements, not measured performance.

| Task | Development | Evaluation |
| --- | --- | --- |
| Vector door detection | Telford B (high: 1,039 curves, two plans); Wandsworth (medium: site-plan core, 17 curves) | Telford C (high: 220 curves, one plan); Hong Kong module plan (high: three plans, 561 curves, but dense dimensions) |
| Vector window detection | Telford B (high); Wandsworth (high) | Telford C (high); Hong Kong module plan (high) |
| Raster door/window detection | Haverhill 2BB and 3BB (medium each; clean single-page raster, one plan each) | Hampstead and Cambridge (medium each; two plans per page); StAlbans hybrid (medium) |
| Scanned detection | — | CMHC book, 25 plan pages (low: low resolution, scan noise, simplified/no-arc doors, no tags) |
| Schedule interpretation | NSW Padstow and Yagoona (high) | NSW Liverpool (high) |
| Grid detection | Day 2 detector on vector plans; no new grid work this day | Hong Kong plan (explicit grid bubbles but detector over-proposes); Telford C (bubbles, few lines) |

Not suitable for spatial door/window detection: all three schedule sheets
(their plan regions are tables, excluded) and all non-floor-plan scanned book
pages (covers, legends, design pages, contents).

---

## 4. Recommended detection algorithms

The full recommendation is in `docs/detection-strategy.md`. In order:

1. **Eligibility and regions first** — use manifest plan cores/regions and
   reviewer annotation regions; exclude title blocks, elevations, legends,
   schedules and site context.
2. **Wall/opening graph** — vector: pair wall faces from segments, merge
   collinear runs, find gaps; raster: render 200–300 DPI, remove blue scan
   tint, threshold, build thick-wall mask, find wall gaps.
3. **Windows first** — 2–4 parallel lines spanning a wall gap with end caps
   (vector); parallel-line groups aligned to the wall inside a gap (raster).
   Treat dashed/dummy casement variants as subtypes.
4. **Doors second** — vector: wall gap + leaf line + quarter-circle arc
   (curves or polyline), double-door pairs, sliding/pocket variants; raster:
   gap + arc/leaf detection; scanned book: add a no-arc leaf model and the
   book's legend conventions.
5. **Post-processing** — non-maximum suppression/one-to-one deduplication,
   confidence, supporting geometry, review routing, no auto-BOQ linkage.
6. **Schedule interpretation later** — parse the three NSW schedules into
   typed rows and use them to cross-check counts, not as spatial occurrences.

Scale/measurement is not required for counts or boxes. The raster-only
Haverhill sheets have no extractable scale text, and the scanned book's OCR
ratios are noise, so physical opening sizes should not be inferred from these
sheets without reviewer-entered scale.

---

## 5. Proposed development and evaluation split

Split by **project/drawing family**, never by page. Near-identical drawings or
revisions of the same project stay together.

- **Development (5 families):**
  - `wandsworth_bungalow_a` — Wandsworth site-plan bungalow;
  - `haverhill_bungalow_bc` — Haverhill 2BB and 3BB (same Parcel A7 project,
    near-identical layouts; kept together);
  - `telford_bungalow_b` — Telford BUNGALOW-01 (Tessant House);
  - `nsw_schedule_padstow` — NSW Padstow schedule;
  - `nsw_schedule_yagoona` — NSW Yagoona schedule.
- **Evaluation / held out (6 families):**
  - `telford_bungalow_c` — Telford P07-01 (Snedshill Phase 2; distinct project
    from BUNGALOW-01);
  - `haverhill_twostorey_ab` — Haverhill Hampstead and Cambridge (same Parcel
    A7 project; kept together);
  - `stalbans_twostorey` — StAlbans CD2.18 hybrid;
  - `hk_module_grid` — Hong Kong modular housing grid plan;
  - `nsw_schedule_liverpool` — NSW Liverpool schedule;
  - `cmhc_scanned_book` — the entire 65-page scanned book (all 25 plan pages
    and related pages stay in one split).

No family appears in both splits; the manifest lists `unassigned: []`.
Evaluation covers vector, clean raster, hybrid, scanned, grid-heavy and
schedule formats. Algorithm thresholds should be tuned only on development
families; the evaluation families are reserved for final measurement.

---

## 6. Limitations of the existing processing pipeline

- **Plan-region detection is relative to the largest sheet component.**
  - Telford B's title block dominates component length, so Day 2
    `plan_regions` returned nothing; discovery adds a relaxed fallback plus
    room-label clustering (and records the source as
    `plan_regions_relaxed`).
  - On raster sheets, the area-share threshold dropped Cambridge's floor
    plans; discovery adds a relaxed pass with a lower area threshold.
  - On Haverhill 2BB, the original connected component merged the floor plan
    with the side elevation; discovery's relaxed pass isolates the plan
    component and the wall-thickness hint separates it from elevations.
  - Raster plan regions still need reviewer confirmation; the wall-thickness
    hint is a heuristic, not a detector.
- **Scanned page classification.** Day 2's vector/raster rule marks 19 of the
  65 scanned pages as `hybrid` because stray vector paths exist alongside the
  scan image. Discovery adds page-layout features (blue-background fraction,
  ink fraction, long-line ratio) to identify the 25 plan pages and separate
  them from design, legend, contents and cover pages. That heuristic is tuned
  to this book's layout and must not be assumed general.
- **Grid detection on real drawings is weak.** It confuses dimension bubbles
  with grid labels (Hong Kong: 66 candidates, 9 accepted), misses grid axes
  when bubbles are drawn without full crossing lines (Telford C: 2 uncertain
  axes), and treats material key letters as labels (StAlbans: 21 axes, 6
  accepted). Haverhill raster pages produce unlabelled uncertain axes. These
  are existing Day 2 limitations.
- **No OCR binary is installed.** `tesseract` is not on PATH, so scanned
  bubble labels and any raster-only text (Haverhill room names, scanned book
  dimensions) cannot be read locally by the existing OCR path. Discovery ran
  grid detection with OCR disabled.
- **No text layer on image-only raster PDFs.** The Haverhill sheets contain
  room names, dimensions and a scale bar only as pixels; text/scale/tag
  extraction returns nothing. The scanned book's OCR text layer is noisy
  (concatenated words, garbled labels, missing pages).
- **No door/window detection, schedule extraction or wall reconstruction
  exists.** Day 3 adds infrastructure only; no production entity detector was
  started.
- **Missing optional libraries.** The backend environment has Django,
  pdfminer.six, pypdf, pypdfium2, OpenCV and NumPy (sufficient for discovery,
  rendering and the existing grid pipeline). It does **not** have Pillow,
  SciPy, scikit-image, PyMuPDF (`fitz`), pytesseract or the Tesseract binary.
  None is required for Day 3, but Tesseract would be needed for the existing
  optional OCR path and SciPy/scikit-image would help future skeletonisation
  and shape analysis.
- **Text extraction spacing.** PDF text words are sometimes concatenated
  (e.g. `BungalowFloorPlan`, `D00REPRESENTSDOOROPENINGS`), so regex tag/scale
  extraction includes fallbacks and can still produce false positives.
- **Annotation status.** No ground-truth annotations have been created; all
  pages are `unannotated` in the manifest.

---

## 7. Missing dependencies

- **Tesseract OCR binary** — optional; needed only for scanned grid-label OCR
  and any future raster text reading. Set `GRANDEE_TESSERACT_CMD` after
  installing. Not installed in this environment.
- **Python packages not installed (optional for Day 3):** Pillow,
  pytesseract, SciPy, scikit-image, PyMuPDF. The current pipeline uses only
  pinned dependencies already in `requirements.txt` (OpenCV headless, NumPy,
  pypdf, pypdfium2, pdfminer.six). No new runtime dependency was added.
- **No AI service or model client** is required or used; inference cost is
  reported as 0/empty unless supplied by a future detector run.

---

## 8. Recommended implementation order

1. **Annotate a small development benchmark first.** Use the new Benchmark
   panel to annotate a representative development set (Telford B and/or
   Wandsworth vector plans, Haverhill 2BB raster plan) with boxes or opening
   segments, confirm classifications, mark excluded legend/schedule/elevation
   regions and mark pages fully annotated. Export JSON as independent
   reference versions. Do not annotate evaluation families for tuning.
2. **Build and measure the shared wall/opening graph** on development sheets.
   Evaluate opening detection with the benchmark engine before classifying
   doors/windows.
3. **Implement the vector window detector** (parallel lines in wall gaps),
   measure precision/recall/F1/count error on development, then check
   Telford C as a first held-out sanity check (not for tuning).
4. **Implement the vector door detector** (leaf + arc, double/sliding
   variants), using the same wall/opening graph and duplicate suppression.
5. **Implement raster window/door detection** on the clean Haverhill
   development family, then validate on held-out Hampstead/Cambridge and
   StAlbans hybrid without tuning on them.
6. **Add the scanned-book no-arc door model** after the clean plans work;
   start with the legend-defined symbols and evaluate on the held-out book.
7. **Schedule interpretation** for the NSW sheets (development A/B, held-out
   C), producing typed rows and quantity cross-checks.
8. **Only then integrate detections into takeoff**: store as
   `source="detected"` with confidence, require reviewer confirmation, keep
   evidence links and never auto-count into the BOQ without review. Report
   final metrics on the evaluation split using the benchmark engine.

### Day 3 implementation summary

- New Django app `benchmarks`: annotation models (`AnnotationSet`,
  `AnnotationPage`, `AnnotationObject`, `AnnotationRegion`), services, Ninja
  API, validation/export/import/compare utilities, pure matching/metrics
  engine, discovery and rendering modules, commands `inspect_dataset` and
  `evaluate_benchmark`.
- Frontend: **Benchmark** toolbar panel and SVG overlay in the drawing viewer
  for versioned box/segment/region annotation, classification confirmation,
  tags, ambiguity, page completion and JSON export.
- Tests: backend `core`, `grids` and `benchmarks` — 166 tests passed
  (benchmarks: 38); frontend 41 tests passed; production build passed.
- Manifest: `private/analysis/dataset_manifest.json` (13 documents, 77 pages);
  derivatives: `private/rendered/` (25 page previews, 13 contact sheets, 70 crops).
- No reference annotations or detector predictions were produced, so no
  precision/recall/F1 results are claimed.

### Find Similar (Day 3, stage 3)

Interactive symbol search and correction is documented in
[find-similar.md](find-similar.md). It covers symbol selection, templates
(raster, vector, arrangement, keypoint and text descriptors), similarity
search with progress and caching, gallery review with quantity-impact
previews, positive and negative refinement, per-project feedback with a
training-consent gate, duplicate protection with stable occurrence IDs, and
results on real drawings against assistant-labelled references.
