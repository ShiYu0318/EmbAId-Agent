from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select

from ...config import get_settings
from ...db.models import Organization, Project
from ...providers.registry import CHAT_PROVIDERS, EMBEDDING_PROVIDERS, ProviderNotConfiguredError
from ...rag.starters import GENERATED_KEY, generate_starter_questions
from ...search.factory import get_search_backend
from ...storage import get_storage
from .. import validation
from ..deps import (
    CurrentUser,
    ManagingActor,
    SessionDep,
    SignedInActor,
    owned_organization,
    owned_project,
)
from ..errors import ApiError, ProviderUnavailable
from ..services.templates import PersonaTemplate, get_template, list_templates, template_keys

router = APIRouter(prefix="/v1", tags=["projects"])


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    template: str | None = Field(default=None, max_length=40)
    system_prompt: str | None = Field(default=None, max_length=validation.MAX_SYSTEM_PROMPT_CHARS)
    chat_provider: str | None = Field(default=None, max_length=40)
    chat_model: str | None = Field(default=None, max_length=120)
    embedding_provider: str | None = Field(default=None, max_length=40)
    embedding_model: str | None = Field(default=None, max_length=120)
    default_locale: str = Field(default="zh-TW", max_length=10)
    confidence_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    staleness_days: int | None = Field(default=None, ge=1, le=3650)


NULLABLE = {
    "system_prompt",
    "retrieval_candidates",
    "retrieval_top_k",
    "rerank_min_score",
    "conversation_retention_days",
    "monthly_token_limit",
}


class RetrievalDefaults(BaseModel):
    candidates: int
    top_k: int
    rerank_min_score: float


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    system_prompt: str | None = Field(default=None, max_length=validation.MAX_SYSTEM_PROMPT_CHARS)
    chat_provider: str | None = Field(default=None, max_length=40)
    chat_model: str | None = Field(default=None, max_length=120)
    embedding_provider: str | None = Field(default=None, max_length=40)
    embedding_model: str | None = Field(default=None, max_length=120)
    default_locale: str | None = Field(default=None, max_length=10)
    confidence_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    staleness_days: int | None = Field(default=None, ge=1, le=3650)
    retrieval_candidates: int | None = Field(default=None, ge=5, le=100)
    retrieval_top_k: int | None = Field(default=None, ge=1, le=12)
    rerank_min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    conversation_retention_days: int | None = Field(default=None, ge=1, le=3650)
    monthly_token_limit: int | None = Field(default=None, ge=1, le=10**12)

    @model_validator(mode="before")
    @classmethod
    def _reject_nulls(cls, data: Any) -> Any:
        # Leaving a field out means "keep it". The system prompt, the retrieval overrides and
        # the limits can be cleared with null (back to the default); the other columns are
        # required, so a null would fail on write.
        if isinstance(data, dict):
            nulls = sorted(
                name for name, value in data.items() if value is None and name not in NULLABLE
            )
            if nulls:
                raise ValueError(f"{', '.join(nulls)} cannot be null; omit to leave unchanged")
        return data


class ProjectPayload(BaseModel):
    id: str
    org_id: str
    name: str
    template: str | None
    system_prompt: str | None
    chat_provider: str
    chat_model: str
    embedding_provider: str
    embedding_model: str
    default_locale: str
    widget_config: dict[str, Any]
    confidence_threshold: float
    staleness_days: int
    retrieval_candidates: int | None = None
    retrieval_top_k: int | None = None
    rerank_min_score: float | None = None
    retrieval_defaults: RetrievalDefaults
    conversation_retention_days: int | None = None
    monthly_token_limit: int | None = None
    created_at: datetime


