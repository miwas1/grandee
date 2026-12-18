export interface Sheet {
  building?: string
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
  ai_enabled?: boolean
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
  /** Day 5 typed quantities (absent on older servers). */
  quantity_type?: QuantityType
  quantity_path?: 'count' | 'measured' | 'manual'
  display_unit?: string
  row_kind?: 'item' | 'subheading' | 'note'
  excluded?: boolean
  manual_quantity?: string | null
  manual_source?: string
  spec?: Record<string, unknown>
  measurement_count?: number
  measurement_statuses?: Record<string, number>
  pending_measurements?: number
  quantity_incomplete?: boolean
  quantity_available?: boolean
  review_status?: ReviewStatus
}

export type QuantityType = 'count' | 'length' | 'area' | 'volume' | 'manual'

export type ReviewStatus =
  | 'automatically_extracted'
  | 'pending_measurement'
  | 'pending_verification'
  | 'verified'
  | 'manually_adjusted'
  | 'conflicting_evidence'
  | 'excluded'
  | 'superseded'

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
  quantity_incomplete?: boolean
  /** Set on sections owned by bill generation (door/window/opening or measured_*). */
  generated_category?: string
}

/** Day 6: how complete the pricing is. A blank rate is missing; 0.00 is priced. */
export interface PricingSummary {
  priceable_count: number
  priced_count: number
  missing_rate_count: number
  missing_rate_items: { id: string; code: string }[]
  zero_rate_count: number
  pending_quantity_count: number
  priced_item_ids: string[]
  complete: boolean
  total_label: 'Total' | 'Priced subtotal'
}

export type PricingMode = 'priced' | 'quantity_only'

export interface BOQ {
  schedule_discrepancies?: { pairs?: number; discrepancies?: number; open_material?: number; unknown?: number; marks?: string[] }
  sections: BOQSection[]
  total: string
  pricing?: PricingSummary
  item_count: number
  incomplete: boolean
  quantity_incomplete?: boolean
  currency: string
}

// ---------------------------------------------------------------------------
// Day 5 measurement engine and measured BOQ
// ---------------------------------------------------------------------------
export interface MeasureStatus {
  measured_boq_enabled: boolean
  wall_measurements_enabled: boolean
  typed_links_enabled: boolean
  ai_descriptions_enabled: boolean
  units: string[]
  quantity_types: QuantityType[]
  work_sections: string[]
  compliance_note: string
}

export type MeasurementStatus = ReviewStatus

export interface MeasureHighlight {
  kind: 'wall' | 'opening' | 'room' | 'dimension' | 'measurement' | 'junction'
  sheet_id?: string | null
  points?: number[][]
  polygon?: number[][]
  bbox?: number[]
  x?: number | null
  y?: number | null
  wall_run_id?: string
  occurrence_id?: string
  dimension_id?: string
  measurement_id?: string
  room_key?: string
  label?: string
}

export interface MeasurementInputRow {
  id: string
  name: string
  label: string
  quantity_type: string
  unit: string
  display_unit: string
  value: string | null
  source_kind: string
  source_ref: Record<string, unknown>
  evidence_ids: string[]
  sheet_id: string | null
  status: string
  note: string
  highlight: MeasureHighlight | null
}

export interface MeasurementAdjustmentRow {
  id: string
  measurement_id: string
  kind: 'deduction' | 'addition' | 'manual'
  rule: string
  label: string
  occurrence_id: string | null
  opening_host_id: string | null
  wall_run_id: string | null
  face: string
  unit: string
  width: string | null
  height: string | null
  depth: string | null
  multiplier: number
  quantity: string | null
  dims_source: Record<string, unknown>
  status: 'proposed' | 'approved' | 'rejected' | 'excluded' | 'stale'
  scope_key: string
  stale_reason: string
  approved_by: string
  approved_at: string | null
  reason: string
  affects_faces: string[]
  highlight: MeasureHighlight | null
  history: { action: string; by: string; reason: string; at: string }[]
}

export interface MeasurementIssue {
  code: string
  message: string
  blocking?: boolean
  conflict?: boolean
}

export interface Measurement {
  id: string
  project_id: string
  work_item: string
  kind: string
  label: string
  reference: string
  description: string
  quantity_type: string
  unit: string
  display_unit: string
  formula_id: string
  formula_version: number
  formula_text: string
  basis: string
  face: string
  wall_run_id: string | null
  room_boundary_id: string | null
  sheet_id: string | null
  drawing_reference: string
  drawing_revision: string
  grid_reference: string
  scope_key: string
  spec: Record<string, unknown>
  gross: string | null
  deductions: string | null
  additions: string | null
  net: string | null
  projected_net: string | null
  rounded_net: string | null
  rounding: { places?: number; mode?: string }
  status: MeasurementStatus
  missing_inputs: string[]
  issues: MeasurementIssue[]
  explanation: string
  version: number
  verified_by: string
  verified_at: string | null
  boq_item_id: string | null
  include_in_boq: boolean
  origin: string
  superseded_reason: string
  updated_at: string
  inputs?: MeasurementInputRow[]
  adjustments?: MeasurementAdjustmentRow[]
  dependents?: { id: string; label: string; work_item: string }[]
  revisions?: { version: number; action: string; reason: string; by: string; at: string; before: Record<string, unknown>; after: Record<string, unknown> }[]
  snapshots?: { id: string; version: number; label: string; issue_ref: string; net: string | null; status: string; at: string }[]
  wall?: { id: string; reference: string; points: number[][]; sheet_id: string }
}

