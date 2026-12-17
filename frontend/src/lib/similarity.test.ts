import { describe, expect, it } from 'vitest'

import type { DecisionPlan, SimilarityMatch } from '../api/types'
import {
  MIN_BOX,
  adjustBox,
  boxValid,
  formatScore,
  nextIndex,
  normaliseBox,
  nudgeBox,
  planSentence,
  reviewCounts,
  signedMoney,
  sortMatches,
  transformLabel,
  visibleMatches,
} from './similarity'

function match(overrides: Partial<SimilarityMatch>): SimilarityMatch {
  return {
    id: overrides.id ?? Math.random().toString(36).slice(2),
    search_id: 's',
    sheet_id: 'sheet-1',
    drawing_id: 'd',
    drawing_title: 'Plans',
    sheet_label: 'A-101',
    sheet_title: '',
    page_number: 1,
    floor: 'Ground',
    grid_reference: null,
    bbox: [0.1, 0.1, 0.12, 0.12],
    centre: [0.11, 0.11],
    rotation: 0,
    mirrored: false,
    scale: 1,
    score: 0.8,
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
    ...overrides,
  }
}

describe('visibleMatches', () => {
  const rows = [
    match({ id: 'a', score: 0.9 }),
    match({ id: 'b', score: 0.5 }),
    match({ id: 'c', score: 0.95, kind: 'confirmed' }),
    match({ id: 'd', score: 0.4, status: 'accepted' }),
    match({ id: 'e', score: 0.7, status: 'rejected', kind: 'previously_rejected' }),
    match({ id: 'f', score: 0.85, sheet_id: 'sheet-2' }),
  ]

  it('applies the threshold to proposed matches only', () => {
    const ids = visibleMatches(rows, { threshold: 0.6, filter: 'proposed', hideConfirmed: true }).map((m) => m.id)
    expect(ids).toEqual(['a', 'f'])
    const lower = visibleMatches(rows, { threshold: 0.45, filter: 'proposed', hideConfirmed: true }).map((m) => m.id)
    expect(lower).toEqual(['a', 'b', 'f'])
  })

  it('can show previously confirmed occurrences', () => {
    const ids = visibleMatches(rows, { threshold: 0.6, filter: 'proposed', hideConfirmed: false }).map((m) => m.id)
    expect(ids).toContain('c')
  })

  it('keeps decided matches visible whatever their score', () => {
    expect(visibleMatches(rows, { threshold: 0.99, filter: 'accepted', hideConfirmed: true }).map((m) => m.id)).toEqual(['d'])
    expect(visibleMatches(rows, { threshold: 0.99, filter: 'rejected', hideConfirmed: true }).map((m) => m.id)).toEqual(['e'])
    expect(visibleMatches(rows, { threshold: 0.99, filter: 'all', hideConfirmed: true }).map((m) => m.id)).toEqual(['d', 'e'])
  })

  it('filters to one sheet', () => {
    expect(visibleMatches(rows, { threshold: 0, filter: 'proposed', hideConfirmed: true, sheetId: 'sheet-2' }).map((m) => m.id)).toEqual(['f'])
  })

  it('counts by review state', () => {
    expect(reviewCounts(rows, 0.6, true)).toEqual({ proposed: 2, below: 1, accepted: 1, rejected: 1, confirmed: 1, total: 6 })
  })
})

describe('sortMatches', () => {
  it('orders by search sheet order then score', () => {
    const rows = [match({ id: 'x', sheet_id: 'b', score: 0.9 }), match({ id: 'y', sheet_id: 'a', score: 0.7 }), match({ id: 'z', sheet_id: 'a', score: 0.8 })]
    expect(sortMatches(rows, 'sheet', ['a', 'b']).map((m) => m.id)).toEqual(['z', 'y', 'x'])
    expect(sortMatches(rows, 'score').map((m) => m.id)).toEqual(['x', 'z', 'y'])
  })
})

describe('boundary editing', () => {
  const box = [0.2, 0.2, 0.3, 0.3]

  it('normalises a dragged rectangle', () => {
    expect(normaliseBox([0.3, 0.1], [0.1, 0.4])).toEqual([0.1, 0.1, 0.3, 0.4])
    expect(normaliseBox([-0.2, 0.5], [1.4, 0.6])).toEqual([0, 0.5, 1, 0.6])
  })

  it('drags corners without inverting', () => {
    expect(adjustBox(box, 'ne', [0.35, 0.4])).toEqual([0.2, 0.2, 0.35, 0.4])
    const squashed = adjustBox(box, 'sw', [0.5, 0.5])
    expect(squashed[2] - squashed[0]).toBeCloseTo(MIN_BOX)
    expect(squashed[3] - squashed[1]).toBeCloseTo(MIN_BOX)
  })

  it('moves inside the page', () => {
    expect(adjustBox(box, 'move', [0.25, 0.25], [0.2, 0.2]).map((v) => +v.toFixed(3))).toEqual([0.25, 0.25, 0.35, 0.35])
    const pinned = adjustBox(box, 'move', [1.5, 0.2], [0.2, 0.2])
    expect(pinned[2]).toBe(1)
    expect(pinned[2] - pinned[0]).toBeCloseTo(0.1)
  })

  it('nudges and grows with the keyboard', () => {
    expect(nudgeBox(box, 0.01, 0).map((v) => +v.toFixed(3))).toEqual([0.21, 0.2, 0.31, 0.3])
    expect(nudgeBox(box, 0.01, 0.02, true).map((v) => +v.toFixed(3))).toEqual([0.2, 0.2, 0.31, 0.32])
  })

  it('validates boxes', () => {
    expect(boxValid(box)).toBe(true)
    expect(boxValid([0.2, 0.2, 0.2001, 0.3])).toBe(false)
    expect(boxValid(null)).toBe(false)
  })
})

describe('gallery navigation', () => {
  it('moves through a grid and clamps at the ends', () => {
    expect(nextIndex(0, 'ArrowRight', 10, 3)).toBe(1)
    expect(nextIndex(1, 'ArrowDown', 10, 3)).toBe(4)
    expect(nextIndex(8, 'ArrowDown', 10, 3)).toBe(9)
    expect(nextIndex(0, 'ArrowUp', 10, 3)).toBe(0)
    expect(nextIndex(5, 'Home', 10, 3)).toBe(0)
    expect(nextIndex(5, 'End', 10, 3)).toBe(9)
    expect(nextIndex(-1, 'ArrowRight', 0, 3)).toBe(-1)
  })
})

describe('formatting', () => {
  it('formats scores, money and transforms', () => {
    expect(formatScore(0.826)).toBe('83%')
    expect(signedMoney('750.00', 'NGN')).toBe('+NGN 750.00')
    expect(signedMoney('-250.5', 'NGN')).toBe('−NGN 250.50')
    expect(signedMoney(null, 'NGN')).toBeNull()
    expect(transformLabel(match({ rotation: 90, mirrored: true, scale: 1.1 }))).toBe('90° · mirrored · ×1.10')
    expect(transformLabel(match({}))).toBe('')
  })

  it('summarises a decision plan in plain words', () => {
    const plan = {
      action: 'accept',
      operations: [],
      items: [],
      summary: {
        selected: 6,
        new_occurrences: 4,
        existing_confirmed: 1,
        reclassified: 0,
        duplicates_collapsed: 1,
        rejected: 0,
        reset: 0,
        skipped: 0,
        occurrences_removed: 0,
        unlinked_new: 0,
      },
    } as DecisionPlan
    expect(planSentence(plan)).toBe('4 new occurrences · 1 existing confirmed · 1 duplicate merged')
  })
})
