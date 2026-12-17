import { useMemo, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  Grid3x3,
  History,
  MapPin,
  MoveRight,
  RotateCcw,
  Scissors,
} from 'lucide-react'

import { useItemBreakdown } from '../api/queries'
import type { BOQItem, BreakdownOccurrence } from '../api/types'
import type { TakeoffWorkspace } from '../hooks/useTakeoffWorkspace'
import { formatAmount, formatQuantity } from '../lib/coordinates'
import {
  assignmentLabel,
  confirmedAttributesText,
  descriptionContext,
  flagLabel,
  flagTitle,
  gridLocationSheet,
  titleCase,
} from '../lib/takeoff'
import { EvidenceList } from './CorrectionBar'
import {
  ConfirmDialog,
  EmptyState,
  ErrorBanner,
  Spinner,
  VerificationBadge,
} from './ui'

interface ItemBreakdownProps {
  item: BOQItem
  allItems: BOQItem[]
  takeoff: TakeoffWorkspace
  selectedEntityId: string | null
  onOpenOccurrence: (occ: BreakdownOccurrence) => void
  onOpenSheet: (sheetId: string) => void
  onHighlightAxes: (axisIds: string[], sheetId: string | null) => void
  onSelectItem: (itemId: string) => void
}

function signedQuantity(value: string): string {
  const number = Number(value)
  if (!Number.isFinite(number) || number === 0) return '0'
  return `${number > 0 ? '+' : ''}${formatQuantity(value)}`
}

function confidenceLabel(confidence: number | null): string {
  if (confidence === null || confidence === undefined) return '—'
  return confidence <= 1 ? confidence.toFixed(2) : String(confidence)
}

/**
 * Expanded bill row: every occurrence behind the quantity, rejected
 * candidates, per drawing / floor / grid breakdown, adjustments, and the
 * split / move actions driven by occurrence selection.
 */
