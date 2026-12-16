"""Ground-truth annotation and benchmark data model.

Annotations are deliberately separate from takeoff markers (``core.Entity``).
A benchmark annotation is a reference object used to score a detector; it is
never a bill quantity and never linked to a BOQ row.

Geometry is stored in normalised, unrotated page coordinates (0-1), matching
the rest of Grandee:

* bounding boxes are ``[x0, y0, x1, y1]``;
* opening segments are ``[[x0, y0], [x1, y1]]``.

Independent ground-truth versions are separate :class:`AnnotationSet` rows for
the same drawing. An AI-generated set can never be ground truth: the model and
service enforce that rule, and the export marks AI objects as such.
"""
from __future__ import annotations

import uuid

from django.db import models

from core.models import Drawing, Sheet


class AnnotationSet(models.Model):
    """One independently versioned annotation pass over a drawing."""

    class Origin(models.TextChoices):
        HUMAN = "human", "Human reviewer"
        IMPORTED = "imported", "Imported reference"
        AI = "ai", "AI generated"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        FROZEN = "frozen", "Frozen"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    drawing = models.ForeignKey(
        Drawing, on_delete=models.CASCADE, related_name="annotation_sets"
    )
    version_label = models.CharField(max_length=60)
    reviewer = models.CharField(max_length=120, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    origin = models.CharField(max_length=20, choices=Origin.choices, default=Origin.HUMAN)
    # vector | raster | hybrid | "" (unknown); used for benchmark grouping.
    document_format = models.CharField(max_length=20, blank=True, default="")
    is_ground_truth = models.BooleanField(
        default=False,
        help_text="True only for reviewed human or imported reference annotations; never for AI output.",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["drawing_id", "-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["drawing", "version_label"], name="unique_annotation_set_version"
            )
        ]

    def save(self, *args, **kwargs):
        # AI-generated annotations are never ground truth, whatever a caller asks.
        if self.origin == self.Origin.AI:
            self.is_ground_truth = False
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.drawing_id} · {self.version_label}"


class AnnotationPage(models.Model):
    """Review state of one sheet inside an annotation set."""

    class Status(models.TextChoices):
        UNANNOTATED = "unannotated", "Unannotated"
        IN_PROGRESS = "in_progress", "In progress"
        FULLY_ANNOTATED = "fully_annotated", "Fully annotated"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    annotation_set = models.ForeignKey(
        AnnotationSet, on_delete=models.CASCADE, related_name="pages"
    )
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="annotation_pages")
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.UNANNOTATED
    )
    notes = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["annotation_set", "sheet"], name="unique_annotation_page"
            )
        ]


class AnnotationObject(models.Model):
    """One reference door or window (or other supported object) on a sheet."""

    class Category(models.TextChoices):
        DOOR = "door", "Door"
        WINDOW = "window", "Window"

    class Geometry(models.TextChoices):
        BBOX = "bbox", "Bounding box"
        SEGMENT = "segment", "Opening segment"

    class Source(models.TextChoices):
        MANUAL = "manual", "Human reviewer"
        IMPORTED = "imported", "Imported reference"
        AI = "ai", "AI generated"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    annotation_set = models.ForeignKey(
        AnnotationSet, on_delete=models.CASCADE, related_name="annotation_objects"
    )
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="annotation_objects")
    category = models.CharField(max_length=20, choices=Category.choices)
    geometry_type = models.CharField(
        max_length=20, choices=Geometry.choices, default=Geometry.BBOX
    )
    bbox = models.JSONField(default=list, blank=True)  # [x0, y0, x1, y1], normalised
    segment = models.JSONField(default=list, blank=True)  # [[x0, y0], [x1, y1]], normalised
    tag = models.CharField(max_length=60, blank=True, default="")
    classification_confirmed = models.BooleanField(default=False)
    ambiguous = models.BooleanField(default=False)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.MANUAL)
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["annotation_set", "sheet"]),
            models.Index(fields=["sheet", "category"]),
        ]


class AnnotationRegion(models.Model):
    """An eligible or excluded rectangular region on a sheet."""

    class Kind(models.TextChoices):
        ELIGIBLE = "eligible", "Eligible detection region"
        EXCLUDED = "excluded", "Excluded"
        LEGEND = "legend", "Legend or key"
        SCHEDULE = "schedule", "Schedule or table"
        IRRELEVANT = "irrelevant", "Irrelevant region"

    class Source(models.TextChoices):
        MANUAL = "manual", "Human reviewer"
        IMPORTED = "imported", "Imported reference"
        AI = "ai", "AI generated"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    annotation_set = models.ForeignKey(
        AnnotationSet, on_delete=models.CASCADE, related_name="regions"
    )
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="annotation_regions")
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.EXCLUDED)
    bbox = models.JSONField(default=list)  # [x0, y0, x1, y1], normalised
    label = models.CharField(max_length=120, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.MANUAL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["annotation_set", "sheet"])]


class DetectionRun(models.Model):
    """One detector execution on one sheet, kept for visual debugging."""

    class Status(models.TextChoices):
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        UNAVAILABLE = "unavailable", "Unavailable"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="detection_runs")
    detector_key = models.CharField(max_length=40)
    detector_name = models.CharField(max_length=120, blank=True, default="")
    algorithm_version = models.CharField(max_length=40, blank=True, default="")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.COMPLETED)
    config = models.JSONField(default=dict, blank=True)
    region_inputs = models.JSONField(default=list, blank=True)
    candidates = models.JSONField(default=list, blank=True)
    diagnostics = models.JSONField(default=dict, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    duration_s = models.FloatField(default=0)
    error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["sheet", "created_at"])]
