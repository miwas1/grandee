# Reference grid and grid assignment evaluation

Generated 16 December 2026 13:45 by `manage.py evaluate_references --seed 5050`.

Each sheet is uploaded through the API. Sheets with a grid are detected and confirmed; sheets without
one get a generated reference grid. Doors, windows, wall polylines and area polygons are placed at known
positions and each primary reference is compared with ground truth computed independently in plan
coordinates. A reference is correct when its relationship and its bounding axes in both directions match.

## Assignment accuracy (initial grid)

| Sheet | Grid | Coverage | Entities | Correct | Doors | Windows | Walls | Areas |
|---|---|---|---:|---:|---:|---:|---:|---:|
| grid-5051 | original | complete | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| grid-5052 | original | complete | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| grid-5053-rot | original | complete | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| no-grid-5054 | generated | none | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| no-grid-5055 | generated | none | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| no-grid-5056-rot | generated | none | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| no-grid-5057 | generated | none | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| no-grid-5058-scan | generated | none | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| no-grid-5059-scan | generated | none | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| demo-p1 | generated | none | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| demo-p2 | generated | none | 32 | 100.0% | 10/10 | 10/10 | 10/10 | 2/2 |
| **All** | | | **352** | **100.0%** | 110/110 | 110/110 | 110/110 | 22/22 |

## Generated reference grids against drawn wall centrelines

| Sheet | True wall lines | Generated axes | Matched (±3 pt) | Spurious |
|---|---:|---:|---:|---:|
| no-grid-5054 | 6 | 6 | 6 | 0 |
| no-grid-5055 | 7 | 7 | 7 | 0 |
| no-grid-5056-rot | 8 | 8 | 8 | 0 |
| no-grid-5057 | 8 | 8 | 8 | 0 |
| no-grid-5058-scan | 8 | 8 | 8 | 0 |
| no-grid-5059-scan | 8 | 8 | 8 | 0 |
| demo-p1 | 5 | 5 | 5 | 0 |
| demo-p2 | 5 | 5 | 5 | 0 |

## After renaming and moving axes

| Sheet | Renamed | Moved | Correct after | Coordinates unchanged | BOQ unchanged | Flagged for review | History rows | Grid versions | BOQ focus boxes |
|---|---|---|---:|---|---|---:|---:|---:|---|
| grid-5051 | B → Z | 2 | 32/32 | yes | yes | 19 | 22 | 6 | ok |
| no-grid-5054 | REF-2 → REF-20 | REF-B | 32/32 | yes | yes | 31 | 35 | 3 | ok |
| no-grid-5058-scan | REF-2 → REF-20 | REF-B | 32/32 | yes | yes | 27 | 29 | 3 | ok |

## Incorrect assignments

None.

## Summary across held-out seeds

The generator and assignment rules were tuned while looking at seeds 2026, 3030 and 4040 (see the build log). They were then frozen and measured on seeds the tuning never saw:

| Seed | Sheets | Entities | Correct | Generated axes matched to wall lines | Spurious axes |
|---|---:|---:|---:|---:|---:|
| 5050 | 11 | 352 | 352 (100%) | all | 0 |
| 6060 | 11 | 352 | 352 (100%) | all | 0 |
| 7070 | 11 | 352 | 352 (100%) | all | 0 |
| **Total** | **33** | **1,056** | **1,056 (100%)** | | **0** |

Each seed's 11 sheets: three with original grids (one scaled 0.85, one rotated 25°), four vector plans without a grid (one rotated 15°, wall thicknesses 4–8 pt), two scanned plans without a grid, and both pages of `samples/Grandee-demo.pdf`. Each sheet carries 10 doors, 10 windows, 10 wall polylines and 2 area polygons.

Before tuning, the same harness on seeds 2026/3030 gave 94.9% and 96.3%: on scanned sheets a door schedule became a second "plan", and room-name glyphs and paired door leaves produced extra REF axes. The fixes are listed in the build log.

## What these numbers do and do not show

- Every sheet is **synthetic**, drawn with the same primitives used during development. Real CAD exports and scans are messier: hatching, furniture blocks, overlapping annotation, non-orthogonal wings, curved walls. The target was set against these sheets because no real client drawings are allowed in the repository.
- Ground truth uses the documented tolerances (on an axis within max(2 pt, 0.25% of the sheet diagonal); a wall runs along an axis within max(3 pt, 0.4%)). Entities are placed either exactly on lines or at least 9 plan units from them, so the truth is unambiguous; a real surveyor's click 3 pt off a wall is a judgement call the tolerances make for them.
- "Correct" compares structure (relationship and bounding axes), not wording.
- The rename/move rows show the server's behaviour after edits: entity coordinates and bill quantities were byte-for-byte unchanged, every reference was recomputed correctly against the moved truth, and superseded references were kept in history.
