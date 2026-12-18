import { useCallback } from 'react'
import { useIsMutating, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'

import { pendingRegionSheets } from '../lib/analysis'
import { api } from './client'
import type { BOQ } from './types'

export const queryKeys = {
  projects: ['projects'] as const,
  project: (projectId: string) => ['project', projectId] as const,
  boq: (projectId: string) => ['boq', projectId] as const,
  entityTypes: ['entity-types'] as const,
  entities: (sheetId: string) => ['entities', sheetId] as const,
  projectEntities: (projectId: string) => ['project-entities', projectId] as const,
  history: (projectId: string) => ['history', projectId] as const,
  itemSummary: (itemId: string) => ['item-summary', itemId] as const,
  grids: (sheetId: string) => ['grids', sheetId] as const,
  gridDiagnostics: (runId: string) => ['grid-diagnostics', runId] as const,
  coverage: (sheetId: string) => ['grid-coverage', sheetId] as const,
  sheetReferences: (sheetId: string) => ['sheet-references', sheetId] as const,
  entityReferences: (entityId: string) => ['entity-references', entityId] as const,
  itemReferences: (itemId: string) => ['item-references', itemId] as const,
  gridVersions: (sheetId: string) => ['grid-versions', sheetId] as const,
  referenceIssues: (projectId: string) => ['reference-issues', projectId] as const,
  annotationSets: (drawingId: string) => ['annotation-sets', drawingId] as const,
  annotationSet: (setId: string) => ['annotation-set', setId] as const,
  sheetDetectors: (sheetId: string) => ['sheet-detectors', sheetId] as const,
  detectionRun: (runId: string) => ['detection-run', runId] as const,
  detectionReview: (runId: string) => ['detection-review', runId] as const,
  symbolTemplates: (projectId: string) => ['symbol-templates', projectId] as const,
  similaritySettings: (projectId: string) => ['similarity-settings', projectId] as const,
  // Day 3 takeoff integration
  analysisOptions: (projectId: string) => ['analysis-options', projectId] as const,
  analysisRuns: (projectId: string) => ['analysis-runs', projectId] as const,
  analysisRun: (runId: string) => ['analysis-run', runId] as const,
  breakdown: (itemId: string) => ['breakdown', itemId] as const,
  classification: (projectId: string, groupBy = 'category,subtype') =>
    ['classification', projectId, groupBy] as const,
  review: (projectId: string) => ['review', projectId] as const,
}

/** Every query that shows grid references; refreshed after any grid or marker change. */
export const REFERENCE_KEYS: readonly (readonly string[])[] = [
  ['sheet-references'],
  ['entity-references'],
  ['item-references'],
  ['grid-versions'],
  ['grid-coverage'],
  ['boq'],
]

/** Queries refreshed after any Day 3 mutation that returns affected_item_ids. */
export const TAKEOFF_KEYS: readonly (readonly string[])[] = [
  ['boq'],
  ['entities'],
  ['project-entities'],
  ['item-summary'],
  ['breakdown'],
  ['review'],
  ['classification'],
  ['analysis-run'],
  ['analysis-runs'],
  ['analysis-options'],
  ['project'],
  // Day 6: measured-BOQ views depend on occurrences too (review badge,
  // contributions card, measurement sheets and wall lists).
  ['review-panel'],
  ['contributions'],
  ['item-measurements'],
  ['measure-walls'],
  ['wall-runs'],
  ...REFERENCE_KEYS,
]

/** Per-row queries refreshed after the bill itself has been refetched. */
const TAKEOFF_ROW_KEYS = new Set(['breakdown', 'item-summary'])
const TAKEOFF_CORE_KEYS = TAKEOFF_KEYS.filter((key) => !TAKEOFF_ROW_KEYS.has(String(key[0])))

export function useProjects() {
  return useQuery({
    queryKey: queryKeys.projects,
    queryFn: api.listProjects,
    refetchOnWindowFocus: false,
  })
}

export function useProject(projectId: string | null) {
  return useQuery({
    queryKey: queryKeys.project(projectId ?? 'none'),
    queryFn: () => api.getProject(projectId as string),
    enabled: Boolean(projectId),
    refetchOnWindowFocus: false,
  })
}

export function useBoq(projectId: string | null) {
  return useQuery({
    queryKey: queryKeys.boq(projectId ?? 'none'),
    queryFn: () => api.getBoq(projectId as string),
    enabled: Boolean(projectId),
    refetchOnWindowFocus: false,
  })
}

export function useEntityTypes() {
  return useQuery({
    queryKey: queryKeys.entityTypes,
    queryFn: api.listEntityTypes,
    staleTime: 60_000,
  })
}

export function useSheetEntities(sheetId: string | null) {
  return useQuery({
    queryKey: queryKeys.entities(sheetId ?? 'none'),
    queryFn: () => api.listSheetEntities(sheetId as string),
    enabled: Boolean(sheetId),
    refetchOnWindowFocus: false,
  })
}

export function useHistoryStatus(projectId: string | null) {
  return useQuery({
    queryKey: queryKeys.history(projectId ?? 'none'),
    queryFn: () => api.historyStatus(projectId as string),
    enabled: Boolean(projectId),
    refetchOnWindowFocus: false,
  })
}

export function useItemSummary(itemId: string | null) {
  return useQuery({
    queryKey: queryKeys.itemSummary(itemId ?? 'none'),
    queryFn: () => api.getItemSummary(itemId as string),
    enabled: Boolean(itemId),
    refetchOnWindowFocus: false,
  })
}

export function useSaving() {
  return useIsMutating() > 0
}

export function useInvalidateWorkspace(projectId: string | null) {
  const queryClient = useQueryClient()
  return useCallback(async () => {
    const keys: readonly (readonly string[])[] = [
      queryKeys.projects,
      ['project'],
      ['boq'],
      ['entities'],
      ['project-entities'],
      ['item-summary'],
      ...REFERENCE_KEYS,
      ...(projectId ? [queryKeys.history(projectId)] : []),
    ]
    await Promise.all(keys.map((queryKey) => queryClient.invalidateQueries({ queryKey })))
  }, [queryClient, projectId])
}

export function useSheetGrids(sheetId: string | null, enabled = true) {
  return useQuery({
    queryKey: queryKeys.grids(sheetId ?? 'none'),
    queryFn: () => api.getGrids(sheetId as string),
    enabled: Boolean(sheetId) && enabled,
    refetchOnWindowFocus: false,
  })
}

export function useGridDiagnostics(runId: string | null, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.gridDiagnostics(runId ?? 'none'),
    queryFn: () => api.gridDiagnostics(runId as string),
    enabled: Boolean(runId) && enabled,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  })
}

