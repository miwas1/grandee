"""Data model for traceable drawing takeoff and editable bills of quantities.

Design notes
------------
* Every occurrence, sheet, bill row and section has a UUID stable identifier.
* Entity geometry is normalised against the *unrotated* PDF page: ``x`` and
  ``y`` are fractions of the page width/height in PDF user space. Zoom,
  viewport rotation and screen size never enter the stored values.
* An :class:`EntityType` is a classification (e.g. D01 door); an
  :class:`Entity` is one occurrence on one sheet. A bill row aggregates
  occurrences, so it can span several sheets.
* Links live on the entity (one nullable foreign key), which makes double
  counting across bill rows impossible by construction.
* ``derived`` quantity = unique linked occurrences + explicit adjustment.
  An override is stored separately and always requires a reason.
"""
from __future__ import annotations

import uuid
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from django.db import models
from django.utils import timezone

MONEY = Decimal("0.01")
QUANTITY = Decimal("0.001")


def counted_entities_q(prefix: str = "entities__") -> models.Q:
    """Filter for linked occurrences that count toward a bill row quantity.

    Count eligibility is one rule shared by BOQ totals, breakdowns, review
    approval state and the Excel workbook:

    * the occurrence is not rejected (rejected links stay as evidence);
    * the occurrence is not a duplicate absorbed by another occurrence;
    * its sheet is marked ``counts_toward_quantities`` (a superseded revision
      or enlarged detail stays linked as evidence but never inflates a count).

    Use as ``Count("entities", filter=counted_entities_q())`` (or with
    ``prefix=""`` on an Entity queryset). Reviewed-export checks add the
    separate requirement that the occurrence is verified.
    """
    return (
        models.Q(**{f"{prefix}sheet__counts_toward_quantities": True})
        & ~models.Q(**{f"{prefix}verification": "rejected"})
        & models.Q(**{f"{prefix}duplicate_of__isnull": True})
    )


def verified_counted_entities_q(prefix: str = "entities__") -> models.Q:
    """Counted occurrences that are also verified (reviewed-export eligibility)."""
    return counted_entities_q(prefix) & models.Q(**{f"{prefix}verification": "verified"})


def is_counted_entity(entity: "Entity") -> bool:
    """Python-side twin of :func:`counted_entities_q` for loaded entities."""
    if entity.verification == Entity.Verification.REJECTED:
        return False
    if entity.duplicate_of_id is not None:
        return False
    sheet = getattr(entity, "sheet", None)
    return bool(sheet is not None and sheet.counts_toward_quantities)


def is_reviewed_eligible_entity(entity: "Entity") -> bool:
    """A counted occurrence is ready for a reviewed issue only when verified."""
    return is_counted_entity(entity) and entity.verification == Entity.Verification.VERIFIED


def drawing_upload_path(instance: "Drawing", filename: str) -> str:
    """Private per-drawing path; original filename is kept as metadata only."""
    suffix = Path(filename).suffix.lower() or ".pdf"
    return f"drawings/{instance.id}/source{suffix}"


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Project(TimeStampedModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    client_name = models.CharField(max_length=200, blank=True, default="")
    location = models.CharField(max_length=200, blank=True, default="")
    currency = models.CharField(max_length=3, default="NGN")
    # Explicit consent for any live AI call on this project. Off by default.
    ai_enabled = models.BooleanField(default=False)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self) -> str:
        return self.name


class Drawing(TimeStampedModel):
    """One uploaded architectural PDF."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="drawings")
    title = models.CharField(max_length=200, blank=True, default="")
    original_filename = models.CharField(max_length=255)
    file = models.FileField(upload_to=drawing_upload_path, max_length=255)
    sha256 = models.CharField(max_length=64, blank=True, default="")
    size_bytes = models.PositiveBigIntegerField(default=0)
    page_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["created_at"]

    def __str__(self) -> str:
        return self.title or self.original_filename


class Sheet(TimeStampedModel):
    """One page of a drawing, with editable numbering and revision."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    drawing = models.ForeignKey(Drawing, on_delete=models.CASCADE, related_name="sheets")
    page_number = models.PositiveIntegerField()
    sheet_number = models.CharField(max_length=50, blank=True, default="")
    title = models.CharField(max_length=200, blank=True, default="")
    revision = models.CharField(max_length=50, blank=True, default="")
    # Floor or level shown in references ("Ground Floor"); free text, optional.
    floor = models.CharField(max_length=100, blank=True, default="")
    # Building/block scope for explicit schedule pairing (Stage 4E); free text.
    building = models.CharField(max_length=120, blank=True, default="")
    width_pt = models.FloatField(default=0)
    height_pt = models.FloatField(default=0)
    rotation = models.PositiveSmallIntegerField(default=0)
    # False for reference or duplicate views (an enlarged plan, a superseded
    # revision of the same floor): bill generation skips them so occurrences
    # are never counted twice across sheets.
    counts_toward_quantities = models.BooleanField(default=True)

    class Meta:
        ordering = ["drawing_id", "page_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["drawing", "page_number"], name="unique_sheet_page"
            )
        ]

    @property
    def display_name(self) -> str:
        return self.sheet_number.strip() or f"Page {self.page_number}"

    @property
    def full_label(self) -> str:
        parts = [self.display_name]
        if self.title:
            parts.append(self.title)
        if self.revision:
            parts.append(f"Rev {self.revision}")
        return " · ".join(parts)

    def __str__(self) -> str:
        return self.full_label


class EntityType(TimeStampedModel):
    """A classification shared by occurrences; never an occurrence itself."""

    class Category(models.TextChoices):
        DOOR = "door", "Door"
        WINDOW = "window", "Window"
        WALL = "wall", "Wall"
        AREA = "area", "Area"
        OPENING = "opening", "Unclassified opening"
        OTHER = "other", "Other"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=100)
    category = models.CharField(max_length=20, choices=Category.choices)
    default_unit = models.CharField(max_length=20, default="No.")
    description = models.CharField(max_length=300, blank=True, default="")
    is_system = models.BooleanField(default=False)

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class Entity(TimeStampedModel):
    """A single marked occurrence on one sheet.

    ``source`` and ``verification`` keep manually marked, AI-detected and
    verified states separate, so detection can be added later without a schema
    change. Wall runs use ``points`` (normalised polyline); doors and windows
    use ``x``/``y``; areas use a closed ``points`` polygon. Lengths and areas
    are deliberately not inferred.
    """

    class Source(models.TextChoices):
        MANUAL = "manual", "Manual"
        DETECTED = "detected", "Detected"

    class Verification(models.TextChoices):
        UNVERIFIED = "unverified", "Unverified"
        VERIFIED = "verified", "Verified"
        REJECTED = "rejected", "Rejected"

    class BoqAssignment(models.TextChoices):
        NONE = "", "Not assigned"
        AUTO = "auto", "Placed by bill generation"
        MANUAL = "manual", "Placed or moved by a user"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="entities")
    entity_type = models.ForeignKey(
        EntityType, on_delete=models.PROTECT, related_name="entities"
    )
    label = models.CharField(max_length=100, blank=True, default="")
    x = models.FloatField(null=True, blank=True)
    y = models.FloatField(null=True, blank=True)
    points = models.JSONField(default=list, blank=True)
    # Optional symbol boundary [x0, y0, x1, y1] (normalised, unrotated page),
    # recorded when an occurrence comes from a symbol search or a drawn box.
    # Used for duplicate protection; the marker position stays ``x``/``y``.
    bbox = models.JSONField(default=list, blank=True)
    notes = models.TextField(blank=True, default="")
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.MANUAL)
    verification = models.CharField(
        max_length=20, choices=Verification.choices, default=Verification.UNVERIFIED
    )
    confidence = models.FloatField(null=True, blank=True)
    boq_item = models.ForeignKey(
        "BOQItem",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="entities",
    )
    # Tag or mark read from the drawing or typed by the user (``D01``). A tag
    # is a classification aid, never an occurrence ID.
    tag = models.CharField(max_length=40, blank=True, default="")
    subtype = models.CharField(max_length=40, blank=True, default="")
    # {name: {"value": str, "confirmed": bool, "source": str, ...}}; unknown
    # names and keys are preserved verbatim.
    attributes = models.JSONField(default=dict, blank=True)
    # Original detection evidence summary (detector, method, raw_score, ...).
    # Kept immutable after creation so later re-analysis cannot rewrite what
    # the detector originally saw. Later re-analysis evidence is stored in
    # ``latest_evidence`` with its own candidate/run version.
    evidence = models.JSONField(default=dict, blank=True)
    latest_evidence = models.JSONField(default=dict, blank=True)
    # Explicit persisted reviewer decision resolving a class/tag conflict,
    # linked to the evidence version it resolved.
    conflict_resolution = models.JSONField(default=dict, blank=True)
    detection_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    # String reference: core never imports the analysis app.
    analysis_run = models.ForeignKey(
        "analysis.AnalysisRun",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="entities",
    )
    duplicate_of = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="absorbed",
    )
    rejection_reason = models.CharField(max_length=300, blank=True, default="")
    boq_assignment = models.CharField(
        max_length=10, choices=BoqAssignment.choices, blank=True, default=BoqAssignment.NONE
    )
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["sheet", "entity_type"]),
            models.Index(fields=["boq_item"]),
        ]

    @property
    def is_linked(self) -> bool:
        return self.boq_item_id is not None

    @property
    def reference(self) -> str:
        return self.label.strip() or str(self.id)[:8]


