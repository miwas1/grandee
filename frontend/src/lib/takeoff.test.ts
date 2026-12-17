import { describe, expect, it } from 'vitest'

import type {
  BOQItem,
  BreakdownDrawingRow,
  BreakdownOccurrence,
  Entity,
  EntityAttribute,
  ItemBreakdown,
} from '../api/types'
import {
  assignmentLabel,
  attributeLabel,
  compactRefs,
  confirmedAttributesText,
  contributingSheetRows,
  descriptionContext,
  descriptionIsUserOverride,
  descriptionOwnershipLabel,
  drawingReferenceTitle,
  drawingReferences,
  effectiveBox,
  evidenceRows,
  firstContributingSheet,
  flagLabel,
  flagTitle,
  gridLocationSheet,
  gridReferences,
  knownAttributeRows,
  mergeTargets,
  MARKER_ARROWS,
  movedEntityPatch,
  nudgePoint,
  occurrenceFocusBox,
  originLabel,
  pendingChip,
  quantityChipText,
  rowIsEmpty,
  rowNavigationTarget,
  setAttribute,
  sheetNavigation,
  splitBoxes,
  splitBoxesForEntity,
  unknownAttributeRows,
} from './takeoff'

function drawingRow(overrides: Partial<BreakdownDrawingRow>): BreakdownDrawingRow {
  return {
    sheet_id: 's1',
    sheet: 'A101',
    sheet_number: 'A-101',
    sheet_label: 'A101',
    sheet_title: 'Ground floor',
    revision: '',
    drawing_id: 'd1',
    drawing: 'Architectural',
    page: 1,
    floor: 'Ground',
    counts_toward_quantities: true,
    confirmed: 1,
    pending: 0,
    total: 1,
    ...overrides,
  }
}

function occurrence(overrides: Partial<BreakdownOccurrence>): BreakdownOccurrence {
  return {
    id: 'e1',
    label: 'D-01',
    reference: 'D01',
    tag: 'D01',
    type_code: 'D',
    type_name: 'Door',
    category: 'door',
    subtype: 'single_swing',
    sheet_id: 's1',
    sheet: 'A101',
    sheet_number: 'A-101',
    sheet_title: 'Ground floor',
    revision: '',
    drawing_id: 'd1',
    drawing: 'Architectural',
    page: 1,
    floor: 'Ground',
    grid_reference: 'A-1',
    grid_reference_full: 'A-1',
    grid_axis_ids: ['a1'],
    verification: 'unverified',
    source: 'detected',
    confidence: 0.8,
    boq_item_id: 'i1',
    boq_assignment: 'auto',
    x: 0.5,
    y: 0.5,
    bbox: [],
    evidence: {},
    attributes: {},
    notes: '',
    rejection_reason: '',
    counts_toward_quantities: true,
    excluded: false,
    ...overrides,
  }
}

function item(overrides: Partial<BOQItem>): BOQItem {
  return {
    id: 'i1',
    section_id: 'sec1',
    code: 'D.01',
    description: 'Door, single swing, type D01',
    unit: 'No.',
    rate: null,
    quantity_adjustment: '0.000',
    adjustment_reason: '',
    override_quantity: null,
    override_reason: '',
    derived_quantity: '2.000',
    effective_quantity: '2.000',
    amount: null,
    linked_count: 2,
    verification_state: 'unverified',
    verified_at: null,
    verified_quantity: null,
    sort_order: 0,
    adjustments: [],
    updated_at: '2026-01-01T00:00:00Z',
    origin: 'generated',
    group_key: 'door|d01|single_swing',
    description_source: 'generated',
    flags: [],
    confirmed_count: 1,
    pending_count: 1,
    rejected_count: 0,
    ...overrides,
  }
}

function entity(overrides: Partial<Entity>): Entity {
  return {
    id: 'e1',
    sheet_id: 's1',
    entity_type_id: 't1',
    type_code: 'D',
    type_name: 'Door',
    category: 'door',
    unit: 'No.',
    label: 'D-01',
    reference: 'D01',
    x: 0.5,
    y: 0.5,
    points: [],
    bbox: [0.4, 0.4, 0.6, 0.6],
    notes: '',
    source: 'detected',
    verification: 'unverified',
    confidence: 0.8,
    boq_item_id: 'i1',
    boq_item_code: 'D.01',
    boq_item_description: 'Door',
    tag: 'D01',
    subtype: 'single_swing',
    attributes: {},
    evidence: {},
    detection_key: '',
    analysis_run_id: null,
    duplicate_of_id: null,
    rejection_reason: '',
    boq_assignment: 'auto',
    verified_at: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  }
}

