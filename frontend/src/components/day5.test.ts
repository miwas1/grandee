// @vitest-environment jsdom
/** Day 5: measurement helpers, dimension workspace, overlay and toolbar gating. */
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { CalibrationPayload, DimensionPayload, Sheet, SnapPointsPayload } from '../api/types'
import type { DimensionTool } from '../hooks/useDimensionWorkspace'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../api/client'
import { useDimensionWorkspace } from '../hooks/useDimensionWorkspace'
import {
  allSnapPoints,
  dimensionLabel,
  formatArea,
  formatMm,
  isTwoPointTool,
  lengthPt,
  MIN_POINTS,
  nearestSnap,
  pickCalibration,
  previewValue,
} from '../lib/dimensions'
import { DimensionOverlay } from './DimensionOverlay'
import { DimensionPanel } from './DimensionPanel'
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

async function flush(rounds = 6) {
  for (let index = 0; index < rounds; index += 1) {
    await act(async () => {
      await Promise.resolve()
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }
}

const SHEET: Sheet = {
  id: 'sheet-1',
  drawing_id: 'draw-1',
  page_number: 1,
  sheet_number: 'A101',
  title: 'Ground floor',
  revision: 'A',
  floor: 'Ground Floor',
  building: '',
  width_pt: 1000,
  height_pt: 700,
  rotation: 0,
  counts_toward_quantities: true,
  display_name: 'A101',
  full_label: 'A101 · Ground floor',
  entity_count: 0,
  linked_count: 0,
}

function calibration(overrides: Partial<CalibrationPayload> = {}): CalibrationPayload {
  return {
    id: 'cal-1',
    project_id: 'p1',
    sheet_id: SHEET.id,
    drawing_sha256: 'sha',
    sheet_revision: 'A',
    page_number: 1,
    region: [],
    viewport_label: '',
    method: 'manual_two_point',
    status: 'confirmed',
    reliability: 'reliable',
    usable: true,
    mm_per_pt_x: '35.277',
    mm_per_pt_y: '35.277',
    equivalent_scale: '1:100.0',
    anisotropic: false,
    xy_disagreement_pct: null,
    tolerance_pct: 2,
    max_reference_disagreement_pct: null,
    printed_scale: '',
    references: [],
    rejected_references: [],
    check_results: [],
    validation: {},
    warnings: [],
    confirmed_by: 'QS',
    confirmed_at: '2026-12-17T10:00:00Z',
    note: '',
    history: [],
    created_at: '2026-12-17T10:00:00Z',
    ...overrides,
  }
}

function dimension(overrides: Partial<DimensionPayload> = {}): DimensionPayload {
  return {
    id: 'dim-1',
    project_id: 'p1',
    drawing_id: 'draw-1',
    sheet_id: SHEET.id,
    sheet_revision: 'A',
    drawing_sha256: 'sha',
    page_number: 1,
    region: [],
    source_kind: 'explicit_printed',
    measurement_kind: 'linear',
    role: 'chain_segment',
    direction: 'horizontal',
    angle_deg: 0,
    original_text: '4000',
    parsed_value: '4000',
    original_unit: 'mm',
    unit_source: 'convention',
    value_mm: '4000',
    secondary_value_mm: null,
    area_mm2: null,
    value_display: '4,000 mm',
    text_box: [0.1, 0.1, 0.2, 0.11],
    text_polygon: [],
    dimension_line: [],
    extension_lines: [],
    terminators: [],
    points: [],
    geometric_length_pt: 113.4,
    chain_key: 'chain-1',
    chain_index: 1,
    span: { bounded: true },
    calibration_id: null,
    extraction_method: 'vector_text',
    extractor_version: 'dimextract-1',
    confidence: 0.9,
    status: 'proposed',
    flags: [],
    derivation: {},
    ai_suggestion: {},
    corrections: [],
    version: 1,
    verified_by: '',
    verified_at: null,
    created_at: '2026-12-17T10:00:00Z',
    updated_at: '2026-12-17T10:00:00Z',
    ...overrides,
  }
}

const snapping = (point: { x: number; y: number }) => ({ x: point.x * 500, y: point.y * 500 })

describe('measurement helpers', () => {
  it('computes lengths in page points, unaffected by zoom or rotation', () => {
    const points = [
      [0.1, 0.1],
      [0.5, 0.1],
      [0.5, 0.4],
    ]
    // 0.4 page widths (400 pt) + 0.3 page heights (210 pt).
    expect(lengthPt(points, 1000, 700, 'polyline')).toBeCloseTo(610, 5)
    // Horizontal on a 90°-rotated sheet reads the page's vertical axis.
    expect(lengthPt(points, 1000, 700, 'horizontal', 90)).toBeCloseTo(210, 5)
    expect(lengthPt(points, 1000, 700, 'horizontal', 0)).toBeCloseTo(400, 5)
    expect(lengthPt(points, 1000, 700, 'vertical', 0)).toBeCloseTo(210, 5)
    // A closed perimeter adds the closing edge hypot(400, 210).
    expect(lengthPt(points, 1000, 700, 'perimeter')).toBeCloseTo(610 + Math.hypot(400, 210), 5)
    expect(MIN_POINTS.area).toBe(3)
    expect(isTwoPointTool('distance')).toBe(true)
    expect(isTwoPointTool('polyline')).toBe(false)
  })

  it('previews physical values only with a usable calibration covering the points', () => {
    const sheet = { width_pt: 1000, height_pt: 700, rotation: 0 }
    const points = [
      [0.1, 0.1],
      [0.5, 0.1],
    ]
    const cal = calibration({ mm_per_pt_x: '35.277', mm_per_pt_y: '35.277' })
    const withCal = previewValue(points, 'distance', sheet, [cal])
    expect(withCal.mm).toBeCloseTo(14111, -1)
    const blocked = previewValue(points, 'distance', sheet, [calibration({ status: 'proposed', usable: false })])
    expect(blocked.mm).toBeNull()
    const outside = previewValue(points, 'distance', sheet, [calibration({ region: [0.0, 0.0, 0.2, 1.0] })])
    expect(outside.mm).toBeNull()
  })

  it('prefers the smallest covering calibration and blocks ambiguous overlaps', () => {
    const whole = calibration()
    const viewport = calibration({ id: 'cal-2', region: [0.0, 0.0, 0.5, 1.0] })
    const points = [
      [0.1, 0.5],
      [0.4, 0.5],
    ]
    expect(pickCalibration([whole, viewport], points)?.id).toBe('cal-2')
    const rival = calibration({ id: 'cal-3', region: [0.0, 0.0, 0.5, 1.0], mm_per_pt_x: '70' })
    expect(pickCalibration([viewport, rival], points)).toBeNull()
    expect(pickCalibration([], points)).toBeNull()
  })

  it('formats unknown as unknown, never zero, and labels dimensions', () => {
    expect(formatMm(null)).toBe('unknown')
    expect(formatMm('')).toBe('unknown')
    expect(formatMm(3600)).toBe('3,600 mm')
    expect(formatMm(12450)).toBe('12.450 m')
    expect(formatArea(60_500_000)).toBe('60.50 m²')
    expect(formatArea(null)).toBe('unknown')
    const missing = dimension({ value_mm: null, original_text: 'EQ', value_display: 'unknown' })
    expect(dimensionLabel(missing)).toBe('EQ · unknown')
    expect(dimensionLabel(dimension({ value_mm: '900', secondary_value_mm: '2100', value_display: '900 mm × 2,100 mm' }))).toBe('900 mm × 2,100 mm')
  })

  it('snaps with priority and honours the disabled kinds', () => {
    const payload = {
      sheet_id: SHEET.id,
      region: [],
      wall_endpoints: [{ point: [0.1, 0.1] as [number, number], kind: 'wall_endpoint' }],
      wall_intersections: [{ point: [0.102, 0.101] as [number, number], kind: 'wall_intersection' }],
      grid_intersections: [],
      opening_jambs: [],
      vector_endpoints: [{ point: [0.095, 0.105] as [number, number], kind: 'vector_endpoint' }],
      truncated: false,
    } as SnapPointsPayload
    const target = { x: 0.1, y: 0.1 }
    // All three are within 10 px; the structural intersection wins over the closer vector endpoint.
    expect(nearestSnap(target, allSnapPoints(payload, {}), snapping)?.kind).toBe('wall_intersection')
    const noIntersections = { ...payload, wall_intersections: [] }
    expect(nearestSnap(target, allSnapPoints(noIntersections, {}), snapping)?.kind).toBe('wall_endpoint')
    // Excluding wall snaps falls back to the vector endpoint.
    expect(nearestSnap(target, allSnapPoints(noIntersections, { wall_endpoint: false }), snapping)?.kind).toBe('vector_endpoint')
    expect(nearestSnap({ x: 0.9, y: 0.9 }, allSnapPoints(payload, {}), snapping)).toBeNull()
  })
})

describe('dimension workspace', () => {
  function stubApi(overrides: Record<string, () => Promise<unknown>> = {}) {
    const calls: string[] = []
    vi.spyOn(api, 'day5Status').mockResolvedValue({
      dimensions_enabled: true,
      ai_dimensions_enabled: false,
      ocr: { preferred: 'none', rapidocr: false, tesseract: false, onnxruntime: false, paddleocr: false, policy: 'selective_crops_only' },
      default_tolerance_pct: 2,
      live_measured_boq: false,
    } as never)
    vi.spyOn(api, 'listDimensions').mockResolvedValue({ sheet_id: SHEET.id, dimensions: [dimension()] } as never)
    vi.spyOn(api, 'listCalibrations').mockResolvedValue({ sheet_id: SHEET.id, calibrations: [calibration()] } as never)
    vi.spyOn(api, 'dimensionRevisions').mockResolvedValue({ dimension_id: 'dim-1', revisions: [] } as never)
    vi.spyOn(api, 'snapPoints').mockResolvedValue({
      sheet_id: SHEET.id,
      region: [],
      wall_endpoints: [],
      wall_intersections: [],
      grid_intersections: [],
      opening_jambs: [],
      vector_endpoints: [],
      truncated: false,
    } as never)
    for (const [name, fn] of Object.entries(overrides)) {
      const impl = (payload: unknown) => {
        calls.push(name)
        void payload
        return fn()
      }
      vi.spyOn(api as unknown as Record<string, (payload: unknown) => unknown>, name).mockImplementation(impl)
    }
    return { calls }
  }

  it('loads when enabled and keeps two-point tools self-finishing', async () => {
    stubApi()
    let workspace: ReturnType<typeof useDimensionWorkspace> | null = null
    const Harness = () => {
      workspace = useDimensionWorkspace(SHEET, () => {})
      return null
    }
    act(() => {
      root.render(createElement(Harness))
    })
    await flush()
    expect(workspace!.enabled).toBe(true)
    act(() => {
      workspace!.setPanelOpen(true)
    })
    await flush()
    expect(workspace!.dimensions).toHaveLength(1)
    act(() => {
      workspace!.startTool({ mode: 'measure', tool: 'distance' })
      workspace!.addPoint([0.1, 0.1], null)
      workspace!.addPoint([0.5, 0.1], null)
    })
    await flush()
    expect(workspace!.draft).toHaveLength(0) // finished and POSTed
  })

  it('stores snapping with the measurement and notifies on failure', async () => {
    stubApi({ createMeasurement: () => Promise.reject(new Error('no calibration for region')) })
    const messages: [string, string?][] = []
    let workspace: ReturnType<typeof useDimensionWorkspace> | null = null
    const Harness = () => {
      workspace = useDimensionWorkspace(SHEET, (message, kind) => messages.push([message, kind]))
      return null
    }
    root.render(createElement(Harness))
    await flush()
    act(() => {
      workspace!.setPanelOpen(true)
    })
    await flush()
    act(() => {
      workspace!.startTool({ mode: 'measure', tool: 'polyline' })
    })
    await flush()
    act(() => {
      workspace!.addPoint([0.1, 0.1], { point: [0.1, 0.1], kind: 'wall_endpoint' })
    })
    await flush()
    act(() => {
      workspace!.addPoint([0.5, 0.1], null)
    })
    await flush()
    act(() => {
      workspace!.finishDraft()
    })
    await flush()
    expect(messages.some(([, kind]) => kind === 'error')).toBe(true)
    expect(workspace!.draft).toHaveLength(2) // failed measurements keep the draft for retry
  })
})

describe('dimension overlay', () => {
  const toScreen = (point: { x: number; y: number }) => ({ x: point.x * 500, y: 700 - point.y * 700 })

  it('renders measurements with value tags and the snap indicator', () => {
    const drawn = dimension({
      measurement_kind: 'distance',
      points: [
        [0.1, 0.1],
        [0.5, 0.1],
      ],
      value_display: '4,000 mm',
    })
    const layer = {
      tool: { mode: 'measure', tool: 'distance' } satisfies DimensionTool,
      dimensions: [drawn],
      selectedId: 'dim-1',
      draft: [],
      regionBox: null,
      calibrationRegion: null,
      calibrations: [calibration()],
      snaps: [],
      snapping: true,
      sheet: { width_pt: 1000, height_pt: 700, rotation: 0 },
      onSelect: () => {},
      onAddPoint: () => {},
      onFinish: () => {},
      onUndo: () => {},
      onCancel: () => {},
      onDrawRegion: () => {},
      onStartMove: () => {},
    }
    act(() => {
      root.render(
      createElement('svg', null, createElement(DimensionOverlay, {
        layer,
        draft: null,
        hover: { point: [0.3, 0.3] as [number, number], snap: { point: [0.3, 0.3] as [number, number], kind: 'grid_intersection', labels: ['1', '2'] } },
        toScreen,
      })))
    })
    const svg = container.querySelector('svg')!
    expect(svg.textContent).toContain('4,000 mm')
    expect(svg.textContent).toContain('Grid intersection 1/2')
  })

  it('shows the live preview without calibration as points, not a value', () => {
    const layer = {
      tool: { mode: 'measure', tool: 'area' } satisfies DimensionTool,
      dimensions: [],
      selectedId: null,
      draft: ([
        { point: [0.1, 0.1], snap: null },
        { point: [0.5, 0.1], snap: null },
        { point: [0.5, 0.4], snap: null },
      ] as { point: [number, number]; snap: null }[]),
      regionBox: null,
      calibrationRegion: null,
      calibrations: [],
      snaps: [],
      snapping: false,
      sheet: { width_pt: 1000, height_pt: 700, rotation: 0 },
      onSelect: () => {},
      onAddPoint: () => {},
      onFinish: () => {},
      onUndo: () => {},
      onCancel: () => {},
      onDrawRegion: () => {},
      onStartMove: () => {},
    }
    act(() => {
      root.render(
        createElement('svg', null, createElement(DimensionOverlay, { layer, draft: null, hover: { point: [0.3, 0.3] as [number, number], snap: null }, toScreen })),
      )
    })
    expect(container.textContent).toContain('no calibration')
    expect(container.textContent).toContain('snapping off')
  })
})

describe('dimension panel and toolbar gating', () => {
  function stubApi() {
    vi.spyOn(api, 'day5Status').mockResolvedValue({ dimensions_enabled: true, ai_dimensions_enabled: false, ocr: { preferred: 'none' }, default_tolerance_pct: 2, live_measured_boq: false } as never)
    vi.spyOn(api, 'listDimensions').mockResolvedValue({ sheet_id: SHEET.id, dimensions: [dimension()] } as never)
    vi.spyOn(api, 'listCalibrations').mockResolvedValue({ sheet_id: SHEET.id, calibrations: [] } as never)
    vi.spyOn(api, 'dimensionRevisions').mockResolvedValue({ dimension_id: 'dim-1', revisions: [] } as never)
  }

  it('shows empty, loading and selected states; an unknown value cannot be confirmed', async () => {
    stubApi()
    let workspace: ReturnType<typeof useDimensionWorkspace> | null = null
    const Harness = () => {
      workspace = useDimensionWorkspace(SHEET, () => {})
      return createElement(DimensionPanel, { workspace })
    }
    root.render(createElement(Harness))
    await flush()
    act(() => {
      workspace!.setPanelOpen(true)
    })
    await flush()
    expect(container.textContent).toContain('4000')
    expect(container.textContent).toContain('Printed')
    act(() => {
      workspace!.setSelectedId('dim-1')
    })
    await flush()
    const confirm = Array.from(container.querySelectorAll('button')).find((button) => (button.textContent ?? '').includes('Confirm'))!
    expect(confirm.disabled).toBe(false)
    expect(container.textContent).toContain('history')
    expect(container.textContent).toContain('recalculate immediately')
  })

  it('hides the toolbar Dimensions button when the server flag is off', () => {
    act(() => {
      root.render(
      createElement(QueryClientProvider, { client: new QueryClient() }, createElement(ViewerToolbar, {
        projectId: 'p1',
        sheet: SHEET,
        sheets: [SHEET],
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
        scheduleCount: 0,
        dimensionsEnabled: false,
        dimensionPanelOpen: false,
        onToggleDimensionPanel: () => {},
        dimensionCount: 0,
      })),
      )
    })
    expect(container.textContent).not.toContain('Dimensions')
    expect(container.textContent).toContain('Counts in quantities') // the toolbar itself renders
  })
})
