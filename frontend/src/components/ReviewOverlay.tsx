import type { ReviewOverlayTarget } from '../lib/review'
import type { Point } from '../lib/coordinates'

export type ReviewLayerProps = ReviewOverlayTarget

/**
 * Non-intrusive outline of the region or empty cell being reviewed. Drawn
 * above the drawing with pointer events disabled so it never blocks marking,
 * panning or marker selection.
 */
export function ReviewOverlay({
  layer,
  toScreen,
}: {
  layer: ReviewLayerProps
  toScreen: (point: Point) => Point | null
}) {
  if (!Array.isArray(layer.bbox) || layer.bbox.length !== 4) return null
  const a = toScreen({ x: layer.bbox[0], y: layer.bbox[1] })
  const b = toScreen({ x: layer.bbox[2], y: layer.bbox[3] })
  if (!a || !b) return null
  const x = Math.min(a.x, b.x)
  const y = Math.min(a.y, b.y)
  const width = Math.abs(a.x - b.x)
  const height = Math.abs(a.y - b.y)
  return (
    <g className={`review-layer review-layer-${layer.kind}`} pointerEvents="none">
      <title>{layer.label}</title>
      <rect className="review-region-fill" x={x} y={y} width={width} height={height} />
      <rect className="review-region-outline" x={x} y={y} width={width} height={height} />
      <text className="review-region-label" x={x + 4} y={Math.max(11, y - 4)}>
        {layer.label}
      </text>
    </g>
  )
}
