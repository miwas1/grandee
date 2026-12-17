import type {
  AnalysisApplyResult,
  AnalysisDismissResult,
  AnalysisOptions,
  AnalysisRegionUpdateResult,
  AnalysisRun,
  AnalysisRunInput,
  AnalysisRunList,
  AnalysisRunWithAffected,
  AnnotationCategory,
  AnnotationGeometryType,
  AnnotationObject,
  AnnotationPageRow,
  AnnotationRegion,
  AnnotationRegionKind,
  AnnotationSetDetail,
  AnnotationSetSummary,
  BOQ,
  BillGenerationResult,
  SheetDetectors,
  DetectionReview,
  DecisionAction,
  DecisionPlan,
  SearchOptionsInput,
  SearchScope,
  SimilarityMatch,
  SimilaritySearch,
  SimilaritySettings,
  SymbolCategory,
  SymbolExample,
  SymbolSource,
  SymbolTemplate,
  DetectionRunSummary,
  BOQItem,
  ClassificationNode,
  Drawing,
  Entity,
  EntityActionResponse,
  EntityCreate,
  EntityPatch,
  EntityType,
  ExportMode,
  GridAxis,
  GridAxisPatch,
  GridDiagnostics,
  GridRun,
  GridSystem,
  GridVersion,
  ItemBreakdown,
  ItemReferences,
  EntityReferences,
  GridReference,
  MergeEntitiesResponse,
  MergeItemsResponse,
  NormPoint,
  ReassignEntitiesResponse,
  ReferenceIssue,
  ReferenceSettings,
  ReviewWorkspace,
  SheetCoverage,
  CoverageRegion,
  OpeningHostPayload,
  SheetPatch,
  WallBreakdownPayload,
  WallRunPayload,
  Day4Status,
  WallSuggestionRunPayload,
  WallSuggestionAcceptResult,
  HostSuggestionRunPayload,
  HostConfirmResult,
  HostDecisionPayload,
  RoomProposalRunPayload,
  RoomApproveResult,
  ScheduleExtractionRunPayload,
  ScheduleRecordPayload,
  SchedulePairPayload,
  ScheduleDiscrepancyPayload,
  SheetReferences,
  SheetGrids,
  SplitEntityResponse,
  SplitItemResponse,
  HistoryStatus,
  ItemSummary,
  Project,
  Sheet,
  SheetScopePreview,
} from './types'

export class ApiError extends Error {
  status: number
  /** Extra explanations, e.g. the reasons a reviewed export is blocked (409). */
  reasons: string[]

  constructor(message: string, status: number, reasons: string[] = []) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.reasons = reasons
  }
}

