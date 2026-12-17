// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type {
  Entity,
  EntityType,
  ReviewWorkspace,
  Sheet,
} from '../api/types'
import { ReviewPanel } from './ReviewPanel'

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

function render(element: React.ReactElement) {
  act(() => root.render(element))
}

async function flush(rounds = 5) {
  for (let index = 0; index < rounds; index++) {
    await act(async () => {
      await Promise.resolve()
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }
}

function click(element: Element | null) {
  if (!element) throw new Error('Element not found')
  act(() => {
    element.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }))
  })
}

function press(key: string, init: KeyboardEventInit = {}) {
  act(() => {
    window.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init }))
  })
}

function setInput(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set
  act(() => {
    setter?.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

function buttonWithText(text: string): HTMLButtonElement | null {
  return (
    Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes(text),
    ) ?? null
  )
}

function tabWithText(text: string): HTMLButtonElement | null {
  return (
    Array.from(container.querySelectorAll<HTMLButtonElement>('[role="tab"]')).find((button) =>
      (button.textContent ?? '').includes(text),
    ) ?? null
  )
}

const sheet: Sheet = {
  id: 's1',
  drawing_id: 'd1',
  page_number: 1,
  sheet_number: 'A101',
  title: 'Ground floor',
  revision: '01',
  floor: 'Ground',
  width_pt: 842,
  height_pt: 595,
  rotation: 0,
  display_name: 'A101',
  full_label: 'A101 · Ground floor',
  entity_count: 2,
  linked_count: 2,
  counts_toward_quantities: true,
}

const entityTypes: EntityType[] = [
  { id: 't1', code: 'D', name: 'Door', category: 'door', default_unit: 'No.', description: '', is_system: true },
  { id: 't2', code: 'W', name: 'Window', category: 'window', default_unit: 'No.', description: '', is_system: true },
  { id: 't3', code: 'OP', name: 'Unclassified opening', category: 'opening', default_unit: 'No.', description: '', is_system: true },
]

function makeEntity(id: string, overrides: Partial<Entity> = {}): Entity {
  return {
    id,
    sheet_id: 's1',
    entity_type_id: 't1',
    type_code: 'D',
    type_name: 'Door',
    category: 'door',
    unit: 'No.',
    label: `D-0${id.slice(-1)}`,
    reference: `D-0${id.slice(-1)}`,
    x: 0.4,
    y: 0.3,
    points: [],
    bbox: [0.38, 0.28, 0.42, 0.32],
    notes: '',
    source: 'detected',
    verification: 'unverified',
    confidence: 0.82,
    boq_item_id: null,
    boq_item_code: null,
    boq_item_description: null,
    tag: 'D01',
    subtype: 'single_swing',
    attributes: {},
    evidence: { detector: 'G', raw_score: 0.82 },
    detection_key: `key-${id}`,
    analysis_run_id: null,
    duplicate_of_id: null,
    rejection_reason: '',
    boq_assignment: '',
    verified_at: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  } as Entity
}

const entities = [makeEntity('e1'), makeEntity('e2'), makeEntity('e3', { tag: '', category: 'opening' })]

const workspace: ReviewWorkspace = {
  project_id: 'p1',
  generated_at: '2026-01-01T00:00:00Z',
  queues: {
    unverified: [
      {
        entity_id: 'e1',
        item_id: null,
        sheet_id: 's1',
        reason: 'Unverified occurrence',
        label: 'D D-01 · A101',
        score: 0.82,
        category: 'door',
        tag: 'D01',
        source: 'detected',
      },
      {
        entity_id: 'e2',
        item_id: null,
        sheet_id: 's1',
        reason: 'Unverified occurrence',
        label: 'D D-02 · A101',
        score: 0.71,
        category: 'door',
        tag: 'D02',
        source: 'detected',
      },
    ],
    possible_duplicates: [
      {
        entity_id: 'e1',
        item_id: null,
        sheet_id: 's1',
        reason: 'Overlapping symbols on the same sheet (IoU 0.60)',
        label: 'D-01 overlaps D-02 on A101',
        other_entity_id: 'e2',
        entity_ids: ['e1', 'e2'],
        sheet_ids: ['s1'],
      },
    ],
    unclassified: [
      {
        entity_id: 'e3',
        item_id: null,
        sheet_id: 's1',
        reason: 'Unclassified opening',
        label: 'OP OP-01 · A101',
        category: 'opening',
        tag: '',
        subtype: '',
      },
    ],
    missing_references: [
      {
        entity_id: 'e1',
        item_id: null,
        sheet_id: 's1',
        reason: 'No grid reference',
        label: 'D D-01 · A101',
        has_grid_reference: false,
        has_bill_row: true,
      },
      {
        entity_id: null,
        item_id: 'i1',
        sheet_id: null,
        reason: 'Bill row has no occurrences',
        label: 'D.09 Untagged door',
        item_code: 'D.09',
      },
    ],
    conflicting_classifications: [
      {
        entity_id: null,
        item_id: 'i1',
        sheet_id: 's1',
        reason: 'Bill row flagged conflicting specification',
        label: 'D.01 Door, type D01',
        item_code: 'D.01',
        flags: ['conflicting_specification'],
      },
    ],
    unreviewed_regions: [
      {
        entity_id: null,
        item_id: null,
        sheet_id: 's1',
        reason: 'Unreviewed region',
        label: 'Region on A101',
        region_id: 'r1',
        run_id: 'run1',
        bbox: [0.1, 0.2, 0.5, 0.6],
        source: 'detected',
      },
    ],
    empty_cells: [
      {
        entity_id: null,
        item_id: null,
        sheet_id: 's1',
        reason: 'Empty cell',
        label: 'A101 cell row 1, col 1',
        region_id: 'r1',
        run_id: 'run1',
        cell: [0, 0],
        cell_row: 0,
        cell_col: 0,
        bbox: [0.1, 0.2, 0.2, 0.3],
      },
    ],
  },
  counts: {
    unverified: 2,
    possible_duplicates: 1,
    unclassified: 1,
    missing_references: 2,
    conflicting_classifications: 1,
    unreviewed_regions: 1,
    empty_cells: 1,
  },
  completion: {
    occurrences_total: 5,
    verified: 2,
    rejected: 1,
    unverified: 2,
    regions_total: 4,
    regions_reviewed: 1,
    percent_verified: 60,
    accuracy: { status: 'unmeasured', reason: 'No ground-truth annotation set covers any sheet in this project.' },
  },
}

interface Call {
  url: string
  method: string
  body: unknown
}

function stubApi(calls: Call[]) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      const body = init?.body ? JSON.parse(String(init.body)) : null
      calls.push({ url, method, body })
      const json = (payload: unknown) =>
        new Response(JSON.stringify(payload), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      if (method === 'GET' && url.endsWith('/api/projects/p1/review')) return json(workspace)
      if (method === 'GET' && url.endsWith('/api/projects/p1/entities')) return json(entities)
      if (method === 'POST' && url.endsWith('/api/entities/bulk')) {
        return json({
          action: body.action,
          affected_item_ids: ['i1'],
          updated_entity_ids: body.entity_ids,
          count: body.entity_ids.length,
        })
      }
      if (method === 'POST' && url.includes('/api/entities/') && url.endsWith('/confirm')) {
        return json({ action: 'confirm', affected_item_ids: ['i1'], updated_entity_ids: ['e1'], count: 1 })
      }
      if (method === 'POST' && url.includes('/api/entities/') && url.endsWith('/reject')) {
        return json({ action: 'reject', affected_item_ids: ['i1'], updated_entity_ids: ['e1'], count: 1 })
      }
      if (method === 'POST' && url.includes('/api/entities/') && url.endsWith('/restore')) {
        return json({ action: 'restore', affected_item_ids: ['i1'], updated_entity_ids: ['e1'], count: 1 })
      }
      if (method === 'POST' && url.endsWith('/api/entities/merge')) {
        return json({
          affected_item_ids: ['i1'],
          keep_id: body.keep_id,
          absorbed_ids: body.absorb_ids,
          merged_count: body.absorb_ids.length,
          keep: makeEntity(body.keep_id),
        })
      }
      if (method === 'POST' && url.includes('/api/analysis/regions/')) {
        return json({
          id: 'r1',
          run_id: 'run1',
          sheet_id: 's1',
          bbox: [0.1, 0.2, 0.5, 0.6],
          source: 'detected',
          status: body.status,
          reviewed_at: '2026-01-01T00:00:00Z',
          note: '',
          created_at: '2026-01-01T00:00:00Z',
          affected_item_ids: [],
        })
      }
      if (method === 'PATCH' && url.includes('/api/entities/')) {
        return json({ ...makeEntity('e1'), ...body, affected_item_ids: ['i1'] })
      }
      return json({ detail: `Unhandled ${method} ${url}` })
    }),
  )
}

