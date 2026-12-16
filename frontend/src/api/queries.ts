import { useCallback } from 'react'
import { useIsMutating, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from './client'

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