export interface ItemMeasurements {
  item: BOQItem
  measurements: Measurement[]
  formula: string
}

export interface ChangePreview {
  measurements: { id: string; label: string; work_item: string; before: Record<string, unknown> | null; after: Record<string, unknown>; boq_item_id: string | null }[]
  items: { id: string; code: string; description: string; quantity_before: string | null; quantity_after: string; amount_before: string | null; amount_after: string | null }[]
  total_before: string
  total_after: string
  applied: false
}

export interface GenerateOptions {
  drawing_ids?: string[]
  sheet_ids?: string[]
  building?: string
  floors?: string[]
  active_revisions_only?: boolean
  profile_id?: string
  work_sections?: string[]
  quantity_mode?: 'draft' | 'confirmed'
  dry_run?: boolean
}

export interface GenerateSummary {
  /** Doors/windows count path; null when neither was chosen. */
  counts?: { categories?: string[]; skipped_categories?: Record<string, number>; assigned?: number } | null
  created_items: string[]
  updated_items: string[]
  attached: number
  skipped_unverified: { id: string; label: string; status: string }[]
  pending_measurements: { id: string; label: string; missing: string[] }[]
  review_items: string[]
  flagged_empty_items: string[]
  sections: { key: string; id: string; code: string; title: string }[]
  dry_run: boolean
}

export interface GenerateDryRun extends ChangePreview {
  dry_run: true
  summary: GenerateSummary
}

export interface ContributionRow {
  role: string
  label: string
  item: { id: string; code: string; description: string; section: string; unit: string; quantity_type: string } | null
  quantity: string | null
  unit: string
  status: string
  face?: string
  counts: boolean
  measurement_id?: string
  measurement_label?: string
  adjustment_id?: string
}

export interface EntityContributions {
  occurrence_id: string
  reference: string
  category: string
  physical_count: number
  note: string
  hosted_on: { wall_run_id: string; faces: string[]; status: string }[]
  contributions: ContributionRow[]
}

export interface ReviewIssueRow {
  target: { type: string; id: string; measurement_id?: string }
  message: string
  sheet_id?: string | null
  item_id?: string | null
}

export interface ReviewPanelData {
  groups: Record<string, ReviewIssueRow[]>
  counts: Record<string, number>
  total: number
  note: string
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
  /** Day 6: explicit rate decision for the row a moved occurrence lands on. */
  rate_decision: RateDecision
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
  display_rotation?: number | null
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
  /** The server has not finished finding this sheet's plan regions yet. */
  regions_pending?: boolean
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
  /** Sheets whose plan regions are still being found; refetch to continue. */
  pending_region_sheets?: number
  categories: AnalysisCategory[]
  category_labels: Record<AnalysisCategory, string>
  detectors: AnalysisDetectorOption[]
  default_detectors: string[]
  ensemble: { key: string; name: string; version: string; always: boolean }
  min_score_default: number
  auto_apply_default: boolean
  generate_boq_default: boolean
  ai: AnalysisAiOption
  ai_review?: AIReviewAvailability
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
  counts?: { door: number; window: number; opening: number } | null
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
  resolution_status?: 'pending_split_resolution' | 'resolved' | 'stale_invalidated'
  status?: string
  stale?: boolean
  stale_reason?: string
  evidence_version?: string
  geometry_snapshot?: Record<string, unknown>
  approval?: Record<string, unknown>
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
      deductions: {
        host_id: string
        occurrence_id: string
        category: string
        reference: string
        area_m2: string | null
        status: string
        approved?: boolean
        stale?: boolean
        stale_reason?: string
        evidence_version?: string
      }[]
    }[]
    note: string
  }
}

export interface Day4Status {
  wall_measurements_enabled: boolean
  wall_suggestions_enabled: boolean
  host_suggestions_enabled: boolean
  room_suggestions_enabled: boolean
  schedule_extraction_enabled: boolean
  schedule_reconciliation_enabled: boolean
  typed_boq_links_enabled: boolean
  pdfium_vector_extractor_enabled: boolean
}

