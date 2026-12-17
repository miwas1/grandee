import { useCallback, useEffect, useMemo, useState } from 'react'

import { api } from '../api/client'
import type {
  Day4Status,
  WallBreakdownPayload,
  WallRunPayload,
  WallSuggestionCandidate,
  WallSuggestionRunPayload,
} from '../api/types'
import type { ToastKind } from '../components/ui'

export type WallRegion = { sheet_id: string; bbox: number[] }

export function useWallWorkspace(
  sheetId: string,
  notify: (message: string, kind?: ToastKind) => void,
) {
  const [status, setStatus] = useState<Day4Status | null>(null)
  const [panelOpen, setPanelOpen] = useState(false)
  const [tool, setTool] = useState<'none' | 'region'>('none')
  const [region, setRegion] = useState<WallRegion | null>(null)
  const [run, setRun] = useState<WallSuggestionRunPayload | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [ambiguousOnly, setAmbiguousOnly] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [mergeTargetId, setMergeTargetId] = useState<string>('')
  const [lastAccepted, setLastAccepted] = useState<{
    wall_run: WallRunPayload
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
    setSelectedId(null)
    setError(null)
    setMergeTargetId('')
    setLastAccepted(null)
  }, [sheetId])

  const enabled = Boolean(status?.wall_suggestions_enabled)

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

  const selectCandidate = useCallback((candidateId: string | null) => {
    setSelectedId(candidateId)
    setMergeTargetId('')
  }, [])

  const suggest = useCallback(
    async (refresh = false) => {
      if (!region || region.sheet_id !== sheetId) {
        setError('Select a plan region first.')
        return
      }
      setBusy('Suggesting walls…')
      setError(null)
      try {
        const result = await api.suggestWalls(sheetId, {
          region: region.bbox,
          refresh,
        })
        setRun(result)
        setSelectedId(null)
        setMergeTargetId('')
        setLastAccepted(null)
        const count = result.candidates.length
        notify(
          result.status === 'ok'
            ? `${count} wall proposal${count === 1 ? '' : 's'} found${result.cached ? ' (cached)' : ''}. Review before accepting.`
            : result.warnings[0] ?? 'No wall proposals were found in that region.',
          result.status === 'ok' ? 'info' : 'info',
        )
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'Wall suggestions failed.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, region, sheetId],
  )

  const reload = useCallback(async (runId: string) => {
    const fresh = await api.getWallSuggestions(runId)
    setRun(fresh)
    return fresh
  }, [])

  const accept = useCallback(
    async (
      candidateId: string,
      options: { label?: string; length_m?: string | null; height_m?: string | null; thickness_m?: string | null },
    ) => {
      if (!run) return
      setBusy('Accepting wall proposal…')
      setError(null)
      try {
        const result = await api.acceptWallCandidate(run.run_id, candidateId, {
          label: options.label,
          length_m: options.length_m || null,
          height_m: options.height_m || null,
          thickness_m: options.thickness_m || null,
          confirmed_by: 'QS',
        })
        setLastAccepted({ wall_run: result.wall_run, breakdown: result.breakdown })
        await reload(run.run_id)
        setSelectedId(null)
        notify('Wall proposal accepted as a confirmed wall run. No bill row was changed.', 'info')
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The wall proposal could not be accepted.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, reload, run],
  )

  const reject = useCallback(
    async (candidateId: string, reason = '') => {
      if (!run) return
      setBusy('Rejecting wall proposal…')
      setError(null)
      try {
        await api.rejectWallCandidate(run.run_id, candidateId, { reason })
        await reload(run.run_id)
        setSelectedId(null)
        notify('Wall proposal rejected. Reanalysis will not re-propose it.', 'info')
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The wall proposal could not be rejected.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, reload, run],
  )

  const edit = useCallback(
    async (candidateId: string, operation: string, params: Record<string, unknown> = {}) => {
      if (!run) return
      setBusy(`Editing proposal (${operation})…`)
      setError(null)
      try {
        const updated = await api.editWallCandidate(run.run_id, candidateId, { operation, params })
        setRun(updated)
        setSelectedId(null)
        setMergeTargetId('')
        notify(`Proposal ${operation} applied. Undo is available until accepted.`, 'info')
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The proposal edit failed.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, run],
  )

  const undo = useCallback(async () => {
    if (!run) return
    setBusy('Undoing proposal edit…')
    setError(null)
    try {
      const updated = await api.undoWallSuggestions(run.run_id)
      setRun(updated)
      setSelectedId(null)
      setMergeTargetId('')
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : 'The proposal edit could not be undone.'
      setError(message)
      notify(message, 'error')
    } finally {
      setBusy(null)
    }
  }, [notify, run])

  const candidates = run?.candidates ?? []
  const visibleCandidates = useMemo(
    () => (ambiguousOnly ? candidates.filter((row) => row.ambiguous) : candidates),
    [ambiguousOnly, candidates],
  )
  const selectedCandidate: WallSuggestionCandidate | null =
    candidates.find((row) => row.candidate_id === selectedId) ?? null
  const mergeOptions = useMemo(() => {
    if (!selectedCandidate) return []
    return candidates.filter((row) => {
      if (row.candidate_id === selectedCandidate.candidate_id) return false
      if (row.existing_wall_run_id) return false
      const diff = Math.abs(row.orientation_deg - selectedCandidate.orientation_deg) % 180
      const angleDiff = Math.min(diff, 180 - diff)
      return angleDiff <= 2.5
    })
  }, [candidates, selectedCandidate])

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
    candidates,
    visibleCandidates,
    selectedId,
    selectedCandidate,
    selectCandidate,
    ambiguousOnly,
    setAmbiguousOnly,
    mergeTargetId,
    setMergeTargetId,
    mergeOptions,
    busy,
    error,
    suggest,
    accept,
    reject,
    edit,
    undo,
    lastAccepted,
  }
}

export type WallWorkspace = ReturnType<typeof useWallWorkspace>
