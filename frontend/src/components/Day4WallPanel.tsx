import { useCallback, useEffect, useState } from 'react'
import { Check, Ruler } from 'lucide-react'

import { api } from '../api/client'
import type { Entity, Sheet, WallBreakdownPayload, WallRunPayload } from '../api/types'
import { WallClassification } from './WallClassification'

/**
 * Feature-flagged Day 4 wall run panel. It turns a manually traced wall
 * occurrence into a confirmed wall run, hosts nearby openings and shows the
 * draft measurement breakdown. No live bill row is written here.
 */
export function Day4WallPanel({
  entity = null,
  wallRunId = null,
  sheet,
  entities,
}: {
  /** A traced wall occurrence (its wall run is looked up by source entity). */
  entity?: Entity | null
  /** Day 6: a wall run opened directly, e.g. one accepted from a wall suggestion. */
  wallRunId?: string | null
  sheet: Sheet
  entities: Entity[]
}) {
  const [enabled, setEnabled] = useState<boolean | null>(null)
  const [lengthM, setLengthM] = useState('6.000')
  const [heightM, setHeightM] = useState('3.000')
  const [wallRun, setWallRun] = useState<WallRunPayload | null>(null)
  const [breakdown, setBreakdown] = useState<WallBreakdownPayload | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const sourceEntityId = entity?.id ?? null
  const loadBreakdown = useCallback(async (runId: string) => {
    const data = await api.wallBreakdown(runId)
    if (!data?.wall_run) return
    setBreakdown(data)
    setWallRun(data.wall_run)
  }, [])

  useEffect(() => {
    let active = true
    setError(null)
    setWallRun(null)
    setBreakdown(null)
    api
      .day4Status()
      .then(async (status) => {
        if (!active) return
        setEnabled(status.wall_measurements_enabled)
        if (!status.wall_measurements_enabled) return
        if (wallRunId) {
          await loadBreakdown(wallRunId)
          return
        }
        if (!sourceEntityId) return
        const listed = await api.listWallRuns(sheet.id)
        if (!active) return
        const existing = listed.wall_runs.find((row) => row.source_entity_id === sourceEntityId) ?? null
        setWallRun(existing)
        if (existing) await loadBreakdown(existing.id)
      })
      .catch((cause: unknown) => {
        if (active) setError(cause instanceof Error ? cause.message : 'Wall measurement state could not be loaded.')
      })
    return () => {
      active = false
    }
  }, [sourceEntityId, wallRunId, sheet.id, loadBreakdown])

  if (enabled === false) return null
  if (enabled === null) return null

  const createAndConfirm = async () => {
    if (!entity) return
    setBusy('Creating wall run…')
    setError(null)
    try {
      const created = await api.createWallRun(sheet.id, {
        source_entity_id: entity.id,
        label: `Wall ${entity.reference}`,
        length_m: lengthM || null,
        height_m: heightM || null,
        confirmed: true,
        confirmed_by: 'QS',
      })
      setWallRun(created)
      await loadBreakdown(created.id)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The wall run could not be confirmed.')
    } finally {
      setBusy(null)
    }
  }

  const confirmExisting = async () => {
    if (!wallRun) return
    setBusy('Confirming wall run…')
    setError(null)
    try {
      await api.confirmWallRun(wallRun.id, { confirmed_by: 'QS' })
      await loadBreakdown(wallRun.id)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The wall run could not be confirmed.')
    } finally {
      setBusy(null)
    }
  }

  const host = async (opening: Entity) => {
    if (!wallRun) return
    setBusy(`Hosting ${opening.reference}…`)
    setError(null)
    try {
      await api.hostOpening(wallRun.id, { opening_entity_id: opening.id, affects_faces: ['a', 'b'] })
      await loadBreakdown(wallRun.id)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The opening could not be hosted.')
    } finally {
      setBusy(null)
    }
  }

  const hosted = new Set((breakdown?.host_openings ?? []).map((row) => row.occurrence_id))
  const openings = entities.filter(
    (row) => row.sheet_id === sheet.id && ['door', 'window', 'opening'].includes(row.category),
  )
  const draft = breakdown?.draft_measurement

  return (
    <div className="inspector-section" aria-label="Day 4 wall run">
      <div className="inspector-title">
        <Ruler size={12} style={{ display: 'inline', verticalAlign: -2, marginRight: 4 }} />
        Wall measurement (draft)
      </div>
      {!wallRun && entity ? (
        <>
          <label className="field">
            <span className="field-label">Confirmed length (m)</span>
            <input className="input" value={lengthM} onChange={(event) => setLengthM(event.target.value)} />
          </label>
          <label className="field">
            <span className="field-label">Confirmed height (m)</span>
            <input className="input" value={heightM} onChange={(event) => setHeightM(event.target.value)} />
          </label>
          <button type="button" className="btn btn-primary btn-sm" disabled={Boolean(busy)} onClick={() => void createAndConfirm()}>
            <Check size={12} /> Create &amp; confirm wall run
          </button>
        </>
      ) : null}
      {wallRun && wallRun.status !== 'confirmed' ? (
        <button type="button" className="btn btn-primary btn-sm" disabled={Boolean(busy)} onClick={() => void confirmExisting()}>
          <Check size={12} /> Confirm wall run
        </button>
      ) : null}
      {breakdown ? (
        <>
          <div className="entity-sub">
            {breakdown.wall_run.reference} · {breakdown.wall_run.status} · grid {breakdown.wall_run.grid_reference || 'none'}
          </div>
          <div className="entity-sub">
            {breakdown.faces.length} faces · {breakdown.opening_counts.total_distinct} distinct openings (
            {breakdown.opening_counts.doors} doors, {breakdown.opening_counts.windows} windows)
          </div>
          <div className="entity-sub">
            Draft gross per face: {draft?.gross_area_per_face_m2 ?? 'pending'} m² · deductions pending approval
          </div>
          {draft?.faces.map((face) => (
            <div key={face.face_id} className="entity-sub">
              Face {face.face_id.toUpperCase()}: gross {face.gross_area_m2 ?? 'pending'} m² · net{' '}
              {face.net_area_m2 ?? 'pending'} m² ({face.deductions.length} hosted)
            </div>
          ))}
          {breakdown.host_openings.some((host) => host.resolution_status === 'pending_split_resolution') ? (
            <div className="entity-sub" role="status">
              A hosted opening is split by a wall split point and needs its relationship resolved.
            </div>
          ) : null}
          {wallRun?.status === 'confirmed' ? <WallClassification wallRunId={wallRun.id} /> : null}
          <div className="entity-sub">Host openings</div>
          {openings.map((opening) => (
            <div key={opening.id} className="benchmark-actions">
              <span className="entity-sub">
                {opening.reference} ({opening.type_code})
              </span>
              <button
                type="button"
                className="btn btn-sm"
                disabled={Boolean(busy) || hosted.has(opening.id)}
                onClick={() => void host(opening)}
              >
                {hosted.has(opening.id) ? 'Hosted' : 'Host on wall'}
              </button>
            </div>
          ))}
        </>
      ) : null}
      {busy ? <div className="entity-sub">{busy}</div> : null}
      {error ? (
        <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
          {error}
        </div>
      ) : null}
    </div>
  )
}
