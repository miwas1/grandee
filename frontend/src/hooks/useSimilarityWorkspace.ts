import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import { queryKeys, useInvalidateTakeoff } from '../api/queries'
import type {
  DecisionAction,
  DecisionPlan,
  DetectionCandidate,
  Entity,
  SearchOptionsInput,
  SearchScope,
  SimilarityMatch,
  SimilaritySearch,
  SymbolCategory,
  SymbolSource,
  SymbolTemplate,
} from '../api/types'
import type { ToastKind } from '../components/ui'
import { boxValid, type ReviewFilter } from '../lib/similarity'

/** What a drag on the drawing does while the Find Similar panel is open. */
export type SimilarityTool = 'none' | 'draw' | 'pick' | 'region' | 'positive' | 'negative'

/** Tools that turn a drag on the drawing into a rectangle. */
export const DRAWING_TOOLS: SimilarityTool[] = ['draw', 'region', 'positive', 'negative']

export interface SymbolSelection extends SymbolSource {
  sheet_id: string
  bbox: number[]
  label: string
}

export interface PendingDecision {
  action: DecisionAction
  ids: string[]
  plan: DecisionPlan
  learn: boolean
  entityTypeId: string | null
  boqItemId: string | null | undefined
  title: string
}

const DEFAULT_OPTIONS: Required<Pick<SearchOptionsInput, 'rotation' | 'mirror' | 'scale_min' | 'scale_max' | 'exclude_confirmed'>> = {
  rotation: 'orthogonal',
  mirror: true,
  scale_min: 0.9,
  scale_max: 1.1,
  exclude_confirmed: true,
}

