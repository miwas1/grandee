import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Building2, FilePlus2, FolderOpen } from 'lucide-react'

import { ApiError, api } from './api/client'
import {
  useBoq,
  useEntityTypes,
  useHistoryStatus,
  useInvalidateTakeoff,
  useInvalidateWorkspace,
  useItemBreakdown,
  useItemSummary,
  useProject,
  useProjects,
  useSaving,
  useSheetEntities,
  queryKeys,
} from './api/queries'
import type {
  PricingMode,
  RateDecision,
  SpecChangePreview,
  BreakdownOccurrence,
  Entity,
  EntityPatch,
  EntityReferences,
  FocusRequest,
  MeasureHighlight,
  NormPoint,
  Project,
  ReviewIssueRow,
  Tool,
} from './api/types'
import { AnalysisPanel } from './components/AnalysisPanel'
import { ExportReviewedDialog } from './components/ExportReviewedDialog'
import { SpecChangeDialog } from './components/SpecChangeDialog'
import { BOQPanel } from './components/BOQPanel'
import { DrawingViewer } from './components/DrawingViewer'
import { ProjectDialog } from './components/ProjectDialog'
import { ReconcilePanel } from './components/ReconcilePanel'
import { TopBar } from './components/TopBar'
import {
  ConfirmDialog,
  EmptyState,
  ErrorBanner,
  Modal,
  Spinner,
  ToastStack,
  type ToastKind,
  type ToastMessage,
} from './components/ui'
import { useResizableSplit } from './hooks/useResizableSplit'
import { useTakeoffWorkspace } from './hooks/useTakeoffWorkspace'
import { handled } from './lib/async'
import type { TraceKind } from './lib/references'
import type { ReviewLocateTarget, SimilarityOpenRequest } from './lib/review'
import { movedEntityPatch, occurrenceFocusBox, rowNavigationTarget } from './lib/takeoff'
import { highlightBox } from './lib/measure'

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
  // Day 3: Analyse Drawings dialog (opened from TopBar or shortcut A).
  const [analysisOpen, setAnalysisOpen] = useState(false)
  // Stage 4E: schedule reconciliation panel linked to the BOQ.
  const [reconcileOpen, setReconcileOpen] = useState(false)
  // Day 3: Review workspace side panel (TopBar "Review" or shortcut R).
  const [reviewOpen, setReviewOpen] = useState(false)
  // Review "Find similar" (F): the occurrence to open Find Similar on once its sheet loads.
  const [findSimilarRequest, setFindSimilarRequest] = useState<SimilarityOpenRequest | null>(null)
  const [pendingDelete, setPendingDelete] = useState<Entity | null>(null)
  const [toasts, setToasts] = useState<ToastMessage[]>([])
  const [exportBlockers, setExportBlockers] = useState<string[] | null>(null)
  const [uploading, setUploading] = useState(false)
  const [focusRequest, setFocusRequest] = useState(0)
  // Bill reference navigation: zoom request and the entity to select once its sheet opens.
  const [focus, setFocus] = useState<FocusRequest | null>(null)
  // Day 3: grid axes highlighted from a breakdown grid-location click.
  const [highlightedAxisRequest, setHighlightedAxisRequest] = useState<
    { sheetId: string; axisIds: string[]; nonce: number } | null
  >(null)
  // Row selection bumps this so clicking the same row again re-opens its sheet.
  const [rowNavNonce, setRowNavNonce] = useState(0)
  const navigatedRow = useRef<string | null>(null)
  const suppressRowNav = useRef(false)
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

  const day4StatusQuery = useQuery({
    queryKey: ['day4-status'],
    queryFn: () => api.day4Status(),
    refetchOnWindowFocus: false,
  })
  const reconciliationEnabled = Boolean(day4StatusQuery.data?.schedule_reconciliation_enabled)
  // Day 5: measured quantities, generation, review panel and typed workbook.
  const measureStatusQuery = useQuery({
    queryKey: ['measure-status'],
    queryFn: () => api.measureStatus(),
    refetchOnWindowFocus: false,
  })
  const measuredEnabled = Boolean(measureStatusQuery.data?.measured_boq_enabled)
  const [measureHighlight, setMeasureHighlight] = useState<MeasureHighlight | null>(null)
  const projectsQuery = useProjects()
  const projectQuery = useProject(projectId)
  const boqQuery = useBoq(projectId)
  const typesQuery = useEntityTypes()
  const historyQuery = useHistoryStatus(projectId)
  const entitiesQuery = useSheetEntities(sheetId)
  const summaryQuery = useItemSummary(selectedItemId)
  const selectedBreakdownQuery = useItemBreakdown(selectedItemId)
  const saving = useSaving()
  const invalidate = useInvalidateWorkspace(projectId)
  const invalidateTakeoff = useInvalidateTakeoff(projectId)
  const takeoff = useTakeoffWorkspace(projectId, notify)

  const projects = projectsQuery.data ?? []
  const project: Project | null = projectQuery.data ?? null
  const boq = boqQuery.data
  const sections = boq?.sections ?? []
  const allItems = sections.flatMap((section) => section.items)
  const activeItem = allItems.find((item) => item.id === selectedItemId) ?? null
  const sheets = project?.drawings.flatMap((drawing) => drawing.sheets) ?? []
  const sheet = sheets.find((row) => row.id === sheetId) ?? null
  const entities = useMemo(() => entitiesQuery.data ?? [], [entitiesQuery.data])
  const selectedEntity = entities.find((entity) => entity.id === selectedEntityId) ?? null
  const entityTypes = useMemo(() => typesQuery.data ?? [], [typesQuery.data])
  const selectedBreakdownData = useMemo(
    () =>
      selectedBreakdownQuery.data && selectedBreakdownQuery.data.item_id === selectedItemId
        ? selectedBreakdownQuery.data
        : undefined,
    [selectedBreakdownQuery.data, selectedItemId],
  )
  const contributingEntityIds = useMemo(() => {
    if (!selectedItemId || !selectedBreakdownData || !sheetId) return []
    return selectedBreakdownData.occurrences
      .filter((occ) => occ.sheet_id === sheetId)
      .map((occ) => occ.id)
  }, [selectedItemId, selectedBreakdownData, sheetId])
  const extraHighlightAxisIds = useMemo(
    () =>
      highlightedAxisRequest && highlightedAxisRequest.sheetId === sheetId
        ? highlightedAxisRequest.axisIds
        : [],
    [highlightedAxisRequest, sheetId],
  )
  const hasGeneratedSections = sections.some((section) => Boolean(section.generated_category))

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
    // Review needs a sheet to show; close it if the project has none left.
    if (available.length === 0) setReviewOpen(false)
    setSheetId(available[0]?.id ?? null)
  }, [project, sheetId])

  useEffect(() => {
    setSelectedItemId(null)
    setSelectedEntityId(null)
    setTool('select')
    setSheetId(null)
    setAnalysisOpen(false)
    setReviewOpen(false)
    setFindSimilarRequest(null)
    setHighlightedAxisRequest(null)
    navigatedRow.current = null
    suppressRowNav.current = false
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
      // Day 3: an open Analyse Drawings panel lists the new drawing's sheets.
      if (projectId) void queryClient.invalidateQueries({ queryKey: queryKeys.analysisOptions(projectId) })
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
      // Day 6 (D14): the selected row may not exist after undo; drop it
      // before refetching so no per-row query asks for a removed row.
      setSelectedItemId(null)
      void invalidate()
      void invalidateTakeoff()
      setSelectedEntityId(null)
      setHighlightedAxisRequest(null)
      notify('Last change undone.', 'info')
    },
    onError: onHistoryError,
  })

  const redoMutation = useMutation({
    mutationFn: () => api.redo(projectId as string),
    onSuccess: (status) => {
      if (projectId) queryClient.setQueryData(queryKeys.history(projectId), status)
      // Day 6 (D14): the selected row may not exist after redo; drop it
      // before refetching so no per-row query asks for a removed row.
      setSelectedItemId(null)
      void invalidate()
      void invalidateTakeoff()
      setSelectedEntityId(null)
      setHighlightedAxisRequest(null)
      notify('Change restored.', 'info')
    },
    onError: onHistoryError,
  })

  // Day 3: every correction goes through the shared takeoff hook, which
  // invalidates the bill, breakdowns, review queues and classifications from
  // the server's affected_item_ids.
  const updateEntityMutation = useMutation({
    mutationFn: ({ entityId, patch }: { entityId: string; patch: EntityPatch }) =>
      takeoff.updateEntity(entityId, patch),
    onSuccess: (updated) => {
      if (updated.boq_item_id) {
        suppressRowNav.current = true
        setSelectedItemId(updated.boq_item_id)
      }
    },
  })

  // Day 6 (§3): a size/class/tag edit on a linked occurrence is previewed; if it
  // moves the occurrence to another bill row the QS sees the old and proposed
  // rows, invalidated approvals and decides the new row's rate before saving.
  const [specChange, setSpecChange] = useState<{
    entityId: string
    patch: EntityPatch
    preview: SpecChangePreview
    resolve: (entity: Entity) => void
    reject: (error: Error) => void
  } | null>(null)
  const [specChangeBusy, setSpecChangeBusy] = useState(false)
  const [specChangeError, setSpecChangeError] = useState<string | null>(null)
  const updateEntityChecked = async (entityId: string, patch: EntityPatch): Promise<Entity> => {
    const current = entities.find((row) => row.id === entityId)
    const regroups = ['attributes', 'tag', 'subtype', 'entity_type_id'].some((key) => key in patch)
    if (current?.boq_item_id && regroups) {
      let preview: SpecChangePreview | null = null
      try {
        preview = await api.previewEntityChange(entityId, patch)
      } catch (error) {
        notify(errorMessage(error) ?? 'The change could not be previewed.', 'error')
        throw error
      }
      if (preview.moves_row) {
        setSpecChangeError(null)
        return new Promise<Entity>((resolve, reject) => setSpecChange({ entityId, patch, preview: preview!, resolve, reject }))
      }
    }
    return updateEntityMutation.mutateAsync({ entityId, patch })
  }
  const applySpecChange = async (decision: RateDecision | null) => {
    if (!specChange || specChangeBusy) return
    setSpecChangeBusy(true)
    setSpecChangeError(null)
    try {
      const updated = await updateEntityMutation.mutateAsync({
        entityId: specChange.entityId,
        patch: decision ? { ...specChange.patch, rate_decision: decision } : specChange.patch,
      })
      specChange.resolve(updated)
      setSpecChange(null)
      notify(
        decision?.mode === 'reuse'
          ? 'Moved to the new row and the old rate was reused (recorded; undo with Ctrl+Z).'
          : decision?.mode === 'replace'
            ? 'Moved to the new row with the replacement rate (recorded; undo with Ctrl+Z).'
            : 'Moved to the new row; its rate is blank, so the bill shows a priced subtotal.',
        'info',
      )
    } catch (error) {
      // Keep the dialog and the QS's choice: nothing was lost.
      setSpecChangeError(errorMessage(error) ?? 'The change could not be saved.')
    } finally {
      setSpecChangeBusy(false)
    }
  }
  const cancelSpecChange = () => {
    if (!specChange || specChangeBusy) return
    specChange.reject(new Error('Change cancelled; nothing was saved.'))
    setSpecChange(null)
  }

  const createEntityMutation = useMutation({
    mutationFn: (point: { x: number; y: number }) => {
      if (!sheet) throw new Error('Open a sheet before marking.')
      const category = tool === 'door' ? 'door' : 'window'
      const type = entityTypes.find((row) => row.category === category)
      if (!type) throw new Error(`No ${category} classification is available.`)
      // Once generated sections exist, a new occurrence is verified and
      // auto-placed only when no bill row is selected; an explicitly selected
      // row always wins.
      return takeoff.createEntity(sheet.id, {
        entity_type_id: type.id,
        x: point.x,
        y: point.y,
        source: 'manual',
        ...(hasGeneratedSections ? { verification: 'verified' } : {}),
        ...(selectedItemId ? { boq_item_id: selectedItemId } : {}),
      })
    },
    onSuccess: (entity) => {
      setSelectedEntityId(entity.id)
      setTool('select')
      if (entity.boq_item_id) {
        suppressRowNav.current = true
        setSelectedItemId(entity.boq_item_id)
        setFocusRequest((value) => value + 1)
        // Generated descriptions end with a full stop; the toast adds its own.
        const rowLabel = (
          [entity.boq_item_code, entity.boq_item_description].filter(Boolean).join(' ') || 'its bill row'
        ).replace(/\.+$/, '')
        notify(
          hasGeneratedSections
            ? `Marker added as verified and placed on ${rowLabel}.`
            : `Marker added and linked to ${rowLabel}.`,
          'info',
        )
      } else if (hasGeneratedSections) {
        notify('Marker added. It has no bill row yet — regenerate the bill to place it.', 'info')
      } else {
        notify('Marker added. Select a bill row and link it from the inspector.', 'info')
      }
    },
  })

  const createTracedMutation = useMutation({
    mutationFn: ({ kind, points }: { kind: TraceKind; points: NormPoint[] }) => {
      if (!sheet) throw new Error('Open a sheet before tracing.')
      const type = entityTypes.find((row) => row.category === kind)
      if (!type) throw new Error(`No ${kind} classification is available.`)
      return takeoff.createEntity(sheet.id, {
        entity_type_id: type.id,
        points,
        boq_item_id: selectedItemId,
      })
    },
    onSuccess: (entity) => {
      setSelectedEntityId(entity.id)
      notify(
        `${entity.type_name} ${entity.reference} traced (${entity.points.length} points).${entity.boq_item_id ? '' : ' Link it to a bill row from the inspector.'}`,
        'info',
      )
    },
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
      void invalidate()
      void invalidateTakeoff()
      notify('Marker removed. Use undo to restore it.', 'info')
    },
    onError: (cause) => {
      setPendingDelete(null)
      onMutationError(cause)
    },
  })

  // Selecting a bill row: highlight its contributing occurrences and axes, and
  // open its first contributing sheet when the current sheet has none.
  const handleSelectItem = useCallback((itemId: string | null) => {
    navigatedRow.current = null
    suppressRowNav.current = false
    setRowNavNonce((value) => value + 1)
    setSelectedItemId(itemId)
    setHighlightedAxisRequest(null)
  }, [])

  const handleViewerSelectItem = useCallback(
    (itemId: string | null) => {
      handleSelectItem(itemId)
      setFocusRequest((value) => value + 1)
    },
    [handleSelectItem],
  )

  // Selecting a marker on the drawing: also select its bill row, scroll it
  // into view, and never navigate away from the sheet being inspected.
  const handleSelectEntity = useCallback(
    (entityId: string | null) => {
      setSelectedEntityId(entityId)
      setHighlightedAxisRequest(null)
      if (!entityId) return
      const entity = entities.find((row) => row.id === entityId)
      setFocusRequest((value) => value + 1)
      if (entity?.boq_item_id) {
        suppressRowNav.current = true
        setSelectedItemId(entity.boq_item_id)
      }
    },
    [entities],
  )

  const handleOpenSheet = useCallback((nextSheetId: string) => {
    setSheetId(nextSheetId)
    setSelectedEntityId(null)
    setTool('select')
  }, [])

  // Day 5: selecting a measurement operand highlights its drawing geometry,
  // opening its sheet and zooming to it when needed.
  const handleMeasureHighlight = useCallback(
    (highlight: MeasureHighlight | null) => {
      setMeasureHighlight(highlight)
      if (!highlight) return
      const targetSheet = highlight.sheet_id ?? sheetId
      if (!targetSheet) return
      if (targetSheet !== sheetId) {
        setSheetId(targetSheet)
        setSelectedEntityId(null)
      }
      if (highlight.occurrence_id) setSelectedEntityId(highlight.occurrence_id)
      const box = highlightBox(highlight)
      if (box) setFocus({ sheetId: targetSheet, box, nonce: Date.now() })
    },
    [sheetId],
  )

  // Opening a review issue target from the central review panel.
  const handleReviewTarget = useCallback(
    (row: ReviewIssueRow) => {
      if (row.target.type === 'entity') {
        if (row.sheet_id && row.sheet_id !== sheetId) {
          pendingEntity.current = row.target.id
          setSheetId(row.sheet_id)
        } else {
          setSelectedEntityId(row.target.id)
        }
        return
      }
      if (row.item_id) {
        setSelectedItemId(row.item_id)
        setFocusRequest((value) => value + 1)
      }
      if (row.sheet_id && row.sheet_id !== sheetId) {
        setSheetId(row.sheet_id)
        setSelectedEntityId(null)
      }
    },
    [sheetId],
  )

  // Navigating to an occurrence from the breakdown or evidence table.
  const handleOpenOccurrence = useCallback(
    (occ: BreakdownOccurrence) => {
      setTool('select')
      setHighlightedAxisRequest(null)
      suppressRowNav.current = true
      if (occ.sheet_id !== sheetId) {
        pendingEntity.current = occ.id
        setSheetId(occ.sheet_id)
      } else {
        setSelectedEntityId(occ.id)
      }
      const box = occurrenceFocusBox(occ)
      if (box) setFocus({ sheetId: occ.sheet_id, box, nonce: Date.now() })
      setFocusRequest((value) => value + 1)
    },
    [sheetId],
  )

  // Clicking a grid location in the breakdown: highlight those axes (and
  // open the sheet that holds them).
  const handleHighlightAxes = useCallback(
    (axisIds: string[], targetSheetId: string | null) => {
      if (axisIds.length === 0) return
      if (targetSheetId && targetSheetId !== sheetId) handleOpenSheet(targetSheetId)
      setHighlightedAxisRequest({
        sheetId: targetSheetId ?? sheetId ?? '',
        axisIds,
        nonce: Date.now(),
      })
    },
    [handleOpenSheet, sheetId],
  )

  // -- Day 3 Review workspace --------------------------------------------------
  const openAnalysis = useCallback(() => setAnalysisOpen(true), [])
  const closeReview = useCallback(() => setReviewOpen(false), [])
  const toggleReview = useCallback(() => {
    if (reviewOpen) {
      setReviewOpen(false)
      return
    }
    setReviewOpen(true)
  }, [reviewOpen])

  // Selecting an item in the Review panel: open its sheet, select the entity
  // or bill row, and zoom to the occurrence / region / empty cell.
  const handleReviewLocate = useCallback(
    (target: ReviewLocateTarget) => {
      setTool('select')
      setHighlightedAxisRequest(null)
      if (target.kind === 'row' && target.itemId) {
        setSelectedEntityId(null)
        handleSelectItem(target.itemId)
        return
      }
      if (!target.sheetId) return
      suppressRowNav.current = true
      if (target.sheetId !== sheetId) {
        pendingEntity.current = target.entityId
        setSheetId(target.sheetId)
      } else {
        setSelectedEntityId(target.entityId)
      }
      if (target.box) setFocus({ sheetId: target.sheetId, box: target.box, nonce: Date.now() })
      setFocusRequest((value) => value + 1)
    },
    [handleSelectItem, sheetId],
  )

  // Review "Find similar" (F): close Review, open the entity's sheet and let
  // the viewer start a Find Similar search from that occurrence.
  const handleReviewFindSimilar = useCallback(
    (entityId: string, targetSheetId: string) => {
      setReviewOpen(false)
      setTool('select')
      setHighlightedAxisRequest(null)
      suppressRowNav.current = true
      if (targetSheetId !== sheetId) {
        pendingEntity.current = entityId
        setSheetId(targetSheetId)
      } else {
        setSelectedEntityId(entityId)
      }
      setFindSimilarRequest({ entityId, sheetId: targetSheetId, nonce: Date.now() })
    },
    [sheetId],
  )

  // Open the first contributing sheet when a bill row is selected from the bill
  // panel. Selections made from the drawing itself suppress this navigation.
  useEffect(() => {
    if (!selectedItemId) return
    const key = `${selectedItemId}:${rowNavNonce}`
    if (navigatedRow.current === key) return
    if (suppressRowNav.current) {
      suppressRowNav.current = false
      navigatedRow.current = key
      return
    }
    if (!selectedBreakdownData) return
    navigatedRow.current = key
    const target = rowNavigationTarget(selectedBreakdownData, sheetId)
    if (target) {
      // Navigation follows asynchronously loaded breakdown data, so it cannot
      // be derived during render or run in the click handler alone.
      // eslint-disable-next-line react/set-state-in-effect
      setSheetId(target)
      setSelectedEntityId(null)
    }
  }, [selectedItemId, rowNavNonce, selectedBreakdownData, sheetId])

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
        // The Review panel owns Escape while it is open (cancel prompt, then close).
        if (reviewOpen) return
        setTool('select')
        setSelectedEntityId(null)
        return
      }
      if (typing || event.metaKey || event.ctrlKey || event.altKey) return
      // A focused workspace panel owns its own single-letter shortcuts.
      if (target?.closest('.similarity-panel, .grid-panel, .analysis-panel, .review-panel')) return
      // Day 3: R toggles Review (needs a sheet); A opens Analyse Drawings.
      // Neither fires while typing or while a dialog is open.
      if (event.key.toLowerCase() === 'r' && projectId && sheetId && !document.querySelector('[role="dialog"]')) {
        event.preventDefault()
        toggleReview()
        return
      }
      if (event.key.toLowerCase() === 'a' && projectId && !document.querySelector('[role="dialog"]')) {
        event.preventDefault()
        openAnalysis()
        return
      }
      // While Review is open its shortcuts (and its own action buttons) own the
      // keyboard; drawing tools and Delete-marker stay off.
      if (reviewOpen) return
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
  }, [redoMutation, undoMutation, selectedEntity, projectId, sheetId, reviewOpen, toggleReview, openAnalysis])

  // Day 6 (D14): a row removed by regrouping or merging is never kept selected.
  const selectedItemExists = !selectedItemId || !boq || boq.sections.some((section) => section.items.some((item) => item.id === selectedItemId))
  useEffect(() => {
    if (!selectedItemExists) setSelectedItemId(null)
  }, [selectedItemExists])

  const exportUrl = project ? api.exportUrl(project.id) : null

  const [exportReviewedOpen, setExportReviewedOpen] = useState(false)
  const exportReviewed = async (pricing: PricingMode) => {
    if (!project) return
    try {
      const blob = await api.downloadExport(project.id, 'reviewed', pricing)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `Grandee-${project.name.replace(/[^\w-]+/g, '_')}-reviewed${pricing === 'quantity_only' ? '-quantity-only' : ''}.xlsx`
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      notify(pricing === 'quantity_only' ? 'Reviewed quantity-only workbook exported (rates not issued).' : 'Reviewed priced workbook exported.', 'info')
      setExportReviewedOpen(false)
    } catch (error) {
      if (error instanceof ApiError && error.reasons.length) {
        setExportReviewedOpen(false)
        setExportBlockers(error.reasons)
        notify(`Reviewed export blocked: ${error.reasons.join(' ')}`, 'error')
      } else {
        notify(errorMessage(error) ?? 'Reviewed export failed.', 'error')
      }
    }
  }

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
        onExportReviewed={() => setExportReviewedOpen(true)}
        exportReviewedBusy={exportReviewedOpen}
        onOpenAnalysis={openAnalysis}
        onToggleReview={toggleReview}
        reviewOpen={reviewOpen}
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
            key={project.id}
            project={project}
            boq={boq}
            loading={boqQuery.isLoading}
            error={errorMessage(boqQuery.error)}
            onRetry={() => boqQuery.refetch()}
            selectedItemId={selectedItemId}
            onSelectItem={handleSelectItem}
            onOpenSheet={handleOpenSheet}
            notify={notify}
            width={billWidth}
            focusRequest={focusRequest}
            onOpenReference={handleOpenReference}
            takeoff={takeoff}
            currentSheetId={sheetId}
            selectedEntityId={selectedEntityId}
            onOpenOccurrence={handleOpenOccurrence}
            onHighlightAxes={handleHighlightAxes}
            onOpenReconcile={reconciliationEnabled ? () => setReconcileOpen(true) : undefined}
            measured={measuredEnabled}
            workSections={measureStatusQuery.data?.work_sections ?? []}
            onMeasureHighlight={handleMeasureHighlight}
            onReviewTarget={handleReviewTarget}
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
              onUpdateEntity={(entityId, patch) => handled(updateEntityChecked(entityId, patch))}
              onMoveEntity={(entityId, point) => {
                const current = entities.find((row) => row.id === entityId) ?? null
                updateEntityMutation.mutate({ entityId, patch: movedEntityPatch(current, point) })
              }}
              onRequestDeleteEntity={setPendingDelete}
              onVerifyItem={(itemId) => void takeoff.verifyItem(itemId).catch(() => undefined)}
              onSelectItem={handleViewerSelectItem}
              onOpenSheet={handleOpenSheet}
              notify={notify}
              onCreateTraced={(kind, points) => createTracedMutation.mutate({ kind, points })}
              focus={focus}
              onFocusBox={(targetSheetId, box) => {
                if (targetSheetId !== sheetId) handleOpenSheet(targetSheetId)
                setFocus({ sheetId: targetSheetId, box, nonce: Date.now() })
              }}
              takeoff={takeoff}
              breakdown={selectedBreakdownData}
              highlightedEntityIds={contributingEntityIds}
              extraHighlightAxisIds={extraHighlightAxisIds}
              measureHighlight={measureHighlight}
              reviewOpen={reviewOpen}
              onCloseReview={closeReview}
              onReviewLocate={handleReviewLocate}
              onReviewFindSimilar={handleReviewFindSimilar}
              onUndo={() => undoMutation.mutate()}
              onRedo={() => redoMutation.mutate()}
              undoAvailable={Boolean(historyQuery.data?.undo_available) && !undoMutation.isPending}
              redoAvailable={Boolean(historyQuery.data?.redo_available) && !redoMutation.isPending}
              findSimilarRequest={findSimilarRequest}
              modalOpen={analysisOpen}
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

      {reconcileOpen && project ? (
        <ReconcilePanel
          projectId={project.id}
          notify={notify}
          onClose={() => setReconcileOpen(false)}
          onOpenSheet={handleOpenSheet}
          onFocusBox={(targetSheetId, box) => {
            if (targetSheetId) {
              setSheetId(targetSheetId)
              setFocus({ sheetId: targetSheetId, box, nonce: Date.now() })
            }
          }}
          onAddMissingOccurrence={(row) => {
            const itemId = row.affected_item_ids?.[0] ?? null
            if (itemId) {
              suppressRowNav.current = true
              setSelectedItemId(itemId)
            }
            // Open the plan sheet at full view (no zoom onto an existing marker)
            // so the surveyor can place the missing occurrence where it belongs.
            const source = row.plan_sources?.[0]
            if (source) setSheetId(source.sheet_id)
            setTool('door')
            setReconcileOpen(false)
            notify('Place the missing marker on the plan; it links to the selected bill row. The discrepancy closes on reanalysis.', 'info')
          }}
        />
      ) : null}

      {/* Day 3: Analyse Drawings (stage 1 wiring; stage 2 extends this panel). */}
      {analysisOpen && project ? (
        <AnalysisPanel
          projectId={project.id}
          currentSheetId={sheetId}
          onClose={() => setAnalysisOpen(false)}
          onOpenSheet={handleOpenSheet}
          onPickFile={() => uploadInput.current?.click()}
          notify={notify}
        />
      ) : null}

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

      {exportReviewedOpen && project ? (
        <ExportReviewedDialog
          missingRateCount={boqQuery.data?.pricing?.missing_rate_count ?? 0}
          currency={project.currency}
          onClose={() => setExportReviewedOpen(false)}
          onExport={exportReviewed}
        />
      ) : null}

      {specChange && project ? (
        <SpecChangeDialog
          preview={specChange.preview}
          currency={project.currency}
          busy={specChangeBusy}
          error={specChangeError}
          onCancel={cancelSpecChange}
          onConfirm={(decision) => void applySpecChange(decision)}
        />
      ) : null}

      {exportBlockers ? (
        <Modal
          title="Reviewed export blocked"
          description="Resolve every item below, then export the reviewed workbook again. The draft export remains available."
          onClose={() => setExportBlockers(null)}
          labelledBy="reviewed-export-blockers-title"
        >
          <ul>
            {exportBlockers.map((reason, index) => (
              <li key={index}>{reason}</li>
            ))}
          </ul>
          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setExportBlockers(null)}>
              Close
            </button>
          </div>
        </Modal>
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
