import type { DecisionPlan, SearchScope, SimilarityMatch } from '../api/types'

export type ReviewFilter = 'proposed' | 'accepted' | 'rejected' | 'all'
export type BoxHandle = 'nw' | 'ne' | 'sw' | 'se' | 'move'

/** Smallest symbol boundary the editor allows (normalised page units). */
export const MIN_BOX = 0.004

export interface VisibleOptions {
  threshold: number
  filter: ReviewFilter
  hideConfirmed: boolean
  sheetId?: string | null
}

/**
 * Matches shown in the gallery. The threshold is a display filter only: the
 * server stores every candidate above a low floor, so moving the slider never
 * reruns the search. Decided matches stay visible under their own filters
 * whatever their score.
 */
export function visibleMatches(matches: SimilarityMatch[], options: VisibleOptions): SimilarityMatch[] {
  return matches.filter((match) => {
    if (options.sheetId && match.sheet_id !== options.sheetId) return false
    if (options.filter === 'proposed') {
      if (match.status !== 'proposed') return false
      if (options.hideConfirmed && match.kind === 'confirmed') return false
      return match.score >= options.threshold
    }
    if (options.filter === 'accepted') return match.status === 'accepted'
    if (options.filter === 'rejected') return match.status === 'rejected'
    if (options.hideConfirmed && match.kind === 'confirmed' && match.status === 'proposed') return false
    return match.status !== 'proposed' || match.score >= options.threshold
  })
}

export function reviewCounts(matches: SimilarityMatch[], threshold: number, hideConfirmed: boolean) {
  let proposed = 0
  let below = 0
  let accepted = 0
  let rejected = 0
  let confirmed = 0
  for (const match of matches) {
    if (match.status === 'accepted') accepted += 1
    else if (match.status === 'rejected') rejected += 1
    else if (match.kind === 'confirmed') {
      confirmed += 1
      if (!hideConfirmed && match.score >= threshold) proposed += 1
    } else if (match.score >= threshold) proposed += 1
    else below += 1
  }
  return { proposed, below, accepted, rejected, confirmed, total: matches.length }
}

/** Sheet order of the search first, then score, so review walks one sheet at a time. */
export function sortMatches(matches: SimilarityMatch[], by: 'score' | 'sheet', sheetOrder: string[] = []): SimilarityMatch[] {
  const rank = new Map(sheetOrder.map((id, index) => [id, index]))
  return [...matches].sort((a, b) => {
    if (by === 'sheet') {
      const sheet = (rank.get(a.sheet_id) ?? 999) - (rank.get(b.sheet_id) ?? 999)
      if (sheet !== 0) return sheet
    }
    return b.score - a.score || a.id.localeCompare(b.id)
  })
}

export function clamp01(value: number): number {
  return Math.min(1, Math.max(0, value))
}

export function normaliseBox(a: [number, number], b: [number, number]): number[] {
  return [
    clamp01(Math.min(a[0], b[0])),
    clamp01(Math.min(a[1], b[1])),
    clamp01(Math.max(a[0], b[0])),
    clamp01(Math.max(a[1], b[1])),
  ]
}

/**
 * Drag one handle of a boundary (or move it) to a page point. Coordinates are
 * normalised with y up, so "north" is the larger y. The box never inverts or
 * shrinks below ``MIN_BOX`` and never leaves the page.
 */
export function adjustBox(box: number[], handle: BoxHandle, point: [number, number], origin?: [number, number]): number[] {
  let [x0, y0, x1, y1] = box
  if (handle === 'move') {
    const start = origin ?? point
    let dx = point[0] - start[0]
    let dy = point[1] - start[1]
    dx = Math.min(1 - x1, Math.max(-x0, dx))
    dy = Math.min(1 - y1, Math.max(-y0, dy))
    return [x0 + dx, y0 + dy, x1 + dx, y1 + dy]
  }
  const [px, py] = [clamp01(point[0]), clamp01(point[1])]
  if (handle === 'nw' || handle === 'sw') x0 = Math.min(px, x1 - MIN_BOX)
  if (handle === 'ne' || handle === 'se') x1 = Math.max(px, x0 + MIN_BOX)
  if (handle === 'nw' || handle === 'ne') y1 = Math.max(py, y0 + MIN_BOX)
  if (handle === 'sw' || handle === 'se') y0 = Math.min(py, y1 - MIN_BOX)
  return [clamp01(x0), clamp01(y0), clamp01(x1), clamp01(y1)]
}

