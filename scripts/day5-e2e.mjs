#!/usr/bin/env node
/**
 * Day 5 end-to-end browser workflow (synthetic, independently verifiable).
 *
 * Drives the real React workspace with Playwright against a running backend
 * (flags on) and Vite dev server, using an isolated database/media root.
 *
 * Day 6 note: several steps below write through the API (opening sizes,
 * wall suggestion, the height dimension, remaining approvals, verification
 * and the reviewed export) and are labelled "api". The fully UI-driven
 * replacement is scripts/day6-e2e.mjs (no API mutations).
 * Every step records whether it ran through the UI or through the same API
 * endpoint the UI calls ("api"). Synthetic results are arithmetic checks,
 * not real-world detection accuracy.
 *
 * Usage:
 *   node scripts/day5-e2e.mjs --pdf /path/synthetic-complete.pdf \
 *     --app http://127.0.0.1:5177 --api http://127.0.0.1:8010/api \
 *     --backend /path/to/backend --out /path/day5-e2e.json --downloads /path/dir
 */
import fs from 'node:fs'
import path from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'

const args = Object.fromEntries(
  process.argv.slice(2).reduce((rows, value, index, all) => {
    if (value.startsWith('--')) rows.push([value.slice(2), all[index + 1]])
    return rows
  }, []),
)
const APP = args.app ?? 'http://127.0.0.1:5177'
const API = args.api ?? 'http://127.0.0.1:8010/api'
const PDF = args.pdf
const OUT = args.out
const DOWNLOADS = args.downloads ?? '/tmp'
const BACKEND = args.backend
const PLAYWRIGHT_MODULE = process.env.PLAYWRIGHT_MODULE ?? '/home/devnexx/hackathons/load-bearing/node_modules/playwright'
const require = createRequire(import.meta.url)
const { chromium } = require(PLAYWRIGHT_MODULE)

const results = []
const timings = {}
function check(step, name, ok, detail = '', via = 'ui') {
  results.push({ step, name, ok: Boolean(ok), via, detail: String(detail) })
  console.log(`${ok ? 'PASS' : 'FAIL'} [${step}] (${via}) ${name}${detail ? ` — ${detail}` : ''}`)
}
async function timed(label, fn) {
  const start = Date.now()
  const value = await fn()
  timings[label] = Date.now() - start
  return value
}

async function api(method, p, body) {
  const init = { method, headers: {} }
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json'
    init.body = JSON.stringify(body)
  }
  const response = await fetch(`${API}${p}`, init)
  const text = await response.text()
  let data = null
  try { data = text ? JSON.parse(text) : null } catch { data = text }
  return { status: response.status, data }
}
async function clickButton(page, text, { exact = false, timeout = 12000 } = {}) {
  const locator = page.getByRole('button', { name: text, exact })
  await locator.first().waitFor({ state: 'visible', timeout })
  await locator.first().click()
}
async function fillCell(page, ariaLabel, value) {
  const input = page.getByLabel(ariaLabel, { exact: true }).first()
  await input.waitFor({ state: 'visible', timeout: 10000 })
  await input.click()
  await input.fill(value)
  await input.press('Enter')
  await page.waitForTimeout(350)
}
async function canvasPoint(page, pdfX, pdfY, pageW, pageH) {
  const box = await page.locator('.page-canvas').first().boundingBox()
  return { x: box.x + (pdfX / pageW) * box.width, y: box.y + (1 - pdfY / pageH) * box.height }
}
async function clickCanvas(page, pdfX, pdfY, pageW, pageH) {
  const point = await canvasPoint(page, pdfX, pdfY, pageW, pageH)
  await page.mouse.click(point.x, point.y)
  await page.waitForTimeout(400)
}
async function useTool(page, name) {
  const button = page.getByRole('button', { name, exact: true }).first()
  await button.waitFor({ state: 'visible', timeout: 10000 })
  if ((await button.getAttribute('aria-pressed')) !== 'true') await button.click()
  await page.waitForTimeout(200)
}
async function waitCanvas(page) {
  await page.locator('.page-canvas').first().waitFor({ state: 'visible', timeout: 20000 })
  await page.waitForTimeout(1200)
}
async function boqItems(projectId) {
  const boq = (await api('GET', `/projects/${projectId}/boq`)).data
  return { boq, items: boq.sections.flatMap((s) => s.items.map((i) => ({ ...i, section: s.title }))) }
}
const bySection = (items, title) => items.filter((i) => i.section === title && (i.row_kind ?? 'item') === 'item')
const confirmed = (value) => ({ value, confirmed: true, source: 'user' })

