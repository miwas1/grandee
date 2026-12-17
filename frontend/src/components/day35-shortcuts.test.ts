// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SimilarityMatch, SimilaritySearch } from '../api/types'
import type { SimilarityWorkspace as Workspace } from '../hooks/useSimilarityWorkspace'
import { SimilarityPanel } from './SimilarityPanel'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn()
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  act(() => root.unmount())
  container.remove()
})

const match: SimilarityMatch = {
  id: 'm1',
  search_id: 's1',
  sheet_id: 'sh1',
  drawing_id: 'd1',
  drawing_title: 'Plans',
  sheet_label: 'A101',
  sheet_title: 'Ground floor',
  page_number: 1,
  floor: 'Ground',
  grid_reference: null,
  bbox: [0.1, 0.1, 0.2, 0.2],
  centre: [0.15, 0.15],
  rotation: 0,
  mirrored: false,
  scale: 1,
  score: 0.9,
  components: {},
  flags: [],
  tags: [],
  kind: 'new',
  status: 'proposed',
  existing: null,
  entity_id: null,
  created_entity: false,
  proposed_entity_type_id: null,
  proposed_entity_type_code: null,
  proposed_boq_item_id: null,
  proposed_boq_set: false,
  decided_at: null,
}

const search: SimilaritySearch = {
  id: 's1',
  project_id: 'p1',
  template_id: 't1',
  template_name: 'Template',
  template_version: 1,
  template_current_version: 1,
  category: 'door',
  scope: 'sheet',
  scope_params: {},
  options: {},
  status: 'completed',
  progress: { sheets_total: 1, sheets_done: 1, fraction: 1, current_sheet_id: null },
  sheet_errors: {},
  stats: {},
  error: '',
  duration_s: 1,
  created_at: '',
  finished_at: null,
  display_threshold: 0.4,
  store_floor: 0.4,
  matches: [match],
}

function workspace(overrides: Partial<SimilarityMatch> = {}) {
  const current = { ...match, ...overrides }
  const requestDecision = vi.fn(async () => undefined)
  const setFocusedId = vi.fn()
  const value = {
    panelOpen: true,
    setPanelOpen: vi.fn(),
    tool: 'none',
    setTool: vi.fn(),
    selection: null,
    selectBox: vi.fn(),
    selectEntity: vi.fn(),
    selectCandidate: vi.fn(),
    adjustSelection: vi.fn(),
    clearSelection: vi.fn(),
    category: 'door',
    setCategory: vi.fn(),
    entityTypeId: null,
    setEntityTypeId: vi.fn(),
    boqItemId: null,
    setBoqItemId: vi.fn(),
    templates: [],
    templatesLoading: false,
    template: null,
    chooseTemplate: vi.fn(),
    scope: 'sheet',
    setScope: vi.fn(),
    region: null,
    setRegion: vi.fn(),
    floor: '',
    setFloor: vi.fn(),
    drawingIds: [],
    setDrawingIds: vi.fn(),
    options: { rotation: 'orthogonal', mirror: true, scale_min: 0.9, scale_max: 1.1, exclude_confirmed: true },
    setOptions: vi.fn(),
    search: { ...search, matches: [current] },
    running: false,
    busy: null,
    error: null,
    startSearch: vi.fn(),
    cancelSearch: vi.fn(),
    resumeSearch: vi.fn(),
    matches: [current],
    threshold: 0.5,
    setThreshold: vi.fn(),
    filter: 'all',
    setFilter: vi.fn(),
    hideConfirmed: false,
    setHideConfirmed: vi.fn(),
    sheetOnly: false,
    setSheetOnly: vi.fn(),
    selectedIds: [],
    setSelectedIds: vi.fn(),
    toggleSelected: vi.fn(),
    focusedId: current.id,
    setFocusedId,
    focusedMatch: current,
    pending: null,
    setPending: vi.fn(),
    requestDecision,
    applyDecision: vi.fn(),
    learnFromRejects: true,
    setLearnFromRejects: vi.fn(),
    updateMatch: vi.fn(),
    addExample: vi.fn(),
    removeExample: vi.fn(),
    settings: null,
    setConsent: vi.fn(),
    startFromEntity: vi.fn(),
    startFromCandidate: vi.fn(),
  }
  return { value: value as unknown as Workspace, requestDecision, setFocusedId }
}

function renderPanel(value: Workspace, onView = vi.fn()) {
  act(() => {
    root.render(
      createElement(SimilarityPanel, {
        workspace: value,
        sheet: {
          id: 'sh1',
          drawing_id: 'd1',
          page_number: 1,
          sheet_number: 'A101',
          title: 'Ground floor',
          revision: '',
          floor: 'Ground',
          width_pt: 842,
          height_pt: 595,
          rotation: 0,
          display_name: 'A101',
          full_label: 'A101',
          entity_count: 0,
          linked_count: 0,
          counts_toward_quantities: true,
        },
        drawings: [],
        entityTypes: [],
        sections: [],
        currency: 'NGN',
        onView,
      }),
    )
  })
}

function pressOn(element: Element, key: string) {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
  act(() => {
    element.dispatchEvent(event)
  })
  return event
}

describe('Find Similar gallery shortcuts stay inside the gallery', () => {
  it('A and R act on the focused match and never reach the window listener', () => {
    const { value, requestDecision } = workspace()
    renderPanel(value)
    const gallery = container.querySelector('.similarity-gallery')!
    expect(gallery).toBeTruthy()
    const windowSpy = vi.fn()
    window.addEventListener('keydown', windowSpy)
    const acceptEvent = pressOn(gallery, 'a')
    expect(acceptEvent.defaultPrevented).toBe(true)
    expect(requestDecision).toHaveBeenCalledWith('accept', ['m1'])
    expect(windowSpy).not.toHaveBeenCalled()
    const rejectEvent = pressOn(gallery, 'r')
    expect(rejectEvent.defaultPrevented).toBe(true)
    expect(requestDecision).toHaveBeenCalledWith('reject', ['m1'])
    expect(windowSpy).not.toHaveBeenCalled()
    window.removeEventListener('keydown', windowSpy)
  })

  it('rejected and accepted matches consume their keys without re-deciding or bubbling', () => {
    const rejected = workspace({ status: 'rejected', kind: 'previously_rejected' })
    renderPanel(rejected.value)
    const gallery = container.querySelector('.similarity-gallery')!
    const windowSpy = vi.fn()
    window.addEventListener('keydown', windowSpy)
    pressOn(gallery, 'r')
    expect(rejected.requestDecision).not.toHaveBeenCalled()
    expect(windowSpy).not.toHaveBeenCalled()
    act(() => root.unmount())
    root = createRoot(container)
    const accepted = workspace({ status: 'accepted', kind: 'confirmed' })
    renderPanel(accepted.value)
    const acceptedGallery = container.querySelector('.similarity-gallery')!
    pressOn(acceptedGallery, 'a')
    expect(accepted.requestDecision).not.toHaveBeenCalled()
    expect(windowSpy).not.toHaveBeenCalled()
    window.removeEventListener('keydown', windowSpy)
  })
})
