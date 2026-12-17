/**
 * Day 5 measured-BOQ helpers: status labels, formatting, filtering,
 * spreadsheet clipboard parsing and drawing highlight boxes.
 * Pure functions only (unit tested in measure.test.ts).
 */
import type {
  BOQItem,
  BOQSection,
  ChangePreview,
  MeasureHighlight,
  Measurement,
  ReviewStatus,
} from '../api/types'

export const REVIEW_STATUS_LABELS: Record<ReviewStatus, string> = {
  automatically_extracted: 'Auto-extracted',
  pending_measurement: 'Pending measurement',
  pending_verification: 'Pending verification',
  verified: 'Verified',
  manually_adjusted: 'Manually adjusted',
  conflicting_evidence: 'Conflicting evidence',
  excluded: 'Excluded',
  superseded: 'Superseded',
}

export function reviewTone(status: ReviewStatus | string | undefined): 'ok' | 'warn' | 'bad' | 'muted' | 'info' {
  switch (status) {
    case 'verified':
      return 'ok'
    case 'conflicting_evidence':
    case 'pending_measurement':
      return 'bad'
    case 'pending_verification':
    case 'manually_adjusted':
    case 'automatically_extracted':
      return 'warn'
    case 'excluded':
    case 'superseded':
      return 'muted'
    default:
      return 'info'
  }
}

const UNIT_DISPLAY: Record<string, string> = { mm2: 'mm²', m2: 'm²', m3: 'm³' }

export function displayUnit(unit: string): string {
  return UNIT_DISPLAY[unit] ?? unit
}

/** Format a Decimal string with up to `places` decimals, keeping exact digits. */
export function formatMeasure(value: string | null | undefined, unit = '', places = 3): string {
  if (value === null || value === undefined || value === '') return 'pending'
  const number = Number(value)
  if (!Number.isFinite(number)) return value
  const text = number.toLocaleString('en-GB', { minimumFractionDigits: 0, maximumFractionDigits: places })
  return unit ? `${text} ${displayUnit(unit)}` : text
}

export function isPreview(value: unknown): value is ChangePreview {
  return Boolean(value && typeof value === 'object' && 'applied' in value && (value as ChangePreview).applied === false)
}

export function isMeasuredItem(item: BOQItem): boolean {
  return item.quantity_path === 'measured'
}

/** Search code/description and filter by review status; empty sections are dropped. */
export function filterSections(
  sections: BOQSection[],
  query: string,
  status: ReviewStatus | 'all' | 'attention',
): BOQSection[] {
  const needle = query.trim().toLowerCase()
  if (!needle && status === 'all') return sections
  const attention = new Set<string>(['pending_measurement', 'pending_verification', 'conflicting_evidence', 'automatically_extracted'])
  return sections
    .map((section) => ({
      ...section,
      items: section.items.filter((item) => {
        const text = `${item.code} ${item.description} ${section.title}`.toLowerCase()
        if (needle && !text.includes(needle)) return false
        if (status === 'all') return true
        const itemStatus = item.review_status ?? 'pending_verification'
        if (status === 'attention') return attention.has(itemStatus)
        return itemStatus === status
      }),
    }))
    .filter((section) => section.items.length > 0)
}

/** Parse clipboard text from a spreadsheet: rows split on newlines, cells on tabs. */
export function parseClipboardGrid(text: string): string[][] {
  const normalised = text.replace(/\r\n?/g, '\n')
  const trimmed = normalised.endsWith('\n') ? normalised.slice(0, -1) : normalised
  if (!trimmed) return []
  return trimmed.split('\n').map((row) => row.split('\t'))
}

/** True when the pasted text spans more than one cell. */
export function isMultiCellPaste(text: string): boolean {
  return parseClipboardGrid(text).some((row, index) => index > 0 || row.length > 1)
}

export const PASTE_COLUMNS = ['code', 'description', 'unit', 'rate'] as const
export type PasteColumn = (typeof PASTE_COLUMNS)[number]

/**
 * Map a pasted grid onto bill rows starting at (startRow, startColumn).
 * Returns one patch per affected row; headings/notes skip unit/rate.
 */
