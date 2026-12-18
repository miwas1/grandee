# Grandee

Grandee is a workspace for quantity surveyors (QS) that builds a bill of quantities (BOQ) from architectural PDFs and keeps every quantity linked to the drawing, sheet and mark it came from. It is built for surveyors in Nigeria and runs entirely on one laptop.

**The problem.** A bill is usually taken off by hand and kept in a spreadsheet. Once a number is in the spreadsheet, nothing records where on the drawings it came from. When a client queries a quantity, or the architect reissues a drawing, the surveyor has to find the sheet again, recount, and then chase every dependent figure (a wider door changes the door row, the blockwork deduction, the plaster on both faces and the totals).

**What Grandee does.** Each count and measurement is a record on the drawing. A bill row is the sum of its records, so one click on a row shows the exact marks behind it, and one edit to a door recalculates everything that depends on it. The result exports as a normal Excel workbook with live formulas and an annotated PDF.

## What it saves

Measured on the synthetic control drawing (automated browser run, 18 December 2026, WSL2 laptop):

| Task | In Grandee |
| --- | --- |
| Trace a bill quantity to its drawing evidence | 1 click on the row |
| Change one door from 900 mm to 1,000 mm wide | 1 edit. Grandee moves the door to the right bill row, recalculates blockwork (13.23 → 13.02 m²) and plaster (26.46 → 26.04 m²), reprices, and reopens the affected approvals. The preview of all this returns in under 1 second (737–965 ms over three runs). |
| Whole control workflow: new project, grid, wall, three openings, room, generated bill, review, the design change, four exports | 78 seconds under automation, 30 of 30 checks passing |

The manual side has **not** been timed with a practising surveyor. The estimate below uses the builder's working assumptions, stated so they can be challenged:

| Assumption | Value |
| --- | --- |
| Time to trace one queried quantity by hand (find the sheet, find the marks, recount) | 2 minutes |
| Time to rework one opening change by hand (find dependent rows, redo deductions, re-total) | 10 minutes |
| Same tasks in Grandee, including the surveyor reading and approving the result | 10 seconds per trace, 90 seconds per change |
| A small residential revision | 40 drawing-derived rows checked once, 5 opening changes |

On those assumptions a revision takes about 130 minutes by hand (40 × 2 + 5 × 10) and about 14 minutes in Grandee (40 × 10 s + 5 × 90 s), which is roughly **two hours saved per revision**. The first takeoff is not faster: marks are still placed by the surveyor. The saving comes from every later check and change.

