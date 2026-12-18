/**
 * Pure helpers for the Analyse Drawings panel: labels, counts, filters,
 * progress and run-configuration building. No React or network calls.
 */
import type {
  AnalysisBillImpact,
  AnalysisCategory,
  AnalysisChange,
  AnalysisChangeKind,
  AnalysisChangeStatus,
  AnalysisOptions,
  AnalysisProgress,
  AnalysisRegion,
  AnalysisRegionOption,
  AnalysisRun,
  AnalysisRunInput,
  AnalysisRunStatus,
  AnalysisSheetOption,
} from '../api/types'

export const CHANGE_KINDS: AnalysisChangeKind[] = [
  'new',
  'unchanged',
  'suppressed_rejected',
  'kept_manual',
  'class_change',
  'missing',
]

export const CHANGE_KIND_LABELS: Record<AnalysisChangeKind, string> = {
  new: 'New',
  unchanged: 'Unchanged',
  suppressed_rejected: 'Previously rejected',
  kept_manual: 'Kept manual',
  class_change: 'Class change',
  missing: 'Missing',
}

export const CHANGE_KIND_DESCRIPTIONS: Record<AnalysisChangeKind, string> = {
  new: 'No matching occurrence yet. Applying creates a new occurrence.',
  unchanged: 'Matches an existing occurrence of the same category. Applying only refreshes its evidence.',
  suppressed_rejected: 'Matches a rejected occurrence and is never re-proposed.',
  kept_manual: 'Matches a manual or verified occurrence. Informational only.',
  class_change: 'Matches an occurrence of another category. Applying reclassifies it; never automatic.',
  missing: 'An unverified detected occurrence from a previous run that this run did not find. Applying rejects it.',
}

export const CHANGE_STATUS_LABELS: Record<AnalysisChangeStatus, string> = {
  proposed: 'Proposed',
  applied: 'Applied',
  dismissed: 'Dismissed',
}

export const RUN_STATUS_LABELS: Record<AnalysisRunStatus, string> = {
  queued: 'Queued',
  running: 'Running',
  awaiting_review: 'Awaiting review',
  completed: 'Completed',
  failed: 'Failed',
  cancelled: 'Cancelled',
  partial: 'Partial',
}

export const REGION_STATUS_LABELS: Record<string, string> = {
  unreviewed: 'Unreviewed',
  reviewed: 'Reviewed',
  no_entities: 'No entities',
}

export const CATEGORY_LABELS: Record<string, string> = {
  door: 'Door',
  window: 'Window',
  opening: 'Unclassified opening',
}

/** Kinds that change occurrences or the bill when applied. */
export const ACTIONABLE_KINDS: AnalysisChangeKind[] = ['new', 'class_change', 'missing']
/** The default recommended set: add what is new and reject what went missing. */
export const RECOMMENDED_KINDS: AnalysisChangeKind[] = ['new', 'missing']

export function runIsActive(status: AnalysisRunStatus | string | undefined | null): boolean {
  return status === 'queued' || status === 'running'
}

export function runIsTerminal(status: AnalysisRunStatus | string | undefined | null): boolean {
  return Boolean(status) && !runIsActive(status)
}

/** Progress as an integer 0..100, based on sheets completed. */
export function progressPercent(progress?: Partial<AnalysisProgress> | null): number {
  const total = Number(progress?.sheets_total ?? 0)
  const done = Number(progress?.sheets_done ?? 0)
  if (!Number.isFinite(total) || total <= 0) return 0
  const fraction = Math.min(1, Math.max(0, (Number.isFinite(done) ? done : 0) / total))
  return Math.round(fraction * 100)
}

export function emptyKindCounts(): Record<AnalysisChangeKind, number> {
  return { new: 0, unchanged: 0, suppressed_rejected: 0, kept_manual: 0, class_change: 0, missing: 0 }
}

export function countChangesByKind(changes: AnalysisChange[]): Record<AnalysisChangeKind, number> {
  const counts = emptyKindCounts()
  for (const change of changes) {
    if (change.kind in counts) counts[change.kind] += 1
  }
  return counts
}

export function countChangesByCategory(changes: AnalysisChange[]): Record<string, number> {
  const counts: Record<string, number> = { door: 0, window: 0, opening: 0 }
  for (const change of changes) {
    const key = change.category || 'opening'
    counts[key] = (counts[key] ?? 0) + 1
  }
  return counts
}