export function useInvalidateReferences() {
  const queryClient = useQueryClient()
  return useCallback(
    () => Promise.all(REFERENCE_KEYS.map((queryKey) => queryClient.invalidateQueries({ queryKey }))),
    [queryClient],
  )
}

/**
 * Refresh everything a takeoff mutation can change: the bill, sheet entities,
 * item breakdowns, the review workspace, classifications and analysis runs.
 * Call after any endpoint that returns `affected_item_ids`.
 *
 * The bill is refetched first. Breakdowns and item summaries are then
 * refreshed only for rows that still exist in the fresh bill: a row that was
 * merged away or deleted would otherwise be requested (and answer 404) while
 * its panel is still mounted.
 */
export function useInvalidateTakeoff(projectId: string | null) {
  const queryClient = useQueryClient()
  return useCallback(
    async (affectedItemIds?: readonly string[]) => {
      const coreKeys: readonly (readonly string[])[] = [
        ...TAKEOFF_CORE_KEYS,
        ...(projectId ? [queryKeys.history(projectId)] : []),
      ]
      await Promise.all(coreKeys.map((queryKey) => queryClient.invalidateQueries({ queryKey })))
      const boq = projectId
        ? queryClient.getQueryData<BOQ>(queryKeys.boq(projectId))
        : undefined
      if (!boq) {
        // No cached bill to filter by: refresh the per-row queries broadly.
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: ['breakdown'] }),
          queryClient.invalidateQueries({ queryKey: ['item-summary'] }),
        ])
        return
      }
      const liveIds = new Set(
        boq.sections.flatMap((section) => section.items.map((item) => item.id)),
      )
      const ids = new Set<string>()
      for (const id of liveIds) ids.add(id)
      for (const id of affectedItemIds ?? []) if (liveIds.has(id)) ids.add(id)
      await Promise.all(
        Array.from(ids).flatMap((itemId) => [
          queryClient.invalidateQueries({ queryKey: queryKeys.breakdown(itemId) }),
          queryClient.invalidateQueries({ queryKey: queryKeys.itemSummary(itemId) }),
        ]),
      )
    },
    [queryClient, projectId],
  )
}

