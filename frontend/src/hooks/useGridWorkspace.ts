import { useCallback, useMemo, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'

import { ApiError, api } from '../api/client'
import {
  queryKeys,
  useCoverage,
  useGridDiagnostics,
  useGridVersions,
  useInvalidateReferences,
  useSheetGrids,
} from '../api/queries'
import type { GridAxis, GridAxisPatch, GridSystem, NormPoint, ReferenceSettings, SheetGrids } from '../api/types'
import type { ToastKind } from '../components/ui'
import { allAxes } from '../lib/grid'

const VISIBLE_KEY = 'grandee.gridsVisible'

function message(cause: unknown, fallback: string): string {
  return cause instanceof Error ? cause.message : fallback
}

/**
 * Grid state for one sheet: server data, selection, layer toggles and every
 * edit. The server recomputes intersections and bays, so after each change
 * the sheet's grid payload is refetched rather than patched locally.
 */
export function useGridWorkspace(sheetId: string, notify: (message: string, kind?: ToastKind) => void) {
  const queryClient = useQueryClient()
  const [panelOpen, setPanelOpen] = useState(false)
  const [visible, setVisibleState] = useState(() => window.localStorage.getItem(VISIBLE_KEY) !== '0')
  const [debug, setDebug] = useState(false)
  // Selection is remembered per sheet, so switching sheets clears it.
  const [selection, setSelection] = useState<{ sheetId: string; axisId: string | null }>({ sheetId, axisId: null })
  const selectedAxisId = selection.sheetId === sheetId ? selection.axisId : null
  const setSelectedAxisId = useCallback((axisId: string | null) => setSelection({ sheetId, axisId }), [sheetId])

  const gridsQuery = useSheetGrids(sheetId)
  const data = gridsQuery.data
  const systems: GridSystem[] = useMemo(() => data?.systems ?? [], [data])
  const runId = data?.latest_run?.status === 'completed' ? data.latest_run.id : null
  const diagnosticsQuery = useGridDiagnostics(runId, debug)
  const axes = useMemo(() => allAxes(systems, true), [systems])
  const selectedAxis: GridAxis | null = axes.find((axis) => axis.id === selectedAxisId) ?? null

  const setVisible = useCallback((next: boolean) => {
    setVisibleState(next)
    window.localStorage.setItem(VISIBLE_KEY, next ? '1' : '0')
  }, [])

  const coverageQuery = useCoverage(sheetId, panelOpen)
  const versionsQuery = useGridVersions(sheetId, panelOpen)
  const invalidateReferences = useInvalidateReferences()

  const key = useMemo(() => queryKeys.grids(sheetId), [sheetId])
  // Every grid change recomputes references on the server: refresh them too.
  const apply = useCallback(
    (payload: SheetGrids) => {
      queryClient.setQueryData(key, payload)
      void invalidateReferences()
    },
    [queryClient, key, invalidateReferences],
  )
  const refresh = useCallback(
    () => Promise.all([queryClient.invalidateQueries({ queryKey: key }), invalidateReferences()]),
    [queryClient, key, invalidateReferences],
  )
  const onError = useCallback((cause: unknown) => notify(message(cause, 'The grid change could not be saved.'), 'error'), [notify])

  const detect = useMutation({
    mutationFn: () => api.detectGrids(sheetId),
    onSuccess: (payload) => {
      apply(payload)
      setVisible(true)
      setSelectedAxisId(null)
      const summary = payload.run?.summary ?? {}
      const parts = [`${summary.created ?? 0} axes proposed`]
      if (summary.preserved) parts.push(`${summary.preserved} of your axes kept`)
      if (summary.suppressed) parts.push(`${summary.suppressed} rejected axes not re-proposed`)
      if (summary.uncertain) parts.push(`${summary.uncertain} need review`)
      notify(payload.systems.length ? `Grid detection finished: ${parts.join(' · ')}.` : 'No grid was found on this sheet.', 'info')
    },
    onError: (cause) => {
      void refresh()
      onError(cause)
    },
  })

  const updateAxis = useMutation({
    mutationFn: ({ axisId, patch }: { axisId: string; patch: GridAxisPatch }) => api.updateGridAxis(axisId, patch),
    onSuccess: () => void refresh(),
    onError,
  })

  const createAxis = useMutation({
    mutationFn: ({ start, end }: { start: NormPoint; end: NormPoint }) => api.createGridAxis(sheetId, { start, end }),
    onSuccess: (axis) => {
      void refresh()
      setSelectedAxisId(axis.id)
      notify('Axis added. Type its label in the grid panel.', 'info')
    },
    onError,
  })

  const deleteAxis = useMutation({
    mutationFn: (axisId: string) => api.deleteGridAxis(axisId),
    onSuccess: () => {
      void refresh()
      setSelectedAxisId(null)
      notify('Axis deleted. Undo is available.', 'info')
    },
    onError,
  })

  const systemStatus = useMutation({
    mutationFn: ({ systemId, action }: { systemId: string; action: 'confirm' | 'reject' | 'reopen' }) =>
      api.setGridSystemStatus(systemId, action),
    onSuccess: (_system, { action }) => {
      void refresh()
      notify(
        action === 'confirm'
          ? 'Grid confirmed. Its axes are locked.'
          : action === 'reject'
            ? 'Detection rejected. It will not be re-proposed.'
            : 'Grid reopened for review.',
        'info',
      )
    },
    onError,
  })

  const renameSystem = useMutation({
    mutationFn: ({ systemId, name }: { systemId: string; name: string }) => api.renameGridSystem(systemId, name),
    onSuccess: () => void refresh(),
    onError,
  })

  const generate = useMutation({
    mutationFn: (settings: Partial<ReferenceSettings> | null) => api.generateReferenceGrid(sheetId, settings),
    onSuccess: (payload) => {
      apply(payload)
      setVisible(true)
      setSelectedAxisId(null)
      const made = payload.systems.filter((system) => payload.generated?.includes(system.id))
      const axes = made.reduce((total, system) => total + system.counts.axes, 0)
      notify(
        `Reference grid generated: ${axes} REF axes. These are Grandee references, not original engineering grids.`,
        'info',
      )
    },
    onError,
  })

  const deleteReferenceGrid = useMutation({
    mutationFn: (systemId: string) => api.deleteReferenceGrid(systemId),
    onSuccess: () => {
      void refresh()
      setSelectedAxisId(null)
      notify('Reference grid deleted. Undo is available.', 'info')
    },
    onError,
  })

  const overrideCoverage = useMutation({
    mutationFn: ({ id, override, reason }: { id: string; override: string | null; reason: string }) =>
      api.overrideCoverage(id, override, reason),
    onSuccess: () => {
      void refresh()
      notify('Grid coverage classification saved.', 'info')
    },
    onError,
  })

  const reassess = useMutation({
    mutationFn: () => api.reassessCoverage(sheetId),
    onSuccess: (payload) => queryClient.setQueryData(queryKeys.coverage(sheetId), payload),
    onError,
  })

  const historyError = useCallback(
    (cause: unknown) => {
      if (cause instanceof ApiError && cause.status === 409) {
        void refresh()
        return
      }
      onError(cause)
    },
    [onError, refresh],
  )

  const undo = useMutation({
    mutationFn: () => api.gridUndo(sheetId),
    onSuccess: (payload) => {
      apply(payload)
      notify(payload.detail ?? 'Grid change undone.', 'info')
    },
    onError: historyError,
  })

  const redo = useMutation({
    mutationFn: () => api.gridRedo(sheetId),
    onSuccess: (payload) => {
      apply(payload)
      notify(payload.detail ?? 'Grid change restored.', 'info')
    },
    onError: historyError,
  })

  const busy =
    detect.isPending ||
    updateAxis.isPending ||
    createAxis.isPending ||
    deleteAxis.isPending ||
    systemStatus.isPending ||
    undo.isPending ||
    redo.isPending ||
    generate.isPending ||
    deleteReferenceGrid.isPending

  return {
    sheetId,
    data,
    systems,
    axes,
    loading: gridsQuery.isLoading,
    error: gridsQuery.error ? message(gridsQuery.error, 'Grids could not be loaded.') : null,
    retry: () => void gridsQuery.refetch(),
    panelOpen,
    setPanelOpen,
    visible,
    setVisible,
    debug,
    setDebug,
    diagnostics: diagnosticsQuery.data?.diagnostics ?? null,
    diagnosticsLoading: diagnosticsQuery.isLoading && debug && Boolean(runId),
    diagnosticsError: diagnosticsQuery.error ? message(diagnosticsQuery.error, 'Diagnostics could not be loaded.') : null,
    selectedAxisId,
    selectedAxis,
    selectAxis: setSelectedAxisId,
    detecting: detect.isPending,
    busy,
    detect: () => detect.mutate(),
    updateAxis: (axisId: string, patch: GridAxisPatch) => updateAxis.mutateAsync({ axisId, patch }),
    commitGeometry: (axisId: string, start: NormPoint, end: NormPoint) => updateAxis.mutate({ axisId, patch: { start, end } }),
    createAxis: (start: NormPoint, end: NormPoint) => createAxis.mutate({ start, end }),
    deleteAxis: (axisId: string) => deleteAxis.mutate(axisId),
    setSystemStatus: (systemId: string, action: 'confirm' | 'reject' | 'reopen') => systemStatus.mutate({ systemId, action }),
    renameSystem: (systemId: string, name: string) => renameSystem.mutateAsync({ systemId, name }),
    coverage: coverageQuery.data ?? null,
    coverageLoading: coverageQuery.isLoading && panelOpen,
    coverageError: coverageQuery.error ? message(coverageQuery.error, 'Grid coverage could not be assessed.') : null,
    reassess: () => reassess.mutate(),
    reassessing: reassess.isPending,
    overrideCoverage: (id: string, override: string | null, reason: string) =>
      overrideCoverage.mutateAsync({ id, override, reason }),
    versions: versionsQuery.data ?? [],
    versionsLoading: versionsQuery.isLoading && panelOpen,
    generate: (settings: Partial<ReferenceSettings> | null) => generate.mutateAsync(settings),
    generating: generate.isPending,
    deleteReferenceGrid: (systemId: string) => deleteReferenceGrid.mutate(systemId),
    undo: () => !undo.isPending && !redo.isPending && undo.mutate(),
    redo: () => !undo.isPending && !redo.isPending && redo.mutate(),
  }
}

export type GridWorkspace = ReturnType<typeof useGridWorkspace>
