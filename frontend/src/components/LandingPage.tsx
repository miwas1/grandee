import { ArrowRight, Building2, FilePlus2, FileSpreadsheet, FolderOpen, Layers, Ruler } from 'lucide-react'

import type { Project } from '../api/types'

function formatDate(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
}

const STEPS = [
  {
    icon: <Layers size={16} />,
    title: 'Upload the drawings',
    body: 'Add architectural PDFs. Grandee keeps the original bytes on this machine, indexes every sheet and lets you switch between floors without losing your place.',
  },
  {
    icon: <Ruler size={16} />,
    title: 'Take off and measure',
    body: 'Mark doors, windows and openings on the plan, set out walls and rooms, and calibrate scale. Every count and measurement records the sheet, crop and coordinates it came from.',
  },
  {
    icon: <FileSpreadsheet size={16} />,
    title: 'Check and export the bill',
    body: 'Edit the bill beside the drawing. Click a row to see its occurrences and evidence, review discrepancies, then issue a quantity or priced workbook and an annotated PDF.',
  },
]

export function LandingPage({
  projects,
  onCreateProject,
  onSelectProject,
}: {
  projects: Project[]
  onCreateProject: () => void
  onSelectProject: (projectId: string) => void
}) {
  const recent = [...projects].sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1)).slice(0, 6)

  return (
    <main className="landing" aria-label="Welcome to Grandee">
      <div className="landing-inner">
        <section className="landing-hero">
          <p className="landing-eyebrow">Drawing-linked bill of quantities</p>
          <h1>Check every quantity against its drawing.</h1>
          <p className="landing-lead">
            Grandee is a quantity surveyor's workspace. Take off from architectural plans, build an
            editable bill, and trace every line back to the sheet and marker that produced it — all
            on this machine.
          </p>
          <div className="landing-actions">
            <button type="button" className="btn btn-primary landing-cta" onClick={onCreateProject}>
              <FilePlus2 size={14} /> New project
            </button>
            {recent.length > 0 ? (
              <button
                type="button"
                className="btn landing-cta"
                onClick={() => onSelectProject(recent[0].id)}
              >
                <FolderOpen size={14} /> Continue {recent[0].name}
              </button>
            ) : null}
          </div>
        </section>

        <section className="landing-steps" aria-label="How Grandee works">
          {STEPS.map((step, index) => (
            <article key={step.title} className="landing-step">
              <div className="landing-step-head">
                <span className="landing-step-icon">{step.icon}</span>
                <span className="landing-step-num">Step {index + 1}</span>
              </div>
              <h2>{step.title}</h2>
              <p>{step.body}</p>
            </article>
          ))}
        </section>

        <section className="landing-projects" aria-label="Recent projects">
          <div className="landing-projects-head">
            <h2>Recent projects</h2>
            {projects.length > 0 ? (
              <span className="landing-count">
                {projects.length} {projects.length === 1 ? 'project' : 'projects'}
              </span>
            ) : null}
          </div>
          {recent.length === 0 ? (
            <div className="landing-projects-empty">
              <Building2 size={18} />
              <div>
                <strong>No projects yet</strong>
                <p>Create a project, then upload an architectural PDF to begin your first takeoff.</p>
              </div>
            </div>
          ) : (
            <ul className="landing-project-list">
              {recent.map((project) => (
                <li key={project.id}>
                  <button
                    type="button"
                    className="landing-project"
                    onClick={() => onSelectProject(project.id)}
                  >
                    <span className="landing-project-icon" aria-hidden="true">
                      <Building2 size={15} />
                    </span>
                    <span className="landing-project-body">
                      <span className="landing-project-name">{project.name}</span>
                      <span className="landing-project-meta">
                        {[project.client_name, project.location].filter(Boolean).join(' · ') ||
                          'No client or location'}
                      </span>
                      <span className="landing-project-stats">
                        {project.sheet_count} {project.sheet_count === 1 ? 'sheet' : 'sheets'} ·{' '}
                        {project.entity_count} {project.entity_count === 1 ? 'marker' : 'markers'} ·{' '}
                        {project.item_count} {project.item_count === 1 ? 'bill row' : 'bill rows'}
                        {project.updated_at ? ` · Updated ${formatDate(project.updated_at)}` : ''}
                      </span>
                    </span>
                    <ArrowRight size={15} className="landing-project-go" aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </main>
  )
}