/**
 * Finding plan regions on pages the server has not seen takes seconds each, so
 * a large set answers in steps: sheets still being worked on are marked
 * pending and the query refetches until none are left.
 */
export function useAnalysisOptions(
  projectId: string | null,
  enabled: boolean,
  prioritySheetId: string | null = null,
) {
  return useQuery({
    queryKey: queryKeys.analysisOptions(projectId ?? 'none'),
    queryFn: () => api.getAnalysisOptions(projectId as string, prioritySheetId),
    enabled: Boolean(projectId) && enabled,
    refetchOnWindowFocus: false,
    refetchInterval: (query) => (pendingRegionSheets(query.state.data) > 0 ? 400 : false),
  })
}

export function useAnalysisRuns(projectId: string | null, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.analysisRuns(projectId ?? 'none'),
    queryFn: () => api.listAnalysisRuns(projectId as string),
    enabled: Boolean(projectId) && enabled,
    refetchOnWindowFocus: false,
  })
}

export function useItemBreakdown(itemId: string | null, enabled = true) {
  return useQuery({
    queryKey: queryKeys.breakdown(itemId ?? 'none'),
    queryFn: () => api.getItemBreakdown(itemId as string),
    enabled: Boolean(itemId) && enabled,
    refetchOnWindowFocus: false,
  })
}

/**
 * Breakdowns for every bill row that has linked or rejected occurrences, so
 * each row can show its compact drawing and grid references without an
 * endpoint per click. Results are returned in the same order as `itemIds`.
 */
export function useItemBreakdowns(itemIds: string[]) {
  return useQueries({
    queries: itemIds.map((itemId) => ({
      queryKey: queryKeys.breakdown(itemId),
      queryFn: () => api.getItemBreakdown(itemId),
      enabled: Boolean(itemId),
      refetchOnWindowFocus: false,
    })),
  })
}

export function useReviewWorkspace(projectId: string | null, enabled = true) {
  return useQuery({
    queryKey: queryKeys.review(projectId ?? 'none'),
    queryFn: () => api.getReview(projectId as string),
    enabled: Boolean(projectId) && enabled,
    refetchOnWindowFocus: false,
  })
}

export function useClassification(projectId: string | null, groupBy = 'category,subtype', enabled = true) {
  return useQuery({
    queryKey: queryKeys.classification(projectId ?? 'none', groupBy),
    queryFn: () => api.getClassification(projectId as string, groupBy),
    enabled: Boolean(projectId) && enabled,
    refetchOnWindowFocus: false,
  })
}

export function useCoverage(sheetId: string | null, enabled = true) {
  return useQuery({
    queryKey: queryKeys.coverage(sheetId ?? 'none'),
    queryFn: () => api.gridCoverage(sheetId as string),
    enabled: Boolean(sheetId) && enabled,
    refetchOnWindowFocus: false,
  })
}

export function useSheetReferences(sheetId: string | null) {
  return useQuery({
    queryKey: queryKeys.sheetReferences(sheetId ?? 'none'),
    queryFn: () => api.sheetReferences(sheetId as string),
    enabled: Boolean(sheetId),
    refetchOnWindowFocus: false,
  })
}

export function useEntityReferences(entityId: string | null) {
  return useQuery({
    queryKey: queryKeys.entityReferences(entityId ?? 'none'),
    queryFn: () => api.entityReferences(entityId as string),
    enabled: Boolean(entityId),
    refetchOnWindowFocus: false,
  })
}

export function useItemReferences(itemId: string | null) {
  return useQuery({
    queryKey: queryKeys.itemReferences(itemId ?? 'none'),
    queryFn: () => api.itemReferences(itemId as string),
    enabled: Boolean(itemId),
    refetchOnWindowFocus: false,
  })
}

export function useGridVersions(sheetId: string | null, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.gridVersions(sheetId ?? 'none'),
    queryFn: () => api.gridVersions(sheetId as string),
    enabled: Boolean(sheetId) && enabled,
    refetchOnWindowFocus: false,
  })
}

export function useReferenceIssues(projectId: string | null) {
  return useQuery({
    queryKey: queryKeys.referenceIssues(projectId ?? 'none'),
    queryFn: () => api.referenceIssues(projectId as string),
    enabled: Boolean(projectId),
    refetchOnWindowFocus: false,
  })
}
