"""Saved questions and the runs that ask them again after a change."""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Query, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ... import quality
from ...db.models import (
    Document,
    Organization,
    Project,
    QualityCase,
    QualityResult,
    QualityRun,
)
from ..deps import Actor, ManagingActor, SessionDep, owned_project
from ..errors import ApiError, Conflict, NotFound

router = APIRouter(prefix="/v1", tags=["quality"])

Expected = Literal["answer", "refuse"]
RunStatus = Literal["queued", "running", "done", "failed"]
Change = Literal["fixed", "broken", "same", "new"]


class CaseRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    expected: Expected = "answer"
    # The document the answer has to cite; only for a question that should be answered.
    document_id: str | None = None

    @field_validator("question", mode="before")
    @classmethod
    def _trimmed(cls, value: object) -> object:
        return value.replace("\x00", "").strip() if isinstance(value, str) else value


class CasePayload(BaseModel):
    id: str
    project_id: str
    question: str
    expected: Expected
    document_id: str | None
    document_title: str | None
    created_at: datetime


class RunPayload(BaseModel):
    id: str
    project_id: str
    status: RunStatus
    # Why a run stopped early: "interrupted", "internal" or the code of a model failure.
    error: str | None
    settings: dict[str, Any]
    total: int
    passed: int
    created_at: datetime
    updated_at: datetime


class SourcePayload(BaseModel):
    document_id: str
    title: str


class ResultPayload(BaseModel):
    case_id: str | None
    question: str
    expected: Expected
    expected_title: str | None
    passed: bool
    reason: str | None
    answer: str
    confidence: float | None
    sources: list[SourcePayload]
    duration_ms: float | None
    # Against the run it is compared with; None when there is none.
    change: Change | None = None
    previous_answer: str | None = None
    previous_reason: str | None = None


class RunDetail(RunPayload):
    compared_with: RunPayload | None = None
    results: list[ResultPayload]


def _case_payload(case: QualityCase) -> CasePayload:
    return CasePayload.model_validate(case, from_attributes=True)


def _run_payload(run: QualityRun) -> RunPayload:
    return RunPayload.model_validate(run, from_attributes=True)


@router.get("/projects/{project_id}/quality-cases", response_model=list[CasePayload])
async def list_cases(
    project_id: str, actor: ManagingActor, session: SessionDep
) -> list[CasePayload]:
    project = await owned_project(session, actor, project_id)
    cases = await session.scalars(
        select(QualityCase)
        .where(QualityCase.project_id == project.id)
        .order_by(QualityCase.created_at, QualityCase.id)
    )
    return [_case_payload(case) for case in cases.all()]


@router.post(
    "/projects/{project_id}/quality-cases",
    response_model=CasePayload,
    status_code=status.HTTP_201_CREATED,
)
async def create_case(
    project_id: str, payload: CaseRequest, actor: ManagingActor, session: SessionDep
) -> CasePayload:
    project = await owned_project(session, actor, project_id)
    if payload.document_id and payload.expected == "refuse":
        raise ApiError("a question that should be declined cannot expect a source")
    saved = (
        await session.scalars(
            select(QualityCase.question).where(QualityCase.project_id == project.id)
        )
    ).all()
    if payload.question in saved:
        raise Conflict("this question is already in the test set")
    if len(saved) >= quality.MAX_CASES:
        raise Conflict(f"a test set holds at most {quality.MAX_CASES} questions")

    title = None
    if payload.document_id:
        title = await session.scalar(
            select(Document.title).where(
                Document.id == payload.document_id, Document.project_id == project.id
            )
        )
        if title is None:
            raise NotFound("document not found")
    case = QualityCase(
        project_id=project.id,
        question=payload.question,
        expected=payload.expected,
        document_id=payload.document_id or None,
        document_title=title,
        # The database's own clock has whole seconds in SQLite, too coarse to keep an order.
        created_at=datetime.now(UTC),
    )
    session.add(case)
    await session.commit()
    await session.refresh(case)
    return _case_payload(case)


