import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { PDFPageProxy, RenderTask } from 'pdfjs-dist'
import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  CircleDashed,
  ExternalLink,
  History,
  ListChecks,
  MapPin,
  Play,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react'

import type {
  AnalysisChange,
  AnalysisRun,
  AnalysisSheetOption,
  AnalysisSheetProgress,
} from '../api/types'
import { useAnalysisWorkspace, type AnalysisStep, type AnalysisWorkspace } from '../hooks/useAnalysisWorkspace'
import { AiReviewPanel } from './AiReviewPanel'
import {
  CATEGORY_LABELS,
  CHANGE_KIND_DESCRIPTIONS,
  CHANGE_KIND_LABELS,
  CHANGE_KINDS,
  CHANGE_STATUS_LABELS,
  REGION_STATUS_LABELS,
  RUN_STATUS_LABELS,
  billImpactLines,
  countChangesByStatus,
  filterChanges,
  formatBbox,
  formatDuration,
  formatScore,
  normaliseRegionBox,
  overlayRegions,
  pendingRegionSheets,
  progressPercent,
  proposedChangeIds,
  recommendedChangeIds,
  regionStatusCounts,
  runCategoryCounts,
  runIsActive,
  runKindCounts,
  sheetRegionState,
  sortChanges,
  type AnalysisSetup,
} from '../lib/analysis'
import {
  canvasPixelRatio,
  effectiveRotation,
  normalisedToViewport,
  pageBoxFromView,
  viewportToNormalised,
  type PageBox,
} from '../lib/coordinates'
import { usePdfDocument } from '../lib/pdf'
import { EmptyState, ErrorBanner, Spinner, type ToastKind } from './ui'

type Viewport = ReturnType<PDFPageProxy['getViewport']>

interface ThumbView {
  viewport: Viewport
  box: PageBox
  width: number
  height: number
}

const THUMB_WIDTH = 300
const NO_SHEET_IDS: string[] = []

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })
}

function shortId(id: string): string {
  return id.slice(0, 8)
}

function RunStatusBadge({ status }: { status: string }) {
  const label = RUN_STATUS_LABELS[status as keyof typeof RUN_STATUS_LABELS] ?? status
  return <span className={`badge analysis-status status-${status}`}>{label}</span>
}

function TriCheckbox({
  checked,
  indeterminate,
  onChange,
  label,
  disabled = false,
}: {
  checked: boolean
  indeterminate?: boolean
  onChange: (checked: boolean) => void
  label: string
  disabled?: boolean
}) {
  const ref = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = Boolean(indeterminate) && !checked
  }, [indeterminate, checked])
  return (
    <input
      ref={ref}
      type="checkbox"
      checked={checked}
      disabled={disabled}
      onChange={(event) => onChange(event.target.checked)}
      aria-label={label}
    />
  )
}

function ChangeTally({ run }: { run: AnalysisRun }) {
  const kinds = runKindCounts(run)
  const categories = runCategoryCounts(run)
  const categoryKeys = [
    'door',
    'window',
    'opening',
    ...Object.keys(categories).filter((key) => !['door', 'window', 'opening'].includes(key)),
  ]
  return (
    <div className="analysis-tally">
      <div className="analysis-kind-grid" aria-label="Changes by kind">
        {CHANGE_KINDS.map((kind) => (
          <div
            key={kind}
            className={`analysis-kind-card kind-${kind}${kinds[kind] ? '' : ' zero'}`}
            title={CHANGE_KIND_DESCRIPTIONS[kind]}
          >
            <span className="analysis-kind-count">{kinds[kind]}</span>
            <span className="analysis-kind-label">{CHANGE_KIND_LABELS[kind]}</span>
          </div>
        ))}
      </div>
      <div className="analysis-category-row" aria-label="Changes by category">
        {categoryKeys.map((key) => (
          <span key={key} className="badge badge-type">
            {CATEGORY_LABELS[key] ?? key}: {categories[key] ?? 0}
          </span>
        ))}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Setup
// ---------------------------------------------------------------------------
export function AnalysisPanel({
  projectId,
  currentSheetId,
  onClose,
  onOpenSheet,
  onPickFile,
  notify,
}: {
  projectId: string
  currentSheetId: string | null
  onClose: () => void
  onOpenSheet: (sheetId: string) => void
  onPickFile?: () => void
  notify: (message: string, kind?: ToastKind) => void
}) {
  const workspace = useAnalysisWorkspace(projectId, currentSheetId, notify)
  const w = workspace
  const dialogRef = useRef<HTMLDivElement>(null)
  const step = w.step

  useEffect(() => {
    dialogRef.current?.focus()
  }, [])

  // Escape closes the panel (unless a browser-native dialog is on top of it).
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      event.stopPropagation()
      onClose()
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [onClose])

  const showSheet = useCallback(
    (sheetId: string) => {
      onOpenSheet(sheetId)
      onClose()
    },
    [onClose, onOpenSheet],
  )

  const tabs: { key: AnalysisStep; label: string; disabled?: boolean }[] = [
    { key: 'setup', label: 'Setup' },
    { key: 'progress', label: 'Progress', disabled: !w.run && !w.activeRunId },
    { key: 'results', label: 'Results', disabled: !w.run && !w.activeRunId },
    { key: 'history', label: 'History' },
    ...(w.options?.ai_review?.flag_enabled
      ? [{ key: 'ai_review' as AnalysisStep, label: 'AI Review' }]
      : []),
  ]

  const errors = w.validation?.errors ?? []
  const footMessage = w.actionError
    ? w.actionError
    : errors.length
      ? errors.join(' ')
      : 'Runs locally on this machine. Re-runs stop for review before changing existing occurrences.'

  return (
    <div className="analysis-backdrop" role="presentation">
      <div
        ref={dialogRef}
        className="analysis-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="analysis-title"
        tabIndex={-1}
      >
        <header className="analysis-head">
          <span className="analysis-head-icon" aria-hidden="true">
            <Sparkles size={14} />
          </span>
          <h2 id="analysis-title" className="analysis-title">
            Analyse Drawings
          </h2>
          <div className="analysis-steps" role="tablist" aria-label="Analysis steps">
            {tabs.map((tab) => (
              <button
                key={tab.key}
                type="button"
                role="tab"
                id={`analysis-tab-${tab.key}`}
                aria-selected={step === tab.key}
                aria-controls="analysis-panel-body"
                className={`analysis-step${step === tab.key ? ' active' : ''}`}
                disabled={tab.disabled}
                onClick={() => w.setStep(tab.key)}
              >
                {tab.label}
                {tab.key === 'results' && w.changes.length ? (
                  <span className="analysis-step-count">{w.changes.length}</span>
                ) : null}
              </button>
            ))}
          </div>
          <span style={{ flex: 1 }} />
          <button
            type="button"
            className="btn btn-sm btn-icon btn-ghost"
            onClick={onClose}
            aria-label="Close Analyse Drawings"
            title="Close (Esc)"
          >
            <X size={14} />
          </button>
        </header>

        <div
          className="analysis-body"
          id="analysis-panel-body"
          role="tabpanel"
          aria-labelledby={`analysis-tab-${step}`}
        >
          {step === 'setup' ? (
            <SetupStep workspace={w} currentSheetId={currentSheetId} onPickFile={onPickFile} />
          ) : step === 'progress' ? (
            <ProgressStep workspace={w} />
          ) : step === 'results' ? (
            <ResultsStep workspace={w} onClose={onClose} onShowSheet={showSheet} />
          ) : step === 'ai_review' ? (
            <AiReviewPanel
              projectId={projectId}
              currentSheetId={currentSheetId}
              options={w.options}
              analysisRuns={w.runs}
              notify={notify}
            />
          ) : (
            <HistoryStep workspace={w} />
          )}
        </div>

        <footer className="analysis-foot">
          {step === 'setup' ? (
            <>
              <button
                type="button"
                className="btn btn-sm"
                onClick={w.resetSetup}
                disabled={!w.options || Boolean(w.busy)}
              >
                <RotateCcw size={12} /> Reset
              </button>
              <div className="analysis-foot-msg" role="status">
                {w.actionError || errors.length ? (
                  <span className="analysis-error-text">
                    <AlertTriangle size={11} style={{ verticalAlign: -1, marginRight: 4 }} />
                    {footMessage}
                  </span>
                ) : (
                  <span className="empty-note">{footMessage}</span>
                )}
              </div>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void w.startRun()}
                disabled={!w.validation?.input || Boolean(w.busy)}
              >
                {w.busy ? <Spinner label={w.busy} /> : <><Play size={13} /> Start analysis</>}
              </button>
            </>
          ) : null}
          {step === 'progress' ? (
            <>
              <span className="empty-note">
                {w.run ? `${w.percent}% · ${w.run.progress?.sheets_done ?? 0} of ${w.run.progress?.sheets_total ?? 0} sheets finished` : 'No run loaded.'}
              </span>
              <span style={{ flex: 1 }} />
              {w.run && w.active ? (
                <button
                  type="button"
                  className="btn btn-sm btn-danger"
                  onClick={() => void w.cancelRun()}
                  disabled={Boolean(w.busy)}
                >
                  <Ban size={12} /> {w.busy ? 'Cancelling…' : 'Cancel analysis'}
                </button>
              ) : null}
              {w.run && w.active && w.changes.length > 0 ? (
                <button type="button" className="btn btn-sm" onClick={() => w.setStep('results')}>
                  View results so far
                </button>
              ) : null}
              {w.run && !w.active ? (
                <button type="button" className="btn btn-sm btn-primary" onClick={() => w.setStep('results')}>
                  View results
                </button>
              ) : null}
              <button type="button" className="btn btn-sm" onClick={onClose}>
                Close
              </button>
            </>
          ) : null}
          {step === 'results' ? (
            <>
              <span className="empty-note">Applying updates the drawing and the draft bill together.</span>
              <span style={{ flex: 1 }} />
              <button type="button" className="btn btn-sm" onClick={() => w.setStep('history')}>
                <History size={12} /> History
              </button>
              <button type="button" className="btn btn-sm" onClick={() => w.setStep('setup')}>
                <RotateCcw size={12} /> New analysis
              </button>
              <button type="button" className="btn btn-sm btn-primary" onClick={onClose}>
                Close
              </button>
            </>
          ) : null}
          {step === 'ai_review' ? (
            <>
              <span className="empty-note">
                AI review proposes only. Occurrences, groupings and omissions change only when you
                accept a suggestion; decisions are audited and undoable.
              </span>
              <span style={{ flex: 1 }} />
              <button type="button" className="btn btn-sm btn-primary" onClick={onClose}>
                Close
              </button>
            </>
          ) : null}
          {step === 'history' ? (
            <>
              <span style={{ flex: 1 }} />
              <button type="button" className="btn btn-sm" onClick={() => w.setStep('setup')}>
                <Play size={12} /> New analysis
              </button>
              <button type="button" className="btn btn-sm btn-primary" onClick={onClose}>
                Close
              </button>
            </>
          ) : null}
        </footer>
      </div>
    </div>
  )
}

