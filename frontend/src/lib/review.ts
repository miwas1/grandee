/**
 * Pure helpers for the Day 3 Review workspace: queue tabs, item keys and
 * kinds, locate/overlay targets, verification-progress wording, accuracy
 * summary and the keyboard-shortcut mapping. Nothing here talks to the server.
 */
import type {
  Entity,
  ReviewAccuracy,
  ReviewDuplicateItem,
  ReviewEmptyCellItem,
  ReviewQueueItem,
  ReviewQueueName,
  ReviewUnreviewedRegionItem,
  ReviewWorkspace,
} from '../api/types'
import { effectiveBox } from './takeoff'

// ---------------------------------------------------------------------------
// Queue tabs
// ---------------------------------------------------------------------------
export type ReviewTabKey =
  | 'unverified'
  | 'possible_duplicates'
  | 'unclassified'
  | 'missing_references'
  | 'conflicting_classifications'
  | 'regions'

export interface ReviewTabDef {
  key: ReviewTabKey
  label: string
  shortLabel: string
  description: string
  queues: ReviewQueueName[]
}

/** The tabs shown in the Review panel, in review order. */
export const REVIEW_TABS: ReviewTabDef[] = [
  {
    key: 'unverified',
    label: 'Unverified',
    shortLabel: 'Unverified',
    description: 'Detected occurrences that have not been confirmed or rejected yet.',
    queues: ['unverified'],
  },
  {
    key: 'possible_duplicates',
    label: 'Possible duplicates',
    shortLabel: 'Duplicates',
    description:
      'Overlapping symbols on the same sheet, or coinciding occurrences with the same tag and floor on two counting sheets.',
    queues: ['possible_duplicates'],
  },
  {
    key: 'unclassified',
    label: 'Unclassified',
    shortLabel: 'Unclassified',
    description: 'Openings, or doors and windows with neither a subtype nor a tag.',
    queues: ['unclassified'],
  },
  {
    key: 'missing_references',
    label: 'Missing references',
    shortLabel: 'Missing refs',
    description:
      'Occurrences without a grid reference or bill row, and bill rows without counting occurrences.',
    queues: ['missing_references'],
  },
  {
    key: 'conflicting_classifications',
    label: 'Conflicting classifications',
    shortLabel: 'Conflicts',
    description:
      'Detection class conflicts, tag/category contradictions and bill rows with conflicting specifications.',
    queues: ['conflicting_classifications'],
  },
  {
    key: 'regions',
    label: 'Unreviewed regions',
    shortLabel: 'Regions',
    description: 'Analysed plan regions and empty cells that have not been reviewed yet.',
    queues: ['unreviewed_regions', 'empty_cells'],
  },
]

export function reviewTabDef(tab: ReviewTabKey): ReviewTabDef {
  return REVIEW_TABS.find((row) => row.key === tab) ?? REVIEW_TABS[0]
}

/** Flattened queue items for a tab (regions and empty cells share one list). */
export function queueItems(
  workspace: Pick<ReviewWorkspace, 'queues'> | null | undefined,
  tab: ReviewTabKey,
): ReviewQueueItem[] {
  if (!workspace) return []
  const def = reviewTabDef(tab)
  const rows: ReviewQueueItem[] = []
  for (const queue of def.queues) rows.push(...(workspace.queues[queue] ?? []))
  return rows
}

export function reviewTabCount(
  workspace: Pick<ReviewWorkspace, 'queues'> | null | undefined,
  tab: ReviewTabKey,
): number {
  if (!workspace) return 0
  return reviewTabDef(tab).queues.reduce((total, queue) => total + (workspace.queues[queue]?.length ?? 0), 0)
}

// ---------------------------------------------------------------------------
// Item kinds, keys and targets
// ---------------------------------------------------------------------------
export type ReviewItemKind = 'entity' | 'row' | 'duplicate' | 'region' | 'cell'

export function isDuplicateItem(item: ReviewQueueItem): item is ReviewDuplicateItem {
  return (
    Boolean(item.entity_id) &&
    'other_entity_id' in item &&
    typeof (item as ReviewDuplicateItem).other_entity_id === 'string'
  )
}

export function isCellItem(item: ReviewQueueItem): item is ReviewEmptyCellItem {
  return 'region_id' in item && 'cell' in item
}

