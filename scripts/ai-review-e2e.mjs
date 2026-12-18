#!/usr/bin/env node
/**
 * Browser end-to-end check for the optional AI review experiment.
 *
 * Starts a local mock Anthropic Messages endpoint (no real network, no paid
 * calls) and drives the UI: consent, plan/estimate, verify run, accept group,
 * undo, split/merge, reject candidate and the independent omissions mode.
 *
 * Usage (isolated backend + Vite already running):
 *   GRANDEE_CLAUDE_BASE_URL=http://127.0.0.1:8791/v1/messages \
 *   PLAYWRIGHT_MODULE=/path/to/node_modules/playwright \
 *   node scripts/ai-review-e2e.mjs --app http://127.0.0.1:5181 \
 *     --api http://127.0.0.1:8021/api --pdf samples/Grandee-demo.pdf \
 *     --out private/final-extraction/ai-review-e2e.json
 */
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import { createRequire } from 'node:module'

const args = Object.fromEntries(
  process.argv.slice(2).reduce((rows, value, index, all) => {
    if (value.startsWith('--')) rows.push([value.slice(2), all[index + 1]])
    return rows
  }, []),
)
const APP = args.app ?? 'http://127.0.0.1:5181'
const API = args.api ?? 'http://127.0.0.1:8021/api'
const PDF = path.resolve(args.pdf ?? 'samples/Grandee-demo.pdf')
const OUT = args.out ?? 'private/final-extraction/ai-review-e2e.json'
const PORT = Number(args.mockPort ?? 8791)
const PLAYWRIGHT_MODULE = process.env.PLAYWRIGHT_MODULE ?? 'playwright'
const require = createRequire(import.meta.url)
const { chromium } = require(PLAYWRIGHT_MODULE)

const results = []
const mockRequests = []
function check(step, name, ok, detail = '') {
  results.push({ step, name, ok: Boolean(ok), detail: String(detail) })
  console.log(`${ok ? 'PASS' : 'FAIL'} [${step}] ${name}${detail ? ` — ${detail}` : ''}`)
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

function reply(text) {
  return {
    id: 'msg_mock',
    type: 'message',
    role: 'assistant',
    model: 'claude-opus-5-5',
    content: [{ type: 'text', text }],
    stop_reason: 'end_turn',
    usage: { input_tokens: 900, output_tokens: 120 },
  }
}

function parsePrimaryIds(prompt) {
  const start = prompt.indexOf('Candidates to assess (primary, numbered in the overlay):')
  const end = prompt.indexOf('Adjacent context candidates (do NOT assess these')
  if (start < 0) return []
  const section = prompt.slice(start, end > start ? end : undefined)
  const ids = []
  for (const line of section.split('\n')) {
    const match = line.match(/^- number \d+ \| id ([^|]+) \| proposed (\w+)/)
    if (match) ids.push({ id: match[1].trim(), category: match[2].trim() })
  }
  return ids
}

function mockResponse(body) {
  const content = body?.messages?.[0]?.content ?? []
  const prompt = content.filter((b) => b.type === 'text').map((b) => b.text).join('\n')
  const imageCount = content.filter((b) => b.type === 'image').length
  if (prompt.includes('grandee-ai-review-omissions-v1')) {
    return reply(JSON.stringify({ openings: [], notes: 'Mock: no missed openings in this tile.' }))
  }
  const primary = parsePrimaryIds(prompt)
  const assessments = primary.map((row) => ({
    candidate_id: row.id,
    likely_type: row.category,
    is_false_positive: false,
    physical_group_id: 'g1',
    confidence: 0.91,
    evidence: `Mock visual evidence for ${row.id} (${imageCount} images reviewed).`,
    ambiguity: false,
    ambiguity_reasons: [],
    recommended_action: 'keep',
  }))
  const allWindows = primary.length > 1 && primary.every((row) => row.category === 'window')
  const groups = primary.length
    ? [
        {
          group_id: 'g1',
          candidate_ids: primary.map((row) => row.id),
          physical_assembly: allWindows ? 'multi_pane_window' : 'single_opening',
          likely_type: primary[0].category,
          confidence: 0.88,
          evidence: allWindows
            ? 'Mock: adjacent lights share one outer frame.'
            : 'Mock: one opening in this crop.',
          ambiguity: false,
          recommended_action: allWindows ? 'keep_as_group' : 'keep',
        },
      ]
    : []
  return reply(JSON.stringify({ candidate_assessments: assessments, proposed_groups: groups, notes: 'Mock verification.' }))
}

async function startMock() {
  const server = http.createServer((request, response) => {
    if (request.method !== 'POST') {
      response.writeHead(404).end()
      return
    }
    let raw = ''
    request.on('data', (chunk) => (raw += chunk))
    request.on('end', () => {
      let body = {}
      try {
        body = JSON.parse(raw)
      } catch {
        /* ignore */
      }
      mockRequests.push({
        model: body.model,
        output_config: body.output_config,
        images: (body.messages?.[0]?.content ?? []).filter((b) => b.type === 'image').length,
        prompt_version: String(body.messages?.[0]?.content?.at(-1)?.text ?? '').match(/grandee-ai-review-[a-z]+-v\d+/)?.[0] ?? '',
      })
      response.writeHead(200, { 'content-type': 'application/json' })
      response.end(JSON.stringify(mockResponse(body)))
    })
  })
  await new Promise((resolve) => server.listen(PORT, '127.0.0.1', resolve))
  return server
}

async function get(p) {
  const response = await fetch(`${API}${p}`)
  const text = await response.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = text
  }
  return { status: response.status, data }
}

