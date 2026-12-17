// @vitest-environment jsdom
import { act, createElement, useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type {
  HostOpeningRow,
  HostSuggestionCandidate,
  HostSuggestionRunPayload,
  Sheet,
} from '../api/types'
import { useHostWorkspace } from '../hooks/useHostWorkspace'
import { HostSuggestionPanel } from './HostSuggestionPanel'
import { HostSuggestionOverlay } from './HostSuggestionOverlay'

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
  title: 'Ground',
  revision: 'A',
  floor: 'Ground Floor',
  width_pt: 595,
  height_pt: 842,
  rotation: 0,
  display_name: 'A101',
  full_label: 'A101',
  entity_count: 2,
  linked_count: 0,
  counts_toward_quantities: true,
}

function candidate(id: string, wallId: string, wallRef: string, score: number, status: HostSuggestionCandidate['status']): HostSuggestionCandidate {
  return {
    candidate_key: id,
    wall_run_id: wallId,
    wall_reference: wallRef,
    wall_points: [
      [0.2, 0.5],
      [0.7, 0.5],
    ],
    wall_sheet_revision: 'A',
    wall_floor: 'Ground Floor',
    wall_grid_reference: 'Axis B between 2 and 4',
    wall_status: 'confirmed',
    score,
    components: { distance: 0.9, span_overlap: 1, alignment: 1, gap_compatibility: 0.6, wall_context: 1 },
    reasons: ['span midpoint 50.0 pt from wall', 'span overlap 100% of opening', 'pending parallel wall tie'],
    distance_pt: 50,
    overlap_ratio: 1,
    alignment_deg: 0,
    gap_score: 0.6,
    gap_reason: 'no_gap_evidence',
    span_source: 'explicit_opening_span',
    anchor_source: 'span_midpoint',
    opening_span: [
      [0.37, 0.5],
      [0.47, 0.5],
    ],
    hinge: null,
    jambs: null,
    anchor_pt: null,
    wall_angle_deg: 0,
    wall_geometry_fingerprint: 'wf',
    evidence_version: `ev-${id}`,
    status,
    tie_reason: status === 'tied' ? 'parallel_wall_tie' : undefined,
  }
}

function openingRow(overrides: Partial<HostOpeningRow> = {}): HostOpeningRow {
  return {
    occurrence_id: 'op1',
    reference: 'W01-1',
    category: 'window',
    tag: 'W01',
    subtype: '',
    sheet_id: 's1',
    sheet_reference: 'A101',
    floor: 'Ground Floor',
    sheet_revision: 'A',
    grid_reference: 'Axis B between 2 and 4',
    grid_reference_full: 'A101 | Ground Floor | Axis B between 2 and 4',
    geometry: {
      span_source: 'explicit_opening_span',
      span: [
        [0.37, 0.5],
        [0.47, 0.5],
      ],
      hinge: null,
      hinge_side: null,
      swing: null,
      jambs: null,
      bbox: [],
      x: 0.42,
      y: 0.5,
      points: [],
      attributes_used: { opening_span: { value: '...', confirmed: true } },
      geometry_fingerprint: 'fp1',
    },
    evidence_version: 'open-ev-1',
    status: 'pending_tie',
    tie_reason: 'parallel_wall_tie',
    unresolved_reason: '',
    proposed_wall_run_id: null,
    proposed_candidate_key: null,
    candidates: [
      candidate('candA', 'wallA', 'Wall A', 0.9, 'tied'),
      candidate('candB', 'wallB', 'Wall B', 0.89, 'tied'),
    ],
    rejected_candidates: [],
    existing_host: null,
    existing_hosts: [],
    decisions: [],
    ...overrides,
  }
}

function runPayload(overrides: Partial<HostSuggestionRunPayload> = {}): HostSuggestionRunPayload {
  return {
    run_id: 'run1',
    sheet_id: 's1',
    sheet_reference: 'A101',
    page_number: 1,
    sheet_revision: 'A',
    floor: 'Ground Floor',
    drawing_sha256: 'abc',
    region: [0, 0, 1, 1],
    settings: {},
    detector_version: 'host-suggest-1',
    cached: false,
    status: 'ok',
    warnings: [],
    counts: { openings: 1, confirmed: 0, pending: 0, pending_tie: 1, stale: 0, unresolved: 0, candidates: 2 },
    openings: [openingRow()],
    timings_ms: { total_ms: 12 },
    note: '',
    created_at: '2026-12-17T00:00:00Z',
    updated_at: '2026-12-17T00:00:00Z',
    history_depth: 0,
    undo_available: false,
    ...overrides,
  }
}

