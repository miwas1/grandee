import { describe, expect, it } from 'vitest'

import type {
  AnalysisChange,
  AnalysisOptions,
  AnalysisRegion,
  AnalysisRun,
  AnalysisSheetOption,
} from '../api/types'
import {
  billImpactLines,
  buildRunInput,
  countChangesByCategory,
  countChangesByKind,
  countChangesByStatus,
  defaultSetup,
  filterChanges,
  formatBbox,
  formatDuration,
  formatScore,
  normaliseRegionBox,
  overlayRegions,
  pendingRegionSheets,
  progressPercent,
  proposedChangeIds,
  recommendedChangeIds,
  regionStatusCounts,
  runCategoryCounts,
  runKindCounts,
  sheetRegionState,
  sortChanges,
} from './analysis'

function change(overrides: Partial<AnalysisChange>): AnalysisChange {
  return {
    id: overrides.id ?? 'c',
    run_id: 'r',
    sheet_id: 's1',
    kind: 'new',
    candidate: {},
    category: 'door',
    subtype: 'single_swing',
    bbox: [0.1, 0.1, 0.2, 0.2],
    score: 0.8,
    entity_id: null,
    status: 'proposed',
    reason: '',
    decided_at: null,
    created_at: '2026-01-01T10:00:00Z',
    ...overrides,
  }
}

function sheet(overrides: Partial<AnalysisSheetOption>): AnalysisSheetOption {
  return {
    id: 's1',
    drawing_id: 'd1',
    drawing_title: 'Plans',
    page_number: 1,
    sheet_number: 'A-101',
    title: 'Ground floor',
    revision: 'A',
    floor: 'Ground',
    width_pt: 842,
    height_pt: 595,
    display_name: 'A-101 Ground floor',
    full_label: 'A-101 Ground floor · rev A',
    counts_toward_quantities: true,
    regions: [
      { bbox: [0.1, 0.1, 0.6, 0.9], region_id: 'r1', source: 'manifest' },
      { bbox: [0.6, 0.1, 0.95, 0.9], region_id: 'r2', source: 'manifest' },
    ],
    regions_error: '',
    ...overrides,
  }
}

function options(sheets: AnalysisSheetOption[] = [sheet({})]): AnalysisOptions {
  return {
    project_id: 'p1',
    drawings: [
      {
        id: 'd1',
        title: 'Plans',
        original_filename: 'plans.pdf',
        page_count: sheets.length,
        sheets,
      },
    ],
    sheets,
    categories: ['door', 'window'],
    category_labels: { door: 'Door', window: 'Window' },
    detectors: [
      {
        key: 'A',
        name: 'Vector doors',
        version: '1',
        categories: ['door'],
        requires: [],
        available: true,
        unavailable_reason: '',
        description: '',
      },
      {
        key: 'F',
        name: 'AI',
        version: '1',
        categories: ['door', 'window'],
        requires: ['api_key'],
        available: false,
        unavailable_reason: 'No API key',
        description: '',
      },
    ],
    default_detectors: ['A', 'B', 'C', 'D'],
    ensemble: { key: 'G', name: 'Ensemble', version: '1', always: true },
    min_score_default: 0.5,
    auto_apply_default: true,
    generate_boq_default: true,
    ai: { available: false, reason: 'No API key configured', detector: 'F' },
  }
}

function run(overrides: Partial<AnalysisRun> = {}): AnalysisRun {
  return {
    id: 'run-1',
    project_id: 'p1',
    status: 'awaiting_review',
    config: { sheet_ids: ['s1'], categories: ['door', 'window'], detectors: ['A'], min_score: 0.5 },
    progress: { sheets_total: 2, sheets_done: 1, current_sheet_id: null, sheets: {} },
    summary: {
      by_kind: {},
      by_category: {},
      status_counts: {},
      ai: { requested: false, available: false, reason: '', calls: 0, cost_usd: 0 },
      timings: {},
    },
    previous_run_id: null,
    created_at: '2026-01-01T10:00:00Z',
    finished_at: null,
    error: '',
    regions: [],
    region_count: 0,
    changes: [],
    ...overrides,
  }
}

describe('progressPercent', () => {
  it('returns 0 with no sheets', () => {
    expect(progressPercent(null)).toBe(0)
    expect(progressPercent({ sheets_total: 0, sheets_done: 0 })).toBe(0)
  })

  it('rounds the completed share and clamps', () => {
    expect(progressPercent({ sheets_total: 3, sheets_done: 1 })).toBe(33)
    expect(progressPercent({ sheets_total: 3, sheets_done: 3 })).toBe(100)
    expect(progressPercent({ sheets_total: 3, sheets_done: 9 })).toBe(100)
    expect(progressPercent({ sheets_total: 4, sheets_done: -1 })).toBe(0)
  })
})

