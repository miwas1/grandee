// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SchedulePairPayload } from '../api/types'
import { ReconcilePanel } from './ReconcilePanel'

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

function pairPayload(): SchedulePairPayload {
  return {
    id: 'pair1',
    project_id: 'p1',
    schedule_run_id: 'run1',
    sheet_id: 's-sch',
    sheet_reference: 'A-SCH',
    sheet_revision: 'A',
    building: 'Block A',
    floor_scope: ['Ground Floor'],
    status: 'confirmed',
    confirmed_by: 'QS',
    note: '',
    preview: { aliases: [], unit_conversions: [] },
    counts: { discrepancies: 1, open: 1, matched: 0, unknown: 0, no_schedule: 0, no_plan: 0, ambiguous: 0, resolved: 0, material: 1 },
    discrepancies: [
      {
        id: 'disc1',
        pair_id: 'pair1',
        mark_key: 'D01',
        schedule_mark: 'D01',
        plan_count: 11,
        schedule_count: 12,
        delta: -1,
        status: 'open',
        resolution: '',
        resolution_note: '',
        resolution_by: '',
        resolved_at: null,
        stale: false,
        stale_reason: '',
        scope_overlap: false,
        plan_sources: [
          {
            entity_id: 'e1',
            reference: 'D01-1',
            tag: 'D01',
            type_code: 'D01',
            sheet_id: 's-plan',
            sheet_number: 'A101',
            sheet_revision: 'A',
            floor: 'Ground Floor',
            verification: 'verified',
            boq_item_id: 'item1',
            grid_reference: 'Grid B-C/2-3',
            highlight_box: [0.2, 0.3, 0.25, 0.35],
          },
        ],
        schedule_sources: [
          {
            record_id: 'r1',
            original_mark: 'D01',
            normalised_mark: 'D01',
            qty: 12,
            qty_explicit: true,
            qty_raw: '12',
            schedule_type: 'counted',
            row_index: 0,
            table_index: 0,
            sheet_revision: 'A',
            page_number: 1,
            floor_scope: 'Ground Floor',
            highlight_box: [0.1, 0.4, 0.6, 0.42],
            cell_boxes: {},
            run_id: 'run1',
            mark_collision: false,
          },
        ],
        affected_item_ids: ['item1'],
        events: [],
        created_at: '2026-12-17T00:00:00Z',
        updated_at: '2026-12-17T00:00:00Z',
      },
    ],
    created_at: '2026-12-17T00:00:00Z',
    updated_at: '2026-12-17T00:00:00Z',
  }
}

function renderPanel(callbacks: { onAddMissingOccurrence?: (row: unknown) => void } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  act(() => {
    root.render(
      createElement(
        QueryClientProvider,
        { client },
        createElement(ReconcilePanel, {
          projectId: 'p1',
          notify: () => {},
          onClose: () => {},
          onOpenSheet: () => {},
          onFocusBox: () => {},
          onAddMissingOccurrence: callbacks.onAddMissingOccurrence ?? (() => {}),
        }),
      ),
    )
  })
}

describe('Reconcile panel', () => {
  it('shows pairings, discrepancies, sources and history and supports actions', async () => {
    const calls: string[] = []
    let current = pairPayload()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = init?.method ?? 'GET'
        calls.push(`${method} ${url}`)
        const json = (body: unknown) =>
          new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
        if (url.endsWith('/schedule-pairs') && method === 'GET')
          return json({ project_id: 'p1', pairs: [current] })
        if (url.endsWith('/schedule-extractions') && method === 'GET')
          return json({ project_id: 'p1', runs: [{ run_id: 'run1', sheet_id: 's-sch', sheet_reference: 'A-SCH', sheet_revision: 'A', floor: '', strategy: 'ruled', rows: 1, updated_at: '' }] })
        if (url.endsWith('/schedule-pairs/pair1/reconcile') && method === 'POST') return json(current)
        if (url.includes('/schedule-discrepancies/disc1/resolve') && method === 'POST') {
          current = {
            ...current,
            discrepancies: [
              { ...current.discrepancies[0], status: 'resolved', delta: -1, resolution: 'governing_source' },
            ],
          }
          return json(current)
        }
        if (url.endsWith('/schedule-pairs') && method === 'POST') return json(current)
        return json({})
      }),
    )
    renderPanel()
    await flush()
    expect(container.textContent).toContain('Block A')
    expect(container.textContent).toContain('A-SCH · rev A · 1 row(s)')
    expect(container.textContent).toContain('Ground Floor')
    expect(container.textContent).toContain('plan 11')
    expect(container.textContent).toContain('schedule 12')
    expect(container.textContent).toContain('-1')
    expect(container.textContent).toContain('Open')
    expect(container.textContent).toContain('Grid B-C/2-3')
    expect(container.textContent).toContain('qty 12')

    // Reconcile button refreshes the pairing.
    const reconcile = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Reconcile'),
    )
    click(reconcile ?? null)
    await flush()
    expect(calls.some((call) => call.startsWith('POST') && call.includes('/reconcile'))).toBe(true)

    // Governing source with a note resolves the issue.
    const noteInput = container.querySelector('input[placeholder="Reason / governing source note"]') as HTMLInputElement
    act(() => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set
      setter?.call(noteInput, 'issued plan governs')
      noteInput.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await flush(1)
    const governing = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Document governing source'),
    )
    click(governing ?? null)
    await flush()
    expect(calls.some((call) => call.startsWith('POST') && call.includes('/resolve'))).toBe(true)
    expect(container.textContent).toContain('Resolved (governing source)')
  })

  it('requests opening the plan for a missing occurrence instead of creating one', async () => {
    const requested: unknown[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = init?.method ?? 'GET'
        if (url.includes('/schedule-discrepancies/disc1/resolve') && method === 'POST') {
          return new Response(
            JSON.stringify({ detail: 'A schedule value alone cannot create an occurrence. Open the plan and place the missing marker.' }),
            { status: 409, headers: { 'Content-Type': 'application/json' } },
          )
        }
        return new Response(JSON.stringify({ project_id: 'p1', pairs: [pairPayload()] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }),
    )
    renderPanel({ onAddMissingOccurrence: (row) => requested.push(row) })
    await flush()
    const add = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Add missing occurrence on plan'),
    )
    click(add ?? null)
    expect(requested.length).toBe(1)
    // The "try add from schedule" path surfaces the server refusal.
    const tryAdd = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Try add from schedule'),
    )
    click(tryAdd ?? null)
    await flush()
    expect(container.textContent).toContain('cannot create an occurrence')
  })
})
