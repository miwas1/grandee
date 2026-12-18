import { useState } from 'react'
import { AlertTriangle } from 'lucide-react'

import type { RateDecision, SpecChangePreview, SpecChangeRow } from '../api/types'
import { rateDecisionFor, type RateChoice } from '../lib/bill'
import { deltaText } from '../lib/measure'
import { Modal } from './ui'

function rateText(row: SpecChangeRow | null, currency: string): string {
  if (!row) return '—'
  if (row.rate === null) return 'no rate (unpriced)'
  return `${currency} ${row.rate}${row.rate_status === 'zero' ? ' (zero rate — priced)' : ''}`
}

/**
 * Day 6: an occurrence edit (usually a confirmed width/height change) that
 * moves the opening to a different bill row. Shows the old and proposed
 * rows, their counts, the quantities and approvals that change, and asks for
 * a deliberate decision on the new row's rate. Nothing is saved until Apply.
 */
export function SpecChangeDialog({
  preview,
  currency,
  busy,
  error,
  onCancel,
  onConfirm,
}: {
  preview: SpecChangePreview
  currency: string
  busy: boolean
  error?: string | null
  onCancel: () => void
  onConfirm: (decision: RateDecision | null) => void
}) {
  const [choice, setChoice] = useState<RateChoice>(preview.requires_rate_decision ? '' : 'leave_unpriced')
  const [rate, setRate] = useState('')
  const oldItem = preview.old_item
  const newItem = preview.new_item
  const result = preview.requires_rate_decision ? rateDecisionFor(choice, rate, oldItem?.rate ?? null) : null
  const invalid = result && 'error' in result ? result.error : null
  const ready = !preview.requires_rate_decision || (choice !== '' && !invalid)

  return (
    <Modal
      title="This change moves the occurrence to another bill row"
      description="Preview only — nothing is saved until you apply. Approvals that depend on the old size return to review."
      onClose={busy ? () => undefined : onCancel}
      labelledBy="spec-change-title"
    >
      <div className="spec-change" aria-live="polite">
        <table className="spec-change-rows">
          <thead>
            <tr>
              <th scope="col">Row</th>
              <th scope="col">Description</th>
              <th scope="col">Count</th>
              <th scope="col">Rate</th>
            </tr>
          </thead>
          <tbody>
            {oldItem ? (
              <tr>
                <td>
                  Old {oldItem.code || ''}
                  {oldItem.removed ? ' (removed)' : ''}
                </td>
                <td>{oldItem.description}</td>
                <td>
                  {oldItem.count_before} → {oldItem.count_after}
                </td>
                <td>{rateText(oldItem, currency)}</td>
              </tr>
            ) : null}
            {newItem ? (
              <tr>
                <td>{newItem.id ? `Proposed ${newItem.code ?? ''}` : 'Proposed (new row)'}</td>
                <td>{newItem.description}</td>
                <td>
                  {newItem.count_before} → {newItem.count_after}
                </td>
                <td>{rateText(newItem, currency)}</td>
              </tr>
            ) : null}
          </tbody>
        </table>

        {preview.items.length ? (
          <div>
            <div className="entity-sub">Bill quantities and amounts that change</div>
            <ul className="preview-items">
              {preview.items.slice(0, 20).map((row) => (
                <li key={row.id}>
                  {row.code || 'New row'} {row.description.slice(0, 60)}: {row.quantity_before ?? '—'} → {row.quantity_after} (
                  {deltaText(row.quantity_before, row.quantity_after)}) · amount {row.amount_before ?? 'unpriced'} →{' '}
                  {row.amount_after ?? 'unpriced'}
                </li>
              ))}
              <li>
                Priced sum {currency} {preview.total_before} → {preview.total_after}
              </li>
            </ul>
          </div>
        ) : null}

        {preview.invalidated_approvals.length ? (
          <div>
            <div className="entity-sub">
              <AlertTriangle size={11} /> {preview.invalidated_approvals.length} approved deduction(s) return to review
            </div>
            <ul className="preview-items">
              {preview.invalidated_approvals.map((row) => (
                <li key={row.id}>
                  {row.measurement}: {row.label} · {row.before} → {row.after}
                  {row.quantity ? ` (${row.quantity} ${row.unit})` : ''}
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {preview.requires_rate_decision ? (
          <fieldset className="rate-decision">
            <legend>Rate for the {newItem?.id ? 'proposed' : 'new'} row</legend>
            {preview.can_reuse_rate ? (
              <label className="check-row">
                <input type="radio" name="rate-decision" value="reuse" checked={choice === 'reuse'} onChange={() => setChoice('reuse')} />
                Reuse the old rate ({rateText(oldItem, currency)})
              </label>
            ) : null}
            <label className="check-row">
              <input type="radio" name="rate-decision" value="replace" checked={choice === 'replace'} onChange={() => setChoice('replace')} />
              Enter a replacement rate
              <input
                className="input"
                style={{ width: 120, marginLeft: 6 }}
                aria-label="Replacement rate"
                inputMode="decimal"
                value={rate}
                disabled={choice !== 'replace'}
                onChange={(event) => setRate(event.target.value)}
              />
            </label>
            <label className="check-row">
              <input
                type="radio"
                name="rate-decision"
                value="leave_unpriced"
                checked={choice === 'leave_unpriced'}
                onChange={() => setChoice('leave_unpriced')}
              />
              Leave the new row unpriced (the bill then shows a priced subtotal)
            </label>
            {choice && invalid ? (
              <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
                {invalid}
              </div>
            ) : null}
          </fieldset>
        ) : null}
        {error ? (
          <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
            {error}
          </div>
        ) : null}
      </div>
      <div className="modal-actions">
        <button type="button" className="btn" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
        <button
          type="button"
          className="btn btn-primary"
          disabled={busy || !ready}
          onClick={() => {
            if (!preview.requires_rate_decision) return onConfirm(null)
            if (result && 'decision' in result) onConfirm(result.decision)
          }}
        >
          {busy ? 'Applying…' : 'Apply change'}
        </button>
      </div>
    </Modal>
  )
}
