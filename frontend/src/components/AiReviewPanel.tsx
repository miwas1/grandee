import { useCallback, useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  Check,
  GitMerge,
  Play,
  RefreshCw,
  Scissors,
  Sparkles,
  Undo2,
  X,
} from 'lucide-react'

import { api } from '../api/client'
import { queryKeys, useInvalidateTakeoff, useProject } from '../api/queries'
import type {
  AIReviewAvailability,
  AIReviewCandidate,
  AIReviewDecisionResult,
  AIReviewOmission,
  AIReviewPlan,
  AIReviewProposedGroup,
  AIReviewRun,
  AIReviewSpatialGroup,
  AnalysisOptions,
  AnalysisRun,
} from '../api/types'
import {
  AI_REVIEW_ACTION_LABELS,
  AI_REVIEW_ASSEMBLY_LABELS,
  AI_REVIEW_CATEGORY_LABELS,
  AI_REVIEW_DECISION_LABELS,
  AI_REVIEW_HEURISTIC_LABELS,
  AI_REVIEW_MODES,
  acceptedDecisionCount,
  assessmentStatusLabel,
  canAcceptGroup,
  canMergeGroup,
  canSplitGroup,
  candidateById,
  candidateName,
  comparisonRows,
  decisionDescription,
  formatConfidence,
  formatDelta,
  formatUsd,
  groupStatusLabel,
  latestLiveDecision,
  omissionStatusLabel,
  runCostSummary,
} from '../lib/aiReview'
import { EmptyState, ErrorBanner, Spinner, type ToastKind } from './ui'

function messageOf(cause: unknown, fallback: string): string {
  return cause instanceof Error && cause.message ? cause.message : fallback
}

function formatTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })
}

function CropImage({
  runId,
  filename,
  alt,
}: {
  runId: string
  filename: string | null | undefined
  alt: string
}) {
  if (!filename) return null
  return (
    <img
      className="ai-review-crop"
      src={api.aiReviewCropUrl(runId, filename)}
      alt={alt}
      loading="lazy"
    />
  )
}

function CandidateChip({
  candidates,
  candidateId,
}: {
  candidates: Map<string, AIReviewCandidate>
  candidateId: string
}) {
  return <span className="ai-review-chip">{candidateName(candidates, candidateId)}</span>
}

function SummaryCards({
  plan,
  run,
}: {
  plan: AIReviewPlan | null
  run: AIReviewRun | null
}) {
  const result = run?.result
  const summary = result?.summary
  const costs = run ? runCostSummary(run) : null
  return (
    <div className="ai-review-cards" aria-label="AI review summary">
      <div className="ai-review-card">
        <span className="ai-review-card-value">{summary?.original_candidate_count ?? plan?.original_candidate_count ?? '—'}</span>
        <span className="ai-review-card-label">Original candidates</span>
      </div>
      <div className="ai-review-card">
        <span className="ai-review-card-value">{summary?.suggested_assembly_count ?? '—'}</span>
        <span className="ai-review-card-label">Suggested physical assemblies</span>
      </div>
      <div className="ai-review-card">
        <span className="ai-review-card-value">{summary?.likely_false_positive_count ?? '—'}</span>
        <span className="ai-review-card-label">Likely false positives</span>
      </div>
      <div className="ai-review-card">
        <span className="ai-review-card-value">{summary?.potential_missed_count ?? '—'}</span>
        <span className="ai-review-card-label">Potential missed openings</span>
      </div>
      <div className="ai-review-card">
        <span className="ai-review-card-value">
          {costs
            ? formatUsd(costs.costUsd ?? costs.estimatedUsd)
            : plan
              ? formatUsd(plan.estimated_cost_usd)
              : '—'}
        </span>
        <span className="ai-review-card-label">
          {costs ? 'API cost (actual)' : 'Estimated API cost'}
        </span>
      </div>
    </div>
  )
}