class BOQSection(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="sections")
    code = models.CharField(max_length=30, blank=True, default="")
    title = models.CharField(max_length=200)
    sort_order = models.PositiveIntegerField(default=0)
    # door, window or opening for sections owned by bill generation.
    generated_category = models.CharField(max_length=20, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "generated_category"],
                condition=~models.Q(generated_category=""),
                name="unique_generated_section_per_category",
            )
        ]

    def __str__(self) -> str:
        return self.title


class BOQItem(TimeStampedModel):
    """An editable bill row. Quantities are derived, never hand-stored.

    Only linked occurrences whose verification is not ``rejected`` count.
    Rejected occurrences keep their link as evidence.
    """

    class Origin(models.TextChoices):
        MANUAL = "manual", "Manual"
        GENERATED = "generated", "Generated"

    class DescriptionSource(models.TextChoices):
        GENERATED = "generated", "Generated"
        USER = "user", "User"

    class QuantityType(models.TextChoices):
        COUNT = "count", "Count"
        LENGTH = "length", "Length"
        AREA = "area", "Area"
        VOLUME = "volume", "Volume"
        MANUAL = "manual", "Documented manual quantity"

    class RowKind(models.TextChoices):
        ITEM = "item", "Item"
        SUBHEADING = "subheading", "Subheading"
        NOTE = "note", "Note"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    section = models.ForeignKey(BOQSection, on_delete=models.CASCADE, related_name="items")
    code = models.CharField(max_length=30, blank=True, default="")
    description = models.CharField(max_length=500, blank=True, default="")
    unit = models.CharField(max_length=20, default="No.")
    rate = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    quantity_adjustment = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal("0")
    )
    adjustment_reason = models.CharField(max_length=300, blank=True, default="")
    override_quantity = models.DecimalField(
        max_digits=16, decimal_places=3, null=True, blank=True
    )
    override_reason = models.CharField(max_length=300, blank=True, default="")
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_quantity = models.DecimalField(
        max_digits=16, decimal_places=3, null=True, blank=True
    )
    sort_order = models.PositiveIntegerField(default=0)
    origin = models.CharField(max_length=12, choices=Origin.choices, default=Origin.MANUAL)
    group_key = models.CharField(max_length=300, blank=True, default="", db_index=True)
    description_source = models.CharField(
        max_length=12, choices=DescriptionSource.choices, default=DescriptionSource.USER
    )
    flags = models.JSONField(default=list, blank=True)
    # Day 5 typed quantities. ``count`` keeps the legacy Entity.boq_item path
    # unchanged; ``length``/``area``/``volume`` sum linked Measurement net
    # values in this row's unit; ``manual`` is a documented manual quantity.
    quantity_type = models.CharField(max_length=10, choices=QuantityType.choices, default=QuantityType.COUNT)
    manual_quantity = models.DecimalField(max_digits=16, decimal_places=3, null=True, blank=True)
    manual_source = models.CharField(max_length=300, blank=True, default="")
    row_kind = models.CharField(max_length=12, choices=RowKind.choices, default=RowKind.ITEM)
    excluded = models.BooleanField(default=False)
    spec = models.JSONField(default=dict, blank=True)
    rounding = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["sort_order", "created_at"]
        indexes = [models.Index(fields=["section"])]
        constraints = [
            models.UniqueConstraint(
                fields=["section", "group_key"],
                condition=models.Q(origin="generated") & ~models.Q(group_key=""),
                name="unique_generated_group_per_section",
            )
        ]

    @property
    def linked_count(self) -> int:
        """Linked occurrences that count under :func:`counted_entities_q`."""
        # ``linked_total`` is set by BOQ queries that annotate the count, so a
        # full bill can be priced without loading every occurrence. Annotations
        # must use :func:`counted_entities_q` so excluded/rejected links never
        # count.
        annotated = self.__dict__.get("linked_total")
        if annotated is not None:
            return annotated
        return self.entities.filter(counted_entities_q("")).count()

    @property
    def is_measured(self) -> bool:
        return self.quantity_type in (
            self.QuantityType.LENGTH,
            self.QuantityType.AREA,
            self.QuantityType.VOLUME,
        )

    def contributing_measurements(self) -> list:
        """Included, non-excluded, non-superseded measurements (prefetch friendly)."""
        if not self.is_measured or self.pk is None:
            return []
        return [
            m
            for m in self.measurements.all()
            if m.include_in_boq and m.status not in ("excluded", "superseded")
        ]

    @property
    def measured_base_quantity(self) -> Decimal:
        """Sum of contributing net quantities in this row's unit (pending ones excluded).

        Rounded once, at bill level, under the row's rounding policy. Pending
        measurements (net ``None``) add nothing and flag the row incomplete;
        they are never treated as zero quantities.
        """
        from core.measurement.rounding import RoundingPolicy
        from core.measurement.units import convert

        total = Decimal("0")
        for measurement in self.contributing_measurements():
            if measurement.net is None:
                continue
            total += convert(measurement.net, measurement.unit, self.unit)
        policy = RoundingPolicy.from_dict(self.rounding, self.unit)
        return policy.apply(total)

    @property
    def raw_derived_quantity(self) -> Decimal:
        """Unique counted occurrences plus the explicit adjustment (may be < 0).

        Measured rows use their measurement total; manual rows their
        documented manual quantity. Count rows are unchanged.
        """
        if self.is_measured:
            return (self.measured_base_quantity + self.quantity_adjustment).quantize(QUANTITY)
        if self.quantity_type == self.QuantityType.MANUAL:
            base = self.manual_quantity if self.manual_quantity is not None else Decimal("0")
            return (base + self.quantity_adjustment).quantize(QUANTITY)
        return (Decimal(self.linked_count) + self.quantity_adjustment).quantize(QUANTITY)

    @property
    def derived_quantity(self) -> Decimal:
        # A bill quantity is never negative. Mutations that would drive it
        # below zero are refused; this clamp is the defensive last line for
        # legacy rows or direct database edits.
        return max(Decimal("0.000"), self.raw_derived_quantity)

    @property
    def effective_quantity(self) -> Decimal:
        if self.override_quantity is not None:
            return self.override_quantity.quantize(QUANTITY)
        return self.derived_quantity

    @property
    def is_priced_row(self) -> bool:
        """Headings and notes carry no quantity; excluded rows stay out of totals."""
        return self.row_kind == self.RowKind.ITEM and not self.excluded

    @property
    def quantity_available(self) -> bool:
        """False when a measured/manual row has no calculated quantity at all.

        Such a row is *pending*: it is never priced as zero. Count rows and
        overridden rows always have a quantity.
        """
        if self.override_quantity is not None or self.quantity_type == self.QuantityType.COUNT:
            return True
        if self.quantity_type == self.QuantityType.MANUAL:
            return self.manual_quantity is not None
        return any(m.net is not None for m in self.contributing_measurements())

    @property
    def amount(self) -> Decimal | None:
        if self.rate is None or not self.is_priced_row or not self.quantity_available:
            return None
        return (self.rate * self.effective_quantity).quantize(MONEY, rounding=ROUND_HALF_UP)

    @property
    def verification_state(self) -> str:
        if self.verified_at is None:
            return "unverified"
        if self.verified_quantity is not None and self.verified_quantity != self.effective_quantity:
            return "stale"
        return "verified"

    def verify(self) -> None:
        self.verified_at = timezone.now()
        self.verified_quantity = self.effective_quantity
        self.save(update_fields=["verified_at", "verified_quantity", "updated_at"])

    def invalidate_verification(self) -> bool:
        """Clear verification when the effective count has moved."""
        if self.verified_at is None:
            return False
        if self.verified_quantity == self.effective_quantity:
            return False
        self.verified_at = None
        self.verified_quantity = None
        self.save(update_fields=["verified_at", "verified_quantity", "updated_at"])
        return True

    def __str__(self) -> str:
        return f"{self.code} {self.description}".strip()