export interface WallSuggestionCandidate {
  candidate_id: string
  centerline: [number, number][]
  centerline_pt?: number[][]
  faces: { a: [number, number][]; b: [number, number][] }
  length_pt: number
  separation_pt: number
  physical_thickness_m: null
  orientation_deg: number
  score: number
  ambiguous: boolean
  ambiguous_reasons: string[]
  classification: string
  internal_external: string
  manual_edits: number
  grid_reference: string
  grid_reference_detail?: {
    grid_text?: string
    full_text?: string
    reference_source?: string
    status?: string
    grid_system_id?: string | null
    sheet_id?: string
    sheet_reference?: string
    page_number?: number
    sheet_revision?: string
  }
  sheet_id: string
  sheet_reference: string
  page_number: number
  sheet_revision: string
  focus_box: number[] | null
  existing_wall_run_id: string | null
  label_suffix?: string
  evidence: {
    primitive_ids?: number[]
    face_primitive_ids?: { a?: number[]; b?: number[] }
    gaps?: { t0: number; t1: number; kind: string; opening_ids?: string[]; points?: [number, number][] }[]
    openings?: {
      occurrence_id?: string
      category?: string
      tag?: string
      reference?: string
      sheet_id?: string
      focus_box?: number[] | null
      t0?: number
      t1?: number
      distance_to_centerline_pt?: number
    }[]
    junction_support?: number
    band?: { separation_pt: number; pair_count: number; shared_length_pt: number; source: string }
    rescued_flags?: string[]
    split_reason?: string
    parent_candidate_id?: string
    merged_from?: string[]
    [key: string]: unknown
  }
}

export interface WallSuggestionRunPayload {
  run_id: string
  sheet_id: string
  sheet_reference: string
  page_number: number
  sheet_revision: string
  drawing_sha256: string
  region: number[]
  settings: Record<string, unknown>
  detector_version: string
  cached: boolean
  status: string
  warnings: string[]
  counts: Record<string, number | Record<string, number>>
  bands: { separation_pt: number; pair_count: number; shared_length_pt: number; source: string }[]
  candidates: WallSuggestionCandidate[]
  decisions: { id: string; candidate_key: string; decision: string; wall_run_id: string | null; created_at: string | null }[]
  accepted_keys: string[]
  rejected_keys: string[]
  rejected_lines: { primitive_id: number; reason: string; flags: string[]; coords: number[][] }[]
  rejected_pairs: { runs: number[]; reason: string }[]
  timings_ms: { extraction_ms?: number; detection_ms?: number; total_ms?: number; path?: string }
  region_pt?: number[] | null
  note: string
  created_at: string
  updated_at: string
  history_depth: number
  undo_available: boolean
}

export interface WallSuggestionAcceptResult {
  wall_run: WallRunPayload
  decision: { id: string; candidate_key: string; decision: string; wall_run_id: string | null }
  breakdown: WallBreakdownPayload
}

export interface HostSuggestionCandidate {
  candidate_key: string
  wall_run_id: string
  wall_reference: string
  wall_points: [number, number][]
  wall_sheet_revision: string
  wall_floor: string
  wall_grid_reference: string
  wall_status: string
  score: number
  components: Record<string, number>
  reasons: string[]
  distance_pt: number
  overlap_ratio: number
  alignment_deg: number | null
  gap_score: number
  gap_reason: string
  span_source: string
  anchor_source: string
  opening_span: [number, number][]
  hinge: [number, number] | null
  jambs: [number, number][] | null
  anchor_pt: [number, number] | null
  wall_angle_deg: number
  wall_geometry_fingerprint: string
  evidence_version: string
  status: 'proposed' | 'tied' | 'existing_host' | 'alternative'
  tie_reason?: string
  segment_index?: number
}

export interface HostOpeningGeometry {
  span_source: string
  span: [number, number][] | null
  hinge: [number, number] | null
  hinge_side: string | null
  swing: string | null
  jambs: [number, number][] | null
  bbox: number[]
  x: number | null
  y: number | null
  points: number[][]
  attributes_used: Record<string, { value?: string; confirmed?: boolean; source?: string }>
  geometry_fingerprint: string
}

export interface HostExistingPayload {
  id: string
  wall_run_id: string
  wall_reference: string
  status: string
  stale: boolean
  stale_reason: string
  evidence_version: string
  geometry_snapshot: Record<string, unknown>
  affects_faces: string[]
  approval: Record<string, unknown>
  sheet_revision: string
  location_evidence: Record<string, unknown>
}

export interface HostDecisionPayload {
  id: string
  opening_occurrence_id: string
  candidate_key: string
  wall_run_id: string | null
  action: string
  evidence_version: string
  geometry_snapshot: Record<string, unknown>
  evidence: Record<string, unknown>
  created_at: string | null
}

export interface HostOpeningRow {
  occurrence_id: string
  reference: string
  category: string
  tag: string
  subtype: string
  sheet_id: string
  sheet_reference: string
  floor: string
  sheet_revision: string
  grid_reference: string
  grid_reference_full: string
  geometry: HostOpeningGeometry
  evidence_version: string
  status: 'confirmed' | 'pending' | 'pending_tie' | 'stale' | 'unresolved'
  tie_reason: string
  unresolved_reason: string
  proposed_wall_run_id: string | null
  proposed_candidate_key: string | null
  candidates: HostSuggestionCandidate[]
  rejected_candidates: HostSuggestionCandidate[]
  existing_host: HostExistingPayload | null
  existing_hosts: HostExistingPayload[]
  decisions: HostDecisionPayload[]
}