function SpatialGroups({
  run,
  groups,
}: {
  run: AIReviewRun
  groups: AIReviewSpatialGroup[]
}) {
  if (!groups.length) return null
  return (
    <section className="ai-review-section" aria-label="Spatial groups and crops">
      <h3 className="ai-review-heading">Spatial groups and contextual crops</h3>
      <p className="field-hint">
        Nearby candidates are grouped locally before any model call. Each group has a clean crop
        and a numbered overlay; all coordinates stay in unrotated page space.
      </p>
      <div className="ai-review-groups">
        {groups.map((group) => (
          <article key={group.group_id} className="ai-review-group-card">
            <header className="ai-review-group-head">
              <strong>{group.group_id}</strong>
              <span className="badge badge-type">{group.candidate_count} candidate{group.candidate_count === 1 ? '' : 's'}</span>
            </header>
            <div className="ai-review-crop-pair">
              <figure>
                <CropImage runId={run.id} filename={group.clean_file} alt={`Clean crop for ${group.group_id}`} />
                <figcaption>Clean context</figcaption>
              </figure>
              <figure>
                <CropImage runId={run.id} filename={group.overlay_file} alt={`Numbered candidate overlay for ${group.group_id}`} />
                <figcaption>Numbered overlay</figcaption>
              </figure>
            </div>
            {group.heuristics?.length ? (
              <div className="ai-review-hints">
                {group.heuristics.map((hint) => (
                  <span key={hint} className="badge badge-type">
                    {AI_REVIEW_HEURISTIC_LABELS[hint] ?? hint}
                  </span>
                ))}
              </div>
            ) : null}
            <p className="field-hint">
              Crop bbox: [{group.crop_bbox_norm.map((value) => value.toFixed(3)).join(', ')}]
              {group.nearby_labels?.length ? ` · Nearby labels: ${group.nearby_labels.slice(0, 8).join(', ')}` : ''}
              {group.adjacent_candidate_ids?.length
                ? ` · ${group.adjacent_candidate_ids.length} adjacent candidate(s) in context`
                : ''}
            </p>
          </article>
        ))}
      </div>
    </section>
  )
}

