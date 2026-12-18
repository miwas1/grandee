# Grandee Day 6.5 release

Grandee is a local, review-first drawing takeoff and BOQ workspace for quantity surveyors. Start with `bash scripts/local-demo.sh --measured` and open `http://127.0.0.1:5175`. Use `bash scripts/local-demo.sh --legacy` for the four-flags-off workflow. The launch command creates a new disposable SQLite database and media directory each time. See [README](../README.md) for the input and browser commands.

## Source and release assembly

The base is `069a1d13f1bd265a071d6b1ec073ea0b679c4958`. The tested source includes working-tree edits and the local additions in [release file list](day-6-release-files.txt). A checkout of the base commit still needs those changes. Assemble from tracked working-tree paths plus the listed additions and copy into a new directory with no credentials, database, media, dependency tree or build outputs.

The SHA-256 of the private 368-file application, test, script and asset hash manifest is `b4148da88adf14dea4d313cdc1cf8058370a1bd311e4d6461ed39bfc65ff9d61`. All those hashes matched the final 408-path release copy. The detailed changed-path log and test evidence are kept under `private/day6-5/final/`.

```bash
release_dir=$(mktemp -d)
{ git ls-files; cat docs/day-6-release-files.txt; } | LC_ALL=C sort -u > "$release_dir/files.txt"
tar -cf - -T "$release_dir/files.txt" | tar -xf - -C "$release_dir"
cd "$release_dir"
bash scripts/local-demo.sh --measured
```

Runtime requirements are pinned in `backend/requirements.txt` and `frontend/package-lock.json`. The Playwright CLI and browser are test tools. The session used Linux x86-64 under WSL2, Python 3.12.14, Node 24.19.0, npm 12.2.1 and Playwright 1.66.0 with bundled Chromium. Windows and macOS launch and workbook workflows remain unverified.

## Indie Track materials

Use the 157-character project description, screen actions and human narration in the [demo script](demo-script.md). The team must confirm the registered builders, model option and specific Nexus work. The repository documents earlier Apstrog product thinking and planning. Grandee is a separate implementation. Keep historical proprietary code and local customer evidence out of the release.

