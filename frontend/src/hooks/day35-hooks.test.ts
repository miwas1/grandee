// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import { queryKeys, useInvalidateTakeoff } from '../api/queries'
import { useAnalysisWorkspace, type AnalysisWorkspace } from './useAnalysisWorkspace'
import { useSimilarityWorkspace, type SimilarityWorkspace } from './useSimilarityWorkspace'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      ...actual.api,
      getAnalysisOptions: vi.fn(),
      listAnalysisRuns: vi.fn(),
      getAnalysisRun: vi.fn(),
      advanceAnalysisRun: vi.fn(),
      listSymbolTemplates: vi.fn(),
      similaritySettings: vi.fn(),
      createSymbolTemplate: vi.fn(),
      startSimilaritySearch: vi.fn(),
      advanceSimilaritySearch: vi.fn(),
      updateSimilaritySettings: vi.fn(),
    },
  }
})

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
  vi.clearAllMocks()
})

afterEach(() => {
  act(() => root.unmount())
  container.remove()
})

async function flush(rounds = 6) {
  for (let index = 0; index < rounds; index++) {
    await act(async () => {
      await Promise.resolve()
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

const options = {
  project_id: 'p1',
  drawings: [],
  sheets: [],
  categories: ['door', 'window'],
  category_labels: { door: 'Door', window: 'Window' },
  detectors: [],
  default_detectors: ['A'],
  ensemble: { key: 'G', name: 'Ensemble', version: '1', always: true },
  min_score_default: 0.5,
  auto_apply_default: false,
  generate_boq_default: false,
  ai: { available: false, enabled: false, reason: '' },
}

const completedRun = (id: string) => ({
  id,
  project_id: 'p1',
  status: 'completed',
  config: {},
  progress: { sheets_total: 0, sheets_done: 0, fraction: 1, current_sheet_id: null, current_stage: '', message: '' },
  summary: {},
  error: '',
  changes: [],
  regions: [],
  timings: {},
  created_at: '',
  started_at: null,
  finished_at: null,
  applied_at: null,
  is_active: false,
})

describe('Day 3.5 frontend invalidation and polling cleanup', () => {
  it('takeoff invalidation refreshes breakdown and review caches', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const spy = vi.spyOn(client, 'invalidateQueries')
    let invalidate: ReturnType<typeof useInvalidateTakeoff> | null = null
    function Probe() {
      invalidate = useInvalidateTakeoff('p1')
      return null
    }
    act(() => {
      root.render(createElement(QueryClientProvider, { client }, createElement(Probe)))
    })
    await act(async () => {
      await invalidate?.()
    })
    const keys = spy.mock.calls.map(([filters]) => JSON.stringify(filters?.queryKey))
    expect(keys.some((key) => key?.includes('"review"'))).toBe(true)
    expect(keys.some((key) => key?.includes('"breakdown"'))).toBe(true)
    expect(keys.some((key) => key?.includes('"item-summary"'))).toBe(true)
    expect(queryKeys.review('p1')[0]).toBe('review')
  })

  it('openRun ignores a stale analysis response after a newer openRun', async () => {
    const first = deferred<ReturnType<typeof completedRun>>()
    const second = deferred<ReturnType<typeof completedRun>>()
    vi.mocked(api.getAnalysisOptions).mockResolvedValue(options as never)
    vi.mocked(api.listAnalysisRuns).mockResolvedValue({ runs: [] } as never)
    vi.mocked(api.getAnalysisRun)
      .mockReturnValueOnce(first.promise as never)
      .mockReturnValueOnce(second.promise as never)
    let workspace: AnalysisWorkspace | null = null
    function Probe() {
      workspace = useAnalysisWorkspace('p1', null, () => {})
      return null
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    act(() => {
      root.render(createElement(QueryClientProvider, { client }, createElement(Probe)))
    })
    await flush()
    act(() => {
      void workspace?.openRun('r1')
    })
    act(() => {
      void workspace?.openRun('r2')
    })
    await act(async () => {
      second.resolve(completedRun('r2'))
      await Promise.resolve()
    })
    await flush()
    expect(workspace?.run?.id).toBe('r2')
    await act(async () => {
      first.resolve(completedRun('r1'))
      await Promise.resolve()
    })
    await flush()
    expect(workspace?.run?.id).toBe('r2')
    expect(workspace?.runLoading).toBe(false)
  })

  it('closing Find Similar cancels its advance loop and ignores the in-flight response', async () => {
    const pending = deferred<{ id: string; status: string; matches: never[]; progress: never; stats: never; sheet_errors: never; template_version: number }>()
    vi.mocked(api.listSymbolTemplates).mockResolvedValue({ templates: [] } as never)
    vi.mocked(api.similaritySettings).mockResolvedValue({ training_consent: false } as never)
    vi.mocked(api.createSymbolTemplate).mockResolvedValue({
      id: 't1',
      project_id: 'p1',
      name: 'Template',
      category: 'door',
      entity_type_id: null,
      entity_type_code: null,
      boq_item_id: null,
      boq_item_code: null,
      boq_item_description: null,
      dpi: 150,
      version: 1,
      created_at: '',
      updated_at: '',
      examples: [],
      positive_count: 1,
      negative_count: 0,
    } as never)
    vi.mocked(api.startSimilaritySearch).mockResolvedValue({
      id: 's1',
      status: 'running',
      matches: [],
      progress: { sheets_total: 1, sheets_done: 0, fraction: 0, current_sheet_id: null },
      stats: {},
      sheet_errors: {},
      template_version: 1,
      scope: 'sheet',
      duration_s: 0,
      display_threshold: 0.4,
      store_floor: 0.4,
    } as never)
    vi.mocked(api.advanceSimilaritySearch).mockReturnValue(pending.promise as never)
    let workspace: SimilarityWorkspace | null = null
    function Probe() {
      workspace = useSimilarityWorkspace('p1', 'sh1', () => {})
      return null
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    act(() => {
      root.render(createElement(QueryClientProvider, { client }, createElement(Probe)))
    })
    await flush()
    act(() => {
      workspace?.selectBox('sh1', [0.1, 0.1, 0.2, 0.2])
      workspace?.setPanelOpen(true)
    })
    await act(async () => {
      await workspace?.startSearch()
    })
    await flush()
    expect(api.advanceSimilaritySearch).toHaveBeenCalledTimes(1)
    expect(workspace?.running).toBe(true)
    act(() => {
      workspace?.setPanelOpen(false)
    })
    expect(workspace?.running).toBe(false)
    await act(async () => {
      pending.resolve({
        id: 's1',
        status: 'running',
        matches: [],
        progress: { sheets_total: 1, sheets_done: 1, fraction: 1, current_sheet_id: null },
        stats: {},
        sheet_errors: {},
        template_version: 1,
      } as never)
      await Promise.resolve()
    })
    await flush()
    expect(api.advanceSimilaritySearch).toHaveBeenCalledTimes(1)
    expect(workspace?.running).toBe(false)
  })
})
