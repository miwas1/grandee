# Architectural grid detection

Grandee finds the structural grid on an architectural sheet (the lettered and numbered axes such as A–F × 1–5) and turns it into editable geometry. A quantity surveyor can then refer to walls, doors and windows the way drawings do ("door D03 on grid C/2–3"). Detection proposes; the surveyor confirms.

Results on labelled test sheets are in [grid-evaluation.md](grid-evaluation.md).

---

## 1. Using it

1. Open a sheet and click **Grids** in the viewer toolbar. The grid panel replaces the properties panel on the right.
2. Click **Detect grids**. Vector sheets take well under a second. Scanned sheets take 15–40 seconds.
3. Review what was found:
   - **Solid teal** axes are confirmed by you, and locked.
   - **Blue dash-dot** axes were accepted by the detector but not yet confirmed.
   - **Amber dashed** axes, with dashed bubbles, need review. The detector was unsure, the label is missing, or the label came from a single OCR reading.
   - Rejected axes are hidden unless the debug overlay is on.
4. Select an axis on the drawing or in the list. The panel shows the label as written on the drawing, where it was read from, a crop of each label bubble, the score components and the reasons behind them.
5. Fix what is wrong, then **Confirm grid** to confirm and lock every axis. **Reject detection** discards a false grid, and re-detection will not propose it again.

| Action | Mouse | Keyboard (grid panel open) |
| --- | --- | --- |
| Show / hide grids | eye button in the toolbar | `G` |
| Select axis | click the axis or a bubble | `↑` / `↓` in the axis list |
| Edit label | label field in the panel | type, `Enter` saves, `Esc` cancels |
| Move axis | select, then drag the line or a bubble | arrow keys (`Shift` = 10 px steps) |
| Move one end | drag an end handle | — |
| Rotate | rotate buttons | `[` / `]` (1°), `Shift` = 0.1° |
| Add axis | **+ Add axis**, then drag across the drawing; `Shift` snaps to grid directions | `A` |
| Delete axis | bin button | `Delete` |
| Confirm / reject axis | buttons | `C` / `R` |
| Lock / unlock | padlock button | `L` |
| Undo / redo grid edits | arrow buttons | `Ctrl+Z` / `Ctrl+Shift+Z` or `Ctrl+Y` |
| Cancel the add tool / clear selection | — | `Esc` |

While the grid panel is open, `Ctrl+Z` undoes grid edits. With the panel closed, it undoes marker and bill edits as before. The two histories are separate. Locked axes refuse edits and deletion until unlocked. Confirming an axis locks it.

**Debug overlay** (checkbox in the grid panel) draws everything the detector considered:

- raw extracted lines (grey);
- candidate lines, coloured accepted, uncertain or rejected (dashed red);
- every bubble and label found, with dashed outlines for unread ones;
- links from each label to the line end it was attached to;
- bays.

Hover a candidate to see its score and every component. The legend gives counts.

---

## 2. Pipeline

```
PDF page ─┬─ vector extraction (pdfminer.six) ─────────────┐
          │    paths + CTM + dash state, glyphs + matrices │
          └─ raster extraction (pdfium + OpenCV), if scanned ┤
               threshold, morphology, LSD, Hough, contours │
                                                           ▼
     lines: dominant orientations → parallel families → collinear merge
            (dash-sized gaps bridged; interruptions kept and recorded)
                                                           ▼
     bubbles & labels: circles / boxes + native text, glyph fallback, OCR
            split lines at bubbles → associate labels with line ends
                                                           ▼
     deterministic scoring → accepted / uncertain / rejected
                                                           ▼
     systems (crossing-connected) → intersections → bays
```

All geometry is in PDF points on the **unrotated** page. Raster results are mapped back into the same space, so later stages never care where a line came from. Stored coordinates are fractions of the page box, exactly like markers. Zoom, rotation, pan and resizing never change them.

### Extraction (`grids/detection/vector.py`, `raster.py`)