export function isRegionItem(item: ReviewQueueItem): item is ReviewUnreviewedRegionItem {
  return 'region_id' in item && !('cell' in item)
}

export function reviewItemKind(item: ReviewQueueItem): ReviewItemKind {
  if (isCellItem(item)) return 'cell'
  if (isRegionItem(item)) return 'region'
  if (isDuplicateItem(item)) return 'duplicate'
  if (item.entity_id) return 'entity'
  return 'row'
}

/** Stable key for an item within its tab (selection survives a queue refresh). */
export function reviewItemKey(tab: ReviewTabKey, item: ReviewQueueItem): string {
  if (isCellItem(item)) return `${tab}:cell:${item.region_id}:${item.cell_row}:${item.cell_col}`
  if (isRegionItem(item)) return `${tab}:region:${item.region_id}`
  if (isDuplicateItem(item)) return `${tab}:dup:${item.entity_id}:${item.other_entity_id}`
  if (item.entity_id) return `${tab}:entity:${item.entity_id}`
  if (item.item_id) return `${tab}:item:${item.item_id}`
  return `${tab}:${item.label}`
}

/**
 * Entity IDs that a confirm / reject / restore acts on. A duplicate pair acts
 * on both occurrences; every other entity item acts on its one occurrence.
 */
export function primaryEntityIds(item: ReviewQueueItem): string[] {
  if (isDuplicateItem(item)) return item.entity_ids.filter(Boolean)
  return item.entity_id ? [item.entity_id] : []
}

/** Region ID for a region or empty-cell item (both are reviewed per region). */
export function regionIdFor(item: ReviewQueueItem | null | undefined): string | null {
  if (!item) return null
  if (isRegionItem(item) || isCellItem(item)) return item.region_id
  return null
}

function clampUnit(value: number): number {
  return Math.min(1, Math.max(0, value))
}

/** Grow a normalised box by `factor` of its longer side, clamped to the page. */
export function padBox(box: number[], factor = 0.12): number[] {
  if (!Array.isArray(box) || box.length !== 4) return box
  const [x0, y0, x1, y1] = box.map(Number)
  if (![x0, y0, x1, y1].every(Number.isFinite) || x1 <= x0 || y1 <= y0) return box
  const pad = Math.max(x1 - x0, y1 - y0) * factor
  return [clampUnit(x0 - pad), clampUnit(y0 - pad), clampUnit(x1 + pad), clampUnit(y1 + pad)]
}

/** The region or cell bbox carried by a queue item, if any. */
export function reviewItemBox(item: ReviewQueueItem): number[] | null {
  if (!isRegionItem(item) && !isCellItem(item)) return null
  const bbox = item.bbox
  if (!Array.isArray(bbox) || bbox.length !== 4) return null
  const values = bbox.map(Number)
  if (!values.every(Number.isFinite) || values[2] <= values[0] || values[3] <= values[1]) return null
  return values
}

export interface ReviewLocateTarget {
  kind: 'entity' | 'row' | 'region'
  sheetId: string | null
  entityId: string | null
  itemId: string | null
  /** Padded normalised box to zoom to, when known. */
  box: number[] | null
}

/** What "jump to this item" should open, select and zoom to. */
export function locateTargetFor(
  item: ReviewQueueItem,
  entityBox?: number[] | null,
): ReviewLocateTarget {
  if (isRegionItem(item) || isCellItem(item)) {
    const box = reviewItemBox(item)
    return {
      kind: 'region',
      sheetId: item.sheet_id,
      entityId: null,
      itemId: null,
      box: box ? padBox(box, 0.08) : null,
    }
  }
  if (item.entity_id) {
    return {
      kind: 'entity',
      sheetId: item.sheet_id,
      entityId: item.entity_id,
      itemId: null,
      box: entityBox && entityBox.length === 4 ? padBox(entityBox, 0.5) : null,
    }
  }
  return { kind: 'row', sheetId: item.sheet_id, entityId: null, itemId: item.item_id, box: null }
}

/** Bounding box for an entity from the project entity cache (null when absent). */
export function entityBoxForEntity(
  entities: readonly Entity[] | null | undefined,
  entityId: string | null | undefined,
): number[] | null {
  if (!entityId || !entities) return null
  const entity = entities.find((row) => row.id === entityId)
  return entity ? effectiveBox(entity) : null
}