function breakdown(overrides: Partial<ItemBreakdown>): ItemBreakdown {
  return {
    item_id: 'i1',
    code: 'D.01',
    description: 'Door',
    unit: 'No.',
    origin: 'generated',
    group_key: 'door|d01|single_swing',
    description_source: 'generated',
    occurrences: [],
    rejected_candidates: [],
    by_drawing: [],
    by_floor: [],
    grid_locations: [],
    confirmed_quantity: '0.000',
    pending_quantity: '0.000',
    linked_count: 0,
    rejected_count: 0,
    quantity_adjustment: '0.000',
    override_quantity: '0.000',
    derived_quantity: '0.000',
    effective_quantity: '0.000',
    rate: null,
    amount: null,
    adjustments: [],
    excluded: [],
    flags: [],
    verification_state: 'unverified',
    ...overrides,
  }
}

describe('takeoff labels and flags', () => {
  it('labels known and unknown flags', () => {
    expect(flagLabel('conflicting_specification')).toBe('Conflicting spec')
    expect(flagLabel('empty')).toBe('Empty row')
    expect(flagLabel('some_new_flag')).toBe('some new flag')
    expect(flagTitle('contains_unverified')).toContain('unverified')
    expect(flagTitle('unknown')).toBe('')
  })

  it('labels origin, ownership and assignment', () => {
    expect(originLabel('generated')).toBe('Generated')
    expect(originLabel('manual')).toBe('Manual')
    expect(descriptionOwnershipLabel('user')).toBe('Edited by user')
    expect(descriptionOwnershipLabel('generated')).toBe('Generated description')
    expect(descriptionIsUserOverride('generated', 'user')).toBe(true)
    expect(descriptionIsUserOverride('manual', 'user')).toBe(false)
    expect(descriptionContext('generated', 'generated')).toBe('Generated row · generated description')
    expect(descriptionContext('generated', 'user')).toBe('Generated row · description edited by user')
    expect(descriptionContext('manual', 'user')).toBe('Manual row')
    expect(assignmentLabel('auto')).toBe('Auto')
    expect(assignmentLabel('manual')).toBe('Manual')
    expect(assignmentLabel('')).toBe('Unassigned')
  })
})

describe('quantity chips', () => {
  it('formats confirmed and pending counts', () => {
    expect(quantityChipText(8, 2)).toBe('8 confirmed · 2 pending')
    expect(quantityChipText(0, 2)).toBe('2 pending')
    expect(quantityChipText(3, 0)).toBe('3 confirmed')
    expect(quantityChipText(0, 0)).toBe('')
  })

  it('returns a pending chip only when pending work exists', () => {
    expect(pendingChip(2)).toBe('2 pending')
    expect(pendingChip(0)).toBeNull()
  })
})

