import { useEffect, useRef, useState } from 'react'
import {
  CheckCircle2,
  Copy,
  GitMerge,
  History,
  Info,
  Link2,
  MapPin,
  RotateCcw,
  Scissors,
  Trash2,
  Unlink,
  XCircle,
} from 'lucide-react'

import type {
  BOQItem,
  BOQSection,
  Drawing,
  Entity,
  EntityPatch,
  EntityType,
  ItemSummary,
  Sheet,
} from '../api/types'
import { formatQuantity } from '../lib/coordinates'
import {
  assignmentLabel,
  confirmedAttributesText,
  knownAttributeRows,
  setAttribute,
  splitBoxesForEntity,
  unknownAttributeRows,
} from '../lib/takeoff'
import { EvidenceList } from './CorrectionBar'
import { EntityReferenceCard } from './EntityReferenceCard'
import { Day4WallPanel } from './Day4WallPanel'
import { EditableCell, VerificationBadge } from './ui'

interface EntityInspectorProps {
  entity: Entity | null
  sheet: Sheet
  drawing: Drawing | null
  entityTypes: EntityType[]
  sections: BOQSection[]
  activeItem: BOQItem | null
  summary: ItemSummary | undefined
  onUpdate: (entityId: string, patch: EntityPatch) => unknown
  onRequestDelete: (entity: Entity) => void
  onVerifyItem: (itemId: string) => void
  onOpenSheet: (sheetId: string) => void
  onSelectItem: (itemId: string | null) => void
  /** Offer a search for other occurrences of the selected symbol. */
  onFindSimilar?: (entity: Entity, scope: 'sheet' | 'project') => void
  /** Day 3 corrections. */
  onConfirm?: (entity: Entity) => void
  onReject?: (entity: Entity, reason: string) => void
  onRestore?: (entity: Entity) => void
  onBeginMerge?: (entity: Entity) => void
  onSplit?: (entity: Entity, body: { parts?: number; bboxes?: number[][] }) => void
  busy?: boolean
  mergePickActive?: boolean
  /** Day 4 feature-flagged wall panel (all sheet occurrences). */
  sheetEntities?: Entity[]
}

