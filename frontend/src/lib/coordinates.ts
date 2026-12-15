/**
 * Geometry shared by the drawing viewer and its tests.
 *
 * Stored evidence coordinates are fractions of the *unrotated* PDF page box
 * (the page's `view` rectangle in PDF user space, origin bottom-left). The
 * viewer converts with PDF.js viewport transforms, so zoom, rotation (both the
 * page's intrinsic /Rotate and the user's sheet rotation), pan and resize
 * never alter stored values.
 */

export interface Point {
  x: number
  y: number
}

/** The page box in PDF user space: PDF.js `page.view` = [x1, y1, x2, y2]. */
export interface PageBox {
  x: number
  y: number
  width: number
  height: number
}

/** The subset of a PDF.js PageViewport used for coordinate conversion. */
export interface ViewportLike {
  width: number
  height: number
  convertToViewportPoint(x: number, y: number): number[]
  convertToPdfPoint(x: number, y: number): number[]
}

export function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0
  return Math.min(1, Math.max(0, value))
}

function round6(value: number): number {
  return Math.round(value * 1e6) / 1e6
}

export function pageBoxFromView(view: ArrayLike<number>): PageBox {
  const x1 = Math.min(view[0], view[2])
  const x2 = Math.max(view[0], view[2])
  const y1 = Math.min(view[1], view[3])
  const y2 = Math.max(view[1], view[3])
  return { x: x1, y: y1, width: x2 - x1, height: y2 - y1 }
}

export function pageBoxFromSize(width: number, height: number): PageBox {
  return { x: 0, y: 0, width, height }
}

/** PDF user-space point -> normalised fraction of the page box. */
export function pdfPointToNormalised(pdfX: number, pdfY: number, box: PageBox): Point {
  if (box.width <= 0 || box.height <= 0) return { x: 0, y: 0 }
  return {
    x: round6(clamp01((pdfX - box.x) / box.width)),
    y: round6(clamp01((pdfY - box.y) / box.height)),
  }
}

/** Normalised fraction of the page box -> PDF user-space point. */
export function normalisedToPdfPoint(point: Point, box: PageBox): Point {
  return { x: box.x + clamp01(point.x) * box.width, y: box.y + clamp01(point.y) * box.height }
}

/** CSS pixel offset inside the rendered page -> stored normalised point. */
export function viewportToNormalised(viewport: ViewportLike, box: PageBox, cssX: number, cssY: number): Point {
  const [pdfX, pdfY] = viewport.convertToPdfPoint(cssX, cssY)
  return pdfPointToNormalised(pdfX, pdfY, box)
}

/** Stored normalised point -> CSS pixel offset inside the rendered page. */
export function normalisedToViewport(viewport: ViewportLike, box: PageBox, point: Point): Point {
  const pdf = normalisedToPdfPoint(point, box)
  const [x, y] = viewport.convertToViewportPoint(pdf.x, pdf.y)
  return { x, y }
}

/** Combine a page's intrinsic /Rotate with the user's sheet rotation. */
export function effectiveRotation(pageRotate: number, sheetRotation: number): number {
  const total = (Number(pageRotate) || 0) + (Number(sheetRotation) || 0)
  return ((total % 360) + 360) % 360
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

/** Browsers fail or blank very large canvases; cap the backing store. */
export const MAX_CANVAS_PIXELS = 16_777_216

/**
 * Backing-store pixel ratio for a page of the given CSS size. Uses the device
 * ratio (max 2) when it fits, otherwise the largest ratio that keeps the
 * canvas under MAX_CANVAS_PIXELS. CSS size, and therefore marker geometry,
 * is unchanged.
 */
export function canvasPixelRatio(cssWidth: number, cssHeight: number, devicePixelRatio: number, maxPixels = MAX_CANVAS_PIXELS): number {
  const preferred = Math.min(Math.max(devicePixelRatio || 1, 1), 2)
  const area = Math.max(1, cssWidth) * Math.max(1, cssHeight)
  const limit = Math.sqrt(maxPixels / area)
  return Math.max(0.1, Math.min(preferred, limit))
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

export function isCancelledRender(error: unknown): boolean {
  return Boolean(
    error &&
      typeof error === 'object' &&
      'name' in error &&
      (error as { name?: string }).name === 'RenderingCancelledException',
  )
}