describe('bill row references', () => {
  it('compacts unique non-empty values', () => {
    expect(compactRefs(['A-1', ' A-1 ', '', 'B-2', 'C-3'], 2)).toEqual({
      shown: ['A-1', 'B-2'],
      extra: 1,
      all: ['A-1', 'B-2', 'C-3'],
    })
  })

  it('derives compact drawing references from breakdown rows', () => {
    const rows = [
      drawingRow({ sheet_id: 's1', sheet_label: 'A101' }),
      drawingRow({ sheet_id: 's2', sheet_label: 'A102', drawing: 'Architectural' }),
      drawingRow({ sheet_id: 's3', sheet_label: 'A101' }),
    ]
    expect(drawingReferences(breakdown({ by_drawing: rows }))).toEqual({
      shown: ['A101', 'A102'],
      extra: 0,
      all: ['A101', 'A102'],
    })
    expect(drawingReferenceTitle(breakdown({ by_drawing: rows }))).toContain('Ground')
    expect(drawingReferences(undefined)).toEqual({ shown: [], extra: 0, all: [] })
  })

  it('prefers breakdown grid locations and falls back to the row summary', () => {
    const data = breakdown({
      grid_locations: [
        { text: 'A-1', count: 2, confirmed: 1, pending: 1, axis_ids: ['a1'] },
        { text: 'B-2', count: 1, confirmed: 1, pending: 0, axis_ids: ['b1'] },
      ],
    })
    expect(gridReferences(data, { texts: ['A101 A-1'], review: 0, missing: 0, generated: 0 })).toEqual({
      shown: ['A-1', 'B-2'],
      extra: 0,
      all: ['A-1', 'B-2'],
    })
    expect(
      gridReferences(breakdown({}), { texts: ['A101 A-1', 'A102 B-2'], review: 0, missing: 0, generated: 0 }),
    ).toEqual({ shown: ['A101 A-1', 'A102 B-2'], extra: 0, all: ['A101 A-1', 'A102 B-2'] })
  })

  it('finds the sheet behind a grid location', () => {
    const data = breakdown({
      occurrences: [
        occurrence({ id: 'e1', grid_reference: 'A-1', sheet_id: 's1' }),
        occurrence({ id: 'e2', grid_reference: 'B-2', sheet_id: 's2' }),
      ],
      by_drawing: [drawingRow({ sheet_id: 's1' })],
    })
    expect(gridLocationSheet(data, 'B-2')).toBe('s2')
    expect(gridLocationSheet(data, 'Z-9')).toBe('s1')
    expect(gridLocationSheet(breakdown({}), 'A-1')).toBeNull()
  })
})

describe('breakdown navigation', () => {
  const rows = [
    drawingRow({ sheet_id: 's1', total: 2, counts_toward_quantities: false }),
    drawingRow({ sheet_id: 's2', total: 1, counts_toward_quantities: true }),
    drawingRow({ sheet_id: 's3', total: 0, counts_toward_quantities: true }),
    drawingRow({ sheet_id: 's4', total: 3, counts_toward_quantities: true }),
  ]
  const data = breakdown({ by_drawing: rows })

  it('filters to sheets with occurrences', () => {
    expect(contributingSheetRows(data).map((row) => row.sheet_id)).toEqual(['s1', 's2', 's4'])
    expect(contributingSheetRows(undefined)).toEqual([])
  })

  it('prefers a counting sheet as the first contributing sheet', () => {
    expect(firstContributingSheet(data)?.sheet_id).toBe('s2')
    expect(firstContributingSheet(breakdown({ by_drawing: [rows[0]] }))?.sheet_id).toBe('s1')
    expect(firstContributingSheet(undefined)).toBeNull()
  })

  it('navigates only when the current sheet has no contributing occurrence', () => {
    expect(rowNavigationTarget(data, 's2')).toBeNull()
    expect(rowNavigationTarget(data, 's3')).toBe('s2')
    expect(rowNavigationTarget(data, 's4')).toBeNull()
    expect(rowNavigationTarget(data, null)).toBe('s2')
    expect(rowNavigationTarget(breakdown({}), 's1')).toBeNull()
  })

  it('gives previous and next contributing sheets', () => {
    expect(sheetNavigation(data, 's2')).toMatchObject({
      index: 1,
      total: 3,
      prev: { sheet_id: 's1' },
      next: { sheet_id: 's4' },
    })
    expect(sheetNavigation(data, 's4')).toMatchObject({ index: 2, prev: { sheet_id: 's2' }, next: null })
    expect(sheetNavigation(data, 's3')).toMatchObject({ index: -1, prev: null, next: { sheet_id: 's1' } })
    expect(sheetNavigation(data, 's1')).toMatchObject({ index: 0, prev: null, next: { sheet_id: 's2' } })
  })

  it('focuses on a bbox or pads a point occurrence', () => {
    expect(occurrenceFocusBox(occurrence({ bbox: [0.1, 0.2, 0.3, 0.4] }))).toEqual([0.1, 0.2, 0.3, 0.4])
    expect(occurrenceFocusBox(occurrence({ bbox: [], x: 0.5, y: 0.5 }))).toEqual([0.48, 0.48, 0.52, 0.52])
    expect(occurrenceFocusBox(occurrence({ bbox: [], x: 0.001, y: 0.5 }))).toEqual([0, 0.48, 0.021, 0.52])
    expect(occurrenceFocusBox(occurrence({ bbox: [], x: null, y: null }))).toBeNull()
  })
})

