# Grandee Day 6.5 extraction acceptance

The local audit identified R1 by matching its page content to the saved annotated export, R2 from the saved raster case and dataset manifest, and S1 from the audited schedule content. The frozen private inputs and source hashes are under `private/day6-5/`. R1 ground, first and the nested bedroom inspection region, R2 and the two S1 schedule regions were recorded separately. These are development examples. The bedroom region overlaps ground and its counts must never be added to the ground-floor result.

## Method and decision

Runs use native pdfminer geometry and the deterministic A–D pipeline with ensemble G. Raster D is eligible on scanned regions. The PDFium vector extractor is off. PDFium rasterisation is still used to render page images and raster crops. Detector F, Claude label, dimension and description assistance stayed off. There were zero runtime AI calls. The frozen prediction threshold was 0.50. Raw counts are proposals and include suspected extras. Historical figures such as 62 windows were from a different request scope and are kept as diagnostics.

Independently boxed, full-page class references were unavailable for these drawings. There is no verified TP, FP, FN, precision, recall, F1, signed count error or physical duplicate total for either class on real vector or raster inputs. A future accuracy run must use one-to-one matching with IoU ≥ 0.50 in the same project, revision, floor and region. Targets are at least 80% precision and 80% recall separately for doors and windows. R2’s earlier 2-of-6 observation was checked against assistant-labelled single swings and cannot establish that target. R1’s visual bedroom count is a diagnostic, and the geometry includes instances where a pier versus a shared frame needs a person’s decision.

## Implemented paths

- Reference-grid extents are selected on the drawing, converted with PDF.js into unrotated page coordinates and clipped in page space. Screen-aware label orientation selects which family receives numbers. Generated axes carry REF labels and never contribute scale evidence. The real R1 sheet instructs the reviewer to use figured dimensions only.
- Analysis defaults to preview at both API and UI. An empty apply adds zero markers, and a different revision requires a rerun. Explicit first-run auto-add keeps unclassified and conflicting proposals pending. Review counts refresh after an explicit application.
- The vector sliding-door detector now checks that both local jamb continuations actually bound the opening. It uses the existing spatial index for nearby leaf pairs. The raster contour path can run when Hough returns no circles. Synthetic regressions cover isolated arcs, adjoining windows, corners and panel grouping. The proposed common-frame window grouping is off by default because there was no benefit on R1.
- Host scoring uses span alignment and overlap, treats box projection as weak evidence, and discounts the gap when the opening itself contributed to the wall proposal. Close alternatives stay pending and confirmed manual hosts remain in control.
- Find Similar excludes the selected seed in runtime and from its evaluation denominator. Tests cover rotation, mirroring, project-local rejections, exact acceptance preview and repeated acceptance adding no duplicate occurrence.
- Schedule extraction compares ruled and text alignment and can recognise a column-oriented schedule from a continuous ruled band containing the printed ID and other field headers. Native cells retain their original text and highlight boxes. A blank quantity stays unknown; numeric zero is explicit. Column corrections and editable guides remain available. Cropped, rotated pages use the unrotated CropBox frame, including the OCR fallback. Reconciliation requires explicit building, floor and revision pairing.

S1 stands alone. Its repeated marks deserve review within their own schedule. The three-floor pairing and 11-versus-12 correction use separate synthetic fixtures and do not join unrelated PDFs by mark.

## Raw before and after

Counts are `doors / windows / unclassified openings`. Times are one cold and one warm call in seconds for the same input and region. Cold clears the process vector-page cache. Warm reuses the context. The timing sample is useful for changes that avoid repeated geometry work. It is not a latency percentile or a multi-user capacity test.

| Development scope | Baseline proposals | Revised proposals | Baseline cold / warm | Revised cold / warm |
| --- | ---: | ---: | ---: | ---: |
| R1 ground, vector | 12 / 66 / 0 | 10 / 66 / 0 | 13.549 / 3.604 | 8.921 / 2.525 |
| R1 first, vector | 3 / 9 / 2 | 3 / 11 / 0 | 11.547 / 0.403 | 6.630 / 0.218 |
| R1 bedroom subset, vector | 8 / 27 / 4 | 8 / 31 / 0 | 8.122 / 0.625 | 5.594 / 0.594 |
| R2 plan, raster | 4 / 9 / 1 | 4 / 9 / 1 | 2.465 / 1.404 | 2.137 / 1.462 |

The internal overlap proxy was zero for each class in each raw region on both runs. It does not identify separate panes from the same physical assembly. The bedroom window count rose when conflicting sliding-door candidates were removed. Wardrobes, stairs, wall faces and furniture still appear among the window proposals. The strict common-frame trial grouped the labelled synthetic three- and four-light assemblies and did not change any of these real counts. The raster contour fix exercises a path that could previously be skipped. R2 still has missed single swings, an opening mistaken for a window and competing proposals around the patio door. The default release remains review-first.

| S1 scope | Baseline | Revised | Baseline cold / warm | Revised cold / warm |
| --- | --- | --- | ---: | ---: |
| Broad page | 23 records, 26 headings, mark mapped | 9 door records, 4 fields mapped | 3.457 / 0.494 | 2.854 / 0.090 |
| Selected doors | 5 provisional records, mark mapped | 9 records, 5 fields mapped | 2.947 / 0.147 | 2.659 / 0.036 |
| Selected windows | 7 provisional records, mark mapped | 7 records, 5 fields mapped | 2.804 / 0.107 | 2.708 / 0.023 |

The five fields are mark, quantity, width, height and floor. Values transcribed from the rendered source cells were compared with the extraction output. All **45 door cells** and **35 window cells** agreed, including the merged ground/first floor headings. This was a development check by the release reviewer. The selected tables have no separate printed units field in those rows. The source number text stays intact. An analyst still selects the individual schedule region since the broad-page request can pick one table and omit others. Door and window names, diagrams, sill/head heights and general notes are available in the drawing or editable mapping as applicable. They were outside this field check. The isolated pdfplumber 0.11.11 trial used the pinned pdfminer.six 20260107 dependency. It found seven table candidates in the selected door crop and one in the window crop. The native strategies remain the runtime path.

## Reviewed evidence

The R1 browser run selected ground-floor geometry visually. Six REF axes remained within the inspected floor extent. An analysis on the separately drawn rectangle previewed 11 doors and 67 windows. The browser box was drawn separately and its counts are kept outside the before/after comparison. No occurrence or bill row existed before an explicit decision. One hall door was selected and applied. This is a subset review, so the reviewed total for R1 remains unknown. The host was left unresolved. Human correction time was not collected. Real quantities requiring dimensions stay pending. See the [release workflow report](day-6-release.md) for the separate measured control.
