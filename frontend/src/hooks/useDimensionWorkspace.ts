import { useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { QueryClientContext } from '@tanstack/react-query'

import { api } from '../api/client'
import { TAKEOFF_KEYS } from '../api/queries'
import type {
  CalibrationPayload,
  Day5Status,
  DimensionExtractionResult,
  DimensionPayload,
  DimensionRevisionPayload,
  MeasureTool,
  NormPoint,
  Sheet,
  SnapPoint,
  SnapPointsPayload,
  TwoPointPreview,
} from '../api/types'
import type { ToastKind } from '../components/ui'
import { isTwoPointTool, MIN_POINTS } from '../lib/dimensions'

/** What a click on the drawing does while the Dimensions panel is open. */
export type DimensionTool =
  | { mode: 'none' }
  | { mode: 'region'; purpose: 'extract' | 'calibration_region' }
  | { mode: 'measure'; tool: MeasureTool }
  | { mode: 'calibrate' }
  | { mode: 'check' }
  | { mode: 'move'; dimensionId: string; index: number }

export type DimensionTab = 'dimensions' | 'measure' | 'calibrate'

export interface DraftPoint {
  point: NormPoint
  snap: SnapPoint | null
}

const DEFAULT_SNAP_KINDS: Record<string, boolean> = {
  wall_endpoint: true,
  wall_intersection: true,
  grid_intersection: true,
  opening_jamb: true,
  vector_endpoint: true,
}

function message(cause: unknown, fallback: string): string {
  return cause instanceof Error ? cause.message : fallback
}

export function useDimensionWorkspace(sheet: Sheet, notify: (message: string, kind?: ToastKind) => void) {
  const sheetId = sheet.id
  const [status, setStatus] = useState<Day5Status | null>(null)
  const [panelOpen, setPanelOpen] = useState(false)
  const [tab, setTab] = useState<DimensionTab>('dimensions')
  const [tool, setTool] = useState<DimensionTool>({ mode: 'none' })
  const [dimensions, setDimensions] = useState<DimensionPayload[]>([])
  const [calibrations, setCalibrations] = useState<CalibrationPayload[]>([])
  const [extraction, setExtraction] = useState<DimensionExtractionResult | null>(null)
  const [region, setRegion] = useState<number[] | null>(null)
  const [calibrationRegion, setCalibrationRegion] = useState<number[] | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [revisions, setRevisions] = useState<DimensionRevisionPayload[]>([])
  const [draft, setDraft] = useState<DraftPoint[]>([])
  const [snaps, setSnaps] = useState<SnapPointsPayload | null>(null)
  const [snapping, setSnapping] = useState(true)
  const [snapKinds, setSnapKinds] = useState<Record<string, boolean>>(DEFAULT_SNAP_KINDS)
  const [twoPoint, setTwoPoint] = useState<TwoPointPreview | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [showRejected, setShowRejected] = useState(false)

  useEffect(() => {
    let active = true
    api
      .day5Status()
      .then((next) => active && setStatus(next))
      .catch(() => active && setStatus(null))
    return () => {
      active = false
    }
  }, [])

  // A different sheet starts clean: nothing from another sheet is ever drawn.
  useEffect(() => {
    setTool({ mode: 'none' })
    setDimensions([])
    setCalibrations([])
    setExtraction(null)
    setRegion(null)
    setCalibrationRegion(null)
    setSelectedId(null)
    setRevisions([])
    setDraft([])
    setSnaps(null)
    setTwoPoint(null)
    setError(null)
  }, [sheetId])

  const enabled = Boolean(status?.dimensions_enabled)

  const reload = useCallback(async () => {
    setLoading(true)
    try {
      const [dims, cals] = await Promise.all([api.listDimensions(sheetId), api.listCalibrations(sheetId)])
      setDimensions(dims.dimensions)
      setCalibrations(cals.calibrations)
      setError(null)
    } catch (cause) {
      setError(message(cause, 'Dimensions could not be loaded.'))
    } finally {
      setLoading(false)
    }
  }, [sheetId])

  useEffect(() => {
    if (!panelOpen || !enabled) return
    void reload()
  }, [enabled, panelOpen, reload])

  // Snap targets load once per sheet when a drawing tool first needs them.
  const needsSnaps = tool.mode === 'measure' || tool.mode === 'calibrate' || tool.mode === 'check' || tool.mode === 'move'
  useEffect(() => {
    if (!panelOpen || !enabled || !needsSnaps || snaps) return
    let active = true
    api
      .snapPoints(sheetId)
      .then((payload) => active && setSnaps(payload))
      .catch(() => active && setSnaps(null))
    return () => {
      active = false
    }
  }, [enabled, needsSnaps, panelOpen, sheetId, snaps])

  const selected = dimensions.find((row) => row.id === selectedId) ?? null

  useEffect(() => {
    if (!selectedId) {
      setRevisions([])
      return
    }
    let active = true
    api
      .dimensionRevisions(selectedId)
      .then((payload) => active && setRevisions(payload.revisions))
      .catch(() => active && setRevisions([]))
    return () => {
      active = false
    }
  }, [selectedId, selected?.version])

  const replace = useCallback((row: DimensionPayload) => {
    setDimensions((rows) => {
      const index = rows.findIndex((item) => item.id === row.id)
      if (index < 0) return [...rows, row]
      const next = rows.slice()
      next[index] = row
      return next
    })
  }, [])

  const run = useCallback(
    async <T,>(label: string, action: () => Promise<T>, fallback: string): Promise<T | null> => {
      setBusy(label)
      setError(null)
      try {
        return await action()
      } catch (cause) {
        const text = message(cause, fallback)
        setError(text)
        notify(text, 'error')
        return null
      } finally {
        setBusy(null)
      }
    },
    [notify],
  )

  const cancelTool = useCallback(() => {
    setTool({ mode: 'none' })
    setDraft([])
    setTwoPoint(null)
  }, [])

  const startTool = useCallback((next: DimensionTool) => {
    setTool((current) => (JSON.stringify(current) === JSON.stringify(next) ? { mode: 'none' } : next))
    setDraft([])
    setTwoPoint(null)
    setError(null)
  }, [])

  const setRegionFromBox = useCallback(
    (bbox: number[]) => {
      if (tool.mode === 'region' && tool.purpose === 'calibration_region') setCalibrationRegion(bbox)
      else setRegion(bbox)
      setTool({ mode: 'none' })
    },
    [tool],
  )

  const extract = useCallback(async () => {
    const result = await run(
      'Reading printed dimensions…',
      () => api.extractDimensions(sheetId, { region }),
      'Dimension extraction failed.',
    )
    if (!result) return
    setExtraction(result)
    setDimensions(result.dimensions)
    notify(
      `${result.counts.candidates} dimension(s): ${result.counts.bounded} with measured spans, ${result.counts.chains} chain(s); ${result.counts.rejected} look-alike(s) ignored.`,
      'info',
    )
  }, [notify, region, run, sheetId])

  const finishMeasurement = useCallback(
    async (points: DraftPoint[], measureTool: MeasureTool) => {
      const created = await run(
        'Saving measurement…',
        () =>
          api.createMeasurement(sheetId, {
            kind: measureTool,
            points: points.map((p) => p.point),
            snapping: { snapped: points.map((p) => Boolean(p.snap)), kinds: points.map((p) => p.snap?.kind ?? null) },
          }),
        'The measurement could not be saved.',
      )
      if (!created) return
      setDraft([])
      replace(created)
      setSelectedId(created.id)
      notify(
        created.status === 'blocked'
          ? 'Measurement saved without a value: no confirmed calibration covers it. Calibrate, then recalculate.'
          : `Measured ${created.value_display}.`,
        created.status === 'blocked' ? 'error' : 'info',
      )
    },
    [notify, replace, run, sheetId],
  )

  /** A click on the drawing while a point tool is active. */
  const addPoint = useCallback(
    (point: NormPoint, snap: SnapPoint | null) => {
      const entry = { point: (snap ? snap.point : point) as NormPoint, snap }
      if (tool.mode === 'move') {
        const dim = dimensions.find((row) => row.id === tool.dimensionId)
        if (!dim) return
        const points = dim.points.map((p, i) => (i === tool.index ? entry.point : p))
        setTool({ mode: 'none' })
        void run(
          'Moving endpoint…',
          () => api.patchDimension(dim.id, { points, reason: 'Endpoint moved on drawing' }),
          'The endpoint could not be moved.',
        ).then((row) => row && replace(row))
        return
      }
      if (tool.mode === 'calibrate' || tool.mode === 'check') {
        setDraft((current) => (current.length >= 2 ? [entry] : [...current, entry]))
        return
      }
      if (tool.mode !== 'measure') return
      const next = [...draft, entry]
      if (isTwoPointTool(tool.tool) && next.length >= 2) {
        void finishMeasurement(next.slice(0, 2), tool.tool)
        return
      }
      setDraft(next)
    },
    [dimensions, draft, finishMeasurement, replace, run, tool],
  )

  const finishDraft = useCallback(() => {
    if (tool.mode !== 'measure') return
    if (draft.length < MIN_POINTS[tool.tool]) {
      notify(`${MIN_POINTS[tool.tool]} points are needed.`, 'error')
      return
    }
    void finishMeasurement(draft, tool.tool)
  }, [draft, finishMeasurement, notify, tool])

  const undoPoint = useCallback(() => setDraft((current) => current.slice(0, -1)), [])

  const manualEntry = useCallback(
    async (value: string, unit: string, measurementKind: string) => {
      const created = await run(
        'Saving manual measurement…',
        () => api.createMeasurement(sheetId, { kind: 'manual_entry', value, unit, measurement_kind: measurementKind }),
        'The manual measurement could not be saved.',
      )
      if (created) {
        replace(created)
        setSelectedId(created.id)
        notify(`Manual ${created.value_display} recorded.`, 'info')
      }
    },
    [notify, replace, run, sheetId],
  )

  // Day 6: a confirmed dimension feeds measurements on the server; refresh the
  // bill, measurement sheets and review panel without a manual reload.
  const queryClient = useContext(QueryClientContext)
  const refreshBill = useCallback(() => {
    for (const queryKey of TAKEOFF_KEYS) void queryClient?.invalidateQueries({ queryKey })
  }, [queryClient])

  const act = useCallback(
    async (label: string, action: () => Promise<DimensionPayload>, done: string) => {
      const row = await run(label, action, 'The change could not be saved.')
      if (row) {
        refreshBill()
        // Chain flags can change on other rows: reload the sheet's list.
        await reload()
        setSelectedId(row.id)
        notify(done, 'info')
      }
      return row
    },
    [notify, refreshBill, reload, run],
  )

  const confirm = (id: string) => act('Confirming…', () => api.confirmDimension(id), 'Dimension confirmed.')
  const reject = (id: string, reason: string) => act('Rejecting…', () => api.rejectDimension(id, { reason }), 'Dimension rejected (kept as evidence).')
  const edit = (id: string, value: string, unit: string, reason: string) =>
    act('Saving correction…', () => api.patchDimension(id, { value, unit, reason }), 'Value corrected; the previous source is kept.')
  const setRole = (id: string, role: string) => act('Saving role…', () => api.patchDimension(id, { role, reason: 'Role set' }), 'Role saved.')
  const replaceSource = (id: string, body: Record<string, unknown>) =>
    act('Replacing source…', () => api.replaceDimensionSource(id, body), 'Measurement source replaced; history kept.')
  const recalculate = (id: string) => act('Recalculating…', () => api.recalculateDimension(id), 'Recalculated from the current calibration.')
  const interpret = (id: string) => act('Asking the model…', () => api.interpretDimension(id), 'AI suggestion stored (value unchanged).')

  const remove = useCallback(
    async (id: string, reason: string) => {
      const result = await run('Deleting…', () => api.deleteDimension(id, { reason }), 'The measurement could not be deleted.')
      if (result) {
        setDimensions((rows) => rows.filter((row) => row.id !== id))
        setSelectedId(null)
        notify('Measurement deleted; its history is kept.', 'info')
      }
    },
    [notify, run],
  )

  const associate = useCallback(
    async (id: string, body: Record<string, unknown>) => {
      const result = await run('Associating…', () => api.addDimensionAssociation(id, body), 'The association could not be saved.')
      if (result) {
        refreshBill()
        await reload()
        notify('Association saved.', 'info')
      }
    },
    [notify, refreshBill, reload, run],
  )

  const reviewAssociation = useCallback(
    async (associationId: string, nextStatus: 'confirmed' | 'rejected') => {
      const result = await run('Reviewing association…', () => api.reviewDimensionAssociation(associationId, { status: nextStatus }), 'The association could not be reviewed.')
      if (result) await reload()
    },
    [reload, run],
  )

  const derive = useCallback(
    async (overallId: string, componentIds: string[], targetId: string | null) => {
      const row = await run(
        'Deriving the missing segment…',
        () => api.deriveDimension(sheetId, { overall_id: overallId, component_ids: componentIds, target_id: targetId }),
        'The segment could not be derived.',
      )
      if (row) {
        await reload()
        setSelectedId(row.id)
        notify(`Derived ${row.value_display}: ${String(row.derivation.formula ?? '')}`, 'info')
      }
    },
    [notify, reload, run, sheetId],
  )

  // Calibration ---------------------------------------------------------------
  const refreshCalibrations = useCallback(async () => {
    const payload = await api.listCalibrations(sheetId)
    setCalibrations(payload.calibrations)
  }, [sheetId])

  const autoCalibrate = useCallback(
    async (tolerance: number, viewportLabel: string) => {
      const cal = await run(
        'Calibrating from printed dimensions…',
        () => api.autoCalibrate(sheetId, { region: calibrationRegion, viewport_label: viewportLabel, tolerance_pct: tolerance }),
        'Automatic calibration failed.',
      )
      if (cal) {
        await refreshCalibrations()
        notify(cal.status === 'blocked' ? cal.warnings[0]?.message ?? 'Calibration blocked.' : `Proposed ${cal.equivalent_scale ?? 'scale'} (${cal.status.replace('_', ' ')}).`, cal.status === 'blocked' ? 'error' : 'info')
      }
    },
    [calibrationRegion, notify, refreshCalibrations, run, sheetId],
  )

  const previewTwoPoint = useCallback(
    async (distance: string, unit: string) => {
      if (draft.length !== 2) {
        setError('Pick two points on the drawing first.')
        return
      }
      const preview = await run(
        'Previewing scale…',
        () => api.previewTwoPoint(sheetId, { points: draft.map((p) => p.point), distance, unit }),
        'The scale could not be previewed.',
      )
      if (preview) setTwoPoint(preview)
    },
    [draft, run, sheetId],
  )

  const createTwoPoint = useCallback(
    async (distance: string, unit: string, viewportLabel: string, confirmNow: boolean) => {
      if (draft.length !== 2) return
      const cal = await run(
        'Saving calibration…',
        () =>
          api.createTwoPoint(sheetId, {
            points: draft.map((p) => p.point),
            distance,
            unit,
            region: calibrationRegion,
            viewport_label: viewportLabel,
            confirm: confirmNow,
          }),
        'The calibration could not be saved.',
      )
      if (cal) {
        setDraft([])
        setTwoPoint(null)
        setTool({ mode: 'none' })
        await refreshCalibrations()
        notify(`Calibration ${cal.equivalent_scale ?? ''} ${cal.status}.`, 'info')
      }
    },
    [calibrationRegion, draft, notify, refreshCalibrations, run, sheetId],
  )

  const printedScale = useCallback(
    async (scale: string, paper: string, viewportLabel: string) => {
      const cal = await run(
        'Validating printed scale…',
        () => api.printedScale(sheetId, { scale, paper: paper || null, region: calibrationRegion, viewport_label: viewportLabel }),
        'The printed scale could not be used.',
      )
      if (cal) {
        await refreshCalibrations()
        notify(cal.warnings[0]?.message ?? `Printed scale ${cal.printed_scale} proposed.`, cal.status === 'blocked' ? 'error' : 'info')
      }
    },
    [calibrationRegion, notify, refreshCalibrations, run, sheetId],
  )

  const confirmCalibration = useCallback(
    async (cal: CalibrationPayload, note: string) => {
      const needsAck = cal.status === 'needs_confirmation' || cal.reliability === 'warning'
      const result = await run(
        'Confirming calibration…',
        () => api.confirmCalibration(cal.id, { acknowledge_warnings: needsAck, note }),
        'The calibration could not be confirmed.',
      )
      if (result) {
        await refreshCalibrations()
        notify(`Calibration ${result.equivalent_scale ?? ''} confirmed.`, 'info')
      }
    },
    [notify, refreshCalibrations, run],
  )

  const rejectCalibration = useCallback(
    async (cal: CalibrationPayload) => {
      const result = await run('Rejecting calibration…', () => api.rejectCalibration(cal.id, { reason: 'Rejected in panel' }), 'The calibration could not be rejected.')
      if (result) {
        await reload()
        notify('Calibration rejected; dependent measurements are blocked, not changed.', 'info')
      }
    },
    [notify, reload, run],
  )

  const checkCalibration = useCallback(
    async (cal: CalibrationPayload, dimensionIds: string[], manualDistance: string | null, unit: string) => {
      const manual = manualDistance && draft.length === 2 ? [{ points: draft.map((p) => p.point), distance: manualDistance, unit }] : []
      const result = await run(
        'Checking calibration…',
        () => api.checkCalibration(cal.id, { dimension_ids: dimensionIds, manual }),
        'The check could not be run.',
      )
      if (result) {
        setDraft([])
        setTool({ mode: 'none' })
        await reload()
        const failed = result.results.filter((row) => !row.passed).length
        notify(
          failed ? `${failed} check(s) failed: the calibration is unreliable and its measurements are blocked.` : `All ${result.results.length} check(s) passed.`,
          failed ? 'error' : 'info',
        )
      }
    },
    [draft, notify, reload, run],
  )

  const visibleDimensions = useMemo(
    () => dimensions.filter((row) => showRejected || row.status !== 'rejected'),
    [dimensions, showRejected],
  )

  return {
    enabled,
    status,
    panelOpen,
    setPanelOpen,
    tab,
    setTab,
    tool,
    startTool,
    cancelTool,
    dimensions,
    visibleDimensions,
    calibrations,
    extraction,
    region,
    calibrationRegion,
    setCalibrationRegion,
    setRegionFromBox,
    selectedId,
    setSelectedId,
    selected,
    revisions,
    draft,
    addPoint,
    finishDraft,
    undoPoint,
    snaps,
    snapping,
    setSnapping,
    snapKinds,
    setSnapKinds,
    twoPoint,
    busy,
    error,
    loading,
    showRejected,
    setShowRejected,
    reload,
    extract,
    manualEntry,
    confirm,
    reject,
    edit,
    setRole,
    replaceSource,
    recalculate,
    interpret,
    remove,
    associate,
    reviewAssociation,
    derive,
    autoCalibrate,
    previewTwoPoint,
    createTwoPoint,
    printedScale,
    confirmCalibration,
    rejectCalibration,
    checkCalibration,
  }
}

export type DimensionWorkspace = ReturnType<typeof useDimensionWorkspace>
