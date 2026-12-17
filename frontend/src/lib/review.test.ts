import { describe, expect, it } from 'vitest'

import type {
  Entity,
  ReviewAccuracy,
  ReviewEmptyCellItem,
  ReviewQueueItem,
  ReviewQueues,
  ReviewUnreviewedRegionItem,
  ReviewWorkspace,
} from '../api/types'
import {
  COMPLETION_NOTE,
  RECLASSIFY_CATEGORIES,
  REVIEW_SHORTCUTS,
  REVIEW_TABS,
  accuracySummary,
  clampPercent,
  clampReviewIndex,
  entityBoxForEntity,
  formatPercent,
  isCellItem,
  isDuplicateItem,
  isRegionItem,
  isTypingTarget,
  locateTargetFor,
  padBox,
  primaryEntityIds,
  queueItems,
  reclassifyTarget,
  regionIdFor,
  regionProgressPercent,
  reviewCategoryLabel,
  reviewItemBox,
  reviewItemKey,
  reviewItemKind,
  reviewOverlayFor,
  reviewShortcutFor,
  reviewTabCount,
  reviewTabDef,
  stepReviewIndex,
} from './review'

const region: ReviewUnreviewedRegionItem = {
  entity_id: null,
  item_id: null,
  sheet_id: 's1',
  reason: 'Unreviewed region',
  label: 'Region on A101',
  region_id: 'r1',
  run_id: 'run1',
  bbox: [0.1, 0.2, 0.5, 0.6],
  source: 'detected',
}

const cell: ReviewEmptyCellItem = {
  entity_id: null,
  item_id: null,
  sheet_id: 's1',
  reason: 'Empty cell',
  label: 'A101 cell row 1, col 1',
  region_id: 'r1',
  run_id: 'run1',
  cell: [0, 0],
  cell_row: 0,
  cell_col: 0,
  bbox: [0.1, 0.2, 0.2, 0.3],
}

const duplicate = {
  entity_id: 'e1',
  item_id: null,
  sheet_id: 's1',
  reason: 'Overlapping symbols on the same sheet (IoU 0.60)',
  label: 'D-01 overlaps D-02 on A101',
  other_entity_id: 'e2',
  entity_ids: ['e1', 'e2'],
  sheet_ids: ['s1'],
}

const unverified = {
  entity_id: 'e3',
  item_id: null,
  sheet_id: 's1',
  reason: 'Unverified occurrence',
  label: 'D D-03 · A101',
  score: 0.82,
  category: 'door',
  tag: 'D03',
  source: 'detected',
}

const unclassified = {
  entity_id: 'e4',
  item_id: null,
  sheet_id: 's1',
  reason: 'Door without a subtype or tag',
  label: 'D D-04 · A101',
  category: 'door',
  tag: '',
  subtype: '',
}

const missingEntity = {
  entity_id: 'e5',
  item_id: null,
  sheet_id: 's1',
  reason: 'No grid reference',
  label: 'W W-01 · A101',
  has_grid_reference: false,
  has_bill_row: true,
}

const missingRow = {
  entity_id: null,
  item_id: 'i1',
  sheet_id: null,
  reason: 'Bill row has no occurrences',
  label: 'D.09 Untagged door',
  item_code: 'D.09',
}

const conflictRow = {
  entity_id: null,
  item_id: 'i2',
  sheet_id: 's2',
  reason: 'Bill row flagged conflicting specification',
  label: 'D.03 Door, type D01',
  item_code: 'D.03',
  flags: ['conflicting_specification'],
}

function makeWorkspace(): ReviewWorkspace {
  const queues: ReviewQueues = {
    unverified: [unverified],
    possible_duplicates: [duplicate],
    unclassified: [unclassified],
    missing_references: [missingEntity, missingRow],
    conflicting_classifications: [conflictRow],
    unreviewed_regions: [region],
    empty_cells: [cell],
  }
  return {
    project_id: 'p1',
    generated_at: '2026-01-01T00:00:00Z',
    queues,
    counts: {
      unverified: 1,
      possible_duplicates: 1,
      unclassified: 1,
      missing_references: 2,
      conflicting_classifications: 1,
      unreviewed_regions: 1,
      empty_cells: 1,
    },
    completion: {
      occurrences_total: 5,
      verified: 2,
      rejected: 1,
      unverified: 2,
      regions_total: 4,
      regions_reviewed: 1,
      percent_verified: 60,
      accuracy: { status: 'unmeasured', reason: 'No ground-truth annotation set covers any sheet in this project.' },
    },
  }
}