function ProposedGroups({
  groups,
  candidates,
  busy,
  onDecide,
}: {
  groups: AIReviewProposedGroup[]
  candidates: Map<string, AIReviewCandidate>
  busy: string | null
  onDecide: (body: Parameters<typeof api.aiReviewDecision>[1]) => Promise<void>
}) {
  const [splitChoice, setSplitChoice] = useState<Record<string, string[]>>({})
  const [mergeChoice, setMergeChoice] = useState<Record<string, string>>({})
  const [keepChoice, setKeepChoice] = useState<Record<string, string>>({})
  if (!groups.length) {
    return (
      <section className="ai-review-section" aria-label="Suggested groups">
        <h3 className="ai-review-heading">Suggested physical groups</h3>
        <p className="empty-note">No groups were proposed for these candidates.</p>
      </section>
    )
  }
  return (
    <section className="ai-review-section" aria-label="Suggested groups">
      <h3 className="ai-review-heading">Suggested physical groups</h3>
      <p className="field-hint">
        Accepting a group merges its occurrences into one physical opening (verified occurrences
        are never absorbed). Nothing is approved automatically; rejected groups keep their
        evidence and can be undone.
      </p>
      <div className="ai-review-groups">
        {groups.map((group) => {
          const entityIds = group.candidate_ids.filter((cid) => candidates.get(cid)?.entity_id)
          const chosenKeep =
            keepChoice[group.group_id] ?? entityIds[0] ?? group.candidate_ids[0] ?? ''
          const selectedSplit = splitChoice[group.group_id] ?? []
          const otherGroups = groups.filter((row) => row.group_id !== group.group_id)
          const mergeTarget =
            mergeChoice[group.group_id] && otherGroups.some((row) => row.group_id === mergeChoice[group.group_id])
              ? mergeChoice[group.group_id]
              : otherGroups[0]?.group_id ?? ''
          const proposed = group.status === 'proposed'
          return (
            <article key={group.group_id} className={`ai-review-group-card status-${group.status}`}>
              <header className="ai-review-group-head">
                <strong>{group.group_id}</strong>
                <span className={`badge ai-review-status status-${group.status}`}>
                  {groupStatusLabel(group.status)}
                </span>
                <span className="badge badge-type">
                  {AI_REVIEW_CATEGORY_LABELS[group.likely_type] ?? group.likely_type} · {formatConfidence(group.confidence)}
                </span>
                <span className="badge badge-type">
                  {AI_REVIEW_ASSEMBLY_LABELS[group.physical_assembly] ?? group.physical_assembly}
                </span>
                {group.source !== 'model' ? <span className="badge badge-type">{group.source}</span> : null}
              </header>
              <div className="ai-review-chips">
                {group.candidate_ids.map((cid) => (
                  <CandidateChip key={cid} candidates={candidates} candidateId={cid} />
                ))}
              </div>
              <p className="ai-review-evidence">{group.evidence || 'No supporting evidence returned.'}</p>
              <p className="field-hint">
                Recommended action: {AI_REVIEW_ACTION_LABELS[group.recommended_action] ?? group.recommended_action}
                {group.ambiguity ? ' · Ambiguous — reviewer decision needed' : ''}
              </p>
              {proposed ? (
                <div className="ai-review-actions">
                  {canAcceptGroup(group) ? (
                    <>
                      {entityIds.length > 1 ? (
                        <label className="ai-review-inline-field">
                          Keep
                          <select
                            aria-label={`Keep occurrence for ${group.group_id}`}
                            value={chosenKeep}
                            onChange={(event) =>
                              setKeepChoice((current) => ({ ...current, [group.group_id]: event.target.value }))
                            }
                          >
                            {entityIds.map((cid) => (
                              <option key={cid} value={cid}>
                                {candidateName(candidates, cid)}
                              </option>
                            ))}
                          </select>
                        </label>
                      ) : null}
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        disabled={Boolean(busy)}
                        onClick={() =>
                          void onDecide({
                            action: 'accept_group',
                            group_id: group.group_id,
                            keep_candidate_id: chosenKeep || undefined,
                            reason: 'Accepted from AI review',
                          })
                        }
                      >
                        <Check size={12} /> Accept group
                      </button>
                    </>
                  ) : null}
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={Boolean(busy)}
                    onClick={() =>
                      void onDecide({
                        action: 'reject_group',
                        group_id: group.group_id,
                        reason: 'Rejected from AI review',
                      })
                    }
                  >
                    <X size={12} /> Reject group
                  </button>
                  {canSplitGroup(group) ? (
                    <details className="ai-review-details">
                      <summary>
                        <Scissors size={12} /> Split group
                      </summary>
                      <div className="ai-review-split-list">
                        {group.candidate_ids.map((cid) => (
                          <label key={cid} className="benchmark-check">
                            <input
                              type="checkbox"
                              checked={selectedSplit.includes(cid)}
                              onChange={(event) => {
                                setSplitChoice((current) => {
                                  const rows = new Set(current[group.group_id] ?? [])
                                  if (event.target.checked) rows.add(cid)
                                  else rows.delete(cid)
                                  return { ...current, [group.group_id]: Array.from(rows) }
                                })
                              }}
                            />
                            <span>{candidateName(candidates, cid)}</span>
                          </label>
                        ))}
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={
                            Boolean(busy) ||
                            selectedSplit.length === 0 ||
                            selectedSplit.length >= group.candidate_ids.length
                          }
                          onClick={() =>
                            void onDecide({
                              action: 'split_group',
                              group_id: group.group_id,
                              candidate_ids: selectedSplit,
                              reason: 'Split group from AI review',
                            }).then(() =>
                              setSplitChoice((current) => ({ ...current, [group.group_id]: [] })),
                            )
                          }
                        >
                          Split selected into a new group
                        </button>
                      </div>
                    </details>
                  ) : null}
                  {canMergeGroup(group, groups) ? (
                    <label className="ai-review-inline-field">
                      <GitMerge size={12} /> Merge into
                      <select
                        aria-label={`Merge target for ${group.group_id}`}
                        value={mergeTarget}
                        onChange={(event) =>
                          setMergeChoice((current) => ({ ...current, [group.group_id]: event.target.value }))
                        }
                      >
                        {otherGroups.map((row) => (
                          <option key={row.group_id} value={row.group_id}>
                            {row.group_id} ({row.candidate_ids.length})
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={Boolean(busy) || !mergeTarget}
                        onClick={() =>
                          void onDecide({
                            action: 'merge_groups',
                            source_group_id: group.group_id,
                            target_group_id: mergeTarget,
                            reason: 'Merged groups from AI review',
                          })
                        }
                      >
                        Merge
                      </button>
                    </label>
                  ) : null}
                </div>
              ) : (
                <p className="field-hint">Decided {formatTime(group.decided_at)}.</p>
              )}
            </article>
          )
        })}
      </div>
    </section>
  )
}

function CandidateAssessments({
  run,
  candidates,
  busy,
  onDecide,
}: {
  run: AIReviewRun
  candidates: Map<string, AIReviewCandidate>
  busy: string | null
  onDecide: (body: Parameters<typeof api.aiReviewDecision>[1]) => Promise<void>
}) {
  const assessments = run.result?.candidate_assessments ?? []
  const [showFalseOnly, setShowFalseOnly] = useState(false)
  const visible = showFalseOnly ? assessments.filter((row) => row.is_false_positive) : assessments
  return (
    <section className="ai-review-section" aria-label="Candidate assessments">
      <div className="ai-review-section-head">
        <h3 className="ai-review-heading">Candidate classification</h3>
        <label className="benchmark-check">
          <input
            type="checkbox"
            checked={showFalseOnly}
            onChange={(event) => setShowFalseOnly(event.target.checked)}
          />
          <span>Show likely false positives only</span>
        </label>
      </div>
      {!visible.length ? (
        <p className="empty-note">
          {assessments.length ? 'No likely false positives were flagged.' : 'No candidate assessments were returned.'}
        </p>
      ) : (
        <div className="ai-review-assessments">
          {visible.map((row) => {
            const proposed = row.status === 'proposed'
            const canAccept = ['door', 'window', 'opening'].includes(row.likely_type)
            return (
              <article
                key={row.candidate_id}
                className={`ai-review-assessment${row.is_false_positive ? ' false-positive' : ''}`}
              >
                <header className="ai-review-assessment-head">
                  <strong>{candidateName(candidates, row.candidate_id)}</strong>
                  <span className="badge badge-type">
                    {AI_REVIEW_CATEGORY_LABELS[row.likely_type] ?? row.likely_type} · {formatConfidence(row.confidence)}
                  </span>
                  {row.is_false_positive ? <span className="badge ai-review-fp">Likely false positive</span> : null}
                  {row.ambiguity ? <span className="badge ai-review-ambiguous">Ambiguous</span> : null}
                  <span className={`badge ai-review-status status-${row.status}`}>
                    {assessmentStatusLabel(row.status)}
                  </span>
                </header>
                <p className="ai-review-evidence">{row.evidence || 'No supporting evidence returned.'}</p>
                {row.ambiguity_reasons?.length ? (
                  <p className="field-hint">Ambiguity: {row.ambiguity_reasons.join('; ')}</p>
                ) : null}
                <p className="field-hint">
                  Recommended action: {AI_REVIEW_ACTION_LABELS[row.recommended_action] ?? row.recommended_action}
                </p>
                {proposed ? (
                  <div className="ai-review-actions">
                    {canAccept ? (
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        disabled={Boolean(busy)}
                        onClick={() =>
                          void onDecide({
                            action: 'accept_candidate',
                            candidate_id: row.candidate_id,
                            reason: 'Accepted classification from AI review',
                          })
                        }
                      >
                        <Check size={12} /> Accept classification
                      </button>
                    ) : null}
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={Boolean(busy)}
                      onClick={() =>
                        void onDecide({
                          action: 'reject_candidate',
                          candidate_id: row.candidate_id,
                          reason: 'Rejected from AI review',
                        })
                      }
                    >
                      <X size={12} /> Reject occurrence
                    </button>
                  </div>
                ) : null}
              </article>
            )
          })}
        </div>
      )}
    </section>
  )
}

function OmissionsSection({
  run,
  omissions,
  busy,
  onDecide,
}: {
  run: AIReviewRun
  omissions: AIReviewOmission[]
  busy: string | null
  onDecide: (body: Parameters<typeof api.aiReviewDecision>[1]) => Promise<void>
}) {
  if (!omissions.length) {
    return (
      <section className="ai-review-section" aria-label="Potential missed openings">
        <h3 className="ai-review-heading">Potential missed openings</h3>
        <p className="empty-note">
          No validated omissions were proposed. Omissions are kept separate from detected candidates.
        </p>
      </section>
    )
  }
  return (
    <section className="ai-review-section" aria-label="Potential missed openings">
      <h3 className="ai-review-heading">Potential missed openings</h3>
      <p className="field-hint">
        Independent mode proposals, validated against local geometry and existing entities. They
        are not occurrences until you accept one; accepted omissions are unverified.
      </p>
      <div className="ai-review-assessments">
        {omissions.map((row) => (
          <article key={row.omission_id} className={`ai-review-assessment status-${row.status}`}>
            <header className="ai-review-assessment-head">
              <strong>{row.label || row.omission_id}</strong>
              <span className="badge badge-type">
                {AI_REVIEW_CATEGORY_LABELS[row.category] ?? row.category}
                {row.subtype ? ` · ${row.subtype}` : ''} · {formatConfidence(row.confidence)}
              </span>
              {row.ambiguity ? <span className="badge ai-review-ambiguous">Ambiguous</span> : null}
              <span className={`badge ai-review-status status-${row.status}`}>
                {omissionStatusLabel(row.status)}
              </span>
            </header>
            <div className="ai-review-omission-body">
              <CropImage
                runId={run.id}
                filename={row.crop_file}
                alt={`Tile crop containing proposed missed opening ${row.omission_id}`}
              />
              <div>
                <p className="ai-review-evidence">{row.evidence || 'No supporting evidence returned.'}</p>
                <p className="field-hint">
                  Page bbox: [{row.bbox ? row.bbox.map((value) => value.toFixed(4)).join(', ') : '—'}]
                  {row.validation && typeof row.validation.support_signals === 'number'
                    ? ` · Geometry support signals: ${row.validation.support_signals}`
                    : ''}
                  {row.validation && typeof row.validation.ink_fraction === 'number'
                    ? ` · Ink ${(Number(row.validation.ink_fraction) * 100).toFixed(1)}%`
                    : ''}
                </p>
                {row.status === 'proposed' ? (
                  <div className="ai-review-actions">
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      disabled={Boolean(busy)}
                      onClick={() =>
                        void onDecide({
                          action: 'accept_omission',
                          omission_id: row.omission_id,
                          reason: 'Accepted missed opening from AI review',
                        })
                      }
                    >
                      <Check size={12} /> Add occurrence
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={Boolean(busy)}
                      onClick={() =>
                        void onDecide({
                          action: 'reject_omission',
                          omission_id: row.omission_id,
                          reason: 'Rejected from AI review',
                        })
                      }
                    >
                      <X size={12} /> Reject
                    </button>
                  </div>
                ) : (
                  <p className="field-hint">Decided {formatTime(row.decided_at)}.</p>
                )}
              </div>
            </div>
          </article>
        ))}
      </div>
    </section>
  )
}

function DecisionLog({
  run,
  busy,
  onUndo,
}: {
  run: AIReviewRun
  busy: string | null
  onUndo: (decisionId: string) => Promise<void>
}) {
  const decisions = run.decisions ?? []
  const latest = latestLiveDecision(decisions)
  if (!decisions.length) return null
  return (
    <section className="ai-review-section" aria-label="Decision audit history">
      <div className="ai-review-section-head">
        <h3 className="ai-review-heading">Decision history</h3>
        {latest ? (
          <button
            type="button"
            className="btn btn-sm"
            disabled={Boolean(busy)}
            onClick={() => void onUndo(latest.id)}
          >
            <Undo2 size={12} /> Undo latest decision
          </button>
        ) : null}
      </div>
      <ol className="ai-review-decisions">
        {decisions.map((decision) => (
          <li key={decision.id} className={decision.undone ? 'undone' : ''}>
            <span className="badge ai-review-status status-${decision.undone ? 'rejected' : 'accepted'}">
              {AI_REVIEW_DECISION_LABELS[decision.action] ?? decision.action}
            </span>
            <span>{decisionDescription(decision)}</span>
            <span className="entity-sub">{formatTime(decision.created_at)}</span>
            {decision.undone ? <span className="badge badge-type">Undone {formatTime(decision.undone_at)}</span> : null}
          </li>
        ))}
      </ol>
      <p className="field-hint">
        Entity changes made by a decision are one undo group in the project history. The audit
        list keeps undone decisions.
      </p>
    </section>
  )
}

export function AiReviewPanel({
  projectId,
  currentSheetId,
  options,
  analysisRuns,
  notify,
}: {
  projectId: string
  currentSheetId: string | null
  options: AnalysisOptions | null
  analysisRuns: AnalysisRun[]
  notify: (message: string, kind?: ToastKind) => void
}) {
  const queryClient = useQueryClient()
  const invalidateTakeoff = useInvalidateTakeoff(projectId)
  const projectQuery = useProject(projectId)
  const project = projectQuery.data ?? null
  const sheets = useMemo(() => options?.sheets ?? [], [options])
  const [sheetId, setSheetId] = useState<string>(() => currentSheetId ?? sheets[0]?.id ?? '')
  const [sourceRunId, setSourceRunId] = useState('')
  const [mode, setMode] = useState('verify')
  const [plan, setPlan] = useState<AIReviewPlan | null>(null)
  const [planLoading, setPlanLoading] = useState(false)
  const [planError, setPlanError] = useState<string | null>(null)
  const [run, setRun] = useState<AIReviewRun | null>(null)
  const [runLoading, setRunLoading] = useState(false)
  const [runError, setRunError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [decisionError, setDecisionError] = useState<string | null>(null)
  const [decisionWarnings, setDecisionWarnings] = useState<string[]>([])
  const [recentRuns, setRecentRuns] = useState<AIReviewRun[]>([])
  const [consentBusy, setConsentBusy] = useState(false)

  useEffect(() => {
    if (!sheetId && sheets.length) setSheetId(currentSheetId ?? sheets[0].id)
  }, [sheetId, sheets, currentSheetId])

  useEffect(() => {
    if (!currentSheetId) return
    if (sheets.some((sheet) => sheet.id === currentSheetId)) setSheetId(currentSheetId)
  }, [currentSheetId, sheets])

  const runsForSheet = useMemo(
    () =>
      analysisRuns.filter((row) => {
        const ids = row.config?.sheet_ids ?? []
        if (!ids.length) return true
        return ids.includes(sheetId)
      }),
    [analysisRuns, sheetId],
  )

  useEffect(() => {
    if (sourceRunId && !runsForSheet.some((row) => row.id === sourceRunId)) setSourceRunId('')
  }, [runsForSheet, sourceRunId])

  const refreshRecent = useCallback(async () => {
    if (!sheetId) return
    try {
      const data = await api.listAIReviewRuns(projectId, sheetId)
      setRecentRuns(data.runs ?? [])
    } catch {
      /* recent list is optional */
    }
  }, [projectId, sheetId])

  useEffect(() => {
    void refreshRecent()
  }, [refreshRecent])

  useEffect(() => {
    setRun(null)
    setDecisionError(null)
    setDecisionWarnings([])
  }, [sheetId, sourceRunId, mode])

  useEffect(() => {
    if (!sheetId) return
    let cancelled = false
    setPlanLoading(true)
    setPlanError(null)
    api
      .getAIReviewPlan(projectId, sheetId, {
        analysis_run_id: sourceRunId || null,
        mode,
      })
      .then((data) => {
        if (cancelled) return
        setPlan(data)
      })
      .catch((cause) => {
        if (cancelled) return
        setPlan(null)
        setPlanError(messageOf(cause, 'The AI review plan could not be prepared.'))
      })
      .finally(() => {
        if (!cancelled) setPlanLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [projectId, sheetId, sourceRunId, mode, project?.ai_enabled])

  const availability: AIReviewAvailability | null =
    plan?.availability ?? options?.ai_review ?? null

  const toggleConsent = async (checked: boolean) => {
    setConsentBusy(true)
    try {
      await api.updateProject(projectId, { ai_enabled: checked })
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.project(projectId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.analysisOptions(projectId) }),
      ])
      notify(
        checked
          ? 'AI consent enabled for this project. Paid calls still require you to run a review.'
          : 'AI consent disabled for this project. No drawing will be sent to the model.',
        'info',
      )
    } catch (cause) {
      notify(messageOf(cause, 'AI consent could not be updated.'), 'error')
    } finally {
      setConsentBusy(false)
    }
  }

  const startReview = async () => {
    if (!sheetId) return
    setRunLoading(true)
    setRunError(null)
    setDecisionError(null)
    setDecisionWarnings([])
    try {
      const created = await api.startAIReview(projectId, sheetId, {
        analysis_run_id: sourceRunId || null,
        mode,
      })
      setRun(created)
      await refreshRecent()
      notify(
        `AI review finished: ${created.result.summary?.suggested_assembly_count ?? 0} suggested assembly(ies), ${created.result.summary?.likely_false_positive_count ?? 0} likely false positive(s). Nothing was applied.`,
        'info',
      )
    } catch (cause) {
      const message = messageOf(cause, 'The AI review could not be completed.')
      setRunError(message)
      notify(message, 'error')
    } finally {
      setRunLoading(false)
    }
  }

  const decide = async (body: Parameters<typeof api.aiReviewDecision>[1]) => {
    if (!run) return
    setBusy(body.action)
    setDecisionError(null)
    setDecisionWarnings([])
    try {
      const result: AIReviewDecisionResult = await api.aiReviewDecision(run.id, body)
      setRun(result)
      setDecisionWarnings(result.warnings ?? [])
      if (result.affected_item_ids?.length) void invalidateTakeoff()
      await refreshRecent()
      notify(`${AI_REVIEW_DECISION_LABELS[body.action] ?? body.action} recorded.`, 'info')
    } catch (cause) {
      const message = messageOf(cause, 'The decision could not be recorded.')
      setDecisionError(message)
      notify(message, 'error')
    } finally {
      setBusy(null)
    }
  }

  const undoLatest = async (decisionId: string) => {
    if (!run) return
    setBusy('undo')
    setDecisionError(null)
    try {
      const result = await api.undoAIReviewDecision(run.id, decisionId)
      setRun(result)
      setDecisionWarnings([`Undid ${result.undone_decision_id}.`])
      if (result.affected_item_ids?.length) void invalidateTakeoff()
      await refreshRecent()
      notify('Decision undone. The audit entry is kept.', 'info')
    } catch (cause) {
      const message = messageOf(cause, 'The decision could not be undone.')
      setDecisionError(message)
      notify(message, 'error')
    } finally {
      setBusy(null)
    }
  }

  const loadRun = async (runId: string) => {
    if (!runId) return
    setRunLoading(true)
    setRunError(null)
    try {
      const detail = await api.getAIReviewRun(runId)
      setRun(detail)
    } catch (cause) {
      setRunError(messageOf(cause, 'The AI review run could not be loaded.'))
    } finally {
      setRunLoading(false)
    }
  }

  const result = run?.result ?? null
  const candidates = useMemo(
    () => (result ? candidateById(result) : new Map<string, AIReviewCandidate>()),
    [result],
  )
  const comparisons = result?.comparison
    ? comparisonRows(result.comparison.original_counts, result.comparison.proposed_counts)
    : []
  const costs = run ? runCostSummary(run) : null

  return (
    <div className="ai-review">
      <section className="ai-review-controls" aria-label="AI review setup">
        <div className="ai-review-field">
          <label htmlFor="ai-review-sheet">Sheet</label>
          <select
            id="ai-review-sheet"
            value={sheetId}
            onChange={(event) => setSheetId(event.target.value)}
          >
            {sheets.map((sheet) => (
              <option key={sheet.id} value={sheet.id}>
                {sheet.display_name}
                {sheet.floor ? ` · ${sheet.floor}` : ''}
              </option>
            ))}
          </select>
        </div>
        <div className="ai-review-field">
          <label htmlFor="ai-review-source">Candidates</label>
          <select
            id="ai-review-source"
            value={sourceRunId}
            onChange={(event) => setSourceRunId(event.target.value)}
          >
            <option value="">Current sheet occurrences</option>
            {runsForSheet.map((row) => (
              <option key={row.id} value={row.id}>
                Analysis run {row.id.slice(0, 8)} · {row.status} · {row.summary?.changes_total ?? row.changes?.length ?? 0} changes
              </option>
            ))}
          </select>
        </div>
        <div className="ai-review-field">
          <label htmlFor="ai-review-mode">Mode</label>
          <select
            id="ai-review-mode"
            value={mode}
            onChange={(event) => setMode(event.target.value)}
          >
            {AI_REVIEW_MODES.map((row) => (
              <option key={row.value} value={row.value}>
                {row.label}
              </option>
            ))}
          </select>
        </div>
        <div className="ai-review-field ai-review-consent">
          <label className="benchmark-check">
            <input
              type="checkbox"
              checked={Boolean(project?.ai_enabled)}
              disabled={consentBusy || projectQuery.isLoading}
              onChange={(event) => void toggleConsent(event.target.checked)}
            />
            <span>
              Allow AI calls for this project (explicit consent)
              <span className="field-hint">
                Required before any crop of a drawing is sent to the Anthropic API. Off by default.
              </span>
            </span>
          </label>
        </div>
        <div className="ai-review-field">
          <label htmlFor="ai-review-recent">Previous AI reviews</label>
          <select
            id="ai-review-recent"
            value=""
            onChange={(event) => void loadRun(event.target.value)}
            disabled={!recentRuns.length}
          >
            <option value="">{recentRuns.length ? 'Open a previous run…' : 'None on this sheet'}</option>
            {recentRuns.map((row) => (
              <option key={row.id} value={row.id}>
                {formatTime(row.created_at)} · {row.mode} · {row.status}
              </option>
            ))}
          </select>
        </div>
      </section>

      <p className="field-hint">
        {AI_REVIEW_MODES.find((row) => row.value === mode)?.hint}
        {' '}
        AI review is optional; the deterministic detector and manual takeoff stay available when it is off or unavailable.
      </p>

      {availability && !availability.available ? (
        <div className="ai-review-unavailable" role="status">
          <AlertTriangle size={13} /> {availability.reason || 'AI review is unavailable.'}
          {availability.flag_enabled && !availability.consent
            ? ' Turn on project consent above to authorise live calls.'
            : ''}
        </div>
      ) : null}

      {planLoading ? (
        <div className="analysis-state">
          <Spinner label="Preparing candidates, crops and cost estimate…" />
        </div>
      ) : planError ? (
        <ErrorBanner message={planError} />
      ) : plan ? (
        <section className="ai-review-plan" aria-label="AI review plan">
          <div className="ai-review-plan-head">
            <div>
              <strong>
                {plan.original_candidate_count} candidate{plan.original_candidate_count === 1 ? '' : 's'} in{' '}
                {plan.spatial_group_count} spatial group{plan.spatial_group_count === 1 ? '' : 's'}
              </strong>
              <p className="field-hint">
                Model {plan.model} · {plan.planned_calls} planned call{plan.planned_calls === 1 ? '' : 's'} ·
                estimated cost {formatUsd(plan.estimated_cost_usd)} · limits {plan.limits.max_calls} calls /{' '}
                {formatUsd(plan.limits.max_cost_usd)} per run
              </p>
            </div>
            <div className="ai-review-plan-actions">
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  setPlanLoading(true)
                  void api
                    .getAIReviewPlan(projectId, sheetId, {
                      analysis_run_id: sourceRunId || null,
                      mode,
                    })
                    .then(setPlan)
                    .catch((cause) => setPlanError(messageOf(cause, 'The plan could not be refreshed.')))
                    .finally(() => setPlanLoading(false))
                }}
                disabled={planLoading}
              >
                <RefreshCw size={12} /> Refresh plan
              </button>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={() => void startReview()}
                disabled={!availability?.available || runLoading || Boolean(busy)}
              >
                {runLoading ? (
                  <Spinner label="Running AI review…" />
                ) : (
                  <>
                    <Sparkles size={12} /> <Play size={11} /> Run AI Review
                  </>
                )}
              </button>
            </div>
          </div>
          {plan.spatial_groups.length ? (
            <ul className="ai-review-plan-groups">
              {plan.spatial_groups.map((group) => (
                <li key={group.group_id}>
                  <strong>{group.group_id}</strong>: {group.candidate_count} candidate
                  {group.candidate_count === 1 ? '' : 's'}
                  {group.heuristics.length
                    ? ` · ${group.heuristics.map((hint) => AI_REVIEW_HEURISTIC_LABELS[hint] ?? hint).join(', ')}`
                    : ''}
                </li>
              ))}
            </ul>
          ) : null}
          {!plan.pricing_known ? (
            <p className="field-hint">Pricing for this model is not configured; paid calls fail closed.</p>
          ) : null}
          {plan.warnings?.length ? (
            <ul className="ai-review-warnings" role="status">
              {plan.warnings.map((message) => (
                <li key={message}>{message}</li>
              ))}
            </ul>
          ) : null}
        </section>
      ) : null}

      {runError ? <ErrorBanner message={runError} /> : null}
      {decisionError ? <ErrorBanner message={decisionError} /> : null}
      {decisionWarnings.length ? (
        <ul className="ai-review-warnings" role="status">
          {decisionWarnings.map((message) => (
            <li key={message}>{message}</li>
          ))}
        </ul>
      ) : null}

      {runLoading && !run ? (
        <div className="analysis-state">
          <Spinner label="Running AI review…" />
        </div>
      ) : null}

      {run && result ? (
        <div className="ai-review-result">
          <header className="ai-review-run-head">
            <div>
              <strong>AI review {run.id.slice(0, 8)}</strong>
              <span className="entity-sub">
                {' '}
                · {run.mode} · {run.status} · {formatTime(run.created_at)}
              </span>
            </div>
            <div className="ai-review-run-meta">
              <span className="badge badge-type">Model {result.model || String(run.config.model ?? 'configured model')}</span>
              <span className="badge badge-type">{costs?.calls ?? 0} call(s)</span>
              <span className="badge badge-type">{formatUsd(costs?.costUsd ?? costs?.estimatedUsd)}</span>
              {costs?.cacheHits ? <span className="badge badge-type">{costs.cacheHits} cache hit(s)</span> : null}
              {costs?.durationS != null ? <span className="badge badge-type">{costs.durationS.toFixed(1)} s</span> : null}
              {acceptedDecisionCount(run) ? (
                <span className="badge badge-type">{acceptedDecisionCount(run)} accepted</span>
              ) : null}
            </div>
          </header>
          {costs?.stoppedReason ? (
            <p className="ai-review-warning-text">
              <AlertTriangle size={12} /> Stopped early: {costs.stoppedReason}. Partial proposals are shown below.
            </p>
          ) : null}
          {result.warnings?.length ? (
            <details className="ai-review-details">
              <summary>{result.warnings.length} validation warning(s)</summary>
              <ul className="ai-review-warnings">
                {result.warnings.map((message, index) => (
                  <li key={`${index}-${message}`}>{message}</li>
                ))}
              </ul>
            </details>
          ) : null}

          <SummaryCards plan={plan} run={run} />

          <section className="ai-review-section" aria-label="Comparison of original and proposed results">
            <h3 className="ai-review-heading">Original vs proposed</h3>
            <p className="field-hint">
              Proposals only. Nothing changes in the bill or on the drawing until you accept a
              suggestion below. No physical dimensions are proposed.
            </p>
            <table className="ai-review-table">
              <thead>
                <tr>
                  <th scope="col">Category</th>
                  <th scope="col">Original candidates</th>
                  <th scope="col">Proposed physical openings</th>
                  <th scope="col">Change</th>
                </tr>
              </thead>
              <tbody>
                {comparisons.map((row) => (
                  <tr key={row.key}>
                    <th scope="row">{row.label}</th>
                    <td>{row.original}</td>
                    <td>{row.proposed}</td>
                    <td className={row.delta < 0 ? 'delta-down' : row.delta > 0 ? 'delta-up' : ''}>
                      {formatDelta(row.delta)}
                    </td>
                  </tr>
                ))}
                <tr className="total-row">
                  <th scope="row">Total</th>
                  <td>{result.comparison.original_total}</td>
                  <td>{result.comparison.proposed_total}</td>
                  <td>{formatDelta(result.comparison.proposed_total - result.comparison.original_total)}</td>
                </tr>
              </tbody>
            </table>
          </section>

          <SpatialGroups run={run} groups={result.spatial_groups ?? []} />

          <ProposedGroups
            groups={result.proposed_groups ?? []}
            candidates={candidates}
            busy={busy}
            onDecide={decide}
          />

          <CandidateAssessments
            run={run}
            candidates={candidates}
            busy={busy}
            onDecide={decide}
          />

          {run.mode === 'omissions' || run.mode === 'both' ? (
            <OmissionsSection
              run={run}
              omissions={result.missed_openings ?? []}
              busy={busy}
              onDecide={decide}
            />
          ) : null}

          {result.omission_rejections?.length ? (
            <details className="ai-review-details">
              <summary>{result.omission_rejections.length} rejected omission proposal(s)</summary>
              <ul className="ai-review-warnings">
                {result.omission_rejections.map((row) => (
                  <li key={row.omission_id}>
                    {row.category} · {row.rejection_reason || 'rejected'} · bbox{' '}
                    {row.bbox ? row.bbox.map((value) => value.toFixed(3)).join(', ') : '—'}
                  </li>
                ))}
              </ul>
            </details>
          ) : null}

          <DecisionLog run={run} busy={busy} onUndo={undoLatest} />
        </div>
      ) : !planLoading && !runLoading ? (
        <EmptyState
          icon={<Sparkles size={20} />}
          title="No AI review loaded"
          description="Prepare a plan above, then run an optional review. The feature is disabled unless the server flag is on, a key is configured and the project consents."
        />
      ) : null}
    </div>
  )
}
