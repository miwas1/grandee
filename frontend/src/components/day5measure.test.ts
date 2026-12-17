// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { BOQItem, BOQSection, ItemMeasurements, Measurement } from '../api/types'
import {
  deltaText,
  filterSections,
  formatMeasure,
  highlightBox,
  isMultiCellPaste,
  parseClipboardGrid,
  pastePatches,
  rowsToClipboard,
  sheetColumns,
} from '../lib/measure'
import { MeasurementSheet } from './MeasurementSheet'
import { MeasureHighlightOverlay } from './MeasuredBoqPanels'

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
  vi.unstubAllGlobals()
})

async function flush(rounds = 8) {
  for (let index = 0; index < rounds; index++) {
    await act(async () => {
      await Promise.resolve()
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }
}

function click(element: Element | null) {
  act(() => {
    element?.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }))
  })
}

function item(overrides: Partial<BOQItem> = {}): BOQItem {
  return {
    id: 'i1', section_id: 's1', code: 'MW.01', description: '225 mm Sandcrete blockwork walling', unit: 'm2', rate: '12500.00',
    quantity_adjustment: '0.000', adjustment_reason: '', override_quantity: null, override_reason: '', derived_quantity: '13.230',
    effective_quantity: '13.230', amount: '165375.00', linked_count: 0, verification_state: 'unverified', verified_at: null,
    verified_quantity: null, sort_order: 0, adjustments: [], updated_at: '', origin: 'generated', group_key: 'g', description_source: 'generated',
    flags: [], confirmed_count: 0, pending_count: 0, rejected_count: 0, quantity_type: 'area', quantity_path: 'measured', display_unit: 'm²',
    row_kind: 'item', excluded: false, measurement_count: 1, pending_measurements: 0, quantity_available: true, review_status: 'pending_verification',
    ...overrides,
  }
}

function measurement(): Measurement {
  return {
    id: 'm1', project_id: 'p1', work_item: 'blockwork', kind: 'wall_area', label: 'W1 blockwork', reference: 'W1 blockwork', description: '',
    quantity_type: 'area', unit: 'm2', display_unit: 'm²', formula_id: 'wall.gross_area_adjusted', formula_version: 1,
    formula_text: '(length + junction_adjustment) × height', basis: 'centreline', face: '', wall_run_id: 'w1', room_boundary_id: null,
    sheet_id: 'sheet1', drawing_reference: 'A101', drawing_revision: 'A', grid_reference: 'Axis B between 2 and 4', scope_key: 'x', spec: {},
    gross: '18', deductions: '4.77', additions: '0', net: '13.23', projected_net: '13.23', rounded_net: '13.23', rounding: { places: 2 },
    status: 'pending_verification', missing_inputs: [], issues: [], explanation: 'Gross = 18 m². Net = 18 − 4.77 + 0 = 13.23 m².', version: 4,
    verified_by: '', verified_at: null, boq_item_id: 'i1', include_in_boq: true, origin: 'generated', superseded_reason: '', updated_at: '',
    inputs: [
      { id: 'in1', name: 'length', label: 'Confirmed wall length (centreline)', quantity_type: 'length', unit: 'm', display_unit: 'm', value: '6',
        source_kind: 'wall_run', source_ref: {}, evidence_ids: [], sheet_id: 'sheet1', status: 'confirmed', note: '',
        highlight: { kind: 'wall', sheet_id: 'sheet1', points: [[0.2, 0.3], [0.2, 0.5]] } },
      { id: 'in2', name: 'height', label: 'Confirmed wall height', quantity_type: 'length', unit: 'm', display_unit: 'm', value: '3',
        source_kind: 'wall_run', source_ref: {}, evidence_ids: [], sheet_id: 'sheet1', status: 'confirmed', note: '', highlight: null },
    ],
    adjustments: [
      { id: 'a1', measurement_id: 'm1', kind: 'deduction', rule: 'opening', label: 'Door D01-1', occurrence_id: 'e1', opening_host_id: 'h1',
        wall_run_id: 'w1', face: '', unit: 'm2', width: '0.9', height: '2.1', depth: null, multiplier: 1, quantity: '1.89', dims_source: {},
        status: 'proposed', scope_key: 'opening:e1', stale_reason: '', approved_by: '', approved_at: null, reason: '', affects_faces: ['a', 'b'],
        highlight: { kind: 'opening', sheet_id: 'sheet1', bbox: [0.19, 0.35, 0.21, 0.37], occurrence_id: 'e1' }, history: [] },
    ],
    dependents: [], revisions: [], snapshots: [],
  }
}