describe('review tabs and queues', () => {
  it('defines six tabs in review order with the regions tab covering regions and empty cells', () => {
    expect(REVIEW_TABS.map((tab) => tab.key)).toEqual([
      'unverified',
      'possible_duplicates',
      'unclassified',
      'missing_references',
      'conflicting_classifications',
      'regions',
    ])
    expect(reviewTabDef('regions').queues).toEqual(['unreviewed_regions', 'empty_cells'])
    expect(reviewTabDef('unverified').label).toBe('Unverified')
  })

  it('flattens the queues for a tab and counts its items', () => {
    const workspace = makeWorkspace()
    expect(queueItems(workspace, 'unverified')).toEqual([unverified])
    expect(queueItems(workspace, 'missing_references')).toEqual([missingEntity, missingRow])
    expect(queueItems(workspace, 'regions')).toEqual([region, cell])
    expect(reviewTabCount(workspace, 'regions')).toBe(2)
    expect(reviewTabCount(workspace, 'missing_references')).toBe(2)
    expect(queueItems(null, 'unverified')).toEqual([])
    expect(reviewTabCount(undefined, 'regions')).toBe(0)
  })
})

describe('review item kinds and keys', () => {
  it('classifies every queue item kind', () => {
    expect(reviewItemKind(unverified)).toBe('entity')
    expect(reviewItemKind(duplicate)).toBe('duplicate')
    expect(reviewItemKind(missingRow)).toBe('row')
    expect(reviewItemKind(region)).toBe('region')
    expect(reviewItemKind(cell)).toBe('cell')
    expect(isDuplicateItem(duplicate)).toBe(true)
    expect(isDuplicateItem(unverified)).toBe(false)
    expect(isRegionItem(region)).toBe(true)
    expect(isRegionItem(cell)).toBe(false)
    expect(isCellItem(cell)).toBe(true)
  })

  it('gives each item a stable key within its tab', () => {
    expect(reviewItemKey('unverified', unverified)).toBe('unverified:entity:e3')
    expect(reviewItemKey('possible_duplicates', duplicate)).toBe('possible_duplicates:dup:e1:e2')
    expect(reviewItemKey('missing_references', missingRow)).toBe('missing_references:item:i1')
    expect(reviewItemKey('regions', region)).toBe('regions:region:r1')
    expect(reviewItemKey('regions', cell)).toBe('regions:cell:r1:0:0')
  })

  it('acts on both duplicate occurrences and one occurrence otherwise', () => {
    expect(primaryEntityIds(duplicate)).toEqual(['e1', 'e2'])
    expect(primaryEntityIds(unverified)).toEqual(['e3'])
    expect(primaryEntityIds(missingRow)).toEqual([])
    expect(primaryEntityIds(region)).toEqual([])
  })

  it('finds the region ID for regions and empty cells only', () => {
    expect(regionIdFor(region)).toBe('r1')
    expect(regionIdFor(cell)).toBe('r1')
    expect(regionIdFor(unverified)).toBeNull()
    expect(regionIdFor(null)).toBeNull()
  })
})

