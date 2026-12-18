import { useEffect, useState } from 'react'
import { CheckCircle2, Inbox, Ruler, Trash2, X } from 'lucide-react'

import { api } from '../api/client'
import type { CalibrationPayload, Entity, WallRunPayload } from '../api/types'
import type { DimensionWorkspace } from '../hooks/useDimensionWorkspace'
import { dimensionLabel, formatMm, SNAP_LABELS, SOURCE_LABELS, TOOL_LABELS, statusTone } from '../lib/dimensions'
import { EmptyState, ErrorBanner, Spinner } from './ui'

const MEASURE_TOOLS = Object.keys(TOOL_LABELS) as (keyof typeof TOOL_LABELS)[]
const SNAP_TOGGLE_GROUPS = ['wall_endpoint', 'wall_intersection', 'grid_intersection', 'opening_jamb', 'vector_endpoint']
const CONFIRMABLE = ['mark', 'description', 'width', 'height', 'material', 'qty', 'floor_scope'] as const

function toneClass(tone: 'good' | 'warn' | 'bad' | 'muted'): string {
  if (tone === 'good') return 'tag-confirmed'
  if (tone === 'warn') return 'tag-blocked'
  if (tone === 'bad') return 'tag-rejected'
  return 'tag-muted'
}

function CalibrationRow({
  cal,
  workspace,
}: {
  cal: CalibrationPayload
  workspace: DimensionWorkspace
}) {
  const [note, setNote] = useState('')
  const needsAck = cal.status === 'needs_confirmation' || cal.reliability === 'warning'
  const usable = cal.usable
  return (
    <div className="inspector-section" data-calibration-id={cal.id}>
      <div className="entity-sub">
        <strong>{cal.viewport_label || (cal.region.length === 4 ? 'Region' : 'Whole sheet')}</strong> ·{' '}
        {cal.method === 'auto_printed' ? 'Automatic' : cal.method === 'manual_two_point' ? 'Two-point' : 'Printed scale'}{' '}
        {cal.printed_scale ? `(${cal.printed_scale})` : ''}
      </div>
      <div className="entity-sub">
        {cal.equivalent_scale ?? 'no scale'} · {cal.status.replace('_', ' ')} · reliability {cal.reliability} ·
        {usable ? ' usable' : ' not usable'} · tolerance {cal.tolerance_pct}%
        {cal.anisotropic ? ` · X/Y differ ${cal.xy_disagreement_pct?.toFixed(2) ?? '?'}%` : ''}
      </div>
      <div className="entity-sub">
        {cal.validation && typeof cal.validation === 'object' && 'independent_references' in cal.validation
          ? `${String((cal.validation as Record<string, unknown>).independent_references)} independent reference(s)`
          : ''}{' '}
        {cal.max_reference_disagreement_pct !== null ? `· max disagreement ${cal.max_reference_disagreement_pct.toFixed(2)}%` : ''} ·{' '}
        {cal.check_results.length} check(s), {cal.check_results.filter((row) => row.passed).length} passed
      </div>
      {cal.warnings.map((warning) => (
        <div key={warning.kind} className="entity-sub" role="status">
          ⚠ {warning.message}
        </div>
      ))}
      {cal.references.length ? (
        <details>
          <summary className="entity-sub">{cal.references.length} reference(s); {cal.rejected_references.length} rejected</summary>
          {cal.references.map((row, index) => (
            <div key={index} className="entity-sub">
              {String((row as Record<string, unknown>).text ?? '')} →{' '}
              {String((row as Record<string, unknown>).value_mm ?? '')} mm /{' '}
              {String((row as Record<string, unknown>).length_pt ?? '')} pt
            </div>
          ))}
          {cal.rejected_references.map((row, index) => (
            <div key={`r${index}`} className="entity-sub">
              ✗ {String((row as Record<string, unknown>).text ?? '')}
            </div>
          ))}
        </details>
      ) : null}
      {cal.status !== 'confirmed' && cal.status !== 'rejected' && cal.status !== 'superseded' ? (
        <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
          {needsAck ? (
            <input
              className="input"
              style={{ flex: 1, minWidth: 120 }}
              placeholder="Acknowledge the warnings with a note…"
              aria-label={`Acknowledgement note for calibration ${cal.id}`}
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          ) : null}
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={workspace.busy !== null || (needsAck && !note.trim())}
            onClick={() => void workspace.confirmCalibration(cal, note)}
          >
            Confirm
          </button>
          <button type="button" className="btn btn-sm" disabled={workspace.busy !== null} onClick={() => void workspace.rejectCalibration(cal)}>
            Reject
          </button>
        </div>
      ) : null}
      {cal.status === 'confirmed' ? (
        <div className="entity-sub">
          confirmed by {cal.confirmed_by || 'QS'}{cal.note ? ` — “${cal.note}”` : ''}
        </div>
      ) : null}
      <details>
        <summary className="entity-sub">Checks</summary>
        {cal.check_results.length === 0 ? (
          <div className="entity-sub">No independent checks yet. A single reference is usable but stays flagged until checked.</div>
        ) : (
          cal.check_results.map((row, index) => (
            <div key={index} className="entity-sub">
              {row.passed ? '✓' : '✗'} {row.text ?? row.kind} · expected {row.expected_mm} mm · predicted {row.predicted_mm} mm ·
              error {row.error_pct !== null ? `${row.error_pct.toFixed(2)}%` : '—'}
            </div>
          ))
        )}
      </details>
    </div>
  )
}