function SetupStep({
  workspace,
  currentSheetId,
  onPickFile,
}: {
  workspace: AnalysisWorkspace
  currentSheetId: string | null
  onPickFile?: () => void
}) {
  const w = workspace
  const options = w.options
  const setup = w.setup
  const selectedIds = setup?.sheetIds ?? NO_SHEET_IDS
  const selectedSheets = useMemo(
    () => (options?.sheets ?? []).filter((sheet) => selectedIds.includes(sheet.id)),
    [options, selectedIds],
  )
  // The region editor stays on the sheet the user picked while it is still
  // selected; otherwise it follows the sheet open in the viewer, then the
  // first selected sheet. Derived so deselecting a sheet needs no effect.
  const [pickedEditorSheetId, setPickedEditorSheetId] = useState<string | null>(null)
  const editorSheetId = useMemo(() => {
    if (!selectedSheets.length) return null
    if (pickedEditorSheetId && selectedSheets.some((sheet) => sheet.id === pickedEditorSheetId)) {
      return pickedEditorSheetId
    }
    if (currentSheetId && selectedSheets.some((sheet) => sheet.id === currentSheetId)) {
      return currentSheetId
    }
    return selectedSheets[0].id
  }, [pickedEditorSheetId, selectedSheets, currentSheetId])

  if (w.optionsLoading && !options) {
    return (
      <div className="analysis-state">
        <Spinner label="Loading drawings and sheets…" />
      </div>
    )
  }
  if (w.optionsError) return <ErrorBanner message={w.optionsError} onRetry={w.refetchOptions} />
  if (!options || !setup) {
    return (
      <div className="analysis-state">
        <Spinner label="Preparing analysis options…" />
      </div>
    )
  }
  if (!options.sheets.length) {
    return (
      <EmptyState
        icon={<MapPin size={20} />}
        title="No drawings to analyse"
        description="Upload an architectural PDF first. Grandee enumerates its pages and finds eligible plan regions."
        action={
          onPickFile ? (
            <button type="button" className="btn btn-primary" onClick={onPickFile}>
              <Play size={13} /> Upload PDF
            </button>
          ) : undefined
        }
      />
    )
  }

  const countingIds = options.sheets
    .filter((sheet) => sheet.counts_toward_quantities !== false)
    .map((sheet) => sheet.id)
  const visibleDetectors = options.detectors.filter(
    (detector) => detector.key !== 'G' && detector.key !== options.ai.detector,
  )
  const ai = options.ai
  const ensemble = options.ensemble
  const pendingSheets = pendingRegionSheets(options)

  return (
    <div className="analysis-setup">
      <section className="analysis-section" aria-labelledby="analysis-sheets-title">
        <div className="analysis-section-head">
          <h3 id="analysis-sheets-title">1 · Drawings and sheets</h3>
          <span className="analysis-count">
            {selectedIds.length} of {options.sheets.length} selected
          </span>
          {pendingSheets > 0 ? (
            <span className="analysis-count" role="status" aria-live="polite">
              <span className="spinner" style={{ width: 10, height: 10, borderWidth: 1.5 }} /> Finding plan regions
              on {pendingSheets} more sheet{pendingSheets === 1 ? '' : 's'}…
            </span>
          ) : null}
          <span style={{ flex: 1 }} />
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => w.patchSetup({ sheetIds: countingIds.length ? countingIds : options.sheets.map((s) => s.id) })}
          >
            Select counting sheets
          </button>
          <button type="button" className="btn btn-sm" onClick={() => w.patchSetup({ sheetIds: [] })}>
            Clear
          </button>
        </div>
        <div className="analysis-sheet-tree" role="group" aria-label="Drawings and sheets">
          {options.drawings.map((drawing) => {
            const ids = drawing.sheets.map((sheet) => sheet.id)
            const chosen = ids.filter((id) => selectedIds.includes(id))
            const all = ids.length > 0 && chosen.length === ids.length
            const some = chosen.length > 0 && !all
            return (
              <div key={drawing.id} className="analysis-drawing">
                <div className="analysis-drawing-row">
                  <label className="benchmark-check analysis-drawing-check">
                    <TriCheckbox
                      checked={all}
                      indeterminate={some}
                      onChange={(enabled) => w.setDrawingSheets(ids, enabled)}
                      label={`Select all sheets in ${drawing.title || drawing.original_filename}`}
                    />
                    <span className="analysis-drawing-title">
                      {drawing.title || drawing.original_filename}
                    </span>
                  </label>
                  <span className="entity-sub">
                    {drawing.page_count} page{drawing.page_count === 1 ? '' : 's'}
                  </span>
                </div>
                {drawing.sheets.map((sheet) => {
                  const checked = selectedIds.includes(sheet.id)
                  return (
                    <label
                      key={sheet.id}
                      className={`analysis-sheet-row${checked ? ' checked' : ''}`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={(event) => w.toggleSheet(sheet.id, event.target.checked)}
                        aria-label={`Analyse ${sheet.full_label || sheet.display_name}`}
                      />
                      <span className="analysis-sheet-name">
                        <span className="entity-ref">
                          {sheet.sheet_number || `p${sheet.page_number}`}
                        </span>
                        <span>{sheet.title || 'Untitled sheet'}</span>
                      </span>
                      <span className="analysis-sheet-meta">
                        <span>Floor {sheet.floor.trim() || 'not recorded'}</span>
                        <span>Page {sheet.page_number}</span>
                        {sheet.id === currentSheetId ? (
                          <span className="badge badge-linked">Current sheet</span>
                        ) : null}
                        {!sheet.counts_toward_quantities ? (
                          <span
                            className="badge badge-stale"
                            title="Reference or duplicate view: excluded from quantities"
                          >
                            Excluded from quantities
                          </span>
                        ) : null}
                        {sheet.regions_error ? (
                          <span className="badge badge-stale" title={sheet.regions_error}>
                            Region lookup failed
                          </span>
                        ) : sheet.regions_pending ? (
                          <span
                            className="badge"
                            title="Grandee is still reading this page. You can start the analysis now; regions are found when the run reaches the sheet."
                          >
                            Finding plan regions…
                          </span>
                        ) : (
                          <span>
                            {(sheet.regions ?? []).length} plan region
                            {(sheet.regions ?? []).length === 1 ? '' : 's'}
                          </span>
                        )}
                      </span>
                    </label>
                  )
                })}
              </div>
            )
          })}
        </div>
      </section>

      <section className="analysis-section" aria-labelledby="analysis-regions-title">
        <div className="analysis-section-head">
          <h3 id="analysis-regions-title">2 · Plan regions</h3>
          <span className="analysis-count">
            Only selected sheets are analysed. Toggle detected regions or draw a custom box.
          </span>
        </div>
        {selectedSheets.length === 0 ? (
          <div className="empty-note">Select at least one sheet above to choose its plan regions.</div>
        ) : (
          selectedSheets.map((sheet) => {
            const state = sheetRegionState(sheet, setup)
            const customCount = setup.customRegions[sheet.id]?.length ?? 0
            const editing = sheet.id === editorSheetId
            return (
              <div
                key={sheet.id}
                className={`analysis-region-sheet${editing ? ' editing' : ''}`}
              >
                <div className="analysis-region-sheet-head">
                  <strong>{sheet.display_name}</strong>
                  <span className="entity-sub">
                    {sheet.regions_pending && !customCount ? (
                      'Finding plan regions… detected automatically if you start now'
                    ) : (
                      <>
                        {state.enabledCount} of {(sheet.regions ?? []).length + customCount} region
                        {(sheet.regions ?? []).length + customCount === 1 ? '' : 's'} selected
                      </>
                    )}
                  </span>
                  <span style={{ flex: 1 }} />
                  {sheet.id === currentSheetId ? (
                    <span className="badge badge-linked">Current sheet</span>
                  ) : null}
                  {editing ? (
                    <span className="badge badge-verified">Editing</span>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setPickedEditorSheetId(sheet.id)}
                    >
                      Edit regions
                    </button>
                  )}
                </div>
                {editing ? (
                  <RegionThumbnailEditor sheet={sheet} setup={setup} workspace={w} />
                ) : null}
                <RegionCards sheet={sheet} setup={setup} workspace={w} />
              </div>
            )
          })
        )}
      </section>

      <section className="analysis-section" aria-labelledby="analysis-categories-title">
        <div className="analysis-section-head">
          <h3 id="analysis-categories-title">3 · Categories</h3>
        </div>
        <div className="analysis-choice-row" role="group" aria-label="Categories to detect">
          {options.categories.map((category) => {
            const checked = setup.categories.includes(category)
            return (
              <label key={category} className={`analysis-choice${checked ? ' active' : ''}`}>
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(event) => w.toggleCategory(category, event.target.checked)}
                />
                {options.category_labels[category] ?? CATEGORY_LABELS[category] ?? category}
              </label>
            )
          })}
        </div>
      </section>

      <section className="analysis-section" aria-labelledby="analysis-processing-title">
        <div className="analysis-section-head">
          <h3 id="analysis-processing-title">4 · Processing</h3>
        </div>

        <div className="analysis-field-label">Detectors</div>
        <div className="analysis-detector-grid" role="group" aria-label="Detectors">
          {visibleDetectors.map((detector) => {
            const checked = setup.detectors.includes(detector.key)
            const disabled = !detector.available
            return (
              <label
                key={detector.key}
                className={`analysis-detector${checked ? ' active' : ''}${disabled ? ' unavailable' : ''}`}
                title={
                  detector.available
                    ? detector.description
                    : `${detector.description} — ${detector.unavailable_reason || 'unavailable'}`
                }
              >
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={disabled}
                  onChange={(event) => w.toggleDetector(detector.key, event.target.checked)}
                  aria-label={`Detector ${detector.key}: ${detector.name}`}
                />
                <span className="detector-pick-key">{detector.key}</span>
                <span className="analysis-detector-text">
                  <strong>{detector.name}</strong>
                  <span className="entity-sub">
                    {detector.available
                      ? detector.description || `v${detector.version}`
                      : detector.unavailable_reason || 'Unavailable'}
                  </span>
                </span>
                {disabled ? <span className="badge badge-stale">unavailable</span> : null}
              </label>
            )
          })}
        </div>
        {ensemble ? (
          <p className="empty-note" style={{ marginTop: 6 }}>
            Ensemble {ensemble.key} ({ensemble.name}
            {ensemble.version ? ` v${ensemble.version}` : ''}) always runs and merges the selected
            detectors.
          </p>
        ) : null}

        <div className="analysis-config-grid">
          <label className="field analysis-range-field">
            <span className="field-label">
              Minimum score · <span className="analysis-range-value">{formatScore(setup.minScore)}</span>
            </span>
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={setup.minScore}
              onChange={(event) => w.patchSetup({ minScore: Number(event.target.value) })}
              aria-label="Minimum detector score"
              aria-valuetext={formatScore(setup.minScore)}
            />
            <span className="field-hint">
              Candidates below the minimum become unclassified openings when above half this value;
              lower still they are dropped.
            </span>
          </label>
          <div className="analysis-config-checks">
            <label className="benchmark-check">
              <input
                type="checkbox"
                checked={setup.autoApply}
                onChange={(event) => w.patchSetup({ autoApply: event.target.checked })}
              />
              <span>
                Add classified detections as unverified markers on the first analysis
                <span className="field-hint">
                  Leave this off to review the proposals first. Unclassified openings and reruns always require a decision.
                </span>
              </span>
            </label>
            <label className="benchmark-check">
              <input
                type="checkbox"
                checked={setup.generateBoq}
                onChange={(event) => w.patchSetup({ generateBoq: event.target.checked })}
              />
              <span>
                Generate the draft bill after applying changes
                <span className="field-hint">
                  Existing manual bill links are kept; auto links are grouped by category, tag,
                  subtype and confirmed attributes.
                </span>
              </span>
            </label>
          </div>
        </div>

        <div className="analysis-ai">
          <label className="benchmark-check">
            <input
              type="checkbox"
              checked={Boolean(setup.aiAssisted && ai.available)}
              disabled={!ai.available}
              onChange={(event) => w.patchSetup({ aiAssisted: event.target.checked })}
              aria-describedby="analysis-ai-reason"
            />
            <span>
              <Sparkles size={11} style={{ verticalAlign: -1, marginRight: 4 }} />
              AI assistance (detector {ai.detector})
            </span>
          </label>
          <p id="analysis-ai-reason" className={`field-hint${ai.available ? '' : ' analysis-ai-off'}`}>
            {ai.available
              ? 'Authorised. May make external model calls and incur cost; the run records its calls and cost.'
              : `Unavailable: ${ai.reason || 'AI assistance is not configured on this server.'}`}
          </p>
        </div>
      </section>
    </div>
  )
}

