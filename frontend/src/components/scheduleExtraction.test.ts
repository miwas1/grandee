// @vitest-environment jsdom
import { act, createElement, useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type {
  ScheduleExtractionRunPayload,
  ScheduleRecordPayload,
  ScheduleTablePayload,
  Sheet,
} from '../api/types'
import { useScheduleWorkspace } from '../hooks/useScheduleWorkspace'
import { SchedulePanel } from './SchedulePanel'
import { ScheduleOverlay } from './ScheduleOverlay'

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

const sheet: Sheet = {
  id: 's1',
  drawing_id: 'd1',
  page_number: 1,
  sheet_number: 'A101',
  title: 'Schedules',
  revision: 'A',
  floor: 'Ground Floor',
  width_pt: 595,
  height_pt: 842,
  rotation: 0,
  display_name: 'A101',
  full_label: 'A101',
  entity_count: 0,
  linked_count: 0,
  counts_toward_quantities: true,
}

function record(overrides: Partial<ScheduleRecordPayload> = {}): ScheduleRecordPayload {
  return {
    id: 'rec1',
    sheet_id: 's1',
    run_id: 'run1',
    source: 'extracted',
    drawing_sha256: 'abc',
    page_number: 1,
    sheet_revision: 'A',
    floor: 'Ground Floor',
    region: [0.1, 0.1, 0.6, 0.6],
    table_index: 0,
    row_index: 0,
    table_box: [0.1, 0.1, 0.6, 0.6],
    row_box: [0.1, 0.45, 0.6, 0.5],
    cell_boxes: {
      mark: [0.1, 0.45, 0.25, 0.5],
      qty: [0.4, 0.45, 0.5, 0.5],
    },
    source_text: { mark: 'D01', qty: '0' },
    original_text: 'D01 | 0',
    original_mark: 'D01',
    proposed_mark: 'D01',
    normalised_mark: 'D01',
    mark_key: 'D01',
    mark_collision: true,
    collision_with: ['D-01'],
    qty: 0,
    qty_raw: '0',
    qty_explicit: true,
    width_raw: '900',
    height_raw: '2100',
    width_value: '900',
    height_value: '2100',
    units: 'mm',
    material: 'Timber',
    floor_scope: 'Ground',
    schedule_type: 'counted',
    status: 'proposed',
    issues: [{ kind: 'mark_collision', message: 'collision' }],
    manual_corrections: [],
    column_mapping: { mark: 0, qty: 3 },
    source_highlight: {
      sheet_id: 's1',
      page_number: 1,
      sheet_revision: 'A',
      region: [0.1, 0.1, 0.6, 0.6],
      table_box: [0.1, 0.1, 0.6, 0.6],
      row_box: [0.1, 0.45, 0.6, 0.5],
      cell_boxes: { mark: [0.1, 0.45, 0.25, 0.5] },
      source_text: { mark: 'D01' },
      highlight_box: [0.1, 0.45, 0.6, 0.5],
    },
    created_at: null,
    updated_at: null,
    ...overrides,
  }
}

const table: ScheduleTablePayload = {
  table_index: 0,
  strategy: 'ruled',
  box: [0.1, 0.1, 0.6, 0.6],
  row_guides: [0.1, 0.2, 0.45, 0.5, 0.6],
  column_guides: [0.1, 0.25, 0.4, 0.5, 0.6],
  header_rows: [0],
  header_labels: ['MARK', 'WIDTH', 'HEIGHT', 'QTY'],
  column_mapping: { mark: 0, width: 1, height: 2, qty: 3 },
  column_labels: { '0': 'MARK', '1': 'WIDTH', '2': 'HEIGHT', '3': 'QTY' },
  schedule_type: 'counted',
  unsupported_features: [],
  issues: [],
  merged_cells: [],
  repeated_headings: [],
  diagrams_above_columns_ignored: [],
  collisions: [{ mark_key: 'D01', rows: [0, 1], marks: ['D01', 'D-01'] }],
  units: 'mm',
  rows: [],
}

function runPayload(overrides: Partial<ScheduleExtractionRunPayload> = {}): ScheduleExtractionRunPayload {
  return {
    run_id: 'run1',
    sheet_id: 's1',
    sheet_reference: 'A101',
    page_number: 1,
    sheet_revision: 'A',
    floor: 'Ground Floor',
    drawing_sha256: 'abc',
    region: [0.1, 0.1, 0.6, 0.6],
    settings: {},
    detector_version: 'schedule-extract-1',
    strategy: 'ruled',
    cached: false,
    status: 'ok',
    warnings: [],
    note: '',
    table,
    tables: [table],
    strategy_comparison: [
      { strategy: 'ruled', ok: true, rows: 2, columns: 4, mapped_columns: ['mark', 'width', 'height', 'qty'], score: 80, issues: 0, chosen: true },
      { strategy: 'text_alignment', ok: true, rows: 2, columns: 4, mapped_columns: ['mark'], score: 20, issues: 1, chosen: false },
    ],
    diagnostics: {
      pdfplumber: { available: false, tested: true, error: 'ModuleNotFoundError: No module named pdfplumber' },
      ocr_available: false,
      chosen_strategy: 'ruled',
    },
    timings_ms: { total_ms: 15 },
    records: [record(), record({ id: 'rec2', row_index: 1, original_mark: 'W01', proposed_mark: 'W01', normalised_mark: 'W01', mark_key: 'W01', mark_collision: false, collision_with: [], qty: null, qty_raw: '', qty_explicit: false })],
    manual_records: [],
    counts: { rows: 2, explicit_zero_rows: 1, blank_qty_rows: 1, collisions: 1, type_only: 0 },
    created_at: '2026-12-17T00:00:00Z',
    updated_at: '2026-12-17T00:00:00Z',
    ...overrides,
  }
}

function Harness() {
  const schedule = useScheduleWorkspace('s1', () => {})
  useEffect(() => {
    schedule.setPanelOpen(true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  return createElement(
    'div',
    null,
    createElement(
      'button',
      { type: 'button', 'data-testid': 'set-region', onClick: () => schedule.setRegionFromBox([0.1, 0.1, 0.6, 0.6]) },
      'set region',
    ),
    createElement(SchedulePanel, {
      workspace: schedule,
      sheet,
      onOpenSheet: () => {},
      onFocusBox: () => {},
    }),
  )
}

describe('Schedule extraction panel', () => {
  it('renders nothing while the server flag is off', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            wall_measurements_enabled: false,
            wall_suggestions_enabled: false,
            host_suggestions_enabled: false,
            room_suggestions_enabled: false,
            schedule_extraction_enabled: false,
            typed_boq_links_enabled: false,
            pdfium_vector_extractor_enabled: false,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      ),
    )
    act(() => {
      root.render(createElement(Harness))
    })
    await flush()
    expect(container.querySelector('.schedule-panel')).toBeNull()
  })

  it('extracts, shows explicit zero vs blank, applies guides/mapping, corrects and adds manual rows', async () => {
    const calls: string[] = []
    let current = runPayload()
    const bodies: Record<string, unknown>[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = init?.method ?? 'GET'
        calls.push(`${method} ${url}`)
        const json = (body: unknown) =>
          new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
        if (url.includes('/day4/status'))
          return json({
            wall_measurements_enabled: true,
            wall_suggestions_enabled: true,
            host_suggestions_enabled: true,
            room_suggestions_enabled: true,
            schedule_extraction_enabled: true,
            typed_boq_links_enabled: true,
            pdfium_vector_extractor_enabled: false,
          })
        if (url.endsWith('/sheets/s1/schedule-extractions') && method === 'POST') return json(current)
        if (url.includes('/schedule-records/rec1') && method === 'PATCH') {
          bodies.push(JSON.parse(String(init?.body ?? '{}')))
          return json(record({ qty: 0, status: 'corrected', original_mark: 'D-01', normalised_mark: 'D01' }))
        }
        if (url.endsWith('/schedule-extractions/run1/guides') && method === 'PATCH') {
          bodies.push(JSON.parse(String(init?.body ?? '{}')))
          current = runPayload({ strategy: 'manual_guides' })
          return json(current)
        }
        if (url.endsWith('/schedule-extractions/run1/mapping') && method === 'PATCH') {
          bodies.push(JSON.parse(String(init?.body ?? '{}')))
          return json(current)
        }
        if (url.endsWith('/sheets/s1/schedule-records') && method === 'POST') {
          bodies.push(JSON.parse(String(init?.body ?? '{}')))
          return json(record({ id: 'manual1', run_id: null, source: 'manual', status: 'manual', original_mark: 'M01' }))
        }
        if (url.includes('/sheets/s1/schedule-records') && method === 'GET') {
          return json({ sheet_id: 's1', records: current.records })
        }
        if (url.endsWith('/schedule-extractions/run1') && method === 'GET') return json(current)
        return json({})
      }),
    )
    act(() => {
      root.render(createElement(Harness))
    })
    await flush()
    click(container.querySelector('[data-testid="set-region"]'))
    await flush(1)
    const extract = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Extract schedule'),
    )
    click(extract ?? null)
    await flush()
    expect(container.textContent).toContain('pdfplumber: unavailable')
    expect(container.textContent).toContain('OCR: unavailable')
    expect(container.textContent).toContain('explicit zero')
    expect(container.textContent).toContain('blank qty')
    expect(container.textContent).toContain('D01')
    expect(container.textContent).toContain('collision')

    // Select first record and save a correction.
    const rowButton = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').trim() === 'D01',
    )
    click(rowButton ?? null)
    await flush(1)
    expect(container.textContent).toContain('Highlight source')
    const save = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Save correction'),
    )
    click(save ?? null)
    await flush()
    expect(calls.some((call) => call.startsWith('PATCH') && call.includes('/schedule-records/rec1'))).toBe(true)

    // Apply guides and mapping.
    const applyGuides = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Apply guides'),
    )
    click(applyGuides ?? null)
    await flush()
    expect(calls.some((call) => call.startsWith('PATCH') && call.includes('/guides'))).toBe(true)
    const applyMapping = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Apply mapping'),
    )
    click(applyMapping ?? null)
    await flush()
    expect(calls.some((call) => call.startsWith('PATCH') && call.includes('/mapping'))).toBe(true)

    // Add a manual row.
    const manualMark = container.querySelector('input[placeholder="e.g. D01"]') as HTMLInputElement
    act(() => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set
      setter?.call(manualMark, 'M01')
      manualMark.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await flush(1)
    const addManual = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Add manual row'),
    )
    click(addManual ?? null)
    await flush()
    expect(calls.some((call) => call.startsWith('POST') && call.endsWith('/schedule-records'))).toBe(true)
    expect(bodies.length).toBeGreaterThan(0)
  })

  it('offers each schedule found in a region and extracts the one chosen', async () => {
    const doors = [0.46, 0.5, 0.75, 0.94]
    const windows = [0.05, 0.03, 0.41, 0.98]
    const several = runPayload({
      status: 'no_table',
      strategy: 'none',
      table: null,
      tables: [],
      records: [],
      counts: { rows: 0 },
      warnings: ['2 schedules were found in this region, so none was extracted. Extract each schedule on its own.'],
      schedule_regions: [
        { region: windows, rows: 21, first_mark: 'W01', last_mark: 'W21', strategy: 'ruled' },
        { region: doors, rows: 1, first_mark: 'D01', last_mark: 'D01', strategy: 'ruled' },
      ],
    })
    const regions: unknown[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = init?.method ?? 'GET'
        const json = (body: unknown) =>
          new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
        if (url.includes('/day4/status')) return json({ schedule_extraction_enabled: true })
        if (url.endsWith('/sheets/s1/schedule-extractions') && method === 'POST') {
          const region = JSON.parse(String(init?.body ?? '{}')).region
          regions.push(region)
          return json(regions.length === 1 ? several : runPayload({ region }))
        }
        if (url.includes('/sheets/s1/schedule-records') && method === 'GET') return json({ sheet_id: 's1', records: [] })
        return json({})
      }),
    )
    act(() => {
      root.render(createElement(Harness))
    })
    await flush()
    click(container.querySelector('[data-testid="set-region"]'))
    await flush(1)
    const button = (label: string) =>
      Array.from(container.querySelectorAll('button')).find((item) => (item.textContent ?? '').includes(label)) ?? null
    click(button('Extract schedule'))
    await flush()
    expect(container.textContent).toContain('2 schedules were found')
    const found = container.querySelector('[aria-label="Schedules found in this region"]')
    expect(Array.from(found?.querySelectorAll('button') ?? []).map((item) => item.textContent)).toEqual([
      'Extract W01 to W21 (21 rows)',
      'Extract D01 (1 row)',
    ])

    click(button('Extract W01 to W21'))
    await flush()
    // The chosen schedule's region is what gets extracted and what stays selected.
    expect(regions).toEqual([[0.1, 0.1, 0.6, 0.6], windows])
    expect(container.textContent).toContain('[0.05, 0.03, 0.41, 0.98]')
    expect(container.querySelector('[aria-label="Schedules found in this region"]')).toBeNull()
    expect(container.textContent).toContain('D01')
  })
})

describe('Schedule overlay', () => {
  it('renders table guides, record rows and selected cell boxes and selects a row', async () => {
    const calls: string[] = []
    act(() => {
      root.render(
        createElement(
          'svg',
          null,
          createElement(ScheduleOverlay, {
            layer: {
              tool: 'none',
              regionBox: [0.1, 0.1, 0.6, 0.6],
              table,
              records: [record()],
              selectedRecordId: 'rec1',
              onSelectRecord: (id: string) => calls.push(id),
              onDrawRegion: () => {},
              onCancelRegion: () => {},
            },
            draft: null,
            toScreen: (point) => ({ x: point.x * 100, y: point.y * 100 }),
          }),
        ),
      )
    })
    expect(container.querySelector('.schedule-table')).toBeTruthy()
    expect(container.querySelector('.schedule-row-box')).toBeTruthy()
    expect(container.querySelectorAll('.schedule-selected-cell').length).toBe(2)
    const hit = container.querySelector('.schedule-row-hit')
    act(() => {
      hit?.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    })
    expect(calls).toEqual(['rec1'])
  })
})
