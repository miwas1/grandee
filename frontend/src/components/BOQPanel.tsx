import { Fragment, useCallback, useEffect, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  CheckCircle2,
  Layers,
  ListPlus,
  Plus,
  SlidersHorizontal,
  Trash2,
} from 'lucide-react'

import { api } from '../api/client'
import { queryKeys, useInvalidateWorkspace, useItemSummary } from '../api/queries'
import type { BOQ, BOQItem, BOQSection, EntityReferences, Project } from '../api/types'
import { summaryLine } from '../lib/references'
import { IssueReferencesButton, ItemReferenceList } from './BOQReferences'
import { formatAmount, formatQuantity } from '../lib/coordinates'
import { nextItemCode } from '../lib/bill'
import { handled } from '../lib/async'
import {
  ConfirmDialog,
  EditableCell,
  EmptyState,
  ErrorBanner,
  VerificationBadge,
  type ToastKind,
} from './ui'

interface BOQPanelProps {
  project: Project
  boq: BOQ | undefined
  loading: boolean
  error: string | null
  onRetry: () => void
  selectedItemId: string | null
  onSelectItem: (itemId: string | null) => void
  onOpenSheet: (sheetId: string) => void
  notify: (message: string, kind?: ToastKind) => void
  width: number
  focusRequest?: number
  onOpenReference: (row: EntityReferences) => void
}

