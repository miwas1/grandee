export interface Sheet {
  id: string
  drawing_id: string
  page_number: number
  sheet_number: string
  title: string
  revision: string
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
  category: 'door' | 'window' | 'wall' | 'other'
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

export type Tool = 'select' | 'door' | 'window'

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
