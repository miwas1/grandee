import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { RefreshCw, Scale, X } from 'lucide-react'

import { api } from '../api/client'
import type { ScheduleDiscrepancyPayload, SchedulePairPayload } from '../api/types'
import { ErrorBanner, Modal, Spinner, type ToastKind } from './ui'

const STATUS_LABEL: Record<string, string> = {
  open: 'Open',
  matched: 'Matched',
  unknown: 'Unknown',
  ambiguous: 'Ambiguous scope',
  resolved: 'Resolved (governing source)',
  no_plan: 'No plan occurrence',
  no_schedule: 'No schedule row',
}

function deltaLabel(row: ScheduleDiscrepancyPayload): string {
  if (row.delta === null || row.delta === undefined) return 'unknown'
  const value = row.delta
  return value > 0 ? `+${value}` : String(value)
}

export function ReconcilePanel({
  projectId,
  notify,
  onClose,
  onOpenSheet,
  onFocusBox,
  onAddMissingOccurrence,
}: {
  projectId: string
  notify: (message: string, kind?: ToastKind) => void
  onClose: () => void
  onOpenSheet: (sheetId: string) => void
  onFocusBox: (sheetId: string, box: number[]) => void
  onAddMissingOccurrence: (row: ScheduleDiscrepancyPayload) => void
}) {
  const pairsQuery = useQuery({
    queryKey: ['schedule-pairs', projectId],
    queryFn: () => api.listSchedulePairs(projectId),
    refetchOnWindowFocus: false,
  })
  const runsQuery = useQuery({
    queryKey: ['schedule-runs', projectId],
    queryFn: () => api.listProjectScheduleRuns(projectId),
    refetchOnWindowFocus: false,
  })
  const [selectedRunId, setSelectedRunId] = useState('')
  const [selectedPairId, setSelectedPairId] = useState<string | null>(null)
  const [selectedRowId, setSelectedRowId] = useState<string | null>(null)
  const [building, setBuilding] = useState('Block A')
  const [floorScope, setFloorScope] = useState('Ground Floor')
  const [revision, setRevision] = useState('A')
  const [note, setNote] = useState('')
  const [source, setSource] = useState<'plan' | 'schedule'>('plan')
  const [entityId, setEntityId] = useState('')
  const [tag, setTag] = useState('')
  const [qty, setQty] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const pairs = pairsQuery.data?.pairs ?? []
  // Default to the first pairing/row without copying server data into state.
  const pair = pairs.find((row) => row.id === selectedPairId) ?? pairs[0] ?? null
  const activePairId = pair?.id ?? null
  const rows = pair?.discrepancies ?? []
  const row = rows.find((item) => item.id === selectedRowId) ?? rows[0] ?? null
  const activeRowId = row?.id ?? null
  const scheduleRuns = useMemo(() => runsQuery.data?.runs ?? [], [runsQuery.data])
  useEffect(() => {
    if (!selectedRunId && scheduleRuns.length) {
      setSelectedRunId(scheduleRuns[0].run_id)
      setRevision(scheduleRuns[0].sheet_revision || 'A')
    }
  }, [scheduleRuns, selectedRunId])

  const runAction = async (label: string, action: () => Promise<SchedulePairPayload>) => {
    setBusy(true)
    setError(null)
    try {
      const updated = await action()
      setSelectedPairId(updated.id)
      setSelectedRowId(row?.id ?? null)
      await pairsQuery.refetch()
      notify(`${label} applied.`, 'info')
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : `${label} failed.`
      setError(message)
      notify(message, 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      title="Schedule reconciliation"
      description="Pair an extracted schedule with a plan scope (project, building, floors, revision) and resolve plan-vs-schedule count discrepancies. A schedule value alone never creates an occurrence."
      onClose={onClose}
      labelledBy="reconcile-title"
    >
      <div style={{ maxHeight: '70vh', overflowY: 'auto', paddingRight: 4 }}>
      {pairsQuery.isLoading ? <Spinner label="Loading pairings…" /> : null}
      {pairsQuery.isError ? (
        <ErrorBanner
          message={pairsQuery.error instanceof Error ? pairsQuery.error.message : 'Pairings could not be loaded.'}
          onRetry={() => void pairsQuery.refetch()}
        />
      ) : null}

      <div className="inspector-section" aria-label="Create pairing">
        <div className="inspector-title">Pair a schedule with the plan</div>
        <p className="grid-note">
          Choose one schedule extraction run (open Schedules on a sheet first), then an explicit building, floor
          scope (comma-separated) and sheet revision.
        </p>
        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
          <input className="input" style={{ width: 120 }} aria-label="Building" placeholder="Building" value={building} onChange={(event) => setBuilding(event.target.value)} />
          <input className="input" style={{ width: 160 }} aria-label="Floor scope" placeholder="Floors (comma-separated)" value={floorScope} onChange={(event) => setFloorScope(event.target.value)} />
          <input className="input" style={{ width: 70 }} aria-label="Sheet revision" placeholder="Rev" value={revision} onChange={(event) => setRevision(event.target.value)} />
        </div>
        {scheduleRuns.length ? (
          <label className="field">
            <span className="field-label">Schedule extraction</span>
            <select
              className="input"
              aria-label="Schedule extraction"
              value={selectedRunId}
              onChange={(event) => {
                setSelectedRunId(event.target.value)
                const chosen = scheduleRuns.find((runRow) => runRow.run_id === event.target.value)
                if (chosen?.sheet_revision) setRevision(chosen.sheet_revision)
              }}
            >
              {scheduleRuns.map((runRow) => (
                <option key={runRow.run_id} value={runRow.run_id}>
                  {runRow.sheet_reference} · rev {runRow.sheet_revision || '—'} · {runRow.rows} row(s) · {runRow.strategy}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <div className="entity-sub">No schedule extraction runs yet. Open Schedules on a sheet and extract first.</div>
        )}
        <button
          type="button"
          className="btn btn-sm btn-primary"
          disabled={busy || !selectedRunId}
          onClick={() =>
            void runAction('Pairing', () =>
              api.createSchedulePair(projectId, {
                schedule_run_id: selectedRunId,
                building,
                floor_scope: floorScope,
                sheet_revision: revision,
                confirmed: true,
                confirmed_by: 'QS',
              }),
            )
          }
        >
          <Scale size={12} /> Pair schedule
        </button>
      </div>

      {pairs.length ? (
        <div className="inspector-section" aria-label="Pairings">
          <div className="inspector-title">Pairings</div>
          {pairs.map((item) => (
            <div key={item.id} className="benchmark-actions" style={{ alignItems: 'flex-start' }}>
              <button
                type="button"
                className={`btn btn-sm${item.id === activePairId ? ' btn-primary' : ''}`}
                onClick={() => {
                  setSelectedPairId(item.id)
                  setSelectedRowId(null)
                }}
              >
                {item.building}
              </button>
              <span className="entity-sub">
                {item.floor_scope.join(', ')} · rev {item.sheet_revision} · {item.counts.discrepancies} mark(s) ·{' '}
                {item.counts.open ?? 0} open · {item.counts.unknown ?? 0} unknown · {item.counts.ambiguous ?? 0}{' '}
                ambiguous
                <button
                  type="button"
                  className="btn btn-sm"
                  style={{ marginLeft: 6 }}
                  disabled={busy}
                  onClick={() => void runAction('Reconcile', () => api.reconcileSchedulePair(item.id))}
                >
                  <RefreshCw size={11} /> Reconcile
                </button>
              </span>
            </div>
          ))}
        </div>
      ) : null}

      {rows.length ? (
        <div className="inspector-section" aria-label="Discrepancies">
          <div className="inspector-title">Discrepancies</div>
          {rows.map((item) => (
            <div key={item.id} className="benchmark-actions" style={{ alignItems: 'flex-start' }}>
              <button
                type="button"
                className={`btn btn-sm${item.id === activeRowId ? ' btn-primary' : ''}`}
                onClick={() => setSelectedRowId(item.id)}
              >
                {item.schedule_mark || item.mark_key}
              </button>
              <span className="entity-sub">
                plan {item.plan_count} · schedule {item.schedule_count ?? 'unknown'} · delta {deltaLabel(item)} ·{' '}
                {STATUS_LABEL[item.status] ?? item.status}
                {item.scope_overlap ? ' · typical-floor multiplier overlap' : ''}
                {item.stale ? ` · stale (${item.stale_reason.replaceAll('_', ' ')})` : ''}
              </span>
            </div>
          ))}
        </div>
      ) : null}

      {row ? (
        <div className="inspector-section" aria-label="Selected discrepancy">
          <div className="inspector-title">Mark {row.schedule_mark || row.mark_key}</div>
          <div className="entity-sub">
            Plan {row.plan_count} occurrence(s) · schedule {row.schedule_count ?? 'unknown'} · signed difference{' '}
            {deltaLabel(row)} · status {STATUS_LABEL[row.status] ?? row.status}
          </div>
          <div className="entity-sub">
            <strong>Plan sources</strong>
          </div>
          {row.plan_sources.length === 0 ? (
            <div className="entity-sub">No plan occurrence for this mark.</div>
          ) : (
            row.plan_sources.slice(0, 12).map((sourceRow) => (
              <div key={sourceRow.entity_id} className="benchmark-actions">
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    onOpenSheet(sourceRow.sheet_id)
                    if (sourceRow.highlight_box) onFocusBox(sourceRow.sheet_id, sourceRow.highlight_box)
                  }}
                >
                  {sourceRow.reference}
                </button>
                <span className="entity-sub">
                  {sourceRow.sheet_number} · {sourceRow.floor} · {sourceRow.verification}
                  {sourceRow.grid_reference ? ` · ${sourceRow.grid_reference}` : ''}
                </span>
              </div>
            ))
          )}
          <div className="entity-sub">
            <strong>Schedule sources</strong>
          </div>
          {row.schedule_sources.map((sourceRow) => (
            <div key={sourceRow.record_id} className="benchmark-actions">
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  onOpenSheet(pair?.sheet_id ?? '')
                  if (sourceRow.highlight_box) onFocusBox(pair?.sheet_id ?? '', sourceRow.highlight_box)
                }}
              >
                {sourceRow.original_mark}
              </button>
              <span className="entity-sub">
                row {sourceRow.row_index + 1} · qty {sourceRow.qty ?? 'blank'} ·{' '}
                {sourceRow.qty_explicit ? 'explicit' : 'not explicit'}
                {sourceRow.mark_collision ? ' · mark collision' : ''}
              </span>
            </div>
          ))}
          <div className="entity-sub">
            <strong>Resolution history</strong>
          </div>
          {row.events.length === 0 ? (
            <div className="entity-sub">No decisions yet.</div>
          ) : (
            row.events.map((event, index) => (
              <div key={index} className="entity-sub">
                {new Date(event.at).toLocaleString()} · {event.action.replaceAll('_', ' ')} by {event.by}
              </div>
            ))
          )}
          <label className="field">
            <span className="field-label">Decision note</span>
            <input className="input" value={note} onChange={(event) => setNote(event.target.value)} placeholder="Reason / governing source note" />
          </label>
          <label className="field">
            <span className="field-label">Occurrence</span>
            <select className="input" aria-label="Occurrence" value={entityId} onChange={(event) => setEntityId(event.target.value)}>
              <option value="">none</option>
              {row.plan_sources.map((sourceRow) => (
                <option key={sourceRow.entity_id} value={sourceRow.entity_id}>
                  {sourceRow.reference} · {sourceRow.sheet_number}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span className="field-label">New tag / qty</span>
            <div style={{ display: 'flex', gap: 4 }}>
              <input className="input" aria-label="New tag" placeholder="new tag" value={tag} onChange={(event) => setTag(event.target.value)} />
              <input className="input" aria-label="Schedule qty" placeholder="schedule qty" value={qty} onChange={(event) => setQty(event.target.value)} />
            </div>
          </label>
          <label className="field">
            <span className="field-label">Governing source</span>
            <select className="input" aria-label="Governing source" value={source} onChange={(event) => setSource(event.target.value as 'plan' | 'schedule')}>
              <option value="plan">plan</option>
              <option value="schedule">schedule</option>
            </select>
          </label>
          <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy || !row.plan_sources.length || !entityId || !tag}
              onClick={() =>
                void runAction('Mark change', () =>
                  api.resolveScheduleDiscrepancy(row.id, {
                    action: 'change_mark',
                    entity_id: entityId,
                    tag,
                    note,
                  }),
                )
              }
            >
              Change mark
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy || !entityId}
              onClick={() =>
                void runAction('Rejection', () =>
                  api.resolveScheduleDiscrepancy(row.id, {
                    action: 'reject_false_detection',
                    entity_id: entityId,
                    note,
                  }),
                )
              }
            >
              Reject false detection
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy || !row.schedule_sources.length || qty.trim() === ''}
              onClick={() =>
                void runAction('Transcription correction', () =>
                  api.resolveScheduleDiscrepancy(row.id, {
                    action: 'correct_transcription',
                    schedule_record_id: row.schedule_sources[0]?.record_id,
                    qty: qty.trim(),
                    note,
                  }),
                )
              }
            >
              Correct transcription
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy || !note}
              onClick={() =>
                void runAction('Governing source', () =>
                  api.resolveScheduleDiscrepancy(row.id, {
                    action: 'governing_source',
                    source,
                    note,
                  }),
                )
              }
            >
              Document governing source
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy}
              onClick={() => void runAction('Open issue note', () => api.resolveScheduleDiscrepancy(row.id, { action: 'leave_open', note }))}
            >
              Leave open
            </button>
            <button type="button" className="btn btn-sm" disabled={busy} onClick={() => onAddMissingOccurrence(row)}>
              Add missing occurrence on plan
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy}
              onClick={() =>
                void runAction('Missing occurrence request', () =>
                  api.resolveScheduleDiscrepancy(row.id, { action: 'add_missing_occurrence', note }),
                )
              }
              title="A schedule value alone cannot create an occurrence; use the button to open the plan"
            >
              Try add from schedule
            </button>
          </div>
        </div>
      ) : null}

      {error ? (
        <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
          {error}
        </div>
      ) : null}
      {busy ? <div className="entity-sub">Working…</div> : null}
      </div>
      <div className="modal-actions" style={{ display: 'flex', justifyContent: 'flex-end' }}>
        <button type="button" className="btn btn-sm" onClick={onClose}>
          <X size={12} /> Close
        </button>
      </div>
    </Modal>
  )
}
