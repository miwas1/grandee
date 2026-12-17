import { useContext, useEffect, useState } from 'react'
import { Check } from 'lucide-react'
import { QueryClientContext } from '@tanstack/react-query'

import { api } from '../api/client'

interface WallSetup {
  position: string
  material: string
  material_confirmed: boolean
  thickness_confirmed: boolean
  thickness: { value: string | null; status: string }
  height: { value: string | null; status: string }
  face_a_side: string
  face_b_side: string
  measurements: { id: string; label: string; net: string | null; display_unit: string; status: string }[]
}

/**
 * Day 5 wall classification: confirmed material, thickness, height, position
 * and which face is internal/external. Nothing is inferred from the drawing
 * graphics; an unconfirmed thickness is never used in a measurement.
 */
export function WallClassification({ wallRunId }: { wallRunId: string }) {
  // Optional: the panel also renders outside a query provider (unit tests).
  const queryClient = useContext(QueryClientContext)
  const [enabled, setEnabled] = useState(false)
  const [setup, setSetup] = useState<WallSetup | null>(null)
  const [position, setPosition] = useState('')
  const [material, setMaterial] = useState('')
  const [thickness, setThickness] = useState('')
  const [height, setHeight] = useState('')
  const [faceA, setFaceA] = useState('')
  const [faceB, setFaceB] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    api
      .measureStatus()
      .then((status) => {
        if (active) setEnabled(status.measured_boq_enabled)
      })
      .catch(() => undefined)
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    if (!enabled) return
    let active = true
    void fetch(`/api/wall-runs/${wallRunId}`)
      .then((response) => response.json())
      .then(async (run: { sheet_id: string }) => {
        const data = await fetch(`/api/sheets/${run.sheet_id}/measure/walls`).then((response) => response.json())
        const row: WallSetup | undefined = data.walls?.find((wall: { id: string }) => wall.id === wallRunId)
        if (!active || !row) return
        setSetup(row)
        setPosition(row.position)
        setMaterial(row.material)
        setThickness(row.thickness_confirmed && row.thickness.value ? row.thickness.value : '')
        setHeight(row.height.value ?? '')
        setFaceA(row.face_a_side)
        setFaceB(row.face_b_side)
      })
      .catch(() => undefined)
    return () => {
      active = false
    }
  }, [enabled, wallRunId])

  if (!enabled) return null

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const body: Record<string, unknown> = {
        position,
        material: material.trim(),
        material_confirmed: Boolean(material.trim()),
        face_a_side: faceA,
        face_b_side: faceB,
        by: 'QS',
      }
      if (thickness.trim()) {
        body.thickness_m = thickness.trim()
        body.thickness_confirmed = true
      }
      body.height_m = height.trim() === '' ? null : height.trim()
      const response = await fetch(`/api/wall-runs/${wallRunId}/classification`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const data = await response.json()
      if (!response.ok) throw new Error(data?.detail ?? 'The classification could not be saved.')
      setSetup(data.wall)
      void queryClient?.invalidateQueries({ queryKey: ['boq'] })
      void queryClient?.invalidateQueries({ queryKey: ['item-measurements'] })
      void queryClient?.invalidateQueries({ queryKey: ['review-panel'] })
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The classification could not be saved.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <form
      className="inspector-section"
      aria-label="Wall measurement classification"
      onSubmit={(event) => {
        event.preventDefault()
        void save()
      }}
    >
      <div className="inspector-title">Measurement classification</div>
      <label className="field">
        <span className="field-label">Position</span>
        <select className="select" value={position} onChange={(event) => setPosition(event.target.value)} aria-label="Wall position">
          <option value="">Not set</option>
          <option value="internal">Internal wall</option>
          <option value="external">External wall</option>
        </select>
      </label>
      <label className="field">
        <span className="field-label">Material (confirmed)</span>
        <input className="input" aria-label="Wall material" value={material} placeholder="e.g. Sandcrete blockwork" onChange={(event) => setMaterial(event.target.value)} />
      </label>
      <label className="field">
        <span className="field-label">Thickness (m, confirmed)</span>
        <input className="input" aria-label="Wall thickness in metres" inputMode="decimal" value={thickness} placeholder="e.g. 0.225" onChange={(event) => setThickness(event.target.value)} />
      </label>
      <label className="field">
        <span className="field-label">Height (m)</span>
        <input className="input" aria-label="Wall height in metres" inputMode="decimal" value={height} onChange={(event) => setHeight(event.target.value)} />
      </label>
      <label className="field">
        <span className="field-label">Face A</span>
        <select className="select" aria-label="Face A side" value={faceA} onChange={(event) => setFaceA(event.target.value)}>
          <option value="">Not set</option>
          <option value="internal">Internal</option>
          <option value="external">External</option>
        </select>
      </label>
      <label className="field">
        <span className="field-label">Face B</span>
        <select className="select" aria-label="Face B side" value={faceB} onChange={(event) => setFaceB(event.target.value)}>
          <option value="">Not set</option>
          <option value="internal">Internal</option>
          <option value="external">External</option>
        </select>
      </label>
      <button type="submit" className="btn btn-primary btn-sm" disabled={busy}>
        <Check size={12} /> {busy ? 'Saving…' : 'Save classification'}
      </button>
      {setup?.measurements?.length ? (
        <ul className="entity-sub" aria-label="Wall measurements">
          {setup.measurements.map((row) => (
            <li key={row.id}>
              {row.label}: {row.net ?? 'pending'} {row.display_unit} · {row.status.replace(/_/g, ' ')}
            </li>
          ))}
        </ul>
      ) : null}
      {error ? (
        <div className="empty-note" role="alert" style={{ color: 'var(--danger)' }}>
          {error}
        </div>
      ) : null}
    </form>
  )
}
