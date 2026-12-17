import { useEffect, useState } from 'react'
import { Check, DoorOpen, ScanLine, Undo2, X } from 'lucide-react'

import type { HostOpeningRow, HostSuggestionCandidate, Sheet } from '../api/types'
import type { HostWorkspace } from '../hooks/useHostWorkspace'
import { Spinner } from './ui'

const STATUS_LABEL: Record<string, string> = {
  confirmed: 'Confirmed host',
  pending: 'Proposed — awaiting confirmation',
  pending_tie: 'Pending tie',
  stale: 'Stale geometry',
  unresolved: 'Unresolved',
}

function statusLabel(opening: HostOpeningRow): string {
  if (opening.status === 'pending_tie' && opening.tie_reason) {
    return `${STATUS_LABEL.pending_tie} (${opening.tie_reason.replaceAll('_', ' ')})`
  }
  return STATUS_LABEL[opening.status] ?? opening.status
}

function focusBoxForOpening(opening: HostOpeningRow): number[] | null {
  if (opening.geometry.bbox?.length === 4) return opening.geometry.bbox
  if (opening.geometry.span?.length === 2) {
    const xs = opening.geometry.span.map((p) => p[0])
    const ys = opening.geometry.span.map((p) => p[1])
    return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]
  }
  if (opening.geometry.x !== null && opening.geometry.y !== null) {
    return [
      opening.geometry.x - 0.03,
      opening.geometry.y - 0.03,
      opening.geometry.x + 0.03,
      opening.geometry.y + 0.03,
    ]
  }
  return null
}

function candidateStatusLabel(candidate: HostSuggestionCandidate): string {
  if (candidate.status === 'existing_host') return 'current host'
  if (candidate.status === 'tied') return candidate.tie_reason?.replaceAll('_', ' ') ?? 'tied'
  if (candidate.status === 'proposed') return 'proposed wall'
  return 'alternative'
}

