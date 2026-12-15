import { describe, expect, it } from 'vitest'
import * as pdfjs from 'pdfjs-dist/legacy/build/pdf.mjs'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import {
  MAX_CANVAS_PIXELS,
  canvasPixelRatio,
  displayDimensions,
  effectiveRotation,
  fitScale,
  formatQuantity,
  normalisedToPdfPoint,
  normalisedToViewport,
  pageBoxFromView,
  pdfPointToNormalised,
  viewportToNormalised,
  zoomPan,
} from './coordinates'

/** A one-page PDF with an arbitrary MediaBox and intrinsic /Rotate. */
function minimalPdf(box: number[], rotate = 0): Uint8Array {
  const content = '0 0 1 rg 0 0 1 1 re f'
  const text = `%PDF-1.4
1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj
2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj
3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [${box.join(' ')}] /Rotate ${rotate} /Contents 4 0 R >> endobj
4 0 obj << /Length ${content.length} >> stream
${content}
endstream endobj
trailer << /Root 1 0 R >>
%%EOF`
  return new TextEncoder().encode(text)
}

async function loadPage(data: Uint8Array) {
  const doc = await pdfjs.getDocument({ data, isEvalSupported: false, verbosity: 0 }).promise
  return doc.getPage(1)
}

const SAMPLES = [
  { x: 0.25, y: 0.75 },
  { x: 0, y: 0 },
  { x: 1, y: 1 },
  { x: 0.123456, y: 0.987654 },
]

describe('normalised coordinates through real PDF.js viewports', () => {
  const cases = [
    { name: 'sample-like 792x600', box: [0, 0, 792, 600], rotate: 0 },
    { name: 'offset MediaBox', box: [100, 200, 700, 600], rotate: 0 },
    { name: 'intrinsic /Rotate 90', box: [0, 0, 600, 400], rotate: 90 },
    { name: 'offset + /Rotate 270', box: [-50, 30, 550, 830], rotate: 270 },
  ]

  for (const testCase of cases) {
    it(`round trips every rotation, zoom and resize for ${testCase.name}`, async () => {
      const page = await loadPage(minimalPdf(testCase.box, testCase.rotate))
      const box = pageBoxFromView(page.view)
      for (const sheetRotation of [0, 90, 180, 270]) {
        const rotation = effectiveRotation(page.rotate, sheetRotation)
        for (const stage of [{ w: 1200, h: 800 }, { w: 640, h: 900 }]) {
          const dims = displayDimensions(box.width, box.height, rotation)
          for (const zoom of [0.25, 1, 2.5, 6]) {
            const scale = fitScale(stage.w, stage.h, dims.width, dims.height, 34) * zoom
            const viewport = page.getViewport({ scale, rotation })
            for (const point of SAMPLES) {
              const screen = normalisedToViewport(viewport, box, point)
              expect(screen.x).toBeGreaterThanOrEqual(-1e-6)
              expect(screen.y).toBeGreaterThanOrEqual(-1e-6)
              expect(screen.x).toBeLessThanOrEqual(viewport.width + 1e-6)
              expect(screen.y).toBeLessThanOrEqual(viewport.height + 1e-6)
              const back = viewportToNormalised(viewport, box, screen.x, screen.y)
              expect(back.x).toBeCloseTo(point.x, 5)
              expect(back.y).toBeCloseTo(point.y, 5)
            }
          }
        }
      }
    })
  }

  it('maps the same page feature to the same stored point at any zoom or rotation', async () => {
    // A click on the PDF point (250, 300) in an offset box must always store (0.25, 0.25).
    const page = await loadPage(minimalPdf([100, 200, 700, 600]))
    const box = pageBoxFromView(page.view)
    for (const rotation of [0, 90, 180, 270]) {
      for (const scale of [0.5, 1.7, 4]) {
        const viewport = page.getViewport({ scale, rotation })
        const [cssX, cssY] = viewport.convertToViewportPoint(250, 300)
        expect(viewportToNormalised(viewport, box, cssX, cssY)).toEqual({ x: 0.25, y: 0.25 })
      }
    }
  })

  it('places the bottom-left page corner correctly for each quarter turn', async () => {
    const page = await loadPage(minimalPdf([0, 0, 800, 400]))
    const box = pageBoxFromView(page.view)
    const corner = { x: 0, y: 0 }
    const expected: Record<number, [number, number]> = {
      0: [0, 400],
      90: [0, 0],
      180: [800, 0],
      270: [400, 800],
    }
    for (const rotation of [0, 90, 180, 270]) {
      const viewport = page.getViewport({ scale: 1, rotation })
      const screen = normalisedToViewport(viewport, box, corner)
      expect(screen.x).toBeCloseTo(expected[rotation][0], 6)
      expect(screen.y).toBeCloseTo(expected[rotation][1], 6)
    }
  })

  it('honours the intrinsic page rotation when combining with the sheet rotation', async () => {
    const page = await loadPage(minimalPdf([0, 0, 600, 400], 90))
    expect(page.rotate).toBe(90)
    expect(effectiveRotation(page.rotate, 0)).toBe(90)
    expect(effectiveRotation(page.rotate, 270)).toBe(0)
    const viewport = page.getViewport({ scale: 1, rotation: effectiveRotation(page.rotate, 0) })
    // Displayed as the author intended: portrait.
    expect([viewport.width, viewport.height]).toEqual([400, 600])
  })

  it('works with the real two-page sample drawing', async () => {
    const bytes = readFileSync(resolve(__dirname, '../../../samples/Grandee-demo.pdf'))
    const doc = await pdfjs.getDocument({ data: new Uint8Array(bytes), isEvalSupported: false, verbosity: 0 }).promise
    expect(doc.numPages).toBe(2)
    const page = await doc.getPage(1)
    const box = pageBoxFromView(page.view)
    expect(box).toEqual({ x: 0, y: 0, width: 792, height: 600 })
    // The ground-floor door hinge drawn at PDF (116, 120).
    const stored = pdfPointToNormalised(116, 120, box)
    for (const rotation of [0, 90, 180, 270]) {
      const viewport = page.getViewport({ scale: 1.37, rotation })
      const screen = normalisedToViewport(viewport, box, stored)
      const [expectedX, expectedY] = viewport.convertToViewportPoint(116, 120)
      expect(screen.x).toBeCloseTo(expectedX, 3)
      expect(screen.y).toBeCloseTo(expectedY, 3)
    }
  })
})