export function countChangesByStatus(changes: AnalysisChange[]): Record<AnalysisChangeStatus, number> {
  const counts: Record<AnalysisChangeStatus, number> = { proposed: 0, applied: 0, dismissed: 0 }
  for (const change of changes) {
    if (change.status in counts) counts[change.status] += 1
  }
  return counts
}

/**
 * Counts by kind for a run: the server summary is authoritative (it covers
 * every change, including ones not yet fetched), falling back to the loaded
 * changes while a run is still in progress.
 */
/** True when the server summary accounts for every change row we loaded. */
function summaryCoversChanges(
  server: Record<string, unknown>,
  changes: AnalysisChange[],
  keys?: readonly string[],
): boolean {
  if (changes.length === 0) return true
  const fields = keys ?? Object.keys(server)
  let total = 0
  for (const key of fields) {
    const value = server[key]
    if (typeof value === 'number' && Number.isFinite(value)) total += value
  }
  // A cancelled run can keep change rows written by an in-flight advance
  // without its summary being refreshed; in that case count the rows we have.
  return total >= changes.length
}

export function runKindCounts(run: AnalysisRun | null | undefined): Record<AnalysisChangeKind, number> {
  const changes = run?.changes ?? []
  const computed = countChangesByKind(changes)
  const server = run?.summary?.by_kind ?? {}
  if (!summaryCoversChanges(server, changes, CHANGE_KINDS)) return computed
  for (const kind of CHANGE_KINDS) {
    const value = server[kind]
    if (typeof value === 'number' && Number.isFinite(value)) computed[kind] = value
  }
  return computed
}

export function runCategoryCounts(run: AnalysisRun | null | undefined): Record<string, number> {
  const changes = run?.changes ?? []
  const computed = countChangesByCategory(changes)
  const server = run?.summary?.by_category ?? {}
  if (!summaryCoversChanges(server, changes)) return computed
  for (const key of new Set([...Object.keys(computed), ...Object.keys(server)])) {
    const value = server[key]
    if (typeof value === 'number' && Number.isFinite(value)) computed[key] = value
  }
  return computed
}

export interface ChangeFilters {
  kind?: string
  status?: string
  sheetId?: string
}

/** Filter changes for the results list; `'all'` or an empty value means any. */
export function filterChanges(changes: AnalysisChange[], filters: ChangeFilters): AnalysisChange[] {
  return changes.filter((change) => {
    if (filters.kind && filters.kind !== 'all' && change.kind !== filters.kind) return false
    if (filters.status && filters.status !== 'all' && change.status !== filters.status) return false
    if (filters.sheetId && filters.sheetId !== 'all' && change.sheet_id !== filters.sheetId) return false
    return true
  })
}

/** Group changes in the configured sheet order, then kind order, then score. */
export function sortChanges(changes: AnalysisChange[], sheetOrder: string[] = []): AnalysisChange[] {
  const sheetRank = new Map(sheetOrder.map((id, index) => [id, index]))
  const kindRank = new Map(CHANGE_KINDS.map((kind, index) => [kind, index]))
  return [...changes].sort((a, b) => {
    const sheet = (sheetRank.get(a.sheet_id) ?? 999) - (sheetRank.get(b.sheet_id) ?? 999)
    if (sheet !== 0) return sheet
    const kind = (kindRank.get(a.kind) ?? 99) - (kindRank.get(b.kind) ?? 99)
    if (kind !== 0) return kind
    const scoreA = a.score ?? -1
    const scoreB = b.score ?? -1
    if (scoreA !== scoreB) return scoreB - scoreA
    return a.id.localeCompare(b.id)
  })
}

/** Proposed changes that the default recommended apply would act on (new + missing). */
export function recommendedChangeIds(changes: AnalysisChange[]): string[] {
  return changes
    .filter((change) => change.status === 'proposed' && RECOMMENDED_KINDS.includes(change.kind))
    .map((change) => change.id)
}

/** Every proposed change, for "apply all". */
export function proposedChangeIds(changes: AnalysisChange[]): string[] {
  return changes.filter((change) => change.status === 'proposed').map((change) => change.id)
}

