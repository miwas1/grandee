import { useEffect, useMemo, useRef, useState } from 'react'
import {
  CheckCircle2,
  CircleDashed,
  ClipboardCheck,
  GitMerge,
  Keyboard,
  MapPin,
  RefreshCw,
  RotateCcw,
  Search,
  X,
  XCircle,
} from 'lucide-react'

import type {
  Entity,
  EntityType,
  ReviewCompletion,
  ReviewDuplicateItem,
  ReviewQueueItem,
  Sheet,
} from '../api/types'
import { useReviewShortcuts } from '../hooks/useReviewShortcuts'
import { useReviewWorkspace } from '../hooks/useReviewWorkspace'
import {
  COMPLETION_NOTE,
  RECLASSIFY_CATEGORIES,
  REVIEW_SHORTCUTS,
  REVIEW_TABS,
  accuracySummary,
  clampPercent,
  clampReviewIndex,
  entityBoxForEntity,
  formatPercent,
  isCellItem,
  isDuplicateItem,
  isRegionItem,
  locateTargetFor,
  primaryEntityIds,
  queueItems,
  reclassifyTarget,
  regionIdFor,
  regionProgressPercent,
  reviewCategoryLabel,
  reviewItemKey,
  reviewItemKind,
  reviewOverlayFor,
  reviewTabCount,
  reviewTabDef,
  stepReviewIndex,
  type ReclassifyCategory,
  type ReviewLocateTarget,
  type ReviewOverlayTarget,
  type ReviewTabKey,
} from '../lib/review'
import { ConfirmDialog, ErrorBanner, Spinner, type ToastKind } from './ui'

function errorMessage(error: unknown): string {
  if (!error) return ''
  return error instanceof Error ? error.message : 'The review queues could not be loaded.'
}

// ---------------------------------------------------------------------------
// Completion header: verification progress (never accuracy) + accuracy status
// ---------------------------------------------------------------------------
function CompletionHeader({
  completion,
  refreshing,
}: {
  completion: ReviewCompletion
  refreshing: boolean
}) {
  const pct = clampPercent(completion.percent_verified)
  const regionsPct = regionProgressPercent(completion.regions_reviewed, completion.regions_total)
  const accuracy = accuracySummary(completion.accuracy)
  return (
    <section className="review-completion" aria-label="Verification progress and detection accuracy">
      <div className="review-progress-head">
        <h3>Verification progress</h3>
        <span className="review-progress-value">{formatPercent(completion.percent_verified)}</span>
      </div>
      <div
        className="review-meter"
        role="meter"
        aria-label="Occurrences reviewed"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(pct)}
        aria-valuetext={`${formatPercent(completion.percent_verified)} of occurrences reviewed`}
      >
        <span className="review-meter-fill" style={{ width: `${pct}%` }} />
      </div>
      <div className="review-progress-counts">
        <span className="review-count verified">
          <CheckCircle2 size={11} /> {completion.verified} verified
        </span>
        <span className="review-count rejected">
          <XCircle size={11} /> {completion.rejected} rejected
        </span>
        <span className="review-count unverified">
          <CircleDashed size={11} /> {completion.unverified} unverified
        </span>
      </div>
      <div className="review-region-progress">
        Regions reviewed: <strong>{completion.regions_reviewed}</strong> of{' '}
        <strong>{completion.regions_total}</strong>
        {completion.regions_total > 0 ? ` (${formatPercent(regionsPct)})` : ''}
      </div>
      <p className="review-completion-note">{COMPLETION_NOTE}</p>
      <div className={`review-accuracy ${accuracy.measured ? 'measured' : 'unmeasured'}`} aria-label="Detection accuracy">
        <div className="review-accuracy-head">
          <strong>{accuracy.headline}</strong>
          {refreshing ? <span className="review-refreshing">Refreshing…</span> : null}
        </div>
        {accuracy.measured ? (
          <>
            <div className="review-accuracy-metrics">
              <span>
                <em>Precision</em> {accuracy.precision}
              </span>
              <span>
                <em>Recall</em> {accuracy.recall}
              </span>
              <span>
                <em>F1</em> {accuracy.f1}
              </span>
            </div>
            <div className="review-accuracy-detail">
              {accuracy.detail}
              {accuracy.reason ? ` ${accuracy.reason}` : ''}
            </div>
          </>
        ) : (
          <div className="review-accuracy-detail">{accuracy.reason}</div>
        )}
      </div>
    </section>
  )
}