export interface HostSuggestionRunPayload {
  run_id: string
  sheet_id: string
  sheet_reference: string
  page_number: number
  sheet_revision: string
  floor: string
  drawing_sha256: string
  region: number[]
  settings: Record<string, unknown>
  detector_version: string
  cached: boolean
  status: string
  warnings: string[]
  counts: Record<string, number>
  openings: HostOpeningRow[]
  timings_ms: { total_ms?: number }
  note: string
  created_at: string
  updated_at: string
  history_depth: number
  undo_available: boolean
}

export interface HostConfirmResult {
  run: HostSuggestionRunPayload
  host: OpeningHostPayload
  decision: HostDecisionPayload | null
  breakdown: WallBreakdownPayload
  idempotent: boolean
}

export interface RoomWallFaceAdjacency {
  wall_run_id: string
  wall_reference: string
  wall_points: [number, number][]
  grid_reference: string
  face_id: 'a' | 'b' | string
  face_label: string
  side: string
  face_points: [number, number][]
  face_offset_pending_scale: boolean
  distance_pt: number
  shared_length_pt: number
}

export interface RoomProposal {
  room_id: string
  polygon: [number, number][]
  holes: [number, number][][]
  has_holes: boolean
  centroid: [number, number]
  area_preview_pt2: number
  area_unit: string
  physical_floor_area_m2: null
  is_topology_preview: boolean
  space_type: string
  source: string
  name: string
  name_status: 'single' | 'multiple' | 'absent' | 'manual'
  label_candidates: { text: string; centre: [number, number] }[]
  review_status: 'pending_review' | 'confirmed' | string
  reviewed_by?: string
  manual_edits: number
  wall_face_adjacency: RoomWallFaceAdjacency[]
  touches_exterior: boolean
  evidence_version: string
}

export interface RoomExteriorSpace {
  exterior_id: string
  space_type: 'exterior'
  is_room: false
  polygon: [number, number][]
  holes: [number, number][][]
  area_preview_pt2: number
  area_unit: string
  physical_floor_area_m2: null
  note: string
}

export interface RoomRepairIssue {
  issue_id: string
  kind: string
  message: string
  coordinates: number[][]
  repair_location: [number, number] | null
  focus_box: number[] | null
  requires_repair: boolean
}

export interface RoomTemporaryClosure {
  kind: string
  billable: false
  opening_occurrence_id: string | null
  opening_reference: string
  wall_run_ids: string[]
  gap_length_pt: number
  reason: string
  points: [number, number][]
}

export interface RoomApprovedVersion {
  id: string
  sheet_id: string
  sheet_revision: string
  floor: string
  version_number: number
  wall_geometry_fingerprint: string
  rooms: RoomProposal[]
  room_count: number
  approved_by: string
  note: string
  created_at: string | null
}

export interface RoomProposalRunPayload {
  run_id: string
  sheet_id: string
  sheet_reference: string
  page_number: number
  sheet_revision: string
  floor: string
  drawing_sha256: string
  region: number[]
  settings: Record<string, unknown>
  detector_version: string
  cached: boolean
  rebuilt: boolean
  wall_geometry_changed: boolean
  previous_wall_geometry_fingerprint: string
  wall_geometry_fingerprint: string
  status: string
  warnings: string[]
  counts: Record<string, number>
  rooms: RoomProposal[]
  exterior_spaces: RoomExteriorSpace[]
  repair_issues: RoomRepairIssue[]
  dangles: number[][][]
  cuts: number[][][]
  invalid_rings: number[][][]
  temporary_closures: RoomTemporaryClosure[]
  billable_closures: unknown[]
  snap_evidence: {
    kind: string
    segment_ids: string[]
    original_points: [number, number][]
    snapped_point: [number, number]
    max_move_pt: number
  }[]
  walls: Record<string, unknown>[]
  openings: { occurrence_id: string; reference: string; category: string; tag: string }[]
  timings_ms: { total_ms?: number }
  note: string
  approved_versions: RoomApprovedVersion[]
  created_at: string
  updated_at: string
  history_depth: number
  undo_available: boolean
}

export interface RoomApproveResult {
  run: RoomProposalRunPayload
  version: RoomApprovedVersion
}

export interface ScheduleStrategyComparison {
  strategy: string
  ok: boolean
  rows: number
  columns: number
  mapped_columns: string[]
  score: number
  issues: number
  elapsed_ms?: number
  error?: string | null
  chosen?: boolean
}