export function formatScore(score: number | null | undefined): string {
  if (score === null || score === undefined || !Number.isFinite(score)) return '—'
  return score.toFixed(2)
}

export function formatBbox(bbox: number[] | null | undefined): string {
  if (!bbox || bbox.length !== 4 || bbox.some((value) => !Number.isFinite(value))) return '—'
  return bbox.map((value) => value.toFixed(3)).join(', ')
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '—'
  if (seconds < 0.05) return '<0.1 s'
  return `${seconds.toFixed(1)} s`
}

/** Human-readable lines describing the bill impact of an apply. */
export function billImpactLines(impact: AnalysisBillImpact | null | undefined): string[] {
  if (!impact) return []
  if (!impact.generated) return [impact.reason || 'The bill was not regenerated.']
  const lines: string[] = []
  const add = (count: number | undefined, singular: string, plural: string) => {
    if (count && count > 0) lines.push(`${count} ${count === 1 ? singular : plural}`)
  }
  add(impact.created_items, 'bill row created', 'bill rows created')
  add(impact.updated_items, 'bill row updated', 'bill rows updated')
  add(impact.removed_items, 'empty bill row removed', 'empty bill rows removed')
  add(impact.assigned, 'occurrence placed on the bill', 'occurrences placed on the bill')
  add(impact.conflicts, 'conflicting specification flagged', 'conflicting specifications flagged')
  if (!lines.length) {
    return ['No bill rows needed creating, regrouping or removing. Linked quantities follow the applied changes.']
  }
  return lines
}

export function regionStatusCounts(regions: AnalysisRegion[]): {
  total: number
  reviewed: number
  unreviewed: number
  noEntities: number
} {
  let reviewed = 0
  let unreviewed = 0
  let noEntities = 0
  for (const region of regions) {
    if (region.status === 'reviewed') reviewed += 1
    else if (region.status === 'no_entities') noEntities += 1
    else unreviewed += 1
  }
  return { total: regions.length, reviewed, unreviewed, noEntities }
}

// ---------------------------------------------------------------------------
// Setup: selection, plan regions and run configuration
// ---------------------------------------------------------------------------
export interface AnalysisCustomRegion {
  id: string
  bbox: number[]
}

export interface AnalysisSetup {
  sheetIds: string[]
  /** Default region ids switched off, per sheet. */
  excludedRegionIds: Record<string, string[]>
  /** User-drawn regions, per sheet. */
  customRegions: Record<string, AnalysisCustomRegion[]>
  categories: AnalysisCategory[]
  detectors: string[]
  minScore: number
  aiAssisted: boolean
  autoApply: boolean
  generateBoq: boolean
}

/** Sensible starting selection: every sheet that counts toward quantities. */
export function defaultSetup(options: AnalysisOptions): AnalysisSetup {
  const counting = options.sheets.filter((sheet) => sheet.counts_toward_quantities !== false)
  const chosen = counting.length ? counting : options.sheets
  return {
    sheetIds: chosen.map((sheet) => sheet.id),
    excludedRegionIds: {},
    customRegions: {},
    categories: [...options.categories],
    detectors: [...options.default_detectors],
    minScore: options.min_score_default,
    aiAssisted: false,
    // Day 6 (D2): a first analysis stops at review in the UI. Real drawings
    // produced dozens of false or split detections; applying them unseen
    // linked them to bill rows. The QS can still opt in per run.
    autoApply: false,
    generateBoq: options.generate_boq_default,
  }
}

export interface SheetRegionState {
  /** Detected/eligible plan regions with their on/off state. */
  defaults: { region: AnalysisRegionOption; enabled: boolean }[]
  custom: AnalysisCustomRegion[]
  /** Boxes that will be sent to the server for this sheet. */
  boxes: number[][]
  enabledCount: number
  allDefaultEnabled: boolean
}

/** Sheets whose plan regions the server is still finding. */
export function pendingRegionSheets(options: Pick<AnalysisOptions, 'sheets'> | null | undefined): number {
  return (options?.sheets ?? []).filter((sheet) => sheet.regions_pending).length
}