- **Vector first.** A pdfminer device records every painted path with its transformation matrix and dash array. Straight pieces become segments with stroke width and dash pattern. Closed curved outlines that are nearly round become bubble candidates. Small closed boxes and hexagons become rectangular-label candidates. Thin filled slivers count as lines, because many CAD exporters draw lines that way. Glyphs keep their own reading direction, so rotated labels group into words correctly.
- **Scanned sheets.** A page is treated as scanned when images cover more than half of it and it has fewer than 40 vector strokes. Each detection method can be switched on or off in the configuration. The page is then rendered with pdfium and processed in this order:
  1. greyscale and median denoise;
  2. adaptive threshold;
  3. morphological opening and closing, which isolates long horizontal and vertical runs and bridges dash gaps;
  4. Line Segment Detector and probabilistic Hough transform, which find lines at any angle;
  5. contours and Hough circles, which find bubbles.

  A bubble must be a thin ring with paper inside it; solid blobs of text are refused. A text layer on an OCR'd scan is still used for labels.
- Pages with both lots of vector line work and large images are analysed both ways and merged.

### Lines (`lines.py`)

- A length-weighted orientation histogram finds the dominant directions, so rotated and multiple grids need no special handling. Peaks 3° or more apart stay separate.
- Pieces are clustered by perpendicular offset. The tolerance is 0.4 pt for vector pages and 6 px for raster pages, so a wall face 1.3 pt from an axis is not merged into it.
- Merging happens in two stages:
  - Dash-sized gaps (under 0.8% of the diagonal) are always bridged.
  - Larger interruptions (up to 12% of the diagonal) are bridged only when both sides are substantial runs *and* something is drawn across the gap, as inside a building. Collinear axes of two separate plans have blank paper between them, so they stay separate. Every interruption is recorded on the axis.
- A bubble sitting on a line's interior ends the line there. Collinear dimension or extension lines beyond the bubble are not glued onto the axis.

### Labels (`labels.py`, `ocr.py`)

- **Bubble text.** Words inside the bubble come first. If there are none, the glyphs inside are used, ordered along their own direction. Stacked text such as "1 / A301", or a bar across the circle, marks a section or detail marker.
- **Free text.** A short word that looks like a grid label is accepted just beyond a line end: `A`, `AA`, `12`, `A1`, `1A`, `A'`, `A.1`, `1.5` or `A-1`.
- **Normalisation.** Case, primes (`’ ′ ´` → `'`), brackets and a "GRID" prefix are normalised. The original text is always kept alongside.
- **OCR is optional.** It runs only for raster bubbles that sit at a candidate line end:
  - It uses a local Tesseract binary, and never a network service.
  - The crop is de-rotated to match the plan's angle before reading.
  - The ring, line stubs and dust are masked out, then the **grey** crop is enlarged before any thresholding. Thresholding a small scan first and enlarging the result thickens every stroke, which turns B into 8, G into 0 and 5 into S.
  - Two preparations are read: the enlarged grey image, and a binarised copy. If they disagree, the text read most often wins and its confidence is lowered, so the axis goes to review.
  - When the other labels on a family agree (all numbers, say), a doubtful reading is re-read with only that character set. The result is marked as constrained and always sent to review.
  - Each Tesseract call is limited to one thread (`OMP_THREAD_LIMIT=1`), because reads run in parallel and multi-threaded calls only contend for CPU.
- **Without OCR**, bubbles on scans stay *unread*, and every such axis is left for the surveyor to label. Nothing is guessed.

### Scoring (`scoring.py`, thresholds in `config.py`)

Each candidate gets components in [0, 1].

Positive evidence (weights sum to 1):

| Component | Weight | Meaning |
| --- | ---: | --- |
| bubble | 0.30 | bubble or box at one end (0.75) or both ends (1.0) |
| label | 0.18 | readable grid label: bubble text 1.0, loose text 0.7, unread bubble 0.35; scaled down for low OCR confidence |
| pattern | 0.12 | label kind consistent with its parallel family in the same crossing group, and different from the crossing family (letters × numbers) |
| continuity | 0.08 | share of the line not lost to interruptions |
| parallel | 0.08 | comparable parallel lines (grids repeat) |
| extension | 0.10 | how far the line runs past the last thing crossing it (axes overshoot the building; walls stop at it) |
| crossing | 0.08 | other candidate lines it crosses |
| stroke | 0.06 | thin, and centre-line (dash-dot) or dashed |

Penalties (subtracted):

