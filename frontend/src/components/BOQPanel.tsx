import { Fragment, useCallback, useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ClipboardCopy,
  Copy,
  FileDown,
  Heading,
  ListOrdered,
  ListTodo,
  Search,
  Wand2,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  GitMerge,
  Layers,
  ListPlus,
  Plus,
  RefreshCw,
  SlidersHorizontal,
  Trash2,
  Scale,
} from 'lucide-react'

import { api } from '../api/client'
import {
  queryKeys,
  useInvalidateTakeoff,
  useItemBreakdowns,
  useItemSummary,
} from '../api/queries'
import type {
  BOQ,
  BOQItem,
  BOQSection,
  BreakdownOccurrence,
  EntityReferences,
  ItemBreakdown,
  Project,
} from '../api/types'
import type { TakeoffWorkspace } from '../hooks/useTakeoffWorkspace'
import { IssueReferencesButton, ItemReferenceList } from './BOQReferences'
import { formatAmount, formatQuantity } from '../lib/coordinates'
import { nextItemCode, pricingLabel, skippedCategoriesText } from '../lib/bill'
import { handled } from '../lib/async'
import {
  descriptionIsUserOverride,
  descriptionOwnershipLabel,
  drawingReferenceTitle,
  drawingReferences,
  flagLabel,
  flagTitle,
  gridReferences,
  mergeTargets,
  sheetNavigation,
} from '../lib/takeoff'
import { ItemBreakdown as ItemBreakdownView } from './ItemBreakdown'
import { MeasurementSheet } from './MeasurementSheet'
import { ContributionsCard, GenerateBoqDialog, ReviewIssuesDialog, RoomBoundaryDialog } from './MeasuredBoqPanels'
import {
  REVIEW_STATUS_LABELS,
  displayUnit,
  filterSections,
  isMultiCellPaste,
  parseClipboardGrid,
  pastePatches,
  PASTE_COLUMNS,
  reviewTone,
  rowsToClipboard,
  type PasteColumn,
} from '../lib/measure'
import type { MeasureHighlight, ReviewIssueRow, ReviewStatus } from '../api/types'
import {
  ConfirmDialog,
  EditableCell,
  EmptyState,
  ErrorBanner,
  VerificationBadge,
  type ToastKind,
} from './ui'

interface BOQPanelProps {
  project: Project
  boq: BOQ | undefined
  loading: boolean
  error: string | null
  onRetry: () => void
  selectedItemId: string | null
  onSelectItem: (itemId: string | null) => void
  onOpenSheet: (sheetId: string) => void
  notify: (message: string, kind?: ToastKind) => void
  width: number
  focusRequest?: number
  onOpenReference: (row: EntityReferences) => void
  /** Day 3 takeoff workspace: bill generation, row merge/split/move and verify. */
  takeoff: TakeoffWorkspace
  currentSheetId: string | null
  selectedEntityId: string | null
  onOpenOccurrence: (occ: BreakdownOccurrence) => void
  onHighlightAxes: (axisIds: string[], sheetId: string | null) => void
  /** Stage 4E: open the schedule reconciliation panel linked to this bill. */
  onOpenReconcile?: () => void
  /** Day 5: measured quantities, generation and review are enabled on the server. */
  measured?: boolean
  workSections?: string[]
  onMeasureHighlight?: (highlight: MeasureHighlight | null) => void
  onReviewTarget?: (row: ReviewIssueRow) => void
}