export function useSimilarityWorkspace(
  projectId: string,
  sheetId: string,
  notify: (message: string, kind?: ToastKind) => void,
) {
  const queryClient = useQueryClient()
  const invalidateWorkspace = useInvalidateTakeoff(projectId)
  const [panelOpen, setPanelOpenState] = useState(false)
  const [tool, setTool] = useState<SimilarityTool>('none')
  const [selection, setSelection] = useState<SymbolSelection | null>(null)
  const [category, setCategory] = useState<SymbolCategory>('door')
  const [entityTypeId, setEntityTypeId] = useState<string | null>(null)
  const [boqItemId, setBoqItemId] = useState<string | null>(null)
  const [templateId, setTemplateId] = useState<string | null>(null)
  const [scope, setScope] = useState<SearchScope>('sheet')
  const [region, setRegion] = useState<{ sheet_id: string; bbox: number[] } | null>(null)
  const [floor, setFloor] = useState('')
  const [drawingIds, setDrawingIds] = useState<string[]>([])
  const [options, setOptions] = useState(DEFAULT_OPTIONS)
  const [search, setSearch] = useState<SimilaritySearch | null>(null)
  const [running, setRunning] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [threshold, setThreshold] = useState(0.6)
  const [filter, setFilter] = useState<ReviewFilter>('proposed')
  const [hideConfirmed, setHideConfirmed] = useState(true)
  const [sheetOnly, setSheetOnly] = useState(false)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [focusedId, setFocusedId] = useState<string | null>(null)
  const [pending, setPending] = useState<PendingDecision | null>(null)
  const [learnFromRejects, setLearnFromRejects] = useState(true)
  const loopToken = useRef(0)

  const templatesQuery = useQuery({
    queryKey: queryKeys.symbolTemplates(projectId),
    queryFn: () => api.listSymbolTemplates(projectId),
    enabled: panelOpen,
    refetchOnWindowFocus: false,
  })
  const templates = useMemo(() => templatesQuery.data?.templates ?? [], [templatesQuery.data])
  const template: SymbolTemplate | null = templates.find((row) => row.id === templateId) ?? null

  const settingsQuery = useQuery({
    queryKey: queryKeys.similaritySettings(projectId),
    queryFn: () => api.similaritySettings(projectId),
    enabled: panelOpen,
    refetchOnWindowFocus: false,
  })

  // Stop any running loop when the panel closes or the component unmounts.
  useEffect(() => () => {
    loopToken.current += 1
  }, [])

  const fail = useCallback(
    (cause: unknown, fallback: string) => {
      const message = cause instanceof Error ? cause.message : fallback
      setError(message)
      notify(message, 'error')
    },
    [notify],
  )

  const storeTemplate = useCallback(
    (next: SymbolTemplate) => {
      queryClient.setQueryData<{ templates: SymbolTemplate[] }>(queryKeys.symbolTemplates(projectId), (current) => ({
        templates: [next, ...(current?.templates ?? []).filter((row) => row.id !== next.id)],
      }))
    },
    [projectId, queryClient],
  )

  const setPanelOpen = useCallback((open: boolean) => {
    setPanelOpenState(open)
    if (!open) {
      // Closing the panel cancels the in-flight advance loop.
      loopToken.current += 1
      setRunning(false)
      setTool('none')
      setPending(null)
    }
  }, [])

  // -- selection --------------------------------------------------------------
  const selectBox = useCallback((targetSheetId: string, bbox: number[]) => {
    if (!boxValid(bbox)) return
    setSelection({ source_kind: 'rectangle', sheet_id: targetSheetId, bbox, label: 'Drawn boundary' })
    setTemplateId(null)
    setTool('none')
    setError(null)
  }, [])

  const selectEntity = useCallback(
    async (entity: Entity) => {
      if (!['door', 'window', 'other'].includes(entity.category)) {
        notify('Find Similar works on door, window and other symbol markers.', 'error')
        return
      }
      setCategory(entity.category as SymbolCategory)
      setEntityTypeId(entity.entity_type_id)
      setBoqItemId(entity.boq_item_id)
      setTemplateId(null)
      setTool('none')
      setError(null)
      let bbox = entity.bbox && entity.bbox.length === 4 ? entity.bbox : null
      let label = `${entity.type_code} ${entity.reference}`
      if (!bbox && entity.x !== null && entity.y !== null) {
        setBusy('Finding the symbol boundary…')
        try {
          const suggestion = await api.suggestSymbolBoundary(entity.sheet_id, { x: entity.x, y: entity.y, category: entity.category })
          bbox = suggestion.bbox
          label += suggestion.method === 'default' ? ' · default box, adjust it' : ' · suggested boundary'
        } catch (cause) {
          fail(cause, 'The boundary could not be suggested.')
        } finally {
          setBusy(null)
        }
      }
      if (bbox) setSelection({ source_kind: 'entity', entity_id: entity.id, sheet_id: entity.sheet_id, bbox, label })
    },
    [fail, notify],
  )

  const selectCandidate = useCallback((runId: string, targetSheetId: string, candidate: DetectionCandidate) => {
    const candidateCategory = (candidate.entity_category as SymbolCategory) || 'door'
    setCategory(['door', 'window'].includes(candidateCategory) ? candidateCategory : 'other')
    setSelection({
      source_kind: 'candidate',
      run_id: runId,
      candidate_id: candidate.candidate_id,
      sheet_id: targetSheetId,
      bbox: candidate.bbox,
      label: `Detected ${candidate.entity_category} (${candidate.detector_key})`,
    })
    setTemplateId(null)
    setTool('none')
  }, [])

  const adjustSelection = useCallback((bbox: number[]) => {
    setSelection((current) => (current && boxValid(bbox) ? { ...current, bbox } : current))
    setTemplateId(null)
  }, [])

  const clearSelection = useCallback(() => {
    setSelection(null)
    setTemplateId(null)
  }, [])

  const chooseTemplate = useCallback(
    (id: string | null) => {
      setTemplateId(id)
      const chosen = templates.find((row) => row.id === id)
      if (chosen) {
        setCategory(chosen.category)
        setEntityTypeId(chosen.entity_type_id)
        setBoqItemId(chosen.boq_item_id)
        const first = chosen.examples.find((row) => row.polarity === 'positive')
        if (first) setSelection({ source_kind: 'rectangle', sheet_id: first.sheet_id, bbox: first.bbox, label: `Template ${chosen.name}` })
      }
    },
    [templates],
  )

  // -- template ------------------------------------------------------------------
  const ensureTemplate = useCallback(async (): Promise<SymbolTemplate | null> => {
    if (template) {
      const changed =
        template.category !== category || template.entity_type_id !== entityTypeId || template.boq_item_id !== boqItemId
      if (!changed) return template
      const updated = await api.updateSymbolTemplate(template.id, {
        category,
        entity_type_id: entityTypeId,
        boq_item_id: boqItemId,
      })
      storeTemplate(updated)
      return updated
    }
    if (!selection) {
      notify('Select a symbol first: draw a box, pick a marker or a detected symbol.', 'error')
      return null
    }
    const { label: _label, ...source } = selection
    const created = await api.createSymbolTemplate(projectId, {
      ...source,
      category,
      entity_type_id: entityTypeId,
      boq_item_id: boqItemId,
    })
    storeTemplate(created)
    setTemplateId(created.id)
    return created
  }, [boqItemId, category, entityTypeId, notify, projectId, selection, storeTemplate, template])

  // -- search loop ---------------------------------------------------------------
  const runLoop = useCallback(
    async (started: SimilaritySearch) => {
      const token = ++loopToken.current
      setRunning(true)
      let current = started
      try {
        while (current.status === 'running') {
          current = await api.advanceSimilaritySearch(current.id, 3)
          if (token !== loopToken.current) return
          setSearch(current)
        }
        const count =
          current.matches?.filter((m) => m.status === 'proposed' && m.score >= threshold && m.kind !== 'confirmed').length ?? 0
        if (current.status === 'completed') {
          const errors = Object.keys(current.sheet_errors).length
          notify(
            `Search finished: ${count} proposed match${count === 1 ? '' : 'es'} at ${Math.round(threshold * 100)}%${errors ? ` · ${errors} sheet${errors === 1 ? '' : 's'} could not be searched` : ''}.`,
            errors ? 'error' : 'info',
          )
        } else if (current.status === 'failed') {
          setError(current.error || 'The search failed.')
          notify(current.error || 'The search failed.', 'error')
        }
      } catch (cause) {
        if (token === loopToken.current) fail(cause, 'The search stopped unexpectedly.')
      } finally {
        if (token === loopToken.current) setRunning(false)
      }
    },
    [fail, notify, threshold],
  )

  const startSearch = useCallback(async () => {
    setError(null)
    setBusy('Preparing the template…')
    try {
      const active = await ensureTemplate()
      if (!active) return
      if (scope === 'region' && !region) {
        notify('Draw the region to search on the drawing first.', 'error')
        setTool('region')
        return
      }
      setBusy('Starting the search…')
      const started = await api.startSimilaritySearch(active.id, {
        scope,
        sheet_id: scope === 'region' ? region?.sheet_id : sheetId,
        region: scope === 'region' ? region?.bbox : null,
        floor: scope === 'floor' ? floor : null,
        drawing_ids: scope === 'drawings' ? drawingIds : null,
        options,
      })
      setSearch(started)
      setSelectedIds([])
      setFocusedId(null)
      setFilter('proposed')
      setBusy(null)
      void runLoop(started)
    } catch (cause) {
      fail(cause, 'The search could not start.')
    } finally {
      setBusy(null)
    }
  }, [drawingIds, ensureTemplate, fail, floor, notify, options, region, runLoop, scope, sheetId])

  const cancelSearch = useCallback(async () => {
    loopToken.current += 1
    setRunning(false)
    if (!search) return
    try {
      setSearch(await api.cancelSimilaritySearch(search.id))
      notify('Search cancelled. Results so far are kept.', 'info')
    } catch (cause) {
      fail(cause, 'The search could not be cancelled.')
    }
  }, [fail, notify, search])

  const resumeSearch = useCallback(() => {
    if (search && search.status === 'running' && !running) void runLoop(search)
  }, [runLoop, running, search])

  // -- review ------------------------------------------------------------------
  const mergeMatches = useCallback((updated: SimilarityMatch[] | undefined) => {
    if (!updated?.length) return
    const byId = new Map(updated.map((row) => [row.id, row]))
    setSearch((current) =>
      current ? { ...current, matches: (current.matches ?? []).map((row) => byId.get(row.id) ?? row) } : current,
    )
  }, [])

  const applyDecision = useCallback(
    async (decision: PendingDecision) => {
      if (!search) return
      setBusy('Applying…')
      try {
        const result = await api.decideMatches(search.id, {
          match_ids: decision.ids,
          action: decision.action,
          preview: false,
          learn: decision.learn,
          entity_type_id: decision.entityTypeId,
          ...(decision.boqItemId !== undefined ? { boq_item_id: decision.boqItemId } : {}),
        })
        mergeMatches(result.matches)
        setPending(null)
        setSelectedIds((current) => current.filter((id) => !decision.ids.includes(id)))
        await invalidateWorkspace()
        if (result.negatives_added && search) {
          void queryClient.invalidateQueries({ queryKey: queryKeys.symbolTemplates(projectId) })
        }
        const s = result.summary
        const parts = []
        if (s.new_occurrences) parts.push(`${s.new_occurrences} occurrence${s.new_occurrences === 1 ? '' : 's'} added`)
        if (s.existing_confirmed) parts.push(`${s.existing_confirmed} existing confirmed`)
        if (s.rejected) parts.push(`${s.rejected} rejected`)
        if (result.negatives_added) parts.push(`${result.negatives_added} learned as negative example${result.negatives_added === 1 ? '' : 's'}`)
        if (s.reset) parts.push(`${s.reset} reopened`)
        if (s.occurrences_removed) parts.push(`${s.occurrences_removed} occurrence${s.occurrences_removed === 1 ? '' : 's'} removed`)
        notify(parts.length ? `${parts.join(' · ')}.` : 'Nothing changed.', 'info')
      } catch (cause) {
        fail(cause, 'The decision could not be applied.')
      } finally {
        setBusy(null)
      }
    },
    [fail, invalidateWorkspace, mergeMatches, notify, projectId, queryClient, search],
  )

  const requestDecision = useCallback(
    async (action: DecisionAction, ids: string[], extra: { entityTypeId?: string | null; boqItemId?: string | null; title?: string; confirm?: boolean } = {}) => {
      if (!search || !ids.length) return
      const body = {
        match_ids: ids,
        action,
        preview: true,
        entity_type_id: extra.entityTypeId ?? null,
        ...(extra.boqItemId !== undefined ? { boq_item_id: extra.boqItemId } : {}),
      }
      try {
        const plan = await api.decideMatches(search.id, body)
        const decision: PendingDecision = {
          action,
          ids,
          plan,
          learn: action === 'reject' ? learnFromRejects : false,
          entityTypeId: extra.entityTypeId ?? null,
          boqItemId: extra.boqItemId,
          title: extra.title ?? `${action === 'accept' ? 'Accept' : action === 'reject' ? 'Reject' : 'Reopen'} ${ids.length} match${ids.length === 1 ? '' : 'es'}`,
        }
        // Single decisions with no quantity effect apply directly; anything
        // that changes the bill (or touches several matches) is previewed.
        const quiet = ids.length === 1 && plan.items.length === 0 && !extra.confirm
        if (quiet) await applyDecision(decision)
        else setPending(decision)
      } catch (cause) {
        fail(cause, 'The decision could not be prepared.')
      }
    },
    [applyDecision, fail, learnFromRejects, search],
  )

  const updateMatch = useCallback(
    async (matchId: string, patch: { entity_type_id?: string | null; boq_item_id?: string | null }) => {
      try {
        const updated = await api.updateMatch(matchId, patch)
        mergeMatches([updated])
        if (updated.status === 'accepted') await invalidateWorkspace()
      } catch (cause) {
        fail(cause, 'The match could not be updated.')
      }
    },
    [fail, invalidateWorkspace, mergeMatches],
  )

  // -- refinement ------------------------------------------------------------------
  const addExample = useCallback(
    async (polarity: 'positive' | 'negative', source: SymbolSource) => {
      setError(null)
      try {
        const active = template ?? (await ensureTemplate())
        if (!active) return
        const result = await api.addSymbolExample(active.id, { ...source, polarity })
        storeTemplate(result.template)
        notify(
          result.created
            ? `${polarity === 'positive' ? 'Positive' : 'Negative'} example added. Search again to use it.`
            : 'That example is already part of the template.',
          'info',
        )
      } catch (cause) {
        fail(cause, 'The example could not be added.')
      } finally {
        setTool('none')
      }
    },
    [ensureTemplate, fail, notify, storeTemplate, template],
  )

  const removeExample = useCallback(
    async (exampleId: string) => {
      try {
        storeTemplate(await api.deleteSymbolExample(exampleId))
      } catch (cause) {
        fail(cause, 'The example could not be removed.')
      }
    },
    [fail, storeTemplate],
  )

  const toggleSelected = useCallback((id: string) => {
    setSelectedIds((current) => (current.includes(id) ? current.filter((row) => row !== id) : [...current, id]))
  }, [])

  const setConsent = useCallback(
    async (consent: boolean) => {
      try {
        const updated = await api.updateSimilaritySettings(projectId, { training_consent: consent })
        queryClient.setQueryData(queryKeys.similaritySettings(projectId), updated)
      } catch (cause) {
        fail(cause, 'The permission could not be changed.')
      }
    },
    [fail, projectId, queryClient],
  )

  /** Open the panel ready to search for occurrences like ``entity``. */
  const startFromEntity = useCallback(
    async (entity: Entity, nextScope: SearchScope = 'sheet') => {
      loopToken.current += 1
      setRunning(false)
      setPanelOpenState(true)
      setScope(nextScope)
      setSearch(null)
      await selectEntity(entity)
    },
    [selectEntity],
  )

  const startFromCandidate = useCallback(
    (runId: string, targetSheetId: string, candidate: DetectionCandidate) => {
      loopToken.current += 1
      setRunning(false)
      setPanelOpenState(true)
      setSearch(null)
      selectCandidate(runId, targetSheetId, candidate)
    },
    [selectCandidate],
  )

  const matches = useMemo(() => search?.matches ?? [], [search])
  const focusedMatch = matches.find((row) => row.id === focusedId) ?? null

  return {
    panelOpen,
    setPanelOpen,
    tool,
    setTool,
    selection,
    selectBox,
    selectEntity,
    selectCandidate,
    adjustSelection,
    clearSelection,
    category,
    setCategory,
    entityTypeId,
    setEntityTypeId,
    boqItemId,
    setBoqItemId,
    templates,
    templatesLoading: templatesQuery.isLoading,
    template,
    chooseTemplate,
    scope,
    setScope,
    region,
    setRegion,
    floor,
    setFloor,
    drawingIds,
    setDrawingIds,
    options,
    setOptions,
    search,
    running,
    busy,
    error,
    startSearch,
    cancelSearch,
    resumeSearch,
    matches,
    threshold,
    setThreshold,
    filter,
    setFilter,
    hideConfirmed,
    setHideConfirmed,
    sheetOnly,
    setSheetOnly,
    selectedIds,
    setSelectedIds,
    toggleSelected,
    focusedId,
    setFocusedId,
    focusedMatch,
    pending,
    setPending,
    requestDecision,
    applyDecision,
    learnFromRejects,
    setLearnFromRejects,
    updateMatch,
    addExample,
    removeExample,
    settings: settingsQuery.data ?? null,
    setConsent,
    startFromEntity,
    startFromCandidate,
  }
}

export type SimilarityWorkspace = ReturnType<typeof useSimilarityWorkspace>