class QuantityAdjustment(models.Model):
    """Audit trail for explicit adjustments and overrides, shown in exports."""

    class Kind(models.TextChoices):
        ADJUSTMENT = "adjustment", "Quantity adjustment"
        OVERRIDE = "override", "Quantity override"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(BOQItem, on_delete=models.CASCADE, related_name="adjustments")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    previous_value = models.DecimalField(
        max_digits=16, decimal_places=3, null=True, blank=True
    )
    new_value = models.DecimalField(max_digits=16, decimal_places=3, null=True, blank=True)
    reason = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class HistoryEntry(models.Model):
    """Snapshot-based undo/redo entry for drawing and bill edits."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="history")
    action = models.CharField(max_length=60)
    entity_id = models.UUIDField(null=True, blank=True)
    entity_before = models.JSONField(null=True, blank=True)
    entity_after = models.JSONField(null=True, blank=True)
    item_id = models.UUIDField(null=True, blank=True)
    item_before = models.JSONField(null=True, blank=True)
    item_after = models.JSONField(null=True, blank=True)
    section_before = models.JSONField(null=True, blank=True)
    section_after = models.JSONField(null=True, blank=True)
    # Entries sharing a group_id are undone and redone together.
    group_id = models.UUIDField(null=True, blank=True, db_index=True)
    undone = models.BooleanField(default=False)
    undone_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["project", "undone"])]


# ---------------------------------------------------------------------------
# Day 4 (feature-flagged): walls, host openings and typed BOQ links
# ---------------------------------------------------------------------------
class WallRun(TimeStampedModel):
    """A manually confirmed wall path with stable sheet-revision evidence.

    The wall is a derived measurement object, not a bill row. Its points are
    copied from the traced wall occurrence (whose UUID stays the occurrence
    identity) so later edits to the occurrence cannot silently move a
    confirmed measurement. ``length_m`` and ``height_m`` are typed confirmed
    dimensions; a missing dimension stays ``None`` (pending), never zero.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        CONFIRMED = "confirmed", "Confirmed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="wall_runs")
    source_entity = models.ForeignKey(
        Entity,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="wall_runs",
    )
    label = models.CharField(max_length=100, blank=True, default="")
    points = models.JSONField(default=list, blank=True)
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    location_evidence = models.JSONField(default=dict, blank=True)
    length_m = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    height_m = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    thickness_m = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0.100"))
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.CharField(max_length=120, blank=True, default="")
    split_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="splits"
    )
    metadata = models.JSONField(default=dict, blank=True)
    # Day 5 classification. ``thickness_m`` keeps its legacy 0.100 default for
    # face previews, but it is *unconfirmed* until ``thickness_confirmed``;
    # measurements never use an unconfirmed thickness. Material, position and
    # face sides are user decisions; nothing is inferred from line spacing.
    position = models.CharField(max_length=10, blank=True, default="")  # internal | external | ""
    material = models.CharField(max_length=80, blank=True, default="")
    material_confirmed = models.BooleanField(default=False)
    thickness_confirmed = models.BooleanField(default=False)
    wall_type = models.CharField(max_length=80, blank=True, default="")
    specification = models.CharField(max_length=300, blank=True, default="")
    height_segments = models.JSONField(default=list, blank=True)
    face_a_side = models.CharField(max_length=10, blank=True, default="")  # internal | external | ""
    face_b_side = models.CharField(max_length=10, blank=True, default="")

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["sheet", "status"]),
            models.Index(fields=["source_entity"]),
        ]

    @property
    def reference(self) -> str:
        return self.label.strip() or str(self.id)[:8]


class OpeningHost(TimeStampedModel):
    """A physical opening occurrence hosted by a wall run.

    Hosting is a relationship only: it never creates another occurrence and
    never increases the door/window count. The occurrence UUID is kept both as
    a live FK and as an immutable ``occurrence_id`` snapshot. Geometry snapshots
    and evidence versions detect stale hosting after an opening moves or is
    deleted; stale hosts invalidate their draft deductions and approvals.
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        STALE = "stale", "Stale geometry"
        DETACHED = "detached", "Detached"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    wall_run = models.ForeignKey(WallRun, on_delete=models.CASCADE, related_name="opening_hosts")
    opening_entity = models.ForeignKey(
        Entity,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="opening_hosts",
    )
    occurrence_id = models.UUIDField(db_index=True)
    opening_category = models.CharField(max_length=20, blank=True, default="")
    opening_tag = models.CharField(max_length=40, blank=True, default="")
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    location_evidence = models.JSONField(default=dict, blank=True)
    affects_faces = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    evidence_version = models.CharField(max_length=64, blank=True, default="")
    geometry_snapshot = models.JSONField(default=dict, blank=True)
    stale_reason = models.CharField(max_length=200, blank=True, default="")
    # Placeholder for an explicit draft deduction approval (Day 5); moving or
    # deleting the opening clears it and records the invalidation reason.
    approval = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["wall_run", "occurrence_id"],
                name="unique_opening_host_per_wall",
            )
        ]


class BOQEntityLink(TimeStampedModel):
    """Typed link between a bill row and an occurrence (additive to Entity.boq_item).

    ``role`` separates integer count contributions from wall/room measurements
    and finish deductions; ``face`` identifies the wall face and ``scope`` the
    context. Uniqueness is enforced per contribution role, so one door can
    affect several finishes (different items/roles/faces) without becoming
    several doors. The legacy ``Entity.boq_item`` FK stays authoritative until
    migration parity is proven.
    """

    class Role(models.TextChoices):
        COUNT = "count", "Physical occurrence count"
        MEASUREMENT = "measurement", "Measured quantity"
        DEDUCTION = "deduction", "Opening deduction"

    class Face(models.TextChoices):
        NONE = "", "Not face-specific"
        A = "a", "Face A"
        B = "b", "Face B"
        BOTH = "both", "Both faces"

    class Scope(models.TextChoices):
        SHEET = "sheet", "Sheet"
        WALL = "wall", "Wall run"
        ROOM = "room", "Room"
        PROJECT = "project", "Project"

    class Origin(models.TextChoices):
        MANUAL = "manual", "Manual"
        BACKFILL = "backfill", "Backfilled from legacy FK"
        DERIVED = "derived", "Derived from confirmed measurement"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(BOQItem, on_delete=models.CASCADE, related_name="entity_links")
    occurrence = models.ForeignKey(Entity, on_delete=models.CASCADE, related_name="boq_links")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.COUNT)
    face = models.CharField(max_length=10, choices=Face.choices, blank=True, default=Face.NONE)
    scope = models.CharField(max_length=20, choices=Scope.choices, default=Scope.SHEET)
    wall_run = models.ForeignKey(
        WallRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="boq_links"
    )
    origin = models.CharField(max_length=20, choices=Origin.choices, default=Origin.MANUAL)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["item", "occurrence", "role", "face", "scope"],
                name="unique_boq_entity_link_role",
            )
        ]
        indexes = [
            models.Index(fields=["item", "role"]),
            models.Index(fields=["occurrence", "role"]),
        ]


class WallSuggestionRun(TimeStampedModel):
    """Cached vector wall-suggestion proposals for one sheet region/settings.

    Proposals are provisional and editable; accepting one creates a
    :class:`WallRun`. The cache key is drawing hash + page + sheet revision +
    region + detector settings, so reanalysis is deterministic and never
    overwrites a different revision or region.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="wall_suggestion_runs")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    page_number = models.PositiveIntegerField(default=1)
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    region = models.JSONField(default=list, blank=True)
    region_key = models.CharField(max_length=80, blank=True, default="")
    settings = models.JSONField(default=dict, blank=True)
    settings_key = models.CharField(max_length=40, blank=True, default="")
    detector_version = models.CharField(max_length=40, blank=True, default="")
    result = models.JSONField(default=dict, blank=True)
    history = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "sheet",
                    "drawing_sha256",
                    "page_number",
                    "sheet_revision",
                    "region_key",
                    "settings_key",
                ],
                name="unique_wall_suggestion_cache",
            )
        ]
        indexes = [models.Index(fields=["sheet", "detector_version"])]


