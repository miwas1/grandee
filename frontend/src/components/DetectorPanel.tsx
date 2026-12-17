import { useMemo, useState } from 'react'
import { AlertTriangle, Play, Trash2 } from 'lucide-react'

import type { DetectionCandidate, Sheet } from '../api/types'
import type { DetectorWorkspace } from '../hooks/useDetectorWorkspace'

export function DetectorPanel({
  workspace,
  sheet,
  onFindSimilar,
}: {
  workspace: DetectorWorkspace
  sheet: Sheet
  /** Seed Find Similar with the selected candidate's boundary. */
  onFindSimilar?: (candidate: DetectionCandidate) => void
}) {
  const [statusFilter, setStatusFilter] = useState<'all' | 'matched' | 'false_positive' | 'duplicate' | 'unreviewed'>('all')
  const {
    detectors,
    runs,
    selectedKeys,
    toggleKey,
    includeEnsemble,
    setIncludeEnsemble,
    runSelected,
    running,
    activeRunId,
    selectRun,
    activeRun,
    activeRunSummary,
    runLoading,
    runError,
    candidates,
    selectedCandidateId,
    selectedCandidate,
    selectCandidate,
    categoryFilter,
    setCategoryFilter,
    showOverlay,
    setShowOverlay,
    showMissed,
    setShowMissed,
    review,
    reviewLoading,
    statusFor,
    missedReferences,
    deleteRun,
    catalogLoading,
    catalogError,
  } = workspace

  const filteredCandidates = useMemo(
    () =>
      candidates.filter((candidate) => {
        if (statusFilter === 'all') return true
        return statusFor(candidate) === statusFilter
      }),
    [candidates, statusFilter, statusFor],
  )

  const activeSummary = activeRunSummary
  const metadata = (activeRun?.metadata ?? activeSummary?.metadata ?? {}) as Record<string, unknown>
  const diagnostics = (activeRun?.diagnostics ?? activeSummary?.diagnostics ?? {}) as Record<string, unknown>

  return (
    <aside className="inspector detector-panel" aria-label="Detector lab">
      <div className="inspector-head">
        <span className="inspector-title">Detector lab</span>
        {activeRun ? (
          <span className={`badge ${activeRun.status === 'completed' ? 'badge-verified' : 'badge-stale'}`}>
            {activeRun.detector_key}
          </span>
        ) : null}
      </div>

      <div className="inspector-scroll">
        <div className="inspector-section">
          <div className="inspector-title" style={{ marginBottom: 6 }}>
            Run detectors on {sheet.display_name}
          </div>
          {catalogLoading ? <div className="empty-note">Loading detector catalog…</div> : null}
          {catalogError ? (
            <div className="empty-note" style={{ color: 'var(--danger)' }}>
              <AlertTriangle size={11} style={{ display: 'inline', verticalAlign: -1 }} /> {catalogError}
            </div>
          ) : null}
          <div className="detector-picker" role="group" aria-label="Detectors">
            {detectors
              .filter((detector) => detector.key !== 'G')
              .map((detector) => (
                <label
                  key={detector.key}
                  className={`detector-pick${selectedKeys.includes(detector.key) ? ' active' : ''}${
                    detector.available ? '' : ' unavailable'
                  }`}
                  title={
                    detector.available
                      ? detector.description
                      : `${detector.description} — ${detector.unavailable_reason}`
                  }
                >
                  <input
                    type="checkbox"
                    checked={selectedKeys.includes(detector.key)}
                    onChange={() => toggleKey(detector.key)}
                    disabled={!detector.available && detector.key === 'F'}
                  />
                  <span className="detector-pick-key">{detector.key}</span>
                  <span className="detector-pick-name">{detector.name}</span>
                  {!detector.available ? <span className="badge badge-stale">unavailable</span> : null}
                </label>
              ))}
          </div>
          <label className="benchmark-check">
            <input
              type="checkbox"
              checked={includeEnsemble}
              onChange={(event) => setIncludeEnsemble(event.target.checked)}
            />
            Also merge selected results through ensemble G
          </label>
          <div className="benchmark-actions">
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={running || selectedKeys.length === 0}
              onClick={runSelected}
            >
              <Play size={11} /> {running ? 'Running…' : 'Run selected'}
            </button>
          </div>
          <div className="empty-note" style={{ marginTop: 6 }}>
            Detector D is raster/hybrid-only by default. Detector F is unavailable unless explicitly authorised and
            an API key is configured.
          </div>
        </div>

        <div className="inspector-section">
          <div className="inspector-title" style={{ marginBottom: 5 }}>
            Runs on this sheet ({runs.length})
          </div>
          {runs.length === 0 ? (
            <div className="empty-note">No detector run yet. Select detectors and run them to compare results.</div>
          ) : (
            <div className="benchmark-object-list">
              {runs.map((run) => {
                const counts = (run.metadata as Record<string, unknown>)?.counts as
                  | { doors?: number; windows?: number; total?: number }
                  | undefined
                return (
                  <div key={run.id} className={`detector-run-row${run.id === activeRunId ? ' active' : ''}`}>
                    <button
                      type="button"
                      className="detector-run-main"
                      onClick={() => selectRun(run.id)}
                      aria-pressed={run.id === activeRunId}
                    >
                      <span className="badge badge-type">{run.detector_key}</span>
                      <span style={{ flex: 1, textAlign: 'left' }}>
                        {run.detector_name}
                        <br />
                        <span className="entity-sub">
                          {counts?.doors ?? 0} doors · {counts?.windows ?? 0} windows ·{' '}
                          {run.duration_s.toFixed(2)}s · {run.status}
                        </span>
                      </span>
                    </button>
                    <button
                      type="button"
                      className="tool-btn"
                      aria-label={`Delete run ${run.detector_key}`}
                      title="Delete run"
                      onClick={() => void deleteRun(run.id).catch(() => undefined)}
                    >
                      <Trash2 size={11} />
                    </button>
                  </div>
                )
              })}
            </div>
          )}
        </div>

        {runLoading ? <div className="empty-note">Loading run candidates…</div> : null}
        {runError ? (
          <div className="empty-note" style={{ color: 'var(--danger)' }}>
            <AlertTriangle size={11} style={{ display: 'inline', verticalAlign: -1 }} /> {runError}
          </div>
        ) : null}

        {activeRun ? (
          <>
            <div className="inspector-section">
              <div className="inspector-entity-title">
                <span className="entity-ref">{activeRun.detector_name}</span>
                <span className="badge badge-type">v{activeRun.algorithm_version}</span>
              </div>
              <div className="entity-sub">
                {activeRun.status} · {activeRun.candidates?.length ?? activeRun.candidate_count} candidate
                {(activeRun.candidates?.length ?? activeRun.candidate_count) === 1 ? '' : 's'} ·{' '}
                {activeRun.duration_s.toFixed(2)}s
              </div>
              {activeRun.error ? (
                <div className="empty-note" style={{ color: 'var(--danger)', marginTop: 5 }}>
                  {activeRun.error}
                </div>
              ) : null}
              <div className="readout-grid" style={{ marginTop: 6 }}>
                <div className="readout">
                  <div className="readout-label">Doors</div>
                  <div className="readout-value">
                    {candidates.filter((candidate) => candidate.entity_category === 'door').length}
                  </div>
                </div>
                <div className="readout">
                  <div className="readout-label">Windows</div>
                  <div className="readout-value">
                    {candidates.filter((candidate) => candidate.entity_category === 'window').length}
                  </div>
                </div>
                <div className="readout">
                  <div className="readout-label">AI calls</div>
                  <div className="readout-value">
                    {String((metadata.ai as Record<string, unknown> | undefined)?.ai_calls ?? metadata.ai_calls ?? 0)}
                  </div>
                </div>
                <div className="readout">
                  <div className="readout-label">AI cost</div>
                  <div className="readout-value">
                    ${String((metadata.ai as Record<string, unknown> | undefined)?.ai_cost_usd ?? metadata.ai_cost_usd ?? 0)}
                  </div>
                </div>
              </div>
              <details className="detector-details">
                <summary>Diagnostics and memory</summary>
                <pre>{JSON.stringify({ diagnostics, memory: metadata.memory, ai: metadata.ai }, null, 2)}</pre>
              </details>
            </div>

            <div className="inspector-section">
              <div className="inspector-title" style={{ marginBottom: 5 }}>
                Reference review
              </div>
              {reviewLoading ? (
                <div className="empty-note">Checking reference annotations…</div>
              ) : review?.status === 'measured' ? (
                <>
                  <div className="entity-sub">
                    Reference: {review.annotation_set?.version_label}
                    {review.annotation_set?.is_ground_truth ? ' (ground truth)' : ''}
                  </div>
                  <div className="readout-grid" style={{ marginTop: 5 }}>
                    <div className="readout">
                      <div className="readout-label">TP</div>
                      <div className="readout-value">{review.summary.true_positives}</div>
                    </div>
                    <div className="readout">
                      <div className="readout-label">False positives</div>
                      <div className="readout-value">{review.summary.false_positives}</div>
                    </div>
                    <div className="readout">
                      <div className="readout-label">Missed (FN)</div>
                      <div className="readout-value">{review.summary.false_negatives}</div>
                    </div>
                    <div className="readout">
                      <div className="readout-label">F1</div>
                      <div className="readout-value">{review.summary.f1 ?? '—'}</div>
                    </div>
                  </div>
                </>
              ) : (
                <div className="empty-note">
                  No confirmed reference annotations for this drawing. Accuracy is unmeasured; false positives and
                  missed detections cannot be classified until a benchmark version is confirmed and marked fully
                  annotated.
                </div>
              )}
            </div>

            <div className="inspector-section">
              <div className="inspector-title" style={{ marginBottom: 5 }}>
                Overlay controls
              </div>
              <div className="benchmark-tools">
                <button
                  type="button"
                  className={`tool-btn${categoryFilter === 'all' ? ' active' : ''}`}
                  onClick={() => setCategoryFilter('all')}
                >
                  All
                </button>
                <button
                  type="button"
                  className={`tool-btn${categoryFilter === 'door' ? ' active' : ''}`}
                  onClick={() => setCategoryFilter('door')}
                >
                  Doors
                </button>
                <button
                  type="button"
                  className={`tool-btn${categoryFilter === 'window' ? ' active' : ''}`}
                  onClick={() => setCategoryFilter('window')}
                >
                  Windows
                </button>
              </div>
              <label className="benchmark-check">
                <input
                  type="checkbox"
                  checked={showOverlay}
                  onChange={(event) => setShowOverlay(event.target.checked)}
                />
                Show candidates
              </label>
              <label className="benchmark-check">
                <input
                  type="checkbox"
                  checked={showMissed}
                  onChange={(event) => setShowMissed(event.target.checked)}
                />
                Show missed references
              </label>
              <div className="field" style={{ marginTop: 6 }}>
                <label className="field-label" htmlFor="detector-status-filter">
                  Status filter
                </label>
                <select
                  id="detector-status-filter"
                  className="select"
                  value={statusFilter}
                  onChange={(event) => setStatusFilter(event.target.value as typeof statusFilter)}
                >
                  <option value="all">All candidates</option>
                  <option value="matched">Matched (TP)</option>
                  <option value="false_positive">False positives</option>
                  <option value="duplicate">Duplicates</option>
                  <option value="unreviewed">Unreviewed</option>
                </select>
              </div>
            </div>

            <div className="inspector-section">
              <div className="inspector-title" style={{ marginBottom: 5 }}>
                Candidates ({filteredCandidates.length})
              </div>
              {filteredCandidates.length === 0 ? (
                <div className="empty-note">No candidates match this filter.</div>
              ) : (
                <div className="benchmark-object-list" role="listbox" aria-label="Detector candidates">
                  {filteredCandidates.map((candidate) => {
                    const status = statusFor(candidate)
                    return (
                      <button
                        key={candidate.candidate_id}
                        type="button"
                        role="option"
                        aria-selected={candidate.candidate_id === selectedCandidateId}
                        className={`benchmark-object-row${candidate.candidate_id === selectedCandidateId ? ' active' : ''}`}
                        onClick={() => selectCandidate(candidate.candidate_id)}
                      >
                        <span className={`badge ${candidate.entity_category === 'door' ? 'badge-door' : 'badge-window'}`}>
                          {candidate.entity_category}
                        </span>
                        <span style={{ flex: 1, textAlign: 'left' }}>
                          {candidate.proposed_subtype} · {candidate.raw_score.toFixed(2)}
                          <br />
                          <span className="entity-sub">{status.replace('_', ' ')}</span>
                        </span>
                      </button>
                    )
                  })}
                </div>
              )}
            </div>

            {selectedCandidate ? (
              <div className="inspector-section">
                <div className="inspector-title" style={{ marginBottom: 5 }}>
                  Selected candidate
                </div>
                {onFindSimilar ? (
                  <button
                    type="button"
                    className="btn btn-sm"
                    style={{ marginBottom: 6 }}
                    onClick={() => onFindSimilar(selectedCandidate)}
                  >
                    Find similar {selectedCandidate.entity_category}s
                  </button>
                ) : null}
                <div className="entity-sub">
                  {selectedCandidate.detector_key} · {selectedCandidate.detection_method} v
                  {selectedCandidate.algorithm_version}
                </div>
                <div className="readout-grid" style={{ marginTop: 5 }}>
                  <div className="readout">
                    <div className="readout-label">Category</div>
                    <div className="readout-value">{selectedCandidate.entity_category}</div>
                  </div>
                  <div className="readout">
                    <div className="readout-label">Subtype</div>
                    <div className="readout-value">{selectedCandidate.proposed_subtype}</div>
                  </div>
                  <div className="readout">
                    <div className="readout-label">Raw score</div>
                    <div className="readout-value">{selectedCandidate.raw_score.toFixed(4)}</div>
                  </div>
                  <div className="readout">
                    <div className="readout-label">Review</div>
                    <div className="readout-value">{statusFor(selectedCandidate).replace('_', ' ')}</div>
                  </div>
                </div>
                <div className="entity-sub" style={{ marginTop: 5 }}>
                  BBox [{selectedCandidate.bbox.map((value) => value.toFixed(4)).join(', ')}] · centre [
                  {selectedCandidate.centre.map((value) => value.toFixed(4)).join(', ')}] · orientation{' '}
                  {selectedCandidate.orientation_deg === null
                    ? '—'
                    : `${selectedCandidate.orientation_deg.toFixed(1)}°`}
                </div>
                <div className="entity-sub">Candidate ID: {selectedCandidate.candidate_id}</div>
                {selectedCandidate.associated_text.length ? (
                  <div className="entity-sub">
                    Text: {selectedCandidate.associated_text.map((item) => String(item.text ?? '')).join(', ')}
                  </div>
                ) : null}
                {review?.candidate_status?.[selectedCandidate.candidate_id] ? (
                  <div className="entity-sub">
                    Matched reference:{' '}
                    {review.candidate_status[selectedCandidate.candidate_id].reference_id ?? 'none'} · similarity{' '}
                    {review.candidate_status[selectedCandidate.candidate_id].similarity ?? '—'}
                  </div>
                ) : null}
                <details className="detector-details" open>
                  <summary>Supporting evidence</summary>
                  <pre>{JSON.stringify(selectedCandidate.supporting_evidence, null, 2)}</pre>
                </details>
                <details className="detector-details">
                  <summary>
                    Supporting primitives ({selectedCandidate.supporting_primitives.length})
                  </summary>
                  <pre>{JSON.stringify(selectedCandidate.supporting_primitives, null, 2)}</pre>
                </details>
              </div>
            ) : null}

            {review?.status === 'measured' && missedReferences.length ? (
              <div className="inspector-section">
                <div className="inspector-title" style={{ marginBottom: 5 }}>
                  Missed references ({missedReferences.length})
                </div>
                <div className="benchmark-object-list">
                  {missedReferences.map((reference) => (
                    <div key={reference.id} className="benchmark-region-row">
                      <span className={`badge ${reference.category === 'door' ? 'badge-door' : 'badge-window'}`}>
                        {reference.category}
                      </span>
                      <span style={{ flex: 1 }}>
                        {reference.tag || reference.category} · [
                        {reference.bbox.map((value) => value.toFixed(3)).join(', ')}]
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            ) : null}
          </>
        ) : null}
      </div>
    </aside>
  )
}
