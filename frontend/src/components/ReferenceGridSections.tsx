import { useEffect, useState } from 'react'
import { History, RefreshCw, Wand2 } from 'lucide-react'

import type { CoverageClass, CoverageRegion, ReferenceSettings } from '../api/types'
import type { GridWorkspace } from '../hooks/useGridWorkspace'
import { Spinner } from './ui'

const CLASS_LABEL: Record<CoverageClass, string> = {
  complete: 'Complete existing grid',
  partial: 'Partial existing grid',
  unusable: 'Unusable existing grid',
  none: 'No existing grid',
}
const CLASS_BADGE: Record<CoverageClass, string> = {
  complete: 'badge-verified',
  partial: 'badge-unverified',
  unusable: 'badge-stale',
  none: 'badge-stale',
}

function pct(value: number | undefined): string {
  return value === undefined ? '—' : `${Math.round(value * 100)}%`
}

/** Milestone 1: how much of each plan region the original grid covers. */
export function CoverageSection({ grid }: { grid: GridWorkspace }) {
  const coverage = grid.coverage
  return (
    <div className="inspector-section">
      <div className="grid-section-head">
        <span className="inspector-title">Grid coverage</span>
        <button
          type="button"
          className="btn btn-sm btn-ghost btn-icon"
          onClick={grid.reassess}
          disabled={grid.reassessing}
          aria-label="Re-read the sheet and assess coverage again"
          title="Re-read the sheet's line work and assess again"
        >
          <RefreshCw size={12} />
        </button>
      </div>
      {grid.coverageLoading || grid.reassessing ? <Spinner label="Assessing coverage…" /> : null}
      {grid.coverageError ? <div className="grid-note grid-note-error">{grid.coverageError}</div> : null}
      {coverage?.regions.map((region) => <CoverageCard key={region.id} region={region} grid={grid} count={coverage.regions.length} />)}
      {coverage?.profile?.notes.map((note) => (
        <div key={note} className="grid-note">
          {note}
        </div>
      ))}
    </div>
  )
}

function CoverageCard({ region, grid, count }: { region: CoverageRegion; grid: GridWorkspace; count: number }) {
  const [editing, setEditing] = useState(false)
  const [choice, setChoice] = useState<CoverageClass>(region.effective)
  const [reason, setReason] = useState(region.override_reason)
  useEffect(() => {
    setChoice(region.effective)
    setReason(region.override_reason)
  }, [region.effective, region.override_reason])
  const m = region.metrics
  const save = () => {
    void grid
      .overrideCoverage(region.id, choice === region.classification ? null : choice, reason)
      .then(() => setEditing(false))
      .catch(() => undefined)
  }
  return (
    <div className="coverage-card">
      <div className="coverage-head">
        {count > 1 ? <span className="coverage-region">Region {region.region_index + 1}</span> : null}
        <span className={`badge ${CLASS_BADGE[region.effective]}`}>{CLASS_LABEL[region.effective]}</span>
        {region.override ? <span className="grid-axis-tag" title={region.override_reason}>your override</span> : null}
      </div>
      {m.axes ? (
        <dl className="coverage-metrics">
          <div><dt>Usable axes</dt><dd>{m.usable_axes} / {m.axes}</dd></div>
          <div><dt>Directions</dt><dd>{m.orientations ?? 0}{m.family_angles?.length ? ` (${m.family_angles.map((a) => `${a}°`).join(', ')})` : ''}</dd></div>
          <div><dt>Labels</dt><dd>{pct(m.label_availability)}</dd></div>
          <div><dt>Plan covered</dt><dd>{pct(m.spatial_coverage)}</dd></div>
          <div><dt>Intersections</dt><dd>{pct(m.intersection_coverage)}</dd></div>
          <div><dt>Uncertain</dt><dd>{pct(m.uncertainty)}</dd></div>
        </dl>
      ) : null}
      {region.reasons.map((reason) => (
        <div key={reason} className="grid-note">{reason}</div>
      ))}
      <div className="grid-note"><strong>Next:</strong> {region.recommendation}</div>
      {editing ? (
        <div className="coverage-override">
          <label className="field-label" htmlFor={`cov-${region.id}`}>Classification</label>
          <select id={`cov-${region.id}`} className="select" value={choice} onChange={(e) => setChoice(e.target.value as CoverageClass)}>
            {(Object.keys(CLASS_LABEL) as CoverageClass[]).map((key) => (
              <option key={key} value={key}>
                {CLASS_LABEL[key]}{key === region.classification ? ' (assessed)' : ''}
              </option>
            ))}
          </select>
          <label className="field-label" htmlFor={`cov-reason-${region.id}`}>Reason</label>
          <input
            id={`cov-reason-${region.id}`}
            className="input"
            value={reason}
            maxLength={300}
            placeholder="Why the assessment is wrong"
            onChange={(e) => setReason(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') save()
              if (e.key === 'Escape') {
                e.stopPropagation()
                setEditing(false)
              }
            }}
          />
          <div className="grid-row-actions">
            <button type="button" className="btn btn-sm btn-primary" onClick={save} disabled={choice !== region.classification && !reason.trim()}>
              Save
            </button>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <button type="button" className="btn btn-sm btn-ghost" onClick={() => setEditing(true)}>
          Override classification
        </button>
      )}
    </div>
  )
}

