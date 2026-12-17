import type { CalibrationPayload, DimensionPayload, MeasureTool, NormPoint, SnapPoint } from '../api/types'
import type { DimensionTool, DraftPoint } from '../hooks/useDimensionWorkspace'
import type { Point } from '../lib/coordinates'
import { dimensionLabel, formatArea, formatMm, previewValue, SNAP_LABELS } from '../lib/dimensions'

export interface DimensionLayerProps {
  tool: DimensionTool
  dimensions: DimensionPayload[]
  selectedId: string | null
  draft: DraftPoint[]
  regionBox: number[] | null
  calibrationRegion: number[] | null
  calibrations: CalibrationPayload[]
  snaps: SnapPoint[]
  snapping: boolean
  sheet: { width_pt: number; height_pt: number; rotation: number }
  onSelect: (dimensionId: string | null) => void
  onAddPoint: (point: NormPoint, snap: SnapPoint | null) => void
  onFinish: () => void
  onUndo: () => void
  onCancel: () => void
  onDrawRegion: (bbox: number[]) => void
  onStartMove: (dimensionId: string, index: number) => void
}

export interface DimensionDraft {
  start: NormPoint
  end: NormPoint
}

export interface DimensionHover {
  point: NormPoint
  snap: SnapPoint | null
}

const STATUS_COLOURS: Record<string, string> = {
  confirmed: '#15803d',
  proposed: '#1d4ed8',
  blocked: '#b45309',
  conflicting: '#c2410c',
  missing: '#b91c1c',
  rejected: '#9ca3af',
}

function colourFor(dim: DimensionPayload): string {
  if (dim.source_kind === 'derived' && dim.status !== 'confirmed') return '#7c3aed'
  return STATUS_COLOURS[dim.status] ?? '#1d4ed8'
}

function rect(box: number[] | null | undefined, toScreen: (p: Point) => Point | null) {
  if (!box || box.length !== 4) return null
  const a = toScreen({ x: box[0], y: box[1] })
  const b = toScreen({ x: box[2], y: box[3] })
  if (!a || !b) return null
  return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), width: Math.abs(b.x - a.x), height: Math.abs(b.y - a.y) }
}

function screenPoints(points: number[][], toScreen: (p: Point) => Point | null): Point[] {
  return points.map((p) => toScreen({ x: p[0], y: p[1] })).filter((p): p is Point => p !== null)
}

function labelAt(points: Point[]): Point | null {
  if (!points.length) return null
  if (points.length === 1) return points[0]
  const a = points[0]
  const b = points[points.length > 2 ? Math.floor(points.length / 2) : 1]
  return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
}

function ValueTag({ at, text, colour, selected }: { at: Point; text: string; colour: string; selected: boolean }) {
  const width = Math.max(28, text.length * 5.6 + 10)
  return (
    <g transform={`translate(${at.x}, ${at.y - 10})`} pointerEvents="none">
      <rect x={-width / 2} y={-8} width={width} height={15} rx={3} fill="rgba(255,255,255,0.92)" stroke={colour} strokeWidth={selected ? 1.4 : 0.8} />
      <text x={0} y={3} textAnchor="middle" fontSize={9.5} fontWeight={selected ? 700 : 500} fill={colour}>
        {text}
      </text>
    </g>
  )
}