export function BOQPanel({
  project,
  boq,
  loading,
  error,
  onRetry,
  selectedItemId,
  onSelectItem,
  onOpenSheet,
  notify,
  width,
  focusRequest = 0,
  onOpenReference,
  takeoff,
  currentSheetId,
  selectedEntityId,
  onOpenOccurrence,
  onHighlightAxes,
  onOpenReconcile,
  measured = false,
  workSections = [],
  onMeasureHighlight,
  onReviewTarget,
}: BOQPanelProps) {
  const queryClient = useQueryClient()
  const invalidateTakeoff = useInvalidateTakeoff(project.id)
  const [editingQty, setEditingQty] = useState<string | null>(null)
  // A newly created row whose description should take focus when rendered.
  const [focusItemId, setFocusItemId] = useState<string | null>(null)
  const clearFocusItem = useCallback(() => setFocusItemId(null), [])
  const [pendingDelete, setPendingDelete] = useState<
    { kind: 'item' | 'section'; id: string; label: string } | null
  >(null)
  const [expandedItemId, setExpandedItemId] = useState<string | null>(null)
  const [checkedIds, setCheckedIds] = useState<Set<string>>(() => new Set())
  const [mergeTargetId, setMergeTargetId] = useState('')
  const [pendingMerge, setPendingMerge] = useState<
    { targetId: string; sourceIds: string[]; targetLabel: string } | null
  >(null)
  const [pendingRegenerate, setPendingRegenerate] = useState(false)
  // Day 5 measured BOQ workspace state.
  const [generateOpen, setGenerateOpen] = useState(false)
  const [reviewIssuesOpen, setReviewIssuesOpen] = useState(false)
  const [roomOpen, setRoomOpen] = useState(false)
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState<ReviewStatus | 'all' | 'attention'>('all')
  const reviewPanelQuery = useQuery({
    queryKey: ['review-panel', project.id],
    queryFn: () => api.reviewPanel(project.id),
    enabled: measured,
  })

  const summaryQuery = useItemSummary(selectedItemId)

  const sections = useMemo(() => boq?.sections ?? [], [boq])
  const allItems = useMemo(() => sections.flatMap((section) => section.items), [sections])
  const visibleSections = useMemo(
    () => (measured ? filterSections(sections, search, statusFilter) : sections),
    [measured, sections, search, statusFilter],
  )
  const visibleItems = useMemo(() => visibleSections.flatMap((section) => section.items), [visibleSections])
  const breakdownIds = useMemo(
    () =>
      allItems
        .filter(
          (item) =>
            item.linked_count > 0 ||
            item.rejected_count > 0 ||
            item.confirmed_count > 0 ||
            item.pending_count > 0,
        )
        .map((item) => item.id),
    [allItems],
  )
  const breakdownQueries = useItemBreakdowns(breakdownIds)
  const breakdowns = useMemo(() => {
    const map = new Map<string, ItemBreakdown>()
    breakdownIds.forEach((itemId, index) => {
      const data = breakdownQueries[index]?.data
      if (data) map.set(itemId, data)
    })
    return map
  }, [breakdownIds, breakdownQueries])

  // Keep the selected row visible when it is chosen from the drawing.
  useEffect(() => {
    if (!selectedItemId) return
    const row = window.document.querySelector<HTMLElement>(`[data-item-id="${selectedItemId}"]`)
    row?.scrollIntoView({ block: 'nearest' })
  }, [selectedItemId, focusRequest])

  // Drop selections for rows that no longer exist (deleted, merged, undone).
  // Adjusting state while rendering keeps stale ids out of the merge bar and
  // the expanded breakdown without a second render pass.
  const [seenItems, setSeenItems] = useState(allItems)
  if (seenItems !== allItems) {
    setSeenItems(allItems)
    const ids = new Set(allItems.map((item) => item.id))
    if (checkedIds.size > 0) {
      const next = new Set(Array.from(checkedIds).filter((id) => ids.has(id)))
      if (next.size !== checkedIds.size) setCheckedIds(next)
    }
    if (expandedItemId && !ids.has(expandedItemId)) setExpandedItemId(null)
  }

  const onError = (cause: unknown) =>
    notify(cause instanceof Error ? cause.message : 'The change could not be saved.', 'error')

  const updateItem = useMutation({
    mutationFn: ({ itemId, patch }: { itemId: string; patch: Parameters<typeof api.updateItem>[1] }) =>
      api.updateItem(itemId, patch),
    onSuccess: (item) => {
      void invalidateTakeoff([item.id])
    },
    onError,
  })

  const createSection = useMutation({
    mutationFn: () =>
      api.createSection(project.id, {
        code: String((boq?.sections.length ?? 0) + 1),
        title: 'New section',
        sort_order: boq?.sections.length ?? 0,
      }),
    onSuccess: () => {
      void invalidateTakeoff()
      notify('Section added. Rename it in place.', 'info')
    },
    onError,
  })

  const updateSection = useMutation({
    mutationFn: ({ sectionId, patch }: { sectionId: string; patch: { code?: string; title?: string } }) =>
      api.updateSection(sectionId, patch),
    onSuccess: () => void invalidateTakeoff(),
    onError,
  })

  const createItem = useMutation({
    mutationFn: (section: BOQSection) =>
      api.createItem(section.id, {
        code: nextItemCode(section),
        description: '',
        unit: 'No.',
        rate: null,
        sort_order: section.items.reduce((max, row) => Math.max(max, row.sort_order + 1), 0),
      }),
    onSuccess: async (item) => {
      setEditingQty(null)
      onSelectItem(item.id)
      // Only the bill is needed to show the new row; focus it as soon as it is
      // there rather than waiting for every workspace query.
      setFocusItemId(item.id)
      await queryClient.invalidateQueries({ queryKey: queryKeys.boq(project.id) })
      void invalidateTakeoff([item.id])
    },
    onError,
  })

  const deleteMutation = useMutation({
    mutationFn: async (target: { kind: 'item' | 'section'; id: string }) => {
      if (target.kind === 'item') return api.deleteItem(target.id)
      return api.deleteSection(target.id)
    },
    onSuccess: () => {
      if (pendingDelete?.kind === 'item' && pendingDelete.id === selectedItemId) onSelectItem(null)
      if (pendingDelete?.kind === 'item' && pendingDelete.id === expandedItemId) setExpandedItemId(null)
      if (pendingDelete?.kind === 'section' && selectedItemId) {
        const section = boq?.sections.find((row) => row.id === pendingDelete.id)
        if (section?.items.some((item) => item.id === selectedItemId)) onSelectItem(null)
      }
      setPendingDelete(null)
      void invalidateTakeoff()
      queryClient.invalidateQueries({ queryKey: ['item-summary'] })
      notify('Removed. Linked markers remain on the drawing.', 'info')
    },
    onError: (cause) => {
      setPendingDelete(null)
      onError(cause)
    },
  })

  const rowOp = useMutation({
    mutationFn: (fn: () => Promise<unknown>) => fn(),
    onSuccess: () => {
      void invalidateTakeoff()
      void queryClient.invalidateQueries({ queryKey: ['review-panel', project.id] })
    },
    onError,
  })

  const moveRow = (section: BOQSection, item: BOQItem, delta: number) => {
    const index = section.items.findIndex((row) => row.id === item.id)
    const position = index + delta
    if (index < 0 || position < 0 || position >= section.items.length) return
    rowOp.mutate(() => api.moveRow(item.id, { position }))
  }

  // Spreadsheet-style paste of a block of cells (code, description, unit, rate).
  const onGridPaste = (event: React.ClipboardEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement
    const column = target.getAttribute?.('data-grid-col') as PasteColumn | null
    const rowId = target.closest?.('[data-item-id]')?.getAttribute('data-item-id')
    const text = event.clipboardData.getData('text/plain')
    if (!column || !rowId || !PASTE_COLUMNS.includes(column) || !isMultiCellPaste(text)) return
    event.preventDefault()
    const patches = pastePatches(visibleItems, rowId, column, parseClipboardGrid(text))
    rowOp.mutate(async () => {
      for (const { itemId, patch } of patches) await api.updateItem(itemId, patch)
      notify(`Pasted into ${patches.length} row${patches.length === 1 ? '' : 's'}. Undo with Ctrl+Z.`, 'info')
    })
  }

  const copyRows = async (ids: Set<string>) => {
    const rows = allItems.filter((row) => ids.has(row.id))
    try {
      await navigator.clipboard.writeText(rowsToClipboard(rows))
      notify(`Copied ${rows.length} row${rows.length === 1 ? '' : 's'} for a spreadsheet.`, 'info')
    } catch {
      notify('The clipboard is not available in this browser context.', 'error')
    }
  }

  const toggleChecked = (itemId: string) => {
    setCheckedIds((current) => {
      const next = new Set(current)
      if (next.has(itemId)) next.delete(itemId)
      else next.add(itemId)
      return next
    })
  }

  const clearChecked = () => {
    setCheckedIds(new Set())
    setMergeTargetId('')
  }

  const toggleExpanded = (itemId: string) => {
    onSelectItem(itemId)
    setExpandedItemId((current) => (current === itemId ? null : itemId))
  }

  const confirmMerge = async () => {
    if (!pendingMerge) return
    try {
      await takeoff.mergeItems(pendingMerge.targetId, pendingMerge.sourceIds)
      clearChecked()
      onSelectItem(pendingMerge.targetId)
      setExpandedItemId(pendingMerge.targetId)
    } catch {
      /* the hook already reported the server error */
    } finally {
      setPendingMerge(null)
    }
  }

  const confirmRegenerate = async () => {
    try {
      await takeoff.generateBill()
      setCheckedIds(new Set())
      setMergeTargetId('')
    } catch {
      /* the hook already reported the server error */
    } finally {
      setPendingRegenerate(false)
    }
  }

  const totalLinked = sections.reduce(
    (sum, section) => sum + section.items.reduce((inner, item) => inner + item.linked_count, 0),
    0,
  )
  const mergeTargetOptions = mergeTargets(allItems, checkedIds)

  return (
    <section className="bill-panel" style={{ width }} aria-label="Bill of quantities">
      <div className="bill-head">
        <div className="bill-head-top">
          <div style={{ minWidth: 0 }}>
            <h1 className="bill-title">Bill of quantities</h1>
            <div className="bill-meta">
              {project.name}
              {project.location ? ` · ${project.location}` : ''}
            </div>
          </div>
          <div className="bill-total-box" aria-label="Bill sum">
            <div className="bill-total-label">
              {pricingLabel(boq).label} ({project.currency})
            </div>
            <div className="bill-total">{formatAmount(boq?.total ?? null)}</div>
            {pricingLabel(boq).detail ? (
              <div className="bill-total-detail" role="note">
                {pricingLabel(boq).detail}
              </div>
            ) : null}
          </div>
        </div>
        <div className="bill-actions">
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => createSection.mutate()}
            disabled={createSection.isPending}
          >
            <Plus size={13} /> Section
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setPendingRegenerate(true)}
            disabled={takeoff.busy || loading}
            title="Regenerate the draft bill from detected occurrences"
            aria-label="Regenerate draft bill from occurrences"
          >
            <RefreshCw size={12} /> Regenerate
          </button>
          <span style={{ fontSize: 10.5, color: 'var(--muted)' }}>
            {boq?.item_count ?? 0} rows · {totalLinked} linked occurrence{totalLinked === 1 ? '' : 's'}
          </span>
          <span style={{ flex: 1 }} />
          {onOpenReconcile ? (
            <button
              type="button"
              className="btn btn-sm"
              onClick={onOpenReconcile}
              title="Pair schedules with the plan and resolve count discrepancies"
            >
              <Scale size={12} /> Reconcile
              {boq?.schedule_discrepancies?.open_material
                ? ` ${boq.schedule_discrepancies.open_material}`
                : ''}
            </button>
          ) : null}
          {measured ? (
            <>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={() => setGenerateOpen(true)}
                title="Generate measured and counted bill rows from confirmed drawing information"
              >
                <Wand2 size={12} /> Generate BOQ
              </button>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setReviewIssuesOpen(true)}
                aria-label={`Open review issues panel${reviewPanelQuery.data ? ` (${reviewPanelQuery.data.total} open)` : ''}`}
                title="Central review panel: unverified entities, measurements, missing dimensions and more"
              >
                <ListTodo size={12} /> Review {reviewPanelQuery.data ? reviewPanelQuery.data.total : ''}
              </button>
              <button type="button" className="btn btn-sm" onClick={() => setRoomOpen(true)} title="Add a room from confirmed internal dimensions">
                <Plus size={12} /> Room
              </button>
              <a className="btn btn-sm" href={api.annotatedPdfUrl(project.id)} download title="Annotated drawings with markers for referenced elements">
                <FileDown size={12} /> Annotated PDF
              </a>
            </>
          ) : null}
          <IssueReferencesButton projectId={project.id} notify={notify} />
          {boq?.incomplete ? (
            <span className="badge badge-stale" title="One or more rows have no rate or no calculated quantity">
              <AlertTriangle size={10} /> Pricing incomplete
            </span>
          ) : null}
          {boq?.quantity_incomplete ? (
            <span className="badge badge-stale" title="One or more measured rows have pending measurements">
              <AlertTriangle size={10} /> Quantities pending
            </span>
          ) : null}
        </div>
        {measured ? (
          <div className="bill-filter" role="search">
            <Search size={12} aria-hidden="true" />
            <input
              className="input"
              aria-label="Search bill rows"
              placeholder="Search rows…"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Escape') setSearch('')
              }}
            />
            <select
              className="select"
              aria-label="Filter rows by review status"
              value={statusFilter}
              onChange={(event) => setStatusFilter(event.target.value as ReviewStatus | 'all' | 'attention')}
            >
              <option value="all">All statuses</option>
              <option value="attention">Needs attention</option>
              {Object.entries(REVIEW_STATUS_LABELS).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </div>
        ) : null}
        {measured && selectedEntityId ? (
          <ContributionsCard entityId={selectedEntityId} onSelectItem={(itemId) => onSelectItem(itemId)} />
        ) : null}

        {checkedIds.size > 0 ? (
          <div className="merge-bar" role="region" aria-label="Merge selected bill rows">
            <span className="merge-count">
              <strong>{checkedIds.size}</strong> row{checkedIds.size === 1 ? '' : 's'} selected
            </span>
            <select
              className="select"
              aria-label="Merge selected rows into"
              value={mergeTargetId}
              onChange={(event) => setMergeTargetId(event.target.value)}
            >
              <option value="">Merge into…</option>
              {mergeTargetOptions.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.code} · {item.description || 'Untitled row'}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={
                !mergeTargetId ||
                !mergeTargetOptions.some((item) => item.id === mergeTargetId) ||
                takeoff.busy
              }
              onClick={() => {
                const target = mergeTargetOptions.find((item) => item.id === mergeTargetId)
                if (!target) return
                setPendingMerge({
                  targetId: target.id,
                  sourceIds: Array.from(checkedIds),
                  targetLabel: `${target.code || 'Row'} ${target.description || ''}`.trim(),
                })
              }}
            >
              <GitMerge size={11} /> Merge
            </button>
            <button type="button" className="btn btn-sm" onClick={() => void copyRows(checkedIds)} title="Copy as tab-separated rows">
              <ClipboardCopy size={11} /> Copy
            </button>
            <button type="button" className="btn btn-sm" onClick={clearChecked}>
              Clear
            </button>
          </div>
        ) : null}
      </div>

      <div className="boq-scroll" role="table" aria-label="Bill rows" data-grid-scope onPaste={measured ? onGridPaste : undefined}>
        <div className="boq-head day3" role="row">
          <div role="columnheader">
            <span className="sr-only">Select for merge</span>
          </div>
          <div role="columnheader">No.</div>
          <div role="columnheader">Description</div>
          <div role="columnheader">Unit</div>
          <div className="h-num" role="columnheader">
            Qty
          </div>
          <div className="h-num" role="columnheader">
            Rate
          </div>
          <div className="h-num" role="columnheader">
            Amount
          </div>
          <div role="columnheader">Drawings</div>
          <div role="columnheader">Grid</div>
          <div role="columnheader">Status</div>
          <div aria-hidden="true" />
        </div>

        {loading ? (
          <div style={{ padding: 12, display: 'grid', gap: 8 }}>
            {Array.from({ length: 6 }).map((_, index) => (
              <div key={index} className="skeleton" style={{ height: 30 }} />
            ))}
          </div>
        ) : null}

        {error ? <ErrorBanner message={error} onRetry={onRetry} /> : null}

        {!loading && !error && sections.length === 0 ? (
          <EmptyState
            icon={<Layers size={19} />}
            title="No bill rows yet"
            description="Add a section, then a row for each measured item. Link drawing markers to the row and its quantity follows automatically, or run Analyse Drawings (A) to detect doors and windows and generate a draft bill."
            action={
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => createSection.mutate()}
                disabled={createSection.isPending}
              >
                <Plus size={13} /> Add first section
              </button>
            }
          />
        ) : null}

        {measured && sections.length > 0 && visibleSections.length === 0 ? (
          <div className="row-detail" style={{ paddingLeft: 48, color: 'var(--muted)' }}>
            No rows match the search or status filter.
          </div>
        ) : null}

        {visibleSections.map((section) => (
          <Fragment key={section.id}>
            <div
              className={`section-row${section.generated_category ? ' generated' : ''}`}
              role="row"
            >
              <EditableCell
                value={section.code}
                ariaLabel={`Code for section ${section.title}`}
                className="section-code"
                maxLength={30}
                onCommit={(code) => handled(updateSection.mutateAsync({ sectionId: section.id, patch: { code } }))}
              />
              <EditableCell
                value={section.title}
                ariaLabel={`Title for section ${section.code || ''}`.trim()}
                className="section-title"
                maxLength={200}
                required
                onCommit={(title) => handled(updateSection.mutateAsync({ sectionId: section.id, patch: { title } }))}
              />
              {section.generated_category ? (
                <span
                  className="badge badge-gen"
                  title={`Generated section for ${section.generated_category} occurrences. Rows are grouped from confirmed facts.`}
                >
                  auto · {section.generated_category}
                </span>
              ) : null}
              <span className="section-subtotal">{formatAmount(section.subtotal)}</span>
              <div className="section-actions">
                {measured ? (
                  <>
                    <button
                      type="button"
                      className="icon-btn"
                      title="Add subheading"
                      aria-label={`Add subheading to ${section.title}`}
                      disabled={rowOp.isPending}
                      onClick={() => rowOp.mutate(() => api.insertRow(section.id, { row_kind: 'subheading', description: 'New subheading', position: 0 }))}
                    >
                      <Heading size={13} />
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      title="Renumber items in order"
                      aria-label={`Renumber items in ${section.title}`}
                      disabled={rowOp.isPending}
                      onClick={() => rowOp.mutate(() => api.renumberSection(section.id))}
                    >
                      <ListOrdered size={13} />
                    </button>
                  </>
                ) : null}
                <button
                  type="button"
                  className="icon-btn"
                  title="Add bill row"
                  aria-label={`Add bill row to ${section.title}`}
                  disabled={createItem.isPending}
                  onClick={() => createItem.mutate(section)}
                >
                  <ListPlus size={14} />
                </button>
                <button
                  type="button"
                  className="icon-btn danger"
                  title="Delete section"
                  aria-label={`Delete section ${section.title}`}
                  onClick={() =>
                    setPendingDelete({ kind: 'section', id: section.id, label: section.title })
                  }
                >
                  <Trash2 size={13} />
                </button>
              </div>
            </div>

            {section.items.length === 0 ? (
              <div className="row-detail" style={{ paddingLeft: 48, color: 'var(--muted)' }}>
                No rows in this section yet.
              </div>
            ) : null}

            {section.items.map((item) => {
              const breakdown = breakdowns.get(item.id)
              const selected = item.id === selectedItemId
              const expanded = expandedItemId === item.id
              const nav = sheetNavigation(breakdown, currentSheetId)
              return (
                <Fragment key={item.id}>
                  <ItemRow
                    item={item}
                    measured={measured}
                    onMove={(delta) => moveRow(section, item, delta)}
                    breakdown={breakdown}
                    currency={project.currency}
                    focusDescription={item.id === focusItemId}
                    onDescriptionFocused={clearFocusItem}
                    selected={selected}
                    onSelect={() => onSelectItem(item.id)}
                    onEditQuantity={() => {
                      onSelectItem(item.id)
                      setEditingQty((current) => (current === item.id ? null : item.id))
                    }}
                    onUpdate={(patch) => handled(updateItem.mutateAsync({ itemId: item.id, patch }))}
                    onDelete={() =>
                      setPendingDelete({
                        kind: 'item',
                        id: item.id,
                        label: item.description || item.code || 'this row',
                      })
                    }
                    checked={checkedIds.has(item.id)}
                    onToggleChecked={() => toggleChecked(item.id)}
                    expanded={expanded}
                    onToggleExpanded={() => toggleExpanded(item.id)}
                  />

                  {selected ? (
                    <div className="row-detail">
                      <VerificationBadge state={item.verification_state} />
                      <span>
                        <strong style={{ fontFamily: 'var(--mono)', color: 'var(--ink)' }}>
                          {item.linked_count}
                        </strong>{' '}
                        linked
                      </span>
                      {item.pending_count > 0 ? (
                        <span className="qty-chip pending">{item.pending_count} pending</span>
                      ) : null}
                      {item.rejected_count > 0 ? (
                        <span className="qty-chip rejected" title="Rejected candidates kept as evidence">
                          {item.rejected_count} rejected
                        </span>
                      ) : null}
                      {breakdown
                        ? breakdown.by_drawing.map((sheet) => (
                            <button
                              key={sheet.sheet_id}
                              type="button"
                              className="sheet-chip"
                              onClick={() => onOpenSheet(sheet.sheet_id)}
                              title={`Open ${sheet.drawing} · ${sheet.sheet_label}${sheet.counts_toward_quantities ? '' : ' (excluded from quantities)'}`}
                            >
                              {sheet.sheet_label} <strong>{sheet.total}</strong>
                            </button>
                          ))
                        : summaryQuery.data?.sheets.map((sheet) => (
                            <button
                              key={sheet.sheet_id}
                              type="button"
                              className="sheet-chip"
                              onClick={() => onOpenSheet(sheet.sheet_id)}
                              title={`Open ${sheet.drawing_title} · ${sheet.sheet_label}`}
                            >
                              {sheet.sheet_label} <strong>{sheet.count}</strong>
                            </button>
                          ))}
                      {breakdown && nav.total > 1 ? (
                        <div className="contributing-nav inline" role="group" aria-label="Contributing sheets">
                          <button
                            type="button"
                            className="icon-btn"
                            aria-label="Previous contributing sheet"
                            title={nav.prev ? `Previous: ${nav.prev.sheet_label}` : 'No previous contributing sheet'}
                            disabled={!nav.prev}
                            onClick={() => nav.prev && onOpenSheet(nav.prev.sheet_id)}
                          >
                            <ChevronLeft size={13} />
                          </button>
                          <span className="contributing-pos">
                            {nav.index >= 0 ? `Sheet ${nav.index + 1} of ${nav.total}` : `${nav.total} sheets`}
                          </span>
                          <button
                            type="button"
                            className="icon-btn"
                            aria-label="Next contributing sheet"
                            title={nav.next ? `Next: ${nav.next.sheet_label}` : 'No next contributing sheet'}
                            disabled={!nav.next}
                            onClick={() => nav.next && onOpenSheet(nav.next.sheet_id)}
                          >
                            <ChevronRight size={13} />
                          </button>
                        </div>
                      ) : null}
                      {item.override_quantity !== null ? (
                        <span className="badge badge-stale">
                          Override {formatQuantity(item.override_quantity)}
                        </span>
                      ) : null}
                      <span style={{ flex: 1 }} />
                      <button
                        type="button"
                        className="btn btn-sm"
                        aria-expanded={expanded}
                        onClick={() => setExpandedItemId(expanded ? null : item.id)}
                      >
                        <ChevronDown
                          size={11}
                          style={{ transform: expanded ? 'rotate(180deg)' : undefined }}
                        />{' '}
                        Breakdown
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => setEditingQty(editingQty === item.id ? null : item.id)}
                      >
                        <SlidersHorizontal size={11} /> Quantity
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void takeoff.verifyItem(item.id).catch(() => undefined)}
                        disabled={takeoff.busy || item.verification_state === 'verified'}
                      >
                        <CheckCircle2 size={11} /> Verify
                      </button>
                      {measured ? (
                        <>
                          <button type="button" className="icon-btn" aria-label={`Move ${item.code || 'row'} up`} title="Move up" disabled={rowOp.isPending} onClick={() => moveRow(section, item, -1)}>
                            <ArrowUp size={12} />
                          </button>
                          <button type="button" className="icon-btn" aria-label={`Move ${item.code || 'row'} down`} title="Move down" disabled={rowOp.isPending} onClick={() => moveRow(section, item, 1)}>
                            <ArrowDown size={12} />
                          </button>
                          <button
                            type="button"
                            className="icon-btn"
                            aria-label={`Duplicate ${item.code || 'row'}`}
                            title="Duplicate row (wording, unit and rate; never quantities)"
                            disabled={rowOp.isPending}
                            onClick={() => rowOp.mutate(() => api.duplicateRow(item.id))}
                          >
                            <Copy size={12} />
                          </button>
                        </>
                      ) : null}
                    </div>
                  ) : null}

                  {/* The Day 3 breakdown already lists occurrences, evidence and
                      grid references, so the Day 2 reference table only shows
                      while the row is selected but not expanded. */}
                  {selected && !expanded ? (
                    <ItemReferenceList itemId={item.id} onOpenReference={onOpenReference} notify={notify} />
                  ) : null}

                  {expanded && measured && item.quantity_path === 'measured' ? (
                    <MeasurementSheet
                      key={`measure-${item.id}`}
                      item={item}
                      projectId={project.id}
                      notify={notify}
                      onHighlight={(highlight) => onMeasureHighlight?.(highlight)}
                    />
                  ) : null}

                  {expanded && !(measured && item.quantity_path === 'measured') ? (
                    <ItemBreakdownView
                      key={item.id}
                      item={item}
                      allItems={allItems}
                      takeoff={takeoff}
                      selectedEntityId={selectedEntityId}
                      onOpenOccurrence={onOpenOccurrence}
                      onOpenSheet={onOpenSheet}
                      onHighlightAxes={onHighlightAxes}
                      onSelectItem={(itemId) => {
                        onSelectItem(itemId)
                        setExpandedItemId(itemId)
                      }}
                    />
                  ) : null}

                  {editingQty === item.id ? (
                    <QuantityEditor
                      item={item}
                      onCancel={() => setEditingQty(null)}
                      onSave={async (patch) => {
                        await updateItem.mutateAsync({ itemId: item.id, patch })
                        setEditingQty(null)
                      }}
                    />
                  ) : null}
                </Fragment>
              )
            })}
          </Fragment>
        ))}
      </div>

      <div className="bill-footer">
        <span>
          {boq?.item_count ?? 0} rows · {totalLinked} linked occurrences
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
          {pricingLabel(boq).detail ? <span className="badge badge-stale">{pricingLabel(boq).detail}</span> : null}
          <span className="footer-total">
            {pricingLabel(boq).label} {project.currency} {formatAmount(boq?.total ?? null)}
          </span>
        </span>
      </div>

      {pendingDelete ? (
        <ConfirmDialog
          title={pendingDelete.kind === 'item' ? 'Delete bill row?' : 'Delete section?'}
          description={
            pendingDelete.kind === 'item'
              ? `“${pendingDelete.label}” will be removed. Its linked drawing markers are kept and become unlinked. This cannot be undone.`
              : `“${pendingDelete.label}” and every row inside it will be removed. Drawing markers are kept. This cannot be undone.`
          }
          confirmLabel="Delete"
          busy={deleteMutation.isPending}
          onCancel={() => setPendingDelete(null)}
          onConfirm={() => deleteMutation.mutate({ kind: pendingDelete.kind, id: pendingDelete.id })}
        />
      ) : null}

      {pendingMerge ? (
        <ConfirmDialog
          title="Merge bill rows?"
          description={`${pendingMerge.sourceIds.length} row${pendingMerge.sourceIds.length === 1 ? '' : 's'} will be merged into ${pendingMerge.targetLabel}. Their occurrences move to the target (marked manual) and the source rows are deleted. Adjustments are summed. A source row with a quantity override blocks the merge.`}
          confirmLabel="Merge rows"
          busy={takeoff.busy}
          onCancel={() => setPendingMerge(null)}
          onConfirm={() => void confirmMerge()}
        />
      ) : null}

      {generateOpen ? (
        <GenerateBoqDialog
          project={project}
          workSections={workSections}
          onClose={() => setGenerateOpen(false)}
          onGenerated={(summary) => {
            setGenerateOpen(false)
            void invalidateTakeoff()
            void queryClient.invalidateQueries({ queryKey: ['review-panel', project.id] })
            void queryClient.invalidateQueries({ queryKey: ['item-measurements'] })
            notify(
              `Bill generated: ${summary.created_items.length} new row(s), ${summary.attached} measurement assignment(s)` +
                (summary.pending_measurements.length ? `, ${summary.pending_measurements.length} pending measurement(s) flagged` : '') +
                (summary.review_items.length ? `, ${summary.review_items.length} row(s) need review` : '') +
                '.' +
                (skippedCategoriesText(summary.counts?.skipped_categories) ? ` ${skippedCategoriesText(summary.counts?.skipped_categories)}` : ''),
              'info',
            )
          }}
        />
      ) : null}

      {roomOpen ? (
        <RoomBoundaryDialog
          project={project}
          onClose={() => setRoomOpen(false)}
          onCreated={(message) => {
            setRoomOpen(false)
            void queryClient.invalidateQueries({ queryKey: ['review-panel', project.id] })
            notify(`Room saved. ${message} Generate the bill to add floor, ceiling and skirting rows.`, 'info')
          }}
        />
      ) : null}

      {reviewIssuesOpen ? (
        <ReviewIssuesDialog
          projectId={project.id}
          onClose={() => setReviewIssuesOpen(false)}
          onOpenTarget={(row) => {
            setReviewIssuesOpen(false)
            onReviewTarget?.(row)
            if (row.item_id) setExpandedItemId(row.item_id)
          }}
        />
      ) : null}

      {pendingRegenerate ? (
        <ConfirmDialog
          title="Regenerate draft bill?"
          description="Eligible occurrences are grouped into generated rows by category, tag, subtype and confirmed attributes. Manual links stay where they are, empty generated rows are removed, and your edited descriptions and rates are kept. The whole regeneration is one undo step."
          confirmLabel="Regenerate bill"
          busy={takeoff.busy}
          onCancel={() => setPendingRegenerate(false)}
          onConfirm={() => void confirmRegenerate()}
        />
      ) : null}
    </section>
  )
}

