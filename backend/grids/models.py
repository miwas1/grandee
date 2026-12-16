"""Grid data model: systems, axes, labels, intersections, bays and revisions.

Coordinates follow the rest of Grandee: fractions of the *unrotated* PDF page
box (origin bottom-left), independent of zoom, rotation and screen size.

* ``GridAxis.confidence`` is the detector's **heuristic score** (see
  ``grids.detection.scoring``). It ranks candidates; it is not a probability.
* Intersections and bays are *derived* from axes and recomputed by the server
  after every change. Their IDs are stable because each is keyed by the axes
  that define it.
* ``GridRevision`` holds before/after snapshots for undo/redo of grid edits,
  one stack per sheet.
* ``GridDetectionRun`` keeps the configuration and full diagnostics of every
  detection, so the debugging overlay can be replayed later.

Day 2 additions
---------------
* A system or axis with ``source = generated`` is a Grandee *reference grid*
  (labels ``REF-A``, ``REF-1`` ...). It is never an original engineering grid,
  and its spacing is never evidence of a physical measurement.
* ``GridCoverage`` classifies each plan region (complete / partial / unusable /
  no existing grid); the surveyor may override the classification.
* ``GridReference`` stores one structured entity-to-grid relationship per
  (entity, grid system). Display strings are generated from it, never stored
  as identifiers. ``GridReferenceHistory`` keeps every superseded reference,
  ``GridVersion`` numbers every grid change, and ``ReferenceIssue`` freezes
  issued references.
"""
from __future__ import annotations

import uuid

from django.db import models

from core.models import Sheet


class GridDetectionRun(models.Model):
    class Status(models.TextChoices):
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="grid_runs")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.COMPLETED)
    mode = models.CharField(max_length=20, blank=True, default="")  # vector | raster | hybrid
    engine_version = models.CharField(max_length=20, default="")
    config = models.JSONField(default=dict, blank=True)
    summary = models.JSONField(default=dict, blank=True)
    diagnostics = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    duration_s = models.FloatField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["sheet", "created_at"])]


class GridSystem(models.Model):
    """One coherent grid (e.g. one floor plan's A–F x 1–5) within a sheet region."""

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        CONFIRMED = "confirmed", "Confirmed"
        REJECTED = "rejected", "Rejected"

    class Source(models.TextChoices):
        DETECTED = "detected", "Detected"
        MANUAL = "manual", "Manual"
        GENERATED = "generated", "Generated reference grid"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="grid_systems")
    run = models.ForeignKey(
        GridDetectionRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="systems"
    )
    name = models.CharField(max_length=100, blank=True, default="")
    region = models.JSONField(default=list, blank=True)  # [x0, y0, x1, y1] normalised
    family_angles = models.JSONField(default=list, blank=True)  # degrees, unrotated page
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.DETECTED)
    user_modified = models.BooleanField(default=False)
    missing_corners = models.PositiveIntegerField(default=0)
    duplicate_labels = models.JSONField(default=list, blank=True)
    # Generated reference grids only: the settings used and what was found.
    settings = models.JSONField(default=dict, blank=True)
    generation_report = models.JSONField(default=dict, blank=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "created_at"]

    @property
    def is_generated(self) -> bool:
        return self.source == self.Source.GENERATED