export function BOQPanel({
  project,
  boq,
  loading,
  error,
  onRetry,
  selectedItemId,
  onSelectItem,
  onOpenSheet,
  notify,
  width,
  focusRequest = 0,
  onOpenReference,
}: BOQPanelProps) {
  const queryClient = useQueryClient()
  const invalidate = useInvalidateWorkspace(project.id)
  const [editingQty, setEditingQty] = useState<string | null>(null)
  // A newly created row whose description should take focus when rendered.
  const [focusItemId, setFocusItemId] = useState<string | null>(null)
  const clearFocusItem = useCallback(() => setFocusItemId(null), [])
  const [pendingDelete, setPendingDelete] = useState<
    { kind: 'item' | 'section'; id: string; label: string } | null
  >(null)

  const summaryQuery = useItemSummary(selectedItemId)

  // Keep the selected row visible when it is chosen from the drawing.
  useEffect(() => {
    if (!selectedItemId) return
    const row = window.document.querySelector<HTMLElement>(`[data-item-id="${selectedItemId}"]`)
    row?.scrollIntoView({ block: 'nearest' })
  }, [selectedItemId, focusRequest])

  const onError = (cause: unknown) =>
    notify(cause instanceof Error ? cause.message : 'The change could not be saved.', 'error')

  const updateItem = useMutation({
    mutationFn: ({ itemId, patch }: { itemId: string; patch: Parameters<typeof api.updateItem>[1] }) =>
      api.updateItem(itemId, patch),
    onSuccess: () => {
      invalidate()
    },
    onError,
  })

  const createSection = useMutation({
    mutationFn: () =>
      api.createSection(project.id, {
        code: String((boq?.sections.length ?? 0) + 1),
        title: 'New section',
        sort_order: boq?.sections.length ?? 0,
      }),
    onSuccess: () => {
      invalidate()
      notify('Section added. Rename it in place.', 'info')
    },
    onError,
  })

  const updateSection = useMutation({
    mutationFn: ({ sectionId, patch }: { sectionId: string; patch: { code?: string; title?: string } }) =>
      api.updateSection(sectionId, patch),
    onSuccess: invalidate,
    onError,
  })

  const createItem = useMutation({
    mutationFn: (section: BOQSection) =>
      api.createItem(section.id, {
        code: nextItemCode(section),
        description: '',
        unit: 'No.',
        rate: null,
        sort_order: section.items.reduce((max, row) => Math.max(max, row.sort_order + 1), 0),
      }),
    onSuccess: async (item) => {
      setEditingQty(null)
      onSelectItem(item.id)
      // Only the bill is needed to show the new row; focus it as soon as it is
      // there rather than waiting for every workspace query.
      setFocusItemId(item.id)
      await queryClient.invalidateQueries({ queryKey: queryKeys.boq(project.id) })
      void invalidate()
    },
    onError,
  })

  const verifyItem = useMutation({
    mutationFn: (itemId: string) => api.verifyItem(itemId),
    onSuccess: () => {
      invalidate()
      notify('Quantity verified against the linked evidence.', 'info')
    },
    onError,
  })

  const deleteMutation = useMutation({
    mutationFn: async (target: { kind: 'item' | 'section'; id: string }) => {
      if (target.kind === 'item') return api.deleteItem(target.id)
      return api.deleteSection(target.id)
    },
    onSuccess: () => {
      if (pendingDelete?.kind === 'item' && pendingDelete.id === selectedItemId) onSelectItem(null)
      if (pendingDelete?.kind === 'section' && selectedItemId) {
        const section = boq?.sections.find((row) => row.id === pendingDelete.id)
        if (section?.items.some((item) => item.id === selectedItemId)) onSelectItem(null)
      }
      setPendingDelete(null)
      invalidate()
      queryClient.invalidateQueries({ queryKey: ['item-summary'] })
      notify('Removed. Linked markers remain on the drawing.', 'info')
    },
    onError: (cause) => {
      setPendingDelete(null)
      onError(cause)
    },
  })

  const sections = boq?.sections ?? []
  const totalLinked = sections.reduce(
    (sum, section) => sum + section.items.reduce((inner, item) => inner + item.linked_count, 0),
    0,
  )

  return (
    <section className="bill-panel" style={{ width }} aria-label="Bill of quantities">
      <div className="bill-head">
        <div className="bill-head-top">
          <div style={{ minWidth: 0 }}>
            <h1 className="bill-title">Bill of quantities</h1>
            <div className="bill-meta">
              {project.name}
              {project.location ? ` · ${project.location}` : ''}
            </div>
          </div>
          <div className="bill-total-box">
            <div className="bill-total-label">Total ({project.currency})</div>
            <div className="bill-total">{formatAmount(boq?.total ?? null)}</div>
          </div>
        </div>
        <div className="bill-actions">
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => createSection.mutate()}
            disabled={createSection.isPending}
          >
            <Plus size={13} /> Section
          </button>
          <span style={{ fontSize: 10.5, color: 'var(--muted)' }}>
            {boq?.item_count ?? 0} rows · {totalLinked} linked occurrence{totalLinked === 1 ? '' : 's'}
          </span>
          <span style={{ flex: 1 }} />
          <IssueReferencesButton projectId={project.id} notify={notify} />
          {boq?.incomplete ? (
            <span className="badge badge-stale" title="One or more rows have no rate">
              <AlertTriangle size={10} /> Rate missing
            </span>
          ) : null}
        </div>
      </div>

      <div className="boq-head" role="row">
        <div role="columnheader">No.</div>
        <div role="columnheader">Description</div>
        <div role="columnheader">Unit</div>
        <div className="h-num" role="columnheader">
          Qty
        </div>
        <div className="h-num" role="columnheader">
          Rate
        </div>
        <div className="h-num" role="columnheader">
          Amount
        </div>
        <div aria-hidden="true" />
      </div>

      <div className="boq-scroll" role="table" aria-label="Bill rows" data-grid-scope>
        {loading ? (
          <div style={{ padding: 12, display: 'grid', gap: 8 }}>
            {Array.from({ length: 6 }).map((_, index) => (
              <div key={index} className="skeleton" style={{ height: 30 }} />
            ))}
          </div>
        ) : null}

        {error ? <ErrorBanner message={error} onRetry={onRetry} /> : null}

        {!loading && !error && sections.length === 0 ? (
          <EmptyState
            icon={<Layers size={19} />}
            title="No bill rows yet"
            description="Add a section, then a row for each measured item. Link drawing markers to the row and its quantity follows automatically."
            action={
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => createSection.mutate()}
                disabled={createSection.isPending}
              >
                <Plus size={13} /> Add first section
              </button>
            }
          />
        ) : null}

        {sections.map((section) => (
          <Fragment key={section.id}>
            <div className="section-row" role="row">
              <EditableCell
                value={section.code}
                ariaLabel={`Code for section ${section.title}`}
                className="section-code"
                maxLength={30}
                onCommit={(code) => handled(updateSection.mutateAsync({ sectionId: section.id, patch: { code } }))}
              />
              <EditableCell
                value={section.title}
                ariaLabel={`Title for section ${section.code || ''}`.trim()}
                className="section-title"
                maxLength={200}
                required
                onCommit={(title) => handled(updateSection.mutateAsync({ sectionId: section.id, patch: { title } }))}
              />
              <span className="section-subtotal">{formatAmount(section.subtotal)}</span>
              <div className="section-actions">
                <button
                  type="button"
                  className="icon-btn"
                  title="Add bill row"
                  aria-label={`Add bill row to ${section.title}`}
                  disabled={createItem.isPending}
                  onClick={() => createItem.mutate(section)}
                >
                  <ListPlus size={14} />
                </button>
                <button
                  type="button"
                  className="icon-btn danger"
                  title="Delete section"
                  aria-label={`Delete section ${section.title}`}
                  onClick={() =>
                    setPendingDelete({ kind: 'section', id: section.id, label: section.title })
                  }
                >
                  <Trash2 size={13} />
                </button>
              </div>
            </div>

            {section.items.length === 0 ? (
              <div className="row-detail" style={{ paddingLeft: 48, color: 'var(--muted)' }}>
                No rows in this section yet.
              </div>
            ) : null}

            {section.items.map((item) => (
              <Fragment key={item.id}>
                <ItemRow
                  item={item}
                  focusDescription={item.id === focusItemId}
                  onDescriptionFocused={clearFocusItem}
                  selected={item.id === selectedItemId}
                  onSelect={() => onSelectItem(item.id)}
                  onEditQuantity={() => {
                    onSelectItem(item.id)
                    setEditingQty((current) => (current === item.id ? null : item.id))
                  }}
                  onUpdate={(patch) => handled(updateItem.mutateAsync({ itemId: item.id, patch }))}
                  onDelete={() =>
                    setPendingDelete({
                      kind: 'item',
                      id: item.id,
                      label: item.description || item.code || 'this row',
                    })
                  }
                />

                {item.id === selectedItemId ? (
                  <div className="row-detail">
                    <VerificationBadge state={item.verification_state} />
                    <span>
                      <strong style={{ fontFamily: 'var(--mono)', color: 'var(--ink)' }}>
                        {item.linked_count}
                      </strong>{' '}
                      linked
                    </span>
                    {summaryQuery.data?.sheets.map((sheet) => (
                      <button
                        key={sheet.sheet_id}
                        type="button"
                        className="sheet-chip"
                        onClick={() => onOpenSheet(sheet.sheet_id)}
                        title={`Open ${sheet.drawing_title} · ${sheet.sheet_label}`}
                      >
                        {sheet.sheet_label} <strong>{sheet.count}</strong>
                      </button>
                    ))}
                    {item.override_quantity !== null ? (
                      <span className="badge badge-stale">
                        Override {formatQuantity(item.override_quantity)}
                      </span>
                    ) : null}
                    <span style={{ flex: 1 }} />
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setEditingQty(editingQty === item.id ? null : item.id)}
                    >
                      <SlidersHorizontal size={11} /> Quantity
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => verifyItem.mutate(item.id)}
                      disabled={verifyItem.isPending || item.verification_state === 'verified'}
                    >
                      <CheckCircle2 size={11} /> Verify
                    </button>
                  </div>
                ) : null}

                {item.id === selectedItemId ? (
                  <ItemReferenceList itemId={item.id} onOpenReference={onOpenReference} notify={notify} />
                ) : null}

                {editingQty === item.id ? (
                  <QuantityEditor
                    item={item}
                    onCancel={() => setEditingQty(null)}
                    onSave={async (patch) => {
                      await updateItem.mutateAsync({ itemId: item.id, patch })
                      setEditingQty(null)
                    }}
                  />
                ) : null}
              </Fragment>
            ))}
          </Fragment>
        ))}
      </div>

      <div className="bill-footer">
        <span>
          {boq?.item_count ?? 0} rows · {totalLinked} linked occurrences
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
          {boq?.incomplete ? <span className="badge badge-stale">Incomplete rates</span> : null}
          <span className="footer-total">
            {project.currency} {formatAmount(boq?.total ?? null)}
          </span>
        </span>
      </div>

      {pendingDelete ? (
        <ConfirmDialog
          title={pendingDelete.kind === 'item' ? 'Delete bill row?' : 'Delete section?'}
          description={
            pendingDelete.kind === 'item'
              ? `“${pendingDelete.label}” will be removed. Its linked drawing markers are kept and become unlinked. This cannot be undone.`
              : `“${pendingDelete.label}” and every row inside it will be removed. Drawing markers are kept. This cannot be undone.`
          }
          confirmLabel="Delete"
          busy={deleteMutation.isPending}
          onCancel={() => setPendingDelete(null)}
          onConfirm={() => deleteMutation.mutate({ kind: pendingDelete.kind, id: pendingDelete.id })}
        />
      ) : null}
    </section>
  )
}