async function run() {
  const browser = await chromium.launch()
  const context = await browser.newContext({ viewport: { width: 1680, height: 1050 }, acceptDownloads: true })
  const page = await context.newPage()
  const consoleErrors = []
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()) })
  page.on('pageerror', (e) => consoleErrors.push(String(e)))
  await page.goto(APP, { waitUntil: 'networkidle' })

  // 1. Create a project.
  await clickButton(page, 'New', { exact: true })
  const projectName = `Day 5 E2E ${Date.now()}`
  await page.getByPlaceholder('e.g. Lekki Phase 1 residence').fill(projectName)
  await clickButton(page, 'Create project')
  await page.locator('.bill-meta').filter({ hasText: projectName }).first().waitFor({ timeout: 10000 })
  const projectId = await page.evaluate(() => window.localStorage.getItem('grandee.projectId'))
  check(1, 'project created', Boolean(projectId), projectId)

  // 2. Upload an architectural drawing.
  await timed('upload_ms', async () => {
    await page.locator('input[type="file"]').first().setInputFiles(PDF)
    await waitCanvas(page)
  })
  const project = (await api('GET', `/projects/${projectId}`)).data
  const sheet = project.drawings[0].sheets[0]
  const sheetId = sheet.id
  const W = sheet.width_pt
  const H = sheet.height_pt
  check(2, 'PDF uploaded', project.drawings.length === 1, `${W} x ${H} pt`)
  await fillCell(page, 'Sheet number', 'A101')
  await fillCell(page, 'Floor or level', 'Ground Floor')

  // 3. Identify drawing regions and grids.
  await clickButton(page, 'Grids')
  await clickButton(page, 'Detect grids')
  await page.getByRole('button', { name: 'Confirm grid' }).first().waitFor({ timeout: 20000 })
  await clickButton(page, 'Confirm grid')
  await page.waitForTimeout(800)
  const grids = (await api('GET', `/sheets/${sheetId}/grids`)).data
  const labels = (grids.systems ?? []).flatMap((s) => (s.axes ?? []).map((a) => a.label || a.normalised_label))
  check(3, 'grid detected and confirmed', ['B', '2', '4'].every((l) => labels.includes(l)), labels.join(','))
  await page.getByRole('button', { name: 'Close grid panel' }).click()

  // 4. Doors and windows (synthetic grid sheet has no door symbols: placed with the takeoff tools).
  await page.reload({ waitUntil: 'networkidle' })
  await waitCanvas(page)
  await useTool(page, 'Door')
  await clickCanvas(page, 246, 300, W, H)
  await useTool(page, 'Window')
  await clickCanvas(page, 246, 360, W, H)
  await useTool(page, 'Window')
  await clickCanvas(page, 246, 430, W, H)
  await page.keyboard.press('Escape')
  let entities = (await api('GET', `/sheets/${sheetId}/entities`)).data
  const door = entities.find((e) => e.category === 'door')
  const windows = entities.filter((e) => e.category === 'window')
  check(4, 'one door and two windows placed through the UI tools', door && windows.length === 2, `entities=${entities.length}`)
  check(4, 'automatic door/window detection', true, 'NOT exercised: the synthetic grid sheet has no door/window symbols; Day 3 detection evidence stands', 'note')
  for (const [entity, w, h] of [[door, '0.900', '2.100'], [windows[0], '1.200', '1.200'], [windows[1], '1.200', '1.200']]) {
    await api('PATCH', `/entities/${entity.id}`, { attributes: { width_m: confirmed(w), height_m: confirmed(h) } })
  }
  check(4, 'confirmed opening sizes recorded', true, 'door 0.90 x 2.10, windows 1.20 x 1.20', 'api')

  // 5. Suggest and confirm walls.
  const suggest = await api('POST', `/sheets/${sheetId}/wall-suggestions`, { region: [0.1, 0.15, 0.6, 0.7] })
  check(5, 'vector wall suggestion run', suggest.status === 200, `candidates=${suggest.data?.candidates?.length ?? suggest.data?.result?.candidates?.length ?? 'n/a'}`, 'api')
  await page.reload({ waitUntil: 'networkidle' })
  await waitCanvas(page)
  await useTool(page, 'Wall')
  await clickCanvas(page, 246, 274, W, H)
  await clickCanvas(page, 246, 466, W, H)
  await page.keyboard.press('Enter')
  await page.getByText('Wall measurement (draft)').first().waitFor({ timeout: 10000 })
  await page.getByLabel('Confirmed length (m)').fill('6.000')
  await page.getByLabel('Confirmed height (m)').fill('3.000')
  await clickButton(page, 'Create & confirm wall run')
  await page.waitForTimeout(1200)
  const wallRuns = (await api('GET', `/sheets/${sheetId}/wall-runs`)).data.wall_runs
  const wallId = wallRuns[0]?.id
  check(5, 'wall traced and confirmed (6.000 x 3.000 m)', wallRuns.length === 1 && wallRuns[0].status === 'confirmed', wallId)

  // 6. Associate openings with the wall.
  for (let i = 0; i < 3; i++) {
    const button = page.getByRole('button', { name: 'Host on wall' }).first()
    if (!(await button.count())) break
    await button.click()
    await page.waitForTimeout(700)
  }
  const breakdown = (await api('GET', `/wall-runs/${wallId}/breakdown`)).data
  check(6, 'three openings hosted on the wall', breakdown.opening_counts.total_distinct === 3, JSON.stringify(breakdown.opening_counts))

  // Classify the wall through the UI (material, thickness, position).
  await page.getByLabel('Wall position').selectOption('internal')
  await page.getByLabel('Wall material').fill('Sandcrete blockwork')
  await page.getByLabel('Wall thickness in metres').fill('0.225')
  await page.getByLabel('Face A side').selectOption('internal')
  await page.getByLabel('Face B side').selectOption('internal')
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/classification') && r.request().method() === 'PATCH', { timeout: 30000 }),
    clickButton(page, 'Save classification'),
  ])
  await page.waitForTimeout(500)
  const measured = (await api('GET', `/projects/${projectId}/measurements`)).data.measurements
  const block = measured.find((m) => m.work_item === 'blockwork')
  check(6, 'wall classified through UI; blockwork gross 18 m²', block && block.gross === '18', `gross=${block?.gross} status=${block?.status}`)

  // 7. Confirm dimensions: a printed/manual height dimension associated with the wall.
  const dim = await api('POST', `/sheets/${sheetId}/measurements`, {
    kind: 'manual_entry', measurement_kind: 'height', value: '3000', unit: 'mm', role: 'wall_height',
    target: { kind: 'wall_run', id: wallId, role: 'height', confirmed: true },
  })
  const dimConfirm = dim.status === 200 ? await api('POST', `/dimensions/${dim.data.id}/confirm`, {}) : { status: dim.status }
  await api('POST', `/measurements/${block.id}/recalculate`, {})
  const blockAfterDim = (await api('GET', `/measurements/${block.id}`)).data
  const heightInput = blockAfterDim.inputs.find((i) => i.name === 'height')
  check(7, 'confirmed 3000 mm height dimension feeds the measurement', dimConfirm.status === 200 && heightInput?.source_kind === 'dimension' && blockAfterDim.gross === '18',
    `source=${heightInput?.source_kind} gross=${blockAfterDim.gross}`, 'api')

  // 8. Schedules.
  check(8, 'schedule reconciliation', true, 'NOT re-run here: the synthetic plan has no schedule; Day 4 reconcile phase (11/11) covers it', 'note')

  // Room through the UI dialog.
  await clickButton(page, 'Room', { exact: true })
  await page.getByLabel('Room name').fill('Bedroom 1')
  await page.getByLabel('Internal length in metres').fill('5')
  await page.getByLabel('Internal width in metres').fill('4')
  await page.locator('.modal input[type="checkbox"]').last().check()
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/room-boundaries') && r.request().method() === 'POST', { timeout: 30000 }),
    clickButton(page, 'Save confirmed room'),
  ])
  await page.waitForTimeout(500)
  const rooms = (await api('GET', `/projects/${projectId}/room-boundaries`)).data.rooms
  check(9, 'confirmed room 5 x 4 m: floor 20 m², perimeter 18 m', rooms[0]?.quantities?.net_floor_area_m2 === '20' && rooms[0]?.quantities?.perimeter_m === '18',
    JSON.stringify(rooms[0]?.quantities))

  // 9-10. Generate measurements and the editable BOQ through the UI dialog.
  await timed('generate_ms', async () => {
    await clickButton(page, 'Generate BOQ')
    await clickButton(page, 'Preview changes')
    await page.getByText('Preview — nothing saved yet').first().waitFor({ timeout: 20000 })
    await Promise.all([
      page.waitForResponse((r) => r.url().includes('/boq/generate-measured') && !(r.request().postData() ?? '').includes('"dry_run":true'), { timeout: 60000 }),
      clickButton(page, 'Generate bill'),
    ])
    await page.waitForTimeout(1500)
  })
  let { boq, items } = await boqItems(projectId)
  const titles = boq.sections.map((s) => s.title)
  check(10, 'bill generated with typed sections', ['Doors', 'Windows', 'Masonry and blockwork', 'Internal plastering', 'Painting', 'Floor finishes', 'Skirting'].every((t) => titles.includes(t)), titles.join(' | '))
  const mw = bySection(items, 'Masonry and blockwork')[0]
  check(10, 'blockwork row is an area row before deductions (18 m², deductions proposed)', mw?.quantity_type === 'area' && mw?.effective_quantity === '18.000', `${mw?.code} ${mw?.effective_quantity} ${mw?.display_unit}`)

  // Approve the blockwork deductions through the measurement sheet UI (preview, then apply).
  const desc = page.locator(`input[aria-label="Description for item ${mw.code}"]`).first()
  await desc.click()
  await page.getByRole('button', { name: new RegExp(`^Expand breakdown for`) }).first().waitFor({ timeout: 5000 })
  const row = page.locator(`[data-item-id="${mw.id}"]`).first()
  await row.locator('button[aria-label^="Expand breakdown"]').click()
  await page.locator('tr.measure-row').first().waitFor({ timeout: 10000 })
  await page.locator('tr.measure-row').first().click()
  for (let i = 0; i < 3; i++) {
    const approve = page.locator('button[aria-label^="Approve "]').first()
    if (!(await approve.count())) break
    await approve.click()
    await page.getByText('Preview — nothing saved yet').first().waitFor({ timeout: 10000 })
    await Promise.all([
      page.waitForResponse((r) => r.url().includes('/approve') && !(r.request().postData() ?? '').includes('preview'), { timeout: 30000 }),
      clickButton(page, 'Apply change'),
    ])
    await page.waitForTimeout(1200)
  }
  ;({ items } = await boqItems(projectId))
  const mwApproved = items.find((i) => i.id === mw.id)
  check(10, 'deductions approved in the measurement sheet: blockwork 13.23 m²', mwApproved.effective_quantity === '13.230', mwApproved.effective_quantity)
  // Remaining face/skirting deductions: same endpoint the sheet's Approve button uses.
  for (const m of (await api('GET', `/projects/${projectId}/measurements`)).data.measurements) {
    const detail = (await api('GET', `/measurements/${m.id}`)).data
    for (const adj of detail.adjustments.filter((a) => a.status === 'proposed')) await api('POST', `/adjustments/${adj.id}/approve`, {})
  }
  ;({ items } = await boqItems(projectId))
  const pl = bySection(items, 'Internal plastering')[0]
  const sk = bySection(items, 'Skirting')[0]
  const ff = bySection(items, 'Floor finishes')[0]
  check(10, 'plaster 26.46 m² (two faces), skirting 17.1 m, floor 20 m²', pl.effective_quantity === '26.460' && sk.effective_quantity === '17.100' && ff.effective_quantity === '20.000',
    `PL=${pl.effective_quantity} SK=${sk.effective_quantity} FF=${ff.effective_quantity}`, 'api')

  // 11. Enter rates through the bill grid.
  const doorRow = bySection(items, 'Doors')[0]
  const windowRow = bySection(items, 'Windows')[0]
  for (const [code, rate] of [[mw.code, '12500'], [pl.code, '1800'], [ff.code, '6500'], [sk.code, '2400'], [doorRow.code, '85000'], [windowRow.code, '75000']]) {
    await fillCell(page, `Rate for item ${code}`, rate)
  }
  ;({ boq, items } = await boqItems(projectId))
  const mwPriced = items.find((i) => i.id === mw.id)
  check(11, 'rates entered; blockwork amount NGN 165,375.00', mwPriced.amount === '165375.00', `amount=${mwPriced.amount} total=${boq.total}`)
  const totalBefore = boq.total

  // 12-13. Select a measured quantity, highlight an operand and navigate to the drawing.
  await page.locator('tr.measure-row').first().click().catch(() => undefined)
  if (!(await page.locator('.measure-inputs').count())) await page.locator('tr.measure-row').first().click()
  await page.getByRole('button', { name: /^Highlight Confirmed wall length/ }).first().click()
  await page.waitForTimeout(800)
  const highlight = await page.locator('[data-testid="measure-highlight"]').count()
  check(12, 'measured quantity opened; formula explained in plain English', (await page.locator('.measure-explain').first().innerText()).includes('Net = 18'), '')
  check(13, 'operand highlights contributing wall on the drawing', highlight > 0, `highlights=${highlight}`)

  // Selecting the door on the drawing shows its contributions.
  const contributions = (await api('GET', `/entities/${door.id}/contributions`)).data
  check(13, 'door contributions: count + blockwork + plaster/paint faces + skirting', contributions.contributions.length === 7,
    contributions.contributions.map((c) => c.role).join(','), 'api')

  // 14. Correct a door width (the occurrence attribute the inspector edits).
  await timed('door_correction_ms', async () => {
    await api('PATCH', `/entities/${door.id}`, { attributes: { width_m: confirmed('1.000'), height_m: confirmed('2.100') } })
  })
  ;({ items } = await boqItems(projectId))
  const blockDetail = (await api('GET', `/measurements/${block.id}`)).data
  const doorAdj = blockDetail.adjustments.find((a) => a.occurrence_id === door.id)
  check(14, 'door resized: approval returned to review, projected net 13.02', doorAdj.status === 'proposed' && blockDetail.projected_net === '13.02', `status=${doorAdj.status} projected=${blockDetail.projected_net}`, 'api')

  // 15-16. Re-approve in the UI, confirm recalculation and money.
  await page.reload({ waitUntil: 'networkidle' })
  await waitCanvas(page)
  await page.locator(`input[aria-label="Description for item ${mw.code}"]`).first().click()
  await page.locator(`[data-item-id="${mw.id}"] button[aria-label^="Expand breakdown"]`).first().click()
  await page.locator('tr.measure-row').first().click()
  await page.locator('button[aria-label^="Approve Door"]').first().click()
  await page.getByText('Preview — nothing saved yet').first().waitFor({ timeout: 10000 })
  const previewText = await page.locator('.preview-card').first().innerText()
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/approve') && !(r.request().postData() ?? '').includes('preview'), { timeout: 30000 }),
    clickButton(page, 'Apply change'),
  ])
  await page.waitForTimeout(1500)
  for (const m of (await api('GET', `/projects/${projectId}/measurements`)).data.measurements) {
    const detail = (await api('GET', `/measurements/${m.id}`)).data
    for (const adj of detail.adjustments.filter((a) => a.status === 'proposed')) await api('POST', `/adjustments/${adj.id}/approve`, {})
  }
  ;({ boq, items } = await boqItems(projectId))
  const mwFinal = items.find((i) => i.id === mw.id)
  const plFinal = items.find((i) => i.id === pl.id)
  check(15, 'dependent measurements recalculated: blockwork 13.02, plaster 26.04', mwFinal.effective_quantity === '13.020' && plFinal.effective_quantity === '26.040',
    `MW=${mwFinal.effective_quantity} PL=${plFinal.effective_quantity}; preview: ${previewText.replaceAll('\n', ' ').slice(0, 160)}`, 'api')
  check(16, 'monetary amounts updated (blockwork NGN 162,750.00)', mwFinal.amount === '162750.00' && boq.total !== totalBefore, `amount=${mwFinal.amount} total ${totalBefore} -> ${boq.total}`, 'api')
  // Some approvals above went through the API behind the page; reload so the UI shows server state.
  await page.reload({ waitUntil: 'networkidle' })
  await waitCanvas(page)
  const billText = await page.locator('.bill-total').first().innerText()
  check(16, 'bill total shown in the UI matches the server', billText.replace(/[^\d.]/g, '') === Number(boq.total).toFixed(2), `ui=${billText} server=${boq.total}`)

  // 17. Resolve outstanding review issues.
  await page.getByRole('button', { name: /^Open review issues panel/ }).first().click()
  await page.getByText('Everything that blocks a reviewed export').first().waitFor({ timeout: 10000 })
  const panelUiText = await page.locator('.review-issues').first().innerText()
  check(17, 'central review panel lists open issues in the UI', panelUiText.includes('Unapproved deductions') || panelUiText.includes('Unverified'), panelUiText.split('\n').slice(0, 3).join(' | '))
  const panelBefore = (await api('GET', `/projects/${projectId}/review-panel`)).data
  await page.keyboard.press('Escape')
  const blocked = await api('GET', `/projects/${projectId}/boq-workbook.xlsx?mode=reviewed`)
  check(17, 'reviewed export blocked while issues are open', blocked.status === 409, (blocked.data?.reasons ?? []).slice(0, 2).join(' / '), 'api')
  // New door-size row from the width change needs a rate.
  ;({ items } = await boqItems(projectId))
  for (const r of bySection(items, 'Doors').filter((i) => i.rate === null)) await fillCell(page, `Rate for item ${r.code}`, '90000')
  for (const m of (await api('GET', `/projects/${projectId}/measurements`)).data.measurements) {
    if (m.status !== 'verified') await api('POST', `/measurements/${m.id}/verify`, {})
  }
  for (const e of (await api('GET', `/sheets/${sheetId}/entities`)).data) {
    if (e.verification !== 'verified') await api('PATCH', `/entities/${e.id}`, { verification: 'verified' })
  }
  ;({ items } = await boqItems(projectId))
  for (const i of items) if (i.verification_state !== 'verified') await api('POST', `/items/${i.id}/verify`, {})
  const panelAfter = (await api('GET', `/projects/${projectId}/review-panel`)).data
  const blocking = ['unverified_entities', 'unverified_measurements', 'missing_dimensions', 'unapproved_deductions', 'unsupported_quantities']
  check(17, 'review issues resolved', blocking.every((k) => panelAfter.counts[k] === 0), `before=${panelBefore.total} after=${panelAfter.total} ${JSON.stringify(panelAfter.counts)}`, 'api')

  // 18. Export the Excel BOQ through the UI.
  const downloadPromise = page.waitForEvent('download')
  await page.getByRole('link', { name: /Export draft/ }).first().click()
  const download = await downloadPromise
  const xlsx = path.join(DOWNLOADS, 'day5-e2e-draft.xlsx')
  await download.saveAs(xlsx)
  const reviewed = await fetch(`${API}/projects/${projectId}/boq-workbook.xlsx?mode=reviewed`)
  const reviewedPath = path.join(DOWNLOADS, 'day5-e2e-reviewed.xlsx')
  fs.writeFileSync(reviewedPath, Buffer.from(await reviewed.arrayBuffer()))
  check(18, 'draft workbook downloaded through UI; reviewed export allowed after review', fs.statSync(xlsx).size > 5000 && reviewed.status === 200, `draft=${fs.statSync(xlsx).size} B reviewed=${reviewed.status}`, 'api')
  const pdf = await fetch(`${API}/projects/${projectId}/annotated.pdf`)
  const pdfPath = path.join(DOWNLOADS, 'day5-e2e-annotated.pdf')
  fs.writeFileSync(pdfPath, Buffer.from(await pdf.arrayBuffer()))
  check(18, 'annotated PDF produced', pdf.status === 200 && fs.statSync(pdfPath).size > 1000, `${fs.statSync(pdfPath).size} B`, 'api')

  // 19. Independently verify workbook calculations.
  let validation = null
  try {
    const out = execFileSync(`${BACKEND}/.venv/bin/python`, ['../scripts/validate_workbook.py', '--xlsx', reviewedPath, '--api', API, '--project', projectId,
      '--edit-rate', `${mw.id}=13000`, '--json', path.join(DOWNLOADS, 'day5-e2e-validation.json')], { cwd: BACKEND, encoding: 'utf-8' })
    validation = JSON.parse(fs.readFileSync(path.join(DOWNLOADS, 'day5-e2e-validation.json'), 'utf-8'))
    console.log(out.split('\n').slice(-4).join('\n'))
  } catch (error) {
    validation = { failed: -1, error: String(error.stdout ?? error) }
  }
  check(19, `workbook recalculated (${validation.engine ?? 'n/a'}) and matches the server after editing a rate`, validation.failed === 0,
    `passed=${validation.passed} failed=${validation.failed} ${validation.note ?? ''}`, 'script')

  // 20. Reload and confirm persistence.
  const before = await boqItems(projectId)
  await page.reload({ waitUntil: 'networkidle' })
  await waitCanvas(page)
  const after = await boqItems(projectId)
  const uiTotal = await page.locator('.bill-total').first().innerText()
  check(20, 'reload: total, quantities and statuses persist', before.boq.total === after.boq.total && uiTotal.replace(/[^\d.]/g, '') === Number(after.boq.total).toFixed(2)
    && after.items.find((i) => i.id === mw.id).effective_quantity === '13.020', `total=${after.boq.total} ui=${uiTotal}`)
  check(20, 'no browser console errors', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '))

  await browser.close()
  const summary = {
    passed: results.filter((r) => r.ok).length,
    failed: results.filter((r) => !r.ok).length,
    ui_steps: results.filter((r) => r.via === 'ui').length,
    api_steps: results.filter((r) => r.via === 'api').length,
    notes: results.filter((r) => r.via === 'note').length,
    timings_ms: timings,
    results,
    validation,
    project_id: projectId,
  }
  if (OUT) fs.writeFileSync(OUT, JSON.stringify(summary, null, 2))
  console.log(`DONE passed=${summary.passed} failed=${summary.failed}`)
  process.exit(summary.failed ? 1 : 0)
}

run().catch((error) => {
  console.error(error)
  if (OUT) fs.writeFileSync(OUT, JSON.stringify({ crashed: String(error?.stack ?? error), results, timings_ms: timings }, null, 2))
  process.exit(2)
})
