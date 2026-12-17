import type { NormPoint, WallSuggestionCandidate } from '../api/types'
import type { Point } from '../lib/coordinates'

export interface WallSuggestionLayerProps {
  tool: 'none' | 'region'
  regionBox: number[] | null
  candidates: WallSuggestionCandidate[]
  selectedId: string | null
  onSelectCandidate: (candidateId: string) => void
  onDrawRegion: (bbox: number[]) => void
  onCancelRegion: () => void
}

export interface WallSuggestionDraft {
  start: NormPoint
  end: NormPoint
}

function boxRect(box: number[], toScreen: (point: Point) => Point | null) {
  const a = toScreen({ x: box[0], y: box[1] })
  const b = toScreen({ x: box[2], y: box[3] })
  if (!a || !b) return null
  return {
    x: Math.min(a.x, b.x),
    y: Math.min(a.y, b.y),
    width: Math.abs(b.x - a.x),
    height: Math.abs(b.y - a.y),
  }
}

function pointsAttr(points: NormPoint[], toScreen: (point: Point) => Point | null): string {
  return points
    .map(([x, y]) => toScreen({ x, y }))
    .filter((point): point is Point => point !== null)
    .map((point) => `${point.x},${point.y}`)
    .join(' ')
}

export function WallSuggestionOverlay({
  layer,
  draft,
  toScreen,
}: {
  layer: WallSuggestionLayerProps
  draft: WallSuggestionDraft | null
  toScreen: (point: Point) => Point | null
}) {
  const region = layer.regionBox ? boxRect(layer.regionBox, toScreen) : null
  const draftRect = draft
    ? boxRect(
        [
          Math.min(draft.start[0], draft.end[0]),
          Math.min(draft.start[1], draft.end[1]),
          Math.max(draft.start[0], draft.end[0]),
          Math.max(draft.start[1], draft.end[1]),
        ],
        toScreen,
      )
    : null
  return (
    <g className="wall-suggestion-layer">
      {region ? (
        <rect
          className="wall-region-box"
          x={region.x}
          y={region.y}
          width={region.width}
          height={region.height}
          fill="rgba(29, 78, 216, 0.05)"
          stroke="#1d4ed8"
          strokeWidth={1.2}
          strokeDasharray="5 4"
          pointerEvents="none"
        />
      ) : null}
      {draftRect ? (
        <rect
          x={draftRect.x}
          y={draftRect.y}
          width={draftRect.width}
          height={draftRect.height}
          fill="rgba(29, 78, 216, 0.08)"
          stroke="#1d4ed8"
          strokeWidth={1.2}
          strokeDasharray="5 4"
          pointerEvents="none"
        />
      ) : null}
      {layer.candidates.map((candidate) => {
        const selected = candidate.candidate_id === layer.selectedId
        const existing = Boolean(candidate.existing_wall_run_id)
        const stroke = existing
          ? '#6b7280'
          : selected
            ? '#1d4ed8'
            : candidate.ambiguous
              ? '#c2410c'
              : '#0f766e'
        const center = pointsAttr(candidate.centerline, toScreen)
        const faceA = pointsAttr(candidate.faces.a, toScreen)
        const faceB = pointsAttr(candidate.faces.b, toScreen)
        if (!center) return null
        const title = `${candidate.candidate_id} · ${candidate.length_pt.toFixed(0)} pt · ${
          candidate.ambiguous ? `ambiguous (${candidate.ambiguous_reasons.join(', ')})` : 'clear'
        }${existing ? ' · existing wall run' : ''}${candidate.grid_reference ? ` · ${candidate.grid_reference}` : ''}`
        return (
          <g
            key={candidate.candidate_id}
            className={`wall-candidate${selected ? ' selected' : ''}${candidate.ambiguous ? ' ambiguous' : ''}`}
            data-candidate-id={candidate.candidate_id}
          >
            <title>{title}</title>
            {faceA ? (
              <polyline points={faceA} fill="none" stroke={stroke} strokeWidth={0.9} strokeOpacity={0.55} strokeDasharray="2 3" pointerEvents="none" />
            ) : null}
            {faceB ? (
              <polyline points={faceB} fill="none" stroke={stroke} strokeWidth={0.9} strokeOpacity={0.55} strokeDasharray="2 3" pointerEvents="none" />
            ) : null}
            <polyline
              points={center}
              fill="none"
              stroke={stroke}
              strokeWidth={selected ? 2.4 : 1.6}
              strokeDasharray={existing ? '2 4' : '7 4'}
              strokeLinecap="round"
              pointerEvents="none"
            />
            <polyline
              className="wall-candidate-hit"
              points={center}
              fill="none"
              stroke="transparent"
              strokeWidth={14}
              style={{ cursor: 'pointer', pointerEvents: 'stroke' }}
              onPointerDown={(event) => {
                event.stopPropagation()
                layer.onSelectCandidate(candidate.candidate_id)
              }}
            />
          </g>
        )
      })}
    </g>
  )
}