export function sheetRegionState(
  sheet: Pick<AnalysisSheetOption, 'id' | 'regions'>,
  setup: Pick<AnalysisSetup, 'excludedRegionIds' | 'customRegions'>,
): SheetRegionState {
  const excluded = new Set(setup.excludedRegionIds[sheet.id] ?? [])
  const defaults = (sheet.regions ?? []).map((region) => ({
    region,
    enabled: !excluded.has(region.region_id),
  }))
  const custom = setup.customRegions[sheet.id] ?? []
  const boxes = [
    ...defaults.filter((row) => row.enabled).map((row) => row.region.bbox),
    ...custom.map((row) => row.bbox),
  ]
  return {
    defaults,
    custom,
    boxes,
    enabledCount: boxes.length,
    allDefaultEnabled: defaults.every((row) => row.enabled),
  }
}

export interface RunInputValidation {
  input: AnalysisRunInput | null
  errors: string[]
  /** Selected sheets that currently have no plan region selected. */
  missingRegions: string[]
}

/**
 * Turn the setup form into the POST /analysis/runs body, validating the
 * choices the backend would otherwise reject (or silently treat as auto).
 */
export function buildRunInput(options: AnalysisOptions, setup: AnalysisSetup): RunInputValidation {
  const errors: string[] = []
  const selectedSheets = options.sheets.filter((sheet) => setup.sheetIds.includes(sheet.id))
  if (!selectedSheets.length) errors.push('Select at least one sheet to analyse.')
  if (!setup.categories.length) errors.push('Select at least one category (door or window).')
  const detectors = setup.detectors.filter((key) => key !== 'F' && key !== 'G')
  if (!detectors.length) errors.push('Select at least one detector.')

  const regions: Record<string, number[][]> = {}
  const missingRegions: string[] = []
  for (const sheet of selectedSheets) {
    const state = sheetRegionState(sheet, setup)
    if (!state.boxes.length) {
      // Regions still being found: the server detects them when the run starts.
      if (sheet.regions_pending) continue
      missingRegions.push(sheet.display_name)
      continue
    }
    // All detected regions enabled and no custom boxes: let the server detect automatically.
    if (!state.allDefaultEnabled || state.custom.length) regions[sheet.id] = state.boxes
  }
  if (missingRegions.length) {
    errors.push(
      `Select at least one plan region for ${missingRegions.join(', ')} (or uncheck the sheet).`,
    )
  }
  if (errors.length) return { input: null, errors, missingRegions }

  const input: AnalysisRunInput = {
    sheet_ids: selectedSheets.map((sheet) => sheet.id),
    categories: [...setup.categories],
    detectors,
    min_score: Math.min(1, Math.max(0, setup.minScore)),
    ai_assisted: Boolean(setup.aiAssisted && options.ai.available),
    auto_apply: setup.autoApply,
    generate_boq: setup.generateBoq,
  }
  if (Object.keys(regions).length) input.regions = regions
  return { input, errors, missingRegions }
}

/** Normalised, ordered region boxes shown on the region thumbnail. */
export function overlayRegions(sheet: AnalysisSheetOption, setup: AnalysisSetup) {
  const state = sheetRegionState(sheet, setup)
  return [
    ...state.defaults.map((row, index) => ({
      key: row.region.region_id || `default-${index}`,
      bbox: row.region.bbox,
      kind: 'default' as const,
      enabled: row.enabled,
      label: `R${index + 1}`,
    })),
    ...state.custom.map((row, index) => ({
      key: row.id,
      bbox: row.bbox,
      kind: 'custom' as const,
      enabled: true,
      label: `C${index + 1}`,
    })),
  ]
}

/** Clamp a dragged box to the page and normalise corner order; null when too small. */
export function normaliseRegionBox(
  a: [number, number],
  b: [number, number],
  minSize = 0.01,
): number[] | null {
  const clamp = (value: number) => Math.min(1, Math.max(0, Number.isFinite(value) ? value : 0))
  const x0 = clamp(Math.min(a[0], b[0]))
  const y0 = clamp(Math.min(a[1], b[1]))
  const x1 = clamp(Math.max(a[0], b[0]))
  const y1 = clamp(Math.max(a[1], b[1]))
  if (x1 - x0 < minSize || y1 - y0 < minSize) return null
  return [x0, y0, x1, y1].map((value) => Math.round(value * 1e6) / 1e6)
}