export function HostSuggestionPanel({
  workspace,
  sheet,
  onOpenSheet,
  onFocusBox,
}: {
  workspace: HostWorkspace
  sheet: Sheet
  onOpenSheet: (sheetId: string) => void
  onFocusBox: (sheetId: string, box: number[]) => void
}) {
  const [faces, setFaces] = useState<string[]>(['a', 'b'])
  const [overrideReason, setOverrideReason] = useState('')

  const opening = workspace.selectedOpening
  const candidate = workspace.selectedCandidate
  useEffect(() => {
    setOverrideReason('')
    const existing = opening?.existing_host
    setFaces(existing?.affects_faces?.length ? existing.affects_faces : ['a', 'b'])
  }, [opening?.occurrence_id, opening?.existing_host?.id, opening?.existing_host?.affects_faces])

  if (!workspace.enabled) return null
  const run = workspace.run
  const busy = Boolean(workspace.busy)
  const region = workspace.region?.sheet_id === sheet.id ? workspace.region : null
  const existingHost = opening?.existing_host ?? null
  const activeExisting = existingHost && !existingHost.stale ? existingHost : null
  const confirmDisabled =
    busy || !opening || !candidate || candidate.status === 'existing_host' || Boolean(candidate.wall_status !== 'confirmed')

  const toggleFace = (face: string) => {
    setFaces((current) =>
      current.includes(face) ? current.filter((value) => value !== face) : [...current, face],
    )
  }

  const confirmSelected = () => {
    if (confirmDisabled || !opening || !candidate) return
    void workspace.confirm(opening.occurrence_id, candidate.wall_run_id, {
      candidate_key: candidate.candidate_key,
      affects_faces: faces.length ? faces : ['a', 'b'],
      override_reason: overrideReason,
      evidence_version: candidate.evidence_version,
    })
  }

  return (
    <aside className="inspector host-panel" aria-label="Opening host suggestions">
      <div className="inspector-head">
        <span className="inspector-title">
          <DoorOpen size={12} style={{ display: 'inline', verticalAlign: -2, marginRight: 4 }} />
          Hosts
        </span>
        <span style={{ flex: 1 }} />
        {run?.undo_available ? (
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => void workspace.undo()}
            disabled={busy}
            title="Undo the last host decision"
          >
            <Undo2 size={12} /> Undo
          </button>
        ) : null}
        <button
          type="button"
          className="btn btn-ghost btn-icon btn-sm"
          onClick={() => workspace.setPanelOpen(false)}
          aria-label="Close host suggestions panel"
          title="Close host suggestions panel"
        >
          <X size={13} />
        </button>
      </div>
      <div className="inspector-scroll">
        <div className="inspector-section">
          <p className="grid-note">
            Suggest hosts for physical opening occurrences from confirmed wall runs on this sheet revision and
            floor. Hinge and jamb evidence is preferred over a swing bounding-box centre; close ties stay
            pending and nothing is saved until you confirm.
          </p>
          <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
            <button
              type="button"
              className={`btn btn-sm${workspace.tool === 'region' ? ' btn-primary' : ''}`}
              onClick={workspace.startRegion}
              aria-pressed={workspace.tool === 'region'}
            >
              {workspace.tool === 'region' ? 'Drag a region on the drawing…' : 'Select plan region'}
            </button>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => void workspace.suggest(false)}
              disabled={busy || !region}
              title={region ? 'Suggest opening hosts in the selected region' : 'Select a plan region first'}
            >
              {busy && !run ? <Spinner label="Suggesting…" /> : <><ScanLine size={12} /> Suggest hosts</>}
            </button>
            {run ? (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => void workspace.suggest(true)}
                disabled={busy}
                title="Recompute host proposals; rejected and confirmed decisions are preserved"
              >
                Reanalyse
              </button>
            ) : null}
          </div>
          {region ? (
            <div className="entity-sub">
              Region selected on {sheet.display_name} · [{region.bbox.map((value) => value.toFixed(2)).join(', ')}]
            </div>
          ) : (
            <div className="entity-sub">No region selected. Drag a rectangle over the plan containing the openings.</div>
          )}
          <div className="entity-sub">
            Openings are matched only to confirmed wall runs in the same project, sheet revision and floor.
          </div>
        </div>

        {workspace.busy ? <div className="entity-sub">{workspace.busy}</div> : null}
        {workspace.error ? (
          <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
            {workspace.error}
          </div>
        ) : null}

        {run ? (
          <>
            <div className="inspector-section">
              <div className="entity-sub">
                {run.cached ? 'Cached result' : 'Fresh result'} · {run.detector_version} ·{' '}
                {run.timings_ms.total_ms ? `${run.timings_ms.total_ms.toFixed(0)} ms` : ''}
              </div>
              <div className="entity-sub">
                {run.counts.openings ?? run.openings.length} openings · {run.counts.confirmed ?? 0} confirmed ·{' '}
                {run.counts.pending ?? 0} pending · {run.counts.pending_tie ?? 0} tied ·{' '}
                {run.counts.stale ?? 0} stale · {run.counts.unresolved ?? 0} unresolved ·{' '}
                {run.counts.rejected_proposals ?? 0} rejected proposal(s)
              </div>
              {run.warnings.map((warning) => (
                <div key={warning} className="entity-sub" role="status">
                  {warning}
                </div>
              ))}
            </div>

            {run.openings.length === 0 ? (
              <div className="inspector-section">
                <div className="empty-note">No openings were found in the selected region.</div>
              </div>
            ) : (
              <div className="inspector-section" aria-label="Openings">
                {run.openings.map((row) => (
                  <div key={row.occurrence_id} className="benchmark-actions" style={{ alignItems: 'flex-start' }}>
                    <button
                      type="button"
                      className={`btn btn-sm${row.occurrence_id === workspace.selectedOpeningId ? ' btn-primary' : ''}`}
                      onClick={() => workspace.selectOpening(row.occurrence_id)}
                      aria-pressed={row.occurrence_id === workspace.selectedOpeningId}
                      title={`Select opening ${row.reference}`}
                    >
                      {row.reference}
                    </button>
                    <span className="entity-sub">
                      {row.category}
                      {row.tag ? ` · ${row.tag}` : ''} · {statusLabel(row)}
                      {row.grid_reference ? ` · ${row.grid_reference}` : ''}
                    </span>
                  </div>
                ))}
              </div>
            )}

            {opening ? (
              <>
                <div className="inspector-section" aria-label="Selected opening">
                  <div className="inspector-title">Opening {opening.reference}</div>
                  <div className="entity-sub" role="status">
                    {statusLabel(opening)}
                    {opening.unresolved_reason ? ` · ${opening.unresolved_reason.replaceAll('_', ' ')}` : ''}
                    {opening.status === 'pending_tie'
                      ? ' · no forced nearest-wall assignment; choose one explicitly'
                      : ''}
                  </div>
                  <div className="entity-sub">
                    <button type="button" className="btn btn-sm" onClick={() => onOpenSheet(opening.sheet_id)}>
                      Sheet {opening.sheet_reference}
                    </button>{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => {
                        const box = focusBoxForOpening(opening)
                        if (box) onFocusBox(sheet.id, box)
                      }}
                    >
                      Locate opening
                    </button>
                  </div>
                  <div className="entity-sub">
                    Exact opening evidence: {opening.geometry.span_source}
                    {opening.geometry.hinge
                      ? ` · hinge [${opening.geometry.hinge.map((v) => v.toFixed(3)).join(', ')}]`
                      : ' · no hinge recorded'}
                    {opening.geometry.jambs ? ' · jambs recorded' : ''}
                    {opening.geometry.bbox?.length === 4 ? ' · bbox recorded' : ''}
                  </div>
                  {Object.keys(opening.geometry.attributes_used ?? {}).length ? (
                    <div className="entity-sub">
                      Geometry attributes: {Object.keys(opening.geometry.attributes_used).join(', ')}
                    </div>
                  ) : null}
                  <div className="entity-sub">Evidence version {opening.evidence_version.slice(0, 12)}…</div>

                  {existingHost ? (
                    <div className="entity-sub" role="status">
                      {existingHost.stale ? 'Stale host: ' : 'Current host: '}
                      {existingHost.wall_reference} · {existingHost.status}
                      {existingHost.stale ? ` · ${existingHost.stale_reason || 'geometry changed'}` : ''} ·
                      faces {(existingHost.affects_faces ?? []).join('/') || '—'} ·
                      evidence {existingHost.evidence_version.slice(0, 12)}…
                      {existingHost.stale
                        ? ' — deductions and approvals were invalidated; confirm a fresh proposal.'
                        : ''}
                    </div>
                  ) : null}
                  {existingHost?.location_evidence &&
                  typeof (existingHost.location_evidence as Record<string, unknown>).split_resolution === 'object' ? (
                    <div className="entity-sub" role="status">
                      Host relationship was split across wall runs and needs resolution.
                    </div>
                  ) : null}

                  <div className="entity-sub">Proposed wall and alternatives</div>
                  {opening.candidates.length === 0 ? (
                    <div className="empty-note">
                      No confirmed wall candidate is within range for this opening.
                    </div>
                  ) : (
                    <div
                      role="listbox"
                      aria-label="Host wall candidates"
                      tabIndex={0}
                      onKeyDown={(event) => {
                        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                          event.preventDefault()
                          event.stopPropagation()
                          workspace.stepCandidate(event.key === 'ArrowDown' ? 1 : -1)
                        } else if (event.key === 'Enter') {
                          event.preventDefault()
                          event.stopPropagation()
                          confirmSelected()
                        } else if (event.key === 'Escape') {
                          event.preventDefault()
                          event.stopPropagation()
                          workspace.selectCandidate(null)
                        }
                      }}
                    >
                      {opening.candidates.map((row) => (
                        <div key={row.candidate_key} className="benchmark-actions" style={{ alignItems: 'flex-start' }}>
                          <button
                            type="button"
                            role="option"
                            aria-selected={row.candidate_key === workspace.selectedCandidateKey}
                            className={`btn btn-sm${row.candidate_key === workspace.selectedCandidateKey ? ' btn-primary' : ''}`}
                            onClick={() => workspace.selectCandidate(row.candidate_key)}
                          >
                            {row.wall_reference}
                          </button>
                          <span className="entity-sub">
                            {candidateStatusLabel(row)} · score {row.score.toFixed(2)} · {row.distance_pt.toFixed(1)} pt
                            · overlap {(row.overlap_ratio * 100).toFixed(0)}%
                            {row.reasons.length ? ` · ${row.reasons.slice(0, 2).join('; ')}` : ''}
                          </span>
                        </div>
                      ))}
                      <div className="entity-sub">
                        Keyboard: ↑/↓ alternatives · Enter confirm · Esc clear selection
                      </div>
                    </div>
                  )}
                </div>

                {candidate ? (
                  <div className="inspector-section" aria-label="Selected host candidate">
                    <div className="inspector-title">Proposed wall {candidate.wall_reference}</div>
                    <div className="entity-sub">
                      {candidateStatusLabel(candidate)} · score {candidate.score.toFixed ? candidate.score.toFixed(2) : candidate.score} (heuristic, not a probability) · evidence{' '}
                      {candidate.evidence_version.slice(0, 12)}…
                    </div>
                    <div className="entity-sub">
                      Anchor: {candidate.anchor_source} · span source: {candidate.span_source} · gap:{' '}
                      {candidate.gap_reason.replaceAll('_', ' ')}
                    </div>
                    <div className="entity-sub">
                      Exact opening span: {candidate.opening_span.map((p) => `[${p.map((v) => v.toFixed(3)).join(', ')}]`).join(' → ')}
                      {candidate.hinge
                        ? ` · hinge [${candidate.hinge.map((v) => v.toFixed(3)).join(', ')}]`
                        : ''}
                    </div>
                    <div className="entity-sub">Reasons: {candidate.reasons.join('; ')}</div>
                    <div className="entity-sub">
                      Components: {Object.entries(candidate.components).map(([key, value]) => `${key} ${Number(value).toFixed(2)}`).join(' · ')}
                    </div>
                    <div className="entity-sub">
                      Wall faces affected
                    </div>
                    <label className="check">
                      <input type="checkbox" checked={faces.includes('a')} onChange={() => toggleFace('a')} /> Face A
                    </label>
                    <label className="check">
                      <input type="checkbox" checked={faces.includes('b')} onChange={() => toggleFace('b')} /> Face B
                    </label>
                    <label className="field">
                      <span className="field-label">Override / confirmation note (optional)</span>
                      <input
                        className="input"
                        value={overrideReason}
                        onChange={(event) => setOverrideReason(event.target.value)}
                        placeholder="e.g. checked on site"
                      />
                    </label>
                    <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        disabled={confirmDisabled}
                        onClick={confirmSelected}
                      >
                        <Check size={12} /> {activeExisting ? 'Change host' : 'Confirm host'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={busy || candidate.status === 'existing_host'}
                        onClick={() => void workspace.reject(opening.occurrence_id, candidate.candidate_key)}
                        title={
                          candidate.status === 'existing_host'
                            ? 'Detach the current host instead of rejecting it'
                            : 'Reject this proposal; reanalysis will preserve the rejection'
                        }
                      >
                        Reject proposal
                      </button>
                      {activeExisting ? (
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={busy}
                          onClick={() => void workspace.detach(opening.occurrence_id, overrideReason)}
                        >
                          Detach host
                        </button>
                      ) : null}
                    </div>
                  </div>
                ) : null}
              </>
            ) : null}

            {workspace.lastConfirmed ? (
              <div className="inspector-section" aria-label="Confirmed host">
                <div className="inspector-title">Confirmed host</div>
                <div className="entity-sub">
                  {workspace.lastConfirmed.host.reference} → {workspace.lastConfirmed.host.wall_run_id.slice(0, 8)} ·
                  faces {(workspace.lastConfirmed.host.affects_faces ?? []).join('/')} · evidence{' '}
                  {(workspace.lastConfirmed.host.evidence_version ?? '').slice(0, 12)}…
                </div>
                <div className="entity-sub">
                  {workspace.lastConfirmed.breakdown.opening_counts.total_distinct} distinct opening(s) on wall ·
                  no occurrence or bill row changed
                </div>
              </div>
            ) : null}
          </>
        ) : null}
      </div>
    </aside>
  )
}