class WallSuggestionDecision(TimeStampedModel):
    """Reviewer decision (accept or reject) on one proposed wall candidate.

    Decisions are keyed by the candidate's stable geometry key, so rejected
    proposals stay rejected after reanalysis and an accepted proposal points
    to the persisted :class:`WallRun` created on acceptance.
    """

    class Decision(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="wall_suggestion_decisions")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    candidate_key = models.CharField(max_length=80)
    decision = models.CharField(max_length=20, choices=Decision.choices)
    wall_run = models.ForeignKey(
        WallRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="suggestion_decisions"
    )
    evidence = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["sheet", "drawing_sha256", "candidate_key"],
                name="unique_wall_suggestion_decision",
            )
        ]
        indexes = [models.Index(fields=["sheet", "decision"])]


class HostSuggestionRun(TimeStampedModel):
    """Cached opening-to-wall host suggestions for one sheet revision/region.

    Proposals are derived from confirmed wall runs and physical opening IDs.
    Confirming a proposal creates or updates an :class:`OpeningHost`; rejecting
    it is preserved across reanalysis. The history stack supports undo.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="host_suggestion_runs")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    page_number = models.PositiveIntegerField(default=1)
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    floor = models.CharField(max_length=100, blank=True, default="")
    region = models.JSONField(default=list, blank=True)
    region_key = models.CharField(max_length=80, blank=True, default="")
    settings = models.JSONField(default=dict, blank=True)
    settings_key = models.CharField(max_length=40, blank=True, default="")
    detector_version = models.CharField(max_length=40, blank=True, default="")
    result = models.JSONField(default=dict, blank=True)
    history = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "sheet",
                    "drawing_sha256",
                    "page_number",
                    "sheet_revision",
                    "floor",
                    "region_key",
                    "settings_key",
                ],
                name="unique_host_suggestion_cache",
            )
        ]
        indexes = [models.Index(fields=["sheet", "detector_version"])]


class OpeningHostDecision(TimeStampedModel):
    """Reviewer decision/audit record for an opening host proposal.

    ``action`` is confirmed, changed, detached or rejected. Decisions carry the
    geometry evidence version they were made against, so stale evidence is
    detectable and auditable. Rejected candidates are excluded on reanalysis.
    """

    class Action(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        CHANGED = "changed", "Changed host"
        DETACHED = "detached", "Detached"
        REJECTED = "rejected", "Rejected proposal"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="host_decisions")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    floor = models.CharField(max_length=100, blank=True, default="")
    opening_occurrence_id = models.UUIDField(db_index=True)
    candidate_key = models.CharField(max_length=80, blank=True, default="")
    wall_run = models.ForeignKey(
        WallRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="host_decisions"
    )
    action = models.CharField(max_length=20, choices=Action.choices)
    evidence_version = models.CharField(max_length=64, blank=True, default="")
    geometry_snapshot = models.JSONField(default=dict, blank=True)
    evidence = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["sheet", "opening_occurrence_id", "action"]),
            models.Index(fields=["opening_occurrence_id", "candidate_key"]),
        ]


class RoomTopologyRun(TimeStampedModel):
    """Cached editable room proposals derived from confirmed wall centrelines.

    Rooms are a topology preview only; physical floor areas need verified
    internal boundaries and measurement inputs later. Manual corrections,
    review decisions and undo history live on the run; approved snapshots are
    preserved separately in :class:`RoomPlanVersion` when walls move.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="room_topology_runs")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    page_number = models.PositiveIntegerField(default=1)
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    floor = models.CharField(max_length=100, blank=True, default="")
    region = models.JSONField(default=list, blank=True)
    region_key = models.CharField(max_length=80, blank=True, default="")
    settings = models.JSONField(default=dict, blank=True)
    settings_key = models.CharField(max_length=40, blank=True, default="")
    detector_version = models.CharField(max_length=40, blank=True, default="")
    wall_geometry_fingerprint = models.CharField(max_length=64, blank=True, default="")
    result = models.JSONField(default=dict, blank=True)
    history = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "sheet",
                    "drawing_sha256",
                    "page_number",
                    "sheet_revision",
                    "floor",
                    "region_key",
                    "settings_key",
                ],
                name="unique_room_topology_cache",
            )
        ]
        indexes = [models.Index(fields=["sheet", "detector_version"])]


class RoomPlanVersion(TimeStampedModel):
    """An approved room-plan snapshot preserved across wall changes."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="room_plan_versions")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    page_number = models.PositiveIntegerField(default=1)
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    floor = models.CharField(max_length=100, blank=True, default="")
    version_number = models.PositiveIntegerField(default=1)
    wall_geometry_fingerprint = models.CharField(max_length=64, blank=True, default="")
    rooms = models.JSONField(default=list, blank=True)
    approved_by = models.CharField(max_length=120, blank=True, default="")
    note = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        ordering = ["-version_number", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["sheet", "version_number"],
                name="unique_room_plan_version_per_sheet",
            )
        ]


class ScheduleExtractionRun(TimeStampedModel):
    """Cached schedule-region extraction (ruled/text strategies, guides, diagnostics)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="schedule_extraction_runs")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    page_number = models.PositiveIntegerField(default=1)
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    floor = models.CharField(max_length=100, blank=True, default="")
    region = models.JSONField(default=list, blank=True)
    region_key = models.CharField(max_length=80, blank=True, default="")
    settings = models.JSONField(default=dict, blank=True)
    settings_key = models.CharField(max_length=40, blank=True, default="")
    detector_version = models.CharField(max_length=40, blank=True, default="")
    strategy = models.CharField(max_length=30, blank=True, default="auto")
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "sheet",
                    "drawing_sha256",
                    "page_number",
                    "sheet_revision",
                    "floor",
                    "region_key",
                    "settings_key",
                ],
                name="unique_schedule_extraction_cache",
            )
        ]
        indexes = [models.Index(fields=["sheet", "detector_version"])]