describe('boxes, locate targets and overlays', () => {
  it('pads a box by a fraction of its longer side and clamps to the page', () => {
    expect(padBox([0.4, 0.4, 0.5, 0.45], 0.1)).toEqual([0.39, 0.39, 0.51, 0.46])
    const edge = padBox([0.0, 0.0, 0.1, 0.1], 0.5)
    expect(edge[0]).toBe(0)
    expect(edge[1]).toBe(0)
    expect(edge[2]).toBeCloseTo(0.15, 6)
    expect(padBox([0.5, 0.5, 0.5, 0.6], 0.2)).toEqual([0.5, 0.5, 0.5, 0.6])
  })

  it('reads a valid region or cell box only', () => {
    expect(reviewItemBox(region)).toEqual([0.1, 0.2, 0.5, 0.6])
    expect(reviewItemBox(cell)).toEqual([0.1, 0.2, 0.2, 0.3])
    expect(reviewItemBox(unverified)).toBeNull()
  })

  it('locates entities with their padded box, rows by item and regions by bbox', () => {
    const entityTarget = locateTargetFor(unverified, [0.2, 0.2, 0.25, 0.25])
    expect(entityTarget.kind).toBe('entity')
    expect(entityTarget.entityId).toBe('e3')
    expect(entityTarget.sheetId).toBe('s1')
    expect(entityTarget.box).toEqual(padBox([0.2, 0.2, 0.25, 0.25], 0.5))

    const noBox = locateTargetFor(unverified, null)
    expect(noBox.kind).toBe('entity')
    expect(noBox.box).toBeNull()

    const rowTarget = locateTargetFor(missingRow)
    expect(rowTarget).toMatchObject({ kind: 'row', itemId: 'i1', entityId: null, box: null })

    const regionTarget = locateTargetFor(region)
    expect(regionTarget.kind).toBe('region')
    expect(regionTarget.sheetId).toBe('s1')
    expect(regionTarget.box).toEqual(padBox([0.1, 0.2, 0.5, 0.6], 0.08))

    const cellTarget = locateTargetFor(cell)
    expect(cellTarget.kind).toBe('region')
    expect(cellTarget.box).toEqual(padBox([0.1, 0.2, 0.2, 0.3], 0.08))
  })

  it('derives an entity box from the project entity cache', () => {
    const entity = {
      id: 'e3',
      bbox: [0.2, 0.2, 0.3, 0.3],
      x: 0.25,
      y: 0.25,
    } as Entity
    expect(entityBoxForEntity([entity], 'e3')).toEqual([0.2, 0.2, 0.3, 0.3])
    expect(entityBoxForEntity([entity], 'missing')).toBeNull()
    expect(entityBoxForEntity([], null)).toBeNull()
    expect(entityBoxForEntity(undefined, 'e3')).toBeNull()
  })

  it('only draws an overlay for region and cell items while the toggle is on', () => {
    expect(reviewOverlayFor(region, true)).toEqual({
      bbox: [0.1, 0.2, 0.5, 0.6],
      kind: 'region',
      label: 'Unreviewed region',
    })
    expect(reviewOverlayFor(cell, true)).toEqual({
      bbox: [0.1, 0.2, 0.2, 0.3],
      kind: 'cell',
      label: 'Empty cell · row 1, col 1',
    })
    expect(reviewOverlayFor(region, false)).toBeNull()
    expect(reviewOverlayFor(unverified, true)).toBeNull()
    expect(reviewOverlayFor(null, true)).toBeNull()
  })
})

describe('selection stepping', () => {
  it('wraps around for J/K navigation and handles an empty list', () => {
    expect(stepReviewIndex(-1, 3, 1)).toBe(0)
    expect(stepReviewIndex(-1, 3, -1)).toBe(2)
    expect(stepReviewIndex(0, 3, 1)).toBe(1)
    expect(stepReviewIndex(2, 3, 1)).toBe(0)
    expect(stepReviewIndex(0, 3, -1)).toBe(2)
    expect(stepReviewIndex(0, 0, 1)).toBe(-1)
  })

  it('clamps a remembered index after a queue shrinks', () => {
    expect(clampReviewIndex(5, 3)).toBe(2)
    expect(clampReviewIndex(-2, 3)).toBe(0)
    expect(clampReviewIndex(1, 3)).toBe(1)
    expect(clampReviewIndex(0, 0)).toBe(-1)
  })
})