function confirmedRun(): HostSuggestionRunPayload {
  const existing = {
    id: 'host1',
    wall_run_id: 'wallB',
    wall_reference: 'Wall B',
    status: 'active',
    stale: false,
    stale_reason: '',
    evidence_version: 'ev-candB',
    geometry_snapshot: {},
    affects_faces: ['a', 'b'],
    approval: {},
    sheet_revision: 'A',
    location_evidence: {},
  }
  return runPayload({
    counts: { openings: 1, confirmed: 1, pending: 0, pending_tie: 0, stale: 0, unresolved: 0, candidates: 2 },
    undo_available: true,
    history_depth: 1,
    openings: [
      openingRow({
        status: 'confirmed',
        tie_reason: '',
        proposed_wall_run_id: 'wallB',
        proposed_candidate_key: 'candB',
        existing_host: existing,
        existing_hosts: [existing],
        candidates: [
          candidate('candA', 'wallA', 'Wall A', 0.9, 'alternative'),
          candidate('candB', 'wallB', 'Wall B', 0.89, 'existing_host'),
        ],
      }),
    ],
  })
}

function Harness({ onFocus = () => {} }: { onFocus?: () => void }) {
  const host = useHostWorkspace('s1', () => {})
  useEffect(() => {
    host.setPanelOpen(true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  return createElement(
    'div',
    null,
    createElement(
      'button',
      { type: 'button', 'data-testid': 'set-region', onClick: () => host.setRegionFromBox([0.05, 0.05, 0.95, 0.95]) },
      'set region',
    ),
    createElement(HostSuggestionPanel, {
      workspace: host,
      sheet,
      onOpenSheet: () => {},
      onFocusBox: onFocus,
    }),
  )
}

describe('Host suggestion panel', () => {
  it('renders nothing while the server flag is off', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            wall_measurements_enabled: false,
            wall_suggestions_enabled: false,
            host_suggestions_enabled: false,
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
    expect(container.querySelector('.host-panel')).toBeNull()
  })

  it('shows tied alternatives, supports keyboard confirm, detach and undo', async () => {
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
            typed_boq_links_enabled: true,
            pdfium_vector_extractor_enabled: false,
          })
        if (url.endsWith('/sheets/s1/host-suggestions') && method === 'POST') return json(current)
        if (url.includes('/openings/op1/confirm') && method === 'POST') {
          bodies.push(JSON.parse(String(init?.body ?? '{}')))
          current = confirmedRun()
          return json({
            run: current,
            host: {
              id: 'host1',
              wall_run_id: 'wallB',
              occurrence_id: 'op1',
              opening_entity_id: 'op1',
              reference: 'W01-1',
              category: 'window',
              tag: 'W01',
              grid_reference: 'Axis B between 2 and 4',
              affects_faces: ['a', 'b'],
              evidence_version: 'ev-candB',
            },
            decision: {
              id: 'dec1',
              opening_occurrence_id: 'op1',
              candidate_key: 'candB',
              wall_run_id: 'wallB',
              action: 'confirmed',
              evidence_version: 'ev-candB',
              geometry_snapshot: {},
              evidence: {},
              created_at: null,
            },
            breakdown: {
              wall_run: {
                id: 'wallB',
                sheet_id: 's1',
                source_entity_id: null,
                label: 'Wall B',
                reference: 'Wall B',
                points: [],
                sheet_revision: 'A',
                current_sheet_revision: 'A',
                sheet_revision_changed: false,
                grid_reference: '',
                length_m: null,
                height_m: null,
                thickness_m: '0.100',
                status: 'confirmed',
                confirmed_at: null,
                confirmed_by: 'QS',
              },
              path: { points: [], length_pt: 0, bbox: null },
              faces: [],
              grid: { wall: {}, openings: {} },
              host_openings: [],
              opening_counts: { total_distinct: 1, doors: 0, windows: 1, other: 0, counted_per_face: false, note: '' },
              draft_measurement: {
                status: 'pending_dimensions',
                length_m: null,
                height_m: null,
                thickness_m: '0.100',
                gross_area_per_face_m2: null,
                faces: [],
                note: '',
              },
            },
            idempotent: false,
          })
        }
        if (url.includes('/openings/op1/detach') && method === 'POST') {
          current = runPayload({ undo_available: true, history_depth: 2 })
          return json({
            run: current,
            decision: {
              id: 'dec2',
              opening_occurrence_id: 'op1',
              candidate_key: '',
              wall_run_id: 'wallB',
              action: 'detached',
              evidence_version: 'ev-candB',
              geometry_snapshot: {},
              evidence: {},
              created_at: null,
            },
          })
        }
        if (url.endsWith('/host-suggestions/run1/undo') && method === 'POST') {
          current = confirmedRun()
          return json(current)
        }
        if (url.endsWith('/host-suggestions/run1') && method === 'GET') return json(current)
        return json({})
      }),
    )
    act(() => {
      root.render(createElement(Harness))
    })
    await flush()
    click(container.querySelector('[data-testid="set-region"]'))
    await flush(1)
    const suggest = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Suggest hosts'),
    )
    click(suggest ?? null)
    await flush()
    expect(container.textContent).toContain('Pending tie')
    expect(container.textContent).toContain('parallel wall tie')
    expect(container.textContent).toContain('Wall A')
    expect(container.textContent).toContain('Wall B')
    expect(container.textContent).toContain('no forced nearest-wall assignment')

    // Keyboard: ArrowDown moves from Wall A to Wall B, Enter confirms it.
    const listbox = container.querySelector('[role="listbox"]') as HTMLElement
    act(() => {
      listbox.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true }))
    })
    await flush(1)
    act(() => {
      listbox.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    })
    await flush()
    expect(calls.some((call) => call.startsWith('POST') && call.includes('/confirm'))).toBe(true)
    expect(bodies[0].wall_run_id).toBe('wallB')
    expect(bodies[0].evidence_version).toBe('ev-candB')
    expect(container.textContent).toContain('Confirmed host')
    expect(container.textContent).toContain('no occurrence or bill row changed')

    const detach = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Detach host'),
    )
    click(detach ?? null)
    await flush()
    expect(calls.some((call) => call.startsWith('POST') && call.includes('/detach'))).toBe(true)
    expect(container.textContent).toContain('Pending tie')
    const undo = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Undo'),
    )
    expect(undo).toBeTruthy()
    click(undo ?? null)
    await flush()
    expect(calls.some((call) => call.startsWith('POST') && call.endsWith('/undo'))).toBe(true)
    expect(container.textContent).toContain('Confirmed host')
  })
})