function ItemRow({
  item,
  focusDescription,
  onDescriptionFocused,
  selected,
  onSelect,
  onEditQuantity,
  onUpdate,
  onDelete,
}: {
  item: BOQItem
  focusDescription: boolean
  onDescriptionFocused: () => void
  selected: boolean
  onSelect: () => void
  onEditQuantity: () => void
  onUpdate: (patch: Parameters<typeof api.updateItem>[1]) => Promise<unknown>
  onDelete: () => void
}) {
  return (
    <div
      className={`boq-row${selected ? ' selected' : ''}`}
      role="row"
      aria-selected={selected}
      onClick={onSelect}
      onKeyDown={(event) => {
        if (event.key === 'Enter' && event.target === event.currentTarget) onSelect()
      }}
      tabIndex={-1}
      data-item-id={item.id}
    >
      <div className="cell" role="cell">
        <EditableCell
          value={item.code}
          ariaLabel={`Item number for ${item.description || 'bill row'}`}
          maxLength={30}
          gridColumn="code"
          onCommit={(code) => onUpdate({ code })}
        />
      </div>
      <div className="cell" role="cell">
        <EditableCell
          value={item.description}
          ariaLabel={`Description for item ${item.code || ''}`}
          placeholder="Describe the work"
          maxLength={500}
          gridColumn="description"
          autoFocus={focusDescription}
          onAutoFocused={onDescriptionFocused}
          onCommit={(description) => onUpdate({ description })}
        />
        {item.references && (item.references.texts.length || item.references.missing) ? (
          <div
            className={`row-refs${item.references.review ? ' review' : ''}`}
            title={item.references.texts.join('\n')}
          >
            {item.references.review ? <AlertTriangle size={9} aria-label="references need review" /> : null}
            {summaryLine(item.references)}
            {item.references.generated ? <span className="badge badge-ref">REF</span> : null}
          </div>
        ) : null}
      </div>
      <div className="cell" role="cell">
        <EditableCell
          value={item.unit}
          ariaLabel={`Unit for item ${item.code || ''}`}
          maxLength={20}
          required
          gridColumn="unit"
          onCommit={(unit) => onUpdate({ unit })}
        />
      </div>
      <div className="cell cell-qty" role="cell">
        <button
          type="button"
          className={`qty-button${item.override_quantity !== null ? ' overridden' : ''}`}
          onClick={(event) => {
            event.stopPropagation()
            onEditQuantity()
          }}
          aria-label={`Edit quantity for ${item.description || 'bill row'}. Current ${formatQuantity(item.effective_quantity)} ${item.unit}`}
          title={
            item.override_quantity !== null
              ? `Override ${formatQuantity(item.override_quantity)} · derived ${formatQuantity(item.derived_quantity)}`
              : `Derived from ${item.linked_count} linked occurrence(s)`
          }
        >
          {item.linked_count > 0 || item.quantity_adjustment !== '0.000' ? <span className="qty-dot" /> : null}
          {formatQuantity(item.effective_quantity)}
        </button>
      </div>
      <div className="cell cell-num" role="cell">
        <EditableCell
          value={item.rate ?? ''}
          ariaLabel={`Rate for item ${item.code || ''}`}
          placeholder="—"
          inputMode="decimal"
          gridColumn="rate"
          onCommit={(rate) => onUpdate({ rate: rate.trim() === '' ? null : rate.trim() })}
        />
      </div>
      <div className="cell cell-amount" role="cell" title={item.amount === null ? 'No rate entered' : undefined}>
        {formatAmount(item.amount)}
      </div>
      <div className="row-actions" role="cell">
        <button
          type="button"
          className="icon-btn danger"
          aria-label={`Delete ${item.description || 'bill row'}`}
          title="Delete row"
          onClick={(event) => {
            event.stopPropagation()
            onDelete()
          }}
        >
          <Trash2 size={12} />
        </button>
      </div>
    </div>
  )
}