function ItemRow({
  item,
  measured,
  onMove,
  breakdown,
  currency,
  focusDescription,
  onDescriptionFocused,
  selected,
  onSelect,
  onEditQuantity,
  onUpdate,
  onDelete,
  checked,
  onToggleChecked,
  expanded,
  onToggleExpanded,
}: {
  item: BOQItem
  measured: boolean
  onMove: (delta: number) => void
  breakdown: ItemBreakdown | undefined
  currency: string
  focusDescription: boolean
  onDescriptionFocused: () => void
  selected: boolean
  onSelect: () => void
  onEditQuantity: () => void
  onUpdate: (patch: Parameters<typeof api.updateItem>[1]) => Promise<unknown>
  onDelete: () => void
  checked: boolean
  onToggleChecked: () => void
  expanded: boolean
  onToggleExpanded: () => void
}) {
  const drawings = drawingReferences(breakdown)
  const grids = gridReferences(breakdown, item.references)
  const drawingTitle = drawingReferenceTitle(breakdown)
  const gridTitle = grids.all.join('\n')
  const pending = item.pending_count
  const typedPath = item.quantity_path ?? 'count'
  const quantityPending = item.quantity_available === false
  if (item.row_kind && item.row_kind !== 'item') {
    return (
      <div
        className={`boq-row day3 heading-row ${item.row_kind}${selected ? ' selected' : ''}`}
        role="row"
        aria-selected={selected}
        onClick={onSelect}
        tabIndex={-1}
        data-item-id={item.id}
      >
        <div className="cell cell-check" role="cell" />
        <div className="cell" role="cell" />
        <div className="cell cell-desc heading-desc" role="cell">
          <EditableCell
            value={item.description}
            ariaLabel={`${item.row_kind === 'subheading' ? 'Subheading' : 'Note'} text`}
            placeholder={item.row_kind === 'subheading' ? 'Subheading' : 'Note'}
            maxLength={500}
            gridColumn="description"
            onCommit={(description) => onUpdate({ description })}
          />
        </div>
        <div className="row-actions always heading-actions" role="cell">
          {measured ? (
            <>
              <button type="button" className="icon-btn" aria-label="Move up" title="Move up" onClick={(event) => { event.stopPropagation(); onMove(-1) }}>
                <ArrowUp size={12} />
              </button>
              <button type="button" className="icon-btn" aria-label="Move down" title="Move down" onClick={(event) => { event.stopPropagation(); onMove(1) }}>
                <ArrowDown size={12} />
              </button>
            </>
          ) : null}
          <button type="button" className="icon-btn danger" aria-label={`Delete ${item.row_kind}`} title="Delete" onClick={(event) => { event.stopPropagation(); onDelete() }}>
            <Trash2 size={12} />
          </button>
        </div>
      </div>
    )
  }
  return (
    <div
      className={`boq-row day3${selected ? ' selected' : ''}${expanded ? ' expanded' : ''}${item.excluded ? ' excluded' : ''}`}
      role="row"
      aria-selected={selected}
      onClick={onSelect}
      onKeyDown={(event) => {
        if (event.key === 'Enter' && event.target === event.currentTarget) onSelect()
      }}
      tabIndex={-1}
      data-item-id={item.id}
    >
      <div className="cell cell-check" role="cell" onClick={(event) => event.stopPropagation()}>
        <input
          type="checkbox"
          aria-label={`Select row ${item.code || item.description || ''} for merge`}
          checked={checked}
          onChange={onToggleChecked}
        />
      </div>
      <div className="cell" role="cell">
        <EditableCell
          value={item.code}
          ariaLabel={`Item number for ${item.description || 'bill row'}`}
          maxLength={30}
          gridColumn="code"
          onCommit={(code) => onUpdate({ code })}
        />
      </div>
      <div className="cell cell-desc" role="cell" title={item.description || undefined}>
        <div className="desc-line">
          <EditableCell
            value={item.description}
            ariaLabel={`Description for item ${item.code || ''}`}
            placeholder="Describe the work"
            maxLength={500}
            gridColumn="description"
            autoFocus={focusDescription}
            onAutoFocused={onDescriptionFocused}
            onCommit={(description) => onUpdate({ description })}
          />
          {descriptionIsUserOverride(item.origin, item.description_source) ? (
            <span
              className="desc-source"
              title={`${descriptionOwnershipLabel(item.description_source)} — regeneration will not overwrite this text`}
            >
              edited
            </span>
          ) : null}
        </div>
        {item.flags.length > 0 ? (
          <div className="row-flags">
            {item.flags.map((flag) => (
              <span key={flag} className="flag-chip" title={flagTitle(flag)}>
                {flagLabel(flag)}
              </span>
            ))}
          </div>
        ) : null}
      </div>
      <div className="cell" role="cell">
        {typedPath === 'measured' ? (
          <span className="unit-fixed" title="Measured rows take their unit from the measurements">
            {item.display_unit ?? displayUnit(item.unit)}
          </span>
        ) : (
          <EditableCell
            value={item.unit}
            ariaLabel={`Unit for item ${item.code || ''}`}
            maxLength={20}
            required
            gridColumn="unit"
            onCommit={(unit) => onUpdate({ unit })}
          />
        )}
      </div>
      <div className="cell cell-qty" role="cell">
        <button
          type="button"
          className={`qty-button${item.override_quantity !== null ? ' overridden' : ''}`}
          onClick={(event) => {
            event.stopPropagation()
            onEditQuantity()
          }}
          aria-label={`Edit quantity for ${item.description || 'bill row'}. Current ${formatQuantity(item.effective_quantity)} ${item.unit}`}
          title={
            item.override_quantity !== null
              ? `Override ${formatQuantity(item.override_quantity)} · derived ${formatQuantity(item.derived_quantity)}`
              : `Derived from ${item.linked_count} linked occurrence(s)`
          }
        >
          {item.linked_count > 0 || item.quantity_adjustment !== '0.000' || typedPath !== 'count' ? <span className={`qty-dot${typedPath !== 'count' ? ' measured' : ''}`} /> : null}
          {quantityPending ? 'Pending' : formatQuantity(item.effective_quantity)}
        </button>
        {typedPath === 'measured' && item.measurement_count ? (
          <div className="qty-chips" title={`${item.measurement_count} contributing measurement(s)`}>
            <span className="qty-chip confirmed">{item.measurement_count} meas.</span>
            {item.pending_measurements ? <span className="qty-chip pending">{item.pending_measurements} pending</span> : null}
          </div>
        ) : null}
        {item.confirmed_count > 0 || pending > 0 ? (
          <div className="qty-chips" title={`${item.confirmed_count} confirmed · ${pending} pending`}>
            {item.confirmed_count > 0 ? (
              <span className="qty-chip confirmed">{item.confirmed_count}</span>
            ) : null}
            {pending > 0 ? <span className="qty-chip pending">{pending} pending</span> : null}
          </div>
        ) : null}
      </div>
      <div className="cell cell-num" role="cell">
        <EditableCell
          value={item.rate ?? ''}
          ariaLabel={`Rate for item ${item.code || ''}`}
          placeholder="—"
          inputMode="decimal"
          gridColumn="rate"
          onCommit={(rate) => onUpdate({ rate: rate.trim() === '' ? null : rate.trim() })}
        />
      </div>
      <div
        className="cell cell-amount"
        role="cell"
        title={item.amount === null ? 'No rate entered' : `${item.amount} ${currency}`}
      >
        {formatAmount(item.amount)}
      </div>
      <div className="cell cell-refs" role="cell" title={drawingTitle || undefined}>
        {drawings.shown.length ? (
          <>
            {drawings.shown.map((label) => (
              <span key={label} className="ref-pill">
                {label}
              </span>
            ))}
            {drawings.extra > 0 ? <span className="ref-more">+{drawings.extra}</span> : null}
          </>
        ) : (
          <span className="ref-empty">—</span>
        )}
      </div>
      <div
        className={`cell cell-refs${item.references?.review ? ' review' : ''}`}
        role="cell"
        title={
          gridTitle
            ? `${gridTitle}${item.references?.review ? `\n${item.references.review} reference(s) need review` : ''}`
            : undefined
        }
      >
        {grids.shown.length ? (
          <>
            {grids.shown.map((label) => (
              <span key={label} className="ref-pill grid">
                {label}
              </span>
            ))}
            {grids.extra > 0 ? <span className="ref-more">+{grids.extra}</span> : null}
            {item.references?.generated ? <span className="badge badge-ref">REF</span> : null}
            {item.references?.review ? <AlertTriangle size={9} aria-label="references need review" /> : null}
          </>
        ) : (
          <span className="ref-empty">{item.references?.missing ? `${item.references.missing} missing` : '—'}</span>
        )}
      </div>
      <div className="cell cell-status" role="cell">
        {measured && item.review_status ? (
          <span className={`status-pill tone-${reviewTone(item.review_status)}`} title={`Bill row: ${item.verification_state}`}>
            {REVIEW_STATUS_LABELS[item.review_status]}
          </span>
        ) : (
          <VerificationBadge state={item.verification_state} />
        )}
      </div>
      <div className="row-actions always" role="cell">
        <button
          type="button"
          className="icon-btn"
          aria-label={`${expanded ? 'Collapse' : 'Expand'} breakdown for ${item.description || item.code || 'bill row'}`}
          aria-expanded={expanded}
          title={expanded ? 'Collapse breakdown' : 'Expand breakdown'}
          onClick={(event) => {
            event.stopPropagation()
            onToggleExpanded()
          }}
        >
          <ChevronDown size={13} style={{ transform: expanded ? 'rotate(180deg)' : undefined }} />
        </button>
        <button
          type="button"
          className="icon-btn danger"
          aria-label={`Delete ${item.description || 'bill row'}`}
          title="Delete row"
          onClick={(event) => {
            event.stopPropagation()
            onDelete()
          }}
        >
          <Trash2 size={12} />
        </button>
      </div>
    </div>
  )
}

