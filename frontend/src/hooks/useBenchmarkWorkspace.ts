import { useCallback, useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import { queryKeys } from '../api/queries'
import type {
  AnnotationCategory,
  AnnotationObject,
  AnnotationRegion,
  AnnotationRegionKind,
  AnnotationSetDetail,
  AnnotationTool,
} from '../api/types'
import type { ToastKind } from '../components/ui'

export function useBenchmarkWorkspace(
  drawingId: string,
  sheetId: string,
  notify: (message: string, kind?: ToastKind) => void,
) {
  const queryClient = useQueryClient()
  const [panelOpen, setPanelOpenState] = useState(false)
  const [activeSetId, setActiveSetIdState] = useState<string | null>(null)
  const [tool, setTool] = useState<AnnotationTool>('select')
  const [selectedObjectId, setSelectedObjectId] = useState<string | null>(null)
  const [excludeKind, setExcludeKind] = useState<AnnotationRegionKind>('excluded')

  const storageKey = `grandee.annotationSet.${drawingId}`
  const setActiveSetId = useCallback(
    (value: string | null) => {
      setActiveSetIdState(value)
      if (value) window.localStorage.setItem(storageKey, value)
      else window.localStorage.removeItem(storageKey)
    },
    [storageKey],
  )

  useEffect(() => {
    const stored = window.localStorage.getItem(storageKey)
    setActiveSetIdState(stored)
    setSelectedObjectId(null)
    setTool('select')
  }, [drawingId, storageKey])

  const setsQuery = useQuery({
    queryKey: queryKeys.annotationSets(drawingId),
    queryFn: () => api.listAnnotationSets(drawingId),
    refetchOnWindowFocus: false,
  })

  const sets = setsQuery.data ?? []

  useEffect(() => {
    if (!setsQuery.data) return
    if (activeSetId && sets.some((item) => item.id === activeSetId)) return
    setActiveSetIdState(sets[0]?.id ?? null)
    if (sets[0]) window.localStorage.setItem(storageKey, sets[0].id)
  }, [activeSetId, sets, setsQuery.data, storageKey])

  const detailQuery = useQuery({
    queryKey: queryKeys.annotationSet(activeSetId ?? 'none'),
    queryFn: () => api.getAnnotationSet(activeSetId as string),
    enabled: Boolean(activeSetId),
    refetchOnWindowFocus: false,
  })

  const activeSet: AnnotationSetDetail | null = detailQuery.data ?? null
  const pageRow = useMemo(
    () => activeSet?.pages.find((page) => page.sheet_id === sheetId) ?? null,
    [activeSet, sheetId],
  )
  const objects = pageRow?.objects ?? []
  const regions = pageRow?.regions ?? []
  const selectedObject = objects.find((obj) => obj.id === selectedObjectId) ?? null
  const frozen = activeSet?.status === 'frozen'

  const invalidate = useCallback(async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: queryKeys.annotationSets(drawingId) }),
      activeSetId
        ? queryClient.invalidateQueries({ queryKey: queryKeys.annotationSet(activeSetId) })
        : Promise.resolve(),
    ])
  }, [activeSetId, drawingId, queryClient])

  const onError = useCallback(
    (cause: unknown) =>
      notify(cause instanceof Error ? cause.message : 'The annotation change could not be saved.', 'error'),
    [notify],
  )

  const createSetMutation = useMutation({
    mutationFn: (body: {
      version_label: string
      reviewer?: string
      notes?: string
      origin?: string
      is_ground_truth?: boolean
    }) => api.createAnnotationSet(drawingId, body),
    onSuccess: async (created) => {
      setActiveSetId(created.id)
      await invalidate()
      notify(`Annotation version ${created.version_label} created.`, 'info')
    },
    onError,
  })

  const updateSetMutation = useMutation({
    mutationFn: (patch: Parameters<typeof api.updateAnnotationSet>[1]) =>
      api.updateAnnotationSet(activeSetId as string, patch),
    onSuccess: async (updated) => {
      queryClient.setQueryData(queryKeys.annotationSet(updated.id), updated)
      await invalidate()
    },
    onError,
  })

  const deleteSetMutation = useMutation({
    mutationFn: () => api.deleteAnnotationSet(activeSetId as string),
    onSuccess: async () => {
      setActiveSetId(null)
      setSelectedObjectId(null)
      await invalidate()
      notify('Annotation version deleted.', 'info')
    },
    onError,
  })

  const createObjectMutation = useMutation({
    mutationFn: (body: Parameters<typeof api.createAnnotationObject>[1]) =>
      api.createAnnotationObject(activeSetId as string, body),
    onSuccess: async (created) => {
      await invalidate()
      setSelectedObjectId(created.id)
    },
    onError,
  })

  const updateObjectMutation = useMutation({
    mutationFn: ({ objectId, patch }: { objectId: string; patch: Parameters<typeof api.updateAnnotationObject>[1] }) =>
      api.updateAnnotationObject(objectId, patch),
    onSuccess: invalidate,
    onError,
  })

  const deleteObjectMutation = useMutation({
    mutationFn: (objectId: string) => api.deleteAnnotationObject(objectId),
    onSuccess: async (_data, objectId) => {
      if (selectedObjectId === objectId) setSelectedObjectId(null)
      await invalidate()
    },
    onError,
  })

  const createRegionMutation = useMutation({
    mutationFn: (body: Parameters<typeof api.createAnnotationRegion>[1]) =>
      api.createAnnotationRegion(activeSetId as string, body),
    onSuccess: invalidate,
    onError,
  })

  const deleteRegionMutation = useMutation({
    mutationFn: (regionId: string) => api.deleteAnnotationRegion(regionId),
    onSuccess: invalidate,
    onError,
  })

  const pageStatusMutation = useMutation({
    mutationFn: (status: 'unannotated' | 'in_progress' | 'fully_annotated') =>
      api.updateAnnotationPage(activeSetId as string, sheetId, { status }),
    onSuccess: async (result) => {
      await invalidate()
      notify(
        result.status === 'fully_annotated'
          ? 'This page is marked fully annotated.'
          : 'Page annotation status updated.',
        'info',
      )
    },
    onError,
  })

  const createObjectFromBox = useCallback(
    (category: AnnotationCategory, bbox: number[]) => {
      if (!activeSetId || frozen) return
      void createObjectMutation
        .mutateAsync({
          sheet_id: sheetId,
          category,
          geometry_type: 'bbox',
          bbox,
          classification_confirmed: false,
        })
        .catch(() => undefined)
    },
    [activeSetId, createObjectMutation, frozen, sheetId],
  )

  const createObjectFromSegment = useCallback(
    (category: AnnotationCategory, segment: number[][]) => {
      if (!activeSetId || frozen) return
      void createObjectMutation
        .mutateAsync({
          sheet_id: sheetId,
          category,
          geometry_type: 'segment',
          segment,
          classification_confirmed: false,
        })
        .catch(() => undefined)
    },
    [activeSetId, createObjectMutation, frozen, sheetId],
  )

  const createRegionFromBox = useCallback(
    (kind: AnnotationRegionKind, bbox: number[]) => {
      if (!activeSetId || frozen) return
      void createRegionMutation
        .mutateAsync({ sheet_id: sheetId, kind, bbox })
        .catch(() => undefined)
    },
    [activeSetId, createRegionMutation, frozen, sheetId],
  )

  const updateObject = useCallback(
    (objectId: string, patch: Parameters<typeof api.updateAnnotationObject>[1]) =>
      updateObjectMutation.mutateAsync({ objectId, patch }),
    [updateObjectMutation],
  )

  const deleteObject = useCallback(
    (objectId: string) => deleteObjectMutation.mutateAsync(objectId),
    [deleteObjectMutation],
  )

  const deleteRegion = useCallback(
    (regionId: string) => deleteRegionMutation.mutateAsync(regionId),
    [deleteRegionMutation],
  )

  const exportSet = useCallback(async () => {
    if (!activeSetId || !activeSet) return
    try {
      const payload = await api.exportAnnotationSet(activeSetId)
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      const base = (activeSet.drawing.filename || 'drawing').replace(/\.pdf$/i, '')
      link.href = url
      link.download = `${base}_annotations_${activeSet.version_label}.json`
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
      notify('Reference annotations exported as JSON.', 'info')
    } catch (cause) {
      onError(cause)
    }
  }, [activeSet, activeSetId, notify, onError])

  const setPanelOpen = useCallback(
    (open: boolean) => {
      setPanelOpenState(open)
      if (!open) {
        setTool('select')
        setSelectedObjectId(null)
      }
    },
    [],
  )

  return {
    panelOpen,
    setPanelOpen,
    sets,
    setsLoading: setsQuery.isLoading,
    setsError: setsQuery.error instanceof Error ? setsQuery.error.message : null,
    activeSetId,
    activeSet,
    detailLoading: detailQuery.isLoading,
    detailError: detailQuery.error instanceof Error ? detailQuery.error.message : null,
    selectSet: (id: string) => {
      setActiveSetId(id)
      setSelectedObjectId(null)
      setTool('select')
    },
    createSet: createSetMutation.mutateAsync,
    createSetPending: createSetMutation.isPending,
    updateSet: updateSetMutation.mutateAsync,
    updateSetPending: updateSetMutation.isPending,
    deleteSet: deleteSetMutation.mutateAsync,
    exportSet,
    pageRow,
    objects,
    regions,
    pageStatus: pageRow?.status ?? 'unannotated',
    selectedObjectId,
    selectedObject,
    selectObject: setSelectedObjectId,
    tool,
    setTool,
    excludeKind,
    setExcludeKind,
    frozen,
    createObjectFromBox,
    createObjectFromSegment,
    createRegionFromBox,
    updateObject,
    deleteObject,
    deleteRegion,
    setPageStatus: pageStatusMutation.mutateAsync,
    pageStatusPending: pageStatusMutation.isPending,
  }
}

export type BenchmarkWorkspace = ReturnType<typeof useBenchmarkWorkspace>

export function annotationObjectLabel(object: AnnotationObject): string {
  const kind = object.category === 'door' ? 'Door' : 'Window'
  return object.tag ? `${kind} ${object.tag}` : kind
}

export function annotationRegionLabel(region: AnnotationRegion): string {
  const kind = region.kind.replace('_', ' ')
  return region.label ? `${kind} · ${region.label}` : kind
}