/** Keyboard nudge: arrows move the box; with ``grow`` they move the north-east corner. */
export function nudgeBox(box: number[], dx: number, dy: number, grow = false): number[] {
  if (grow) {
    return adjustBox(box, 'ne', [box[2] + dx, box[3] + dy])
  }
  return adjustBox(box, 'move', [dx, dy], [0, 0])
}

export function boxValid(box: number[] | null | undefined): box is number[] {
  return Boolean(box) && box!.length === 4 && box![2] - box![0] >= MIN_BOX && box![3] - box![1] >= MIN_BOX
}

/** Gallery keyboard navigation over a grid of ``columns`` cards. */
export function nextIndex(current: number, key: string, length: number, columns: number): number {
  if (length <= 0) return -1
  const index = current < 0 ? 0 : current
  const step: Record<string, number> = {
    ArrowRight: 1,
    ArrowLeft: -1,
    ArrowDown: Math.max(1, columns),
    ArrowUp: -Math.max(1, columns),
    Home: -index,
    End: length - 1 - index,
  }
  if (!(key in step)) return index
  return Math.min(length - 1, Math.max(0, index + step[key]))
}

export function formatScore(score: number): string {
  return `${Math.round(score * 100)}%`
}

export function signed(value: number): string {
  return value > 0 ? `+${value}` : `${value}`
}

export function signedMoney(value: string | null, currency: string): string | null {
  if (value === null) return null
  const number = Number(value)
  const formatted = Math.abs(number).toLocaleString('en-GB', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  return `${number < 0 ? '−' : number > 0 ? '+' : ''}${currency} ${formatted}`
}

export const SCOPE_LABELS: Record<SearchScope, string> = {
  region: 'Drawing region',
  sheet: 'This sheet',
  floor: 'Floor',
  drawings: 'Selected drawings',
  project: 'Entire project',
}

export const COMPONENT_LABELS: Record<string, string> = {
  contour: 'Contour',
  raster: 'Raster',
  vector: 'Vector',
  arrangement: 'Arrangement',
  keypoints: 'Keypoints',
  text: 'Tag text',
}

export const FLAG_LABELS: Record<string, string> = {
  same_tag: 'Same tag nearby',
  different_tag: 'Different type tag nearby',
  resembles_rejected: 'Resembles a rejected example',
}

export function kindLabel(match: SimilarityMatch): string {
  switch (match.kind) {
    case 'existing':
      return 'Existing occurrence'
    case 'confirmed':
      return 'Already confirmed'
    case 'previously_rejected':
      return 'Rejected before'
    case 'example':
      return 'Template example'
    default:
      return 'New'
  }
}

export function transformLabel(match: SimilarityMatch): string {
  const parts = []
  if (match.rotation) parts.push(`${Math.round(match.rotation)}°`)
  if (match.mirrored) parts.push('mirrored')
  if (Math.abs(match.scale - 1) > 0.001) parts.push(`×${match.scale.toFixed(2)}`)
  return parts.join(' · ')
}

/** One-line plain summary of what a bulk decision will do. */
export function planSentence(plan: DecisionPlan): string {
  const s = plan.summary
  const parts: string[] = []
  if (s.new_occurrences) parts.push(`${s.new_occurrences} new occurrence${s.new_occurrences === 1 ? '' : 's'}`)
  if (s.existing_confirmed) parts.push(`${s.existing_confirmed} existing confirmed`)
  if (s.reclassified) parts.push(`${s.reclassified} reclassified`)
  if (s.duplicates_collapsed) parts.push(`${s.duplicates_collapsed} duplicate${s.duplicates_collapsed === 1 ? '' : 's'} merged`)
  if (s.rejected) parts.push(`${s.rejected} rejected`)
  if (s.reset) parts.push(`${s.reset} reopened`)
  if (s.occurrences_removed) parts.push(`${s.occurrences_removed} occurrence${s.occurrences_removed === 1 ? '' : 's'} removed`)
  if (s.skipped) parts.push(`${s.skipped} unchanged`)
  return parts.length ? parts.join(' · ') : 'No change'
}
