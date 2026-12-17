import { useCallback, useEffect, useMemo, useState } from 'react'

import { api } from '../api/client'
import type {
  Day4Status,
  HostOpeningRow,
  HostSuggestionRunPayload,
  OpeningHostPayload,
  WallBreakdownPayload,
} from '../api/types'
import type { ToastKind } from '../components/ui'

export type HostRegion = { sheet_id: string; bbox: number[] }

function defaultCandidateKey(opening: HostOpeningRow | null): string | null {
  if (!opening) return null
  if (opening.proposed_candidate_key) return opening.proposed_candidate_key
  return opening.candidates[0]?.candidate_key ?? null
}

export function useHostWorkspace(
  sheetId: string,
  notify: (message: string, kind?: ToastKind) => void,
) {
  const [status, setStatus] = useState<Day4Status | null>(null)
  const [panelOpen, setPanelOpen] = useState(false)
  const [tool, setTool] = useState<'none' | 'region'>('none')
  const [region, setRegion] = useState<HostRegion | null>(null)
  const [run, setRun] = useState<HostSuggestionRunPayload | null>(null)
  const [selectedOpeningId, setSelectedOpeningId] = useState<string | null>(null)
  const [selectedCandidateKey, setSelectedCandidateKey] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [lastConfirmed, setLastConfirmed] = useState<{
    host: OpeningHostPayload
    breakdown: WallBreakdownPayload
  } | null>(null)

  useEffect(() => {
    let active = true
    api
      .day4Status()
      .then((next) => {
        if (active) setStatus(next)
      })
      .catch(() => {
        if (active) setStatus(null)
      })
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    setTool('none')
    setRegion(null)
    setRun(null)
    setSelectedOpeningId(null)
    setSelectedCandidateKey(null)
    setError(null)
    setLastConfirmed(null)
  }, [sheetId])

  const enabled = Boolean(status?.host_suggestions_enabled)

  const setRegionFromBox = useCallback(
    (bbox: number[]) => {
      setRegion({ sheet_id: sheetId, bbox })
      setTool('none')
      setError(null)
    },
    [sheetId],
  )

  const startRegion = useCallback(() => {
    setTool((current) => (current === 'region' ? 'none' : 'region'))
    setError(null)
  }, [])

  const cancelRegion = useCallback(() => setTool('none'), [])

  const openings = useMemo(() => run?.openings ?? [], [run])
  const selectedOpening = openings.find((row) => row.occurrence_id === selectedOpeningId) ?? null
  const selectedCandidate =
    selectedOpening?.candidates.find((row) => row.candidate_key === selectedCandidateKey) ?? null

  const syncSelection = useCallback(
    (nextRun: HostSuggestionRunPayload, openingId?: string | null, candidateKey?: string | null) => {
      setRun(nextRun)
      const nextOpeningId =
        openingId && nextRun.openings.some((row) => row.occurrence_id === openingId)
          ? openingId
          : nextRun.openings[0]?.occurrence_id ?? null
      setSelectedOpeningId(nextOpeningId)
      const opening = nextRun.openings.find((row) => row.occurrence_id === nextOpeningId) ?? null
      const keys = new Set((opening?.candidates ?? []).map((row) => row.candidate_key))
      setSelectedCandidateKey(
        candidateKey && keys.has(candidateKey) ? candidateKey : defaultCandidateKey(opening),
      )
    },
    [],
  )

  const selectOpening = useCallback(
    (occurrenceId: string) => {
      setSelectedOpeningId(occurrenceId)
      const opening = openings.find((row) => row.occurrence_id === occurrenceId) ?? null
      setSelectedCandidateKey(defaultCandidateKey(opening))
    },
    [openings],
  )

  const selectCandidate = useCallback((candidateKey: string | null) => {
    setSelectedCandidateKey(candidateKey)
  }, [])

  const suggest = useCallback(
    async (refresh = false) => {
      if (!region || region.sheet_id !== sheetId) {
        setError('Select a plan region first.')
        return
      }
      setBusy('Suggesting opening hosts…')
      setError(null)
      try {
        const result = await api.suggestHosts(sheetId, { region: region.bbox, refresh })
        syncSelection(result)
        setLastConfirmed(null)
        const counts = result.counts
        notify(
          result.openings.length
            ? `${counts.openings ?? result.openings.length} opening(s): ${counts.confirmed ?? 0} confirmed, ${counts.pending ?? 0} pending, ${counts.pending_tie ?? 0} tied, ${counts.stale ?? 0} stale, ${counts.unresolved ?? 0} unresolved${result.cached ? ' (cached)' : ''}.`
            : result.warnings[0] ?? 'No openings were found in that region.',
          'info',
        )
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'Host suggestions failed.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, region, sheetId, syncSelection],
  )

  const confirm = useCallback(
    async (
      occurrenceId: string,
      wallRunId: string,
      options: {
        candidate_key?: string | null
        affects_faces?: string[]
        override_reason?: string
        evidence_version?: string | null
      },
    ) => {
      if (!run) return
      setBusy('Saving host decision…')
      setError(null)
      try {
        const result = await api.confirmHostSuggestion(run.run_id, occurrenceId, {
          wall_run_id: wallRunId,
          candidate_key: options.candidate_key ?? null,
          affects_faces: options.affects_faces ?? null,
          confirmed_by: 'QS',
          override_reason: options.override_reason ?? '',
          evidence_version: options.evidence_version ?? null,
        })
        syncSelection(result.run, occurrenceId, options.candidate_key ?? null)
        setLastConfirmed({ host: result.host, breakdown: result.breakdown })
        notify(
          result.idempotent
            ? 'Host already confirmed; no duplicate relationship was created.'
            : 'Host confirmed. No occurrence or bill row was changed.',
          'info',
        )
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The host decision could not be saved.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, run, syncSelection],
  )

  const reject = useCallback(
    async (occurrenceId: string, candidateKey: string, reason = '') => {
      if (!run) return
      setBusy('Rejecting host proposal…')
      setError(null)
      try {
        const result = await api.rejectHostSuggestion(run.run_id, occurrenceId, {
          candidate_key: candidateKey,
          reason,
        })
        syncSelection(result.run, occurrenceId)
        notify('Host proposal rejected. Reanalysis will not re-propose it.', 'info')
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The host proposal could not be rejected.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, run, syncSelection],
  )

  const detach = useCallback(
    async (occurrenceId: string, reason = '') => {
      if (!run) return
      setBusy('Detaching host…')
      setError(null)
      try {
        const result = await api.detachHostSuggestion(run.run_id, occurrenceId, { reason })
        syncSelection(result.run, occurrenceId)
        setLastConfirmed(null)
        notify('Host detached. The relationship evidence is kept and Undo is available.', 'info')
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The host could not be detached.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, run, syncSelection],
  )

  const undo = useCallback(async () => {
    if (!run) return
    setBusy('Undoing host decision…')
    setError(null)
    try {
      const result = await api.undoHostSuggestions(run.run_id)
      syncSelection(result, selectedOpeningId, selectedCandidateKey)
      setLastConfirmed(null)
      notify('Last host decision undone.', 'info')
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : 'The host decision could not be undone.'
      setError(message)
      notify(message, 'error')
    } finally {
      setBusy(null)
    }
  }, [notify, run, selectedCandidateKey, selectedOpeningId, syncSelection])

  const stepCandidate = useCallback(
    (direction: 1 | -1) => {
      if (!selectedOpening || !selectedOpening.candidates.length) return
      const list = selectedOpening.candidates
      const index = list.findIndex((row) => row.candidate_key === selectedCandidateKey)
      const nextIndex = index < 0 ? 0 : (index + direction + list.length) % list.length
      setSelectedCandidateKey(list[nextIndex].candidate_key)
    },
    [selectedCandidateKey, selectedOpening],
  )

  return {
    enabled,
    status,
    panelOpen,
    setPanelOpen,
    tool,
    setTool,
    region,
    setRegionFromBox,
    startRegion,
    cancelRegion,
    run,
    openings,
    selectedOpeningId,
    selectedOpening,
    selectedCandidateKey,
    selectedCandidate,
    selectOpening,
    selectCandidate,
    stepCandidate,
    busy,
    error,
    suggest,
    confirm,
    reject,
    detach,
    undo,
    lastConfirmed,
  }
}

export type HostWorkspace = ReturnType<typeof useHostWorkspace>
