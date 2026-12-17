// @vitest-environment jsdom
import { act, createElement, useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { RoomProposal, RoomProposalRunPayload, Sheet } from '../api/types'
import { useRoomWorkspace } from '../hooks/useRoomWorkspace'
import { RoomProposalPanel } from './RoomProposalPanel'
import { RoomProposalOverlay } from './RoomProposalOverlay'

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
  entity_count: 0,
  linked_count: 0,
  counts_toward_quantities: true,
}

function room(overrides: Partial<RoomProposal> = {}): RoomProposal {
  return {
    room_id: 'rm_01_aaaa',
    polygon: [
      [0.2, 0.4],
      [0.5, 0.4],
      [0.5, 0.6],
      [0.2, 0.6],
      [0.2, 0.4],
    ],
    holes: [],
    has_holes: false,
    centroid: [0.35, 0.5],
    area_preview_pt2: 14000,
    area_unit: 'pt^2',
    physical_floor_area_m2: null,
    is_topology_preview: true,
    space_type: 'room',
    source: 'centreline_topology',
    name: 'LIVING',
    name_status: 'single',
    label_candidates: [{ text: 'LIVING', centre: [0.35, 0.5] }],
    review_status: 'pending_review',
    manual_edits: 0,
    wall_face_adjacency: [
      {
        wall_run_id: 'w1',
        wall_reference: 'Outer',
        wall_points: [
          [0.2, 0.4],
          [0.5, 0.4],
        ],
        grid_reference: '',
        face_id: 'a',
        face_label: 'Face A',
        side: 'left',
        face_points: [
          [0.2, 0.4],
          [0.5, 0.4],
        ],
        face_offset_pending_scale: false,
        distance_pt: 0,
        shared_length_pt: 120,
      },
    ],
    touches_exterior: true,
    evidence_version: 'ev1',
    ...overrides,
  }
}

function runPayload(overrides: Partial<RoomProposalRunPayload> = {}): RoomProposalRunPayload {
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
    detector_version: 'room-topology-1',
    cached: false,
    rebuilt: false,
    wall_geometry_changed: false,
    previous_wall_geometry_fingerprint: 'wf1',
    wall_geometry_fingerprint: 'wf1',
    status: 'ok',
    warnings: [],
    counts: { rooms: 1, confirmed_rooms: 0, exterior_spaces: 1, closures: 1, repair_issues: 1, snapped_endpoints: 1 },
    rooms: [room()],
    exterior_spaces: [
      {
        exterior_id: 'ext_1',
        space_type: 'exterior',
        is_room: false,
        polygon: [
          [0.1, 0.1],
          [0.9, 0.1],
          [0.9, 0.9],
          [0.1, 0.9],
          [0.1, 0.1],
        ],
        holes: [],
        area_preview_pt2: 10000,
        area_unit: 'pt^2',
        physical_floor_area_m2: null,
        note: '',
      },
    ],
    repair_issues: [
      {
        issue_id: 'ri_1',
        kind: 'dangle',
        message: 'Dangling wall edge does not close a room.',
        coordinates: [],
        repair_location: [0.5, 0.5],
        focus_box: [0.45, 0.45, 0.55, 0.55],
        requires_repair: true,
      },
    ],
    dangles: [],
    cuts: [],
    invalid_rings: [],
    temporary_closures: [
      {
        kind: 'temporary_opening_closure',
        billable: false,
        opening_occurrence_id: 'd1',
        opening_reference: 'D01-1',
        wall_run_ids: ['w1'],
        gap_length_pt: 40,
        reason: 'opening_span_covers_gap',
        points: [
          [0.5, 0.4],
          [0.5, 0.45],
        ],
      },
    ],
    billable_closures: [],
    snap_evidence: [],
    walls: [],
    openings: [],
    timings_ms: { total_ms: 12 },
    note: '',
    approved_versions: [],
    created_at: '2026-12-17T00:00:00Z',
    updated_at: '2026-12-17T00:00:00Z',
    history_depth: 0,
    undo_available: false,
    ...overrides,
  }
}

