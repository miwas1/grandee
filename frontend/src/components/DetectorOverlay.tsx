import type { DetectionCandidate, DetectionReview } from '../api/types'
import type { Point } from '../lib/coordinates'

export interface DetectorLayerProps {
  candidates: DetectionCandidate[]
  selectedCandidateId: string | null
  statusFor: (candidate: DetectionCandidate) => 'matched' | 'false_positive' | 'duplicate' | 'unreviewed'
  missed: DetectionReview['missed_references']
  showOverlay: boolean
  showMissed: boolean
  onSelectCandidate: (candidateId: string | null) => void
}

function boxFromScreen(a: Point, b: Point) {
  return {
    x: Math.min(a.x, b.x),
    y: Math.min(a.y, b.y),
    width: Math.abs(a.x - b.x),
    height: Math.abs(a.y - b.y),
  }
}

export function DetectorOverlay({
  layer,
  toScreen,
}: {
  layer: DetectorLayerProps
  toScreen: (point: Point) => Point | null
}) {
  const point = (x: number, y: number) => toScreen({ x, y })
  return (
    <g className="detector-layer">
      {layer.showMissed
        ? layer.missed.map((reference) => {
            if (!reference.bbox || reference.bbox.length !== 4) return null
            const a = point(reference.bbox[0], reference.bbox[1])
            const b = point(reference.bbox[2], reference.bbox[3])
            if (!a || !b) return null
            const box = boxFromScreen(a, b)
            return (
              <g key={`missed-${reference.id}`} className="detector-missed">
                <title>{`Missed reference: ${reference.category}${reference.tag ? ` ${reference.tag}` : ''}`}</title>
                <rect x={box.x} y={box.y} width={box.width} height={box.height} />
                <text x={box.x + 3} y={box.y + 11}>
                  missed {reference.tag || reference.category}
                </text>
              </g>
            )
          })
        : null}
      {layer.showOverlay
        ? layer.candidates.map((candidate) => {
            const status = layer.statusFor(candidate)
            const selected = candidate.candidate_id === layer.selectedCandidateId
            const classes = [
              'detector-candidate',
              `detector-${candidate.entity_category}`,
              `detector-status-${status}`,
              selected ? 'selected' : '',
            ]
              .filter(Boolean)
              .join(' ')
            const title = `${candidate.detector_key} · ${candidate.entity_category} · ${candidate.proposed_subtype} · score ${candidate.raw_score.toFixed(2)} · ${status}`
            const select = (event: React.PointerEvent) => {
              event.stopPropagation()
              layer.onSelectCandidate(candidate.candidate_id)
            }
            if (candidate.opening_segment && candidate.opening_segment.length === 2) {
              const a = point(candidate.opening_segment[0][0], candidate.opening_segment[0][1])
              const b = point(candidate.opening_segment[1][0], candidate.opening_segment[1][1])
              if (a && b) {
                const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
                return (
                  <g key={candidate.candidate_id} className={classes}>
                    <title>{title}</title>
                    <rect
                      className="detector-box"
                      x={Math.min(a.x, b.x) - 4}
                      y={Math.min(a.y, b.y) - 4}
                      width={Math.abs(a.x - b.x) + 8}
                      height={Math.abs(a.y - b.y) + 8}
                      onPointerDown={select}
                    />
                    <line
                      className="detector-segment"
                      x1={a.x}
                      y1={a.y}
                      x2={b.x}
                      y2={b.y}
                      onPointerDown={select}
                    />
                    <text className="detector-label" x={mid.x + 4} y={mid.y - 4}>
                      {candidate.detector_key} {candidate.proposed_subtype.slice(0, 12)}
                    </text>
                  </g>
                )
              }
            }
            const a = point(candidate.bbox[0], candidate.bbox[1])
            const b = point(candidate.bbox[2], candidate.bbox[3])
            if (!a || !b) return null
            const box = boxFromScreen(a, b)
            return (
              <g key={candidate.candidate_id} className={classes}>
                <title>{title}</title>
                <rect
                  className="detector-box"
                  x={box.x}
                  y={box.y}
                  width={box.width}
                  height={box.height}
                  onPointerDown={select}
                />
                <text className="detector-label" x={box.x + 2} y={box.y - 3}>
                  {candidate.detector_key} · {candidate.entity_category} · {candidate.raw_score.toFixed(2)}
                </text>
              </g>
            )
          })
        : null}
    </g>
  )
}