| Penalty | Weight | Evidence |
| --- | ---: | --- |
| dimension | 0.45 | witness lines crossing it and dimension values beside it. 45° ticks count only alongside those, because a tick sits on *both* lines where an axis crosses a dimension string. |
| wall | 0.30 | thick stroke, or a close parallel face on one side only. An axis drawn down a wall's centre has faces on both sides. |
| border | 0.60 | runs along the sheet edge, or is a page-sized closed frame |
| leader | 0.30 | runs into an ordinary word with no bubble |
| section | 0.45 | divided bubble, stacked text or a slash label |
| table | 0.40 | three or more close rules of similar length, at least 6 pt apart |
| short | 0.35 | much shorter than a typical axis |

Each candidate then gets a status:

1. **Accepted** — the score is at least `accept_score` (0.55) and the axis has a valid label.
2. **Uncertain** — the score is at least `review_score` (0.33).
3. **Rejected** — everything else.

An accepted axis is downgraded to uncertain when:

- its two ends disagree;
- its OCR confidence is below 0.6;
- its OCR label was read at only one end (`ocr_require_corroboration`).

Groups of lines with no bubble anywhere, and fewer than two lines in every direction, are rejected as centre lines or construction lines.

**The score is a heuristic ranking, not a probability**, and the UI says so.

Every number can be changed in three places:

- `GRANDEE_GRID_DETECTION` in `backend/grandee/settings.py`, for the whole install;
- the `config` field of the detect API, for one run;
- `GridDetectionConfig`, which defines every setting and its default.

Unknown keys are rejected with HTTP 400.

### Systems, intersections and bays (`systems.py`)

- Kept axes that cross each other, within a small tolerance, form one system. Separate floor plans on a sheet therefore become separate systems.
- Families are split by direction. Inside a family, axes are ordered left to right or bottom to top.
- Intersections exist only where two axes actually meet. Non-orthogonal grids work the same way.
- A bay exists only when all four corners exist. Missing corners are counted and reported. **No axis, intersection or bay is ever fabricated.**

---

## 3. Data model (`grids/models.py`)

| Model | Holds |
| --- | --- |
| `GridDetectionRun` | One detection: mode (vector, raster or hybrid), full configuration, summary, the complete diagnostics payload, duration, and any error. Failed runs are kept. |
| `GridSystem` | Sheet, region, family angles, status (proposed, confirmed or rejected), source, user-modified flag, missing-corner count, duplicate labels. |
| `GridAxis` | UUID, system, sheet, original and normalised label, label source, angle and family, start and end (normalised), region, supporting geometry, detection method, detection status, `confidence` (the heuristic score), score components and reasons, verification, source (detected or manual), `user_modified`, `locked`, `ambiguous`. |
| `GridLabel` | Each label found for an axis: end, original and normalised text, position and size, enclosure, text source, OCR confidence, unread and needs-review flags. |
| `GridIntersection`, `GridBay` | Derived geometry, recomputed by the server after every change. Each is keyed by the axes that define it, so its ID stays stable across edits. |
| `GridRevision` | Undo/redo snapshots, one stack per sheet. Each entry is a list of `{kind, id, before, after}` records, so a whole-grid confirm undoes in one step. |

`supporting_geometry` records:

- the number of pieces and their IDs;
- coverage;
- the gaps (interruptions);
- stroke width;
- whether the line is dashed or dash-dot, and its dash pattern;
- the source methods.

**Re-detection rules.** Running detection again:

- keeps confirmed, locked, user-modified and manual axes;
- skips new detections that coincide with them;
- does not re-propose an axis matching one the surveyor rejected (it is counted as "suppressed");
- replaces only untouched proposals.

Detection is not part of the undo stack, and it clears the sheet's grid history. Grids never auto-run and never generate replacement axes.

---

## 4. API

