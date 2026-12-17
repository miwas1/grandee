export interface Sheet {
  id: string
  drawing_id: string
  page_number: number
  sheet_number: string
  title: string
  revision: string
  floor: string
  width_pt: number
  height_pt: number
  rotation: number
  display_name: string
  full_label: string
  entity_count: number
  linked_count: number
  /** False for reference or duplicate views: excluded from quantities. */
  counts_toward_quantities: boolean
  updated_at?: string
  affected_item_ids?: string[]
  affected_items?: SheetScopeImpactRow[]
}

export interface SheetScopeImpactRow {
  item_id: string
  code: string
  description: string
  unit: string
  linked_before: number
  linked_after: number
  effective_before: string
  effective_after: string
  amount_before: string | null
  amount_after: string | null
  amount_delta: string | null
  overridden: boolean
  will_invalidate_verification: boolean
}

export interface SheetScopePreview {
  sheet_id: string
  sheet_label: string
  current: boolean
  proposed: boolean
  affected_item_ids: string[]
  items: SheetScopeImpactRow[]
}

export interface Drawing {
  id: string
  project_id: string
  title: string
  original_filename: string
  page_count: number
  size_bytes: number
  sha256: string
  created_at: string
  sheets: Sheet[]
}

export interface Project {
  id: string
  name: string
  client_name: string
  location: string
  currency: string
  created_at: string
  updated_at: string
  drawings: Drawing[]
  drawing_count: number
  sheet_count: number
  entity_count: number
  item_count: number
}

export interface EntityType {
  id: string
  code: string
  name: string
  category: 'door' | 'window' | 'opening' | 'wall' | 'area' | 'other'
  default_unit: string
  description: string
  is_system: boolean
}

/** A confirmed or unconfirmed fact about one occurrence. Unknown keys are preserved. */
export interface EntityAttribute {
  value: string
  confirmed: boolean
  source: 'user' | 'drawing' | 'schedule' | 'detector'
}

export interface Entity {
  id: string
  sheet_id: string
  entity_type_id: string
  type_code: string
  type_name: string
  category: string
  unit: string
  label: string
  reference: string
  x: number | null
  y: number | null
  points: number[][]
  /** Optional symbol boundary [x0, y0, x1, y1] (normalised, unrotated page). */
  bbox?: number[]
  notes: string
  source: string
  verification: 'unverified' | 'verified' | 'rejected'
  confidence: number | null
  boq_item_id: string | null
  boq_item_code: string | null
  boq_item_description: string | null
  /** Tag or mark read from the drawing (D01). Never an occurrence ID. */
  tag: string
  subtype: string
  attributes: Record<string, EntityAttribute>
  /** Detection evidence summary (detector, method, raw_score, run_id, candidate_id…). */
  evidence: Record<string, unknown>
  detection_key: string
  analysis_run_id: string | null
  duplicate_of_id: string | null
  rejection_reason: string
  boq_assignment: '' | 'auto' | 'manual'
  verified_at: string | null
  affected_item_ids?: string[]
  created_at: string
  updated_at: string
}

export interface Adjustment {
  id: string
  kind: 'adjustment' | 'override'
  previous_value: string | null
  new_value: string | null
  reason: string
  created_at: string
}

export interface BOQItem {
  id: string
  section_id: string
  code: string
  description: string
  unit: string
  rate: string | null
  quantity_adjustment: string
  adjustment_reason: string
  override_quantity: string | null
  override_reason: string
  derived_quantity: string
  effective_quantity: string
  amount: string | null
  linked_count: number
  verification_state: 'unverified' | 'verified' | 'stale'
  verified_at: string | null
  verified_quantity: string | null
  sort_order: number
  adjustments: Adjustment[]
  updated_at: string
  /** Grid reference summary (display only; never feeds the quantity). */
  references?: ItemReferenceSummary
  /** Day 3 takeoff fields. */
  origin: 'manual' | 'generated'
  group_key: string
  description_source: 'generated' | 'user'
  flags: string[]
  confirmed_count: number
  pending_count: number
  rejected_count: number
}

export interface ItemReferenceSummary {
  texts: string[]
  review: number
  missing: number
  generated: number
}

export interface BOQSection {
  id: string
  code: string
  title: string
  sort_order: number
  items: BOQItem[]
  subtotal: string
  incomplete: boolean
  /** Set on sections owned by bill generation: door, window or opening. */
  generated_category?: '' | 'door' | 'window' | 'opening'
}

export interface BOQ {
  sections: BOQSection[]
  total: string
  item_count: number
  incomplete: boolean
  currency: string
}

export interface ItemSummarySheet {
  sheet_id: string
  sheet_number: string
  sheet_label: string
  sheet_title: string
  revision: string
  drawing_id: string
  drawing_title: string
  page_number: number
  count: number
  entity_ids: string[]
}

export interface ItemSummary {
  item_id: string
  linked_count: number
  derived_quantity: string
  effective_quantity: string
  override_quantity: string | null
  sheets: ItemSummarySheet[]
  last_updated: string
}

