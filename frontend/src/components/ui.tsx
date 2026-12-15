import { useEffect, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, CircleDashed, X } from 'lucide-react'

export type ToastKind = 'info' | 'error'

export interface ToastMessage {
  id: number
  message: string
  kind: ToastKind
}

export function ToastStack({
  toasts,
  onDismiss,
}: {
  toasts: ToastMessage[]
  onDismiss: (id: number) => void
}) {
  return (
    <div className="toast-stack" role="status" aria-live="polite">
      {toasts.map((toast) => (
        <div key={toast.id} className={`toast ${toast.kind === 'error' ? 'error' : 'info'}`}>
          {toast.kind === 'error' ? (
            <AlertTriangle size={14} style={{ flexShrink: 0, marginTop: 1 }} />
          ) : (
            <CheckCircle2 size={14} style={{ flexShrink: 0, marginTop: 1 }} />
          )}
          <span>{toast.message}</span>
          <button
            type="button"
            className="toast-close"
            onClick={() => onDismiss(toast.id)}
            aria-label="Dismiss message"
          >
            <X size={13} />
          </button>
        </div>
      ))}
    </div>
  )
}

/**
 * Inline spreadsheet-style cell.
 *
 * Enter commits, Escape reverts, ArrowUp/ArrowDown commit and move to the
 * same column in the previous/next row (cells sharing `gridColumn`). If the
 * save is rejected (onCommit returns a rejected promise) or the value is
 * required but left blank, the cell reverts to the last saved value instead of
 * displaying text that was never stored.
 */
export function EditableCell({
  value,
  onCommit,
  ariaLabel,
  placeholder,
  className,
  maxLength,
  disabled,
  id,
  required = false,
  gridColumn,
  inputMode,
  autoFocus = false,
  onAutoFocused,
}: {
  value: string
  onCommit: (value: string) => unknown
  ariaLabel: string
  placeholder?: string
  className?: string
  maxLength?: number
  disabled?: boolean
  id?: string
  required?: boolean
  gridColumn?: string
  inputMode?: 'text' | 'decimal'
  autoFocus?: boolean
  onAutoFocused?: () => void
}) {
  const [draft, setDraft] = useState(value)
  const inputRef = useRef<HTMLInputElement>(null)
  // The draft most recently sent; stops Enter/arrow + blur saving twice.
  const pending = useRef<string | null>(null)
  const latestValue = useRef(value)
  // Set while Escape is cancelling, so the blur that follows does not save.
  const cancelling = useRef(false)

  // Focus once the cell is actually in the DOM (e.g. a newly added bill row).
  useEffect(() => {
    if (!autoFocus || !inputRef.current) return
    inputRef.current.focus()
    onAutoFocused?.()
  }, [autoFocus, onAutoFocused])

  useEffect(() => {
    latestValue.current = value
    setDraft(value)
    pending.current = null
  }, [value])

  const commit = () => {
    if (cancelling.current) {
      cancelling.current = false
      return
    }
    if (draft === value || draft === pending.current) return
    if (required && draft.trim() === '') {
      setDraft(value)
      return
    }
    pending.current = draft
    const result = onCommit(draft)
    if (result && typeof (result as Promise<unknown>).then === 'function') {
      ;(result as Promise<unknown>).then(
        () => {
          // If the server normalised the input to the value already shown
          // (e.g. "85,000" -> "85000.00") the prop never changes; re-sync.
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

  const moveVertical = (direction: 1 | -1) => {
    const input = inputRef.current
    if (!input || !gridColumn) return false
    const scope = input.closest('[data-grid-scope]') ?? document
    const cells = Array.from(
      scope.querySelectorAll<HTMLInputElement>(`input[data-grid-col="${gridColumn}"]`),
    )
    const index = cells.indexOf(input)
    const target = cells[index + direction]
    if (!target) return false
    commit()
    target.focus()
    target.select()
    return true
  }

  return (
    <input
      ref={inputRef}
      id={id}
      type="text"
      value={draft}
      placeholder={placeholder}
      maxLength={maxLength}
      disabled={disabled}
      aria-label={ariaLabel}
      aria-required={required || undefined}
      data-grid-col={gridColumn}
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
          // If the input was not focused, no blur fires; clear the flag.
          cancelling.current = false
        } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          if (moveVertical(event.key === 'ArrowDown' ? 1 : -1)) event.preventDefault()
        }
      }}
      className={className}
      inputMode={inputMode}
    />
  )
}

export function VerificationBadge({ state }: { state: 'unverified' | 'verified' | 'stale' }) {
  if (state === 'verified') {
    return (
      <span className="badge badge-verified" title="Quantity verified against the drawing">
        <CheckCircle2 size={10} /> Verified
      </span>
    )
  }
  if (state === 'stale') {
    return (
      <span className="badge badge-stale" title="The count changed since verification">
        <AlertTriangle size={10} /> Recheck
      </span>
    )
  }
  return (
    <span className="badge badge-unverified" title="Not yet verified">
      <CircleDashed size={10} /> Unverified
    </span>
  )
}

export function Modal({
  title,
  description,
  children,
  onClose,
  labelledBy = 'modal-title',
}: {
  title: string
  description?: string
  children: React.ReactNode
  onClose: () => void
  labelledBy?: string
}) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby={labelledBy}>
        <h2 id={labelledBy}>{title}</h2>
        {description ? <p>{description}</p> : null}
        {children}
      </div>
    </div>
  )
}

export function ConfirmDialog({
  title,
  description,
  confirmLabel = 'Delete',
  onConfirm,
  onCancel,
  busy,
}: {
  title: string
  description: string
  confirmLabel?: string
  onConfirm: () => void
  onCancel: () => void
  busy?: boolean
}) {
  return (
    <Modal title={title} description={description} onClose={onCancel}>
      <div className="modal-actions">
        <button type="button" className="btn" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
        <button type="button" className="btn btn-danger" onClick={onConfirm} disabled={busy}>
          {busy ? 'Working…' : confirmLabel}
        </button>
      </div>
    </Modal>
  )
}

export function EmptyState({
  icon,
  title,
  description,
  action,
}: {
  icon: React.ReactNode
  title: string
  description: string
  action?: React.ReactNode
}) {
  return (
    <div className="empty-state">
      <div className="empty-icon">{icon}</div>
      <h2>{title}</h2>
      <p>{description}</p>
      {action}
    </div>
  )
}

export function ErrorBanner({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="error-banner" role="alert">
      <AlertTriangle size={14} style={{ flexShrink: 0, marginTop: 1 }} />
      <div style={{ flex: 1 }}>
        {message}
        {onRetry ? (
          <div style={{ marginTop: 6 }}>
            <button type="button" className="btn btn-sm" onClick={onRetry}>
              Try again
            </button>
          </div>
        ) : null}
      </div>
    </div>
  )
}

export function Spinner({ label }: { label?: string }) {
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
      <span className="spinner" aria-hidden="true" />
      {label ? <span>{label}</span> : null}
    </span>
  )
}
