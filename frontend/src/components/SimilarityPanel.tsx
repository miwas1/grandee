import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  Check,
  ChevronDown,
  Crosshair,
  Eye,
  MinusCircle,
  MousePointerClick,
  PlusCircle,
  RotateCcw,
  ScanSearch,
  Square,
  Trash2,
  X,
} from 'lucide-react'

import { api } from '../api/client'
import type { BOQSection, Drawing, EntityType, SearchScope, Sheet, SimilarityMatch } from '../api/types'
import type { SimilarityWorkspace } from '../hooks/useSimilarityWorkspace'
import {
  COMPONENT_LABELS,
  FLAG_LABELS,
  SCOPE_LABELS,
  formatScore,
  kindLabel,
  nextIndex,
  planSentence,
  reviewCounts,
  signed,
  signedMoney,
  sortMatches,
  transformLabel,
  visibleMatches,
} from '../lib/similarity'
import { Modal, Spinner } from './ui'

const GALLERY_COLUMNS = 2

export function SimilarityPanel({
  workspace,
  sheet,
  drawings,
  entityTypes,
  sections,
  currency,
  onView,
}: {
  workspace: SimilarityWorkspace
  sheet: Sheet
  drawings: Drawing[]
  entityTypes: EntityType[]
  sections: BOQSection[]
  currency: string
  onView: (match: SimilarityMatch) => void
}) {
  const w = workspace
  const sheets = useMemo(() => drawings.flatMap((drawing) => drawing.sheets), [drawings])
  const floors = useMemo(() => [...new Set(sheets.map((row) => row.floor.trim()).filter(Boolean))].sort(), [sheets])
  const items = useMemo(() => sections.flatMap((section) => section.items.map((item) => ({ ...item, section: section.title }))), [sections])
  const typeOptions = entityTypes.filter((type) => (w.category === 'other' ? ['door', 'window', 'other'].includes(type.category) : type.category === w.category))
  const sheetOrder = w.search ? (w.search.progress.sheets_total ? sheets.map((row) => row.id) : []) : []
  const counts = reviewCounts(w.matches, w.threshold, w.hideConfirmed)
  const shown = useMemo(
    () =>
      sortMatches(
        visibleMatches(w.matches, {
          threshold: w.threshold,
          filter: w.filter,
          hideConfirmed: w.hideConfirmed,
          sheetId: w.sheetOnly ? sheet.id : null,
        }),
        'sheet',
        sheetOrder,
      ),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [w.matches, w.threshold, w.filter, w.hideConfirmed, w.sheetOnly, sheet.id, sheets],
  )
  const visibleProposed = shown.filter((row) => row.status === 'proposed')
  const selectedProposed = w.selectedIds.filter((id) => w.matches.some((row) => row.id === id && row.status === 'proposed'))
  const selectedAny = w.selectedIds.filter((id) => w.matches.some((row) => row.id === id))
  const examples = w.template?.examples ?? []
  const galleryRef = useRef<HTMLDivElement>(null)
  const [openDetail, setOpenDetail] = useState<string | null>(null)

  // Keep keyboard focus on the focused card.
  useEffect(() => {
    if (!w.focusedId || !galleryRef.current) return
    const card = galleryRef.current.querySelector<HTMLElement>(`[data-match-id="${w.focusedId}"]`)
    if (card && galleryRef.current.contains(document.activeElement)) card.focus()
    card?.scrollIntoView({ block: 'nearest' })
  }, [w.focusedId])

  const onGalleryKey = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if ((event.target as HTMLElement).closest('select, input, button.match-action')) return
    const index = shown.findIndex((row) => row.id === w.focusedId)
    const key = event.key
    // Gallery keys belong to Find Similar only: stop them reaching the app-level
    // A/R shortcuts that would switch panels underneath the reviewer.
    const consume = () => {
      event.preventDefault()
      event.stopPropagation()
      event.nativeEvent.stopImmediatePropagation?.()
    }
    if (['ArrowRight', 'ArrowLeft', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(key)) {
      consume()
      const next = nextIndex(index, key, shown.length, GALLERY_COLUMNS)
      if (next >= 0) w.setFocusedId(shown[next].id)
      return
    }
    const focused = index >= 0 ? shown[index] : null
    if (!focused) return
    if (key === ' ') {
      consume()
      w.toggleSelected(focused.id)
    } else if (key.toLowerCase() === 'a') {
      consume()
      if (focused.status !== 'accepted') void w.requestDecision('accept', [focused.id])
    } else if (key.toLowerCase() === 'r') {
      consume()
      if (focused.status !== 'rejected') void w.requestDecision('reject', [focused.id])
    } else if (key === 'Enter' || key.toLowerCase() === 'v') {
      consume()
      onView(focused)
    }
  }

  const scopeReady =
    w.scope === 'region' ? Boolean(w.region) : w.scope === 'floor' ? Boolean(w.floor) : w.scope === 'drawings' ? w.drawingIds.length > 0 : true
  const canSearch = Boolean(w.selection || w.template) && scopeReady && !w.running && !w.busy
  const progress = w.search?.progress
  const staleTemplate = w.search && w.template && w.search.template_id === w.template.id && w.template.version !== w.search.template_version

  return (
    <aside className="inspector similarity-panel" aria-label="Find similar">
      <div className="inspector-head">
        <span className="inspector-title">
          <ScanSearch size={12} style={{ display: 'inline', verticalAlign: -2, marginRight: 4 }} />
          Find similar
        </span>
        {w.template ? <span className="badge badge-type" title="Active template">{w.template.name}</span> : null}
      </div>

      <div className="inspector-scroll">
        {/* 1. Symbol ------------------------------------------------------------------ */}
        <section className="inspector-section" aria-labelledby="fs-symbol">
          <div className="inspector-title" id="fs-symbol">1 · Symbol</div>
          <div className="similarity-tools" role="group" aria-label="Choose the example symbol">
            <button
              type="button"
              className={`tool-btn${w.tool === 'draw' ? ' active' : ''}`}
              aria-pressed={w.tool === 'draw'}
              onClick={() => w.setTool(w.tool === 'draw' ? 'none' : 'draw')}
              title="Drag a box around one symbol (B)"
            >
              <Square size={12} /> Draw box <kbd>B</kbd>
            </button>
            <button
              type="button"
              className={`tool-btn${w.tool === 'pick' ? ' active' : ''}`}
              aria-pressed={w.tool === 'pick'}
              onClick={() => w.setTool(w.tool === 'pick' ? 'none' : 'pick')}
              title="Click an existing marker or detected symbol (P)"
            >
              <MousePointerClick size={12} /> Pick marker <kbd>P</kbd>
            </button>
          </div>
          {w.templates.length ? (
            <label className="field">
              <span className="field-label">Or reuse a template</span>
              <select className="select" value={w.template?.id ?? ''} onChange={(event) => w.chooseTemplate(event.target.value || null)}>
                <option value="">— new from selection —</option>
                {w.templates.map((row) => (
                  <option key={row.id} value={row.id}>
                    {row.name} · {row.positive_count}+ / {row.negative_count}−
                  </option>
                ))}
              </select>
            </label>
          ) : null}

          {w.busy && !w.running ? <div className="empty-note"><Spinner label={w.busy} /></div> : null}
          {w.selection ? (
            <div className="similarity-selection-card">
              {w.template?.examples[0] ? (
                <img src={api.exampleCropUrl(w.template.examples[0].id)} alt="Template example symbol" className="similarity-thumb" />
              ) : (
                <div className="similarity-thumb similarity-thumb-empty" aria-hidden="true">
                  <Crosshair size={16} />
                </div>
              )}
              <div style={{ flex: 1, minWidth: 0 }}>
                <div className="entity-ref">{w.selection.label}</div>
                <div className="entity-sub">
                  {sheets.find((row) => row.id === w.selection?.sheet_id)?.display_name ?? 'Sheet'} · drag the box or its corners; arrows nudge, Shift+arrows resize
                </div>
              </div>
              <button type="button" className="tool-btn" aria-label="Clear selection" title="Clear selection" onClick={w.clearSelection}>
                <X size={12} />
              </button>
            </div>
          ) : !w.template ? (
            <div className="empty-note">No symbol selected. Draw a box around one door, window or symbol, or pick a marker.</div>
          ) : null}

          <div className="similarity-grid">
            <label className="field">
              <span className="field-label">Category</span>
              <select className="select" value={w.category} onChange={(event) => { w.setCategory(event.target.value as typeof w.category); w.setEntityTypeId(null) }}>
                <option value="door">Door</option>
                <option value="window">Window</option>
                <option value="other">Other symbol</option>
              </select>
            </label>
            <label className="field">
              <span className="field-label">Type reference</span>
              <select className="select" value={w.entityTypeId ?? ''} onChange={(event) => w.setEntityTypeId(event.target.value || null)}>
                <option value="">— none (default type) —</option>
                {typeOptions.map((type) => (
                  <option key={type.id} value={type.id}>
                    {type.code} {type.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <label className="field">
            <span className="field-label">Bill row for accepted matches</span>
            <select className="select" value={w.boqItemId ?? ''} onChange={(event) => w.setBoqItemId(event.target.value || null)}>
              <option value="">— not linked —</option>
              {items.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.code || '—'} {item.description || 'Untitled row'} ({item.section})
                </option>
              ))}
            </select>
          </label>
        </section>

        {/* 2. Search ------------------------------------------------------------------ */}
        <section className="inspector-section" aria-labelledby="fs-search">
          <div className="inspector-title" id="fs-search">2 · Search</div>
          <div className="similarity-grid">
            <label className="field">
              <span className="field-label">Where</span>
              <select className="select" value={w.scope} onChange={(event) => w.setScope(event.target.value as SearchScope)}>
                {(Object.keys(SCOPE_LABELS) as SearchScope[]).map((key) => (
                  <option key={key} value={key}>
                    {SCOPE_LABELS[key]}
                  </option>
                ))}
              </select>
            </label>
            {w.scope === 'floor' ? (
              <label className="field">
                <span className="field-label">Floor</span>
                <select className="select" value={w.floor} onChange={(event) => w.setFloor(event.target.value)}>
                  <option value="">— choose —</option>
                  {floors.map((floor) => (
                    <option key={floor} value={floor}>
                      {floor}
                    </option>
                  ))}
                </select>
              </label>
            ) : w.scope === 'region' ? (
              <div className="field">
                <span className="field-label">Region</span>
                <button type="button" className={`btn btn-sm${w.tool === 'region' ? ' btn-primary' : ''}`} onClick={() => w.setTool(w.tool === 'region' ? 'none' : 'region')}>
                  {w.region ? 'Redraw region' : 'Draw region'}
                </button>
              </div>
            ) : (
              <div className="field">
                <span className="field-label">Rotation</span>
                <select className="select" value={w.options.rotation} onChange={(event) => w.setOptions({ ...w.options, rotation: event.target.value as typeof w.options.rotation })}>
                  <option value="none">As drawn</option>
                  <option value="orthogonal">90° steps</option>
                  <option value="any">Any angle (slower)</option>
                </select>
              </div>
            )}
          </div>
          {w.scope === 'floor' && floors.length === 0 ? (
            <div className="empty-note">No sheet has a floor yet. Set floors in the sheet rail details.</div>
          ) : null}
          {w.scope === 'drawings' ? (
            <div className="similarity-drawings" role="group" aria-label="Drawings to search">
              {drawings.map((drawing) => (
                <label key={drawing.id} className="benchmark-check">
                  <input
                    type="checkbox"
                    checked={w.drawingIds.includes(drawing.id)}
                    onChange={() =>
                      w.setDrawingIds(w.drawingIds.includes(drawing.id) ? w.drawingIds.filter((id) => id !== drawing.id) : [...w.drawingIds, drawing.id])
                    }
                  />
                  {drawing.title || drawing.original_filename} ({drawing.page_count} p)
                </label>
              ))}
            </div>
          ) : null}
          <div className="similarity-options">
            {w.scope === 'floor' || w.scope === 'region' ? (
              <label className="field">
                <span className="field-label">Rotation</span>
                <select className="select" value={w.options.rotation} onChange={(event) => w.setOptions({ ...w.options, rotation: event.target.value as typeof w.options.rotation })}>
                  <option value="none">As drawn</option>
                  <option value="orthogonal">90° steps</option>
                  <option value="any">Any angle (slower)</option>
                </select>
              </label>
            ) : null}
            <label className="field">
              <span className="field-label">Scale variation</span>
              <select
                className="select"
                value={`${w.options.scale_min}-${w.options.scale_max}`}
                onChange={(event) => {
                  const [min, max] = event.target.value.split('-').map(Number)
                  w.setOptions({ ...w.options, scale_min: min, scale_max: max })
                }}
              >
                <option value="1-1">Same size</option>
                <option value="0.9-1.1">±10%</option>
                <option value="0.75-1.25">±25%</option>
              </select>
            </label>
            <label className="benchmark-check">
              <input type="checkbox" checked={w.options.mirror} onChange={(event) => w.setOptions({ ...w.options, mirror: event.target.checked })} />
              Include mirrored
            </label>
            <label className="benchmark-check">
              <input
                type="checkbox"
                checked={w.options.exclude_confirmed}
                onChange={(event) => {
                  w.setOptions({ ...w.options, exclude_confirmed: event.target.checked })
                  w.setHideConfirmed(event.target.checked)
                }}
              />
              Exclude confirmed occurrences
            </label>
          </div>

          {w.running && progress ? (
            <div className="similarity-progress" role="status" aria-live="polite">
              <div className="similarity-progress-bar">
                <span style={{ width: `${Math.max(4, progress.fraction * 100)}%` }} />
              </div>
              <div className="entity-sub">
                Searching sheet {Math.min(progress.sheets_done + 1, progress.sheets_total)} of {progress.sheets_total} · {w.matches.length} candidates so far
              </div>
              <button type="button" className="btn btn-sm" onClick={() => void w.cancelSearch()}>
                Cancel
              </button>
            </div>
          ) : (
            <div className="benchmark-actions">
              <button type="button" className="btn btn-sm btn-primary" disabled={!canSearch} onClick={() => void w.startSearch()}>
                <ScanSearch size={11} /> {w.search ? 'Search again' : 'Find similar'}
              </button>
              {w.search?.status === 'running' ? (
                <button type="button" className="btn btn-sm" onClick={w.resumeSearch}>
                  Resume
                </button>
              ) : null}
            </div>
          )}
          {w.error ? (
            <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
              <AlertTriangle size={11} style={{ display: 'inline', verticalAlign: -1 }} /> {w.error}
            </div>
          ) : null}
        </section>

        {/* 3. Review ------------------------------------------------------------------ */}
        {w.search ? (
          <section className="inspector-section" aria-labelledby="fs-review">
            <div className="inspector-title" id="fs-review">3 · Review</div>
            <div className="entity-sub">
              {SCOPE_LABELS[w.search.scope]} · {w.search.status}
              {w.search.duration_s ? ` · ${w.search.duration_s.toFixed(1)} s` : ''}
              {w.search.stats.proposals_cached ? ` · ${w.search.stats.proposals_cached} cached` : ''}
            </div>
            {Object.keys(w.search.sheet_errors).length ? (
              <div className="empty-note" style={{ color: 'var(--danger)' }}>
                {Object.entries(w.search.sheet_errors).map(([sheetId, message]) => (
                  <div key={sheetId}>
                    {sheets.find((row) => row.id === sheetId)?.display_name ?? 'Sheet'}: {message}
                  </div>
                ))}
              </div>
            ) : null}
            {staleTemplate ? (
              <div className="empty-note">The template changed since this search. Search again to use the new examples.</div>
            ) : null}

            <label className="field">
              <span className="field-label">
                Show matches from {formatScore(w.threshold)} · {counts.proposed} to review · {counts.below} below
              </span>
              <input
                type="range"
                min={0.4}
                max={0.98}
                step={0.01}
                value={w.threshold}
                onChange={(event) => w.setThreshold(Number(event.target.value))}
                aria-label="Similarity threshold"
                aria-valuetext={formatScore(w.threshold)}
              />
            </label>
            <div className="similarity-filters" role="group" aria-label="Review filter">
              {(
                [
                  ['proposed', `To review ${counts.proposed}`],
                  ['accepted', `Accepted ${counts.accepted}`],
                  ['rejected', `Rejected ${counts.rejected}`],
                  ['all', 'All'],
                ] as const
              ).map(([value, label]) => (
                <button key={value} type="button" className={`tool-btn${w.filter === value ? ' active' : ''}`} aria-pressed={w.filter === value} onClick={() => w.setFilter(value)}>
                  {label}
                </button>
              ))}
            </div>
            <div className="similarity-filters">
              <label className="benchmark-check">
                <input type="checkbox" checked={w.sheetOnly} onChange={(event) => w.setSheetOnly(event.target.checked)} />
                This sheet only
              </label>
              <label className="benchmark-check">
                <input type="checkbox" checked={!w.hideConfirmed} onChange={(event) => w.setHideConfirmed(!event.target.checked)} />
                Show confirmed ({counts.confirmed})
              </label>
            </div>

            <div className="similarity-bulk">
              <button type="button" className="btn btn-sm" disabled={!visibleProposed.length} onClick={() => w.requestDecision('accept', visibleProposed.map((row) => row.id), { title: `Accept ${visibleProposed.length} visible match${visibleProposed.length === 1 ? '' : 'es'}`, confirm: true })}>
                <Check size={11} /> Accept visible ({visibleProposed.length})
              </button>
              <button type="button" className="btn btn-sm" disabled={!selectedProposed.length} onClick={() => w.requestDecision('accept', selectedProposed, { confirm: true })}>
                Accept selected ({selectedProposed.length})
              </button>
              <button type="button" className="btn btn-sm" disabled={!selectedAny.length} onClick={() => w.requestDecision('reject', selectedAny, { confirm: true })}>
                Reject selected ({selectedAny.length})
              </button>
              <button type="button" className="btn btn-sm btn-ghost" disabled={!shown.length} onClick={() => w.setSelectedIds(shown.map((row) => row.id))}>
                Select shown
              </button>
              {w.selectedIds.length ? (
                <button type="button" className="btn btn-sm btn-ghost" onClick={() => w.setSelectedIds([])}>
                  Clear
                </button>
              ) : null}
            </div>
            <label className="benchmark-check">
              <input type="checkbox" checked={w.learnFromRejects} onChange={(event) => w.setLearnFromRejects(event.target.checked)} />
              Remember rejected matches as negative examples (this project only)
            </label>

            {w.running && !w.matches.length ? <div className="empty-note"><Spinner label="Looking for matches…" /></div> : null}
            {!w.running && !shown.length ? (
              <div className="empty-note">
                {w.matches.length
                  ? w.filter === 'proposed'
                    ? 'Nothing left to review at this threshold. Lower it or check the other filters.'
                    : 'No match in this filter.'
                  : 'No similar symbol was found. Try a looser scale or rotation, or add another example.'}
              </div>
            ) : null}
            <div
              ref={galleryRef}
              className="similarity-gallery"
              role="listbox"
              aria-label="Proposed matches. Arrows move, Space selects, A accepts, R rejects, Enter shows on the drawing."
              aria-multiselectable="true"
              tabIndex={shown.length ? 0 : -1}
              onKeyDown={onGalleryKey}
              onFocus={(event) => {
                if (event.target === event.currentTarget && !w.focusedId && shown[0]) w.setFocusedId(shown[0].id)
              }}
            >
              {shown.map((match) => (
                <MatchCard
                  key={match.id}
                  match={match}
                  focused={match.id === w.focusedId}
                  checked={w.selectedIds.includes(match.id)}
                  detailOpen={openDetail === match.id}
                  entityTypes={typeOptions}
                  items={items}
                  templateItemId={w.template?.boq_item_id ?? w.boqItemId}
                  templateTypeCode={w.template?.entity_type_code ?? null}
                  onFocus={() => w.setFocusedId(match.id)}
                  onToggle={() => w.toggleSelected(match.id)}
                  onAccept={() => void w.requestDecision('accept', [match.id])}
                  onReject={() => void w.requestDecision('reject', [match.id])}
                  onReset={() => void w.requestDecision('reset', [match.id])}
                  onView={() => onView(match)}
                  onDetail={() => setOpenDetail(openDetail === match.id ? null : match.id)}
                  onChangeType={(id) => void w.updateMatch(match.id, { entity_type_id: id })}
                  onChangeItem={(id) => void w.updateMatch(match.id, { boq_item_id: id })}
                  onPositive={() => void w.addExample('positive', { source_kind: 'match', match_id: match.id })}
                  onNegative={() => {
                    void w.addExample('negative', { source_kind: 'match', match_id: match.id })
                    if (match.status === 'proposed') void w.requestDecision('reject', [match.id])
                  }}
                />
              ))}
            </div>
          </section>
        ) : null}

        {/* 4. Refine ------------------------------------------------------------------ */}
        {w.template ? (
          <section className="inspector-section" aria-labelledby="fs-refine">
            <div className="inspector-title" id="fs-refine">4 · Refine</div>
            <div className="entity-sub">
              {w.template.positive_count} positive · {w.template.negative_count} negative example{w.template.negative_count === 1 ? '' : 's'}. More examples
              help with variants the first one does not cover; negatives push down recurring false matches.
            </div>
            <div className="similarity-examples">
              {examples.map((example) => (
                <figure key={example.id} className={`similarity-example-card ${example.polarity}`}>
                  <img src={api.exampleCropUrl(example.id)} alt={`${example.polarity} example on ${example.sheet_label}`} />
                  <figcaption>
                    {example.polarity === 'positive' ? '+' : '−'} {example.sheet_label}
                    {example.tags.length ? ` · ${example.tags.join(', ')}` : ''}
                  </figcaption>
                  <button type="button" className="tool-btn" aria-label="Remove example" title="Remove example" onClick={() => void w.removeExample(example.id)}>
                    <Trash2 size={10} />
                  </button>
                </figure>
              ))}
            </div>
            <div className="benchmark-actions">
              <button type="button" className={`btn btn-sm${w.tool === 'positive' ? ' btn-primary' : ''}`} onClick={() => w.setTool(w.tool === 'positive' ? 'none' : 'positive')}>
                <PlusCircle size={11} /> Add positive
              </button>
              <button type="button" className={`btn btn-sm${w.tool === 'negative' ? ' btn-primary' : ''}`} onClick={() => w.setTool(w.tool === 'negative' ? 'none' : 'negative')}>
                <MinusCircle size={11} /> Add negative
              </button>
              <button type="button" className="btn btn-sm" disabled={!canSearch} onClick={() => void w.startSearch()}>
                <RotateCcw size={11} /> Search with feedback
              </button>
            </div>
          </section>
        ) : null}

        <section className="inspector-section">
          <div className="entity-sub">{w.settings?.notice ?? 'Examples and decisions stay inside this project.'}</div>
          <label className="benchmark-check">
            <input type="checkbox" checked={Boolean(w.settings?.training_consent)} onChange={(event) => void w.setConsent(event.target.checked)} />
            Permit model training on this project’s drawings (off by default)
          </label>
        </section>
      </div>

      {w.pending ? <DecisionDialog workspace={w} currency={currency} /> : null}
    </aside>
  )
}

function MatchCard({
  match,
  focused,
  checked,
  detailOpen,
  entityTypes,
  items,
  templateItemId,
  templateTypeCode,
  onFocus,
  onToggle,
  onAccept,
  onReject,
  onReset,
  onView,
  onDetail,
  onChangeType,
  onChangeItem,
  onPositive,
  onNegative,
}: {
  match: SimilarityMatch
  focused: boolean
  checked: boolean
  detailOpen: boolean
  entityTypes: EntityType[]
  items: { id: string; code: string; description: string; section: string }[]
  templateItemId: string | null
  templateTypeCode: string | null
  onFocus: () => void
  onToggle: () => void
  onAccept: () => void
  onReject: () => void
  onReset: () => void
  onView: () => void
  onDetail: () => void
  onChangeType: (id: string | null) => void
  onChangeItem: (id: string | null) => void
  onPositive: () => void
  onNegative: () => void
}) {
  const existing = match.existing
  const itemId = match.proposed_boq_set ? match.proposed_boq_item_id : existing?.boq_item_id ?? templateItemId
  const item = items.find((row) => row.id === itemId)
  const classification = match.proposed_entity_type_code ?? existing?.type_code ?? templateTypeCode
  const transform = transformLabel(match)
  return (
    <div
      className={`similarity-card status-${match.status} kind-${match.kind}${focused ? ' focused' : ''}${checked ? ' checked' : ''}`}
      role="option"
      aria-selected={checked}
      data-match-id={match.id}
      tabIndex={focused ? 0 : -1}
      onClick={onFocus}
    >
      <div className="similarity-card-top">
        <input type="checkbox" checked={checked} onChange={onToggle} aria-label={`Select match ${formatScore(match.score)} on ${match.sheet_label}`} onClick={(event) => event.stopPropagation()} />
        <span className={`similarity-score${match.score >= 0.8 ? ' high' : match.score >= 0.6 ? ' mid' : ''}`}>{formatScore(match.score)}</span>
        <span className="similarity-kind">{match.status === 'proposed' ? kindLabel(match) : match.status}</span>
      </div>
      <img src={api.matchCropUrl(match.id)} alt={`Possible match on ${match.sheet_label}`} loading="lazy" className="similarity-card-img" onDoubleClick={onView} />
      <div className="similarity-card-meta">
        <div title={match.drawing_title}>
          <strong>{match.sheet_label}</strong>
          {match.floor ? ` · ${match.floor}` : ''}
        </div>
        <div className="entity-sub" title={match.drawing_title}>{match.drawing_title}</div>
        <div className="entity-sub">{match.grid_reference ?? 'No grid reference'}</div>
        <div className="entity-sub">
          {existing ? `${existing.type_code} ${existing.label}` : classification ? `→ ${classification}` : '→ default type'}
          {' · '}
          {item ? `${item.code || '—'} ${item.description}`.trim() : 'no bill row'}
        </div>
        {transform ? <div className="entity-sub">{transform}</div> : null}
        {match.flags.length ? (
          <div className="similarity-flags">
            {match.flags.map((flag) => (
              <span key={flag} className={`badge ${flag === 'same_tag' ? 'badge-verified' : 'badge-stale'}`}>
                {FLAG_LABELS[flag] ?? flag}
              </span>
            ))}
          </div>
        ) : null}
      </div>
      <div className="similarity-card-actions">
        {match.status !== 'accepted' ? (
          <button type="button" className="match-action tool-btn" aria-label="Accept match" title="Accept (A)" onClick={(event) => { event.stopPropagation(); onAccept() }}>
            <Check size={12} />
          </button>
        ) : null}
        {match.status !== 'rejected' ? (
          <button type="button" className="match-action tool-btn" aria-label="Reject match" title="Reject (R)" onClick={(event) => { event.stopPropagation(); onReject() }}>
            <X size={12} />
          </button>
        ) : null}
        {match.status !== 'proposed' ? (
          <button type="button" className="match-action tool-btn" aria-label="Reopen match" title="Undo this decision" onClick={(event) => { event.stopPropagation(); onReset() }}>
            <RotateCcw size={12} />
          </button>
        ) : null}
        <button type="button" className="match-action tool-btn" aria-label="View on drawing" title="View on drawing (Enter)" onClick={(event) => { event.stopPropagation(); onView() }}>
          <Eye size={12} />
        </button>
        <button type="button" className="match-action tool-btn" aria-label="More options" aria-expanded={detailOpen} title="Classification, bill row and feedback" onClick={(event) => { event.stopPropagation(); onDetail() }}>
          <ChevronDown size={12} />
        </button>
      </div>
      {detailOpen ? (
        <div className="similarity-card-detail" onClick={(event) => event.stopPropagation()}>
          <label className="field">
            <span className="field-label">Classification</span>
            <select className="select" value={match.proposed_entity_type_id ?? ''} onChange={(event) => onChangeType(event.target.value || null)}>
              <option value="">{existing ? `keep ${existing.type_code}` : 'template default'}</option>
              {entityTypes.map((type) => (
                <option key={type.id} value={type.id}>
                  {type.code} {type.name}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span className="field-label">Bill row</span>
            <select className="select" value={match.proposed_boq_set ? match.proposed_boq_item_id ?? '' : '__template'} onChange={(event) => onChangeItem(event.target.value === '__template' ? templateItemId : event.target.value || null)}>
              <option value="__template">Template default</option>
              <option value="">— not linked —</option>
              {items.map((row) => (
                <option key={row.id} value={row.id}>
                  {row.code || '—'} {row.description}
                </option>
              ))}
            </select>
          </label>
          <div className="similarity-components">
            {Object.entries(match.components)
              .filter(([key, value]) => key in COMPONENT_LABELS && value !== null)
              .map(([key, value]) => (
                <span key={key}>
                  {COMPONENT_LABELS[key]} {formatScore(value as number)}
                </span>
              ))}
          </div>
          <div className="benchmark-actions">
            <button type="button" className="btn btn-sm" onClick={onPositive}>
              <PlusCircle size={11} /> Use as example
            </button>
            <button type="button" className="btn btn-sm" onClick={onNegative}>
              <MinusCircle size={11} /> Recurring false match
            </button>
          </div>
        </div>
      ) : null}
    </div>
  )
}

function DecisionDialog({ workspace, currency }: { workspace: SimilarityWorkspace; currency: string }) {
  const pending = workspace.pending!
  const plan = pending.plan
  return (
    <Modal title={pending.title} description={planSentence(plan)} onClose={() => workspace.setPending(null)} labelledBy="fs-decision-title">
      {plan.items.length ? (
        <table className="similarity-impact">
          <caption>Quantity impact (recomputed on the server)</caption>
          <thead>
            <tr>
              <th scope="col">Bill row</th>
              <th scope="col">Quantity</th>
              <th scope="col">Amount</th>
            </tr>
          </thead>
          <tbody>
            {plan.items.map((row) => (
              <tr key={row.item_id}>
                <td>
                  <strong>{row.code || '—'}</strong> {row.description}
                  {row.overridden ? <div className="entity-sub">Override in place: the billed quantity stays {row.effective_after}.</div> : null}
                  {row.will_invalidate_verification ? <div className="entity-sub">Clears this row’s verification.</div> : null}
                </td>
                <td>
                  {row.derived_before} → {row.derived_after} <span className="entity-sub">({signed(row.count_delta)} {row.unit})</span>
                </td>
                <td>{signedMoney(row.amount_delta, currency) ?? 'no rate'}</td>
              </tr>
            ))}
          </tbody>
          {plan.items.length > 1 ? (
            <tfoot>
              <tr>
                <td colSpan={2}>Net change</td>
                <td>{signedMoney(plan.net_amount_delta, currency) ?? 'includes unpriced rows'}</td>
              </tr>
            </tfoot>
          ) : null}
        </table>
      ) : (
        <p className="entity-sub">No bill quantity changes.</p>
      )}
      {plan.summary.unlinked_new ? (
        <p className="entity-sub">
          {plan.summary.unlinked_new} new occurrence{plan.summary.unlinked_new === 1 ? ' is' : 's are'} not linked to a bill row and will not change any quantity.
        </p>
      ) : null}
      {pending.action === 'reject' ? (
        <label className="benchmark-check">
          <input
            type="checkbox"
            checked={pending.learn}
            onChange={(event) => workspace.setPending({ ...pending, learn: event.target.checked })}
          />
          Also remember these as negative examples
        </label>
      ) : null}
      <div className="modal-actions">
        <button type="button" className="btn" onClick={() => workspace.setPending(null)} disabled={Boolean(workspace.busy)}>
          Cancel
        </button>
        <button type="button" className="btn btn-primary" onClick={() => void workspace.applyDecision(pending)} disabled={Boolean(workspace.busy) || plan.summary.selected === plan.summary.skipped} autoFocus>
          {workspace.busy ? 'Applying…' : pending.action === 'accept' ? 'Accept' : pending.action === 'reject' ? 'Reject' : 'Reopen'}
        </button>
      </div>
    </Modal>
  )
}