class WidgetConfigPayload(BaseModel):
    greeting: str = Field(default="", max_length=500)
    suggested_questions: list[str] = Field(default_factory=list, max_length=10)
    bot_name: str = Field(default="", max_length=80)
    bot_avatar_url: str | None = Field(default=None, max_length=2000)
    persona: str = Field(default="", max_length=500)
    accent_color: str = Field(default="#0033ff", max_length=20)
    theme: Literal["light", "dark", "auto"] = "auto"
    position: Literal["bottom-right", "bottom-left", "top-right", "top-left"] = "bottom-right"
    # None follows the light/dark theme; a colour replaces the panel's surface.
    panel_background: str | None = Field(default=None, max_length=20)
    launcher_kind: Literal["icon", "emoji", "mascot"] = "icon"
    launcher_icon: Literal["chat", "sparkle", "help", "bot"] = "chat"
    launcher_emoji: str = Field(default="", max_length=16)
    # None uses the accent colour.
    launcher_color: str | None = Field(default=None, max_length=20)
    mascot_url: str | None = Field(default=None, max_length=2000)
    mascot_size: int = Field(default=120, ge=64, le=240)
    window_width: int = Field(default=400, ge=320, le=720)
    window_height: int = Field(default=640, ge=420, le=900)
    # "browser" keeps a visitor's conversation across tabs and visits, for a day after the last
    # message. Not the default, because the next person at a shared computer could read it.
    conversation_memory: Literal["tab", "browser"] = "tab"
    # Off until the owner turns it on: it collects personal data the owner answers for.
    contact_form_enabled: bool = False
    # Shown above the form's button; empty shows the widget's own sentence.
    contact_privacy_notice: str = Field(default="", max_length=500)
    contact_privacy_url: str | None = Field(default=None, max_length=2000)

    @field_validator("bot_avatar_url", "mascot_url", "contact_privacy_url")
    @classmethod
    def _url_is_http(cls, value: str | None) -> str | None:
        return validation.http_url(value)

    @field_validator("accent_color")
    @classmethod
    def _accent_is_hex(cls, value: str) -> str:
        return validation.hex_color(value)

    @field_validator("panel_background", "launcher_color")
    @classmethod
    def _optional_hex(cls, value: str | None) -> str | None:
        return validation.hex_color(value) if value else None

    @model_validator(mode="after")
    def _launcher_is_complete(self) -> "WidgetConfigPayload":
        if self.launcher_kind == "emoji" and not self.launcher_emoji.strip():
            raise ValueError("an emoji launcher needs an emoji")
        if self.launcher_kind == "mascot" and not self.mascot_url:
            raise ValueError("a mascot launcher needs a mascot image")
        return self

    @field_validator("suggested_questions")
    @classmethod
    def _questions_are_short(cls, value: list[str]) -> list[str]:
        if any(len(question) > 200 for question in value):
            raise ValueError("each suggested question is limited to 200 characters")
        return value


class TemplatePayload(BaseModel):
    key: str
    name: str
    description: str
    system_prompt: str
    greeting: str
    suggested_questions: list[str]
    bot_name: str
    persona: str


def _project_payload(project: Project) -> ProjectPayload:
    return ProjectPayload(
        id=project.id,
        org_id=project.org_id,
        name=project.name,
        template=project.template,
        system_prompt=project.system_prompt,
        chat_provider=project.chat_provider,
        chat_model=project.chat_model,
        embedding_provider=project.embedding_provider,
        embedding_model=project.embedding_model,
        default_locale=project.default_locale,
        widget_config=project.widget_config or {},
        confidence_threshold=project.confidence_threshold,
        staleness_days=project.staleness_days,
        retrieval_candidates=project.retrieval_candidates,
        retrieval_top_k=project.retrieval_top_k,
        rerank_min_score=project.rerank_min_score,
        retrieval_defaults=_retrieval_defaults(),
        conversation_retention_days=project.conversation_retention_days,
        monthly_token_limit=project.monthly_token_limit,
        created_at=project.created_at,
    )


def _retrieval_defaults() -> RetrievalDefaults:
    settings = get_settings()
    return RetrievalDefaults(
        candidates=settings.retrieval_candidates,
        top_k=settings.retrieval_top_k,
        rerank_min_score=settings.rerank_min_score,
    )


def _template_payload(template: PersonaTemplate) -> TemplatePayload:
    return TemplatePayload(
        key=template.key,
        name=template.name,
        description=template.description,
        system_prompt=template.system_prompt,
        greeting=template.greeting,
        suggested_questions=list(template.suggested_questions),
        bot_name=template.bot_name,
        persona=template.persona,
    )


def _validate_providers(chat_provider: str | None, embedding_provider: str | None) -> None:
    if chat_provider is not None and chat_provider not in CHAT_PROVIDERS:
        raise ApiError(f"chat_provider must be one of {', '.join(CHAT_PROVIDERS)}")

    if embedding_provider is None:
        return
    if embedding_provider == "anthropic":
        raise ApiError(
            "anthropic does not offer an embedding model; "
            f"embedding_provider must be one of {', '.join(EMBEDDING_PROVIDERS)}"
        )
    if embedding_provider not in EMBEDDING_PROVIDERS:
        raise ApiError(f"embedding_provider must be one of {', '.join(EMBEDDING_PROVIDERS)}")


def _resolve_template(key: str | None) -> PersonaTemplate | None:
    if key is None:
        return None
    template = get_template(key)
    if template is None:
        raise ApiError(f"unknown template; available templates: {', '.join(template_keys())}")
    return template


@router.get("/project-templates", response_model=list[TemplatePayload])
async def list_project_templates(actor: ManagingActor) -> list[TemplatePayload]:
    return [_template_payload(template) for template in list_templates()]


