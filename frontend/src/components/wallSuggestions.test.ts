// @vitest-environment jsdom
import { act, createElement, useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Sheet, WallSuggestionCandidate, WallSuggestionRunPayload } from '../api/types'
import { useWallWorkspace } from '../hooks/useWallWorkspace'
import { WallSuggestionPanel } from './WallSuggestionPanel'
import { WallSuggestionOverlay } from './WallSuggestionOverlay'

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
  floor: 'Ground',
  width_pt: 1190,
  height_pt: 842,
  rotation: 0,
  display_name: 'A101',
  full_label: 'A101 · Ground · Rev A',
  entity_count: 0,
  linked_count: 0,
  counts_toward_quantities: true,
}

function candidate(id: string, ambiguous: boolean): WallSuggestionCandidate {
  return {
    candidate_id: id,
    centerline: [
      [0.1, 0.2],
      [0.4, 0.2],
    ],
    faces: {
      a: [
        [0.1, 0.19],
        [0.4, 0.19],
      ],
      b: [
        [0.1, 0.21],
        [0.4, 0.21],
      ],
    },
    length_pt: 300,
    separation_pt: 6,
    physical_thickness_m: null,
    orientation_deg: 0,
    score: 0.82,
    ambiguous,
    ambiguous_reasons: ambiguous ? ['no_junction_support'] : [],
    classification: 'provisional',
    internal_external: 'unclassified',
    manual_edits: 0,
    grid_reference: 'Axis B between 2 and 4',
    sheet_id: 's1',
    sheet_reference: 'A101 · Ground · Rev A',
    page_number: 1,
    sheet_revision: 'A',
    focus_box: [0.1, 0.19, 0.4, 0.21],
    existing_wall_run_id: null,
    evidence: {
      primitive_ids: [10, 11],
      junction_support: 2,
      gaps: [],
      openings: [],
      rescued_flags: [],
    },
  }
}

const baseRun: WallSuggestionRunPayload = {
  run_id: 'run1',
  sheet_id: 's1',
  sheet_reference: 'A101 · Ground · Rev A',
  page_number: 1,
  sheet_revision: 'A',
  drawing_sha256: 'abc',
  region: [0.05, 0.05, 0.5, 0.5],
  settings: {},
  detector_version: 'wall-suggest-1',
  cached: false,
  status: 'ok',
  warnings: [],
  counts: { candidates: 2, ambiguous_candidates: 1 },
  bands: [{ separation_pt: 6, pair_count: 4, shared_length_pt: 1200, source: 'repeated_parallel_pairs' }],
  candidates: [candidate('ws_aaaaaa', false), candidate('ws_bbbbbb', true)],
  decisions: [],
  accepted_keys: [],
  rejected_keys: [],
  rejected_lines: [],
  rejected_pairs: [],
  timings_ms: { extraction_ms: 12, detection_ms: 4, total_ms: 16, path: 'pdfminer' },
  region_pt: [60, 42, 595, 421],
  note: '',
  created_at: '2026-12-17T00:00:00Z',
  updated_at: '2026-12-17T00:00:00Z',
  history_depth: 0,
  undo_available: false,
}