describe('counts', () => {
  const changes = [
    change({ id: 'a', kind: 'new', category: 'door' }),
    change({ id: 'b', kind: 'new', category: 'window' }),
    change({ id: 'c', kind: 'missing', category: 'door', status: 'applied' }),
    change({ id: 'd', kind: 'class_change', category: 'opening', status: 'dismissed' }),
    change({ id: 'e', kind: 'unchanged', category: 'door' }),
  ]

  it('counts by kind, category and status with zero-filled keys', () => {
    const byKind = countChangesByKind(changes)
    expect(byKind).toEqual({
      new: 2,
      unchanged: 1,
      suppressed_rejected: 0,
      kept_manual: 0,
      class_change: 1,
      missing: 1,
    })
    expect(countChangesByCategory(changes)).toEqual({ door: 3, window: 1, opening: 1 })
    expect(countChangesByStatus(changes)).toEqual({ proposed: 3, applied: 1, dismissed: 1 })
  })

  it('prefers server summary counts and falls back to loaded changes', () => {
    const withSummary = run({
      changes: [change({ id: 'a', kind: 'new' })],
      summary: {
        by_kind: { new: 4, missing: 2 },
        by_category: { door: 5, window: 1 },
        status_counts: {},
        ai: { requested: false, available: false, reason: '', calls: 0, cost_usd: 0 },
        timings: {},
      },
    })
    expect(runKindCounts(withSummary).new).toBe(4)
    expect(runKindCounts(withSummary).missing).toBe(2)
    expect(runKindCounts(withSummary).unchanged).toBe(0)
    expect(runCategoryCounts(withSummary)).toEqual({ door: 5, window: 1, opening: 0 })
    const withoutSummary = run({ changes: [change({ id: 'a', kind: 'missing' })] })
    expect(runKindCounts(withoutSummary).missing).toBe(1)
    expect(runKindCounts(null).new).toBe(0)
  })

  it('counts loaded changes when a cancelled run kept rows but its summary is empty', () => {
    const stale = run({
      changes: [
        change({ id: 'a', kind: 'unchanged', category: 'door' }),
        change({ id: 'b', kind: 'unchanged', category: 'window' }),
        change({ id: 'c', kind: 'missing', category: 'door' }),
      ],
      summary: {
        by_kind: { new: 0, unchanged: 0, missing: 0 },
        by_category: { door: 0, window: 0, opening: 0 },
        status_counts: {},
        ai: { requested: false, available: false, reason: '', calls: 0, cost_usd: 0 },
        timings: {},
      },
    })
    expect(runKindCounts(stale)).toMatchObject({ unchanged: 2, missing: 1, new: 0 })
    expect(runCategoryCounts(stale)).toEqual({ door: 2, window: 1, opening: 0 })
  })
})

describe('filterChanges', () => {
  const rows = [
    change({ id: 'a', kind: 'new', status: 'proposed', sheet_id: 's1' }),
    change({ id: 'b', kind: 'missing', status: 'applied', sheet_id: 's2' }),
    change({ id: 'c', kind: 'new', status: 'dismissed', sheet_id: 's2' }),
  ]

  it('treats all or empty as no filter', () => {
    expect(filterChanges(rows, {}).map((row) => row.id)).toEqual(['a', 'b', 'c'])
    expect(filterChanges(rows, { kind: 'all', status: 'all', sheetId: 'all' })).toHaveLength(3)
  })

  it('filters by kind, status and sheet together', () => {
    expect(filterChanges(rows, { kind: 'new' }).map((row) => row.id)).toEqual(['a', 'c'])
    expect(filterChanges(rows, { status: 'proposed' }).map((row) => row.id)).toEqual(['a'])
    expect(filterChanges(rows, { sheetId: 's2' }).map((row) => row.id)).toEqual(['b', 'c'])
    expect(filterChanges(rows, { kind: 'new', sheetId: 's2' }).map((row) => row.id)).toEqual(['c'])
    expect(filterChanges(rows, { kind: 'new', status: 'applied' })).toEqual([])
  })
})

describe('sortChanges', () => {
  it('orders by configured sheet order, kind, then score descending', () => {
    const rows = [
      change({ id: 'a', sheet_id: 's2', kind: 'new', score: 0.9 }),
      change({ id: 'b', sheet_id: 's1', kind: 'missing', score: null }),
      change({ id: 'c', sheet_id: 's1', kind: 'new', score: 0.4 }),
      change({ id: 'd', sheet_id: 's1', kind: 'new', score: 0.95 }),
      change({ id: 'e', sheet_id: 's1', kind: 'class_change', score: 0.5 }),
    ]
    expect(sortChanges(rows, ['s1', 's2']).map((row) => row.id)).toEqual(['d', 'c', 'e', 'b', 'a'])
  })
})

