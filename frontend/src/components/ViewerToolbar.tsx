import { useMutation } from '@tanstack/react-query'
import {
  AppWindow,
  ChevronLeft,
  ChevronRight,
  DoorOpen,
  Maximize2,
  MousePointer2,
  RotateCw,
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
