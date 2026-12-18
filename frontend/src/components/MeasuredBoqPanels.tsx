import { useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, CheckCheck, ListChecks, Wand2 } from 'lucide-react'

import { api } from '../api/client'
import type {
  ChangePreview,
  EntityContributions,
  GenerateDryRun,
  GenerateOptions,
  GenerateSummary,
  MeasureHighlight,
  Project,
  ReviewIssueRow,
} from '../api/types'
import type { Point } from '../lib/coordinates'
import { deltaText, REVIEW_GROUP_LABELS, WORK_SECTION_LABELS } from '../lib/measure'
import { skippedCategoriesText } from '../lib/bill'
import { TAKEOFF_KEYS } from '../api/queries'
import { ErrorBanner, Modal, Spinner } from './ui'

// ---------------------------------------------------------------------------
// Generate BOQ dialog
// ---------------------------------------------------------------------------
export function GenerateBoqDialog({
  project,
  workSections,
  onClose,
  onGenerated,
}: {
  project: Project
  workSections: string[]
  onClose: () => void
  onGenerated: (summary: GenerateSummary) => void
}) {
  const sheets = useMemo(() => project.drawings.flatMap((drawing) => drawing.sheets.map((sheet) => ({ ...sheet, drawing }))), [project])
  const floors = useMemo(() => Array.from(new Set(sheets.map((sheet) => sheet.floor).filter(Boolean))).sort(), [sheets])
  const buildings = useMemo(() => Array.from(new Set(sheets.map((sheet) => sheet.building ?? '').filter(Boolean))).sort(), [sheets])
  const [drawingIds, setDrawingIds] = useState<string[]>(project.drawings.map((drawing) => drawing.id))
  const [chosenFloors, setChosenFloors] = useState<string[]>(floors)
  const [building, setBuilding] = useState('')
  const [sections, setSections] = useState<string[]>(workSections)
  const [mode, setMode] = useState<'draft' | 'confirmed'>('draft')
  const [activeOnly, setActiveOnly] = useState(true)
  const [preview, setPreview] = useState<GenerateDryRun | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Day 6: one request at a time, even on a fast double click.
  const generating = useRef(false)

  const options = (): GenerateOptions => ({
    drawing_ids: drawingIds,
    floors: floors.length && chosenFloors.length !== floors.length ? chosenFloors : undefined,
    building: building || undefined,
    work_sections: sections,
    quantity_mode: mode,
    active_revisions_only: activeOnly,
  })

  const toggle = (list: string[], value: string, set: (next: string[]) => void) =>
    set(list.includes(value) ? list.filter((row) => row !== value) : [...list, value])

  const run = async (dryRun: boolean) => {
    if (generating.current) return
    generating.current = true
    setBusy(true)
    setError(null)
    try {
      const result = await api.generateMeasuredBoq(project.id, { ...options(), dry_run: dryRun })
      if (dryRun) setPreview(result as GenerateDryRun)
      else onGenerated(result as GenerateSummary)
    } catch (cause) {
      // The dialog stays open with every choice intact (including after a timeout).
      setError(cause instanceof Error ? cause.message : 'The bill could not be generated.')
    } finally {
      generating.current = false
      setBusy(false)
    }
  }

  return (
    <Modal title="Generate bill of quantities" description="Builds bill rows from confirmed walls, openings, rooms and counted occurrences. Incompatible specifications are never merged; unidentified quantities go to an explicit review section." onClose={onClose} labelledBy="generate-boq-title">
      <div className="generate-grid">
        <fieldset>
          <legend>Drawings</legend>
          {project.drawings.map((drawing) => (
            <label key={drawing.id} className="check-row">
              <input type="checkbox" checked={drawingIds.includes(drawing.id)} onChange={() => toggle(drawingIds, drawing.id, setDrawingIds)} />
              {drawing.title || drawing.original_filename}
            </label>
          ))}
          <label className="check-row">
            <input type="checkbox" checked={activeOnly} onChange={() => setActiveOnly((value) => !value)} />
            Active revisions only (sheets that count toward quantities)
          </label>
        </fieldset>
        <fieldset>
          <legend>Floors and building</legend>
          {floors.length === 0 ? <div className="muted">No floor labels set on sheets.</div> : null}
          {floors.map((floor) => (
            <label key={floor} className="check-row">
              <input type="checkbox" checked={chosenFloors.includes(floor)} onChange={() => toggle(chosenFloors, floor, setChosenFloors)} />
              {floor}
            </label>
          ))}
          {buildings.length ? (
            <label>
              Building{' '}
              <select className="select" value={building} onChange={(event) => setBuilding(event.target.value)}>
                <option value="">All buildings</option>
                {buildings.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
        </fieldset>
        <fieldset>
          <legend>Work sections</legend>
          {workSections.map((key) => (
            <label key={key} className="check-row">
              <input type="checkbox" checked={sections.includes(key)} onChange={() => toggle(sections, key, setSections)} />
              {WORK_SECTION_LABELS[key] ?? key}
            </label>
          ))}
        </fieldset>
        <fieldset>
          <legend>Quantities</legend>
          <label className="check-row">
            <input type="radio" name="qmode" checked={mode === 'draft'} onChange={() => setMode('draft')} /> Draft — include unverified measurements (flagged)
          </label>
          <label className="check-row">
            <input type="radio" name="qmode" checked={mode === 'confirmed'} onChange={() => setMode('confirmed')} /> Confirmed — verified measurements only
          </label>
          <div className="muted">Measurement profile: project-defined rules (not a published standard).</div>
        </fieldset>
      </div>
      {error ? <ErrorBanner message={error} /> : null}
      {preview ? <GeneratePreview preview={preview} /> : null}
      <div className="modal-actions">
        <button type="button" className="btn" onClick={onClose} disabled={busy}>
          Cancel
        </button>
        <button type="button" className="btn" onClick={() => void run(true)} disabled={busy || sections.length === 0}>
          {busy && !preview ? 'Working…' : 'Preview changes'}
        </button>
        <button type="button" className="btn btn-primary" onClick={() => void run(false)} disabled={busy || sections.length === 0}>
          <Wand2 size={12} /> {busy ? 'Generating…' : 'Generate bill'}
        </button>
      </div>
    </Modal>
  )
}

function GeneratePreview({ preview }: { preview: GenerateDryRun }) {
  const summary = preview.summary
  return (
    <div className="preview-card" aria-live="polite">
      <strong>Preview — nothing saved yet</strong>
      <div>
        {summary.created_items.length} new row(s), {summary.attached} measurement assignment(s), {summary.sections.length} measured section(s).
        {summary.skipped_unverified.length ? ` ${summary.skipped_unverified.length} unverified measurement(s) left out.` : ''}
        {summary.pending_measurements.length ? ` ${summary.pending_measurements.length} pending measurement(s) flagged.` : ''}
        {summary.review_items.length ? ` ${summary.review_items.length} row(s) need review.` : ''}
      </div>
      {skippedCategoriesText(summary.counts?.skipped_categories) ? (
        <div className="entity-sub" role="note">
          {skippedCategoriesText(summary.counts?.skipped_categories)}
        </div>
      ) : null}
      <PreviewItems preview={preview} />
    </div>
  )
}

export function PreviewItems({ preview }: { preview: ChangePreview }) {
  if (!preview.items.length) return <div className="muted">No bill quantities change.</div>
  return (
    <ul className="preview-items">
      {preview.items.slice(0, 30).map((row) => (
        <li key={row.id}>
          {row.code || 'New row'} {row.description}: {row.quantity_before ?? '—'} → {row.quantity_after} ({deltaText(row.quantity_before, row.quantity_after)})
        </li>
      ))}
      <li>
        Total {preview.total_before} → {preview.total_after}
      </li>
    </ul>
  )
}

// ---------------------------------------------------------------------------
// Central review panel
// ---------------------------------------------------------------------------
type BulkAction = 'approve' | 'verify_measurements' | 'confirm_entities' | 'verify_items'

export function ReviewIssuesDialog({
  projectId,
  onClose,
  onOpenTarget,
}: {
  projectId: string
  onClose: () => void
  onOpenTarget: (row: ReviewIssueRow) => void
}) {
  const query = useQuery({ queryKey: ['review-panel', projectId], queryFn: () => api.reviewPanel(projectId) })
  const queryClient = useQueryClient()
  const [group, setGroup] = useState<string | null>(null)
  // Day 6 (D8): bulk completion through the existing per-object services.
  const [bulkPreview, setBulkPreview] = useState<{ action: BulkAction; preview: ChangePreview } | null>(null)
  const [bulkBusy, setBulkBusy] = useState<string | null>(null)
  const [bulkMessage, setBulkMessage] = useState<string | null>(null)
  const [bulkError, setBulkError] = useState<string | null>(null)
  const inFlight = useRef(false)

  const refresh = async () => {
    await Promise.all(TAKEOFF_KEYS.map((queryKey) => queryClient.invalidateQueries({ queryKey })))
  }

  const runBulk = async (action: BulkAction, preview: boolean) => {
    if (inFlight.current) return
    inFlight.current = true
    setBulkBusy(preview ? 'Previewing…' : 'Applying…')
    setBulkError(null)
    setBulkMessage(null)
    try {
      if (action === 'approve') {
        const result = await api.approveAdjustmentsBulk(projectId, preview ? { preview: true } : {})
        if (preview) setBulkPreview({ action, preview: result as ChangePreview })
        else {
          const done = result as { approved: number; skipped: { label: string; reason: string }[] }
          setBulkPreview(null)
          setBulkMessage(`${done.approved} approved${done.skipped.length ? `; ${done.skipped.length} skipped: ${done.skipped.slice(0, 3).map((row) => `${row.label} (${row.reason})`).join('; ')}` : ''}.`)
        }
      } else if (action === 'verify_measurements') {
        const result = await api.verifyMeasurementsBulk(projectId, {})
        const done = result as { verified: number; skipped: { label: string; reason: string }[] }
        setBulkMessage(`${done.verified} measurement(s) verified${done.skipped.length ? `; ${done.skipped.length} skipped: ${done.skipped.slice(0, 3).map((row) => `${row.label} (${row.reason})`).join('; ')}` : ''}.`)
      } else if (action === 'confirm_entities') {
        const ids = (query.data?.groups.unverified_entities ?? []).map((row) => row.target.id)
        const result = await api.bulkEntities({ entity_ids: ids, action: 'confirm' })
        setBulkMessage(`${(result as { count?: number }).count ?? ids.length} occurrence(s) confirmed.`)
      } else {
        const done = await api.verifyItemsBulk(projectId, {})
        setBulkMessage(`${done.verified} bill row(s) verified${done.skipped.length ? `; ${done.skipped.length} not yet: ${done.skipped.slice(0, 3).map((row) => `${row.label} (${row.reason})`).join('; ')}` : ''}.`)
      }
      if (!preview) await refresh()
    } catch (cause) {
      setBulkError(cause instanceof Error ? cause.message : 'The bulk action failed; nothing was changed.')
    } finally {
      inFlight.current = false
      setBulkBusy(null)
    }
  }

  const counts = query.data?.counts ?? {}
  const busy = Boolean(bulkBusy)
  return (
    <Modal title="Review issues" description="Everything that blocks a reviewed export or needs a decision." onClose={onClose} labelledBy="review-issues-title">
      {query.isLoading ? <Spinner label="Collecting review issues…" /> : null}
      {query.isError ? <ErrorBanner message={query.error instanceof Error ? query.error.message : 'Review issues could not be loaded.'} onRetry={() => void query.refetch()} /> : null}
      {query.data ? (
        <div className="review-issues">
          <p className="muted">{query.data.note}</p>
          <div className="benchmark-actions review-bulk" role="group" aria-label="Complete review in bulk">
            {counts.unapproved_deductions ? (
              <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void runBulk('approve', true)}>
                <CheckCheck size={11} /> Approve {counts.unapproved_deductions} deductions…
              </button>
            ) : null}
            {counts.unverified_measurements ? (
              <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void runBulk('verify_measurements', false)}>
                <CheckCheck size={11} /> Verify measurements
              </button>
            ) : null}
            {counts.unverified_entities ? (
              <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void runBulk('confirm_entities', false)}>
                <CheckCheck size={11} /> Confirm {counts.unverified_entities} occurrences
              </button>
            ) : null}
            <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void runBulk('verify_items', false)}>
              <CheckCheck size={11} /> Verify ready bill rows
            </button>
          </div>
          <p className="muted" style={{ fontSize: 11 }}>
            Bulk actions use the same per-item approval and verification as the individual buttons (each is logged); items
            that are not ready are skipped with the reason. Confirm occurrences only after checking them on the drawing.
          </p>
          {bulkBusy ? <Spinner label={bulkBusy} /> : null}
          {bulkError ? <ErrorBanner message={bulkError} /> : null}
          {bulkMessage ? (
            <div className="empty-inline" role="status">
              {bulkMessage}
            </div>
          ) : null}
          {bulkPreview ? (
            <div className="preview-card" aria-live="polite">
              <strong>Preview — nothing saved yet</strong>
              <PreviewItems preview={bulkPreview.preview} />
              <div className="modal-actions">
                <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setBulkPreview(null)}>
                  Discard preview
                </button>
                <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={() => void runBulk(bulkPreview.action, false)}>
                  Apply approvals
                </button>
              </div>
            </div>
          ) : null}
          <div className="review-groups" role="tablist" aria-label="Issue groups">
            {Object.entries(query.data.counts).map(([key, count]) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={group === key}
                className={`review-group-btn${count ? ' has' : ''}${group === key ? ' active' : ''}`}
                onClick={() => setGroup(group === key ? null : key)}
              >
                {REVIEW_GROUP_LABELS[key] ?? key} <strong>{count}</strong>
              </button>
            ))}
          </div>
          {query.data.total === 0 ? (
            <div className="empty-inline">
              <ListChecks size={14} /> No open review issues.
            </div>
          ) : null}
          <ul className="review-issue-list">
            {Object.entries(query.data.groups)
              .filter(([key]) => !group || key === group)
              .flatMap(([key, rows]) => rows.slice(0, 200).map((row, index) => ({ key, row, index })))
              .map(({ key, row, index }) => (
                <li key={`${key}-${row.target.id}-${index}`}>
                  <button type="button" className="link-btn" onClick={() => onOpenTarget(row)}>
                    <AlertTriangle size={11} /> {row.message}
                  </button>
                  <span className="muted"> · {REVIEW_GROUP_LABELS[key] ?? key}</span>
                </li>
              ))}
          </ul>
        </div>
      ) : null}
      <div className="modal-actions">
        <button type="button" className="btn" onClick={onClose}>
          Close
        </button>
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------------------
// Selected drawing element: connected bill rows and contributions
// ---------------------------------------------------------------------------
export function ContributionsCard({ entityId, onSelectItem }: { entityId: string; onSelectItem: (itemId: string) => void }) {
  const query = useQuery({ queryKey: ['contributions', entityId], queryFn: () => api.entityContributions(entityId) })
  if (query.isLoading) return <div className="contrib-card"><Spinner label="Loading contributions…" /></div>
  if (query.isError || !query.data) return null
  const data: EntityContributions = query.data
  if (data.contributions.length === 0) {
    return <div className="contrib-card muted">{data.reference}: not connected to any bill row yet.</div>
  }
  return (
    <div className="contrib-card" role="region" aria-label={`Bill contributions of ${data.reference}`}>
      <div className="contrib-head">
        <strong>{data.reference}</strong> · one physical {data.category} · {data.contributions.length} relationship(s)
      </div>
      <ul>
        {data.contributions.map((row, index) => (
          <li key={`${row.role}-${row.adjustment_id ?? row.measurement_id ?? index}`}>
            <span className={`contrib-role ${row.counts ? 'count' : 'measure'}`}>{row.counts ? 'Count' : row.label}</span>{' '}
            {row.quantity !== null ? `${row.counts ? '' : '−'}${row.quantity} ${row.unit}` : 'pending'} · {row.status}
            {row.item ? (
              <button type="button" className="link-btn" onClick={() => onSelectItem(row.item!.id)}>
                {row.item.code || row.item.section} {row.item.description.slice(0, 40)}
              </button>
            ) : (
              <span className="muted"> · not in the bill yet</span>
            )}
          </li>
        ))}
      </ul>
      <div className="muted">{data.note}</div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Drawing overlay for measurement operands
// ---------------------------------------------------------------------------
export function MeasureHighlightOverlay({
  highlight,
  toScreen,
}: {
  highlight: MeasureHighlight
  toScreen: (point: Point) => Point | null
}) {
  const points = (highlight.points ?? highlight.polygon ?? [])
    .map(([x, y]) => toScreen({ x, y }))
    .filter((point): point is Point => point !== null)
  const box = highlight.bbox?.length === 4 ? [toScreen({ x: highlight.bbox[0], y: highlight.bbox[1] }), toScreen({ x: highlight.bbox[2], y: highlight.bbox[3] })] : null
  const centre = highlight.x !== null && highlight.x !== undefined && highlight.y !== null && highlight.y !== undefined ? toScreen({ x: highlight.x, y: highlight.y }) : null
  const label = highlight.label ?? ''
  const anchor = points[0] ?? (box && box[0]) ?? centre
  return (
    <g className="measure-highlight" data-testid="measure-highlight">
      {points.length >= 2 ? (
        highlight.polygon ? (
          <polygon points={points.map((p) => `${p.x},${p.y}`).join(' ')} className="mh-shape" />
        ) : (
          <polyline points={points.map((p) => `${p.x},${p.y}`).join(' ')} className="mh-line" />
        )
      ) : null}
      {box && box[0] && box[1] ? (
        <rect
          x={Math.min(box[0].x, box[1].x) - 3}
          y={Math.min(box[0].y, box[1].y) - 3}
          width={Math.abs(box[1].x - box[0].x) + 6}
          height={Math.abs(box[1].y - box[0].y) + 6}
          className="mh-shape"
        />
      ) : null}
      {!box && centre ? <circle cx={centre.x} cy={centre.y} r={10} className="mh-shape" /> : null}
      {anchor && label ? (
        <text x={anchor.x + 6} y={anchor.y - 8} className="mh-label">
          {label}
        </text>
      ) : null}
    </g>
  )
}

// ---------------------------------------------------------------------------
// Confirmed internal room boundary (manual dimensions)
// ---------------------------------------------------------------------------
export function RoomBoundaryDialog({
  project,
  onClose,
  onCreated,
}: {
  project: Project
  onClose: () => void
  onCreated: (message: string) => void
}) {
  const sheets = project.drawings.flatMap((drawing) => drawing.sheets)
  const [sheetId, setSheetId] = useState(sheets[0]?.id ?? '')
  const [name, setName] = useState('')
  const [length, setLength] = useState('')
  const [width, setWidth] = useState('')
  const [ceiling, setCeiling] = useState(false)
  const [walls, setWalls] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const wallsQuery = useQuery({
    queryKey: ['measure-walls', sheetId],
    queryFn: async () => {
      const response = await fetch(`/api/sheets/${sheetId}/measure/walls`)
      if (!response.ok) return { walls: [] as { id: string; reference: string }[] }
      return (await response.json()) as { walls: { id: string; reference: string }[] }
    },
    enabled: Boolean(sheetId),
  })
  const submit = async () => {
    setBusy(true)
    setError(null)
    try {
      const response = await fetch(`/api/projects/${project.id}/room-boundaries`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: name.trim(),
          sheet_id: sheetId || undefined,
          length: length.trim(),
          width: width.trim(),
          ceiling_confirmed: ceiling,
          adjacent_wall_run_ids: walls,
          confirm: true,
          by: 'QS',
        }),
      })
      const data = await response.json()
      if (!response.ok) throw new Error(data?.detail ?? 'The room could not be saved.')
      onCreated(`${data.name || 'Room'}: floor ${data.quantities?.net_floor_area_m2 ?? '—'} m², perimeter ${data.quantities?.perimeter_m ?? '—'} m.`)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The room could not be saved.')
    } finally {
      setBusy(false)
    }
  }
  return (
    <Modal
      title="Add confirmed room"
      description="Enter confirmed internal dimensions (not centreline). Doors hosted on the selected adjoining walls are proposed as skirting interruptions; windows are not."
      onClose={onClose}
      labelledBy="room-boundary-title"
    >
      <form
        className="generate-grid"
        onSubmit={(event) => {
          event.preventDefault()
          void submit()
        }}
      >
        <fieldset>
          <legend>Room</legend>
          <label>
            Name <input className="input" aria-label="Room name" value={name} onChange={(event) => setName(event.target.value)} required />
          </label>
          <label>
            Sheet{' '}
            <select className="select" aria-label="Room sheet" value={sheetId} onChange={(event) => setSheetId(event.target.value)}>
              {sheets.map((sheet) => (
                <option key={sheet.id} value={sheet.id}>
                  {sheet.full_label}
                </option>
              ))}
            </select>
          </label>
          <label>
            Internal length (m) <input className="input" aria-label="Internal length in metres" inputMode="decimal" value={length} onChange={(event) => setLength(event.target.value)} required />
          </label>
          <label>
            Internal width (m) <input className="input" aria-label="Internal width in metres" inputMode="decimal" value={width} onChange={(event) => setWidth(event.target.value)} required />
          </label>
          <label className="check-row">
            <input type="checkbox" checked={ceiling} onChange={() => setCeiling((value) => !value)} /> Ceiling geometry confirmed (same outline)
          </label>
        </fieldset>
        <fieldset>
          <legend>Adjoining walls</legend>
          {(wallsQuery.data?.walls ?? []).length === 0 ? <div className="muted">No confirmed walls on this sheet.</div> : null}
          {(wallsQuery.data?.walls ?? []).map((wall) => (
            <label key={wall.id} className="check-row">
              <input
                type="checkbox"
                checked={walls.includes(wall.id)}
                onChange={() => setWalls((current) => (current.includes(wall.id) ? current.filter((id) => id !== wall.id) : [...current, wall.id]))}
              />
              {wall.reference}
            </label>
          ))}
        </fieldset>
        {error ? <ErrorBanner message={error} /> : null}
        <div className="modal-actions" style={{ gridColumn: '1 / -1' }}>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? 'Saving…' : 'Save confirmed room'}
          </button>
        </div>
      </form>
    </Modal>
  )
}