class GridAxis(models.Model):
    class Verification(models.TextChoices):
        UNVERIFIED = "unverified", "Unverified"
        CONFIRMED = "confirmed", "Confirmed"
        REJECTED = "rejected", "Rejected"

    class Source(models.TextChoices):
        DETECTED = "detected", "Detected"  # found on the drawing by the detector
        MANUAL = "manual", "Manual"  # drawn by the surveyor
        GENERATED = "generated", "Generated reference axis"  # REF-x, not on the drawing

    class Method(models.TextChoices):
        VECTOR = "vector", "Native PDF geometry"
        RASTER = "raster", "Raster image analysis"
        HYBRID = "hybrid", "Vector and raster"
        MANUAL = "manual", "Drawn by user"
        GENERATED = "generated", "Generated by Grandee"

    class Basis(models.TextChoices):
        """Why a generated reference axis sits where it does (priority order)."""

        NONE = "", "Not generated"
        EXISTING_AXIS = "existing_axis", "Confirmed original grid axis"
        WALL_ALIGNMENT = "wall_alignment", "Dominant wall alignment"
        REPEATED_ALIGNMENT = "repeated_alignment", "Repeated building alignment"
        BOUNDARY = "boundary", "Building boundary"
        UNIFORM = "uniform", "Uniform spacing (fallback)"
        USER = "user", "Placed by user"

    class DetectionStatus(models.TextChoices):
        ACCEPTED = "accepted", "Accepted by score"
        UNCERTAIN = "uncertain", "Needs review"
        MANUAL = "manual", "Manual"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    system = models.ForeignKey(GridSystem, on_delete=models.CASCADE, related_name="axes")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="grid_axes")
    original_label = models.CharField(max_length=40, blank=True, default="")
    normalised_label = models.CharField(max_length=40, blank=True, default="")
    label_source = models.CharField(max_length=20, blank=True, default="")  # pdf_text | ocr | user | none
    angle_deg = models.FloatField(default=0)  # direction on the unrotated page, [0, 180)
    family = models.PositiveSmallIntegerField(default=0)  # direction family within the system
    x0 = models.FloatField()
    y0 = models.FloatField()
    x1 = models.FloatField()
    y1 = models.FloatField()
    region = models.JSONField(default=list, blank=True)  # bbox incl. labels, normalised
    supporting_geometry = models.JSONField(default=dict, blank=True)
    detection_method = models.CharField(max_length=20, choices=Method.choices, default=Method.MANUAL)
    detection_status = models.CharField(
        max_length=20, choices=DetectionStatus.choices, default=DetectionStatus.MANUAL
    )
    confidence = models.FloatField(
        null=True, blank=True, help_text="Heuristic detection score. Not a calibrated probability."
    )
    score_components = models.JSONField(default=dict, blank=True)
    reasons = models.JSONField(default=list, blank=True)
    verification = models.CharField(
        max_length=20, choices=Verification.choices, default=Verification.UNVERIFIED
    )
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.MANUAL)
    user_modified = models.BooleanField(default=False)
    locked = models.BooleanField(default=False)
    ambiguous = models.BooleanField(default=False)
    basis = models.CharField(max_length=30, choices=Basis.choices, blank=True, default="")
    # A generated axis that mirrors a confirmed original axis follows it.
    derived_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="derived_axes"
    )
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["system_id", "family", "sort_order", "created_at"]
        indexes = [models.Index(fields=["sheet", "verification"])]

    @property
    def display_label(self) -> str:
        return self.normalised_label or self.original_label or "?"

    @property
    def is_generated(self) -> bool:
        return self.source == self.Source.GENERATED


class GridLabel(models.Model):
    """A label found on the drawing (bubble text, box text or free text)."""

    class End(models.TextChoices):
        START = "start", "Start"
        END = "end", "End"
        NONE = "none", "Not at an end"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="grid_labels")
    axis = models.ForeignKey(
        GridAxis, null=True, blank=True, on_delete=models.SET_NULL, related_name="labels"
    )
    run = models.ForeignKey(
        GridDetectionRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="labels"
    )
    end = models.CharField(max_length=10, choices=End.choices, default=End.NONE)
    original_text = models.CharField(max_length=60, blank=True, default="")
    normalised_text = models.CharField(max_length=40, blank=True, default="")
    x = models.FloatField()
    y = models.FloatField()
    size_pt = models.FloatField(default=0)
    enclosure = models.CharField(max_length=20, default="none")  # circle | rectangle | hexagon | none
    text_source = models.CharField(max_length=20, default="none")  # pdf_text | pdf_glyphs | ocr | none
    confidence = models.FloatField(null=True, blank=True, help_text="OCR engine confidence, if any.")
    unread = models.BooleanField(default=False)
    needs_review = models.BooleanField(default=False)
    notes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class GridIntersection(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    system = models.ForeignKey(GridSystem, on_delete=models.CASCADE, related_name="intersections")
    axis_a = models.ForeignKey(GridAxis, on_delete=models.CASCADE, related_name="+")
    axis_b = models.ForeignKey(GridAxis, on_delete=models.CASCADE, related_name="+")
    x = models.FloatField()
    y = models.FloatField()
    label = models.CharField(max_length=90, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["axis_a", "axis_b"], name="unique_grid_intersection")
        ]


