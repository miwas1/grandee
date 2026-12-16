import { describe, expect, it } from 'vitest'

import type { EntityReferences, GridReference } from '../api/types'
import {
  FOCUS_MAX_ZOOM,
  FOCUS_MIN_ZOOM,
  cleanTrace,
  focusTransform,
  highlightAxes,
  summaryLine,
  traceReady,
} from './references'

// A 1000 x 500 px rendered page at fit 1, zoom 1: normalised y runs up.
const rendered = { width: 1000, height: 500, scale: 1 }
const toViewport = (p: { x: number; y: number }) => ({ x: p.x * 1000, y: (1 - p.y) * 500 })
const stage = { width: 1000, height: 500 }

describe('focus on an entity', () => {
  it('centres the entity on the stage', () => {
    const { zoom, pan } = focusTransform([0.25, 0.25, 0.25, 0.25], toViewport, rendered, 1, stage)
    // left = (stage - view) / 2 + pan; the point must land at the stage centre.
    const view = { width: 1000 * zoom, height: 500 * zoom }
    const point = { x: 250 * zoom, y: 375 * zoom }
    expect((stage.width - view.width) / 2 + pan.x + point.x).toBeCloseTo(500)
    expect((stage.height - view.height) / 2 + pan.y + point.y).toBeCloseTo(250)
  })

  it('zooms points to the cap and keeps large shapes legible', () => {
    expect(focusTransform([0.5, 0.5, 0.5, 0.5], toViewport, rendered, 1, stage).zoom).toBe(FOCUS_MAX_ZOOM)
    expect(focusTransform([0, 0, 1, 1], toViewport, rendered, 1, stage).zoom).toBe(FOCUS_MIN_ZOOM)
    const wall = focusTransform([0.1, 0.5, 0.3, 0.5], toViewport, rendered, 1, stage)
    expect(wall.zoom).toBeCloseTo(2)
  })

  it('accounts for a viewport rendered at another zoom', () => {
    const twice = { width: 2000, height: 1000, scale: 2 }
    const toTwice = (p: { x: number; y: number }) => ({ x: p.x * 2000, y: (1 - p.y) * 1000 })
    const a = focusTransform([0.25, 0.25, 0.25, 0.25], toViewport, rendered, 1, stage)
    const b = focusTransform([0.25, 0.25, 0.25, 0.25], toTwice, twice, 1, stage)
    expect(b.zoom).toBeCloseTo(a.zoom)
    expect(b.pan.x).toBeCloseTo(a.pan.x)
    expect(b.pan.y).toBeCloseTo(a.pan.y)
  })
})

describe('traced walls and areas', () => {
  it('ignores the duplicate point a double-click adds', () => {
    expect(cleanTrace([[0.1, 0.1], [0.1, 0.1], [0.2, 0.1]])).toEqual([[0.1, 0.1], [0.2, 0.1]])
  })

  it('needs two points for a wall and three for an area', () => {
    expect(traceReady('wall', [[0.1, 0.1], [0.1, 0.1]])).toBe(false)
    expect(traceReady('wall', [[0.1, 0.1], [0.2, 0.1]])).toBe(true)
    expect(traceReady('area', [[0.1, 0.1], [0.2, 0.1]])).toBe(false)
    expect(traceReady('area', [[0.1, 0.1], [0.2, 0.1], [0.2, 0.2]])).toBe(true)
  })
})

describe('reference display', () => {
  const ref = (ids: string[]) => ({ highlight_axis_ids: ids }) as GridReference
  it('collects highlighted axes for one sheet only', () => {
    const rows = [
      { sheet_id: 's1', primary: ref(['a', 'b']) },
      { sheet_id: 's1', primary: ref(['b', 'c']) },
      { sheet_id: 's2', primary: ref(['z']) },
      { sheet_id: 's1', primary: null },
    ] as Pick<EntityReferences, 'sheet_id' | 'primary'>[]
    expect(highlightAxes(rows, 's1').sort()).toEqual(['a', 'b', 'c'])
  })

  it('summarises a bill row', () => {
    expect(summaryLine({ texts: ['A101 Grid B-C/2-3', 'A102 Grid A/1'], review: 0, missing: 0, generated: 0 })).toBe('A101 Grid B-C/2-3 +1')
    expect(summaryLine({ texts: [], review: 0, missing: 2, generated: 0 })).toBe('2 without a grid reference')
    expect(summaryLine(undefined)).toBe('')
  })
})
