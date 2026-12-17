import { useCallback, useMemo } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'

import { api } from '../api/client'
import {
  queryKeys,
  useInvalidateTakeoff,
  useReviewWorkspace as useReviewQuery,
} from '../api/queries'
import type {
  AnalysisRegionStatus,
  Entity,
  EntityActionResponse,
  EntityPatch,
  MergeEntitiesResponse,
  ReviewWorkspace,
} from '../api/types'
import type { ToastKind } from '../components/ui'

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`
}

function errorText(cause: unknown, fallback: string): string {
  return cause instanceof Error ? cause.message : fallback
}

/**
 * Every occurrence in the project, cached alongside the review queues so the
 * panel can show an entity's current tag and frame it on the drawing.
 */
export function useProjectEntities(projectId: string | null, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.projectEntities(projectId ?? 'none'),
    queryFn: () => api.listProjectEntities(projectId as string),
    enabled: Boolean(projectId) && enabled,
    refetchOnWindowFocus: false,
  })
}

/**
 * Review workspace data and actions: the queues and completion header, plus
 * confirm / reject / restore (single when one occurrence, bulk for a duplicate
 * pair), merge duplicates, edit tag, reclassify and region coverage status.
 * Every success refreshes the review queues, bill, breakdowns, sheet entities,
 * classifications and analysis regions through the shared invalidation helper.
 */
export function useReviewWorkspace(
  projectId: string | null,
  enabled: boolean,
  notify: (message: string, kind?: ToastKind) => void,
) {
  const query = useReviewQuery(projectId, enabled)
  const entitiesQuery = useProjectEntities(projectId, enabled)
  const invalidateTakeoff = useInvalidateTakeoff(projectId)

  const onError = useCallback(
    (cause: unknown, fallback: string) => {
      notify(errorText(cause, fallback), 'error')
    },
    [notify],
  )

  const confirmMutation = useMutation({
    mutationFn: (ids: string[]) =>
      ids.length === 1
        ? api.confirmEntity(ids[0])
        : api.bulkEntities({ entity_ids: ids, action: 'confirm' }),
    onSuccess: (result: EntityActionResponse) => {
      void invalidateTakeoff(result.affected_item_ids)
      notify(
        result.count === 1
          ? 'Occurrence confirmed.'
          : `${plural(result.count, 'occurrence')} confirmed.`,
        'info',
      )
    },
    onError: (cause) => onError(cause, 'The occurrence could not be confirmed.'),
  })

  const rejectMutation = useMutation({
    mutationFn: ({ ids, reason }: { ids: string[]; reason: string }) =>
      ids.length === 1
        ? api.rejectEntity(ids[0], reason)
        : api.bulkEntities({ entity_ids: ids, action: 'reject', reason }),
    onSuccess: (result: EntityActionResponse) => {
      void invalidateTakeoff(result.affected_item_ids)
      notify(
        result.count === 1
          ? 'Occurrence rejected. It stays as evidence and no longer counts.'
          : `${plural(result.count, 'occurrence')} rejected. They stay as evidence and no longer count.`,
        'info',
      )
    },
    onError: (cause) => onError(cause, 'The occurrence could not be rejected.'),
  })

  const restoreMutation = useMutation({
    mutationFn: (ids: string[]) =>
      ids.length === 1
        ? api.restoreEntity(ids[0])
        : api.bulkEntities({ entity_ids: ids, action: 'restore' }),
    onSuccess: (result: EntityActionResponse) => {
      void invalidateTakeoff(result.affected_item_ids)
      notify(
        result.count === 1
          ? 'Occurrence restored to unverified.'
          : `${plural(result.count, 'occurrence')} restored to unverified.`,
        'info',
      )
    },
    onError: (cause) => onError(cause, 'The occurrence could not be restored.'),
  })

  const mergeMutation = useMutation({
    mutationFn: ({ keepId, absorbIds }: { keepId: string; absorbIds: string[] }) =>
      api.mergeEntities({ keep_id: keepId, absorb_ids: absorbIds }),
    onSuccess: (result: MergeEntitiesResponse) => {
      void invalidateTakeoff(result.affected_item_ids)
      notify(`Merged ${plural(result.merged_count, 'occurrence')} into ${result.keep.reference}.`, 'info')
    },
    onError: (cause) => onError(cause, 'The occurrences could not be merged.'),
  })

  const updateMutation = useMutation({
    mutationFn: ({ entityId, patch }: { entityId: string; patch: EntityPatch; message: string }) =>
      api.updateEntity(entityId, patch),
    onSuccess: (updated: Entity, variables) => {
      void invalidateTakeoff(updated.affected_item_ids)
      notify(variables.message, 'info')
    },
    onError: (cause) => onError(cause, 'The occurrence could not be updated.'),
  })

  const regionMutation = useMutation({
    mutationFn: ({ regionId, status }: { regionId: string; status: AnalysisRegionStatus }) =>
      api.updateAnalysisRegion(regionId, { status }),
    onSuccess: (result, variables) => {
      void invalidateTakeoff(result.affected_item_ids)
      notify(
        variables.status === 'no_entities'
          ? 'Region marked as having no entities.'
          : 'Region marked reviewed.',
        'info',
      )
    },
    onError: (cause) => onError(cause, 'The region could not be updated.'),
  })

  const confirmMutate = confirmMutation.mutateAsync
  const rejectMutate = rejectMutation.mutateAsync
  const restoreMutate = restoreMutation.mutateAsync
  const mergeMutate = mergeMutation.mutateAsync
  const updateMutate = updateMutation.mutateAsync
  const regionMutate = regionMutation.mutateAsync

  const confirm = useCallback((ids: string[]) => confirmMutate(ids), [confirmMutate])
  const reject = useCallback(
    (ids: string[], reason = '') => rejectMutate({ ids, reason }),
    [rejectMutate],
  )
  const restore = useCallback((ids: string[]) => restoreMutate(ids), [restoreMutate])
  const merge = useCallback(
    (keepId: string, absorbIds: string[]) => mergeMutate({ keepId, absorbIds }),
    [mergeMutate],
  )
  const setTag = useCallback(
    (entityId: string, tag: string) =>
      updateMutate({
        entityId,
        patch: { tag },
        message: tag ? `Tag saved as ${tag}.` : 'Tag cleared.',
      }),
    [updateMutate],
  )
  const reclassify = useCallback(
    (entityId: string, entityTypeId: string, label: string) =>
      updateMutate({
        entityId,
        patch: { entity_type_id: entityTypeId },
        message: `Reclassified as ${label}.`,
      }),
    [updateMutate],
  )
  const markRegion = useCallback(
    (regionId: string, status: AnalysisRegionStatus) => regionMutate({ regionId, status }),
    [regionMutate],
  )

  const busy = useMemo(
    () =>
      [
        confirmMutation,
        rejectMutation,
        restoreMutation,
        mergeMutation,
        updateMutation,
        regionMutation,
      ].some((mutation) => mutation.isPending),
    [
      confirmMutation,
      rejectMutation,
      restoreMutation,
      mergeMutation,
      updateMutation,
      regionMutation,
    ],
  )

  const entities = useMemo(() => entitiesQuery.data ?? [], [entitiesQuery.data])

  return {
    workspace: query.data as ReviewWorkspace | undefined,
    loading: query.isLoading && !query.data,
    refreshing: query.isFetching && !query.isLoading,
    error: query.error,
    retry: () => query.refetch(),
    entities,
    busy,
    confirm,
    reject,
    restore,
    merge,
    setTag,
    reclassify,
    markRegion,
  }
}

export type ReviewWorkspaceState = ReturnType<typeof useReviewWorkspace>
