import { useEffect, useState } from 'react'
import { FileSpreadsheet, ScanLine, X } from 'lucide-react'

import type { ScheduleRecordPayload, Sheet } from '../api/types'
import type { ScheduleWorkspace } from '../hooks/useScheduleWorkspace'
import { Spinner } from './ui'

const MAPPING_FIELDS = ['mark', 'qty', 'width', 'height', 'units', 'material', 'description', 'floor_scope'] as const

function qtyLabel(record: ScheduleRecordPayload): string {
  if (record.qty === null) return 'blank'
  return String(record.qty)
}

export function SchedulePanel({
  workspace,
  sheet,
  onOpenSheet,
  onFocusBox,
}: {
  workspace: ScheduleWorkspace
  sheet: Sheet
  onOpenSheet: (sheetId: string) => void
  onFocusBox: (sheetId: string, box: number[]) => void
}) {
  const [rowGuidesText, setRowGuidesText] = useState('')
  const [colGuidesText, setColGuidesText] = useState('')
  const [mapping, setMapping] = useState<Record<string, string>>({})
  const [markInput, setMarkInput] = useState('')
  const [qtyInput, setQtyInput] = useState('')
  const [widthInput, setWidthInput] = useState('')
  const [heightInput, setHeightInput] = useState('')
  const [unitsInput, setUnitsInput] = useState('')
  const [materialInput, setMaterialInput] = useState('')
  const [descriptionInput, setDescriptionInput] = useState('')
  const [floorInput, setFloorInput] = useState('')
  const [typeInput, setTypeInput] = useState('type_only')
  const [manualMark, setManualMark] = useState('')
  const [manualQty, setManualQty] = useState('')
  const [manualWidth, setManualWidth] = useState('')
  const [manualHeight, setManualHeight] = useState('')
  const [manualUnits, setManualUnits] = useState('')
  const [manualMaterial, setManualMaterial] = useState('')
  const [manualFloor, setManualFloor] = useState('')
  const [localError, setLocalError] = useState<string | null>(null)

  const run = workspace.run
  const table = run?.table ?? null
  const record = workspace.selectedRecord
  const busy = Boolean(workspace.busy)

  useEffect(() => {
    if (!table) {
      setRowGuidesText('')
      setColGuidesText('')
      setMapping({})
      return
    }
    setRowGuidesText(JSON.stringify(table.row_guides))
    setColGuidesText(JSON.stringify(table.column_guides))
    const current: Record<string, string> = {}
    for (const field of MAPPING_FIELDS) {
      const col = table.column_mapping?.[field]
      current[field] = col === undefined || col === null ? '' : String(col)
    }
    setMapping(current)
  }, [table])

  useEffect(() => {
    if (!record) return
    setMarkInput(record.original_mark || '')
    setQtyInput(record.qty === null ? '' : String(record.qty))
    setWidthInput(record.width_raw || '')
    setHeightInput(record.height_raw || '')
    setUnitsInput(record.units || '')
    setMaterialInput(record.material || '')
    setDescriptionInput(record.description || '')
    setFloorInput(record.floor_scope || '')
    setTypeInput(record.schedule_type || 'type_only')
    setLocalError(null)
  }, [record?.id, record?.updated_at, record?.status])

  if (!workspace.enabled) return null
  const region = workspace.region?.sheet_id === sheet.id ? workspace.region : null
  const columnLabels = table?.column_labels ?? {}
  const columnCount = Object.keys(columnLabels).length || table?.header_labels?.length || 0

  const applyGuides = () => {
    try {
      const rows = JSON.parse(rowGuidesText)
      const cols = JSON.parse(colGuidesText)
      if (!Array.isArray(rows) || !Array.isArray(cols)) throw new Error('Guides must be JSON arrays of numbers.')
      setLocalError(null)
      void workspace.updateGuides(rows, cols)
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : 'Guide JSON is invalid.')
    }
  }

  const applyMapping = () => {
    const payload: Record<string, number | null> = {}
    for (const field of MAPPING_FIELDS) {
      const value = mapping[field]
      payload[field] = value === '' || value === undefined ? null : Number(value)
    }
    setLocalError(null)
    void workspace.updateMapping(payload)
  }

  const saveCorrection = () => {
    if (!record) return
    void workspace.patchRecord(record.id, {
      original_mark: markInput,
      qty: qtyInput.trim() === '' ? null : qtyInput.trim(),
      width_raw: widthInput,
      height_raw: heightInput,
      units: unitsInput,
      material: materialInput,
      description: descriptionInput,
      floor_scope: floorInput,
      schedule_type: typeInput,
    })
  }

  const addManual = () => {
    if (!manualMark.trim()) {
      setLocalError('Manual row needs a mark/type.')
      return
    }
    setLocalError(null)
    void workspace.addManual({
      original_mark: manualMark,
      qty: manualQty.trim() === '' ? null : manualQty.trim(),
      width_raw: manualWidth,
      height_raw: manualHeight,
      units: manualUnits,
      material: manualMaterial,
      floor_scope: manualFloor || sheet.floor || '',
      page_number: sheet.page_number,
      sheet_revision: sheet.revision,
      floor: sheet.floor || '',
    })
    setManualMark('')
    setManualQty('')
    setManualWidth('')
    setManualHeight('')
    setManualUnits('')
    setManualMaterial('')
    setManualFloor('')
  }

  return (
    <aside className="inspector schedule-panel" aria-label="Schedule extraction">
      <div className="inspector-head">
        <span className="inspector-title">
          <FileSpreadsheet size={12} style={{ display: 'inline', verticalAlign: -2, marginRight: 4 }} />
          Schedules
        </span>
        <span style={{ flex: 1 }} />
        <button
          type="button"
          className="btn btn-ghost btn-icon btn-sm"
          onClick={() => workspace.setPanelOpen(false)}
          aria-label="Close schedule panel"
          title="Close schedule panel"
        >
          <X size={13} />
        </button>
      </div>
      <div className="inspector-scroll">
        <div className="inspector-section">
          <p className="grid-note">
            Select a door/window schedule region on this PDF page. Extraction only — rows are never counted as
            quantities, explicit zero is kept separate from blank, and no plan reconciliation is performed here.
            Private sheets are processed locally only.
          </p>
          <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
            <button
              type="button"
              className={`btn btn-sm${workspace.tool === 'region' ? ' btn-primary' : ''}`}
              onClick={workspace.startRegion}
              aria-pressed={workspace.tool === 'region'}
            >
              {workspace.tool === 'region' ? 'Drag a region on the drawing…' : 'Select schedule region'}
            </button>
            <select
              className="input"
              aria-label="Extraction strategy"
              value={workspace.strategy}
              onChange={(event) => workspace.setStrategy(event.target.value as 'auto' | 'ruled' | 'text_alignment')}
            >
              <option value="auto">Auto (compare strategies)</option>
              <option value="ruled">Ruled lines</option>
              <option value="text_alignment">Text alignment</option>
            </select>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => void workspace.extract(false)}
              disabled={busy || !region}
            >
              {busy && !run ? <Spinner label="Extracting…" /> : <><ScanLine size={12} /> Extract schedule</>}
            </button>
            {run ? (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => void workspace.extract(true)}
                disabled={busy}
                title="Re-run extraction for this region and strategy"
              >
                Re-extract
              </button>
            ) : null}
          </div>
          {region ? (
            <div className="entity-sub">
              Region selected on {sheet.display_name} · [{region.bbox.map((value) => value.toFixed(2)).join(', ')}]
            </div>
          ) : (
            <div className="entity-sub">No region selected. Manual entry is still available below.</div>
          )}
        </div>

        {busy ? <div className="entity-sub">{workspace.busy}</div> : null}
        {workspace.error || localError ? (
          <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
            {localError ?? workspace.error}
          </div>
        ) : null}

        {run ? (
          <>
            <div className="inspector-section" aria-label="Extraction diagnostics">
              <div className="entity-sub">
                {run.cached ? 'Cached result' : 'Fresh result'} · strategy {run.strategy} · {run.detector_version} ·{' '}
                {run.timings_ms.total_ms ? `${run.timings_ms.total_ms.toFixed(0)} ms` : ''}
              </div>
              <div className="entity-sub">
                {run.counts.rows ?? run.records.length} row(s) · {run.counts.explicit_zero_rows ?? 0} explicit zero ·{' '}
                {run.counts.blank_qty_rows ?? 0} blank qty · {run.counts.collisions ?? 0} collision row(s) ·{' '}
                {run.counts.type_only ?? 0} type-only row(s)
              </div>
              <div className="entity-sub">
                pdfplumber: {run.diagnostics.pdfplumber?.available ? 'available (crop tested)' : `unavailable (${run.diagnostics.pdfplumber?.error ?? 'not installed'})`} ·
                OCR: {run.diagnostics.ocr_available ? 'local Tesseract available' : 'unavailable (manual input fallback)'}
              </div>
              {run.strategy_comparison.map((row) => (
                <div key={row.strategy} className="entity-sub">
                  {row.chosen ? '✓ ' : ''}
                  {row.strategy}: {row.ok ? `${row.rows} rows, ${row.columns} cols` : `failed (${row.error ?? 'no table'})`} ·
                  mapped {row.mapped_columns.join('/') || 'none'} · score {row.score}
                </div>
              ))}
              {run.warnings.map((warning) => (
                <div key={warning} className="entity-sub" role="status">
                  {warning}
                </div>
              ))}
              {run.schedule_regions?.length ? (
                <div className="schedule-found" role="group" aria-label="Schedules found in this region">
                  {run.schedule_regions.map((found, index) => {
                    const marks =
                      found.first_mark && found.last_mark && found.first_mark !== found.last_mark
                        ? `${found.first_mark} to ${found.last_mark}`
                        : found.first_mark || `Schedule ${index + 1}`
                    return (
                      <button
                        key={found.region.join(',')}
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void workspace.extract(false, found.region)}
                        disabled={busy}
                        title="Select this schedule on the drawing and extract it on its own"
                      >
                        Extract {marks} ({found.rows} row{found.rows === 1 ? '' : 's'})
                      </button>
                    )
                  })}
                </div>
              ) : null}
              {table?.unsupported_features?.length ? (
                <div className="entity-sub" role="status">
                  Unsupported features flagged: {table.unsupported_features.join(', ')}
                </div>
              ) : null}
              {table?.issues?.length ? (
                <div className="entity-sub">
                  Issues: {table.issues.map((issue) => issue.kind).join(', ')}
                </div>
              ) : null}
              {table?.merged_cells?.length ? (
                <div className="entity-sub">
                  Merged-cell candidates: {table.merged_cells.length} (adjust guides or map columns)
                </div>
              ) : null}
              {table?.repeated_headings?.length ? (
                <div className="entity-sub">Repeated heading rows skipped: {table.repeated_headings.length}</div>
              ) : null}
              {table?.total_rows?.length ? (
                <div className="entity-sub">
                  Total rows ignored: {table.total_rows.map((row) => row.qty).join(', ')} (sum of the quantities
                  above, not an opening)
                </div>
              ) : null}
            </div>

            <div className="inspector-section" aria-label="Row and column guides">
              <div className="inspector-title">Editable guides</div>
              <label className="field">
                <span className="field-label">Row guides (normalised y JSON)</span>
                <textarea
                  className="input"
                  rows={2}
                  value={rowGuidesText}
                  onChange={(event) => setRowGuidesText(event.target.value)}
                  aria-label="Row guides JSON"
                />
              </label>
              <label className="field">
                <span className="field-label">Column guides (normalised x JSON)</span>
                <textarea
                  className="input"
                  rows={2}
                  value={colGuidesText}
                  onChange={(event) => setColGuidesText(event.target.value)}
                  aria-label="Column guides JSON"
                />
              </label>
              <button type="button" className="btn btn-sm" disabled={busy} onClick={applyGuides}>
                Apply guides
              </button>
            </div>

            <div className="inspector-section" aria-label="Column mapping">
              <div className="inspector-title">Manual column mapping</div>
              <div className="entity-sub">
                Columns: {Object.entries(columnLabels).map(([index, label]) => `${index}: ${label || '—'}`).join(' · ') || 'none'}
              </div>
              {MAPPING_FIELDS.map((field) => (
                <label key={field} className="field">
                  <span className="field-label">{field}</span>
                  <select
                    className="input"
                    aria-label={`Column for ${field}`}
                    value={mapping[field] ?? ''}
                    onChange={(event) => setMapping((current) => ({ ...current, [field]: event.target.value }))}
                  >
                    <option value="">not mapped</option>
                    {Array.from({ length: columnCount }).map((_, index) => (
                      <option key={index} value={index}>
                        {index}: {columnLabels[String(index)] || `column ${index + 1}`}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
              <button type="button" className="btn btn-sm" disabled={busy} onClick={applyMapping}>
                Apply mapping
              </button>
            </div>
          </>
        ) : null}

        <div className="inspector-section" aria-label="Schedule records">
          <div className="inspector-title">Schedule rows</div>
          {workspace.records.length === 0 ? (
            <div className="entity-sub">No schedule rows yet. Extract a region or add a manual row.</div>
          ) : (
            workspace.records.map((row) => (
              <div key={row.id} className="benchmark-actions" style={{ alignItems: 'flex-start' }}>
                <button
                  type="button"
                  className={`btn btn-sm${row.id === workspace.selectedRecordId ? ' btn-primary' : ''}`}
                  onClick={() => workspace.selectRecord(row.id)}
                  aria-pressed={row.id === workspace.selectedRecordId}
                >
                  {row.original_mark || row.proposed_mark || 'row'}
                </button>
                <span className="entity-sub">
                  qty {qtyLabel(row)} · {row.schedule_type} · {row.status} · {row.source}
                  {row.mark_collision ? ' · collision' : ''}
                  {row.width_raw ? ` · ${row.width_raw}x${row.height_raw}` : ''}
                  {row.material ? ` · ${row.material}` : ''}
                </span>
              </div>
            ))
          )}
        </div>

        {record ? (
          <div className="inspector-section" aria-label="Selected schedule row">
            <div className="inspector-title">Row {record.original_mark || record.proposed_mark}</div>
            <div className="entity-sub">
              {record.schedule_type} · {record.status} · normalised {record.normalised_mark || '—'}
              {record.mark_collision ? ` · collides with ${record.collision_with.join(', ')}` : ''}
            </div>
            <div className="entity-sub">
              Source: page {record.page_number} · rev {record.sheet_revision || '—'} · table {record.table_index} row{' '}
              {record.row_index} · qty explicit {record.qty_explicit ? 'yes' : 'no (blank/unknown)'}
            </div>
            <div className="entity-sub">
              <button type="button" className="btn btn-sm" onClick={() => onOpenSheet(record.sheet_id)}>
                Sheet {sheet.display_name}
              </button>{' '}
              <button
                type="button"
                className="btn btn-sm"
                disabled={!record.source_highlight.highlight_box}
                onClick={() => {
                  if (record.source_highlight.highlight_box) onFocusBox(sheet.id, record.source_highlight.highlight_box)
                }}
              >
                Highlight source
              </button>
            </div>
            <div className="entity-sub">
              Original text {record.original_text || '—'}
              {MAPPING_FIELDS.map((field) => {
                const box = record.cell_boxes?.[field]
                if (box?.length !== 4) return null
                return (
                  <button type="button" className="btn btn-sm" key={field}
                    onClick={() => onFocusBox(record.sheet_id, box)}>
                    Show {field.replaceAll('_', ' ')} cell
                  </button>
                )
              })}
            </div>
            {record.issues?.length ? (
              <div className="entity-sub" role="status">
                Issues: {record.issues.map((issue) => issue.kind.replaceAll('_', ' ')).join('; ')}
              </div>
            ) : null}
            <label className="field">
              <span className="field-label">Mark / type</span>
              <input className="input" value={markInput} onChange={(event) => setMarkInput(event.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">Explicit quantity (blank = unknown, 0 = explicit zero)</span>
              <input className="input" value={qtyInput} onChange={(event) => setQtyInput(event.target.value)} placeholder="blank or integer" />
            </label>
            <label className="field">
              <span className="field-label">Width</span>
              <input className="input" value={widthInput} onChange={(event) => setWidthInput(event.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">Height</span>
              <input className="input" value={heightInput} onChange={(event) => setHeightInput(event.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">Units</span>
              <input className="input" value={unitsInput} onChange={(event) => setUnitsInput(event.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">Material</span>
              <input className="input" value={materialInput} onChange={(event) => setMaterialInput(event.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">Description</span>
              <input className="input" value={descriptionInput} onChange={(event) => setDescriptionInput(event.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">Floor scope</span>
              <input className="input" value={floorInput} onChange={(event) => setFloorInput(event.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">Schedule type</span>
              <select className="input" value={typeInput} onChange={(event) => setTypeInput(event.target.value)}>
                <option value="type_only">type_only</option>
                <option value="counted">counted</option>
                <option value="unsupported">unsupported</option>
              </select>
            </label>
            <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={saveCorrection}>
              Save correction
            </button>
          </div>
        ) : null}

        <div className="inspector-section" aria-label="Manual schedule entry">
          <div className="inspector-title">Manual input</div>
          <div className="entity-sub">
            Manual crop fallback / image-only rows: enter values directly with sheet page and revision metadata.
          </div>
          <label className="field">
            <span className="field-label">Mark / type</span>
            <input className="input" value={manualMark} onChange={(event) => setManualMark(event.target.value)} placeholder="e.g. D01" />
          </label>
          <label className="field">
            <span className="field-label">Quantity (blank or explicit integer)</span>
            <input className="input" value={manualQty} onChange={(event) => setManualQty(event.target.value)} placeholder="blank or 0/1/2" />
          </label>
          <label className="field">
            <span className="field-label">Width / height / units</span>
            <div style={{ display: 'flex', gap: 4 }}>
              <input className="input" value={manualWidth} onChange={(event) => setManualWidth(event.target.value)} aria-label="Manual width" placeholder="width" />
              <input className="input" value={manualHeight} onChange={(event) => setManualHeight(event.target.value)} aria-label="Manual height" placeholder="height" />
              <input className="input" value={manualUnits} onChange={(event) => setManualUnits(event.target.value)} aria-label="Manual units" placeholder="units" />
            </div>
          </label>
          <label className="field">
            <span className="field-label">Material / floor</span>
            <div style={{ display: 'flex', gap: 4 }}>
              <input className="input" value={manualMaterial} onChange={(event) => setManualMaterial(event.target.value)} aria-label="Manual material" placeholder="material" />
              <input className="input" value={manualFloor} onChange={(event) => setManualFloor(event.target.value)} aria-label="Manual floor" placeholder="floor scope" />
            </div>
          </label>
          <button type="button" className="btn btn-sm" disabled={busy} onClick={addManual}>
            Add manual row
          </button>
        </div>
      </div>
    </aside>
  )
}
