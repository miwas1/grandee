import { describe, expect, it } from 'vitest'

import type { AIReviewDecision, AIReviewProposedGroup, AIReviewRun } from '../api/types'
import {
  AI_REVIEW_ASSEMBLY_LABELS,
  AI_REVIEW_CATEGORY_LABELS,
  acceptedDecisionCount,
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
} from './aiReview'

const GROUP: AIReviewProposedGroup = {
  group_id: 'sg-1:g1',
  spatial_group_id: 'sg-1',
  candidate_ids: ['entity:a', 'entity:b'],
  physical_assembly: 'multi_pane_window',
  likely_type: 'window',
  confidence: 0.9,
  evidence: 'Shared frame.',
  ambiguity: false,
  recommended_action: 'keep_as_group',
  source: 'model',
  status: 'proposed',
}

describe('AI review helpers', () => {
  it('formats estimated and actual cost clearly', () => {
    expect(formatUsd(null)).toBe('Cost unavailable')
    expect(formatUsd(0)).toBe('$0.00')
    expect(formatUsd(0.00123)).toBe('$0.00123')
    expect(formatUsd(0.1234)).toBe('$0.1234')
  })

  it('builds a comparison between original and proposed counts', () => {
    const rows = comparisonRows({ door: 3, window: 9, opening: 1 }, { door: 3, window: 5, opening: 0 })
    expect(rows.find((row) => row.key === 'window')).toEqual({
      key: 'window',
      label: 'Window',
      original: 9,
      proposed: 5,
      delta: -4,
    })
    expect(formatDelta(-4)).toBe('-4')
    expect(formatDelta(2)).toBe('+2')
  })

  it('labels assemblies, categories, confidence, statuses and decisions', () => {
    expect(AI_REVIEW_ASSEMBLY_LABELS.multi_pane_window).toContain('one opening')
    expect(AI_REVIEW_CATEGORY_LABELS.wardrobe).toBe('Wardrobe')
    expect(formatConfidence(0.876)).toBe('88%')
    expect(formatConfidence(null)).toBe('—')
    expect(groupStatusLabel('accepted')).toBe('Accepted')
    expect(omissionStatusLabel('proposed')).toBe('Potential omission')
    const decision: AIReviewDecision = {
      id: 'd1',
      run_id: 'r1',
      action: 'accept_group',
      payload: { group_id: 'g1' },
      history_group_id: 'h1',
      undone: false,
      undone_at: null,
      created_at: '2026-12-18T10:00:00Z',
    }
    expect(decisionDescription(decision)).toBe('Accepted group: g1')
  })

  it('only offers accept for opening groups and split for multi-candidate groups', () => {
    expect(canAcceptGroup(GROUP)).toBe(true)
    expect(canAcceptGroup({ ...GROUP, physical_assembly: 'not_an_opening' })).toBe(false)
    expect(canAcceptGroup({ ...GROUP, status: 'rejected' })).toBe(false)
    expect(canSplitGroup(GROUP)).toBe(true)
    expect(canSplitGroup({ ...GROUP, candidate_ids: ['entity:a'] })).toBe(false)
    expect(canMergeGroup(GROUP, [GROUP, { ...GROUP, group_id: 'g2' }])).toBe(true)
    expect(canMergeGroup(GROUP, [GROUP])).toBe(false)
  })

  it('names candidates and keeps the latest live decision for undo', () => {
    const map = candidateById({
      original_candidates: [
        {
          candidate_id: 'entity:a',
          category: 'window',
          subtype: 'fixed',
          bbox: [0, 0, 1, 1],
          score: 0.8,
          entity_id: 'a',
          change_id: null,
          source: 'detected',
          label: 'W01-1',
          tag: '',
          orientation_deg: null,
          detection_method: 'A',
        },
      ],
    } as unknown as Parameters<typeof candidateById>[0])
    expect(candidateName(map, 'entity:a')).toBe('W01-1 · Window')
    expect(candidateName(map, 'entity:missing')).toContain('Occurrence')
    const decisions: AIReviewDecision[] = [
      { id: 'd1', run_id: 'r', action: 'accept_candidate', payload: {}, history_group_id: null, undone: false, undone_at: null, created_at: '2026-12-18T10:00:00Z' },
      { id: 'd2', run_id: 'r', action: 'reject_candidate', payload: {}, history_group_id: null, undone: false, undone_at: null, created_at: '2026-12-18T11:00:00Z' },
      { id: 'd3', run_id: 'r', action: 'accept_group', payload: {}, history_group_id: null, undone: true, undone_at: '2026-12-18T12:00:00Z', created_at: '2026-12-18T11:30:00Z' },
    ]
    expect(latestLiveDecision(decisions)?.id).toBe('d2')
    expect(latestLiveDecision([{ ...decisions[0], undone: true }])).toBeNull()
  })

  it('summarises run cost and accepted decisions', () => {
    const run = {
      id: 'r1',
      result: {
        diagnostics: {
          ai_calls: 3,
          ai_cost_usd: 0.0123,
          estimated_cost_usd: 0.01,
          cache_hits: 1,
          duration_s: 4.2,
          stopped_reason: '',
        },
      },
      decision_summary: { accepted_groups: 1, accepted_candidates: 2, accepted_omissions: 1 },
    } as unknown as AIReviewRun
    expect(runCostSummary(run)).toEqual({
      calls: 3,
      costUsd: 0.0123,
      estimatedUsd: 0.01,
      cacheHits: 1,
      durationS: 4.2,
      stoppedReason: '',
    })
    expect(acceptedDecisionCount(run)).toBe(4)
  })
})
