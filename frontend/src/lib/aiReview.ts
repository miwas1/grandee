import type {
  AIReviewAssessment,
  AIReviewCandidate,
  AIReviewDecision,
  AIReviewOmission,
  AIReviewProposedGroup,
  AIReviewResult,
  AIReviewRun,
  AIReviewSpatialGroup,
} from '../api/types'

export const AI_REVIEW_CATEGORY_LABELS: Record<string, string> = {
  door: 'Door',
  window: 'Window',
  opening: 'Opening',
  wall_line: 'Wall line',
  wardrobe: 'Wardrobe',
  stair: 'Stair',
  roof: 'Roof',
  furniture: 'Furniture',
  other: 'Other',
  unclear: 'Unclear',
}

export const AI_REVIEW_ASSEMBLY_LABELS: Record<string, string> = {
  single_opening: 'Single opening',
  multi_pane_window: 'Multi-pane window (one opening)',
  double_door: 'Double door (one opening)',
  sliding_door_components: 'Sliding door components (one opening)',
  independent_openings: 'Independent openings',
  not_an_opening: 'Not an opening',
  unclear: 'Unclear',
}

export const AI_REVIEW_ACTION_LABELS: Record<string, string> = {
  keep: 'Keep',
  review: 'Review',
  reject: 'Reject',
  merge: 'Merge',
  split: 'Split',
  verify: 'Verify',
  keep_as_group: 'Keep as one group',
}

export const AI_REVIEW_HEURISTIC_LABELS: Record<string, string> = {
  multiple_panes_single_frame_possible: 'Possible panes in one frame',
  adjacent_independent_openings_possible: 'Possible adjacent independent openings',
  repeated_sliding_door_components_possible: 'Possible sliding-door components',
  wall_line_like_candidate: 'Elongated wall-like box',
  parallel_thin_candidates_stair_like_possible: 'Parallel thin boxes (stair-like)',
  large_candidate_wardrobe_or_furniture_possible: 'Large box (wardrobe/furniture-like)',
  diagonal_candidate_roof_like_possible: 'Diagonal orientation (roof-like)',
  candidate_on_long_wall_line_possible: 'Overlaps a long wall line',
}

export const AI_REVIEW_DECISION_LABELS: Record<string, string> = {
  accept_group: 'Accepted group',
  reject_group: 'Rejected group',
  accept_candidate: 'Accepted candidate',
  reject_candidate: 'Rejected candidate',
  accept_omission: 'Added missed opening',
  reject_omission: 'Rejected missed opening',
  merge_groups: 'Merged groups',
  split_group: 'Split group',
}

export const AI_REVIEW_MODES: { value: string; label: string; hint: string }[] = [
  {
    value: 'verify',
    label: 'Verify existing candidates',
    hint: 'Classify and group the candidates already detected.',
  },
  {
    value: 'omissions',
    label: 'Find missed openings',
    hint: 'Scan overlapping crops for doors and windows not yet proposed.',
  },
  {
    value: 'both',
    label: 'Verify and find missed openings',
    hint: 'Runs both analyses; uses more calls.',
  },
]

export function formatUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return 'Cost unavailable'
  if (value === 0) return '$0.00'
  if (value < 0.01) return `$${value.toFixed(5)}`
  return `$${value.toFixed(4)}`
}

export function formatConfidence(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return `${Math.round(Math.min(1, Math.max(0, value)) * 100)}%`
}

export interface ComparisonRow {
  key: string
  label: string
  original: number
  proposed: number
  delta: number
}

export function comparisonRows(
  original: Record<string, number>,
  proposed: Record<string, number>,
): ComparisonRow[] {
  const keys = Array.from(
    new Set(['door', 'window', 'opening', ...Object.keys(original), ...Object.keys(proposed)]),
  )
  return keys.map((key) => {
    const before = Number(original[key] ?? 0)
    const after = Number(proposed[key] ?? 0)
    return {
      key,
      label: AI_REVIEW_CATEGORY_LABELS[key] ?? key,
      original: before,
      proposed: after,
      delta: after - before,
    }
  })
}

export function formatDelta(delta: number): string {
  if (delta > 0) return `+${delta}`
  return String(delta)
}

export function candidateById(result: AIReviewResult): Map<string, AIReviewCandidate> {
  return new Map((result.original_candidates ?? []).map((row) => [row.candidate_id, row]))
}

