import { useCallback, useRef, useState } from 'react'

import type {
  BOQItem,
  BOQSection,
  Drawing,
  Entity,
  EntityPatch,
  EntityType,
  ItemSummary,
  Project,
  Sheet,
  Tool,
} from '../api/types'
import type { Point } from '../lib/coordinates'
import { CanvasStage, type StageHandle } from './CanvasStage'
import { EntityInspector } from './EntityInspector'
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
}) {
  const stageRef = useRef<StageHandle>(null)
  const [zoom, setZoom] = useState(1)
  const handleZoom = useCallback((value: number) => setZoom(value), [])
  const sheets = drawings.flatMap((drawing) => drawing.sheets)
  const drawing = drawings.find((row) => row.id === sheet.drawing_id) ?? null
  const selectedEntity = entities.find((entity) => entity.id === selectedEntityId) ?? null
  const activeItemLabel = activeItem ? `${activeItem.code} ${activeItem.description || 'row'}`.trim() : null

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
            onSelectEntity={onSelectEntity}
            onCreateEntity={onCreateEntity}
            onMoveEntity={onMoveEntity}
            onZoomChange={handleZoom}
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
      </div>
    </section>
  )
}
