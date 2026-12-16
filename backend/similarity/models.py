"""Find Similar: symbol templates, examples, searches, matches and decisions.

Identity rules
--------------
* A physical occurrence is an :class:`core.models.Entity`; its UUID is the
  stable occurrence identifier. Matches never become occurrences by
  themselves: accepting one either creates a new entity or links the match to
  the existing entity that already covers that symbol.
* A template is a classification aid (category, optional type and bill row),
  never an occurrence. Several templates may find the same physical symbol;
  duplicate protection resolves them to one entity.
* Every accept, reject, merge and reset is written to :class:`MatchDecision`,
  which survives search deletion so later searches can recognise locations
  that were already rejected or accepted.

All feedback (examples and decisions) belongs to one project and is only used
for that project's searches at query time. Nothing here trains or exports a
model; :class:`SimilaritySettings.training_consent` gates any future export of
feedback for model training and is off by default.
"""
from __future__ import annotations

import uuid

from django.db import models

from core.models import BOQItem, Entity, EntityType, Project, Sheet


class SimilaritySettings(models.Model):
    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="similarity_settings")
    training_consent = models.BooleanField(default=False)
    consent_changed_at = models.DateTimeField(null=True, blank=True)
    consent_note = models.CharField(max_length=300, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)


class SymbolTemplate(models.Model):
    class Category(models.TextChoices):
        DOOR = "door", "Door"
        WINDOW = "window", "Window"
        OTHER = "other", "Other symbol"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="symbol_templates")
    name = models.CharField(max_length=120)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.DOOR)
    entity_type = models.ForeignKey(
        EntityType, null=True, blank=True, on_delete=models.SET_NULL, related_name="symbol_templates"
    )
    boq_item = models.ForeignKey(
        BOQItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="symbol_templates"
    )
    # Resolution all of this template's examples and searched pages use.
    dpi = models.FloatField(default=100.0)
    # Bumped whenever examples change, so stale searches are recognisable.
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]


class SymbolExample(models.Model):
    class Polarity(models.TextChoices):
        POSITIVE = "positive", "Positive example"
        NEGATIVE = "negative", "Negative example"

    class SourceKind(models.TextChoices):
        RECTANGLE = "rectangle", "Drawn rectangle"
        ENTITY = "entity", "Existing occurrence"
        CANDIDATE = "candidate", "Detected candidate"
        MATCH = "match", "Search result"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="symbol_examples")
    template = models.ForeignKey(SymbolTemplate, on_delete=models.CASCADE, related_name="examples")
    polarity = models.CharField(max_length=10, choices=Polarity.choices, default=Polarity.POSITIVE)
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="symbol_examples")
    bbox = models.JSONField(default=list)
    source_kind = models.CharField(max_length=20, choices=SourceKind.choices, default=SourceKind.RECTANGLE)
    source_ref = models.CharField(max_length=80, blank=True, default="")
    entity = models.ForeignKey(Entity, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    descriptor = models.JSONField(default=dict)
    descriptor_hash = models.CharField(max_length=64, blank=True, default="")
    note = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["template", "polarity"])]


class SimilaritySearch(models.Model):
    class Scope(models.TextChoices):
        REGION = "region", "Current drawing region"
        SHEET = "sheet", "Current sheet"
        FLOOR = "floor", "Selected floor"
        DRAWINGS = "drawings", "Selected drawings"
        PROJECT = "project", "Entire project"

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="similarity_searches")
    template = models.ForeignKey(SymbolTemplate, on_delete=models.CASCADE, related_name="searches")
    template_version = models.PositiveIntegerField(default=1)
    scope = models.CharField(max_length=20, choices=Scope.choices, default=Scope.SHEET)
    scope_params = models.JSONField(default=dict, blank=True)
    options = models.JSONField(default=dict, blank=True)
    sheet_ids = models.JSONField(default=list, blank=True)  # ordered work queue
    sheets_done = models.JSONField(default=list, blank=True)
    sheet_errors = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    stats = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    duration_s = models.FloatField(default=0.0)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["project", "created_at"])]


class ProposalCache(models.Model):
    """Stage-1 proposals for one example on one sheet (the expensive part)."""

    key = models.CharField(max_length=64, unique=True)
    example = models.ForeignKey(SymbolExample, on_delete=models.CASCADE, related_name="proposal_caches")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="+")
    proposals = models.JSONField(default=list)
    stats = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class SimilarityMatch(models.Model):
    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    class Kind(models.TextChoices):
        NEW = "new", "New occurrence"
        EXISTING = "existing", "Existing occurrence"
        CONFIRMED = "confirmed", "Previously confirmed"
        PREVIOUSLY_REJECTED = "previously_rejected", "Previously rejected"
        EXAMPLE = "example", "Template example"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    search = models.ForeignKey(SimilaritySearch, on_delete=models.CASCADE, related_name="matches")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="similarity_matches")
    bbox = models.JSONField(default=list)
    rotation = models.FloatField(default=0.0)
    mirrored = models.BooleanField(default=False)
    scale = models.FloatField(default=1.0)
    score = models.FloatField(default=0.0)
    components = models.JSONField(default=dict, blank=True)
    flags = models.JSONField(default=list, blank=True)
    tags = models.JSONField(default=list, blank=True)
    kind = models.CharField(max_length=24, choices=Kind.choices, default=Kind.NEW)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    existing_entity = models.ForeignKey(
        Entity, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    entity = models.ForeignKey(Entity, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_entity = models.BooleanField(default=False)
    proposed_entity_type = models.ForeignKey(
        EntityType, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    proposed_boq_item = models.ForeignKey(
        BOQItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    proposed_boq_set = models.BooleanField(default=False)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-score", "id"]
        indexes = [models.Index(fields=["search", "status"]), models.Index(fields=["sheet"])]


class MatchDecision(models.Model):
    """Append-only history of accepted, rejected, merged and reset matches."""

    class Action(models.TextChoices):
        ACCEPTED = "accepted", "Accepted as new occurrence"
        MERGED = "merged", "Accepted as existing occurrence"
        REJECTED = "rejected", "Rejected"
        RESET = "reset", "Decision undone"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="match_decisions")
    template = models.ForeignKey(SymbolTemplate, null=True, blank=True, on_delete=models.SET_NULL, related_name="decisions")
    search = models.ForeignKey(SimilaritySearch, null=True, blank=True, on_delete=models.SET_NULL, related_name="decisions")
    match = models.ForeignKey(SimilarityMatch, null=True, blank=True, on_delete=models.SET_NULL, related_name="decisions")
    sheet = models.ForeignKey(Sheet, on_delete=models.CASCADE, related_name="+")
    bbox = models.JSONField(default=list)
    category = models.CharField(max_length=20, blank=True, default="")
    action = models.CharField(max_length=20, choices=Action.choices)
    entity_id_value = models.CharField(max_length=36, blank=True, default="")
    score = models.FloatField(null=True, blank=True)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "id"]
        indexes = [models.Index(fields=["project", "sheet", "action"])]
