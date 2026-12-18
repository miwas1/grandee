import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from 'react'
import type { PDFPageProxy, RenderTask } from 'pdfjs-dist'
import { AlertTriangle, MousePointerClick } from 'lucide-react'

import type { AnnotationTool, Entity, FocusRequest, NormPoint, Sheet, Tool } from '../api/types'
import {
  canvasPixelRatio,
  displayDimensions,
  effectiveRotation,
  fitScale,
  isCancelledRender,
  normalisedToViewport,
  pageBoxFromSize,
  pageBoxFromView,
  viewportToNormalised,
  zoomPan,
  type PageBox,
  type Point,
} from '../lib/coordinates'
import { MIN_AXIS_DRAG_PX, snapAxis } from '../lib/grid'
import { usePdfDocument } from '../lib/pdf'
import { cleanTrace, focusTransform, traceHint, traceReady, type TraceKind } from '../lib/references'
import { GridOverlay, type GridLayerProps } from './GridOverlay'
import { BenchmarkOverlay, type BenchmarkDraft, type BenchmarkLayerProps } from './BenchmarkOverlay'
import { DetectorOverlay, type DetectorLayerProps } from './DetectorOverlay'
import { SimilarityOverlay, type SimilarityDraft, type SimilarityLayerProps } from './SimilarityOverlay'
import { ReviewOverlay, type ReviewLayerProps } from './ReviewOverlay'
import { WallSuggestionOverlay, type WallSuggestionDraft, type WallSuggestionLayerProps } from './WallSuggestionOverlay'
import { HostSuggestionOverlay, type HostSuggestionDraft, type HostSuggestionLayerProps } from './HostSuggestionOverlay'
import { RoomProposalOverlay, type RoomProposalDraft, type RoomProposalLayerProps } from './RoomProposalOverlay'
import { ScheduleOverlay, type ScheduleDraft, type ScheduleLayerProps } from './ScheduleOverlay'
import { DimensionOverlay, type DimensionDraft, type DimensionHover, type DimensionLayerProps } from './DimensionOverlay'
import { nearestSnap } from '../lib/dimensions'
import { DRAWING_TOOLS } from '../hooks/useSimilarityWorkspace'
import { EmptyState } from './ui'
import { MeasureHighlightOverlay } from './MeasuredBoqPanels'
import type { MeasureHighlight } from '../api/types'

type Viewport = ReturnType<PDFPageProxy['getViewport']>

