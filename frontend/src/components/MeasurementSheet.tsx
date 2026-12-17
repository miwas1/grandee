import { Fragment, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, Crosshair, Eye, RotateCcw, X } from 'lucide-react'

import { api } from '../api/client'
import type {
  BOQItem,
  ChangePreview,
  MeasureHighlight,
  Measurement,
  MeasurementAdjustmentRow,
  MeasurementInputRow,
} from '../api/types'
import { deltaText, displayUnit, formatMeasure, isPreview, measurementKey, REVIEW_STATUS_LABELS, reviewTone, sheetColumns } from '../lib/measure'
import { ErrorBanner, Spinner, type ToastKind } from './ui'

interface Props {
  item: BOQItem
  projectId: string
  notify: (message: string, kind?: ToastKind) => void
  onHighlight: (highlight: MeasureHighlight | null) => void
}

export function MeasurementSheet({ item, projectId, notify, onHighlight }: Props) {
  const queryClient = useQueryClient()
  const query = useQuery({ queryKey: measurementKey(item.id), queryFn: () => api.itemMeasurements(item.id) })
  const [openId, setOpenId] = useState<string | null>(null)

  const refresh = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['item-measurements'] }),
      queryClient.invalidateQueries({ queryKey: ['boq', projectId] }),
      queryClient.invalidateQueries({ queryKey: ['review-panel', projectId] }),
      queryClient.invalidateQueries({ queryKey: ['contributions'] }),
    ])
  }

  if (query.isLoading) {
    return (
      <div className="measure-sheet" aria-busy="true">
        <Spinner label="Loading measurement breakdown…" />
      </div>
    )
  }
  if (query.isError || !query.data) {
    return (
      <div className="measure-sheet">
        <ErrorBanner message={query.error instanceof Error ? query.error.message : 'Measurements could not be loaded.'} onRetry={() => void query.refetch()} />
      </div>
    )
  }
  const measurements = query.data.measurements
  return (
    <div className="measure-sheet" role="region" aria-label={`Measurement breakdown for ${item.code || item.description}`}>
      <div className="measure-formula">{query.data.formula}</div>
      {measurements.length === 0 ? (
        <div className="measure-empty">No measurement contributes to this row yet. Generate the bill from confirmed walls and rooms, or attach measurements.</div>
      ) : null}
      <table className="measure-table">
        <thead>
          <tr>
            <th scope="col">Drawing</th>
            <th scope="col">Grid</th>
            <th scope="col">Entity</th>
            <th scope="col">Description</th>
            <th scope="col" className="num">No.</th>
            <th scope="col" className="num">Length</th>
            <th scope="col" className="num">Width</th>
            <th scope="col" className="num">Height</th>
            <th scope="col" className="num">Gross</th>
            <th scope="col" className="num">Deduct</th>
            <th scope="col" className="num">Add</th>
            <th scope="col" className="num">Net</th>
            <th scope="col">Unit</th>
            <th scope="col">Status</th>
          </tr>
        </thead>
        <tbody>
          {measurements.map((measurement) => {
            const cols = sheetColumns(measurement)
            const open = openId === measurement.id
            return (
              <Fragment key={measurement.id}>
                <tr
                  className={`measure-row${open ? ' open' : ''}`}
                  tabIndex={0}
                  aria-expanded={open}
                  onClick={() => setOpenId(open ? null : measurement.id)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' || event.key === ' ') {
                      event.preventDefault()
                      setOpenId(open ? null : measurement.id)
                    } else if (event.key === 'Escape') {
                      setOpenId(null)
                    }
                  }}
                >
                  <td title={measurement.drawing_revision ? `Revision ${measurement.drawing_revision}` : undefined}>{measurement.drawing_reference || '—'}</td>
                  <td>{measurement.grid_reference || '—'}</td>
                  <td>
                    <button
                      type="button"
                      className="link-btn"
                      onClick={(event) => {
                        event.stopPropagation()
                        const input = measurement.inputs?.find((row) => row.highlight)
                        onHighlight(input?.highlight ? { ...input.highlight, label: measurement.reference } : null)
                      }}
                      aria-label={`Show ${measurement.reference} on the drawing`}
                    >
                      <Crosshair size={11} /> {measurement.wall?.reference ?? measurement.reference}
                    </button>
                  </td>
                  <td>{measurement.label}</td>
                  <td className="num">{cols.number}</td>
                  <td className="num">{formatMeasure(cols.length)}</td>
                  <td className="num">{cols.width ? formatMeasure(cols.width) : '—'}</td>
                  <td className="num">{formatMeasure(cols.height)}</td>
                  <td className="num">{formatMeasure(measurement.gross)}</td>
                  <td className="num">{formatMeasure(measurement.deductions)}</td>
                  <td className="num">{formatMeasure(measurement.additions)}</td>
                  <td className="num strong">{formatMeasure(measurement.net)}</td>
                  <td>{displayUnit(measurement.unit)}</td>
                  <td>
                    <span className={`status-pill tone-${reviewTone(measurement.status)}`}>{REVIEW_STATUS_LABELS[measurement.status] ?? measurement.status}</span>
                  </td>
                </tr>
                {open ? (
                  <tr className="measure-detail-row">
                    <td colSpan={14}>
                      <MeasurementDetail
                        measurement={measurement}
                        notify={notify}
                        onChanged={refresh}
                        onHighlight={onHighlight}
                      />
                    </td>
                  </tr>
                ) : null}
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function PreviewCard({ preview, onApply, onCancel, busy }: { preview: ChangePreview; onApply: () => void; onCancel: () => void; busy: boolean }) {
  return (
    <div className="preview-card" role="dialog" aria-label="Preview of affected quantities">
      <strong>Preview — nothing saved yet</strong>
      {preview.items.length === 0 && preview.measurements.length === 0 ? <div>No quantity changes.</div> : null}
      {preview.measurements.length ? (
        <ul>
          {preview.measurements.map((row) => (
            <li key={row.id}>
              {row.label}: net {String(row.before?.net ?? 'pending')} → {String(row.after?.net ?? 'pending')} ({String(row.after?.status ?? '')})
            </li>
          ))}
        </ul>
      ) : null}
      {preview.items.length ? (
        <ul>
          {preview.items.map((row) => (
            <li key={row.id}>
              Bill {row.code || row.description}: quantity {row.quantity_before ?? '—'} → {row.quantity_after} ({deltaText(row.quantity_before, row.quantity_after)}), amount{' '}
              {row.amount_before ?? '—'} → {row.amount_after ?? '—'}
            </li>
          ))}
        </ul>
      ) : null}
      <div>
        Project total {preview.total_before} → {preview.total_after}
      </div>
      <div className="preview-actions">
        <button type="button" className="btn btn-sm" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
        <button type="button" className="btn btn-sm btn-primary" onClick={onApply} disabled={busy}>
          Apply change
        </button>
      </div>
    </div>
  )
}

function MeasurementDetail({
  measurement,
  notify,
  onChanged,
  onHighlight,
}: {
  measurement: Measurement
  notify: (message: string, kind?: ToastKind) => void
  onChanged: () => Promise<void>
  onHighlight: (highlight: MeasureHighlight | null) => void
}) {
  const [preview, setPreview] = useState<{ data: ChangePreview; apply: () => Promise<unknown> } | null>(null)
  const onError = (cause: unknown) => notify(cause instanceof Error ? cause.message : 'The change could not be saved.', 'error')
  const run = useMutation({
    mutationFn: (fn: () => Promise<unknown>) => fn(),
    onSuccess: async () => {
      setPreview(null)
      await onChanged()
    },
    onError,
  })

  const withPreview = async (previewCall: () => Promise<unknown>, apply: () => Promise<unknown>) => {
    try {
      const data = await previewCall()
      if (isPreview(data)) setPreview({ data, apply })
      else await onChanged()
    } catch (cause) {
      onError(cause)
    }
  }

  const verify = () => run.mutate(() => api.verifyMeasurement(measurement.id))

  return (
    <div className="measure-detail">
      <p className="measure-explain">{measurement.explanation}</p>
      <div className="measure-meta">
        Formula <code>{measurement.formula_id}@{measurement.formula_version}</code> · {measurement.formula_text} · rounding{' '}
        {measurement.rounding?.places ?? 2} dp once at bill level · version {measurement.version}
      </div>
      {measurement.issues.length ? (
        <ul className="measure-issues" aria-label="Issues">
          {measurement.issues.map((issue, index) => (
            <li key={`${issue.code}-${index}`} className={issue.blocking ? 'blocking' : ''}>
              <AlertTriangle size={11} /> {issue.message}
            </li>
          ))}
        </ul>
      ) : null}

      <table className="measure-inputs">
        <caption>Operands (click to show on the drawing)</caption>
        <thead>
          <tr>
            <th scope="col">Operand</th>
            <th scope="col" className="num">Value</th>
            <th scope="col">Unit</th>
            <th scope="col">Source</th>
            <th scope="col">Status</th>
          </tr>
        </thead>
        <tbody>
          {(measurement.inputs ?? []).map((input) => (
            <InputRow
              key={input.id}
              input={input}
              measurement={measurement}
              onHighlight={onHighlight}
              onPreview={(body) =>
                void withPreview(
                  () => api.setMeasurementInput(measurement.id, input.name, { ...body, preview: true, expected_version: measurement.version }),
                  () => api.setMeasurementInput(measurement.id, input.name, { ...body, expected_version: measurement.version }),
                )
              }
              onClear={() => run.mutate(() => api.setMeasurementInput(measurement.id, input.name, { clear_override: true }))}
            />
          ))}
        </tbody>
      </table>

      <table className="measure-adjustments">
        <caption>Deductions and additions (only approved rows change the net)</caption>
        <thead>
          <tr>
            <th scope="col">Item</th>
            <th scope="col">Face</th>
            <th scope="col" className="num">Width</th>
            <th scope="col" className="num">Height</th>
            <th scope="col" className="num">No.</th>
            <th scope="col" className="num">Quantity</th>
            <th scope="col">Status</th>
            <th scope="col">Actions</th>
          </tr>
        </thead>
        <tbody>
          {(measurement.adjustments ?? []).length === 0 ? (
            <tr>
              <td colSpan={8} className="muted">No deductions or additions.</td>
            </tr>
          ) : null}
          {(measurement.adjustments ?? []).map((adj) => (
            <AdjustmentRow
              key={adj.id}
              adj={adj}
              unit={measurement.unit}
              busy={run.isPending}
              onHighlight={onHighlight}
              onAction={(action, reason) => {
                if (action === 'approve') {
                  void withPreview(
                    () => api.adjustmentAction(adj.id, 'approve', { preview: true }),
                    () => api.adjustmentAction(adj.id, 'approve'),
                  )
                } else {
                  run.mutate(() => api.adjustmentAction(adj.id, action, { reason }))
                }
              }}
              onModify={(body) =>
                void withPreview(
                  () => api.modifyAdjustment(adj.id, { ...body, preview: true, expected_version: measurement.version }),
                  () => api.modifyAdjustment(adj.id, { ...body, expected_version: measurement.version }),
                )
              }
            />
          ))}
        </tbody>
      </table>

      {preview ? (
        <PreviewCard
          preview={preview.data}
          busy={run.isPending}
          onCancel={() => setPreview(null)}
          onApply={() => run.mutate(preview.apply)}
        />
      ) : null}

      <div className="measure-actions">
        {measurement.dependents?.length ? (
          <span className="muted">Used by: {measurement.dependents.map((row) => row.label).join(', ')}</span>
        ) : null}
        {measurement.snapshots?.length ? (
          <span className="muted">
            Issued: {measurement.snapshots.map((row) => `${row.label} (net ${row.net ?? 'pending'})`).join('; ')}
          </span>
        ) : null}
        <span style={{ flex: 1 }} />
        <button
          type="button"
          className="btn btn-sm btn-primary"
          onClick={verify}
          disabled={run.isPending || measurement.status === 'verified' || measurement.net === null}
          title="Verify after every deduction is decided and the inputs are confirmed"
        >
          <CheckCircle2 size={11} /> {measurement.status === 'verified' ? 'Verified' : 'Verify measurement'}
        </button>
      </div>
      {measurement.revisions?.length ? (
        <details className="measure-history">
          <summary>Calculation history ({measurement.revisions.length})</summary>
          <ol>
            {measurement.revisions.map((rev) => (
              <li key={`${rev.version}-${rev.at}`}>
                v{rev.version} {rev.action} — {rev.reason || 'no reason'} {rev.by ? `· ${rev.by}` : ''} · net {String((rev.before as { net?: string })?.net ?? '—')} →{' '}
                {String((rev.after as { net?: string })?.net ?? '—')}
              </li>
            ))}
          </ol>
        </details>
      ) : null}
    </div>
  )
}

function InputRow({
  input,
  measurement,
  onHighlight,
  onPreview,
  onClear,
}: {
  input: MeasurementInputRow
  measurement: Measurement
  onHighlight: (highlight: MeasureHighlight | null) => void
  onPreview: (body: { value: string | null; unit: string; note: string }) => void
  onClear: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [value, setValue] = useState(input.value ?? '')
  const [note, setNote] = useState('')
  const manual = input.source_kind === 'manual'
  return (
    <tr className={input.status === 'missing' || input.status === 'conflicting' ? 'input-missing' : undefined}>
      <td>
        <button
          type="button"
          className="link-btn"
          disabled={!input.highlight}
          onClick={() => onHighlight(input.highlight ? { ...input.highlight, label: `${measurement.reference}: ${input.label}` } : null)}
          aria-label={`Highlight ${input.label} on the drawing`}
        >
          <Eye size={11} /> {input.label}
        </button>
      </td>
      <td className="num">
        {editing ? (
          <form
            className="inline-edit"
            onSubmit={(event) => {
              event.preventDefault()
              onPreview({ value: value.trim() === '' ? null : value.trim(), unit: input.unit, note })
              setEditing(false)
            }}
            onKeyDown={(event) => {
              if (event.key === 'Escape') {
                event.preventDefault()
                event.stopPropagation()
                setEditing(false)
              }
            }}
          >
            <input className="input" aria-label={`New value for ${input.label} in ${input.display_unit}`} value={value} inputMode="decimal" autoFocus onChange={(event) => setValue(event.target.value)} />
            <input className="input" aria-label="Documented source of this value" placeholder="Source (required)" value={note} onChange={(event) => setNote(event.target.value)} required />
            <button type="submit" className="btn btn-sm">Preview</button>
          </form>
        ) : (
          <button
            type="button"
            className="link-btn"
            onClick={() => {
              setValue(input.value ?? '')
              setEditing(true)
            }}
            aria-label={`Edit ${input.label}; current ${input.value ?? 'missing'}`}
            disabled={input.source_kind === 'junction' || input.source_kind === 'room_boundary'}
          >
            {formatMeasure(input.value)}
          </button>
        )}
      </td>
      <td>{input.display_unit}</td>
      <td title={input.note}>
        {input.source_kind}
        {input.evidence_ids.length ? ` · ${input.evidence_ids[0].slice(0, 8)}` : ''}
        {manual ? (
          <button type="button" className="icon-btn" title="Remove manual override" aria-label={`Remove manual override of ${input.label}`} onClick={onClear}>
            <RotateCcw size={11} />
          </button>
        ) : null}
      </td>
      <td>{input.status}</td>
    </tr>
  )
}

function AdjustmentRow({
  adj,
  unit,
  busy,
  onAction,
  onModify,
  onHighlight,
}: {
  adj: MeasurementAdjustmentRow
  unit: string
  busy: boolean
  onAction: (action: 'approve' | 'reject' | 'exclude' | 'undo' | 'restore', reason?: string) => void
  onModify: (body: { width?: string; height?: string; reason: string; approve?: boolean }) => void
  onHighlight: (highlight: MeasureHighlight | null) => void
}) {
  const [editing, setEditing] = useState(false)
  const [width, setWidth] = useState(adj.width ?? '')
  const [height, setHeight] = useState(adj.height ?? '')
  const [reason, setReason] = useState('')
  const sign = adj.kind === 'deduction' ? '−' : '+'
  return (
    <>
      <tr className={`adj-${adj.status}`}>
        <td>
          <button type="button" className="link-btn" disabled={!adj.highlight} onClick={() => onHighlight(adj.highlight)} aria-label={`Show ${adj.label} on the drawing`}>
            <Crosshair size={11} /> {sign} {adj.label || adj.rule}
          </button>
          {adj.stale_reason ? <div className="muted">Source changed: {adj.stale_reason}</div> : null}
          {adj.reason && adj.status === 'excluded' ? <div className="muted">{adj.reason}</div> : null}
        </td>
        <td>{adj.face ? adj.face.toUpperCase() : '—'}</td>
        <td className="num">{formatMeasure(adj.width)}</td>
        <td className="num">{adj.height ? formatMeasure(adj.height) : '—'}</td>
        <td className="num">{adj.multiplier}</td>
        <td className="num">{formatMeasure(adj.quantity, unit)}</td>
        <td>
          <span className={`status-pill tone-${adj.status === 'approved' ? 'ok' : adj.status === 'stale' ? 'bad' : adj.status === 'proposed' ? 'warn' : 'muted'}`}>{adj.status}</span>
        </td>
        <td className="adj-actions">
          {adj.status === 'proposed' ? (
            <>
              <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={() => onAction('approve')} aria-label={`Approve ${adj.label}`}>
                Approve
              </button>
              <button type="button" className="btn btn-sm" disabled={busy} onClick={() => onAction('reject')} aria-label={`Reject ${adj.label}`}>
                Reject
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={busy}
                onClick={() => {
                  const why = window.prompt('Why is this opening excluded from this measurement?')
                  if (why && why.trim()) onAction('exclude', why.trim())
                }}
                aria-label={`Exclude ${adj.label}`}
              >
                Exclude
              </button>
            </>
          ) : null}
          {adj.status === 'approved' || adj.status === 'rejected' || adj.status === 'excluded' ? (
            <button type="button" className="btn btn-sm" disabled={busy} onClick={() => onAction('undo')} aria-label={`Undo decision on ${adj.label}`}>
              Undo
            </button>
          ) : null}
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setEditing((value) => !value)} aria-expanded={editing} aria-label={`Modify dimensions of ${adj.label}`}>
            Modify
          </button>
        </td>
      </tr>
      {editing ? (
        <tr>
          <td colSpan={8}>
            <form
              className="inline-edit"
              onSubmit={(event) => {
                event.preventDefault()
                onModify({ width: width || undefined, height: height || undefined, reason, approve: true })
                setEditing(false)
              }}
              onKeyDown={(event) => {
                if (event.key === 'Escape') {
                  event.preventDefault()
                  event.stopPropagation()
                  setEditing(false)
                }
              }}
            >
              <label>
                Width (m) <input className="input" inputMode="decimal" value={width} onChange={(event) => setWidth(event.target.value)} autoFocus />
              </label>
              {adj.height !== null || adj.rule === 'opening' ? (
                <label>
                  Height (m) <input className="input" inputMode="decimal" value={height} onChange={(event) => setHeight(event.target.value)} />
                </label>
              ) : null}
              <label>
                Source / reason <input className="input" value={reason} required onChange={(event) => setReason(event.target.value)} placeholder="e.g. site measure" />
              </label>
              <button type="submit" className="btn btn-sm btn-primary">
                Preview and approve
              </button>
              <button type="button" className="icon-btn" aria-label="Cancel" onClick={() => setEditing(false)}>
                <X size={12} />
              </button>
            </form>
          </td>
        </tr>
      ) : null}
    </>
  )
}