function QuantityEditor({
  item,
  onCancel,
  onSave,
}: {
  item: BOQItem
  onCancel: () => void
  onSave: (patch: Parameters<typeof api.updateItem>[1]) => Promise<unknown>
}) {
  const [saving, setSaving] = useState(false)
  const [adjustment, setAdjustment] = useState(
    item.quantity_adjustment === '0.000' ? '' : item.quantity_adjustment,
  )
  const [adjustmentReason, setAdjustmentReason] = useState(item.adjustment_reason)
  const [override, setOverride] = useState(item.override_quantity ?? '')
  const [overrideReason, setOverrideReason] = useState(item.override_reason)
  const [localError, setLocalError] = useState<string | null>(null)

  const save = async (patch: Parameters<typeof api.updateItem>[1]) => {
    setSaving(true)
    setLocalError(null)
    try {
      await onSave(patch)
    } catch (cause) {
      // Keep the editor open with the user's input so nothing typed is lost.
      setLocalError(cause instanceof Error ? cause.message : 'The quantity could not be saved.')
    } finally {
      setSaving(false)
    }
  }

  const submit = () => {
    const adjustmentValue = adjustment.trim()
    const overrideValue = override.trim()
    if (adjustmentValue !== '' && !Number.isFinite(Number(adjustmentValue.replace(/,/g, '')))) {
      setLocalError('The adjustment must be a number.')
      return
    }
    if (overrideValue !== '' && !Number.isFinite(Number(overrideValue.replace(/,/g, '')))) {
      setLocalError('The override must be a number.')
      return
    }
    if (overrideValue !== '' && overrideReason.trim() === '') {
      setLocalError('A reason is required when overriding the linked count.')
      return
    }
    if (adjustmentValue !== '' && Number(adjustmentValue) !== 0 && adjustmentReason.trim() === '') {
      setLocalError('Explain the adjustment so it stays auditable.')
      return
    }
    if (overrideValue !== '' && Number(overrideValue) < 0) {
      setLocalError('An override quantity cannot be negative.')
      return
    }
    void save({
      quantity_adjustment: adjustmentValue === '' ? '0' : adjustmentValue,
      adjustment_reason: adjustmentReason.trim(),
      override_quantity: overrideValue === '' ? null : overrideValue,
      override_reason: overrideReason.trim(),
      reason: overrideValue !== '' ? overrideReason.trim() : adjustmentReason.trim(),
    })
  }

  return (
    <div
      className="quantity-editor"
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.preventDefault()
          event.stopPropagation()
          onCancel()
        } else if (event.key === 'Enter' && (event.target as HTMLElement).tagName === 'INPUT') {
          event.preventDefault()
          submit()
        }
      }}
      role="group"
      aria-label={`Quantity for ${item.description || item.code || 'bill row'}`}
    >
      <div className="qe-summary">
        <span>
          Linked <strong>{item.linked_count}</strong>
        </span>
        <span>
          Derived <strong>{formatQuantity(item.derived_quantity)}</strong>
        </span>
        <span>
          Effective <strong>{formatQuantity(item.effective_quantity)}</strong>
        </span>
        <span style={{ marginLeft: 'auto' }}>Unit {item.unit}</span>
      </div>
      <div>
        <label className="field-label" htmlFor={`adj-${item.id}`}>
          Adjustment (+ / −)
        </label>
        <input
          id={`adj-${item.id}`}
          className="input"
          inputMode="decimal"
          value={adjustment}
          placeholder="0"
          onChange={(event) => setAdjustment(event.target.value)}
        />
      </div>
      <div>
        <label className="field-label" htmlFor={`adj-reason-${item.id}`}>
          Adjustment reason
        </label>
        <input
          id={`adj-reason-${item.id}`}
          className="input"
          value={adjustmentReason}
          placeholder="e.g. frame allowance"
          onChange={(event) => setAdjustmentReason(event.target.value)}
        />
      </div>
      <div>
        <label className="field-label" htmlFor={`override-${item.id}`}>
          Override quantity
        </label>
        <input
          id={`override-${item.id}`}
          className="input"
          inputMode="decimal"
          value={override}
          placeholder="Leave blank to use derived"
          onChange={(event) => setOverride(event.target.value)}
        />
      </div>
      <div>
        <label className="field-label" htmlFor={`override-reason-${item.id}`}>
          Override reason (required)
        </label>
        <input
          id={`override-reason-${item.id}`}
          className="input"
          value={overrideReason}
          placeholder="Why the measured count differs"
          onChange={(event) => setOverrideReason(event.target.value)}
        />
      </div>
      {localError ? (
        <div className="qe-wide badge badge-stale" role="alert" style={{ height: 'auto', padding: '4px 7px' }}>
          <AlertTriangle size={11} /> {localError}
        </div>
      ) : null}
      <div className="qe-actions">
        {item.override_quantity !== null ? (
          <button
            type="button"
            className="btn btn-sm"
            disabled={saving}
            onClick={() =>
              void save({
                override_quantity: null,
                override_reason: '',
                quantity_adjustment: adjustment.trim() === '' ? '0' : adjustment.trim(),
                adjustment_reason: adjustmentReason.trim(),
                reason: 'Override removed',
              })
            }
          >
            Clear override
          </button>
        ) : null}
        <span style={{ flex: 1 }} />
        <button type="button" className="btn btn-sm" onClick={onCancel}>
          Cancel
        </button>
        <button type="button" className="btn btn-sm btn-primary" onClick={submit} disabled={saving}>
          {saving ? 'Saving…' : 'Save quantity'}
        </button>
      </div>
    </div>
  )
}