describe('entity attributes', () => {
  const attributes: Record<string, EntityAttribute> = {
    material: { value: 'timber', confirmed: true, source: 'drawing' },
    width_mm: { value: '900', confirmed: false, source: 'detector' },
    extra_note: { value: 'keep me', confirmed: true, source: 'user' },
  }

  it('lists known attributes in a stable order and preserves unknown ones', () => {
    const known = knownAttributeRows(attributes)
    expect(known.map((row) => row.name)).toEqual([
      'material',
      'width_mm',
      'height_mm',
      'finish',
      'fire_rating',
    ])
    expect(known[0].attribute?.value).toBe('timber')
    expect(known[2].attribute).toBeNull()
    expect(unknownAttributeRows(attributes)).toEqual([
      { name: 'extra_note', label: 'extra note', attribute: attributes.extra_note },
    ])
    expect(attributeLabel('width_mm')).toBe('Width (mm)')
    expect(attributeLabel('swing')).toBe('swing')
  })

  it('sets an attribute as user-owned and preserves unknown keys', () => {
    const next = setAttribute(attributes, 'material', ' steel ', true)
    expect(next.material).toEqual({ value: 'steel', confirmed: true, source: 'user' })
    expect(next.extra_note).toEqual(attributes.extra_note)
    expect(next.width_mm).toEqual(attributes.width_mm)
  })

  it('clears an attribute when the value is blank', () => {
    const next = setAttribute(attributes, 'width_mm', '   ', true)
    expect(next.width_mm).toBeUndefined()
    expect(next.material).toEqual(attributes.material)
  })

  it('never confirms an empty value', () => {
    const next = setAttribute(attributes, 'finish', '', true)
    expect(next.finish).toBeUndefined()
  })

  it('summarises confirmed attributes only', () => {
    expect(confirmedAttributesText(attributes)).toBe('material=timber, extra_note=keep me')
    expect(confirmedAttributesText(undefined)).toBe('')
  })
})

describe('moving and splitting', () => {
  it('nudges a point and clamps to the page', () => {
    expect(nudgePoint(0.5, 0.5, 0.01, -0.01)).toEqual({ x: 0.51, y: 0.49 })
    expect(nudgePoint(0.999, 0.001, 0.01, -0.01)).toEqual({ x: 1, y: 0 })
    expect(nudgePoint(0.5, 0.5, 0.0000004, 0)).toEqual({ x: 0.5, y: 0.5 })
  })

  it('uses the bbox when valid and a default point box otherwise', () => {
    expect(effectiveBox(entity({ bbox: [0.1, 0.1, 0.3, 0.2] }))).toEqual([0.1, 0.1, 0.3, 0.2])
    expect(effectiveBox(entity({ bbox: [], x: 0.5, y: 0.5 }))).toEqual([0.494, 0.494, 0.506, 0.506])
    expect(effectiveBox(entity({ bbox: [0.2, 0.2, 0.2, 0.4] }))).toEqual([0.494, 0.494, 0.506, 0.506])
    expect(effectiveBox(entity({ bbox: [], x: null, y: null }))).toBeNull()
  })

  it('splits a wide box into columns and a tall box into rows', () => {
    expect(splitBoxes([0.1, 0.2, 0.5, 0.4], 2)).toEqual([
      [0.1, 0.2, 0.3, 0.4],
      [0.3, 0.2, 0.5, 0.4],
    ])
    expect(splitBoxes([0.1, 0.2, 0.2, 0.8], 3)).toEqual([
      [0.1, 0.2, 0.2, 0.4],
      [0.1, 0.4, 0.2, 0.6],
      [0.1, 0.6, 0.2, 0.8],
    ])
    expect(splitBoxes([0.1, 0.2, 0.5, 0.4], 1)).toHaveLength(2)
  })

  it('splits an entity box using its fallback box when needed', () => {
    expect(splitBoxesForEntity(entity({ bbox: [0.1, 0.2, 0.5, 0.4] }), 2)).toEqual([
      [0.1, 0.2, 0.3, 0.4],
      [0.3, 0.2, 0.5, 0.4],
    ])
    expect(splitBoxesForEntity(entity({ bbox: [], x: 0.5, y: 0.5 }), 2)).toHaveLength(2)
    expect(splitBoxesForEntity(entity({ bbox: [], x: null, y: null }), 2)).toBeNull()
  })
})

