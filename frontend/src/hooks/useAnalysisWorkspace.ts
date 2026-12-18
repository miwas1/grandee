import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'

import { ApiError, api } from '../api/client'
import { queryKeys, useAnalysisOptions, useAnalysisRuns, useInvalidateTakeoff } from '../api/queries'
import type {
  AnalysisApplyResult,
  AnalysisCategory,
  AnalysisChange,
  AnalysisOptions,
  AnalysisRegionStatus,
  AnalysisRun,
  AnalysisSheetOption,
} from '../api/types'
import type { ToastKind } from '../components/ui'
import {
  type AnalysisSetup,
  buildRunInput,
  defaultSetup,
  progressPercent,
  runIsActive,
} from '../lib/analysis'

export type AnalysisStep = 'setup' | 'progress' | 'results' | 'history' | 'ai_review'
export type ApplyMode = 'all' | 'selected' | 'recommended'

export interface AnalysisChangeFilters {
  kind: string
  status: string
  sheetId: string
}

const EMPTY_FILTERS: AnalysisChangeFilters = { kind: 'all', status: 'all', sheetId: 'all' }

function messageOf(cause: unknown, fallback: string): string {
  return cause instanceof Error && cause.message ? cause.message : fallback
}

/**
 * State for the Analyse Drawings workflow: options, run history, the active
 * run and its server-driven progress loop (POST advance within a budget).
 */
