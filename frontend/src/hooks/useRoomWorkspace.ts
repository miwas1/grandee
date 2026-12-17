import { useCallback, useEffect, useMemo, useState } from 'react'

import { api } from '../api/client'
import type { Day4Status, RoomProposalRunPayload } from '../api/types'
import type { ToastKind } from '../components/ui'

export type RoomRegion = { sheet_id: string; bbox: number[] }

export function useRoomWorkspace(
  sheetId: string,
  notify: (message: string, kind?: ToastKind) => void,
) {
  const [status, setStatus] = useState<Day4Status | null>(null)
  const [panelOpen, setPanelOpen] = useState(false)
  const [tool, setTool] = useState<'none' | 'region'>('none')
  const [region, setRegion] = useState<RoomRegion | null>(null)
  const [run, setRun] = useState<RoomProposalRunPayload | null>(null)
  const [selectedRoomId, setSelectedRoomId] = useState<string | null>(null)
  const [selectedIssueId, setSelectedIssueId] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [lastVersionNumber, setLastVersionNumber] = useState<number | null>(null)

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
    setSelectedRoomId(null)
    setSelectedIssueId(null)
    setError(null)
    setLastVersionNumber(null)
  }, [sheetId])

  const enabled = Boolean(status?.room_suggestions_enabled)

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

  const rooms = useMemo(() => run?.rooms ?? [], [run])
  const selectedRoom = rooms.find((room) => room.room_id === selectedRoomId) ?? null

  const syncSelection = useCallback(
    (nextRun: RoomProposalRunPayload, roomId?: string | null) => {
      setRun(nextRun)
      const nextId =
        roomId && nextRun.rooms.some((room) => room.room_id === roomId)
          ? roomId
          : nextRun.rooms[0]?.room_id ?? null
      setSelectedRoomId(nextId)
    },
    [],
  )

  const selectRoom = useCallback((roomId: string | null) => {
    setSelectedRoomId(roomId)
    setSelectedIssueId(null)
  }, [])

  const selectIssue = useCallback((issueId: string | null) => {
    setSelectedIssueId(issueId)
  }, [])

  const runAction = useCallback(
    async (label: string, action: () => Promise<RoomProposalRunPayload>, roomId?: string | null) => {
      setBusy(label)
      setError(null)
      try {
        const nextRun = await action()
        syncSelection(nextRun, roomId === undefined ? selectedRoomId : roomId)
        return nextRun
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The room operation failed.'
        setError(message)
        notify(message, 'error')
        return null
      } finally {
        setBusy(null)
      }
    },
    [notify, selectedRoomId, syncSelection],
  )

  const suggest = useCallback(
    async (refresh = false) => {
      if (!region || region.sheet_id !== sheetId) {
        setError('Select a plan region first.')
        return
      }
      setBusy('Recovering rooms…')
      setError(null)
      try {
        const result = await api.suggestRooms(sheetId, { region: region.bbox, refresh })
        syncSelection(result)
        setLastVersionNumber(null)
        notify(
          result.rooms.length
            ? `${result.rooms.length} room preview(s), ${result.exterior_spaces.length} exterior space(s), ${result.repair_issues.length} repair issue(s)${result.rebuilt ? ' (rebuilt after wall change)' : ''}.`
            : result.warnings[0] ?? 'No enclosed rooms were recovered in that region.',
          'info',
        )
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'Room recovery failed.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, region, sheetId, syncSelection],
  )

  const correct = useCallback(
    async (roomId: string, points: number[][]) => {
      if (!run) return null
      const next = await runAction('Applying manual boundary…', () =>
        api.correctRoomBoundary(run.run_id, roomId, points),
      )
      if (next) notify('Manual room boundary applied. Undo is available.', 'info')
      return next
    },
    [notify, run, runAction],
  )

  const rename = useCallback(
    async (roomId: string, name: string) => {
      if (!run) return null
      return runAction('Renaming room…', () => api.renameRoom(run.run_id, roomId, name))
    },
    [run, runAction],
  )

  const review = useCallback(
    async (roomId: string, statusValue: string) => {
      if (!run) return null
      const next = await runAction('Updating room review…', () =>
        api.reviewRoom(run.run_id, roomId, statusValue, 'QS'),
      )
      if (next) notify(statusValue === 'confirmed' ? 'Room confirmed.' : 'Room returned to review.', 'info')
      return next
    },
    [notify, run, runAction],
  )

  const split = useCallback(
    async (roomId: string, params: Record<string, unknown>) => {
      if (!run) return null
      const next = await runAction('Splitting room…', () => api.splitRoom(run.run_id, roomId, params))
      if (next) notify('Room split. Undo is available.', 'info')
      return next
    },
    [notify, run, runAction],
  )

  const merge = useCallback(
    async (roomId: string, otherRoomId: string) => {
      if (!run) return null
      const next = await runAction('Merging rooms…', () =>
        api.mergeRooms(run.run_id, roomId, otherRoomId),
      )
      if (next) notify('Rooms merged. Undo is available.', 'info')
      return next
    },
    [notify, run, runAction],
  )

  const undo = useCallback(async () => {
    if (!run) return null
    const next = await runAction('Undoing room edit…', () => api.undoRoomEdits(run.run_id))
    if (next) notify('Last room edit undone.', 'info')
    return next
  }, [notify, run, runAction])

  const approve = useCallback(
    async (note: string) => {
      if (!run) return
      setBusy('Approving room-plan version…')
      setError(null)
      try {
        const result = await api.approveRoomVersion(run.run_id, {
          approved_by: 'QS',
          note,
        })
        syncSelection(result.run, selectedRoomId)
        setLastVersionNumber(result.version.version_number)
        notify(`Room-plan version ${result.version.version_number} approved and preserved.`, 'info')
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The room-plan version could not be approved.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, run, selectedRoomId, syncSelection],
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
    rooms,
    selectedRoomId,
    selectedRoom,
    selectedIssueId,
    selectRoom,
    selectIssue,
    busy,
    error,
    lastVersionNumber,
    suggest,
    correct,
    rename,
    review,
    split,
    merge,
    undo,
    approve,
  }
}

export type RoomWorkspace = ReturnType<typeof useRoomWorkspace>