describe('completion and accuracy wording', () => {
  it('keeps review completion explicitly separate from accuracy', () => {
    expect(COMPLETION_NOTE).toContain('not detection accuracy')
    expect(COMPLETION_NOTE.toLowerCase()).toContain('review completion')
  })

  it('formats percentages without trailing zeros and clamps out-of-range values', () => {
    expect(formatPercent(60)).toBe('60%')
    expect(formatPercent(62.5)).toBe('62.5%')
    expect(formatPercent(62.44)).toBe('62.4%')
    expect(formatPercent(120)).toBe('100%')
    expect(formatPercent(-3)).toBe('0%')
    expect(formatPercent(Number.NaN)).toBe('0%')
    expect(clampPercent(50)).toBe(50)
    expect(regionProgressPercent(1, 4)).toBe(25)
    expect(regionProgressPercent(0, 0)).toBe(0)
  })

  it('reports unmeasured accuracy with its reason', () => {
    const unmeasured: ReviewAccuracy = { status: 'unmeasured', reason: 'No ground-truth annotation set.' }
    const summary = accuracySummary(unmeasured)
    expect(summary.measured).toBe(false)
    expect(summary.headline).toBe('Detection accuracy: unmeasured')
    expect(summary.reason).toBe('No ground-truth annotation set.')
    expect(summary.precision).toBeNull()
  })

  it('reports measured precision, recall and F1 separately from completion', () => {
    const measured: ReviewAccuracy = {
      status: 'measured',
      precision: 0.9123,
      recall: 0.8,
      f1: 0.852,
      true_positives: 8,
      false_positives: 1,
      false_negatives: 2,
      predicted_count: 9,
      reference_count: 10,
      iou_threshold: 0.5,
      sheets_measured: ['s1'],
      sheets_total: 3,
      reference_sets: [{ id: 'a1', version_label: 'v1', drawing_id: 'd1' }],
      note: 'Measured on 1 of 3 sheets.',
    }
    const summary = accuracySummary(measured)
    expect(summary.measured).toBe(true)
    expect(summary.headline).toBe('Detection accuracy: measured')
    expect(summary.precision).toBe('91.2%')
    expect(summary.recall).toBe('80.0%')
    expect(summary.f1).toBe('85.2%')
    expect(summary.detail).toContain('8 true positives')
    expect(summary.detail).toContain('1 of 3 sheets')
    expect(summary.detail).toContain('1 ground-truth reference set')
    expect(summary.reason).toBe('Measured on 1 of 3 sheets.')
  })

  it('shows an em dash for null measured metrics', () => {
    const measured: ReviewAccuracy = {
      status: 'measured',
      precision: null,
      recall: null,
      f1: null,
      true_positives: 0,
      false_positives: 0,
      false_negatives: 0,
      predicted_count: 0,
      reference_count: 0,
      iou_threshold: 0.5,
      sheets_measured: [],
      sheets_total: 0,
      reference_sets: [],
    }
    const summary = accuracySummary(measured)
    expect(summary.precision).toBe('—')
    expect(summary.recall).toBe('—')
    expect(summary.f1).toBe('—')
  })
})

