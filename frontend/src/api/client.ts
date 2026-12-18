import type {
  BulkResult,
  JunctionPayload,
  PricingMode,
  SpecChangePreview,
  ChangePreview,
  EntityContributions,
  GenerateDryRun,
  GenerateOptions,
  GenerateSummary,
  ItemMeasurements,
  MeasureStatus,
  Measurement,
  MeasurementAdjustmentRow,
  ReviewPanelData,
  CalibrationPayload,
  Day5Status,
  DimensionAssociationPayload,
  DimensionExtractionResult,
  DimensionPayload,
  DimensionRevisionPayload,
  SnapPointsPayload,
  TwoPointPreview,
  AnalysisApplyResult,
  AnalysisDismissResult,
  AnalysisOptions,
  AnalysisRegionUpdateResult,
  AnalysisRun,
  AnalysisRunInput,
  AnalysisRunList,
  AnalysisRunWithAffected,
  AIReviewDecisionResult,
  AIReviewPlan,
  AIReviewRun,
  AIReviewRunList,
  AIReviewUndoResult,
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
  /** 'timeout' when the request was abandoned after the bounded wait. */
  code: string

  constructor(message: string, status: number, reasons: string[] = [], code = '') {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.reasons = reasons
    this.code = code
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

/**
 * Day 6: requests give up after a bounded wait instead of hanging the UI.
 * The caller keeps its own state (open dialogs keep their input); the message
 * says the server may still have finished so the user reloads before retrying.
 * Override for tests with localStorage "grandee.requestTimeoutMs".
 */
export function requestTimeoutMs(): number {
  try {
    const raw = Number(globalThis.localStorage?.getItem('grandee.requestTimeoutMs'))
    if (Number.isFinite(raw) && raw > 0) return raw
  } catch {
    /* storage unavailable */
  }
  return 120_000
}

export const TIMEOUT_MESSAGE =
  'The server did not answer in time. Your entries here are kept; the change may still have been saved — check the bill before retrying.'

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  const controller = typeof AbortController === 'function' ? new AbortController() : null
  const timer = controller ? setTimeout(() => controller.abort(), requestTimeoutMs()) : null
  try {
    response = await fetch(`/api${path}`, controller ? { ...init, signal: controller.signal } : init)
  } catch (cause) {
    if (controller?.signal.aborted) throw new ApiError(TIMEOUT_MESSAGE, 0, [], 'timeout')
    void cause
    throw new ApiError('Cannot reach the Grandee server. Is the backend running?', 0)
  } finally {
    if (timer) clearTimeout(timer)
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
  updateProject: (
    projectId: string,
    body: Partial<Pick<Project, 'name' | 'client_name' | 'location' | 'ai_enabled'>>,
  ) =>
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
      schedule_kind?: 'door' | 'window' | 'mixed'
      plan_sheet_ids?: string[]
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
  downloadExport: async (projectId: string, mode: ExportMode = 'draft', pricing: PricingMode = 'priced'): Promise<Blob> => {
    let response: Response
    try {
      response = await fetch(`/api/projects/${projectId}/export.xlsx?mode=${mode}&pricing=${pricing}`)
    } catch {
      throw new ApiError('Cannot reach the Grandee server. Is the backend running?', 0)
    }
    if (!response.ok) throw await errorFromResponse(response)
    return response.blob()
  },

  // ---- Day 5 measurement engine and measured BOQ ----
  measureStatus: () => request<MeasureStatus>('/day5/measure/status'),
  generateMeasuredBoq: (projectId: string, options: GenerateOptions) =>
    request<GenerateSummary | GenerateDryRun>(`/projects/${projectId}/boq/generate-measured`, jsonBody('POST', options)),
  itemMeasurements: (itemId: string) => request<ItemMeasurements>(`/items/${itemId}/measurements`),
  getMeasurement: (measurementId: string) => request<Measurement>(`/measurements/${measurementId}`),
  verifyMeasurement: (measurementId: string) =>
    request<Measurement>(`/measurements/${measurementId}/verify`, jsonBody('POST', {})),
  excludeMeasurement: (measurementId: string, excluded: boolean, reason: string) =>
    request<Measurement>(`/measurements/${measurementId}/exclude`, jsonBody('POST', { excluded, reason })),
  setMeasurementInput: (
    measurementId: string,
    name: string,
    body: { value?: string | null; unit?: string; note?: string; clear_override?: boolean; expected_version?: number; preview?: boolean },
  ) => request<ChangePreview | { changes: unknown[]; measurement: Measurement }>(
    `/measurements/${measurementId}/inputs/${encodeURIComponent(name)}`,
    jsonBody('PATCH', body),
  ),
  adjustmentAction: (adjustmentId: string, action: 'approve' | 'reject' | 'exclude' | 'undo' | 'restore', body: { reason?: string; preview?: boolean } = {}) =>
    request<MeasurementAdjustmentRow | ChangePreview>(`/adjustments/${adjustmentId}/${action}`, jsonBody('POST', body)),
  modifyAdjustment: (
    adjustmentId: string,
    body: { width?: string; height?: string; multiplier?: number; reason: string; approve?: boolean; preview?: boolean; expected_version?: number },
  ) => request<MeasurementAdjustmentRow | ChangePreview>(`/adjustments/${adjustmentId}`, jsonBody('PATCH', body)),
  addAdjustment: (measurementId: string, body: Record<string, unknown>) =>
    request<MeasurementAdjustmentRow | ChangePreview>(`/measurements/${measurementId}/adjustments`, jsonBody('POST', body)),
  entityContributions: (entityId: string) => request<EntityContributions>(`/entities/${entityId}/contributions`),
  reviewPanel: (projectId: string) => request<ReviewPanelData>(`/projects/${projectId}/review-panel`),
  // Day 6: preview an occurrence edit (rows, counts, approvals, rate status) — nothing is saved.
  previewEntityChange: (entityId: string, body: EntityPatch) =>
    request<SpecChangePreview>(`/entities/${entityId}/preview-change`, jsonBody('POST', body)),
  approveAdjustmentsBulk: (projectId: string, body: { preview?: boolean; adjustment_ids?: string[] }) =>
    request<(BulkResult & { approved: number }) | ChangePreview>(`/projects/${projectId}/adjustments/approve-bulk`, jsonBody('POST', body)),
  verifyMeasurementsBulk: (projectId: string, body: { preview?: boolean; measurement_ids?: string[] }) =>
    request<(BulkResult & { verified: number }) | ChangePreview>(`/projects/${projectId}/measurements/verify-bulk`, jsonBody('POST', body)),
  verifyItemsBulk: (projectId: string, body: { item_ids?: string[] } = {}) =>
    request<BulkResult & { verified: number }>(`/projects/${projectId}/items/verify-bulk`, jsonBody('POST', body)),
  listJunctions: (sheetId: string) => request<{ junctions: JunctionPayload[] }>(`/sheets/${sheetId}/junctions`),
  detectJunctions: (sheetId: string) =>
    request<{ junctions: JunctionPayload[]; tolerance_pt: number }>(`/sheets/${sheetId}/junctions/detect`, jsonBody('POST', { by: 'QS' })),
  reviewJunction: (junctionId: string, body: { status: string; through_wall_id?: string; by?: string }) =>
    request<{ junction: JunctionPayload; changes: unknown[] }>(`/junctions/${junctionId}/review`, jsonBody('POST', body)),
  patchTypedItem: (itemId: string, body: Record<string, unknown>) =>
    request<BOQItem>(`/items/${itemId}/typed`, jsonBody('PATCH', body)),
  insertRow: (sectionId: string, body: { row_kind?: string; quantity_type?: string; position?: number; description?: string; unit?: string }) =>
    request<BOQItem>(`/sections/${sectionId}/rows`, jsonBody('POST', body)),
  duplicateRow: (itemId: string) => request<BOQItem>(`/items/${itemId}/duplicate`, jsonBody('POST', {})),
  moveRow: (itemId: string, body: { section_id?: string; position: number }) =>
    request<BOQ>(`/items/${itemId}/move`, jsonBody('POST', body)),
  renumberSection: (sectionId: string) => request<BOQ>(`/sections/${sectionId}/renumber`, jsonBody('POST', {})),
  splitMeasured: (itemId: string, measurementIds: string[]) =>
    request<{ original: BOQItem; new: BOQItem }>(`/items/${itemId}/split-measured`, jsonBody('POST', { measurement_ids: measurementIds })),
  workbookUrl: (projectId: string, mode: ExportMode = 'draft') =>
    `/api/projects/${projectId}/boq-workbook.xlsx?mode=${mode}`,
  annotatedPdfUrl: (projectId: string) => `/api/projects/${projectId}/annotated.pdf`,
  downloadWorkbook: async (projectId: string, mode: ExportMode = 'draft'): Promise<Blob> => {
    let response: Response
    try {
      response = await fetch(`/api/projects/${projectId}/boq-workbook.xlsx?mode=${mode}`)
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
  /** `prioritySheetId` asks the server to find that sheet's plan regions first. */
  getAnalysisOptions: (projectId: string, prioritySheetId?: string | null) =>
    request<AnalysisOptions>(
      `/projects/${projectId}/analysis/options${
        prioritySheetId ? `?sheet_id=${encodeURIComponent(prioritySheetId)}` : ''
      }`,
    ),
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
  // Final extraction experiment: optional AI-assisted visual review
  // -------------------------------------------------------------------------
  getAIReviewPlan: (
    projectId: string,
    sheetId: string,
    params?: { analysis_run_id?: string | null; mode?: string; max_tiles?: number | null },
  ) => {
    const query = new URLSearchParams()
    if (params?.analysis_run_id) query.set('analysis_run_id', params.analysis_run_id)
    if (params?.mode) query.set('mode', params.mode)
    if (params?.max_tiles != null) query.set('max_tiles', String(params.max_tiles))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<AIReviewPlan>(`/projects/${projectId}/sheets/${sheetId}/ai-review/plan${suffix}`)
  },
  startAIReview: (
    projectId: string,
    sheetId: string,
    body: {
      analysis_run_id?: string | null
      mode?: string
      regions?: number[][]
      max_tiles?: number | null
    },
  ) =>
    request<AIReviewRun>(
      `/projects/${projectId}/sheets/${sheetId}/ai-review/runs`,
      jsonBody('POST', body),
    ),
  listAIReviewRuns: (projectId: string, sheetId?: string | null) =>
    request<AIReviewRunList>(
      `/projects/${projectId}/ai-review/runs${
        sheetId ? `?sheet_id=${encodeURIComponent(sheetId)}` : ''
      }`,
    ),
  getAIReviewRun: (runId: string) => request<AIReviewRun>(`/ai-review/runs/${runId}`),
  aiReviewDecision: (
    runId: string,
    body: {
      action: string
      group_id?: string
      candidate_id?: string
      omission_id?: string
      keep_candidate_id?: string
      source_group_id?: string
      target_group_id?: string
      candidate_ids?: string[]
      reason?: string
    },
  ) => request<AIReviewDecisionResult>(`/ai-review/runs/${runId}/decisions`, jsonBody('POST', body)),
  undoAIReviewDecision: (runId: string, decisionId: string) =>
    request<AIReviewUndoResult>(
      `/ai-review/runs/${runId}/decisions/${decisionId}/undo`,
      { method: 'POST' },
    ),
  aiReviewCropUrl: (runId: string, filename: string) =>
    `/api/ai-review/runs/${runId}/crops/${encodeURIComponent(filename)}`,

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
  // Stage 4E completion
  resolveScheduleIssue: (issueId: string, body: Record<string, unknown>) =>
    request<SchedulePairPayload>(`/schedule-issues/${issueId}/resolve`, jsonBody('POST', body)),
  confirmScheduleFields: (recordId: string, body: { fields: string[]; by?: string }) =>
    request<ScheduleRecordPayload>(`/schedule-records/${recordId}/confirm-fields`, jsonBody('POST', body)),
  // Day 5: dimension evidence and calibration
  day5Status: () => request<Day5Status>('/day5/status'),
  extractDimensions: (sheetId: string, body: { region?: number[] | null; convention?: string | null; by?: string }) =>
    request<DimensionExtractionResult>(`/sheets/${sheetId}/dimensions/extract`, jsonBody('POST', body)),
  listDimensions: (sheetId: string) =>
    request<{ sheet_id: string; dimensions: DimensionPayload[] }>(`/sheets/${sheetId}/dimensions`),
  getDimension: (dimensionId: string) => request<DimensionPayload>(`/dimensions/${dimensionId}`),
  createMeasurement: (sheetId: string, body: Record<string, unknown>) =>
    request<DimensionPayload>(`/sheets/${sheetId}/measurements`, jsonBody('POST', body)),
  patchDimension: (dimensionId: string, body: Record<string, unknown>) =>
    request<DimensionPayload>(`/dimensions/${dimensionId}`, jsonBody('PATCH', body)),
  confirmDimension: (dimensionId: string, body: { by?: string } = {}) =>
    request<DimensionPayload>(`/dimensions/${dimensionId}/confirm`, jsonBody('POST', body)),
  rejectDimension: (dimensionId: string, body: { by?: string; reason?: string } = {}) =>
    request<DimensionPayload>(`/dimensions/${dimensionId}/reject`, jsonBody('POST', body)),
  deleteDimension: (dimensionId: string, body: { by?: string; reason?: string } = {}) =>
    request<{ id: string; status: string }>(`/dimensions/${dimensionId}/delete`, jsonBody('POST', body)),
  replaceDimensionSource: (dimensionId: string, body: Record<string, unknown>) =>
    request<DimensionPayload>(`/dimensions/${dimensionId}/sources`, jsonBody('POST', body)),
  recalculateDimension: (dimensionId: string) =>
    request<DimensionPayload>(`/dimensions/${dimensionId}/recalculate`, jsonBody('POST', {})),
  dimensionRevisions: (dimensionId: string) =>
    request<{ dimension_id: string; revisions: DimensionRevisionPayload[] }>(`/dimensions/${dimensionId}/revisions`),
  addDimensionAssociation: (dimensionId: string, body: Record<string, unknown>) =>
    request<DimensionAssociationPayload>(`/dimensions/${dimensionId}/associations`, jsonBody('POST', body)),
  reviewDimensionAssociation: (associationId: string, body: { status: string; by?: string }) =>
    request<DimensionAssociationPayload>(`/dimension-associations/${associationId}/review`, jsonBody('POST', body)),
  interpretDimension: (dimensionId: string) =>
    request<DimensionPayload>(`/dimensions/${dimensionId}/ai-interpret`, jsonBody('POST', {})),
  deriveDimension: (sheetId: string, body: { overall_id: string; component_ids: string[]; target_id?: string | null; by?: string }) =>
    request<DimensionPayload>(`/sheets/${sheetId}/dimension-chains/derive`, jsonBody('POST', body)),
  snapPoints: (sheetId: string) => request<SnapPointsPayload>(`/sheets/${sheetId}/snap-points`),
  listCalibrations: (sheetId: string) =>
    request<{ sheet_id: string; calibrations: CalibrationPayload[] }>(`/sheets/${sheetId}/calibrations`),
  autoCalibrate: (sheetId: string, body: { region?: number[] | null; viewport_label?: string; tolerance_pct?: number; by?: string }) =>
    request<CalibrationPayload>(`/sheets/${sheetId}/calibrations/auto`, jsonBody('POST', body)),
  previewTwoPoint: (sheetId: string, body: { points: number[][]; distance: number | string; unit: string }) =>
    request<TwoPointPreview>(`/sheets/${sheetId}/calibrations/two-point`, jsonBody('POST', { ...body, preview_only: true })),
  createTwoPoint: (sheetId: string, body: Record<string, unknown>) =>
    request<CalibrationPayload>(`/sheets/${sheetId}/calibrations/two-point`, jsonBody('POST', body)),
  printedScale: (sheetId: string, body: { scale: string; paper?: string | null; region?: number[] | null; viewport_label?: string; by?: string }) =>
    request<CalibrationPayload>(`/sheets/${sheetId}/calibrations/printed-scale`, jsonBody('POST', body)),
  confirmCalibration: (calibrationId: string, body: { by?: string; acknowledge_warnings?: boolean; note?: string }) =>
    request<CalibrationPayload>(`/calibrations/${calibrationId}/confirm`, jsonBody('POST', body)),
  rejectCalibration: (calibrationId: string, body: { by?: string; reason?: string } = {}) =>
    request<CalibrationPayload>(`/calibrations/${calibrationId}/reject`, jsonBody('POST', body)),
  checkCalibration: (calibrationId: string, body: { dimension_ids?: string[]; manual?: Record<string, unknown>[]; by?: string }) =>
    request<{ calibration: CalibrationPayload; results: CalibrationPayload['check_results'] }>(
      `/calibrations/${calibrationId}/check`,
      jsonBody('POST', body),
    ),
}
