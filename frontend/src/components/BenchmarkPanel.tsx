import { useEffect, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  Plus,
  Trash2,
} from 'lucide-react'

import type { AnnotationTool, Sheet } from '../api/types'
import type { BenchmarkWorkspace } from '../hooks/useBenchmarkWorkspace'
import { annotationObjectLabel, annotationRegionLabel } from '../hooks/useBenchmarkWorkspace'
import { EditableCell } from './ui'

const TOOLS: { tool: AnnotationTool; label: string; key: string; title: string }[] = [
  { tool: 'select', label: 'Select', key: 'V', title: 'Select and edit annotations (V)' },
  { tool: 'door-bbox', label: 'Door box', key: 'B', title: 'Draw a door bounding box (B)' },
  { tool: 'window-bbox', label: 'Window box', key: 'N', title: 'Draw a window bounding box (N)' },
  { tool: 'door-segment', label: 'Door segment', key: 'S', title: 'Draw a door opening segment (S)' },
  { tool: 'window-segment', label: 'Window segment', key: 'M', title: 'Draw a window opening segment (M)' },
  { tool: 'exclude', label: 'Exclude region', key: 'E', title: 'Draw an excluded region (E)' },
]

export function BenchmarkPanel({
  workspace,
  sheet,
}: {
  workspace: BenchmarkWorkspace
  sheet: Sheet
}) {
  const {
    sets,
    setsLoading,
    setsError,
    activeSetId,
    activeSet,
    detailLoading,
    detailError,
    pageRow,
    objects,
    regions,
    pageStatus,
    selectedObjectId,
    selectedObject,
    tool,
    frozen,
  } = workspace
  const [creating, setCreating] = useState(false)
  const [versionLabel, setVersionLabel] = useState('')
  const [reviewer, setReviewer] = useState('')
  const [origin, setOrigin] = useState('human')

  useEffect(() => {
    setCreating(sets.length === 0 && !setsLoading)
    if (!versionLabel) setVersionLabel(`v${sets.length + 1}`)
  }, [sets.length, setsLoading, versionLabel])

  const submitVersion = (event: React.FormEvent) => {
    event.preventDefault()
    if (!versionLabel.trim()) return
    void workspace
      .createSet({ version_label: versionLabel.trim(), reviewer: reviewer.trim(), origin })
      .then(() => {
        setCreating(false)
        setVersionLabel('')
      })
      .catch(() => undefined)
  }

  const unconfirmedOnPage = objects.filter((obj) => !obj.classification_confirmed).length

  return (
    <aside className="inspector benchmark-panel" aria-label="Benchmark annotations">
      <div className="inspector-head">
        <span className="inspector-title">Benchmark annotations</span>
        {activeSet ? (
          <span className={`badge ${activeSet.is_ground_truth ? 'badge-verified' : 'badge-type'}`}>
            {activeSet.is_ground_truth ? 'Ground truth' : 'Not ground truth'}
          </span>
        ) : null}
      </div>

      <div className="inspector-scroll">
        <div className="inspector-section">
          <div className="inspector-title" style={{ marginBottom: 6 }}>
            Annotation versions
          </div>
          {setsLoading ? <div className="empty-note">Loading annotation versions…</div> : null}
          {setsError ? (
            <div className="empty-note" style={{ color: 'var(--danger)' }}>
              <AlertTriangle size={11} style={{ display: 'inline', verticalAlign: -1 }} /> {setsError}
            </div>
          ) : null}
          {!setsLoading && !setsError ? (
            <>
              {sets.length ? (
                <div className="field">
                  <label className="field-label" htmlFor="benchmark-version">
                    Active version
                  </label>
                  <select
                    id="benchmark-version"
                    className="select"
                    value={activeSetId ?? ''}
                    onChange={(event) => workspace.selectSet(event.target.value)}
                  >
                    {sets.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.version_label} · {item.origin} · {item.object_count} object
                        {item.object_count === 1 ? '' : 's'}
                        {item.is_ground_truth ? ' · GT' : ''}
                      </option>
                    ))}
                  </select>
                </div>
              ) : (
                <div className="empty-note">
                  No benchmark version exists for this drawing. Create an independent version to start
                  annotating doors and windows as reference ground truth.
                </div>
              )}
              <button
                type="button"
                className="btn btn-sm"
                style={{ marginTop: 6 }}
                onClick={() => {
                  setCreating((value) => !value)
                  if (!versionLabel) setVersionLabel(`v${sets.length + 1}`)
                }}
              >
                <Plus size={11} /> New version
              </button>
            </>
          ) : null}

          {creating ? (
            <form className="benchmark-form" onSubmit={submitVersion}>
              <div className="field">
                <label className="field-label" htmlFor="benchmark-new-version">
                  Version label
                </label>
                <input
                  id="benchmark-new-version"
                  className="input"
                  value={versionLabel}
                  onChange={(event) => setVersionLabel(event.target.value)}
                  placeholder="v1"
                  maxLength={60}
                  required
                />
              </div>
              <div className="field">
                <label className="field-label" htmlFor="benchmark-reviewer">
                  Reviewer
                </label>
                <input
                  id="benchmark-reviewer"
                  className="input"
                  value={reviewer}
                  onChange={(event) => setReviewer(event.target.value)}
                  placeholder="Initials or name"
                  maxLength={120}
                />
              </div>
              <div className="field">
                <label className="field-label" htmlFor="benchmark-origin">
                  Origin
                </label>
                <select
                  id="benchmark-origin"
                  className="select"
                  value={origin}
                  onChange={(event) => setOrigin(event.target.value)}
                >
                  <option value="human">Human reviewer</option>
                  <option value="imported">Imported reference</option>
                  <option value="ai">AI generated (never ground truth)</option>
                </select>
              </div>
              <button
                type="submit"
                className="btn btn-sm btn-primary"
                disabled={workspace.createSetPending}
              >
                <Plus size={11} /> Create version
              </button>
            </form>
          ) : null}
        </div>

        {detailLoading ? <div className="empty-note">Loading annotations…</div> : null}
        {detailError ? (
          <div className="empty-note" style={{ color: 'var(--danger)' }}>
            <AlertTriangle size={11} style={{ display: 'inline', verticalAlign: -1 }} /> {detailError}
          </div>
        ) : null}

        {activeSet && pageRow ? (
          <>
            <div className="inspector-section">
              <div className="inspector-entity-title">
                <span className="entity-ref">{activeSet.version_label}</span>
                <span className={`badge ${activeSet.status === 'frozen' ? 'badge-stale' : 'badge-type'}`}>
                  {activeSet.status}
                </span>
              </div>
              <div className="entity-sub">
                {activeSet.origin} · {activeSet.fully_annotated_pages}/{activeSet.page_count} pages fully
                annotated · {activeSet.object_count} object{activeSet.object_count === 1 ? '' : 's'}
              </div>
              <div className="benchmark-actions">
                <button type="button" className="btn btn-sm" onClick={() => void workspace.exportSet()}>
                  <Download size={11} /> Export JSON
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={workspace.updateSetPending}
                  onClick={() =>
                    void workspace
                      .updateSet({ status: activeSet.status === 'frozen' ? 'draft' : 'frozen' })
                      .catch(() => undefined)
                  }
                >
                  {activeSet.status === 'frozen' ? 'Unfreeze' : 'Freeze version'}
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-danger"
                  onClick={() => {
                    if (window.confirm(`Delete annotation version ${activeSet.version_label}?`)) {
                      void workspace.deleteSet().catch(() => undefined)
                    }
                  }}
                >
                  <Trash2 size={11} /> Delete
                </button>
              </div>
              <label className="benchmark-check" htmlFor="benchmark-ground-truth">
                <input
                  id="benchmark-ground-truth"
                  type="checkbox"
                  checked={activeSet.is_ground_truth}
                  disabled={activeSet.origin === 'ai' || frozen}
                  onChange={(event) =>
                    void workspace
                      .updateSet({ is_ground_truth: event.target.checked })
                      .catch(() => undefined)
                  }
                />
                Mark this version as reviewed ground truth
                {activeSet.origin === 'ai' ? ' (AI versions are never ground truth)' : ''}
              </label>
            </div>

            <div className="inspector-section">
              <div className="inspector-title" style={{ marginBottom: 5 }}>
                Page {pageRow.page_number}
              </div>
              <div className="entity-sub" style={{ marginBottom: 6 }}>
                {sheet.full_label} · status: <strong>{pageStatus.replace('_', ' ')}</strong>
              </div>
              <div className="readout-grid">
                <div className="readout">
                  <div className="readout-label">Doors</div>
                  <div className="readout-value">
                    {objects.filter((obj) => obj.category === 'door').length}
                  </div>
                </div>
                <div className="readout">
                  <div className="readout-label">Windows</div>
                  <div className="readout-value">
                    {objects.filter((obj) => obj.category === 'window').length}
                  </div>
                </div>
                <div className="readout">
                  <div className="readout-label">Ambiguous</div>
                  <div className="readout-value">{objects.filter((obj) => obj.ambiguous).length}</div>
                </div>
                <div className="readout">
                  <div className="readout-label">Unconfirmed</div>
                  <div className="readout-value">{unconfirmedOnPage}</div>
                </div>
              </div>
              <div className="benchmark-actions">
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={frozen || workspace.pageStatusPending || unconfirmedOnPage > 0}
                  title={
                    unconfirmedOnPage > 0
                      ? 'Confirm every classification on this page first.'
                      : 'Mark this page as fully annotated'
                  }
                  onClick={() => void workspace.setPageStatus('fully_annotated').catch(() => undefined)}
                >
                  <CheckCircle2 size={11} /> Mark fully annotated
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={frozen || workspace.pageStatusPending || pageStatus === 'in_progress'}
                  onClick={() => void workspace.setPageStatus('in_progress').catch(() => undefined)}
                >
                  In progress
                </button>
              </div>
            </div>

            <div className="inspector-section">
              <div className="inspector-title" style={{ marginBottom: 6 }}>
                Annotation tools
              </div>
              {frozen ? (
                <div className="empty-note">This version is frozen. Unfreeze it to edit annotations.</div>
              ) : (
                <>
                  <div className="benchmark-tools" role="group" aria-label="Benchmark annotation tools">
                    {TOOLS.map((item) => (
                      <button
                        key={item.tool}
                        type="button"
                        className={`tool-btn${tool === item.tool ? ' active' : ''}`}
                        aria-pressed={tool === item.tool}
                        title={item.title}
                        onClick={() => workspace.setTool(item.tool)}
                      >
                        {item.label} <kbd>{item.key}</kbd>
                      </button>
                    ))}
                  </div>
                  {tool === 'exclude' ? (
                    <div className="field" style={{ marginTop: 6 }}>
                      <label className="field-label" htmlFor="benchmark-exclude-kind">
                        Region kind
                      </label>
                      <select
                        id="benchmark-exclude-kind"
                        className="select"
                        value={workspace.excludeKind}
                        onChange={(event) =>
                          workspace.setExcludeKind(event.target.value as typeof workspace.excludeKind)
                        }
                      >
                        <option value="excluded">Excluded</option>
                        <option value="legend">Legend or key</option>
                        <option value="schedule">Schedule or table</option>
                        <option value="irrelevant">Irrelevant region</option>
                      </select>
                    </div>
                  ) : null}
                  <div className="empty-note" style={{ marginTop: 6 }}>
                    {tool === 'select'
                      ? 'Click an annotation to edit it. Drag the drawing to pan.'
                      : tool === 'exclude'
                        ? 'Drag a rectangle over a legend, schedule or irrelevant region.'
                        : tool.endsWith('segment')
                          ? 'Drag along the door or window opening to create an opening segment.'
                          : 'Drag a tight bounding box around the door or window symbol.'}
                    {' '}
                    <kbd>Esc</kbd> cancels.
                  </div>
                </>
              )}
            </div>

            <div className="inspector-section">
              <div className="inspector-title" style={{ marginBottom: 5 }}>
                Objects on this page ({objects.length})
              </div>
              {objects.length === 0 ? (
                <div className="empty-note">No reference objects on this page yet.</div>
              ) : (
                <div className="benchmark-object-list" role="listbox" aria-label="Annotation objects">
                  {objects.map((object) => (
                    <button
                      key={object.id}
                      type="button"
                      role="option"
                      aria-selected={object.id === selectedObjectId}
                      className={`benchmark-object-row${object.id === selectedObjectId ? ' active' : ''}`}
                      onClick={() => workspace.selectObject(object.id)}
                    >
                      <span className={`badge ${object.category === 'door' ? 'badge-door' : 'badge-window'}`}>
                        {object.category}
                      </span>
                      <span style={{ flex: 1, textAlign: 'left' }}>
                        {annotationObjectLabel(object)}
                        {object.ambiguous ? ' · ambiguous' : ''}
                      </span>
                      {object.classification_confirmed ? (
                        <CheckCircle2 size={12} aria-label="Confirmed" />
                      ) : (
                        <AlertTriangle size={12} aria-label="Unconfirmed" />
                      )}
                    </button>
                  ))}
                </div>
              )}
              {selectedObject ? (
                <div className="benchmark-editor">
                  <div className="field">
                    <label className="field-label" htmlFor={`annotation-category-${selectedObject.id}`}>
                      Classification
                    </label>
                    <select
                      id={`annotation-category-${selectedObject.id}`}
                      className="select"
                      value={selectedObject.category}
                      disabled={frozen}
                      onChange={(event) =>
                        void workspace
                          .updateObject(selectedObject.id, {
                            category: event.target.value as 'door' | 'window',
                          })
                          .catch(() => undefined)
                      }
                    >
                      <option value="door">Door</option>
                      <option value="window">Window</option>
                    </select>
                  </div>
                  <div className="field">
                    <label className="field-label" htmlFor={`annotation-tag-${selectedObject.id}`}>
                      Entity tag (optional)
                    </label>
                    <EditableCell
                      id={`annotation-tag-${selectedObject.id}`}
                      value={selectedObject.tag}
                      ariaLabel="Annotation entity tag"
                      placeholder="e.g. D01"
                      className="input"
                      maxLength={60}
                      disabled={frozen}
                      onCommit={(tag) => workspace.updateObject(selectedObject.id, { tag })}
                    />
                  </div>
                  <label className="benchmark-check">
                    <input
                      type="checkbox"
                      checked={selectedObject.classification_confirmed}
                      disabled={frozen || selectedObject.source === 'ai'}
                      onChange={(event) =>
                        void workspace
                          .updateObject(selectedObject.id, {
                            classification_confirmed: event.target.checked,
                          })
                          .catch(() => undefined)
                      }
                    />
                    Classification confirmed
                  </label>
                  <label className="benchmark-check">
                    <input
                      type="checkbox"
                      checked={selectedObject.ambiguous}
                      disabled={frozen}
                      onChange={(event) =>
                        void workspace
                          .updateObject(selectedObject.id, { ambiguous: event.target.checked })
                          .catch(() => undefined)
                      }
                    />
                    Mark symbol ambiguous
                  </label>
                  <div className="entity-sub">
                    {selectedObject.geometry_type === 'bbox'
                      ? `Bounding box [${selectedObject.bbox.map((value) => value.toFixed(3)).join(', ')}]`
                      : `Opening segment [${selectedObject.segment
                          .flat()
                          .map((value) => value.toFixed(3))
                          .join(', ')}]`}{' '}
                    · source: {selectedObject.source}
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    style={{ marginTop: 6 }}
                    disabled={frozen}
                    onClick={() =>
                      void workspace.deleteObject(selectedObject.id).catch(() => undefined)
                    }
                  >
                    <Trash2 size={11} /> Remove annotation
                  </button>
                </div>
              ) : null}
            </div>

            <div className="inspector-section">
              <div className="inspector-title" style={{ marginBottom: 5 }}>
                Regions on this page ({regions.length})
              </div>
              {regions.length === 0 ? (
                <div className="empty-note">No excluded or eligible regions marked.</div>
              ) : (
                <div className="benchmark-object-list">
                  {regions.map((region) => (
                    <div key={region.id} className="benchmark-region-row">
                      <span className="badge badge-stale">{region.kind}</span>
                      <span style={{ flex: 1 }}>{annotationRegionLabel(region)}</span>
                      <button
                        type="button"
                        className="tool-btn"
                        aria-label={`Delete ${region.kind} region`}
                        title="Delete region"
                        disabled={frozen}
                        onClick={() => void workspace.deleteRegion(region.id).catch(() => undefined)}
                      >
                        <Trash2 size={11} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        ) : null}
      </div>
    </aside>
  )
}