const ASSOCIATION_ROLES: Record<string, string[]> = {
  wall_run: ['height', 'length', 'thickness'],
  wall_segment: ['height', 'length', 'thickness'],
  door: ['width', 'height'],
  window: ['width', 'height'],
  opening: ['width', 'height'],
}

export function DimensionPanel({
  workspace,
  onConfirmScheduleFields,
  sheetId = null,
  entities = [],
}: {
  workspace: DimensionWorkspace
  onConfirmScheduleFields?: (recordId: string, fields: string[]) => void
  /** Day 6 (D13): associate by choosing a wall run or opening, never by typing an id. */
  sheetId?: string | null
  entities?: Entity[]
}) {
  const [wallRuns, setWallRuns] = useState<WallRunPayload[]>([])
  useEffect(() => {
    if (!sheetId) return
    let active = true
    api
      .listWallRuns(sheetId)
      .then((data) => {
        if (active) setWallRuns(data.wall_runs)
      })
      .catch(() => undefined)
    return () => {
      active = false
    }
  }, [sheetId, workspace.selected?.id])
  const [valueInput, setValueInput] = useState('')
  const [unitInput, setUnitInput] = useState('mm')
  const [reasonInput, setReasonInput] = useState('')
  const [manualValue, setManualValue] = useState('')
  const [manualUnit, setManualUnit] = useState('mm')
  const [manualKind, setManualKind] = useState('linear')
  const [scaleText, setScaleText] = useState('')
  const [paperText, setPaperText] = useState('')
  const [viewportLabel, setViewportLabel] = useState('')
  const [twoPointDistance, setTwoPointDistance] = useState('')
  const [twoPointUnit, setTwoPointUnit] = useState('mm')
  const [checkDistance, setCheckDistance] = useState('')
  const [checkUnit, setCheckUnit] = useState('mm')
  const [checkIds, setCheckIds] = useState<string[]>([])
  const [deriveOverall, setDeriveOverall] = useState('')
  const [deriveComponents, setDeriveComponents] = useState<string[]>([])
  const [deriveTarget, setDeriveTarget] = useState('')
  const [assocKind, setAssocKind] = useState('wall_run')
  const [assocId, setAssocId] = useState('')
  const [assocRole, setAssocRole] = useState('')
  const [replaceKind, setReplaceKind] = useState('manual')
  const [replaceValue, setReplaceValue] = useState('')
  const [replaceUnit, setReplaceUnit] = useState('mm')
  const [replaceRecord, setReplaceRecord] = useState('')

  useEffect(() => {
    setValueInput('')
    setReasonInput('')
    setCheckIds([])
    setDeriveComponents([])
    setDeriveOverall('')
    setDeriveTarget('')
  }, [workspace.selectedId])

  const dims = workspace.visibleDimensions
  const selected = workspace.selected
  const busy = workspace.busy !== null
  const selectedCal = workspace.calibrations.find((cal) => cal.id === workspace.selected?.calibration_id) ?? null
  const byStatus: Record<string, number> = {}
  for (const dim of workspace.dimensions) byStatus[dim.status] = (byStatus[dim.status] ?? 0) + 1
  if (!workspace.enabled) return null

  const measureAction = workspace.tool.mode === 'measure' ? workspace.tool.tool : null

  return (
    <aside className="inspector dimension-panel" aria-label="Dimensions and measurement">
      <div className="inspector-head">
        <span className="inspector-title">
          <Ruler size={12} style={{ display: 'inline', verticalAlign: -2, marginRight: 4 }} />
          Dimensions
        </span>
        <span style={{ flex: 1 }} />
        <button
          type="button"
          className="btn btn-ghost btn-icon btn-sm"
          onClick={() => workspace.setPanelOpen(false)}
          aria-label="Close dimension panel"
          title="Close dimension panel"
        >
          <X size={13} />
        </button>
      </div>
      <div className="inspector-scroll">
        {workspace.error ? <ErrorBanner message={workspace.error} onRetry={workspace.reload} /> : null}
        <div className="benchmark-actions" role="tablist" style={{ padding: '4px 10px 0' }}>
          {(['dimensions', 'measure', 'calibrate'] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              role="tab"
              aria-selected={workspace.tab === tab}
              className={`btn btn-sm${workspace.tab === tab ? ' btn-primary' : ''}`}
              onClick={() => workspace.setTab(tab)}
            >
              {tab === 'dimensions' ? `Dimensions${dims.length ? ` ${dims.length}` : ''}` : tab === 'measure' ? 'Measure' : 'Calibrate'}
            </button>
          ))}
        </div>

        {workspace.tab === 'dimensions' ? (
          <div className="inspector-section">
            <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
              <button
                type="button"
                className={`btn btn-sm${workspace.tool.mode === 'region' && workspace.tool.purpose === 'extract' ? ' btn-primary' : ''}`}
                onClick={() => workspace.startTool({ mode: 'region', purpose: 'extract' })}
              >
                {workspace.tool.mode === 'region' && workspace.tool.purpose === 'extract' ? 'Drag a region…' : 'Select plan region'}
              </button>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                disabled={busy}
                title={workspace.region ? 'Extract the selected region' : 'Extract the whole page'}
                onClick={() => void workspace.extract()}
              >
                {busy && workspace.busy?.startsWith('Reading') ? <Spinner label="Reading…" /> : 'Extract printed dimensions'}
              </button>
              <label className="entity-sub" style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                <input
                  type="checkbox"
                  checked={workspace.showRejected}
                  onChange={(event) => workspace.setShowRejected(event.target.checked)}
                />
                show rejected
              </label>
            </div>
            {workspace.extraction ? (
              <div className="entity-sub" role="status">
                {workspace.extraction.counts.candidates} dimension(s) · {workspace.extraction.counts.bounded} with measured spans ·{' '}
                {workspace.extraction.counts.chains} chain(s) · {workspace.extraction.counts.overall} overall ·{' '}
                {workspace.extraction.counts.horizontal}h/{workspace.extraction.counts.vertical}v/{workspace.extraction.counts.rotated}r ·{' '}
                {workspace.extraction.unit_convention.convention} ({workspace.extraction.unit_convention.source}) ·{' '}
                {workspace.extraction.timings_ms.extract_ms?.toFixed(0) ?? '—'} ms ·
                {workspace.extraction.ocr.recommended
                  ? ` OCR suggested for this region (${workspace.extraction.ocr.engines.preferred})`
                  : ' native text sufficient'}
              </div>
            ) : (
              <p className="grid-note">
                Read printed dimensions from the drawing: chains, overall dimensions, wall thickness, opening sizes, heights.
                Grid labels, marks, levels, dates and areas are ignored; a small unlabelled number needs a dimension line to
                count. Nothing is written to the bill.
              </p>
            )}
            {workspace.loading ? <Spinner label="Loading dimensions…" /> : null}
            {!workspace.loading && dims.length === 0 ? (
              <EmptyState icon={<Inbox size={16} />} title="No dimensions yet" description="Select a plan region and extract, or use the Measure tab." />
            ) : (
              <div className="marker-list" role="listbox" aria-label="Dimension list">
                {dims.map((dim) => (
                  <button
                    key={dim.id}
                    type="button"
                    role="option"
                    aria-selected={dim.id === workspace.selectedId}
                    className={`entity-row${dim.id === workspace.selectedId ? ' selected' : ''}`}
                    onClick={() => workspace.setSelectedId(dim.id)}
                  >
                    <span className={`tag ${toneClass(statusTone(dim.status))}`}>{dim.status}</span>
                    <span className="tag tag-muted">{SOURCE_LABELS[dim.source_kind] ?? dim.source_kind}</span>
                    <span className="entity-primary">{dim.original_text || dim.measurement_kind.replace(/_/g, ' ')}</span>
                    <span className="entity-sub">{dimensionLabel(dim)}</span>
                    <span className="entity-sub">
                      {dim.role ? `${dim.role} · ` : ''}
                      {dim.direction || '—'}
                      {dim.chain_key ? ` · chain ${dim.chain_index ?? '—'}` : ''}
                      {dim.version > 1 ? ` · v${dim.version}` : ''}
                    </span>
                  </button>
                ))}
              </div>
            )}
            {workspace.dimensions.length ? (
              <div className="entity-sub">
                {Object.entries(byStatus)
                  .map(([status, count]) => `${count} ${status}`)
                  .join(' · ')}
              </div>
            ) : null}
          </div>
        ) : null}

        {workspace.tab === 'measure' ? (
          <>
            <div className="inspector-section" aria-label="Measurement tools">
              <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                {MEASURE_TOOLS.map((tool) => (
                  <button
                    key={tool}
                    type="button"
                    className={`btn btn-sm${measureAction === tool ? ' btn-primary' : ''}`}
                    onClick={() => workspace.startTool({ mode: 'measure', tool })}
                    aria-pressed={measureAction === tool}
                  >
                    {TOOL_LABELS[tool]}
                  </button>
                ))}
              </div>
              {measureAction ? (
                <div className="entity-sub" role="status">
                  {workspace.draft.length} point(s) placed · Enter finishes · Backspace removes a point · Esc cancels ·
                  {workspace.snapping ? ' snapping on (Alt bypasses)' : ' snapping off'}
                </div>
              ) : (
                <p className="grid-note">
                  Pick a tool, then click the drawing. Points snap to wall endpoints and intersections, grid intersections,
                  opening jambs and line endpoints. Values need a confirmed calibration; without one the measurement is saved
                  unknown and blocked, never zero.
                </p>
              )}
              <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                {SNAP_TOGGLE_GROUPS.map((kind) => (
                  <label key={kind} className="entity-sub" style={{ display: 'inline-flex', alignItems: 'center', gap: 3 }}>
                    <input
                      type="checkbox"
                      checked={workspace.snapKinds[kind] !== false}
                      onChange={(event) => workspace.setSnapKinds({ ...workspace.snapKinds, [kind]: event.target.checked })}
                    />
                    {SNAP_LABELS[kind]}
                  </label>
                ))}
                <label className="entity-sub" style={{ display: 'inline-flex', alignItems: 'center', gap: 3 }}>
                  <input type="checkbox" checked={workspace.snapping} onChange={(event) => workspace.setSnapping(event.target.checked)} />
                  snapping
                </label>
              </div>
              <div className="benchmark-actions" style={{ gap: 6 }}>
                <input
                  className="input"
                  style={{ width: 80 }}
                  placeholder="e.g. 7.0"
                  aria-label="Manual measurement value"
                  value={manualValue}
                  onChange={(event) => setManualValue(event.target.value)}
                />
                <select className="input" style={{ width: 70 }} aria-label="Manual unit" value={manualUnit} onChange={(event) => setManualUnit(event.target.value)}>
                  <option value="mm">mm</option>
                  <option value="cm">cm</option>
                  <option value="m">m</option>
                </select>
                <select className="input" style={{ width: 130 }} aria-label="Manual measurement kind" value={manualKind} onChange={(event) => setManualKind(event.target.value)}>
                  {['linear', 'wall_length', 'wall_thickness', 'opening_width', 'opening_height', 'height', 'area'].map((kind) => (
                    <option key={kind} value={kind}>
                      {kind.replace(/_/g, ' ')}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={busy || !manualValue.trim()}
                  onClick={() => {
                    void workspace.manualEntry(manualValue, manualUnit, manualKind)
                    setManualValue('')
                  }}
                >
                  Manual entry
                </button>
              </div>
            </div>
          </>
        ) : null}

        {workspace.tab === 'calibrate' ? (
          <>
            <div className="inspector-section" aria-label="Automatic calibration">
              <div className="entity-sub">
                <strong>A · Automatic from printed dimensions</strong> — consensus of independent bounded dimensions; above
                2% disagreement it needs manual confirmation; generated grids are never used.
              </div>
              <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                <input
                  className="input"
                  style={{ width: 110 }}
                  placeholder="Viewport label (optional)"
                  aria-label="Viewport label"
                  value={viewportLabel}
                  onChange={(event) => setViewportLabel(event.target.value)}
                />
                <button
                  type="button"
                  className={`btn btn-sm${workspace.tool.mode === 'region' && workspace.tool.purpose === 'calibration_region' ? ' btn-primary' : ''}`}
                  onClick={() => workspace.startTool({ mode: 'region', purpose: 'calibration_region' })}
                >
                  {workspace.tool.mode === 'region' && workspace.tool.purpose === 'calibration_region'
                    ? 'Drag one region/viewport…'
                    : workspace.calibrationRegion
                      ? `Region [${workspace.calibrationRegion.map((v) => v.toFixed(2)).join(', ')}] — redraw`
                      : 'Limit to one region/viewport'}
                </button>
                <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={() => void workspace.autoCalibrate(2, viewportLabel)}>
                  Calibrate automatically
                </button>
              </div>
            </div>
            <div className="inspector-section" aria-label="Manual two-point calibration">
              <div className="entity-sub">
                <strong>B · Manual two-point</strong> — pick two points, type the known distance, preview, confirm.
              </div>
              <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                <button
                  type="button"
                  className={`btn btn-sm${workspace.tool.mode === 'calibrate' ? ' btn-primary' : ''}`}
                  onClick={() => workspace.startTool({ mode: 'calibrate' })}
                >
                  {workspace.tool.mode === 'calibrate'
                    ? `Click two points (${workspace.draft.length}/2)…`
                    : workspace.draft.length === 2
                      ? 'Re-pick two points'
                      : 'Pick two points'}
                </button>
                <input
                  className="input"
                  style={{ width: 90 }}
                  placeholder="Known distance"
                  aria-label="Known distance"
                  value={twoPointDistance}
                  onChange={(event) => setTwoPointDistance(event.target.value)}
                />
                <select className="input" style={{ width: 70 }} aria-label="Known distance unit" value={twoPointUnit} onChange={(event) => setTwoPointUnit(event.target.value)}>
                  <option value="mm">mm</option>
                  <option value="cm">cm</option>
                  <option value="m">m</option>
                </select>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={busy || workspace.draft.length !== 2 || !twoPointDistance.trim()}
                  onClick={() => void workspace.previewTwoPoint(twoPointDistance, twoPointUnit)}
                >
                  Preview
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={busy || workspace.draft.length !== 2 || !twoPointDistance.trim()}
                  onClick={() => void workspace.createTwoPoint(twoPointDistance, twoPointUnit, viewportLabel, true)}
                >
                  Save & confirm
                </button>
              </div>
              {workspace.twoPoint ? (
                <div className="entity-sub" role="status">
                  {workspace.twoPoint.mm_per_pt.toFixed(6)} mm/pt · 1:{(workspace.twoPoint.mm_per_pt / 0.3528).toFixed(1)} ·{' '}
                  {workspace.twoPoint.length_pt.toFixed(1)} pt between the points · validate with an independent check below.
                </div>
              ) : null}
            </div>
            <div className="inspector-section" aria-label="Printed scale">
              <div className="entity-sub">
                <strong role="note" style={{ display: 'block', color: 'var(--danger)', fontWeight: 600 }}>
                  If the title block says “do not scale”, use figured dimensions (Measure → Manual entry) instead of a
                  printed-scale calibration.
                </strong>
                <strong>C · Printed scale</strong> — a 1:N note is only a candidate until the page size matches the declared
                paper and a check dimension passes.
              </div>
              <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                <input
                  className="input"
                  style={{ width: 80 }}
                  placeholder="1:100"
                  aria-label="Printed scale"
                  value={scaleText}
                  onChange={(event) => setScaleText(event.target.value)}
                />
                <input
                  className="input"
                  style={{ width: 90 }}
                  placeholder="Paper (A1, A3…)"
                  aria-label="Declared paper size"
                  value={paperText}
                  onChange={(event) => setPaperText(event.target.value)}
                />
                <button type="button" className="btn btn-sm btn-primary" disabled={busy || !scaleText.trim()} onClick={() => void workspace.printedScale(scaleText, paperText, viewportLabel)}>
                  Use printed scale
                </button>
              </div>
            </div>
            {workspace.calibrations.length ? (
              workspace.calibrations.map((cal) => <CalibrationRow key={cal.id} cal={cal} workspace={workspace} />)
            ) : (
              <EmptyState icon={<Inbox size={16} />} title="No calibrations" description="Use method A, B or C above. Calibrated measurements stay blocked until one is confirmed." />
            )}
          </>
        ) : null}

        {selected ? (
          <div className="inspector-section" aria-label="Selected dimension" data-dimension-id={selected.id}>
            <div className="entity-sub">
              <strong>{selected.original_text || selected.measurement_kind.replace(/_/g, ' ')}</strong> · {dimensionLabel(selected)}
            </div>
            <div className="entity-sub">
              {SOURCE_LABELS[selected.source_kind] ?? selected.source_kind} · {selected.status} · version {selected.version} ·{' '}
              {selected.extraction_method || '—'} {selected.extractor_version ? `(${selected.extractor_version})` : ''} ·{' '}
              {selected.direction || 'not directional'}{selected.angle_deg !== null ? ` ${selected.angle_deg.toFixed(1)}°` : ''}
            </div>
            <div className="entity-sub">
              value {selected.value_mm === null && selected.area_mm2 === null ? 'unknown' : dimensionLabel(selected)} ·{' '}
              {selected.original_unit || '—'} ({selected.unit_source || '—'}) · span{' '}
              {selected.span?.bounded ? `${selected.geometric_length_pt?.toFixed(1) ?? '—'} pt` : 'not measured'}
            </div>
            {selected.flags.length ? <div className="entity-sub">flags: {selected.flags.join(', ')}</div> : null}
            {selected.derivation?.formula ? <div className="entity-sub">derived: {String(selected.derivation.formula)}</div> : null}
            {selected.ai_suggestion && Object.keys(selected.ai_suggestion).length ? (
              <div className="entity-sub" role="status">
                AI suggestion ({String(selected.ai_suggestion.status ?? '')}):{' '}
                {String((selected.ai_suggestion.suggestion as Record<string, unknown> | null | undefined)?.classification ?? '—')} ·
                confidence {String((selected.ai_suggestion.suggestion as Record<string, unknown> | null | undefined)?.confidence ?? '—')} —
                never applied automatically.
              </div>
            ) : null}
            <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                disabled={busy || selected.status === 'confirmed' || selected.value_mm === null}
                title={selected.value_mm === null ? 'An unknown value cannot be confirmed' : 'Confirm this dimension'}
                onClick={() => void workspace.confirm(selected.id)}
              >
                <CheckCircle2 size={12} /> Confirm
              </button>
              <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void workspace.reject(selected.id, 'Rejected in panel')}>
                Reject
              </button>
              <button type="button" className="btn btn-sm" disabled={busy || selected.calibration_id === null} onClick={() => void workspace.recalculate(selected.id)}>
                Recalculate
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={busy}
                title="Optional: needs project AI consent; the model can suggest a classification but never a value"
                onClick={() => void workspace.interpret(selected.id)}
              >
                Ask AI
              </button>
              <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void workspace.remove(selected.id, 'Deleted in panel')}>
                <Trash2 size={12} /> Delete
              </button>
            </div>
            <div className="benchmark-actions" style={{ gap: 6 }}>
              <input
                className="input"
                style={{ width: 90 }}
                placeholder="Corrected value"
                aria-label="Corrected value"
                value={valueInput}
                onChange={(event) => setValueInput(event.target.value)}
              />
              <select className="input" style={{ width: 70 }} aria-label="Unit" value={unitInput} onChange={(event) => setUnitInput(event.target.value)}>
                <option value="mm">mm</option>
                <option value="cm">cm</option>
                <option value="m">m</option>
              </select>
              <input
                className="input"
                style={{ flex: 1, minWidth: 100 }}
                placeholder="Reason (required)"
                aria-label="Correction reason"
                value={reasonInput}
                onChange={(event) => setReasonInput(event.target.value)}
              />
              <button
                type="button"
                className="btn btn-sm"
                disabled={busy || !valueInput.trim() || !reasonInput.trim()}
                onClick={() => {
                  void workspace.edit(selected.id, valueInput, unitInput, reasonInput)
                  setValueInput('')
                  setReasonInput('')
                }}
              >
                Correct value
              </button>
            </div>
            <div className="benchmark-actions" style={{ gap: 6 }}>
              <select
                className="input"
                style={{ width: 130 }}
                aria-label="Replace source kind"
                value={replaceKind}
                onChange={(event) => setReplaceKind(event.target.value)}
              >
                <option value="manual">Manual value</option>
                <option value="schedule">Schedule row</option>
                <option value="calibrated_geometric">Calibrated geometry</option>
              </select>
              {replaceKind === 'manual' ? (
                <>
                  <input
                    className="input"
                    style={{ width: 80 }}
                    placeholder="Value"
                    aria-label="Replacement value"
                    value={replaceValue}
                    onChange={(event) => setReplaceValue(event.target.value)}
                  />
                  <select className="input" style={{ width: 60 }} aria-label="Replacement unit" value={replaceUnit} onChange={(event) => setReplaceUnit(event.target.value)}>
                    <option value="mm">mm</option>
                    <option value="m">m</option>
                  </select>
                </>
              ) : null}
              {replaceKind === 'schedule' ? (
                <input
                  className="input"
                  style={{ width: 150 }}
                  placeholder="Schedule record id"
                  aria-label="Schedule record id"
                  value={replaceRecord}
                  onChange={(event) => setReplaceRecord(event.target.value)}
                />
              ) : null}
              <button
                type="button"
                className="btn btn-sm"
                disabled={busy || !reasonInput.trim() || (replaceKind === 'manual' ? !replaceValue.trim() : replaceKind === 'schedule' ? !replaceRecord.trim() : !selected.points.length)}
                onClick={() => {
                  const body: Record<string, unknown> = { kind: replaceKind, reason: reasonInput }
                  if (replaceKind === 'manual') body.value = replaceValue
                  if (replaceKind === 'manual') body.unit = replaceUnit
                  if (replaceKind === 'schedule') body.schedule_record_id = replaceRecord
                  void workspace.replaceSource(selected.id, body)
                  setReplaceValue('')
                  setReplaceRecord('')
                  setReasonInput('')
                }}
              >
                Replace source
              </button>
            </div>
            <div className="benchmark-actions" style={{ gap: 6 }}>
              <select className="input" style={{ width: 110 }} aria-label="Associate to kind" value={assocKind} onChange={(event) => setAssocKind(event.target.value)}>
                {['wall_run', 'wall_segment', 'wall_face', 'door', 'window', 'opening', 'room', 'grid_interval'].map((kind) => (
                  <option key={kind} value={kind}>
                    {kind.replace(/_/g, ' ')}
                  </option>
                ))}
              </select>
              {assocKind === 'wall_run' || assocKind === 'wall_segment' ? (
                <select className="input" style={{ flex: 1, minWidth: 80 }} aria-label="Association target" value={assocId} onChange={(event) => setAssocId(event.target.value)}>
                  <option value="">Choose a wall run…</option>
                  {wallRuns.map((run) => (
                    <option key={run.id} value={run.id}>
                      {run.reference} ({run.status}{run.length_m ? `, ${run.length_m} m` : ''})
                    </option>
                  ))}
                </select>
              ) : ['door', 'window', 'opening'].includes(assocKind) ? (
                <select className="input" style={{ flex: 1, minWidth: 80 }} aria-label="Association target" value={assocId} onChange={(event) => setAssocId(event.target.value)}>
                  <option value="">Choose an opening…</option>
                  {entities
                    .filter((row) => (assocKind === 'opening' ? ['door', 'window', 'opening'] : [assocKind]).includes(row.category))
                    .map((row) => (
                      <option key={row.id} value={row.id}>
                        {row.reference} ({row.type_code})
                      </option>
                    ))}
                </select>
              ) : (
                <input className="input" style={{ flex: 1, minWidth: 80 }} placeholder="Labels (1-2) or id" aria-label="Association target" value={assocId} onChange={(event) => setAssocId(event.target.value)} />
              )}
              {ASSOCIATION_ROLES[assocKind] ? (
                <select className="input" style={{ width: 90 }} aria-label="Association role" value={assocRole} onChange={(event) => setAssocRole(event.target.value)}>
                  <option value="">Role…</option>
                  {ASSOCIATION_ROLES[assocKind].map((role) => (
                    <option key={role} value={role}>
                      {role}
                    </option>
                  ))}
                </select>
              ) : (
                <input className="input" style={{ width: 90 }} placeholder="Role (optional)" aria-label="Association role" value={assocRole} onChange={(event) => setAssocRole(event.target.value)} />
              )}
              <button
                type="button"
                className="btn btn-sm"
                disabled={busy || !assocId.trim()}
                onClick={() => {
                  // A target the QS chose from the list is a deliberate (confirmed) association.
                  void workspace.associate(selected.id, { target_kind: assocKind, target_id: assocId, role: assocRole, status: 'confirmed', by: 'QS' })
                  setAssocId('')
                  setAssocRole('')
                }}
              >
                Associate
              </button>
            </div>
            {selected.associations?.length ? (
              <details>
                <summary className="entity-sub">{selected.associations.length} association(s)</summary>
                {selected.associations.map((assoc) => (
                  <div key={assoc.id} className="entity-sub">
                    {assoc.status === 'confirmed' ? '✓' : assoc.status === 'rejected' ? '✗' : '•'} {assoc.target_kind}{' '}
                    {String((assoc.target_detail as Record<string, unknown>)?.labels ?? assoc.target_id)} · {assoc.role || '—'} ·{' '}
                    {assoc.method}
                    <button
                      type="button"
                      className="btn btn-sm"
                      style={{ marginLeft: 6 }}
                      disabled={busy || assoc.status !== 'proposed'}
                      onClick={() => void workspace.reviewAssociation(assoc.id, 'confirmed')}
                    >
                      confirm
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      style={{ marginLeft: 4 }}
                      disabled={busy || assoc.status !== 'proposed'}
                      onClick={() => void workspace.reviewAssociation(assoc.id, 'rejected')}
                    >
                      reject
                    </button>
                  </div>
                ))}
              </details>
            ) : null}
            {selected.sources?.length ? (
              <details>
                <summary className="entity-sub">{selected.sources.length} source(s)</summary>
                {selected.sources.map((source) => (
                  <div key={source.id} className="entity-sub">
                    {source.is_active ? '●' : '○'} {source.kind} · {source.method} ·{' '}
                    {source.value_mm === null ? 'unknown' : formatMm(source.value_mm)}{source.raw_text ? ` · “${source.raw_text}”` : ''}
                  </div>
                ))}
              </details>
            ) : null}
            {workspace.revisions.length ? (
              <details>
                <summary className="entity-sub">history ({workspace.revisions.length})</summary>
                {workspace.revisions.map((rev) => (
                  <div key={`${rev.version}-${rev.action}`} className="entity-sub">
                    v{rev.version} {rev.action} by {rev.by || '—'}{rev.reason ? ` — ${rev.reason}` : ''}
                  </div>
                ))}
              </details>
            ) : null}
            {selectedCal ? (
              <div className="entity-sub">
                calibrated against {selectedCal.equivalent_scale ?? 'no scale'} ({selectedCal.status.replace('_', ' ')})
              </div>
            ) : null}
          </div>
        ) : null}

        {selected && (selected.status === 'missing' || selected.flags.includes('chain_inconsistent')) ? (
          <div className="inspector-section" aria-label="Chain derivation">
            <div className="entity-sub">
              <strong>Derive the missing segment</strong> — a confirmed overall and confirmed components, with exactly one
              gap; the derivation records its inputs.
            </div>
            <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
              <select className="input" style={{ width: 150 }} aria-label="Overall dimension" value={deriveOverall} onChange={(event) => setDeriveOverall(event.target.value)}>
                <option value="">Overall dimension…</option>
                {workspace.dimensions
                  .filter((dim) => dim.role === 'overall' && dim.value_mm !== null)
                  .map((dim) => (
                    <option key={dim.id} value={dim.id}>
                      {dim.original_text} ({dimensionLabel(dim)})
                    </option>
                  ))}
              </select>
              <select className="input" style={{ width: 150 }} aria-label="Missing dimension (target)" value={deriveTarget} onChange={(event) => setDeriveTarget(event.target.value)}>
                <option value="">Missing/unknown dimension…</option>
                {workspace.dimensions
                  .filter((dim) => dim.value_mm === null && dim.span?.bounded)
                  .map((dim) => (
                    <option key={dim.id} value={dim.id}>
                      {dim.original_text || dim.measurement_kind} (unknown)
                    </option>
                  ))}
              </select>
            </div>
            <div className="marker-list" aria-label="Chain components">
              {workspace.dimensions
                .filter((dim) => dim.status === 'confirmed' && dim.value_mm !== null && dim.chain_key)
                .map((dim) => (
                  <label key={dim.id} className="entity-sub" style={{ display: 'flex', gap: 5 }}>
                    <input
                      type="checkbox"
                      checked={deriveComponents.includes(dim.id)}
                      onChange={(event) =>
                        setDeriveComponents((current) => (event.target.checked ? [...current, dim.id] : current.filter((id) => id !== dim.id)))
                      }
                    />
                    {dim.original_text} · {dimensionLabel(dim)} · chain {dim.chain_index ?? '—'}
                  </label>
                ))}
            </div>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy || !deriveOverall || deriveComponents.length < 1}
              onClick={() => void workspace.derive(deriveOverall, deriveComponents, deriveTarget || null)}
            >
              Derive missing segment
            </button>
          </div>
        ) : null}

        {selectedCal ? (
          <div className="inspector-section" aria-label="Validate calibration">
            <div className="entity-sub">
              <strong>Validate {selectedCal.equivalent_scale ?? 'the calibration'}</strong> with independent known
              distances — printed dimensions not used as references, or a known length on the drawing.
            </div>
            <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
              <button
                type="button"
                className={`btn btn-sm${workspace.tool.mode === 'check' ? ' btn-primary' : ''}`}
                onClick={() => workspace.startTool({ mode: 'check' })}
              >
                {workspace.tool.mode === 'check' ? `Click two points (${workspace.draft.length}/2)…` : 'Pick two points'}
              </button>
              <input
                className="input"
                style={{ width: 90 }}
                placeholder="Known distance"
                aria-label="Check distance"
                value={checkDistance}
                onChange={(event) => setCheckDistance(event.target.value)}
              />
              <select className="input" style={{ width: 70 }} aria-label="Check unit" value={checkUnit} onChange={(event) => setCheckUnit(event.target.value)}>
                <option value="mm">mm</option>
                <option value="cm">cm</option>
                <option value="m">m</option>
              </select>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                disabled={busy || !checkDistance.trim()}
                onClick={() => void workspace.checkCalibration(selectedCal, [], checkDistance, checkUnit)}
              >
                Check with points
              </button>
            </div>
            <details>
              <summary className="entity-sub">Check with printed dimensions</summary>
              {workspace.dimensions
                .filter((dim) => dim.value_mm !== null && dim.span?.bounded && dim.status !== 'rejected')
                .map((dim) => (
                  <label key={dim.id} className="entity-sub" style={{ display: 'flex', gap: 5 }}>
                    <input
                      type="checkbox"
                      checked={checkIds.includes(dim.id)}
                      onChange={(event) => setCheckIds((current) => (event.target.checked ? [...current, dim.id] : current.filter((id) => id !== dim.id)))}
                    />
                    {dim.original_text} · {dimensionLabel(dim)}
                  </label>
                ))}
              <button
                type="button"
                className="btn btn-sm btn-primary"
                disabled={busy || checkIds.length === 0}
                onClick={() => void workspace.checkCalibration(selectedCal, checkIds, null, checkUnit)}
              >
                Check {checkIds.length} dimension(s)
              </button>
            </details>
          </div>
        ) : null}

        {onConfirmScheduleFields && selected && selected.source_kind === 'schedule' ? (
          <div className="inspector-section" aria-label="Confirm schedule fields">
            <div className="entity-sub">Confirm the fields this schedule dimension comes from.</div>
            <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
              {CONFIRMABLE.map((field) => (
                <button key={field} type="button" className="btn btn-sm" disabled={busy} onClick={() => onConfirmScheduleFields(selected.id, [field])}>
                  {field}
                </button>
              ))}
            </div>
          </div>
        ) : null}

        {busy ? <div className="entity-sub">{workspace.busy}</div> : null}
        <p className="grid-note">
          A confirmed dimension with a confirmed association becomes the source of that wall or opening value and, when
          measured quantities are on, the dependent measurements and bill rows recalculate immediately. Unknown values stay
          unknown; evidence is never deleted — rejected and deleted dimensions keep their sources and history for audit.
        </p>
      </div>
    </aside>
  )
}
