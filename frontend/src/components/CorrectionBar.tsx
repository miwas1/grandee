import { useState } from 'react'
import { CheckCircle2, ChevronLeft, ChevronRight, GitMerge, RotateCcw, XCircle } from 'lucide-react'

import type { BOQItem, Entity, ItemBreakdown } from '../api/types'
import { evidenceRows, sheetNavigation } from '../lib/takeoff'
import { VerificationBadge } from './ui'

/** Ordered detection-evidence rows (detector, method, score, constituents…). */
export function EvidenceList({
  evidence,
  emptyLabel = 'No detection evidence — this occurrence was added or matched manually.',
}: {
  evidence: Record<string, unknown> | undefined | null
  emptyLabel?: string
}) {
  const rows = evidenceRows(evidence)
  if (rows.length === 0) return <div className="empty-note">{emptyLabel}</div>
  return (
    <dl className="evidence-list">
      {rows.map((row) => (
        <div className="evidence-row" key={row.label}>
          <dt>{row.label}</dt>
          <dd title={row.value}>{row.value}</dd>
        </div>
      ))}
    </dl>
  )
}

interface CorrectionBarProps {
  item: BOQItem | null
  breakdown: ItemBreakdown | undefined
  sheetId: string
  selectedEntity: Entity | null
  mergePick: { keep: Entity; absorb: Entity | null } | null
  busy: boolean
  onOpenSheet: (sheetId: string) => void
  onConfirm: (entity: Entity) => void
  onReject: (entity: Entity, reason: string) => void
  onRestore: (entity: Entity) => void
  onCancelMerge: () => void
  onClearSelection?: () => void
}

/**
 * Compact context bar above the drawing: the active bill row, previous/next
 * contributing sheet navigation, the selected occurrence's detection evidence
 * and quick confirm/reject/restore actions.
 */