export interface HistoryStatus {
  undo_available: boolean
  redo_available: boolean
  last_action: string | null
}

export type Tool = 'select' | 'door' | 'window' | 'wall' | 'area' | 'axis'

export type EntityPatch = Partial<{
  entity_type_id: string
  x: number
  y: number
  points: number[][]
  label: string
  notes: string
  verification: string
  boq_item_id: string | null
  tag: string
  subtype: string
  attributes: Record<string, EntityAttribute>
  bbox: number[]
}>

export type EntityCreate = {
  entity_type_id: string
  x?: number | null
  y?: number | null
  points?: number[][]
  label?: string
  notes?: string
  boq_item_id?: string | null
  tag?: string
  subtype?: string
  attributes?: Record<string, EntityAttribute>
  bbox?: number[]
  source?: string
  verification?: string
}

export type ItemPatch = Partial<{
  code: string
  description: string
  unit: string
  rate: string | null
  quantity_adjustment: string
  adjustment_reason: string
  override_quantity: string | null
  override_reason: string
  reason: string
}>

// ---------------------------------------------------------------------------
// Architectural grids
// ---------------------------------------------------------------------------
export type NormPoint = [number, number]

export interface GridLabel {
  id: string
  axis_id: string | null
  end: 'start' | 'end' | 'none'
  original_text: string
  normalised_text: string
  x: number
  y: number
  size_pt: number
  enclosure: 'circle' | 'rectangle' | 'hexagon' | 'none'
  text_source: string
  confidence: number | null
  unread: boolean
  needs_review: boolean
}

export interface GridAxis {
  id: string
  system_id: string
  sheet_id: string
  label: string
  original_label: string
  normalised_label: string
  label_source: string
  angle_deg: number
  family: number
  start: NormPoint
  end: NormPoint
  region: number[]
  supporting_geometry: Record<string, unknown>
  detection_method: 'vector' | 'raster' | 'hybrid' | 'manual'
  detection_status: 'accepted' | 'uncertain' | 'manual'
  /** Heuristic detection score. Not a probability. */
  confidence: number | null
  score_components: { positive?: Record<string, number>; negative?: Record<string, number> }
  reasons: string[]
  verification: 'unverified' | 'confirmed' | 'rejected'
  source: 'detected' | 'manual' | 'generated'
  user_modified: boolean
  locked: boolean
  ambiguous: boolean
  /** Generated axes only: why it sits where it does. */
  basis: '' | 'existing_axis' | 'wall_alignment' | 'repeated_alignment' | 'boundary' | 'uniform' | 'user'
  derived_from: string | null
  sort_order: number
  labels: GridLabel[]
}

export interface GridIntersection {
  id: string
  axis_a: string
  axis_b: string
  x: number
  y: number
  label: string
}

export interface GridBay {
  id: string
  a_start: string
  a_end: string
  b_start: string
  b_end: string
  polygon: NormPoint[]
  label: string
}

export interface GridSystem {
  id: string
  sheet_id: string
  run_id: string | null
  name: string
  region: number[]
  family_angles: number[]
  status: 'proposed' | 'confirmed' | 'rejected'
  source: 'detected' | 'manual' | 'generated'
  user_modified: boolean
  missing_corners: number
  duplicate_labels: string[]
  settings: Partial<ReferenceSettings> & { region_index?: number }
  generation_report: {
    orientation_deg?: number
    notes?: string[]
    families?: Record<string, { bases?: Record<string, number>; fallback?: string; reason?: string; minor_alignments_ignored?: number }>
  }
  counts: { axes: number; confirmed: number; uncertain: number; rejected: number; intersections: number; bays: number }
  axes: GridAxis[]
  intersections: GridIntersection[]
  bays: GridBay[]
}

export interface GridRun {
  id: string
  status: 'completed' | 'failed'
  mode: string
  engine_version: string
  summary: {
    created?: number
    preserved?: number
    suppressed?: number
    accepted?: number
    uncertain?: number
    rejected_candidates?: number
    systems?: number
    mode?: string
    ocr?: { available?: boolean; read?: number; used?: boolean }
    notes?: string[]
  }
  error: string
  duration_s: number
  created_at: string
}

export interface SheetGrids {
  sheet_id: string
  systems: GridSystem[]
  latest_run: GridRun | null
  history: HistoryStatus
  version: number
  run?: GridRun
  detail?: string
  generated?: string[]
}

export interface GridCandidateDiagnostic {
  id: number
  family: number
  angle: number
  start: NormPoint
  end: NormPoint
  length_pt: number
  status: 'accepted' | 'uncertain' | 'rejected'
  score: number
  components: Record<string, number>
  penalties: Record<string, number>
  label: string
  reasons: string[]
  width_pt: number
  dashed: boolean
  gaps: number
}

