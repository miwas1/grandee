import { useCallback, useEffect, useState } from 'react'
import { Check, GitBranch, Ruler, X } from 'lucide-react'

import { api } from '../api/client'
import type { Entity, JunctionPayload, Sheet, WallRunPayload } from '../api/types'
import { Day4WallPanel } from './Day4WallPanel'

const JUNCTION_LABELS: Record<string, string> = {
  l_corner: 'L corner',
  t_junction: 'T junction',
  x_crossing: 'X crossing',
  collinear: 'collinear joint',
}

/**
 * Day 6 (D1, D16): every wall run on the sheet — traced or accepted from a
 * wall suggestion — can be opened, classified (material, thickness, faces),
 * given hosted openings, and its junctions reviewed through the existing
 * confirmation endpoints. Unconfirmed junctions block the corner/T/X
 * adjustment of the walls that meet there.
 */
export function WallRunsSection({
  sheet,
  entities,
  focusWallRunId = null,
}: {
  sheet: Sheet
  entities: Entity[]
  /** A wall run just accepted from a suggestion: reload and open it. */
  focusWallRunId?: string | null
}) {
  const [runs, setRuns] = useState<WallRunPayload[] | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [junctions, setJunctions] = useState<JunctionPayload[]>([])
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [listed, joints] = await Promise.all([api.listWallRuns(sheet.id), Promise.resolve().then(() => api.listJunctions(sheet.id)).catch(() => ({ junctions: [] as JunctionPayload[] }))])
      setRuns(listed?.wall_runs ?? [])
      setJunctions(joints?.junctions ?? [])
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Wall runs could not be loaded.')
      setRuns([])
    }
  }, [sheet.id])

  useEffect(() => {
    setSelectedId(focusWallRunId)
    void load()
  }, [load, focusWallRunId])

  const reference = (wallId: string) => runs?.find((row) => row.id === wallId)?.reference ?? wallId.slice(0, 8)

  const detect = async () => {
    setBusy('Detecting junctions…')
    setError(null)
    try {
      const result = await api.detectJunctions(sheet.id)
      setJunctions(result.junctions)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Junctions could not be detected.')
    } finally {
      setBusy(null)
    }
  }

  const review = async (junction: JunctionPayload, status: 'confirmed' | 'rejected', throughWallId?: string) => {
    setBusy(`${status === 'confirmed' ? 'Confirming' : 'Rejecting'} junction…`)
    setError(null)
    try {
      await api.reviewJunction(junction.id, { status, by: 'QS', ...(throughWallId ? { through_wall_id: throughWallId } : {}) })
      await load()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The junction could not be reviewed.')
    } finally {
      setBusy(null)
    }
  }

  if (runs === null) return <div className="inspector-section entity-sub">Loading wall runs…</div>

  return (
    <div className="inspector-section" aria-label="Wall runs on this sheet">
      <div className="inspector-title">
        <Ruler size={12} style={{ display: 'inline', verticalAlign: -2, marginRight: 4 }} />
        Wall runs on this sheet ({runs.length})
      </div>
      {runs.length === 0 ? (
        <div className="entity-sub">No wall runs yet. Accept a suggestion or trace a wall with the Wall tool.</div>
      ) : null}
      <ul className="wall-run-list">
        {runs.map((run) => (
          <li key={run.id}>
            <button
              type="button"
              className={`link-btn${selectedId === run.id ? ' active' : ''}`}
              aria-pressed={selectedId === run.id}
              onClick={() => setSelectedId(selectedId === run.id ? null : run.id)}
            >
              {run.reference}
            </button>{' '}
            <span className="entity-sub">
              {run.status} · {run.length_m ?? '—'} × {run.height_m ?? '—'} m{run.source_entity_id ? ' · traced' : ' · from suggestion'}
              {run.sheet_revision_changed ? ` · sheet revision changed (${run.sheet_revision || 'blank'} → ${run.current_sheet_revision || 'blank'}): re-check` : ''}
            </span>
          </li>
        ))}
      </ul>
      {selectedId ? <Day4WallPanel key={selectedId} wallRunId={selectedId} sheet={sheet} entities={entities} /> : null}

      <div className="inspector-title" style={{ marginTop: 10 }}>
        <GitBranch size={12} style={{ display: 'inline', verticalAlign: -2, marginRight: 4 }} />
        Junctions ({junctions.length})
      </div>
      <div className="entity-sub">
        Proposed junctions are not used: corner, T and X overlaps stay unadjusted (and flagged on the measurement) until confirmed.
      </div>
      <button type="button" className="btn btn-sm" disabled={Boolean(busy) || runs.length < 2} onClick={() => void detect()}>
        Detect junctions
      </button>
      <ul className="wall-run-list">
        {junctions.map((junction) => (
          <li key={junction.id}>
            <span className={`badge ${junction.status === 'confirmed' ? 'badge-verified' : junction.status === 'rejected' ? 'badge-stale' : 'badge-type'}`}>
              {junction.status}
            </span>{' '}
            {JUNCTION_LABELS[junction.kind] ?? junction.kind} · {junction.members.map((member) => reference(member.wall_id)).join(' + ')}
            {junction.through_wall_id ? ` · through ${reference(junction.through_wall_id)}` : ''}
            <span className="benchmark-actions">
              {junction.kind === 't_junction' && junction.status !== 'confirmed'
                ? junction.members.map((member) => (
                    <button
                      key={member.wall_id}
                      type="button"
                      className="btn btn-sm"
                      disabled={Boolean(busy)}
                      onClick={() => void review(junction, 'confirmed', member.wall_id)}
                      aria-label={`Confirm junction with ${reference(member.wall_id)} running through`}
                    >
                      <Check size={11} /> {reference(member.wall_id)} runs through
                    </button>
                  ))
                : null}
              {junction.kind !== 't_junction' && junction.status !== 'confirmed' ? (
                <button type="button" className="btn btn-sm" disabled={Boolean(busy)} onClick={() => void review(junction, 'confirmed')}>
                  <Check size={11} /> Confirm junction
                </button>
              ) : null}
              {junction.status !== 'rejected' ? (
                <button type="button" className="btn btn-sm" disabled={Boolean(busy)} onClick={() => void review(junction, 'rejected')}>
                  <X size={11} /> Reject
                </button>
              ) : null}
            </span>
          </li>
        ))}
      </ul>
      {busy ? <div className="entity-sub" role="status">{busy}</div> : null}
      {error ? (
        <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
          {error}
        </div>
      ) : null}
    </div>
  )
}