export function CorrectionBar({
  item,
  breakdown,
  sheetId,
  selectedEntity,
  mergePick,
  busy,
  onOpenSheet,
  onConfirm,
  onReject,
  onRestore,
  onCancelMerge,
  onClearSelection,
}: CorrectionBarProps) {
  // The reject prompt is tied to the entity it was opened for, so selecting a
  // different occurrence closes it without an effect.
  const [rejectDraft, setRejectDraft] = useState<{ entityId: string; reason: string } | null>(null)
  const rejecting = Boolean(
    selectedEntity && rejectDraft && rejectDraft.entityId === selectedEntity.id,
  )
  const reason = rejecting ? (rejectDraft?.reason ?? '') : ''
  const setReason = (next: string) => {
    if (!selectedEntity) return
    setRejectDraft({ entityId: selectedEntity.id, reason: next })
  }
  const closeReject = () => setRejectDraft(null)

  if (mergePick) {
    return (
      <div className="correction-bar merge-pick" role="status" aria-live="polite">
        <GitMerge size={13} />
        <span>
          Merging into <strong>{mergePick.keep.reference}</strong> ({mergePick.keep.type_code}). Click the second
          occurrence on the drawing. Esc cancels.
        </span>
        <span style={{ flex: 1 }} />
        <button type="button" className="btn btn-sm" onClick={onCancelMerge}>
          Cancel
        </button>
      </div>
    )
  }

  if (!item && !selectedEntity) return null

  const nav = sheetNavigation(breakdown, sheetId)
  const onSheet = breakdown
    ? breakdown.occurrences.filter((row) => row.sheet_id === sheetId).length
    : 0
  const evidence = selectedEntity ? evidenceRows(selectedEntity.evidence).slice(0, 4) : []

  return (
    <div className="correction-bar" aria-label="Active bill row and occurrence">
      {item ? (
        <div className="correction-row">
          <span className="correction-code">{item.code || 'Row'}</span>
          <span className="correction-desc" title={item.description}>
            {item.description || 'Untitled row'}
          </span>
          <VerificationBadge state={item.verification_state} />
          {breakdown ? (
            <>
              <span className="correction-count" title="Contributing occurrences on this sheet">
                {onSheet} on this sheet
              </span>
              <div className="contributing-nav" role="group" aria-label="Contributing sheets">
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="Previous contributing sheet"
                  title={nav.prev ? `Previous: ${nav.prev.sheet_label}` : 'No previous contributing sheet'}
                  disabled={!nav.prev}
                  onClick={() => nav.prev && onOpenSheet(nav.prev.sheet_id)}
                >
                  <ChevronLeft size={14} />
                </button>
                <span className="contributing-pos">
                  {nav.index >= 0 ? `${nav.index + 1} of ${nav.total}` : `${nav.total} sheet${nav.total === 1 ? '' : 's'}`}
                </span>
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="Next contributing sheet"
                  title={nav.next ? `Next: ${nav.next.sheet_label}` : 'No next contributing sheet'}
                  disabled={!nav.next}
                  onClick={() => nav.next && onOpenSheet(nav.next.sheet_id)}
                >
                  <ChevronRight size={14} />
                </button>
              </div>
            </>
          ) : null}
          {onClearSelection ? (
            <button
              type="button"
              className="icon-btn"
              aria-label="Clear bill row selection"
              title="Clear selection"
              onClick={onClearSelection}
            >
              ×
            </button>
          ) : null}
        </div>
      ) : null}

      {selectedEntity ? (
        <div className="correction-row correction-entity">
          <span className="correction-entity-ref">{selectedEntity.reference}</span>
          <span className="badge badge-type">{selectedEntity.type_code}</span>
          <span className={`badge badge-${selectedEntity.verification === 'verified' ? 'verified' : selectedEntity.verification === 'rejected' ? 'stale' : 'unverified'}`}>
            {selectedEntity.verification}
          </span>
          {evidence.length > 0 ? (
            <span className="correction-evidence" title={evidence.map((row) => `${row.label}: ${row.value}`).join('\n')}>
              {evidence.map((row) => (
                <span key={row.label}>
                  <em>{row.label}</em> {row.value}
                </span>
              ))}
            </span>
          ) : (
            <span className="correction-evidence muted">No detection evidence</span>
          )}
          <span style={{ flex: 1 }} />
          {selectedEntity.verification !== 'verified' && selectedEntity.verification !== 'rejected' ? (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy}
              onClick={() => onConfirm(selectedEntity)}
            >
              <CheckCircle2 size={11} /> Confirm
            </button>
          ) : null}
          {selectedEntity.verification !== 'rejected' ? (
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy}
              onClick={() => (rejecting ? closeReject() : setRejectDraft({ entityId: selectedEntity.id, reason: '' }))}
            >
              <XCircle size={11} /> Reject…
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy}
              onClick={() => onRestore(selectedEntity)}
            >
              <RotateCcw size={11} /> Restore
            </button>
          )}
        </div>
      ) : null}

      {selectedEntity && rejecting ? (
        <div className="reject-prompt correction-reject" role="group" aria-label="Reject occurrence">
          <label className="field-label" htmlFor="bar-reject-reason">
            Rejection reason
          </label>
          <input
            id="bar-reject-reason"
            className="input"
            autoFocus
            maxLength={300}
            placeholder="e.g. not a door, duplicate of D-04"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Escape') {
                event.preventDefault()
                event.stopPropagation()
                closeReject()
              } else if (event.key === 'Enter') {
                event.preventDefault()
                onReject(selectedEntity, reason.trim())
                closeReject()
              }
            }}
          />
          <button
            type="button"
            className="btn btn-sm btn-danger"
            disabled={busy}
            onClick={() => {
              onReject(selectedEntity, reason.trim())
              closeReject()
            }}
          >
            Reject occurrence
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={closeReject}
          >
            Cancel
          </button>
        </div>
      ) : null}
    </div>
  )
}
