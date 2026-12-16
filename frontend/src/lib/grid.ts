/**
 * Pure helpers for the grid overlay and panel.
 *
 * Axis geometry is stored like every other piece of evidence: as fractions of
 * the unrotated page box. The overlay converts with the same PDF.js viewport
 * transforms as markers, so grids stay aligned through zoom, pan, rotation
 * and resizing. Anything that needs real angles (snapping, rotation) works in
 * page points, because normalised space is not square.
 */
import type { GridAxis, GridSystem, NormPoint } from '../api/types'
import type { Point } from './coordinates'

export type AxisVisual = 'confirmed' | 'review' | 'detected' | 'rejected' | 'generated'

/**
 * How an axis should look: confirmed vs. needs review vs. plain detection.
 * Generated reference axes (REF-…) always look different from original grid
 * axes, whatever their state, so they are never mistaken for the drawing's own.
 */
export function axisVisual(
  axis: Pick<GridAxis, 'verification' | 'detection_status' | 'ambiguous' | 'label'> & { source?: GridAxis['source'] },
): AxisVisual {
  if (axis.verification === 'rejected') return 'rejected'
  if (axis.source === 'generated') return 'generated'
  if (axis.verification === 'confirmed') return 'confirmed'
  if (axis.detection_status === 'uncertain' || axis.ambiguous || !axis.label) return 'review'
  return 'detected'
}

export const AXIS_VISUAL_LABEL: Record<AxisVisual, string> = {
  confirmed: 'Confirmed',
  review: 'Needs review',
  detected: 'Detected',
  rejected: 'Rejected',
  generated: 'Reference (REF)',
}

export const BASIS_LABEL: Record<string, string> = {
  existing_axis: 'Mirrors a confirmed original axis',
  wall_alignment: 'Dominant wall alignment',
  repeated_alignment: 'Repeated building alignment',
  boundary: 'Building boundary',
  uniform: 'Uniform spacing (fallback)',
  user: 'Placed by you',
}

/** Screen positions for the two end bubbles, just beyond each end. */
export function bubbleAnchors(start: Point, end: Point, gap: number): { start: Point; end: Point } {
  const dx = end.x - start.x
  const dy = end.y - start.y
  const length = Math.hypot(dx, dy) || 1
  const ux = dx / length
  const uy = dy / length
  return {
    start: { x: start.x - ux * gap, y: start.y - uy * gap },
    end: { x: end.x + ux * gap, y: end.y + uy * gap },
  }
}

/** Angle of a normalised segment on the page, degrees in [0, 180). */
export function pageAngle(start: NormPoint, end: NormPoint, widthPt: number, heightPt: number): number {
  const angle = (Math.atan2((end[1] - start[1]) * heightPt, (end[0] - start[0]) * widthPt) * 180) / Math.PI
  return ((angle % 180) + 180) % 180
}

/**
 * Snap a drawn axis to the nearest preferred page direction (existing grid
 * families, plus horizontal and vertical) when within `toleranceDeg`.
 * Keeps the start point and the drawn length.
 */
export function snapAxis(
  start: NormPoint,
  end: NormPoint,
  widthPt: number,
  heightPt: number,
  preferredDeg: number[],
  toleranceDeg = 6,
): NormPoint {
  const dxPt = (end[0] - start[0]) * widthPt
  const dyPt = (end[1] - start[1]) * heightPt
  const length = Math.hypot(dxPt, dyPt)
  if (length === 0) return end
  const current = Math.atan2(dyPt, dxPt)
  const candidates = [...preferredDeg, 0, 90]
  let best: number | null = null
  let bestDiff = Infinity
  for (const base of candidates) {
    for (const turn of [0, 180]) {
      const target = ((base + turn) * Math.PI) / 180
      let diff = Math.abs(current - target) % (2 * Math.PI)
      if (diff > Math.PI) diff = 2 * Math.PI - diff
      if (diff < bestDiff) {
        bestDiff = diff
        best = target
      }
    }
  }
  if (best === null || (bestDiff * 180) / Math.PI > toleranceDeg) return end
  return [
    clamp01(start[0] + (Math.cos(best) * length) / widthPt),
    clamp01(start[1] + (Math.sin(best) * length) / heightPt),
  ]
}

function clamp01(value: number): number {
  return Math.min(1, Math.max(0, value))
}

/** Translate both ends, refusing moves that would leave the page. */
export function nudge(start: NormPoint, end: NormPoint, dx: number, dy: number): [NormPoint, NormPoint] | null {
  const next: [NormPoint, NormPoint] = [
    [start[0] + dx, start[1] + dy],
    [end[0] + dx, end[1] + dy],
  ]
  return next.every(([x, y]) => x >= 0 && x <= 1 && y >= 0 && y <= 1) ? next : null
}

/** Axes in reading order: by family, then position within the family. */
export function orderedAxes(system: Pick<GridSystem, 'axes'>, includeRejected = false): GridAxis[] {
  return [...system.axes]
    .filter((axis) => includeRejected || axis.verification !== 'rejected')
    .sort((a, b) => a.family - b.family || a.sort_order - b.sort_order || a.id.localeCompare(b.id))
}

export function allAxes(systems: GridSystem[], includeRejected = false): GridAxis[] {
  return systems.flatMap((system) => orderedAxes(system, includeRejected))
}

/** Score components as rows for display; values are heuristic, 0..1. */
export function scoreRows(axis: Pick<GridAxis, 'score_components'>): { name: string; value: number; negative: boolean }[] {
  const rows: { name: string; value: number; negative: boolean }[] = []
  for (const [name, value] of Object.entries(axis.score_components.positive ?? {})) {
    rows.push({ name, value, negative: false })
  }
  for (const [name, value] of Object.entries(axis.score_components.negative ?? {})) {
    if (value > 0) rows.push({ name, value, negative: true })
  }
  return rows
}

/** Distance in screen pixels below which a drag is treated as a click. */
export const MIN_AXIS_DRAG_PX = 10
