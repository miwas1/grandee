import type {
  BOQ,
  BOQItem,
  Drawing,
  Entity,
  EntityType,
  GridAxis,
  GridAxisPatch,
  GridDiagnostics,
  GridRun,
  GridSystem,
  GridVersion,
  ItemReferences,
  EntityReferences,
  GridReference,
  NormPoint,
  ReferenceIssue,
  ReferenceSettings,
  SheetCoverage,
  CoverageRegion,
  SheetReferences,
  SheetGrids,
  HistoryStatus,
  ItemSummary,
  Project,
  Sheet,
} from './types'

export class ApiError extends Error {
  status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/api${path}`, init)
  } catch {
    throw new ApiError('Cannot reach the Grandee server. Is the backend running?', 0)
  }
  if (!response.ok) {
    let detail = `Request failed (${response.status})`
    try {
      const body = await response.json()
      if (typeof body?.detail === 'string') detail = body.detail
      else if (Array.isArray(body?.detail)) {
        detail = body.detail.map((row: { msg?: string }) => row.msg ?? '').join('; ')
      }
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(detail, response.status)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

function jsonBody(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

export const api = {
  listProjects: () => request<Project[]>('/projects'),
  getProject: (projectId: string) => request<Project>(`/projects/${projectId}`),
  createProject: (body: {
    name: string
    client_name?: string
    location?: string
    currency?: string
  }) => request<Project>('/projects', jsonBody('POST', body)),
  updateProject: (projectId: string, body: Partial<Pick<Project, 'name' | 'client_name' | 'location'>>) =>
    request<Project>(`/projects/${projectId}`, jsonBody('PATCH', body)),
  deleteProject: (projectId: string) =>
    request<{ detail: string }>(`/projects/${projectId}`, { method: 'DELETE' }),

  uploadDrawing: (projectId: string, file: File, title = '') => {
    const form = new FormData()
    form.append('file', file)
    form.append('title', title)
    return request<Drawing>(`/projects/${projectId}/drawings`, { method: 'POST', body: form })
  },
  deleteDrawing: (drawingId: string) =>
    request<{ detail: string }>(`/drawings/${drawingId}`, { method: 'DELETE' }),
  drawingFileUrl: (drawingId: string) => `/api/drawings/${drawingId}/file`,

  updateSheet: (
    sheetId: string,
    body: Partial<Pick<Sheet, 'sheet_number' | 'title' | 'revision' | 'floor' | 'rotation'>>,
  ) => request<Sheet>(`/sheets/${sheetId}`, jsonBody('PATCH', body)),

  listEntityTypes: () => request<EntityType[]>('/entity-types'),
  createEntityType: (body: { code: string; name: string; category: string; default_unit?: string }) =>
    request<EntityType>('/entity-types', jsonBody('POST', body)),

  listSheetEntities: (sheetId: string) => request<Entity[]>(`/sheets/${sheetId}/entities`),
  listProjectEntities: (projectId: string, itemId?: string | null) =>
    request<Entity[]>(
      `/projects/${projectId}/entities${itemId ? `?item_id=${encodeURIComponent(itemId)}` : ''}`,
    ),
  createEntity: (
    sheetId: string,
    body: {
      entity_type_id: string
      x?: number | null
      y?: number | null
      points?: number[][]
      label?: string
      notes?: string
      boq_item_id?: string | null
    },
  ) => request<Entity>(`/sheets/${sheetId}/entities`, jsonBody('POST', body)),
  updateEntity: (
    entityId: string,
    body: Partial<{
      entity_type_id: string
      x: number
      y: number
      label: string
      notes: string
      verification: string
      boq_item_id: string | null
    }>,
  ) => request<Entity>(`/entities/${entityId}`, jsonBody('PATCH', body)),
  deleteEntity: (entityId: string) =>
    request<{ detail: string }>(`/entities/${entityId}`, { method: 'DELETE' }),

  getBoq: (projectId: string) => request<BOQ>(`/projects/${projectId}/boq`),
  createSection: (projectId: string, body: { code?: string; title: string; sort_order?: number }) =>
    request(`/projects/${projectId}/sections`, jsonBody('POST', body)),
  updateSection: (sectionId: string, body: { code?: string; title?: string }) =>
    request(`/sections/${sectionId}`, jsonBody('PATCH', body)),
  deleteSection: (sectionId: string) =>
    request<{ detail: string }>(`/sections/${sectionId}`, { method: 'DELETE' }),
  createItem: (
    sectionId: string,
    body: {
      code?: string
      description?: string
      unit?: string
      rate?: string | null
      quantity_adjustment?: string
      adjustment_reason?: string
      override_quantity?: string | null
      override_reason?: string
      sort_order?: number
    },
  ) => request<BOQItem>(`/sections/${sectionId}/items`, jsonBody('POST', body)),
  updateItem: (
    itemId: string,
    body: Partial<{
      code: string
      description: string
      unit: string
      rate: string | null
      quantity_adjustment: string
      adjustment_reason: string
      override_quantity: string | null
      override_reason: string
      reason: string
    }>,
  ) => request<BOQItem>(`/items/${itemId}`, jsonBody('PATCH', body)),
  deleteItem: (itemId: string) =>
    request<{ detail: string }>(`/items/${itemId}`, { method: 'DELETE' }),
  linkEntities: (itemId: string, entityIds: string[]) =>
    request<{ detail: string; item: BOQItem }>(
      `/items/${itemId}/links`,
      jsonBody('POST', { entity_ids: entityIds }),
    ),
  unlinkEntities: (itemId: string, entityIds: string[]) =>
    request<{ detail: string; item: BOQItem }>(
      `/items/${itemId}/unlink`,
      jsonBody('POST', { entity_ids: entityIds }),
    ),
  verifyItem: (itemId: string) => request<BOQItem>(`/items/${itemId}/verify`, { method: 'POST' }),
  getItemSummary: (itemId: string) => request<ItemSummary>(`/items/${itemId}/summary`),

  historyStatus: (projectId: string) =>
    request<HistoryStatus>(`/projects/${projectId}/history/status`),
  undo: (projectId: string) =>
    request<HistoryStatus>(`/projects/${projectId}/history/undo`, { method: 'POST' }),
  redo: (projectId: string) =>
    request<HistoryStatus>(`/projects/${projectId}/history/redo`, { method: 'POST' }),
  exportUrl: (projectId: string) => `/api/projects/${projectId}/export.xlsx`,

  getGrids: (sheetId: string) => request<SheetGrids>(`/sheets/${sheetId}/grids`),
  detectGrids: (sheetId: string, config?: Record<string, unknown>) =>
    request<SheetGrids>(`/sheets/${sheetId}/grids/detect`, jsonBody('POST', { config: config ?? null })),
  gridDiagnostics: (runId: string) =>
    request<{ run: GridRun; diagnostics: GridDiagnostics }>(`/grid-runs/${runId}/diagnostics`),
  createGridAxis: (sheetId: string, body: { start: NormPoint; end: NormPoint; label?: string; system_id?: string | null }) =>
    request<GridAxis>(`/sheets/${sheetId}/grid-axes`, jsonBody('POST', body)),
  updateGridAxis: (axisId: string, body: GridAxisPatch) =>
    request<GridAxis>(`/grid-axes/${axisId}`, jsonBody('PATCH', body)),
  deleteGridAxis: (axisId: string) => request<{ detail: string }>(`/grid-axes/${axisId}`, { method: 'DELETE' }),
  setGridSystemStatus: (systemId: string, action: 'confirm' | 'reject' | 'reopen') =>
    request<GridSystem>(`/grid-systems/${systemId}/${action}`, { method: 'POST' }),
  renameGridSystem: (systemId: string, name: string) =>
    request<GridSystem>(`/grid-systems/${systemId}`, jsonBody('PATCH', { name })),
  gridUndo: (sheetId: string) => request<SheetGrids>(`/sheets/${sheetId}/grids/undo`, { method: 'POST' }),
  gridRedo: (sheetId: string) => request<SheetGrids>(`/sheets/${sheetId}/grids/redo`, { method: 'POST' }),
  gridLabelCropUrl: (labelId: string) => `/api/grid-labels/${labelId}/crop.png`,

  // Day 2
  gridCoverage: (sheetId: string) => request<SheetCoverage>(`/sheets/${sheetId}/grid-coverage`),
  reassessCoverage: (sheetId: string) =>
    request<SheetCoverage>(`/sheets/${sheetId}/grid-coverage/assess`, { method: 'POST' }),
  overrideCoverage: (coverageId: string, override: string | null, reason: string) =>
    request<CoverageRegion>(`/grid-coverage/${coverageId}`, jsonBody('PATCH', { override, reason })),
  referenceGridSettings: () => request<{ defaults: ReferenceSettings }>('/reference-grid-settings'),
  generateReferenceGrid: (sheetId: string, settings: Partial<ReferenceSettings> | null) =>
    request<SheetGrids>(`/sheets/${sheetId}/reference-grids`, jsonBody('POST', { settings })),
  deleteReferenceGrid: (systemId: string) =>
    request<{ detail: string }>(`/grid-systems/${systemId}`, { method: 'DELETE' }),
  sheetReferences: (sheetId: string) => request<SheetReferences>(`/sheets/${sheetId}/references`),
  entityReferences: (entityId: string) => request<EntityReferences>(`/entities/${entityId}/references`),
  itemReferences: (itemId: string) => request<ItemReferences>(`/items/${itemId}/references`),
  acceptReference: (referenceId: string) =>
    request<GridReference>(`/grid-references/${referenceId}/accept`, { method: 'POST' }),
  acceptItemReferences: (itemId: string) =>
    request<{ detail: string; accepted: number }>(`/items/${itemId}/references/accept`, { method: 'POST' }),
  gridVersions: (sheetId: string) => request<GridVersion[]>(`/sheets/${sheetId}/grid-versions`),
  referenceIssues: (projectId: string) => request<ReferenceIssue[]>(`/projects/${projectId}/reference-issues`),
  issueReferences: (projectId: string, body: { title?: string; note?: string }) =>
    request<ReferenceIssue>(`/projects/${projectId}/reference-issues`, jsonBody('POST', body)),
}