function renderPanel(calls: Call[]) {
  stubApi(calls)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const handlers = {
    notify: vi.fn(),
    onClose: vi.fn(),
    onLocate: vi.fn(),
    onFindSimilar: vi.fn(),
    onUndo: vi.fn(),
    onRedo: vi.fn(),
    onRegionOverlayChange: vi.fn(),
  }
  render(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(ReviewPanel, {
        projectId: 'p1',
        sheets: [sheet],
        entityTypes,
        undoAvailable: false,
        redoAvailable: false,
        ...handlers,
      }),
    ),
  )
  return handlers
}

describe('ReviewPanel', () => {
  it('shows completion, unmeasured accuracy, tabs with counts and locates the first item', async () => {
    const calls: Call[] = []
    const props = renderPanel(calls)
    await flush()

    const text = container.textContent ?? ''
    expect(text).toContain('Verification progress')
    expect(text).toContain('60%')
    expect(text).toContain('2 verified')
    expect(text).toContain('1 rejected')
    expect(text).toContain('2 unverified')
    expect(text).toContain('Regions reviewed: 1 of 4')
    expect(text).toContain('review completion')
    expect(text).toContain('not detection accuracy')
    expect(text).toContain('Detection accuracy: unmeasured')
    expect(text).toContain('No ground-truth annotation set covers any sheet in this project.')
    expect(tabWithText('Unverified')?.textContent).toContain('2')
    expect(tabWithText('Regions')?.textContent).toContain('2')
    expect(tabWithText('Missing refs')?.textContent).toContain('2')

    // First item is selected and located with its padded entity box.
    expect(props.onLocate).toHaveBeenCalledTimes(1)
    const target = props.onLocate.mock.calls[0][0]
    expect(target.kind).toBe('entity')
    expect(target.entityId).toBe('e1')
    expect(target.sheetId).toBe('s1')
    expect(Array.isArray(target.box)).toBe(true)
    expect(container.querySelector('.review-item.selected')?.textContent).toContain('D D-01')
  })

  it('confirms with C, rejects with a reason prompt, and restores with U', async () => {
    const calls: Call[] = []
    const props = renderPanel(calls)
    await flush()
    props.onLocate.mockClear()

    // J moves to the second item and locates it.
    press('j')
    await flush()
    expect(props.onLocate).toHaveBeenCalledTimes(1)
    expect(props.onLocate.mock.calls[0][0].entityId).toBe('e2')
    expect(container.querySelector('.review-item.selected')?.textContent).toContain('D D-02')

    // K moves back to the first item; C confirms it.
    press('k')
    await flush()
    press('c')
    await flush()
    expect(calls.some((call) => call.method === 'POST' && call.url.endsWith('/api/entities/e1/confirm'))).toBe(true)

    // X opens the inline reject prompt; typing and Enter submit with the reason.
    press('x')
    await flush()
    const input = container.querySelector<HTMLInputElement>('#review-reject-reason')
    expect(input).not.toBeNull()
    setInput(input as HTMLInputElement, 'not a door')
    // Enter inside the input is handled by the input itself (not the shortcut hook).
    act(() => {
      input?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    })
    await flush()
    const rejectCall = calls.find((call) => call.method === 'POST' && call.url.endsWith('/api/entities/e1/reject'))
    expect(rejectCall?.body).toEqual({ reason: 'not a door' })
    expect(container.textContent).toContain('Restore (U)')

    // U restores the last rejected occurrence.
    press('u')
    await flush()
    expect(calls.some((call) => call.method === 'POST' && call.url.endsWith('/api/entities/e1/restore'))).toBe(true)
  })

  it('opens the row from Missing references and calls onLocate with the bill row', async () => {
    const calls: Call[] = []
    const props = renderPanel(calls)
    await flush()
    click(tabWithText('Missing refs'))
    await flush()
    props.onLocate.mockClear()
    click(buttonWithText('Open row'))
    await flush()
    expect(props.onLocate).toHaveBeenCalledWith(
      expect.objectContaining({ kind: 'row', itemId: 'i1', entityId: null }),
    )
  })

  it('merges duplicates through a confirmation dialog', async () => {
    const calls: Call[] = []
    renderPanel(calls)
    await flush()
    click(tabWithText('Duplicates'))
    await flush()
    click(buttonWithText('Merge into other'))
    await flush()
    expect(container.querySelector('[role="dialog"]')?.textContent).toContain('Merge duplicate occurrences?')
    click(buttonWithText('Merge occurrences'))
    await flush()
    const mergeCall = calls.find((call) => call.method === 'POST' && call.url.endsWith('/api/entities/merge'))
    expect(mergeCall?.body).toEqual({ keep_id: 'e1', absorb_ids: ['e2'] })
  })

  it('shows the region overlay, marks a region reviewed and can mark no entities', async () => {
    const calls: Call[] = []
    const props = renderPanel(calls)
    await flush()
    click(tabWithText('Regions'))
    await flush()

    const target = props.onLocate.mock.calls.at(-1)?.[0]
    expect(target.kind).toBe('region')
    expect(target.sheetId).toBe('s1')
    expect(target.box).toEqual([0.068, 0.168, 0.532, 0.632])
    expect(container.textContent).toContain('Empty cell')

    const toggle = container.querySelector<HTMLInputElement>('.review-toggle input')
    expect(toggle).not.toBeNull()
    act(() => {
      toggle?.click()
    })
    await flush()
    const overlay = props.onRegionOverlayChange.mock.calls.at(-1)?.[0]
    expect(overlay).toEqual({
      kind: 'region',
      bbox: [0.1, 0.2, 0.5, 0.6],
      label: 'Unreviewed region',
    })

    click(buttonWithText('Mark reviewed'))
    await flush()
    const regionCall = calls.find((call) => call.method === 'POST' && call.url.endsWith('/api/analysis/regions/r1'))
    expect(regionCall?.body).toEqual({ status: 'reviewed' })

    click(buttonWithText('No entities'))
    await flush()
    const noEntities = calls
      .filter((call) => call.method === 'POST' && call.url.endsWith('/api/analysis/regions/r1'))
      .at(-1)
    expect(noEntities?.body).toEqual({ status: 'no_entities' })
  })

  it('reclassifies with 1/2/3 and edits the tag with T', async () => {
    const calls: Call[] = []
    renderPanel(calls)
    await flush()
    click(tabWithText('Unclassified'))
    await flush()

    press('2')
    await flush()
    const reclassify = calls.find((call) => call.method === 'PATCH' && call.url.endsWith('/api/entities/e3'))
    expect(reclassify?.body).toEqual({ entity_type_id: 't2' })

    press('t')
    const tagInput = container.querySelector<HTMLInputElement>('#review-tag-input')
    expect(tagInput).not.toBeNull()
    expect(document.activeElement).toBe(tagInput)
    setInput(tagInput as HTMLInputElement, 'W07')
    act(() => {
      tagInput?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    })
    await flush()
    const tagCall = calls
      .filter((call) => call.method === 'PATCH' && call.url.endsWith('/api/entities/e3'))
      .at(-1)
    expect(tagCall?.body).toEqual({ tag: 'W07' })
  })

  it('calls onClose on Escape when no prompt is open and onFindSimilar with F', async () => {
    const calls: Call[] = []
    const props = renderPanel(calls)
    await flush()
    press('f')
    expect(props.onFindSimilar).toHaveBeenCalledWith('e1', 's1')
    press('Escape')
    expect(props.onClose).toHaveBeenCalled()
  })
})
