/**
 * Pure helpers for the Day 3 takeoff workspace: bill row summaries, item
 * breakdown navigation, entity attribute editing, evidence display and
 * occurrence splitting. Nothing here talks to the server.
 */
import type {
  BOQItem,
  BreakdownDrawingRow,
  BreakdownOccurrence,
  Entity,
  EntityAttribute,
  EntityPatch,
  ItemBreakdown,
  ItemReferenceSummary,
} from '../api/types'

// ---------------------------------------------------------------------------
// Flags and labels
// ---------------------------------------------------------------------------
export const FLAG_LABELS: Record<string, string> = {
  conflicting_specification: 'Conflicting spec',
  empty: 'Empty row',
  contains_unverified: 'Contains unverified',
}

export const FLAG_TITLES: Record<string, string> = {
  conflicting_specification: 'Occurrences share a tag but not one confirmed specification',
  empty: 'This row has no counting occurrences, adjustment, override or rate',
  contains_unverified: 'At least one counting occurrence is still unverified',
}

export function flagLabel(flag: string): string {
  return FLAG_LABELS[flag] ?? flag.replace(/_/g, ' ')
}

export function flagTitle(flag: string): string {
  return FLAG_TITLES[flag] ?? ''
}

export function originLabel(origin: string): string {
  return origin === 'generated' ? 'Generated' : 'Manual'
}

export function descriptionOwnershipLabel(source: string): string {
  return source === 'generated' ? 'Generated description' : 'Edited by user'
}

/** True only when a user has overridden a generated description. */
export function descriptionIsUserOverride(origin: string, source: string): boolean {
  return origin === 'generated' && source === 'user'
}

/** Short context line for a bill row's description ownership. */
export function descriptionContext(origin: string, source: string): string {
  if (origin === 'generated') {
    return source === 'generated'
      ? 'Generated row · generated description'
      : 'Generated row · description edited by user'
  }
  return source === 'generated' ? 'Manual row · generated description' : 'Manual row'
}

export function assignmentLabel(value: string): string {
  if (value === 'auto') return 'Auto'
  if (value === 'manual') return 'Manual'
  return 'Unassigned'
}

export function titleCase(value: string): string {
  const trimmed = value.trim()
  if (!trimmed) return ''
  return trimmed.charAt(0).toUpperCase() + trimmed.slice(1)
}

// ---------------------------------------------------------------------------
// Quantities
// ---------------------------------------------------------------------------
/** Compact confirmed/pending text for a bill row, e.g. "8 confirmed · 2 pending". */
export function quantityChipText(confirmed: number, pending: number): string {
  if (confirmed > 0 && pending > 0) return `${confirmed} confirmed · ${pending} pending`
  if (pending > 0) return `${pending} pending`
  if (confirmed > 0) return `${confirmed} confirmed`
  return ''
}

/** Short pending chip, or null when every counting occurrence is confirmed. */
export function pendingChip(pending: number): string | null {
  return pending > 0 ? `${pending} pending` : null
}

// ---------------------------------------------------------------------------
// References shown in a bill row
// ---------------------------------------------------------------------------
export interface RefSummary {
  shown: string[]
  extra: number
  all: string[]
}

export function compactRefs(values: (string | null | undefined)[], max = 2): RefSummary {
  const all = Array.from(
    new Set(
      values
        .map((value) => (value ?? '').trim())
        .filter((value) => value.length > 0),
    ),
  )
  return { shown: all.slice(0, max), extra: Math.max(0, all.length - max), all }
}

export function drawingReferences(
  breakdown: Pick<ItemBreakdown, 'by_drawing'> | undefined,
  max = 2,
): RefSummary {
  if (!breakdown) return { shown: [], extra: 0, all: [] }
  return compactRefs(
    breakdown.by_drawing.map((row) => row.sheet_label || row.sheet_number || row.drawing || row.sheet),
    max,
  )
}

export function drawingReferenceTitle(breakdown: Pick<ItemBreakdown, 'by_drawing'> | undefined): string {
  if (!breakdown || breakdown.by_drawing.length === 0) return ''
  return breakdown.by_drawing
    .map(
      (row) =>
        `${row.drawing || row.sheet} · ${row.sheet_label || row.sheet_number}${row.floor ? ` · ${row.floor}` : ''}${
          row.counts_toward_quantities ? '' : ' (excluded from quantities)'
        }`,
    )
    .join('\n')
}

export function gridReferences(
  breakdown: Pick<ItemBreakdown, 'grid_locations'> | undefined,
  summary: ItemReferenceSummary | undefined,
  max = 2,
): RefSummary {
  if (breakdown && breakdown.grid_locations.length > 0) {
    return compactRefs(
      breakdown.grid_locations.map((row) => row.text),
      max,
    )
  }
  return compactRefs(summary?.texts ?? [], max)
}