export function EntityInspector({
  entity,
  sheet,
  drawing,
  entityTypes,
  sections,
  activeItem,
  summary,
  onUpdate,
  onRequestDelete,
  onVerifyItem,
  onOpenSheet,
  onSelectItem,
  onFindSimilar,
  onConfirm,
  onReject,
  onRestore,
  onBeginMerge,
  onSplit,
  busy = false,
  mergePickActive = false,
  sheetEntities = [],
}: EntityInspectorProps) {
  return (
    <aside className="inspector" aria-label="Selection properties">
      <div className="inspector-head">
        <span className="inspector-title">{entity ? 'Marker' : activeItem ? 'Bill row' : 'Properties'}</span>
        {entity ? (
          <span
            className={`badge ${entity.category === 'door' ? 'badge-door' : entity.category === 'window' ? 'badge-window' : 'badge-type'}`}
          >
            {entity.type_code}
          </span>
        ) : null}
      </div>

      <div className="inspector-scroll">
        {entity ? (
          <EntityFields
            key={entity.id}
            entity={entity}
            sheet={sheet}
            entityTypes={entityTypes}
            sections={sections}
            activeItem={activeItem}
            onUpdate={onUpdate}
            onRequestDelete={onRequestDelete}
            onConfirm={onConfirm}
            onReject={onReject}
            onRestore={onRestore}
            onBeginMerge={onBeginMerge}
            onSplit={onSplit}
            busy={busy}
            mergePickActive={mergePickActive}
          />
        ) : null}
        {entity && entity.category === 'wall' ? (
          <Day4WallPanel entity={entity} sheet={sheet} entities={sheetEntities} />
        ) : null}

        {entity && onFindSimilar && ['door', 'window', 'other', 'opening'].includes(entity.category) ? (
          <div className="inspector-section find-similar-suggestion" aria-label="Find similar occurrences">
            <div className="entity-sub">
              Find similar {entity.type_code} {entity.category === 'other' ? 'symbols' : `${entity.category}s`} — matches
              are shown for review before anything is added.
            </div>
            <div className="benchmark-actions">
              <button type="button" className="btn btn-sm" onClick={() => onFindSimilar(entity, 'sheet')}>
                <Copy size={11} /> This drawing
              </button>
              <button type="button" className="btn btn-sm" onClick={() => onFindSimilar(entity, 'project')}>
                Whole project
              </button>
            </div>
          </div>
        ) : null}

        {activeItem ? (
          <ItemCard
            item={activeItem}
            summary={summary}
            onVerifyItem={onVerifyItem}
            onOpenSheet={onOpenSheet}
            onSelectItem={onSelectItem}
            linkAction={
              entity && activeItem && entity.boq_item_id !== activeItem.id ? (
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={() => onUpdate(entity.id, { boq_item_id: activeItem.id })}
                >
                  <Link2 size={11} /> Link this marker
                </button>
              ) : null
            }
          />
        ) : null}

        {!entity && !activeItem ? (
          <div className="inspector-section">
            <div className="empty-note">
              <strong style={{ color: 'var(--ink)' }}>
                {drawing?.title || drawing?.original_filename || sheet.full_label}
              </strong>
              <br />
              {sheet.full_label}
              <br />
              Page {sheet.page_number} · {Math.round(sheet.width_pt)} × {Math.round(sheet.height_pt)} pt ·{' '}
              {sheet.entity_count} marker{sheet.entity_count === 1 ? '' : 's'}
            </div>
          </div>
        ) : null}

        <div className="inspector-section">
          <div className="inspector-title" style={{ marginBottom: 6 }}>
            Working shortcuts
          </div>
          <div className="shortcut-list">
            <span>
              <kbd>V</kbd> select · <kbd>D</kbd> door · <kbd>W</kbd> window · <kbd>L</kbd> wall · <kbd>P</kbd> area
            </span>
            <span>
              Walls and areas: click points, <kbd>Enter</kbd> or double-click finishes, <kbd>Backspace</kbd> removes a
              point
            </span>
            <span>
              <kbd>Ctrl</kbd>+<kbd>Z</kbd> undo · <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>Z</kbd> redo
            </span>
            <span>
              <kbd>Esc</kbd> cancel tool, merge pick or selection · <kbd>Del</kbd> remove marker
            </span>
            <span>
              Drag a marker to move it, or use the arrow keys to nudge (Shift = larger steps). Drag the sheet to pan;
              ctrl+wheel to zoom.
            </span>
          </div>
        </div>
      </div>
    </aside>
  )
}

/**
 * A rejected change must not leave a <select> showing the refused option:
 * React only re-renders on state change, so restore the DOM value directly.
 */
function selectChange(
  event: React.ChangeEvent<HTMLSelectElement>,
  previous: string,
  update: (value: string) => unknown,
) {
  const element = event.currentTarget
  const result = update(element.value)
  if (result && typeof (result as Promise<unknown>).then === 'function') {
    ;(result as Promise<unknown>).catch(() => {
      element.value = previous
    })
  }
}