export function ItemBreakdown({
  item,
  allItems,
  takeoff,
  selectedEntityId,
  onOpenOccurrence,
  onOpenSheet,
  onHighlightAxes,
  onSelectItem,
}: ItemBreakdownProps) {
  const query = useItemBreakdown(item.id)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set())
  const [targetId, setTargetId] = useState('')
  const [splitDescription, setSplitDescription] = useState('')
  const [pending, setPending] = useState<{ kind: 'move' | 'split' } | null>(null)

  const data = query.data
  const targets = useMemo(
    () => allItems.filter((row) => row.id !== item.id),
    [allItems, item.id],
  )

  if (query.isLoading && !data) {
    return (
      <div className="breakdown" aria-label={`Breakdown for ${item.code || 'bill row'}`}>
        <div className="breakdown-loading">
          <Spinner label="Loading breakdown…" />
        </div>
      </div>
    )
  }
  if (query.error && !data) {
    return (
      <div className="breakdown" aria-label={`Breakdown for ${item.code || 'bill row'}`}>
        <ErrorBanner
          message={query.error instanceof Error ? query.error.message : 'The breakdown could not be loaded.'}
          onRetry={() => void query.refetch()}
        />
      </div>
    )
  }
  if (!data) return null

  const overrideQuantity = (data.override_quantity ?? null) as string | null
  const target = targets.find((row) => row.id === targetId) ?? null
  const selectedOccurrences = data.occurrences.filter((row) => selectedIds.has(row.id))
  const selectedList = selectedOccurrences.map((row) => row.id)
  const selectedEntity =
    [...data.occurrences, ...data.rejected_candidates].find((row) => row.id === selectedEntityId) ?? null
  const excludedRows = data.by_drawing.filter((row) => !row.counts_toward_quantities)

  const toggle = (id: string) => {
    setSelectedIds((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const clearSelection = () => {
    setSelectedIds(new Set())
    setSplitDescription('')
  }

  const confirmPending = async () => {
    if (!pending) return
    const ids = selectedList
    try {
      if (pending.kind === 'move') {
        if (!targetId || !target) return
        await takeoff.reassignEntities(targetId, ids)
      } else {
        const result = await takeoff.splitItem(item.id, ids, splitDescription.trim() || undefined)
        clearSelection()
        setPending(null)
        onSelectItem(result.new_item_id)
        return
      }
      clearSelection()
    } finally {
      setPending(null)
    }
  }

  return (
    <div className="breakdown" aria-label={`Breakdown for ${data.code || 'bill row'}`}>
      <div className="breakdown-head">
        <div className="breakdown-title">
          <strong>Breakdown</strong>
          <span className="breakdown-origin">
            {descriptionContext(data.origin, data.description_source)}
          </span>
          {data.group_key ? (
            <span className="breakdown-group" title="Grouping signature used by bill generation">
              {data.group_key}
            </span>
          ) : null}
        </div>
        {data.flags.length > 0 ? (
          <div className="row-flags">
            {data.flags.map((flag) => (
              <span key={flag} className="flag-chip" title={flagTitle(flag)}>
                <AlertTriangle size={9} /> {flagLabel(flag)}
              </span>
            ))}
          </div>
        ) : null}
      </div>

      <div className="breakdown-stats">
        <div className="breakdown-stat">
          <div className="readout-label">Confirmed</div>
          <div className="readout-value">{formatQuantity(data.confirmed_quantity)}</div>
        </div>
        <div className="breakdown-stat">
          <div className="readout-label">Pending</div>
          <div className="readout-value">{formatQuantity(data.pending_quantity)}</div>
        </div>
        <div className="breakdown-stat">
          <div className="readout-label">Adjustment</div>
          <div className="readout-value">{signedQuantity(data.quantity_adjustment)}</div>
        </div>
        {overrideQuantity !== null ? (
          <div className="breakdown-stat overridden">
            <div className="readout-label">Override</div>
            <div className="readout-value">{formatQuantity(overrideQuantity)}</div>
          </div>
        ) : null}
        <div className="breakdown-stat effective">
          <div className="readout-label">Effective ({data.unit})</div>
          <div className="readout-value">{formatQuantity(data.effective_quantity)}</div>
        </div>
        <div className="breakdown-stat">
          <div className="readout-label">Rate / amount</div>
          <div className="readout-value">
            {data.rate ?? '—'} / {formatAmount(data.amount)}
          </div>
        </div>
      </div>

      {data.excluded.length > 0 || excludedRows.length > 0 ? (
        <div className="excluded-note" role="note">
          <AlertTriangle size={11} />
          <span>
            {data.excluded.length} occurrence{data.excluded.length === 1 ? '' : 's'} sit on sheet
            {excludedRows.length === 1 ? '' : 's'} excluded from quantities
            {excludedRows.length ? ` (${excludedRows.map((row) => row.sheet_label).join(', ')})` : ''}. They stay
            linked as evidence but do not count.
          </span>
        </div>
      ) : null}

      <section className="breakdown-section" aria-label="Occurrences">
        <div className="breakdown-section-head">
          <span className="breakdown-section-title">Occurrences ({data.occurrences.length})</span>
          <span className="breakdown-section-sub">
            {data.linked_count} linked · {data.rejected_count} rejected candidate
            {data.rejected_count === 1 ? '' : 's'}
          </span>
        </div>

        {data.occurrences.length === 0 ? (
          <div className="empty-note">
            No counting occurrences are linked to this row. Place or link an occurrence, or add an adjustment.
          </div>
        ) : (
          <>
            {selectedList.length > 0 ? (
              <div className="breakdown-actions" role="group" aria-label="Selected occurrences">
                <span className="breakdown-selected-count">
                  <strong>{selectedList.length}</strong> selected
                </span>
                <select
                  className="select"
                  aria-label="Move selected occurrences to bill row"
                  value={targetId}
                  onChange={(event) => setTargetId(event.target.value)}
                >
                  <option value="">Move to row…</option>
                  {targets.map((row) => (
                    <option key={row.id} value={row.id}>
                      {row.code} · {row.description || 'Untitled row'}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={!targetId || takeoff.busy}
                  onClick={() => setPending({ kind: 'move' })}
                >
                  <MoveRight size={11} /> Move
                </button>
                <input
                  className="input breakdown-split-input"
                  aria-label="Description for the new split row (optional)"
                  placeholder="New row description (optional)"
                  maxLength={500}
                  value={splitDescription}
                  onChange={(event) => setSplitDescription(event.target.value)}
                />
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={takeoff.busy}
                  onClick={() => setPending({ kind: 'split' })}
                >
                  <Scissors size={11} /> Split to new row
                </button>
                <button type="button" className="btn btn-sm" onClick={clearSelection}>
                  Clear
                </button>
              </div>
            ) : null}

            <div className="breakdown-table-wrap">
              <table className="breakdown-table">
                <thead>
                  <tr>
                    <th scope="col" className="occ-check">
                      <span className="sr-only">Select</span>
                    </th>
                    <th scope="col">Occurrence</th>
                    <th scope="col">Type</th>
                    <th scope="col">Sheet / drawing</th>
                    <th scope="col">Floor</th>
                    <th scope="col">Grid</th>
                    <th scope="col">Status</th>
                    <th scope="col">Source</th>
                    <th scope="col">Placed</th>
                  </tr>
                </thead>
                <tbody>
                  {data.occurrences.map((occ) => {
                    const selected = occ.id === selectedEntityId
                    return (
                      <tr
                        key={occ.id}
                        className={`breakdown-occ${selected ? ' selected' : ''}${occ.excluded ? ' excluded' : ''}`}
                        onClick={() => onOpenOccurrence(occ)}
                      >
                        <td className="occ-check" onClick={(event) => event.stopPropagation()}>
                          <input
                            type="checkbox"
                            aria-label={`Select occurrence ${occ.reference || occ.label} for split or move`}
                            checked={selectedIds.has(occ.id)}
                            onChange={() => toggle(occ.id)}
                          />
                        </td>
                        <td>
                          <button
                            type="button"
                            className="ref-link"
                            onClick={(event) => {
                              event.stopPropagation()
                              onOpenOccurrence(occ)
                            }}
                            title={`Open ${occ.reference} on ${occ.sheet}`}
                          >
                            {occ.tag || occ.reference || occ.label}
                          </button>
                          <span className="occ-ref">{occ.reference}</span>
                        </td>
                        <td title={occ.type_name}>
                          <span className={`badge ${occ.category === 'door' ? 'badge-door' : occ.category === 'window' ? 'badge-window' : 'badge-type'}`}>
                            {occ.type_code}
                          </span>
                          {occ.subtype ? <span className="occ-subtype">{occ.subtype}</span> : null}
                        </td>
                        <td title={`${occ.drawing} · page ${occ.page}`}>
                          {occ.sheet}
                          {occ.revision ? <span className="occ-subtype"> rev {occ.revision}</span> : null}
                        </td>
                        <td>{occ.floor || '—'}</td>
                        <td>
                          {occ.grid_reference ? (
                            <button
                              type="button"
                              className="ref-link"
                              title={`Highlight grid axes for ${occ.grid_reference_full || occ.grid_reference}`}
                              onClick={(event) => {
                                event.stopPropagation()
                                onHighlightAxes(occ.grid_axis_ids, occ.sheet_id)
                              }}
                            >
                              <Grid3x3 size={10} /> {occ.grid_reference}
                            </button>
                          ) : (
                            <span className="occ-subtype">No grid reference</span>
                          )}
                        </td>
                        <td>
                          <VerificationBadge state={occ.verification === 'verified' ? 'verified' : 'unverified'} />
                        </td>
                        <td title={`Confidence ${confidenceLabel(occ.confidence)}`}>
                          {titleCase(occ.source)}
                          {occ.confidence !== null ? (
                            <span className="occ-subtype"> {confidenceLabel(occ.confidence)}</span>
                          ) : null}
                        </td>
                        <td>
                          <span className="badge badge-type" title="How the occurrence was placed on this bill row">
                            {assignmentLabel(occ.boq_assignment)}
                          </span>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </>
        )}

        {selectedEntity ? (
          <div className="breakdown-evidence" aria-label="Selected occurrence evidence">
            <div className="breakdown-section-head">
              <span className="breakdown-section-title">
                Evidence · {selectedEntity.reference}
                <span className="occ-subtype"> {selectedEntity.type_name}</span>
              </span>
              <span className="breakdown-section-sub">
                {selectedEntity.category} · {selectedEntity.subtype || 'no subtype'} ·{' '}
                {confirmedAttributesText(selectedEntity.attributes) || 'no confirmed attributes'}
              </span>
            </div>
            <EvidenceList evidence={selectedEntity.evidence} />
            {selectedEntity.x !== null && selectedEntity.y !== null ? (
              <div className="entity-sub" style={{ marginTop: 5 }}>
                <MapPin size={10} style={{ display: 'inline', verticalAlign: -1 }} /> x{' '}
                {selectedEntity.x.toFixed(4)} · y {selectedEntity.y.toFixed(4)}
                {selectedEntity.bbox.length === 4
                  ? ` · bbox [${selectedEntity.bbox.map((value) => value.toFixed(4)).join(', ')}]`
                  : ''}
              </div>
            ) : null}
          </div>
        ) : null}
      </section>

      {data.rejected_candidates.length > 0 ? (
        <section className="breakdown-section rejected-section" aria-label="Rejected candidates">
          <div className="breakdown-section-head">
            <span className="breakdown-section-title">
              Rejected candidates ({data.rejected_candidates.length})
            </span>
            <span className="breakdown-section-sub">Kept as evidence; they never count</span>
          </div>
          <div className="breakdown-table-wrap">
            <table className="breakdown-table">
              <thead>
                <tr>
                  <th scope="col">Occurrence</th>
                  <th scope="col">Sheet</th>
                  <th scope="col">Reason</th>
                  <th scope="col">Action</th>
                </tr>
              </thead>
              <tbody>
                {data.rejected_candidates.map((occ) => (
                  <tr
                    key={occ.id}
                    className={`breakdown-occ rejected${occ.id === selectedEntityId ? ' selected' : ''}`}
                    onClick={() => onOpenOccurrence(occ)}
                  >
                    <td>
                      <button
                        type="button"
                        className="ref-link"
                        onClick={(event) => {
                          event.stopPropagation()
                          onOpenOccurrence(occ)
                        }}
                      >
                        {occ.reference || occ.label}
                      </button>
                      <span className="occ-ref"> {occ.type_code}</span>
                    </td>
                    <td>
                      {occ.sheet}
                      {occ.floor ? ` · ${occ.floor}` : ''}
                    </td>
                    <td title={occ.rejection_reason}>{occ.rejection_reason || 'No reason recorded'}</td>
                    <td onClick={(event) => event.stopPropagation()}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={takeoff.busy}
                        onClick={() => void takeoff.restoreEntity(occ.id).catch(() => undefined)}
                      >
                        <RotateCcw size={11} /> Restore
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}

      <div className="breakdown-columns">
        <section className="breakdown-section" aria-label="By drawing">
          <div className="breakdown-section-head">
            <span className="breakdown-section-title">By drawing</span>
          </div>
          {data.by_drawing.length === 0 ? (
            <div className="empty-note">No drawings contribute yet.</div>
          ) : (
            <div className="breakdown-table-wrap">
              <table className="breakdown-table compact">
                <thead>
                  <tr>
                    <th scope="col">Drawing / sheet</th>
                    <th scope="col">Floor</th>
                    <th scope="col" className="num">
                      Conf.
                    </th>
                    <th scope="col" className="num">
                      Pend.
                    </th>
                    <th scope="col" className="num">
                      Total
                    </th>
                    <th scope="col">
                      <span className="sr-only">Open</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {data.by_drawing.map((row) => (
                    <tr key={row.sheet_id}>
                      <td title={`${row.drawing} · ${row.sheet_title || row.sheet_label}`}>
                        {row.drawing}
                        <span className="occ-subtype"> · {row.sheet_label}</span>
                        {!row.counts_toward_quantities ? (
                          <span className="badge badge-stale" style={{ marginLeft: 4 }}>
                            Excluded
                          </span>
                        ) : null}
                      </td>
                      <td>{row.floor || '—'}</td>
                      <td className="num">{row.confirmed}</td>
                      <td className="num">{row.pending}</td>
                      <td className="num">{row.total}</td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-sm"
                          aria-label={`Open ${row.sheet_label} on the drawing`}
                          title={`Open ${row.sheet_label}`}
                          onClick={() => onOpenSheet(row.sheet_id)}
                        >
                          <ExternalLink size={11} /> Open
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="breakdown-section" aria-label="By floor">
          <div className="breakdown-section-head">
            <span className="breakdown-section-title">By floor</span>
          </div>
          {data.by_floor.length === 0 ? (
            <div className="empty-note">No floors recorded.</div>
          ) : (
            <div className="breakdown-table-wrap">
              <table className="breakdown-table compact">
                <thead>
                  <tr>
                    <th scope="col">Floor</th>
                    <th scope="col" className="num">
                      Conf.
                    </th>
                    <th scope="col" className="num">
                      Pend.
                    </th>
                    <th scope="col" className="num">
                      Total
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {data.by_floor.map((row) => (
                    <tr key={row.floor}>
                      <td>{row.floor}</td>
                      <td className="num">{row.confirmed}</td>
                      <td className="num">{row.pending}</td>
                      <td className="num">{row.total}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="breakdown-section" aria-label="Grid locations">
          <div className="breakdown-section-head">
            <span className="breakdown-section-title">Grid locations</span>
            <span className="breakdown-section-sub">Click to highlight axes</span>
          </div>
          {data.grid_locations.length === 0 ? (
            <div className="empty-note">No grid references recorded for these occurrences.</div>
          ) : (
            <div className="grid-location-list">
              {data.grid_locations.map((row) => (
                <button
                  key={row.text}
                  type="button"
                  className="grid-location-btn"
                  title={`Highlight axes for ${row.text} · ${row.confirmed} confirmed, ${row.pending} pending`}
                  disabled={row.axis_ids.length === 0}
                  onClick={() =>
                    onHighlightAxes(row.axis_ids, gridLocationSheet(data, row.text))
                  }
                >
                  <Grid3x3 size={11} />
                  <span className="grid-location-text">{row.text}</span>
                  <span className="grid-location-count">
                    {row.count}
                    {row.pending > 0 ? ` · ${row.pending} pending` : ''}
                  </span>
                </button>
              ))}
            </div>
          )}
        </section>
      </div>

      {data.adjustments.length > 0 ? (
        <section className="breakdown-section" aria-label="Adjustment history">
          <div className="breakdown-section-head">
            <span className="breakdown-section-title">
              <History size={10} style={{ display: 'inline', verticalAlign: -1 }} /> Adjustments
            </span>
          </div>
          <div className="adjustment-list">
            {data.adjustments.map((adjustment) => (
              <div key={adjustment.id} className="adjustment-row">
                <span className="badge badge-type">{adjustment.kind}</span>
                <span>
                  {adjustment.previous_value ?? '—'} → {adjustment.new_value ?? '—'}
                </span>
                <span className="occ-subtype">{adjustment.reason || 'No reason recorded'}</span>
                <span className="occ-subtype" style={{ marginLeft: 'auto' }}>
                  {new Date(adjustment.created_at).toLocaleString('en-GB')}
                </span>
              </div>
            ))}
          </div>
        </section>
      ) : null}

      {data.occurrences.length === 0 && data.rejected_candidates.length === 0 ? (
        <EmptyState
          icon={<CheckCircle2 size={17} />}
          title="Nothing linked yet"
          description="Link an occurrence from the drawing inspector, place a new marker, or move occurrences here from another row."
        />
      ) : null}

      {pending?.kind === 'move' ? (
        <ConfirmDialog
          title="Move occurrences to another row?"
          description={`${selectedOccurrences.length} occurrence${selectedOccurrences.length === 1 ? '' : 's'} will move from ${item.code || 'this row'} to ${target?.code ?? 'the target row'} ${target?.description || ''}. Both rows will need re-verification.`}
          confirmLabel="Move occurrences"
          busy={takeoff.busy}
          onCancel={() => setPending(null)}
          onConfirm={() => void confirmPending().catch(() => undefined)}
        />
      ) : null}

      {pending?.kind === 'split' ? (
        <ConfirmDialog
          title="Split occurrences into a new row?"
          description={`${selectedOccurrences.length} occurrence${selectedOccurrences.length === 1 ? '' : 's'} will move from ${item.code || 'this row'} into a new row in the same section${
            splitDescription.trim() ? `: “${splitDescription.trim()}”` : ' (description copied with “ (split)”)'
          }. Both rows will need re-verification.`}
          confirmLabel="Split row"
          busy={takeoff.busy}
          onCancel={() => setPending(null)}
          onConfirm={() => void confirmPending().catch(() => undefined)}
        />
      ) : null}
    </div>
  )
}