class ScheduleRecord(TimeStampedModel):
    """One extracted or manually entered door/window schedule row.

    Stores source revision/page/region/table/row/cell boxes, original text,
    proposed normalised mark, explicit quantity or null (blank preserved
    separately from explicit zero), dimensions, units, material, floor scope
    and review/correction state. Never infers a count from rows.
    """

    class ScheduleType(models.TextChoices):
        COUNTED = "counted", "Counted schedule"
        TYPE_ONLY = "type_only", "Type-only schedule"
        UNSUPPORTED = "unsupported", "Unsupported layout"

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        CORRECTED = "corrected", "Corrected"
        MANUAL = "manual", "Manual entry"
        UNSUPPORTED = "unsupported", "Needs review"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="schedule_records")
    run = models.ForeignKey(
        ScheduleExtractionRun,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="records",
    )
    source = models.CharField(max_length=20, blank=True, default="extracted")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    page_number = models.PositiveIntegerField(default=1)
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    floor = models.CharField(max_length=100, blank=True, default="")
    region = models.JSONField(default=list, blank=True)
    region_key = models.CharField(max_length=80, blank=True, default="")
    table_index = models.PositiveIntegerField(default=0)
    row_index = models.PositiveIntegerField(default=0)
    table_box = models.JSONField(default=list, blank=True)
    row_box = models.JSONField(default=list, blank=True)
    cell_boxes = models.JSONField(default=dict, blank=True)
    source_text = models.JSONField(default=dict, blank=True)
    original_text = models.CharField(max_length=500, blank=True, default="")
    original_mark = models.CharField(max_length=120, blank=True, default="")
    proposed_mark = models.CharField(max_length=120, blank=True, default="")
    normalised_mark = models.CharField(max_length=120, blank=True, default="")
    mark_key = models.CharField(max_length=120, blank=True, default="")
    mark_collision = models.BooleanField(default=False)
    collision_with = models.JSONField(default=list, blank=True)
    qty = models.IntegerField(null=True, blank=True)
    qty_raw = models.CharField(max_length=60, blank=True, default="")
    qty_explicit = models.BooleanField(default=False)
    width_raw = models.CharField(max_length=60, blank=True, default="")
    height_raw = models.CharField(max_length=60, blank=True, default="")
    width_value = models.CharField(max_length=60, blank=True, default="")
    height_value = models.CharField(max_length=60, blank=True, default="")
    units = models.CharField(max_length=40, blank=True, default="")
    material = models.CharField(max_length=200, blank=True, default="")
    # Day 5: description column and per-field reviewer confirmations
    # ({field: {"value": ..., "by": ..., "at": ...}}).
    description = models.CharField(max_length=300, blank=True, default="")
    confirmed_fields = models.JSONField(default=dict, blank=True)
    floor_scope = models.CharField(max_length=120, blank=True, default="")
    schedule_type = models.CharField(
        max_length=20, choices=ScheduleType.choices, default=ScheduleType.TYPE_ONLY
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    issues = models.JSONField(default=list, blank=True)
    manual_corrections = models.JSONField(default=list, blank=True)
    column_mapping = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["table_index", "row_index", "created_at", "id"]
        indexes = [
            models.Index(fields=["sheet", "run"]),
            models.Index(fields=["sheet", "mark_key"]),
        ]


class SchedulePair(TimeStampedModel):
    """An explicit plan/schedule pairing scope (Stage 4E).

    Pairing is deliberate: project, building, floor scope (comma-separated
    floors), sheet revision and one schedule extraction run. Unrelated
    schedules, other buildings and superseded revisions never contribute.
    """

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        CONFIRMED = "confirmed", "Confirmed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="schedule_pairs")
    schedule_run = models.ForeignKey(
        ScheduleExtractionRun, on_delete=models.CASCADE, related_name="pairs"
    )
    building = models.CharField(max_length=120)
    floor_scope = models.CharField(max_length=200)
    sheet_revision = models.CharField(max_length=50)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    confirmed_by = models.CharField(max_length=120, blank=True, default="")
    note = models.CharField(max_length=300, blank=True, default="")
    # Day 5: explicit association. ``schedule_kind`` restricts the plan side to
    # doors or windows; ``plan_sheets`` (when set) restricts it to the named
    # plan sheets. Matching marks alone never associate documents.
    schedule_kind = models.CharField(max_length=20, blank=True, default="mixed")
    plan_sheets = models.ManyToManyField(Sheet, blank=True, related_name="schedule_pairs")

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "schedule_run", "building", "floor_scope", "sheet_revision"],
                name="unique_schedule_pair_scope",
            )
        ]
        indexes = [models.Index(fields=["project", "status"])]


class ScheduleDiscrepancy(TimeStampedModel):
    """One plan-vs-schedule count discrepancy with resolution history.

    Counts are never inferred from rows: the plan side counts eligible
    occurrences and the schedule side sums explicit quantity cells (blank is
    unknown). A schedule value alone never creates an occurrence. Resolutions
    are invalidated (marked stale) when the underlying sources change.
    """

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        MATCHED = "matched", "Matched"
        UNKNOWN = "unknown", "Unknown"
        AMBIGUOUS = "ambiguous", "Ambiguous scope"
        RESOLVED = "resolved", "Resolved"
        NO_PLAN = "no_plan", "No plan occurrence"
        NO_SCHEDULE = "no_schedule", "No schedule row"

    class Resolution(models.TextChoices):
        CHANGE_MARK = "change_mark", "Changed a mark"
        ADD_MISSING = "add_missing_occurrence", "Added a missing occurrence"
        REJECT_FALSE = "reject_false_detection", "Rejected a false detection"
        CORRECT_TRANSCRIPTION = "correct_transcription", "Corrected a schedule transcription"
        GOVERNING_SOURCE = "governing_source", "Documented governing source"
        LEFT_OPEN = "left_open", "Left open"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pair = models.ForeignKey(SchedulePair, on_delete=models.CASCADE, related_name="discrepancies")
    mark_key = models.CharField(max_length=120)
    schedule_mark = models.CharField(max_length=120, blank=True, default="")
    plan_count = models.IntegerField(default=0)
    schedule_count = models.IntegerField(null=True, blank=True)
    delta = models.IntegerField(null=True, blank=True)
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.OPEN)
    resolution = models.CharField(max_length=40, choices=Resolution.choices, blank=True, default="")
    resolution_note = models.CharField(max_length=300, blank=True, default="")
    resolution_by = models.CharField(max_length=120, blank=True, default="")
    resolved_at = models.DateTimeField(null=True, blank=True)
    source_fingerprint = models.CharField(max_length=64, blank=True, default="")
    stale = models.BooleanField(default=False)
    stale_reason = models.CharField(max_length=200, blank=True, default="")
    scope_overlap = models.BooleanField(default=False)
    plan_sources = models.JSONField(default=list, blank=True)
    schedule_sources = models.JSONField(default=list, blank=True)
    affected_item_ids = models.JSONField(default=list, blank=True)
    events = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["mark_key", "created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["pair", "mark_key"], name="unique_schedule_discrepancy_mark")
        ]
        indexes = [models.Index(fields=["pair", "status"])]


# ---------------------------------------------------------------------------
# Day 5 (feature-flagged): dimension evidence, calibration and measurements
# ---------------------------------------------------------------------------
class ScaleCalibration(TimeStampedModel):
    """A drawing scale for one sheet revision, plan region or viewport.

    ``mm_per_pt_x``/``mm_per_pt_y`` convert unrotated PDF points to physical
    millimetres. They stay ``None`` until established; a calibration that is
    not ``reliable`` and ``confirmed`` never produces calibrated measurements.
    Generated reference grids are never calibration evidence.
    """

    class Method(models.TextChoices):
        AUTO_PRINTED = "auto_printed", "Automatic from printed dimensions"
        MANUAL_TWO_POINT = "manual_two_point", "Manual two-point"
        PRINTED_SCALE = "printed_scale", "Printed drawing scale"

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        NEEDS_CONFIRMATION = "needs_confirmation", "Needs manual confirmation"
        CONFIRMED = "confirmed", "Confirmed"
        BLOCKED = "blocked", "Blocked (reliability not established)"
        REJECTED = "rejected", "Rejected"
        SUPERSEDED = "superseded", "Superseded"

    class Reliability(models.TextChoices):
        UNKNOWN = "unknown", "Unknown"
        RELIABLE = "reliable", "Reliable"
        WARNING = "warning", "Disagreement above tolerance"
        UNRELIABLE = "unreliable", "Unreliable"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="scale_calibrations")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="scale_calibrations")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    page_number = models.PositiveIntegerField(default=1)
    # Normalised plan region / viewport [x0, y0, x1, y1]; [] = whole sheet.
    region = models.JSONField(default=list, blank=True)
    viewport_label = models.CharField(max_length=120, blank=True, default="")
    method = models.CharField(max_length=30, choices=Method.choices)
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.PROPOSED)
    reliability = models.CharField(max_length=20, choices=Reliability.choices, default=Reliability.UNKNOWN)
    mm_per_pt_x = models.DecimalField(max_digits=18, decimal_places=9, null=True, blank=True)
    mm_per_pt_y = models.DecimalField(max_digits=18, decimal_places=9, null=True, blank=True)
    anisotropic = models.BooleanField(default=False)
    xy_disagreement_pct = models.FloatField(null=True, blank=True)
    tolerance_pct = models.FloatField(default=2.0)
    max_reference_disagreement_pct = models.FloatField(null=True, blank=True)
    printed_scale = models.CharField(max_length=40, blank=True, default="")
    references = models.JSONField(default=list, blank=True)
    rejected_references = models.JSONField(default=list, blank=True)
    check_results = models.JSONField(default=list, blank=True)
    validation = models.JSONField(default=dict, blank=True)
    warnings = models.JSONField(default=list, blank=True)
    confirmed_by = models.CharField(max_length=120, blank=True, default="")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True, default="")
    history = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["sheet", "status"]), models.Index(fields=["project", "status"])]


