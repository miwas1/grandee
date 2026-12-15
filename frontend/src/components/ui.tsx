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

export function EditableCell({
  value,
  onCommit,
  ariaLabel,
  placeholder,
  className,
  maxLength,
  disabled,
  type = 'text',
}: {
  value: string
  onCommit: (value: string) => void
  ariaLabel: string
  placeholder?: string
  className?: string
  maxLength?: number
  disabled?: boolean
  type?: 'text' | 'number'
}) {
  const [draft, setDraft] = useState(value)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    setDraft(value)
  }, [value])

  const commit = () => {
    if (draft !== value) onCommit(draft)
  }

  return (
    <input
      ref={inputRef}
      type={type}
      value={draft}
      placeholder={placeholder}
      maxLength={maxLength}
      disabled={disabled}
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
          setDraft(value)
          event.currentTarget.blur()
        }
      }}
      className={className}
      inputMode={type === 'number' ? 'decimal' : undefined}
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