All paths are under `/api`.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/grid-config` | Defaults, effective settings, OCR availability, whether assisted label review is authorised |
| GET | `/sheets/{id}/grids` | Systems with axes, labels, intersections, bays; latest run; grid history status |
| POST | `/sheets/{id}/grids/detect` | Run detection. Body `{"config": {...}}` is optional |
| GET | `/sheets/{id}/grids/runs` | Recent runs |
| GET | `/grid-runs/{id}/diagnostics` | Full debugging payload for a run |
| POST | `/sheets/{id}/grid-axes` | Add an axis: `{"start": [x, y], "end": [x, y], "label": "", "system_id": null}` |
| PATCH | `/grid-axes/{id}` | Any of `label`, `start`, `end`, `translate`, `rotate_deg`, `verification`, `locked` |
| DELETE | `/grid-axes/{id}` | Delete (undoable) |
| POST | `/grid-systems/{id}/confirm`, `/reject`, `/reopen` | Whole-grid decisions |
| PATCH | `/grid-systems/{id}` | Rename |
| POST | `/sheets/{id}/grids/undo`, `/redo` | Grid history |
| GET | `/grid-labels/{id}/crop.png` | Drawing around a label, for review |
| POST | `/grid-labels/{id}/assist` | Hook for Claude-assisted reading (see §6) |

Errors follow the rest of the API:

- **400** for invalid input: points off the page, axes too short, rotation or translation off the page, unknown configuration keys, unreadable files, or a detector failure.
- **409** for locked axes, and when there is nothing to undo or redo.
- **404** for unknown IDs.

Rotation happens in page points about the axis midpoint, so normalised space being non-square does not skew it.

---

## 5. Setup

The Python dependencies are pinned in `backend/requirements.txt`, `pyproject.toml` and `uv.lock`:

- `numpy`;
- `opencv-python-headless`;
- `pdfminer.six`;
- `pypdfium2`.

All of them ship wheels for Windows, macOS and Linux, and none needs system libraries.

**Optional OCR (Tesseract)** is only needed to read labels on scanned sheets:

- Linux: `sudo apt install tesseract-ocr`
- macOS: `brew install tesseract`
- Windows: install the UB Mannheim build of Tesseract, then set the path before starting the backend:

  ```powershell
  $env:GRANDEE_TESSERACT_CMD = "C:\Program Files\Tesseract-OCR\tesseract.exe"
  ```

Grandee uses `GRANDEE_TESSERACT_CMD` if it is set, otherwise `tesseract` on `PATH`. `GET /api/grid-config` reports whether it was found.

pdfium is not thread-safe. Every render goes through one process-wide lock (`grids/detection/pdfium_guard.py`). Without it, concurrent label-crop requests crashed the development server.

---

## 6. Claude-assisted label reading (not active)

Ambiguous labels are flagged `needs_review`, and a crop of each one can be fetched from `/grid-labels/{id}/crop.png`. `POST /grid-labels/{id}/assist` is the hook for sending a crop to Claude:

- When `GRANDEE_ALLOW_CLAUDE_LABEL_REVIEW` is not set to `1`, the hook returns **403**.
- When it is set, the hook returns **501**: this build contains no model client.

No model is called at runtime, as the project brief requires.

---

## 7. Known limitations

- **Scanned sheets are below the 90% target for labelled axes.**
  - On fresh held-out scans, proposed axes reach 83.7% labelled precision and 81.2% labelled recall. Auto-accepted axes were all correct (32 of 32).
  - Remaining errors are Tesseract confusions on tiny bubbles (1/4/7, D/0/O, B/8/S, 5/S, dropped primes) on noisy 150–200 dpi scans, and bubbles merged into a nearby dimension line, which hides them from contour detection.
  - Mitigations: OCR'd labels are auto-accepted only when both ends agree; everything else goes to review with the crop shown.
  - Ruled tables on scans can still produce a few *uncertain* proposals.
- Raster OCR reads only labels inside bubbles or boxes. Loose text labels on scans are not read.
- Detection runs synchronously in the request:
  - under a second for vector sheets;
  - about 10–40 seconds for a scanned A3 page with OCR on a quiet machine, longer when the machine is busy.

  There is no job queue, by design for this prototype.
- Very heavy CAD PDFs (hundreds of thousands of paths) have not been profiled. pdfminer is pure Python.
- The evaluation uses synthetic sheets. They are deliberately busy and randomised, but they are not real client drawings, so real-world accuracy is unmeasured. See [grid-evaluation.md](grid-evaluation.md).
- Grids are not yet linked to markers, walls or bill rows. That is the next step: references like "D03 at C/2–3".
- Curved (radial) grids are not detected. Arcs are ignored.