class DimensionEvidence(TimeStampedModel):
    """One dimensional value with everything needed to verify it on the drawing.

    The printed text, its parsed value and unit, the normalised value, the
    dimension line, extension lines and terminators are kept separately from
    what the value is believed to measure (:class:`DimensionAssociation`).
    ``value_mm`` is ``None`` whenever the value is unknown, never zero.
    Geometry is stored in normalised unrotated page coordinates.
    """

    class SourceKind(models.TextChoices):
        EXPLICIT_PRINTED = "explicit_printed", "Explicit printed dimension"
        SCHEDULE = "schedule", "Schedule dimension"
        MANUAL = "manual", "Manually entered measurement"
        CALIBRATED_GEOMETRIC = "calibrated_geometric", "Calibrated geometric measurement"
        AI_PROPOSED = "ai_proposed", "AI-proposed measurement"
        MISSING = "missing", "Missing measurement"
        CONFLICTING = "conflicting", "Conflicting measurement"
        DERIVED = "derived", "Derived from a confirmed chain"

    class MeasurementKind(models.TextChoices):
        LINEAR = "linear", "Linear dimension"
        DISTANCE = "distance", "Point-to-point distance"
        HORIZONTAL = "horizontal", "Horizontal distance"
        VERTICAL = "vertical", "Vertical distance"
        POLYLINE = "polyline", "Polyline length"
        AREA = "area", "Polygon area"
        PERIMETER = "perimeter", "Perimeter"
        WALL_LENGTH = "wall_length", "Wall length"
        WALL_THICKNESS = "wall_thickness", "Wall thickness"
        OPENING_WIDTH = "opening_width", "Opening width"
        OPENING_HEIGHT = "opening_height", "Opening height"
        HEIGHT = "height", "Height"
        SIZE_PAIR = "size_pair", "Width x height"

    class Direction(models.TextChoices):
        HORIZONTAL = "horizontal", "Horizontal"
        VERTICAL = "vertical", "Vertical"
        ROTATED = "rotated", "Rotated"
        NONE = "", "Not directional"

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        CONFIRMED = "confirmed", "Confirmed"
        REJECTED = "rejected", "Rejected"
        BLOCKED = "blocked", "Blocked (no reliable calibration)"
        CONFLICTING = "conflicting", "Conflicting"
        MISSING = "missing", "Missing"
        DELETED = "deleted", "Deleted"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="dimension_evidence")
    drawing = models.ForeignKey(Drawing, on_delete=models.CASCADE, related_name="dimension_evidence")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="dimension_evidence")
    sheet_revision = models.CharField(max_length=50, blank=True, default="")
    drawing_sha256 = models.CharField(max_length=64, blank=True, default="")
    page_number = models.PositiveIntegerField(default=1)
    region = models.JSONField(default=list, blank=True)
    source_kind = models.CharField(max_length=30, choices=SourceKind.choices)
    measurement_kind = models.CharField(max_length=30, choices=MeasurementKind.choices, default=MeasurementKind.LINEAR)
    role = models.CharField(max_length=40, blank=True, default="")
    direction = models.CharField(max_length=20, choices=Direction.choices, blank=True, default=Direction.NONE)
    angle_deg = models.FloatField(null=True, blank=True)
    original_text = models.CharField(max_length=200, blank=True, default="")
    parsed_value = models.DecimalField(max_digits=18, decimal_places=4, null=True, blank=True)
    original_unit = models.CharField(max_length=10, blank=True, default="")
    unit_source = models.CharField(max_length=30, blank=True, default="")
    value_mm = models.DecimalField(max_digits=18, decimal_places=3, null=True, blank=True)
    secondary_value_mm = models.DecimalField(max_digits=18, decimal_places=3, null=True, blank=True)
    area_mm2 = models.DecimalField(max_digits=24, decimal_places=1, null=True, blank=True)
    text_box = models.JSONField(default=list, blank=True)
    text_polygon = models.JSONField(default=list, blank=True)
    dimension_line = models.JSONField(default=list, blank=True)
    extension_lines = models.JSONField(default=list, blank=True)
    terminators = models.JSONField(default=list, blank=True)
    points = models.JSONField(default=list, blank=True)
    geometric_length_pt = models.FloatField(null=True, blank=True)
    chain_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    chain_index = models.IntegerField(null=True, blank=True)
    span = models.JSONField(default=dict, blank=True)
    calibration = models.ForeignKey(
        ScaleCalibration, null=True, blank=True, on_delete=models.SET_NULL, related_name="measurements"
    )
    extraction_method = models.CharField(max_length=40, blank=True, default="")
    extractor_version = models.CharField(max_length=40, blank=True, default="")
    confidence = models.FloatField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    flags = models.JSONField(default=list, blank=True)
    parse = models.JSONField(default=dict, blank=True)
    derivation = models.JSONField(default=dict, blank=True)
    ai_suggestion = models.JSONField(default=dict, blank=True)
    corrections = models.JSONField(default=list, blank=True)
    stable_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    version = models.PositiveIntegerField(default=1)
    verified_by = models.CharField(max_length=120, blank=True, default="")
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["sheet", "status"]),
            models.Index(fields=["project", "source_kind"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["sheet", "drawing_sha256", "stable_key"],
                condition=~models.Q(stable_key=""),
                name="unique_dimension_stable_key",
            )
        ]