describe('pure helpers', () => {
  it('normalises against the page box origin and clamps to the page', () => {
    const box = { x: 100, y: 200, width: 600, height: 400 }
    expect(pdfPointToNormalised(250, 500, box)).toEqual({ x: 0.25, y: 0.75 })
    expect(normalisedToPdfPoint({ x: 0.25, y: 0.75 }, box)).toEqual({ x: 250, y: 500 })
    expect(pdfPointToNormalised(-20, 900, box)).toEqual({ x: 0, y: 1 })
    expect(pdfPointToNormalised(Number.NaN, 300, box).x).toBe(0)
  })

  it('swaps dimensions for quarter turns', () => {
    expect(displayDimensions(792, 600, 0)).toEqual({ width: 792, height: 600 })
    expect(displayDimensions(792, 600, 90)).toEqual({ width: 600, height: 792 })
    expect(displayDimensions(792, 600, 270)).toEqual({ width: 600, height: 792 })
    expect(displayDimensions(792, 600, 180)).toEqual({ width: 792, height: 600 })
    expect(effectiveRotation(270, 180)).toBe(90)
    expect(effectiveRotation(-90, 0)).toBe(270)
  })

  it('fits the page with padding and never returns zero', () => {
    expect(fitScale(1000, 800, 792, 600, 40)).toBeCloseTo(1.1616, 3)
    expect(fitScale(0, 0, 792, 600)).toBeGreaterThan(0)
  })

  it('keeps the cursor anchored while zooming', () => {
    const stage = { width: 800, height: 600 }
    const cursor = { x: 600, y: 300 }
    const pan = { x: 20, y: -10 }
    const next = zoomPan(pan, 1, 2, cursor, stage)
    const before = (cursor.x - stage.width / 2 - pan.x) / 1
    const after = (cursor.x - stage.width / 2 - next.x) / 2
    expect(after).toBeCloseTo(before, 6)
  })

  it('caps the canvas backing store for large sheets at high zoom', () => {
    // An A1 sheet (2384 x 1684 pt) at 6x zoom on a 2x display.
    const cssWidth = 2384 * 0.5 * 6
    const cssHeight = 1684 * 0.5 * 6
    const ratio = canvasPixelRatio(cssWidth, cssHeight, 2)
    expect(cssWidth * ratio * cssHeight * ratio).toBeLessThanOrEqual(MAX_CANVAS_PIXELS + 1)
    expect(ratio).toBeLessThan(2)
    // Small pages keep the full device ratio.
    expect(canvasPixelRatio(800, 600, 2)).toBe(2)
    expect(canvasPixelRatio(800, 600, 3)).toBe(2)
    expect(canvasPixelRatio(800, 600, 0)).toBe(1)
  })

  it('trims trailing quantity zeros', () => {
    expect(formatQuantity('4.000')).toBe('4')
    expect(formatQuantity('2.500')).toBe('2.5')
    expect(formatQuantity(null)).toBe('—')
  })
})