export function pastePatches(
  rows: BOQItem[],
  startRowId: string,
  startColumn: PasteColumn,
  grid: string[][],
): { itemId: string; patch: Partial<Record<PasteColumn, string | null>> }[] {
  const startRow = rows.findIndex((row) => row.id === startRowId)
  const startCol = PASTE_COLUMNS.indexOf(startColumn)
  if (startRow < 0 || startCol < 0) return []
  const patches: { itemId: string; patch: Partial<Record<PasteColumn, string | null>> }[] = []
  grid.forEach((cells, rowOffset) => {
    const row = rows[startRow + rowOffset]
    if (!row) return
    const patch: Partial<Record<PasteColumn, string | null>> = {}
    cells.forEach((value, colOffset) => {
      const column = PASTE_COLUMNS[startCol + colOffset]
      if (!column) return
      if ((column === 'unit' || column === 'rate') && row.row_kind && row.row_kind !== 'item') return
      if (column === 'unit' && row.quantity_path === 'measured') return // measured units follow the measurements
      const clean = value.trim()
      patch[column] = column === 'rate' ? (clean === '' ? null : clean.replace(/[^\d.,-]/g, '').replace(/,/g, '')) : clean
    })
    if (Object.keys(patch).length) patches.push({ itemId: row.id, patch })
  })
  return patches
}

/** Tab-separated rows for copying bill rows into a spreadsheet. */
export function rowsToClipboard(rows: BOQItem[]): string {
  return rows
    .map((row) =>
      [row.code, row.description, row.display_unit ?? row.unit, row.quantity_available === false ? '' : row.effective_quantity, row.rate ?? '', row.amount ?? '']
        .map((cell) => String(cell).replace(/[\t\n]/g, ' '))
        .join('\t'),
    )
    .join('\n')
}

/** Normalised focus box (with padding) for a highlight, or null. */
export function highlightBox(highlight: MeasureHighlight | null, padding = 0.02): number[] | null {
  if (!highlight) return null
  const points: number[][] = []
  if (highlight.points?.length) points.push(...highlight.points)
  if (highlight.polygon?.length) points.push(...highlight.polygon)
  if (highlight.bbox?.length === 4) {
    points.push([highlight.bbox[0], highlight.bbox[1]], [highlight.bbox[2], highlight.bbox[3]])
  }
  if (highlight.x !== null && highlight.x !== undefined && highlight.y !== null && highlight.y !== undefined) {
    points.push([highlight.x, highlight.y])
  }
  if (!points.length) return null
  const xs = points.map((p) => p[0])
  const ys = points.map((p) => p[1])
  const clamp = (v: number) => Math.min(1, Math.max(0, v))
  return [clamp(Math.min(...xs) - padding), clamp(Math.min(...ys) - padding), clamp(Math.max(...xs) + padding), clamp(Math.max(...ys) + padding)]
}

/** Signed change between two decimal strings for preview display. */
export function deltaText(before: string | null | undefined, after: string | null | undefined): string {
  if (before === after) return 'unchanged'
  if (before === null || before === undefined) return `new ${after ?? 'pending'}`
  if (after === null || after === undefined) return 'now pending'
  const diff = Number(after) - Number(before)
  if (!Number.isFinite(diff)) return `${before} → ${after}`
  return `${diff > 0 ? '+' : ''}${diff.toLocaleString('en-GB', { maximumFractionDigits: 3 })}`
}

export const WORK_SECTION_LABELS: Record<string, string> = {
  masonry: 'Masonry and blockwork',
  doors: 'Doors',
  windows: 'Windows',
  internal_plaster: 'Internal plastering',
  external_render: 'External rendering',
  painting: 'Painting',
  floor_finish: 'Floor finishes',
  ceiling_finish: 'Ceiling finishes',
  skirting: 'Skirting',
  custom: 'Other measured items',
}

export const REVIEW_GROUP_LABELS: Record<string, string> = {
  unverified_entities: 'Unverified entities',
  unverified_measurements: 'Unverified measurements',
  missing_dimensions: 'Missing dimensions',
  schedule_discrepancies: 'Unresolved schedule discrepancies',
  unapproved_deductions: 'Unapproved deductions',
  unclassified_materials: 'Unclassified materials',
  unsupported_quantities: 'Unsupported quantities',
  missing_drawing_references: 'Missing drawing references',
}

/** Query key for a bill row's measurement breakdown. */
export const measurementKey = (itemId: string) => ['item-measurements', itemId] as const

function inputValue(measurement: Measurement, name: string): string | null {
  return measurement.inputs?.find((row) => row.name === name)?.value ?? null
}

/** Length / width / height columns of the measurement sheet (from the operands). */
export function sheetColumns(measurement: Measurement): { number: string; length: string | null; width: string | null; height: string | null } {
  const length = inputValue(measurement, 'length') ?? inputValue(measurement, 'outer_perimeter')
  const width = inputValue(measurement, 'thickness') ?? ((measurement.spec?.room_width as string | undefined) ?? null)
  const height = inputValue(measurement, 'height')
  return { number: '1', length, width, height }
}

