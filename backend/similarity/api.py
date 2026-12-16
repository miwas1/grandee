"""Find Similar endpoints (mounted on the main Grandee API)."""
from __future__ import annotations

from uuid import UUID

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from core.models import Project, Sheet

from . import services
from .models import SimilarityMatch, SimilaritySearch, SymbolExample, SymbolTemplate
from .runtime import SimilarityError

router = Router(tags=["find-similar"])

_UNSET = object()


class TemplateIn(Schema):
    source_kind: str = "rectangle"
    sheet_id: str | None = None
    bbox: list[float] | None = None
    entity_id: str | None = None
    run_id: str | None = None
    candidate_id: str | None = None
    match_id: str | None = None
    category: str | None = None
    name: str = ""
    entity_type_id: str | None = None
    boq_item_id: str | None = None


class TemplatePatch(Schema):
    name: str | None = None
    category: str | None = None
    entity_type_id: str | None = None
    boq_item_id: str | None = None


class ExampleIn(Schema):
    source_kind: str = "rectangle"
    polarity: str = "positive"
    sheet_id: str | None = None
    bbox: list[float] | None = None
    entity_id: str | None = None
    run_id: str | None = None
    candidate_id: str | None = None
    match_id: str | None = None
    note: str = ""


class BoundaryIn(Schema):
    x: float
    y: float
    category: str | None = None


class SearchIn(Schema):
    scope: str = "sheet"
    sheet_id: str | None = None
    region: list[float] | None = None
    floor: str | None = None
    drawing_ids: list[str] | None = None
    options: dict | None = None


class AdvanceIn(Schema):
    budget_s: float = 4.0


class DecisionIn(Schema):
    match_ids: list[str]
    action: str
    entity_type_id: str | None = None
    boq_item_id: str | None = None
    learn: bool = False
    preview: bool = False


class MatchPatch(Schema):
    entity_type_id: str | None = None
    boq_item_id: str | None = None


class SettingsPatch(Schema):
    training_consent: bool
    note: str = ""


def _fail(exc: SimilarityError):
    raise HttpError(exc.status, str(exc))


def _png(data: bytes) -> HttpResponse:
    response = HttpResponse(data, content_type="image/png")
    response["Cache-Control"] = "private, max-age=600"
    return response


