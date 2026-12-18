import { useContext, useState } from 'react'
import { Check, Layers, X } from 'lucide-react'
import { QueryClientContext } from '@tanstack/react-query'

import { TAKEOFF_KEYS } from '../api/queries'
import { Spinner } from './ui'

interface DerivedRoom {
  id: string
  name: string
  status: string
  source: string
  outer: [string, string][]
  holes: unknown[]
  quantities: { net_floor_area_m2?: string; perimeter_m?: string; skirting_perimeter_m?: string; error?: string } | null
  evidence?: { calibration_id?: string; edge_wall_run_ids?: (string | null)[] }
}

async function call<T>(url: string, method: string, body: unknown): Promise<T> {
  const response = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(data?.detail ?? `Request failed (${response.status})`)
  return data as T
}

/**
 * Day 6 (Prompt 2 §1): derive the internal floor boundary of a confirmed room
 * proposal. The server offsets the centreline outline inward by half of each
 * adjoining wall's confirmed thickness and needs a confirmed calibration that
 * covers the room; otherwise it refuses with the list of what is missing and
 * the area stays pending. Rooms with voids are entered as a manual boundary.
 * The derived boundary is proposed: accept, edit (confirmed internal length ×
 * width) or reject it. Manual confirmed dimensions remain a valid fallback.
 */
export function RoomDeriveSection({ sheetId, roomKey, roomName }: { sheetId: string; roomKey: string; roomName: string }) {
  // Optional: the panel also renders outside a query provider (unit tests).
  const queryClient = useContext(QueryClientContext)
  const [derived, setDerived] = useState<DerivedRoom | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [length, setLength] = useState('')
  const [width, setWidth] = useState('')

  const refresh = () => Promise.all(TAKEOFF_KEYS.map((queryKey) => queryClient?.invalidateQueries({ queryKey })))

  const act = async (label: string, fn: () => Promise<void>) => {
    if (busy) return
    setBusy(label)
    setError(null)
    try {
      await fn()
      await refresh()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The room boundary could not be saved.')
    } finally {
      setBusy(null)
    }
  }

  const derive = () =>
    act('Deriving the internal boundary…', async () => {
      setDerived(await call<DerivedRoom>(`/api/sheets/${sheetId}/room-boundaries/derive`, 'POST', { room_key: roomKey, name: roomName, by: 'QS' }))
    })
  const patch = (body: Record<string, unknown>, label: string) =>
    act(label, async () => {
      if (!derived) return
      const result = await call<{ room: DerivedRoom }>(`/api/room-boundaries/${derived.id}`, 'PATCH', { ...body, by: 'QS' })
      setDerived(result.room)
    })

  const q = derived?.quantities
  return (
    <div className="inspector-section" aria-label="Internal floor boundary">
      <div className="inspector-title">
        <Layers size={12} style={{ display: 'inline', verticalAlign: -2, marginRight: 4 }} /> Internal floor boundary
      </div>
      <div className="entity-sub">
        Needs a confirmed calibration covering the room and the confirmed thickness of every adjoining wall. Without them the
        floor area stays pending; enter confirmed internal dimensions with Room instead.
      </div>
      <button type="button" className="btn btn-sm" disabled={Boolean(busy)} onClick={() => void derive()}>
        Derive internal boundary
      </button>
      {busy ? <Spinner label={busy} /> : null}
      {error ? (
        <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
          {error}
        </div>
      ) : null}
      {derived ? (
        <div className="preview-card" aria-live="polite">
          <strong>
            {derived.name || 'Room'} · {derived.status} · {derived.source.replace(/_/g, ' ')}
          </strong>
          <div>
            Floor {q?.net_floor_area_m2 ?? 'pending'} m² · perimeter {q?.perimeter_m ?? 'pending'} m · skirting{' '}
            {q?.skirting_perimeter_m ?? 'pending'} m · {derived.outer.length} vertices · {derived.holes.length} void(s)
          </div>
          {q?.error ? <div role="alert">{q.error}</div> : null}
          {derived.status !== 'superseded' ? (
            <div className="benchmark-actions" style={{ flexWrap: 'wrap', gap: 6 }}>
              {derived.status !== 'confirmed' ? (
                <button type="button" className="btn btn-sm btn-primary" disabled={Boolean(busy)} onClick={() => void patch({ confirm: true }, 'Accepting…')}>
                  <Check size={11} /> Accept boundary
                </button>
              ) : null}
              <input className="input" style={{ width: 70 }} aria-label="Corrected internal length in metres" placeholder="L (m)" value={length} onChange={(e) => setLength(e.target.value)} />
              <input className="input" style={{ width: 70 }} aria-label="Corrected internal width in metres" placeholder="W (m)" value={width} onChange={(e) => setWidth(e.target.value)} />
              <button
                type="button"
                className="btn btn-sm"
                disabled={Boolean(busy) || !length.trim() || !width.trim()}
                onClick={() => void patch({ length: length.trim(), width: width.trim() }, 'Saving the corrected boundary…')}
              >
                Edit to L × W
              </button>
              <button type="button" className="btn btn-sm" disabled={Boolean(busy)} onClick={() => void patch({ reject: true, reason: 'Derived boundary rejected by the QS' }, 'Rejecting…')}>
                <X size={11} /> Reject
              </button>
            </div>
          ) : (
            <div className="entity-sub">Rejected — kept as evidence; its measurements are excluded from the bill.</div>
          )}
        </div>
      ) : null}
    </div>
  )
}