function Harness() {
  const rooms = useRoomWorkspace('s1', () => {})
  useEffect(() => {
    rooms.setPanelOpen(true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  return createElement(
    'div',
    null,
    createElement(
      'button',
      { type: 'button', 'data-testid': 'set-region', onClick: () => rooms.setRegionFromBox([0.05, 0.05, 0.95, 0.95]) },
      'set region',
    ),
    createElement(RoomProposalPanel, {
      workspace: rooms,
      sheet,
      onOpenSheet: () => {},
      onFocusBox: () => {},
    }),
  )
}

describe('Room proposal panel', () => {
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
    expect(container.querySelector('.room-panel')).toBeNull()
  })

  it('recovers rooms, edits boundaries, splits/merges, reviews and approves versions', async () => {
    const calls: string[] = []
    let current = runPayload()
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
            typed_boq_links_enabled: true,
            pdfium_vector_extractor_enabled: false,
          })
        if (url.endsWith('/sheets/s1/room-proposals') && method === 'POST') return json(current)
        if (url.includes('/rooms/rm_01_aaaa/rename')) {
          current = runPayload({
            undo_available: true,
            rooms: [room({ name: 'DINING', name_status: 'manual', manual_edits: 1 })],
          })
          return json(current)
        }
        if (url.includes('/rooms/rm_01_aaaa/correct')) {
          current = runPayload({
            undo_available: true,
            rooms: [room({ manual_edits: 1 })],
          })
          return json(current)
        }
        if (url.includes('/rooms/rm_01_aaaa/split')) {
          current = runPayload({
            undo_available: true,
            rooms: [room({ room_id: 'rm_01_aaaa' }), room({ room_id: 'rm_02_bbbb', name: 'KITCHEN' })],
          })
          return json(current)
        }
        if (url.endsWith('/room-proposals/run1/undo')) {
          current = runPayload({ undo_available: false, rooms: [room()] })
          return json(current)
        }
        if (url.includes('/rooms/rm_01_aaaa/review')) {
          current = runPayload({
            counts: { rooms: 1, confirmed_rooms: 1, exterior_spaces: 1, closures: 1, repair_issues: 1 },
            rooms: [room({ review_status: 'confirmed', reviewed_by: 'QS' })],
          })
          return json(current)
        }
        if (url.endsWith('/room-proposals/run1/approve')) {
          const version = {
            id: 'v1',
            sheet_id: 's1',
            sheet_revision: 'A',
            floor: 'Ground Floor',
            version_number: 1,
            wall_geometry_fingerprint: 'wf1',
            rooms: [room({ review_status: 'confirmed' })],
            room_count: 1,
            approved_by: 'QS',
            note: 'checked',
            created_at: null,
          }
          current = runPayload({
            approved_versions: [version],
            rooms: [room({ review_status: 'confirmed' })],
            counts: { rooms: 1, confirmed_rooms: 1, exterior_spaces: 1, closures: 1, repair_issues: 1 },
          })
          return json({ run: current, version })
        }
        return json({})
      }),
    )
    act(() => {
      root.render(createElement(Harness))
    })
    await flush()
    click(container.querySelector('[data-testid="set-region"]'))
    await flush(1)
    const recover = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Recover rooms'),
    )
    click(recover ?? null)
    await flush()
    expect(container.textContent).toContain('LIVING')
    expect(container.textContent).toContain('temporary closure')
    expect(container.textContent).toContain('non-billable')
    expect(container.textContent).toContain('not physical m²')
    expect(container.textContent).toContain('Face A')

    // Rename room.
    const nameInput = container.querySelector('input[placeholder="Type a room name"]') as HTMLInputElement
    act(() => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set
      setter?.call(nameInput, 'DINING')
      nameInput.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await flush(1)
    const rename = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').trim() === 'Rename',
    )
    click(rename ?? null)
    await flush()
    expect(container.textContent).toContain('DINING')
    expect(calls.some((call) => call.includes('/rename'))).toBe(true)

    // Correct boundary.
    const apply = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Apply boundary'),
    )
    click(apply ?? null)
    await flush()
    expect(calls.some((call) => call.includes('/correct'))).toBe(true)

    // Split then undo.
    const split = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Split room'),
    )
    click(split ?? null)
    await flush()
    expect(calls.some((call) => call.includes('/split'))).toBe(true)
    const undo = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Undo'),
    )
    click(undo ?? null)
    await flush()

    // Confirm room and approve a preserved version.
    const confirm = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Confirm room'),
    )
    click(confirm ?? null)
    await flush()
    const approve = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Approve room-plan version'),
    )
    expect((approve as HTMLButtonElement)?.disabled).toBe(false)
    click(approve ?? null)
    await flush()
    expect(calls.some((call) => call.endsWith('/approve'))).toBe(true)
    expect(container.textContent).toContain('Version 1')
    expect(container.textContent).toContain('preserved')
  })
})