export interface ScheduleRecordPayload {
  id: string
  sheet_id: string
  run_id: string | null
  source: string
  drawing_sha256: string
  page_number: number
  sheet_revision: string
  floor: string
  region: number[]
  table_index: number
  row_index: number
  table_box: number[]
  row_box: number[]
  cell_boxes: Record<string, number[]>
  source_text: Record<string, unknown>
  original_text: string
  original_mark: string
  proposed_mark: string
  normalised_mark: string
  mark_key: string
  mark_collision: boolean
  collision_with: string[]
  qty: number | null
  qty_raw: string
  qty_explicit: boolean
  width_raw: string
  height_raw: string
  width_value: string
  height_value: string
  units: string
  material: string
  description?: string
  confirmed_fields?: Record<string, { value: string | number | null; by: string; at: string }>
  floor_scope: string
  schedule_type: 'counted' | 'type_only' | 'unsupported' | string
  status: string
  issues: { kind: string; message: string; row_index?: number; column_index?: number; box?: number[] }[]
  manual_corrections: Record<string, unknown>[]
  column_mapping: Record<string, number | string>
  source_highlight: {
    sheet_id: string
    page_number: number
    sheet_revision: string
    region: number[]
    table_box: number[]
    row_box: number[]
    cell_boxes: Record<string, number[]>
    source_text: Record<string, unknown>
    highlight_box: number[] | null
  }
  created_at: string | null
  updated_at: string | null
}

export interface ScheduleTablePayload {
  table_index: number
  strategy: string
  box: number[]
  row_guides: number[]
  column_guides: number[]
  header_rows: number[]
  header_labels: string[]
  column_mapping: Record<string, number>
  column_labels: Record<string, string>
  schedule_type: string
  unsupported_features: string[]
  issues: { kind: string; message: string }[]
  merged_cells: { text: string; columns: number[]; box: number[]; reason: string }[]
  repeated_headings: { row_index: number; texts: string[] }[]
  /** Rows that only sum the quantity column; reported here, never a record. */
  total_rows?: { row_index: number; qty: number; texts: string[]; row_box: number[] }[]
  diagrams_above_columns_ignored: { row_index: number; texts: string[] }[]
  collisions: { mark_key: string; rows: number[]; marks: string[] }[]
  units: string
  rows: Record<string, unknown>[]
  diagnostics?: Record<string, unknown>
}

export interface ScheduleRegionSuggestion {
  region: number[]
  rows: number
  first_mark: string
  last_mark: string
  strategy: string
}

export interface ScheduleExtractionRunPayload {
  run_id: string
  sheet_id: string
  sheet_reference: string
  page_number: number
  sheet_revision: string
  floor: string
  drawing_sha256: string
  region: number[]
  settings: Record<string, unknown>
  detector_version: string
  strategy: string
  cached: boolean
  status: string
  warnings: string[]
  note: string
  table: ScheduleTablePayload | null
  tables: ScheduleTablePayload[]
  /** Set when the region held several schedules: one region per schedule to extract on its own. */
  schedule_regions?: ScheduleRegionSuggestion[]
  strategy_comparison: ScheduleStrategyComparison[]
  diagnostics: {
    chars_in_region?: number
    words_in_region?: number
    image_coverage?: number
    chosen_strategy?: string
    ocr_available?: boolean
    pdfplumber?: { available: boolean; tested: boolean; error?: string; note?: string }
    ruled?: Record<string, unknown>
    text_alignment?: Record<string, unknown>
    [key: string]: unknown
  }
  timings_ms: { page_parse_ms?: number; total_ms?: number }
  records: ScheduleRecordPayload[]
  manual_records: ScheduleRecordPayload[]
  counts: Record<string, number>
  created_at: string
  updated_at: string
}

export interface SchedulePairPayload {
  id: string
  project_id: string
  schedule_run_id: string
  sheet_id: string
  sheet_reference: string
  sheet_revision: string
  building: string
  floor_scope: string[]
  status: string
  confirmed_by: string
  note: string
  preview: {
    aliases: { schedule_mark: string; normalised_mark: string; entity_type_codes: string[]; status: string }[]
    unit_conversions: {
      record_id: string
      mark: string
      field: string
      from_units: string
      to_units: string
      from_value: string
      to_value: string
    }[]
  }
  counts: Record<string, number>
  discrepancies: ScheduleDiscrepancyPayload[]
  schedule_kind?: 'door' | 'window' | 'mixed' | string
  plan_sheets?: { id: string; reference: string; floor: string; building: string; revision: string }[]
  issues?: ScheduleIssuePayload[]
  created_at: string
  updated_at: string
}

export interface ScheduleDiscrepancyPayload {
  id: string
  pair_id: string
  mark_key: string
  schedule_mark: string
  plan_count: number
  schedule_count: number | null
  delta: number | null
  status: string
  resolution: string
  resolution_note: string
  resolution_by: string
  resolved_at: string | null
  stale: boolean
  stale_reason: string
  scope_overlap: boolean
  plan_sources: {
    entity_id: string
    reference: string
    tag: string
    type_code: string
    sheet_id: string
    sheet_number: string
    sheet_revision: string
    floor: string
    verification: string
    boq_item_id: string | null
    grid_reference: string
    highlight_box: number[] | null
  }[]
  schedule_sources: {
    record_id: string
    original_mark: string
    normalised_mark: string
    qty: number | null
    qty_explicit: boolean
    qty_raw: string
    schedule_type: string
    row_index: number
    table_index: number
    sheet_revision: string
    page_number: number
    floor_scope: string
    highlight_box: number[] | null
    cell_boxes: Record<string, number[]>
    run_id: string | null
    mark_collision: boolean
  }[]
  affected_item_ids: string[]
  events: { at: string; action: string; by: string; details: Record<string, unknown> }[]
  created_at: string
  updated_at: string
}