function RegionMiniBox({
  bbox,
  sheet,
  tone,
}: {
  bbox: number[]
  sheet: AnalysisSheetOption
  tone: 'default' | 'custom' | 'off'
}) {
  const width = sheet.width_pt > 0 ? sheet.width_pt : 100
  const height = sheet.height_pt > 0 ? sheet.height_pt : 70
  const boxHeight = (100 * height) / width
  const [x0, y0, x1, y1] = bbox.length === 4 ? bbox : [0, 0, 1, 1]
  return (
    <svg
      className={`analysis-mini-box tone-${tone}`}
      viewBox={`0 0 100 ${boxHeight}`}
      preserveAspectRatio="none"
      aria-hidden="true"
    >
      <rect x="0" y="0" width="100" height={boxHeight} className="analysis-mini-page" />
      <rect
        x={x0 * 100}
        y={(1 - y1) * boxHeight}
        width={Math.max(1, (x1 - x0) * 100)}
        height={Math.max(1, (y1 - y0) * boxHeight)}
        className="analysis-mini-region"
      />
    </svg>
  )
}

function RegionCards({
  sheet,
  setup,
  workspace,
}: {
  sheet: AnalysisSheetOption
  setup: AnalysisSetup
  workspace: AnalysisWorkspace
}) {
  const state = sheetRegionState(sheet, setup)
  return (
    <div
      className="analysis-region-cards"
      role="group"
      aria-label={`Plan regions on ${sheet.display_name}`}
    >
      {state.defaults.map(({ region, enabled }, index) => (
        <label
          key={region.region_id || `default-${index}`}
          className={`analysis-region-card${enabled ? '' : ' off'}`}
          title={`${region.source || 'detected'} region ${index + 1} · [${formatBbox(region.bbox)}]`}
        >
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) =>
              workspace.toggleRegion(sheet.id, region.region_id, event.target.checked)
            }
            aria-label={`Include region ${index + 1} on ${sheet.display_name}`}
          />
          <RegionMiniBox bbox={region.bbox} sheet={sheet} tone={enabled ? 'default' : 'off'} />
          <span className="analysis-region-card-text">
            <strong>Region {index + 1}</strong>
            <span>
              {region.source || 'detected'} · [{formatBbox(region.bbox)}]
            </span>
          </span>
        </label>
      ))}
      {state.custom.map((row, index) => (
        <div key={row.id} className="analysis-region-card custom">
          <RegionMiniBox bbox={row.bbox} sheet={sheet} tone="custom" />
          <span className="analysis-region-card-text">
            <strong>Custom {index + 1}</strong>
            <span>[{formatBbox(row.bbox)}]</span>
          </span>
          <button
            type="button"
            className="btn btn-sm btn-icon btn-ghost"
            onClick={() => workspace.removeCustomRegion(sheet.id, row.id)}
            aria-label={`Remove custom region ${index + 1} on ${sheet.display_name}`}
            title="Remove custom region"
          >
            <Trash2 size={12} />
          </button>
        </div>
      ))}
      {!state.defaults.length && !state.custom.length ? (
        <span className="empty-note">
          No plan region was detected on this sheet. Draw one on the thumbnail above.
        </span>
      ) : null}
    </div>
  )
}