export function candidateName(
  candidates: Map<string, AIReviewCandidate>,
  candidateId: string,
): string {
  const candidate = candidates.get(candidateId)
  if (!candidate) return candidateId.startsWith('entity:') ? `Occurrence ${candidateId.slice(7, 15)}` : candidateId
  const base = candidate.label || candidate.candidate_id.slice(0, 18)
  const category = AI_REVIEW_CATEGORY_LABELS[candidate.category] ?? candidate.category
  return `${base} · ${category}`
}

export function groupStatusLabel(status: string): string {
  if (status === 'accepted') return 'Accepted'
  if (status === 'rejected') return 'Rejected'
  return 'Proposed'
}

export function assessmentStatusLabel(status: string): string {
  if (status === 'accepted') return 'Accepted'
  if (status === 'rejected') return 'Rejected'
  return 'Proposed'
}

export function omissionStatusLabel(status: string): string {
  if (status === 'accepted') return 'Added as occurrence'
  if (status === 'rejected') return 'Rejected'
  return 'Potential omission'
}

export function latestLiveDecision(decisions: AIReviewDecision[] | undefined): AIReviewDecision | null {
  const live = (decisions ?? []).filter((row) => !row.undone)
  if (!live.length) return null
  return [...live].sort((a, b) => {
    if (a.created_at !== b.created_at) return a.created_at < b.created_at ? 1 : -1
    return a.id < b.id ? 1 : -1
  })[0]
}

export function decisionDescription(decision: AIReviewDecision): string {
  const payload = decision.payload ?? {}
  const label = AI_REVIEW_DECISION_LABELS[decision.action] ?? decision.action
  const target =
    (payload.group_id as string | undefined) ||
    (payload.candidate_id as string | undefined) ||
    (payload.omission_id as string | undefined) ||
    (payload.source_group_id as string | undefined) ||
    ''
  return target ? `${label}: ${target}` : label
}

export function falsePositiveAssessments(result: AIReviewResult): AIReviewAssessment[] {
  return (result.candidate_assessments ?? []).filter((row) => row.is_false_positive)
}

export function proposedOmissions(omissions: AIReviewOmission[] | undefined): AIReviewOmission[] {
  return (omissions ?? []).filter((row) => row.status === 'proposed')
}

export function spatialGroupCropFile(
  group: AIReviewSpatialGroup,
  kind: 'clean' | 'overlay',
): string | null {
  return kind === 'clean' ? group.clean_file ?? null : group.overlay_file ?? null
}

export function runCostSummary(run: AIReviewRun): {
  calls: number
  costUsd: number | null
  estimatedUsd: number | null
  cacheHits: number
  durationS: number | null
  stoppedReason: string
} {
  const diagnostics = (run.result?.diagnostics ?? {}) as Record<string, unknown>
  const numberOrNull = (value: unknown): number | null =>
    typeof value === 'number' && Number.isFinite(value) ? value : null
  return {
    calls: numberOrNull(diagnostics.ai_calls) ?? 0,
    costUsd: numberOrNull(diagnostics.ai_cost_usd),
    estimatedUsd: numberOrNull(diagnostics.estimated_cost_usd),
    cacheHits: numberOrNull(diagnostics.cache_hits) ?? 0,
    durationS: numberOrNull(diagnostics.duration_s),
    stoppedReason: typeof diagnostics.stopped_reason === 'string' ? diagnostics.stopped_reason : '',
  }
}

export function groupCandidateIdsForSplit(group: AIReviewProposedGroup): string[] {
  return [...(group.candidate_ids ?? [])]
}

export function canAcceptGroup(group: AIReviewProposedGroup): boolean {
  return (
    group.status === 'proposed' &&
    group.physical_assembly !== 'not_an_opening' &&
    ['door', 'window', 'opening'].includes(group.likely_type)
  )
}

export function canSplitGroup(group: AIReviewProposedGroup): boolean {
  return group.status === 'proposed' && (group.candidate_ids?.length ?? 0) > 1
}

export function canMergeGroup(group: AIReviewProposedGroup, groups: AIReviewProposedGroup[]): boolean {
  return group.status === 'proposed' && groups.length > 1
}

export function acceptedDecisionCount(run: AIReviewRun): number {
  const summary = run.decision_summary ?? {}
  return (
    (summary.accepted_groups ?? 0) +
    (summary.accepted_candidates ?? 0) +
    (summary.accepted_omissions ?? 0)
  )
}