type FormState = {
  mode: 'auto' | 'uniform'
  orientation: string
  maxAxes: string
  countAcross: string
  countUp: string
  spacingAcross: string
  spacingUp: string
  labelAcross: 'numeric' | 'alpha'
  originX: string
  originY: string
  extent: string
  region: string
}

const INITIAL: FormState = {
  mode: 'auto',
  orientation: '',
  maxAxes: '12',
  countAcross: '5',
  countUp: '4',
  spacingAcross: '',
  spacingUp: '',
  labelAcross: 'numeric',
  originX: '',
  originY: '',
  extent: '',
  region: '',
}

function num(value: string): number | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  const parsed = Number(trimmed)
  return Number.isFinite(parsed) ? parsed : NaN
}

/** Turn the form into API settings; returns an error message instead when invalid. */
export function settingsFromForm(form: FormState): Partial<ReferenceSettings> | string {
  const settings: Partial<ReferenceSettings> = {
    mode: form.mode,
    label_across: form.labelAcross,
    label_up: form.labelAcross === 'numeric' ? 'alpha' : 'numeric',
  }
  const ints: [keyof ReferenceSettings, string, string][] = [
    ['max_axes', form.maxAxes, 'Maximum axes'],
    ['count_across', form.countAcross, 'Axes across'],
    ['count_up', form.countUp, 'Axes up'],
  ]
  for (const [key, raw, name] of ints) {
    const value = num(raw)
    if (value === null) continue
    if (!Number.isInteger(value) || value < 2 || value > 60) return `${name} must be a whole number from 2 to 60.`
    ;(settings as Record<string, unknown>)[key] = value
  }
  for (const [key, raw, name] of [
    ['spacing_across_mm', form.spacingAcross, 'Spacing across'],
    ['spacing_up_mm', form.spacingUp, 'Spacing up'],
    ['orientation_deg', form.orientation, 'Orientation'],
  ] as const) {
    const value = num(raw)
    if (value === null) continue
    if (Number.isNaN(value)) return `${name} must be a number.`
    ;(settings as Record<string, unknown>)[key] = value
  }
  const ox = num(form.originX)
  const oy = num(form.originY)
  if (ox !== null || oy !== null) {
    if (ox === null || oy === null || Number.isNaN(ox) || Number.isNaN(oy)) return 'Give both origin values as % of the sheet.'
    settings.origin = [ox / 100, oy / 100]
  }
  if (form.extent.trim()) {
    const parts = form.extent.split(/[\s,]+/).filter(Boolean).map(Number)
    if (parts.length !== 4 || parts.some((v) => !Number.isFinite(v))) return 'Extent needs four numbers: left, bottom, right, top (% of the sheet).'
    settings.extent = parts.map((v) => v / 100)
  }
  const region = num(form.region)
  if (region !== null) {
    if (!Number.isInteger(region) || region < 1) return 'Region must be a region number.'
    settings.region_index = region - 1
  }
  return settings
}