describe('selection helpers', () => {
  const rows = [
    change({ id: 'a', kind: 'new', status: 'proposed' }),
    change({ id: 'b', kind: 'missing', status: 'proposed' }),
    change({ id: 'c', kind: 'class_change', status: 'proposed' }),
    change({ id: 'd', kind: 'new', status: 'applied' }),
    change({ id: 'e', kind: 'unchanged', status: 'proposed' }),
  ]

  it('recommends proposed new and missing changes only', () => {
    expect(recommendedChangeIds(rows)).toEqual(['a', 'b'])
  })

  it('lists every proposed change for apply all', () => {
    expect(proposedChangeIds(rows)).toEqual(['a', 'b', 'c', 'e'])
  })
})

describe('formatting', () => {
  it('formats scores, boxes and durations', () => {
    expect(formatScore(0.8333)).toBe('0.83')
    expect(formatScore(null)).toBe('—')
    expect(formatBbox([0.12345, 0.2, 0.5, 0.9])).toBe('0.123, 0.200, 0.500, 0.900')
    expect(formatBbox([0.1, 0.2])).toBe('—')
    expect(formatDuration(0.01)).toBe('<0.1 s')
    expect(formatDuration(2.34)).toBe('2.3 s')
    expect(formatDuration(undefined)).toBe('—')
  })

  it('describes bill impact lines', () => {
    expect(billImpactLines({ generated: false, reason: 'Bill generation is off' })).toEqual([
      'Bill generation is off',
    ])
    expect(
      billImpactLines({ generated: true, created_items: 2, updated_items: 0, assigned: 3, conflicts: 1 }),
    ).toEqual(['2 bill rows created', '3 occurrences placed on the bill', '1 conflicting specification flagged'])
    expect(billImpactLines({ generated: true, created_items: 0 })).toEqual([
      'No bill rows needed creating, regrouping or removing. Linked quantities follow the applied changes.',
    ])
    expect(billImpactLines(null)).toEqual([])
  })

  it('counts region review status', () => {
    const regions: AnalysisRegion[] = [
      { id: '1', run_id: 'r', sheet_id: 's', bbox: [], source: 'detected', status: 'reviewed', reviewed_at: null, note: '', created_at: '' },
      { id: '2', run_id: 'r', sheet_id: 's', bbox: [], source: 'detected', status: 'unreviewed', reviewed_at: null, note: '', created_at: '' },
      { id: '3', run_id: 'r', sheet_id: 's', bbox: [], source: 'user', status: 'no_entities', reviewed_at: null, note: '', created_at: '' },
    ]
    expect(regionStatusCounts(regions)).toEqual({ total: 3, reviewed: 1, unreviewed: 1, noEntities: 1 })
  })
})

