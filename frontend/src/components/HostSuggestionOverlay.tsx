import type { HostOpeningRow, HostSuggestionCandidate, NormPoint } from '../api/types'
import type { Point } from '../lib/coordinates'

export interface HostSuggestionLayerProps {
  tool: 'none' | 'region'
  regionBox: number[] | null
  openings: HostOpeningRow[]
  selectedOpeningId: string | null
  selectedCandidateKey: string | null
  onSelectOpening: (occurrenceId: string) => void
  onSelectCandidate: (candidateKey: string) => void
  onDrawRegion: (bbox: number[]) => void
  onCancelRegion: () => void
}

export interface HostSuggestionDraft {
  start: NormPoint
  end: NormPoint
}

function toPoints(points: NormPoint[], toScreen: (point: Point) => Point | null): string {
  return points
    .map(([x, y]) => toScreen({ x, y }))
    .filter((point): point is Point => point !== null)
    .map((point) => `${point.x},${point.y}`)
    .join(' ')
}

function boxRect(box: number[], toScreen: (point: Point) => Point | null) {
  if (!box || box.length !== 4) return null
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

function openingSpanPoints(
  opening: HostOpeningRow,
  candidate: HostSuggestionCandidate | null,
): NormPoint[] {
  if (candidate?.opening_span?.length === 2) return candidate.opening_span
  if (opening.geometry.span?.length === 2) return opening.geometry.span
  if (opening.geometry.bbox?.length === 4) {
    const [x0, y0, x1, y1] = opening.geometry.bbox
    return [
      [x0, (y0 + y1) / 2],
      [x1, (y0 + y1) / 2],
    ]
  }
  if (opening.geometry.x !== null && opening.geometry.y !== null) {
    return [
      [opening.geometry.x, opening.geometry.y],
      [opening.geometry.x, opening.geometry.y],
    ]
  }
  return []
}

function candidateColor(candidate: HostSuggestionCandidate, selected: boolean): string {
  if (selected) return '#1d4ed8'
  switch (candidate.status) {
    case 'existing_host':
      return '#0f766e'
    case 'tied':
      return '#c2410c'
    case 'proposed':
      return '#2563eb'
    default:
      return '#6b7280'
  }
}

export function HostSuggestionOverlay({
  layer,
  draft,
  toScreen,
}: {
  layer: HostSuggestionLayerProps
  draft: HostSuggestionDraft | null
  toScreen: (point: Point) => Point | null
}) {
  const region = boxRect(layer.regionBox ?? [], toScreen)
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
  const selected = layer.openings.find((row) => row.occurrence_id === layer.selectedOpeningId) ?? null
  const selectedCandidate =
    selected?.candidates.find((row) => row.candidate_key === layer.selectedCandidateKey) ?? null
  return (
    <g className="host-suggestion-layer">
      {region ? (
        <rect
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
      {selected
        ? selected.candidates.map((candidate) => {
            const isSelected = candidate.candidate_key === layer.selectedCandidateKey
            const color = candidateColor(candidate, isSelected)
            const points = toPoints(candidate.wall_points, toScreen)
            if (!points) return null
            return (
              <g key={candidate.candidate_key} className="host-candidate-wall" data-candidate-key={candidate.candidate_key}>
                <title>
                  {`${candidate.wall_reference} · score ${candidate.score.toFixed(2)} · ${candidate.status}${candidate.tie_reason ? ` (${candidate.tie_reason})` : ''}`}
                </title>
                <polyline
                  points={points}
                  fill="none"
                  stroke={color}
                  strokeWidth={isSelected ? 3.0 : 2.0}
                  strokeDasharray={candidate.status === 'tied' ? '4 4' : '8 4'}
                  strokeLinecap="round"
                  pointerEvents="none"
                />
                <polyline
                  className="host-candidate-wall-hit"
                  points={points}
                  fill="none"
                  stroke="transparent"
                  strokeWidth={14}
                  style={{ cursor: 'pointer', pointerEvents: 'stroke' }}
                  onPointerDown={(event) => {
                    event.stopPropagation()
                    layer.onSelectCandidate(candidate.candidate_key)
                  }}
                />
              </g>
            )
          })
        : null}
      {layer.openings.map((opening) => {
        const isSelected = opening.occurrence_id === layer.selectedOpeningId
        const span = openingSpanPoints(
          opening,
          isSelected ? selectedCandidate : opening.candidates[0] ?? null,
        )
        if (span.length < 2) return null
        const p0 = toScreen({ x: span[0][0], y: span[0][1] })
        const p1 = toScreen({ x: span[1][0], y: span[1][1] })
        if (!p0 || !p1) return null
        const mid = toScreen({ x: (span[0][0] + span[1][0]) / 2, y: (span[0][1] + span[1][1]) / 2 })
        const hingeNorm = selectedCandidate?.hinge ?? opening.geometry.hinge
        const hinge = hingeNorm ? toScreen({ x: hingeNorm[0], y: hingeNorm[1] }) : null
        const jambs = (selectedCandidate?.jambs ?? opening.geometry.jambs ?? []).map((j) =>
          toScreen({ x: j[0], y: j[1] }),
        )
        const color =
          opening.status === 'confirmed'
            ? '#0f766e'
            : opening.status === 'pending_tie'
              ? '#c2410c'
              : opening.status === 'stale'
                ? '#b91c1c'
                : opening.status === 'unresolved'
                  ? '#6b7280'
                  : '#2563eb'
        const title = `${opening.reference} (${opening.category}) · ${opening.status}${opening.tie_reason ? ` · ${opening.tie_reason.replaceAll('_', ' ')}` : ''}`
        return (
          <g key={opening.occurrence_id} className={`host-opening${isSelected ? ' selected' : ''}`}>
            <title>{title}</title>
            <line
              x1={p0.x}
              y1={p0.y}
              x2={p1.x}
              y2={p1.y}
              stroke={color}
              strokeWidth={isSelected ? 3.2 : 2.0}
              strokeDasharray={opening.status === 'pending_tie' ? '3 3' : undefined}
              strokeLinecap="round"
              pointerEvents="none"
            />
            {hinge ? (
              <circle cx={hinge.x} cy={hinge.y} r={isSelected ? 4.2 : 3.0} fill="#ffffff" stroke={color} strokeWidth={1.6} pointerEvents="none">
                <title>hinge / anchor</title>
              </circle>
            ) : null}
            {jambs.map((jamb, index) =>
              jamb ? (
                <rect
                  key={index}
                  x={jamb.x - 2.2}
                  y={jamb.y - 2.2}
                  width={4.4}
                  height={4.4}
                  fill={color}
                  pointerEvents="none"
                />
              ) : null,
            )}
            {mid ? (
              <text x={mid.x + 6} y={mid.y - 6} fontSize={9} fill={color} pointerEvents="none">
                {opening.reference}
              </text>
            ) : null}
            <line
              className="host-opening-hit"
              x1={p0.x}
              y1={p0.y}
              x2={p1.x}
              y2={p1.y}
              stroke="transparent"
              strokeWidth={16}
              style={{ cursor: 'pointer', pointerEvents: 'stroke' }}
              onPointerDown={(event) => {
                event.stopPropagation()
                layer.onSelectOpening(opening.occurrence_id)
              }}
            />
          </g>
        )
      })}
    </g>
  )
}
