// @vitest-environment jsdom
/**
 * Day 6 regressions for the user-facing gaps found by the Day 6 audit.
 * Each block was written to fail before its fix.
 */
import fs from 'node:fs'
import path from 'node:path'
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import { TAKEOFF_KEYS } from '../api/queries'
import type { BOQ, Sheet, SpecChangePreview } from '../api/types'
import { pricingLabel, rateDecisionFor, skippedCategoriesText } from '../lib/bill'
import { ExportReviewedDialog } from './ExportReviewedDialog'
import { ReviewIssuesDialog } from './MeasuredBoqPanels'
import { SpecChangeDialog } from './SpecChangeDialog'
import { WallRunsSection } from './WallRunsSection'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  act(() => root.unmount())
  container.remove()
  vi.restoreAllMocks()
})

async function flush(rounds = 8) {
  for (let index = 0; index < rounds; index += 1) {
    await act(async () => {
      await Promise.resolve()
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }
}

function render(element: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  act(() => root.render(createElement(QueryClientProvider, { client }, element)))
}

function button(name: string | RegExp): HTMLButtonElement {
  const found = Array.from(container.querySelectorAll('button')).find((b) =>
    typeof name === 'string' ? b.textContent?.trim() === name : name.test(b.textContent ?? ''),
  )
  if (!found) throw new Error(`No button ${name}: ${Array.from(container.querySelectorAll('button')).map((b) => b.textContent).join(' | ')}`)
  return found as HTMLButtonElement
}

function click(element: Element) {
  act(() => {
    ;(element as HTMLElement).click()
  })
}

const SHEET: Sheet = {
  id: 'sheet-1',
  drawing_id: 'draw-1',
  page_number: 1,
  sheet_number: 'A101',
  title: 'Ground floor',
  revision: 'A',
  floor: 'Ground Floor',
  building: '',
  width_pt: 1000,
  height_pt: 700,
  rotation: 0,
  counts_toward_quantities: true,
  display_name: 'A101',
  full_label: 'A101 · Ground floor',
  entity_count: 0,
  linked_count: 0,
}

// ---------------------------------------------------------------------------
// D12 / D2: edits and analysis refresh review, contributions and measurements
// ---------------------------------------------------------------------------
describe('takeoff invalidation (D2, D12)', () => {
  it('refreshes the review panel, contributions, measurement sheets and wall lists after any correction', () => {
    const roots = TAKEOFF_KEYS.map((key) => key[0])
    for (const key of ['review-panel', 'contributions', 'item-measurements', 'measure-walls', 'wall-runs']) {
      expect(roots).toContain(key)
    }
  })
})

// ---------------------------------------------------------------------------
// D5: a partial sum is never presented as a completed priced bill
// ---------------------------------------------------------------------------
describe('pricing label (D5)', () => {
  const base = { sections: [], total: '620422.00', item_count: 8, incomplete: true, currency: 'NGN' } as unknown as BOQ
  it('labels a partial sum as a priced subtotal with the missing-rate count', () => {
    const label = pricingLabel({
      ...base,
      pricing: { priceable_count: 8, priced_count: 7, missing_rate_count: 1, missing_rate_items: [], zero_rate_count: 0, pending_quantity_count: 0, priced_item_ids: [], complete: false, total_label: 'Priced subtotal' },
    })
    expect(label.label).toBe('Priced subtotal')
    expect(label.detail).toBe('1 row without a rate')
  })
  it('reads Total only when complete; zero rates are priced', () => {
    const label = pricingLabel({
      ...base,
      pricing: { priceable_count: 8, priced_count: 8, missing_rate_count: 0, missing_rate_items: [], zero_rate_count: 2, pending_quantity_count: 0, priced_item_ids: [], complete: true, total_label: 'Total' },
    })
    expect(label).toEqual({ label: 'Total', detail: null })
  })
  it('mentions pending quantities', () => {
    const label = pricingLabel({
      ...base,
      pricing: { priceable_count: 3, priced_count: 1, missing_rate_count: 2, missing_rate_items: [], zero_rate_count: 0, pending_quantity_count: 1, priced_item_ids: [], complete: false, total_label: 'Priced subtotal' },
    })
    expect(label.detail).toBe('2 rows without a rate · 1 pending quantity')
  })
})

// ---------------------------------------------------------------------------
// Prompt 2 §2: the section selector reports what it did not generate
// ---------------------------------------------------------------------------
describe('door/window section selector (§2)', () => {
  it('explains skipped categories', () => {
    expect(skippedCategoriesText({ window: 2 })).toBe('2 windows not generated (Windows not selected).')
    expect(skippedCategoriesText({ door: 1, opening: 3 })).toBe(
      '1 door not generated (Doors not selected). 3 unclassified openings not generated (needs both Doors and Windows).',
    )
    expect(skippedCategoriesText({})).toBe('')
  })
})

// ---------------------------------------------------------------------------
// Prompt 2 §3: an auditable rate decision when an opening moves to a new row
// ---------------------------------------------------------------------------
const PREVIEW: SpecChangePreview = {
  moves_row: true,
  old_item: { id: 'i1', code: 'D.01', description: 'Door, untagged. Size: 900 x 2100 mm.', rate: '85000.00', rate_status: 'priced', count_before: 1, count_after: 0, removed: false },
  new_item: { id: null, code: null, description: 'Door, untagged. Size: 1000 x 2100 mm.', rate: null, rate_status: 'unpriced', count_before: 0, count_after: 1 },
  requires_rate_decision: true,
  can_reuse_rate: true,
  invalidated_approvals: [
    { id: 'a1', label: 'Door D01-1', measurement: 'W1 blockwork', measurement_id: 'm1', before: 'approved', after: 'proposed', quantity: '2.1', unit: 'm2' },
  ],
  measurements: [],
  items: [{ id: 'mw', code: 'MW.01', description: 'Blockwork', quantity_before: '13.230', quantity_after: '15.120', amount_before: '165375.00', amount_after: '189000.00' }],
  total_before: '619043.00',
  total_after: '558668.00',
  applied: false,
}

describe('rate decision (§3)', () => {
  it('validates the choice before saving', () => {
    expect(rateDecisionFor('', '', '85000.00')).toEqual({ error: 'Choose what happens to the new row’s rate.' })
    expect(rateDecisionFor('reuse', '', '85000.00')).toEqual({ decision: { mode: 'reuse' } })
    expect(rateDecisionFor('reuse', '', null)).toEqual({ error: 'The previous row has no rate to reuse.' })
    expect(rateDecisionFor('replace', 'abc', '1')).toEqual({ error: 'Enter the replacement rate as a number (0 is allowed).' })
    expect(rateDecisionFor('replace', '0', '1')).toEqual({ decision: { mode: 'replace', rate: '0' } })
    expect(rateDecisionFor('replace', '90,000', '1')).toEqual({ decision: { mode: 'replace', rate: '90000' } })
    expect(rateDecisionFor('leave_unpriced', '', '1')).toEqual({ decision: { mode: 'leave_unpriced' } })
  })

  it('shows old and new rows, counts, quantities and invalidated approvals, and needs a deliberate choice', () => {
    const onConfirm = vi.fn()
    render(createElement(SpecChangeDialog, { preview: PREVIEW, currency: 'NGN', busy: false, onCancel: vi.fn(), onConfirm }))
    const text = container.textContent ?? ''
    expect(text).toContain('D.01')
    expect(text).toContain('1 → 0')
    expect(text).toContain('Size: 1000 x 2100 mm')
    expect(text).toContain('0 → 1')
    expect(text).toContain('W1 blockwork')
    expect(text).toContain('approved → proposed')
    expect(text).toContain('13.230 → 15.120')
    expect(text).toContain('619043.00')
    const apply = button(/Apply change/)
    expect(apply.disabled).toBe(true)
    const reuse = container.querySelector<HTMLInputElement>('input[value="reuse"]')!
    click(reuse)
    expect(button(/Apply change/).disabled).toBe(false)
    click(button(/Apply change/))
    expect(onConfirm).toHaveBeenCalledWith({ mode: 'reuse' })
  })

  it('offers no reuse when the old row has no rate', () => {
    render(
      createElement(SpecChangeDialog, {
        preview: { ...PREVIEW, can_reuse_rate: false, old_item: { ...PREVIEW.old_item!, rate: null, rate_status: 'unpriced' } },
        currency: 'NGN',
        busy: false,
        onCancel: vi.fn(),
        onConfirm: vi.fn(),
      }),
    )
    expect(container.querySelector('input[value="reuse"]')).toBeNull()
  })
})

// ---------------------------------------------------------------------------
// D5 / §3 / §5: reviewed export — explicit quantity-only choice, no duplicate submissions
// ---------------------------------------------------------------------------
describe('reviewed export dialog', () => {
  it('requires choosing quantity-only when rates are missing and blocks double submission', async () => {
    let resolve: () => void = () => undefined
    const onExport = vi.fn(() => new Promise<void>((r) => (resolve = r)))
    render(
      createElement(ExportReviewedDialog, {
        missingRateCount: 2,
        currency: 'NGN',
        onClose: vi.fn(),
        onExport,
      }),
    )
    expect((container.textContent ?? '')).toContain('2 rows without a rate')
    const priced = container.querySelector<HTMLInputElement>('input[value="priced"]')!
    expect(priced.disabled).toBe(true)
    click(container.querySelector<HTMLInputElement>('input[value="quantity_only"]')!)
    click(button(/Export reviewed/))
    click(button(/Exporting|Export reviewed/))
    expect(onExport).toHaveBeenCalledTimes(1)
    expect(onExport).toHaveBeenCalledWith('quantity_only')
    await act(async () => resolve())
  })
})

// ---------------------------------------------------------------------------
// D8: bulk completion of approvals and verification from the review panel
// ---------------------------------------------------------------------------
describe('review panel bulk actions (D8)', () => {
  it('previews then applies bulk approval of proposed deductions', async () => {
    vi.spyOn(api, 'reviewPanel').mockResolvedValue({
      groups: {
        unapproved_deductions: [{ target: { type: 'adjustment', id: 'a1' }, message: 'W1 blockwork: Door is proposed.' }],
        unverified_measurements: [],
        unverified_entities: [],
      },
      counts: { unapproved_deductions: 5, unverified_measurements: 0, unverified_entities: 0 },
      total: 5,
      note: 'Application-level review status only.',
    } as never)
    const bulk = vi.spyOn(api, 'approveAdjustmentsBulk').mockImplementation(async (_projectId, body) =>
      body.preview
        ? ({ items: [{ id: 'mw', code: 'MW.01', description: 'Blockwork', quantity_before: '18.000', quantity_after: '13.230' }], measurements: [], total_before: '1', total_after: '2', applied: false } as never)
        : ({ approved: 5, approved_ids: [], skipped: [] } as never),
    )
    render(createElement(ReviewIssuesDialog, { projectId: 'p1', onClose: vi.fn(), onOpenTarget: vi.fn() }))
    await flush()
    click(button(/Approve 5 deductions/))
    await flush()
    expect(bulk).toHaveBeenCalledWith('p1', { preview: true })
    expect(container.textContent).toContain('18.000 → 13.230')
    click(button(/Apply approvals/))
    await flush()
    expect(bulk).toHaveBeenLastCalledWith('p1', {})
    expect(container.textContent).toContain('5 approved')
  })
})

// ---------------------------------------------------------------------------
// D1 / D16: a wall run accepted from a suggestion can be classified and its junctions reviewed
// ---------------------------------------------------------------------------
describe('wall runs list (D1, D16)', () => {
  it('lists accepted wall runs, opens classification and reviews junctions', async () => {
    vi.spyOn(api, 'day4Status').mockResolvedValue({ wall_measurements_enabled: true } as never)
    vi.spyOn(api, 'measureStatus').mockResolvedValue({ measured_boq_enabled: true } as never)
    vi.spyOn(api, 'listWallRuns').mockResolvedValue({
      sheet_id: SHEET.id,
      wall_runs: [{ id: 'wr1', reference: 'W-EXT-1', status: 'confirmed', source_entity_id: null, length_m: '10.900', height_m: '2.400' }],
    } as never)
    vi.spyOn(api, 'wallBreakdown').mockResolvedValue({
      wall_run: { id: 'wr1', reference: 'W-EXT-1', status: 'confirmed', grid_reference: '' },
      faces: [{}, {}],
      opening_counts: { total_distinct: 0, doors: 0, windows: 0 },
      host_openings: [],
      draft_measurement: { gross_area_per_face_m2: '26.16', faces: [] },
    } as never)
    vi.spyOn(api, 'listJunctions').mockResolvedValue({
      junctions: [{ id: 'j1', key: 'k', kind: 'corner', status: 'proposed', point: [0.5, 0.5], members: [{ wall_id: 'wr1' }, { wall_id: 'wr2' }], through_wall_id: null, confirmed_by: '', sheet_id: SHEET.id }],
    } as never)
    const review = vi.spyOn(api, 'reviewJunction').mockResolvedValue({ junction: {}, changes: [] } as never)
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ sheet_id: SHEET.id, walls: [] }))))
    render(createElement(WallRunsSection, { sheet: SHEET, entities: [] }))
    await flush()
    expect(container.textContent).toContain('W-EXT-1')
    click(button(/W-EXT-1/))
    await flush()
    expect(container.querySelector('[aria-label="Wall material"]')).not.toBeNull()
    expect(container.textContent).toContain('corner')
    click(button(/Confirm junction/))
    await flush()
    expect(review).toHaveBeenCalledWith('j1', { status: 'confirmed', by: 'QS' })
    vi.unstubAllGlobals()
  })
})

