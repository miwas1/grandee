import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import type {
  BOQItem,
  BOQSection,
  Drawing,
  Entity,
  EntityPatch,
  EntityType,
  FocusRequest,
  ItemBreakdown,
  ItemSummary,
  NormPoint,
  Project,
  Sheet,
  Tool,
  MeasureHighlight,
} from '../api/types'
import { api } from '../api/client'
import { useEntityReferences, useItemReferences } from '../api/queries'
import { useGridWorkspace } from '../hooks/useGridWorkspace'
import { useBenchmarkWorkspace } from '../hooks/useBenchmarkWorkspace'
import { useDetectorWorkspace } from '../hooks/useDetectorWorkspace'
import { useSimilarityWorkspace } from '../hooks/useSimilarityWorkspace'
import { useWallWorkspace } from '../hooks/useWallWorkspace'
import { useHostWorkspace } from '../hooks/useHostWorkspace'
import { useRoomWorkspace } from '../hooks/useRoomWorkspace'
import { useScheduleWorkspace } from '../hooks/useScheduleWorkspace'
import { useDimensionWorkspace } from '../hooks/useDimensionWorkspace'
import type { TakeoffWorkspace } from '../hooks/useTakeoffWorkspace'
import { nudgeBox, visibleMatches } from '../lib/similarity'
import { highlightAxes, type TraceKind } from '../lib/references'
import { MARKER_ARROWS, nudgePoint } from '../lib/takeoff'
import type {
  ReviewLocateTarget,
  ReviewOverlayTarget,
  SimilarityOpenRequest,
} from '../lib/review'
import type { Point } from '../lib/coordinates'
import { BenchmarkPanel } from './BenchmarkPanel'
import { DetectorPanel } from './DetectorPanel'
import { ReviewPanel } from './ReviewPanel'
import { SimilarityPanel } from './SimilarityPanel'
import { WallSuggestionPanel } from './WallSuggestionPanel'
import { HostSuggestionPanel } from './HostSuggestionPanel'
import { RoomProposalPanel } from './RoomProposalPanel'
import { SchedulePanel } from './SchedulePanel'
import { DimensionPanel } from './DimensionPanel'
import { CanvasStage, type StageHandle } from './CanvasStage'
import { CorrectionBar } from './CorrectionBar'
import { EntityInspector } from './EntityInspector'
import { GridPanel } from './GridPanel'
import { SheetRail } from './SheetRail'
import { ConfirmDialog, ErrorBanner, type ToastKind } from './ui'
import { ViewerToolbar } from './ViewerToolbar'

const EMPTY_AXIS_IDS: string[] = []

