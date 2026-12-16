"""Review workspace endpoint (mounted on the main Grandee API)."""
from __future__ import annotations

from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Router

from analysis.review import build_review
from core.models import Project

router = Router(tags=["review"])


@router.get("/projects/{project_id}/review")
def review_workspace(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return build_review(project)