class GridBay(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    system = models.ForeignKey(GridSystem, on_delete=models.CASCADE, related_name="bays")
    a_start = models.ForeignKey(GridAxis, on_delete=models.CASCADE, related_name="+")
    a_end = models.ForeignKey(GridAxis, on_delete=models.CASCADE, related_name="+")
    b_start = models.ForeignKey(GridAxis, on_delete=models.CASCADE, related_name="+")
    b_end = models.ForeignKey(GridAxis, on_delete=models.CASCADE, related_name="+")
    polygon = models.JSONField(default=list)  # [[x, y], ...] normalised
    label = models.CharField(max_length=180, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["a_start", "a_end", "b_start", "b_end"], name="unique_grid_bay"
            )
        ]


class GridRevision(models.Model):
    """Undoable grid edit: a list of {kind, id, before, after} snapshots."""

    id = models.BigAutoField(primary_key=True)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="grid_revisions")
    action = models.CharField(max_length=60)
    changes = models.JSONField(default=list)
    undone = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["sheet", "undone"])]


# ---------------------------------------------------------------------------
# Day 2: coverage, references, versions and issues
# ---------------------------------------------------------------------------
class SheetPlanProfile(models.Model):
    """Plan regions and dominant orientation found in a sheet's line work."""

    sheet = models.OneToOneField(Sheet, on_delete=models.CASCADE, related_name="plan_profile")
    mode = models.CharField(max_length=20, blank=True, default="")
    orientation_deg = models.FloatField(default=0)
    regions = models.JSONField(default=list, blank=True)  # [{box: [x0,y0,x1,y1] normalised, ...}]
    notes = models.JSONField(default=list, blank=True)
    extracted_at = models.DateTimeField(auto_now=True)


class GridCoverage(models.Model):
    class Classification(models.TextChoices):
        COMPLETE = "complete", "Complete existing grid"
        PARTIAL = "partial", "Partial existing grid"
        UNUSABLE = "unusable", "Unusable existing grid"
        NONE = "none", "No existing grid"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="grid_coverage")
    region_index = models.PositiveIntegerField(default=0)
    region = models.JSONField(default=list)  # [x0, y0, x1, y1] normalised
    system_ids = models.JSONField(default=list, blank=True)  # original systems in the region
    classification = models.CharField(max_length=20, choices=Classification.choices)
    metrics = models.JSONField(default=dict, blank=True)
    reasons = models.JSONField(default=list, blank=True)
    override = models.CharField(max_length=20, choices=Classification.choices, blank=True, default="")
    override_reason = models.CharField(max_length=300, blank=True, default="")
    assessed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sheet_id", "region_index"]

    @property
    def effective(self) -> str:
        return self.override or self.classification


class GridVersion(models.Model):
    """One numbered state of a sheet's grids, written after every grid change."""

    id = models.BigAutoField(primary_key=True)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="grid_versions")
    number = models.PositiveIntegerField()
    action = models.CharField(max_length=200)
    user_change = models.BooleanField(default=True)
    summary = models.JSONField(default=dict, blank=True)
    snapshot = models.JSONField(default=list, blank=True)  # compact axis list
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        constraints = [models.UniqueConstraint(fields=["sheet", "number"], name="unique_grid_version")]


