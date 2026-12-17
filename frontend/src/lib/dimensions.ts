/**
 * Day 5 measurement helpers shared by the dimension workspace, overlay and tests.
 *
 * All points are normalised fractions of the *unrotated* PDF page (origin
 * bottom-left). Lengths are computed in PDF points from the sheet's width and
 * height, so zoom, pan, rotation and resizing never change a value. Physical
 * values shown while drawing are previews; the server recomputes and stores
 * the measurement against a confirmed calibration.
 */
import type { CalibrationPayload, DimensionPayload, MeasureTool, SnapPoint, SnapPointsPayload } from '../api/types'
import type { Point } from './coordinates'

export const MIN_POINTS: Record<MeasureTool, number> = {
  distance: 2,
  horizontal: 2,
  vertical: 2,
  polyline: 2,
  area: 3,
  perimeter: 3,
  wall_length: 2,
  wall_thickness: 2,
  opening_width: 2,
  opening_height: 2,
}

/** Tools that finish automatically once they have two points. */
export const TWO_POINT_TOOLS: MeasureTool[] = [
  'distance',
  'horizontal',
  'vertical',
  'wall_length',
  'wall_thickness',
  'opening_width',
  'opening_height',
]

export const TOOL_LABELS: Record<MeasureTool, string> = {
  distance: 'Distance',
  horizontal: 'Horizontal',
  vertical: 'Vertical',
  polyline: 'Polyline',
  area: 'Area',
  perimeter: 'Perimeter',
  wall_length: 'Wall length',
  wall_thickness: 'Wall thickness',
  opening_width: 'Opening width',
  opening_height: 'Opening height',
}

export const SOURCE_LABELS: Record<string, string> = {
  explicit_printed: 'Printed',
  schedule: 'Schedule',
  manual: 'Manual',
  calibrated_geometric: 'Calibrated',
  ai_proposed: 'AI proposed',
  missing: 'Missing',
  conflicting: 'Conflicting',
  derived: 'Derived',
}

export const SNAP_LABELS: Record<string, string> = {
  wall_endpoint: 'Wall endpoint',
  wall_intersection: 'Wall intersection',
  grid_intersection: 'Grid intersection',
  opening_jamb: 'Opening jamb',
  vector_endpoint: 'Line endpoint',
}

export function isTwoPointTool(tool: MeasureTool): boolean {
  return TWO_POINT_TOOLS.includes(tool)
}

export function toPt(point: number[], widthPt: number, heightPt: number): [number, number] {
  return [point[0] * widthPt, point[1] * heightPt]
}

/**
 * Geometric length in PDF points. Horizontal/vertical use only the axis that
 * reads horizontal/vertical on screen, so a 90°-rotated sheet swaps them.
 */
export function lengthPt(points: number[][], widthPt: number, heightPt: number, tool: MeasureTool, rotation = 0): number {
  if (points.length < 2) return 0
  const closed = tool === 'area' || tool === 'perimeter'
  const pts = points.map((p) => toPt(p, widthPt, heightPt))
  const pairs: [number[], number[]][] = []
  for (let i = 1; i < pts.length; i += 1) pairs.push([pts[i - 1], pts[i]])
  if (closed && pts.length > 2) pairs.push([pts[pts.length - 1], pts[0]])
  const swap = ((rotation % 180) + 180) % 180 === 90
  let total = 0
  for (const [a, b] of pairs) {
    let dx = b[0] - a[0]
    let dy = b[1] - a[1]
    if (tool === 'horizontal') {
      if (swap) dx = 0
      else dy = 0
    } else if (tool === 'vertical') {
      if (swap) dy = 0
      else dx = 0
    }
    total += Math.hypot(dx, dy)
  }
  return total
}

export function areaPt2(points: number[][], widthPt: number, heightPt: number): number {
  if (points.length < 3) return 0
  const pts = points.map((p) => toPt(p, widthPt, heightPt))
  let twice = 0
  for (let i = 0; i < pts.length; i += 1) {
    const a = pts[i]
    const b = pts[(i + 1) % pts.length]
    twice += a[0] * b[1] - b[0] * a[1]
  }
  return Math.abs(twice) / 2
}

export function regionContains(region: number[] | null | undefined, points: number[][]): boolean {
  if (!region || region.length !== 4) return true
  const [x0, y0, x1, y1] = region
  return points.every((p) => p[0] >= x0 - 1e-6 && p[0] <= x1 + 1e-6 && p[1] >= y0 - 1e-6 && p[1] <= y1 + 1e-6)
}

function regionArea(region: number[] | null | undefined): number {
  if (!region || region.length !== 4) return 1
  return Math.max(0, region[2] - region[0]) * Math.max(0, region[3] - region[1])
}