function EntityFields({
  entity,
  sheet,
  entityTypes,
  sections,
  activeItem,
  onUpdate,
  onRequestDelete,
  onConfirm,
  onReject,
  onRestore,
  onBeginMerge,
  onSplit,
  busy,
  mergePickActive,
}: {
  entity: Entity
  sheet: Sheet
  entityTypes: EntityType[]
  sections: BOQSection[]
  activeItem: BOQItem | null
  onUpdate: EntityInspectorProps['onUpdate']
  onRequestDelete: (entity: Entity) => void
  onConfirm?: (entity: Entity) => void
  onReject?: (entity: Entity, reason: string) => void
  onRestore?: (entity: Entity) => void
  onBeginMerge?: (entity: Entity) => void
  onSplit?: (entity: Entity, body: { parts?: number; bboxes?: number[][] }) => void
  busy: boolean
  mergePickActive: boolean
}) {
  const isPoint = entity.points.length <= 1
  const rejected = entity.verification === 'rejected'
  const [rejecting, setRejecting] = useState(false)
  const [reason, setReason] = useState('')
  const [splitParts, setSplitParts] = useState(2)

  const submitReject = () => {
    onReject?.(entity, reason.trim())
    setRejecting(false)
    setReason('')
  }

  const boxSplit = splitBoxesForEntity(entity, 2)

  return (
    <>
      <div className="inspector-section">
        <div className="inspector-entity-title">
          <span className="entity-ref">{entity.reference}</span>
          <span
            className={`badge ${entity.category === 'door' ? 'badge-door' : entity.category === 'window' ? 'badge-window' : 'badge-type'}`}
          >
            {entity.type_name}
          </span>
          {rejected ? (
            <span className="badge badge-stale">Rejected</span>
          ) : entity.verification === 'verified' ? (
            <span className="badge badge-verified">Verified</span>
          ) : (
            <span className="badge badge-unverified">Unverified</span>
          )}
        </div>
        <div className="entity-sub">
          {sheet.full_label} · page {sheet.page_number} · {entity.source}
          {entity.confidence !== null ? ` · score ${entity.confidence.toFixed(2)}` : ''}
        </div>
        <div className="entity-sub" style={{ marginTop: 2 }}>
          Classification: <strong style={{ color: 'var(--ink)' }}>{entity.category}</strong>
          {entity.subtype ? ` · ${entity.subtype}` : ' · no subtype'}
          {entity.tag ? ` · tag ${entity.tag}` : ' · no tag'}
          {entity.boq_item_code ? ` · bill row ${entity.boq_item_code}` : ' · not on a bill row'}
        </div>
      </div>

      <div className="inspector-section">
        <div className="field">
          <label className="field-label" htmlFor={`type-${entity.id}`}>
            Classification
          </label>
          <select
            id={`type-${entity.id}`}
            className="select"
            value={entity.entity_type_id}
            onChange={(event) =>
              selectChange(event, entity.entity_type_id, (value) => onUpdate(entity.id, { entity_type_id: value }))
            }
          >
            {entityTypes
              .filter(
                (type) => (entity.points.length > 1) === (type.category === 'wall' || type.category === 'area'),
              )
              .map((type) => (
                <option key={type.id} value={type.id}>
                  {type.code} · {type.name} ({type.default_unit})
                </option>
              ))}
          </select>
          {entity.boq_assignment === 'auto' ? (
            <div className="entity-sub" style={{ marginTop: 3 }}>
              Auto-placed on {entity.boq_item_code || 'a generated row'}. Changing the class, tag, subtype or a
              confirmed attribute re-groups it automatically.
            </div>
          ) : null}
        </div>

        {isPoint ? (
          <>
            <div className="field">
              <label className="field-label" htmlFor={`tag-${entity.id}`}>
                Tag or mark
              </label>
              <CommitInput
                id={`tag-${entity.id}`}
                value={entity.tag}
                ariaLabel="Occurrence tag or mark"
                placeholder="e.g. D01 (not an ID)"
                maxLength={40}
                onCommit={(tag) => onUpdate(entity.id, { tag })}
              />
            </div>
            <div className="field">
              <label className="field-label" htmlFor={`subtype-${entity.id}`}>
                Subtype
              </label>
              <CommitInput
                id={`subtype-${entity.id}`}
                value={entity.subtype}
                ariaLabel="Occurrence subtype"
                placeholder="e.g. single_swing"
                maxLength={40}
                list="grandee-subtypes"
                onCommit={(subtype) => onUpdate(entity.id, { subtype })}
              />
              <datalist id="grandee-subtypes">
                <option value="single_swing" />
                <option value="double_swing" />
                <option value="sliding" />
                <option value="window_assembly" />
                <option value="multi_panel" />
              </datalist>
            </div>
          </>
        ) : null}

        <div className="field">
          <label className="field-label" htmlFor={`label-${entity.id}`}>
            Reference label
          </label>
          <EditableCell
            id={`label-${entity.id}`}
            value={entity.label}
            ariaLabel="Marker reference label"
            className="input"
            maxLength={100}
            required
            onCommit={(label) => onUpdate(entity.id, { label })}
          />
        </div>

        <div className="field">
          <label className="field-label" htmlFor={`notes-${entity.id}`}>
            Notes
          </label>
          <NotesField
            entityId={entity.id}
            value={entity.notes}
            onCommit={(notes) => onUpdate(entity.id, { notes })}
          />
        </div>

        {entity.points.length > 1 ? (
          <div className="entity-sub">
            {entity.category === 'area' ? 'Area polygon' : 'Wall polyline'} · {entity.points.length} traced points ·
            length and area are not inferred
          </div>
        ) : null}
        <div className="readout-grid">
          <div className="readout">
            <div className="readout-label">
              {entity.points.length > 1 ? 'Centre X (page fraction)' : 'X (page fraction)'}
            </div>
            <div className="readout-value">{entity.x === null ? '—' : entity.x.toFixed(6)}</div>
          </div>
          <div className="readout">
            <div className="readout-label">
              {entity.points.length > 1 ? 'Centre Y (page fraction)' : 'Y (page fraction)'}
            </div>
            <div className="readout-value">{entity.y === null ? '—' : entity.y.toFixed(6)}</div>
          </div>
        </div>
        <div className="entity-sub" style={{ marginTop: 5 }}>
          <MapPin size={10} style={{ display: 'inline', verticalAlign: -1 }} /> Stored against the unrotated page;
          zoom and rotation never move it.
        </div>
      </div>

      <EntityReferenceCard entityId={entity.id} />

      <div className="inspector-section" aria-label="Occurrence corrections">
        <div className="inspector-title" style={{ marginBottom: 6 }}>
          Verification
        </div>
        {rejected ? (
          <>
            <div className="empty-note" style={{ marginBottom: 6 }}>
              Rejected{entity.rejection_reason ? `: ${entity.rejection_reason}` : ' — no reason recorded'}. It stays
              linked as evidence and no longer counts.
              {entity.duplicate_of_id ? ' Merged duplicate of another occurrence.' : ''}
            </div>
            {onRestore ? (
              <button
                type="button"
                className="btn btn-sm"
                disabled={busy}
                onClick={() => onRestore(entity)}
              >
                <RotateCcw size={11} /> Restore to unverified
              </button>
            ) : null}
          </>
        ) : (
          <>
            {entity.verification !== 'verified' && onConfirm ? (
              <div className="verification-actions">
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={busy}
                  onClick={() => onConfirm(entity)}
                >
                  <CheckCircle2 size={11} /> Confirm
                </button>
                {onReject ? (
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy}
                    onClick={() => setRejecting((value) => !value)}
                  >
                    <XCircle size={11} /> Reject…
                  </button>
                ) : null}
              </div>
            ) : (
              <div className="verification-actions">
                {onReject ? (
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy}
                    onClick={() => setRejecting((value) => !value)}
                  >
                    <XCircle size={11} /> Reject…
                  </button>
                ) : null}
                <span className="entity-sub">
                  Confirmed on the drawing{entity.verified_at ? ` · ${new Date(entity.verified_at).toLocaleString('en-GB')}` : ''}
                </span>
              </div>
            )}
            {rejecting && onReject ? (
              <div className="reject-prompt" role="group" aria-label="Reject occurrence">
                <label className="field-label" htmlFor={`reject-reason-${entity.id}`}>
                  Rejection reason
                </label>
                <input
                  id={`reject-reason-${entity.id}`}
                  className="input"
                  autoFocus
                  maxLength={300}
                  placeholder="e.g. not a door, duplicate of D-04"
                  value={reason}
                  onChange={(event) => setReason(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Escape') {
                      event.preventDefault()
                      event.stopPropagation()
                      setRejecting(false)
                      setReason('')
                    } else if (event.key === 'Enter') {
                      event.preventDefault()
                      submitReject()
                    }
                  }}
                />
                <div className="verification-actions" style={{ marginTop: 5 }}>
                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    disabled={busy}
                    onClick={submitReject}
                  >
                    Reject occurrence
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      setRejecting(false)
                      setReason('')
                    }}
                  >
                    Cancel
                  </button>
                </div>
              </div>
            ) : null}
          </>
        )}
      </div>

      {isPoint ? (
        <div className="inspector-section" aria-label="Specification attributes">
          <div className="inspector-title" style={{ marginBottom: 5 }}>
            Specification attributes
          </div>
          <div className="entity-sub" style={{ marginBottom: 6 }}>
            Only confirmed attributes feed generated descriptions and grouping. Unknown attributes are preserved.
          </div>
          <div className="attr-grid">
            {knownAttributeRows(entity.attributes).map((row) => {
              const value = row.attribute?.value ?? ''
              const confirmed = Boolean(row.attribute?.confirmed)
              return (
                <div className="attr-row" key={row.name}>
                  <label className="field-label" htmlFor={`attr-${row.name}-${entity.id}`}>
                    {row.label}
                  </label>
                  <div className="attr-controls">
                    <CommitInput
                      id={`attr-${row.name}-${entity.id}`}
                      value={value}
                      ariaLabel={`${row.label} value`}
                      placeholder={row.placeholder}
                      maxLength={300}
                      onCommit={(next) =>
                        onUpdate(entity.id, {
                          attributes: setAttribute(entity.attributes, row.name, next, confirmed),
                        })
                      }
                    />
                    <label
                      className="attr-confirm"
                      title={
                        value.trim() === ''
                          ? 'Enter a value before confirming it'
                          : `Source: ${row.attribute?.source ?? 'user'}`
                      }
                    >
                      <input
                        type="checkbox"
                        aria-label={`Confirm ${row.label}`}
                        checked={confirmed}
                        disabled={busy || value.trim() === ''}
                        onChange={(event) =>
                          onUpdate(entity.id, {
                            attributes: setAttribute(
                              entity.attributes,
                              row.name,
                              value,
                              event.target.checked,
                            ),
                          })
                        }
                      />
                      <span>Confirmed</span>
                    </label>
                  </div>
                </div>
              )
            })}
          </div>
          {unknownAttributeRows(entity.attributes).length > 0 ? (
            <div className="attr-unknown">
              <div className="field-label">Other recorded attributes</div>
              {unknownAttributeRows(entity.attributes).map((row) => (
                <div className="attr-unknown-row" key={row.name}>
                  <span className="attr-unknown-name">{row.label}</span>
                  <span className="attr-unknown-value" title={row.attribute.value}>
                    {row.attribute.value}
                  </span>
                  <span className="badge badge-type" title={`Source: ${row.attribute.source}`}>
                    {row.attribute.confirmed ? 'confirmed' : 'unconfirmed'}
                  </span>
                </div>
              ))}
            </div>
          ) : null}
          {confirmedAttributesText(entity.attributes) ? (
            <div className="entity-sub" style={{ marginTop: 6 }}>
              Grouping uses: {confirmedAttributesText(entity.attributes)}
            </div>
          ) : null}
        </div>
      ) : null}

      <div className="inspector-section" aria-label="Detection evidence">
        <div className="inspector-title" style={{ marginBottom: 5 }}>
          Detection evidence
        </div>
        <EvidenceList evidence={entity.evidence} />
        <div className="readout-grid" style={{ marginTop: 7 }}>
          <div className="readout">
            <div className="readout-label">Source</div>
            <div className="readout-value">{entity.source}</div>
          </div>
          <div className="readout">
            <div className="readout-label">Confidence</div>
            <div className="readout-value">
              {entity.confidence === null ? '—' : entity.confidence.toFixed(2)}
            </div>
          </div>
          <div className="readout">
            <div className="readout-label">Bill assignment</div>
            <div className="readout-value">{assignmentLabel(entity.boq_assignment)}</div>
          </div>
          <div className="readout">
            <div className="readout-label">Detection key</div>
            <div className="readout-value" title={entity.detection_key}>
              {entity.detection_key ? entity.detection_key.slice(0, 12) : '—'}
            </div>
          </div>
        </div>
      </div>

      <div className="inspector-section" aria-label="Bill row evidence">
        <div className="field">
          <label className="field-label" htmlFor={`link-${entity.id}`}>
            Bill row evidence
          </label>
          <select
            id={`link-${entity.id}`}
            className="select"
            value={entity.boq_item_id ?? ''}
            onChange={(event) =>
              selectChange(event, entity.boq_item_id ?? '', (value) =>
                onUpdate(entity.id, { boq_item_id: value || null }),
              )
            }
          >
            <option value="">Not linked</option>
            {sections.map((section) => (
              <optgroup key={section.id} label={section.title}>
                {section.items.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.code} · {item.description || 'Untitled row'} ({formatQuantity(item.effective_quantity)}{' '}
                    {item.unit})
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
        </div>
        {entity.boq_item_id ? (
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => onUpdate(entity.id, { boq_item_id: null })}
          >
            <Unlink size={11} /> Unlink from bill row
          </button>
        ) : (
          <div className="empty-note">
            {activeItem
              ? 'This marker is not counted. Use “Link this marker” below to add it to the selected row.'
              : 'This marker is not counted. Select a bill row, then link it here.'}
          </div>
        )}
      </div>

      {isPoint && !rejected && (onBeginMerge || onSplit) ? (
        <div className="inspector-section" aria-label="Merge and split">
          <div className="inspector-title" style={{ marginBottom: 6 }}>
            Duplicates and splits
          </div>
          {onBeginMerge ? (
            <>
              <button
                type="button"
                className="btn btn-sm"
                disabled={busy || mergePickActive}
                onClick={() => onBeginMerge(entity)}
              >
                <GitMerge size={11} /> Merge with another occurrence…
              </button>
              <div className="entity-sub" style={{ marginTop: 4, marginBottom: 8 }}>
                {mergePickActive
                  ? 'Pick a second occurrence on the drawing · Esc cancels'
                  : 'Pick a second occurrence on the drawing. It becomes a rejected duplicate kept as evidence.'}
              </div>
            </>
          ) : null}
          {onSplit ? (
            <>
              <div className="split-row">
                <label className="field-label" htmlFor={`split-parts-${entity.id}`}>
                  Split into parts
                </label>
                <select
                  id={`split-parts-${entity.id}`}
                  className="select"
                  value={splitParts}
                  onChange={(event) => setSplitParts(Number(event.target.value))}
                >
                  {[2, 3, 4].map((parts) => (
                    <option key={parts} value={parts}>
                      {parts} parts
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={busy}
                  onClick={() => onSplit(entity, { parts: splitParts })}
                >
                  <Scissors size={11} /> Split
                </button>
              </div>
              <div className="split-row">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={busy || !boxSplit}
                  title="Split the symbol's bounding box into two along its longer side"
                  onClick={() => boxSplit && onSplit(entity, { bboxes: boxSplit })}
                >
                  <Scissors size={11} /> Split bbox in 2
                </button>
                <span className="entity-sub">
                  {entity.bbox && entity.bbox.length === 4
                    ? `bbox [${entity.bbox.map((value) => value.toFixed(3)).join(', ')}]`
                    : 'Uses the default box around the marker'}
                </span>
              </div>
              <div className="entity-sub" style={{ marginTop: 5 }}>
                Splitting adds {splitParts - 1} new occurrence{splitParts - 1 === 1 ? '' : 's'} copying class, tag
                and assignment; the bill row quantity grows.
              </div>
            </>
          ) : null}
        </div>
      ) : null}

      <div className="inspector-section">
        <button type="button" className="btn btn-danger" onClick={() => onRequestDelete(entity)}>
          <Trash2 size={12} /> Remove marker
        </button>
      </div>
    </>
  )
}

/**
 * Text input that commits on blur / Enter and reverts on Escape. Used for
 * tags, subtypes and attribute values that are not part of the bill grid.
 */
function CommitInput({
  id,
  value,
  onCommit,
  ariaLabel,
  placeholder,
  maxLength,
  list,
}: {
  id?: string
  value: string
  onCommit: (value: string) => unknown
  ariaLabel: string
  placeholder?: string
  maxLength?: number
  list?: string
}) {
  const [draft, setDraft] = useState(value)
  const latestValue = useRef(value)
  const pending = useRef<string | null>(null)
  const cancelling = useRef(false)

  // A new server value replaces the draft. Adjusting state during render
  // avoids a second paint with stale text; the refs sync in the effect below.
  const [lastValue, setLastValue] = useState(value)
  if (lastValue !== value) {
    setLastValue(value)
    setDraft(value)
  }
  useEffect(() => {
    latestValue.current = value
    pending.current = null
  }, [value])

  const commit = () => {
    if (cancelling.current) {
      cancelling.current = false
      return
    }
    if (draft === value || draft === pending.current) return
    pending.current = draft
    const result = onCommit(draft)
    if (result && typeof (result as Promise<unknown>).then === 'function') {
      ;(result as Promise<unknown>).then(
        () => {
          window.setTimeout(() => {
            if (pending.current === draft && latestValue.current !== draft) {
              pending.current = null
              setDraft(latestValue.current)
            }
          }, 1500)
        },
        () => {
          pending.current = null
          setDraft(latestValue.current)
        },
      )
    }
  }

  return (
    <input
      id={id}
      type="text"
      className="input"
      value={draft}
      placeholder={placeholder}
      maxLength={maxLength}
      list={list}
      aria-label={ariaLabel}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => {
        if (event.key === 'Enter') {
          event.preventDefault()
          commit()
          event.currentTarget.blur()
        } else if (event.key === 'Escape') {
          event.preventDefault()
          event.stopPropagation()
          cancelling.current = true
          setDraft(value)
          event.currentTarget.blur()
          cancelling.current = false
        }
      }}
    />
  )
}

function NotesField({
  entityId,
  value,
  onCommit,
}: {
  entityId: string
  value: string
  onCommit: (value: string) => unknown
}) {
  const [draft, setDraft] = useState(value)
  const cancelling = useRef(false)
  useEffect(() => setDraft(value), [value])
  return (
    <textarea
      id={`notes-${entityId}`}
      className="textarea"
      value={draft}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => {
        if (cancelling.current) {
          cancelling.current = false
          return
        }
        if (draft !== value) onCommit(draft)
      }}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.stopPropagation()
          cancelling.current = true
          setDraft(value)
          event.currentTarget.blur()
          cancelling.current = false
        }
      }}
    />
  )
}

