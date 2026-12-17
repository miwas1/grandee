import type {
  NormPoint,
  RoomExteriorSpace,
  RoomProposal,
  RoomRepairIssue,
  RoomTemporaryClosure,
} from '../api/types'
import type { Point } from '../lib/coordinates'

export interface RoomProposalLayerProps {
  tool: 'none' | 'region'
  regionBox: number[] | null
  rooms: RoomProposal[]
  exteriorSpaces: RoomExteriorSpace[]
  repairIssues: RoomRepairIssue[]
  temporaryClosures: RoomTemporaryClosure[]
  selectedRoomId: string | null
  selectedIssueId: string | null
  onSelectRoom: (roomId: string) => void
  onSelectIssue: (issueId: string) => void
  onDrawRegion: (bbox: number[]) => void
  onCancelRegion: () => void
}

export interface RoomProposalDraft {
  start: NormPoint
  end: NormPoint
}

function screenPoints(points: NormPoint[], toScreen: (point: Point) => Point | null): Point[] {
  return points
    .map(([x, y]) => toScreen({ x, y }))
    .filter((point): point is Point => point !== null)
}

function ringPath(points: Point[]): string {
  if (!points.length) return ''
  return `M ${points.map((p) => `${p.x.toFixed(2)},${p.y.toFixed(2)}`).join(' L ')} Z`
}

function polygonPath(rings: NormPoint[][], toScreen: (point: Point) => Point | null): string {
  return rings
    .map((ring) => ringPath(screenPoints(ring, toScreen)))
    .filter(Boolean)
    .join(' ')
}

function boxRect(box: number[], toScreen: (point: Point) => Point | null) {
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

export function RoomProposalOverlay({
  layer,
  draft,
  toScreen,
}: {
  layer: RoomProposalLayerProps
  draft: RoomProposalDraft | null
  toScreen: (point: Point) => Point | null
}) {
  const region = boxRect(layer.regionBox ?? [], toScreen)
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
  return (
    <g className="room-proposal-layer">
      {region ? (
        <rect
          x={region.x}
          y={region.y}
          width={region.width}
          height={region.height}
          fill="rgba(29, 78, 216, 0.05)"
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
      {layer.exteriorSpaces.map((space) => {
        const path = polygonPath([space.polygon, ...space.holes], toScreen)
        if (!path) return null
        return (
          <g key={space.exterior_id} className="room-exterior-space">
            <title>Exterior space (not a room)</title>
            <path
              d={path}
              fillRule="evenodd"
              fill="rgba(107, 114, 128, 0.10)"
              stroke="#6b7280"
              strokeWidth={1}
              strokeDasharray="4 4"
              pointerEvents="none"
            />
          </g>
        )
      })}
      {layer.rooms.map((room) => {
        const selected = room.room_id === layer.selectedRoomId
        const confirmed = room.review_status === 'confirmed'
        const path = polygonPath([room.polygon, ...room.holes], toScreen)
        if (!path) return null
        const fill = selected
          ? 'rgba(29, 78, 216, 0.18)'
          : confirmed
            ? 'rgba(15, 118, 110, 0.14)'
            : 'rgba(37, 99, 235, 0.08)'
        const stroke = selected ? '#1d4ed8' : confirmed ? '#0f766e' : '#2563eb'
        const centroid = toScreen({ x: room.centroid[0], y: room.centroid[1] })
        return (
          <g key={room.room_id} className={`room-polygon${selected ? ' selected' : ''}`}>
            <title>
              {`${room.name || room.room_id} · ${room.review_status.replaceAll('_', ' ')} · ${room.area_preview_pt2.toFixed(0)} pt² preview${room.has_holes ? ' · has holes' : ''}`}
            </title>
            <path
              d={path}
              fillRule="evenodd"
              fill={fill}
              stroke={stroke}
              strokeWidth={selected ? 2.4 : 1.4}
              pointerEvents="none"
            />
            <path
              className="room-polygon-hit"
              d={path}
              fillRule="evenodd"
              fill="transparent"
              style={{ cursor: 'pointer', pointerEvents: 'visiblePainted' }}
              onPointerDown={(event) => {
                event.stopPropagation()
                layer.onSelectRoom(room.room_id)
              }}
            />
            {centroid ? (
              <text x={centroid.x} y={centroid.y} fontSize={10} fill={stroke} textAnchor="middle" pointerEvents="none">
                {room.name || room.room_id.slice(-5)}
              </text>
            ) : null}
          </g>
        )
      })}
      {layer.temporaryClosures.map((closure, index) => {
        const pts = screenPoints(closure.points, toScreen)
        if (pts.length < 2) return null
        return (
          <g key={`${closure.opening_occurrence_id ?? 'closure'}-${index}`} className="room-temporary-closure">
            <title>
              {`Temporary opening closure (non-billable)${closure.opening_reference ? ` · ${closure.opening_reference}` : ''}`}
            </title>
            <polyline
              points={pts.map((p) => `${p.x},${p.y}`).join(' ')}
              fill="none"
              stroke="#7c3aed"
              strokeWidth={2.2}
              strokeDasharray="3 3"
              pointerEvents="none"
            />
          </g>
        )
      })}
      {layer.repairIssues.map((issue) => {
        if (!issue.repair_location) return null
        const point = toScreen({ x: issue.repair_location[0], y: issue.repair_location[1] })
        if (!point) return null
        const selected = issue.issue_id === layer.selectedIssueId
        return (
          <g key={issue.issue_id} className={`room-repair-issue${selected ? ' selected' : ''}`}>
            <title>{`${issue.kind.replaceAll('_', ' ')}: ${issue.message}`}</title>
            <circle
              cx={point.x}
              cy={point.y}
              r={selected ? 7 : 5}
              fill="rgba(185, 28, 28, 0.16)"
              stroke="#b91c1c"
              strokeWidth={selected ? 2.4 : 1.5}
              style={{ cursor: 'pointer', pointerEvents: 'all' }}
              onPointerDown={(event) => {
                event.stopPropagation()
                layer.onSelectIssue(issue.issue_id)
              }}
            />
            <line
              x1={point.x - 4}
              y1={point.y - 4}
              x2={point.x + 4}
              y2={point.y + 4}
              stroke="#b91c1c"
              strokeWidth={1.5}
              pointerEvents="none"
            />
            <line
              x1={point.x - 4}
              y1={point.y + 4}
              x2={point.x + 4}
              y2={point.y - 4}
              stroke="#b91c1c"
              strokeWidth={1.5}
              pointerEvents="none"
            />
          </g>
        )
      })}
    </g>
  )
}
