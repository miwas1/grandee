import { useMutation } from '@tanstack/react-query'
import {
  AppWindow,
  CheckCircle2,
  ChevronLeft,
  Copy,
  ChevronRight,
  DoorOpen,
  Eye,
  EyeOff,
  Grid3x3,
  Hexagon,
  Maximize2,
  PenLine,
  MousePointer2,
  RotateCw,
  ScanSearch,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'

import { api } from '../api/client'
import { useInvalidateWorkspace } from '../api/queries'
import type { Sheet, Tool } from '../api/types'
import { formatPercent } from '../lib/coordinates'
import { handled } from '../lib/async'
import { EditableCell, type ToastKind } from './ui'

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
}) {
  const invalidate = useInvalidateWorkspace(projectId)
  const index = sheets.findIndex((row) => row.id === sheet.id)
  const previous = index > 0 ? sheets[index - 1] : null
  const next = index >= 0 && index < sheets.length - 1 ? sheets[index + 1] : null

  const updateSheet = useMutation({
    mutationFn: (patch: Parameters<typeof api.updateSheet>[1]) => api.updateSheet(sheet.id, patch),
    onSuccess: invalidate,
    onError: (cause) =>
      notify(cause instanceof Error ? cause.message : 'The sheet could not be updated.', 'error'),
  })

  return (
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
  )
}