// ---------------------------------------------------------------------------
// Day 5: dimension evidence, calibration, measurement and schedule issues
// ---------------------------------------------------------------------------
export interface ScheduleIssueSide {
  occurrences?: {
    entity_id: string
    reference: string
    tag: string
    type_code: string
    category: string
    sheet_id: string
    sheet_reference: string
    sheet_revision: string
    floor: string
    highlight_box: number[] | null
  }[]
  records?: {
    record_id: string
    original_mark: string
    description: string
    width_raw: string
    height_raw: string
    width_mm: string | null
    height_mm: string | null
    units: string
    material: string
    qty: number | null
    qty_explicit: boolean
    floor_scope: string
    sheet_revision: string
    row_index: number
    highlight_box: number[] | null
    sheet_id: string
    confirmed_fields: string[]
  }[]
  dimensions?: { field: string; schedule_mm: string; plan_mm: string; record_id: string; plan_evidence: Record<string, unknown> }[]
  sheets?: { id: string; reference: string; revision: string }[]
  missing_fields?: string[]
  [key: string]: unknown
}

export interface ScheduleIssuePayload {
  id: string
  pair_id: string
  kind:
    | 'unmatched_plan_entity'
    | 'missing_schedule_reference'
    | 'conflicting_dimension'
    | 'duplicate_definition'
    | 'missing_specification'
    | 'revision_conflict'
    | string
  subject_key: string
  mark_key: string
  severity: 'blocking' | 'warning' | string
  message: string
  plan_side: ScheduleIssueSide
  schedule_side: ScheduleIssueSide
  status: 'open' | 'resolved' | 'dismissed' | string
  resolution: string
  resolution_note: string
  resolution_by: string
  resolved_at: string | null
  stale: boolean
  active: boolean
  events: { at: string; action: string; by: string; details: Record<string, unknown> }[]
}

export interface Day5Status {
  dimensions_enabled: boolean
  ai_dimensions_enabled: boolean
  ocr: { preferred: string; rapidocr: boolean; tesseract: boolean; onnxruntime: boolean; paddleocr: boolean; policy: string }
  default_tolerance_pct: number
  live_measured_boq: boolean
}

export type DimensionSourceKind =
  | 'explicit_printed'
  | 'schedule'
  | 'manual'
  | 'calibrated_geometric'
  | 'ai_proposed'
  | 'missing'
  | 'conflicting'
  | 'derived'

export type DimensionStatus = 'proposed' | 'confirmed' | 'rejected' | 'blocked' | 'conflicting' | 'missing' | 'deleted'

export type MeasureTool =
  | 'distance'
  | 'horizontal'
  | 'vertical'
  | 'polyline'
  | 'area'
  | 'perimeter'
  | 'wall_length'
  | 'wall_thickness'
  | 'opening_width'
  | 'opening_height'

export interface MeasurementSourcePayload {
  id: string
  kind: DimensionSourceKind | string
  method: string
  value_mm: string | null
  raw_text: string
  details: Record<string, unknown>
  is_active: boolean
  created_by: string
  created_at: string
  superseded_at: string | null
}

export interface DimensionAssociationPayload {
  id: string
  dimension_id: string
  target_kind: string
  target_id: string
  target_detail: Record<string, unknown>
  role: string
  status: 'proposed' | 'confirmed' | 'rejected' | string
  method: string
  score: number | null
  created_by: string
  history: Record<string, unknown>[]
}

export interface DimensionPayload {
  id: string
  project_id: string
  drawing_id: string
  sheet_id: string
  sheet_revision: string
  drawing_sha256: string
  page_number: number
  region: number[]
  source_kind: DimensionSourceKind | string
  measurement_kind: string
  role: string
  direction: 'horizontal' | 'vertical' | 'rotated' | ''
  angle_deg: number | null
  original_text: string
  parsed_value: string | null
  original_unit: string
  unit_source: string
  value_mm: string | null
  secondary_value_mm: string | null
  area_mm2: string | null
  value_display: string
  text_box: number[]
  text_polygon: number[][]
  dimension_line: number[][]
  extension_lines: { points: number[][]; along_pt: number; segment_id: number }[]
  terminators: { kind: string; points: number[][]; along_pt: number }[]
  points: number[][]
  geometric_length_pt: number | null
  chain_key: string
  chain_index: number | null
  span: Record<string, unknown> & { start?: number[]; end?: number[]; bounded?: boolean; support?: string }
  calibration_id: string | null
  extraction_method: string
  extractor_version: string
  confidence: number | null
  status: DimensionStatus | string
  flags: string[]
  derivation: Record<string, unknown> & { formula?: string; inputs?: string[] }
  ai_suggestion: Record<string, unknown>
  corrections: Record<string, unknown>[]
  version: number
  verified_by: string
  verified_at: string | null
  created_at: string
  updated_at: string
  parse?: Record<string, unknown>
  sources?: MeasurementSourcePayload[]
  associations?: DimensionAssociationPayload[]
  revision_count?: number
}

