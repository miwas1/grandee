import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from 'react'
import type { PDFPageProxy } from 'pdfjs-dist'
import { AlertTriangle, MousePointerClick } from 'lucide-react'

import type { Entity, Sheet, Tool } from '../api/types'
import {
  displayDimensions,
  fitScale,
  normalisedToPdf,
  pdfToNormalised,
  zoomPan,
  type Point,
} from '../lib/coordinates'
import { usePdfDocument } from '../lib/pdf'
import { EmptyState } from './ui'

type Viewport = ReturnType<PDFPageProxy['getViewport']>

export interface StageHandle {
  zoomIn: () => void
  zoomOut: () => void
  fit: () => void
}

interface CanvasStageProps {
  sheet: Sheet
  entities: Entity[]
  selectedEntityId: string | null
  selectedItemId: string | null
  tool: Tool
  activeItemLabel: string | null
  onSelectEntity: (entityId: string | null) => void
  onCreateEntity: (point: Point) => void
  onMoveEntity: (entityId: string, point: Point) => void
  onZoomChange: (zoom: number) => void
}

const MIN_ZOOM = 0.25
const MAX_ZOOM = 6

export const CanvasStage = forwardRef<StageHandle, CanvasStageProps>(function CanvasStage(
  {
    sheet,
    entities,
    selectedEntityId,
    selectedItemId,
    tool,
    activeItemLabel,
    onSelectEntity,
    onCreateEntity,
    onMoveEntity,
    onZoomChange,
  },
  ref,
) {
  const stageRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const zoomRef = useRef(1)
  const dragRef = useRef<{
    pointerId: number
    startX: number
    startY: number
    panX: number
    panY: number
    moved: boolean
  } | null>(null)

  const [stageSize, setStageSize] = useState({ width: 0, height: 0 })
  const [zoom, setZoom] = useState(1)
  const [pan, setPan] = useState<Point>({ x: 0, y: 0 })
  const [viewport, setViewport] = useState<Viewport | null>(null)
  const [baseSize, setBaseSize] = useState({ width: sheet.width_pt, height: sheet.height_pt })
  const [rendering, setRendering] = useState(false)
  const [renderError, setRenderError] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)

  const { document, loading, error, retry } = usePdfDocument(sheet.drawing_id)

  useEffect(() => {
    zoomRef.current = zoom
    onZoomChange(zoom)
  }, [zoom, onZoomChange])

  useEffect(() => {
    setZoom(1)
    zoomRef.current = 1
    setPan({ x: 0, y: 0 })
  }, [sheet.id])

  useEffect(() => {
    setPan({ x: 0, y: 0 })
  }, [sheet.rotation])

  useEffect(() => {
    const element = stageRef.current
    if (!element) return
    const measure = () => {
      const rect = element.getBoundingClientRect()
      setStageSize({ width: rect.width, height: rect.height })
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const element = stageRef.current
    if (!element) return
    const onWheel = (event: WheelEvent) => {
      event.preventDefault()
      const rect = element.getBoundingClientRect()
      if (event.ctrlKey || event.metaKey) {
        const cursor = { x: event.clientX - rect.left, y: event.clientY - rect.top }
        const previous = zoomRef.current
        const next = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, previous * Math.exp(-event.deltaY * 0.0018)))
        if (next === previous) return
        zoomRef.current = next
        setZoom(next)
        setPan((current) => zoomPan(current, previous, next, cursor, { width: rect.width, height: rect.height }))
      } else {
        setPan((current) => ({ x: current.x - event.deltaX, y: current.y - event.deltaY }))
      }
    }
    element.addEventListener('wheel', onWheel, { passive: false })
    return () => element.removeEventListener('wheel', onWheel)
  }, [])

  useImperativeHandle(
    ref,
    () => ({
      zoomIn: () => {
        const next = Math.min(MAX_ZOOM, zoomRef.current * 1.2)
        zoomRef.current = next
        setZoom(next)
      },
      zoomOut: () => {
        const next = Math.max(MIN_ZOOM, zoomRef.current / 1.2)
        zoomRef.current = next
        setZoom(next)
      },
      fit: () => {
        zoomRef.current = 1
        setZoom(1)
        setPan({ x: 0, y: 0 })
      },
    }),
    [],
  )

  const rotated = displayDimensions(baseSize.width, baseSize.height, sheet.rotation)
  const fit = fitScale(stageSize.width, stageSize.height, rotated.width, rotated.height, 34)
  const renderScale = fit * zoom

  useEffect(() => {
    if (!document || !canvasRef.current) return
    let active = true
    setRendering(true)
    setRenderError(null)
    ;(async () => {
      try {
        const page = await document.getPage(sheet.page_number)
        const base = page.getViewport({ scale: 1, rotation: 0 })
        if (!active) return
        setBaseSize({ width: base.width, height: base.height })
        const nextViewport = page.getViewport({ scale: renderScale, rotation: sheet.rotation })
        const canvas = canvasRef.current
        if (!canvas) return
        const dpr = Math.min(window.devicePixelRatio || 1, 2)
        canvas.width = Math.max(1, Math.round(nextViewport.width * dpr))
        canvas.height = Math.max(1, Math.round(nextViewport.height * dpr))
        canvas.style.width = `${nextViewport.width}px`
        canvas.style.height = `${nextViewport.height}px`
        const context = canvas.getContext('2d')
        if (!context) throw new Error('Canvas is unavailable.')
        context.save()
        context.fillStyle = '#ffffff'
        context.fillRect(0, 0, canvas.width, canvas.height)
        context.restore()
        await page.render({
          canvas,
          canvasContext: context,
          viewport: nextViewport,
          transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined,
        }).promise
        if (!active) return
        setViewport(nextViewport)
        setRendering(false)
      } catch (cause) {
        if (!active) return
        setRenderError(cause instanceof Error ? cause.message : 'The page could not be rendered.')
        setRendering(false)
      }
    })()
    return () => {
      active = false
    }
  }, [document, sheet.page_number, sheet.rotation, renderScale])

  const toNormalised = useCallback(
    (clientX: number, clientY: number): Point | null => {
      const canvas = canvasRef.current
      if (!canvas || !viewport) return null
      const rect = canvas.getBoundingClientRect()
      const [pdfX, pdfY] = viewport.convertToPdfPoint(clientX - rect.left, clientY - rect.top)
      return pdfToNormalised(pdfX, pdfY, baseSize.width, baseSize.height)
    },
    [viewport, baseSize],
  )

  const toScreen = useCallback(
    (point: Point): Point | null => {
      if (!viewport) return null
      const pdf = normalisedToPdf(point, baseSize.width, baseSize.height)
      const [x, y] = viewport.convertToViewportPoint(pdf.x, pdf.y)
      return { x, y }
    },
    [viewport, baseSize],
  )

  const viewWidth = viewport?.width ?? rotated.width * renderScale
  const viewHeight = viewport?.height ?? rotated.height * renderScale
  const left = (stageSize.width - viewWidth) / 2 + pan.x
  const top = (stageSize.height - viewHeight) / 2 + pan.y

  const onPointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      panX: pan.x,
      panY: pan.y,
      moved: false,
    }
    event.currentTarget.setPointerCapture(event.pointerId)
  }

  const onPointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current
    if (!drag) return
    const dx = event.clientX - drag.startX
    const dy = event.clientY - drag.startY
    if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 4) return
    drag.moved = true
    setDragging(true)
    setPan({ x: drag.panX + dx, y: drag.panY + dy })
  }

  const onPointerUp = (event: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current
    dragRef.current = null
    setDragging(false)
    if (!drag || drag.moved) return
    if (tool !== 'select') {
      const point = toNormalised(event.clientX, event.clientY)
      if (point) onCreateEntity(point)
      return
    }
    onSelectEntity(null)
  }

  const walls = entities.filter(
    (entity) => entity.category === 'wall' && entity.points.length > 1,
  )

  const hint =
    tool === 'door' || tool === 'window'
      ? `Click the drawing to mark ${tool === 'door' ? 'a door' : 'a window'}${
          activeItemLabel ? ` · links to ${activeItemLabel}` : ' · no active bill row'
        }`
      : selectedItemId
        ? 'Linked markers highlighted · Esc clears selection'
        : null

  return (
    <div
      ref={stageRef}
      className={`canvas-stage${tool !== 'select' ? ' annotating' : ''}${dragging ? ' panning' : ''}`}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={() => {
        dragRef.current = null
        setDragging(false)
      }}
      role="application"
      aria-label={`Drawing viewer for ${sheet.full_label}`}
    >
      {error || renderError ? (
        <EmptyState
          icon={<AlertTriangle size={18} />}
          title="The drawing could not be rendered"
          description={error ?? renderError ?? 'Try reopening the sheet.'}
          action={
            <button type="button" className="btn" onClick={retry}>
              Try again
            </button>
          }
        />
      ) : null}

      {!error && !renderError && (loading || (rendering && !viewport)) ? (
        <div className="viewer-loading">
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
            <span className="spinner" /> Loading drawing…
          </span>
        </div>
      ) : null}

      {!error && !renderError ? (
        <div
          className="page-wrap"
          style={{
            transform: `translate(${left}px, ${top}px)`,
            width: viewWidth,
            height: viewHeight,
          }}
        >
          <canvas ref={canvasRef} className="page-canvas" aria-label={sheet.full_label} />
          {viewport ? (
            <svg
              className="overlay"
              width={viewWidth}
              height={viewHeight}
              viewBox={`0 0 ${viewWidth} ${viewHeight}`}
              aria-hidden="true"
            >
              {walls.map((entity) => {
                const points = entity.points
                  .map(([x, y]) => toScreen({ x, y }))
                  .filter((point): point is Point => point !== null)
                  .map((point) => `${point.x},${point.y}`)
                  .join(' ')
                return (
                  <polyline
                    key={entity.id}
                    points={points}
                    fill="none"
                    stroke="#4b5563"
                    strokeWidth={2}
                    strokeDasharray="5 3"
                    opacity={selectedItemId && entity.boq_item_id !== selectedItemId ? 0.3 : 0.9}
                  />
                )
              })}
              {entities
                .filter((entity) => entity.x !== null && entity.y !== null)
                .map((entity) => {
                  if (entity.x === null || entity.y === null) return null
                  const position = toScreen({ x: entity.x, y: entity.y })
                  if (!position) return null
                  const linkedToActive = selectedItemId ? entity.boq_item_id === selectedItemId : false
                  return (
                    <Marker
                      key={entity.id}
                      entity={entity}
                      position={position}
                      selected={entity.id === selectedEntityId}
                      highlighted={Boolean(selectedItemId && linkedToActive)}
                      dimmed={Boolean(selectedItemId && !linkedToActive)}
                      unlinked={!entity.boq_item_id}
                      toNormalised={toNormalised}
                      toScreen={toScreen}
                      onSelect={onSelectEntity}
                      onMove={onMoveEntity}
                    />
                  )
                })}
            </svg>
          ) : null}
        </div>
      ) : null}

      {hint ? (
        <div className="stage-hint">
          <MousePointerClick size={11} style={{ display: 'inline', verticalAlign: -1, marginRight: 5 }} />
          {hint}
        </div>
      ) : null}
    </div>
  )
})

