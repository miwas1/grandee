import type { NormPoint, ScheduleRecordPayload, ScheduleTablePayload } from '../api/types'
import type { Point } from '../lib/coordinates'

export interface ScheduleLayerProps {
  tool: 'none' | 'region'
  regionBox: number[] | null
  table: ScheduleTablePayload | null
  records: ScheduleRecordPayload[]
  selectedRecordId: string | null
  onSelectRecord: (recordId: string) => void
  onDrawRegion: (bbox: number[]) => void
  onCancelRegion: () => void
}

export interface ScheduleDraft {
  start: NormPoint
  end: NormPoint
}

function boxRect(box: number[] | null | undefined, toScreen: (point: Point) => Point | null) {
  if (!box || box.length !== 4) return null
  const a = toScreen({ x: box[0], y: box[1] })
  const b = toScreen({ x: box[2], y: box[3] })
  if (!a || !b) return null
  return {
    x: Math.min(a.x, b.x),
    y: Math.min(a.y, b.y),
    width: Math.abs(b.x - a.x),
    height: Math.abs(b.y - a.y),
  }
}

export function ScheduleOverlay({
  layer,
  draft,
  toScreen,
}: {
  layer: ScheduleLayerProps
  draft: ScheduleDraft | null
  toScreen: (point: Point) => Point | null
}) {
  const region = boxRect(layer.regionBox, toScreen)
  const draftRect = draft
    ? boxRect(
        [
          Math.min(draft.start[0], draft.end[0]),
          Math.min(draft.start[1], draft.end[1]),
          Math.max(draft.start[0], draft.end[0]),
          Math.max(draft.start[1], draft.end[1]),
        ],
        toScreen,
      )
    : null
  const table = layer.table
  const tableRect = table ? boxRect(table.box, toScreen) : null
  const selected = layer.records.find((row) => row.id === layer.selectedRecordId) ?? null
  const selectedCells = selected ? Object.values(selected.cell_boxes ?? {}) : []
  return (
    <g className="schedule-overlay-layer">
      {region ? (
        <rect
          x={region.x}
          y={region.y}
          width={region.width}
          height={region.height}
          fill="rgba(29, 78, 216, 0.04)"
          stroke="#1d4ed8"
          strokeWidth={1.2}
          strokeDasharray="5 4"
          pointerEvents="none"
        />
      ) : null}
      {draftRect ? (
        <rect
          x={draftRect.x}
          y={draftRect.y}
          width={draftRect.width}
          height={draftRect.height}
          fill="rgba(29, 78, 216, 0.08)"
          stroke="#1d4ed8"
          strokeWidth={1.2}
          strokeDasharray="5 4"
          pointerEvents="none"
        />
      ) : null}
      {tableRect ? (
        <g className="schedule-table">
          <rect
            x={tableRect.x}
            y={tableRect.y}
            width={tableRect.width}
            height={tableRect.height}
            fill="none"
            stroke="#0f766e"
            strokeWidth={1.4}
            pointerEvents="none"
          />
          {(table?.row_guides ?? []).map((guide, index) => {
            const point = toScreen({ x: table!.box[0], y: guide })
            const end = toScreen({ x: table!.box[2], y: guide })
            if (!point || !end) return null
            return (
              <line
                key={`row-guide-${index}`}
                x1={point.x}
                y1={point.y}
                x2={end.x}
                y2={end.y}
                stroke="#7c3aed"
                strokeWidth={0.9}
                strokeDasharray="4 3"
                pointerEvents="none"
              />
            )
          })}
          {(table?.column_guides ?? []).map((guide, index) => {
            const point = toScreen({ x: guide, y: table!.box[1] })
            const end = toScreen({ x: guide, y: table!.box[3] })
            if (!point || !end) return null
            return (
              <line
                key={`col-guide-${index}`}
                x1={point.x}
                y1={point.y}
                x2={end.x}
                y2={end.y}
                stroke="#7c3aed"
                strokeWidth={0.9}
                strokeDasharray="4 3"
                pointerEvents="none"
              />
            )
          })}
        </g>
      ) : null}
      {layer.records.map((record) => {
        const rect = boxRect(record.row_box, toScreen)
        if (!rect) return null
        const isSelected = record.id === layer.selectedRecordId
        return (
          <g key={record.id} className={`schedule-row-box${isSelected ? ' selected' : ''}`}>
            <title>
              {`${record.original_mark || record.proposed_mark || 'row'} · qty ${record.qty === null ? 'blank' : record.qty}${record.mark_collision ? ' · mark collision' : ''}`}
            </title>
            <rect
              x={rect.x}
              y={rect.y}
              width={rect.width}
              height={rect.height}
              fill={isSelected ? 'rgba(29, 78, 216, 0.16)' : 'transparent'}
              stroke={isSelected ? '#1d4ed8' : 'transparent'}
              strokeWidth={isSelected ? 2.2 : 0.8}
              pointerEvents="none"
            />
            <rect
              className="schedule-row-hit"
              x={rect.x}
              y={rect.y}
              width={rect.width}
              height={rect.height}
              fill="transparent"
              style={{ cursor: 'pointer', pointerEvents: 'all' }}
              onPointerDown={(event) => {
                event.stopPropagation()
                layer.onSelectRecord(record.id)
              }}
            />
          </g>
        )
      })}
      {selected
        ? selectedCells.map((box, index) => {
            const rect = boxRect(box, toScreen)
            if (!rect) return null
            return (
              <rect
                key={`selected-cell-${index}`}
                className="schedule-selected-cell"
                x={rect.x}
                y={rect.y}
                width={rect.width}
                height={rect.height}
                fill="rgba(245, 158, 11, 0.18)"
                stroke="#b45309"
                strokeWidth={1.1}
                pointerEvents="none"
              />
            )
          })
        : null}
    </g>
  )
}
