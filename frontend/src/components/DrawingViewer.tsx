import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import type {
  BOQItem,
  BOQSection,
  Drawing,
  Entity,
  EntityPatch,
  EntityType,
  FocusRequest,
  ItemSummary,
  NormPoint,
  Project,
  Sheet,
  Tool,
} from '../api/types'
import { useEntityReferences, useItemReferences } from '../api/queries'
import { useGridWorkspace } from '../hooks/useGridWorkspace'
import { highlightAxes, type TraceKind } from '../lib/references'
import type { Point } from '../lib/coordinates'
import { CanvasStage, type StageHandle } from './CanvasStage'
import { EntityInspector } from './EntityInspector'
import { GridPanel } from './GridPanel'
import { SheetRail } from './SheetRail'
import { ErrorBanner, type ToastKind } from './ui'
import { ViewerToolbar } from './ViewerToolbar'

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
}) {
  const stageRef = useRef<StageHandle>(null)
  const [zoom, setZoom] = useState(1)
  const handleZoom = useCallback((value: number) => setZoom(value), [])
  const sheets = drawings.flatMap((drawing) => drawing.sheets)
  const drawing = drawings.find((row) => row.id === sheet.drawing_id) ?? null
  const selectedEntity = entities.find((entity) => entity.id === selectedEntityId) ?? null
  const activeItemLabel = activeItem ? `${activeItem.code} ${activeItem.description || 'row'}`.trim() : null
  const grid = useGridWorkspace(sheet.id, notify)
  const { panelOpen, setPanelOpen, selectAxis } = grid
  // Axes behind the selected bill row's (or marker's) references on this sheet.
  const itemReferences = useItemReferences(selectedItemId)
  const entityReferences = useEntityReferences(selectedEntityId)
  const highlightAxisIds = useMemo(() => {
    const rows = [...(itemReferences.data?.entities ?? [])]
    if (entityReferences.data) rows.push(entityReferences.data)
    return highlightAxes(rows, sheet.id)
  }, [itemReferences.data, entityReferences.data, sheet.id])
  const snapAngles = useMemo(() => grid.systems.flatMap((system) => system.family_angles), [grid.systems])

  // Marker tools and grid editing are separate modes.
  useEffect(() => {
    if (panelOpen && (tool === 'door' || tool === 'window' || tool === 'wall' || tool === 'area')) setPanelOpen(false)
  }, [panelOpen, setPanelOpen, tool])
  useEffect(() => {
    if (!panelOpen && tool === 'axis') onToolChange('select')
  }, [panelOpen, tool, onToolChange])

  const handleSelectEntity = useCallback(
    (entityId: string | null) => {
      if (entityId) {
        setPanelOpen(false)
        selectAxis(null)
      }
      onSelectEntity(entityId)
    },
    [onSelectEntity, selectAxis, setPanelOpen],
  )

  const handleSelectAxis = useCallback(
    (axisId: string | null) => {
      selectAxis(axisId)
      if (axisId) {
        setPanelOpen(true)
        onSelectEntity(null)
      }
    },
    [onSelectEntity, selectAxis, setPanelOpen],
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
            grid.setVisible(true)
            onSelectEntity(null)
            if (tool !== 'select' && tool !== 'axis') onToolChange('select')
          }
        }}
        gridsVisible={grid.visible}
        onToggleGridsVisible={() => grid.setVisible(!grid.visible)}
        gridAxisCount={grid.systems.reduce((total, system) => total + system.counts.axes, 0)}
      />
      <div className="viewer-body">
        <SheetRail drawings={drawings} activeSheetId={sheet.id} onSelect={onOpenSheet} />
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
            onCreateAxis={(start, end) => {
              grid.createAxis(start, end)
              onToolChange('select')
            }}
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
        {grid.panelOpen ? (
          <GridPanel grid={grid} tool={tool} onToolChange={onToolChange} />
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
        />
        )}
      </div>
    </section>
  )
}
