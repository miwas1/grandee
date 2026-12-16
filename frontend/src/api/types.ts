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
  category: 'door' | 'window' | 'wall' | 'area' | 'other'
  default_unit: string
  description: string
  is_system: boolean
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
  notes: string
  source: string
  verification: 'unverified' | 'verified' | 'rejected'
  confidence: number | null
  boq_item_id: string | null
  boq_item_code: string | null
  boq_item_description: string | null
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
  label: string
  notes: string
  verification: string
  boq_item_id: string | null
}>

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