# -- templates ----------------------------------------------------------------
@router.get("/projects/{project_id}/symbol-templates")
def list_templates(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    templates = project.symbol_templates.select_related("entity_type", "boq_item").all()
    return {"templates": [services.template_payload(t) for t in templates]}


@router.post("/projects/{project_id}/symbol-templates")
def create_template(request, project_id: UUID, payload: TemplateIn):
    project = get_object_or_404(Project, id=project_id)
    try:
        template = services.create_template(project, payload.dict(exclude_unset=True))
    except SimilarityError as exc:
        _fail(exc)
    return services.template_payload(template)


@router.get("/symbol-templates/{template_id}")
def get_template(request, template_id: UUID):
    return services.template_payload(get_object_or_404(SymbolTemplate, id=template_id))


@router.patch("/symbol-templates/{template_id}")
def patch_template(request, template_id: UUID, payload: TemplatePatch):
    template = get_object_or_404(SymbolTemplate, id=template_id)
    try:
        template = services.update_template(template, payload.dict(exclude_unset=True))
    except SimilarityError as exc:
        _fail(exc)
    return services.template_payload(template)


@router.delete("/symbol-templates/{template_id}", response={204: None})
def delete_template(request, template_id: UUID):
    # Accepted occurrences stay: entities are never deleted with a template.
    get_object_or_404(SymbolTemplate, id=template_id).delete()
    return 204, None


@router.post("/symbol-templates/{template_id}/examples")
def add_example(request, template_id: UUID, payload: ExampleIn):
    template = get_object_or_404(SymbolTemplate, id=template_id)
    try:
        example, created = services.add_example(template, payload.dict(exclude_unset=True))
    except SimilarityError as exc:
        _fail(exc)
    template.refresh_from_db()
    return {"example": services.example_payload(example), "created": created, "template": services.template_payload(template)}


@router.delete("/symbol-examples/{example_id}")
def delete_example(request, example_id: UUID):
    example = get_object_or_404(SymbolExample, id=example_id)
    template = example.template
    try:
        services.remove_example(example)
    except SimilarityError as exc:
        _fail(exc)
    template.refresh_from_db()
    return services.template_payload(template)


@router.get("/symbol-examples/{example_id}/crop.png")
def example_crop(request, example_id: UUID):
    example = get_object_or_404(SymbolExample, id=example_id)
    try:
        return _png(services.example_crop_png(example))
    except SimilarityError as exc:
        _fail(exc)


@router.post("/sheets/{sheet_id}/symbol-boundary")
def symbol_boundary(request, sheet_id: UUID, payload: BoundaryIn):
    sheet = get_object_or_404(Sheet.objects.select_related("drawing"), id=sheet_id)
    try:
        return services.suggest_boundary(sheet, payload.x, payload.y, payload.category)
    except SimilarityError as exc:
        _fail(exc)


# -- searches -------------------------------------------------------------------
@router.post("/symbol-templates/{template_id}/searches")
def start_search(request, template_id: UUID, payload: SearchIn):
    template = get_object_or_404(SymbolTemplate, id=template_id)
    params = {
        key: value
        for key, value in {
            "sheet_id": payload.sheet_id,
            "region": payload.region,
            "floor": payload.floor,
            "drawing_ids": payload.drawing_ids,
        }.items()
        if value is not None
    }
    try:
        search = services.start_search(template, payload.scope, params, payload.options)
    except SimilarityError as exc:
        _fail(exc)
    return services.search_payload(search)


@router.get("/projects/{project_id}/similarity-searches")
def list_searches(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    searches = project.similarity_searches.select_related("template").all()[:20]
    return {"searches": [services.search_payload(s, include_matches=False) for s in searches]}


@router.get("/similarity-searches/{search_id}")
def get_search(request, search_id: UUID, min_score: float | None = None):
    search = get_object_or_404(SimilaritySearch.objects.select_related("template"), id=search_id)
    return services.search_payload(search, min_score=min_score)


@router.post("/similarity-searches/{search_id}/advance")
def advance_search(request, search_id: UUID, payload: AdvanceIn):
    search = get_object_or_404(SimilaritySearch.objects.select_related("template"), id=search_id)
    budget = max(0.5, min(float(payload.budget_s), 20.0))
    try:
        search = services.advance_search(search, budget)
    except SimilarityError as exc:
        _fail(exc)
    return services.search_payload(search)


@router.post("/similarity-searches/{search_id}/cancel")
def cancel_search(request, search_id: UUID):
    search = get_object_or_404(SimilaritySearch, id=search_id)
    return services.search_payload(services.cancel_search(search))


@router.delete("/similarity-searches/{search_id}", response={204: None})
def delete_search(request, search_id: UUID):
    # Decisions keep their history rows (search set to null); occurrences stay.
    get_object_or_404(SimilaritySearch, id=search_id).delete()
    return 204, None


@router.post("/similarity-searches/{search_id}/decisions")
def decide(request, search_id: UUID, payload: DecisionIn):
    search = get_object_or_404(SimilaritySearch.objects.select_related("template", "project"), id=search_id)
    data = payload.dict(exclude_unset=True)
    boq = data["boq_item_id"] if "boq_item_id" in data else services.UNSET
    try:
        if payload.preview:
            return services.plan_decisions(
                search, payload.match_ids, payload.action, entity_type_id=payload.entity_type_id, boq_item_id=boq
            )
        result = services.apply_decisions(
            search,
            payload.match_ids,
            payload.action,
            entity_type_id=payload.entity_type_id,
            boq_item_id=boq,
            learn=payload.learn,
        )
    except SimilarityError as exc:
        _fail(exc)
    search.refresh_from_db()
    matches = services.match_payloads(
        list(services._match_queryset(search).filter(id__in=payload.match_ids))
    )
    return {**result, "matches": matches}


@router.patch("/similarity-matches/{match_id}")
def patch_match(request, match_id: UUID, payload: MatchPatch):
    match = get_object_or_404(SimilarityMatch.objects.select_related("search__template", "search__project"), id=match_id)
    try:
        match = services.update_match(match, payload.dict(exclude_unset=True))
    except SimilarityError as exc:
        _fail(exc)
    match = services._match_queryset(match.search).get(id=match.id)
    return services.match_payloads([match])[0]


@router.get("/similarity-matches/{match_id}/crop.png")
def match_crop(request, match_id: UUID):
    match = get_object_or_404(SimilarityMatch.objects.select_related("sheet__drawing", "search__template"), id=match_id)
    try:
        return _png(services.crop_png(match.sheet, match.bbox, match.search.template.dpi))
    except SimilarityError as exc:
        _fail(exc)


# -- feedback, history and permission --------------------------------------------
@router.get("/projects/{project_id}/match-decisions")
def match_decisions(request, project_id: UUID, sheet_id: UUID | None = None, template_id: UUID | None = None):
    project = get_object_or_404(Project, id=project_id)
    return {"decisions": services.decision_history(project, sheet_id=sheet_id, template_id=template_id)}


@router.get("/projects/{project_id}/similarity-settings")
def get_settings(request, project_id: UUID):
    return services.settings_payload(get_object_or_404(Project, id=project_id))


@router.patch("/projects/{project_id}/similarity-settings")
def patch_settings(request, project_id: UUID, payload: SettingsPatch):
    project = get_object_or_404(Project, id=project_id)
    services.set_consent(project, payload.training_consent, payload.note)
    return services.settings_payload(project)


@router.get("/projects/{project_id}/similarity-feedback/export")
def export_feedback(request, project_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    try:
        return services.training_export(project)
    except SimilarityError as exc:
        _fail(exc)