@router.post("/projects", response_model=ProjectPayload, status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: ProjectCreate, user: CurrentUser, session: SessionDep
) -> ProjectPayload:
    organization = await owned_organization(session, user)
    _validate_providers(payload.chat_provider, payload.embedding_provider)
    template = _resolve_template(payload.template)

    settings = get_settings()
    fallback_threshold = (
        template.confidence_threshold if template else settings.confidence_threshold
    )
    fallback_staleness = template.staleness_days if template else settings.document_staleness_days

    project = Project(
        org_id=organization.id,
        name=payload.name,
        template=template.key if template else None,
        system_prompt=payload.system_prompt or (template.system_prompt if template else None),
        chat_provider=payload.chat_provider or settings.default_chat_provider,
        chat_model=payload.chat_model or settings.default_chat_model,
        embedding_provider=payload.embedding_provider or settings.default_embedding_provider,
        embedding_model=payload.embedding_model or settings.default_embedding_model,
        default_locale=payload.default_locale,
        widget_config=template.widget_config() if template else {},
        confidence_threshold=(
            payload.confidence_threshold
            if payload.confidence_threshold is not None
            else fallback_threshold
        ),
        staleness_days=(
            payload.staleness_days if payload.staleness_days is not None else fallback_staleness
        ),
    )
    session.add(project)
    await session.commit()
    return _project_payload(project)


@router.get("/projects", response_model=list[ProjectPayload])
async def list_projects(actor: ManagingActor, session: SessionDep) -> list[ProjectPayload]:
    result = await session.execute(
        select(Project)
        .join(Organization, Project.org_id == Organization.id)
        .where(actor.owns_project())
        .order_by(Project.created_at.desc())
    )
    return [_project_payload(project) for project in result.scalars().all()]


@router.get("/projects/{project_id}", response_model=ProjectPayload)
async def get_project(project_id: str, actor: ManagingActor, session: SessionDep) -> ProjectPayload:
    project = await owned_project(session, actor, project_id)
    return _project_payload(project)


@router.patch("/projects/{project_id}", response_model=ProjectPayload)
async def update_project(
    project_id: str, payload: ProjectUpdate, actor: ManagingActor, session: SessionDep
) -> ProjectPayload:
    project = await owned_project(session, actor, project_id)
    _validate_providers(payload.chat_provider, payload.embedding_provider)

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(project, field, value)

    await session.commit()
    return _project_payload(project)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: str, actor: SignedInActor, session: SessionDep) -> Response:
    project = await owned_project(session, actor, project_id)
    # First, so that a failure here leaves the project in place and it can be deleted again.
    await get_search_backend().delete_project(project.id)
    await get_storage().delete_prefix(f"{project.id}/")
    # The database removes everything that refers to the project.
    await session.delete(project)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/projects/{project_id}/widget-config", response_model=WidgetConfigPayload)
async def get_widget_config(
    project_id: str, actor: ManagingActor, session: SessionDep
) -> WidgetConfigPayload:
    project = await owned_project(session, actor, project_id)
    return WidgetConfigPayload(**(project.widget_config or {}))


@router.put("/projects/{project_id}/widget-config", response_model=WidgetConfigPayload)
async def replace_widget_config(
    project_id: str, payload: WidgetConfigPayload, actor: ManagingActor, session: SessionDep
) -> WidgetConfigPayload:
    project = await owned_project(session, actor, project_id)
    previous = project.widget_config or {}
    config: dict[str, Any] = payload.model_dump()
    # Drafts written from the crawled site are not part of the editable config; keep them.
    if GENERATED_KEY in previous:
        config[GENERATED_KEY] = previous[GENERATED_KEY]
    project.widget_config = config
    await session.commit()
    return payload


class GeneratedQuestionsPayload(BaseModel):
    questions: list[str] = Field(default_factory=list)
    generated_at: datetime | None = None


def _generated(config: dict[str, Any] | None) -> GeneratedQuestionsPayload:
    stored = (config or {}).get(GENERATED_KEY)
    if not isinstance(stored, dict):
        return GeneratedQuestionsPayload()
    return GeneratedQuestionsPayload(
        questions=[q for q in stored.get("questions") or [] if isinstance(q, str)],
        generated_at=stored.get("generated_at"),
    )


@router.get("/projects/{project_id}/generated-questions", response_model=GeneratedQuestionsPayload)
async def get_generated_questions(
    project_id: str, actor: ManagingActor, session: SessionDep
) -> GeneratedQuestionsPayload:
    """Starter questions written from the crawled site, offered as drafts in Widget Studio."""
    project = await owned_project(session, actor, project_id)
    return _generated(project.widget_config)


@router.post("/projects/{project_id}/generated-questions", response_model=GeneratedQuestionsPayload)
async def regenerate_questions(
    project_id: str, actor: ManagingActor, session: SessionDep
) -> GeneratedQuestionsPayload:
    """Write the drafts again from the project's current documents."""
    await owned_project(session, actor, project_id)
    try:
        await generate_starter_questions(project_id)
    except ProviderNotConfiguredError as exc:
        raise ProviderUnavailable(str(exc)) from exc
    project = await owned_project(session, actor, project_id)
    await session.refresh(project)
    return _generated(project.widget_config)