export interface DimensionExtractionResult {
  sheet_id: string
  region: number[]
  unit_convention: { convention: string; source: string; evidence: string }
  counts: Record<string, number>
  rejected: { text: string; category: string; reason: string; text_box: number[] }[]
  rejected_by_category: Record<string, number>
  timings_ms: Record<string, number>
  image_coverage: number
  ocr: { recommended: boolean; native_text_items: number; image_coverage: number; engines: Day5Status['ocr'] }
  graph: DimensionGraph
  dimensions: DimensionPayload[]
}

export interface DimensionGraph {
  chains: {
    chain_key: string
    segments: string[]
    overall: string[]
    checks: { overall_id: string; status: string; sum_mm: string; overall_mm?: string; difference_mm?: string; remaining_mm?: string; unknown_segments: string[] }[]
  }[]
}

export interface CalibrationPayload {
  id: string
  project_id: string
  sheet_id: string
  drawing_sha256: string
  sheet_revision: string
  page_number: number
  region: number[]
  viewport_label: string
  method: 'auto_printed' | 'manual_two_point' | 'printed_scale' | string
  status: 'proposed' | 'needs_confirmation' | 'confirmed' | 'blocked' | 'rejected' | 'superseded' | string
  reliability: 'unknown' | 'reliable' | 'warning' | 'unreliable' | string
  usable: boolean
  mm_per_pt_x: string | null
  mm_per_pt_y: string | null
  equivalent_scale: string | null
  anisotropic: boolean
  xy_disagreement_pct: number | null
  tolerance_pct: number
  max_reference_disagreement_pct: number | null
  printed_scale: string
  references: Record<string, unknown>[]
  rejected_references: Record<string, unknown>[]
  check_results: { kind: string; passed: boolean; expected_mm: number; predicted_mm: number; error_pct: number | null; abs_error_pct: number | null; text?: string; dimension_id?: string }[]
  validation: Record<string, unknown>
  warnings: { kind: string; message: string }[]
  confirmed_by: string
  confirmed_at: string | null
  note: string
  history: Record<string, unknown>[]
  created_at: string
}

export interface TwoPointPreview {
  method: string
  distance_mm: number
  length_pt: number
  mm_per_pt: number
  direction: string
  angle_deg: number
  equivalent_scale: string
  warnings: { kind: string; message: string }[]
  points: number[][]
}

export interface SnapPoint {
  point: [number, number]
  kind: 'wall_endpoint' | 'wall_intersection' | 'grid_intersection' | 'opening_jamb' | 'vector_endpoint' | string
  ref?: string
  labels?: string[]
  generated?: boolean
}

export interface SnapPointsPayload {
  sheet_id: string
  region: number[]
  wall_endpoints: SnapPoint[]
  wall_intersections: SnapPoint[]
  grid_intersections: SnapPoint[]
  opening_jambs: SnapPoint[]
  vector_endpoints: SnapPoint[]
  truncated: boolean
}

export interface DimensionRevisionPayload {
  version: number
  action: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  reason: string
  by: string
  at: string
}

// ---------------------------------------------------------------------------
// Day 6: specification change preview, bulk review, junctions
// ---------------------------------------------------------------------------
export interface SpecChangeRow {
  id: string | null
  code: string | null
  description: string
  rate: string | null
  rate_status: 'priced' | 'zero' | 'unpriced'
  count_before: number
  count_after: number
  removed?: boolean
}

export interface SpecChangePreview {
  moves_row: boolean
  old_item: SpecChangeRow | null
  new_item: SpecChangeRow | null
  requires_rate_decision: boolean
  can_reuse_rate: boolean
  invalidated_approvals: {
    id: string
    label: string
    measurement: string
    measurement_id: string
    before: string
    after: string
    quantity: string | null
    unit: string
  }[]
  measurements: ChangePreview['measurements']
  items: ChangePreview['items']
  total_before: string
  total_after: string
  applied: false
}

export type RateDecision = { mode: 'reuse' } | { mode: 'leave_unpriced' } | { mode: 'replace'; rate: string }

export interface BulkResult {
  approved?: number
  verified?: number
  skipped: { id: string; label: string; reason: string }[]
}

export interface JunctionPayload {
  id: string
  key: string
  kind: string
  status: 'proposed' | 'confirmed' | 'rejected'
  point: [number, number] | null
  members: { wall_id: string; [key: string]: unknown }[]
  through_wall_id: string | null
  confirmed_by: string
  sheet_id: string
}


// ---------------------------------------------------------------------------
// Final extraction experiment: optional AI-assisted visual review
// ---------------------------------------------------------------------------
export interface AIReviewAvailability {
  flag_enabled: boolean
  available: boolean
  reason: string
  consent: boolean
  key_configured: boolean
  pricing_known: boolean
  model: string
  prompt_versions: Record<string, string>
  limits: {
    max_calls: number
    max_cost_usd: number
    max_tokens: number
    max_tiles: number
    crop_dpi: number
    max_side: number
  }
  pricing: { input: number; output: number } | null
}

