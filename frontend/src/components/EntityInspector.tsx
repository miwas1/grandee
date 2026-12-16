import { useEffect, useRef, useState } from 'react'
import {
  CheckCircle2,
  History,
  Info,
  Link2,
  MapPin,
  Trash2,
  Unlink,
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
import { EntityReferenceCard } from './EntityReferenceCard'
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
}: EntityInspectorProps) {
  return (
    <aside className="inspector" aria-label="Selection properties">
      <div className="inspector-head">
        <span className="inspector-title">{entity ? 'Marker' : activeItem ? 'Bill row' : 'Properties'}</span>
        {entity ? (
          <span className={`badge ${entity.category === 'door' ? 'badge-door' : entity.category === 'window' ? 'badge-window' : 'badge-type'}`}>
            {entity.type_code}
          </span>
        ) : null}
      </div>

      <div className="inspector-scroll">
        {entity ? (
          <EntityFields
            entity={entity}
            sheet={sheet}
            entityTypes={entityTypes}
            sections={sections}
            activeItem={activeItem}
            onUpdate={onUpdate}
            onRequestDelete={onRequestDelete}
          />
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
              <strong style={{ color: 'var(--ink)' }}>{drawing?.title || drawing?.original_filename || sheet.full_label}</strong>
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
            <span>Walls and areas: click points, <kbd>Enter</kbd> or double-click finishes, <kbd>Backspace</kbd> removes a point</span>
            <span>
              <kbd>Ctrl</kbd>+<kbd>Z</kbd> undo · <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>Z</kbd> redo
            </span>
            <span>
              <kbd>Esc</kbd> cancel tool or selection · <kbd>Del</kbd> remove marker
            </span>
            <span>Drag a marker to move it. Drag the sheet to pan; ctrl+wheel to zoom.</span>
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
}: {
  entity: Entity
  sheet: Sheet
  entityTypes: EntityType[]
  sections: BOQSection[]
  activeItem: BOQItem | null
  onUpdate: EntityInspectorProps['onUpdate']
  onRequestDelete: (entity: Entity) => void
}) {
  return (
    <>
      <div className="inspector-section">
        <div className="inspector-entity-title">
          <span className="entity-ref">{entity.reference}</span>
          <span className={`badge ${entity.category === 'door' ? 'badge-door' : entity.category === 'window' ? 'badge-window' : 'badge-type'}`}>
            {entity.type_name}
          </span>
        </div>
        <div className="entity-sub">
          {sheet.full_label} · page {sheet.page_number} · {entity.source}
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
              .filter((type) => (entity.points.length > 1) === (type.category === 'wall' || type.category === 'area'))
              .map((type) => (
              <option key={type.id} value={type.id}>
                {type.code} · {type.name} ({type.default_unit})
              </option>
            ))}
          </select>
        </div>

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
            <div className="readout-label">{entity.points.length > 1 ? 'Centre X (page fraction)' : 'X (page fraction)'}</div>
            <div className="readout-value">{entity.x === null ? '—' : entity.x.toFixed(6)}</div>
          </div>
          <div className="readout">
            <div className="readout-label">{entity.points.length > 1 ? 'Centre Y (page fraction)' : 'Y (page fraction)'}</div>
            <div className="readout-value">{entity.y === null ? '—' : entity.y.toFixed(6)}</div>
          </div>
        </div>
        <div className="entity-sub" style={{ marginTop: 5 }}>
          <MapPin size={10} style={{ display: 'inline', verticalAlign: -1 }} /> Stored against the unrotated page;
          zoom and rotation never move it.
        </div>
      </div>

      <EntityReferenceCard entityId={entity.id} />

      <div className="inspector-section">
        <div className="field">
          <label className="field-label" htmlFor={`link-${entity.id}`}>
            Bill row evidence
          </label>
          <select
            id={`link-${entity.id}`}
            className="select"
            value={entity.boq_item_id ?? ''}
            onChange={(event) =>
              selectChange(event, entity.boq_item_id ?? '', (value) => onUpdate(entity.id, { boq_item_id: value || null }))
            }
          >
            <option value="">Not linked</option>
            {sections.map((section) => (
              <optgroup key={section.id} label={section.title}>
                {section.items.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.code} · {item.description || 'Untitled row'} ({formatQuantity(item.effective_quantity)} {item.unit})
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

        <div className="field" style={{ marginTop: 8 }}>
          <label className="field-label" htmlFor={`verify-${entity.id}`}>
            Marker verification
          </label>
          <select
            id={`verify-${entity.id}`}
            className="select"
            value={entity.verification}
            onChange={(event) =>
              selectChange(event, entity.verification, (value) => onUpdate(entity.id, { verification: value }))
            }
          >
            <option value="unverified">Unverified</option>
            <option value="verified">Verified on drawing</option>
            <option value="rejected">Rejected</option>
          </select>
        </div>
      </div>

      <div className="inspector-section">
        <button type="button" className="btn btn-danger" onClick={() => onRequestDelete(entity)}>
          <Trash2 size={12} /> Remove marker
        </button>
      </div>
    </>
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
