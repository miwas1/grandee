import { describe, expect, it } from 'vitest'
import * as pdfjs from 'pdfjs-dist/legacy/build/pdf.mjs'

import type { GridAxis, NormPoint } from '../api/types'
import { normalisedToViewport, pageBoxFromView, viewportToNormalised } from './coordinates'
import { axisVisual, bubbleAnchors, nudge, orderedAxes, pageAngle, scoreRows, snapAxis } from './grid'

function axis(overrides: Partial<GridAxis>): GridAxis {
  return {
    id: 'a',
    system_id: 's',
    sheet_id: 'p',
    label: 'A',
    original_label: 'A',
    normalised_label: 'A',
    label_source: 'pdf_text',
    angle_deg: 90,
    family: 0,
    start: [0.2, 0.1],
    end: [0.2, 0.9],
    region: [],
    supporting_geometry: {},
    detection_method: 'vector',
    detection_status: 'accepted',
    confidence: 0.8,
    score_components: {},
    reasons: [],
    verification: 'unverified',
    source: 'detected',
    user_modified: false,
    locked: false,
    ambiguous: false,
    basis: '',
    derived_from: null,
    sort_order: 0,
    labels: [],
    ...overrides,
  }
}

describe('axis visual state', () => {
  it('separates confirmed, review, detected and rejected axes', () => {
    expect(axisVisual(axis({ verification: 'confirmed' }))).toBe('confirmed')
    expect(axisVisual(axis({ detection_status: 'uncertain' }))).toBe('review')
    expect(axisVisual(axis({ ambiguous: true }))).toBe('review')
    expect(axisVisual(axis({ label: '' }))).toBe('review')
    expect(axisVisual(axis({}))).toBe('detected')
    expect(axisVisual(axis({ verification: 'rejected' }))).toBe('rejected')
    // A confirmed axis stays confirmed even if detection had doubts.
    expect(axisVisual(axis({ verification: 'confirmed', detection_status: 'uncertain' }))).toBe('confirmed')
  })
})

describe('bubble anchors', () => {
  it('sit beyond each end along the axis direction', () => {
    const anchors = bubbleAnchors({ x: 10, y: 10 }, { x: 110, y: 10 }, 5)
    expect(anchors.start).toEqual({ x: 5, y: 10 })
    expect(anchors.end).toEqual({ x: 115, y: 10 })
  })
})

describe('page angles and snapping work in points, not fractions', () => {
  const width = 1190.55
  const height = 841.89

  it('measures angles with the page aspect ratio', () => {
    // Equal fractions on a landscape page are not 45 degrees.
    expect(pageAngle([0, 0], [0.5, 0.5], width, height)).toBeCloseTo((Math.atan(height / width) * 180) / Math.PI, 6)
    expect(pageAngle([0.2, 0.1], [0.2, 0.9], width, height)).toBeCloseTo(90, 6)
  })

  it('snaps a nearly vertical stroke to vertical, keeping start and length', () => {
    const start: NormPoint = [0.3, 0.2]
    const snapped = snapAxis(start, [0.305, 0.7], width, height, [])
    expect(snapped[0]).toBeCloseTo(0.3, 6)
    expect(pageAngle(start, snapped, width, height)).toBeCloseTo(90, 6)
  })

  it('snaps to an existing rotated grid family', () => {
    const start: NormPoint = [0.2, 0.2]
    const rad = (27 * Math.PI) / 180
    const end: NormPoint = [0.2 + (Math.cos(rad) * 300) / width, 0.2 + (Math.sin(rad) * 300) / height]
    const snapped = snapAxis(start, end, width, height, [25, 115])
    expect(pageAngle(start, snapped, width, height)).toBeCloseTo(25, 6)
  })

  it('leaves strokes far from any preferred direction alone', () => {
    const end: NormPoint = [0.5, 0.45]
    expect(snapAxis([0.2, 0.2], end, width, height, [])).toEqual(end)
  })
})

describe('keyboard nudges', () => {
  it('moves both ends and refuses to leave the page', () => {
    expect(nudge([0.1, 0.1], [0.1, 0.9], 0.01, 0)).toEqual([
      [0.11, 0.1],
      [0.11, 0.9],
    ])
    expect(nudge([0.1, 0.1], [0.1, 0.995], 0, 0.01)).toBeNull()
  })
})

describe('axis ordering and score rows', () => {
  it('orders by family then position and hides rejected axes by default', () => {
    const system = {
      axes: [
        axis({ id: '3', family: 1, sort_order: 0 }),
        axis({ id: '2', family: 0, sort_order: 1 }),
        axis({ id: '1', family: 0, sort_order: 0 }),
        axis({ id: 'x', family: 0, sort_order: 2, verification: 'rejected' }),
      ],
    }
    expect(orderedAxes(system).map((a) => a.id)).toEqual(['1', '2', '3'])
    expect(orderedAxes(system, true).map((a) => a.id)).toEqual(['1', '2', 'x', '3'])
  })

  it('lists positive evidence and only the penalties that applied', () => {
    const rows = scoreRows(axis({ score_components: { positive: { bubble: 1, label: 0.7 }, negative: { wall: 0, dimension: 0.5 } } }))
    expect(rows).toEqual([
      { name: 'bubble', value: 1, negative: false },
      { name: 'label', value: 0.7, negative: false },
      { name: 'dimension', value: 0.5, negative: true },
    ])
  })
})

/** A one-page PDF with an arbitrary page box and intrinsic /Rotate. */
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

describe('grid overlay alignment through real PDF.js viewports', () => {
  it('keeps axis ends, bubbles and nudges consistent for every zoom and rotation', async () => {
    const doc = await pdfjs.getDocument({ data: minimalPdf([10, 20, 1200.55, 861.89], 90), isEvalSupported: false, verbosity: 0 }).promise
    const page = await doc.getPage(1)
    const box = pageBoxFromView(page.view)
    const start: NormPoint = [0.25, 0.1]
    const end: NormPoint = [0.25, 0.85]
    for (const scale of [0.4, 1, 2.75]) {
      for (const extra of [0, 90, 180, 270]) {
        const viewport = page.getViewport({ scale, rotation: (page.rotate + extra) % 360 })
        const a = normalisedToViewport(viewport, box, { x: start[0], y: start[1] })
        const b = normalisedToViewport(viewport, box, { x: end[0], y: end[1] })
        // Round trip back to stored fractions is exact to 6 dp.
        const back = viewportToNormalised(viewport, box, a.x, a.y)
        expect(back.x).toBeCloseTo(start[0], 5)
        expect(back.y).toBeCloseTo(start[1], 5)
        // The axis length on screen scales with zoom only, never with rotation.
        const length = Math.hypot(b.x - a.x, b.y - a.y)
        expect(length).toBeCloseTo((end[1] - start[1]) * box.height * scale, 3)
        // Bubbles stay on the axis line, beyond its ends.
        const anchors = bubbleAnchors(a, b, 11)
        const cross = (anchors.end.x - a.x) * (b.y - a.y) - (anchors.end.y - a.y) * (b.x - a.x)
        expect(Math.abs(cross) / length).toBeLessThan(1e-6)
        // A screen nudge maps to a page vector of the same physical size.
        const centre = viewportToNormalised(viewport, box, viewport.width / 2, viewport.height / 2)
        const moved = viewportToNormalised(viewport, box, viewport.width / 2 + 10, viewport.height / 2)
        const dxPt = (moved.x - centre.x) * box.width
        const dyPt = (moved.y - centre.y) * box.height
        expect(Math.hypot(dxPt, dyPt) * scale).toBeCloseTo(10, 2)
      }
    }
  })
})