describe('reviewShortcutFor', () => {
  it('maps J/K, confirm, reject, restore, tag and reclassify keys', () => {
    expect(reviewShortcutFor({ key: 'j' })).toBe('next')
    expect(reviewShortcutFor({ key: 'J' })).toBe('next')
    expect(reviewShortcutFor({ key: 'k' })).toBe('previous')
    expect(reviewShortcutFor({ key: 'c' })).toBe('confirm')
    expect(reviewShortcutFor({ key: 'C' })).toBe('confirm')
    expect(reviewShortcutFor({ key: 'Enter' })).toBe('confirm')
    expect(reviewShortcutFor({ key: 'x' })).toBe('reject')
    expect(reviewShortcutFor({ key: 'Delete' })).toBe('reject')
    expect(reviewShortcutFor({ key: 'u' })).toBe('restore')
    expect(reviewShortcutFor({ key: 't' })).toBe('tag')
    expect(reviewShortcutFor({ key: '1' })).toBe('classify_door')
    expect(reviewShortcutFor({ key: '2' })).toBe('classify_window')
    expect(reviewShortcutFor({ key: '3' })).toBe('classify_opening')
  })

  it('maps find similar, mark region and escape', () => {
    expect(reviewShortcutFor({ key: 'f' })).toBe('find_similar')
    expect(reviewShortcutFor({ key: 'm' })).toBe('mark_region')
    expect(reviewShortcutFor({ key: 'Escape' })).toBe('cancel')
  })

  it('maps undo and redo with Ctrl or Cmd, including Ctrl+Shift+Z and Ctrl+Y', () => {
    expect(reviewShortcutFor({ key: 'z', ctrlKey: true })).toBe('undo')
    expect(reviewShortcutFor({ key: 'z', metaKey: true })).toBe('undo')
    expect(reviewShortcutFor({ key: 'z', ctrlKey: true, shiftKey: true })).toBe('redo')
    expect(reviewShortcutFor({ key: 'Z', metaKey: true, shiftKey: true })).toBe('redo')
    expect(reviewShortcutFor({ key: 'y', ctrlKey: true })).toBe('redo')
  })

  it('ignores everything while typing, with Alt, or with an unassigned modifier combo', () => {
    expect(reviewShortcutFor({ key: 'c' }, { typing: true })).toBeNull()
    expect(reviewShortcutFor({ key: 'Enter' }, { typing: true })).toBeNull()
    expect(reviewShortcutFor({ key: 'Escape' }, { typing: true })).toBeNull()
    expect(reviewShortcutFor({ key: 'c', altKey: true })).toBeNull()
    expect(reviewShortcutFor({ key: 'c', ctrlKey: true })).toBeNull()
    expect(reviewShortcutFor({ key: '1', ctrlKey: true })).toBeNull()
    expect(reviewShortcutFor({ key: 'Escape', ctrlKey: true })).toBeNull()
    expect(reviewShortcutFor({ key: 'a' })).toBeNull()
    expect(reviewShortcutFor({ key: 'r' })).toBeNull()
    expect(reviewShortcutFor({ key: 'Backspace' })).toBeNull()
    expect(reviewShortcutFor({ key: 'ArrowDown' })).toBeNull()
  })

  it('detects typing targets', () => {
    expect(isTypingTarget({ tagName: 'INPUT' })).toBe(true)
    expect(isTypingTarget({ tagName: 'INPUT', type: 'text' })).toBe(true)
    expect(isTypingTarget({ tagName: 'INPUT', type: 'search' })).toBe(true)
    // Checkboxes, radios and buttons do not accept typed text, so shortcuts
    // keep working after toggling "Show region on drawing".
    expect(isTypingTarget({ tagName: 'INPUT', type: 'checkbox' })).toBe(false)
    expect(isTypingTarget({ tagName: 'INPUT', type: 'radio' })).toBe(false)
    expect(isTypingTarget({ tagName: 'INPUT', type: 'button' })).toBe(false)
    expect(isTypingTarget({ tagName: 'textarea' })).toBe(true)
    expect(isTypingTarget({ tagName: 'SELECT' })).toBe(true)
    expect(isTypingTarget({ tagName: 'DIV', isContentEditable: true })).toBe(true)
    expect(isTypingTarget({ tagName: 'BUTTON' })).toBe(false)
    expect(isTypingTarget(null)).toBe(false)
    expect(isTypingTarget(undefined)).toBe(false)
  })

  it('documents every mapped key in the legend and every reclassify category', () => {
    expect(REVIEW_SHORTCUTS.length).toBeGreaterThanOrEqual(8)
    expect(REVIEW_SHORTCUTS.some((row) => row.keys.includes('J / K'))).toBe(true)
    expect(REVIEW_SHORTCUTS_KEYS()).toEqual(
      expect.arrayContaining(['C / Enter', 'X / Delete', 'U', 'T', '1 / 2 / 3', 'F', 'M', 'Esc']),
    )
    expect(RECLASSIFY_CATEGORIES.map((row) => row.category)).toEqual(['door', 'window', 'opening'])
    expect(reviewCategoryLabel('opening')).toBe('Unclassified opening')
    expect(reviewCategoryLabel('door')).toBe('Door')
    expect(reviewCategoryLabel('')).toBe('Unknown')
  })

  it('reclassifyTarget finds the entity type for a category', () => {
    const types = [
      { id: 't-door', category: 'door', code: 'D' },
      { id: 't-win', category: 'window', code: 'W' },
      { id: 't-op', category: 'opening', code: 'OP' },
    ]
    expect(reclassifyTarget(types, 'opening')).toBe('t-op')
    expect(reclassifyTarget(types, 'window')).toBe('t-win')
    expect(reclassifyTarget(types, 'door')).toBe('t-door')
    expect(reclassifyTarget([], 'door')).toBeNull()
  })
})

function REVIEW_SHORTCUTS_KEYS(): string[] {
  return REVIEW_SHORTCUTS.map((row) => row.keys)
}

describe('queue item typing', () => {
  it('treats a duplicate as an entity item for sheet lookups', () => {
    const item: ReviewQueueItem = duplicate
    expect(item.sheet_id).toBe('s1')
    expect(item.entity_id).toBe('e1')
  })
})