export interface AIReviewCandidate {
  candidate_id: string
  category: string
  subtype: string
  bbox: number[]
  score: number | null
  entity_id: string | null
  change_id: string | null
  source: string
  label: string
  tag: string
  orientation_deg: number | null
  detection_method: string
}

export interface AIReviewSpatialGroup {
  group_id: string
  bbox: number[]
  candidate_ids: string[]
  candidate_count: number
  heuristics: string[]
  crop_bbox_norm: number[]
  clean_file?: string
  overlay_file?: string
  clean_url?: string
  overlay_url?: string
  adjacent_candidate_ids: string[]
  nearby_labels: string[]
  number_map: Record<string, number>
  transform?: Record<string, unknown>
}

export interface AIReviewAssessment {
  candidate_id: string
  likely_type: string
  is_false_positive: boolean
  physical_group_id: string
  confidence: number
  evidence: string
  ambiguity: boolean
  ambiguity_reasons: string[]
  recommended_action: string
  spatial_group_id: string
  status: 'proposed' | 'accepted' | 'rejected' | string
  entity_id?: string
  decided_at?: string
}

export interface AIReviewProposedGroup {
  group_id: string
  model_group_id?: string
  spatial_group_id: string
  candidate_ids: string[]
  physical_assembly: string
  likely_type: string
  confidence: number
  evidence: string
  ambiguity: boolean
  recommended_action: string
  source: string
  status: 'proposed' | 'accepted' | 'rejected' | string
  keep_candidate_id?: string
  entity_id?: string | null
  decided_at?: string
  merged_from?: string[]
}

export interface AIReviewOmission {
  omission_id: string
  category: string
  subtype: string
  bbox: number[] | null
  crop_bbox: number[] | null
  confidence: number
  evidence: string
  ambiguity: boolean
  label: string
  tile_index: number
  crop_file: string
  crop_url?: string
  crop_transform: Record<string, unknown>
  validation: Record<string, unknown> | null
  status: 'proposed' | 'accepted' | 'rejected' | string
  rejection_reason?: string
  entity_id?: string
  decided_at?: string
}

export interface AIReviewSummary {
  original_candidate_count: number
  original_counts: Record<string, number>
  spatial_group_count: number
  suggested_assembly_count: number
  suggested_group_count: number
  likely_false_positive_count: number
  likely_false_positive_ids: string[]
  potential_missed_count: number
  accepted_missed_count: number
  rejected_missed_count: number
  proposed_counts: Record<string, number>
  delta: Record<string, number>
  ambiguous_assessment_count: number
  groups_needing_review: number
}

export interface AIReviewResult {
  prompt_version_verify?: string
  prompt_version_omissions?: string
  model?: string
  mode?: string
  region_boxes?: number[][]
  original_candidates: AIReviewCandidate[]
  original_counts: Record<string, number>
  spatial_groups: AIReviewSpatialGroup[]
  candidate_assessments: AIReviewAssessment[]
  proposed_groups: AIReviewProposedGroup[]
  missed_openings: AIReviewOmission[]
  omission_rejections?: AIReviewOmission[]
  warnings: string[]
  diagnostics: Record<string, unknown>
  summary: AIReviewSummary
  comparison: {
    original_counts: Record<string, number>
    proposed_counts: Record<string, number>
    delta: Record<string, number>
    original_total: number
    proposed_total: number
  }
}

export interface AIReviewDecision {
  id: string
  run_id: string
  action: string
  payload: Record<string, unknown>
  history_group_id: string | null
  undone: boolean
  undone_at: string | null
  created_at: string
}

export interface AIReviewRun {
  id: string
  project_id: string
  sheet_id: string
  analysis_run_id: string | null
  status: 'running' | 'completed' | 'failed' | string
  mode: string
  config: Record<string, unknown>
  result: AIReviewResult
  decision_summary: Record<string, number>
  error: string
  created_at: string
  finished_at: string | null
  decisions?: AIReviewDecision[]
}

export interface AIReviewRunList {
  project_id: string
  runs: AIReviewRun[]
}

export interface AIReviewPlan {
  project_id: string
  sheet_id: string
  analysis_run_id: string | null
  availability: AIReviewAvailability
  mode: string
  model: string
  prompt_versions: Record<string, string>
  region_boxes: number[][]
  original_candidate_count: number
  original_counts: Record<string, number>
  spatial_group_count: number
  spatial_groups: AIReviewSpatialGroup[]
  planned_calls: number
  verify_calls: number
  omission_calls: number
  estimated_cost_usd: number | null
  pricing_known: boolean
  limits: AIReviewAvailability['limits']
  warnings: string[]
  candidates: AIReviewCandidate[]
}

export interface AIReviewDecisionResult extends AIReviewRun {
  decision: AIReviewDecision
  warnings: string[]
  affected_item_ids: string[]
}

export interface AIReviewUndoResult extends AIReviewRun {
  undone_decision_id: string
  affected_item_ids: string[]
}
