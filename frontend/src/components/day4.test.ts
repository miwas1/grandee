// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Entity, Sheet } from '../api/types'
import { Day4WallPanel } from './Day4WallPanel'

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

async function flush(rounds = 6) {
  for (let index = 0; index < rounds; index++) {
    await act(async () => {
      await Promise.resolve()
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }
}

const sheet: Sheet = {
  id: 's1',
  drawing_id: 'd1',
  page_number: 1,
  sheet_number: 'A101',
  title: 'Ground',
  revision: '',
  floor: 'Ground',
  width_pt: 842,
  height_pt: 595,
  rotation: 0,
  display_name: 'A101',
  full_label: 'A101',
  entity_count: 2,
  linked_count: 0,
  counts_toward_quantities: true,
}

function entity(id: string, category: Entity['category'], typeCode: string): Entity {
  return {
    id,
    sheet_id: 's1',
    entity_type_id: `t-${typeCode}`,
    type_code: typeCode,
    type_name: category,
    category,
    unit: category === 'wall' ? 'm' : 'No.',
    label: `${typeCode}-1`,
    reference: `${typeCode}-1`,
    x: 0.5,
    y: 0.5,
    points: category === 'wall' ? [[0.4, 0.3], [0.4, 0.7]] : [],
    bbox: [],
    notes: '',
    source: 'manual',
    verification: 'unverified',
    confidence: null,
    boq_item_id: null,
    boq_item_code: null,
    boq_item_description: null,
    tag: '',
    subtype: '',
    attributes: {},
    evidence: {},
    detection_key: '',
    analysis_run_id: null,
    duplicate_of_id: null,
    rejection_reason: '',
    boq_assignment: '',
    verified_at: null,
    created_at: '',
    updated_at: '',
  }
}

const wall = entity('w1', 'wall', 'WALL')
const door = entity('d1', 'door', 'D01')

const wallRun = {
  id: 'wr1',
  sheet_id: 's1',
  source_entity_id: 'w1',
  label: 'Wall WALL-1',
  reference: 'Wall WALL-1',
  points: [[0.4, 0.3], [0.4, 0.7]],
  sheet_revision: '',
  current_sheet_revision: '',
  sheet_revision_changed: false,
  grid_reference: 'Axis B between 2 and 4',
  length_m: '6.000',
  height_m: '3.000',
  thickness_m: '0.100',
  status: 'confirmed',
  confirmed_at: '2026-12-17T00:00:00Z',
  confirmed_by: 'QS',
}

const breakdown = {
  wall_run: wallRun,
  path: { points: wallRun.points, length_pt: 200, bbox: [0.4, 0.3, 0.4, 0.7] },
  faces: [
    { face_id: 'a', side: 'left', points: wallRun.points, offset_m: '0.050', offset_pending_scale: false },
    { face_id: 'b', side: 'right', points: wallRun.points, offset_m: '0.050', offset_pending_scale: false },
  ],
  grid: { wall: { grid_text: 'Axis B between 2 and 4', status: 'current' }, openings: {} },
  host_openings: [],
  opening_counts: { total_distinct: 0, doors: 0, windows: 0, other: 0, counted_per_face: false, note: '' },
  draft_measurement: {
    status: 'draft',
    length_m: '6.000',
    height_m: '3.000',
    thickness_m: '0.100',
    gross_area_per_face_m2: '18.00',
    faces: [
      { face_id: 'a', gross_area_m2: '18.00', approved_deduction_m2: '0.00', net_area_m2: '18.00', status: 'draft_pending_deduction_approval', deductions: [] },
      { face_id: 'b', gross_area_m2: '18.00', approved_deduction_m2: '0.00', net_area_m2: '18.00', status: 'draft_pending_deduction_approval', deductions: [] },
    ],
    note: '',
  },
}

describe('Day 4 wall panel', () => {
  it('renders nothing while the feature flag is off', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ wall_measurements_enabled: false, typed_boq_links_enabled: false, pdfium_vector_extractor_enabled: false }), { status: 200, headers: { 'Content-Type': 'application/json' } })),
    )
    act(() => {
      root.render(createElement(Day4WallPanel, { entity: wall, sheet, entities: [wall, door] }))
    })
    await flush()
    expect(container.textContent).toBe('')
  })

  it('confirms a wall run, hosts an opening and shows the draft breakdown', async () => {
    const calls: string[] = []
    let created = false
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = init?.method ?? 'GET'
        calls.push(`${method} ${url}`)
        const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
        if (url.includes('/day4/status')) return json({ wall_measurements_enabled: true, typed_boq_links_enabled: true, pdfium_vector_extractor_enabled: false })
        if (url.endsWith('/sheets/s1/wall-runs') && method === 'GET') return json({ sheet_id: 's1', wall_runs: created ? [wallRun] : [] })
        if (url.endsWith('/sheets/s1/wall-runs') && method === 'POST') {
          created = true
          return json(wallRun)
        }
        if (url.includes('/wall-runs/wr1/breakdown')) return json(breakdown)
        if (url.includes('/wall-runs/wr1/openings')) return json({ id: 'h1', wall_run_id: 'wr1', occurrence_id: 'd1', opening_entity_id: 'd1', reference: 'D01-1', category: 'door', tag: '', grid_reference: '', affects_faces: ['a', 'b'] })
        return json({})
      }),
    )
    act(() => {
      root.render(createElement(Day4WallPanel, { entity: wall, sheet, entities: [wall, door] }))
    })
    await flush()
    const create = Array.from(container.querySelectorAll('button')).find((button) => (button.textContent ?? '').includes('Create & confirm'))
    expect(create).toBeTruthy()
    act(() => {
      create?.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }))
    })
    await flush()
    expect(container.textContent).toContain('Axis B between 2 and 4')
    expect(container.textContent).toContain('18.00')
    const host = Array.from(container.querySelectorAll('button')).find((button) => (button.textContent ?? '').includes('Host on wall'))
    expect(host).toBeTruthy()
    act(() => {
      host?.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }))
    })
    await flush()
    expect(calls.some((call) => call.startsWith('POST') && call.includes('/wall-runs/wr1/openings'))).toBe(true)
  })
})
