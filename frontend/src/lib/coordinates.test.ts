import { describe, expect, it } from 'vitest'

import {
  displayDimensions,
  fitScale,
  formatQuantity,
  normalisedToPdf,
  pdfToNormalised,
  zoomPan,
} from './coordinates'

describe('normalised drawing coordinates', () => {
  it('round trips a point without depending on zoom', () => {
    const base = { width: 792, height: 600 }
    for (const zoom of [0.5, 1, 2.75, 8]) {
      const pdf = normalisedToPdf({ x: 0.235, y: 0.71 }, base.width, base.height)
      const back = pdfToNormalised(pdf.x * zoom, pdf.y * zoom, base.width * zoom, base.height * zoom)
      expect(back.x).toBeCloseTo(0.235, 6)
      expect(back.y).toBeCloseTo(0.71, 6)
    }
  })

  it('clamps points to the page', () => {
    expect(pdfToNormalised(-20, 900, 792, 600)).toEqual({ x: 0, y: 1 })
  })

  it('swaps dimensions for quarter turns', () => {
    expect(displayDimensions(792, 600, 0)).toEqual({ width: 792, height: 600 })
    expect(displayDimensions(792, 600, 90)).toEqual({ width: 600, height: 792 })
    expect(displayDimensions(792, 600, 270)).toEqual({ width: 600, height: 792 })
    expect(displayDimensions(792, 600, 180)).toEqual({ width: 792, height: 600 })
  })
})

describe('viewer scale', () => {
  it('fits the page with padding and never returns zero', () => {
    expect(fitScale(1000, 800, 792, 600, 40)).toBeCloseTo(1.1616, 3)
    expect(fitScale(0, 0, 792, 600)).toBeGreaterThan(0)
  })

  it('keeps the cursor anchored while zooming', () => {
    const stage = { width: 800, height: 600 }
    const cursor = { x: 600, y: 300 }
    const pan = { x: 20, y: -10 }
    const next = zoomPan(pan, 1, 2, cursor, stage)
    // Page coordinate under the cursor before and after zoom must match.
    const before = (cursor.x - stage.width / 2 - pan.x) / 1
    const after = (cursor.x - stage.width / 2 - next.x) / 2
    expect(after).toBeCloseTo(before, 6)
  })
})

describe('number formatting', () => {
  it('trims trailing quantity zeros and formats amounts', () => {
    expect(formatQuantity('4.000')).toBe('4')
    expect(formatQuantity('2.500')).toBe('2.5')
    expect(formatQuantity(null)).toBe('—')
  })
})