The official rules and submission guide checked on 18 December list the updated cutoff as Sunday, 20 December, 8:59 PM PST, which is Monday, 21 December, 04:59 UTC or 05:59 WAT. They require a public GitHub repo, an overview of up to 180 characters, a real input, human narration, meaningful Nexus work, builder/track/agent/model details, and private proof per builder. The guide asks for a favorite Nexus feature with a real example. The posted judging weights were pending. No account or dashboard was accessed. [Official rules](https://ultra-fast-buildathon.fireworks.ai/rules) · [Submission guide](https://ultra-fast-buildathon.fireworks.ai/what-to-submit)

### Public repository checklist

- [ ] Include the tested worktree changes and required additions, all migrations, lockfiles, demo assets, README and acceptance reports.
- [x] Confirm the repository owner’s release licence. The owner chose MIT on 19 December 2026; see `LICENSE`.
- [ ] Credit the real HABS input and retain its source and rights record. Keep R1, R2, S1 and their derivatives private.
- [ ] Check the entire candidate public history and asset list for credentials, customer PDFs, exported workbooks, private annotations, traces, Nexus evidence and proprietary Apstrog material. The inspected history path list contains the synthetic PDF and lockfiles. This path inventory does not certify all historical prose or secret formats.
- [ ] Verify the exact submitted version from a blank directory. Recheck the links as a judge and retain the timestamped entry locally.
- [ ] Complete the builder-owned human narration and private Nexus checklist. The release pass did not register, upload proof, confirm dashboard readiness or submit.

## Hosting conditions

Keep the unauthenticated app on loopback. Hosting needs authenticated user identities, per-project authorisation and isolation, private media serving, audit attribution, request and page limits, CPU/worker time budgets, backup and retention policy, and cleanup of abandoned projects and extracts. A passing local PostgreSQL suite does not cover these deployment requirements.

## Workflow and exports

| Run | Result |
| --- | --- |
| Clean-copy control, four flags on | 31 passed, comprising 23 UI checks, 6 read-only checks and 2 spreadsheet validations. 0 skips, 0 failures and 0 direct script API writes. The timeout simulation and expected reviewed-issue gate were exercised. Total 85.8 s. |
| Clean-copy walls, four flags on | 3 passed. The browser accepted a proposal, classified the resulting wall and generated 18.000 m² of 225 mm sandcrete blockwork. 0 skips and 0 failures. Total 10.8 s. |
| Clean-copy legacy, four flags off | 6 passed, comprising 4 UI and 2 read-only checks. One door at NGN 85,000, six workbook sheets and a readable 409 refusal of unverified reviewed export. 0 skips, 0 failures. Total 10.2 s. |
| HABS real-input rehearsal | Browser upload, manually placed two door markers, count 1 → 2 → 1 after Undo, same bill row UUID, UI draft workbook and annotated PDF downloads, and reopen. 0 direct script API writes. |
| R1 private development rehearsal | Browser upload, sheet and floor entry, drawn ground-floor extent, six REF axes, preview of 78 proposals, explicit application of one hall door, live Review 1, acceptance of one wall and manual classification. Dimension extraction triggered, with the drawing’s figured-dimension instruction respected. Generated one count, downloaded the draft workbook and annotated PDF, then reopened. A follow-up entered illustrative count rates of NGN 85,000 and NGN 90,000 on the same bill row, ran Hosts in the drawn region and confirmed that the app refused a reviewed issue. The drawing has no supported measured deduction in this run. |

All browser writes came from UI actions. Python read-only workbook inspection and HTTP GET verifications are listed separately. The two real projects used manual decisions. The R1 wall measurements, the host confirmation and its deductions stay pending where the drawing supplies no verified evidence. Those actions passed on the synthetic control. The T-junction and calibrated room regressions used software fixtures, with 22.04 m² inside the confirmed room faces compared with a 24 m² centreline rectangle. Deriving the internal boundary and then confirming it are distinct decisions.

### Release regression checks

| Check | Result |
| --- | --- |
| Pre-change targeted baseline | 94 backend collected, 88 passed and 6 LibreOffice cases skipped. Frontend baseline 199 passed. The incoming partial Day 6.5 worktree separately reproduced two Find Similar test assertions tied to counting the selected seed. |
| Backend SQLite serial sweep | 627 collected, **624 passed**, 3 PostgreSQL row-lock tests skipped. 0 failures. LibreOffice was active. The sweep preceded the final merged floor-heading change. |
| Backend PostgreSQL serial sweep on final application source | **627 passed**, 0 failures or skips in 424.6 s. The disposable cluster migrated to the current schema. Tests covered 0017 → 0018 count and money parity and rollback, competing edits against one version, duplicate approval and concurrent generation. |
| Schedule and reconciliation after the final extraction change | **25 passed**, 0 failures or skips. Covers manual guides, the rotated offset CropBox, source-cell highlights, independently scoped reconciliation and a single missing-marker correction. |
| Migrations and Django system check | No missing migrations or system check issues. |
| Frontend unit, typecheck, lint and production build | **199 passed** in 22 files. Typecheck, lint and build passed. Lint reported hook warnings, and the build reported a 1.25 MB minified application chunk. |
| Calc-specific regression and control cases | **7 passed**, 0 failures or skips. Both workbook validators also passed the independent browser checks above. |

The PostgreSQL rehearsal used version 18.7, psycopg 3.3.10 with the system libpq and a new cluster with a Unix socket under a private temporary directory. To reproduce it on a Linux host with the PostgreSQL tools on `PATH`, install `psycopg==3.3.10` into the backend environment and use an isolated database. Calc should be on `PATH` to repeat the zero-skip result:

```bash
cd backend
cluster=$(mktemp -d)
initdb -D "$cluster/data" -U grandee --auth=trust --no-locale --encoding=UTF8
pg_ctl -D "$cluster/data" -l "$cluster/postgres.log" -o "-k $cluster -h '' -p 35437" start
trap 'pg_ctl -D "$cluster/data" -m fast stop' EXIT
createdb -h "$cluster" -p 35437 -U grandee grandee
export GRANDEE_DB_ENGINE=postgres GRANDEE_DB_USER=grandee GRANDEE_DB_NAME=grandee
export GRANDEE_DB_HOST="$cluster" GRANDEE_DB_PORT=35437 GRANDEE_MEDIA_ROOT="$cluster/media"
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py test core grids benchmarks similarity analysis --noinput -v 2
```

### Arithmetic and workbook

The corrected door keeps one UUID. In the control, increasing its width from 0.90 m to 1.00 m invalidated deductions and review. After reapproval, blockwork moved from 13.23 to 13.02 m² and plaster from 26.46 to 26.04 m². Blockwork was NGN 162,750 at NGN 12,500/m², with a priced subtotal of NGN 620,422 and one missing rate. The quantity-only issue explicitly omitted rates. A zero rate on Painting made the full control total NGN 620,422. Repricing blockwork to NGN 13,000/m² on workbook copies gave NGN 626,932 on the same rate set.

`scripts/validate_workbook.py` passed **28/28** checks in **each** of pycel 1.0b30 and LibreOffice Calc 26.2.7.3 on the browser export, separately. Both checked the ten worksheets, linked quantities and amounts, rate editing and evidence link targets, plus annotations in the downloaded PDF. Seven separate workbook regression cases covered precision, blanks, zero rates, currency and the control in the same environment. Legacy retained its six-sheet workbook. Excel itself was not run. The pre-existing LibreOffice workflow remains available for CI.

### Release performance

In the clean browser control, cold app load took 0.57 s, upload 1.53 s, wall and opening generation preview 0.33 s cold and 0.57 s warm, generation 1.90 s, and bulk approval with preview 6.44 s. These are illustrative runs on one host. The [extraction report](day-6-5-extraction.md) gives comparable raw region counts and cold/warm timings.

### Dependency and data review

The separate release directory installed locked Python and npm dependencies into new environments, applied migrations and booted through the documented command. Its data directories and flags-on/flags-off browser sessions were separate. The npm audit reported four affected development packages, including direct Vite and Vitest dependencies rated critical. `npm audit --omit=dev` reported zero affected production packages. The local launcher uses the Vite development server on loopback. Keep the audit results in the release decision and update the development toolchain before exposing those services. [Vite advisory](https://github.com/advisories/GHSA-p4f5-76q4-ffq7) · [Vitest advisory](https://github.com/advisories/GHSA-5xrq-8626-4rwp)

No project-level licence grant was found. The release includes the HABS first-floor scan as a 3840 × 2646 greyscale PDF wrapper, with source and rights linked in the [demo script](demo-script.md). The PDF SHA-256 is `e48eeb9ea3e3dcb69d9ae015cb363804d117a10d7543e7d20919c100077663bf`. The synthetic fixtures are generated by the app source. Private PDFs, extracts, results, browser traces and credentials are outside the copied release file set. The checked-in path inventory and a targeted credential-pattern scan produced no credential matches in HEAD. This is a limited scan, and release of the repo still requires the owner’s history and licence review.

## Acceptance decisions

| Decision | Status | Remaining action |
| --- | --- | --- |
| Record the local demonstration | **CONDITIONAL** | Both visuals and the measured control are usable. Fill the builder’s real Nexus contribution and favorite-feature example before recording the submission version. |
| Reproduce the local release | **GO** | Use the tested source manifest. A base-only checkout needs the listed worktree changes. |
| Reviewed workbook | **GO** | For quantities and rates that pass review in the exercised paths. Calc and pycel validated the control. |
| Automatic extraction accuracy claims | **HOLD** | Independently label a full held-out vector and raster set and benchmark both opening classes at IoU ≥ 0.50. Start with the R1 bedroom disagreements in the development set separately. |
| Public hosting | **HOLD** | Add an authenticated, per-project private access boundary and keep development services private before a deployment review. |
