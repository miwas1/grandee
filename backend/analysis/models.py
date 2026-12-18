"""Analysis runs: detected occurrences proposed as reviewable changes.

See ``docs/day-3-integration.md``. The analysis app depends on ``core``;
``core`` refers to :class:`AnalysisRun` only by the string
``"analysis.AnalysisRun"`` and never imports this module.

Coordinates (``bbox``) are normalised ``[x0, y0, x1, y1]`` against the
unrotated page, like every other geometry in Grandee.
"""
from __future__ import annotations

import uuid

from django.db import models

from core.models import Entity, Project, Sheet


class AnalysisRun(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        AWAITING_REVIEW = "awaiting_review", "Awaiting review"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"
        PARTIAL = "partial", "Partial"

    TERMINAL = (
        Status.AWAITING_REVIEW,
        Status.COMPLETED,
        Status.FAILED,
        Status.CANCELLED,
        Status.PARTIAL,
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="analysis_runs")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    # sheet_ids, regions, categories, detectors, min_score, ai_assisted,
    # auto_apply, generate_boq.
    config = models.JSONField(default=dict, blank=True)
    # sheets_total, sheets_done, current_sheet_id and per-sheet
    # {status, candidates, duration_s, error, regions}.
    progress = models.JSONField(default=dict, blank=True)
    # Counts by change kind and category, ``ai`` and timings.
    summary = models.JSONField(default=dict, blank=True)
    previous_run = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="next_runs"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["project", "created_at"])]

    def __str__(self) -> str:
        return f"Analysis {self.id} ({self.status})"


class AnalysisRegion(models.Model):
    """A plan region analysed by a run; coverage review works on these."""

    class Source(models.TextChoices):
        DETECTED = "detected", "Detected"
        USER = "user", "User"
        MANIFEST = "manifest", "Manifest"

    class Status(models.TextChoices):
        UNREVIEWED = "unreviewed", "Unreviewed"
        REVIEWED = "reviewed", "Reviewed"
        NO_ENTITIES = "no_entities", "No entities"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(AnalysisRun, on_delete=models.CASCADE, related_name="regions")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="analysis_regions")
    bbox = models.JSONField(default=list, blank=True)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.DETECTED)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UNREVIEWED)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True, default="")
    # Not in the contract field list: kept for stable ordering of UUID rows.
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["run", "sheet"])]


class AnalysisChange(models.Model):
    """One proposed change produced by a run."""

    class Kind(models.TextChoices):
        NEW = "new", "New"
        UNCHANGED = "unchanged", "Unchanged"
        SUPPRESSED_REJECTED = "suppressed_rejected", "Suppressed (previously rejected)"
        KEPT_MANUAL = "kept_manual", "Kept (manual or verified)"
        CLASS_CHANGE = "class_change", "Class change"
        MISSING = "missing", "Missing"

    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        APPLIED = "applied", "Applied"
        DISMISSED = "dismissed", "Dismissed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(AnalysisRun, on_delete=models.CASCADE, related_name="changes")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="analysis_changes")
    kind = models.CharField(max_length=30, choices=Kind.choices)
    # The standard detector candidate.
    candidate = models.JSONField(default=dict, blank=True)
    category = models.CharField(max_length=20, blank=True, default="")
    subtype = models.CharField(max_length=40, blank=True, default="")
    bbox = models.JSONField(default=list, blank=True)
    score = models.FloatField(null=True, blank=True)
    entity = models.ForeignKey(
        Entity, null=True, blank=True, on_delete=models.SET_NULL, related_name="analysis_changes"
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    reason = models.CharField(max_length=300, blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    # Not in the contract field list: kept for stable ordering of UUID rows.
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["run", "kind"]),
            models.Index(fields=["run", "status"]),
        ]


class AIReviewRun(models.Model):
    """One optional AI-assisted visual verification pass over a sheet.

    Results are proposals only: creating a run never creates, verifies,
    rejects or deletes an occurrence. A reviewer confirms each suggestion
    through an explicit :class:`AIReviewDecision`.
    """

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    class Mode(models.TextChoices):
        VERIFY = "verify", "Verify existing candidates"
        OMISSIONS = "omissions", "Find missed openings"
        BOTH = "both", "Verify and find missed openings"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="ai_review_runs")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="ai_review_runs")
    analysis_run = models.ForeignKey(
        AnalysisRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="ai_review_runs"
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    mode = models.CharField(max_length=20, choices=Mode.choices, default=Mode.VERIFY)
    # Request options, model, prompt version, regions and server-owned limits.
    config = models.JSONField(default=dict, blank=True)
    # Candidates, crops, spatial groups, model assessments, proposed groups,
    # potential omissions, summary, cost and diagnostics.
    result = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["project", "created_at"])]

    def __str__(self) -> str:
        return f"AI review {self.id} ({self.status})"


class AIReviewDecision(models.Model):
    """Append-only audit record for a reviewer's decision on a suggestion.

    Entity changes made by a decision are recorded in the project's normal
    history (one undo group per decision). ``result_before`` keeps the run
    result so the latest decision can be undone without losing the audit row.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(AIReviewRun, on_delete=models.CASCADE, related_name="decisions")
    action = models.CharField(max_length=40)
    payload = models.JSONField(default=dict, blank=True)
    result_before = models.JSONField(default=dict, blank=True)
    history_group_id = models.UUIDField(null=True, blank=True)
    undone = models.BooleanField(default=False)
    undone_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["run", "created_at"])]