describe('Host suggestion overlay', () => {
  it('draws exact opening span, hinge and candidate walls together', async () => {
    const calls: string[] = []
    const opening = openingRow({
      geometry: {
        ...openingRow().geometry,
        hinge: [0.37, 0.5],
      },
    })
    act(() => {
      root.render(
        createElement(
          'svg',
          null,
          createElement(HostSuggestionOverlay, {
            layer: {
              tool: 'none',
              regionBox: [0.1, 0.1, 0.9, 0.9],
              openings: [opening],
              selectedOpeningId: 'op1',
              selectedCandidateKey: 'candB',
              onSelectOpening: (id: string) => calls.push(`opening:${id}`),
              onSelectCandidate: (id: string) => calls.push(`candidate:${id}`),
              onDrawRegion: () => {},
              onCancelRegion: () => {},
            },
            draft: null,
            toScreen: (point) => ({ x: point.x * 100, y: point.y * 100 }),
          }),
        ),
      )
    })
    expect(container.querySelectorAll('.host-candidate-wall').length).toBe(2)
    expect(container.querySelector('.host-opening')).toBeTruthy()
    expect(container.querySelectorAll('circle').length).toBeGreaterThan(0)
    const wallHit = container.querySelector('.host-candidate-wall-hit')
    act(() => {
      wallHit?.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    })
    const openingHit = container.querySelector('.host-opening-hit')
    act(() => {
      openingHit?.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    })
    expect(calls).toEqual(['candidate:candA', 'opening:op1'])
  })
})
