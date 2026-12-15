/** Geometry helpers shared by the viewer and tests. */

export interface Point {
  x: number
  y: number
}

export function clamp01(value: number): number {
  return Math.min(1, Math.max(0, value))
}

/** PDF user-space point -> normalised page fraction (origin top-left of view). */
export function pdfToNormalised(pdfX: number, pdfY: number, baseWidth: number, baseHeight: number): Point {
  if (baseWidth <= 0 || baseHeight <= 0) return { x: 0, y: 0 }
  return {
    x: Number(clamp01(pdfX / baseWidth).toFixed(6)),
    y: Number(clamp01(pdfY / baseHeight).toFixed(6)),
  }
}

/** Normalised page fraction -> PDF user-space point. */
export function normalisedToPdf(normalised: Point, baseWidth: number, baseHeight: number): Point {
  return { x: clamp01(normalised.x) * baseWidth, y: clamp01(normalised.y) * baseHeight }
}

/** Page dimensions after a multiple-of-90 rotation. */
export function displayDimensions(widthPt: number, heightPt: number, rotation: number): { width: number; height: number } {
  const normalised = ((rotation % 360) + 360) % 360
  return normalised === 90 || normalised === 270
    ? { width: heightPt, height: widthPt }
    : { width: widthPt, height: heightPt }
}

/** Scale that fits a rotated page inside the stage with padding. */
export function fitScale(
  stageWidth: number,
  stageHeight: number,
  pageWidth: number,
  pageHeight: number,
  padding = 40,
): number {
  if (stageWidth <= 0 || stageHeight <= 0 || pageWidth <= 0 || pageHeight <= 0) return 1
  const availableWidth = Math.max(1, stageWidth - padding * 2)
  const availableHeight = Math.max(1, stageHeight - padding * 2)
  return Math.max(0.05, Math.min(availableWidth / pageWidth, availableHeight / pageHeight))
}

/**
 * Keep the page point under the cursor fixed while zooming.
 * Pan is measured from the centred (fit) position in CSS pixels.
 */
export function zoomPan(
  pan: Point,
  oldZoom: number,
  newZoom: number,
  cursor: Point,
  stage: { width: number; height: number },
): Point {
  const ratio = newZoom / oldZoom
  return {
    x: cursor.x - stage.width / 2 - (cursor.x - stage.width / 2 - pan.x) * ratio,
    y: cursor.y - stage.height / 2 - (cursor.y - stage.height / 2 - pan.y) * ratio,
  }
}

export function formatQuantity(value: string | number | null, maxDecimals = 3): string {
  if (value === null || value === undefined || value === '') return '—'
  const number = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(number)) return '—'
  return new Intl.NumberFormat('en-GB', {
    minimumFractionDigits: 0,
    maximumFractionDigits: maxDecimals,
  }).format(number)
}

export function formatAmount(value: string | number | null): string {
  if (value === null || value === undefined || value === '') return '—'
  const number = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(number)) return '—'
  return new Intl.NumberFormat('en-GB', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(number)
}

export function formatPercent(zoom: number): string {
  return `${Math.round(zoom * 100)}%`
}
