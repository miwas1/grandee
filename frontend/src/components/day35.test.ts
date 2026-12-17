// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Project, Sheet } from '../api/types'
import { TopBar } from './TopBar'
import { ViewerToolbar } from './ViewerToolbar'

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

async function flush(rounds = 6) {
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
  width_pt: 595,
  height_pt: 842,
  rotation: 0,
  display_name: 'A101',
  full_label: 'A101 · Ground floor · Rev 01',
  entity_count: 2,
  linked_count: 2,
  counts_toward_quantities: true,
  updated_at: '2026-12-17T00:00:00+00:00',
}

const project = {
  id: 'p1',
  name: 'Project',
  client_name: '',
  location: '',
  currency: 'NGN',
  created_at: '',
  updated_at: '',
  drawings: [],
  drawing_count: 0,
  sheet_count: 1,
  entity_count: 2,
  item_count: 1,
} as Project

describe('Day 3.5 UI integrity', () => {
  it('TopBar exposes both draft and reviewed export actions', () => {
    render(
      createElement(TopBar, {
        projects: [project],
        project,
        onSelectProject: () => {},
        onCreateProject: () => {},
        onPickFile: () => {},
        uploading: false,
        saving: false,
        history: { undo_available: false, redo_available: false, last_action: null },
        onUndo: () => {},
        onRedo: () => {},
        exportUrl: '/api/projects/p1/export.xlsx?mode=draft',
        onExportReviewed: () => {},
        exportReviewedBusy: false,
        onOpenAnalysis: () => {},
        onToggleReview: () => {},
        reviewOpen: false,
      }),
    )
    const labels = Array.from(container.querySelectorAll('a,button')).map((node) => node.textContent ?? '')
    expect(labels.some((text) => text.includes('Export draft'))).toBe(true)
    expect(labels.some((text) => text.includes('Export reviewed'))).toBe(true)
  })

  it('sheet exclusion toggle previews affected rows before applying', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/scope-preview')) {
        return new Response(
          JSON.stringify({
            sheet_id: 's1',
            sheet_label: 'A101',
            current: true,
            proposed: false,
            affected_item_ids: ['i1'],
            items: [
              {
                item_id: 'i1',
                code: 'D.01',
                description: 'Door D01',
                unit: 'No.',
                linked_before: 2,
                linked_after: 1,
                effective_before: '2.000',
                effective_after: '1.000',
                amount_before: '170000.00',
                amount_after: '85000.00',
                amount_delta: '-85000.00',
                overridden: false,
                will_invalidate_verification: true,
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } })
    })
    vi.stubGlobal('fetch', fetchMock)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      createElement(
        QueryClientProvider,
        { client },
        createElement(ViewerToolbar, {
          projectId: 'p1',
          sheet,
          sheets: [sheet],
          tool: 'select',
          onToolChange: () => {},
          onSelectSheet: () => {},
          zoom: 1,
          onZoomIn: () => {},
          onZoomOut: () => {},
          onFit: () => {},
          activeItemLabel: null,
          notify: () => {},
          gridPanelOpen: false,
          onToggleGridPanel: () => {},
          gridsVisible: true,
          onToggleGridsVisible: () => {},
          gridAxisCount: 0,
          benchmarkPanelOpen: false,
          onToggleBenchmarkPanel: () => {},
          benchmarkCount: 0,
          detectorPanelOpen: false,
          onToggleDetectorPanel: () => {},
          detectorCount: 0,
          similarityPanelOpen: false,
          onToggleSimilarityPanel: () => {},
          similarityCount: 0,
          wallSuggestionsEnabled: false,
          wallPanelOpen: false,
          onToggleWallPanel: () => {},
          wallCount: 0,
          hostSuggestionsEnabled: false,
          hostPanelOpen: false,
          onToggleHostPanel: () => {},
          hostCount: 0,
          roomSuggestionsEnabled: false,
          roomPanelOpen: false,
          onToggleRoomPanel: () => {},
          roomCount: 0,
          scheduleExtractionEnabled: false,
          schedulePanelOpen: false,
          onToggleSchedulePanel: () => {},
          dimensionsEnabled: false,
          dimensionPanelOpen: false,
          onToggleDimensionPanel: () => {},
          dimensionCount: 0,
          scheduleCount: 0,
        }),
      ),
    )
    const toggle = Array.from(container.querySelectorAll('button')).find((button) =>
      (button.textContent ?? '').includes('Counts in quantities'),
    )
    expect(toggle).toBeTruthy()
    click(toggle ?? null)
    await flush()
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('scope-preview?counts_toward_quantities=false'))).toBe(true)
    expect(container.textContent).toContain('Exclude sheet from quantities?')
    expect(container.textContent).toContain('D.01')
    expect(container.textContent).toContain('-85000.00')
  })
})