export interface GridLabelDiagnostic {
  id: number
  center: NormPoint
  size_pt: number
  enclosure: string
  text: string
  normalised: string
  source: string
  confidence: number | null
  valid: boolean
  unread: boolean
  divided: boolean
  multi_line: boolean
}

export interface GridDiagnostics {
  mode: string
  notes: string[]
  orientations: number[]
  timings: Record<string, number>
  ocr: { available: boolean; read: number; used: boolean }
  counts: Record<string, number>
  segments: [number, number, number, number][]
  segments_truncated: boolean
  candidates: GridCandidateDiagnostic[]
  labels: GridLabelDiagnostic[]
  associations: { label_id: number; candidate_id: number; end: 'start' | 'end'; along_gap_pt: number; offset_pt: number; quality: number }[]
}

export type GridAxisPatch = Partial<{
  label: string
  start: NormPoint
  end: NormPoint
  rotate_deg: number
  translate: NormPoint
  verification: GridAxis['verification']
  locked: boolean
}>

// ---------------------------------------------------------------------------
// Day 2: coverage, reference grids, references, versions, issues
// ---------------------------------------------------------------------------
export type CoverageClass = 'complete' | 'partial' | 'unusable' | 'none'

export interface CoverageRegion {
  id: string
  region_index: number
  region: number[]
  system_ids: string[]
  classification: CoverageClass
  override: CoverageClass | null
  override_reason: string
  effective: CoverageClass
  label: string
  metrics: {
    axes: number
    usable_axes: number
    orientations?: number
    family_angles?: number[]
    label_availability?: number
    spatial_coverage?: number
    intersection_coverage?: number
    intersections?: number
    expected_intersections?: number
    uncertainty?: number
    uncertain_axes?: number
  }
  reasons: string[]
  recommendation: string
  assessed_at: string
}

export interface SheetCoverage {
  sheet_id: string
  profile: { mode: string; orientation_deg: number; regions: { box: number[] }[]; notes: string[] } | null
  regions: CoverageRegion[]
}

export interface ReferenceSettings {
  mode: 'auto' | 'uniform'
  orientation_deg: number | null
  region_index: number | null
  extent: number[] | null
  origin: number[] | null
  max_axes: number
  count_across: number
  count_up: number
  spacing_across_mm: number | null
  spacing_up_mm: number | null
  label_across: 'numeric' | 'alpha'
  label_up: 'numeric' | 'alpha'
  prefix: string
  include_existing: boolean
}

export interface GridReference {
  id: string
  entity_id: string
  system_id: string
  system_name: string
  source: 'original' | 'generated'
  source_label: string
  system_status: string
  is_primary: boolean
  geometry_kind: 'point' | 'linear' | 'polygon'
  relation: string
  grid_text: string
  full_text: string
  entity_text: string
  axes: { a_start: string | null; a_end: string | null; b_start: string | null; b_end: string | null; aligned: string | null }
  highlight_axis_ids: string[]
  system_axis_ids: string[]
  bays: { a: string[]; b: string[] }[]
  outside: boolean
  partly_outside: boolean
  diagonal: boolean
  status: 'current' | 'review'
  review_reason: string
  grid_version: number
  computed_at: string
}

export interface EntityReferences {
  entity_id: string
  label: string
  type_code: string
  type_name: string
  category: string
  verification: string
  source: string
  sheet_id: string
  drawing_id: string
  drawing_title: string
  drawing_number: string
  revision: string
  floor: string
  page_number: number
  focus_box: number[]
  quantity: string
  unit: string
  x: number | null
  y: number | null
  points: number[][]
  primary: GridReference | null
  alternatives: GridReference[]
  grid_text: string
  full_text: string
  entity_text: string
  reference_source: 'original' | 'generated' | 'none'
  status: 'current' | 'review' | 'missing'
  history_count: number
  history?: { id: number; display: string; system_source: string; was_primary: boolean; grid_version: number; reason: string; superseded_at: string }[]
}

export interface ItemReferences {
  item_id: string
  code: string
  description: string
  unit: string
  linked_count: number
  effective_quantity: string
  review_count: number
  missing_count: number
  entities: EntityReferences[]
}

export interface SheetReferences {
  sheet_id: string
  grid_version: number
  entities: EntityReferences[]
}

export interface GridVersion {
  id: number
  number: number
  action: string
  user_change: boolean
  summary: {
    axes?: number
    references?: { entities: number; changed: number; flagged: number; created: number; removed: number }
    changes?: { added: string[]; removed: string[]; moved: string[]; renamed: string[] }
  }
  axis_count: number
  created_at: string
}

export interface ReferenceIssue {
  id: string
  number: number
  title: string
  note: string
  created_at: string
  count: number
}

/** A request to show part of a sheet: zoom to a normalised box. */
export interface FocusRequest {
  sheetId: string
  box: number[]
  nonce: number
}