function Marker({
  entity,
  position,
  selected,
  highlighted,
  dimmed,
  unlinked,
  toNormalised,
  toScreen,
  onSelect,
  onMove,
}: {
  entity: Entity
  position: Point
  selected: boolean
  highlighted: boolean
  dimmed: boolean
  unlinked: boolean
  toNormalised: (clientX: number, clientY: number) => Point | null
  toScreen: (point: Point) => Point | null
  onSelect: (entityId: string) => void
  onMove: (entityId: string, point: Point) => void
}) {
  const [preview, setPreview] = useState<Point | null>(null)
  const dragging = useRef(false)
  const previewRef = useRef<Point | null>(null)
  const moved = useRef(false)

  const display = (preview ? toScreen(preview) : null) ?? position
  const classes = [
    'marker',
    `marker-${entity.category}`,
    selected ? 'selected' : '',
    highlighted ? 'highlighted' : '',
    dimmed ? 'dimmed' : '',
    unlinked ? 'unlinked' : '',
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <g
      className={classes}
      transform={`translate(${display.x}, ${display.y})`}
      onPointerDown={(event) => {
        event.stopPropagation()
        ;(event.currentTarget as SVGGElement).setPointerCapture(event.pointerId)
        dragging.current = true
        moved.current = false
        previewRef.current = null
        setPreview(null)
        onSelect(entity.id)
      }}
      onPointerMove={(event) => {
        if (!dragging.current) return
        const point = toNormalised(event.clientX, event.clientY)
        if (!point) return
        const current = previewRef.current
        if (!current || Math.abs(current.x - point.x) + Math.abs(current.y - point.y) > 0.001) {
          moved.current = true
        }
        previewRef.current = point
        setPreview(point)
      }}
      onPointerUp={(event) => {
        event.stopPropagation()
        const point = previewRef.current
        dragging.current = false
        setPreview(null)
        previewRef.current = null
        if (moved.current && point) onMove(entity.id, point)
      }}
      onPointerCancel={() => {
        dragging.current = false
        setPreview(null)
        previewRef.current = null
      }}
    >
      {highlighted || selected ? <circle className="marker-ring" r={selected ? 16 : 14} /> : null}
      <circle className="marker-shape" r={8.5} />
      <text className="marker-label" y={0.5}>
        {entity.type_code.slice(0, 3)}
      </text>
      {selected || highlighted ? (
        <text className="marker-caption" y={24}>
          {entity.reference}
        </text>
      ) : null}
    </g>
  )
}