describe('measured BOQ helpers', () => {
  it('formats pending values instead of zero', () => {
    expect(formatMeasure(null, 'm2')).toBe('pending')
    expect(formatMeasure('13.23', 'm2')).toBe('13.23 m²')
    expect(formatMeasure('26.46', 'm3')).toBe('26.46 m³')
  })

  it('parses spreadsheet clipboard blocks and maps them to rows', () => {
    const grid = parseClipboardGrid('A.01\tFirst\tm2\t1,200.50\r\nA.02\tSecond\tm\t\n')
    expect(grid).toEqual([['A.01', 'First', 'm2', '1,200.50'], ['A.02', 'Second', 'm', '']])
    expect(isMultiCellPaste('single')).toBe(false)
    expect(isMultiCellPaste('a\tb')).toBe(true)
    const rows = [item({ id: 'r1' }), item({ id: 'r2', quantity_path: 'count', unit: 'No.' })]
    const patches = pastePatches(rows, 'r1', 'code', grid)
    // Measured units follow the measurements; blank rate becomes null (not zero).
    expect(patches[0]).toEqual({ itemId: 'r1', patch: { code: 'A.01', description: 'First', rate: '1200.50' } })
    expect(patches[1]).toEqual({ itemId: 'r2', patch: { code: 'A.02', description: 'Second', unit: 'm', rate: null } })
    expect(rowsToClipboard([item({ quantity_available: false })]).split('\t')[3]).toBe('')
  })

  it('filters by search text and review status', () => {
    const sections: BOQSection[] = [
      { id: 's1', code: 'MW', title: 'Masonry', sort_order: 0, subtotal: '0', incomplete: false,
        items: [item(), item({ id: 'i2', description: 'Door', review_status: 'verified' })] },
    ]
    expect(filterSections(sections, 'door', 'all')[0].items.map((row) => row.id)).toEqual(['i2'])
    expect(filterSections(sections, '', 'attention')[0].items.map((row) => row.id)).toEqual(['i1'])
    expect(filterSections(sections, 'nothing', 'all')).toEqual([])
  })

  it('computes highlight boxes and deltas', () => {
    expect(highlightBox({ kind: 'wall', points: [[0.2, 0.3], [0.2, 0.5]] }, 0)).toEqual([0.2, 0.3, 0.2, 0.5])
    expect(highlightBox(null)).toBeNull()
    expect(deltaText('13.230', '13.020')).toBe('-0.21')
    expect(deltaText(null, '1')).toBe('new 1')
  })

  it('derives the measurement sheet columns from operands', () => {
    expect(sheetColumns(measurement())).toEqual({ number: '1', length: '6', width: null, height: '3' })
  })
})

describe('MeasurementSheet', () => {
  it('shows the sheet, explains the formula, highlights operands and previews an approval', async () => {
    const payload: ItemMeasurements = { item: item(), measurements: [measurement()], formula: 'Quantity = Σ net' }
    const calls: { url: string; body: unknown }[] = []
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : null
      calls.push({ url, body })
      if (url.endsWith('/items/i1/measurements')) return new Response(JSON.stringify(payload), { status: 200 })
      if (url.includes('/adjustments/a1/approve') && body?.preview) {
        return new Response(JSON.stringify({ measurements: [], items: [{ id: 'i1', code: 'MW.01', description: 'x', quantity_before: '18.000', quantity_after: '16.110', amount_before: '225000.00', amount_after: '201375.00' }], total_before: '225000.00', total_after: '201375.00', applied: false }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    }))
    const highlights: unknown[] = []
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    act(() => {
      root.render(
        createElement(QueryClientProvider, { client }, createElement(MeasurementSheet, {
          item: item(), projectId: 'p1', notify: () => undefined, onHighlight: (h) => highlights.push(h),
        })),
      )
    })
    await flush()
    expect(container.textContent).toContain('A101')
    expect(container.textContent).toContain('Axis B between 2 and 4')
    expect(container.textContent).toContain('13.23')
    // Open the measurement detail.
    click(container.querySelector('tr.measure-row'))
    await flush()
    expect(container.textContent).toContain('Net = 18 − 4.77 + 0 = 13.23 m²')
    // Selecting an operand highlights the contributing geometry.
    const lengthButton = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Confirmed wall length'))
    click(lengthButton ?? null)
    expect(highlights.at(-1)).toMatchObject({ kind: 'wall', sheet_id: 'sheet1' })
    // Approving shows a preview of dependent quantities first; nothing applied yet.
    click(container.querySelector('button[aria-label="Approve Door D01-1"]'))
    await flush()
    expect(container.textContent).toContain('Preview — nothing saved yet')
    expect(container.textContent).toContain('18.000 → 16.110')
    expect(calls.filter((c) => c.url.includes('/approve')).every((c) => (c.body as { preview?: boolean })?.preview === true)).toBe(true)
  })

  it('renders a highlight overlay for a wall', () => {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
    container.appendChild(svg)
    const svgRoot = createRoot(svg)
    act(() => {
      svgRoot.render(createElement(MeasureHighlightOverlay, {
        highlight: { kind: 'wall', points: [[0.1, 0.1], [0.5, 0.1]], label: 'W1' },
        toScreen: (p) => ({ x: p.x * 100, y: p.y * 100 }),
      }))
    })
    expect(svg.querySelector('polyline')?.getAttribute('points')).toBe('10,10 50,10')
    expect(svg.textContent).toContain('W1')
    act(() => svgRoot.unmount())
  })
})