function RegionThumbnailEditor({
  sheet,
  setup,
  workspace,
}: {
  sheet: AnalysisSheetOption
  setup: AnalysisSetup
  workspace: AnalysisWorkspace
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const { document, loading, error } = usePdfDocument(sheet.drawing_id)
  const [renderedView, setRenderedView] = useState<ThumbView | null>(null)
  const [renderErrorState, setRenderErrorState] = useState<string | null>(null)
  // Without a loaded PDF the thumbnail shows the plain fallback page.
  const view = document ? renderedView : null
  const renderError = document ? renderErrorState : null
  const [draft, setDraft] = useState<number[] | null>(null)
  const dragStart = useRef<[number, number] | null>(null)

  const fallbackHeight = Math.max(
    140,
    Math.min(
      420,
      Math.round(THUMB_WIDTH * ((sheet.height_pt || 700) / (sheet.width_pt || 1000))),
    ),
  )

  useEffect(() => {
    if (!document) return
    let cancelled = false
    let task: RenderTask | null = null
    ;(async () => {
      try {
        const page = await document.getPage(sheet.page_number)
        if (cancelled || !canvasRef.current) return
        setRenderErrorState(null)
        const rotation = effectiveRotation(page.rotate, 0)
        const base = page.getViewport({ scale: 1, rotation })
        const viewport = page.getViewport({ scale: THUMB_WIDTH / base.width, rotation })
        const ratio = canvasPixelRatio(viewport.width, viewport.height, window.devicePixelRatio)
        const canvas = canvasRef.current
        canvas.width = Math.max(1, Math.floor(viewport.width * ratio))
        canvas.height = Math.max(1, Math.floor(viewport.height * ratio))
        canvas.style.width = `${viewport.width}px`
        canvas.style.height = `${viewport.height}px`
        const context = canvas.getContext('2d')
        if (!context) return
        context.fillStyle = '#ffffff'
        context.fillRect(0, 0, canvas.width, canvas.height)
        task = page.render({
          canvas,
          canvasContext: context,
          viewport,
          transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : undefined,
        })
        await task.promise
        if (cancelled) return
        setRenderedView({
          viewport,
          box: pageBoxFromView(page.view),
          width: viewport.width,
          height: viewport.height,
        })
      } catch (cause) {
        if (cancelled) return
        setRenderErrorState(
          cause instanceof Error ? cause.message : 'The page thumbnail could not be rendered.',
        )
        setRenderedView(null)
      }
    })()
    return () => {
      cancelled = true
      task?.cancel()
    }
  }, [document, sheet.page_number])

  const toNormalised = useCallback(
    (clientX: number, clientY: number): [number, number] | null => {
      const stage = stageRef.current
      if (!stage) return null
      const rect = stage.getBoundingClientRect()
      if (rect.width <= 0 || rect.height <= 0) return null
      if (view) {
        const cssX = ((clientX - rect.left) / rect.width) * view.width
        const cssY = ((clientY - rect.top) / rect.height) * view.height
        const point = viewportToNormalised(view.viewport, view.box, cssX, cssY)
        return [point.x, point.y]
      }
      const x = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width))
      const y = Math.min(1, Math.max(0, 1 - (clientY - rect.top) / rect.height))
      return [x, y]
    },
    [view],
  )

  const svgWidth = view?.width ?? THUMB_WIDTH
  const svgHeight = view?.height ?? fallbackHeight

  const rectFor = useCallback(
    (bbox: number[]): { x: number; y: number; w: number; h: number } => {
      const [x0, y0, x1, y1] = bbox.length === 4 ? bbox : [0, 0, 1, 1]
      if (view) {
        const p0 = normalisedToViewport(view.viewport, view.box, { x: x0, y: y0 })
        const p1 = normalisedToViewport(view.viewport, view.box, { x: x1, y: y1 })
        return {
          x: Math.min(p0.x, p1.x),
          y: Math.min(p0.y, p1.y),
          w: Math.abs(p1.x - p0.x),
          h: Math.abs(p1.y - p0.y),
        }
      }
      return {
        x: x0 * svgWidth,
        y: (1 - y1) * svgHeight,
        w: (x1 - x0) * svgWidth,
        h: (y1 - y0) * svgHeight,
      }
    },
    [view, svgWidth, svgHeight],
  )

  const overlays = overlayRegions(sheet, setup)
  const customRows = setup.customRegions[sheet.id] ?? []

  return (
    <div className="analysis-editor">
      <div
        ref={stageRef}
        className="analysis-editor-stage"
        style={{ width: svgWidth, height: svgHeight }}
      >
        <canvas ref={canvasRef} className="analysis-editor-canvas" aria-hidden="true" />
        <svg
          className="analysis-editor-overlay"
          viewBox={`0 0 ${svgWidth} ${svgHeight}`}
          width={svgWidth}
          height={svgHeight}
          role="img"
          aria-label={`Plan regions on ${sheet.display_name}. Drag to draw a custom region.`}
          onPointerDown={(event) => {
            if (event.button !== 0) return
            const point = toNormalised(event.clientX, event.clientY)
            if (!point) return
            event.preventDefault()
            event.currentTarget.setPointerCapture(event.pointerId)
            dragStart.current = point
            setDraft([point[0], point[1], point[0], point[1]])
          }}
          onPointerMove={(event) => {
            const start = dragStart.current
            if (!start) return
            const point = toNormalised(event.clientX, event.clientY)
            if (!point) return
            setDraft([
              Math.min(start[0], point[0]),
              Math.min(start[1], point[1]),
              Math.max(start[0], point[0]),
              Math.max(start[1], point[1]),
            ])
          }}
          onPointerUp={(event) => {
            const start = dragStart.current
            if (!start) return
            dragStart.current = null
            const point = toNormalised(event.clientX, event.clientY)
            setDraft(null)
            if (!point) return
            const box = normaliseRegionBox(start, point)
            if (box) workspace.addCustomRegion(sheet.id, box)
          }}
          onPointerCancel={() => {
            dragStart.current = null
            setDraft(null)
          }}
        >
          {overlays.map((row) => {
            const r = rectFor(row.bbox)
            return (
              <g
                key={row.key}
                className={`analysis-overlay-region ${row.kind} ${row.enabled ? 'on' : 'off'}`}
              >
                <rect x={r.x} y={r.y} width={r.w} height={r.h} />
                <text x={r.x + 3} y={r.y + 11}>
                  {row.label}
                </text>
              </g>
            )
          })}
          {draft
            ? (() => {
                const r = rectFor(draft)
                return (
                  <rect
                    className="analysis-overlay-draft"
                    x={r.x}
                    y={r.y}
                    width={r.w}
                    height={r.h}
                  />
                )
              })()
            : null}
        </svg>
        {loading ? (
          <div className="analysis-editor-loading">
            <Spinner label="Loading thumbnail…" />
          </div>
        ) : null}
      </div>
      <div className="analysis-editor-side">
        <p className="empty-note">
          Drag on the page to draw a custom plan region. Coordinates are stored normalised to the
          unrotated page, so zoom and rotation never change them.
        </p>
        {error || renderError ? (
          <p className="grid-note grid-note-warn">
            Thumbnail unavailable ({error || renderError}). Drawing still works on a blank page
            outline.
          </p>
        ) : null}
        <div className="analysis-editor-actions">
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => workspace.addCustomRegion(sheet.id, [0, 0, 1, 1])}
          >
            <MapPin size={12} /> Add full-page region
          </button>
          {customRows.length > 0 ? (
            <button
              type="button"
              className="btn btn-sm btn-danger"
              onClick={() => {
                for (const row of customRows) workspace.removeCustomRegion(sheet.id, row.id)
              }}
            >
              <Trash2 size={12} /> Clear custom ({customRows.length})
            </button>
          ) : null}
        </div>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Progress