describe('setup and run input', () => {
  it('defaults to sheets that count toward quantities, falling back to all', () => {
    const counting = options([sheet({ id: 's1' }), sheet({ id: 's2', counts_toward_quantities: false })])
    expect(defaultSetup(counting).sheetIds).toEqual(['s1'])
    const excluded = options([sheet({ id: 's1', counts_toward_quantities: false })])
    expect(defaultSetup(excluded).sheetIds).toEqual(['s1'])
    expect(defaultSetup(counting).detectors).toEqual(['A', 'B', 'C', 'D'])
    expect(defaultSetup(counting).aiAssisted).toBe(false)
    expect(defaultSetup(counting).minScore).toBe(0.5)
  })

  it('tracks enabled default regions and custom boxes per sheet', () => {
    const s = sheet({})
    const base = defaultSetup(options([s]))
    expect(sheetRegionState(s, base).enabledCount).toBe(2)
    expect(sheetRegionState(s, base).allDefaultEnabled).toBe(true)
    const oneOff = { ...base, excludedRegionIds: { s1: ['r2'] } }
    expect(sheetRegionState(s, oneOff).boxes).toEqual([[0.1, 0.1, 0.6, 0.9]])
    expect(sheetRegionState(s, oneOff).allDefaultEnabled).toBe(false)
    const withCustom = { ...base, customRegions: { s1: [{ id: 'c1', bbox: [0, 0, 0.2, 0.2] }] } }
    const state = sheetRegionState(s, withCustom)
    expect(state.enabledCount).toBe(3)
    expect(state.custom).toHaveLength(1)
    const overlays = overlayRegions(s, withCustom)
    expect(overlays.map((row) => row.label)).toEqual(['R1', 'R2', 'C1'])
    expect(overlays[2].kind).toBe('custom')
  })

  it('omits regions when all detected regions are enabled and builds a valid body', () => {
    const opts = options([sheet({})])
    const setup = defaultSetup(opts)
    const { input, errors } = buildRunInput(opts, setup)
    expect(errors).toEqual([])
    expect(input).toEqual({
      sheet_ids: ['s1'],
      categories: ['door', 'window'],
      detectors: ['A', 'B', 'C', 'D'],
      min_score: 0.5,
      ai_assisted: false,
      auto_apply: false, // Day 6 (D2): the UI stops at review unless the QS opts in
      generate_boq: true,
    })
    expect(input?.regions).toBeUndefined()
  })

  it('sends explicit regions when a detected region is off or a custom region is drawn', () => {
    const opts = options([sheet({})])
    const base = defaultSetup(opts)
    const partial = buildRunInput(opts, { ...base, excludedRegionIds: { s1: ['r1'] } })
    expect(partial.input?.regions).toEqual({ s1: [[0.6, 0.1, 0.95, 0.9]] })
    const custom = buildRunInput(opts, {
      ...base,
      customRegions: { s1: [{ id: 'c1', bbox: [0.05, 0.05, 0.25, 0.25] }] },
    })
    expect(custom.input?.regions).toEqual({
      s1: [
        [0.1, 0.1, 0.6, 0.9],
        [0.6, 0.1, 0.95, 0.9],
        [0.05, 0.05, 0.25, 0.25],
      ],
    })
  })

  it('lets a sheet whose regions are still being found run with server detection', () => {
    const pending = sheet({ id: 's2', display_name: 'A-102 First floor', regions: [], regions_pending: true })
    const opts = options([sheet({}), pending])
    expect(pendingRegionSheets(opts)).toBe(1)
    expect(pendingRegionSheets(options([sheet({})]))).toBe(0)
    expect(pendingRegionSheets(null)).toBe(0)
    const base = defaultSetup(opts)
    const run = buildRunInput(opts, base)
    expect(run.errors).toEqual([])
    expect(run.missingRegions).toEqual([])
    expect(run.input?.sheet_ids).toEqual(['s1', 's2'])
    // No explicit boxes for the pending sheet: the server finds them at run time.
    expect(run.input?.regions).toBeUndefined()
    const custom = buildRunInput(opts, { ...base, customRegions: { s2: [{ id: 'c1', bbox: [0, 0, 0.5, 0.5] }] } })
    expect(custom.input?.regions).toEqual({ s2: [[0, 0, 0.5, 0.5]] })
    // A sheet that finished with no region selected still blocks the run.
    const settled = options([sheet({ id: 's2', display_name: 'A-102 First floor', regions: [] })])
    expect(buildRunInput(settled, defaultSetup(settled)).missingRegions).toEqual(['A-102 First floor'])
  })

  it('reports validation errors instead of sending an invalid run', () => {
    const opts = options([sheet({})])
    const base = defaultSetup(opts)
    expect(buildRunInput(opts, { ...base, sheetIds: [] }).errors).toContain('Select at least one sheet to analyse.')
    expect(buildRunInput(opts, { ...base, categories: [] }).errors).toContain(
      'Select at least one category (door or window).',
    )
    expect(buildRunInput(opts, { ...base, detectors: ['F'] }).errors).toContain('Select at least one detector.')
    const noneSelected = buildRunInput(opts, { ...base, excludedRegionIds: { s1: ['r1', 'r2'] } })
    expect(noneSelected.input).toBeNull()
    expect(noneSelected.missingRegions).toEqual(['A-101 Ground floor'])
    expect(noneSelected.errors[0]).toContain('Select at least one plan region')
  })

  it('never requests AI assistance when it is unavailable and strips F/G from detectors', () => {
    const opts = options([sheet({})])
    const base = defaultSetup(opts)
    const { input } = buildRunInput(opts, { ...base, aiAssisted: true, detectors: ['A', 'F', 'G'] })
    expect(input?.ai_assisted).toBe(false)
    expect(input?.detectors).toEqual(['A'])
    const available = { ...opts, ai: { available: true, reason: '', detector: 'F' } }
    expect(buildRunInput(available, { ...base, aiAssisted: true }).input?.ai_assisted).toBe(true)
  })
})

describe('normaliseRegionBox', () => {
  it('orders corners, clamps to the page and rejects tiny boxes', () => {
    expect(normaliseRegionBox([0.8, 0.7], [0.2, 0.1])).toEqual([0.2, 0.1, 0.8, 0.7])
    expect(normaliseRegionBox([-0.2, 0.1], [1.4, 1.2])).toEqual([0, 0.1, 1, 1])
    expect(normaliseRegionBox([0.5, 0.5], [0.505, 0.505])).toBeNull()
  })
})
