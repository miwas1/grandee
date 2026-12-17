import { useCallback, useMemo } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import { useInvalidateTakeoff } from '../api/queries'
import type {
  BillGenerationResult,
  BOQItem,
  Entity,
  EntityActionResponse,
  EntityCreate,
  EntityPatch,
  MergeEntitiesResponse,
  MergeItemsResponse,
  ReassignEntitiesResponse,
  SplitEntityResponse,
  SplitItemResponse,
} from '../api/types'
import type { ToastKind } from '../components/ui'

function errorText(cause: unknown, fallback: string): string {
  return cause instanceof Error ? cause.message : fallback
}

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`
}

/**
 * Every Day 3 takeoff mutation (bill generation, row operations and entity
 * corrections). Each success refreshes the bill, sheet entities, breakdowns,
 * review queues and classifications through the shared invalidation helper,
 * driven by the server's `affected_item_ids`.
 */
export function useTakeoffWorkspace(
  projectId: string | null,
  notify: (message: string, kind?: ToastKind) => void,
) {
  const queryClient = useQueryClient()
  const invalidateTakeoff = useInvalidateTakeoff(projectId)

  const onError = useCallback(
    (cause: unknown, fallback = 'The change could not be saved.') => {
      notify(errorText(cause, fallback), 'error')
    },
    [notify],
  )

  const replaceCachedEntity = useCallback(
    (updated: Entity) => {
      queryClient.setQueriesData<Entity[]>({ queryKey: ['entities'] }, (current) =>
        current?.map((entity) => (entity.id === updated.id ? { ...entity, ...updated } : entity)),
      )
    },
    [queryClient],
  )

  const updateMutation = useMutation({
    mutationFn: ({ entityId, patch }: { entityId: string; patch: EntityPatch }) =>
      api.updateEntity(entityId, patch),
    onMutate: ({ entityId, patch }) => {
      // Show a dragged or nudged marker at once; the server confirms.
      queryClient.setQueriesData<Entity[]>({ queryKey: ['entities'] }, (current) =>
        current?.map((entity) =>
          entity.id === entityId ? { ...entity, ...(patch as Partial<Entity>) } : entity,
        ),
      )
    },
    onSuccess: (updated) => {
      replaceCachedEntity(updated)
      void invalidateTakeoff(updated.affected_item_ids)
    },
    onError: (cause) => {
      onError(cause)
      void invalidateTakeoff()
    },
  })

  const createMutation = useMutation({
    mutationFn: ({ sheetId, body }: { sheetId: string; body: EntityCreate }) =>
      api.createEntity(sheetId, body),
    onSuccess: (entity) => {
      queryClient.setQueryData<Entity[]>(['entities', entity.sheet_id], (current) =>
        current ? [...current.filter((row) => row.id !== entity.id), entity] : current,
      )
      void invalidateTakeoff(entity.affected_item_ids)
    },
    onError: (cause) => onError(cause, 'The marker could not be added.'),
  })

  const actionMutation = useMutation({
    mutationFn: ({
      entityId,
      action,
      reason,
    }: {
      entityId: string
      action: 'confirm' | 'reject' | 'restore'
      reason?: string
    }) => {
      if (action === 'confirm') return api.confirmEntity(entityId)
      if (action === 'reject') return api.rejectEntity(entityId, reason ?? '')
      return api.restoreEntity(entityId)
    },
    onSuccess: (result: EntityActionResponse) => {
      void invalidateTakeoff(result.affected_item_ids)
      const message =
        result.action === 'confirm'
          ? 'Occurrence confirmed.'
          : result.action === 'reject'
            ? 'Occurrence rejected. It stays as evidence and no longer counts.'
            : 'Occurrence restored to unverified.'
      notify(message, 'info')
    },
    onError: (cause) => onError(cause, 'The occurrence could not be updated.'),
  })

  const bulkMutation = useMutation({
    mutationFn: (body: { entity_ids: string[]; action: 'confirm' | 'reject' | 'restore'; reason?: string }) =>
      api.bulkEntities(body),
    onSuccess: (result) => {
      void invalidateTakeoff(result.affected_item_ids)
      notify(
        result.action === 'confirm'
          ? `${plural(result.count, 'occurrence')} confirmed.`
          : result.action === 'reject'
            ? `${plural(result.count, 'occurrence')} rejected. They stay as evidence and no longer count.`
            : `${plural(result.count, 'occurrence')} restored to unverified.`,
        'info',
      )
    },
    onError: (cause) => onError(cause, 'The occurrences could not be updated.'),
  })

  const mergeEntitiesMutation = useMutation({
    mutationFn: ({ keepId, absorbIds }: { keepId: string; absorbIds: string[] }) =>
      api.mergeEntities({ keep_id: keepId, absorb_ids: absorbIds }),
    onSuccess: (result: MergeEntitiesResponse) => {
      replaceCachedEntity(result.keep)
      void invalidateTakeoff(result.affected_item_ids)
      notify(`Merged ${plural(result.merged_count, 'occurrence')} into ${result.keep.reference}.`, 'info')
    },
    onError: (cause) => onError(cause, 'The occurrences could not be merged.'),
  })

  const splitEntityMutation = useMutation({
    mutationFn: ({
      entityId,
      parts,
      bboxes,
    }: {
      entityId: string
      parts?: number
      bboxes?: number[][]
    }) => api.splitEntity(entityId, { parts, bboxes }),
    onSuccess: (result: SplitEntityResponse) => {
      void invalidateTakeoff(result.affected_item_ids)
      notify(`Split into ${result.new_entity_ids.length + 1} occurrences.`, 'info')
    },
    onError: (cause) => onError(cause, 'The occurrence could not be split.'),
  })

  const generateBillMutation = useMutation({
    mutationFn: () => {
      if (!projectId) throw new Error('Open a project before generating a bill.')
      return api.generateBill(projectId)
    },
    onSuccess: (result: BillGenerationResult) => {
      void invalidateTakeoff(result.affected_item_ids)
      const parts = [
        `${result.created_items} created`,
        `${result.updated_items} updated`,
        `${result.removed_items} removed`,
        `${result.assigned} assigned`,
      ]
      if (result.conflicts) parts.push(`${result.conflicts} conflict${result.conflicts === 1 ? '' : 's'}`)
      notify(`Bill regenerated: ${parts.join(' · ')}.`, 'info')
    },
    onError: (cause) => onError(cause, 'The bill could not be regenerated.'),
  })

  const mergeItemsMutation = useMutation({
    mutationFn: ({ targetId, sourceIds }: { targetId: string; sourceIds: string[] }) =>
      api.mergeItems(targetId, sourceIds),
    onSuccess: (result: MergeItemsResponse) => {
      void invalidateTakeoff(result.affected_item_ids)
      notify(
        `Merged ${plural(result.merged_source_ids.length, 'row')} into ${result.item.code || 'the target row'}.`,
        'info',
      )
    },
    onError: (cause) => onError(cause, 'The rows could not be merged.'),
  })

  const splitItemMutation = useMutation({
    mutationFn: ({
      itemId,
      entityIds,
      description,
    }: {
      itemId: string
      entityIds: string[]
      description?: string
    }) => api.splitItem(itemId, { entity_ids: entityIds, description }),
    onSuccess: (result: SplitItemResponse) => {
      void invalidateTakeoff(result.affected_item_ids)
      notify(
        `Split ${plural(result.moved_entity_ids.length, 'occurrence')} into new row ${result.new_item.code}.`,
        'info',
      )
    },
    onError: (cause) => onError(cause, 'The occurrences could not be split into a new row.'),
  })

  const reassignMutation = useMutation({
    mutationFn: ({ targetId, entityIds }: { targetId: string; entityIds: string[] }) =>
      api.reassignEntities(targetId, entityIds),
    onSuccess: (result: ReassignEntitiesResponse) => {
      void invalidateTakeoff(result.affected_item_ids)
      notify(
        `Moved ${plural(result.moved_entity_ids.length, 'occurrence')} to ${result.item.code || 'the target row'}.`,
        'info',
      )
    },
    onError: (cause) => onError(cause, 'The occurrences could not be moved.'),
  })

  const verifyItemMutation = useMutation({
    mutationFn: (itemId: string) => api.verifyItem(itemId),
    onSuccess: (item: BOQItem) => {
      void invalidateTakeoff([item.id])
      notify('Quantity verified against the linked evidence.', 'info')
    },
    onError: (cause) => onError(cause, 'The quantity could not be verified.'),
  })

  const updateMutate = updateMutation.mutateAsync
  const createMutate = createMutation.mutateAsync
  const actionMutate = actionMutation.mutateAsync
  const bulkMutate = bulkMutation.mutateAsync
  const mergeEntitiesMutate = mergeEntitiesMutation.mutateAsync
  const splitEntityMutate = splitEntityMutation.mutateAsync
  const generateBillMutate = generateBillMutation.mutateAsync
  const mergeItemsMutate = mergeItemsMutation.mutateAsync
  const splitItemMutate = splitItemMutation.mutateAsync
  const reassignMutate = reassignMutation.mutateAsync
  const verifyItemMutate = verifyItemMutation.mutateAsync

  const updateEntity = useCallback(
    (entityId: string, patch: EntityPatch) => updateMutate({ entityId, patch }),
    [updateMutate],
  )
  const createEntity = useCallback(
    (sheetId: string, body: EntityCreate) => createMutate({ sheetId, body }),
    [createMutate],
  )
  const confirmEntity = useCallback(
    (entityId: string) => actionMutate({ entityId, action: 'confirm' }),
    [actionMutate],
  )
  const rejectEntity = useCallback(
    (entityId: string, reason: string) => actionMutate({ entityId, action: 'reject', reason }),
    [actionMutate],
  )
  const restoreEntity = useCallback(
    (entityId: string) => actionMutate({ entityId, action: 'restore' }),
    [actionMutate],
  )
  const bulkEntities = useCallback(
    (body: { entity_ids: string[]; action: 'confirm' | 'reject' | 'restore'; reason?: string }) =>
      bulkMutate(body),
    [bulkMutate],
  )
  const mergeEntities = useCallback(
    (keepId: string, absorbIds: string[]) => mergeEntitiesMutate({ keepId, absorbIds }),
    [mergeEntitiesMutate],
  )
  const splitEntity = useCallback(
    (entityId: string, body: { parts?: number; bboxes?: number[][] }) =>
      splitEntityMutate({ entityId, ...body }),
    [splitEntityMutate],
  )
  const generateBill = useCallback(() => generateBillMutate(), [generateBillMutate])
  const mergeItems = useCallback(
    (targetId: string, sourceIds: string[]) => mergeItemsMutate({ targetId, sourceIds }),
    [mergeItemsMutate],
  )
  const splitItem = useCallback(
    (itemId: string, entityIds: string[], description?: string) =>
      splitItemMutate({ itemId, entityIds, description }),
    [splitItemMutate],
  )
  const reassignEntities = useCallback(
    (targetId: string, entityIds: string[]) => reassignMutate({ targetId, entityIds }),
    [reassignMutate],
  )
  const verifyItem = useCallback(
    (itemId: string) => verifyItemMutate(itemId),
    [verifyItemMutate],
  )

  const busy = useMemo(
    () =>
      [
        updateMutation,
        createMutation,
        actionMutation,
        bulkMutation,
        mergeEntitiesMutation,
        splitEntityMutation,
        generateBillMutation,
        mergeItemsMutation,
        splitItemMutation,
        reassignMutation,
        verifyItemMutation,
      ].some((mutation) => mutation.isPending),
    [
      updateMutation,
      createMutation,
      actionMutation,
      bulkMutation,
      mergeEntitiesMutation,
      splitEntityMutation,
      generateBillMutation,
      mergeItemsMutation,
      splitItemMutation,
      reassignMutation,
      verifyItemMutation,
    ],
  )

  return {
    busy,
    updateEntity,
    createEntity,
    confirmEntity,
    rejectEntity,
    restoreEntity,
    bulkEntities,
    mergeEntities,
    splitEntity,
    generateBill,
    mergeItems,
    splitItem,
    reassignEntities,
    verifyItem,
  }
}

export type TakeoffWorkspace = ReturnType<typeof useTakeoffWorkspace>
