import { useMutation } from '@tanstack/react-query'
import { useState } from 'react'
import {
  AppWindow,
  CheckCircle2,
  ChevronLeft,
  Copy,
  ChevronRight,
  DoorOpen,
  Eye,
  FileSpreadsheet,
  EyeOff,
  Grid3x3,
  Hexagon,
  Layers,
  Maximize2,
  PenLine,
  MousePointer2,
  RotateCw,
  Ruler,
  ScanSearch,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'

import { api } from '../api/client'
import { useInvalidateTakeoff } from '../api/queries'
import type { Sheet, SheetScopePreview, Tool } from '../api/types'
import { formatPercent } from '../lib/coordinates'
import { handled } from '../lib/async'
import { EditableCell, Modal, type ToastKind } from './ui'

export function ViewerToolbar({
  projectId,
  sheet,
  sheets,
  tool,
  onToolChange,
  onSelectSheet,
  zoom,
  onZoomIn,
  onZoomOut,
  onFit,
  activeItemLabel,
  notify,
  gridPanelOpen,
  onToggleGridPanel,
  gridsVisible,
  onToggleGridsVisible,
  gridAxisCount,
  benchmarkPanelOpen,
  onToggleBenchmarkPanel,
  benchmarkCount,
  detectorPanelOpen,
  onToggleDetectorPanel,
  detectorCount,
  similarityPanelOpen,
  onToggleSimilarityPanel,
  similarityCount,
  wallSuggestionsEnabled,
  wallPanelOpen,
  onToggleWallPanel,
  wallCount,
  hostSuggestionsEnabled,
  hostPanelOpen,
  onToggleHostPanel,
  hostCount,
  roomSuggestionsEnabled,
  roomPanelOpen,
  onToggleRoomPanel,
  roomCount,
  scheduleExtractionEnabled,
  schedulePanelOpen,
  onToggleSchedulePanel,
  scheduleCount,
  dimensionsEnabled,
  dimensionPanelOpen,
  onToggleDimensionPanel,
  dimensionCount,
}: {
  projectId: string
  sheet: Sheet
  sheets: Sheet[]
  tool: Tool
  onToolChange: (tool: Tool) => void
  onSelectSheet: (sheetId: string) => void
  zoom: number
  onZoomIn: () => void
  onZoomOut: () => void
  onFit: () => void
  activeItemLabel: string | null
  notify: (message: string, kind?: ToastKind) => void
  gridPanelOpen: boolean
  onToggleGridPanel: () => void
  gridsVisible: boolean
  onToggleGridsVisible: () => void
  gridAxisCount: number
  benchmarkPanelOpen: boolean
  onToggleBenchmarkPanel: () => void
  benchmarkCount: number
  detectorPanelOpen: boolean
  onToggleDetectorPanel: () => void
  detectorCount: number
  similarityPanelOpen: boolean
  onToggleSimilarityPanel: () => void
  similarityCount: number
  wallSuggestionsEnabled: boolean
  wallPanelOpen: boolean
  onToggleWallPanel: () => void
  wallCount: number
  hostSuggestionsEnabled: boolean
  hostPanelOpen: boolean
  onToggleHostPanel: () => void
  hostCount: number
  roomSuggestionsEnabled: boolean
  roomPanelOpen: boolean
  onToggleRoomPanel: () => void
  roomCount: number
  scheduleExtractionEnabled: boolean
  schedulePanelOpen: boolean
  onToggleSchedulePanel: () => void
  scheduleCount: number
  dimensionsEnabled: boolean
  dimensionPanelOpen: boolean
  onToggleDimensionPanel: () => void
  dimensionCount: number
}) {
  const invalidate = useInvalidateTakeoff(projectId)
  const [scopePreview, setScopePreview] = useState<SheetScopePreview | null>(null)
  const [scopeBusy, setScopeBusy] = useState(false)
  const index = sheets.findIndex((row) => row.id === sheet.id)
  const previous = index > 0 ? sheets[index - 1] : null
  const next = index >= 0 && index < sheets.length - 1 ? sheets[index + 1] : null

  const updateSheet = useMutation({
    mutationFn: (patch: Parameters<typeof api.updateSheet>[1]) => api.updateSheet(sheet.id, patch),
    onSuccess: (updated) => invalidate(updated.affected_item_ids),
    onError: (cause) =>
      notify(cause instanceof Error ? cause.message : 'The sheet could not be updated.', 'error'),
  })

  const previewScopeToggle = async () => {
    const proposed = !sheet.counts_toward_quantities
    setScopeBusy(true)
    try {
      setScopePreview(await api.getSheetScopePreview(sheet.id, proposed))
    } catch (cause) {
      notify(cause instanceof Error ? cause.message : 'The scope impact could not be loaded.', 'error')
    } finally {
      setScopeBusy(false)
    }
  }

  const confirmScopeToggle = async () => {
    if (!scopePreview) return
    setScopeBusy(true)
    try {
      await updateSheet.mutateAsync({
        counts_toward_quantities: scopePreview.proposed,
        updated_at: sheet.updated_at,
      })
      notify(
        scopePreview.proposed
          ? `Sheet included in quantities. ${scopePreview.items.length} bill row(s) affected and unverified.`
          : `Sheet excluded from quantities. ${scopePreview.items.length} bill row(s) affected and unverified.`,
        'info',
      )
      setScopePreview(null)
    } catch {
      /* updateSheet reports the error */
    } finally {
      setScopeBusy(false)
    }
  }

  return (
    <>
    <div className="viewer-toolbar">
      <div className="tool-group" aria-label="Sheet navigation">
        <button
          type="button"
          className="tool-btn"
          onClick={() => previous && onSelectSheet(previous.id)}
          disabled={!previous}
          aria-label="Previous sheet"
          title="Previous sheet"
        >
          <ChevronLeft size={14} />
        </button>
        <button
          type="button"
          className="tool-btn"
          onClick={() => next && onSelectSheet(next.id)}
          disabled={!next}
          aria-label="Next sheet"
          title="Next sheet"
        >
          <ChevronRight size={14} />
        </button>
      </div>

      <div className="sheet-field">
        <EditableCell
          value={sheet.sheet_number}
          ariaLabel="Sheet number"
          placeholder="Sheet no."
          className="sheet-input code"
          maxLength={50}
          onCommit={(sheet_number) => handled(updateSheet.mutateAsync({ sheet_number }))}
        />
        <EditableCell
          value={sheet.title}
          ariaLabel="Sheet title"
          placeholder="Sheet title"
          className="sheet-input title"
          maxLength={200}
          onCommit={(title) => handled(updateSheet.mutateAsync({ title }))}
        />
        <EditableCell
          value={sheet.revision}
          ariaLabel="Sheet revision"
          placeholder="Rev"
          className="sheet-input rev"
          maxLength={50}
          onCommit={(revision) => handled(updateSheet.mutateAsync({ revision }))}
        />
        <EditableCell
          value={sheet.floor}
          ariaLabel="Floor or level"
          placeholder="Floor"
          className="sheet-input floor"
          maxLength={100}
          onCommit={(floor) => handled(updateSheet.mutateAsync({ floor }))}
        />
        <button
          type="button"
          className={`tool-btn${sheet.counts_toward_quantities ? '' : ' active'}`}
          onClick={() => void previewScopeToggle()}
          disabled={scopeBusy}
          aria-pressed={!sheet.counts_toward_quantities}
          aria-label={
            sheet.counts_toward_quantities
              ? 'Sheet counts toward quantities; exclude it'
              : 'Sheet excluded from quantities; include it'
          }
          title={
            sheet.counts_toward_quantities
              ? 'This sheet counts toward quantities. Click to exclude it (preview affected rows first).'
              : 'Excluded from quantities: occurrences stay as evidence but do not count. Click to include.'
          }
        >
          {sheet.counts_toward_quantities ? 'Counts in quantities' : 'Excluded from quantities'}
        </button>
      </div>

      <div className="topbar-sep" style={{ background: 'var(--line)', height: 22 }} />

      <div className="tool-group" aria-label="Annotation tools">
        <button
          type="button"
          className={`tool-btn${tool === 'select' ? ' active' : ''}`}
          onClick={() => onToolChange('select')}
          aria-pressed={tool === 'select'}
          title="Select and move markers (V)"
        >
          <MousePointer2 size={13} /> Select
        </button>
        <button
          type="button"
          className={`tool-btn${tool === 'door' ? ' active' : ''}`}
          onClick={() => onToolChange(tool === 'door' ? 'select' : 'door')}
          aria-pressed={tool === 'door'}
          title={`Mark a door${activeItemLabel ? ` linked to ${activeItemLabel}` : ''} (D)`}
        >
          <DoorOpen size={13} /> Door
        </button>
        <button
          type="button"
          className={`tool-btn${tool === 'window' ? ' active' : ''}`}
          onClick={() => onToolChange(tool === 'window' ? 'select' : 'window')}
          aria-pressed={tool === 'window'}
          title={`Mark a window${activeItemLabel ? ` linked to ${activeItemLabel}` : ''} (W)`}
        >
          <AppWindow size={13} /> Window
        </button>
        <button
          type="button"
          className={`tool-btn${tool === 'wall' ? ' active' : ''}`}
          onClick={() => onToolChange(tool === 'wall' ? 'select' : 'wall')}
          aria-pressed={tool === 'wall'}
          title={`Trace a wall polyline${activeItemLabel ? ` linked to ${activeItemLabel}` : ''} (L)`}
        >
          <PenLine size={13} /> Wall
        </button>
        <button
          type="button"
          className={`tool-btn${tool === 'area' ? ' active' : ''}`}
          onClick={() => onToolChange(tool === 'area' ? 'select' : 'area')}
          aria-pressed={tool === 'area'}
          title={`Trace an area polygon${activeItemLabel ? ` linked to ${activeItemLabel}` : ''} (P)`}
        >
          <Hexagon size={13} /> Area
        </button>
      </div>

      <div className="tool-group" aria-label="Grids">
        <button
          type="button"
          className={`tool-btn${gridPanelOpen ? ' active' : ''}`}
          onClick={onToggleGridPanel}
          aria-pressed={gridPanelOpen}
          title="Review and edit architectural grids"
        >
          <Grid3x3 size={13} /> Grids{gridAxisCount ? ` ${gridAxisCount}` : ''}
        </button>
        <button
          type="button"
          className="tool-btn"
          onClick={onToggleGridsVisible}
          aria-pressed={gridsVisible}
          aria-label={gridsVisible ? 'Hide grids' : 'Show grids'}
          title={`${gridsVisible ? 'Hide' : 'Show'} grids (G)`}
        >
          {gridsVisible ? <Eye size={13} /> : <EyeOff size={13} />}
        </button>
      </div>

      <div className="tool-group" aria-label="Benchmark annotations">
        <button
          type="button"
          className={`tool-btn${benchmarkPanelOpen ? ' active' : ''}`}
          onClick={onToggleBenchmarkPanel}
          aria-pressed={benchmarkPanelOpen}
          title="Create and review benchmark ground-truth annotations"
        >
          <CheckCircle2 size={13} /> Benchmark{benchmarkCount ? ` ${benchmarkCount}` : ''}
        </button>
        <button
          type="button"
          className={`tool-btn${detectorPanelOpen ? ' active' : ''}`}
          onClick={onToggleDetectorPanel}
          aria-pressed={detectorPanelOpen}
          title="Run detectors and inspect candidates, false positives and missed detections"
        >
          <ScanSearch size={13} /> Detectors{detectorCount ? ` ${detectorCount}` : ''}
        </button>
      </div>

      <div className="tool-group" aria-label="Find similar">
        <button
          type="button"
          className={`tool-btn${similarityPanelOpen ? ' active' : ''}`}
          onClick={onToggleSimilarityPanel}
          aria-pressed={similarityPanelOpen}
          title="Select one symbol and find its other occurrences across the drawings"
        >
          <Copy size={13} /> Find similar{similarityCount ? ` ${similarityCount}` : ''}
        </button>
      </div>

      {wallSuggestionsEnabled ? (
        <div className="tool-group" aria-label="Wall suggestions">
          <button
            type="button"
            className={`tool-btn${wallPanelOpen ? ' active' : ''}`}
            onClick={onToggleWallPanel}
            aria-pressed={wallPanelOpen}
            title="Suggest architectural walls from the PDF's vector line work"
          >
            <Ruler size={13} /> Walls{wallCount ? ` ${wallCount}` : ''}
          </button>
        </div>
      ) : null}

      {hostSuggestionsEnabled ? (
        <div className="tool-group" aria-label="Opening host suggestions">
          <button
            type="button"
            className={`tool-btn${hostPanelOpen ? ' active' : ''}`}
            onClick={onToggleHostPanel}
            aria-pressed={hostPanelOpen}
            title="Suggest opening hosts from confirmed wall runs"
          >
            <DoorOpen size={13} /> Hosts{hostCount ? ` ${hostCount}` : ''}
          </button>
        </div>
      ) : null}

      {roomSuggestionsEnabled ? (
        <div className="tool-group" aria-label="Room proposals">
          <button
            type="button"
            className={`tool-btn${roomPanelOpen ? ' active' : ''}`}
            onClick={onToggleRoomPanel}
            aria-pressed={roomPanelOpen}
            title="Recover editable room proposals from confirmed wall geometry"
          >
            <Layers size={13} /> Rooms{roomCount ? ` ${roomCount}` : ''}
          </button>
        </div>
      ) : null}

      {dimensionsEnabled ? (
        <div className="tool-group" aria-label="Dimensions and measurement">
          <button
            type="button"
            className={`tool-btn${dimensionPanelOpen ? ' active' : ''}`}
            onClick={onToggleDimensionPanel}
            aria-pressed={dimensionPanelOpen}
            title="Printed dimensions, calibration and drawing measurements"
          >
            <Ruler size={13} /> Dimensions{dimensionCount ? ` ${dimensionCount}` : ''}
          </button>
        </div>
      ) : null}

      {scheduleExtractionEnabled ? (
        <div className="tool-group" aria-label="Schedule extraction">
          <button
            type="button"
            className={`tool-btn${schedulePanelOpen ? ' active' : ''}`}
            onClick={onToggleSchedulePanel}
            aria-pressed={schedulePanelOpen}
            title="Extract a door/window schedule region"
          >
            <FileSpreadsheet size={13} /> Schedules{scheduleCount ? ` ${scheduleCount}` : ''}
          </button>
        </div>
      ) : null}

      <span style={{ flex: 1 }} />

      <div className="tool-group" aria-label="Rotation">
        <button
          type="button"
          className="tool-btn"
          onClick={() => updateSheet.mutate({ rotation: (sheet.rotation + 90) % 360 })}
          title="Rotate sheet 90°"
          aria-label="Rotate sheet 90 degrees"
        >
          <RotateCw size={13} /> {sheet.rotation}°
        </button>
      </div>

      <div className="tool-group" aria-label="Zoom">
        <button type="button" className="tool-btn" onClick={onZoomOut} aria-label="Zoom out" title="Zoom out">
          <ZoomOut size={13} />
        </button>
        <span className="zoom-readout" aria-live="polite">
          {formatPercent(zoom)}
        </span>
        <button type="button" className="tool-btn" onClick={onZoomIn} aria-label="Zoom in" title="Zoom in">
          <ZoomIn size={13} />
        </button>
        <button type="button" className="tool-btn" onClick={onFit} aria-label="Fit drawing to screen" title="Fit to screen (0)">
          <Maximize2 size={13} /> Fit
        </button>
      </div>

      <span className="toolbar-label" style={{ marginLeft: 4 }}>
        {index + 1}/{sheets.length}
      </span>
    </div>
    {scopePreview ? (
      <Modal
        title={scopePreview.proposed ? 'Include sheet in quantities?' : 'Exclude sheet from quantities?'}
        description={`${scopePreview.sheet_label}: occurrences stay linked as evidence, but excluded sheets never count toward bill quantities. Affected rows are unverified and must be re-approved.`}
        onClose={() => setScopePreview(null)}
        labelledBy="sheet-scope-title"
      >
        {scopePreview.items.length ? (
          <table className="similarity-impact">
            <caption>Affected bill rows (server Decimal values)</caption>
            <thead>
              <tr>
                <th scope="col">Bill row</th>
                <th scope="col">Quantity</th>
                <th scope="col">Amount change</th>
              </tr>
            </thead>
            <tbody>
              {scopePreview.items.map((row) => (
                <tr key={row.item_id}>
                  <td>
                    <strong>{row.code || '—'}</strong> {row.description}
                    {row.overridden ? (
                      <div className="entity-sub">
                        Manual override in place; row will be flagged for review.
                      </div>
                    ) : null}
                    {row.will_invalidate_verification ? (
                      <div className="entity-sub">Clears this row’s approval.</div>
                    ) : null}
                  </td>
                  <td>
                    {row.effective_before} → {row.effective_after}{' '}
                    <span className="entity-sub">
                      ({row.linked_before} → {row.linked_after} linked)
                    </span>
                  </td>
                  <td>{row.amount_delta ?? 'no rate'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="entity-sub">No bill rows are linked to this sheet.</p>
        )}
        <div className="modal-actions" style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
          <button type="button" className="btn btn-sm" onClick={() => setScopePreview(null)}>
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={() => void confirmScopeToggle()}
            disabled={scopeBusy}
          >
            {scopePreview.proposed ? 'Include sheet' : 'Exclude sheet'}
          </button>
        </div>
      </Modal>
    ) : null}
    </>
  )
}