class MeasurementSource(TimeStampedModel):
    """One source offered for a dimensional value; exactly one is active.

    Replacing a source deactivates the previous one but never deletes it, so
    the history of where a value came from stays auditable.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dimension = models.ForeignKey(DimensionEvidence, on_delete=models.CASCADE, related_name="sources")
    kind = models.CharField(max_length=30, choices=DimensionEvidence.SourceKind.choices)
    method = models.CharField(max_length=40, blank=True, default="")
    value_mm = models.DecimalField(max_digits=18, decimal_places=3, null=True, blank=True)
    raw_text = models.CharField(max_length=200, blank=True, default="")
    details = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.CharField(max_length=120, blank=True, default="")
    superseded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["dimension", "is_active"])]


class DimensionAssociation(TimeStampedModel):
    """What a dimension is believed to measure (wall, face, opening, room, grid interval).

    Grid-interval associations are references only: changing a grid label or
    axis never changes the physical value of the dimension.
    """

    class TargetKind(models.TextChoices):
        WALL_RUN = "wall_run", "Wall run"
        WALL_SEGMENT = "wall_segment", "Wall segment"
        WALL_FACE = "wall_face", "Wall face"
        DOOR = "door", "Door"
        WINDOW = "window", "Window"
        OPENING = "opening", "Opening"
        ROOM = "room", "Room"
        GRID_INTERVAL = "grid_interval", "Grid interval"

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        CONFIRMED = "confirmed", "Confirmed"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dimension = models.ForeignKey(DimensionEvidence, on_delete=models.CASCADE, related_name="associations")
    target_kind = models.CharField(max_length=30, choices=TargetKind.choices)
    target_id = models.CharField(max_length=80)
    target_detail = models.JSONField(default=dict, blank=True)
    role = models.CharField(max_length=40, blank=True, default="")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    method = models.CharField(max_length=40, blank=True, default="manual")
    score = models.FloatField(null=True, blank=True)
    created_by = models.CharField(max_length=120, blank=True, default="")
    history = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["dimension", "target_kind", "target_id", "role"],
                name="unique_dimension_association",
            )
        ]
        indexes = [models.Index(fields=["target_kind", "target_id"])]


class MeasurementRevision(models.Model):
    """Append-only version history for a dimension or a calculated measurement.

    Exactly one of ``dimension`` (Day 5 dimension evidence) or ``measurement``
    (Day 5 calculated quantity) is set.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dimension = models.ForeignKey(
        DimensionEvidence, null=True, blank=True, on_delete=models.CASCADE, related_name="revisions"
    )
    measurement = models.ForeignKey(
        "Measurement", null=True, blank=True, on_delete=models.CASCADE, related_name="revisions"
    )
    version = models.PositiveIntegerField()
    action = models.CharField(max_length=40)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    reason = models.CharField(max_length=300, blank=True, default="")
    by = models.CharField(max_length=120, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["dimension_id", "version", "created_at"]
        indexes = [models.Index(fields=["dimension", "version"])]


class ScheduleIssue(TimeStampedModel):
    """A non-count plan/schedule discrepancy found during reconciliation (Stage 4E).

    Count differences stay in :class:`ScheduleDiscrepancy`. Issues cover
    unmatched plan occurrences, conflicting dimensions, duplicate schedule
    definitions, missing specifications and revision conflicts, each with both
    sources side by side and an append-only decision history.
    """

    class Kind(models.TextChoices):
        UNMATCHED_PLAN_ENTITY = "unmatched_plan_entity", "Plan occurrence without a mark"
        MISSING_SCHEDULE_REFERENCE = "missing_schedule_reference", "Plan mark missing from schedule"
        CONFLICTING_DIMENSION = "conflicting_dimension", "Conflicting dimensions"
        DUPLICATE_DEFINITION = "duplicate_definition", "Duplicate schedule definition"
        MISSING_SPECIFICATION = "missing_specification", "Missing specification"
        REVISION_CONFLICT = "revision_conflict", "Revision conflict"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        RESOLVED = "resolved", "Resolved"
        DISMISSED = "dismissed", "Dismissed with note"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pair = models.ForeignKey(SchedulePair, on_delete=models.CASCADE, related_name="issues")
    kind = models.CharField(max_length=40, choices=Kind.choices)
    subject_key = models.CharField(max_length=160)
    mark_key = models.CharField(max_length=120, blank=True, default="")
    severity = models.CharField(max_length=20, default="blocking")
    message = models.CharField(max_length=400, blank=True, default="")
    plan_side = models.JSONField(default=dict, blank=True)
    schedule_side = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    resolution = models.CharField(max_length=40, blank=True, default="")
    resolution_note = models.CharField(max_length=300, blank=True, default="")
    resolution_by = models.CharField(max_length=120, blank=True, default="")
    resolved_at = models.DateTimeField(null=True, blank=True)
    fingerprint = models.CharField(max_length=64, blank=True, default="")
    stale = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    events = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["kind", "mark_key", "subject_key", "created_at"]
        constraints = [
            models.UniqueConstraint(fields=["pair", "kind", "subject_key"], name="unique_schedule_issue_subject")
        ]
        indexes = [models.Index(fields=["pair", "status"])]


# ---------------------------------------------------------------------------
# Day 5: deterministic measurement engine (typed quantities, deductions,
# dependencies, profiles, revisions and issued snapshots)
# ---------------------------------------------------------------------------
class MeasurementProfile(TimeStampedModel):
    """Project-defined measurement rules (overrides on the neutral defaults).

    ``standard`` names the rule provider. Only ``project`` is available; the
    ``besmm4`` provider is an extension point and refuses to supply rules.
    No profile is described as compliant with any published standard.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="measurement_profiles")
    name = models.CharField(max_length=120)
    standard = models.CharField(max_length=20, default="project")
    version = models.PositiveIntegerField(default=1)
    rules = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    notes = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["project", "name"], name="unique_measurement_profile_name")
        ]


class RoomBoundary(TimeStampedModel):
    """A verified *internal* room boundary in metres (not a centreline preview).

    ``outer`` and ``holes`` hold ``[x_m, y_m]`` string pairs. Sources:
    ``manual_dimensions`` (confirmed internal dimensions), ``manual_polygon``
    (user-corrected outline) or ``derived_faces`` (centreline polygon offset
    by confirmed half-thicknesses under a confirmed calibration).
    """

    class Source(models.TextChoices):
        MANUAL_DIMENSIONS = "manual_dimensions", "Confirmed internal dimensions"
        MANUAL_POLYGON = "manual_polygon", "Manually corrected boundary"
        DERIVED_FACES = "derived_faces", "Derived from confirmed wall faces"

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        CONFIRMED = "confirmed", "Confirmed"
        SUPERSEDED = "superseded", "Superseded"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="room_boundaries")
    sheet = models.ForeignKey(Sheet, null=True, blank=True, on_delete=models.SET_NULL, related_name="room_boundaries")
    room_key = models.CharField(max_length=80, blank=True, default="")
    name = models.CharField(max_length=200, blank=True, default="")
    floor = models.CharField(max_length=100, blank=True, default="")
    source = models.CharField(max_length=30, choices=Source.choices)
    outer = models.JSONField(default=list, blank=True)
    holes = models.JSONField(default=list, blank=True)
    zones = models.JSONField(default=list, blank=True)
    ceiling_confirmed = models.BooleanField(default=False)
    ceiling_height_m = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    evidence = models.JSONField(default=dict, blank=True)
    confirmed_by = models.CharField(max_length=120, blank=True, default="")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    version = models.PositiveIntegerField(default=1)
    history = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["project", "status"])]


class WallJunction(TimeStampedModel):
    """A detected wall junction; length adjustments apply only once confirmed."""

    class Kind(models.TextChoices):
        L_CORNER = "l_corner", "L corner"
        T_JUNCTION = "t_junction", "T junction"
        X_CROSSING = "x_crossing", "X crossing"
        COLLINEAR = "collinear", "Collinear continuation"

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        CONFIRMED = "confirmed", "Confirmed"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="wall_junctions")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="wall_junctions")
    key = models.CharField(max_length=40)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    point_pt = models.JSONField(default=list, blank=True)
    members = models.JSONField(default=list, blank=True)
    through_wall_id = models.CharField(max_length=40, blank=True, default="")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    confirmed_by = models.CharField(max_length=120, blank=True, default="")
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["sheet", "key"], name="unique_wall_junction_key")]


class Measurement(TimeStampedModel):
    """One calculated construction quantity with its full calculation record.

    ``gross``, ``deductions``, ``additions`` and ``net`` are unrounded Decimal
    values in ``unit``; ``rounded_net`` applies the rounding policy once.
    ``net`` is ``None`` whenever a required input is missing (pending
    measurement); it is never fabricated or zeroed. ``scope_key`` prevents
    the same wall face / room / work item being measured twice.
    """

    class QuantityType(models.TextChoices):
        COUNT = "count", "Count"
        LENGTH = "length", "Length"
        AREA = "area", "Area"
        VOLUME = "volume", "Volume"

    class Status(models.TextChoices):
        AUTOMATIC = "automatically_extracted", "Automatically extracted"
        PENDING_MEASUREMENT = "pending_measurement", "Pending measurement"
        PENDING_VERIFICATION = "pending_verification", "Pending verification"
        VERIFIED = "verified", "Verified"
        MANUALLY_ADJUSTED = "manually_adjusted", "Manually adjusted"
        CONFLICTING = "conflicting_evidence", "Conflicting evidence"
        EXCLUDED = "excluded", "Excluded"
        SUPERSEDED = "superseded", "Superseded"

    class Origin(models.TextChoices):
        GENERATED = "generated", "Generated from confirmed geometry"
        MANUAL = "manual", "Manual / user-defined"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="measurements")
    profile = models.ForeignKey(
        MeasurementProfile, null=True, blank=True, on_delete=models.SET_NULL, related_name="measurements"
    )
    work_item = models.CharField(max_length=60)
    kind = models.CharField(max_length=40)
    label = models.CharField(max_length=200, blank=True, default="")
    description = models.CharField(max_length=500, blank=True, default="")
    quantity_type = models.CharField(max_length=10, choices=QuantityType.choices)
    unit = models.CharField(max_length=10)
    formula_id = models.CharField(max_length=60)
    formula_version = models.PositiveIntegerField(default=1)
    expression = models.JSONField(default=dict, blank=True)
    basis = models.CharField(max_length=30, blank=True, default="")
    face = models.CharField(max_length=4, blank=True, default="")
    wall_run = models.ForeignKey(
        WallRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="measurements"
    )
    room_boundary = models.ForeignKey(
        RoomBoundary, null=True, blank=True, on_delete=models.SET_NULL, related_name="measurements"
    )
    sheet = models.ForeignKey(Sheet, null=True, blank=True, on_delete=models.SET_NULL, related_name="measurements")
    scope_key = models.CharField(max_length=200, blank=True, default="")
    spec = models.JSONField(default=dict, blank=True)
    gross = models.DecimalField(max_digits=24, decimal_places=9, null=True, blank=True)
    deductions = models.DecimalField(max_digits=24, decimal_places=9, default=Decimal("0"))
    additions = models.DecimalField(max_digits=24, decimal_places=9, default=Decimal("0"))
    net = models.DecimalField(max_digits=24, decimal_places=9, null=True, blank=True)
    projected_net = models.DecimalField(max_digits=24, decimal_places=9, null=True, blank=True)
    rounded_net = models.DecimalField(max_digits=18, decimal_places=3, null=True, blank=True)
    rounding = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.PENDING_MEASUREMENT)
    missing_inputs = models.JSONField(default=list, blank=True)
    issues = models.JSONField(default=list, blank=True)
    explanation = models.TextField(blank=True, default="")
    trace = models.JSONField(default=dict, blank=True)
    version = models.PositiveIntegerField(default=1)
    verified_by = models.CharField(max_length=120, blank=True, default="")
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_net = models.DecimalField(max_digits=24, decimal_places=9, null=True, blank=True)
    boq_item = models.ForeignKey(
        BOQItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="measurements"
    )
    include_in_boq = models.BooleanField(default=True)
    origin = models.CharField(max_length=12, choices=Origin.choices, default=Origin.GENERATED)
    manual_reason = models.CharField(max_length=300, blank=True, default="")
    superseded_reason = models.CharField(max_length=200, blank=True, default="")
    calculated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["project", "work_item"]),
            models.Index(fields=["project", "status"]),
            models.Index(fields=["wall_run"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "scope_key"],
                condition=~models.Q(scope_key="") & ~models.Q(status="superseded"),
                name="unique_active_measurement_scope",
            )
        ]

    @property
    def reference(self) -> str:
        return self.label.strip() or str(self.id)[:8]


class MeasurementInput(TimeStampedModel):
    """A named operand with its unit, value (or ``None``) and documented source."""

    class SourceKind(models.TextChoices):
        WALL_RUN = "wall_run", "Confirmed wall run field"
        DIMENSION = "dimension", "Confirmed dimension evidence"
        OPENING = "opening", "Opening occurrence attribute"
        SCHEDULE = "schedule", "Schedule record"
        ROOM_BOUNDARY = "room_boundary", "Verified room boundary"
        MANUAL = "manual", "Documented manual input"
        MEASUREMENT = "measurement", "Another measurement"
        JUNCTION = "junction", "Confirmed junction adjustment"
        DERIVED = "derived", "Derived"

    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        MISSING = "missing", "Missing"
        CONFLICTING = "conflicting", "Conflicting"
        MANUAL = "manual", "Manual"
        DERIVED = "derived", "Derived"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    measurement = models.ForeignKey(Measurement, on_delete=models.CASCADE, related_name="inputs")
    name = models.CharField(max_length=60)
    label = models.CharField(max_length=200, blank=True, default="")
    quantity_type = models.CharField(max_length=10)
    unit = models.CharField(max_length=10)
    value = models.DecimalField(max_digits=24, decimal_places=9, null=True, blank=True)
    source_kind = models.CharField(max_length=20, choices=SourceKind.choices)
    source_ref = models.JSONField(default=dict, blank=True)
    evidence_ids = models.JSONField(default=list, blank=True)
    sheet = models.ForeignKey(Sheet, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONFIRMED)
    note = models.CharField(max_length=300, blank=True, default="")
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "created_at"]
        constraints = [models.UniqueConstraint(fields=["measurement", "name"], name="unique_measurement_input_name")]


class MeasurementDependency(models.Model):
    """``measurement`` depends on another measurement or on a source object."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    measurement = models.ForeignKey(Measurement, on_delete=models.CASCADE, related_name="dependencies")
    depends_on = models.ForeignKey(
        Measurement, null=True, blank=True, on_delete=models.CASCADE, related_name="dependents"
    )
    source_kind = models.CharField(max_length=30)
    source_id = models.CharField(max_length=80)
    role = models.CharField(max_length=40, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["measurement", "source_kind", "source_id", "role"], name="unique_measurement_dependency"
            )
        ]
        indexes = [models.Index(fields=["source_kind", "source_id"])]


