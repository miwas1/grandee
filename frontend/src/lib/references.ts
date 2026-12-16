/**
 * Pure helpers for grid references, traced entities and "go to" navigation.
 *
 * References are generated on the server from structured axis relationships;
 * the browser only displays them and never edits entity geometry to fit a grid.
 */
import type { EntityReferences, ItemReferenceSummary, NormPoint } from '../api/types'

/** Smallest and largest zoom used when jumping to an entity from the bill. */
export const FOCUS_MIN_ZOOM = 1.5
export const FOCUS_MAX_ZOOM = 3.5
/** Share of the stage the focused entity may fill. */
const FOCUS_FILL = 0.4

/**
 * Zoom and pan that centre a normalised box on the stage.
 *
 * `toViewport` maps a normalised point to CSS pixels in the *rendered*
 * viewport, whose scale is `renderedScale` (= fit × zoom at render time).
 * Pan follows CanvasStage's layout: left = (stage − view) / 2 + pan.
 */
export function focusTransform(
  box: number[],
  toViewport: (point: { x: number; y: number }) => { x: number; y: number },
  rendered: { width: number; height: number; scale: number },
  fit: number,
  stage: { width: number; height: number },
): { zoom: number; pan: { x: number; y: number } } {
  const [x0, y0, x1, y1] = box
  const corners = [
    toViewport({ x: x0, y: y0 }),
    toViewport({ x: x1, y: y0 }),
    toViewport({ x: x1, y: y1 }),
    toViewport({ x: x0, y: y1 }),
  ]
  const xs = corners.map((p) => p.x)
  const ys = corners.map((p) => p.y)
  const widthPx = Math.max(...xs) - Math.min(...xs)
  const heightPx = Math.max(...ys) - Math.min(...ys)
  const currentZoom = rendered.scale / fit
  const wanted = Math.min(
    widthPx > 1 ? (currentZoom * FOCUS_FILL * stage.width) / widthPx : Infinity,
    heightPx > 1 ? (currentZoom * FOCUS_FILL * stage.height) / heightPx : Infinity,
  )
  const zoom = Math.min(FOCUS_MAX_ZOOM, Math.max(FOCUS_MIN_ZOOM, Number.isFinite(wanted) ? wanted : FOCUS_MAX_ZOOM))
  const ratio = (fit * zoom) / rendered.scale
  const centre = { x: ((Math.min(...xs) + Math.max(...xs)) / 2) * ratio, y: ((Math.min(...ys) + Math.max(...ys)) / 2) * ratio }
  return {
    zoom,
    pan: { x: (rendered.width * ratio) / 2 - centre.x, y: (rendered.height * ratio) / 2 - centre.y },
  }
}

export type TraceKind = 'wall' | 'area'

export function minimumPoints(kind: TraceKind): number {
  return kind === 'area' ? 3 : 2
}

/** Drop repeated clicks on the same spot (a double-click adds two). */
export function cleanTrace(points: NormPoint[], epsilon = 1e-4): NormPoint[] {
  const out: NormPoint[] = []
  for (const point of points) {
    const last = out[out.length - 1]
    if (!last || Math.abs(last[0] - point[0]) > epsilon || Math.abs(last[1] - point[1]) > epsilon) out.push(point)
  }
  return out
}

export function traceReady(kind: TraceKind, points: NormPoint[]): boolean {
  return cleanTrace(points).length >= minimumPoints(kind)
}

export function traceHint(kind: TraceKind, count: number): string {
  const what = kind === 'wall' ? 'wall' : 'area'
  const need = minimumPoints(kind) - count
  const finish = need > 0 ? `${need} more point${need === 1 ? '' : 's'} needed` : 'Enter or double-click finishes'
  return `Click to trace the ${what} · ${finish} · Backspace removes a point · Shift snaps · Esc cancels`
}

/** Axis ids worth highlighting for the given entities (on one sheet). */
export function highlightAxes(rows: Pick<EntityReferences, 'sheet_id' | 'primary'>[], sheetId: string): string[] {
  const ids = new Set<string>()
  for (const row of rows) {
    if (row.sheet_id !== sheetId || !row.primary) continue
    for (const id of row.primary.highlight_axis_ids) ids.add(id)
  }
  return [...ids]
}

export const STATUS_LABEL: Record<EntityReferences['status'], string> = {
  current: 'Current',
  review: 'Review',
  missing: 'No grid',
}

/** One-line summary for a bill row: first reference and how many more. */
export function summaryLine(summary: ItemReferenceSummary | undefined): string {
  if (!summary || summary.texts.length === 0) {
    return summary && summary.missing ? `${summary.missing} without a grid reference` : ''
  }
  const extra = summary.texts.length - 1
  return extra > 0 ? `${summary.texts[0]} +${extra}` : summary.texts[0]
}