/** The sheet that holds the occurrences behind a grid-location text. */
export function gridLocationSheet(
  breakdown: Pick<ItemBreakdown, 'occurrences' | 'by_drawing'>,
  text: string,
): string | null {
  const match = breakdown.occurrences.find((row) => row.grid_reference === text && row.sheet_id)
  return match?.sheet_id ?? breakdown.by_drawing[0]?.sheet_id ?? null
}

// ---------------------------------------------------------------------------
// Breakdown navigation
// ---------------------------------------------------------------------------
export function contributingSheetRows(
  breakdown: Pick<ItemBreakdown, 'by_drawing'> | undefined,
): BreakdownDrawingRow[] {
  return (breakdown?.by_drawing ?? []).filter((row) => row.total > 0)
}

/** First sheet a row's occurrences actually count on (prefers counting sheets). */
export function firstContributingSheet(
  breakdown: Pick<ItemBreakdown, 'by_drawing'> | undefined,
): BreakdownDrawingRow | null {
  const rows = contributingSheetRows(breakdown)
  return rows.find((row) => row.counts_toward_quantities) ?? rows[0] ?? null
}

/**
 * The sheet to open when a bill row is selected, or null when the current
 * sheet already holds a contributing occurrence (or the row has none).
 */
export function rowNavigationTarget(
  breakdown: Pick<ItemBreakdown, 'by_drawing'> | undefined,
  currentSheetId: string | null,
): string | null {
  if (!breakdown) return null
  const rows = contributingSheetRows(breakdown)
  if (rows.length === 0) return null
  if (currentSheetId && rows.some((row) => row.sheet_id === currentSheetId)) return null
  return firstContributingSheet(breakdown)?.sheet_id ?? null
}

export interface SheetNavigation {
  index: number
  total: number
  prev: BreakdownDrawingRow | null
  next: BreakdownDrawingRow | null
}

/** Previous/next contributing sheet relative to the open sheet. */
export function sheetNavigation(
  breakdown: Pick<ItemBreakdown, 'by_drawing'> | undefined,
  currentSheetId: string | null,
): SheetNavigation {
  const rows = contributingSheetRows(breakdown)
  const index = currentSheetId ? rows.findIndex((row) => row.sheet_id === currentSheetId) : -1
  const prev = index > 0 ? rows[index - 1] : null
  const next = index < 0 ? (rows[0] ?? null) : index < rows.length - 1 ? rows[index + 1] : null
  return { index, total: rows.length, prev, next }
}

/** Bounding box that frames an occurrence when navigating to it from the bill. */
export function occurrenceFocusBox(
  occ: Pick<BreakdownOccurrence, 'bbox' | 'x' | 'y'>,
): number[] | null {
  if (
    Array.isArray(occ.bbox) &&
    occ.bbox.length === 4 &&
    occ.bbox[2] > occ.bbox[0] &&
    occ.bbox[3] > occ.bbox[1]
  ) {
    return occ.bbox
  }
  if (occ.x === null || occ.x === undefined || occ.y === null || occ.y === undefined) return null
  const pad = 0.02
  return [
    clampUnit(occ.x - pad),
    clampUnit(occ.y - pad),
    clampUnit(occ.x + pad),
    clampUnit(occ.y + pad),
  ]
}

// ---------------------------------------------------------------------------
// Entity attributes
// ---------------------------------------------------------------------------
export interface KnownAttributeDefinition {
  name: string
  label: string
  placeholder: string
}

export const KNOWN_ATTRIBUTES: KnownAttributeDefinition[] = [
  { name: 'material', label: 'Material', placeholder: 'e.g. timber' },
  { name: 'width_mm', label: 'Width (mm)', placeholder: 'e.g. 900' },
  { name: 'height_mm', label: 'Height (mm)', placeholder: 'e.g. 2100' },
  { name: 'finish', label: 'Finish', placeholder: 'e.g. painted' },
  { name: 'fire_rating', label: 'Fire rating', placeholder: 'e.g. FD30' },
]

export const KNOWN_ATTRIBUTE_NAMES: string[] = KNOWN_ATTRIBUTES.map((row) => row.name)

export function attributeLabel(name: string): string {
  return KNOWN_ATTRIBUTES.find((row) => row.name === name)?.label ?? name.replace(/_/g, ' ')
}

export interface AttributeRow {
  name: string
  label: string
  placeholder: string
  attribute: EntityAttribute | null
}

export function knownAttributeRows(
  attributes: Record<string, EntityAttribute> | undefined,
): AttributeRow[] {
  const map = attributes ?? {}
  return KNOWN_ATTRIBUTES.map((row) => ({
    name: row.name,
    label: row.label,
    placeholder: row.placeholder,
    attribute: map[row.name] ?? null,
  }))
}