/** Read the error detail and optional reasons from a failed JSON response. */
async function errorFromResponse(response: Response): Promise<ApiError> {
  let detail = `Request failed (${response.status})`
  let reasons: string[] = []
  try {
    const body = await response.json()
    if (typeof body?.detail === 'string') detail = body.detail
    else if (Array.isArray(body?.detail)) {
      detail = body.detail.map((row: { msg?: string }) => row.msg ?? '').join('; ')
    }
    if (Array.isArray(body?.reasons)) {
      reasons = body.reasons.filter((row: unknown): row is string => typeof row === 'string')
    }
  } catch {
    /* non-JSON error body */
  }
  return new ApiError(detail, response.status, reasons)
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/api${path}`, init)
  } catch {
    throw new ApiError('Cannot reach the Grandee server. Is the backend running?', 0)
  }
  if (!response.ok) throw await errorFromResponse(response)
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

  updateSheet: (sheetId: string, body: SheetPatch) =>
    request<Sheet>(`/sheets/${sheetId}`, jsonBody('PATCH', body)),
  getSheetScopePreview: (sheetId: string, countsTowardQuantities: boolean) =>
    request<SheetScopePreview>(
      `/sheets/${sheetId}/scope-preview?counts_toward_quantities=${countsTowardQuantities ? 'true' : 'false'}`,
    ),

  listEntityTypes: () => request<EntityType[]>('/entity-types'),
  createEntityType: (body: { code: string; name: string; category: string; default_unit?: string }) =>
    request<EntityType>('/entity-types', jsonBody('POST', body)),

  listSheetEntities: (sheetId: string) => request<Entity[]>(`/sheets/${sheetId}/entities`),
  listProjectEntities: (projectId: string, itemId?: string | null) =>
    request<Entity[]>(
      `/projects/${projectId}/entities${itemId ? `?item_id=${encodeURIComponent(itemId)}` : ''}`,
    ),
  createEntity: (sheetId: string, body: EntityCreate) =>
    request<Entity>(`/sheets/${sheetId}/entities`, jsonBody('POST', body)),
  updateEntity: (entityId: string, body: EntityPatch) =>
    request<Entity>(`/entities/${entityId}`, jsonBody('PATCH', body)),
  deleteEntity: (entityId: string) =>
    request<{ detail: string }>(`/entities/${entityId}`, { method: 'DELETE' }),

  day4Status: () => request<Day4Status>('/day4/status'),
  listWallRuns: (sheetId: string) =>
    request<{ sheet_id: string; wall_runs: WallRunPayload[] }>(`/sheets/${sheetId}/wall-runs`),
  createWallRun: (sheetId: string, body: Record<string, unknown>) =>
    request<WallRunPayload>(`/sheets/${sheetId}/wall-runs`, jsonBody('POST', body)),
  confirmWallRun: (wallRunId: string, body: { confirmed_by?: string }) =>
    request<WallRunPayload>(`/wall-runs/${wallRunId}/confirm`, jsonBody('POST', body)),
  hostOpening: (wallRunId: string, body: { opening_entity_id: string; affects_faces?: string[] }) =>
    request<OpeningHostPayload>(`/wall-runs/${wallRunId}/openings`, jsonBody('POST', body)),
  wallBreakdown: (wallRunId: string) =>
    request<WallBreakdownPayload>(`/wall-runs/${wallRunId}/breakdown`),
  suggestWalls: (
    sheetId: string,
    body: { region?: number[] | null; settings?: Record<string, unknown> | null; refresh?: boolean },
  ) => request<WallSuggestionRunPayload>(`/sheets/${sheetId}/wall-suggestions`, jsonBody('POST', body)),
  getWallSuggestions: (runId: string) =>
    request<WallSuggestionRunPayload>(`/wall-suggestions/${runId}`),
  acceptWallCandidate: (
    runId: string,
    candidateId: string,
    body: { label?: string; length_m?: string | null; height_m?: string | null; thickness_m?: string | null; confirmed_by?: string },
  ) =>
    request<WallSuggestionAcceptResult>(
      `/wall-suggestions/${runId}/candidates/${encodeURIComponent(candidateId)}/accept`,
      jsonBody('POST', body),
    ),
  rejectWallCandidate: (runId: string, candidateId: string, body: { reason?: string }) =>
    request<{ decision: unknown }>(
      `/wall-suggestions/${runId}/candidates/${encodeURIComponent(candidateId)}/reject`,
      jsonBody('POST', body),
    ),
  editWallCandidate: (
    runId: string,
    candidateId: string,
    body: { operation: string; params?: Record<string, unknown> },
  ) =>
    request<WallSuggestionRunPayload>(
      `/wall-suggestions/${runId}/candidates/${encodeURIComponent(candidateId)}/edit`,
      jsonBody('POST', body),
    ),
  undoWallSuggestions: (runId: string) =>
    request<WallSuggestionRunPayload>(`/wall-suggestions/${runId}/undo`, jsonBody('POST', {})),
  suggestHosts: (
    sheetId: string,
    body: { region?: number[] | null; settings?: Record<string, unknown> | null; refresh?: boolean },
  ) => request<HostSuggestionRunPayload>(`/sheets/${sheetId}/host-suggestions`, jsonBody('POST', body)),
  getHostSuggestions: (runId: string) =>
    request<HostSuggestionRunPayload>(`/host-suggestions/${runId}`),
  confirmHostSuggestion: (
    runId: string,
    occurrenceId: string,
    body: {
      wall_run_id: string
      candidate_key?: string | null
      affects_faces?: string[] | null
      confirmed_by?: string
      override_reason?: string
      evidence_version?: string | null
    },
  ) =>
    request<HostConfirmResult>(
      `/host-suggestions/${runId}/openings/${encodeURIComponent(occurrenceId)}/confirm`,
      jsonBody('POST', body),
    ),
  rejectHostSuggestion: (
    runId: string,
    occurrenceId: string,
    body: { candidate_key?: string | null; wall_run_id?: string | null; reason?: string },
  ) =>
    request<{ run: HostSuggestionRunPayload; decision: HostDecisionPayload; idempotent: boolean }>(
      `/host-suggestions/${runId}/openings/${encodeURIComponent(occurrenceId)}/reject`,
      jsonBody('POST', body),
    ),
  detachHostSuggestion: (runId: string, occurrenceId: string, body: { reason?: string }) =>
    request<{ run: HostSuggestionRunPayload; decision: HostDecisionPayload }>(
      `/host-suggestions/${runId}/openings/${encodeURIComponent(occurrenceId)}/detach`,
      jsonBody('POST', body),
    ),
  undoHostSuggestions: (runId: string) =>
    request<HostSuggestionRunPayload>(`/host-suggestions/${runId}/undo`, jsonBody('POST', {})),
  suggestRooms: (
    sheetId: string,
    body: { region?: number[] | null; settings?: Record<string, unknown> | null; refresh?: boolean },
  ) => request<RoomProposalRunPayload>(`/sheets/${sheetId}/room-proposals`, jsonBody('POST', body)),
  getRoomProposals: (runId: string) =>
    request<RoomProposalRunPayload>(`/room-proposals/${runId}`),
  correctRoomBoundary: (runId: string, roomId: string, points: number[][]) =>
    request<RoomProposalRunPayload>(
      `/room-proposals/${runId}/rooms/${encodeURIComponent(roomId)}/correct`,
      jsonBody('POST', { points }),
    ),
  renameRoom: (runId: string, roomId: string, name: string) =>
    request<RoomProposalRunPayload>(
      `/room-proposals/${runId}/rooms/${encodeURIComponent(roomId)}/rename`,
      jsonBody('POST', { name }),
    ),
  reviewRoom: (runId: string, roomId: string, status: string, reviewedBy = 'QS') =>
    request<RoomProposalRunPayload>(
      `/room-proposals/${runId}/rooms/${encodeURIComponent(roomId)}/review`,
      jsonBody('POST', { status, reviewed_by: reviewedBy }),
    ),
  splitRoom: (runId: string, roomId: string, params: Record<string, unknown>) =>
    request<RoomProposalRunPayload>(
      `/room-proposals/${runId}/rooms/${encodeURIComponent(roomId)}/split`,
      jsonBody('POST', { params }),
    ),
  mergeRooms: (runId: string, roomId: string, otherRoomId: string) =>
    request<RoomProposalRunPayload>(
      `/room-proposals/${runId}/rooms/${encodeURIComponent(roomId)}/merge`,
      jsonBody('POST', { other_room_id: otherRoomId }),
    ),
  undoRoomEdits: (runId: string) =>
    request<RoomProposalRunPayload>(`/room-proposals/${runId}/undo`, jsonBody('POST', {})),
  approveRoomVersion: (runId: string, body: { approved_by?: string; note?: string }) =>
    request<RoomApproveResult>(`/room-proposals/${runId}/approve`, jsonBody('POST', body)),
  getRoomVersion: (versionId: string) =>
    request<{ id: string; version_number: number; rooms: unknown[] }>(`/room-plan-versions/${versionId}`),
  extractSchedule: (
    sheetId: string,
    body: { region?: number[] | null; settings?: Record<string, unknown> | null; strategy?: string; refresh?: boolean },
  ) => request<ScheduleExtractionRunPayload>(`/sheets/${sheetId}/schedule-extractions`, jsonBody('POST', body)),
  getScheduleExtraction: (runId: string) =>
    request<ScheduleExtractionRunPayload>(`/schedule-extractions/${runId}`),
  updateScheduleGuides: (
    runId: string,
    body: { table_index?: number; row_guides?: number[] | null; column_guides?: number[] | null },
  ) => request<ScheduleExtractionRunPayload>(`/schedule-extractions/${runId}/guides`, jsonBody('PATCH', body)),
  updateScheduleMapping: (runId: string, columnMapping: Record<string, number | string | null>) =>
    request<ScheduleExtractionRunPayload>(`/schedule-extractions/${runId}/mapping`, jsonBody('PATCH', { column_mapping: columnMapping })),
  listScheduleRecords: (sheetId: string, runId?: string | null) =>
    request<{ sheet_id: string; records: ScheduleRecordPayload[] }>(
      `/sheets/${sheetId}/schedule-records${runId ? `?run_id=${encodeURIComponent(runId)}` : ''}`,
    ),
  patchScheduleRecord: (recordId: string, body: Record<string, unknown>) =>
    request<ScheduleRecordPayload>(`/schedule-records/${recordId}`, jsonBody('PATCH', body)),
  createManualScheduleRecord: (sheetId: string, body: Record<string, unknown>) =>
    request<ScheduleRecordPayload>(`/sheets/${sheetId}/schedule-records`, jsonBody('POST', body)),
  listProjectScheduleRuns: (projectId: string) =>
    request<{
      project_id: string
      runs: {
        run_id: string
        sheet_id: string
        sheet_reference: string
        sheet_revision: string
        floor: string
        strategy: string
        rows: number
        updated_at: string
      }[]
    }>(`/projects/${projectId}/schedule-extractions`),
  listSchedulePairs: (projectId: string) =>
    request<{ project_id: string; pairs: SchedulePairPayload[] }>(`/projects/${projectId}/schedule-pairs`),
  createSchedulePair: (
    projectId: string,
    body: {
      schedule_run_id: string
      building: string
      floor_scope: string
      sheet_revision: string
      confirmed?: boolean
      confirmed_by?: string
      note?: string
      preview_only?: boolean
    },
  ) => request<SchedulePairPayload>(`/projects/${projectId}/schedule-pairs`, jsonBody('POST', body)),
  getSchedulePair: (pairId: string) => request<SchedulePairPayload>(`/schedule-pairs/${pairId}`),
  reconcileSchedulePair: (pairId: string) =>
    request<SchedulePairPayload>(`/schedule-pairs/${pairId}/reconcile`, jsonBody('POST', {})),
  confirmSchedulePair: (pairId: string, body: { confirmed_by?: string }) =>
    request<SchedulePairPayload>(`/schedule-pairs/${pairId}/confirm`, jsonBody('POST', body)),
  resolveScheduleDiscrepancy: (discrepancyId: string, body: Record<string, unknown>) =>
    request<SchedulePairPayload>(`/schedule-discrepancies/${discrepancyId}/resolve`, jsonBody('POST', body)),
  listProjectScheduleDiscrepancies: (projectId: string) =>
    request<{ project_id: string; discrepancies: ScheduleDiscrepancyPayload[] }>(
      `/projects/${projectId}/schedule-discrepancies`,
    ),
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
  exportUrl: (projectId: string, mode: ExportMode = 'draft') =>
    `/api/projects/${projectId}/export.xlsx?mode=${mode}`,
  /** Download the workbook as a Blob; a blocked reviewed export (409) throws ApiError with `reasons`. */
  downloadExport: async (projectId: string, mode: ExportMode = 'draft'): Promise<Blob> => {
    let response: Response
    try {
      response = await fetch(`/api/projects/${projectId}/export.xlsx?mode=${mode}`)
    } catch {
      throw new ApiError('Cannot reach the Grandee server. Is the backend running?', 0)
    }
    if (!response.ok) throw await errorFromResponse(response)
    return response.blob()
  },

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

  // Day 3 benchmark annotations
  listAnnotationSets: (drawingId: string) =>
    request<AnnotationSetSummary[]>(`/drawings/${drawingId}/annotation-sets`),
  createAnnotationSet: (
    drawingId: string,
    body: {
      version_label: string
      reviewer?: string
      notes?: string
      origin?: string
      is_ground_truth?: boolean
      document_format?: string
    },
  ) => request<AnnotationSetDetail>(`/drawings/${drawingId}/annotation-sets`, jsonBody('POST', body)),
  getAnnotationSet: (setId: string) => request<AnnotationSetDetail>(`/annotation-sets/${setId}`),
  updateAnnotationSet: (
    setId: string,
    body: Partial<{
      version_label: string
      reviewer: string
      notes: string
      origin: string
      is_ground_truth: boolean
      status: string
    }>,
  ) => request<AnnotationSetDetail>(`/annotation-sets/${setId}`, jsonBody('PATCH', body)),
  deleteAnnotationSet: (setId: string) =>
    request<{ detail: string }>(`/annotation-sets/${setId}`, { method: 'DELETE' }),
  exportAnnotationSet: (setId: string) =>
    request<Record<string, unknown>>(`/annotation-sets/${setId}/export`),
  createAnnotationObject: (
    setId: string,
    body: {
      sheet_id: string
      category: AnnotationCategory
      geometry_type: AnnotationGeometryType
      bbox?: number[] | null
      segment?: number[][] | null
      tag?: string
      ambiguous?: boolean
      source?: string
      notes?: string
      classification_confirmed?: boolean
    },
  ) => request<AnnotationObject>(`/annotation-sets/${setId}/objects`, jsonBody('POST', body)),
  updateAnnotationObject: (
    objectId: string,
    body: Partial<{
      category: AnnotationCategory
      geometry_type: AnnotationGeometryType
      bbox: number[]
      segment: number[][]
      tag: string
      ambiguous: boolean
      classification_confirmed: boolean
      notes: string
    }>,
  ) => request<AnnotationObject>(`/annotation-objects/${objectId}`, jsonBody('PATCH', body)),
  deleteAnnotationObject: (objectId: string) =>
    request<{ detail: string }>(`/annotation-objects/${objectId}`, { method: 'DELETE' }),
  createAnnotationRegion: (
    setId: string,
    body: {
      sheet_id: string
      kind: AnnotationRegionKind
      bbox: number[]
      label?: string
      notes?: string
      source?: string
    },
  ) => request<AnnotationRegion>(`/annotation-sets/${setId}/regions`, jsonBody('POST', body)),
  deleteAnnotationRegion: (regionId: string) =>
    request<{ detail: string }>(`/annotation-regions/${regionId}`, { method: 'DELETE' }),
  updateAnnotationPage: (
    setId: string,
    sheetId: string,
    body: { status: AnnotationPageRow['status']; notes?: string },
  ) => request<{ sheet_id: string; status: string; notes: string; updated_at: string }>(
    `/annotation-sets/${setId}/pages/${sheetId}`,
    jsonBody('PATCH', body),
  ),
  importAnnotationSet: (
    drawingId: string,
    body: { payload: Record<string, unknown>; version_label?: string; reviewer?: string; is_ground_truth?: boolean },
  ) => request<AnnotationSetDetail>(`/drawings/${drawingId}/annotation-sets/import`, jsonBody('POST', body)),
  compareAnnotationSets: (
    setId: string,
    body: { other_set_id: string; iou_threshold?: number; segment_tolerance?: number },
  ) => request<Record<string, unknown>>(`/annotation-sets/${setId}/compare`, jsonBody('POST', body)),

  // Day 3 detector lab
  getSheetDetectors: (sheetId: string) => request<SheetDetectors>(`/sheets/${sheetId}/detectors`),
  runSheetDetectors: (
    sheetId: string,
    body: { detectors: string[]; options?: Record<string, unknown> | null; include_ensemble?: boolean; ensemble_name?: string | null },
  ) => request<{ runs: DetectionRunSummary[] }>(`/sheets/${sheetId}/detectors/run`, jsonBody('POST', body)),
  getDetectionRun: (runId: string) => request<DetectionRunSummary>(`/detection-runs/${runId}`),
  reviewDetectionRun: (runId: string, body: { annotation_set_id?: string | null }) =>
    request<DetectionReview>(`/detection-runs/${runId}/review`, jsonBody('POST', body)),
  deleteDetectionRun: (runId: string) =>
    request<{ detail: string }>(`/detection-runs/${runId}`, { method: 'DELETE' }),

  // Find Similar
  listSymbolTemplates: (projectId: string) =>
    request<{ templates: SymbolTemplate[] }>(`/projects/${projectId}/symbol-templates`),
  createSymbolTemplate: (
    projectId: string,
    body: SymbolSource & {
      category?: SymbolCategory | null
      name?: string
      entity_type_id?: string | null
      boq_item_id?: string | null
    },
  ) => request<SymbolTemplate>(`/projects/${projectId}/symbol-templates`, jsonBody('POST', body)),
  getSymbolTemplate: (templateId: string) => request<SymbolTemplate>(`/symbol-templates/${templateId}`),
  updateSymbolTemplate: (
    templateId: string,
    body: Partial<{ name: string; category: SymbolCategory; entity_type_id: string | null; boq_item_id: string | null }>,
  ) => request<SymbolTemplate>(`/symbol-templates/${templateId}`, jsonBody('PATCH', body)),
  deleteSymbolTemplate: (templateId: string) =>
    request<void>(`/symbol-templates/${templateId}`, { method: 'DELETE' }),
  addSymbolExample: (templateId: string, body: SymbolSource & { polarity: 'positive' | 'negative'; note?: string }) =>
    request<{ example: SymbolExample; created: boolean; template: SymbolTemplate }>(
      `/symbol-templates/${templateId}/examples`,
      jsonBody('POST', body),
    ),
  deleteSymbolExample: (exampleId: string) =>
    request<SymbolTemplate>(`/symbol-examples/${exampleId}`, { method: 'DELETE' }),
  suggestSymbolBoundary: (sheetId: string, body: { x: number; y: number; category?: string | null }) =>
    request<{ bbox: number[]; method: 'detector' | 'strokes' | 'default' }>(
      `/sheets/${sheetId}/symbol-boundary`,
      jsonBody('POST', body),
    ),
  startSimilaritySearch: (
    templateId: string,
    body: {
      scope: SearchScope
      sheet_id?: string | null
      region?: number[] | null
      floor?: string | null
      drawing_ids?: string[] | null
      options?: SearchOptionsInput
    },
  ) => request<SimilaritySearch>(`/symbol-templates/${templateId}/searches`, jsonBody('POST', body)),
  getSimilaritySearch: (searchId: string) => request<SimilaritySearch>(`/similarity-searches/${searchId}`),
  advanceSimilaritySearch: (searchId: string, budgetS = 3) =>
    request<SimilaritySearch>(`/similarity-searches/${searchId}/advance`, jsonBody('POST', { budget_s: budgetS })),
  cancelSimilaritySearch: (searchId: string) =>
    request<SimilaritySearch>(`/similarity-searches/${searchId}/cancel`, jsonBody('POST', {})),
  listSimilaritySearches: (projectId: string) =>
    request<{ searches: SimilaritySearch[] }>(`/projects/${projectId}/similarity-searches`),
  decideMatches: (
    searchId: string,
    body: {
      match_ids: string[]
      action: DecisionAction
      preview: boolean
      learn?: boolean
      entity_type_id?: string | null
      boq_item_id?: string | null
    },
  ) => request<DecisionPlan>(`/similarity-searches/${searchId}/decisions`, jsonBody('POST', body)),
  updateMatch: (matchId: string, body: Partial<{ entity_type_id: string | null; boq_item_id: string | null }>) =>
    request<SimilarityMatch>(`/similarity-matches/${matchId}`, jsonBody('PATCH', body)),
  matchCropUrl: (matchId: string) => `/api/similarity-matches/${matchId}/crop.png`,
  exampleCropUrl: (exampleId: string) => `/api/symbol-examples/${exampleId}/crop.png`,
  similaritySettings: (projectId: string) => request<SimilaritySettings>(`/projects/${projectId}/similarity-settings`),
  updateSimilaritySettings: (projectId: string, body: { training_consent: boolean; note?: string }) =>
    request<SimilaritySettings>(`/projects/${projectId}/similarity-settings`, jsonBody('PATCH', body)),

  // -------------------------------------------------------------------------
  // Day 3: Analyse Drawings
  // -------------------------------------------------------------------------
  getAnalysisOptions: (projectId: string) =>
    request<AnalysisOptions>(`/projects/${projectId}/analysis/options`),
  startAnalysisRun: (projectId: string, body: AnalysisRunInput) =>
    request<AnalysisRun>(`/projects/${projectId}/analysis/runs`, jsonBody('POST', body)),
  listAnalysisRuns: (projectId: string) =>
    request<AnalysisRunList>(`/projects/${projectId}/analysis/runs`),
  getAnalysisRun: (
    runId: string,
    filters?: { kind?: string; status?: string; sheet_id?: string },
  ) => {
    const params = new URLSearchParams()
    if (filters?.kind) params.set('kind', filters.kind)
    if (filters?.status) params.set('status', filters.status)
    if (filters?.sheet_id) params.set('sheet_id', filters.sheet_id)
    const query = params.toString()
    return request<AnalysisRun>(`/analysis/runs/${runId}${query ? `?${query}` : ''}`)
  },
  advanceAnalysisRun: (runId: string, budgetS?: number) =>
    request<AnalysisRunWithAffected>(
      `/analysis/runs/${runId}/advance`,
      jsonBody('POST', budgetS === undefined ? {} : { budget_s: budgetS }),
    ),
  cancelAnalysisRun: (runId: string) =>
    request<AnalysisRunWithAffected>(`/analysis/runs/${runId}/cancel`, { method: 'POST' }),
  applyAnalysisChanges: (
    runId: string,
    body: { change_ids?: string[]; kinds?: string[]; generate_boq?: boolean },
  ) => request<AnalysisApplyResult>(`/analysis/runs/${runId}/apply`, jsonBody('POST', body)),
  dismissAnalysisChanges: (runId: string, changeIds: string[]) =>
    request<AnalysisDismissResult>(
      `/analysis/runs/${runId}/dismiss`,
      jsonBody('POST', { change_ids: changeIds }),
    ),
  updateAnalysisRegion: (
    regionId: string,
    body: { status: AnalysisRegionUpdateResult['status']; note?: string },
  ) => request<AnalysisRegionUpdateResult>(`/analysis/regions/${regionId}`, jsonBody('POST', body)),

  // -------------------------------------------------------------------------
  // Day 3: bill generation, corrections, breakdown, classification, review
  // -------------------------------------------------------------------------
  generateBill: (projectId: string, body?: { sheet_ids?: string[] }) =>
    request<BillGenerationResult>(
      `/projects/${projectId}/boq/generate`,
      jsonBody('POST', body ?? {}),
    ),
  mergeItems: (targetId: string, sourceIds: string[]) =>
    request<MergeItemsResponse>('/boq/items/merge', jsonBody('POST', { target_id: targetId, source_ids: sourceIds })),
  splitItem: (itemId: string, body: { entity_ids: string[]; description?: string }) =>
    request<SplitItemResponse>(`/boq/items/${itemId}/split`, jsonBody('POST', body)),
  reassignEntities: (itemId: string, entityIds: string[]) =>
    request<ReassignEntitiesResponse>(
      `/boq/items/${itemId}/reassign`,
      jsonBody('POST', { entity_ids: entityIds }),
    ),
  getItemBreakdown: (itemId: string) => request<ItemBreakdown>(`/boq/items/${itemId}/breakdown`),
  confirmEntity: (entityId: string) =>
    request<EntityActionResponse>(`/entities/${entityId}/confirm`, { method: 'POST' }),
  rejectEntity: (entityId: string, reason = '') =>
    request<EntityActionResponse>(`/entities/${entityId}/reject`, jsonBody('POST', { reason })),
  restoreEntity: (entityId: string) =>
    request<EntityActionResponse>(`/entities/${entityId}/restore`, { method: 'POST' }),
  bulkEntities: (body: { entity_ids: string[]; action: 'confirm' | 'reject' | 'restore'; reason?: string }) =>
    request<EntityActionResponse>('/entities/bulk', jsonBody('POST', body)),
  mergeEntities: (body: { keep_id: string; absorb_ids: string[] }) =>
    request<MergeEntitiesResponse>('/entities/merge', jsonBody('POST', body)),
  splitEntity: (entityId: string, body: { parts?: number; bboxes?: number[][] }) =>
    request<SplitEntityResponse>(`/entities/${entityId}/split`, jsonBody('POST', body)),
  addMissingEntity: (sheetId: string, body: EntityCreate) =>
    request<Entity>(`/sheets/${sheetId}/entities`, jsonBody('POST', body)),
  getClassification: (projectId: string, groupBy?: string) =>
    request<ClassificationNode[]>(
      `/projects/${projectId}/classification${groupBy ? `?group_by=${encodeURIComponent(groupBy)}` : ''}`,
    ),
  getReview: (projectId: string) => request<ReviewWorkspace>(`/projects/${projectId}/review`),
}
