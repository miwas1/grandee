import { useEffect, useState } from 'react'
import { Check, Layers, ScanLine, Undo2, X } from 'lucide-react'

import type { RoomProposal, Sheet } from '../api/types'
import type { RoomWorkspace } from '../hooks/useRoomWorkspace'
import { Spinner } from './ui'
import { RoomDeriveSection } from './RoomDeriveSection'

function roomLabel(room: RoomProposal): string {
  if (room.name) return room.name
  if (room.name_status === 'multiple') return 'Multiple labels'
  if (room.name_status === 'absent') return 'Unnamed'
  return room.room_id.slice(-6)
}

function polygonFocusBox(points: [number, number][]): number[] | null {
  if (!points.length) return null
  const xs = points.map((p) => p[0])
  const ys = points.map((p) => p[1])
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]
}

export function RoomProposalPanel({
  workspace,
  sheet,
  onOpenSheet,
  onFocusBox,
}: {
  workspace: RoomWorkspace
  sheet: Sheet
  onOpenSheet: (sheetId: string) => void
  onFocusBox: (sheetId: string, box: number[]) => void
}) {
  const [boundaryText, setBoundaryText] = useState('')
  const [nameInput, setNameInput] = useState('')
  const [splitAxis, setSplitAxis] = useState<'x' | 'y'>('x')
  const [splitFraction, setSplitFraction] = useState('0.5')
  const [mergeTarget, setMergeTarget] = useState('')
  const [approveNote, setApproveNote] = useState('')
  const [localError, setLocalError] = useState<string | null>(null)

  const room = workspace.selectedRoom
  const run = workspace.run
  const busy = Boolean(workspace.busy)

  useEffect(() => {
    if (!room) {
      setBoundaryText('')
      setNameInput('')
      setMergeTarget('')
      return
    }
    setBoundaryText(JSON.stringify(room.polygon))
    setNameInput(room.name || '')
    setMergeTarget('')
    setLocalError(null)
  }, [room?.room_id, room?.evidence_version, room?.name])

  if (!workspace.enabled) return null
  const region = workspace.region?.sheet_id === sheet.id ? workspace.region : null
  const mergeOptions = workspace.rooms.filter((row) => row.room_id !== room?.room_id)

  const applyBoundary = () => {
    if (!room) return
    try {
      const parsed = JSON.parse(boundaryText)
      if (!Array.isArray(parsed)) throw new Error('Boundary must be a JSON array of [x, y] points.')
      setLocalError(null)
      void workspace.correct(room.room_id, parsed)
    } catch (cause) {
      setLocalError(cause instanceof Error ? cause.message : 'Boundary JSON is invalid.')
    }
  }

  return (
    <aside className="inspector room-panel" aria-label="Room proposals">
      <div className="inspector-head">
        <span className="inspector-title">
          <Layers size={12} style={{ display: 'inline', verticalAlign: -2, marginRight: 4 }} />
          Rooms
        </span>
        <span style={{ flex: 1 }} />
        {run?.undo_available ? (
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => void workspace.undo()}
            disabled={busy}
            title="Undo the last room edit or review"
          >
            <Undo2 size={12} /> Undo
          </button>
        ) : null}
        <button
          type="button"
          className="btn btn-ghost btn-icon btn-sm"
          onClick={() => workspace.setPanelOpen(false)}
          aria-label="Close room proposals panel"
          title="Close room proposals panel"
        >
          <X size={13} />
        </button>
      </div>
      <div className="inspector-scroll">
        <div className="inspector-section">
          <p className="grid-note">
            Recover editable room proposals from confirmed wall centrelines. Endpoints snap only within local
            tolerances and eligible opening gaps are closed with temporary non-billable closures. Centreline
            polygons are a topology preview; physical floor areas need verified boundaries and measurements later.
          </p>
          <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
            <button
              type="button"
              className={`btn btn-sm${workspace.tool === 'region' ? ' btn-primary' : ''}`}
              onClick={workspace.startRegion}
              aria-pressed={workspace.tool === 'region'}
            >
              {workspace.tool === 'region' ? 'Drag a region on the drawing…' : 'Select plan region'}
            </button>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => void workspace.suggest(false)}
              disabled={busy || !region}
            >
              {busy && !run ? <Spinner label="Recovering…" /> : <><ScanLine size={12} /> Recover rooms</>}
            </button>
            {run ? (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => void workspace.suggest(true)}
                disabled={busy}
                title="Recompute from current confirmed walls; approved prior versions are preserved"
              >
                Reanalyse
              </button>
            ) : null}
          </div>
          {region ? (
            <div className="entity-sub">
              Region selected on {sheet.display_name} · [{region.bbox.map((value) => value.toFixed(2)).join(', ')}]
            </div>
          ) : (
            <div className="entity-sub">No region selected. Drag a rectangle over the plan.</div>
          )}
        </div>

        {busy ? <div className="entity-sub">{workspace.busy}</div> : null}
        {workspace.error ? (
          <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
            {workspace.error}
          </div>
        ) : null}

        {run ? (
          <>
            <div className="inspector-section">
              <div className="entity-sub">
                {run.cached ? 'Cached result' : 'Fresh result'} · {run.detector_version} ·{' '}
                {run.timings_ms.total_ms ? `${run.timings_ms.total_ms.toFixed(0)} ms` : ''}
                {run.rebuilt ? ' · rebuilt after wall geometry change' : ''}
              </div>
              <div className="entity-sub">
                {run.counts.rooms ?? run.rooms.length} room preview(s) · {run.counts.confirmed_rooms ?? 0} confirmed ·{' '}
                {run.counts.exterior_spaces ?? run.exterior_spaces.length} exterior ·{' '}
                {run.counts.closures ?? run.temporary_closures.length} temporary closure(s) ·{' '}
                {run.counts.repair_issues ?? run.repair_issues.length} repair issue(s) ·{' '}
                {run.counts.snapped_endpoints ?? run.snap_evidence.length} snap(s)
              </div>
              {run.warnings.map((warning) => (
                <div key={warning} className="entity-sub" role="status">
                  {warning}
                </div>
              ))}
              {run.temporary_closures.length ? (
                <div className="entity-sub">
                  Temporary closures (non-billable):{' '}
                  {run.temporary_closures
                    .map((row) => `${row.opening_reference || 'opening'} (${row.gap_length_pt.toFixed(0)} pt)`)
                    .join(', ')}
                </div>
              ) : null}
            </div>

            {run.repair_issues.length ? (
              <div className="inspector-section" aria-label="Repair issues">
                <div className="inspector-title">Repair locations</div>
                {run.repair_issues.map((issue) => (
                  <div key={issue.issue_id} className="benchmark-actions" style={{ alignItems: 'flex-start' }}>
                    <button
                      type="button"
                      className={`btn btn-sm${issue.issue_id === workspace.selectedIssueId ? ' btn-primary' : ''}`}
                      onClick={() => {
                        workspace.selectIssue(issue.issue_id)
                        if (issue.focus_box) onFocusBox(sheet.id, issue.focus_box)
                      }}
                    >
                      Locate
                    </button>
                    <span className="entity-sub">
                      {issue.kind.replaceAll('_', ' ')} · {issue.message}
                    </span>
                  </div>
                ))}
              </div>
            ) : null}

            {run.rooms.length === 0 ? (
              <div className="inspector-section">
                <div className="empty-note">No enclosed rooms were recovered. Repair the listed issues or trace walls manually.</div>
              </div>
            ) : (
              <div className="inspector-section" aria-label="Rooms">
                {run.rooms.map((row) => (
                  <div key={row.room_id} className="benchmark-actions" style={{ alignItems: 'flex-start' }}>
                    <button
                      type="button"
                      className={`btn btn-sm${row.room_id === workspace.selectedRoomId ? ' btn-primary' : ''}`}
                      onClick={() => workspace.selectRoom(row.room_id)}
                      aria-pressed={row.room_id === workspace.selectedRoomId}
                    >
                      {roomLabel(row)}
                    </button>
                    <span className="entity-sub">
                      {row.review_status.replaceAll('_', ' ')} · {row.area_preview_pt2.toFixed(0)} pt² preview
                      {row.name_status === 'multiple' ? ' · multiple labels' : ''}
                      {row.name_status === 'absent' ? ' · no label' : ''}
                      {row.has_holes ? ' · holes' : ''}
                      {row.touches_exterior ? ' · touches exterior' : ''}
                    </span>
                  </div>
                ))}
              </div>
            )}

            {room ? (
              <>
                {room.review_status === 'confirmed' ? (
                  <RoomDeriveSection key={room.room_id} sheetId={sheet.id} roomKey={room.room_id} roomName={room.name || ''} />
                ) : null}
                <div className="inspector-section" aria-label="Selected room">
                  <div className="inspector-title">Room {roomLabel(room)}</div>
                  <div className="entity-sub">
                    {room.review_status.replaceAll('_', ' ')} · {room.area_preview_pt2.toFixed(1)} pt² topology preview
                    (not physical m²) · {room.has_holes ? `${room.holes.length} hole(s)` : 'no holes'} ·{' '}
                    {room.touches_exterior ? 'touches exterior' : 'enclosed interior'} · {room.manual_edits} manual edit(s)
                  </div>
                  <div className="entity-sub">
                    <button type="button" className="btn btn-sm" onClick={() => onOpenSheet(sheet.id)}>
                      Sheet {sheet.display_name}
                    </button>{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => {
                        const box = polygonFocusBox(room.polygon)
                        if (box) onFocusBox(sheet.id, box)
                      }}
                    >
                      Locate room
                    </button>
                  </div>
                  <div className="entity-sub">
                    Name status: {room.name_status}
                    {room.name_status === 'multiple'
                      ? ` · candidates: ${room.label_candidates.map((row) => row.text).join(' / ')}`
                      : ''}
                    {room.name_status === 'absent' ? ' · no contained room label found' : ''}
                  </div>
                  <label className="field">
                    <span className="field-label">Room name</span>
                    <input
                      className="input"
                      value={nameInput}
                      onChange={(event) => setNameInput(event.target.value)}
                      placeholder="Type a room name"
                    />
                  </label>
                  <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={busy || !nameInput.trim()}
                      onClick={() => void workspace.rename(room.room_id, nameInput)}
                    >
                      Rename
                    </button>
                    {room.review_status !== 'confirmed' ? (
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        disabled={busy}
                        onClick={() => void workspace.review(room.room_id, 'confirmed')}
                      >
                        <Check size={12} /> Confirm room
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={busy}
                        onClick={() => void workspace.review(room.room_id, 'pending_review')}
                      >
                        Return to review
                      </button>
                    )}
                  </div>
                </div>

                <div className="inspector-section" aria-label="Room to wall-face adjacency">
                  <div className="inspector-title">Wall-face adjacency</div>
                  {room.wall_face_adjacency.length === 0 ? (
                    <div className="entity-sub">No adjacent wall faces within tolerance.</div>
                  ) : (
                    room.wall_face_adjacency.map((row, index) => (
                      <div key={`${row.wall_run_id}-${row.face_id}-${index}`} className="benchmark-actions" style={{ alignItems: 'flex-start' }}>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => {
                            const box = polygonFocusBox(row.wall_points)
                            if (box) onFocusBox(sheet.id, box)
                          }}
                        >
                          {row.face_label}
                        </button>
                        <span className="entity-sub">
                          {row.wall_reference} · {row.side} face · shared {row.shared_length_pt.toFixed(1)} pt ·{' '}
                          {row.distance_pt.toFixed(1)} pt away
                          {row.grid_reference ? ` · ${row.grid_reference}` : ''}
                          {row.face_offset_pending_scale ? ' · face offset pending confirmed length' : ''}
                        </span>
                      </div>
                    ))
                  )}
                </div>

                <div className="inspector-section" aria-label="Room boundary editing">
                  <div className="inspector-title">Manual boundary correction</div>
                  <label className="field">
                    <span className="field-label">Boundary points (normalised JSON [x, y])</span>
                    <textarea
                      className="input"
                      rows={4}
                      value={boundaryText}
                      onChange={(event) => setBoundaryText(event.target.value)}
                      aria-label="Room boundary JSON"
                    />
                  </label>
                  {localError ? (
                    <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
                      {localError}
                    </div>
                  ) : null}
                  <button type="button" className="btn btn-sm" disabled={busy} onClick={applyBoundary}>
                    Apply boundary
                  </button>
                </div>

                <div className="inspector-section" aria-label="Split and merge rooms">
                  <div className="inspector-title">Split / merge</div>
                  <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                    <select
                      className="input"
                      aria-label="Split axis"
                      value={splitAxis}
                      onChange={(event) => setSplitAxis(event.target.value as 'x' | 'y')}
                    >
                      <option value="x">Split vertically (x)</option>
                      <option value="y">Split horizontally (y)</option>
                    </select>
                    <input
                      className="input"
                      style={{ width: 70 }}
                      aria-label="Split fraction"
                      value={splitFraction}
                      onChange={(event) => setSplitFraction(event.target.value)}
                    />
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={busy}
                      onClick={() =>
                        void workspace.split(room.room_id, {
                          axis: splitAxis,
                          fraction: Number(splitFraction) || 0.5,
                        })
                      }
                    >
                      Split room
                    </button>
                  </div>
                  {mergeOptions.length ? (
                    <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
                      <select
                        className="input"
                        aria-label="Merge with room"
                        value={mergeTarget}
                        onChange={(event) => setMergeTarget(event.target.value)}
                      >
                        <option value="">Merge with…</option>
                        {mergeOptions.map((row) => (
                          <option key={row.room_id} value={row.room_id}>
                            {roomLabel(row)}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={busy || !mergeTarget}
                        onClick={() => void workspace.merge(room.room_id, mergeTarget)}
                      >
                        Merge
                      </button>
                    </div>
                  ) : null}
                </div>
              </>
            ) : null}

            <div className="inspector-section" aria-label="Approved room-plan versions">
              <div className="inspector-title">Approved versions</div>
              <label className="field">
                <span className="field-label">Approval note (optional)</span>
                <input
                  className="input"
                  value={approveNote}
                  onChange={(event) => setApproveNote(event.target.value)}
                  placeholder="e.g. checked against issued plan"
                />
              </label>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                disabled={busy || !(run.counts.confirmed_rooms ?? 0)}
                onClick={() => void workspace.approve(approveNote)}
                title={
                  run.counts.confirmed_rooms
                    ? 'Snapshot confirmed rooms as a preserved plan version'
                    : 'Confirm at least one room first'
                }
              >
                Approve room-plan version
              </button>
              {workspace.lastVersionNumber ? (
                <div className="entity-sub" role="status">
                  Approved version {workspace.lastVersionNumber} preserved.
                </div>
              ) : null}
              {run.approved_versions.length === 0 ? (
                <div className="entity-sub">No approved versions yet.</div>
              ) : (
                run.approved_versions.map((version) => (
                  <div key={version.id} className="entity-sub">
                    Version {version.version_number} · {version.room_count} room(s) · approved by{' '}
                    {version.approved_by || '—'}
                    {version.note ? ` · ${version.note}` : ''}
                  </div>
                ))
              )}
            </div>
          </>
        ) : null}
      </div>
    </aside>
  )
}
