import { useRef, useState } from 'react'

import type { DetectionCandidate, NormPoint, SimilarityMatch, SymbolExample } from '../api/types'
import type { Point } from '../lib/coordinates'
import { adjustBox, type BoxHandle } from '../lib/similarity'
import type { SimilarityTool } from '../hooks/useSimilarityWorkspace'

export interface SimilarityLayerProps {
  tool: SimilarityTool
  selectionBox: number[] | null
  selectionEditable: boolean
  regionBox: number[] | null
  examples: SymbolExample[]
  matches: SimilarityMatch[]
  focusedId: string | null
  selectedIds: string[]
  candidates: DetectionCandidate[]
  onDrawBox: (tool: SimilarityTool, bbox: number[]) => void
  onAdjustSelection: (bbox: number[]) => void
  onFocusMatch: (matchId: string | null) => void
  onPickCandidate: (candidate: DetectionCandidate) => void
}

export interface SimilarityDraft {
  start: NormPoint
  end: NormPoint
  tool: SimilarityTool
}

function rect(a: Point, b: Point) {
  return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), width: Math.abs(a.x - b.x), height: Math.abs(a.y - b.y) }
}

function screenBox(box: number[], toScreen: (p: Point) => Point | null) {
  const a = toScreen({ x: box[0], y: box[1] })
  const b = toScreen({ x: box[2], y: box[3] })
  return a && b ? rect(a, b) : null
}

/** Corner of the normalised box (y up) that sits at a screen corner after rotation. */
function cornerPoint(box: number[], handle: Exclude<BoxHandle, 'move'>): Point {
  return {
    x: handle === 'nw' || handle === 'sw' ? box[0] : box[2],
    y: handle === 'nw' || handle === 'ne' ? box[3] : box[1],
  }
}

export function SimilarityOverlay({
  layer,
  draft,
  toScreen,
  toNormalised,
}: {
  layer: SimilarityLayerProps
  draft: SimilarityDraft | null
  toScreen: (point: Point) => Point | null
  toNormalised: (clientX: number, clientY: number) => Point | null
}) {
  const [preview, setPreview] = useState<number[] | null>(null)
  const dragRef = useRef<{ handle: BoxHandle; origin: [number, number]; box: number[] } | null>(null)
  const shown = preview ?? layer.selectionBox

  const startDrag = (handle: BoxHandle) => (event: React.PointerEvent<SVGElement>) => {
    if (!layer.selectionBox || !layer.selectionEditable || event.button !== 0) return
    event.stopPropagation()
    const point = toNormalised(event.clientX, event.clientY)
    if (!point) return
    ;(event.currentTarget as SVGElement).setPointerCapture(event.pointerId)
    dragRef.current = { handle, origin: [point.x, point.y], box: layer.selectionBox }
    setPreview(layer.selectionBox)
  }
  const moveDrag = (event: React.PointerEvent<SVGElement>) => {
    const drag = dragRef.current
    if (!drag) return
    const point = toNormalised(event.clientX, event.clientY)
    if (point) setPreview(adjustBox(drag.box, drag.handle, [point.x, point.y], drag.origin))
  }
  const endDrag = (event: React.PointerEvent<SVGElement>) => {
    const drag = dragRef.current
    if (!drag) return
    event.stopPropagation()
    dragRef.current = null
    const next = preview
    setPreview(null)
    if (next) layer.onAdjustSelection(next)
  }

  const selection = shown ? screenBox(shown, toScreen) : null
  const region = layer.regionBox ? screenBox(layer.regionBox, toScreen) : null
  const draftRect = (() => {
    if (!draft) return null
    const a = toScreen({ x: draft.start[0], y: draft.start[1] })
    const b = toScreen({ x: draft.end[0], y: draft.end[1] })
    return a && b ? rect(a, b) : null
  })()

  return (
    <g className={`similarity-layer${layer.tool !== 'none' ? ' similarity-tool-active' : ''}`}>
      {region ? (
        <g className="similarity-region">
          <title>Search region</title>
          <rect {...region} />
          <text x={region.x + 4} y={region.y + 12}>
            search region
          </text>
        </g>
      ) : null}

      {layer.tool === 'pick'
        ? layer.candidates.map((candidate) => {
            const box = screenBox(candidate.bbox, toScreen)
            if (!box) return null
            return (
              <g key={candidate.candidate_id} className="similarity-candidate">
                <title>{`Use detected ${candidate.entity_category} (${candidate.detector_key}) as the example`}</title>
                <rect
                  {...box}
                  onPointerDown={(event) => {
                    event.stopPropagation()
                    layer.onPickCandidate(candidate)
                  }}
                />
              </g>
            )
          })
        : null}

      {layer.examples.map((example) => {
        const box = screenBox(example.bbox, toScreen)
        if (!box) return null
        return (
          <g key={example.id} className={`similarity-example similarity-example-${example.polarity}`}>
            <title>{`${example.polarity === 'positive' ? 'Positive' : 'Negative'} example`}</title>
            <rect x={box.x - 2} y={box.y - 2} width={box.width + 4} height={box.height + 4} />
          </g>
        )
      })}

      {layer.matches.map((match) => {
        const box = screenBox(match.bbox, toScreen)
        if (!box) return null
        const classes = [
          'similarity-match',
          `similarity-${match.status}`,
          `similarity-kind-${match.kind}`,
          match.id === layer.focusedId ? 'focused' : '',
          layer.selectedIds.includes(match.id) ? 'checked' : '',
        ]
          .filter(Boolean)
          .join(' ')
        return (
          <g key={match.id} className={classes}>
            <title>{`${Math.round(match.score * 100)}% · ${match.status}${match.existing ? ` · existing ${match.existing.type_code} ${match.existing.label}` : ''}`}</title>
            <rect
              {...box}
              onPointerDown={(event) => {
                if (layer.tool !== 'none') return
                event.stopPropagation()
                layer.onFocusMatch(match.id)
              }}
            />
            {match.id === layer.focusedId || box.width > 18 ? (
              <text x={box.x + 1} y={box.y - 2}>
                {Math.round(match.score * 100)}
              </text>
            ) : null}
          </g>
        )
      })}

      {selection && shown ? (
        <g className={`similarity-selection${layer.selectionEditable ? ' editable' : ''}`}>
          <title>Selected symbol boundary</title>
          <rect
            className="similarity-selection-box"
            {...selection}
            onPointerDown={startDrag('move')}
            onPointerMove={moveDrag}
            onPointerUp={endDrag}
          />
          {layer.selectionEditable
            ? (['nw', 'ne', 'sw', 'se'] as const).map((handle) => {
                const p = toScreen(cornerPoint(shown, handle))
                if (!p) return null
                return (
                  <rect
                    key={handle}
                    className="similarity-handle"
                    x={p.x - 4}
                    y={p.y - 4}
                    width={8}
                    height={8}
                    onPointerDown={startDrag(handle)}
                    onPointerMove={moveDrag}
                    onPointerUp={endDrag}
                  />
                )
              })
            : null}
        </g>
      ) : null}

      {draftRect ? <rect className={`similarity-draft similarity-draft-${draft?.tool}`} {...draftRect} /> : null}
    </g>
  )
}
