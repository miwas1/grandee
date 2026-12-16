import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Check, FileCheck2, Grid3x3, LocateFixed } from 'lucide-react'

import { api } from '../api/client'
import { queryKeys, useInvalidateReferences, useItemReferences, useReferenceIssues } from '../api/queries'
import type { EntityReferences } from '../api/types'
import { STATUS_LABEL } from '../lib/references'
import { ErrorBanner, Modal, Spinner, type ToastKind } from './ui'

/**
 * The selected bill row's evidence: one line per contributing entity with its
 * drawing, floor, grid reference and quantity. Clicking a reference opens the
 * drawing at that entity.
 */
export function ItemReferenceList({
  itemId,
  onOpenReference,
  notify,
}: {
  itemId: string
  onOpenReference: (row: EntityReferences) => void
  notify: (message: string, kind?: ToastKind) => void
}) {
  const query = useItemReferences(itemId)
  const invalidate = useInvalidateReferences()
  const accept = useMutation({
    mutationFn: () => api.acceptItemReferences(itemId),
    onSuccess: (result) => {
      void invalidate()
      notify(result.detail, 'info')
    },
    onError: (cause) => notify(cause instanceof Error ? cause.message : 'References could not be accepted.', 'error'),
  })
  const data = query.data

  if (query.isLoading) return <div className="ref-table-wrap"><Spinner label="Loading references…" /></div>
  if (query.error) {
    return (
      <div className="ref-table-wrap">
        <ErrorBanner message={query.error instanceof Error ? query.error.message : 'References could not be loaded.'} onRetry={() => void query.refetch()} />
      </div>
    )
  }
  if (!data || data.entities.length === 0) {
    return <div className="ref-table-wrap empty-note">No linked evidence yet, so there are no grid references.</div>
  }
  return (
    <div className="ref-table-wrap">
      <div className="ref-table-head">
        <span className="inspector-title">
          <Grid3x3 size={10} style={{ display: 'inline', verticalAlign: -1 }} /> Evidence and grid references
        </span>
        {data.review_count ? (
          <button type="button" className="btn btn-sm" onClick={() => accept.mutate()} disabled={accept.isPending}>
            <Check size={11} /> Accept {data.review_count} reviewed
          </button>
        ) : null}
      </div>
      <table className="ref-table">
        <thead>
          <tr>
            <th scope="col">Entity</th>
            <th scope="col">Drawing</th>
            <th scope="col">Floor</th>
            <th scope="col">Grid reference</th>
            <th scope="col" className="num">Qty</th>
          </tr>
        </thead>
        <tbody>
          {data.entities.map((row) => (
            <tr key={row.entity_id} className={row.status === 'review' ? 'review' : undefined}>
              <td>
                <span className="ref-entity">{row.label}</span>
                <span className="ref-type">{row.type_code}</span>
              </td>
              <td title={`${row.drawing_title} · page ${row.page_number}`}>
                {row.drawing_number}
                {row.revision ? <span className="ref-type"> rev {row.revision}</span> : null}
              </td>
              <td>{row.floor || '—'}</td>
              <td>
                <button
                  type="button"
                  className="ref-link"
                  onClick={() => onOpenReference(row)}
                  title={`Open ${row.drawing_number} at ${row.label}${row.primary?.review_reason ? ` · ${row.primary.review_reason}` : ''}`}
                >
                  <LocateFixed size={11} /> {row.grid_text || 'No grid reference'}
                </button>
                {row.reference_source === 'generated' ? (
                  <span className="badge badge-ref" title="Generated reference grid, not an original engineering grid">REF</span>
                ) : null}
                {row.status !== 'current' ? (
                  <span className={`badge ${row.status === 'review' ? 'badge-stale' : 'badge-unverified'}`} title={row.primary?.review_reason}>
                    {row.status === 'review' ? <AlertTriangle size={9} /> : null} {STATUS_LABEL[row.status]}
                  </span>
                ) : null}
              </td>
              <td className="num">
                {Number(row.quantity)} <span className="ref-type">{row.unit}</span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="grid-note">
        {data.linked_count} linked → derived quantity counts each once. References are for locating evidence and never
        change the quantity.
      </div>
    </div>
  )
}

/** Freeze the current references as an issue (kept even if grids change later). */
export function IssueReferencesButton({ projectId, notify }: { projectId: string; notify: (message: string, kind?: ToastKind) => void }) {
  const [open, setOpen] = useState(false)
  const [title, setTitle] = useState('')
  const queryClient = useQueryClient()
  const issues = useReferenceIssues(projectId)
  const issue = useMutation({
    mutationFn: () => api.issueReferences(projectId, { title }),
    onSuccess: (created) => {
      setOpen(false)
      setTitle('')
      void queryClient.invalidateQueries({ queryKey: queryKeys.referenceIssues(projectId) })
      notify(`${created.title}: ${created.count} references frozen. They are kept in the export when grids change.`, 'info')
    },
    onError: (cause) => notify(cause instanceof Error ? cause.message : 'References could not be issued.', 'error'),
  })
  const latest = issues.data?.[0]
  return (
    <>
      <button
        type="button"
        className="btn btn-sm"
        onClick={() => setOpen(true)}
        title={latest ? `Last issued: ${latest.title} (${new Date(latest.created_at).toLocaleDateString('en-GB')})` : 'Freeze current grid references'}
      >
        <FileCheck2 size={12} /> Issue refs{latest ? ` · #${latest.number}` : ''}
      </button>
      {open ? (
        <Modal
          title="Issue grid references"
          description="Freezes every linked entity's current grid reference. Issued references never change; later grid edits produce new current references alongside them."
          onClose={() => setOpen(false)}
          labelledBy="issue-title"
        >
          <label className="field-label" htmlFor="issue-name">Issue title</label>
          <input
            id="issue-name"
            className="input"
            value={title}
            maxLength={200}
            placeholder={`Issue ${(latest?.number ?? 0) + 1}`}
            autoFocus
            onChange={(event) => setTitle(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') issue.mutate()
            }}
          />
          <div className="modal-actions">
            <button type="button" className="btn" onClick={() => setOpen(false)} disabled={issue.isPending}>
              Cancel
            </button>
            <button type="button" className="btn btn-primary" onClick={() => issue.mutate()} disabled={issue.isPending}>
              {issue.isPending ? 'Issuing…' : 'Issue references'}
            </button>
          </div>
        </Modal>
      ) : null}
    </>
  )
}