function ItemMeta({ item, entity }: { item: ReviewQueueItem; entity: Entity | null }) {
  const chips: string[] = []
  if (isCellItem(item)) {
    chips.push(`row ${item.cell_row + 1}, col ${item.cell_col + 1}`)
  } else if (isRegionItem(item)) {
    chips.push(item.source ? `${item.source} region` : 'region')
  } else if (isDuplicateItem(item)) {
    if (new Set(item.sheet_ids).size > 1) chips.push('cross-sheet')
  } else if (item.entity_id) {
    if ('score' in item && typeof item.score === 'number') chips.push(`score ${item.score.toFixed(2)}`)
    if ('category' in item && typeof item.category === 'string') {
      chips.push(reviewCategoryLabel(item.category))
    }
    if ('tag' in item && typeof item.tag === 'string') {
      const tag = item.tag.trim()
      chips.push(tag ? `tag ${tag}` : 'no tag')
    }
    if ('subtype' in item && typeof item.subtype === 'string') {
      const subtype = item.subtype.trim()
      chips.push(subtype ? `subtype ${subtype}` : 'no subtype')
    }
    if ('has_grid_reference' in item && item.has_grid_reference === false) chips.push('no grid reference')
    if ('has_bill_row' in item && item.has_bill_row === false) chips.push('no bill row')
    if ('flags' in item && Array.isArray(item.flags)) {
      for (const flag of item.flags) chips.push(String(flag).replace(/_/g, ' '))
    }
  } else {
    if ('item_code' in item && typeof item.item_code === 'string') chips.push(`row ${item.item_code}`)
    if ('flags' in item && Array.isArray(item.flags)) {
      for (const flag of item.flags) chips.push(String(flag).replace(/_/g, ' '))
    }
  }
  if (!('tag' in item) && entity?.tag) chips.push(`tag ${entity.tag}`)
  if (chips.length === 0) return null
  return (
    <span className="review-item-meta">
      {chips.map((chip) => (
        <span key={chip} className="review-chip">
          {chip}
        </span>
      ))}
    </span>
  )
}

