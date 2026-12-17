import type {
  AnnotationCategory,
  AnnotationObject,
  AnnotationRegion,
  AnnotationRegionKind,
  AnnotationTool,
  NormPoint,
} from '../api/types'
import type { Point } from '../lib/coordinates'

export interface BenchmarkLayerProps {
  objects: AnnotationObject[]
  regions: AnnotationRegion[]
  selectedObjectId: string | null
  tool: AnnotationTool
  excludeKind: AnnotationRegionKind
  onSelectObject: (objectId: string | null) => void
  onCreateBox: (category: AnnotationCategory, bbox: number[]) => void
  onCreateSegment: (category: AnnotationCategory, segment: number[][]) => void
  onCreateRegion: (kind: AnnotationRegionKind, bbox: number[]) => void
}

export interface BenchmarkDraft {
  start: NormPoint
  end: NormPoint
  tool: AnnotationTool
}

function boxFromScreen(a: Point, b: Point) {
  const x = Math.min(a.x, b.x)
  const y = Math.min(a.y, b.y)
  return { x, y, width: Math.abs(a.x - b.x), height: Math.abs(a.y - b.y) }
}

export function BenchmarkOverlay({
  layer,
  draft,
  toScreen,
}: {
  layer: BenchmarkLayerProps
  draft: BenchmarkDraft | null
  toScreen: (point: Point) => Point | null
}) {
  const interactive = layer.tool === 'select'
  const point = (x: number, y: number) => toScreen({ x, y })
  const draftStart = draft ? point(draft.start[0], draft.start[1]) : null
  const draftEnd = draft ? point(draft.end[0], draft.end[1]) : null
  const draftIsSegment = draft?.tool === 'door-segment' || draft?.tool === 'window-segment'

  return (
    <g className={`benchmark-layer${interactive ? '' : ' benchmark-layer-drawing'}`}>
      {layer.regions.map((region) => {
        const a = point(region.bbox[0], region.bbox[1])
        const b = point(region.bbox[2], region.bbox[3])
        if (!a || !b) return null
        const box = boxFromScreen(a, b)
        return (
          <g key={region.id} className={`annotation-region annotation-region-${region.kind}`}>
            <title>{`Excluded region: ${region.kind}${region.label ? ` · ${region.label}` : ''}`}</title>
            <rect x={box.x} y={box.y} width={box.width} height={box.height} />
            <text x={box.x + 4} y={box.y + 12}>
              {region.label || region.kind}
            </text>
          </g>
        )
      })}
      {layer.objects.map((object) => {
        const selected = object.id === layer.selectedObjectId
        const classes = [
          'annotation-object',
          `annotation-${object.category}`,
          object.classification_confirmed ? 'confirmed' : 'unconfirmed',
          object.ambiguous ? 'ambiguous' : '',
          selected ? 'selected' : '',
        ]
          .filter(Boolean)
          .join(' ')
        const title = `${object.category === 'door' ? 'Door' : 'Window'}${object.tag ? ` ${object.tag}` : ''}${
          object.ambiguous ? ' · ambiguous' : ''
        }${object.classification_confirmed ? '' : ' · unconfirmed'}`
        const select = (event: React.PointerEvent) => {
          if (!interactive) return
          event.stopPropagation()
          layer.onSelectObject(object.id)
        }
        if (object.geometry_type === 'segment') {
          const a = point(object.segment[0][0], object.segment[0][1])
          const b = point(object.segment[1][0], object.segment[1][1])
          if (!a || !b) return null
          const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
          return (
            <g key={object.id} className={classes}>
              <title>{title}</title>
              <line className="annotation-segment" x1={a.x} y1={a.y} x2={b.x} y2={b.y} />
              <line
                className="annotation-hit"
                x1={a.x}
                y1={a.y}
                x2={b.x}
                y2={b.y}
                onPointerDown={select}
              />
              <circle className="annotation-endpoint" cx={a.x} cy={a.y} r={3} />
              <circle className="annotation-endpoint" cx={b.x} cy={b.y} r={3} />
              <text className="annotation-label" x={mid.x + 4} y={mid.y - 5}>
                {object.tag || object.category}
              </text>
            </g>
          )
        }
        const a = point(object.bbox[0], object.bbox[1])
        const b = point(object.bbox[2], object.bbox[3])
        if (!a || !b) return null
        const box = boxFromScreen(a, b)
        return (
          <g key={object.id} className={classes}>
            <title>{title}</title>
            <rect
              className="annotation-box"
              x={box.x}
              y={box.y}
              width={box.width}
              height={box.height}
              onPointerDown={select}
            />
            <text className="annotation-label" x={box.x + 3} y={box.y - 4}>
              {object.tag || object.category}
            </text>
          </g>
        )
      })}
      {draft && draftStart && draftEnd ? (
        <g className={`annotation-draft annotation-draft-${draft.tool}`}>
          {draftIsSegment ? (
            <line
              x1={draftStart.x}
              y1={draftStart.y}
              x2={draftEnd.x}
              y2={draftEnd.y}
            />
          ) : (
            (() => {
              const box = boxFromScreen(draftStart, draftEnd)
              return <rect x={box.x} y={box.y} width={box.width} height={box.height} />
            })()
          )}
        </g>
      ) : null}
    </g>
  )
}
