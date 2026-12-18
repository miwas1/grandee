import { useEffect, useState } from 'react'
import { Check, PenLine, Ruler, ScanLine, Undo2, X } from 'lucide-react'

import type { Entity, Sheet, WallSuggestionCandidate } from '../api/types'
import type { WallWorkspace } from '../hooks/useWallWorkspace'
import { Spinner } from './ui'
import { WallRunsSection } from './WallRunsSection'

function reasonLabel(reason: string): string {
  const labels: Record<string, string> = {
    separation_band_from_single_pair: 'separation band came from a single pair',
    separation_near_band_edge: 'separation is near the band edge',
    low_shared_face_length: 'faces share a short length',
    faces_have_different_extent: 'faces have different extents',
    no_junction_support: 'no junction support',
    rescued_soft_filtered_line: 'a grid-axis or dimension-flagged line was rescued as a face',
  }
  return labels[reason] ?? reason.replaceAll('_', ' ')
}

export function WallSuggestionPanel({
  workspace,
  sheet,
  onOpenSheet,
  onOpenGridReference,
  onTraceManually,
  entities = [],
}: {
  workspace: WallWorkspace
  sheet: Sheet
  /** Day 6: sheet occurrences, so accepted wall runs can host openings. */
  entities?: Entity[]
  onOpenSheet: (sheetId: string) => void
  onOpenGridReference: (candidate: WallSuggestionCandidate) => void
  onTraceManually: () => void
}) {
  const [trimStart, setTrimStart] = useState('0')
  const [trimEnd, setTrimEnd] = useState('0')
  const [extendStart, setExtendStart] = useState('0')
  const [extendEnd, setExtendEnd] = useState('0')
  const [label, setLabel] = useState('')
  const [lengthM, setLengthM] = useState('')
  const [heightM, setHeightM] = useState('')
  const [thicknessM, setThicknessM] = useState('')

  const selected = workspace.selectedCandidate
  useEffect(() => {
    setLabel('')
    setLengthM('')
    setHeightM('')
    setThicknessM('')
    setTrimStart('0')
    setTrimEnd('0')
    setExtendStart('0')
    setExtendEnd('0')
    workspace.setMergeTargetId('')
  }, [selected?.candidate_id, workspace.setMergeTargetId])

  if (!workspace.enabled) return null
  const run = workspace.run
  const busy = Boolean(workspace.busy)
  const region = workspace.region?.sheet_id === sheet.id ? workspace.region : null

  return (
    <aside className="inspector wall-panel" aria-label="Wall suggestions">
      <div className="inspector-head">
        <span className="inspector-title">
          <Ruler size={12} style={{ display: 'inline', verticalAlign: -2, marginRight: 4 }} />
          Walls
        </span>
        <span style={{ flex: 1 }} />
        {run?.undo_available ? (
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => void workspace.undo()}
            disabled={busy}
            title="Undo the last proposal edit"
          >
            <Undo2 size={12} /> Undo
          </button>
        ) : null}
        <button
          type="button"
          className="btn btn-ghost btn-icon btn-sm"
          onClick={() => workspace.setPanelOpen(false)}
          aria-label="Close wall suggestions panel"
          title="Close wall suggestions panel"
        >
          <X size={13} />
        </button>
      </div>
      <div className="inspector-scroll">
        <div className="inspector-section">
          <p className="grid-note">
            Suggest walls from the PDF&apos;s own vector line work on one selected plan region. Proposals are
            provisional and nothing is saved until you accept a wall run.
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
              title={region ? 'Suggest walls in the selected region' : 'Select a plan region first'}
            >
              {busy && !run ? <Spinner label="Suggesting…" /> : <><ScanLine size={12} /> Suggest walls</>}
            </button>
            {run ? (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => void workspace.suggest(true)}
                disabled={busy}
                title="Recompute proposals; rejected and accepted decisions are preserved"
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
            <div className="entity-sub">No region selected. Drag a rectangle over one architectural plan.</div>
          )}
          <div className="entity-sub">
            Scanned or single-line plan?{' '}
            <button type="button" className="btn btn-sm" onClick={onTraceManually}>
              <PenLine size={12} /> Trace wall manually (L)
            </button>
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
                {run.candidates.length} active proposal{run.candidates.length === 1 ? '' : 's'} ·{' '}
                {Number(run.counts.ambiguous_candidates ?? 0)} ambiguous · {run.accepted_keys.length} accepted ·{' '}
                {run.rejected_keys.length} rejected
              </div>
              {run.bands.length ? (
                <div className="entity-sub">
                  Separation bands (paper pt):{' '}
                  {run.bands.map((band) => `${band.separation_pt} pt (${band.pair_count} pairs)`).join(' · ')}
                </div>
              ) : null}
              {run.warnings.map((warning) => (
                <div key={warning} className="entity-sub" role="status">
                  {warning}
                </div>
              ))}
              <label className="check">
                <input
                  type="checkbox"
                  checked={workspace.ambiguousOnly}
                  onChange={(event) => workspace.setAmbiguousOnly(event.target.checked)}
                />
                Show ambiguous runs only
              </label>
            </div>

            {workspace.visibleCandidates.length === 0 ? (
              <div className="inspector-section">
                <div className="empty-note">
                  {run.candidates.length === 0
                    ? 'No editable proposals remain for this region. Trace manually if walls are present.'
                    : 'No proposals match the ambiguous filter.'}
                </div>
              </div>
            ) : (
              <div className="inspector-section" aria-label="Wall proposals">
                {workspace.visibleCandidates.map((candidate) => (
                  <div key={candidate.candidate_id} className="benchmark-actions" style={{ alignItems: 'flex-start' }}>
                    <button
                      type="button"
                      className={`btn btn-sm${candidate.candidate_id === workspace.selectedId ? ' btn-primary' : ''}`}
                      onClick={() =>
                        workspace.selectCandidate(
                          candidate.candidate_id === workspace.selectedId ? null : candidate.candidate_id,
                        )
                      }
                      aria-pressed={candidate.candidate_id === workspace.selectedId}
                      title={`Select proposal ${candidate.candidate_id}`}
                    >
                      {candidate.candidate_id.slice(-6)}
                    </button>
                    <span className="entity-sub">
                      {candidate.orientation_deg.toFixed(0)}° · {candidate.length_pt.toFixed(0)} pt · sep{' '}
                      {candidate.separation_pt.toFixed(1)} pt · score {candidate.score.toFixed(2)}
                      {candidate.ambiguous ? ' · ambiguous' : ''}
                      {candidate.existing_wall_run_id ? ' · existing wall run' : ''}
                      {candidate.manual_edits ? ` · ${candidate.manual_edits} edit(s)` : ''}
                      {candidate.grid_reference ? ` · ${candidate.grid_reference}` : ''}
                    </span>
                  </div>
                ))}
              </div>
            )}

            {selected ? (
              <div className="inspector-section" aria-label="Selected wall proposal">
                <div className="inspector-title">Proposal {selected.candidate_id}</div>
                <div className="entity-sub">
                  {selected.classification} · {selected.internal_external} · orientation{' '}
                  {selected.orientation_deg.toFixed(2)}° · score {selected.score.toFixed(2)} (heuristic, not a
                  probability)
                </div>
                <div className="entity-sub">
                  Paper separation {selected.separation_pt.toFixed(2)} pt — not a physical thickness. Confirm
                  length and height manually; missing dimensions stay pending.
                </div>
                <div className="entity-sub">
                  <button type="button" className="btn btn-sm" onClick={() => onOpenSheet(selected.sheet_id)}>
                    Sheet {selected.sheet_reference}
                  </button>{' '}
                  <button type="button" className="btn btn-sm" onClick={() => onOpenGridReference(selected)}>
                    Grid: {selected.grid_reference || 'none'}
                  </button>
                </div>
                {selected.ambiguous ? (
                  <div className="entity-sub" role="status">
                    Ambiguous: {selected.ambiguous_reasons.map(reasonLabel).join('; ')}
                  </div>
                ) : null}
                <div className="entity-sub">
                  Primitive IDs: {(selected.evidence.primitive_ids ?? []).join(', ') || '—'} · junction support{' '}
                  {selected.evidence.junction_support ?? 0}
                </div>
                {selected.evidence.gaps?.length ? (
                  <div className="entity-sub">
                    Gaps: {selected.evidence.gaps.map((gap) => `${gap.kind} (${(gap.t1 - gap.t0).toFixed(0)} pt)`).join(', ')}
                  </div>
                ) : null}
                {selected.evidence.openings?.length ? (
                  <div className="entity-sub">
                    Openings: {selected.evidence.openings.map((opening) => opening.reference || opening.occurrence_id).join(', ')}
                  </div>
                ) : null}
                {selected.evidence.rescued_flags?.length ? (
                  <div className="entity-sub">Rescued line flags: {selected.evidence.rescued_flags.join(', ')}</div>
                ) : null}
                {selected.existing_wall_run_id ? (
                  <div className="entity-sub" role="status">
                    An existing wall run already covers this geometry; accepting is blocked to protect manual work.
                  </div>
                ) : null}

                <div className="entity-sub">Confirm dimensions (optional; blank stays pending)</div>
                <label className="field">
                  <span className="field-label">Label</span>
                  <input className="input" value={label} onChange={(event) => setLabel(event.target.value)} placeholder="e.g. Wall B/2-4" />
                </label>
                <label className="field">
                  <span className="field-label">Confirmed length (m)</span>
                  <input className="input" value={lengthM} onChange={(event) => setLengthM(event.target.value)} placeholder="not assumed" />
                </label>
                <label className="field">
                  <span className="field-label">Confirmed height (m)</span>
                  <input className="input" value={heightM} onChange={(event) => setHeightM(event.target.value)} placeholder="not assumed" />
                </label>
                <label className="field">
                  <span className="field-label">Thickness (m)</span>
                  <input className="input" value={thicknessM} onChange={(event) => setThicknessM(event.target.value)} placeholder="default 0.100" />
                </label>
                <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    disabled={busy || Boolean(selected.existing_wall_run_id)}
                    onClick={() =>
                      void workspace.accept(selected.candidate_id, {
                        label,
                        length_m: lengthM,
                        height_m: heightM,
                        thickness_m: thicknessM,
                      })
                    }
                  >
                    <Check size={12} /> Accept as wall run
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy}
                    onClick={() => void workspace.reject(selected.candidate_id)}
                  >
                    Reject
                  </button>
                </div>

                <div className="entity-sub">Edit proposal</div>
                <div className="benchmark-actions" style={{ gap: 4 }}>
                  <input className="input" style={{ width: 58 }} aria-label="Trim start pt" value={trimStart} onChange={(event) => setTrimStart(event.target.value)} />
                  <input className="input" style={{ width: 58 }} aria-label="Trim end pt" value={trimEnd} onChange={(event) => setTrimEnd(event.target.value)} />
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy}
                    onClick={() => void workspace.edit(selected.candidate_id, 'trim', { start_pt: Number(trimStart) || 0, end_pt: Number(trimEnd) || 0 })}
                  >
                    Trim (pt)
                  </button>
                </div>
                <div className="benchmark-actions" style={{ gap: 4 }}>
                  <input className="input" style={{ width: 58 }} aria-label="Extend start pt" value={extendStart} onChange={(event) => setExtendStart(event.target.value)} />
                  <input className="input" style={{ width: 58 }} aria-label="Extend end pt" value={extendEnd} onChange={(event) => setExtendEnd(event.target.value)} />
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy}
                    onClick={() => void workspace.edit(selected.candidate_id, 'extend', { start_pt: Number(extendStart) || 0, end_pt: Number(extendEnd) || 0 })}
                  >
                    Extend (pt)
                  </button>
                </div>
                <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy}
                    onClick={() => void workspace.edit(selected.candidate_id, 'split', { fraction: 0.5 })}
                  >
                    Split in half
                  </button>
                  {workspace.mergeOptions.length ? (
                    <>
                      <select
                        className="input"
                        aria-label="Merge with proposal"
                        value={workspace.mergeTargetId}
                        onChange={(event) => workspace.setMergeTargetId(event.target.value)}
                      >
                        <option value="">Merge with…</option>
                        {workspace.mergeOptions.map((option) => (
                          <option key={option.candidate_id} value={option.candidate_id}>
                            {option.candidate_id.slice(-6)} ({option.orientation_deg.toFixed(0)}°, {option.length_pt.toFixed(0)} pt)
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={busy || !workspace.mergeTargetId}
                        onClick={() => void workspace.edit(selected.candidate_id, 'merge', { other_candidate_id: workspace.mergeTargetId })}
                      >
                        Merge
                      </button>
                    </>
                  ) : null}
                </div>
              </div>
            ) : null}

            {workspace.lastAccepted ? (
              <div className="inspector-section" aria-label="Accepted wall run">
                <div className="entity-sub" role="note">
                  Opened below under “Wall runs on this sheet”: classify its material, thickness and faces and host its
                  openings so Generate BOQ measures it.
                </div>
                <div className="inspector-title">Accepted wall run</div>
                <div className="entity-sub">
                  {workspace.lastAccepted.wall_run.reference} · {workspace.lastAccepted.wall_run.status} · grid{' '}
                  {workspace.lastAccepted.wall_run.grid_reference || 'none'}
                </div>
                <div className="entity-sub">
                  {workspace.lastAccepted.breakdown.faces.length} faces · draft gross per face{' '}
                  {workspace.lastAccepted.breakdown.draft_measurement.gross_area_per_face_m2 ?? 'pending'} m² ·
                  no bill row changed
                </div>
              </div>
            ) : null}
          </>
        ) : null}
        <WallRunsSection sheet={sheet} entities={entities} focusWallRunId={workspace.lastAccepted?.wall_run.id ?? null} />
      </div>
    </aside>
  )
}