export interface ReviewOverlayTarget {
  bbox: number[]
  kind: 'region' | 'cell'
  label: string
}

/** Request from the Review panel to open Find Similar on a selected occurrence. */
export interface SimilarityOpenRequest {
  entityId: string
  sheetId: string
  nonce: number
}

/** Outline to draw on the drawing when "Show region on drawing" is on. */
export function reviewOverlayFor(
  item: ReviewQueueItem | null | undefined,
  enabled: boolean,
): ReviewOverlayTarget | null {
  if (!enabled || !item) return null
  if (isCellItem(item)) {
    const bbox = reviewItemBox(item)
    if (!bbox) return null
    return {
      bbox,
      kind: 'cell',
      label: `Empty cell · row ${item.cell_row + 1}, col ${item.cell_col + 1}`,
    }
  }
  if (isRegionItem(item)) {
    const bbox = reviewItemBox(item)
    if (!bbox) return null
    return { bbox, kind: 'region', label: 'Unreviewed region' }
  }
  return null
}

// ---------------------------------------------------------------------------
// Selection stepping
// ---------------------------------------------------------------------------
/** Wrap-around index for J/K navigation; -1 when the list is empty. */
export function stepReviewIndex(current: number, length: number, delta: 1 | -1): number {
  if (length <= 0) return -1
  if (current < 0 || current >= length) return delta > 0 ? 0 : length - 1
  return (current + delta + length) % length
}

/** Clamp a remembered index into a list that may have shrunk. */
export function clampReviewIndex(index: number, length: number): number {
  if (length <= 0) return -1
  if (!Number.isFinite(index) || index < 0) return 0
  return Math.min(Math.floor(index), length - 1)
}

// ---------------------------------------------------------------------------
// Completion and accuracy wording
// ---------------------------------------------------------------------------
export const COMPLETION_NOTE =
  'Verification progress is review completion — how much of the drawing has been checked. It is not detection accuracy.'

export function clampPercent(value: number): number {
  if (!Number.isFinite(value)) return 0
  return Math.min(100, Math.max(0, value))
}

/** "62%" or "62.5%" — at most one decimal, no trailing ".0". */
export function formatPercent(value: number): string {
  return `${Number(clampPercent(value).toFixed(1))}%`
}

export function regionProgressPercent(reviewed: number, total: number): number {
  if (!total || total <= 0) return 0
  return clampPercent((reviewed / total) * 100)
}

function formatMetric(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return `${(value * 100).toFixed(1)}%`
}

export interface AccuracySummary {
  measured: boolean
  headline: string
  reason: string
  precision: string | null
  recall: string | null
  f1: string | null
  detail: string
}

/** Separate wording for detection accuracy; never mixed with completion. */
export function accuracySummary(accuracy: ReviewAccuracy): AccuracySummary {
  if (accuracy.status === 'measured') {
    const measuredSheets = accuracy.sheets_measured.length
    const totalSheets = accuracy.sheets_total
    const referenceSets = accuracy.reference_sets.length
    const sheetsText = `Measured on ${measuredSheets} of ${totalSheets} sheet${totalSheets === 1 ? '' : 's'} against ${referenceSets} ground-truth reference set${referenceSets === 1 ? '' : 's'} (IoU ≥ ${Number(accuracy.iou_threshold).toFixed(2)}).`
    return {
      measured: true,
      headline: 'Detection accuracy: measured',
      reason: accuracy.note ?? '',
      precision: formatMetric(accuracy.precision),
      recall: formatMetric(accuracy.recall),
      f1: formatMetric(accuracy.f1),
      detail: `${accuracy.true_positives} true positives · ${accuracy.false_positives} false positives · ${accuracy.false_negatives} false negatives. ${sheetsText}`,
    }
  }
  return {
    measured: false,
    headline: 'Detection accuracy: unmeasured',
    reason: accuracy.reason,
    precision: null,
    recall: null,
    f1: null,
    detail: '',
  }
}

// ---------------------------------------------------------------------------
// Keyboard shortcuts
// ---------------------------------------------------------------------------
export type ReviewShortcut =
  | 'next'
  | 'previous'
  | 'confirm'
  | 'reject'
  | 'restore'
  | 'tag'
  | 'classify_door'
  | 'classify_window'
  | 'classify_opening'
  | 'find_similar'
  | 'mark_region'
  | 'undo'
  | 'redo'
  | 'cancel'

