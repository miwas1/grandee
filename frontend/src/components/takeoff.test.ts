// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type {
  BOQ,
  BOQItem,
  BreakdownOccurrence,
  Entity,
  EntityType,
  ItemBreakdown,
  Project,
  Sheet,
} from '../api/types'
import { BOQPanel } from './BOQPanel'
import { CorrectionBar } from './CorrectionBar'
import { EntityInspector } from './EntityInspector'
import { ItemBreakdown as ItemBreakdownView } from './ItemBreakdown'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  // jsdom does not implement scrollIntoView; BOQPanel scrolls the selected row.
  Element.prototype.scrollIntoView = vi.fn()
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

async function flush(rounds = 4) {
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

function occurrence(overrides: Partial<BreakdownOccurrence>): BreakdownOccurrence {
  return {
    id: 'e1',
    label: 'D01-1',
    reference: 'D01-1',
    tag: 'D01',
    type_code: 'D',
    type_name: 'Door',
    category: 'door',
    subtype: 'single_swing',
    sheet_id: 's1',
    sheet: 'A101',
    sheet_number: 'A101',
    sheet_title: 'Ground floor',
    revision: '01',
    drawing_id: 'd1',
    drawing: 'Plans',
    page: 1,
    floor: 'Ground',
    grid_reference: 'A-1',
    grid_reference_full: 'A-1',
    grid_axis_ids: ['axis-1'],
    verification: 'unverified',
    source: 'detected',
    confidence: 0.82,
    boq_item_id: 'i1',
    boq_assignment: 'auto',
    x: 0.4,
    y: 0.3,
    bbox: [0.38, 0.28, 0.42, 0.32],
    evidence: { detector: 'G', method: 'ensemble', raw_score: 0.82 },
    attributes: {},
    notes: '',
    rejection_reason: '',
    counts_toward_quantities: true,
    excluded: false,
    ...overrides,
  }
}

const item: BOQItem = {
  id: 'i1',
  section_id: 'sec1',
  code: 'D.01',
  description: 'Door, single swing, type D01',
  unit: 'No.',
  rate: '85000.00',
  quantity_adjustment: '0.000',
  adjustment_reason: '',
  override_quantity: null,
  override_reason: '',
  derived_quantity: '2.000',
  effective_quantity: '2.000',
  amount: '170000.00',
  linked_count: 2,
  verification_state: 'unverified',
  verified_at: null,
  verified_quantity: null,
  sort_order: 0,
  adjustments: [],
  updated_at: '2026-01-01T00:00:00Z',
  origin: 'generated',
  group_key: 'door|D01|single_swing',
  description_source: 'generated',
  flags: ['contains_unverified'],
  confirmed_count: 1,
  pending_count: 1,
  rejected_count: 0,
  references: { texts: ['A101 A-1'], review: 0, missing: 0, generated: 0 },
}

const breakdown: ItemBreakdown = {
  item_id: 'i1',
  code: 'D.01',
  description: item.description,
  unit: 'No.',
  origin: 'generated',
  group_key: 'door|D01|single_swing',
  description_source: 'generated',
  occurrences: [
    occurrence({ id: 'e1', verification: 'verified' }),
    occurrence({ id: 'e2', reference: 'D01-2', label: 'D01-2', grid_reference: 'B-2' }),
  ],
  rejected_candidates: [
    occurrence({ id: 'e3', reference: 'D01-3', verification: 'rejected', rejection_reason: 'Duplicate' }),
  ],
  by_drawing: [
    {
      sheet_id: 's1',
      sheet: 'A101',
      sheet_number: 'A101',
      sheet_label: 'A101',
      sheet_title: 'Ground floor',
      revision: '01',
      drawing_id: 'd1',
      drawing: 'Plans',
      page: 1,
      floor: 'Ground',
      counts_toward_quantities: true,
      confirmed: 1,
      pending: 1,
      total: 2,
    },
  ],
  by_floor: [{ floor: 'Ground', confirmed: 1, pending: 1, total: 2 }],
  grid_locations: [
    { text: 'A-1', count: 1, confirmed: 1, pending: 0, axis_ids: ['axis-1'] },
    { text: 'B-2', count: 1, confirmed: 0, pending: 1, axis_ids: ['axis-2'] },
  ],
  confirmed_quantity: '1.000',
  pending_quantity: '1.000',
  linked_count: 2,
  rejected_count: 1,
  quantity_adjustment: '0.000',
  override_quantity: null as unknown as string,
  derived_quantity: '2.000',
  effective_quantity: '2.000',
  rate: '85000.00',
  amount: '170000.00',
  adjustments: [],
  excluded: [],
  flags: ['contains_unverified'],
  verification_state: 'unverified',
}

const entity: Entity = {
  id: 'e1',
  sheet_id: 's1',
  entity_type_id: 't1',
  type_code: 'D',
  type_name: 'Door',
  category: 'door',
  unit: 'No.',
  label: 'D01-1',
  reference: 'D01-1',
  x: 0.4,
  y: 0.3,
  points: [],
  bbox: [0.38, 0.28, 0.42, 0.32],
  notes: '',
  source: 'detected',
  verification: 'unverified',
  confidence: 0.82,
  boq_item_id: 'i1',
  boq_item_code: 'D.01',
  boq_item_description: item.description,
  tag: 'D01',
  subtype: 'single_swing',
  attributes: {
    material: { value: 'timber', confirmed: true, source: 'drawing' },
    custom_note: { value: 'keep', confirmed: false, source: 'user' },
  },
  evidence: { detector: 'G', method: 'ensemble', raw_score: 0.82, constituents: [{ detector: 'A' }] },
  detection_key: 'key-123',
  analysis_run_id: null,
  duplicate_of_id: null,
  rejection_reason: '',
  boq_assignment: 'auto',
  verified_at: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const entityTypes: EntityType[] = [
  { id: 't1', code: 'D', name: 'Door', category: 'door', default_unit: 'No.', description: '', is_system: true },
  { id: 't2', code: 'W', name: 'Window', category: 'window', default_unit: 'No.', description: '', is_system: true },
  { id: 't3', code: 'OP', name: 'Unclassified opening', category: 'opening', default_unit: 'No.', description: '', is_system: true },
]

function fakeTakeoff() {
  return {
    busy: false,
    updateEntity: vi.fn(async () => entity),
    createEntity: vi.fn(async () => entity),
    confirmEntity: vi.fn(async () => ({})),
    rejectEntity: vi.fn(async () => ({})),
    restoreEntity: vi.fn(async () => ({})),
    bulkEntities: vi.fn(async () => ({})),
    mergeEntities: vi.fn(async () => ({})),
    splitEntity: vi.fn(async () => ({})),
    generateBill: vi.fn(async () => ({})),
    mergeItems: vi.fn(async () => ({})),
    splitItem: vi.fn(async () => ({ new_item_id: 'i2' })),
    reassignEntities: vi.fn(async () => ({})),
    verifyItem: vi.fn(async () => item),
  } as never
}

describe('CorrectionBar', () => {
  it('shows row navigation, evidence and quick actions', () => {
    const onOpenSheet = vi.fn()
    const onConfirm = vi.fn()
    render(
      createElement(CorrectionBar, {
        item,
        breakdown,
        sheetId: 's1',
        selectedEntity: entity,
        mergePick: null,
        busy: false,
        onOpenSheet,
        onConfirm,
        onReject: vi.fn(),
        onRestore: vi.fn(),
        onCancelMerge: vi.fn(),
      }),
    )
    expect(container.textContent).toContain('D.01')
    expect(container.textContent).toContain('2 on this sheet')
    expect(container.textContent).toContain('1 of 1')
    expect(container.textContent).toContain('G')
    click(container.querySelector('button[aria-label="Confirm"]') ?? container.querySelector('.btn-primary'))
    expect(onConfirm).toHaveBeenCalledWith(entity)
  })

  it('shows the merge pick banner', () => {
    render(
      createElement(CorrectionBar, {
        item,
        breakdown,
        sheetId: 's1',
        selectedEntity: null,
        mergePick: { keep: entity, absorb: null },
        busy: false,
        onOpenSheet: vi.fn(),
        onConfirm: vi.fn(),
        onReject: vi.fn(),
        onRestore: vi.fn(),
        onCancelMerge: vi.fn(),
      }),
    )
    expect(container.textContent).toContain('Merging into')
    expect(container.textContent).toContain('D01-1')
  })
})

describe('ItemBreakdown', () => {
  it('renders occurrences, rejected candidates and grid locations, and selects for split', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify(breakdown), { status: 200, headers: { 'Content-Type': 'application/json' } })),
    )
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const onOpenOccurrence = vi.fn()
    const onHighlightAxes = vi.fn()
    const takeoff = fakeTakeoff() as ReturnType<typeof fakeTakeoff> & { splitItem: ReturnType<typeof vi.fn> }
    render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(ItemBreakdownView, {
          item,
          allItems: [item, { ...item, id: 'i2', code: 'D.02', description: 'Other row' }],
          takeoff,
          selectedEntityId: 'e1',
          onOpenOccurrence,
          onOpenSheet: vi.fn(),
          onHighlightAxes,
          onSelectItem: vi.fn(),
        }),
      ),
    )
    await flush()
    const text = container.textContent ?? ''
    expect(text).toContain('Occurrences (2)')
    expect(text).toContain('Rejected candidates (1)')
    expect(text).toContain('Duplicate')
    expect(text).toContain('Evidence · D01-1')
    expect(text).toContain('ensemble')

    const gridButton = container.querySelector('.grid-location-btn') as HTMLButtonElement
    click(gridButton)
    expect(onHighlightAxes).toHaveBeenCalledWith(['axis-1'], 's1')

    const occButton = container.querySelector('.breakdown-occ .ref-link') as HTMLButtonElement
    click(occButton)
    expect(onOpenOccurrence).toHaveBeenCalled()

    const checkbox = container.querySelector('.breakdown-occ input[type="checkbox"]') as HTMLInputElement
    act(() => {
      checkbox.click()
    })
    expect(container.textContent).toContain('1 selected')
    const splitButton = Array.from(container.querySelectorAll('button')).find((button) =>
      button.textContent?.includes('Split to new row'),
    )
    click(splitButton ?? null)
    expect(document.body.textContent).toContain('Split occurrences into a new row?')
  })
})

