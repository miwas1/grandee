# Day 1 | working increments

## 1. Upload and persistence
Create a project, accept a local PDF, validate size and PDF structure, preserve original bytes, enumerate pages and show selectable thumbnails. Editable sheet names and revisions. Reopening a project restores state. Reject a corrupt file without losing earlier work.

## 2. Viewer
Render with PDF.js. Fit, zoom, pan, rotate and switch pages. Place, move and remove labelled door and window markers. Use PDF viewport transforms in both directions. Store each marker against one page. Test round trips after zoom, 90-degree rotation and resize.

## 3. Bidirectional BOQ
Create section and item records. Allow selecting an active row before marking or assigning existing markers. Persist item number, description, unit, rate, linked IDs and adjustment history. Default to No. for counts. Derive each quantity from unique links plus explicit adjustments. Clicking a row lists sheet counts and highlights only its markers. Clicking a marker selects the row. Prevent double counting. Confirm destructive changes and support undo. A quantity override must show linked versus entered values and require a reason. Keep adjustments visible in export. A changed count invalidates verification.

## 4. Workbook
Export an editable .xlsx with BOQ and References tabs. Provide Excel amount formulas, blank for missing rates, subtotal formulas, sheet names, revisions and marker IDs. Link each bill row to its evidence tab location. Treat user-supplied text as literal text. Reopen with openpyxl to verify formulas and references. Verify arithmetic separately.

## 5. Acceptance run
Upload samples/Grandee-demo.pdf. Black quarter-circle swings are doors. Blue double lines are windows. Mark each once on each floor. Use the expected.json rates. Select D01 and check both sheets. Remove one ground-floor door. Expect 3 doors, NGN 255000 for D01 and NGN 555000 overall. Undo and expect NGN 640000. Rotate, zoom, reload and confirm alignment. Try a second unrelated PDF. No prefilled quantities. Record actual outcomes and any gaps.

## Stop boundary
Defer automatic extraction, grid generation, measurements, pricing suggestions, standards, production authentication and deployment. If time remains, add manual wall polylines with stable references and no inferred lengths.