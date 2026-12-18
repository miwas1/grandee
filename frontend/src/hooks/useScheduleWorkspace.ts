import { useCallback, useEffect, useMemo, useState } from 'react'

import { api } from '../api/client'
import type {
  Day4Status,
  ScheduleExtractionRunPayload,
  ScheduleRecordPayload,
} from '../api/types'
import type { ToastKind } from '../components/ui'

export type ScheduleRegion = { sheet_id: string; bbox: number[] }

export function useScheduleWorkspace(
  sheetId: string,
  notify: (message: string, kind?: ToastKind) => void,
) {
  const [status, setStatus] = useState<Day4Status | null>(null)
  const [panelOpen, setPanelOpen] = useState(false)
  const [tool, setTool] = useState<'none' | 'region'>('none')
  const [region, setRegion] = useState<ScheduleRegion | null>(null)
  const [strategy, setStrategy] = useState<'auto' | 'ruled' | 'text_alignment'>('auto')
  const [run, setRun] = useState<ScheduleExtractionRunPayload | null>(null)
  const [manualRecords, setManualRecords] = useState<ScheduleRecordPayload[]>([])
  const [selectedRecordId, setSelectedRecordId] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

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
    setManualRecords([])
    setSelectedRecordId(null)
    setError(null)
  }, [sheetId])

  const enabled = Boolean(status?.schedule_extraction_enabled)

  const loadManual = useCallback(async () => {
    try {
      const result = await api.listScheduleRecords(sheetId)
      setManualRecords(result.records.filter((row) => !row.run_id && row.source === 'manual'))
    } catch {
      /* manual records are supplementary */
    }
  }, [sheetId])

  useEffect(() => {
    if (!panelOpen) return
    void loadManual()
  }, [loadManual, panelOpen])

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

  const syncRun = useCallback((next: ScheduleExtractionRunPayload, preferId?: string | null) => {
    setRun(next)
    const ids = [...next.records.map((row) => row.id), ...next.manual_records.map((row) => row.id)]
    setSelectedRecordId(preferId && ids.includes(preferId) ? preferId : ids[0] ?? null)
  }, [])

  const records = useMemo(() => {
    const seen = new Set<string>()
    const all: ScheduleRecordPayload[] = []
    for (const row of [...(run?.records ?? []), ...manualRecords]) {
      if (seen.has(row.id)) continue
      seen.add(row.id)
      all.push(row)
    }
    return all
  }, [manualRecords, run])

  const selectedRecord = records.find((row) => row.id === selectedRecordId) ?? null

  const selectRecord = useCallback((recordId: string | null) => setSelectedRecordId(recordId), [])

  const extract = useCallback(
    async (refresh = false, bbox?: number[]) => {
      // A region passed in (one schedule out of several found) becomes the
      // selected region, so the drawing shows what is being extracted.
      const target = bbox ?? (region && region.sheet_id === sheetId ? region.bbox : null)
      if (!target) {
        setError('Select a schedule region first.')
        return
      }
      if (bbox) setRegion({ sheet_id: sheetId, bbox })
      setBusy('Extracting schedule…')
      setError(null)
      try {
        const result = await api.extractSchedule(sheetId, {
          region: target,
          strategy,
          refresh,
        })
        syncRun(result)
        await loadManual()
        notify(
          result.records.length
            ? `${result.records.length} schedule row(s) via ${result.strategy}${result.cached ? ' (cached)' : ''}; ${result.counts.explicit_zero_rows ?? 0} explicit zero, ${result.counts.blank_qty_rows ?? 0} blank qty, ${result.counts.collisions ?? 0} collision row(s).`
            : result.warnings[0] ?? 'No schedule rows were extracted.',
          'info',
        )
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'Schedule extraction failed.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [loadManual, notify, region, sheetId, strategy, syncRun],
  )

  const updateGuides = useCallback(
    async (rowGuides: number[], columnGuides: number[]) => {
      if (!run) return
      setBusy('Applying guides…')
      setError(null)
      try {
        const result = await api.updateScheduleGuides(run.run_id, {
          row_guides: rowGuides,
          column_guides: columnGuides,
        })
        syncRun(result, selectedRecordId)
        notify('Row/column guides applied; cells rebuilt.', 'info')
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The guides could not be applied.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, run, selectedRecordId, syncRun],
  )

  const updateMapping = useCallback(
    async (mapping: Record<string, number | string | null>) => {
      if (!run) return
      setBusy('Applying column mapping…')
      setError(null)
      try {
        const result = await api.updateScheduleMapping(run.run_id, mapping)
        syncRun(result, selectedRecordId)
        notify('Column mapping applied and rows rebuilt.', 'info')
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The mapping could not be applied.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, run, selectedRecordId, syncRun],
  )

  const refreshAfterRecordChange = useCallback(
    async (recordId?: string | null) => {
      if (run) {
        const fresh = await api.getScheduleExtraction(run.run_id)
        syncRun(fresh, recordId ?? selectedRecordId)
      }
      await loadManual()
    },
    [loadManual, run, selectedRecordId, syncRun],
  )

  const patchRecord = useCallback(
    async (recordId: string, patch: Record<string, unknown>) => {
      setBusy('Saving schedule correction…')
      setError(null)
      try {
        const updated = await api.patchScheduleRecord(recordId, patch)
        await refreshAfterRecordChange(updated.id)
        notify('Schedule row corrected; source boxes preserved.', 'info')
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The row could not be corrected.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, refreshAfterRecordChange],
  )

  const addManual = useCallback(
    async (fields: Record<string, unknown>) => {
      setBusy('Adding manual schedule row…')
      setError(null)
      try {
        const created = await api.createManualScheduleRecord(sheetId, fields)
        await refreshAfterRecordChange(created.id)
        notify('Manual schedule row added with source metadata.', 'info')
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : 'The manual row could not be added.'
        setError(message)
        notify(message, 'error')
      } finally {
        setBusy(null)
      }
    },
    [notify, refreshAfterRecordChange, sheetId],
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
    strategy,
    setStrategy,
    run,
    records,
    selectedRecordId,
    selectedRecord,
    selectRecord,
    busy,
    error,
    extract,
    updateGuides,
    updateMapping,
    patchRecord,
    addManual,
  }
}

export type ScheduleWorkspace = ReturnType<typeof useScheduleWorkspace>