// ---------------------------------------------------------------------------
// Review panel
// ---------------------------------------------------------------------------
export function ReviewPanel({
  projectId,
  sheets,
  entityTypes,
  notify,
  onClose,
  onLocate,
  onFindSimilar,
  onUndo,
  onRedo,
  undoAvailable,
  redoAvailable,
  onRegionOverlayChange,
}: {
  projectId: string
  sheets: Sheet[]
  entityTypes: EntityType[]
  notify: (message: string, kind?: ToastKind) => void
  onClose: () => void
  onLocate: (target: ReviewLocateTarget) => void
  onFindSimilar: (entityId: string, sheetId: string) => void
  onUndo: () => void
  onRedo: () => void
  undoAvailable: boolean
  redoAvailable: boolean
  onRegionOverlayChange: (overlay: ReviewOverlayTarget | null) => void
}) {
  const review = useReviewWorkspace(projectId, true, notify)
  const workspace = review.workspace
  const panelRef = useRef<HTMLElement>(null)
  const tagInputRef = useRef<HTMLInputElement>(null)
  const tagSaveRef = useRef('')

  // `tabChoice` stays null until the user clicks a tab; until then the panel
  // shows the first queue with items once the workspace loads (`autoTab`).
  const [tabChoice, setTabChoice] = useState<ReviewTabKey | null>(null)
  const [autoTab, setAutoTab] = useState<ReviewTabKey | null>(null)
  // The item the user picked (click, J/K). When it leaves the queue the
  // selection falls back to whatever now sits at the same index, so C / X flow
  // through a queue without an effect syncing state.
  const [requestedKey, setRequestedKey] = useState<string | null>(null)
  const [rejectPrompt, setRejectPrompt] = useState<{ key: string; reason: string } | null>(null)
  const [tagDraft, setTagDraft] = useState<{ key: string; value: string } | null>(null)
  const [pendingMerge, setPendingMerge] = useState<{
    keepId: string
    absorbId: string
    label: string
  } | null>(null)
  const [lastRejected, setLastRejected] = useState<{
    ids: string[]
    label: string
    reason: string
  } | null>(null)
  const [showRegion, setShowRegion] = useState(false)
  // Index of the last selected item; used as the fallback position when that
  // item leaves the queue so the next item takes its place.
  const [previousIndex, setPreviousIndex] = useState(0)

  useEffect(() => {
    panelRef.current?.focus()
  }, [])

  // On first load, land on the first queue that actually has items. The
  // chosen tab is frozen once so later refetches never yank the user away.
  if (workspace && autoTab === null) {
    const firstWithItems = REVIEW_TABS.find((def) => reviewTabCount(workspace, def.key) > 0)
    setAutoTab(firstWithItems?.key ?? 'unverified')
  }
  const tab = tabChoice ?? autoTab ?? 'unverified'
  const items = useMemo(() => queueItems(workspace, tab), [workspace, tab])
  const keys = useMemo(() => items.map((item) => reviewItemKey(tab, item)), [items, tab])
  const requestedIndex = requestedKey ? keys.indexOf(requestedKey) : -1
  const selectedIndex =
    items.length === 0
      ? -1
      : requestedIndex >= 0
        ? requestedIndex
        : clampReviewIndex(previousIndex, items.length)
  const selectedKey = selectedIndex >= 0 ? keys[selectedIndex] : null
  const selectedItem = selectedIndex >= 0 ? items[selectedIndex] : null
  const sheetsById = useMemo(() => new Map(sheets.map((sheet) => [sheet.id, sheet])), [sheets])
  const entitiesById = useMemo(
    () => new Map(review.entities.map((entity) => [entity.id, entity])),
    [review.entities],
  )
  const selectedEntity = selectedItem?.entity_id
    ? (entitiesById.get(selectedItem.entity_id) ?? null)
    : null

  // Outline the selected region or empty cell while "Show region on drawing" is on.
  const overlay = useMemo(() => reviewOverlayFor(selectedItem, showRegion), [selectedItem, showRegion])
  const overlayKey = overlay ? `${overlay.kind}|${overlay.bbox.join(',')}|${overlay.label}` : ''

  // Latest values read by the locate/overlay effects without re-firing on refetch.
  const itemsRef = useRef(items)
  const keysRef = useRef(keys)
  const entitiesRef = useRef(review.entities)
  const onLocateRef = useRef(onLocate)
  const overlayRef = useRef<ReviewOverlayTarget | null>(overlay)
  const onOverlayRef = useRef(onRegionOverlayChange)
  useEffect(() => {
    itemsRef.current = items
    keysRef.current = keys
    entitiesRef.current = review.entities
    onLocateRef.current = onLocate
    overlayRef.current = overlay
    onOverlayRef.current = onRegionOverlayChange
  })

  // Selecting an item jumps to it on its sheet (entity, region or bill row).
  useEffect(() => {
    if (!selectedKey) return
    const index = keysRef.current.indexOf(selectedKey)
    const item = index >= 0 ? itemsRef.current[index] : null
    if (!item) return
    onLocateRef.current(locateTargetFor(item, entityBoxForEntity(entitiesRef.current, item.entity_id)))
  }, [selectedKey, tab])

  useEffect(() => {
    onOverlayRef.current(overlayRef.current)
  }, [overlayKey])
  useEffect(() => () => onOverlayRef.current(null), [])

  // -- selection and prompts --------------------------------------------------
  const selectKey = (key: string, index?: number) => {
    const resolved = index ?? keys.indexOf(key)
    if (resolved >= 0) setPreviousIndex(resolved)
    setRequestedKey(key)
    setRejectPrompt((current) => (current && current.key !== key ? null : current))
    setTagDraft((current) => (current && current.key !== key ? null : current))
  }

  const selectTab = (next: ReviewTabKey) => {
    if (next === tab) return
    setPreviousIndex(0)
    setTabChoice(next)
    setRequestedKey(null)
    setRejectPrompt(null)
    setTagDraft(null)
    setLastRejected(null)
  }

  const moveSelection = (delta: 1 | -1) => {
    if (items.length === 0) return
    const next = stepReviewIndex(selectedIndex, items.length, delta)
    if (next < 0) return
    setPreviousIndex(next)
    selectKey(keys[next], next)
  }

  const handleShow = (item: ReviewQueueItem, key: string) => {
    selectKey(key)
    onLocate(locateTargetFor(item, entityBoxForEntity(review.entities, item.entity_id)))
  }

  // -- occurrence actions -----------------------------------------------------
  const confirmItem = (item: ReviewQueueItem) => {
    const ids = primaryEntityIds(item)
    if (ids.length === 0) return
    setRejectPrompt(null)
    void review.confirm(ids).catch(() => undefined)
  }

  const openRejectPrompt = (item: ReviewQueueItem, key: string) => {
    if (!item.entity_id) return
    selectKey(key)
    setRejectPrompt({ key, reason: '' })
  }

  const submitReject = (item: ReviewQueueItem, reason: string) => {
    const ids = primaryEntityIds(item)
    if (ids.length === 0) return
    const label = item.label
    setRejectPrompt(null)
    void review
      .reject(ids, reason)
      .then(() => setLastRejected({ ids, label, reason }))
      .catch(() => undefined)
  }

  const restoreLastRejected = () => {
    if (!lastRejected) return
    const ids = lastRejected.ids
    void review
      .restore(ids)
      .then(() => setLastRejected(null))
      .catch(() => undefined)
  }

  const openMerge = (item: ReviewDuplicateItem, key: string) => {
    if (!item.entity_id) return
    selectKey(key)
    setPendingMerge({ keepId: item.entity_id, absorbId: item.other_entity_id, label: item.label })
  }

  const confirmMerge = () => {
    const pending = pendingMerge
    if (!pending) return
    setPendingMerge(null)
    void review.merge(pending.keepId, [pending.absorbId]).catch(() => undefined)
  }

  const reclassifySelected = (category: ReclassifyCategory) => {
    if (!selectedItem?.entity_id) return
    const typeId = reclassifyTarget(entityTypes, category)
    if (!typeId) {
      notify(`No ${category} classification is available in this project.`, 'error')
      return
    }
    const label =
      RECLASSIFY_CATEGORIES.find((row) => row.category === category)?.label ??
      reviewCategoryLabel(category)
    void review.reclassify(selectedItem.entity_id, typeId, label).catch(() => undefined)
  }

  const findSimilarSelected = () => {
    if (!selectedItem?.entity_id) return
    const sheetId = selectedItem.sheet_id ?? selectedEntity?.sheet_id ?? null
    if (!sheetId) return
    onFindSimilar(selectedItem.entity_id, sheetId)
  }

  const commitTag = () => {
    if (!selectedKey || !selectedItem?.entity_id) return
    const entityId = selectedItem.entity_id
    const currentTag = (entitiesById.get(entityId)?.tag ?? '').trim()
    const value = (tagDraft && tagDraft.key === selectedKey ? tagDraft.value : currentTag).trim()
    if (value === currentTag) return
    const saveKey = `${entityId}:${value}`
    if (tagSaveRef.current === saveKey) return
    tagSaveRef.current = saveKey
    setTagDraft({ key: selectedKey, value })
    void review.setTag(entityId, value).catch(() => {
      tagSaveRef.current = ''
    })
  }

  const focusTagEditor = () => {
    if (!selectedItem?.entity_id) return
    const input = tagInputRef.current
    if (!input) return
    input.focus()
    input.select()
  }

  // -- region actions ---------------------------------------------------------
  const markRegion = (item: ReviewQueueItem, status: 'reviewed' | 'no_entities') => {
    const regionId = regionIdFor(item)
    if (!regionId) return
    void review.markRegion(regionId, status).catch(() => undefined)
  }

  // -- keyboard ---------------------------------------------------------------
  const handleCancel = () => {
    if (rejectPrompt) {
      setRejectPrompt(null)
      return
    }
    if (tagDraft && tagDraft.key === selectedKey) {
      setTagDraft(null)
      return
    }
    onClose()
  }

  useReviewShortcuts(true, {
    onNext: () => moveSelection(1),
    onPrevious: () => moveSelection(-1),
    onConfirm: () => {
      if (selectedItem) confirmItem(selectedItem)
    },
    onReject: () => {
      if (selectedItem && selectedKey) openRejectPrompt(selectedItem, selectedKey)
    },
    onRestore: restoreLastRejected,
    onTag: focusTagEditor,
    onClassify: reclassifySelected,
    onFindSimilar: findSimilarSelected,
    onMarkRegion: () => {
      if (selectedItem) markRegion(selectedItem, 'reviewed')
    },
    onUndo: () => {
      if (undoAvailable) onUndo()
    },
    onRedo: () => {
      if (redoAvailable) onRedo()
    },
    onCancel: handleCancel,
  })

  // -- shared action buttons --------------------------------------------------
  const renderEntityActions = (item: ReviewQueueItem, key: string, variant: 'row' | 'selected') => {
    const duplicate = isDuplicateItem(item)
    return (
      <>
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => handleShow(item, key)}
          title="Jump to this occurrence on the drawing"
        >
          <MapPin size={11} /> {variant === 'selected' ? 'Show on drawing' : 'Show'}
        </button>
        {duplicate ? (
          <>
            <button
              type="button"
              className="btn btn-sm"
              disabled={review.busy}
              onClick={() => openMerge(item, key)}
              title="Merge the other occurrence into this one (with confirmation)"
            >
              <GitMerge size={11} /> Merge into other
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={review.busy}
              onClick={() => confirmItem(item)}
              title="Both occurrences are real — confirm both"
            >
              <CheckCircle2 size={11} /> Confirm both
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={review.busy}
              onClick={() => openRejectPrompt(item, key)}
              title="Neither occurrence is real — reject both"
            >
              <XCircle size={11} /> Reject both…
            </button>
          </>
        ) : (
          <>
            <button
              type="button"
              className="btn btn-sm"
              disabled={review.busy}
              onClick={() => confirmItem(item)}
              title="Confirm occurrence (C)"
            >
              <CheckCircle2 size={11} /> Confirm
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={review.busy}
              onClick={() => openRejectPrompt(item, key)}
              title="Reject occurrence (X)"
            >
              <XCircle size={11} /> Reject…
            </button>
          </>
        )}
      </>
    )
  }

  const renderRegionActions = (item: ReviewQueueItem, key: string, variant: 'row' | 'selected') => (
    <>
      <button
        type="button"
        className="btn btn-sm"
        onClick={() => handleShow(item, key)}
        title="Zoom to this region on the drawing"
      >
        <MapPin size={11} /> {variant === 'selected' ? 'Show on drawing' : 'Show'}
      </button>
      <button
        type="button"
        className="btn btn-sm"
        disabled={review.busy}
        onClick={() => markRegion(item, 'reviewed')}
        title="Mark this region reviewed (M)"
      >
        <CheckCircle2 size={11} /> Mark reviewed
      </button>
      <button
        type="button"
        className="btn btn-sm"
        disabled={review.busy}
        onClick={() => markRegion(item, 'no_entities')}
        title="This region contains no doors or windows"
      >
        No entities
      </button>
    </>
  )

  const renderRowActions = (item: ReviewQueueItem, key: string) => (
    <button
      type="button"
      className="btn btn-sm"
      onClick={() => handleShow(item, key)}
      title="Select this bill row in the bill"
    >
      <MapPin size={11} /> Open row
    </button>
  )

  const tabDef = reviewTabDef(tab)
  const tagValue =
    tagDraft && tagDraft.key === selectedKey ? tagDraft.value : (selectedEntity?.tag ?? '')
  const tagUnchanged = tagValue.trim() === (selectedEntity?.tag ?? '').trim()
  const workspaceEmpty =
    workspace !== undefined &&
    workspace.completion.occurrences_total === 0 &&
    workspace.completion.regions_total === 0

  return (
    <aside
      ref={panelRef}
      className="review-panel"
      role="region"
      aria-label="Review workspace"
      tabIndex={-1}
    >
      <header className="inspector-head review-head">
        <span className="inspector-title review-title" id="review-title">
          <ClipboardCheck size={12} /> Review
        </span>
        <div className="review-head-actions">
          <button
            type="button"
            className="icon-btn"
            onClick={() => void review.retry()}
            disabled={review.refreshing}
            title="Refresh review queues"
            aria-label="Refresh review queues"
          >
            <RefreshCw size={13} className={review.refreshing ? 'review-spin' : undefined} />
          </button>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            title="Close Review (Esc)"
            aria-label="Close Review"
          >
            <X size={14} />
          </button>
        </div>
      </header>

      {review.loading ? (
        <div className="review-state">
          <Spinner label="Loading review queues…" />
        </div>
      ) : review.error && !workspace ? (
        <div className="review-state">
          <ErrorBanner
            message={errorMessage(review.error)}
            onRetry={() => void review.retry()}
          />
        </div>
      ) : workspace ? (
        <>
          <CompletionHeader completion={workspace.completion} refreshing={review.refreshing} />
          <div className="review-tabs" role="tablist" aria-label="Review queues">
            {REVIEW_TABS.map((def) => {
              const count = reviewTabCount(workspace, def.key)
              return (
                <button
                  key={def.key}
                  type="button"
                  role="tab"
                  id={`review-tab-${def.key}`}
                  aria-selected={tab === def.key}
                  aria-controls="review-tabpanel"
                  className={`review-tab${tab === def.key ? ' active' : ''}${count === 0 ? ' empty' : ''}`}
                  onClick={() => selectTab(def.key)}
                  title={def.description}
                >
                  {def.shortLabel}
                  <span className="review-tab-count">{count}</span>
                </button>
              )
            })}
          </div>
          <div
            className="review-body"
            id="review-tabpanel"
            role="tabpanel"
            aria-labelledby={`review-tab-${tab}`}
          >
            <p className="review-queue-desc">{tabDef.description}</p>
            {review.error ? (
              <ErrorBanner
                message={errorMessage(review.error)}
                onRetry={() => void review.retry()}
              />
            ) : null}
            {items.length === 0 ? (
              <div className="review-empty">
                <CheckCircle2 size={18} />
                <strong>Nothing in this queue</strong>
                <p>
                  {workspaceEmpty
                    ? 'Run Analyse Drawings to detect occurrences, then review them here.'
                    : tabDef.description}
                </p>
              </div>
            ) : (
              <>
                {selectedItem && selectedKey ? (
                  <section className="review-selected" aria-label="Selected item actions">
                    <div className="review-selected-head">
                      <span className="review-selected-pos">
                        {selectedIndex + 1} of {items.length}
                      </span>
                      <strong className="review-selected-label">{selectedItem.label}</strong>
                    </div>
                    <div className="review-selected-reason">
                      <span>{selectedItem.reason}</span>
                      {selectedEntity ? (
                        <span className="badge badge-type">
                          {reviewCategoryLabel(selectedEntity.category)}
                        </span>
                      ) : null}
                      {selectedEntity ? (
                        <span
                          className={`badge badge-${
                            selectedEntity.verification === 'verified'
                              ? 'verified'
                              : selectedEntity.verification === 'rejected'
                                ? 'stale'
                                : 'unverified'
                          }`}
                        >
                          {selectedEntity.verification}
                        </span>
                      ) : null}
                    </div>
                    {selectedItem.entity_id ? (
                      <>
                        <div className="review-action-row">
                          {renderEntityActions(selectedItem, selectedKey, 'selected')}
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={findSimilarSelected}
                            title="Find similar symbols (F)"
                          >
                            <Search size={11} /> Find similar
                          </button>
                        </div>
                        <div className="review-action-row">
                          <span className="field-label">Reclassify</span>
                          {RECLASSIFY_CATEGORIES.map((row) => (
                            <button
                              key={row.category}
                              type="button"
                              className="btn btn-sm"
                              disabled={review.busy}
                              onClick={() => reclassifySelected(row.category)}
                              title={`Reclassify as ${row.label.toLowerCase()} (${row.key})`}
                            >
                              {row.label} <kbd>{row.key}</kbd>
                            </button>
                          ))}
                        </div>
                        <div className="review-tag-row">
                          <label className="field-label" htmlFor="review-tag-input">
                            Tag
                          </label>
                          <input
                            id="review-tag-input"
                            ref={tagInputRef}
                            className="input"
                            maxLength={40}
                            placeholder="e.g. D01 (T)"
                            value={tagValue}
                            disabled={review.busy}
                            onChange={(event) => {
                              if (selectedKey) setTagDraft({ key: selectedKey, value: event.target.value })
                            }}
                            onKeyDown={(event) => {
                              if (event.key === 'Enter') {
                                event.preventDefault()
                                commitTag()
                              } else if (event.key === 'Escape') {
                                event.preventDefault()
                                event.stopPropagation()
                                setTagDraft(null)
                                event.currentTarget.blur()
                              }
                            }}
                            onBlur={() => {
                              if (selectedKey && tagDraft?.key === selectedKey) commitTag()
                            }}
                          />
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={review.busy || tagUnchanged}
                            onClick={commitTag}
                          >
                            Save tag
                          </button>
                        </div>
                      </>
                    ) : isRegionItem(selectedItem) || isCellItem(selectedItem) ? (
                      <div className="review-action-row">
                        {renderRegionActions(selectedItem, selectedKey, 'selected')}
                      </div>
                    ) : (
                      <div className="review-action-row">
                        {renderRowActions(selectedItem, selectedKey)}
                      </div>
                    )}
                    {rejectPrompt && rejectPrompt.key === selectedKey ? (
                      <div className="review-reject" role="group" aria-label="Reject occurrence">
                        <label className="field-label" htmlFor="review-reject-reason">
                          Rejection reason (optional)
                        </label>
                        <div className="review-reject-row">
                          <input
                            id="review-reject-reason"
                            className="input"
                            autoFocus
                            maxLength={300}
                            placeholder="e.g. not a door, duplicate of D-04"
                            value={rejectPrompt.reason}
                            disabled={review.busy}
                            onChange={(event) =>
                              setRejectPrompt((current) =>
                                current ? { ...current, reason: event.target.value } : current,
                              )
                            }
                            onKeyDown={(event) => {
                              if (event.key === 'Escape') {
                                event.preventDefault()
                                event.stopPropagation()
                                setRejectPrompt(null)
                              } else if (event.key === 'Enter') {
                                event.preventDefault()
                                submitReject(selectedItem, rejectPrompt.reason.trim())
                              }
                            }}
                          />
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            disabled={review.busy}
                            onClick={() =>
                              submitReject(selectedItem, rejectPrompt.reason.trim())
                            }
                          >
                            Reject
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => setRejectPrompt(null)}
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    ) : null}
                  </section>
                ) : null}

                {lastRejected ? (
                  <div className="review-last-rejected" role="status">
                    <span>
                      Rejected <strong>{lastRejected.label}</strong>
                      {lastRejected.reason ? ` — ${lastRejected.reason}` : ''}
                    </span>
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={review.busy}
                      onClick={restoreLastRejected}
                    >
                      <RotateCcw size={11} /> Restore (U)
                    </button>
                  </div>
                ) : null}

                <ol className="review-list" aria-label={`${tabDef.label} queue`}>
                  {items.map((item, index) => {
                    const key = keys[index]
                    const selected = key === selectedKey
                    const sheet = item.sheet_id ? (sheetsById.get(item.sheet_id) ?? null) : null
                    const entity = item.entity_id ? (entitiesById.get(item.entity_id) ?? null) : null
                    const kind = reviewItemKind(item)
                    return (
                      <li key={key} className={`review-item kind-${kind}${selected ? ' selected' : ''}`}>
                        <button
                          type="button"
                          className="review-item-main"
                          onClick={() => selectKey(key, index)}
                          aria-current={selected ? 'true' : undefined}
                          title="Select and show on the drawing"
                        >
                          <span className="review-item-top">
                            <span className="review-item-label">{item.label}</span>
                            <span className="review-sheet-badge">
                              {sheet?.display_name ?? (item.sheet_id ? 'Sheet' : 'Bill')}
                            </span>
                          </span>
                          <span className="review-item-reason">{item.reason}</span>
                          <ItemMeta item={item} entity={entity} />
                        </button>
                        <div className="review-item-actions">
                          {item.entity_id
                            ? renderEntityActions(item, key, 'row')
                            : isRegionItem(item) || isCellItem(item)
                              ? renderRegionActions(item, key, 'row')
                              : renderRowActions(item, key)}
                        </div>
                      </li>
                    )
                  })}
                </ol>
              </>
            )}
          </div>
          <footer className="review-foot">
            <label className="review-toggle" title="Outline the selected region or empty cell on the drawing">
              <input
                type="checkbox"
                checked={showRegion}
                onChange={(event) => setShowRegion(event.target.checked)}
              />
              Show region on drawing
            </label>
            <details className="review-legend">
              <summary>
                <Keyboard size={11} /> Shortcuts
              </summary>
              <dl>
                {REVIEW_SHORTCUTS.map((row) => (
                  <div key={row.keys} className="review-legend-row">
                    <dt>
                      <kbd>{row.keys}</kbd>
                    </dt>
                    <dd>{row.label}</dd>
                  </div>
                ))}
              </dl>
            </details>
          </footer>
        </>
      ) : (
        <div className="review-state">
          <Spinner label="Loading review queues…" />
        </div>
      )}

      {pendingMerge ? (
        <ConfirmDialog
          title="Merge duplicate occurrences?"
          description={`${pendingMerge.label}. The second occurrence will be marked as a rejected duplicate of the first and kept as evidence. The bill quantity drops by one. You can undo this.`}
          confirmLabel="Merge occurrences"
          busy={review.busy}
          onCancel={() => setPendingMerge(null)}
          onConfirm={confirmMerge}
        />
      ) : null}
    </aside>
  )
}