const acceptResult = {
  wall_run: {
    id: 'wr1',
    sheet_id: 's1',
    source_entity_id: null,
    label: 'Wall 1',
    reference: 'Wall 1',
    points: [
      [0.1, 0.2],
      [0.4, 0.2],
    ],
    sheet_revision: 'A',
    current_sheet_revision: 'A',
    sheet_revision_changed: false,
    grid_reference: 'Axis B between 2 and 4',
    length_m: null,
    height_m: null,
    thickness_m: '0.100',
    status: 'confirmed',
    confirmed_at: '2026-12-17T00:00:00Z',
    confirmed_by: 'QS',
  },
  decision: { id: 'dec1', candidate_key: 'ws_aaaaaa', decision: 'accepted', wall_run_id: 'wr1' },
  breakdown: {
    wall_run: {
      id: 'wr1',
      sheet_id: 's1',
      source_entity_id: null,
      label: 'Wall 1',
      reference: 'Wall 1',
      points: [
        [0.1, 0.2],
        [0.4, 0.2],
      ],
      sheet_revision: 'A',
      current_sheet_revision: 'A',
      sheet_revision_changed: false,
      grid_reference: 'Axis B between 2 and 4',
      length_m: null,
      height_m: null,
      thickness_m: '0.100',
      status: 'confirmed',
      confirmed_at: null,
      confirmed_by: 'QS',
    },
    path: { points: [[0.1, 0.2], [0.4, 0.2]], length_pt: 300, bbox: [0.1, 0.2, 0.4, 0.2] },
    faces: [],
    grid: { wall: { grid_text: 'Axis B between 2 and 4' }, openings: {} },
    host_openings: [],
    opening_counts: { total_distinct: 0, doors: 0, windows: 0, other: 0, counted_per_face: false, note: '' },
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
}

function Harness({ onTrace }: { onTrace?: () => void }) {
  const wall = useWallWorkspace('s1', () => {})
  useEffect(() => {
    wall.setPanelOpen(true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  return createElement(
    'div',
    null,
    createElement(
      'button',
      { type: 'button', 'data-testid': 'set-region', onClick: () => wall.setRegionFromBox([0.05, 0.05, 0.5, 0.5]) },
      'set region',
    ),
    createElement(WallSuggestionPanel, {
      workspace: wall,
      sheet,
      onOpenSheet: () => {},
      onOpenGridReference: () => {},
      onTraceManually: onTrace ?? (() => {}),
    }),
  )
}

describe('Wall suggestion panel', () => {
  it('renders nothing while the server flag is off', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            wall_measurements_enabled: false,
            wall_suggestions_enabled: false,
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
    expect(container.querySelector('.wall-panel')).toBeNull()
  })

  it('selects a region, suggests, filters ambiguous runs, accepts and edits proposals', async () => {
    const calls: string[] = []
    let currentRun = baseRun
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
            typed_boq_links_enabled: true,
            pdfium_vector_extractor_enabled: false,
          })
        if (url.endsWith('/sheets/s1/wall-suggestions') && method === 'POST') return json(baseRun)
        if (url.includes('/wall-suggestions/run1/candidates/ws_aaaaaa/accept') && method === 'POST') {
          const body = JSON.parse(String(init?.body ?? '{}'))
          expect(body.length_m).toBeNull()
          expect(body.height_m).toBeNull()
          currentRun = { ...baseRun, candidates: [candidate('ws_bbbbbb', true)], accepted_keys: ['ws_aaaaaa'] }
          return json(acceptResult)
        }
        if (url.includes('/wall-suggestions/run1/candidates/ws_bbbbbb/edit') && method === 'POST') {
          currentRun = {
            ...baseRun,
            candidates: [candidate('ws_bbbbbb', true), candidate('ws_cccccc', false)],
            undo_available: true,
            history_depth: 1,
          }
          return json(currentRun)
        }
        if (url.endsWith('/wall-suggestions/run1/undo') && method === 'POST') {
          currentRun = baseRun
          return json(currentRun)
        }
        if (url.endsWith('/wall-suggestions/run1') && method === 'GET') return json(currentRun)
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
      (button.textContent ?? '').includes('Suggest walls'),
    )
    expect(suggest).toBeTruthy()
    click(suggest ?? null)
    await flush()
    expect(container.textContent).toContain('2 active proposals')
    expect(container.textContent).toContain('ambiguous')

    const ambiguous = container.querySelector('input[type="checkbox"]') as HTMLInputElement
    click(ambiguous)
    await flush(1)
    expect(container.textContent).toContain('bbbbbb')
    expect(container.textContent).not.toContain('aaaaaa')

    // Select the ambiguous proposal and inspect its evidence.
    const select = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('bbbbbb'),
    )
    click(select ?? null)
    await flush(1)
    expect(container.textContent).toContain('no junction support')
    expect(container.textContent).toContain('not a physical thickness')

    // Split -> edit endpoint, then undo.
    const split = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Split in half'),
    )
    click(split ?? null)
    await flush()
    expect(calls.some((call) => call.startsWith('POST') && call.includes('/edit'))).toBe(true)
    const undo = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Undo'),
    )
    expect(undo).toBeTruthy()
    click(undo ?? null)
    await flush()

    // Clear the ambiguous-only filter, select the clear proposal and accept with
    // blank dimensions (never assumed).
    const filterAgain = container.querySelector('input[type="checkbox"]') as HTMLInputElement
    click(filterAgain)
    await flush(1)
    const clearSelect = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('aaaaaa'),
    )
    click(clearSelect ?? null)
    await flush(1)
    const accept = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Accept as wall run'),
    )
    click(accept ?? null)
    await flush()
    expect(calls.some((call) => call.startsWith('POST') && call.includes('/accept'))).toBe(true)
    expect(container.textContent).toContain('Accepted wall run')
    expect(container.textContent).toContain('no bill row changed')
  })
})

describe('Wall suggestion overlay', () => {
  it('renders dashed centrelines and region box', async () => {
    const calls: string[] = []
    act(() => {
      root.render(
        createElement(
          'svg',
          null,
          createElement(WallSuggestionOverlay, {
            layer: {
              tool: 'none',
              regionBox: [0.1, 0.1, 0.4, 0.4],
              candidates: [candidate('ws_aaaaaa', false), candidate('ws_bbbbbb', true)],
              selectedId: 'ws_aaaaaa',
              onSelectCandidate: (id: string) => calls.push(id),
              onDrawRegion: () => {},
              onCancelRegion: () => {},
            },
            draft: null,
            toScreen: (point) => ({ x: point.x * 100, y: point.y * 100 }),
          }),
        ),
      )
    })
    const groups = container.querySelectorAll('.wall-candidate')
    expect(groups.length).toBe(2)
    expect(container.querySelector('.wall-region-box')).toBeTruthy()
    const hit = container.querySelector('.wall-candidate-hit')
    act(() => {
      hit?.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    })
    expect(calls).toEqual(['ws_aaaaaa'])
  })
})