function DimensionShape({
  dim,
  selected,
  interactive,
  toScreen,
  onSelect,
  onStartMove,
}: {
  dim: DimensionPayload
  selected: boolean
  interactive: boolean
  toScreen: (p: Point) => Point | null
  onSelect: (id: string) => void
  onStartMove: (id: string, index: number) => void
}) {
  const colour = colourFor(dim)
  const dashed = dim.status === 'missing' || dim.status === 'blocked' || dim.status === 'rejected'
  const select = (event: React.PointerEvent) => {
    if (!interactive) return
    event.stopPropagation()
    onSelect(dim.id)
  }
  const drawn = dim.points.length >= 2
  if (drawn) {
    const pts = screenPoints(dim.points, toScreen)
    const closed = dim.measurement_kind === 'area' || dim.measurement_kind === 'perimeter'
    const list = pts.map((p) => `${p.x},${p.y}`).join(' ')
    const at = labelAt(pts)
    return (
      <g className={`dimension-shape${selected ? ' selected' : ''}`} data-dimension-id={dim.id}>
        <title>{`${dim.measurement_kind.replace('_', ' ')} · ${dimensionLabel(dim)} · ${dim.status}`}</title>
        {closed ? (
          <polygon points={list} fill={dim.measurement_kind === 'area' ? `${colour}1f` : 'none'} stroke={colour} strokeWidth={selected ? 2.2 : 1.4} strokeDasharray={dashed ? '5 3' : undefined} />
        ) : (
          <polyline points={list} fill="none" stroke={colour} strokeWidth={selected ? 2.2 : 1.4} strokeDasharray={dashed ? '5 3' : undefined} />
        )}
        {closed ? <polygon points={list} fill="transparent" stroke="transparent" strokeWidth={10} onPointerDown={select} /> : <polyline points={list} fill="none" stroke="transparent" strokeWidth={10} onPointerDown={select} />}
        {pts.map((p, index) => (
          <circle
            key={index}
            cx={p.x}
            cy={p.y}
            r={selected ? 4.5 : 2.5}
            fill="#fff"
            stroke={colour}
            strokeWidth={1.2}
            className={selected && interactive ? 'dimension-handle' : undefined}
            onPointerDown={(event) => {
              if (!interactive) return
              event.stopPropagation()
              if (selected && dim.extraction_method !== 'vector_text') onStartMove(dim.id, index)
              else onSelect(dim.id)
            }}
          >
            {selected ? <title>Click, then click the new position to move this endpoint</title> : null}
          </circle>
        ))}
        {at ? <ValueTag at={at} text={dimensionLabel(dim)} colour={colour} selected={selected} /> : null}
      </g>
    )
  }
  const textRect = rect(dim.text_box, toScreen)
  const line = screenPoints(dim.dimension_line, toScreen)
  const spanStart = dim.span?.start ? toScreen({ x: dim.span.start[0], y: dim.span.start[1] }) : null
  const spanEnd = dim.span?.end ? toScreen({ x: dim.span.end[0], y: dim.span.end[1] }) : null
  return (
    <g className={`dimension-shape${selected ? ' selected' : ''}`} data-dimension-id={dim.id}>
      <title>{`${dim.original_text || dim.measurement_kind} · ${dimensionLabel(dim)} · ${dim.source_kind} · ${dim.status}`}</title>
      {selected
        ? dim.extension_lines.map((ext, index) => {
            const pts = screenPoints(ext.points, toScreen)
            return pts.length === 2 ? <line key={index} x1={pts[0].x} y1={pts[0].y} x2={pts[1].x} y2={pts[1].y} stroke={colour} strokeWidth={1} strokeDasharray="2 2" pointerEvents="none" /> : null
          })
        : null}
      {spanStart && spanEnd ? (
        <line x1={spanStart.x} y1={spanStart.y} x2={spanEnd.x} y2={spanEnd.y} stroke={colour} strokeWidth={selected ? 2.4 : 1.3} strokeDasharray={dashed ? '5 3' : undefined} opacity={0.9} pointerEvents="none" />
      ) : line.length === 2 && selected ? (
        <line x1={line[0].x} y1={line[0].y} x2={line[1].x} y2={line[1].y} stroke={colour} strokeWidth={1} opacity={0.6} pointerEvents="none" />
      ) : null}
      {spanStart && spanEnd
        ? [spanStart, spanEnd].map((p, index) => <circle key={index} cx={p.x} cy={p.y} r={selected ? 3 : 1.8} fill={colour} pointerEvents="none" />)
        : null}
      {textRect ? (
        <rect
          x={textRect.x - 1.5}
          y={textRect.y - 1.5}
          width={textRect.width + 3}
          height={textRect.height + 3}
          fill={selected ? `${colour}26` : `${colour}12`}
          stroke={colour}
          strokeWidth={selected ? 1.6 : 0.9}
          strokeDasharray={dashed ? '3 2' : undefined}
          rx={2}
          onPointerDown={select}
          style={{ cursor: interactive ? 'pointer' : undefined }}
        />
      ) : null}
    </g>
  )
}