function ItemCard({
  item,
  summary,
  onVerifyItem,
  onOpenSheet,
  onSelectItem,
  linkAction,
}: {
  item: BOQItem
  summary: ItemSummary | undefined
  onVerifyItem: (itemId: string) => void
  onOpenSheet: (sheetId: string) => void
  onSelectItem: (itemId: string | null) => void
  linkAction: React.ReactNode
}) {
  return (
    <div className="inspector-section">
      <div className="inspector-title" style={{ marginBottom: 5 }}>
        Selected bill row
      </div>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 6 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <button
            type="button"
            className="entity-ref"
            style={{ background: 'none', border: 0, padding: 0, textAlign: 'left' }}
            onClick={() => onSelectItem(item.id)}
            title="Focus this row in the bill"
          >
            {item.code || 'Row'}
          </button>
          <div style={{ fontSize: 11.5, lineHeight: 1.35, marginTop: 1 }}>
            {item.description || 'Untitled row'}
          </div>
        </div>
        <VerificationBadge state={item.verification_state} />
      </div>

      <div className="readout-grid" style={{ marginTop: 8 }}>
        <div className="readout">
          <div className="readout-label">Quantity</div>
          <div className="readout-value">
            {formatQuantity(item.effective_quantity)} {item.unit}
          </div>
        </div>
        <div className="readout">
          <div className="readout-label">Linked / derived</div>
          <div className="readout-value">
            {item.linked_count} / {formatQuantity(item.derived_quantity)}
          </div>
        </div>
        <div className="readout">
          <div className="readout-label">Rate</div>
          <div className="readout-value">{item.rate ?? '—'}</div>
        </div>
        <div className="readout">
          <div className="readout-label">Amount</div>
          <div className="readout-value">{item.amount ?? '—'}</div>
        </div>
      </div>

      {item.confirmed_count > 0 || item.pending_count > 0 || item.rejected_count > 0 ? (
        <div className="entity-sub" style={{ marginTop: 6 }}>
          {item.confirmed_count} confirmed · {item.pending_count} pending
          {item.rejected_count > 0 ? ` · ${item.rejected_count} rejected` : ''}
        </div>
      ) : null}

      {item.override_quantity !== null ? (
        <div className="badge badge-stale" style={{ marginTop: 7, height: 'auto', padding: '3px 6px' }}>
          Override {formatQuantity(item.override_quantity)} · {item.override_reason || 'no reason'}
        </div>
      ) : null}

      {summary?.sheets.length ? (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 8 }}>
          {summary.sheets.map((sheet) => (
            <button
              key={sheet.sheet_id}
              type="button"
              className="sheet-chip"
              onClick={() => onOpenSheet(sheet.sheet_id)}
              title={`${sheet.drawing_title} · ${sheet.sheet_label}`}
            >
              {sheet.sheet_label} <strong>{sheet.count}</strong>
            </button>
          ))}
        </div>
      ) : (
        <div className="empty-note" style={{ marginTop: 7 }}>
          No markers linked yet. Mark a door or window on the drawing with this row active.
        </div>
      )}

      <div style={{ display: 'flex', gap: 5, marginTop: 9, flexWrap: 'wrap' }}>
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => onVerifyItem(item.id)}
          disabled={item.verification_state === 'verified'}
        >
          <CheckCircle2 size={11} /> Verify count
        </button>
        {linkAction}
      </div>

      {item.adjustments.length > 0 ? (
        <div style={{ marginTop: 10 }}>
          <div className="inspector-title" style={{ marginBottom: 4 }}>
            <History size={10} style={{ display: 'inline', verticalAlign: -1 }} /> Adjustments
          </div>
          <div style={{ display: 'grid', gap: 4 }}>
            {item.adjustments.slice(0, 4).map((adjustment) => (
              <div key={adjustment.id} className="empty-note" style={{ fontSize: 10 }}>
                <span style={{ color: 'var(--ink)', fontWeight: 600 }}>{adjustment.kind}</span> ·{' '}
                {adjustment.previous_value ?? '—'} → {adjustment.new_value ?? '—'}
                {adjustment.reason ? ` · ${adjustment.reason}` : ''}
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  )
}

export function InspectorHint() {
  return (
    <div className="empty-note">
      <Info size={11} style={{ display: 'inline', verticalAlign: -1 }} /> Select a marker on the drawing or a bill row
      to inspect its evidence.
    </div>
  )
}
