"""Request and response schemas for the Grandee API."""
from __future__ import annotations

from typing import Any

from ninja import Schema


class ProjectIn(Schema):
    name: str
    client_name: str = ""
    location: str = ""
    currency: str = "NGN"


class ProjectPatch(Schema):
    name: str | None = None
    client_name: str | None = None
    location: str | None = None
    currency: str | None = None
    ai_enabled: bool | None = None


class SheetOut(Schema):
    id: str
    drawing_id: str
    page_number: int
    sheet_number: str
    title: str
    revision: str
    floor: str = ""
    building: str = ""
    width_pt: float
    height_pt: float
    rotation: int
    display_name: str
    full_label: str
    entity_count: int = 0
    linked_count: int = 0
    counts_toward_quantities: bool = True
    updated_at: str = ""
    affected_item_ids: list[str] = []
    affected_items: list[dict] = []


class SheetPatch(Schema):
    sheet_number: str | None = None
    title: str | None = None
    revision: str | None = None
    floor: str | None = None
    building: str | None = None
    rotation: int | None = None
    counts_toward_quantities: bool | None = None
    # Optimistic concurrency: when supplied it must match the stored value.
    updated_at: str | None = None


class DrawingOut(Schema):
    id: str
    project_id: str
    title: str
    original_filename: str
    page_count: int
    size_bytes: int
    sha256: str
    created_at: str
    sheets: list[SheetOut] = []


class ProjectOut(Schema):
    id: str
    name: str
    client_name: str
    location: str
    currency: str
    ai_enabled: bool = False
    created_at: str
    updated_at: str
    drawings: list[DrawingOut] = []
    drawing_count: int = 0
    sheet_count: int = 0
    entity_count: int = 0
    item_count: int = 0


class EntityTypeOut(Schema):
    id: str
    code: str
    name: str
    category: str
    default_unit: str
    description: str
    is_system: bool


class EntityTypeIn(Schema):
    code: str
    name: str
    category: str = "other"
    default_unit: str = "No."
    description: str = ""


class EntityIn(Schema):
    entity_type_id: str
    x: float | None = None
    y: float | None = None
    points: list[list[float]] = []
    label: str = ""
    notes: str = ""
    boq_item_id: str | None = None
    source: str = "manual"
    # Optional for "Add missing entity": verified only when the request asks.
    verification: str | None = None
    tag: str = ""
    subtype: str = ""
    attributes: Any = None
    bbox: Any = None
    confidence: float | None = None


class EntityPatch(Schema):
    entity_type_id: str | None = None
    x: float | None = None
    y: float | None = None
    points: list[list[float]] | None = None
    label: str | None = None
    notes: str | None = None
    verification: str | None = None
    boq_item_id: str | None = None
    tag: str | None = None
    subtype: str | None = None
    # Validated by the service (400 on a bad shape) rather than the schema:
    # {name: {"value": str, "confirmed": bool, "source": str, ...}}.
    attributes: Any = None
    bbox: list[float] | None = None
    updated_at: str | None = None
    # Day 6: explicit decision for the rate of the row a moved occurrence
    # lands on: {"mode": "reuse" | "replace" | "leave_unpriced", "rate": str}.
    rate_decision: Any = None


class EntityOut(Schema):
    id: str
    sheet_id: str
    entity_type_id: str
    type_code: str
    type_name: str
    category: str
    unit: str
    label: str
    reference: str
    x: float | None
    y: float | None
    points: list[list[float]]
    bbox: list[float] = []
    notes: str
    source: str
    verification: str
    confidence: float | None
    boq_item_id: str | None
    boq_item_code: str | None
    boq_item_description: str | None
    tag: str = ""
    subtype: str = ""
    attributes: dict = {}
    evidence: dict = {}
    latest_evidence: dict = {}
    conflict_resolution: dict = {}
    detection_key: str = ""
    analysis_run_id: str | None = None
    duplicate_of_id: str | None = None
    rejection_reason: str = ""
    boq_assignment: str = ""
    verified_at: str | None = None
    created_at: str
    updated_at: str
    affected_item_ids: list[str] = []


class SectionIn(Schema):
    code: str = ""
    title: str
    sort_order: int = 0


class SectionPatch(Schema):
    code: str | None = None
    title: str | None = None
    sort_order: int | None = None


# Money and quantities accept JSON strings (preferred, exact) or integers.
# Floats are rejected so binary rounding can never reach a bill amount.
DecimalInput = str | int | None


class ItemIn(Schema):
    code: str = ""
    description: str = ""
    unit: str = "No."
    rate: DecimalInput = None
    quantity_adjustment: str | int = "0"
    adjustment_reason: str = ""
    override_quantity: DecimalInput = None
    override_reason: str = ""
    sort_order: int = 0


class ItemPatch(Schema):
    code: str | None = None
    description: str | None = None
    unit: str | None = None
    rate: DecimalInput = None
    quantity_adjustment: DecimalInput = None
    adjustment_reason: str | None = None
    override_quantity: DecimalInput = None
    override_reason: str | None = None
    sort_order: int | None = None
    reason: str | None = None
    updated_at: str | None = None


class LinkIn(Schema):
    entity_ids: list[str]


class HistoryStatusOut(Schema):
    undo_available: bool
    redo_available: bool
    last_action: str | None = None


class MessageOut(Schema):
    detail: str