export function useAnalysisWorkspace(
  projectId: string,
  currentSheetId: string | null,
  notify: (message: string, kind?: ToastKind) => void,
) {
  const queryClient = useQueryClient()
  const invalidateTakeoff = useInvalidateTakeoff(projectId)

  const [step, setStep] = useState<AnalysisStep>('setup')
  const [setup, setSetup] = useState<AnalysisSetup | null>(null)
  const [activeRunId, setActiveRunId] = useState<string | null>(null)
  const [run, setRun] = useState<AnalysisRun | null>(null)
  const [runLoading, setRunLoading] = useState(false)
  const [runError, setRunError] = useState<string | null>(null)
  const [polling, setPolling] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [lastApply, setLastApply] = useState<AnalysisApplyResult | null>(null)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [filters, setFiltersState] = useState<AnalysisChangeFilters>(EMPTY_FILTERS)

  const loopToken = useRef(0)
  const loopRunRef = useRef<string | null>(null)
  const runRef = useRef<AnalysisRun | null>(null)
  const seenSheets = useRef<Set<string>>(new Set())
  const customCounter = useRef(0)

  const optionsQuery = useAnalysisOptions(projectId, true, currentSheetId)
  const runsQuery = useAnalysisRuns(projectId, true)
  const options: AnalysisOptions | null = optionsQuery.data ?? null
  const runs = useMemo(() => runsQuery.data?.runs ?? [], [runsQuery.data])

  // Reset everything when the project changes. State is adjusted while
  // rendering (React's prop-change pattern); the refs are reset in the effect
  // below without scheduling another render.
  const [trackedProjectId, setTrackedProjectId] = useState(projectId)
  if (trackedProjectId !== projectId) {
    setTrackedProjectId(projectId)
    setStep('setup')
    setSetup(null)
    setActiveRunId(null)
    setRun(null)
    setRunError(null)
    setActionError(null)
    setLastApply(null)
    setSelectedIds([])
    setFiltersState(EMPTY_FILTERS)
    setPolling(false)
  }
  useEffect(() => {
    runRef.current = null
    seenSheets.current = new Set()
    loopToken.current += 1
    loopRunRef.current = null
  }, [projectId])

  // Stop the progress loop on unmount (or when the panel closes).
  useEffect(
    () => () => {
      loopToken.current += 1
      loopRunRef.current = null
    },
    [],
  )

  // Initialise the form from the options, and pick up sheets uploaded later.
  useEffect(() => {
    if (!options) return
    const known = seenSheets.current
    seenSheets.current = new Set(options.sheets.map((sheet) => sheet.id))
    const added = options.sheets
      .filter((sheet) => !known.has(sheet.id) && sheet.counts_toward_quantities !== false)
      .map((sheet) => sheet.id)
    const valid = new Set(options.sheets.map((sheet) => sheet.id))
    setSetup((current) => {
      if (!current) return defaultSetup(options)
      if (!added.length) return current
      return {
        ...current,
        sheetIds: [...current.sheetIds.filter((id) => valid.has(id)), ...added],
      }
    })
  }, [options])

  const fail = useCallback(
    (cause: unknown, fallback: string) => {
      const message = messageOf(cause, fallback)
      setActionError(message)
      notify(message, 'error')
    },
    [notify],
  )

  const refreshRunList = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.analysisRuns(projectId) })
  }, [projectId, queryClient])

  // -- progress loop -----------------------------------------------------------
  const runLoop = useCallback(
    async (runId: string) => {
      // Never run two loops against the same run at once.
      if (loopRunRef.current === runId) return
      const token = ++loopToken.current
      loopRunRef.current = runId
      setPolling(true)
      setRunError(null)
      try {
        let detail = await api.getAnalysisRun(runId)
        if (token !== loopToken.current) return
        setRun(detail)
        runRef.current = detail
        while (runIsActive(detail.status)) {
          const advanced = await api.advanceAnalysisRun(runId)
          if (token !== loopToken.current) return
          if (advanced.affected_item_ids?.length) void invalidateTakeoff()
          detail = await api.getAnalysisRun(runId)
          if (token !== loopToken.current) return
          setRun(detail)
          runRef.current = detail
        }
        if (detail.status === 'awaiting_review' || detail.status === 'completed' || detail.status === 'partial') {
          // Only move the user if they are watching progress; never yank them off History.
          setStep((current) => (current === 'progress' ? 'results' : current))
        }
        if (detail.status === 'failed') {
          const message = detail.error || 'The analysis failed.'
          setRunError(message)
          notify(message, 'error')
        } else if (detail.status === 'partial') {
          notify(detail.error || 'Analysis finished with some sheets skipped.', 'error')
        } else if (detail.status === 'cancelled') {
          notify('Analysis cancelled.', 'info')
        } else if (detail.status === 'awaiting_review') {
          const total = detail.summary?.changes_total ?? detail.changes?.length ?? 0
          notify(`Analysis finished: ${total} change${total === 1 ? '' : 's'} to review.`, 'info')
        } else if (detail.status === 'completed') {
          notify('Analysis finished. Nothing needs review.', 'info')
        }
        await invalidateTakeoff()
        refreshRunList()
        void queryClient.invalidateQueries({ queryKey: queryKeys.analysisRun(runId) })
      } catch (cause) {
        if (token !== loopToken.current) return
        // A 409 means the server considers the run terminal (e.g. cancelled elsewhere): show its final state.
        if (cause instanceof ApiError && cause.status === 409) {
          try {
            const detail = await api.getAnalysisRun(runId)
            if (token !== loopToken.current) return
            setRun(detail)
            runRef.current = detail
            if (!runIsActive(detail.status)) {
              setStep(detail.status === 'failed' || detail.status === 'cancelled' ? 'progress' : 'results')
              refreshRunList()
              return
            }
          } catch {
            /* fall through to the error below */
          }
        }
        const message = messageOf(cause, 'The analysis stopped unexpectedly.')
        setRunError(message)
        notify(message, 'error')
      } finally {
        if (token === loopToken.current) {
          setPolling(false)
          loopRunRef.current = null
        }
      }
    },
    [invalidateTakeoff, notify, queryClient, refreshRunList],
  )

  // -- starting, opening, cancelling -------------------------------------------
  const validation = useMemo(
    () => (options && setup ? buildRunInput(options, setup) : null),
    [options, setup],
  )

  const startRun = useCallback(async () => {
    if (!options || !setup) return
    const checked = buildRunInput(options, setup)
    if (!checked.input) {
      setActionError(checked.errors.join(' '))
      return
    }
    setBusy('Starting analysis…')
    setActionError(null)
    setRunError(null)
    setLastApply(null)
    setSelectedIds([])
    setFiltersState(EMPTY_FILTERS)
    try {
      const started = await api.startAnalysisRun(projectId, checked.input)
      setRun(started)
      runRef.current = started
      setActiveRunId(started.id)
      setStep('progress')
      refreshRunList()
      void runLoop(started.id)
    } catch (cause) {
      fail(cause, 'The analysis could not be started.')
    } finally {
      setBusy(null)
    }
  }, [fail, options, projectId, refreshRunList, runLoop, setup])

  const openRun = useCallback(
    async (runId: string) => {
      const token = ++loopToken.current
      loopRunRef.current = null
      setPolling(false)
      setActiveRunId(runId)
      setRunLoading(true)
      setRunError(null)
      setActionError(null)
      setLastApply(null)
      setSelectedIds([])
      setFiltersState(EMPTY_FILTERS)
      try {
        const detail = await api.getAnalysisRun(runId)
        if (token !== loopToken.current) return
        setRun(detail)
        runRef.current = detail
        if (runIsActive(detail.status)) {
          setStep('progress')
          void runLoop(runId)
        } else {
          setStep('results')
        }
      } catch (cause) {
        if (token !== loopToken.current) return
        const message = messageOf(cause, 'The run could not be loaded.')
        setRunError(message)
        notify(message, 'error')
      } finally {
        if (token === loopToken.current) setRunLoading(false)
      }
    },
    [notify, runLoop],
  )

  const cancelRun = useCallback(async () => {
    const current = runRef.current
    if (!current) return
    loopToken.current += 1
    loopRunRef.current = null
    setPolling(false)
    setBusy('Cancelling…')
    setActionError(null)
    try {
      const result = await api.cancelAnalysisRun(current.id)
      const detail = await api.getAnalysisRun(current.id)
      setRun(detail)
      runRef.current = detail
      if (detail.status === 'cancelled') {
        setStep('progress')
        notify('Analysis cancelled before any sheet finished.', 'info')
      } else if (runIsActive(detail.status)) {
        setStep('progress')
        void runLoop(current.id)
        return
      } else {
        setStep('results')
        notify('Analysis cancelled. Sheets already processed are kept.', 'info')
      }
      if (result.affected_item_ids?.length) await invalidateTakeoff()
      else void invalidateTakeoff()
      refreshRunList()
      void queryClient.invalidateQueries({ queryKey: queryKeys.analysisRun(current.id) })
    } catch (cause) {
      fail(cause, 'The analysis could not be cancelled.')
    } finally {
      setBusy(null)
    }
  }, [fail, invalidateTakeoff, notify, queryClient, refreshRunList, runLoop])

  // -- reviewing changes ---------------------------------------------------------
  const applyRun = useCallback(
    async (mode: ApplyMode, ids?: string[]): Promise<AnalysisApplyResult | null> => {
      const current = runRef.current
      if (!current) return null
      if (runIsActive(current.status)) {
        setActionError('Wait for the analysis to finish before applying changes.')
        return null
      }
      if (current.status === 'failed' || current.status === 'cancelled') {
        setActionError('This run stopped before it could be applied. Start a new analysis instead.')
        return null
      }
      const changes = current.changes ?? []
      let body: { change_ids?: string[]; kinds?: string[] }
      let count = 0
      if (mode === 'all') {
        const all = changes.filter((change) => change.status === 'proposed').map((change) => change.id)
        if (!all.length) {
          notify('There are no proposed changes to apply.', 'info')
          return null
        }
        body = { change_ids: all }
        count = all.length
      } else if (mode === 'selected') {
        const wanted = new Set(ids ?? selectedIds)
        const chosen = changes
          .filter((change) => change.status === 'proposed' && wanted.has(change.id))
          .map((change) => change.id)
        if (!chosen.length) {
          notify('Select at least one proposed change first.', 'error')
          return null
        }
        body = { change_ids: chosen, ...(current.config.generate_boq ? { generate_boq: true } : {}) }
        count = chosen.length
      } else {
        const recommended = changes.filter(
          (change) => change.status === 'proposed' && (change.kind === 'new' || change.kind === 'missing'),
        ).length
        if (!recommended) {
          notify('No new or missing changes are waiting to be applied.', 'info')
          return null
        }
        body = { kinds: ['new', 'missing'], ...(current.config.generate_boq ? { generate_boq: true } : {}) }
        count = recommended
      }
      setBusy(`Applying ${count} change${count === 1 ? '' : 's'}…`)
      setActionError(null)
      try {
        const result = await api.applyAnalysisChanges(current.id, body)
        setLastApply(result)
        const detail = await api.getAnalysisRun(current.id)
        setRun(detail)
        runRef.current = detail
        setSelectedIds([])
        await invalidateTakeoff()
        refreshRunList()
        void queryClient.invalidateQueries({ queryKey: queryKeys.analysisRun(current.id) })
        const applied = result.applied_change_ids.length
        const skipped = result.skipped.length
        notify(
          `${applied} change${applied === 1 ? '' : 's'} applied${skipped ? ` · ${skipped} skipped` : ''}.`,
          'info',
        )
        return result
      } catch (cause) {
        fail(cause, 'The changes could not be applied.')
        return null
      } finally {
        setBusy(null)
      }
    },
    [fail, invalidateTakeoff, notify, queryClient, refreshRunList, selectedIds],
  )

  const dismissRun = useCallback(
    async (ids?: string[]) => {
      const current = runRef.current
      if (!current) return null
      if (runIsActive(current.status)) {
        setActionError('Wait for the analysis to finish before dismissing changes.')
        return null
      }
      if (current.status === 'failed' || current.status === 'cancelled') {
        setActionError('This run stopped before it could be dismissed. Start a new analysis instead.')
        return null
      }
      const wanted = new Set(ids ?? selectedIds)
      const chosen = (current.changes ?? [])
        .filter((change) => change.status === 'proposed' && wanted.has(change.id))
        .map((change) => change.id)
      if (!chosen.length) {
        notify('Select at least one proposed change to dismiss.', 'error')
        return null
      }
      setBusy(`Dismissing ${chosen.length} change${chosen.length === 1 ? '' : 's'}…`)
      setActionError(null)
      try {
        const result = await api.dismissAnalysisChanges(current.id, chosen)
        const detail = await api.getAnalysisRun(current.id)
        setRun(detail)
        runRef.current = detail
        setSelectedIds([])
        await invalidateTakeoff()
        refreshRunList()
        void queryClient.invalidateQueries({ queryKey: queryKeys.analysisRun(current.id) })
        notify(
          `${result.dismissed_change_ids.length} change${result.dismissed_change_ids.length === 1 ? '' : 's'} dismissed.`,
          'info',
        )
        return result
      } catch (cause) {
        fail(cause, 'The changes could not be dismissed.')
        return null
      } finally {
        setBusy(null)
      }
    },
    [fail, invalidateTakeoff, notify, queryClient, refreshRunList, selectedIds],
  )

  const setRegionStatus = useCallback(
    async (regionId: string, status: AnalysisRegionStatus, note?: string) => {
      setBusy('Updating region…')
      setActionError(null)
      try {
        const updated = await api.updateAnalysisRegion(
          regionId,
          note === undefined ? { status } : { status, note },
        )
        const region = {
          id: updated.id,
          run_id: updated.run_id,
          sheet_id: updated.sheet_id,
          bbox: updated.bbox,
          source: updated.source,
          status: updated.status,
          reviewed_at: updated.reviewed_at,
          note: updated.note,
          created_at: updated.created_at,
        }
        setRun((current) => {
          if (!current) return current
          const next = { ...current, regions: current.regions.map((row) => (row.id === regionId ? region : row)) }
          runRef.current = next
          return next
        })
        await invalidateTakeoff()
        void queryClient.invalidateQueries({ queryKey: queryKeys.analysisRun(updated.run_id) })
        return updated
      } catch (cause) {
        fail(cause, 'The region could not be updated.')
        return null
      } finally {
        setBusy(null)
      }
    },
    [fail, invalidateTakeoff, queryClient],
  )

  // -- setup form ------------------------------------------------------------------
  const patchSetup = useCallback((patch: Partial<AnalysisSetup>) => {
    setSetup((current) => (current ? { ...current, ...patch } : current))
  }, [])

  const toggleSheet = useCallback((sheetId: string, enabled: boolean) => {
    setSetup((current) => {
      if (!current) return current
      const has = current.sheetIds.includes(sheetId)
      if (enabled && !has) return { ...current, sheetIds: [...current.sheetIds, sheetId] }
      if (!enabled && has) return { ...current, sheetIds: current.sheetIds.filter((id) => id !== sheetId) }
      return current
    })
  }, [])

  const setDrawingSheets = useCallback((sheetIds: string[], enabled: boolean) => {
    setSetup((current) => {
      if (!current) return current
      if (enabled) {
        const merged = [...current.sheetIds]
        for (const id of sheetIds) if (!merged.includes(id)) merged.push(id)
        return { ...current, sheetIds: merged }
      }
      return { ...current, sheetIds: current.sheetIds.filter((id) => !sheetIds.includes(id)) }
    })
  }, [])

  const toggleCategory = useCallback((category: AnalysisCategory, enabled: boolean) => {
    setSetup((current) => {
      if (!current) return current
      const has = current.categories.includes(category)
      if (enabled && !has) return { ...current, categories: [...current.categories, category] }
      if (!enabled && has) return { ...current, categories: current.categories.filter((row) => row !== category) }
      return current
    })
  }, [])

  const toggleDetector = useCallback((key: string, enabled: boolean) => {
    setSetup((current) => {
      if (!current) return current
      const has = current.detectors.includes(key)
      if (enabled && !has) return { ...current, detectors: [...current.detectors, key] }
      if (!enabled && has) return { ...current, detectors: current.detectors.filter((row) => row !== key) }
      return current
    })
  }, [])

  const toggleRegion = useCallback((sheetId: string, regionId: string, enabled: boolean) => {
    setSetup((current) => {
      if (!current) return current
      const excluded = new Set(current.excludedRegionIds[sheetId] ?? [])
      if (enabled) excluded.delete(regionId)
      else excluded.add(regionId)
      return {
        ...current,
        excludedRegionIds: { ...current.excludedRegionIds, [sheetId]: [...excluded] },
      }
    })
  }, [])

  const addCustomRegion = useCallback((sheetId: string, bbox: number[]) => {
    customCounter.current += 1
    const id = `custom-${customCounter.current}`
    setSetup((current) => {
      if (!current) return current
      const rows = current.customRegions[sheetId] ?? []
      return {
        ...current,
        customRegions: { ...current.customRegions, [sheetId]: [...rows, { id, bbox }] },
      }
    })
  }, [])

  const removeCustomRegion = useCallback((sheetId: string, id: string) => {
    setSetup((current) => {
      if (!current) return current
      const rows = current.customRegions[sheetId] ?? []
      return {
        ...current,
        customRegions: { ...current.customRegions, [sheetId]: rows.filter((row) => row.id !== id) },
      }
    })
  }, [])

  const resetSetup = useCallback(() => {
    if (options) setSetup(defaultSetup(options))
  }, [options])

  // -- selection and filters -----------------------------------------------------
  const setFilters = useCallback((patch: Partial<AnalysisChangeFilters>) => {
    setFiltersState((current) => ({ ...current, ...patch }))
  }, [])

  const toggleSelected = useCallback((changeId: string) => {
    setSelectedIds((current) =>
      current.includes(changeId) ? current.filter((id) => id !== changeId) : [...current, changeId],
    )
  }, [])

  const selectChanges = useCallback((ids: string[]) => setSelectedIds(ids), [])
  const clearSelection = useCallback(() => setSelectedIds([]), [])

  // -- derived ---------------------------------------------------------------------
  const sheetsById = useMemo(() => {
    const map = new Map<string, AnalysisSheetOption>()
    for (const sheet of options?.sheets ?? []) map.set(sheet.id, sheet)
    return map
  }, [options])

  const currentSheet = useMemo(
    () => (currentSheetId ? sheetsById.get(currentSheetId) ?? null : null),
    [currentSheetId, sheetsById],
  )

  const changes: AnalysisChange[] = useMemo(() => run?.changes ?? [], [run])
  const progress = run?.progress ?? null
  const percent = progressPercent(progress)

  const optionsError = optionsQuery.isError
    ? messageOf(optionsQuery.error, 'The analysis options could not be loaded.')
    : null
  const runsError = runsQuery.isError ? messageOf(runsQuery.error, 'Run history could not be loaded.') : null

  return {
    // options and history
    options,
    optionsLoading: optionsQuery.isLoading,
    optionsError,
    refetchOptions: () => void optionsQuery.refetch(),
    runs,
    runsLoading: runsQuery.isLoading,
    runsError,
    refetchRuns: () => void runsQuery.refetch(),

    // navigation
    step,
    setStep,
    activeRunId,

    // setup form
    setup,
    patchSetup,
    toggleSheet,
    setDrawingSheets,
    toggleCategory,
    toggleDetector,
    toggleRegion,
    addCustomRegion,
    removeCustomRegion,
    resetSetup,
    validation,

    // active run
    run,
    changes,
    progress,
    percent,
    runLoading,
    runError,
    polling,
    busy,
    actionError,
    clearActionError: () => setActionError(null),
    lastApply,
    startRun,
    openRun,
    cancelRun,
    applyRun,
    dismissRun,
    setRegionStatus,

    // selection and filters
    selectedIds,
    toggleSelected,
    selectChanges,
    clearSelection,
    filters,
    setFilters,

    // helpers
    sheetsById,
    currentSheet,
    active: run ? runIsActive(run.status) : false,
  }
}

export type AnalysisWorkspace = ReturnType<typeof useAnalysisWorkspace>