export function DrawingViewer({
  project,
  sheet,
  drawings,
  entities,
  entitiesLoading,
  entitiesError,
  onRetryEntities,
  tool,
  onToolChange,
  selectedEntityId,
  selectedItemId,
  entityTypes,
  sections,
  activeItem,
  summary,
  onSelectEntity,
  onCreateEntity,
  onUpdateEntity,
  onMoveEntity,
  onRequestDeleteEntity,
  onVerifyItem,
  onSelectItem,
  onOpenSheet,
  notify,
  onCreateTraced,
  focus,
  onFocusBox,
  takeoff,
  breakdown,
  highlightedEntityIds,
  extraHighlightAxisIds,
  measureHighlight,
  reviewOpen,
  onCloseReview,
  onReviewLocate,
  onReviewFindSimilar,
  onUndo,
  onRedo,
  undoAvailable,
  redoAvailable,
  findSimilarRequest,
  modalOpen,
}: {
  project: Project
  sheet: Sheet
  drawings: Drawing[]
  entities: Entity[]
  entitiesLoading: boolean
  entitiesError: string | null
  onRetryEntities: () => void
  tool: Tool
  onToolChange: (tool: Tool) => void
  selectedEntityId: string | null
  selectedItemId: string | null
  entityTypes: EntityType[]
  sections: BOQSection[]
  activeItem: BOQItem | null
  summary: ItemSummary | undefined
  onSelectEntity: (entityId: string | null) => void
  onCreateEntity: (point: Point) => void
  onUpdateEntity: (entityId: string, patch: EntityPatch) => unknown
  onMoveEntity: (entityId: string, point: Point) => void
  onRequestDeleteEntity: (entity: Entity) => void
  onVerifyItem: (itemId: string) => void
  onSelectItem: (itemId: string | null) => void
  onOpenSheet: (sheetId: string) => void
  notify: (message: string, kind?: ToastKind) => void
  onCreateTraced: (kind: TraceKind, points: NormPoint[]) => void
  focus: FocusRequest | null
  /** Open a sheet (if needed) and zoom to a normalised box on it. */
  onFocusBox: (sheetId: string, box: number[]) => void
  /** Day 3 takeoff workspace: corrections, merge and split. */
  takeoff: TakeoffWorkspace
  /** Breakdown of the selected bill row (contributing sheets and navigation). */
  breakdown: ItemBreakdown | undefined
  /** Entities that contribute to the selected bill row (distinct highlight). */
  highlightedEntityIds?: string[]
  /** Extra grid axes to highlight from a breakdown grid-location click. */
  extraHighlightAxisIds?: string[]
  /** Day 5: geometry behind a selected measurement operand (any sheet). */
  measureHighlight?: MeasureHighlight | null
  /** Day 3 Review workspace: shown in the side panel slot. */
  reviewOpen: boolean
  onCloseReview: () => void
  onReviewLocate: (target: ReviewLocateTarget) => void
  onReviewFindSimilar: (entityId: string, sheetId: string) => void
  onUndo: () => void
  onRedo: () => void
  undoAvailable: boolean
  redoAvailable: boolean
  /** Review "Find similar" (F): open Find Similar on this occurrence once its sheet loads. */
  findSimilarRequest: SimilarityOpenRequest | null
  /** A modal dialog (Analyse Drawings) is open; close competing side panels. */
  modalOpen?: boolean
}) {
  const stageRef = useRef<StageHandle>(null)
  const [referenceExtent, setReferenceExtent] = useState<{ sheetId: string; box: number[] | null; selecting: boolean } | null>(null)
  const currentExtent = referenceExtent?.sheetId === sheet.id ? referenceExtent : null
  const [zoom, setZoom] = useState(1)
  // Outline of the region / empty cell being reviewed (Review panel overlay).
  const [reviewLayer, setReviewLayer] = useState<ReviewOverlayTarget | null>(null)
  const handleZoom = useCallback((value: number) => setZoom(value), [])
  const sheets = drawings.flatMap((drawing) => drawing.sheets)
  const drawing = drawings.find((row) => row.id === sheet.drawing_id) ?? null
  const selectedEntity = entities.find((entity) => entity.id === selectedEntityId) ?? null
  const activeItemLabel = activeItem ? `${activeItem.code} ${activeItem.description || 'row'}`.trim() : null
  const grid = useGridWorkspace(sheet.id, notify)
  const { panelOpen, setPanelOpen, selectAxis } = grid
  const benchmark = useBenchmarkWorkspace(sheet.drawing_id, sheet.id, notify)
  const detector = useDetectorWorkspace(sheet.id, notify)
  const similarity = useSimilarityWorkspace(project.id, sheet.id, notify)
  const wall = useWallWorkspace(sheet.id, notify)
  const host = useHostWorkspace(sheet.id, notify)
  const room = useRoomWorkspace(sheet.id, notify)
  const schedule = useScheduleWorkspace(sheet.id, notify)
  const dimensions = useDimensionWorkspace(sheet, notify)
  const setGridVisible = grid.setVisible
  // Merge pick mode: the kept occurrence waits for a second marker click.
  const [mergePick, setMergePick] = useState<
    { sheetId: string; keepId: string; absorbId: string | null } | null
  >(null)
  // A sheet change cancels merge pick (adjust state during render, no effect).
  const [mergePickSheet, setMergePickSheet] = useState(sheet.id)
  if (mergePickSheet !== sheet.id) {
    setMergePickSheet(sheet.id)
    if (mergePick) setMergePick(null)
  }
  // Review or a modal (Analyse Drawings) also cancels an unfinished merge pick.
  const coveredByPanel = reviewOpen || Boolean(modalOpen)
  const [wasCoveredByPanel, setWasCoveredByPanel] = useState(coveredByPanel)
  if (wasCoveredByPanel !== coveredByPanel) {
    setWasCoveredByPanel(coveredByPanel)
    if (coveredByPanel && mergePick) setMergePick(null)
  }
  const sheetMergePick = mergePick && mergePick.sheetId === sheet.id ? mergePick : null
  const mergeKeep = sheetMergePick
    ? (entities.find((row) => row.id === sheetMergePick.keepId) ?? null)
    : null
  const mergeAbsorb =
    sheetMergePick?.absorbId
      ? (entities.find((row) => row.id === sheetMergePick.absorbId) ?? null)
      : null
  const activeMerge = mergeKeep ? { keep: mergeKeep, absorb: mergeAbsorb } : null
  // Axes behind the selected bill row's (or marker's) references on this sheet.
  const itemReferences = useItemReferences(selectedItemId)
  const entityReferences = useEntityReferences(selectedEntityId)
  const extraAxisIds = extraHighlightAxisIds ?? EMPTY_AXIS_IDS
  const highlightAxisIds = useMemo(() => {
    const rows = [...(itemReferences.data?.entities ?? [])]
    if (entityReferences.data) rows.push(entityReferences.data)
    const ids = highlightAxes(rows, sheet.id)
    for (const id of extraAxisIds) if (!ids.includes(id)) ids.push(id)
    return ids
  }, [itemReferences.data, entityReferences.data, sheet.id, extraAxisIds])
  const snapAngles = useMemo(() => grid.systems.flatMap((system) => system.family_angles), [grid.systems])

  // A grid-location click from the breakdown asks for specific axes; show the layer.
  useEffect(() => {
    if (extraAxisIds.length > 0) setGridVisible(true)
  }, [extraAxisIds, setGridVisible])

  // Escape cancels merge pick before the global Escape clears the selection.
  useEffect(() => {
    if (!mergePick) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopImmediatePropagation()
        setMergePick(null)
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [mergePick])

  // Marker tools, grid editing and benchmark annotation are separate modes.
  useEffect(() => {
    if (panelOpen && (tool === 'door' || tool === 'window' || tool === 'wall' || tool === 'area')) setPanelOpen(false)
  }, [panelOpen, setPanelOpen, tool])
  useEffect(() => {
    if (!panelOpen && tool === 'axis') onToolChange('select')
  }, [panelOpen, tool, onToolChange])
  useEffect(() => {
    if (benchmark.panelOpen && tool !== 'select') benchmark.setPanelOpen(false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool, benchmark.panelOpen])
  useEffect(() => {
    if (detector.panelOpen && tool !== 'select') detector.setPanelOpen(false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool, detector.panelOpen])
  useEffect(() => {
    if (similarity.panelOpen && tool !== 'select') similarity.setPanelOpen(false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool, similarity.panelOpen])
  useEffect(() => {
    if (wall.panelOpen && tool !== 'select') {
      wall.setPanelOpen(false)
      wall.setTool('none')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool, wall.panelOpen])
  useEffect(() => {
    if (host.panelOpen && tool !== 'select') {
      host.setPanelOpen(false)
      host.setTool('none')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool, host.panelOpen])
  useEffect(() => {
    if (room.panelOpen && tool !== 'select') {
      room.setPanelOpen(false)
      room.setTool('none')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool, room.panelOpen])
  useEffect(() => {
    if (schedule.panelOpen && tool !== 'select') {
      schedule.setPanelOpen(false)
      schedule.setTool('none')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool, schedule.panelOpen])
  // A drawing tool (door/window/wall/area/axis) takes over the canvas: the
  // dimension panel's point tools are cancelled, its draft is dropped.
  useEffect(() => {
    if (dimensions.panelOpen && tool !== 'select' && dimensions.tool.mode !== 'none') {
      dimensions.cancelTool()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool])

  // Review and the drawing-side panels (Grid, Benchmark, Detector, Find
  // Similar) share one side-panel slot: opening Review closes the others.
  // (The merge pick is cancelled by the render-time reset above.)
  useEffect(() => {
    if (!reviewOpen) return
    setPanelOpen(false)
    benchmark.setPanelOpen(false)
    detector.setPanelOpen(false)
    similarity.setPanelOpen(false)
    wall.setPanelOpen(false)
    wall.setTool('none')
    host.setPanelOpen(false)
    host.setTool('none')
    room.setPanelOpen(false)
    room.setTool('none')
    schedule.setPanelOpen(false)
    schedule.setTool('none')
    dimensions.setPanelOpen(false)
    dimensions.cancelTool()
    selectAxis(null)
    if (tool !== 'select') onToolChange('select')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reviewOpen])

  // Opening a modal (Analyse Drawings) also closes the drawing-side panels so
  // nothing is left competing behind the dialog.
  useEffect(() => {
    if (!modalOpen) return
    setPanelOpen(false)
    benchmark.setPanelOpen(false)
    detector.setPanelOpen(false)
    similarity.setPanelOpen(false)
    wall.setPanelOpen(false)
    wall.setTool('none')
    host.setPanelOpen(false)
    host.setTool('none')
    room.setPanelOpen(false)
    room.setTool('none')
    schedule.setPanelOpen(false)
    schedule.setTool('none')
    dimensions.setPanelOpen(false)
    dimensions.cancelTool()
    selectAxis(null)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [modalOpen])

  // Find Similar keyboard: Esc cancels the drawing tool (then clears focus),
  // B / P choose how to select the symbol, arrows nudge the boundary and
  // Shift+arrows resize it. The review gallery handles its own keys.
  useEffect(() => {
    if (!similarity.panelOpen) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (document.querySelector('[role="dialog"]')) return
      const target = event.target as HTMLElement | null
      const typing =
        Boolean(target) && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target!.tagName) || target!.isContentEditable)
      if (typing || event.ctrlKey || event.metaKey || event.altKey) return
      if (target?.closest('.similarity-gallery')) return
      const key = event.key
      if (key === 'Escape') {
        if (similarity.tool !== 'none') similarity.setTool('none')
        else if (similarity.focusedId) similarity.setFocusedId(null)
        else return
        event.preventDefault()
        event.stopImmediatePropagation()
        return
      }
      if (key.toLowerCase() === 'b' || key.toLowerCase() === 'p') {
        event.preventDefault()
        event.stopImmediatePropagation()
        const next = key.toLowerCase() === 'b' ? 'draw' : 'pick'
        similarity.setTool(similarity.tool === next ? 'none' : next)
        return
      }
      const arrows: Record<string, [number, number]> = {
        ArrowLeft: [-1, 0],
        ArrowRight: [1, 0],
        ArrowUp: [0, -1],
        ArrowDown: [0, 1],
      }
      const selection = similarity.selection
      if (arrows[key] && selection && selection.sheet_id === sheet.id && !similarity.running) {
        const vector = stageRef.current?.screenVectorToNormalised(arrows[key][0] * 2, arrows[key][1] * 2)
        if (!vector) return
        event.preventDefault()
        event.stopImmediatePropagation()
        similarity.adjustSelection(nudgeBox(selection.bbox, vector[0], vector[1], event.shiftKey))
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [similarity, sheet.id])

  const viewMatch = useCallback(
    (match: { sheet_id: string; bbox: number[]; id: string }) => {
      similarity.setFocusedId(match.id)
      const [x0, y0, x1, y1] = match.bbox
      const pad = Math.max(x1 - x0, y1 - y0) * 2.5
      onFocusBox(match.sheet_id, [x0 - pad, y0 - pad, x1 + pad, y1 + pad])
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [onFocusBox, similarity.setFocusedId],
  )
  useEffect(() => {
    if (!detector.panelOpen) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') detector.selectCandidate(null)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [detector])

  // Benchmark annotation keyboard shortcuts (only while the panel is open).
  useEffect(() => {
    if (!benchmark.panelOpen) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (document.querySelector('[role="dialog"]')) return
      const target = event.target as HTMLElement | null
      const typing =
        Boolean(target) && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target!.tagName) || target!.isContentEditable)
      const mod = event.ctrlKey || event.metaKey
      if (typing || mod || event.altKey) return
      const key = event.key.toLowerCase()
      if (event.key === 'Escape') {
        if (benchmark.tool !== 'select') benchmark.setTool('select')
        else benchmark.selectObject(null)
        return
      }
      if ((event.key === 'Delete' || event.key === 'Backspace') && benchmark.selectedObjectId) {
        if (benchmark.frozen) return
        event.preventDefault()
        event.stopImmediatePropagation()
        void benchmark.deleteObject(benchmark.selectedObjectId).catch(() => undefined)
        return
      }
      const shortcuts: Record<string, typeof benchmark.tool> = {
        v: 'select',
        b: 'door-bbox',
        n: 'window-bbox',
        s: 'door-segment',
        m: 'window-segment',
        e: 'exclude',
      }
      if (shortcuts[key]) {
        event.preventDefault()
        benchmark.setTool(shortcuts[key])
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [benchmark])

  const handleSelectEntity = useCallback(
    (entityId: string | null) => {
      if (entityId && sheetMergePick) {
        if (entityId !== sheetMergePick.keepId) {
          setMergePick({ sheetId: sheet.id, keepId: sheetMergePick.keepId, absorbId: entityId })
        }
        return
      }
      if (entityId && similarity.panelOpen && similarity.tool === 'pick') {
        const entity = entities.find((row) => row.id === entityId)
        if (entity) void similarity.selectEntity(entity)
        return
      }
      if (entityId) {
        setPanelOpen(false)
        selectAxis(null)
      }
      onSelectEntity(entityId)
    },
    [entities, sheetMergePick, sheet.id, onSelectEntity, selectAxis, setPanelOpen, similarity],
  )

  const beginMerge = useCallback(
    (entity: Entity) => {
      setMergePick({ sheetId: sheet.id, keepId: entity.id, absorbId: null })
      setPanelOpen(false)
      grid.setPanelOpen(false)
      benchmark.setPanelOpen(false)
      detector.setPanelOpen(false)
      similarity.setPanelOpen(false)
      selectAxis(null)
      if (tool !== 'select') onToolChange('select')
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [benchmark.setPanelOpen, detector.setPanelOpen, grid.setPanelOpen, onToolChange, selectAxis, setPanelOpen, sheet.id, similarity.setPanelOpen, tool],
  )

  // Arrow keys nudge the selected occurrence (Shift moves further). Ignored
  // while typing, in a dialog, or while another panel owns the keyboard.
  useEffect(() => {
    if (
      !selectedEntity ||
      tool !== 'select' ||
      sheetMergePick ||
      similarity.panelOpen ||
      benchmark.panelOpen ||
      grid.panelOpen ||
      detector.panelOpen ||
      reviewOpen
    ) {
      return
    }
    // Stored marker coordinates follow PDF user space (y up), so ArrowUp
    // increases y; the similarity box handler below works in screen vectors.
    const arrows = MARKER_ARROWS
    const onKeyDown = (event: KeyboardEvent) => {
      if (document.querySelector('[role="dialog"]')) return
      const target = event.target as HTMLElement | null
      if (
        target &&
        (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable)
      ) {
        return
      }
      if (event.ctrlKey || event.metaKey || event.altKey) return
      const delta = arrows[event.key]
      if (!delta) return
      if (selectedEntity.x === null || selectedEntity.y === null) return
      event.preventDefault()
      event.stopPropagation()
      const step = event.shiftKey ? 0.01 : 0.002
      const next = nudgePoint(selectedEntity.x, selectedEntity.y, delta[0] * step, delta[1] * step)
      onMoveEntity(selectedEntity.id, { x: next.x, y: next.y })
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [
    selectedEntity,
    tool,
    sheetMergePick,
    similarity.panelOpen,
    benchmark.panelOpen,
    grid.panelOpen,
    detector.panelOpen,
    reviewOpen,
    onMoveEntity,
  ])

  const openSimilarity = useCallback(
    (open: boolean) => {
      similarity.setPanelOpen(open)
      if (open) {
        onCloseReview()
        setMergePick(null)
        grid.setPanelOpen(false)
        benchmark.setPanelOpen(false)
        detector.setPanelOpen(false)
        wall.setPanelOpen(false)
        host.setPanelOpen(false)
        room.setPanelOpen(false)
        schedule.setPanelOpen(false)
        selectAxis(null)
        if (tool !== 'select') onToolChange('select')
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [similarity.setPanelOpen, onCloseReview, tool, onToolChange, selectAxis],
  )

  // "Find similar" (F) from the Review panel: once the entity's sheet and
  // markers are loaded, open Find Similar on that occurrence.
  const appliedFindSimilar = useRef(0)
  useEffect(() => {
    const request = findSimilarRequest
    if (!request || request.nonce === appliedFindSimilar.current) return
    if (sheet.id !== request.sheetId) return
    const entity = entities.find((row) => row.id === request.entityId)
    if (!entity) return
    appliedFindSimilar.current = request.nonce
    // The request arrives before the target sheet's markers have loaded, so
    // the search starts here once the entity is available.
    // eslint-disable-next-line react/set-state-in-effect
    openSimilarity(true)
    void similarity.startFromEntity(entity, 'sheet')
  }, [findSimilarRequest, sheet.id, entities, openSimilarity, similarity])

  const similarityMatchesHere = useMemo(
    () =>
      similarity.panelOpen
        ? visibleMatches(similarity.matches, {
            threshold: similarity.threshold,
            filter: 'all',
            hideConfirmed: similarity.hideConfirmed,
            sheetId: sheet.id,
          })
        : [],
    [similarity.panelOpen, similarity.matches, similarity.threshold, similarity.hideConfirmed, sheet.id],
  )

  const handleSelectAxis = useCallback(
    (axisId: string | null) => {
      selectAxis(axisId)
      if (axisId) {
        onCloseReview()
        setPanelOpen(true)
        onSelectEntity(null)
      }
    },
    [onCloseReview, onSelectEntity, selectAxis, setPanelOpen],
  )

  // Grid keyboard shortcuts. Registered in the capture phase so that, while
  // the grid panel is open, Ctrl+Z, Delete and friends act on the grid and not
  // on the bill's undo stack or the selected marker.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (document.querySelector('[role="dialog"]')) return
      const target = event.target as HTMLElement | null
      const typing =
        Boolean(target) && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target!.tagName) || target!.isContentEditable)
      const mod = event.ctrlKey || event.metaKey
      const key = event.key.toLowerCase()
      const stop = () => {
        event.preventDefault()
        event.stopImmediatePropagation()
      }
      if (!typing && !mod && !event.altKey && key === 'g') {
        stop()
        grid.setVisible(!grid.visible)
        return
      }
      if (!grid.panelOpen) return
      if (mod && !typing && (key === 'z' || key === 'y')) {
        stop()
        if (key === 'y' || event.shiftKey) grid.redo()
        else grid.undo()
        return
      }
      if (typing || mod || event.altKey) return
      if (target?.closest('[role="listbox"]') && (key === 'arrowup' || key === 'arrowdown')) return
      if (event.key === 'Escape') {
        if (tool === 'axis') onToolChange('select')
        else grid.selectAxis(null)
        return
      }
      if (key === 'a') {
        stop()
        onToolChange(tool === 'axis' ? 'select' : 'axis')
        return
      }
      const axis = grid.selectedAxis
      if (!axis) return
      const locked = axis.locked
      if (event.key === 'Delete' || event.key === 'Backspace') {
        stop()
        if (locked) notify(`Axis ${axis.label || ''} is locked. Unlock it before deleting.`, 'error')
        else grid.deleteAxis(axis.id)
        return
      }
      if (key === 'c') {
        stop()
        void grid.updateAxis(axis.id, { verification: 'confirmed' }).catch(() => undefined)
        return
      }
      if (key === 'l') {
        stop()
        void grid.updateAxis(axis.id, { locked: !locked }).catch(() => undefined)
        return
      }
      if (locked && (key === 'r' || key === '[' || key === ']' || key.startsWith('arrow'))) {
        stop()
        notify(`Axis ${axis.label || ''} is locked. Press L to unlock it.`, 'error')
        return
      }
      if (key === 'r') {
        stop()
        void grid.updateAxis(axis.id, { verification: 'rejected' }).catch(() => undefined)
        return
      }
      if (key === '[' || key === ']') {
        stop()
        const step = event.shiftKey ? 0.1 : 1
        void grid.updateAxis(axis.id, { rotate_deg: key === ']' ? step : -step }).catch(() => undefined)
        return
      }
      const arrows: Record<string, [number, number]> = {
        arrowleft: [-1, 0],
        arrowright: [1, 0],
        arrowup: [0, -1],
        arrowdown: [0, 1],
      }
      if (arrows[key]) {
        stop()
        const size = event.shiftKey ? 10 : 1
        const vector = stageRef.current?.screenVectorToNormalised(arrows[key][0] * size, arrows[key][1] * size)
        if (vector) void grid.updateAxis(axis.id, { translate: vector }).catch(() => undefined)
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [grid, tool, onToolChange, notify])

  return (
    <section className="viewer-panel" aria-label="Drawing viewer">
      <ViewerToolbar
        projectId={project.id}
        sheet={sheet}
        sheets={sheets}
        tool={tool}
        onToolChange={onToolChange}
        onSelectSheet={onOpenSheet}
        zoom={zoom}
        onZoomIn={() => stageRef.current?.zoomIn()}
        onZoomOut={() => stageRef.current?.zoomOut()}
        onFit={() => stageRef.current?.fit()}
        activeItemLabel={activeItemLabel}
        notify={notify}
        gridPanelOpen={grid.panelOpen}
        onToggleGridPanel={() => {
          const next = !grid.panelOpen
          grid.setPanelOpen(next)
          if (next) {
            onCloseReview()
            benchmark.setPanelOpen(false)
            detector.setPanelOpen(false)
            similarity.setPanelOpen(false)
            wall.setPanelOpen(false)
            host.setPanelOpen(false)
            room.setPanelOpen(false)
            schedule.setPanelOpen(false)
            grid.setVisible(true)
            onSelectEntity(null)
            if (tool !== 'select' && tool !== 'axis') onToolChange('select')
          }
        }}
        gridsVisible={grid.visible}
        onToggleGridsVisible={() => grid.setVisible(!grid.visible)}
        gridAxisCount={grid.systems.reduce((total, system) => total + system.counts.axes, 0)}
        benchmarkPanelOpen={benchmark.panelOpen}
        onToggleBenchmarkPanel={() => {
          const next = !benchmark.panelOpen
          benchmark.setPanelOpen(next)
          if (next) {
            onCloseReview()
            grid.setPanelOpen(false)
            detector.setPanelOpen(false)
            similarity.setPanelOpen(false)
            wall.setPanelOpen(false)
            host.setPanelOpen(false)
            room.setPanelOpen(false)
            schedule.setPanelOpen(false)
            selectAxis(null)
            onSelectEntity(null)
            onToolChange('select')
          }
        }}
        benchmarkCount={benchmark.objects.length}
        detectorPanelOpen={detector.panelOpen}
        onToggleDetectorPanel={() => {
          const next = !detector.panelOpen
          detector.setPanelOpen(next)
          if (next) {
            onCloseReview()
            grid.setPanelOpen(false)
            benchmark.setPanelOpen(false)
            similarity.setPanelOpen(false)
            wall.setPanelOpen(false)
            host.setPanelOpen(false)
            room.setPanelOpen(false)
            schedule.setPanelOpen(false)
            selectAxis(null)
            onSelectEntity(null)
            onToolChange('select')
          }
        }}
        detectorCount={detector.allCandidates.length}
        similarityPanelOpen={similarity.panelOpen}
        onToggleSimilarityPanel={() => openSimilarity(!similarity.panelOpen)}
        similarityCount={
          similarity.matches.filter(
            (row) => row.status === 'proposed' && row.score >= similarity.threshold && !(similarity.hideConfirmed && row.kind === 'confirmed'),
          ).length
        }
        wallSuggestionsEnabled={wall.enabled}
        wallPanelOpen={wall.panelOpen}
        wallCount={wall.candidates.length}
        onToggleWallPanel={() => {
          const next = !wall.panelOpen
          wall.setPanelOpen(next)
          if (next) {
            onCloseReview()
            grid.setPanelOpen(false)
            benchmark.setPanelOpen(false)
            detector.setPanelOpen(false)
            similarity.setPanelOpen(false)
            host.setPanelOpen(false)
            room.setPanelOpen(false)
            schedule.setPanelOpen(false)
            selectAxis(null)
            onSelectEntity(null)
            onToolChange('select')
          } else {
            wall.setTool('none')
          }
        }}
        hostSuggestionsEnabled={host.enabled}
        hostPanelOpen={host.panelOpen}
        hostCount={host.openings.length}
        onToggleHostPanel={() => {
          const next = !host.panelOpen
          host.setPanelOpen(next)
          if (next) {
            onCloseReview()
            grid.setPanelOpen(false)
            benchmark.setPanelOpen(false)
            detector.setPanelOpen(false)
            similarity.setPanelOpen(false)
            wall.setPanelOpen(false)
            room.setPanelOpen(false)
            schedule.setPanelOpen(false)
            selectAxis(null)
            onSelectEntity(null)
            onToolChange('select')
          } else {
            host.setTool('none')
          }
        }}
        roomSuggestionsEnabled={room.enabled}
        roomPanelOpen={room.panelOpen}
        roomCount={room.rooms.length}
        onToggleRoomPanel={() => {
          const next = !room.panelOpen
          room.setPanelOpen(next)
          if (next) {
            onCloseReview()
            grid.setPanelOpen(false)
            benchmark.setPanelOpen(false)
            detector.setPanelOpen(false)
            similarity.setPanelOpen(false)
            wall.setPanelOpen(false)
            host.setPanelOpen(false)
            schedule.setPanelOpen(false)
            selectAxis(null)
            onSelectEntity(null)
            onToolChange('select')
          } else {
            room.setTool('none')
          }
        }}
        scheduleExtractionEnabled={schedule.enabled}
        schedulePanelOpen={schedule.panelOpen}
        scheduleCount={schedule.records.length}
        dimensionsEnabled={dimensions.enabled}
        dimensionPanelOpen={dimensions.panelOpen}
        dimensionCount={dimensions.visibleDimensions.length}
        onToggleDimensionPanel={() => {
          const next = !dimensions.panelOpen
          dimensions.setPanelOpen(next)
          if (next) {
            onCloseReview()
            grid.setPanelOpen(false)
            benchmark.setPanelOpen(false)
            detector.setPanelOpen(false)
            similarity.setPanelOpen(false)
            wall.setPanelOpen(false)
            host.setPanelOpen(false)
            room.setPanelOpen(false)
            schedule.setPanelOpen(false)
            selectAxis(null)
            onSelectEntity(null)
            onToolChange('select')
          } else {
            dimensions.cancelTool()
          }
        }}
        onToggleSchedulePanel={() => {
          const next = !schedule.panelOpen
          schedule.setPanelOpen(next)
          if (next) {
            onCloseReview()
            grid.setPanelOpen(false)
            benchmark.setPanelOpen(false)
            detector.setPanelOpen(false)
            similarity.setPanelOpen(false)
            wall.setPanelOpen(false)
            host.setPanelOpen(false)
            room.setPanelOpen(false)
            selectAxis(null)
            onSelectEntity(null)
            onToolChange('select')
          } else {
            schedule.setTool('none')
          }
        }}
      />
      <div className="viewer-body">
        <SheetRail drawings={drawings} activeSheetId={sheet.id} onSelect={onOpenSheet} />
        <div className="viewer-main">
          <CorrectionBar
            item={activeItem}
            breakdown={breakdown}
            sheetId={sheet.id}
            selectedEntity={selectedEntity}
            mergePick={activeMerge}
            busy={takeoff.busy}
            onOpenSheet={onOpenSheet}
            onConfirm={(row) => void takeoff.confirmEntity(row.id).catch(() => undefined)}
            onReject={(row, reason) => void takeoff.rejectEntity(row.id, reason).catch(() => undefined)}
            onRestore={(row) => void takeoff.restoreEntity(row.id).catch(() => undefined)}
            onCancelMerge={() => setMergePick(null)}
            onClearSelection={() => {
              onSelectEntity(null)
              onSelectItem(null)
            }}
          />
          <div className="viewer-row">
        <div style={{ position: 'relative', flex: 1, minWidth: 0, display: 'flex' }}>
          <CanvasStage
            ref={stageRef}
            sheet={sheet}
            entities={entities}
            selectedEntityId={selectedEntityId}
            selectedItemId={selectedItemId}
            tool={tool}
            activeItemLabel={activeItemLabel}
            onSelectEntity={handleSelectEntity}
            onCreateEntity={onCreateEntity}
            onMoveEntity={onMoveEntity}
            onZoomChange={handleZoom}
            gridLayer={{
              systems: grid.systems,
              visible: grid.visible,
              editable: grid.panelOpen,
              selectedAxisId: grid.selectedAxisId,
              diagnostics: grid.diagnostics,
              showDiagnostics: grid.panelOpen && grid.debug,
              onSelectAxis: handleSelectAxis,
              onCommitAxis: grid.commitGeometry,
              highlightAxisIds,
            }}
            onCreateTraced={onCreateTraced}
            focus={focus}
            snapAngles={snapAngles}
            benchmarkLayer={
              benchmark.panelOpen
                ? {
                    objects: benchmark.objects,
                    regions: benchmark.regions,
                    selectedObjectId: benchmark.selectedObjectId,
                    tool: benchmark.tool,
                    excludeKind: benchmark.excludeKind,
                    onSelectObject: benchmark.selectObject,
                    onCreateBox: benchmark.createObjectFromBox,
                    onCreateSegment: benchmark.createObjectFromSegment,
                    onCreateRegion: benchmark.createRegionFromBox,
                  }
                : null
            }
            detectorLayer={
              detector.panelOpen
                ? {
                    candidates: detector.candidates,
                    selectedCandidateId: detector.selectedCandidateId,
                    statusFor: detector.statusFor,
                    missed: detector.missedReferences,
                    showOverlay: detector.showOverlay,
                    showMissed: detector.showMissed,
                    onSelectCandidate: detector.selectCandidate,
                  }
                : null
            }
            similarityLayer={
              similarity.panelOpen
                ? {
                    tool: similarity.tool,
                    selectionBox: similarity.selection?.sheet_id === sheet.id ? similarity.selection.bbox : null,
                    selectionEditable: !similarity.running && similarity.tool === 'none',
                    regionBox: similarity.region?.sheet_id === sheet.id && similarity.scope === 'region' ? similarity.region.bbox : null,
                    examples: (similarity.template?.examples ?? []).filter((row) => row.sheet_id === sheet.id),
                    matches: similarityMatchesHere,
                    focusedId: similarity.focusedId,
                    selectedIds: similarity.selectedIds,
                    candidates: detector.activeRunId ? detector.allCandidates : [],
                    onDrawBox: (activeTool, bbox) => {
                      if (activeTool === 'draw') similarity.selectBox(sheet.id, bbox)
                      else if (activeTool === 'region') {
                        similarity.setRegion({ sheet_id: sheet.id, bbox })
                        similarity.setScope('region')
                        similarity.setTool('none')
                      } else if (activeTool === 'positive' || activeTool === 'negative') {
                        void similarity.addExample(activeTool, { source_kind: 'rectangle', sheet_id: sheet.id, bbox })
                      }
                    },
                    onAdjustSelection: similarity.adjustSelection,
                    onFocusMatch: similarity.setFocusedId,
                    onPickCandidate: (candidate) => {
                      if (detector.activeRunId) similarity.selectCandidate(detector.activeRunId, sheet.id, candidate)
                    },
                  }
                : null
            }
            dimensionLayer={
              dimensions.panelOpen
                ? {
                    tool: dimensions.tool,
                    dimensions: dimensions.visibleDimensions,
                    selectedId: dimensions.selectedId,
                    draft: dimensions.draft,
                    regionBox: dimensions.region,
                    calibrationRegion: dimensions.calibrationRegion,
                    calibrations: dimensions.calibrations,
                    snaps: dimensions.snaps
                      ? [
                          ...(dimensions.snapping
                            ? []
                            : []),
                          ...(dimensions.snapKinds.wall_endpoint !== false ? dimensions.snaps.wall_endpoints : []),
                          ...(dimensions.snapKinds.wall_intersection !== false ? dimensions.snaps.wall_intersections : []),
                          ...(dimensions.snapKinds.grid_intersection !== false ? dimensions.snaps.grid_intersections : []),
                          ...(dimensions.snapKinds.opening_jamb !== false ? dimensions.snaps.opening_jambs : []),
                          ...(dimensions.snapKinds.vector_endpoint !== false ? dimensions.snaps.vector_endpoints : []),
                        ]
                      : [],
                    snapping: dimensions.snapping,
                    sheet: { width_pt: sheet.width_pt, height_pt: sheet.height_pt, rotation: sheet.rotation },
                    onSelect: (dimensionId) => dimensions.setSelectedId(dimensionId),
                    onAddPoint: dimensions.addPoint,
                    onFinish: dimensions.finishDraft,
                    onUndo: dimensions.undoPoint,
                    onCancel: dimensions.cancelTool,
                    onDrawRegion: dimensions.setRegionFromBox,
                    onStartMove: (dimensionId, index) => dimensions.startTool({ mode: 'move', dimensionId, index }),
                  }
                : null
            }
            scheduleLayer={
              schedule.panelOpen
                ? {
                    tool: schedule.tool,
                    regionBox: schedule.region?.sheet_id === sheet.id ? schedule.region.bbox : null,
                    table: schedule.run?.table ?? null,
                    records: schedule.records,
                    selectedRecordId: schedule.selectedRecordId,
                    onSelectRecord: (recordId) => schedule.selectRecord(recordId),
                    onDrawRegion: schedule.setRegionFromBox,
                    onCancelRegion: schedule.cancelRegion,
                  }
                : null
            }
            roomLayer={
              room.panelOpen
                ? {
                    tool: room.tool,
                    regionBox: room.region?.sheet_id === sheet.id ? room.region.bbox : null,
                    rooms: room.rooms,
                    exteriorSpaces: room.run?.exterior_spaces ?? [],
                    repairIssues: room.run?.repair_issues ?? [],
                    temporaryClosures: room.run?.temporary_closures ?? [],
                    selectedRoomId: room.selectedRoomId,
                    selectedIssueId: room.selectedIssueId,
                    onSelectRoom: (roomId) => room.selectRoom(roomId),
                    onSelectIssue: (issueId) => room.selectIssue(issueId),
                    onDrawRegion: room.setRegionFromBox,
                    onCancelRegion: room.cancelRegion,
                  }
                : null
            }
            hostLayer={
              host.panelOpen
                ? {
                    tool: host.tool,
                    regionBox: host.region?.sheet_id === sheet.id ? host.region.bbox : null,
                    openings: host.openings,
                    selectedOpeningId: host.selectedOpeningId,
                    selectedCandidateKey: host.selectedCandidateKey,
                    onSelectOpening: host.selectOpening,
                    onSelectCandidate: (candidateKey) => host.selectCandidate(candidateKey),
                    onDrawRegion: host.setRegionFromBox,
                    onCancelRegion: host.cancelRegion,
                  }
                : null
            }
            wallLayer={
              wall.panelOpen
                ? {
                    tool: wall.tool,
                    regionBox: wall.region?.sheet_id === sheet.id ? wall.region.bbox : null,
                    candidates: wall.visibleCandidates,
                    selectedId: wall.selectedId,
                    onSelectCandidate: (candidateId) => wall.selectCandidate(candidateId),
                    onDrawRegion: wall.setRegionFromBox,
                    onCancelRegion: wall.cancelRegion,
                  }
                : null
            }
            onCreateAxis={(start, end) => {
              grid.createAxis(start, end)
              onToolChange('select')
            }}
            referenceExtent={grid.panelOpen ? {
              selecting: currentExtent?.selecting ?? false,
              box: currentExtent?.box ?? null,
              onSelect: (box) => setReferenceExtent({ sheetId: sheet.id, box, selecting: false }),
              onCancel: () => setReferenceExtent({ sheetId: sheet.id, box: currentExtent?.box ?? null, selecting: false }),
            } : undefined}
            reviewLayer={reviewOpen ? reviewLayer : null}
            highlightedEntityIds={highlightedEntityIds}
            measureHighlight={measureHighlight && (!measureHighlight.sheet_id || measureHighlight.sheet_id === sheet.id) ? measureHighlight : null}
            lockMarkers={Boolean(activeMerge)}
            correctionHint={
              activeMerge
                ? `Click the occurrence to merge into ${activeMerge.keep.reference} · Esc cancels`
                : null
            }
          />
          {entitiesError ? (
            <div style={{ position: 'absolute', top: 8, left: 8, right: 8, zIndex: 6 }}>
              <ErrorBanner message={entitiesError} onRetry={onRetryEntities} />
            </div>
          ) : null}
          {entitiesLoading ? (
            <span
              style={{
                position: 'absolute',
                top: 8,
                right: 10,
                zIndex: 5,
                background: 'rgba(251,250,246,.9)',
                border: '1px solid var(--line)',
                borderRadius: 999,
                padding: '3px 8px',
                fontSize: 9.5,
                color: 'var(--muted)',
              }}
            >
              Loading markers…
            </span>
          ) : null}
        </div>
        {dimensions.panelOpen ? (
          <DimensionPanel
            workspace={dimensions}
            sheetId={sheet.id}
            entities={entities}
            onConfirmScheduleFields={(recordId, fields) => {
              void api
                .confirmScheduleFields(recordId, { fields, by: 'QS' })
                .then(() => notify('Schedule fields confirmed; a blank quantity stays unknown.', 'info'))
                .catch((cause) => notify(cause instanceof Error ? cause.message : 'The confirmation failed.', 'error'))
            }}
          />
        ) : schedule.panelOpen ? (
          <SchedulePanel
            workspace={schedule}
            sheet={sheet}
            onOpenSheet={onOpenSheet}
            onFocusBox={(sheetId, box) => onFocusBox(sheetId, box)}
          />
        ) : room.panelOpen ? (
          <RoomProposalPanel
            workspace={room}
            sheet={sheet}
            onOpenSheet={onOpenSheet}
            onFocusBox={(sheetId, box) => onFocusBox(sheetId, box)}
          />
        ) : host.panelOpen ? (
          <HostSuggestionPanel
            workspace={host}
            sheet={sheet}
            onOpenSheet={onOpenSheet}
            onFocusBox={(sheetId, box) => onFocusBox(sheetId, box)}
          />
        ) : wall.panelOpen ? (
          <WallSuggestionPanel
            workspace={wall}
            sheet={sheet}
            entities={entities}
            onOpenSheet={onOpenSheet}
            onOpenGridReference={(candidate) => {
              if (candidate.focus_box) onFocusBox(sheet.id, candidate.focus_box)
              wall.setPanelOpen(false)
              grid.setPanelOpen(true)
              grid.setVisible(true)
              notify(
                candidate.grid_reference
                  ? `Grid reference: ${candidate.grid_reference} (${candidate.sheet_reference})`
                  : `No grid reference for this proposal on ${candidate.sheet_reference}.`,
                'info',
              )
            }}
            onTraceManually={() => {
              wall.setPanelOpen(false)
              wall.setTool('none')
              onToolChange('wall')
            }}
          />
        ) : grid.panelOpen ? (
          <GridPanel
            grid={grid}
            tool={tool}
            onToolChange={onToolChange}
            referenceExtent={{
              box: currentExtent?.box ?? null,
              selecting: currentExtent?.selecting ?? false,
              select: () => setReferenceExtent({ sheetId: sheet.id, box: currentExtent?.box ?? null, selecting: true }),
              clear: () => setReferenceExtent(null),
              displayRotation: () => stageRef.current?.displayRotation() ?? null,
            }}
          />
        ) : benchmark.panelOpen ? (
          <BenchmarkPanel workspace={benchmark} sheet={sheet} />
        ) : detector.panelOpen ? (
          <DetectorPanel
            workspace={detector}
            sheet={sheet}
            onFindSimilar={(candidate) => {
              if (!detector.activeRunId) return
              openSimilarity(true)
              similarity.startFromCandidate(detector.activeRunId, sheet.id, candidate)
            }}
          />
        ) : similarity.panelOpen ? (
          <SimilarityPanel
            workspace={similarity}
            sheet={sheet}
            drawings={drawings}
            entityTypes={entityTypes}
            sections={sections}
            currency={project.currency}
            onView={viewMatch}
          />
        ) : reviewOpen ? (
          <ReviewPanel
            projectId={project.id}
            sheets={sheets}
            entityTypes={entityTypes}
            notify={notify}
            onClose={onCloseReview}
            onLocate={onReviewLocate}
            onFindSimilar={onReviewFindSimilar}
            onUndo={onUndo}
            onRedo={onRedo}
            undoAvailable={undoAvailable}
            redoAvailable={redoAvailable}
            onRegionOverlayChange={setReviewLayer}
          />
        ) : (
        <EntityInspector
          entity={selectedEntity}
          sheet={sheet}
          drawing={drawing}
          entityTypes={entityTypes}
          sections={sections}
          activeItem={activeItem}
          summary={summary}
          onUpdate={onUpdateEntity}
          onRequestDelete={onRequestDeleteEntity}
          onVerifyItem={onVerifyItem}
          onOpenSheet={onOpenSheet}
          onSelectItem={onSelectItem}
          onFindSimilar={(entity, scope) => {
            openSimilarity(true)
            void similarity.startFromEntity(entity, scope)
          }}
          onConfirm={(row) => void takeoff.confirmEntity(row.id).catch(() => undefined)}
          onReject={(row, reason) => void takeoff.rejectEntity(row.id, reason).catch(() => undefined)}
          onRestore={(row) => void takeoff.restoreEntity(row.id).catch(() => undefined)}
          onBeginMerge={beginMerge}
          onSplit={(row, body) => void takeoff.splitEntity(row.id, body).catch(() => undefined)}
          busy={takeoff.busy}
          mergePickActive={Boolean(activeMerge)}
          sheetEntities={entities}
        />
        )}
          </div>
        </div>
      </div>

      {activeMerge && activeMerge.absorb ? (
        <ConfirmDialog
          title="Merge these occurrences?"
          description={`${activeMerge.absorb.reference} (${activeMerge.absorb.type_code}) will be marked as a rejected duplicate of ${activeMerge.keep.reference} and kept as evidence. The bill quantity drops by one. You can undo this.`}
          confirmLabel="Merge occurrences"
          busy={takeoff.busy}
          onCancel={() =>
            setMergePick({ sheetId: sheet.id, keepId: activeMerge.keep.id, absorbId: null })
          }
          onConfirm={() => {
            const keepId = activeMerge.keep.id
            const absorbId = activeMerge.absorb?.id
            if (!absorbId) return
            setMergePick(null)
            void takeoff
              .mergeEntities(keepId, [absorbId])
              .then(() => onSelectEntity(keepId))
              .catch(() => undefined)
          }}
        />
      ) : null}
    </section>
  )
}