class MeasurementAdjustment(TimeStampedModel):
    """A deduction, addition or manual adjustment applied to one measurement.

    Only ``approved`` adjustments change ``Measurement.net``; proposed ones
    are shown in ``projected_net`` for preview. ``scope_key`` is unique per
    measurement, so one physical opening is deducted once per measurement
    scope while still able to affect other measurements (other faces/work
    items) without becoming another occurrence.
    """

    class Kind(models.TextChoices):
        DEDUCTION = "deduction", "Deduction"
        ADDITION = "addition", "Addition"
        MANUAL = "manual", "Manual adjustment"

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        EXCLUDED = "excluded", "Excluded"
        STALE = "stale", "Stale (source changed)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    measurement = models.ForeignKey(Measurement, on_delete=models.CASCADE, related_name="adjustments")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    rule = models.CharField(max_length=40, blank=True, default="")
    label = models.CharField(max_length=200, blank=True, default="")
    opening_host = models.ForeignKey(
        OpeningHost, null=True, blank=True, on_delete=models.SET_NULL, related_name="measurement_adjustments"
    )
    occurrence_id = models.UUIDField(null=True, blank=True, db_index=True)
    wall_run = models.ForeignKey(
        WallRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="measurement_adjustments"
    )
    face = models.CharField(max_length=4, blank=True, default="")
    unit = models.CharField(max_length=10, default="m2")
    width = models.DecimalField(max_digits=18, decimal_places=9, null=True, blank=True)
    height = models.DecimalField(max_digits=18, decimal_places=9, null=True, blank=True)
    depth = models.DecimalField(max_digits=18, decimal_places=9, null=True, blank=True)
    multiplier = models.PositiveIntegerField(default=1)
    quantity = models.DecimalField(max_digits=24, decimal_places=9, null=True, blank=True)
    dims_source = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PROPOSED)
    scope_key = models.CharField(max_length=200, blank=True, default="")
    evidence_version = models.CharField(max_length=64, blank=True, default="")
    stale_reason = models.CharField(max_length=200, blank=True, default="")
    approved_by = models.CharField(max_length=120, blank=True, default="")
    approved_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=300, blank=True, default="")
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["measurement", "scope_key"],
                condition=~models.Q(scope_key=""),
                name="unique_adjustment_scope_per_measurement",
            )
        ]


class DeductionManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(kind=MeasurementAdjustment.Kind.DEDUCTION)


class Deduction(MeasurementAdjustment):
    """Proxy: only deduction adjustments."""

    objects = DeductionManager()

    class Meta:
        proxy = True


class DeductionApproval(models.Model):
    """Append-only decision log for an adjustment (approve, reject, undo, invalidate...)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    adjustment = models.ForeignKey(MeasurementAdjustment, on_delete=models.CASCADE, related_name="approvals")
    action = models.CharField(max_length=20)
    by = models.CharField(max_length=120, blank=True, default="")
    reason = models.CharField(max_length=300, blank=True, default="")
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    evidence_version = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class MeasurementSnapshot(models.Model):
    """An issued, immutable copy of a measurement (survives later edits)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="measurement_snapshots")
    measurement = models.ForeignKey(
        Measurement, null=True, blank=True, on_delete=models.SET_NULL, related_name="snapshots"
    )
    measurement_key = models.CharField(max_length=40)
    version = models.PositiveIntegerField()
    label = models.CharField(max_length=200, blank=True, default="")
    issue_ref = models.CharField(max_length=60, blank=True, default="")
    payload = models.JSONField(default=dict, blank=True)
    issued_by = models.CharField(max_length=120, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["project", "issue_ref"])]