export interface ReferenceExtent {
  box: number[] | null
  selecting: boolean
  select: () => void
  clear: () => void
  displayRotation: () => number | null
}

/** Milestone 2: generate a REF reference grid with user settings. */
export function ReferenceGridForm({ grid, extent }: { grid: GridWorkspace; extent: ReferenceExtent }) {
  const [open, setOpen] = useState(false)
  const [form, setForm] = useState<FormState>(INITIAL)
  const [error, setError] = useState<string | null>(null)
  const set = <K extends keyof FormState>(key: K, value: FormState[K]) => setForm((current) => ({ ...current, [key]: value }))
  const regions = grid.coverage?.regions.length ?? 0

  const submit = () => {
    const settings = settingsFromForm(form)
    if (typeof settings === 'string') {
      setError(settings)
      return
    }
    setError(null)
    void grid.generate({ ...settings, extent: extent.box ?? settings.extent, display_rotation: extent.displayRotation() }).catch(() => undefined)
  }

  return (
    <div className="inspector-section">
      <div className="grid-section-head">
        <span className="inspector-title">Reference grid</span>
      </div>
      <p className="grid-note">
        Generates REF axes from the plan's walls (confirmed original axes first, then dominant wall lines, repeated
        alignments, the building boundary, and a uniform grid only as a fallback). REF axes are Grandee references, not
        original engineering grids, and their spacing is never a measurement.
      </p>
      <div className="grid-row-actions">
        <button type="button" className="btn btn-sm btn-primary" onClick={() => void grid.generate({ extent: extent.box, display_rotation: extent.displayRotation() }).catch(() => undefined)} disabled={grid.generating || extent.selecting}>
          {grid.generating ? <Spinner label="Generating…" /> : (<><Wand2 size={12} /> {extent.box ? 'Generate for selected extent' : 'Generate from plan'}</>)}
        </button>
        <button type="button" className="btn btn-sm btn-ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? 'Hide settings' : 'Settings…'}
        </button>
        <button type="button" className="btn btn-sm" onClick={extent.select} disabled={extent.selecting || grid.generating}>
          {extent.selecting ? 'Drag an extent on the drawing' : 'Select extent on drawing'}
        </button>
        {extent.box ? <button type="button" className="btn btn-sm btn-ghost" onClick={extent.clear}>Clear selected extent</button> : null}
      </div>
      {open ? (
        <form
          className="ref-form"
          onSubmit={(event) => {
            event.preventDefault()
            submit()
          }}
        >
          <label className="field-label" htmlFor="ref-mode">Method</label>
          <select id="ref-mode" className="select" value={form.mode} onChange={(e) => set('mode', e.target.value as FormState['mode'])}>
            <option value="auto">From plan geometry (recommended)</option>
            <option value="uniform">Uniform grid</option>
          </select>
          <div className="ref-grid">
            <Field id="ref-across" label="Axes across" value={form.countAcross} onChange={(v) => set('countAcross', v)} hint="uniform / fallback" />
            <Field id="ref-up" label="Axes up" value={form.countUp} onChange={(v) => set('countUp', v)} hint="uniform / fallback" />
            <Field id="ref-sp-across" label="Spacing across (paper mm)" value={form.spacingAcross} onChange={(v) => set('spacingAcross', v)} hint="uniform" />
            <Field id="ref-sp-up" label="Spacing up (paper mm)" value={form.spacingUp} onChange={(v) => set('spacingUp', v)} hint="uniform" />
            <Field id="ref-ox" label="Origin x (% sheet)" value={form.originX} onChange={(v) => set('originX', v)} hint="uniform" />
            <Field id="ref-oy" label="Origin y (% sheet)" value={form.originY} onChange={(v) => set('originY', v)} hint="uniform" />
            <Field id="ref-angle" label="Orientation (°)" value={form.orientation} onChange={(v) => set('orientation', v)} hint="blank = plan's" />
            <Field id="ref-max" label="Max axes per direction" value={form.maxAxes} onChange={(v) => set('maxAxes', v)} hint="from plan" />
          </div>
          <Field
            id="ref-extent"
            label="Extent (% of unrotated page, from bottom left)"
            value={form.extent}
            onChange={(v) => set('extent', v)}
            hint={extent.box ? 'the drawn extent takes precedence' : 'blank = each plan region'}
          />
          {regions > 1 ? (
            <Field id="ref-region" label={`Region (1–${regions})`} value={form.region} onChange={(v) => set('region', v)} hint="blank = all regions" />
          ) : null}
          <label className="field-label" htmlFor="ref-labels">Labels</label>
          <select id="ref-labels" className="select" value={form.labelAcross} onChange={(e) => set('labelAcross', e.target.value as FormState['labelAcross'])}>
            <option value="numeric">REF-1, REF-2 across · REF-A, REF-B up</option>
            <option value="alpha">REF-A, REF-B across · REF-1, REF-2 up</option>
          </select>
          {error ? <div className="grid-note grid-note-error" role="alert">{error}</div> : null}
          <div className="grid-row-actions">
            <button type="submit" className="btn btn-sm btn-primary" disabled={grid.generating || extent.selecting}>
              Generate with these settings
            </button>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => setForm(INITIAL)}>
              Reset
            </button>
          </div>
          <p className="grid-note">Regenerating replaces the previous reference grid in the same region. Undo is available.</p>
        </form>
      ) : null}
    </div>
  )
}

