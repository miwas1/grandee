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
}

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
  return useCallback(() => {
    queryClient.invalidateQueries({ queryKey: queryKeys.projects })
    queryClient.invalidateQueries({ queryKey: ['project'] })
    queryClient.invalidateQueries({ queryKey: ['boq'] })
    queryClient.invalidateQueries({ queryKey: ['entities'] })
    queryClient.invalidateQueries({ queryKey: ['project-entities'] })
    queryClient.invalidateQueries({ queryKey: ['item-summary'] })
    if (projectId) {
      queryClient.invalidateQueries({ queryKey: queryKeys.history(projectId) })
    }
  }, [queryClient, projectId])
}