describe('Room proposal overlay', () => {
  it('renders rooms, exterior, closures and clickable repair issues', async () => {
    const calls: string[] = []
    act(() => {
      root.render(
        createElement(
          'svg',
          null,
          createElement(RoomProposalOverlay, {
            layer: {
              tool: 'none',
              regionBox: [0.1, 0.1, 0.9, 0.9],
              rooms: [room()],
              exteriorSpaces: [
                {
                  exterior_id: 'ext_1',
                  space_type: 'exterior',
                  is_room: false,
                  polygon: [
                    [0.1, 0.1],
                    [0.9, 0.1],
                    [0.9, 0.9],
                    [0.1, 0.9],
                    [0.1, 0.1],
                  ],
                  holes: [],
                  area_preview_pt2: 1000,
                  area_unit: 'pt^2',
                  physical_floor_area_m2: null,
                  note: '',
                },
              ],
              repairIssues: [
                {
                  issue_id: 'ri_1',
                  kind: 'dangle',
                  message: 'Dangling wall edge',
                  coordinates: [],
                  repair_location: [0.5, 0.5],
                  focus_box: [0.4, 0.4, 0.6, 0.6],
                  requires_repair: true,
                },
              ],
              temporaryClosures: [
                {
                  kind: 'temporary_opening_closure',
                  billable: false,
                  opening_occurrence_id: 'd1',
                  opening_reference: 'D01-1',
                  wall_run_ids: ['w1'],
                  gap_length_pt: 30,
                  reason: '',
                  points: [
                    [0.5, 0.4],
                    [0.5, 0.45],
                  ],
                },
              ],
              selectedRoomId: 'rm_01_aaaa',
              selectedIssueId: null,
              onSelectRoom: (id: string) => calls.push(`room:${id}`),
              onSelectIssue: (id: string) => calls.push(`issue:${id}`),
              onDrawRegion: () => {},
              onCancelRegion: () => {},
            },
            draft: null,
            toScreen: (point) => ({ x: point.x * 100, y: point.y * 100 }),
          }),
        ),
      )
    })
    expect(container.querySelectorAll('.room-polygon').length).toBe(1)
    expect(container.querySelector('.room-exterior-space')).toBeTruthy()
    expect(container.querySelector('.room-temporary-closure')).toBeTruthy()
    expect(container.querySelector('.room-repair-issue')).toBeTruthy()
    const hit = container.querySelector('.room-polygon-hit')
    act(() => {
      hit?.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    })
    const issueCircle = container.querySelector('.room-repair-issue circle')
    act(() => {
      issueCircle?.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    })
    expect(calls).toEqual(['room:rm_01_aaaa', 'issue:ri_1'])
  })
})