export function unknownAttributeRows(
  attributes: Record<string, EntityAttribute> | undefined,
): { name: string; label: string; attribute: EntityAttribute }[] {
  const map = attributes ?? {}
  return Object.entries(map)
    .filter(([name]) => !KNOWN_ATTRIBUTE_NAMES.includes(name))
    .map(([name, attribute]) => ({ name, label: attributeLabel(name), attribute }))
}

/**
 * Set or clear one attribute, preserving every unknown key verbatim.
 * A blank value removes the attribute; confirmed requires a non-blank value.
 */
export function setAttribute(
  attributes: Record<string, EntityAttribute> | undefined,
  name: string,
  value: string,
  confirmed: boolean,
  source: EntityAttribute['source'] = 'user',
): Record<string, EntityAttribute> {
  const next: Record<string, EntityAttribute> = { ...(attributes ?? {}) }
  const trimmed = value.trim()
  if (trimmed === '') {
    delete next[name]
    return next
  }
  const existing = next[name]
  next[name] = {
    ...(existing ?? {}),
    value: trimmed,
    confirmed: Boolean(confirmed),
    source,
  }
  return next
}

/** Compact "material=timber, width_mm=900" text for confirmed attributes only. */
export function confirmedAttributesText(
  attributes: Record<string, EntityAttribute> | undefined,
): string {
  const map = attributes ?? {}
  return Object.entries(map)
    .filter(([, attribute]) => attribute.confirmed && attribute.value.trim() !== '')
    .map(([name, attribute]) => `${name}=${attribute.value}`)
    .join(', ')
}

// ---------------------------------------------------------------------------
// Moving and splitting occurrences
// ---------------------------------------------------------------------------
function round6(value: number): number {
  return Math.round(value * 1_000_000) / 1_000_000
}

export function clampUnit(value: number): number {
  return Math.min(1, Math.max(0, round6(value)))
}

/** Arrow-key deltas in stored PDF coordinates (y up): ArrowUp increases y. */
export const MARKER_ARROWS: Record<string, [number, number]> = {
  ArrowLeft: [-1, 0],
  ArrowRight: [1, 0],
  ArrowUp: [0, 1],
  ArrowDown: [0, -1],
}

export function nudgePoint(
  x: number,
  y: number,
  dx: number,
  dy: number,
): { x: number; y: number } {
  return { x: clampUnit(x + dx), y: clampUnit(y + dy) }
}

/** Translate a normalised box by a marker delta, clamping to the page. */
export function translateBox(box: number[], dx: number, dy: number): number[] | null {
  if (!Array.isArray(box) || box.length !== 4) return null
  const [x0, y0, x1, y1] = box.map(Number)
  if (![x0, y0, x1, y1].every(Number.isFinite)) return null
  const moved = [clampUnit(x0 + dx), clampUnit(y0 + dy), clampUnit(x1 + dx), clampUnit(y1 + dy)]
  return moved[2] > moved[0] && moved[3] > moved[1] ? moved : null
}

/**
 * Patch for moving a marker: the point moves and any stored bounding box is
 * translated by the same delta so marker and symbol geometry never drift apart.
 */
export function movedEntityPatch(
  entity: Pick<Entity, 'bbox' | 'x' | 'y'> | null | undefined,
  point: { x: number; y: number },
): EntityPatch {
  const patch: EntityPatch = { x: point.x, y: point.y }
  if (
    entity &&
    entity.x !== null &&
    entity.y !== null &&
    entity.x !== undefined &&
    entity.y !== undefined &&
    Array.isArray(entity.bbox) &&
    entity.bbox.length === 4
  ) {
    const bbox = translateBox(entity.bbox, point.x - entity.x, point.y - entity.y)
    if (bbox) patch.bbox = bbox
  }
  return patch
}

/** The occurrence's bbox, or a small default box around its point. */
export function effectiveBox(entity: Pick<Entity, 'bbox' | 'x' | 'y'>): number[] | null {
  if (
    Array.isArray(entity.bbox) &&
    entity.bbox.length === 4 &&
    entity.bbox.every((value) => Number.isFinite(Number(value)))
  ) {
    const [x0, y0, x1, y1] = entity.bbox.map(Number)
    if (x1 > x0 && y1 > y0) return [x0, y0, x1, y1]
  }
  if (entity.x === null || entity.y === null || entity.x === undefined || entity.y === undefined) {
    return null
  }
  const half = 0.006
  return [
    clampUnit(entity.x - half),
    clampUnit(entity.y - half),
    clampUnit(entity.x + half),
    clampUnit(entity.y + half),
  ]
}