// ---------------------------------------------------------------------------
// Day 3 benchmark annotations
// ---------------------------------------------------------------------------
export type AnnotationCategory = 'door' | 'window'
export type AnnotationGeometryType = 'bbox' | 'segment'
export type AnnotationTool =
  | 'select'
  | 'door-bbox'
  | 'window-bbox'
  | 'door-segment'
  | 'window-segment'
  | 'exclude'

export type AnnotationRegionKind = 'eligible' | 'excluded' | 'legend' | 'schedule' | 'irrelevant'

export interface AnnotationObject {
  id: string
  annotation_set_id: string
  sheet_id: string
  category: AnnotationCategory
  geometry_type: AnnotationGeometryType
  bbox: number[]
  segment: number[][]
  tag: string
  classification_confirmed: boolean
  ambiguous: boolean
  source: 'manual' | 'imported' | 'ai'
  notes: string
  created_at: string
  updated_at: string
}

export interface AnnotationRegion {
  id: string
  annotation_set_id: string
  sheet_id: string
  kind: AnnotationRegionKind
  bbox: number[]
  label: string
  notes: string
  source: 'manual' | 'imported' | 'ai'
  created_at: string
}

export interface AnnotationPageRow {
  sheet_id: string
  page_number: number
  sheet_number: string
  title: string
  width_pt: number
  height_pt: number
  status: 'unannotated' | 'in_progress' | 'fully_annotated'
  notes: string
  objects: AnnotationObject[]
  regions: AnnotationRegion[]
}

export interface AnnotationSetSummary {
  id: string
  drawing_id: string
  version_label: string
  reviewer: string
  notes: string
  origin: 'human' | 'imported' | 'ai'
  document_format: string
  is_ground_truth: boolean
  status: 'draft' | 'frozen'
  created_at: string
  updated_at: string
  object_count: number
  door_count: number
  window_count: number
  ambiguous_count: number
  unconfirmed_count: number
  region_count: number
  fully_annotated_pages: number
  page_count: number
}

export interface AnnotationSetDetail extends AnnotationSetSummary {
  drawing: {
    id: string
    filename: string
    title: string
    sha256: string
    page_count: number
    project: string
  }
  pages: AnnotationPageRow[]
}

// ---------------------------------------------------------------------------
// Day 3 detector lab (visual debugging)
// ---------------------------------------------------------------------------
export interface DetectionCandidate {
  candidate_id: string
  entity_category: 'door' | 'window'
  proposed_subtype: string
  bbox: number[]
  centre: number[]
  orientation_deg: number | null
  source_document: string
  source_document_sha256?: string
  source_page: number
  source_region: { id: string; bbox: number[]; format?: string; project?: string; family?: string }
  supporting_primitives: Record<string, unknown>[]
  associated_text: Record<string, unknown>[]
  detection_method: string
  raw_score: number
  algorithm_version: string
  supporting_evidence: Record<string, unknown>
  detector_key: string
  opening_segment: number[][] | null
  status?: 'matched' | 'false_positive' | 'duplicate' | 'unreviewed'
}

export interface DetectionRunSummary {
  id: string
  sheet_id: string
  detector_key: string
  detector_name: string
  algorithm_version: string
  status: 'completed' | 'failed' | 'unavailable'
  config: Record<string, unknown>
  region_inputs: { region_id: string; bbox: number[]; page_number: number; format?: string }[]
  diagnostics: Record<string, unknown>
  metadata: Record<string, unknown>
  duration_s: number
  error: string
  created_at: string
  candidate_count: number
  candidates?: DetectionCandidate[]
}

export interface DetectorCatalogRow {
  key: string
  name: string
  version: string
  categories: string[]
  requires: string[]
  available: boolean
  unavailable_reason: string
  description: string
}

export interface SheetDetectors {
  detectors: DetectorCatalogRow[]
  ensemble_combinations: Record<string, string[]>
  runs: DetectionRunSummary[]
}

export interface DetectionReview {
  status: 'measured' | 'unmeasured_no_reference_annotations' | string
  annotation_set: { id: string; version_label: string; is_ground_truth: boolean } | null
  summary: {
    true_positives: number | null
    false_positives: number | null
    false_negatives: number | null
    precision: number | null
    recall: number | null
    f1: number | null
    duplicate_predictions?: number
    note?: string
  }
  candidate_status: Record<
    string,
    { status: 'matched' | 'false_positive' | 'duplicate'; reference_id: string | null; similarity?: number; match_type?: string }
  >
  missed_references: {
    id: string
    category: string
    bbox: number[]
    segment?: number[][]
    tag: string
    ambiguous: boolean
    geometry_type?: string
  }[]
}

// ---------------------------------------------------------------------------
// Find Similar (symbol search and correction)
// ---------------------------------------------------------------------------
export type SymbolCategory = 'door' | 'window' | 'other'
export type ExampleSource = 'rectangle' | 'entity' | 'candidate' | 'match'
export type SearchScope = 'region' | 'sheet' | 'floor' | 'drawings' | 'project'
export type MatchKind = 'new' | 'existing' | 'confirmed' | 'previously_rejected' | 'example'
export type MatchStatus = 'proposed' | 'accepted' | 'rejected'
export type DecisionAction = 'accept' | 'reject' | 'reset'