/** Mirror of the server rule: smallest confirmed, usable region containing every point. */
export function pickCalibration(calibrations: CalibrationPayload[], points: number[][]): CalibrationPayload | null {
  const candidates = calibrations
    .filter((cal) => cal.status === 'confirmed' && regionContains(cal.region, points))
    .sort((a, b) => regionArea(a.region) - regionArea(b.region))
  if (!candidates.length) return null
  const smallest = regionArea(candidates[0].region)
  const tied = candidates.filter((cal) => Math.abs(regionArea(cal.region) - smallest) < 1e-9)
  const scales = new Set(tied.map((cal) => `${cal.mm_per_pt_x}|${cal.mm_per_pt_y}`))
  if (scales.size > 1) return null
  return tied[0].usable ? tied[0] : null
}

export interface PreviewValue {
  lengthPt: number
  mm: number | null
  areaMm2: number | null
  calibration: CalibrationPayload | null
}

export function previewValue(
  points: number[][],
  tool: MeasureTool,
  sheet: { width_pt: number; height_pt: number; rotation: number },
  calibrations: CalibrationPayload[],
): PreviewValue {
  const length = lengthPt(points, sheet.width_pt, sheet.height_pt, tool, sheet.rotation)
  const calibration = points.length >= 2 ? pickCalibration(calibrations, points) : null
  if (!calibration || calibration.mm_per_pt_x === null || calibration.mm_per_pt_y === null) {
    return { lengthPt: length, mm: null, areaMm2: null, calibration: null }
  }
  const sx = Number(calibration.mm_per_pt_x)
  const sy = Number(calibration.mm_per_pt_y)
  const scaled = points.map((p) => [p[0] * sx, p[1] * sy])
  // Scaling page points by (sx, sy) makes "points" millimetres.
  const mm = lengthPt(scaled, sheet.width_pt, sheet.height_pt, tool, sheet.rotation)
  const areaMm2 = tool === 'area' ? areaPt2(points, sheet.width_pt, sheet.height_pt) * sx * sy : null
  return { lengthPt: length, mm, areaMm2, calibration }
}

/** "3,600 mm" below 10 m, "12.450 m" above; unknown stays "unknown" (never 0). */
export function formatMm(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === '') return 'unknown'
  const mm = Number(value)
  if (!Number.isFinite(mm)) return 'unknown'
  if (Math.abs(mm) >= 10000) return `${(mm / 1000).toFixed(3)} m`
  return `${Math.round(mm).toLocaleString('en-GB')} mm`
}

export function formatArea(mm2: number | string | null | undefined): string {
  if (mm2 === null || mm2 === undefined || mm2 === '') return 'unknown'
  const value = Number(mm2)
  if (!Number.isFinite(value)) return 'unknown'
  return `${(value / 1_000_000).toFixed(2)} m²`
}

export function dimensionLabel(dim: DimensionPayload): string {
  if (dim.measurement_kind === 'area') return formatArea(dim.area_mm2)
  if (dim.value_mm === null) return dim.original_text ? `${dim.original_text} · unknown` : 'unknown'
  if (dim.secondary_value_mm !== null) return `${formatMm(dim.value_mm)} × ${formatMm(dim.secondary_value_mm)}`
  return formatMm(dim.value_mm)
}

export function allSnapPoints(payload: SnapPointsPayload | null, include: Record<string, boolean>): SnapPoint[] {
  if (!payload) return []
  const groups: [string, SnapPoint[]][] = [
    ['wall_endpoint', payload.wall_endpoints],
    ['wall_intersection', payload.wall_intersections],
    ['grid_intersection', payload.grid_intersections],
    ['opening_jamb', payload.opening_jambs],
    ['vector_endpoint', payload.vector_endpoints],
  ]
  return groups.filter(([kind]) => include[kind] !== false).flatMap(([, rows]) => rows)
}

/** Snap priority: structural points beat raw line endpoints at equal distance. */
const SNAP_PRIORITY: Record<string, number> = {
  wall_intersection: 0,
  grid_intersection: 1,
  wall_endpoint: 2,
  opening_jamb: 3,
  vector_endpoint: 4,
}

export function nearestSnap(
  target: Point,
  snaps: SnapPoint[],
  toScreen: (point: Point) => Point | null,
  radiusPx = 10,
): SnapPoint | null {
  const screen = toScreen(target)
  if (!screen) return null
  let best: { snap: SnapPoint; score: number } | null = null
  for (const snap of snaps) {
    const s = toScreen({ x: snap.point[0], y: snap.point[1] })
    if (!s) continue
    const distance = Math.hypot(s.x - screen.x, s.y - screen.y)
    if (distance > radiusPx) continue
    const score = distance + (SNAP_PRIORITY[snap.kind] ?? 5) * 0.75
    if (!best || score < best.score) best = { snap, score }
  }
  return best?.snap ?? null
}

export function statusTone(status: string): 'good' | 'warn' | 'bad' | 'muted' {
  if (status === 'confirmed') return 'good'
  if (status === 'blocked' || status === 'conflicting' || status === 'missing') return 'warn'
  if (status === 'rejected' || status === 'deleted') return 'bad'
  return 'muted'
}