@router.delete("/quality-cases/{case_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_case(case_id: str, actor: ManagingActor, session: SessionDep) -> Response:
    case = await session.scalar(
        select(QualityCase)
        .join(Project, QualityCase.project_id == Project.id)
        .join(Organization, Project.org_id == Organization.id)
        .where(QualityCase.id == case_id, actor.owns_project())
    )
    if case is None:
        raise NotFound("test question not found")
    await session.delete(case)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _newest_first(project_id: str) -> Any:
    return (
        select(QualityRun)
        .where(QualityRun.project_id == project_id)
        .order_by(QualityRun.created_at.desc(), QualityRun.id.desc())
    )


@router.get("/projects/{project_id}/quality-runs", response_model=list[RunPayload])
async def list_runs(project_id: str, actor: ManagingActor, session: SessionDep) -> list[RunPayload]:
    project = await owned_project(session, actor, project_id)
    await quality.close_interrupted(project.id)
    runs = await session.scalars(_newest_first(project.id).limit(quality.KEPT_RUNS))
    return [_run_payload(run) for run in runs.all()]


@router.post(
    "/projects/{project_id}/quality-runs",
    response_model=RunPayload,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_run(
    project_id: str, actor: ManagingActor, session: SessionDep, background: BackgroundTasks
) -> RunPayload:
    """Ask every saved question again. It calls the project's chat model once or more for each."""
    project = await owned_project(session, actor, project_id)
    total = await session.scalar(
        select(func.count(QualityCase.id)).where(QualityCase.project_id == project.id)
    )
    if not total:
        raise ApiError("add a question to the test set first")
    await quality.close_interrupted(project.id)
    settings = await quality.snapshot(project)
    # Locks the project, so that two requests at once cannot both find no active run.
    await session.execute(select(Project.id).where(Project.id == project.id).with_for_update())
    active = await session.scalar(
        select(QualityRun.id).where(
            QualityRun.project_id == project.id, QualityRun.status.in_(quality.ACTIVE)
        )
    )
    if active is not None:
        raise Conflict("a run is already in progress")

    run = QualityRun(
        project_id=project.id, settings=settings, total=total, created_at=datetime.now(UTC)
    )
    session.add(run)
    await session.flush()
    kept = _newest_first(project.id).with_only_columns(QualityRun.id).limit(quality.KEPT_RUNS)
    await session.execute(
        delete(QualityRun).where(
            QualityRun.project_id == project.id,
            QualityRun.id != run.id,
            QualityRun.id.not_in((await session.scalars(kept)).all()),
        )
    )
    await session.commit()
    await session.refresh(run)
    background.add_task(quality.dispatch_run, run.id)
    return _run_payload(run)


async def _owned_run(session: AsyncSession, actor: Actor, run_id: str) -> QualityRun:
    run = await session.scalar(
        select(QualityRun)
        .join(Project, QualityRun.project_id == Project.id)
        .join(Organization, Project.org_id == Organization.id)
        .where(QualityRun.id == run_id, actor.owns_project())
    )
    if run is None:
        raise NotFound("run not found")
    return run


async def _results(session: AsyncSession, run_id: str) -> list[QualityResult]:
    results = await session.scalars(
        select(QualityResult).where(QualityResult.run_id == run_id).order_by(QualityResult.ordinal)
    )
    return list(results.all())


def _result_payload(
    result: QualityResult, before: dict[str, QualityResult] | None
) -> ResultPayload:
    payload = ResultPayload(
        case_id=result.case_id,
        question=result.question,
        expected=result.expected,  # type: ignore[arg-type]
        expected_title=result.expected_title,
        passed=result.passed,
        reason=result.reason,
        answer=result.answer,
        confidence=result.confidence,
        sources=[SourcePayload(**source) for source in (result.sources or {}).get("items", [])],
        duration_ms=result.duration_ms,
    )
    if before is None:
        return payload
    # By question: a case never changes its question, and a deleted one has lost its id.
    previous = before.get(result.question)
    if previous is None or previous.expected != result.expected:
        payload.change = "new"
        return payload
    if previous.passed == result.passed:
        payload.change = "same"
    else:
        payload.change = "fixed" if result.passed else "broken"
    payload.previous_answer = previous.answer
    payload.previous_reason = previous.reason
    return payload


@router.get("/quality-runs/{run_id}", response_model=RunDetail)
async def get_run(
    run_id: str,
    actor: ManagingActor,
    session: SessionDep,
    compare_to: Annotated[str | None, Query()] = None,
) -> RunDetail:
    """A run with its results, next to an earlier run: ``compare_to``, or the last finished one."""
    run = await _owned_run(session, actor, run_id)
    if compare_to is not None:
        other: QualityRun | None = await _owned_run(session, actor, compare_to)
        if other is not None and other.project_id != run.project_id:
            raise NotFound("run not found")
    else:
        other = await session.scalar(
            _newest_first(run.project_id)
            .where(
                QualityRun.status == "done",
                QualityRun.id != run.id,
                QualityRun.created_at <= run.created_at,
            )
            .limit(1)
        )
    before = None
    if other is not None:
        before = {result.question: result for result in await _results(session, other.id)}
    return RunDetail(
        **_run_payload(run).model_dump(),
        compared_with=_run_payload(other) if other is not None else None,
        results=[_result_payload(result, before) for result in await _results(session, run.id)],
    )