export interface SymbolExample {
  id: string
  template_id: string
  polarity: 'positive' | 'negative'
  sheet_id: string
  sheet_label: string
  page_number: number
  bbox: number[]
  source_kind: ExampleSource
  source_ref: string
  entity_id: string | null
  tags: string[]
  has_vector: boolean
  note: string
  created_at: string
}

export interface SymbolTemplate {
  id: string
  project_id: string
  name: string
  category: SymbolCategory
  entity_type_id: string | null
  entity_type_code: string | null
  boq_item_id: string | null
  boq_item_code: string | null
  boq_item_description: string | null
  dpi: number
  version: number
  created_at: string
  updated_at: string
  examples: SymbolExample[]
  positive_count: number
  negative_count: number
}

export interface SymbolSource {
  source_kind: ExampleSource
  sheet_id?: string | null
  bbox?: number[] | null
  entity_id?: string | null
  run_id?: string | null
  candidate_id?: string | null
  match_id?: string | null
}

export interface SearchOptionsInput {
  rotation?: 'none' | 'orthogonal' | 'any'
  rotation_step?: number
  mirror?: boolean
  scale_min?: number
  scale_max?: number
  exclude_confirmed?: boolean
  use_vector?: boolean
  use_text?: boolean
}

export interface MatchEntitySummary {
  id: string
  label: string
  type_code: string
  type_name: string
  category: string
  verification: string
  source: string
  boq_item_id: string | null
  boq_item_code: string | null
  boq_item_description: string | null
}

export interface SimilarityMatch {
  id: string
  search_id: string
  sheet_id: string
  drawing_id: string
  drawing_title: string
  sheet_label: string
  sheet_title: string
  page_number: number
  floor: string
  grid_reference: string | null
  bbox: number[]
  centre: number[]
  rotation: number
  mirrored: boolean
  scale: number
  score: number
  components: Record<string, number | null>
  flags: string[]
  tags: string[]
  kind: MatchKind
  status: MatchStatus
  existing: MatchEntitySummary | null
  entity_id: string | null
  created_entity: boolean
  proposed_entity_type_id: string | null
  proposed_entity_type_code: string | null
  proposed_boq_item_id: string | null
  proposed_boq_set: boolean
  decided_at: string | null
}

export interface SimilaritySearch {
  id: string
  project_id: string
  template_id: string
  template_name: string
  template_version: number
  template_current_version: number
  category: SymbolCategory
  scope: SearchScope
  scope_params: Record<string, unknown>
  options: Record<string, unknown>
  status: 'running' | 'completed' | 'cancelled' | 'failed'
  progress: { sheets_total: number; sheets_done: number; fraction: number; current_sheet_id: string | null }
  sheet_errors: Record<string, string>
  stats: {
    proposals_computed?: number
    proposals_cached?: number
    matches?: number
    timings?: Record<string, number>
    per_sheet?: Record<string, { matches: number; seconds: number; proposals_cached: number; proposals_computed: number }>
  }
  error: string
  duration_s: number
  created_at: string
  finished_at: string | null
  display_threshold: number
  store_floor: number
  matches?: SimilarityMatch[]
}

export interface DecisionOperation {
  match_id: string
  sheet_id: string
  bbox: number[]
  op: 'create' | 'merge' | 'duplicate' | 'reject' | 'reset' | 'skip'
  reason?: string
  entity_id?: string
  entity_label?: string
  entity_type_code?: string
  reclassified?: boolean
  boq_item_id?: string | null
  remove_entity?: { entity_id: string; label: string; boq_item_id: string | null } | null
}

export interface QuantityImpact {
  item_id: string
  code: string
  description: string
  unit: string
  linked_before: number
  linked_after: number
  count_delta: number
  derived_before: string
  derived_after: string
  effective_before: string
  effective_after: string
  overridden: boolean
  rate: string | null
  amount_before: string | null
  amount_after: string | null
  amount_delta: string | null
  verification_state: string
  will_invalidate_verification: boolean
}

export interface DecisionPlan {
  action: DecisionAction
  operations: DecisionOperation[]
  summary: {
    selected: number
    new_occurrences: number
    existing_confirmed: number
    reclassified: number
    duplicates_collapsed: number
    rejected: number
    reset: number
    skipped: number
    occurrences_removed: number
    unlinked_new: number
  }
  items: QuantityImpact[]
  /** Server-computed Decimal sum of amount_delta; null when any row has no rate. */
  net_amount_delta: string | null
  applied?: boolean
  negatives_added?: number
  created_entity_ids?: string[]
  matches?: SimilarityMatch[]
}

export interface SimilaritySettings {
  training_consent: boolean
  consent_changed_at: string | null
  consent_note: string
  feedback: { positive_examples: number; negative_examples: number; decisions: number }
  notice: string
}