describe('EntityInspector corrections', () => {
  it('shows classification, attributes, evidence and correction actions', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ primary: null, alternatives: [], full_text: '', history: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const onConfirm = vi.fn()
    const onSplit = vi.fn()
    const onUpdate = vi.fn()
    render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(EntityInspector, {
          entity,
          sheet,
          drawing: null,
          entityTypes,
          sections: [],
          activeItem: item,
          summary: undefined,
          onUpdate,
          onRequestDelete: vi.fn(),
          onVerifyItem: vi.fn(),
          onOpenSheet: vi.fn(),
          onSelectItem: vi.fn(),
          onConfirm,
          onReject: vi.fn(),
          onRestore: vi.fn(),
          onBeginMerge: vi.fn(),
          onSplit,
          busy: false,
          mergePickActive: false,
        }),
      ),
    )
    await flush()
    const text = container.textContent ?? ''
    expect(text).toContain('Classification:')
    expect(text).toContain('tag D01')
    expect(text).toContain('Specification attributes')
    expect(text).toContain('custom note')
    expect(text).toContain('Detection evidence')
    expect(text).toContain('ensemble')

    click(Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Confirm')) ?? null)
    expect(onConfirm).toHaveBeenCalledWith(entity)

    const splitBox = Array.from(container.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Split bbox in 2'),
    )
    click(splitBox ?? null)
    expect(onSplit).toHaveBeenCalledWith(entity, {
      bboxes: [
        [0.38, 0.28, 0.4, 0.32],
        [0.4, 0.28, 0.42, 0.32],
      ],
    })
  })
})