// ---------------------------------------------------------------------------
function ProgressStep({ workspace }: { workspace: AnalysisWorkspace }) {
  const w = workspace
  const run = w.run
  if (w.runLoading && !run) {
    return (
      <div className="analysis-state">
        <Spinner label="Loading run…" />
      </div>
    )
  }
  if (w.runError && !run) {
    return (
      <ErrorBanner
        message={w.runError}
        onRetry={() => {
          if (w.activeRunId) void w.openRun(w.activeRunId)
        }}
      />
    )
  }
  if (!run) {
    return (
      <EmptyState
        icon={<ListChecks size={20} />}
        title="No analysis is running"
        description="Choose drawings, sheets and plan regions in Setup, then start an analysis."
        action={
          <button type="button" className="btn btn-primary" onClick={() => w.setStep('setup')}>
            <Play size={13} /> Go to setup
          </button>
        }
      />
    )
  }

  const sheetIds = run.config.sheet_ids?.length
    ? run.config.sheet_ids
    : Object.keys(run.progress?.sheets ?? {})
  const total = run.progress?.sheets_total ?? sheetIds.length
  const done = run.progress?.sheets_done ?? 0
  const active = runIsActive(run.status)
  const currentId = run.progress?.current_sheet_id ?? null
  const currentSheet = currentId ? w.sheetsById.get(currentId) : null
  const currentIndex = currentId ? sheetIds.indexOf(currentId) : -1
  const sheetNumber = active && currentIndex >= 0 ? currentIndex + 1 : Math.max(0, done)
  const percent = progressPercent(run.progress)
  const ai = run.summary?.ai
  const changes = w.changes
  const errorText = w.runError || run.error

  return (
    <div className="analysis-progress">
      <div className="analysis-run-head">
        <RunStatusBadge status={run.status} />
        <strong>
          Sheet {Math.min(sheetNumber, total)} of {total}
        </strong>
        {currentSheet ? (
          <span className="entity-sub">Current: {currentSheet.display_name}</span>
        ) : active ? (
          <span className="entity-sub">Preparing next sheet…</span>
        ) : null}
        <span style={{ flex: 1 }} />
        {w.polling ? <Spinner label="Processing…" /> : null}
      </div>
      <div
        className="analysis-progress-bar"
        role="progressbar"
        aria-label="Analysis progress"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
      >
        <span style={{ width: `${percent}%` }} />
      </div>
      {errorText ? <ErrorBanner message={errorText} /> : null}
      {ai?.requested ? (
        <p className="grid-note">
          AI assistance requested:{' '}
          {ai.available
            ? `detector F ran ${ai.calls} call${ai.calls === 1 ? '' : 's'}${
                ai.cost_usd ? ` (cost ${ai.cost_usd})` : ''
              }.`
            : `unavailable — ${ai.reason || 'not configured'}; the run continued locally.`}
        </p>
      ) : null}
      <p className="empty-note">
        Each sheet is processed in turn and saved as it finishes. Closing this panel stops progress
        updates here; the run stays in History.
      </p>
      <div className="analysis-progress-list" role="list" aria-label="Sheet progress">
        {sheetIds.map((sheetId) => {
          const sheet = w.sheetsById.get(sheetId)
          const entry: AnalysisSheetProgress | undefined = run.progress?.sheets?.[sheetId]
          const status = entry?.status ?? 'queued'
          return (
            <div
              key={sheetId}
              className={`analysis-progress-row status-${status}`}
              role="listitem"
            >
              <span className="analysis-progress-icon" aria-hidden="true">
                {status === 'done' ? (
                  <CheckCircle2 size={13} />
                ) : status === 'error' ? (
                  <AlertTriangle size={13} />
                ) : status === 'running' ? (
                  <span className="spinner" style={{ width: 11, height: 11, borderWidth: 1.5 }} />
                ) : status === 'cancelled' ? (
                  <Ban size={13} />
                ) : (
                  <CircleDashed size={13} />
                )}
              </span>
              <span className="analysis-progress-name">
                {sheet?.display_name ?? sheetId}
                {sheet ? (
                  <span className="entity-sub">
                    {' '}
                    · floor {sheet.floor.trim() || 'not recorded'} · page {sheet.page_number}
                  </span>
                ) : null}
              </span>
              <span className="analysis-progress-meta">
                {status === 'done'
                  ? `${entry?.candidates ?? 0} candidate${entry?.candidates === 1 ? '' : 's'}`
                  : status === 'running'
                    ? 'Analysing…'
                    : status === 'error'
                      ? 'Failed'
                      : status === 'cancelled'
                        ? 'Cancelled'
                        : 'Queued'}
                {entry?.duration_s ? ` · ${formatDuration(entry.duration_s)}` : ''}
                {entry?.regions ? ` · ${entry.regions} region${entry.regions === 1 ? '' : 's'}` : ''}
              </span>
              {entry?.error ? (
                <span className="analysis-progress-error" role="alert">
                  {entry.error}
                </span>
              ) : null}
            </div>
          )
        })}
      </div>
      {changes.length > 0 ? (
        <div className="analysis-live">
          <div className="analysis-section-head">
            <h3>{active ? 'Live results' : 'Changes recorded before the run stopped'}</h3>
            <span className="analysis-count">
              {changes.length} change{changes.length === 1 ? '' : 's'} so far
            </span>
          </div>
          <ChangeTally run={run} />
          <div className="analysis-live-actions">
            <button type="button" className="btn btn-sm" onClick={() => w.setStep('results')}>
              {active ? 'View results so far' : 'View results'}
            </button>
          </div>
        </div>
      ) : active ? (
        <p className="empty-note">No changes yet — they appear here as each sheet finishes.</p>
      ) : null}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Results
// ---------------------------------------------------------------------------
function ResultsStep({
  workspace,
  onClose,
  onShowSheet,
}: {
  workspace: AnalysisWorkspace
  onClose: () => void
  onShowSheet: (sheetId: string) => void
}) {
  const w = workspace
  const run = w.run
  const changes = w.changes
  const sheetOrder = useMemo(() => run?.config.sheet_ids ?? [], [run])
  const visible = useMemo(
    () => sortChanges(filterChanges(changes, w.filters), sheetOrder),
    [changes, w.filters, sheetOrder],
  )
  const sheetChoices = useMemo(() => {
    const ids: string[] = []
    for (const id of sheetOrder) if (!ids.includes(id)) ids.push(id)
    for (const change of changes) if (!ids.includes(change.sheet_id)) ids.push(change.sheet_id)
    return ids
  }, [changes, sheetOrder])

  if (w.runLoading && !run) {
    return (
      <div className="analysis-state">
        <Spinner label="Loading run…" />
      </div>
    )
  }
  if (w.runError && !run) {
    return (
      <ErrorBanner
        message={w.runError}
        onRetry={() => {
          if (w.activeRunId) void w.openRun(w.activeRunId)
        }}
      />
    )
  }
  if (!run) {
    return (
      <EmptyState
        icon={<ListChecks size={20} />}
        title="No results yet"
        description="Start an analysis to see detected doors and windows here, or reopen a previous run from History."
        action={
          <div className="analysis-empty-actions">
            <button type="button" className="btn btn-primary" onClick={() => w.setStep('setup')}>
              <Play size={13} /> Set up an analysis
            </button>
            <button type="button" className="btn" onClick={() => w.setStep('history')}>
              <History size={13} /> History
            </button>
          </div>
        }
      />
    )
  }

  const proposed = proposedChangeIds(changes)
  const recommended = recommendedChangeIds(changes)
  const selectedProposed = w.selectedIds.filter((id) =>
    changes.some((change) => change.id === id && change.status === 'proposed'),
  )
  const visibleProposed = visible.filter((change) => change.status === 'proposed')
  const allVisibleSelected =
    visibleProposed.length > 0 && visibleProposed.every((change) => selectedProposed.includes(change.id))
  const someVisibleSelected =
    visibleProposed.some((change) => selectedProposed.includes(change.id)) && !allVisibleSelected
  const statusCounts = countChangesByStatus(changes)
  const filtersActive =
    w.filters.kind !== 'all' || w.filters.status !== 'all' || w.filters.sheetId !== 'all'
  const kinds = runKindCounts(run)
  const regionCounts = regionStatusCounts(run.regions ?? [])
  const impact = w.lastApply && w.lastApply.run.id === run.id ? w.lastApply : null
  const busy = Boolean(w.busy)
  // Failed and cancelled runs can keep change rows written before they
  // stopped, but the server refuses to apply or dismiss them.
  const stopped = run.status === 'failed' || run.status === 'cancelled'
  const locked = busy || w.active || stopped

  const toggleAllVisible = (checked: boolean) => {
    if (checked) {
      const next = [...selectedProposed]
      for (const change of visibleProposed) if (!next.includes(change.id)) next.push(change.id)
      w.selectChanges(next)
    } else {
      const hide = new Set(visibleProposed.map((change) => change.id))
      w.selectChanges(selectedProposed.filter((id) => !hide.has(id)))
    }
  }

  return (
    <div className="analysis-results">
      <section className="analysis-section" aria-labelledby="analysis-summary-title">
        <div className="analysis-section-head">
          <h3 id="analysis-summary-title">Run summary</h3>
          <span className="entity-sub">
            {formatDateTime(run.created_at)}
            {run.finished_at ? ` · finished ${formatDateTime(run.finished_at)}` : ''}
            {run.summary?.timings?.total_s ? ` · ${formatDuration(run.summary.timings.total_s)}` : ''}
          </span>
        </div>
        <div className="analysis-run-head">
          <RunStatusBadge status={run.status} />
          <span>
            {run.config.sheet_ids?.length ?? run.progress?.sheets_total ?? 0} sheet
            {(run.config.sheet_ids?.length ?? run.progress?.sheets_total ?? 0) === 1 ? '' : 's'}
          </span>
          {run.config.min_score !== undefined ? (
            <span className="entity-sub">min score {formatScore(run.config.min_score)}</span>
          ) : null}
          {run.config.auto_apply ? (
            <span className="entity-sub">auto-apply on first run</span>
          ) : null}
          {run.config.generate_boq === false ? (
            <span className="entity-sub">bill generation off</span>
          ) : null}
          <span style={{ flex: 1 }} />
          <button type="button" className="btn btn-sm" onClick={() => w.setStep('history')}>
            <History size={12} /> History
          </button>
          <button type="button" className="btn btn-sm" onClick={() => w.setStep('setup')}>
            <RotateCcw size={12} /> New analysis
          </button>
        </div>
        {run.error ? <ErrorBanner message={run.error} /> : null}
        {w.active ? (
          <p className="grid-note">
            This run is still processing sheets ({progressPercent(run.progress)}%). Results so far
            are shown; applying and dismissing wait until it finishes.
          </p>
        ) : null}
        <ChangeTally run={run} />
      </section>

      {impact ? (
        <section className="analysis-impact" aria-labelledby="analysis-impact-title" role="status">
          <div className="analysis-section-head">
            <h3 id="analysis-impact-title">Bill impact</h3>
            <span className="analysis-count">
              {impact.applied_change_ids.length} change
              {impact.applied_change_ids.length === 1 ? '' : 's'} applied
              {impact.skipped.length ? ` · ${impact.skipped.length} skipped` : ''}
            </span>
          </div>
          <ul className="analysis-impact-list">
            {billImpactLines(impact.bill_impact).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          {impact.skipped.length ? (
            <details>
              <summary>
                {impact.skipped.length} change{impact.skipped.length === 1 ? '' : 's'} skipped
              </summary>
              <ul className="analysis-skip-list">
                {impact.skipped.map((row) => (
                  <li key={row.change_id}>
                    <span className="entity-sub">{shortId(row.change_id)}</span> {row.reason}
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
          <div className="analysis-impact-actions">
            <span className="empty-note">The bill and drawing are refreshed.</span>
            <button type="button" className="btn btn-sm" onClick={onClose}>
              Close and review the bill
            </button>
          </div>
        </section>
      ) : null}

      <section className="analysis-section" aria-labelledby="analysis-changes-title">
        <div className="analysis-section-head">
          <h3 id="analysis-changes-title">Changes</h3>
          <span className="analysis-count">
            {visible.length} of {changes.length} shown · {statusCounts.proposed} proposed
          </span>
        </div>

        <div className="analysis-filters">
          <label className="field">
            <span className="field-label">Kind</span>
            <select
              className="select"
              value={w.filters.kind}
              onChange={(event) => w.setFilters({ kind: event.target.value })}
              aria-label="Filter changes by kind"
            >
              <option value="all">All kinds</option>
              {CHANGE_KINDS.map((kind) => (
                <option key={kind} value={kind}>
                  {CHANGE_KIND_LABELS[kind]} ({kinds[kind]})
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span className="field-label">Status</span>
            <select
              className="select"
              value={w.filters.status}
              onChange={(event) => w.setFilters({ status: event.target.value })}
              aria-label="Filter changes by status"
            >
              <option value="all">All statuses</option>
              {(['proposed', 'applied', 'dismissed'] as const).map((status) => (
                <option key={status} value={status}>
                  {CHANGE_STATUS_LABELS[status]} ({statusCounts[status]})
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span className="field-label">Sheet</span>
            <select
              className="select"
              value={w.filters.sheetId}
              onChange={(event) => w.setFilters({ sheetId: event.target.value })}
              aria-label="Filter changes by sheet"
            >
              <option value="all">All sheets</option>
              {sheetChoices.map((sheetId) => (
                <option key={sheetId} value={sheetId}>
                  {w.sheetsById.get(sheetId)?.display_name ?? sheetId}
                </option>
              ))}
            </select>
          </label>
          {filtersActive ? (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => w.setFilters({ kind: 'all', status: 'all', sheetId: 'all' })}
            >
              Clear filters
            </button>
          ) : null}
        </div>

        <div className="analysis-bulk" role="group" aria-label="Bulk change actions">
          <label className="benchmark-check analysis-select-all">
            <TriCheckbox
              checked={allVisibleSelected}
              indeterminate={someVisibleSelected}
              onChange={toggleAllVisible}
              label="Select all visible proposed changes"
              disabled={locked}
            />
            <span>Select visible proposed ({visibleProposed.length})</span>
          </label>
          <span style={{ flex: 1 }} />
          {w.busy ? <Spinner label={w.busy} /> : null}
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={locked || recommended.length === 0}
            onClick={() => void w.applyRun('recommended')}
            title="Apply proposed new and missing changes, then regenerate the bill"
          >
            Apply recommended (new + missing) · {recommended.length}
          </button>
          <button
            type="button"
            className="btn btn-sm"
            disabled={locked || proposed.length === 0}
            onClick={() => void w.applyRun('all')}
            title="Apply every proposed change, including class changes"
          >
            Apply all · {proposed.length}
          </button>
          <button
            type="button"
            className="btn btn-sm"
            disabled={locked || selectedProposed.length === 0}
            onClick={() => void w.applyRun('selected')}
          >
            Apply selected · {selectedProposed.length}
          </button>
          <button
            type="button"
            className="btn btn-sm btn-danger"
            disabled={locked || selectedProposed.length === 0}
            onClick={() => void w.dismissRun()}
          >
            Dismiss selected · {selectedProposed.length}
          </button>
          {selectedProposed.length > 0 ? (
            <button type="button" className="btn btn-sm btn-ghost" onClick={w.clearSelection}>
              Clear selection
            </button>
          ) : null}
        </div>

        {stopped ? (
          <p className="grid-note" role="note">
            This run {run.status === 'cancelled' ? 'was cancelled' : 'failed'}. Changes recorded before
            it stopped are shown for reference and cannot be applied or dismissed; start a new analysis
            to produce reviewable changes.
          </p>
        ) : null}

        {w.actionError ? <ErrorBanner message={w.actionError} /> : null}

        {changes.length === 0 ? (
          <div className="empty-note">
            {w.active
              ? 'No changes yet — sheets are still processing.'
              : 'This run proposed no changes.'}
          </div>
        ) : visible.length === 0 ? (
          <div className="empty-note">
            No changes match these filters.{' '}
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => w.setFilters({ kind: 'all', status: 'all', sheetId: 'all' })}
            >
              Clear filters
            </button>
          </div>
        ) : (
          <div className="analysis-change-list" role="list" aria-label="Proposed changes">
            {visible.map((change) => (
              <ChangeRow
                key={change.id}
                change={change}
                sheetLabel={w.sheetsById.get(change.sheet_id)?.display_name ?? change.sheet_id}
                selected={selectedProposed.includes(change.id)}
                disabled={locked}
                onToggle={() => w.toggleSelected(change.id)}
                onShowSheet={() => onShowSheet(change.sheet_id)}
              />
            ))}
          </div>
        )}
      </section>

      {run.regions?.length ? (
        <details className="analysis-region-review">
          <summary>
            Analysed plan regions ({regionCounts.total}) ·{' '}
            {regionCounts.reviewed + regionCounts.noEntities} of {regionCounts.total} reviewed
          </summary>
          <p className="empty-note">
            Coverage review: mark each analysed plan region as reviewed or empty so unreviewed
            areas are not mistaken for complete coverage.
          </p>
          <div className="analysis-region-review-list">
            {run.regions.map((region) => {
              const sheet = w.sheetsById.get(region.sheet_id)
              const sameSheet = run.regions.filter((row) => row.sheet_id === region.sheet_id)
              const regionNumber = sameSheet.findIndex((row) => row.id === region.id) + 1
              return (
                <div
                  key={region.id}
                  className={`analysis-region-review-row status-${region.status}`}
                >
                  <span className="analysis-region-review-name">
                    {sheet?.display_name ?? region.sheet_id} · region {regionNumber}
                  </span>
                  <span className="entity-sub">
                    {region.source} · [{formatBbox(region.bbox)}]
                    {region.counts ? ` · ${region.counts.door} doors · ${region.counts.window} windows · ${region.counts.opening} unclassified` : ''}
                  </span>
                  <span className={`badge analysis-region-status status-${region.status}`}>
                    {REGION_STATUS_LABELS[region.status] ?? region.status}
                  </span>
                  <span style={{ flex: 1 }} />
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy || region.status === 'reviewed'}
                    onClick={() => void w.setRegionStatus(region.id, 'reviewed')}
                  >
                    Reviewed
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy || region.status === 'no_entities'}
                    onClick={() => void w.setRegionStatus(region.id, 'no_entities')}
                  >
                    No entities
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy || region.status === 'unreviewed'}
                    onClick={() => void w.setRegionStatus(region.id, 'unreviewed')}
                  >
                    Reopen
                  </button>
                </div>
              )
            })}
          </div>
        </details>
      ) : null}
    </div>
  )
}

function ChangeRow({
  change,
  sheetLabel,
  selected,
  disabled,
  onToggle,
  onShowSheet,
}: {
  change: AnalysisChange
  sheetLabel: string
  selected: boolean
  disabled: boolean
  onToggle: () => void
  onShowSheet: () => void
}) {
  const proposed = change.status === 'proposed'
  return (
    <div
      className={`analysis-change${selected ? ' selected' : ''} status-${change.status}`}
      role="listitem"
    >
      <div className="analysis-change-check">
        {proposed ? (
          <input
            type="checkbox"
            checked={selected}
            disabled={disabled}
            onChange={onToggle}
            aria-label={`Select ${CHANGE_KIND_LABELS[change.kind]?.toLowerCase() ?? change.kind} change on ${sheetLabel}`}
          />
        ) : change.status === 'applied' ? (
          <CheckCircle2 size={14} aria-label="Applied" />
        ) : (
          <Ban size={14} aria-label="Dismissed" />
        )}
      </div>
      <div className="analysis-change-main">
        <div className="analysis-change-top">
          <span
            className={`badge analysis-kind kind-${change.kind}`}
            title={CHANGE_KIND_DESCRIPTIONS[change.kind]}
          >
            {CHANGE_KIND_LABELS[change.kind] ?? change.kind}
          </span>
          <span className={`badge analysis-change-status status-${change.status}`}>
            {CHANGE_STATUS_LABELS[change.status] ?? change.status}
          </span>
          <span className="analysis-change-category">
            {CATEGORY_LABELS[change.category] ?? change.category}
            {change.subtype ? ` · ${change.subtype.replace(/_/g, ' ')}` : ''}
          </span>
          <span className="analysis-change-score" title="Detector score">
            score {formatScore(change.score)}
          </span>
          <button
            type="button"
            className="analysis-sheet-link"
            onClick={onShowSheet}
            title={`Open ${sheetLabel} on the drawing`}
          >
            <ExternalLink size={11} /> {sheetLabel}
          </button>
        </div>
        <div className="analysis-change-meta">
          <span>bbox [{formatBbox(change.bbox)}]</span>
          {change.reason ? <span>{change.reason}</span> : null}
          {change.decided_at ? <span>decided {formatDateTime(change.decided_at)}</span> : null}
        </div>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// History
// ---------------------------------------------------------------------------
function HistoryStep({ workspace }: { workspace: AnalysisWorkspace }) {
  const w = workspace
  if (w.runsLoading && !w.runs.length) {
    return (
      <div className="analysis-state">
        <Spinner label="Loading run history…" />
      </div>
    )
  }
  if (w.runsError) return <ErrorBanner message={w.runsError} onRetry={w.refetchRuns} />
  if (!w.runs.length) {
    return (
      <EmptyState
        icon={<History size={20} />}
        title="No analyses yet"
        description="Runs are kept so you can reopen their results, even after closing this panel."
        action={
          <button type="button" className="btn btn-primary" onClick={() => w.setStep('setup')}>
            <Play size={13} /> Set up an analysis
          </button>
        }
      />
    )
  }
  return (
    <div className="analysis-history">
      <div className="analysis-section-head">
        <h3>Run history</h3>
        <span className="analysis-count">
          {w.runs.length} run{w.runs.length === 1 ? '' : 's'}
        </span>
        <span style={{ flex: 1 }} />
        <button type="button" className="btn btn-sm" onClick={w.refetchRuns}>
          <RefreshCw size={12} /> Refresh
        </button>
      </div>
      <div className="analysis-history-list" role="list" aria-label="Analysis runs">
        {w.runs.map((row) => {
          const kinds = runKindCounts(row)
          const total = row.summary?.changes_total ?? Object.values(kinds).reduce((sum, value) => sum + value, 0)
          const sheetsTotal = row.progress?.sheets_total ?? row.config?.sheet_ids?.length ?? 0
          const sheetsDone = row.progress?.sheets_done ?? 0
          const activeRow = row.id === w.activeRunId
          return (
            <div
              key={row.id}
              className={`analysis-history-row${activeRow ? ' active' : ''}`}
              role="listitem"
            >
              <div className="analysis-history-main">
                <RunStatusBadge status={row.status} />
                <strong>{formatDateTime(row.created_at)}</strong>
                <span className="entity-sub">
                  {sheetsDone}/{sheetsTotal} sheet{sheetsTotal === 1 ? '' : 's'} · {total} change
                  {total === 1 ? '' : 's'}
                  {row.summary?.auto_applied
                    ? ` · ${row.summary.auto_applied} auto-applied`
                    : ''}
                </span>
              </div>
              <div className="analysis-history-kinds">
                {CHANGE_KINDS.filter((kind) => kinds[kind] > 0).map((kind) => (
                  <span key={kind} className="entity-sub">
                    {CHANGE_KIND_LABELS[kind]}: {kinds[kind]}
                  </span>
                ))}
              </div>
              {row.error ? <div className="analysis-history-error">{row.error}</div> : null}
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => void w.openRun(row.id)}
                disabled={w.runLoading}
              >
                {activeRow && w.run ? 'Reload results' : 'Open results'}
              </button>
            </div>
          )
        })}
      </div>
    </div>
  )
}
