import { useCallback, useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import { queryKeys } from '../api/queries'
import type { DetectionCandidate, DetectionRunSummary } from '../api/types'
import type { ToastKind } from '../components/ui'

export type DetectorCategoryFilter = 'all' | 'door' | 'window'

export function useDetectorWorkspace(
  sheetId: string,
  notify: (message: string, kind?: ToastKind) => void,
) {
  const queryClient = useQueryClient()
  const [panelOpen, setPanelOpenState] = useState(false)
  const [selectedKeys, setSelectedKeys] = useState<string[]>(['A', 'B', 'C', 'D', 'E'])
  const [includeEnsemble, setIncludeEnsemble] = useState(true)
  const [activeRunId, setActiveRunId] = useState<string | null>(null)
  const [selectedCandidateId, setSelectedCandidateId] = useState<string | null>(null)
  const [categoryFilter, setCategoryFilter] = useState<DetectorCategoryFilter>('all')
  const [showOverlay, setShowOverlay] = useState(true)
  const [showMissed, setShowMissed] = useState(true)

  useEffect(() => {
    setActiveRunId(null)
    setSelectedCandidateId(null)
  }, [sheetId])

  const catalogQuery = useQuery({
    queryKey: queryKeys.sheetDetectors(sheetId),
    queryFn: () => api.getSheetDetectors(sheetId),
    enabled: panelOpen,
    refetchOnWindowFocus: false,
  })

  const runs = useMemo(() => catalogQuery.data?.runs ?? [], [catalogQuery.data])
  const detectors = catalogQuery.data?.detectors ?? []
  const combinations = catalogQuery.data?.ensemble_combinations ?? {}

  useEffect(() => {
    if (!panelOpen || !catalogQuery.data) return
    if (activeRunId && runs.some((run) => run.id === activeRunId)) return
    setActiveRunId(runs[0]?.id ?? null)
  }, [activeRunId, catalogQuery.data, panelOpen, runs])

  const runQuery = useQuery({
    queryKey: queryKeys.detectionRun(activeRunId ?? 'none'),
    queryFn: () => api.getDetectionRun(activeRunId as string),
    enabled: Boolean(activeRunId) && panelOpen,
    refetchOnWindowFocus: false,
  })

  const reviewQuery = useQuery({
    queryKey: queryKeys.detectionReview(activeRunId ?? 'none'),
    queryFn: () => api.reviewDetectionRun(activeRunId as string, {}),
    enabled: Boolean(activeRunId) && panelOpen,
    refetchOnWindowFocus: false,
  })

  const onError = useCallback(
    (cause: unknown) =>
      notify(cause instanceof Error ? cause.message : 'The detector run failed.', 'error'),
    [notify],
  )

  const runMutation = useMutation({
    mutationFn: (body: { detectors: string[]; include_ensemble: boolean; options?: Record<string, unknown> | null }) =>
      api.runSheetDetectors(sheetId, body),
    onSuccess: async (result) => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.sheetDetectors(sheetId) })
      const first = result.runs[0]
      if (first) setActiveRunId(first.id)
      setSelectedCandidateId(null)
      notify(`Ran ${result.runs.length} detector run${result.runs.length === 1 ? '' : 's'}.`, 'info')
    },
    onError,
  })

  const deleteRunMutation = useMutation({
    mutationFn: (runId: string) => api.deleteDetectionRun(runId),
    onSuccess: async (_data, runId) => {
      if (activeRunId === runId) {
        setActiveRunId(null)
        setSelectedCandidateId(null)
      }
      await queryClient.invalidateQueries({ queryKey: queryKeys.sheetDetectors(sheetId) })
    },
    onError,
  })

  const toggleKey = useCallback((key: string) => {
    setSelectedKeys((current) =>
      current.includes(key) ? current.filter((item) => item !== key) : [...current, key],
    )
  }, [])

  const activeRun: DetectionRunSummary | null = runQuery.data ?? null
  const activeRunSummary = runs.find((run) => run.id === activeRunId) ?? activeRun
  const allCandidates = activeRun?.candidates ?? []
  const candidates = useMemo(
    () =>
      allCandidates.filter(
        (candidate) => categoryFilter === 'all' || candidate.entity_category === categoryFilter,
      ),
    [allCandidates, categoryFilter],
  )
  const review = reviewQuery.data ?? null
  const statusFor = useCallbackStatus(review)
  const selectedCandidate =
    allCandidates.find((candidate) => candidate.candidate_id === selectedCandidateId) ?? null
  const missedReferences = review?.missed_references ?? []

  const setPanelOpen = useCallback((open: boolean) => {
    setPanelOpenState(open)
    if (!open) setSelectedCandidateId(null)
  }, [])

  const selectRun = useCallback((runId: string) => {
    setActiveRunId(runId)
    setSelectedCandidateId(null)
  }, [])

  const selectCandidate = useCallback((candidateId: string | null) => {
    setSelectedCandidateId(candidateId)
  }, [])

  const runSelected = useCallback(() => {
    if (!selectedKeys.length) {
      notify('Select at least one detector.', 'error')
      return
    }
    void runMutation
      .mutateAsync({
        detectors: selectedKeys,
        include_ensemble: includeEnsemble && selectedKeys.filter((key) => key !== 'G').length > 1,
      })
      .catch(() => undefined)
  }, [includeEnsemble, notify, runMutation, selectedKeys])

  const deleteRun = useCallback(
    (runId: string) => deleteRunMutation.mutateAsync(runId),
    [deleteRunMutation],
  )

  return {
    panelOpen,
    setPanelOpen,
    catalogLoading: catalogQuery.isLoading,
    catalogError: catalogQuery.error instanceof Error ? catalogQuery.error.message : null,
    detectors,
    combinations,
    runs,
    selectedKeys,
    toggleKey,
    includeEnsemble,
    setIncludeEnsemble,
    runSelected,
    running: runMutation.isPending,
    activeRunId,
    selectRun,
    activeRun,
    activeRunSummary,
    runLoading: runQuery.isLoading,
    runError: runQuery.error instanceof Error ? runQuery.error.message : null,
    candidates,
    allCandidates,
    selectedCandidateId,
    selectedCandidate,
    selectCandidate,
    categoryFilter,
    setCategoryFilter,
    showOverlay,
    setShowOverlay,
    showMissed,
    setShowMissed,
    review,
    reviewLoading: reviewQuery.isLoading,
    statusFor,
    missedReferences,
    deleteRun,
  }
}

function useCallbackStatus(review: ReturnType<typeof useQuery<unknown>> | any) {
  return (candidate: DetectionCandidate) => {
    const entry = review?.candidate_status?.[candidate.candidate_id]
    return entry?.status ?? 'unreviewed'
  }
}

export type DetectorWorkspace = ReturnType<typeof useDetectorWorkspace>