class GridReference(models.Model):
    """Structured relationship between one entity and one grid system.

    Axis foreign keys describe the enclosing range in each direction family;
    ``detail`` keeps per-vertex positions, bays and distances (paper points,
    for review only, never quantities).
    """

    class Status(models.TextChoices):
        CURRENT = "current", "Current"
        REVIEW = "review", "Needs review"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entity = models.ForeignKey("core.Entity", on_delete=models.CASCADE, related_name="grid_references")
    system = models.ForeignKey(GridSystem, on_delete=models.CASCADE, related_name="references")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="grid_references")
    is_primary = models.BooleanField(default=False)
    geometry_kind = models.CharField(max_length=20)  # point | linear | polygon
    relation = models.CharField(max_length=30)
    a_start = models.ForeignKey(GridAxis, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    a_end = models.ForeignKey(GridAxis, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    b_start = models.ForeignKey(GridAxis, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    b_end = models.ForeignKey(GridAxis, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    aligned_axis = models.ForeignKey(GridAxis, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    detail = models.JSONField(default=dict, blank=True)
    signature = models.CharField(max_length=64)
    accepted_signature = models.CharField(max_length=64, blank=True, default="")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CURRENT)
    review_reason = models.CharField(max_length=300, blank=True, default="")
    grid_version = models.PositiveIntegerField(default=0)
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_primary", "system__sort_order"]
        constraints = [models.UniqueConstraint(fields=["entity", "system"], name="unique_entity_grid_reference")]
        indexes = [models.Index(fields=["sheet", "status"])]


class GridReferenceHistory(models.Model):
    """A superseded reference, kept with the display text it had."""

    id = models.BigAutoField(primary_key=True)
    entity_id = models.UUIDField()  # no FK: history outlives deleted occurrences
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="grid_reference_history")
    system_id = models.UUIDField(null=True, blank=True)
    system_source = models.CharField(max_length=20, blank=True, default="")
    grid_version = models.PositiveIntegerField(default=0)
    was_primary = models.BooleanField(default=False)
    display = models.CharField(max_length=300)
    data = models.JSONField(default=dict, blank=True)
    reason = models.CharField(max_length=300, blank=True, default="")
    superseded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-superseded_at", "-id"]
        indexes = [models.Index(fields=["entity_id"])]


class ReferenceIssue(models.Model):
    """An issued set of references. Issued rows are never edited."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey("core.Project", on_delete=models.CASCADE, related_name="reference_issues")
    number = models.PositiveIntegerField()
    title = models.CharField(max_length=200, blank=True, default="")
    note = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        constraints = [models.UniqueConstraint(fields=["project", "number"], name="unique_reference_issue")]


class IssuedReference(models.Model):
    id = models.BigAutoField(primary_key=True)
    issue = models.ForeignKey(ReferenceIssue, on_delete=models.CASCADE, related_name="rows")
    entity_id = models.UUIDField()
    entity_label = models.CharField(max_length=100, blank=True, default="")
    type_code = models.CharField(max_length=20, blank=True, default="")
    item_code = models.CharField(max_length=30, blank=True, default="")
    item_description = models.CharField(max_length=500, blank=True, default="")
    drawing_title = models.CharField(max_length=200, blank=True, default="")
    sheet_number = models.CharField(max_length=50, blank=True, default="")
    revision = models.CharField(max_length=50, blank=True, default="")
    floor = models.CharField(max_length=100, blank=True, default="")
    grid_reference = models.CharField(max_length=300, blank=True, default="")
    full_reference = models.CharField(max_length=500, blank=True, default="")
    reference_source = models.CharField(max_length=30, blank=True, default="")
    status = models.CharField(max_length=20, blank=True, default="")
    grid_version = models.PositiveIntegerField(default=0)
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["id"]