// ---------------------------------------------------------------------------
// Day 3 takeoff integration: breakdown, classification, review, export
// ---------------------------------------------------------------------------
export type ExportMode = 'draft' | 'reviewed'

export type ClassificationDimension =
  | 'category'
  | 'subtype'
  | 'drawing'
  | 'floor'
  | 'grid'
  | 'tag'
  | 'material'
  | 'dimensions'

export interface ClassificationNode {
  key: string
  label: string
  count: number
  confirmed: number
  pending: number
  entity_ids: string[]
  children: ClassificationNode[]
}

export interface BreakdownOccurrence {
  id: string
  label: string
  reference: string
  tag: string
  type_code: string
  type_name: string
  category: string
  subtype: string
  sheet_id: string
  sheet: string
  sheet_number: string
  sheet_title: string
  revision: string
  drawing_id: string
  drawing: string
  page: number
  floor: string
  grid_reference: string
  grid_reference_full: string
  grid_axis_ids: string[]
  verification: 'unverified' | 'verified' | 'rejected'
  source: string
  confidence: number | null
  boq_item_id: string | null
  boq_assignment: '' | 'auto' | 'manual'
  x: number | null
  y: number | null
  bbox: number[]
  evidence: Record<string, unknown>
  attributes: Record<string, EntityAttribute>
  notes: string
  rejection_reason: string
  counts_toward_quantities: boolean
  excluded: boolean
}

export interface BreakdownDrawingRow {
  sheet_id: string
  sheet: string
  sheet_number: string
  sheet_label: string
  sheet_title: string
  revision: string
  drawing_id: string
  drawing: string
  page: number
  floor: string
  counts_toward_quantities: boolean
  confirmed: number
  pending: number
  total: number
}

export interface BreakdownFloorRow {
  floor: string
  confirmed: number
  pending: number
  total: number
}

export interface BreakdownGridLocation {
  text: string
  count: number
  confirmed: number
  pending: number
  axis_ids: string[]
}

export interface ItemBreakdown {
  item_id: string
  code: string
  description: string
  unit: string
  origin: 'manual' | 'generated'
  group_key: string
  description_source: 'generated' | 'user'
  occurrences: BreakdownOccurrence[]
  rejected_candidates: BreakdownOccurrence[]
  by_drawing: BreakdownDrawingRow[]
  by_floor: BreakdownFloorRow[]
  grid_locations: BreakdownGridLocation[]
  confirmed_quantity: string
  pending_quantity: string
  linked_count: number
  rejected_count: number
  quantity_adjustment: string
  override_quantity: string
  derived_quantity: string
  effective_quantity: string
  rate: string | null
  amount: string | null
  adjustments: Adjustment[]
  excluded: BreakdownOccurrence[]
  flags: string[]
  verification_state: 'unverified' | 'verified' | 'stale'
}

// Review workspace -----------------------------------------------------------
export interface ReviewQueueItem {
  entity_id: string | null
  item_id: string | null
  sheet_id: string | null
  reason: string
  label: string
}

export interface ReviewUnverifiedItem extends ReviewQueueItem {
  score: number
  category: string
  tag: string
  source: string
}

export interface ReviewDuplicateItem extends ReviewQueueItem {
  other_entity_id: string
  entity_ids: string[]
  sheet_ids: string[]
}

export interface ReviewUnclassifiedItem extends ReviewQueueItem {
  category: string
  tag: string
  subtype: string
}

export interface ReviewMissingReferenceItem extends ReviewQueueItem {
  has_grid_reference?: boolean
  has_bill_row?: boolean
  item_code?: string
}

export interface ReviewConflictItem extends ReviewQueueItem {
  tag?: string
  category?: string
  item_code?: string
  flags?: string[]
}

export interface ReviewUnreviewedRegionItem extends ReviewQueueItem {
  region_id: string
  run_id: string
  bbox: number[]
  source: string
}

export interface ReviewEmptyCellItem extends ReviewQueueItem {
  region_id: string
  run_id: string
  cell: number[]
  cell_row: number
  cell_col: number
  bbox: number[]
}

export interface ReviewQueues {
  unverified: ReviewUnverifiedItem[]
  possible_duplicates: ReviewDuplicateItem[]
  unclassified: ReviewUnclassifiedItem[]
  missing_references: ReviewMissingReferenceItem[]
  conflicting_classifications: ReviewConflictItem[]
  unreviewed_regions: ReviewUnreviewedRegionItem[]
  empty_cells: ReviewEmptyCellItem[]
}

export type ReviewQueueName = keyof ReviewQueues

export type ReviewAccuracy =
  | { status: 'unmeasured'; reason: string }
  | {
      status: 'measured'
      precision: number | null
      recall: number | null
      f1: number | null
      true_positives: number
      false_positives: number
      false_negatives: number
      predicted_count: number
      reference_count: number
      iou_threshold: number
      sheets_measured: string[]
      sheets_total: number
      reference_sets: { id: string; version_label: string; drawing_id: string }[]
      note?: string
    }