describe('detection evidence', () => {
  it('returns ordered rows for detector evidence', () => {
    const rows = evidenceRows({
      detector: 'G',
      method: 'ensemble',
      raw_score: 0.8123,
      algorithm_version: 'g-1.0',
      subtype: 'single_swing',
      constituents: [
        { detector: 'A', method: 'template' },
        { detector: 'C', method: 'stroke' },
      ],
      supporting_primitive_count: 4,
      associated_text: [{ text: 'D01' }],
      class_conflict: true,
      run_id: '12345678-aaaa-bbbb-cccc-dddddddddddd',
      candidate_id: 'candidate-abcdef',
      merged: [{ detector: 'A' }],
      custom_flag: 'kept',
    })
    expect(rows).toEqual([
      { label: 'Detector', value: 'G' },
      { label: 'Method', value: 'ensemble' },
      { label: 'Score', value: '0.812' },
      { label: 'Algorithm', value: 'g-1.0' },
      { label: 'Subtype', value: 'single_swing' },
      { label: 'Constituents', value: 'A, C' },
      { label: 'Supporting primitives', value: '4' },
      { label: 'Associated text', value: 'D01' },
      { label: 'Class conflict', value: 'Yes' },
      { label: 'Run', value: '12345678' },
      { label: 'Candidate', value: 'candidat' },
      { label: 'Merged evidence', value: '1 occurrence' },
      { label: 'custom flag', value: 'kept' },
    ])
  })

  it('handles empty and missing evidence', () => {
    expect(evidenceRows(undefined)).toEqual([])
    expect(evidenceRows({})).toEqual([])
    expect(evidenceRows({ detector: 'A', raw_score: 0 })).toEqual([
      { label: 'Detector', value: 'A' },
      { label: 'Score', value: '0.000' },
    ])
  })
})

describe('bill row helpers', () => {
  it('excludes checked rows from merge targets', () => {
    const rows = [item({ id: 'i1' }), item({ id: 'i2' }), item({ id: 'i3' })]
    expect(mergeTargets(rows, ['i1']).map((row) => row.id)).toEqual(['i2', 'i3'])
    expect(mergeTargets(rows, [])).toHaveLength(3)
  })

  it('detects an empty row', () => {
    expect(rowIsEmpty(item({ linked_count: 0, derived_quantity: '0.000', effective_quantity: '0.000' }))).toBe(true)
    expect(rowIsEmpty(item({ linked_count: 1 }))).toBe(false)
    expect(rowIsEmpty(item({ linked_count: 0, rate: '12.00' }))).toBe(false)
    expect(rowIsEmpty(item({ linked_count: 0, override_quantity: '2.000' }))).toBe(false)
    expect(rowIsEmpty(item({ linked_count: 0, quantity_adjustment: '1.000' }))).toBe(false)
  })
})

describe('marker nudging keeps bounding geometry synchronised', () => {
  it('maps ArrowUp to increasing PDF y and ArrowDown to decreasing y', () => {
    expect(MARKER_ARROWS.ArrowUp).toEqual([0, 1])
    expect(MARKER_ARROWS.ArrowDown).toEqual([0, -1])
  })

  it('translates the stored bbox by the same delta as the marker point', () => {
    const entity = { x: 0.4, y: 0.3, bbox: [0.38, 0.28, 0.42, 0.32] }
    const patch = movedEntityPatch(entity, { x: 0.4, y: 0.31 })
    expect(patch.x).toBe(0.4)
    expect(patch.y).toBe(0.31)
    expect(patch.bbox?.[0]).toBeCloseTo(0.38, 6)
    expect(patch.bbox?.[1]).toBeCloseTo(0.29, 6)
    expect(patch.bbox?.[2]).toBeCloseTo(0.42, 6)
    expect(patch.bbox?.[3]).toBeCloseTo(0.33, 6)
  })

  it('leaves explicit geometry alone when the entity has no bbox', () => {
    expect(movedEntityPatch({ x: 0.4, y: 0.3, bbox: [] }, { x: 0.5, y: 0.5 })).toEqual({ x: 0.5, y: 0.5 })
  })
})