export function DimensionOverlay({
  layer,
  draft,
  hover,
  toScreen,
}: {
  layer: DimensionLayerProps
  draft: DimensionDraft | null
  hover: DimensionHover | null
  toScreen: (point: Point) => Point | null
}) {
  const region = rect(layer.regionBox, toScreen)
  const calRegion = rect(layer.calibrationRegion, toScreen)
  const draftRect = draft
    ? rect([Math.min(draft.start[0], draft.end[0]), Math.min(draft.start[1], draft.end[1]), Math.max(draft.start[0], draft.end[0]), Math.max(draft.start[1], draft.end[1])], toScreen)
    : null
  const interactive = layer.tool.mode === 'none'
  const pointTool = layer.tool.mode === 'measure' || layer.tool.mode === 'calibrate' || layer.tool.mode === 'check' || layer.tool.mode === 'move'
  const draftPoints = layer.draft.map((p) => p.point as number[])
  const withHover = hover && pointTool ? [...draftPoints, hover.point as number[]] : draftPoints
  const draftScreen = screenPoints(withHover, toScreen)
  const measureTool: MeasureTool = layer.tool.mode === 'measure' ? layer.tool.tool : 'distance'
  const live = withHover.length >= 2 ? previewValue(withHover, measureTool, layer.sheet, layer.calibrations) : null
  const liveText = live
    ? measureTool === 'area'
      ? live.areaMm2 !== null
        ? formatArea(live.areaMm2)
        : `${live.lengthPt.toFixed(1)} pt · no calibration`
      : live.mm !== null
        ? formatMm(live.mm)
        : `${live.lengthPt.toFixed(1)} pt · no calibration`
    : null
  const closedDraft = layer.tool.mode === 'measure' && (layer.tool.tool === 'area' || layer.tool.tool === 'perimeter')
  const draftColour = layer.tool.mode === 'calibrate' ? '#be185d' : layer.tool.mode === 'check' ? '#0e7490' : '#1d4ed8'
  const hoverScreen = hover && pointTool ? toScreen({ x: hover.point[0], y: hover.point[1] }) : null

  return (
    <g className="dimension-overlay-layer">
      {layer.calibrations
        .filter((cal) => cal.region.length === 4 && (cal.status === 'confirmed' || cal.status === 'proposed' || cal.status === 'needs_confirmation'))
        .map((cal) => {
          const r = rect(cal.region, toScreen)
          if (!r) return null
          return (
            <g key={cal.id} pointerEvents="none">
              <rect x={r.x} y={r.y} width={r.width} height={r.height} fill="none" stroke={cal.status === 'confirmed' ? '#15803d' : '#b45309'} strokeWidth={1} strokeDasharray="8 4" />
              <text x={r.x + 4} y={r.y + 11} fontSize={9.5} fill={cal.status === 'confirmed' ? '#15803d' : '#b45309'}>
                {`${cal.viewport_label || 'Viewport'} · ${cal.equivalent_scale ?? 'no scale'} · ${cal.status.replace('_', ' ')}`}
              </text>
            </g>
          )
        })}
      {region ? <rect x={region.x} y={region.y} width={region.width} height={region.height} fill="rgba(29,78,216,0.04)" stroke="#1d4ed8" strokeWidth={1.2} strokeDasharray="5 4" pointerEvents="none" /> : null}
      {calRegion ? <rect x={calRegion.x} y={calRegion.y} width={calRegion.width} height={calRegion.height} fill="rgba(190,24,93,0.04)" stroke="#be185d" strokeWidth={1.2} strokeDasharray="5 4" pointerEvents="none" /> : null}
      {draftRect ? <rect x={draftRect.x} y={draftRect.y} width={draftRect.width} height={draftRect.height} fill="rgba(29,78,216,0.08)" stroke="#1d4ed8" strokeWidth={1.2} pointerEvents="none" /> : null}
      {layer.dimensions.map((dim) => (
        <DimensionShape
          key={dim.id}
          dim={dim}
          selected={dim.id === layer.selectedId}
          interactive={interactive}
          toScreen={toScreen}
          onSelect={(id) => layer.onSelect(id)}
          onStartMove={layer.onStartMove}
        />
      ))}
      {draftScreen.length ? (
        <g className="dimension-draft" pointerEvents="none">
          {closedDraft && draftScreen.length > 2 ? (
            <polygon points={draftScreen.map((p) => `${p.x},${p.y}`).join(' ')} fill={`${draftColour}14`} stroke={draftColour} strokeWidth={1.6} strokeDasharray="6 3" />
          ) : (
            <polyline points={draftScreen.map((p) => `${p.x},${p.y}`).join(' ')} fill="none" stroke={draftColour} strokeWidth={1.6} strokeDasharray="6 3" />
          )}
          {draftScreen.map((p, index) => (
            <circle key={index} cx={p.x} cy={p.y} r={3} fill="#fff" stroke={draftColour} strokeWidth={1.4} />
          ))}
          {liveText && labelAt(draftScreen) ? <ValueTag at={labelAt(draftScreen)!} text={liveText} colour={draftColour} selected /> : null}
        </g>
      ) : null}
      {hoverScreen && hover?.snap ? (
        <g className="snap-indicator" pointerEvents="none">
          <rect x={hoverScreen.x - 6} y={hoverScreen.y - 6} width={12} height={12} fill="none" stroke="#db2777" strokeWidth={1.8} transform={`rotate(45 ${hoverScreen.x} ${hoverScreen.y})`} />
          <text x={hoverScreen.x + 10} y={hoverScreen.y - 8} fontSize={9.5} fill="#db2777" fontWeight={600}>
            {`${SNAP_LABELS[hover.snap.kind] ?? hover.snap.kind}${hover.snap.labels ? ` ${hover.snap.labels.join('/')}` : ''}${hover.snap.generated ? ' (generated grid)' : ''}`}
          </text>
        </g>
      ) : hoverScreen && pointTool && !layer.snapping ? (
        <text x={hoverScreen.x + 10} y={hoverScreen.y - 8} fontSize={9} fill="#6b7280" pointerEvents="none">
          snapping off
        </text>
      ) : null}
    </g>
  )
}