function Field({ id, label, value, onChange, hint }: { id: string; label: string; value: string; onChange: (value: string) => void; hint?: string }) {
  return (
    <div className="field">
      <label className="field-label" htmlFor={id}>
        {label}
        {hint ? <span className="field-hint"> · {hint}</span> : null}
      </label>
      <input id={id} className="input" value={value} inputMode="decimal" onChange={(event) => onChange(event.target.value)} />
    </div>
  )
}

/** Milestone 6: numbered grid versions and what each change did to references. */
export function VersionHistory({ grid }: { grid: GridWorkspace }) {
  const [open, setOpen] = useState(false)
  const versions = grid.versions
  return (
    <div className="inspector-section">
      <button type="button" className="grid-section-head grid-section-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="inspector-title"><History size={11} style={{ display: 'inline', verticalAlign: -1 }} /> Grid versions</span>
        <span className="grid-counts">{versions.length ? `v${versions[0].number}` : 'none yet'}</span>
      </button>
      {open ? (
        grid.versionsLoading ? (
          <Spinner label="Loading versions…" />
        ) : versions.length === 0 ? (
          <div className="grid-note">No grid changes recorded on this sheet yet.</div>
        ) : (
          <ol className="version-list">
            {versions.map((version) => {
              const refs = version.summary.references
              const changes = version.summary.changes
              return (
                <li key={version.id}>
                  <div>
                    <strong>v{version.number}</strong> {version.action}
                  </div>
                  <div className="grid-run-meta">
                    {new Date(version.created_at).toLocaleString('en-GB')} · {version.axis_count} axes
                    {refs ? ` · ${refs.changed} reference${refs.changed === 1 ? '' : 's'} changed, ${refs.flagged} flagged` : ''}
                  </div>
                  {changes && (changes.renamed.length || changes.moved.length) ? (
                    <div className="grid-run-meta">
                      {changes.renamed.length ? `Renamed ${changes.renamed.join(', ')}. ` : ''}
                      {changes.moved.length ? `Moved ${changes.moved.join(', ')}.` : ''}
                    </div>
                  ) : null}
                </li>
              )
            })}
          </ol>
        )
      ) : null}
    </div>
  )
}
