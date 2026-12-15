import {
  Check,
  Download,
  FileUp,
  Plus,
  Redo2,
  Ruler,
  Undo2,
} from 'lucide-react'

import type { HistoryStatus, Project } from '../api/types'

export function TopBar({
  projects,
  project,
  onSelectProject,
  onCreateProject,
  onPickFile,
  uploading,
  saving,
  history,
  onUndo,
  onRedo,
  exportUrl,
}: {
  projects: Project[]
  project: Project | null
  onSelectProject: (projectId: string) => void
  onCreateProject: () => void
  onPickFile: () => void
  uploading: boolean
  saving: boolean
  history: HistoryStatus | undefined
  onUndo: () => void
  onRedo: () => void
  exportUrl: string | null
}) {
  return (    <header className="topbar">
      <div className="brand">
        <span className="brand-mark" aria-hidden="true">
          <Ruler size={15} />
        </span>
        <span>
          <span className="brand-name">GRANDEE</span>
          <span className="brand-sub">Drawing-linked BOQ</span>
        </span>
      </div>

      <label className="sr-only" htmlFor="project-select">
        Current project
      </label>
      <select
        id="project-select"
        className="project-select"
        value={project?.id ?? ''}
        onChange={(event) => onSelectProject(event.target.value)}
      >
        {projects.length === 0 ? <option value="">No projects yet</option> : null}
        {project && !projects.some((row) => row.id === project.id) ? (
          <option value={project.id}>{project.name}</option>
        ) : null}
        {projects.map((row) => (
          <option key={row.id} value={row.id}>
            {row.name}
          </option>
        ))}
      </select>

      <button type="button" className="btn btn-sm" onClick={onCreateProject} title="Create a project">
        <Plus size={13} /> New
      </button>

      <button
        type="button"
        className="btn btn-sm btn-primary"
        onClick={onPickFile}
        disabled={!project || uploading}
        title="Upload an architectural PDF to this project"
      >
        <FileUp size={13} /> {uploading ? 'Uploading…' : 'Upload PDF'}
      </button>

      <span className="topbar-sep" />

      <button
        type="button"
        className="btn btn-icon btn-sm btn-ghost"
        onClick={onUndo}
        disabled={!history?.undo_available || !project}
        title="Undo (Ctrl+Z)"
        aria-label="Undo last drawing or bill change"
      >
        <Undo2 size={15} />
      </button>
      <button
        type="button"
        className="btn btn-icon btn-sm btn-ghost"
        onClick={onRedo}
        disabled={!history?.redo_available || !project}
        title="Redo (Ctrl+Shift+Z)"
        aria-label="Redo last undone change"
      >
        <Redo2 size={15} />
      </button>

      <span className={`save-state${saving ? ' saving' : ''}`} aria-live="polite">
        {saving ? (
          <>
            <span className="spinner" style={{ width: 11, height: 11, borderWidth: 1.5 }} /> Saving…
          </>
        ) : (
          <>
            <Check size={11} /> All changes saved
          </>
        )}
      </span>

      {project && exportUrl ? (
        <a className="btn btn-sm" href={exportUrl} download title="Download the editable Excel workbook">
          <Download size={13} /> Export
        </a>
      ) : (
        <button type="button" className="btn btn-sm" disabled>
          <Download size={13} /> Export
        </button>
      )}
    </header>
  )
}