export interface StageHandle {
  zoomIn: () => void
  zoomOut: () => void
  fit: () => void
  displayRotation: () => number | null
  /** A screen-space vector (CSS px) expressed in normalised page units. */
  screenVectorToNormalised: (dx: number, dy: number) => [number, number] | null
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
  gridLayer: GridLayerProps
  /** Directions (degrees on the page) that a drawn axis snaps to with Shift. */
  snapAngles: number[]
  onCreateAxis: (start: NormPoint, end: NormPoint) => void
  /** Finish a traced wall polyline or area polygon. */
  onCreateTraced: (kind: TraceKind, points: NormPoint[]) => void
  /** Zoom to part of this sheet (from a bill reference). */
  focus: FocusRequest | null
  /** Benchmark annotation overlay and drawing tools (only while the panel is open). */
  benchmarkLayer?: BenchmarkLayerProps | null
  /** Detector lab overlay (only while the detector panel is open). */
  detectorLayer?: DetectorLayerProps | null
  /** Find Similar overlay and drawing tools (only while its panel is open). */
  similarityLayer?: SimilarityLayerProps | null
  /** Outline of the region or empty cell being reviewed (only while Review is open). */
  reviewLayer?: ReviewLayerProps | null
  /** Vector wall suggestion proposals and region selection (only while Walls is open). */
  wallLayer?: WallSuggestionLayerProps | null
  referenceExtent?: {
    selecting: boolean
    box: number[] | null
    onSelect: (box: number[]) => void
    onCancel: () => void
  }
  /** Opening host proposals and region selection (only while Hosts is open). */
  hostLayer?: HostSuggestionLayerProps | null
  /** Room proposals and region selection (only while Rooms is open). */
  roomLayer?: RoomProposalLayerProps | null
  /** Schedule extraction region/guides/records (only while Schedules is open). */
  scheduleLayer?: ScheduleLayerProps | null
  /** Day 5 dimensions, measurement and calibration tools (only while Dimensions is open). */
  dimensionLayer?: DimensionLayerProps | null
  /** Entities that contribute to the selected bill row (distinct from selection). */
  highlightedEntityIds?: string[]
  /** Highest-priority hint while a correction mode (e.g. merge pick) is active. */
  correctionHint?: string | null
  /** Disable marker dragging while picking a merge target. */
  lockMarkers?: boolean
  /** Day 5: drawing geometry behind a selected measurement operand. */
  measureHighlight?: MeasureHighlight | null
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
    gridLayer,
    snapAngles,
    onCreateAxis,
    onCreateTraced,
    focus,
    benchmarkLayer,
    detectorLayer,
    similarityLayer,
    reviewLayer,
    wallLayer,
    referenceExtent,
    hostLayer,
    roomLayer,
    scheduleLayer,
    dimensionLayer,
    highlightedEntityIds,
    measureHighlight,
    correctionHint,
    lockMarkers,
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
  // The viewport and page box are stored together with the sheet they belong
  // to, so markers are never positioned with another sheet's transform.
  const [rendered, setRendered] = useState<{ sheetId: string; viewport: Viewport; box: PageBox } | null>(null)
  const [pageInfo, setPageInfo] = useState<{ sheetId: string; box: PageBox; rotate: number } | null>(null)
  const [rendering, setRendering] = useState(false)
  const [renderError, setRenderError] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)
  const [draftAxis, setDraftAxis] = useState<{ start: NormPoint; end: NormPoint } | null>(null)
  const draftRef = useRef<{ pointerId: number; start: NormPoint; startX: number; startY: number } | null>(null)
  const [benchDraft, setBenchDraft] = useState<BenchmarkDraft | null>(null)
  const benchDraftRef = useRef<{ pointerId: number; start: NormPoint; startX: number; startY: number } | null>(null)
  const [simDraft, setSimDraft] = useState<SimilarityDraft | null>(null)
  const simDraftRef = useRef<{ start: NormPoint; startX: number; startY: number } | null>(null)
  const [wallDraft, setWallDraft] = useState<WallSuggestionDraft | null>(null)
  const wallDraftRef = useRef<{ start: NormPoint; startX: number; startY: number } | null>(null)
  const [hostDraft, setHostDraft] = useState<HostSuggestionDraft | null>(null)
  const hostDraftRef = useRef<{ start: NormPoint; startX: number; startY: number } | null>(null)
  const [roomDraft, setRoomDraft] = useState<RoomProposalDraft | null>(null)
  const roomDraftRef = useRef<{ start: NormPoint; startX: number; startY: number } | null>(null)
  const [scheduleDraft, setScheduleDraft] = useState<ScheduleDraft | null>(null)
  const scheduleDraftRef = useRef<{ start: NormPoint; startX: number; startY: number } | null>(null)
  const [dimDraft, setDimDraft] = useState<DimensionDraft | null>(null)
  const dimDraftRef = useRef<{ start: NormPoint; startX: number; startY: number } | null>(null)
  const [dimHover, setDimHover] = useState<DimensionHover | null>(null)
  const regionPicker = referenceExtent?.selecting
    ? { onDrawRegion: referenceExtent.onSelect, onCancelRegion: referenceExtent.onCancel }
    : wallLayer?.tool === 'region' ? wallLayer : null
  const regionPicking = Boolean(regionPicker)
  const dimMode = dimensionLayer?.tool.mode ?? 'none'
  const dimRegion = dimMode === 'region'
  const dimPointTool = dimMode === 'measure' || dimMode === 'calibrate' || dimMode === 'check' || dimMode === 'move'
  const similarityDrawing = Boolean(similarityLayer && DRAWING_TOOLS.includes(similarityLayer.tool))
  const renderTaskRef = useRef<RenderTask | null>(null)
  // Latest rendered viewport, read by imperative helpers outside render.
  const renderedRef = useRef<{ sheetId: string; viewport: Viewport; box: PageBox } | null>(null)
  const [attempt, setAttempt] = useState(0)
  // Wall / area tracing: clicked vertices plus the live cursor position.
  const [trace, setTrace] = useState<NormPoint[]>([])
  const [hover, setHover] = useState<NormPoint | null>(null)
  const tracing: TraceKind | null = tool === 'wall' || tool === 'area' ? tool : null
  const appliedFocus = useRef(0)

  const { document, loading, error, retry } = usePdfDocument(sheet.drawing_id)

  const handleRetry = useCallback(() => {
    setRenderError(null)
    setPageInfo(null)
    setAttempt((value) => value + 1)
    retry()
  }, [retry])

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
      displayRotation: () => renderedRef.current?.viewport.rotation ?? null,
      screenVectorToNormalised: (dx: number, dy: number) => {
        const current = renderedRef.current
        if (!current) return null
        const cx = current.viewport.width / 2
        const cy = current.viewport.height / 2
        const a = viewportToNormalised(current.viewport, current.box, cx, cy)
        const b = viewportToNormalised(current.viewport, current.box, cx + dx, cy + dy)
        return [b.x - a.x, b.y - a.y]
      },
    }),
    [],
  )

  // Load page geometry (box + intrinsic rotation) once per sheet.
  useEffect(() => {
    if (!document) return
    let active = true
    document
      .getPage(sheet.page_number)
      .then((page) => {
        if (active) setPageInfo({ sheetId: sheet.id, box: pageBoxFromView(page.view), rotate: page.rotate })
      })
      .catch((cause: unknown) => {
        if (active) setRenderError(cause instanceof Error ? cause.message : 'The page could not be read.')
      })
    return () => {
      active = false
    }
  }, [document, sheet.id, sheet.page_number, attempt])

  const info = pageInfo?.sheetId === sheet.id ? pageInfo : null
  const box = info?.box ?? pageBoxFromSize(sheet.width_pt, sheet.height_pt)
  const rotation = effectiveRotation(info?.rotate ?? 0, sheet.rotation)
  const rotated = displayDimensions(box.width, box.height, rotation)
  const fit = fitScale(stageSize.width, stageSize.height, rotated.width, rotated.height, 34)
  const renderScale = fit * zoom

  useEffect(() => {
    if (!document || !info || !canvasRef.current) return
    let active = true
    setRendering(true)
    setRenderError(null)
    ;(async () => {
      try {
        const page = await document.getPage(sheet.page_number)
        if (!active) return
        const nextViewport = page.getViewport({ scale: renderScale, rotation })
        const canvas = canvasRef.current
        if (!canvas) return
        // Never draw into a canvas that another render still owns.
        if (renderTaskRef.current) {
          renderTaskRef.current.cancel()
          try {
            await renderTaskRef.current.promise
          } catch {
            /* cancelled */
          }
          if (!active) return
        }
        const ratio = canvasPixelRatio(nextViewport.width, nextViewport.height, window.devicePixelRatio)
        canvas.width = Math.max(1, Math.floor(nextViewport.width * ratio))
        canvas.height = Math.max(1, Math.floor(nextViewport.height * ratio))
        canvas.style.width = `${nextViewport.width}px`
        canvas.style.height = `${nextViewport.height}px`
        const context = canvas.getContext('2d')
        if (!context) throw new Error('Canvas is unavailable.')
        context.save()
        context.fillStyle = '#ffffff'
        context.fillRect(0, 0, canvas.width, canvas.height)
        context.restore()
        const task = page.render({
          canvas,
          canvasContext: context,
          viewport: nextViewport,
          transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : undefined,
        })
        renderTaskRef.current = task
        await task.promise
        if (renderTaskRef.current === task) renderTaskRef.current = null
        if (!active) return
        setRendered({ sheetId: sheet.id, viewport: nextViewport, box: info.box })
        setRendering(false)
      } catch (cause) {
        if (!active || isCancelledRender(cause)) return
        setRenderError(cause instanceof Error ? cause.message : 'The page could not be rendered.')
        setRendering(false)
      }
    })()
    return () => {
      active = false
      renderTaskRef.current?.cancel()
    }
  }, [document, info, sheet.id, sheet.page_number, rotation, renderScale, attempt])

  const current = rendered?.sheetId === sheet.id ? rendered : null
  const viewport = current?.viewport ?? null
  useEffect(() => {
    renderedRef.current = current
  }, [current])

  const toNormalised = useCallback(
    (clientX: number, clientY: number): Point | null => {
      const canvas = canvasRef.current
      if (!canvas || !current) return null
      const rect = canvas.getBoundingClientRect()
      return viewportToNormalised(current.viewport, current.box, clientX - rect.left, clientY - rect.top)
    },
    [current],
  )

  const toScreen = useCallback(
    (point: Point): Point | null => {
      if (!current) return null
      return normalisedToViewport(current.viewport, current.box, point)
    },
    [current],
  )

  useEffect(() => {
    setTrace([])
    setHover(null)
  }, [tool, sheet.id])

  useEffect(() => {
    benchDraftRef.current = null
    setBenchDraft(null)
  }, [benchmarkLayer?.tool, sheet.id])

  useEffect(() => {
    simDraftRef.current = null
    setSimDraft(null)
  }, [similarityLayer?.tool, sheet.id])

  useEffect(() => {
    wallDraftRef.current = null
    setWallDraft(null)
  }, [regionPicking, sheet.id])

  useEffect(() => {
    if (!regionPicker) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopImmediatePropagation()
        wallDraftRef.current = null
        setWallDraft(null)
        regionPicker.onCancelRegion()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [regionPicker])

  useEffect(() => {
    hostDraftRef.current = null
    setHostDraft(null)
  }, [hostLayer?.tool, sheet.id])

  useEffect(() => {
    if (!hostLayer || hostLayer.tool !== 'region') return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopImmediatePropagation()
        hostDraftRef.current = null
        setHostDraft(null)
        hostLayer.onCancelRegion()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [hostLayer])

  useEffect(() => {
    roomDraftRef.current = null
    setRoomDraft(null)
  }, [roomLayer?.tool, sheet.id])

  useEffect(() => {
    if (!roomLayer || roomLayer.tool !== 'region') return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopImmediatePropagation()
        roomDraftRef.current = null
        setRoomDraft(null)
        roomLayer.onCancelRegion()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [roomLayer])

  useEffect(() => {
    scheduleDraftRef.current = null
    setScheduleDraft(null)
  }, [scheduleLayer?.tool, sheet.id])

  useEffect(() => {
    if (!scheduleLayer || scheduleLayer.tool !== 'region') return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopImmediatePropagation()
        scheduleDraftRef.current = null
        setScheduleDraft(null)
        scheduleLayer.onCancelRegion()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [scheduleLayer])

  useEffect(() => {
    dimDraftRef.current = null
    setDimDraft(null)
    setDimHover(null)
  }, [dimMode, sheet.id])

  // Dimension tools: Enter finishes, Backspace removes the last point, Esc
  // cancels. Captured so marker shortcuts never fire while measuring.
  useEffect(() => {
    if (!dimensionLayer || (!dimPointTool && !dimRegion)) return
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null
      if (target && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopImmediatePropagation()
        dimDraftRef.current = null
        setDimDraft(null)
        dimensionLayer.onCancel()
      } else if (dimPointTool && event.key === 'Enter') {
        event.preventDefault()
        event.stopImmediatePropagation()
        dimensionLayer.onFinish()
      } else if (dimPointTool && (event.key === 'Backspace' || event.key === 'Delete')) {
        event.preventDefault()
        event.stopImmediatePropagation()
        dimensionLayer.onUndo()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [dimensionLayer, dimPointTool, dimRegion])

  const dimTarget = (event: React.PointerEvent<HTMLDivElement>): DimensionHover | null => {
    if (!dimensionLayer) return null
    const point = toNormalised(event.clientX, event.clientY)
    if (!point) return null
    // Alt temporarily disables snapping; the panel toggle disables it fully.
    const snap = dimensionLayer.snapping && !event.altKey ? nearestSnap(point, dimensionLayer.snaps, toScreen, 10) : null
    return { point: snap ? [snap.point[0], snap.point[1]] : [point.x, point.y], snap }
  }

  const finishTrace = useCallback(() => {
    if (!tracing) return
    const points = cleanTrace(trace)
    if (!traceReady(tracing, points)) return
    onCreateTraced(tracing, points)
    setTrace([])
    setHover(null)
  }, [tracing, trace, onCreateTraced])

  // Enter finishes, Backspace removes the last point. Captured so the
  // marker Delete shortcut never fires while tracing.
  useEffect(() => {
    if (!tracing) return
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null
      if (target && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable)) return
      if (event.key === 'Enter') {
        event.preventDefault()
        event.stopImmediatePropagation()
        finishTrace()
      } else if (event.key === 'Backspace' || event.key === 'Delete') {
        event.preventDefault()
        event.stopImmediatePropagation()
        setTrace((points) => points.slice(0, -1))
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [tracing, finishTrace])

  // Jump to an entity once its sheet has rendered.
  useEffect(() => {
    if (!focus || focus.nonce === appliedFocus.current) return
    if (focus.sheetId !== sheet.id || !current || current.sheetId !== sheet.id || !stageSize.width) return
    appliedFocus.current = focus.nonce
    const next = focusTransform(
      focus.box,
      (point) => normalisedToViewport(current.viewport, current.box, point),
      { width: current.viewport.width, height: current.viewport.height, scale: current.viewport.scale },
      fit,
      stageSize,
    )
    zoomRef.current = next.zoom
    setZoom(next.zoom)
    setPan(next.pan)
  }, [focus, current, sheet.id, fit, stageSize])

  const tracePoint = (event: React.PointerEvent<HTMLDivElement>): NormPoint | null => {
    const point = toNormalised(event.clientX, event.clientY)
    if (!point) return null
    const raw: NormPoint = [point.x, point.y]
    const last = trace[trace.length - 1]
    return event.shiftKey && last ? snapAxis(last, raw, sheet.width_pt, sheet.height_pt, snapAngles) : raw
  }

  const viewWidth = viewport?.width ?? rotated.width * renderScale
  const viewHeight = viewport?.height ?? rotated.height * renderScale
  const left = (stageSize.width - viewWidth) / 2 + pan.x
  const top = (stageSize.height - viewHeight) / 2 + pan.y

  const draftEnd = (event: React.PointerEvent<HTMLDivElement>, start: NormPoint): NormPoint | null => {
    const point = toNormalised(event.clientX, event.clientY)
    if (!point) return null
    const end: NormPoint = [point.x, point.y]
    return event.shiftKey ? snapAxis(start, end, sheet.width_pt, sheet.height_pt, snapAngles) : end
  }

  const onPointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return
    if (dimensionLayer && dimRegion) {
      const point = toNormalised(event.clientX, event.clientY)
      if (!point) return
      const start: NormPoint = [point.x, point.y]
      dimDraftRef.current = { start, startX: event.clientX, startY: event.clientY }
      setDimDraft({ start, end: start })
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }
    if (scheduleLayer && scheduleLayer.tool === 'region') {
      const point = toNormalised(event.clientX, event.clientY)
      if (!point) return
      const start: NormPoint = [point.x, point.y]
      scheduleDraftRef.current = { start, startX: event.clientX, startY: event.clientY }
      setScheduleDraft({ start, end: start })
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }
    if (roomLayer && roomLayer.tool === 'region') {
      const point = toNormalised(event.clientX, event.clientY)
      if (!point) return
      const start: NormPoint = [point.x, point.y]
      roomDraftRef.current = { start, startX: event.clientX, startY: event.clientY }
      setRoomDraft({ start, end: start })
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }
    if (hostLayer && hostLayer.tool === 'region') {
      const point = toNormalised(event.clientX, event.clientY)
      if (!point) return
      const start: NormPoint = [point.x, point.y]
      hostDraftRef.current = { start, startX: event.clientX, startY: event.clientY }
      setHostDraft({ start, end: start })
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }
    if (regionPicking) {
      const point = toNormalised(event.clientX, event.clientY)
      if (!point) return
      const start: NormPoint = [point.x, point.y]
      wallDraftRef.current = { start, startX: event.clientX, startY: event.clientY }
      setWallDraft({ start, end: start })
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }
    if (similarityDrawing && similarityLayer) {
      const point = toNormalised(event.clientX, event.clientY)
      if (!point) return
      const start: NormPoint = [point.x, point.y]
      simDraftRef.current = { start, startX: event.clientX, startY: event.clientY }
      setSimDraft({ start, end: start, tool: similarityLayer.tool })
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }
    if (benchmarkLayer && benchmarkLayer.tool !== 'select') {
      const point = toNormalised(event.clientX, event.clientY)
      if (!point) return
      const start: NormPoint = [point.x, point.y]
      benchDraftRef.current = {
        pointerId: event.pointerId,
        start,
        startX: event.clientX,
        startY: event.clientY,
      }
      setBenchDraft({ start, end: start, tool: benchmarkLayer.tool })
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }
    if (tool === 'axis') {
      const point = toNormalised(event.clientX, event.clientY)
      if (!point) return
      const start: NormPoint = [point.x, point.y]
      draftRef.current = { pointerId: event.pointerId, start, startX: event.clientX, startY: event.clientY }
      setDraftAxis({ start, end: start })
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }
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
    if (tracing && !dragRef.current?.moved) setHover(tracePoint(event))
    if (dimPointTool && !dragRef.current?.moved) setDimHover(dimTarget(event))
    const dimActive = dimDraftRef.current
    if (dimActive) {
      const point = toNormalised(event.clientX, event.clientY)
      if (point) setDimDraft({ start: dimActive.start, end: [point.x, point.y] })
      return
    }
    const scheduleActive = scheduleDraftRef.current
    if (scheduleActive) {
      const point = toNormalised(event.clientX, event.clientY)
      if (point) setScheduleDraft({ start: scheduleActive.start, end: [point.x, point.y] })
      return
    }
    const roomActive = roomDraftRef.current
    if (roomActive) {
      const point = toNormalised(event.clientX, event.clientY)
      if (point) setRoomDraft({ start: roomActive.start, end: [point.x, point.y] })
      return
    }
    const hostActive = hostDraftRef.current
    if (hostActive) {
      const point = toNormalised(event.clientX, event.clientY)
      if (point) setHostDraft({ start: hostActive.start, end: [point.x, point.y] })
      return
    }
    const wallActive = wallDraftRef.current
    if (wallActive) {
      const point = toNormalised(event.clientX, event.clientY)
      if (point) setWallDraft({ start: wallActive.start, end: [point.x, point.y] })
      return
    }
    const simActive = simDraftRef.current
    if (simActive && similarityLayer) {
      const point = toNormalised(event.clientX, event.clientY)
      if (point) setSimDraft({ start: simActive.start, end: [point.x, point.y], tool: similarityLayer.tool })
      return
    }
    const benchDraftActive = benchDraftRef.current
    if (benchDraftActive) {
      const point = toNormalised(event.clientX, event.clientY)
      if (point) {
        setBenchDraft({
          start: benchDraftActive.start,
          end: [point.x, point.y],
          tool: benchmarkLayer?.tool ?? 'select',
        })
      }
      return
    }
    const draft = draftRef.current
    if (draft) {
      const end = draftEnd(event, draft.start)
      if (end) setDraftAxis({ start: draft.start, end })
      return
    }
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
    const dimActive = dimDraftRef.current
    if (dimActive) {
      dimDraftRef.current = null
      setDimDraft(null)
      const point = toNormalised(event.clientX, event.clientY)
      const distance = Math.hypot(event.clientX - dimActive.startX, event.clientY - dimActive.startY)
      if (!dimensionLayer || !point || distance < 4) return
      const bbox = [
        Math.min(dimActive.start[0], point.x),
        Math.min(dimActive.start[1], point.y),
        Math.max(dimActive.start[0], point.x),
        Math.max(dimActive.start[1], point.y),
      ]
      if (bbox[2] - bbox[0] > 0.002 && bbox[3] - bbox[1] > 0.002) dimensionLayer.onDrawRegion(bbox)
      return
    }
    const scheduleActive = scheduleDraftRef.current
    if (scheduleActive) {
      scheduleDraftRef.current = null
      setScheduleDraft(null)
      const point = toNormalised(event.clientX, event.clientY)
      const distance = Math.hypot(event.clientX - scheduleActive.startX, event.clientY - scheduleActive.startY)
      if (!scheduleLayer || !point || distance < 4) return
      const bbox = [
        Math.min(scheduleActive.start[0], point.x),
        Math.min(scheduleActive.start[1], point.y),
        Math.max(scheduleActive.start[0], point.x),
        Math.max(scheduleActive.start[1], point.y),
      ]
      if (bbox[2] - bbox[0] > 0.002 && bbox[3] - bbox[1] > 0.002) scheduleLayer.onDrawRegion(bbox)
      return
    }
    const roomActive = roomDraftRef.current
    if (roomActive) {
      roomDraftRef.current = null
      setRoomDraft(null)
      const point = toNormalised(event.clientX, event.clientY)
      const distance = Math.hypot(event.clientX - roomActive.startX, event.clientY - roomActive.startY)
      if (!roomLayer || !point || distance < 4) return
      const bbox = [
        Math.min(roomActive.start[0], point.x),
        Math.min(roomActive.start[1], point.y),
        Math.max(roomActive.start[0], point.x),
        Math.max(roomActive.start[1], point.y),
      ]
      if (bbox[2] - bbox[0] > 0.002 && bbox[3] - bbox[1] > 0.002) roomLayer.onDrawRegion(bbox)
      return
    }
    const hostActive = hostDraftRef.current
    if (hostActive) {
      hostDraftRef.current = null
      setHostDraft(null)
      const point = toNormalised(event.clientX, event.clientY)
      const distance = Math.hypot(event.clientX - hostActive.startX, event.clientY - hostActive.startY)
      if (!hostLayer || !point || distance < 4) return
      const bbox = [
        Math.min(hostActive.start[0], point.x),
        Math.min(hostActive.start[1], point.y),
        Math.max(hostActive.start[0], point.x),
        Math.max(hostActive.start[1], point.y),
      ]
      if (bbox[2] - bbox[0] > 0.002 && bbox[3] - bbox[1] > 0.002) hostLayer.onDrawRegion(bbox)
      return
    }
    const wallActive = wallDraftRef.current
    if (wallActive) {
      wallDraftRef.current = null
      setWallDraft(null)
      const point = toNormalised(event.clientX, event.clientY)
      const distance = Math.hypot(event.clientX - wallActive.startX, event.clientY - wallActive.startY)
      if (!regionPicker || !point || distance < 4) return
      const bbox = [
        Math.min(wallActive.start[0], point.x),
        Math.min(wallActive.start[1], point.y),
        Math.max(wallActive.start[0], point.x),
        Math.max(wallActive.start[1], point.y),
      ]
      if (bbox[2] - bbox[0] > 0.002 && bbox[3] - bbox[1] > 0.002) regionPicker.onDrawRegion(bbox)
      return
    }
    const simActive = simDraftRef.current
    if (simActive) {
      simDraftRef.current = null
      setSimDraft(null)
      const point = toNormalised(event.clientX, event.clientY)
      const distance = Math.hypot(event.clientX - simActive.startX, event.clientY - simActive.startY)
      if (!similarityLayer || !point || distance < 4) return
      const bbox = [
        Math.min(simActive.start[0], point.x),
        Math.min(simActive.start[1], point.y),
        Math.max(simActive.start[0], point.x),
        Math.max(simActive.start[1], point.y),
      ]
      if (bbox[2] - bbox[0] > 0.002 && bbox[3] - bbox[1] > 0.002) similarityLayer.onDrawBox(similarityLayer.tool, bbox)
      return
    }
    const benchDraftActive = benchDraftRef.current
    if (benchDraftActive) {
      benchDraftRef.current = null
      setBenchDraft(null)
      const activeTool = benchmarkLayer?.tool
      const point = toNormalised(event.clientX, event.clientY)
      const distance = Math.hypot(
        event.clientX - benchDraftActive.startX,
        event.clientY - benchDraftActive.startY,
      )
      if (!benchmarkLayer || !activeTool || activeTool === 'select' || !point || distance < 4) return
      const start = benchDraftActive.start
      const end: NormPoint = [point.x, point.y]
      const bbox = [
        Math.min(start[0], end[0]),
        Math.min(start[1], end[1]),
        Math.max(start[0], end[0]),
        Math.max(start[1], end[1]),
      ]
      if (activeTool === 'door-bbox' || activeTool === 'window-bbox') {
        if (bbox[2] - bbox[0] > 0.001 && bbox[3] - bbox[1] > 0.001) {
          benchmarkLayer.onCreateBox(activeTool === 'door-bbox' ? 'door' : 'window', bbox)
        }
        return
      }
      if (activeTool === 'door-segment' || activeTool === 'window-segment') {
        if (Math.hypot(end[0] - start[0], end[1] - start[1]) > 0.002) {
          benchmarkLayer.onCreateSegment(
            activeTool === 'door-segment' ? 'door' : 'window',
            [
              [start[0], start[1]],
              [end[0], end[1]],
            ],
          )
        }
        return
      }
      if (activeTool === 'exclude') {
        if (bbox[2] - bbox[0] > 0.001 && bbox[3] - bbox[1] > 0.001) {
          benchmarkLayer.onCreateRegion(benchmarkLayer.excludeKind, bbox)
        }
        return
      }
      return
    }
    const draft = draftRef.current
    if (draft) {
      draftRef.current = null
      setDraftAxis(null)
      const end = draftEnd(event, draft.start)
      const distance = Math.hypot(event.clientX - draft.startX, event.clientY - draft.startY)
      if (end && distance >= MIN_AXIS_DRAG_PX) onCreateAxis(draft.start, end)
      return
    }
    const drag = dragRef.current
    dragRef.current = null
    setDragging(false)
    if (!drag || drag.moved) return
    if (dimensionLayer && dimPointTool) {
      const target = dimTarget(event)
      if (target) dimensionLayer.onAddPoint(target.point, target.snap)
      return
    }
    if (tool === 'door' || tool === 'window') {
      const point = toNormalised(event.clientX, event.clientY)
      if (point) onCreateEntity(point)
      return
    }
    if (tracing) {
      const point = tracePoint(event)
      if (point) setTrace((points) => [...points, point])
      return
    }
    onSelectEntity(null)
    gridLayer.onSelectAxis(null)
    benchmarkLayer?.onSelectObject(null)
    detectorLayer?.onSelectCandidate(null)
    similarityLayer?.onFocusMatch(null)
  }

  const traced = entities.filter(
    (entity) => (entity.category === 'wall' || entity.category === 'area') && entity.points.length > 1,
  )

  const benchmarkHint = (() => {
    const activeTool: AnnotationTool | undefined = benchmarkLayer?.tool
    if (!activeTool || activeTool === 'select') return null
    if (activeTool === 'door-bbox') return 'Drag a tight box around a door symbol · Esc cancels'
    if (activeTool === 'window-bbox') return 'Drag a tight box around a window symbol · Esc cancels'
    if (activeTool === 'door-segment') return 'Drag along a door opening to create an opening segment · Esc cancels'
    if (activeTool === 'window-segment') return 'Drag along a window opening to create an opening segment · Esc cancels'
    return 'Drag a rectangle over an excluded, legend, schedule or irrelevant region · Esc cancels'
  })()

  const detectorHint = detectorLayer
    ? 'Click a candidate to inspect it · colours show matched / false positive / duplicate / missed reference'
    : null

  const wallHint = referenceExtent?.selecting
    ? 'Drag a rectangle around one floor plan · Esc cancels'
    : wallLayer && wallLayer.tool === 'region'
      ? 'Drag a rectangle over the architectural plan region to suggest walls · Esc cancels'
      : null

  const hostHint =
    hostLayer && hostLayer.tool === 'region'
      ? 'Drag a rectangle over the plan region containing the openings · Esc cancels'
      : null

  const roomHint =
    roomLayer && roomLayer.tool === 'region'
      ? 'Drag a rectangle over the plan region to recover rooms · Esc cancels'
      : null

  const scheduleHint =
    scheduleLayer && scheduleLayer.tool === 'region'
      ? 'Drag a rectangle over the door/window schedule · Esc cancels'
      : null

  const dimensionHint = (() => {
    if (!dimensionLayer) return null
    const snapNote = dimensionLayer.snapping ? ' · hold Alt to place without snapping' : ' · snapping off'
    switch (dimensionLayer.tool.mode) {
      case 'region':
        return dimensionLayer.tool.purpose === 'extract'
          ? 'Drag a rectangle over the plan region to read its printed dimensions · Esc cancels'
          : 'Drag a rectangle over one viewport or plan region to calibrate it separately · Esc cancels'
      case 'measure':
        return `Click points to measure${snapNote} · Enter finishes · Backspace removes a point · Esc cancels`
      case 'calibrate':
        return `Click two points a known distance apart${snapNote} · Esc cancels`
      case 'check':
        return `Click two points of an independent known distance${snapNote} · Esc cancels`
      case 'move':
        return `Click the new position for the endpoint${snapNote} · Esc cancels`
      default:
        return null
    }
  })()

  const similarityHint = (() => {
    switch (similarityLayer?.tool) {
      case 'draw':
        return 'Drag a box around the whole symbol (leaf, swing and jambs) · Esc cancels'
      case 'pick':
        return 'Click a marker or a detected symbol to use it as the example · Esc cancels'
      case 'region':
        return 'Drag the part of the drawing to search · Esc cancels'
      case 'positive':
        return 'Drag a box around another occurrence to add a positive example · Esc cancels'
      case 'negative':
        return 'Drag a box around a recurring false match to add a negative example · Esc cancels'
      default:
        return similarityLayer ? 'Drag the boundary or its corners to adjust · click a result box to review it' : null
    }
  })()

  const contributingIds = new Set(highlightedEntityIds ?? [])
  const hint = correctionHint
    ? correctionHint
    : dimensionHint
    ? dimensionHint
    : scheduleHint
    ? scheduleHint
    : roomHint
    ? roomHint
    : hostHint
    ? hostHint
    : wallHint
    ? wallHint
    : tracing
    ? traceHint(tracing, cleanTrace(trace).length)
    : similarityLayer && similarityLayer.tool !== 'none'
      ? similarityHint
    : benchmarkHint
      ? benchmarkHint
      : detectorHint
      ? detectorHint
      : similarityHint
      ? similarityHint
      : tool === 'axis'
      ? 'Drag across the drawing to add a grid axis · Shift snaps to grid directions · Esc cancels'
      : tool === 'door' || tool === 'window'
      ? `Click the drawing to mark ${tool === 'door' ? 'a door' : 'a window'}${
          activeItemLabel ? ` · links to ${activeItemLabel}` : ' · no active bill row'
        }`
      : selectedItemId
        ? 'Linked markers highlighted · Esc clears selection'
        : null

  return (
    <div
      ref={stageRef}
      className={`canvas-stage${tool !== 'select' || similarityDrawing || regionPicking || Boolean(hostLayer && hostLayer.tool === 'region') || Boolean(roomLayer && roomLayer.tool === 'region') || Boolean(scheduleLayer && scheduleLayer.tool === 'region') || dimRegion || dimPointTool ? ' annotating' : ''}${tool === 'axis' ? ' drawing-axis' : ''}${dragging ? ' panning' : ''}`}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onDoubleClick={() => {
        if (tracing) finishTrace()
      }}
      onPointerLeave={() => {
        setHover(null)
        setDimHover(null)
      }}
      onPointerCancel={() => {
        dragRef.current = null
        draftRef.current = null
        benchDraftRef.current = null
        simDraftRef.current = null
        wallDraftRef.current = null
        hostDraftRef.current = null
        roomDraftRef.current = null
        scheduleDraftRef.current = null
        dimDraftRef.current = null
        setDimDraft(null)
        setDraftAxis(null)
        setBenchDraft(null)
        setSimDraft(null)
        setWallDraft(null)
        setHostDraft(null)
        setRoomDraft(null)
        setScheduleDraft(null)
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
            <button type="button" className="btn" onClick={handleRetry}>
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

      <div
        className="page-wrap"
        style={{
          transform: `translate(${left}px, ${top}px)`,
          width: viewWidth,
          height: viewHeight,
          visibility: error || renderError ? 'hidden' : 'visible',
        }}
        aria-hidden={Boolean(error || renderError)}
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
              <GridOverlay
                layer={gridLayer}
                draft={draftAxis}
                toScreen={toScreen}
                toNormalised={toNormalised}
                scale={viewport.scale}
              />
              {benchmarkLayer ? (
                <BenchmarkOverlay layer={benchmarkLayer} draft={benchDraft} toScreen={toScreen} />
              ) : null}
              {detectorLayer ? <DetectorOverlay layer={detectorLayer} toScreen={toScreen} /> : null}
              {similarityLayer ? (
                <SimilarityOverlay layer={similarityLayer} draft={simDraft} toScreen={toScreen} toNormalised={toNormalised} />
              ) : null}
              {reviewLayer ? <ReviewOverlay layer={reviewLayer} toScreen={toScreen} /> : null}
              {referenceExtent && (referenceExtent.box || (referenceExtent.selecting && wallDraft)) ? (() => {
                const box = referenceExtent.selecting && wallDraft ? [...wallDraft.start, ...wallDraft.end] : referenceExtent.box
                if (!box) return null
                const a = toScreen({ x: box[0], y: box[1] })
                const b = toScreen({ x: box[2], y: box[3] })
                return a && b ? <rect className="reference-extent" x={Math.min(a.x, b.x)} y={Math.min(a.y, b.y)} width={Math.abs(a.x - b.x)} height={Math.abs(a.y - b.y)} fill="none" stroke="#7652a1" strokeWidth={2} strokeDasharray="6 4" /> : null
              })() : null}
              {wallLayer ? (
                <WallSuggestionOverlay layer={wallLayer} draft={wallDraft} toScreen={toScreen} />
              ) : null}
              {hostLayer ? (
                <HostSuggestionOverlay layer={hostLayer} draft={hostDraft} toScreen={toScreen} />
              ) : null}
              {roomLayer ? (
                <RoomProposalOverlay layer={roomLayer} draft={roomDraft} toScreen={toScreen} />
              ) : null}
              {scheduleLayer ? (
                <ScheduleOverlay layer={scheduleLayer} draft={scheduleDraft} toScreen={toScreen} />
              ) : null}
              {dimensionLayer ? (
                <DimensionOverlay layer={dimensionLayer} draft={dimDraft} hover={dimHover} toScreen={toScreen} />
              ) : null}
              {measureHighlight ? <MeasureHighlightOverlay highlight={measureHighlight} toScreen={toScreen} /> : null}
              {traced.map((entity) => {
                const points = entity.points
                  .map(([x, y]) => toScreen({ x, y }))
                  .filter((point): point is Point => point !== null)
                  .map((point) => `${point.x},${point.y}`)
                  .join(' ')
                const area = entity.category === 'area'
                const linkedToActive = selectedItemId ? entity.boq_item_id === selectedItemId : false
                const classes = [
                  'traced',
                  area ? 'traced-area' : 'traced-wall',
                  entity.id === selectedEntityId ? 'selected' : '',
                  linkedToActive ? 'highlighted' : '',
                  selectedItemId && !linkedToActive ? 'dimmed' : '',
                  entity.boq_item_id ? '' : 'unlinked',
                ]
                  .filter(Boolean)
                  .join(' ')
                const select = (event: React.PointerEvent) => {
                  if (tool !== 'select') return
                  event.stopPropagation()
                  onSelectEntity(entity.id)
                }
                return (
                  <g key={entity.id} className={classes}>
                    <title>{`${entity.type_name} ${entity.reference}`}</title>
                    {area ? (
                      <>
                        <polygon className="traced-line" points={points} />
                        <polygon className="traced-hit" points={points} onPointerDown={select} />
                      </>
                    ) : (
                      <>
                        <polyline className="traced-line" points={points} />
                        <polyline className="traced-hit" points={points} onPointerDown={select} />
                      </>
                    )}
                  </g>
                )
              })}
              {tracing && trace.length ? (
                <TraceDraft kind={tracing} points={hover ? [...trace, hover] : trace} toScreen={toScreen} />
              ) : null}
              {entities
                .filter((entity) => entity.x !== null && entity.y !== null)
                .map((entity) => {
                  if (entity.x === null || entity.y === null) return null
                  const position = toScreen({ x: entity.x, y: entity.y })
                  if (!position) return null
                  const linkedToActive = selectedItemId ? entity.boq_item_id === selectedItemId : false
                  const contributing = contributingIds.has(entity.id)
                  return (
                    <Marker
                      key={entity.id}
                      entity={entity}
                      position={position}
                      selected={entity.id === selectedEntityId}
                      highlighted={Boolean(selectedItemId && linkedToActive)}
                      contributing={contributing}
                      dimmed={Boolean(selectedItemId && !linkedToActive && !contributing)}
                      unlinked={!entity.boq_item_id}
                      lockDrag={Boolean(lockMarkers)}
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

      {hint ? (
        <div className="stage-hint">
          <MousePointerClick size={11} style={{ display: 'inline', verticalAlign: -1, marginRight: 5 }} />
          {hint}
        </div>
      ) : null}
    </div>
  )
})

function TraceDraft({
  kind,
  points,
  toScreen,
}: {
  kind: TraceKind
  points: NormPoint[]
  toScreen: (point: Point) => Point | null
}) {
  const screen = points.map(([x, y]) => toScreen({ x, y })).filter((p): p is Point => p !== null)
  const list = screen.map((p) => `${p.x},${p.y}`).join(' ')
  return (
    <g className={`trace-draft trace-draft-${kind}`}>
      {kind === 'area' ? <polygon points={list} /> : <polyline points={list} />}
      {screen.map((p, index) => (
        <circle key={index} cx={p.x} cy={p.y} r={3} />
      ))}
    </g>
  )
}

function Marker({
  entity,
  position,
  selected,
  highlighted,
  contributing,
  dimmed,
  unlinked,
  lockDrag,
  toNormalised,
  toScreen,
  onSelect,
  onMove,
}: {
  entity: Entity
  position: Point
  selected: boolean
  highlighted: boolean
  contributing: boolean
  dimmed: boolean
  unlinked: boolean
  lockDrag: boolean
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
    contributing ? 'contributing' : '',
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
        if (!dragging.current || lockDrag) return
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
        if (moved.current && point && !lockDrag) onMove(entity.id, point)
      }}
      onPointerCancel={() => {
        dragging.current = false
        setPreview(null)
        previewRef.current = null
      }}
    >
      {contributing ? <circle className="marker-contrib-ring" r={13} /> : null}
      {highlighted || selected ? <circle className="marker-ring" r={selected ? 16 : 14} /> : null}
      <circle className="marker-shape" r={8.5} />
      <text className="marker-label" y={0.5}>
        {entity.type_code.slice(0, 3)}
      </text>
      {selected || highlighted || contributing ? (
        <text className="marker-caption" y={24}>
          {entity.reference}
        </text>
      ) : null}
    </g>
  )
}