/** Split a normalised box into `parts` equal strips along its longer side. */
export function splitBoxes(box: number[], parts: number): number[][] {
  const [x0, y0, x1, y1] = box
  const n = Math.max(2, Math.floor(parts))
  const width = x1 - x0
  const height = y1 - y0
  const boxes: number[][] = []
  if (width >= height) {
    for (let index = 0; index < n; index++) {
      const a = index === 0 ? x0 : round6(x0 + (width * index) / n)
      const b = index === n - 1 ? x1 : round6(x0 + (width * (index + 1)) / n)
      boxes.push([a, y0, b, y1])
    }
  } else {
    for (let index = 0; index < n; index++) {
      const a = index === 0 ? y0 : round6(y0 + (height * index) / n)
      const b = index === n - 1 ? y1 : round6(y0 + (height * (index + 1)) / n)
      boxes.push([x0, a, x1, b])
    }
  }
  return boxes
}

export function splitBoxesForEntity(
  entity: Pick<Entity, 'bbox' | 'x' | 'y'>,
  parts: number,
): number[][] | null {
  const box = effectiveBox(entity)
  return box ? splitBoxes(box, parts) : null
}

// ---------------------------------------------------------------------------
// Detection evidence
// ---------------------------------------------------------------------------
export interface EvidenceRow {
  label: string
  value: string
}

function truncate(value: string, max = 180): string {
  return value.length > max ? `${value.slice(0, max - 1)}…` : value
}

function shortId(value: unknown): string | null {
  if (typeof value !== 'string' || !value.trim()) return null
  const trimmed = value.trim()
  return trimmed.length > 12 ? trimmed.slice(0, 8) : trimmed
}

function evidenceText(value: unknown): string {
  if (typeof value === 'string') return truncate(value)
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) {
    const items = value.map((item) => {
      if (typeof item === 'string') return item
      if (item && typeof item === 'object') {
        const record = item as Record<string, unknown>
        const preferred = [
          'text',
          'value',
          'label',
          'detector',
          'detector_key',
          'method',
          'key',
          'id',
          'candidate_id',
        ]
        for (const key of preferred) {
          if (typeof record[key] === 'string' && record[key]) return record[key] as string
        }
        return JSON.stringify(record)
      }
      return String(item)
    })
    return truncate(items.join(', '))
  }
  if (value && typeof value === 'object') return truncate(JSON.stringify(value))
  return ''
}

const KNOWN_EVIDENCE_KEYS = new Set([
  'detector',
  'method',
  'raw_score',
  'algorithm_version',
  'subtype',
  'constituents',
  'supporting_primitive_count',
  'associated_text',
  'class_conflict',
  'run_id',
  'candidate_id',
  'merged',
])

/** Ordered, human-readable rows for an occurrence's evidence summary. */
export function evidenceRows(evidence: Record<string, unknown> | undefined | null): EvidenceRow[] {
  if (!evidence) return []
  const rows: EvidenceRow[] = []
  const add = (label: string, value: unknown) => {
    if (value === null || value === undefined || value === '') return
    const text = evidenceText(value)
    if (text) rows.push({ label, value: text })
  }
  add('Detector', evidence.detector)
  add('Method', evidence.method)
  add('Score', typeof evidence.raw_score === 'number' ? evidence.raw_score.toFixed(3) : evidence.raw_score)
  add('Algorithm', evidence.algorithm_version)
  add('Subtype', evidence.subtype)
  add('Constituents', evidence.constituents)
  add('Supporting primitives', evidence.supporting_primitive_count)
  add('Associated text', evidence.associated_text)
  if (evidence.class_conflict) add('Class conflict', 'Yes')
  add('Run', shortId(evidence.run_id))
  add('Candidate', shortId(evidence.candidate_id))
  if (Array.isArray(evidence.merged) && evidence.merged.length > 0) {
    rows.push({
      label: 'Merged evidence',
      value: `${evidence.merged.length} occurrence${evidence.merged.length === 1 ? '' : 's'}`,
    })
  }
  for (const [key, value] of Object.entries(evidence)) {
    if (KNOWN_EVIDENCE_KEYS.has(key)) continue
    add(key.replace(/_/g, ' '), value)
  }
  return rows
}

// ---------------------------------------------------------------------------
// Bill row helpers
// ---------------------------------------------------------------------------
/** Rows that can receive a merge from the checked rows. */
export function mergeTargets(items: BOQItem[], selectedIds: Iterable<string>): BOQItem[] {
  const selected = new Set(selectedIds)
  return items.filter((item) => !selected.has(item.id))
}

/** True when a row has no counting occurrences and no manual quantity/rate. */
export function rowIsEmpty(item: BOQItem): boolean {
  return (
    item.linked_count === 0 &&
    Number(item.quantity_adjustment) === 0 &&
    item.override_quantity === null &&
    (item.rate === null || item.rate === '')
  )
}
