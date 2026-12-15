import { useState } from 'react'

import { Modal } from './ui'

export function ProjectDialog({
  onClose,
  onCreate,
}: {
  onClose: () => void
  onCreate: (values: { name: string; client_name: string; location: string }) => Promise<void>
}) {
  const [name, setName] = useState('')
  const [client, setClient] = useState('')
  const [location, setLocation] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!name.trim()) {
      setError('A project name is required.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await onCreate({ name: name.trim(), client_name: client.trim(), location: location.trim() })
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The project could not be created.')
      setBusy(false)
    }
  }

  return (
    <Modal
      title="New project"
      description="A project holds drawings, the bill of quantities and every traceable measurement."
      onClose={onClose}
    >
      <form onSubmit={submit}>
        <div className="field">
          <label className="field-label" htmlFor="project-name">
            Project name
          </label>
          <input
            id="project-name"
            className="input"
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="e.g. Lekki Phase 1 residence"
            autoFocus
            required
          />
        </div>
        <div className="field">
          <label className="field-label" htmlFor="project-client">
            Client (optional)
          </label>
          <input
            id="project-client"
            className="input"
            value={client}
            onChange={(event) => setClient(event.target.value)}
            placeholder="Client or practice"
          />
        </div>
        <div className="field">
          <label className="field-label" htmlFor="project-location">
            Location (optional)
          </label>
          <input
            id="project-location"
            className="input"
            value={location}
            onChange={(event) => setLocation(event.target.value)}
            placeholder="e.g. Lagos, Nigeria"
          />
        </div>
        {error ? (
          <div className="error-banner" role="alert" style={{ margin: 0 }}>
            {error}
          </div>
        ) : null}
        <div className="modal-actions">
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? 'Creating…' : 'Create project'}
          </button>
        </div>
      </form>
    </Modal>
  )
}