export interface ReviewKeyInput {
  key: string
  ctrlKey?: boolean
  metaKey?: boolean
  shiftKey?: boolean
  altKey?: boolean
}

/** Input types that never take typed text; focused checkboxes etc. must not
 * swallow the Review shortcuts (Space still toggles them natively). */
const NON_TEXT_INPUT_TYPES = new Set([
  'checkbox',
  'radio',
  'button',
  'submit',
  'reset',
  'range',
  'color',
  'file',
  'image',
])

export function isTypingTarget(
  target:
    | { tagName?: string | null; isContentEditable?: boolean | null; type?: string | null }
    | null
    | undefined,
): boolean {
  if (!target) return false
  if (target.isContentEditable) return true
  const tag = (target.tagName ?? '').toUpperCase()
  if (tag === 'TEXTAREA' || tag === 'SELECT') return true
  if (tag === 'INPUT') {
    // A missing type means a text input.
    const type = (target.type ?? 'text').toLowerCase()
    return !NON_TEXT_INPUT_TYPES.has(type)
  }
  return false
}

/**
 * Map a key event to a Review action. Returns null while typing, for modifier
 * combinations other than undo/redo, and for every unassigned key.
 */
export function reviewShortcutFor(
  input: ReviewKeyInput,
  options: { typing?: boolean } = {},
): ReviewShortcut | null {
  if (options.typing) return null
  if (input.altKey) return null
  const lower = input.key.length === 1 ? input.key.toLowerCase() : input.key
  const mod = Boolean(input.ctrlKey || input.metaKey)
  if (mod) {
    if (lower === 'z') return input.shiftKey ? 'redo' : 'undo'
    if (lower === 'y') return 'redo'
    return null
  }
  switch (lower) {
    case 'j':
      return 'next'
    case 'k':
      return 'previous'
    case 'c':
      return 'confirm'
    case 'Enter':
      return 'confirm'
    case 'x':
      return 'reject'
    case 'Delete':
      return 'reject'
    case 'u':
      return 'restore'
    case 't':
      return 'tag'
    case '1':
      return 'classify_door'
    case '2':
      return 'classify_window'
    case '3':
      return 'classify_opening'
    case 'f':
      return 'find_similar'
    case 'm':
      return 'mark_region'
    case 'Escape':
      return 'cancel'
    default:
      return null
  }
}

export const REVIEW_SHORTCUTS: { keys: string; label: string }[] = [
  { keys: 'J / K', label: 'Next / previous item' },
  { keys: 'C / Enter', label: 'Confirm occurrence' },
  { keys: 'X / Delete', label: 'Reject occurrence (asks for a reason)' },
  { keys: 'U', label: 'Restore the last rejected occurrence' },
  { keys: 'T', label: 'Edit tag' },
  { keys: '1 / 2 / 3', label: 'Reclassify as door / window / opening' },
  { keys: 'F', label: 'Find similar' },
  { keys: 'M', label: 'Mark region reviewed' },
  { keys: 'Ctrl+Z / Ctrl+Shift+Z', label: 'Undo / redo' },
  { keys: 'Esc', label: 'Cancel a prompt, or close Review' },
]

export type ReclassifyCategory = 'door' | 'window' | 'opening'

export const RECLASSIFY_CATEGORIES: { category: ReclassifyCategory; label: string; key: string }[] = [
  { category: 'door', label: 'Door', key: '1' },
  { category: 'window', label: 'Window', key: '2' },
  { category: 'opening', label: 'Opening', key: '3' },
]

export const REVIEW_CATEGORY_LABELS: Record<string, string> = {
  door: 'Door',
  window: 'Window',
  opening: 'Unclassified opening',
}

export function reviewCategoryLabel(category: string | null | undefined): string {
  if (!category) return 'Unknown'
  return REVIEW_CATEGORY_LABELS[category] ?? category
}

/** Entity type ID used to reclassify an occurrence into `category`. */
export function reclassifyTarget(
  entityTypes: readonly { id: string; category: string }[] | null | undefined,
  category: ReclassifyCategory,
): string | null {
  if (!entityTypes) return null
  return entityTypes.find((row) => row.category === category)?.id ?? null
}
