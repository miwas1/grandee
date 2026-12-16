import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Building2, FilePlus2, FolderOpen } from 'lucide-react'

import { ApiError, api } from './api/client'
import {
  useBoq,
  useEntityTypes,
  useHistoryStatus,
  useInvalidateWorkspace,
  useItemSummary,
  useProject,
  useProjects,
  useSaving,
  useSheetEntities,
  queryKeys,
} from './api/queries'
import type { Entity, EntityPatch, EntityReferences, FocusRequest, NormPoint, Project, Tool } from './api/types'
import { BOQPanel } from './components/BOQPanel'
import { DrawingViewer } from './components/DrawingViewer'
import { ProjectDialog } from './components/ProjectDialog'
import { TopBar } from './components/TopBar'
import {
  ConfirmDialog,
  EmptyState,
  ErrorBanner,
  Spinner,
  ToastStack,
  type ToastKind,
  type ToastMessage,
} from './components/ui'
import { useResizableSplit } from './hooks/useResizableSplit'
import { handled } from './lib/async'
import type { TraceKind } from './lib/references'

const PROJECT_KEY = 'grandee.projectId'

function errorMessage(error: unknown): string | null {
  if (!error) return null
  return error instanceof Error ? error.message : 'Something went wrong.'
}

export default function App() {
  const queryClient = useQueryClient()
  const [projectId, setProjectIdState] = useState<string | null>(() => window.localStorage.getItem(PROJECT_KEY))
  const [sheetId, setSheetId] = useState<string | null>(null)
  const [selectedItemId, setSelectedItemId] = useState<string | null>(null)
  const [selectedEntityId, setSelectedEntityId] = useState<string | null>(null)
  const [tool, setTool] = useState<Tool>('select')
  const [createOpen, setCreateOpen] = useState(false)
  const [pendingDelete, setPendingDelete] = useState<Entity | null>(null)
  const [toasts, setToasts] = useState<ToastMessage[]>([])
  const [uploading, setUploading] = useState(false)
  const [focusRequest, setFocusRequest] = useState(0)
  // Bill reference navigation: zoom request and the entity to select once its sheet opens.
  const [focus, setFocus] = useState<FocusRequest | null>(null)
  const pendingEntity = useRef<string | null>(null)
  const toastId = useRef(0)
  const uploadInput = useRef<HTMLInputElement>(null)
  const { width: billWidth, onPointerDown: onSplitterDown } = useResizableSplit()

  const setProjectId = useCallback((next: string | null) => {
    setProjectIdState(next)
    if (next) window.localStorage.setItem(PROJECT_KEY, next)
    else window.localStorage.removeItem(PROJECT_KEY)
  }, [])

  const notify = useCallback((message: string, kind: ToastKind = 'info') => {
    const id = ++toastId.current
    setToasts((current) => [...current, { id, message, kind }])
    window.setTimeout(() => {
      setToasts((current) => current.filter((toast) => toast.id !== id))
    }, kind === 'error' ? 8000 : 5000)
  }, [])

  const projectsQuery = useProjects()
  const projectQuery = useProject(projectId)
  const boqQuery = useBoq(projectId)
  const typesQuery = useEntityTypes()
  const historyQuery = useHistoryStatus(projectId)
  const entitiesQuery = useSheetEntities(sheetId)
  const summaryQuery = useItemSummary(selectedItemId)
  const saving = useSaving()
  const invalidate = useInvalidateWorkspace(projectId)

  const projects = projectsQuery.data ?? []
  const project: Project | null = projectQuery.data ?? null
  const boq = boqQuery.data
  const sections = boq?.sections ?? []
  const allItems = sections.flatMap((section) => section.items)
  const activeItem = allItems.find((item) => item.id === selectedItemId) ?? null
  const sheets = project?.drawings.flatMap((drawing) => drawing.sheets) ?? []
  const sheet = sheets.find((row) => row.id === sheetId) ?? null
  const entities = entitiesQuery.data ?? []
  const selectedEntity = entities.find((entity) => entity.id === selectedEntityId) ?? null
  const entityTypes = typesQuery.data ?? []

  useEffect(() => {
    if (!projectsQuery.data && projectsQuery.isLoading) return
    if (projectId && projects.some((row) => row.id === projectId)) return
    const next = projects[0]?.id ?? null
    setProjectId(next)
  }, [projects, projectId, projectsQuery.data, projectsQuery.isLoading, setProjectId])

  useEffect(() => {
    if (!project) return
    const available = project.drawings.flatMap((drawing) => drawing.sheets)
    if (sheetId && available.some((row) => row.id === sheetId)) return
    setSheetId(available[0]?.id ?? null)
  }, [project, sheetId])

  useEffect(() => {
    setSelectedItemId(null)
    setSelectedEntityId(null)
    setTool('select')
    setSheetId(null)
  }, [projectId])

  useEffect(() => {
    setSelectedEntityId(pendingEntity.current)
    pendingEntity.current = null
  }, [sheetId])

  const onMutationError = useCallback(
    (cause: unknown) => notify(cause instanceof Error ? cause.message : 'The change could not be saved.', 'error'),
    [notify],
  )

  const uploadMutation = useMutation({
    mutationFn: (file: File) => api.uploadDrawing(projectId as string, file),
    onMutate: () => setUploading(true),
    onSuccess: (drawing) => {
      setUploading(false)
      invalidate()
      const firstSheet = drawing.sheets[0]
      if (firstSheet) setSheetId(firstSheet.id)
      notify(
        `Uploaded ${drawing.original_filename} · ${drawing.page_count} sheet${drawing.page_count === 1 ? '' : 's'} stored.`,
        'info',
      )
    },
    onError: (cause) => {
      setUploading(false)
      onMutationError(cause)
    },
  })

  // Undo/redo return the new history status: apply it at once so the
  // buttons and shortcuts never act on a stale "nothing to redo" state.
  const onHistoryError = useCallback(
    (cause: unknown) => {
      if (cause instanceof ApiError && cause.status === 409 && /^Nothing to (undo|redo)/.test(cause.message)) {
        if (projectId) void queryClient.invalidateQueries({ queryKey: queryKeys.history(projectId) })
        return
      }
      onMutationError(cause)
    },
    [onMutationError, projectId, queryClient],
  )

  const undoMutation = useMutation({
    mutationFn: () => api.undo(projectId as string),
    onSuccess: (status) => {
      if (projectId) queryClient.setQueryData(queryKeys.history(projectId), status)
      void invalidate()
      setSelectedEntityId(null)
      notify('Last change undone.', 'info')
    },
    onError: onHistoryError,
  })

  const redoMutation = useMutation({
    mutationFn: () => api.redo(projectId as string),
    onSuccess: (status) => {
      if (projectId) queryClient.setQueryData(queryKeys.history(projectId), status)
      void invalidate()
      setSelectedEntityId(null)
      notify('Change restored.', 'info')
    },
    onError: onHistoryError,
  })

  const updateEntityMutation = useMutation({
    mutationFn: ({ entityId, patch }: { entityId: string; patch: EntityPatch }) =>
      api.updateEntity(entityId, patch),
    onSuccess: (updated) => {
      // Show the saved marker immediately; totals refresh in the background.
      queryClient.setQueryData<Entity[]>(queryKeys.entities(updated.sheet_id), (current) =>
        current?.map((entity) => (entity.id === updated.id ? updated : entity)),
      )
      void invalidate()
      if (updated.boq_item_id) setSelectedItemId(updated.boq_item_id)
    },
    onError: onMutationError,
  })

  const createEntityMutation = useMutation({
    mutationFn: (point: { x: number; y: number }) => {
      if (!sheet) throw new Error('Open a sheet before marking.')
      const category = tool === 'door' ? 'door' : 'window'
      const type = entityTypes.find((row) => row.category === category)
      if (!type) throw new Error(`No ${category} classification is available.`)
      return api.createEntity(sheet.id, {
        entity_type_id: type.id,
        x: point.x,
        y: point.y,
        boq_item_id: selectedItemId,
      })
    },
    onSuccess: (entity) => {
      queryClient.setQueryData<Entity[]>(queryKeys.entities(entity.sheet_id), (current) =>
        current ? [...current.filter((row) => row.id !== entity.id), entity] : current,
      )
      void invalidate()
      setSelectedEntityId(entity.id)
      setTool('select')
      if (!entity.boq_item_id) {
        notify('Marker added. Select a bill row and link it from the inspector.', 'info')
      }
    },
    onError: onMutationError,
  })

  const createTracedMutation = useMutation({
    mutationFn: ({ kind, points }: { kind: TraceKind; points: NormPoint[] }) => {
      if (!sheet) throw new Error('Open a sheet before tracing.')
      const type = entityTypes.find((row) => row.category === kind)
      if (!type) throw new Error(`No ${kind} classification is available.`)
      return api.createEntity(sheet.id, {
        entity_type_id: type.id,
        points,
        boq_item_id: selectedItemId,
      })
    },
    onSuccess: (entity) => {
      queryClient.setQueryData<Entity[]>(queryKeys.entities(entity.sheet_id), (current) =>
        current ? [...current.filter((row) => row.id !== entity.id), entity] : current,
      )
      void invalidate()
      setSelectedEntityId(entity.id)
      notify(
        `${entity.type_name} ${entity.reference} traced (${entity.points.length} points).${entity.boq_item_id ? '' : ' Link it to a bill row from the inspector.'}`,
        'info',
      )
    },
    onError: onMutationError,
  })

  const handleOpenReference = useCallback(
    (row: EntityReferences) => {
      setTool('select')
      if (row.sheet_id !== sheetId) {
        pendingEntity.current = row.entity_id
        setSheetId(row.sheet_id)
      } else {
        setSelectedEntityId(row.entity_id)
      }
      setFocus({ sheetId: row.sheet_id, box: row.focus_box, nonce: Date.now() })
    },
    [sheetId],
  )

  const deleteEntityMutation = useMutation({
    mutationFn: (entityId: string) => api.deleteEntity(entityId),
    onSuccess: (_result, entityId) => {
      if (sheetId) {
        queryClient.setQueryData<Entity[]>(queryKeys.entities(sheetId), (current) =>
          current?.filter((entity) => entity.id !== entityId),
        )
      }
      setPendingDelete(null)
      setSelectedEntityId(null)
      invalidate()
      notify('Marker removed. Use undo to restore it.', 'info')
    },
    onError: (cause) => {
      setPendingDelete(null)
      onMutationError(cause)
    },
  })

  const verifyItemMutation = useMutation({
    mutationFn: (itemId: string) => api.verifyItem(itemId),
    onSuccess: () => {
      invalidate()
      notify('Quantity verified against the linked evidence.', 'info')
    },
    onError: onMutationError,
  })

  const handleSelectEntity = useCallback(
    (entityId: string | null) => {
      setSelectedEntityId(entityId)
      if (!entityId) return
      const entity = entities.find((row) => row.id === entityId)
      if (entity?.boq_item_id) setSelectedItemId(entity.boq_item_id)
    },
    [entities],
  )

  const handleOpenSheet = useCallback((nextSheetId: string) => {
    setSheetId(nextSheetId)
    setSelectedEntityId(null)
    setTool('select')
  }, [])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null
      const typing =
        Boolean(target) &&
        (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable)

      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z' && !typing) {
        event.preventDefault()
        // Only act when there is something to undo/redo in an open project.
        // The server is the authority on what can be undone; an empty stack is a quiet no-op.
        if (!projectId || document.querySelector('[role="dialog"]')) return
        if (undoMutation.isPending || redoMutation.isPending) return
        if (event.shiftKey) redoMutation.mutate()
        else undoMutation.mutate()
        return
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'y' && !typing) {
        event.preventDefault()
        if (projectId && !undoMutation.isPending && !redoMutation.isPending) redoMutation.mutate()
        return
      }
      if (event.key === 'Escape') {
        if (document.querySelector('[role="dialog"]')) return
        setTool('select')
        setSelectedEntityId(null)
        return
      }
      if (typing || event.metaKey || event.ctrlKey || event.altKey) return
      if (!sheetId || document.querySelector('[role="dialog"]')) return
      if (event.key.toLowerCase() === 'v') setTool('select')
      else if (event.key.toLowerCase() === 'd') setTool('door')
      else if (event.key.toLowerCase() === 'w') setTool('window')
      else if (event.key.toLowerCase() === 'l') setTool('wall')
      else if (event.key.toLowerCase() === 'p') setTool('area')
      else if ((event.key === 'Delete' || event.key === 'Backspace') && selectedEntity) {
        event.preventDefault()
        setPendingDelete(selectedEntity)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [redoMutation, undoMutation, selectedEntity, projectId, sheetId])

  const exportUrl = project ? api.exportUrl(project.id) : null

  const createProject = async (values: { name: string; client_name: string; location: string }) => {
    const created = await api.createProject(values)
    await queryClient.invalidateQueries({ queryKey: ['projects'] })
    setProjectId(created.id)
    setCreateOpen(false)
    notify('Project created. Upload a drawing to begin.', 'info')
  }

  const projectsLoading = projectsQuery.isLoading && !projectsQuery.data
  const projectLoading = Boolean(projectId) && projectQuery.isLoading && !project

  return (
    <div className="app-shell">
      <TopBar
        projects={projects}
        project={project}
        onSelectProject={setProjectId}
        onCreateProject={() => setCreateOpen(true)}
        onPickFile={() => uploadInput.current?.click()}
        uploading={uploading}
        saving={saving}
        history={historyQuery.data}
        onUndo={() => undoMutation.mutate()}
        onRedo={() => redoMutation.mutate()}
        exportUrl={exportUrl}
      />

      <input
        ref={uploadInput}
        type="file"
        accept="application/pdf,.pdf"
        className="sr-only"
        aria-label="Upload architectural PDF"
        onChange={(event) => {
          const file = event.target.files?.[0]
          if (file && projectId) uploadMutation.mutate(file)
          event.target.value = ''
        }}
      />

      {projectsLoading || projectLoading ? (
        <div className="workspace">
          <div className="empty-state">
            <Spinner label="Opening workspace…" />
          </div>
        </div>
      ) : null}

      {projectsQuery.isError ? (
        <div className="workspace">
          <div className="empty-state">
            <ErrorBanner
              message={errorMessage(projectsQuery.error) ?? 'Projects could not be loaded.'}
              onRetry={() => projectsQuery.refetch()}
            />
          </div>
        </div>
      ) : null}

      {!projectsLoading && !projectLoading && !projectsQuery.isError && projects.length === 0 ? (
        <div className="workspace">
          <EmptyState
            icon={<Building2 size={20} />}
            title="Create your first project"
            description="Grandee keeps every measured quantity tied to the drawing it came from. Start a project, upload an architectural PDF, then build the bill alongside the drawing."
            action={
              <button type="button" className="btn btn-primary" onClick={() => setCreateOpen(true)}>
                <FolderOpen size={13} /> New project
              </button>
            }
          />
        </div>
      ) : null}

      {!projectsLoading && !projectLoading && !projectsQuery.isError && project ? (
        <main className="workspace">
          <BOQPanel
            project={project}
            boq={boq}
            loading={boqQuery.isLoading}
            error={errorMessage(boqQuery.error)}
            onRetry={() => boqQuery.refetch()}
            selectedItemId={selectedItemId}
            onSelectItem={setSelectedItemId}
            onOpenSheet={handleOpenSheet}
            notify={notify}
            width={billWidth}
            focusRequest={focusRequest}
            onOpenReference={handleOpenReference}
          />
          <div
            className="splitter"
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize bill panel"
            aria-valuenow={Math.round(billWidth)}
            aria-valuemin={380}
            aria-valuemax={900}
            onPointerDown={onSplitterDown}
          />
          {sheet ? (
            <DrawingViewer
              project={project}
              sheet={sheet}
              drawings={project.drawings}
              entities={entities}
              entitiesLoading={entitiesQuery.isLoading}
              entitiesError={errorMessage(entitiesQuery.error)}
              onRetryEntities={() => entitiesQuery.refetch()}
              tool={tool}
              onToolChange={setTool}
              selectedEntityId={selectedEntityId}
              selectedItemId={selectedItemId}
              entityTypes={entityTypes}
              sections={sections}
              activeItem={activeItem}
              summary={summaryQuery.data}
              onSelectEntity={handleSelectEntity}
              onCreateEntity={(point) => createEntityMutation.mutate(point)}
              onUpdateEntity={(entityId, patch) => handled(updateEntityMutation.mutateAsync({ entityId, patch }))}
              onMoveEntity={(entityId, point) =>
                updateEntityMutation.mutate({ entityId, patch: { x: point.x, y: point.y } })
              }
              onRequestDeleteEntity={setPendingDelete}
              onVerifyItem={(itemId) => verifyItemMutation.mutate(itemId)}
              onSelectItem={(itemId) => {
                setSelectedItemId(itemId)
                setFocusRequest((value) => value + 1)
              }}
              onOpenSheet={handleOpenSheet}
              notify={notify}
              onCreateTraced={(kind, points) => createTracedMutation.mutate({ kind, points })}
              focus={focus}
            />
          ) : (
            <section className="viewer-panel" aria-label="Drawing viewer">
              <EmptyState
                icon={<FilePlus2 size={20} />}
                title={project.drawings.length ? 'Choose a sheet' : 'No drawing yet'}
                description={
                  project.drawings.length
                    ? 'Select a sheet from the rail to view and mark it.'
                    : 'Upload an architectural PDF. Grandee stores the original bytes, enumerates every page and keeps measurements private on this machine.'
                }
                action={
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => uploadInput.current?.click()}
                  >
                    <FilePlus2 size={13} /> Upload PDF
                  </button>
                }
              />
            </section>
          )}
        </main>
      ) : null}

      <ToastStack
        toasts={toasts}
        onDismiss={(id) => setToasts((current) => current.filter((toast) => toast.id !== id))}
      />

      {createOpen ? <ProjectDialog onClose={() => setCreateOpen(false)} onCreate={createProject} /> : null}

      {pendingDelete ? (
        <ConfirmDialog
          title="Remove this marker?"
          description={`${pendingDelete.reference} (${pendingDelete.type_code}) will be removed from the sheet. Any bill row it feeds loses one count. You can undo this.`}
          confirmLabel="Remove marker"
          busy={deleteEntityMutation.isPending}
          onCancel={() => setPendingDelete(null)}
          onConfirm={() => deleteEntityMutation.mutate(pendingDelete.id)}
        />
      ) : null}

      {projectQuery.isError ? (
        <div className="toast-stack">
          <div className="toast error" role="alert">
            {errorMessage(projectQuery.error) ?? 'The project could not be loaded.'}
          </div>
        </div>
      ) : null}
    </div>
  )
}