// ---------------------------------------------------------------------------
// D6 / D7: dialogs and the bill toolbar stay usable at 1680 x 1050
// ---------------------------------------------------------------------------
describe('layout (D6, D7)', () => {
  const css = fs.readFileSync(path.resolve(__dirname, '../index.css'), 'utf-8')
  const block = (selector: string) => {
    const start = css.indexOf(`${selector} {`)
    return start < 0 ? '' : css.slice(start, css.indexOf('}', start))
  }
  it('modal is height-limited and scrolls', () => {
    expect(block('.modal')).toMatch(/max-height:/)
    expect(block('.modal')).toMatch(/overflow-y:\s*auto/)
  })
  it('bill toolbar wraps inside the bill panel', () => {
    expect(block('.bill-actions')).toMatch(/flex-wrap:\s*wrap/)
  })
})

// ---------------------------------------------------------------------------
// D2: a first analysis stops at review unless the QS opts in
// ---------------------------------------------------------------------------
import { defaultSetup } from '../lib/analysis'

describe('analysis defaults (D2)', () => {
  it('does not auto-apply detections by default even when the server default is on', () => {
    const setup = defaultSetup({
      sheets: [{ id: 's1', counts_toward_quantities: true }],
      categories: ['door', 'window'],
      default_detectors: ['A'],
      min_score_default: 0.5,
      auto_apply_default: true,
      generate_boq_default: true,
    } as never)
    expect(setup.autoApply).toBe(false)
  })
})

