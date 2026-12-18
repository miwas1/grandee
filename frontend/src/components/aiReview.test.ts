// @vitest-environment jsdom
/**
 * AI review panel: opt-in consent, cost estimate, comparison, review actions
 * and the "nothing is applied automatically" presentation.
 */
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type {
  AIReviewPlan,
  AIReviewRun,
  AnalysisOptions,
  AnalysisRun,
  Project,
} from '../api/types'
import { AiReviewPanel } from './AiReviewPanel'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  act(() => root.unmount())
  container.remove()
  vi.restoreAllMocks()
})

async function flush(rounds = 12) {
  for (let index = 0; index < rounds; index += 1) {
    await act(async () => {
      await Promise.resolve()
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }
}

function render(element: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  act(() => root.render(createElement(QueryClientProvider, { client }, element)))
}

function button(name: string | RegExp): HTMLButtonElement {
  const found = Array.from(container.querySelectorAll('button')).find((b) =>
    typeof name === 'string' ? b.textContent?.trim() === name : name.test(b.textContent ?? ''),
  )
  if (!found) {
    throw new Error(
      `No button ${name}: ${Array.from(container.querySelectorAll('button')).map((b) => b.textContent).join(' | ')}`,
    )
  }
  return found as HTMLButtonElement
}

function click(element: Element) {
  act(() => {
    ;(element as HTMLElement).click()
  })
}

const PROJECT: Project = {
  id: 'p1',
  name: 'Project',
  client_name: '',
  location: '',
  currency: 'NGN',
  ai_enabled: true,
  created_at: '2026-12-18T00:00:00Z',
  updated_at: '2026-12-18T00:00:00Z',
  drawings: [],
  drawing_count: 1,
  sheet_count: 1,
  entity_count: 2,
  item_count: 0,
}

const OPTIONS = {
  project_id: 'p1',
  drawings: [],
  sheets: [
    {
      id: 's1',
      drawing_id: 'd1',
      drawing_title: 'Plan',
      page_number: 1,
      sheet_number: 'A101',
      title: 'Ground',
      revision: 'A',
      floor: 'Ground',
      width_pt: 1000,
      height_pt: 700,
      display_name: 'A101',
      full_label: 'A101 · Ground',
      counts_toward_quantities: true,
      regions: [],
      regions_error: '',
    },
  ],
  categories: ['door', 'window'],
  category_labels: { door: 'Door', window: 'Window' },
  detectors: [],
  default_detectors: ['A'],
  ensemble: { key: 'G', name: 'Ensemble', version: '1', always: true },
  min_score_default: 0.5,
  auto_apply_default: false,
  generate_boq_default: false,
  ai: { available: false, reason: 'off', detector: 'F' },
  ai_review: {
    flag_enabled: true,
    available: true,
    reason: '',
    consent: true,
    key_configured: true,
    pricing_known: true,
    model: 'claude-opus-5-5',
    prompt_versions: { verify: 'v1' },
    limits: { max_calls: 12, max_cost_usd: 0.25, max_tokens: 2000, max_tiles: 4, crop_dpi: 150, max_side: 1400 },
    pricing: { input: 4, output: 20 },
  },
} as unknown as AnalysisOptions

const PLAN: AIReviewPlan = {
  project_id: 'p1',
  sheet_id: 's1',
  analysis_run_id: null,
  availability: OPTIONS.ai_review!,
  mode: 'verify',
  model: 'claude-opus-5-5',
  prompt_versions: { verify: 'v1' },
  region_boxes: [[0, 0, 1, 1]],
  original_candidate_count: 3,
  original_counts: { door: 1, window: 2, opening: 0 },
  spatial_group_count: 2,
  spatial_groups: [
    {
      group_id: 'sg-1',
      bbox: [0.1, 0.5, 0.165, 0.53],
      candidate_ids: ['entity:a', 'entity:b'],
      candidate_count: 2,
      heuristics: ['multiple_panes_single_frame_possible'],
      crop_bbox_norm: [0.07, 0.47, 0.195, 0.56],
      adjacent_candidate_ids: [],
      nearby_labels: [],
      number_map: { 'entity:a': 1, 'entity:b': 2 },
    },
  ],
  planned_calls: 2,
  verify_calls: 2,
  omission_calls: 0,
  estimated_cost_usd: 0.0312,
  pricing_known: true,
  limits: OPTIONS.ai_review!.limits,
  warnings: [],
  candidates: [],
}

const RUN: AIReviewRun = {
  id: 'run1234567890',
  project_id: 'p1',
  sheet_id: 's1',
  analysis_run_id: null,
  status: 'completed',
  mode: 'verify',
  config: { model: 'claude-opus-5-5' },
  decision_summary: { accepted_groups: 0, rejected_groups: 0, accepted_candidates: 0, rejected_candidates: 0, accepted_omissions: 0, rejected_omissions: 0 },
  error: '',
  created_at: '2026-12-18T10:00:00Z',
  finished_at: '2026-12-18T10:00:04Z',
  decisions: [],
  result: {
    model: 'claude-opus-5-5',
    mode: 'verify',
    original_candidates: [
      {
        candidate_id: 'entity:a',
        category: 'window',
        subtype: 'fixed',
        bbox: [0.1, 0.5, 0.13, 0.53],
        score: 0.8,
        entity_id: 'a',
        change_id: null,
        source: 'detected',
        label: 'W01-1',
        tag: '',
        orientation_deg: null,
        detection_method: 'A',
      },
      {
        candidate_id: 'entity:b',
        category: 'window',
        subtype: 'fixed',
        bbox: [0.135, 0.5, 0.165, 0.53],
        score: 0.8,
        entity_id: 'b',
        change_id: null,
        source: 'detected',
        label: 'W01-2',
        tag: '',
        orientation_deg: null,
        detection_method: 'A',
      },
      {
        candidate_id: 'entity:c',
        category: 'door',
        subtype: 'single_swing',
        bbox: [0.7, 0.2, 0.74, 0.24],
        score: 0.9,
        entity_id: 'c',
        change_id: null,
        source: 'detected',
        label: 'D01-1',
        tag: '',
        orientation_deg: null,
        detection_method: 'A',
      },
    ],
    original_counts: { door: 1, window: 2, opening: 0 },
    spatial_groups: [
      {
        group_id: 'sg-1',
        bbox: [0.1, 0.5, 0.165, 0.53],
        candidate_ids: ['entity:a', 'entity:b'],
        candidate_count: 2,
        heuristics: ['multiple_panes_single_frame_possible'],
        crop_bbox_norm: [0.07, 0.47, 0.195, 0.56],
        clean_file: 'sg-1-clean.png',
        overlay_file: 'sg-1-overlay.png',
        adjacent_candidate_ids: [],
        nearby_labels: [],
        number_map: { 'entity:a': 1, 'entity:b': 2 },
      },
    ],
    candidate_assessments: [
      {
        candidate_id: 'entity:a',
        likely_type: 'window',
        is_false_positive: false,
        physical_group_id: 'g1',
        confidence: 0.92,
        evidence: 'Shared outer frame.',
        ambiguity: false,
        ambiguity_reasons: [],
        recommended_action: 'keep',
        spatial_group_id: 'sg-1',
        status: 'proposed',
      },
      {
        candidate_id: 'entity:b',
        likely_type: 'window',
        is_false_positive: false,
        physical_group_id: 'g1',
        confidence: 0.92,
        evidence: 'Shared outer frame.',
        ambiguity: false,
        ambiguity_reasons: [],
        recommended_action: 'keep',
        spatial_group_id: 'sg-1',
        status: 'proposed',
      },
      {
        candidate_id: 'entity:c',
        likely_type: 'wardrobe',
        is_false_positive: true,
        physical_group_id: 'g2',
        confidence: 0.7,
        evidence: 'Looks like a wardrobe.',
        ambiguity: true,
        ambiguity_reasons: ['No swing arc visible.'],
        recommended_action: 'reject',
        spatial_group_id: 'sg-2',
        status: 'proposed',
      },
    ],
    proposed_groups: [
      {
        group_id: 'sg-1:g1',
        spatial_group_id: 'sg-1',
        candidate_ids: ['entity:a', 'entity:b'],
        physical_assembly: 'multi_pane_window',
        likely_type: 'window',
        confidence: 0.9,
        evidence: 'Shared outer frame around two lights.',
        ambiguity: false,
        recommended_action: 'keep_as_group',
        source: 'model',
        status: 'proposed',
      },
      {
        group_id: 'sg-2:g1',
        spatial_group_id: 'sg-2',
        candidate_ids: ['entity:c'],
        physical_assembly: 'not_an_opening',
        likely_type: 'wardrobe',
        confidence: 0.7,
        evidence: 'Not an opening.',
        ambiguity: true,
        recommended_action: 'reject',
        source: 'model',
        status: 'proposed',
      },
    ],
    missed_openings: [],
    warnings: [],
    diagnostics: {
      ai_calls: 2,
      ai_cost_usd: 0.029,
      estimated_cost_usd: 0.0312,
      cache_hits: 0,
      duration_s: 3.4,
      stopped_reason: '',
    },
    summary: {
      original_candidate_count: 3,
      original_counts: { door: 1, window: 2, opening: 0 },
      spatial_group_count: 2,
      suggested_assembly_count: 1,
      suggested_group_count: 2,
      likely_false_positive_count: 1,
      likely_false_positive_ids: ['entity:c'],
      potential_missed_count: 0,
      accepted_missed_count: 0,
      rejected_missed_count: 0,
      proposed_counts: { door: 0, window: 1, opening: 0 },
      delta: { door: -1, window: -1, opening: 0 },
      ambiguous_assessment_count: 1,
      groups_needing_review: 1,
    },
    comparison: {
      original_counts: { door: 1, window: 2, opening: 0 },
      proposed_counts: { door: 0, window: 1, opening: 0 },
      delta: { door: -1, window: -1, opening: 0 },
      original_total: 3,
      proposed_total: 1,
    },
  },
} as unknown as AIReviewRun

describe('AiReviewPanel', () => {
  it('shows the estimate, comparison and crops, and records an explicit accept decision', async () => {
    vi.spyOn(api, 'getProject').mockResolvedValue(PROJECT)
    const planSpy = vi.spyOn(api, 'getAIReviewPlan').mockResolvedValue(PLAN)
    const startSpy = vi.spyOn(api, 'startAIReview').mockResolvedValue(RUN)
    const decisionSpy = vi.spyOn(api, 'aiReviewDecision').mockResolvedValue({
      ...RUN,
      decision: {
        id: 'd1',
        run_id: RUN.id,
        action: 'accept_group',
        payload: { group_id: 'sg-1:g1' },
        history_group_id: 'h1',
        undone: false,
        undone_at: null,
        created_at: '2026-12-18T10:05:00Z',
      },
      warnings: [],
      affected_item_ids: [],
      decisions: [
        {
          id: 'd1',
          run_id: RUN.id,
          action: 'accept_group',
          payload: { group_id: 'sg-1:g1' },
          history_group_id: 'h1',
          undone: false,
          undone_at: null,
          created_at: '2026-12-18T10:05:00Z',
        },
      ],
      result: {
        ...RUN.result,
        proposed_groups: RUN.result.proposed_groups.map((group) =>
          group.group_id === 'sg-1:g1' ? { ...group, status: 'accepted' } : group,
        ),
      },
      decision_summary: { ...RUN.decision_summary, accepted_groups: 1 },
    } as unknown as Awaited<ReturnType<typeof api.aiReviewDecision>>)
    vi.spyOn(api, 'listAIReviewRuns').mockResolvedValue({ project_id: 'p1', runs: [] })
    const notify = vi.fn()

    render(
      createElement(AiReviewPanel, {
        projectId: 'p1',
        currentSheetId: 's1',
        options: OPTIONS,
        analysisRuns: [] as AnalysisRun[],
        notify,
      }),
    )
    await flush()
    expect(planSpy).toHaveBeenCalledWith('p1', 's1', { analysis_run_id: null, mode: 'verify' })
    const text = container.textContent ?? ''
    expect(text).toContain('3 candidates in 2 spatial groups')
    expect(text).toContain('$0.0312')
    const runButton = button(/Run AI Review/)
    expect(runButton.disabled).toBe(false)
    click(runButton)
    await flush()
    expect(startSpy).toHaveBeenCalledWith('p1', 's1', { analysis_run_id: null, mode: 'verify' })

    const afterRun = container.textContent ?? ''
    expect(afterRun).toContain('Suggested physical assemblies')
    expect(afterRun).toContain('Likely false positives')
    expect(afterRun).toContain('Shared outer frame around two lights.')
    expect(afterRun).toContain('Clean context')
    expect(afterRun).toContain('Numbered overlay')
    expect(afterRun).toContain('API cost (actual)')
    expect(afterRun).toContain('Original vs proposed')
    expect(afterRun).toContain('Wardrobe')
    const images = Array.from(container.querySelectorAll('img'))
    expect(images.some((img) => img.getAttribute('src')?.includes('/ai-review/runs/run1234567890/crops/sg-1-clean.png'))).toBe(true)
    // The non-opening group cannot be accepted as an opening.
    const acceptButtons = Array.from(container.querySelectorAll('button')).filter(
      (b) => b.textContent?.trim() === 'Accept group',
    )
    expect(acceptButtons.length).toBe(1)

    click(button(/Accept group/))
    await flush()
    expect(decisionSpy).toHaveBeenCalledWith(
      RUN.id,
      expect.objectContaining({
        action: 'accept_group',
        group_id: 'sg-1:g1',
        keep_candidate_id: 'entity:a',
      }),
    )
    expect(container.textContent ?? '').toContain('Accepted')
  })

  it('shows the unavailable reason and lets the user grant explicit project consent', async () => {
    const noConsent: Project = { ...PROJECT, ai_enabled: false }
    vi.spyOn(api, 'getProject').mockResolvedValue(noConsent)
    vi.spyOn(api, 'getAIReviewPlan').mockResolvedValue({
      ...PLAN,
      availability: {
        ...PLAN.availability,
        available: false,
        consent: false,
        reason: 'AI review needs explicit project consent (turn on AI consent for this project).',
      },
    })
    vi.spyOn(api, 'listAIReviewRuns').mockResolvedValue({ project_id: 'p1', runs: [] })
    const updateSpy = vi.spyOn(api, 'updateProject').mockResolvedValue({ ...PROJECT, ai_enabled: true })
    const notify = vi.fn()

    render(
      createElement(AiReviewPanel, {
        projectId: 'p1',
        currentSheetId: 's1',
        options: OPTIONS,
        analysisRuns: [] as AnalysisRun[],
        notify,
      }),
    )
    await flush()
    expect(container.textContent ?? '').toContain('explicit project consent')
    expect(button(/Run AI Review/).disabled).toBe(true)
    const checkbox = container.querySelector<HTMLInputElement>('input[type="checkbox"]')!
    expect(checkbox.checked).toBe(false)
    click(checkbox)
    await flush()
    expect(updateSpy).toHaveBeenCalledWith('p1', { ai_enabled: true })
  })
})