async function canvasPoint(page, pdfX, pdfY, pageW, pageH) {
  const box = await page.locator('.page-canvas').first().boundingBox()
  return { x: box.x + (pdfX / pageW) * box.width, y: box.y + (1 - pdfY / pageH) * box.height }
}
async function clickCanvas(page, pdfX, pdfY, pageW, pageH) {
  const point = await canvasPoint(page, pdfX, pdfY, pageW, pageH)
  await page.mouse.click(point.x, point.y)
  await page.waitForTimeout(500)
}
async function useTool(page, name) {
  const button = page.getByRole('button', { name, exact: true }).first()
  await button.waitFor({ state: 'visible', timeout: 10000 })
  if ((await button.getAttribute('aria-pressed')) !== 'true') await button.click()
  await page.waitForTimeout(200)
}

async function main() {
  const mock = await startMock()
  const browser = await chromium.launch({ headless: true })
  const context = await browser.newContext({ viewport: { width: 1680, height: 1050 } })
  const page = await context.newPage()
  const consoleErrors = []
  const failedResponses = []
  page.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push(m.text())
  })
  page.on('pageerror', (e) => consoleErrors.push(String(e)))
  page.on('response', (r) => {
    if (r.status() >= 400 && r.url().includes('/api/')) {
      failedResponses.push(`${r.status()} ${r.request().method()} ${r.url().replace(/^https?:\/\/[^/]+/, '')}`)
    }
  })
  try {
    await page.goto(APP, { waitUntil: 'domcontentloaded' })
    await page.getByRole('button', { name: 'New', exact: true }).first().waitFor({ timeout: 30000 })

    // 1. Project + drawing + markers through the UI.
    await page.getByRole('button', { name: 'New', exact: true }).first().click()
    await page.getByPlaceholder('e.g. Lekki Phase 1 residence').fill(`AI review e2e ${Date.now()}`)
    await page.getByRole('button', { name: 'Create project' }).click()
    await page.locator('.bill-meta').first().waitFor({ timeout: 15000 })
    const projectId = await page.evaluate(() => window.localStorage.getItem('grandee.projectId'))
    await page.locator('input[type="file"]').first().setInputFiles(PDF)
    await page.locator('.page-canvas').first().waitFor({ state: 'visible', timeout: 30000 })
    await page.waitForTimeout(1500)
    const project = (await get(`/projects/${projectId}`)).data
    const sheet = project.drawings[0].sheets[0]
    const W = sheet.width_pt
    const H = sheet.height_pt
    check(1, 'project created and PDF uploaded', Boolean(projectId) && project.drawings.length === 1, `${W} x ${H} pt`)

    await useTool(page, 'Window')
    await clickCanvas(page, 200, 300, W, H)
    await useTool(page, 'Window')
    await clickCanvas(page, 215, 300, W, H)
    await useTool(page, 'Door')
    await clickCanvas(page, 430, 560, W, H)
    await page.keyboard.press('Escape')
    const entitiesBefore = (await get(`/sheets/${sheet.id}/entities`)).data
    check(2, 'three opening occurrences placed in the UI', entitiesBefore.length === 3, entitiesBefore.map((e) => e.category).join(','))

    // 2. Open Analyse → AI Review, grant consent.
    await page.getByRole('button', { name: /Analyse/ }).first().click()
    await page.getByRole('tab', { name: 'AI Review' }).click()
    await page.getByText(/candidates? in \d+ spatial group/).waitFor({ timeout: 30000 })
    const consent = page.locator('.ai-review-consent input[type="checkbox"]').first()
    if (!(await consent.isChecked())) {
      await consent.click()
      await page.waitForTimeout(1200)
    }
    const runButton = page.getByRole('button', { name: /Run AI Review/ }).first()
    await page.waitForFunction(() => {
      const button = Array.from(document.querySelectorAll('button')).find((b) => /Run AI Review/.test(b.textContent ?? ''))
      return Boolean(button && !button.disabled)
    }, { timeout: 30000 })
    const planText = await page.locator('.ai-review-plan').innerText()
    check(3, 'plan shows candidates, spatial groups and estimated cost', /candidate/.test(planText) && /estimated cost/.test(planText), planText.replace(/\s+/g, ' ').slice(0, 160))

    // 3. Run verification.
    await runButton.click()
    await page.getByText('Original vs proposed').waitFor({ timeout: 60000 })
    const resultText = await page.locator('.ai-review-result').innerText()
    check(4, 'verify run shows summary, comparison and suggested groups', /Suggested physical assemblies/.test(resultText) && /Likely false positives/.test(resultText) && /Accept group/.test(resultText), resultText.replace(/\s+/g, ' ').slice(0, 200))
    check(5, 'mock received structured-output multi-image verification calls', mockRequests.length >= 1 && mockRequests.every((r) => r.output_config?.format?.type === 'json_schema') && mockRequests.some((r) => r.images === 2), JSON.stringify(mockRequests.slice(0, 3)))
    const crops = await page.locator('.ai-review-result img.ai-review-crop').count()
    check(6, 'clean and numbered overlay crops are displayed', crops >= 2, `${crops} image(s)`)
    const entitiesAfterRun = (await get(`/sheets/${sheet.id}/entities`)).data
    check(7, 'a run never changes occurrences automatically', entitiesAfterRun.length === 3 && entitiesAfterRun.every((e) => e.verification === 'unverified' && !e.duplicate_of_id), '3 unverified occurrences unchanged')

    // 4. Accept the multi-candidate group and undo it.
    const acceptButtons = page.getByRole('button', { name: /Accept group/ })
    const acceptCount = await acceptButtons.count()
    check(8, 'only opening groups offer Accept group', acceptCount >= 1, `${acceptCount} accept button(s)`)
    await acceptButtons.first().click()
    await page.getByText('Decision history').waitFor({ timeout: 20000 })
    await page.waitForTimeout(800)
    const merged = (await get(`/sheets/${sheet.id}/entities`)).data
    const absorbed = merged.filter((e) => e.duplicate_of_id)
    const kept = merged.filter((e) => !e.duplicate_of_id)
    check(9, 'accepting a group merges occurrences into one unverified opening', absorbed.length >= 1 && kept.every((e) => e.verification === 'unverified'), `absorbed=${absorbed.length} kept=${kept.length}`)

    await page.getByRole('button', { name: /Undo latest decision/ }).click()
    await page.waitForTimeout(1000)
    const restored = (await get(`/sheets/${sheet.id}/entities`)).data
    check(10, 'undo restores merged occurrences and keeps the audit entry', restored.every((e) => !e.duplicate_of_id && e.verification === 'unverified'), `duplicates=${restored.filter((e) => e.duplicate_of_id).length}`)
    check(11, 'decision history keeps the undone audit row', /Undone/.test(await page.locator('.ai-review-decisions').innerText()), 'audit row present')

    // 5. Reject a candidate, then undo.
    const rejectButtons = page.getByRole('button', { name: /Reject occurrence/ })
    if (await rejectButtons.count()) {
      await rejectButtons.first().click()
      await page.waitForTimeout(1000)
      const afterReject = (await get(`/sheets/${sheet.id}/entities`)).data
      check(12, 'rejecting a candidate occurrence marks it rejected', afterReject.some((e) => e.verification === 'rejected'), `rejected=${afterReject.filter((e) => e.verification === 'rejected').length}`)
      await page.getByRole('button', { name: /Undo latest decision/ }).click()
      await page.waitForTimeout(1000)
      const afterUndo = (await get(`/sheets/${sheet.id}/entities`)).data
      check(13, 'undo restores the rejected occurrence', afterUndo.every((e) => e.verification === 'unverified'), `rejected=${afterUndo.filter((e) => e.verification === 'rejected').length}`)
    } else {
      check(12, 'candidate reject control present', false, 'no Reject occurrence button')
    }

    // 6. Split and merge a group (result-level suggestions).
    const splitSummary = page.locator('.ai-review-details summary', { hasText: 'Split group' }).first()
    if (await splitSummary.count()) {
      await splitSummary.click()
      const firstSplitCheck = page.locator('.ai-review-split-list input[type="checkbox"]').first()
      await firstSplitCheck.check()
      await page.getByRole('button', { name: /Split selected into a new group/ }).first().click()
      await page.waitForTimeout(1000)
      const groupsAfterSplit = await page.locator('.ai-review-group-card').count()
      check(14, 'split creates a new suggested group', groupsAfterSplit >= 3, `${groupsAfterSplit} group card(s) incl. spatial`)
      const mergeButton = page.getByRole('button', { name: 'Merge', exact: true }).first()
      if (await mergeButton.count()) {
        await mergeButton.click()
        await page.waitForTimeout(1000)
        check(15, 'merge combines suggested groups', /Merged groups/.test(await page.locator('.ai-review-decisions').innerText()), 'merge audited')
      }
    } else {
      check(14, 'split control present', false, 'no Split group control')
    }

    // 7. Independent omissions mode.
    await page.locator('#ai-review-mode').selectOption('omissions')
    await page.waitForTimeout(1500)
    const runOmissions = page.getByRole('button', { name: /Run AI Review/ }).first()
    await page.waitForFunction(() => {
      const button = Array.from(document.querySelectorAll('button')).find((b) => /Run AI Review/.test(b.textContent ?? ''))
      return Boolean(button && !button.disabled)
    }, { timeout: 30000 })
    await runOmissions.click()
    await page.getByText('Potential missed openings').first().waitFor({ timeout: 60000 })
    await page.waitForTimeout(800)
    const omissionText = await page.locator('.ai-review-result').innerText()
    check(16, 'omissions mode displays potential missed openings separately', /No validated omissions were proposed/.test(omissionText) && /Potential missed openings/.test(omissionText), 'separate section shown')
    const entitiesFinal = (await get(`/sheets/${sheet.id}/entities`)).data
    check(17, 'omissions mode adds no occurrence automatically', entitiesFinal.length === 3, `${entitiesFinal.length} occurrence(s)`)

    check(18, 'no console errors or failed API responses', consoleErrors.length === 0 && failedResponses.length === 0, `${consoleErrors.length} console / ${failedResponses.length} failed`)
    if (consoleErrors.length) console.log('console:', consoleErrors.slice(0, 5))
    if (failedResponses.length) console.log('failed:', failedResponses.slice(0, 5))
  } finally {
    await browser.close()
    await new Promise((resolve) => mock.close(resolve))
  }
  const summary = { passed: results.filter((r) => r.ok).length, failed: results.filter((r) => !r.ok).length, results, mock_requests: mockRequests }
  fs.mkdirSync(path.dirname(OUT), { recursive: true })
  fs.writeFileSync(OUT, JSON.stringify(summary, null, 2))
  console.log(`\n${summary.passed} passed, ${summary.failed} failed`)
  process.exitCode = summary.failed ? 1 : 0
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