export interface ReviewCompletion {
  occurrences_total: number
  verified: number
  rejected: number
  unverified: number
  regions_total: number
  regions_reviewed: number
  /** Share of occurrences reviewed (verified + rejected) / total. Never accuracy. */
  percent_verified: number
  accuracy: ReviewAccuracy
}

export interface ReviewWorkspace {
  project_id: string
  generated_at: string
  queues: ReviewQueues
  counts: Record<ReviewQueueName, number>
  completion: ReviewCompletion
}

// Bill generation and corrections -------------------------------------------
export interface BillGenerationResult {
  created_items: number
  updated_items: number
  removed_items: number
  assigned: number
  conflicts: number
  affected_item_ids: string[]
}

export interface EntityActionResponse {
  action: 'confirm' | 'reject' | 'restore'
  affected_item_ids: string[]
  updated_entity_ids: string[]
  count: number
}

export interface MergeEntitiesResponse {
  affected_item_ids: string[]
  keep_id: string
  absorbed_ids: string[]
  merged_count: number
  keep: Entity
}

export interface SplitEntityResponse {
  affected_item_ids: string[]
  entity_id: string
  new_entity_ids: string[]
  split_count: number
  entity: Entity
  new_entities: Entity[]
}

export interface MergeItemsResponse {
  affected_item_ids: string[]
  target_id: string
  merged_source_ids: string[]
  moved_entity_ids: string[]
  item: BOQItem
}

export interface SplitItemResponse {
  affected_item_ids: string[]
  item_id: string
  new_item_id: string
  moved_entity_ids: string[]
  item: BOQItem
  new_item: BOQItem
}

export interface ReassignEntitiesResponse {
  affected_item_ids: string[]
  target_id: string
  moved_entity_ids: string[]
  item: BOQItem
}

export interface SheetPatch {
  sheet_number?: string
  title?: string
  revision?: string
  floor?: string
  rotation?: number
  counts_toward_quantities?: boolean
  updated_at?: string
}

// ---------------------------------------------------------------------------
// Analyse Drawings
// ---------------------------------------------------------------------------
export type AnalysisCategory = 'door' | 'window'
export type AnalysisRunStatus =
  | 'queued'
  | 'running'
  | 'awaiting_review'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'partial'
export type AnalysisChangeKind =
  | 'new'
  | 'unchanged'
  | 'suppressed_rejected'
  | 'kept_manual'
  | 'class_change'
  | 'missing'
export type AnalysisChangeStatus = 'proposed' | 'applied' | 'dismissed'
export type AnalysisRegionStatus = 'unreviewed' | 'reviewed' | 'no_entities'
export type AnalysisRegionSource = 'detected' | 'user' | 'manifest'

export interface AnalysisRegionOption {
  bbox: number[]
  region_id: string
  source: string
}

export interface AnalysisSheetOption {
  id: string
  drawing_id: string
  drawing_title: string
  page_number: number
  sheet_number: string
  title: string
  revision: string
  floor: string
  width_pt: number
  height_pt: number
  display_name: string
  full_label: string
  counts_toward_quantities: boolean
  regions: AnalysisRegionOption[]
  regions_error: string
}

export interface AnalysisDrawingOption {
  id: string
  title: string
  original_filename: string
  page_count: number
  sheets: AnalysisSheetOption[]
}

export interface AnalysisDetectorOption {
  key: string
  name: string
  version: string
  categories: string[]
  requires: string[]
  available: boolean
  unavailable_reason: string
  description: string
}

export interface AnalysisAiOption {
  available: boolean
  reason: string
  detector: string
}

export interface AnalysisOptions {
  project_id: string
  drawings: AnalysisDrawingOption[]
  sheets: AnalysisSheetOption[]
  categories: AnalysisCategory[]
  category_labels: Record<AnalysisCategory, string>
  detectors: AnalysisDetectorOption[]
  default_detectors: string[]
  ensemble: { key: string; name: string; version: string; always: boolean }
  min_score_default: number
  auto_apply_default: boolean
  generate_boq_default: boolean
  ai: AnalysisAiOption
}

export interface AnalysisRunInput {
  sheet_ids: string[]
  regions?: Record<string, number[][]>
  categories?: AnalysisCategory[]
  detectors?: string[]
  min_score?: number
  ai_assisted?: boolean
  auto_apply?: boolean
  generate_boq?: boolean
}

export interface AnalysisConfig {
  sheet_ids: string[]
  regions: Record<string, number[][]>
  categories: AnalysisCategory[]
  detectors: string[]
  min_score: number
  ai_assisted: boolean
  auto_apply: boolean
  generate_boq: boolean
}

export type AnalysisSheetProgressStatus =
  | 'queued'
  | 'running'
  | 'done'
  | 'error'
  | 'skipped'
  | 'cancelled'

export interface AnalysisSheetProgress {
  status: AnalysisSheetProgressStatus | string
  candidates: number
  duration_s: number
  error: string
  regions: number
}