function QuantityEditor({
  item,
  onCancel,
  onSave,
}: {
  item: BOQItem
  onCancel: () => void
  onSave: (patch: Parameters<typeof api.updateItem>[1]) => Promise<unknown>
}) {
  const [saving, setSaving] = useState(false)
  const [adjustment, setAdjustment] = useState(
    item.quantity_adjustment === '0.000' ? '' : item.quantity_adjustment,
  )
  const [adjustmentReason, setAdjustmentReason] = useState(item.adjustment_reason)
  const [override, setOverride] = useState(item.override_quantity ?? '')
  const [overrideReason, setOverrideReason] = useState(item.override_reason)
  const [localError, setLocalError] = useState<string | null>(null)

  const save = async (patch: Parameters<typeof api.updateItem>[1]) => {
    setSaving(true)
    setLocalError(null)
    try {
      await onSave(patch)
    } catch (cause) {
      // Keep the editor open with the user's input so nothing typed is lost.
      setLocalError(cause instanceof Error ? cause.message : 'The quantity could not be saved.')
    } finally {
      setSaving(false)
    }
  }

  const submit = () => {
    const adjustmentValue = adjustment.trim()
    const overrideValue = override.trim()
    if (adjustmentValue !== '' && !Number.isFinite(Number(adjustmentValue.replace(/,/g, '')))) {
      setLocalError('The adjustment must be a number.')
      return
    }
    if (overrideValue !== '' && !Number.isFinite(Number(overrideValue.replace(/,/g, '')))) {
      setLocalError('The override must be a number.')
      return
    }
    if (overrideValue !== '' && overrideReason.trim() === '') {
      setLocalError('A reason is required when overriding the linked count.')
      return
    }
    if (adjustmentValue !== '' && Number(adjustmentValue) !== 0 && adjustmentReason.trim() === '') {
      setLocalError('Explain the adjustment so it stays auditable.')
      return
    }
    if (overrideValue !== '' && Number(overrideValue) < 0) {
      setLocalError('An override quantity cannot be negative.')
      return
    }
    void save({
      quantity_adjustment: adjustmentValue === '' ? '0' : adjustmentValue,
      adjustment_reason: adjustmentReason.trim(),
      override_quantity: overrideValue === '' ? null : overrideValue,
      override_reason: overrideReason.trim(),
      reason: overrideValue !== '' ? overrideReason.trim() : adjustmentReason.trim(),
    })
  }

  return (
    <div
      className="quantity-editor"
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.preventDefault()
          event.stopPropagation()
          onCancel()
        } else if (event.key === 'Enter' && (event.target as HTMLElement).tagName === 'INPUT') {
          event.preventDefault()
          submit()
        }
      }}
      role="group"
      aria-label={`Quantity for ${item.description || item.code || 'bill row'}`}
    >
      <div className="qe-summary">
        <span>
          Linked <strong>{item.linked_count}</strong>
        </span>
        <span>
          Derived <strong>{formatQuantity(item.derived_quantity)}</strong>
        </span>
        <span>
          Effective <strong>{formatQuantity(item.effective_quantity)}</strong>
        </span>
        <span style={{ marginLeft: 'auto' }}>Unit {item.unit}</span>
      </div>
      <div>
        <label className="field-label" htmlFor={`adj-${item.id}`}>
          Adjustment (+ / −)
        </label>
        <input
          id={`adj-${item.id}`}
          className="input"
          inputMode="decimal"
          value={adjustment}
          placeholder="0"
          onChange={(event) => setAdjustment(event.target.value)}
        />
      </div>
      <div>
        <label className="field-label" htmlFor={`adj-reason-${item.id}`}>
          Adjustment reason
        </label>
        <input
          id={`adj-reason-${item.id}`}
          className="input"
          value={adjustmentReason}
          placeholder="e.g. frame allowance"
          onChange={(event) => setAdjustmentReason(event.target.value)}
        />
      </div>
      <div>
        <label className="field-label" htmlFor={`override-${item.id}`}>
          Override quantity
        </label>
        <input
          id={`override-${item.id}`}
          className="input"
          inputMode="decimal"
          value={override}
          placeholder="Leave blank to use derived"
          onChange={(event) => setOverride(event.target.value)}
        />
      </div>
      <div>
        <label className="field-label" htmlFor={`override-reason-${item.id}`}>
          Override reason (required)
        </label>
        <input
          id={`override-reason-${item.id}`}
          className="input"
          value={overrideReason}
          placeholder="Why the measured count differs"
          onChange={(event) => setOverrideReason(event.target.value)}
        />
      </div>
      {localError ? (
        <div className="qe-wide badge badge-stale" role="alert" style={{ height: 'auto', padding: '4px 7px' }}>
          <AlertTriangle size={11} /> {localError}
        </div>
      ) : null}
      <div className="qe-actions">
        {item.override_quantity !== null ? (
          <button
            type="button"
            className="btn btn-sm"
            disabled={saving}
            onClick={() =>
              void save({
                override_quantity: null,
                override_reason: '',
                quantity_adjustment: adjustment.trim() === '' ? '0' : adjustment.trim(),
                adjustment_reason: adjustmentReason.trim(),
                reason: 'Override removed',
              })
            }
          >
            Clear override
          </button>
        ) : null}
        <span style={{ flex: 1 }} />
        <button type="button" className="btn btn-sm" onClick={onCancel}>
          Cancel
        </button>
        <button type="button" className="btn btn-sm btn-primary" onClick={submit} disabled={saving}>
          {saving ? 'Saving…' : 'Save quantity'}
        </button>
      </div>
    </div>
  )
}