describe('BOQPanel day 3 columns and actions', () => {
  it('shows generated section context, chips, references, merge bar and regenerate dialog', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        let body: unknown = {}
        if (url.includes('/breakdown')) body = breakdown
        else if (url.includes('/summary')) {
          body = {
            item_id: 'i1',
            linked_count: 2,
            derived_quantity: '2.000',
            effective_quantity: '2.000',
            override_quantity: null,
            sheets: [],
            last_updated: '2026-01-01T00:00:00Z',
          }
        } else if (url.includes('/references')) {
          body = {
            item_id: 'i1',
            code: 'D.01',
            description: item.description,
            unit: 'No.',
            linked_count: 2,
            effective_quantity: '2.000',
            review_count: 0,
            missing_count: 0,
            entities: [],
          }
        }
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }),
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const project: Project = {
      id: 'p1',
      name: 'Demo',
      client_name: '',
      location: '',
      currency: 'NGN',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      drawings: [],
      drawing_count: 0,
      sheet_count: 0,
      entity_count: 0,
      item_count: 1,
    }
    const boq: BOQ = {
      sections: [
        {
          id: 'sec1',
          code: 'D',
          title: 'Doors',
          sort_order: 0,
          generated_category: 'door',
          subtotal: '170000.00',
          incomplete: false,
          items: [item],
        },
      ],
      total: '170000.00',
      item_count: 1,
      incomplete: false,
      currency: 'NGN',
    }
    const onSelectItem = vi.fn()
    render(
      createElement(
        QueryClientProvider,
        { client },
        createElement(BOQPanel, {
          project,
          boq,
          loading: false,
          error: null,
          onRetry: vi.fn(),
          selectedItemId: 'i1',
          onSelectItem,
          onOpenSheet: vi.fn(),
          notify: vi.fn(),
          width: 720,
          focusRequest: 0,
          onOpenReference: vi.fn(),
          takeoff: fakeTakeoff(),
          currentSheetId: 's1',
          selectedEntityId: null,
          onOpenOccurrence: vi.fn(),
          onHighlightAxes: vi.fn(),
        }),
      ),
    )
    await flush()
    const text = container.textContent ?? ''
    expect(text).toContain('auto · door')
    const codeInput = container.querySelector('input[aria-label^="Item number"]') as HTMLInputElement
    const descriptionInput = container.querySelector('input[aria-label^="Description"]') as HTMLInputElement
    expect(codeInput.value).toBe('D.01')
    expect(descriptionInput.value).toBe('Door, single swing, type D01')
    expect(text).toContain('A101')
    expect(text).toContain('A-1')
    expect(text).toContain('1 pending')
    expect(text).toContain('Unverified')
    expect(text).toContain('Unverified')

    const expand = container.querySelector('button[aria-label^="Expand breakdown"]') as HTMLButtonElement
    click(expand)
    await flush()
    expect(container.textContent).toContain('Occurrences (2)')

    const checkbox = container.querySelector('.cell-check input[type="checkbox"]') as HTMLInputElement
    act(() => {
      checkbox.click()
    })
    expect(container.textContent).toContain('1 row selected')

    const regenerate = Array.from(container.querySelectorAll('button')).find((button) =>
      button.textContent?.includes('Regenerate'),
    )
    click(regenerate ?? null)
    expect(document.body.textContent).toContain('Regenerate draft bill?')
  })
})