// ---------------------------------------------------------------------------
// Prompt 2 §1: derive an internal floor boundary; refusal keeps the area pending
// ---------------------------------------------------------------------------
import { RoomDeriveSection } from './RoomDeriveSection'

describe('room boundary derive (§1)', () => {
  it('shows the refusal reason when calibration is missing', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'A confirmed calibration covering this room is required (no_calibration).' }), { status: 409 })))
    render(createElement(RoomDeriveSection, { sheetId: 's1', roomKey: 'r1', roomName: 'Bedroom' }))
    click(button(/Derive internal boundary/))
    await flush()
    expect(container.textContent).toContain('A confirmed calibration covering this room is required')
    expect(container.textContent).not.toContain('Accept boundary')
    vi.unstubAllGlobals()
  })

  it('offers accept, edit and reject for a derived boundary; reject excludes it', async () => {
    const derived = {
      id: 'b1', name: 'Bedroom', status: 'proposed', source: 'derived_faces', outer: [['0', '0'], ['4', '0'], ['4', '3'], ['0', '3']], holes: [],
      quantities: { net_floor_area_m2: '12', perimeter_m: '14', skirting_perimeter_m: '14' },
    }
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).endsWith('/derive')) return new Response(JSON.stringify(derived))
      const body = JSON.parse(String(init?.body ?? '{}'))
      return new Response(JSON.stringify({ room: { ...derived, status: body.reject ? 'superseded' : body.confirm ? 'confirmed' : 'proposed' } }))
    })
    vi.stubGlobal('fetch', fetchMock)
    render(createElement(RoomDeriveSection, { sheetId: 's1', roomKey: 'r1', roomName: 'Bedroom' }))
    click(button(/Derive internal boundary/))
    await flush()
    expect(container.textContent).toContain('Floor 12 m²')
    expect(button(/Accept boundary/)).toBeTruthy()
    expect(button(/Edit to L × W/).disabled).toBe(true)
    click(button(/Reject/))
    await flush()
    const last = fetchMock.mock.calls.at(-1)!
    expect(String(last[0])).toBe('/api/room-boundaries/b1')
    expect(JSON.parse(String(last[1]?.body))).toMatchObject({ reject: true })
    expect(container.textContent).toContain('kept as evidence')
    vi.unstubAllGlobals()
  })
})
