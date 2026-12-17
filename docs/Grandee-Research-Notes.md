# Grandee | Engineering research notes
16 December 2026 · Architecture-first BOQ · Indie Track

Use these as experiments against the repository. No Grandee code, real drawings or benchmark results were supplied for this research. Proposed time limits are engineering budgets. Papers and vendor results do not establish Grandee’s accuracy.

## Highest return before Day 4

1. **Audit coordinates before changing detectors.** Log PDF crop, orientation, viewer transform, raster resolution, tile origin and any model-side resizing for a known point. Use one canonical page space and preserve forward and inverse maps. Compare against a visible landmark at several zoom levels. A constant crop offset can make a correct detector look inaccurate. [PDF.js API](https://mozilla.github.io/pdf.js/api/draft/module-pdfjsLib.html) · [Claude vision](https://platform.claude.com/docs/en/build-with-claude/vision)
2. **Parse a vector page once.** If PyMuPDF is already suitable for the project, compare get_cdrawings() with get_drawings() and reuse extracted paths for tables where supported. Keep a spatial index per revision and region. Check curves, filled geometry and clipping for parity. Cache primitive extraction independently from classification so changing a confidence threshold never reparses a PDF. Verify installed API and licensing before adopting. [Page API](https://pymupdf.readthedocs.io/en/latest/page.html) · [MuPDF licensing](https://mupdf.com/licensing/)
3. **Measure links as well as boxes.** A December 15 preprint tests both ends of architectural references. Its results show how sharply scores can change with the definition of a correct dimension target. For Grandee, record whether the text, target wall, endpoints, sheet and unit are each correct. Show both ends on hover. Keep ambiguous links open. The paper reports limitations in label validation. [Grounded Links](https://arxiv.org/abs/2612.24993)
4. **Measure correction effort.** A 2026 floorplan vectorisation preprint compares detection and generation on clean versus scanned plans and introduces an edit-cost metric. Record additions, deletions, relabels, moves, wrong hosts and seconds to an approved bill. A correct count can conceal one missed and one spurious opening. Evaluate scans separately. [Readout and reconciliation](https://arxiv.org/abs/2608.25608)

## Day 4 · Wall and schedule implementation

**First demonstrate one connected transaction.** Use an approved simple test plan with a wall on B/2–4, two windows and a D01 opening. Persist wall ID, centreline, faces, grid span and opening relationships. Compare with a schedule from the same project. Correct the door on the drawing, then confirm exactly one update in bill, references and issue queue. Reopen after restart. Make this work for manually confirmed walls while automatic reconstruction improves.

**Wall geometry.** Start with paired, overlapping line segments and a graph of junctions. Derive snapping tolerance from local line spacing. Keep the raw geometry unchanged. Bridge confirmed opening gaps only in a derived topology layer. Node crossing segments before polygonisation. Shapely polygonize_full exposes cuts, dangling edges and invalid rings. Turn those into selectable review issues. Check corridors, exterior entrances, voids, T junctions and adjacent rooms. Never add a temporary closure to a bill. [Shapely diagnostics](https://shapely.readthedocs.io/en/stable/reference/shapely.polygonize_full.html)

**Room recovery.** A December 15 preprint uses fixtures and openings to refine missed or merged rooms. Trial existing confirmed openings as evidence for a missing divider. Ask the reviewer before changing a room boundary. Defer furniture inference and 3D reconstruction. [Boundary and fixture refinement](https://arxiv.org/abs/2612.24253)

**Schedules.** Separate table region, cells, headers, row scope and matching. Use native text and rulings first. For scanned schedules compare the existing OCR with PP-OCRv6 on cropped tags and cells. Test a table structure parser only if row grouping fails. Track exact mark, quantity, width, height and unit separately. Preserve empty cells. Never infer counts from the number of schedule rows. Maintain a manual column mapper. [PaddleOCR releases and capabilities](https://github.com/PaddlePaddle/PaddleOCR) · [AEC layout benchmark](https://arxiv.org/abs/2607.18997)

**Grid and host assignment.** Compute references in the local axes of each plan region. Query nearby wall candidates by bounding box, then compare opening span overlap, orientation and perpendicular distance. Keep alternative hosts when scores are close. A reference grid is a locator. Physical length needs printed evidence or confirmed calibration. Test an axis rename and wall split without moving the original opening or counting it twice.

## Experiments in priority order

| Time budget | Baseline and alternative | Adopt when |
|---|---|---|
| 45 minutes | Current vector pipeline versus cached paths and a spatial index on the same sheets | Identical reviewed evidence, measurable time or memory saving, no lost primitives |
| 60 minutes | Existing room polygons versus junction splitting and temporary opening closures | Fewer missed or merged rooms with no invented billable walls on labelled fixtures |
| 60 minutes | Current OCR versus a crop-only alternative on hard schedule cells | Better exact mark and quantity matches at acceptable latency, no increase in false matches |

For each trial report pages, hardware, cold and warm timings, errors and changed object IDs. If setup consumes the budget, preserve the baseline. Leave the evaluation set untouched until parameters are frozen.

## Day 5 · Dimensions, amounts and verification

- Record the raw text, numeric value, unit, witness endpoints, source box, target wall or face, input method and approval. A scale in a title block does not establish that every viewport shares it. For manual calibration check an independent known distance, including the other axis on stretched scans. Never extrapolate missing values from other projects.
- Keep count, length, area and volume as different quantities. Store decimal inputs, formula versions and explicit deduction decisions. When one opening affects masonry and two finishes, link it once per applicable face and rule. Display gross, deductions and net. Catch duplicate operands, circular references and stale approvals. Leave unsupported quantities unpriced.
- Validate Excel in two steps. Inspect formula text and references with openpyxl, then recalculate a copy using an actual spreadsheet engine. Verify after editing a rate, sorting rows and changing a linked measurement. [openpyxl formula behaviour](https://openpyxl.readthedocs.io/en/latest/simple_formulae.html)

## Runtime AI and optional models

- Use a compact schema with existing candidate IDs and source-token IDs. Check every value against source evidence in code. Claude’s structured output can enforce form, while wrong object matches still need independent testing. Recheck the configured model’s image handling before mapping boxes back. Cache by project, content, transform, prompt and model. [Structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) · [Vision](https://platform.claude.com/docs/en/build-with-claude/vision)
- Meta SAM 3 supports visual exemplars. It is a candidate for Find Similar if templates fail on varied symbols. Test against the same examples and count false positives on legends. Do not assume architectural symbol support or CPU feasibility. Check checkpoint access, licence and hardware first. [Meta SAM 3](https://ai.meta.com/research/sam3/) · [Repository](https://github.com/facebookresearch/sam3)
- For later training, investigate [FloorPlanCAD](https://floorplancad.github.io/) and [CADSpotting](https://arxiv.org/abs/2412.07377). Check rights and conversion effort independently. CAD symbol performance is not evidence of accuracy on exported PDFs, Nigerian projects or degraded scans. Avoid new training infrastructure during the buildathon unless baseline failures justify it.

## Day 6 · Ship credible evidence

Use [Playwright traces](https://playwright.dev/docs/trace-viewer-intro) for failures on synthetic or authorised test plans. Keep traces private. Run the checklist matching the installed Django version, including media storage, debug settings and access isolation. [Django deployment](https://docs.djangoproject.com/en/6.0/howto/deployment/checklist/)

For the [Fireworks Indie Track](https://ultra-fast-buildathon.fireworks.ai/) demonstrate an end-to-end example, a correction and a measurable engineering decision made using Nexus. Keep proof private and document prior work. Recheck the [official rules](https://ultra-fast-buildathon.fireworks.ai/rules) before submission. Do not publish private samples. Keep a clean, reproducible demo input.

**Day 4 decision.** If evidence or quantity identity fails, repair that first. If detection accuracy is still unknown, use manually confirmed openings for host-wall work while gathering labels. If the private folder lacks a matching plan and schedule, use a deliberately paired synthetic fixture and report real coordination as unverified.