**Adoption.** In its favour: nothing leaves the machine, it works offline, it needs no account, and the output is the Excel workbook surveyors already issue. Against it: it is single-user with no sign-in, the launcher is verified on Linux and WSL only, and automated detection on real drawings still needs the surveyor to confirm every proposal (see [Limitations](#limitations)).

## Run the demo

You need Linux or WSL with Python 3.12, Node 20 or later (developed on 24) and npm. From the repository root:

```bash
bash scripts/local-demo.sh --measured
```

Open `http://127.0.0.1:5175`. The first run installs the pinned dependencies, which needs access to the package registries. Each run creates a fresh SQLite database and media folder, prints the path of a generated `measured-control.pdf`, and binds to loopback only. No AI account or key is used. Manual setup, including Windows PowerShell, is in the [reference](docs/reference.md#setup-and-run).

1. **Real drawing.** Click **New**, then **Upload PDF**, and choose [samples/Octagon-House-First-Floor.pdf](samples/Octagon-House-First-Floor.pdf). Zoom to the Entry Foyer and mark the opening to the Butler room as a door. Use **Generate BOQ** with Doors selected, select the generated row and follow its reference back to the mark. Mark the opening to the Coats room: the count goes from 1 to 2. **Undo** returns it to 1.
2. **Measured control.** In a new project upload the printed `measured-control.pdf`. It is a synthetic 6 × 3 m wall with one 900 × 2,100 mm door and two 1,200 × 1,200 mm windows. Confirm the wall, hosts and deductions, then generate the bill. Expect blockwork **13.23 m²** and plaster on two faces **26.46 m²**.
3. **Design change.** Change the door to 1,000 mm and choose the replacement rate NGN 90,000. Blockwork becomes **13.02 m²**, plaster **26.04 m²**, and the door count stays **1**. The priced subtotal is **NGN 620,422** with one rate missing.
4. **Issue.** Complete the review, export the reviewed workbook (quantity-only, or priced once the missing rate is entered) and download the annotated PDF.

The Octagon House plan is the public-domain HABS DC-25 survey, sheet 3 of 12: [Library of Congress record](https://www.loc.gov/resource/hhh.dc0195.sheet/?sp=3), [asset and rights record](https://commons.wikimedia.org/wiki/File:Octagon_House,_1799_(1741)_New_York_Avenue,_Northwest,_Washington,_District_of_Columbia,_DC_HABS_DC,WASH,8-_(sheet_3_of_12).png). The narrated walkthrough is in [docs/demo-script.md](docs/demo-script.md).

## Reproduce the checks

The first six rows were re-run on 18 December 2026 from this source on WSL2, Python 3.12.14 and Node 24.19.0. The last two are the figures recorded in the linked reports; re-running either command rewrites its report.

| Check | Command | Result |
| --- | --- | --- |
| Backend suite | `cd backend && .venv/bin/python manage.py test` (add `--parallel` to shorten it) | 688 run, 679 passed, 9 skipped, 0 failed, about 5 minutes |
| Frontend unit tests | `cd frontend && npm test` | 209 passed in 24 files |
| Type check and build | `cd frontend && npm run build` | passed |
| Control workflow in a browser | `node scripts/day6-e2e.mjs --mode control …` | 30 of 30 passed |
| Wall proposal workflow in a browser | `node scripts/day6-e2e.mjs --mode walls …` | 3 of 3 passed |
| Optional AI Review against a local mock endpoint | `node scripts/ai-review-e2e.mjs …` | 18 of 18 passed |
| Grid references on held-out synthetic sheets | `cd backend && .venv/bin/python manage.py evaluate_references --seed 5050` | Recorded: 1,056 of 1,056 entities assigned correctly ([report](docs/reference-evaluation.md)) |
| Grid detection on labelled sheets | `cd backend && .venv/bin/python manage.py evaluate_grids` | Recorded: scanned-sheet labels reach about 84% precision and 81% recall ([report](docs/grid-evaluation.md)) |

The nine skipped backend tests need software this machine did not have: three need PostgreSQL row locks and six need LibreOffice. The release pass on 18 December ran both ([docs/day-6-release.md](docs/day-6-release.md)): 627 of 627 on PostgreSQL, and LibreOffice recalculation of the exported workbook.

To run the browser checks, keep the demo running and use a second terminal:

```bash
if command -v uv >/dev/null; then
  uv pip install --python backend/.venv/bin/python -r backend/requirements-dev.txt
else
  backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt
fi

playwright_dir=$(mktemp -d)
npm install --prefix "$playwright_dir" --no-save --ignore-scripts playwright@1.66.0
export PLAYWRIGHT_MODULE="$playwright_dir/node_modules/playwright"
node "$PLAYWRIGHT_MODULE/cli.js" install chromium

downloads=$(mktemp -d)
export CONTROL_PDF=/path/printed/by/the/launcher/measured-control.pdf
for mode in control walls; do
  node scripts/day6-e2e.mjs --mode "$mode" --pdf "$CONTROL_PDF" \
    --app http://127.0.0.1:5175 --api http://127.0.0.1:8000/api \
    --out "$downloads/$mode.json" --downloads "$downloads"
done
```

Each script changes state only through the UI and uses the API read-only to verify. The count-only workflow with all four flags off is `bash scripts/local-demo.sh --legacy` followed by `--mode legacy --pdf samples/Grandee-demo.pdf`. The AI Review check starts its own mock endpoint; its usage is at the top of [scripts/ai-review-e2e.mjs](scripts/ai-review-e2e.mjs).

## Models and configuration

**The demo makes no model calls.** Every quantity comes from a mark or measurement the surveyor placed or confirmed, and from deterministic arithmetic in Decimal.

Four optional model-assisted paths exist. Each is off by default and needs its own flag, an Anthropic API key in the server environment and explicit per-project consent. Each returns proposals only; nothing is applied until the surveyor accepts it.

| Path | Flag | Model |
| --- | --- | --- |
| Detector F, assisted opening detection in the detector lab | `GRANDEE_ALLOW_CLAUDE_DETECTION` | `claude-haiku-5-5` first, escalating to `claude-opus-5-5` |
| Wording suggestions for generated descriptions | `GRANDEE_ALLOW_CLAUDE_DESCRIPTIONS` | `claude-haiku-5-5` |
| Reading figured dimensions | `GRANDEE_ALLOW_CLAUDE_DIMENSIONS` | `claude-haiku-5-5` first, escalating to `claude-opus-5-5` |
| AI Review of detected openings | `GRANDEE_ENABLE_AI_REVIEW` | `GRANDEE_AI_REVIEW_MODEL`, default `claude-opus-5-5` |

AI Review has been tested only against a mock endpoint. It has not been run against a live model, so it has no measured accuracy or cost; see [docs/final-extraction-experiment.md](docs/final-extraction-experiment.md). All variables, defaults and limits are listed in [.env.example](.env.example) and the [reference](docs/reference.md#environment-variables).

Dependencies are pinned in [backend/requirements.txt](backend/requirements.txt), [backend/uv.lock](backend/uv.lock) and [frontend/package-lock.json](frontend/package-lock.json).

## How it is built

- **Backend:** Django 5.2 and Django Ninja on SQLite, with PostgreSQL-compatible migrations. **Frontend:** React, TypeScript and Vite, with PDF.js for rendering and an SVG overlay for marks.
- **Marks never drift.** Coordinates are stored as fractions of the unrotated PDF page, so zoom, rotation and reload cannot move a mark.
- **No double counting.** A physical door is one occurrence. It can feed one count row and several measured rows (blockwork, plaster, skirting), but never two count rows.
- **Money and quantities are exact.** Totals are recomputed on the server in Decimal with one explicit rounding step. A missing rate is blank, never zero.
- **Nothing is applied silently.** Detected openings, walls, rooms, hosts and deductions arrive as proposals. Changes are audited and can be undone.
- **Failure paths are tested.** Corrupt, empty, oversized and password-protected PDFs are refused without touching existing work, and a reviewed export is refused while anything is unverified.

### Why the repository is larger than the demo

The demo path is the `core` app: takeoff, measurement, bill, review and export. The other apps each answer one question the surveyor asks next:

| App | Purpose | Status |
| --- | --- | --- |
| `grids` | Give every mark a readable location such as `A101, Ground Floor, Grid B-C/2-3` | Measured on synthetic and scanned sheets |
| `similarity` | "Find the other doors like this one" from a single example | Measured on synthetic plans |
| `analysis` | Propose openings, walls, rooms and schedule rows for review | Works as proposals; accuracy on real drawings unverified |
| `benchmarks` | Seven competing detectors and a matching engine | A measuring instrument, not a product feature |

The `benchmarks` app exists because we would not ship automatic detection without measuring it. No detector has yet been shown to be accurate enough on whole real drawings, which is why detection ships as proposals for review and the demo is manual-first. Full detail is in the [reference](docs/reference.md) and [docs/architecture.md](docs/architecture.md).

## Limitations

- Single user, no sign-in, loopback only. Hosting needs authentication, per-project isolation and limits that are not built ([conditions](docs/day-6-release.md#hosting-conditions)).
- Detection accuracy for openings, walls and schedules is unverified on whole real drawings. The surveyor confirms every proposal.
- Scanned-sheet grid labels are below the 90% target (about 84% precision, 81% recall).
- The measured workflow is verified on a synthetic control. On the real private drawings used in development it ran end to end but found no supported measured deduction.
- The launcher is verified on Linux and WSL. The Windows PowerShell and macOS steps in the reference are unverified.
- Measurement rules are a project-defined profile. Grandee does not claim BESMM4 compliance, and its review status is not professional certification.
- Desktop only, minimum width about 980 px.

## Buildathon disclosure

- **Track:** Indie, Fireworks Ultra-fast Buildathon.
- **Built during the event (15–18 December 2026):** everything in this repository.
- **Prior work:** the product concept and planning came from earlier work on Apstrog. No Apstrog code, client drawing or credential is included.
- **AI assistance:** Claude Code wrote most of the implementation under the builder's direction; Codex assisted the Day 6.5 engineering and verification. The starter brief and the synthetic sample PDF were prepared with ChatGPT.
- **Fireworks Nexus:** the 18 December hardening session ran in Claude Code connected to Fireworks Nexus. It scored the project against the judging rubric, fixed a crash in parallel test runs, removed a timing race from the browser acceptance script, re-ran every check above and rewrote this README. The session is recorded in [docs/build-log.md](docs/build-log.md).
- **Third-party software:** Django, Django Ninja, React, Vite, TanStack Query, Tailwind CSS, lucide-react, PDF.js, pdfminer.six, pypdf, PDFium (pypdfium2), OpenCV, NumPy, Shapely and openpyxl at runtime; pycel, LibreOffice, Playwright and Vitest for verification.

## Licence

Grandee's own code and documents are released under the [MIT licence](LICENSE). The Octagon House plan in `samples/` is a public-domain HABS drawing and keeps its own source and rights record, linked above. Third-party packages keep their own licences.

## More

- [docs/reference.md](docs/reference.md): every capability, manual setup, evaluation commands, architecture and configuration
- [docs/demo-script.md](docs/demo-script.md): the narrated demo
- [docs/day-6-release.md](docs/day-6-release.md): release checks and results
- [docs/build-log.md](docs/build-log.md): decisions, commands and results by day