export interface AnalysisProgress {
  sheets_total: number
  sheets_done: number
  current_sheet_id: string | null
  sheets: Record<string, AnalysisSheetProgress>
}

export interface AnalysisAiSummary {
  requested: boolean
  available: boolean
  reason: string
  calls: number
  cost_usd: number
}

export interface AnalysisBillImpact {
  generated: boolean
  reason?: string
  created_items?: number
  updated_items?: number
  removed_items?: number
  assigned?: number
  conflicts?: number
  duration_s?: number
  affected_item_ids?: string[]
}

export interface AnalysisSummary {
  by_kind: Partial<Record<AnalysisChangeKind, number>> & Record<string, number>
  by_category: Record<string, number>
  status_counts: Partial<Record<AnalysisChangeStatus, number>> & Record<string, number>
  ai: AnalysisAiSummary
  timings: {
    started_at?: string | null
    total_s?: number
    detection_s?: number
    apply_s?: number
    bill_s?: number
  }
  auto_applied?: number
  changes_total?: number
  sheets_done?: number
  sheets_errored?: number
  bill?: AnalysisBillImpact
}

export interface AnalysisRegion {
  id: string
  run_id: string
  sheet_id: string
  bbox: number[]
  source: AnalysisRegionSource | string
  status: AnalysisRegionStatus | string
  reviewed_at: string | null
  note: string
  created_at: string
}

export interface AnalysisChange {
  id: string
  run_id: string
  sheet_id: string
  kind: AnalysisChangeKind
  candidate: Record<string, unknown>
  category: string
  subtype: string
  bbox: number[]
  score: number | null
  entity_id: string | null
  status: AnalysisChangeStatus
  reason: string
  decided_at: string | null
  created_at: string
}

export interface AnalysisRun {
  id: string
  project_id: string
  status: AnalysisRunStatus
  config: Partial<AnalysisConfig>
  progress: AnalysisProgress
  summary: AnalysisSummary
  previous_run_id: string | null
  created_at: string
  finished_at: string | null
  error: string
  regions: AnalysisRegion[]
  region_count: number
  /** Present on GET /analysis/runs/{id}; omitted from list/start/advance payloads. */
  changes?: AnalysisChange[]
}

export interface AnalysisRunWithAffected extends AnalysisRun {
  affected_item_ids: string[]
}

export interface AnalysisRunList {
  project_id: string
  runs: AnalysisRun[]
}

export interface AnalysisSkippedChange {
  change_id: string
  reason: string
}

export interface AnalysisApplyResult {
  run: AnalysisRun
  summary: AnalysisSummary
  applied_change_ids: string[]
  skipped: AnalysisSkippedChange[]
  skipped_change_ids: string[]
  bill_impact: AnalysisBillImpact
  affected_item_ids: string[]
}

export interface AnalysisDismissResult {
  run: AnalysisRun
  summary: AnalysisSummary
  dismissed_change_ids: string[]
  skipped: AnalysisSkippedChange[]
  skipped_change_ids: string[]
  affected_item_ids: string[]
}

export interface AnalysisRegionUpdateResult extends AnalysisRegion {
  affected_item_ids: string[]
}


// ---------------------------------------------------------------------------
// Day 4 feature-flagged wall measurements
// ---------------------------------------------------------------------------
export interface WallRunPayload {
  id: string
  sheet_id: string
  source_entity_id: string | null
  label: string
  reference: string
  points: number[][]
  sheet_revision: string
  current_sheet_revision: string
  sheet_revision_changed: boolean
  grid_reference: string
  length_m: string | null
  height_m: string | null
  thickness_m: string
  status: 'draft' | 'confirmed'
  confirmed_at: string | null
  confirmed_by: string
}

export interface OpeningHostPayload {
  id: string
  wall_run_id: string
  occurrence_id: string
  opening_entity_id: string | null
  reference: string
  category: string
  tag: string
  grid_reference: string
  affects_faces: string[]
}

export interface WallBreakdownPayload {
  wall_run: WallRunPayload
  path: { points: number[][]; length_pt: number; bbox: number[] | null }
  faces: { face_id: string; side: string; points: number[][]; offset_m: string | null; offset_pending_scale: boolean }[]
  grid: { wall: { grid_text?: string; status?: string }; openings: Record<string, string> }
  host_openings: OpeningHostPayload[]
  opening_counts: { total_distinct: number; doors: number; windows: number; other: number; counted_per_face: boolean; note: string }
  draft_measurement: {
    status: string
    length_m: string | null
    height_m: string | null
    thickness_m: string
    gross_area_per_face_m2: string | null
    faces: {
      face_id: string
      gross_area_m2: string | null
      approved_deduction_m2: string
      net_area_m2: string | null
      status: string
      deductions: { host_id: string; occurrence_id: string; category: string; reference: string; area_m2: string | null; status: string }[]
    }[]
    note: string
  }
}
