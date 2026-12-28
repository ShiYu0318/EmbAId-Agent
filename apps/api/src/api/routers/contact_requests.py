"""Visitors who ask for a person after an answer was declined, and the owner's list of them."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ... import events
from ...db.models import ContactRequest, Conversation, Message, Organization, Project
from ..deps import Actor, KeyDep, ManagingActor, SessionDep, owned_project
from ..errors import Conflict, Forbidden, NotFound

router = APIRouter(prefix="/v1", tags=["contact-requests"])

ContactStatus = Literal["open", "handled"]


class LeaveContactRequest(BaseModel):
    # An email address, a phone number, a LINE id: whatever the visitor wants to be reached by.
    contact: str = Field(min_length=3, max_length=200)
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("contact", mode="before")
    @classmethod
    def _one_line(cls, value: object) -> object:
        return " ".join(value.replace("\x00", "").split()) if isinstance(value, str) else value

    @field_validator("note", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return value.replace("\x00", "").strip() or None if isinstance(value, str) else value


class LeaveContactPayload(BaseModel):
    message_id: str
    received: bool = True


class ContactRequestPayload(BaseModel):
    id: str
    project_id: str
    conversation_id: str
    message_id: str
    channel: str
    question_text: str
    contact: str
    note: str | None
    status: ContactStatus
    created_at: datetime
    updated_at: datetime


class ContactRequestPage(BaseModel):
    items: list[ContactRequestPayload]
    total: int
    limit: int
    offset: int


class UpdateContactRequest(BaseModel):
    status: ContactStatus


def _payload(request: ContactRequest, channel: str) -> ContactRequestPayload:
    return ContactRequestPayload.model_validate(
        {
            **{
                name: getattr(request, name)
                for name in ContactRequestPayload.model_fields
                if name != "channel"
            },
            "channel": channel,
        }
    )


async def _declined_answer(
    session: AsyncSession, message_id: str, project_id: str
) -> tuple[Message, Conversation]:
    result = await session.execute(
        select(Message, Conversation)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(
            Message.id == message_id,
            Message.role == "assistant",
            Conversation.project_id == project_id,
        )
    )
    row = result.first()
    if row is None:
        raise NotFound("message not found")
    return row[0], row[1]


async def _question(session: AsyncSession, answer: Message) -> str:
    """What the visitor typed, just before the answer."""
    question = await session.scalar(
        select(Message.content)
        .where(
            Message.conversation_id == answer.conversation_id,
            Message.role == "user",
            Message.created_at <= answer.created_at,
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1)
    )
    return question or ""


@router.post(
    "/messages/{message_id}/contact-request",
    response_model=LeaveContactPayload,
    status_code=status.HTTP_201_CREATED,
)
async def leave_contact(
    message_id: str, payload: LeaveContactRequest, session: SessionDep, context: KeyDep
) -> LeaveContactPayload:
    project = context.project
    answer, conversation = await _declined_answer(session, message_id, project.id)
    if not (project.widget_config or {}).get("contact_form_enabled"):
        raise Forbidden("this project does not take contact requests")
    trace = answer.retrieval_trace or {}
    if trace.get("answered") is not False or trace.get("refusal_reason") == "instruction_override":
        raise Conflict("only a question that was not answered can be passed on")

    existing = await session.scalar(
        select(ContactRequest).where(ContactRequest.message_id == answer.id)
    )
    if existing is not None:
        # The same form sent again, after a lost reply or to correct a typo.
        if (existing.contact, existing.note) != (payload.contact, payload.note):
            existing.contact = payload.contact
            existing.note = payload.note
            existing.status = "open"
        await session.commit()
        return LeaveContactPayload(message_id=message_id)

    request = ContactRequest(
        project_id=project.id,
        conversation_id=conversation.id,
        message_id=answer.id,
        question_text=await _question(session, answer),
        contact=payload.contact,
        note=payload.note,
    )
    session.add(request)
    try:
        await session.commit()
    except IntegrityError as exc:
        # Sent twice at once: the other one was stored first, and sending again updates it.
        await session.rollback()
        raise Conflict("this contact request is already being stored") from exc
    # Without the contact details: deliveries are kept, and deleting the request must be
    # enough to remove them.
    await events.publish(
        request.project_id,
        "contact_request.created",
        {
            "project_id": request.project_id,
            "contact_request_id": request.id,
            "question": request.question_text,
            "conversation_id": request.conversation_id,
        },
    )
    return LeaveContactPayload(message_id=message_id)


@router.get("/projects/{project_id}/contact-requests", response_model=ContactRequestPage)
async def list_contact_requests(
    project_id: str,
    actor: ManagingActor,
    session: SessionDep,
    request_status: Annotated[ContactStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ContactRequestPage:
    project = await owned_project(session, actor, project_id)
    clauses = [ContactRequest.project_id == project.id]
    if request_status:
        clauses.append(ContactRequest.status == request_status)

    total = await session.scalar(select(func.count(ContactRequest.id)).where(*clauses))
    rows = await session.execute(
        select(ContactRequest, Conversation.channel)
        .join(Conversation, ContactRequest.conversation_id == Conversation.id)
        .where(*clauses)
        .order_by(ContactRequest.created_at.desc(), ContactRequest.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return ContactRequestPage(
        items=[_payload(request, channel) for request, channel in rows.all()],
        total=total or 0,
        limit=limit,
        offset=offset,
    )


async def _owned_contact_request(
    session: AsyncSession, actor: Actor, request_id: str
) -> tuple[ContactRequest, str]:
    result = await session.execute(
        select(ContactRequest, Conversation.channel)
        .join(Conversation, ContactRequest.conversation_id == Conversation.id)
        .join(Project, ContactRequest.project_id == Project.id)
        .join(Organization, Project.org_id == Organization.id)
        .where(ContactRequest.id == request_id, actor.owns_project())
    )
    row = result.first()
    if row is None:
        raise NotFound("contact request not found")
    return row[0], row[1]


@router.get("/contact-requests/{request_id}", response_model=ContactRequestPayload)
async def get_contact_request(
    request_id: str, actor: ManagingActor, session: SessionDep
) -> ContactRequestPayload:
    return _payload(*await _owned_contact_request(session, actor, request_id))


@router.patch("/contact-requests/{request_id}", response_model=ContactRequestPayload)
async def update_contact_request(
    request_id: str, payload: UpdateContactRequest, actor: ManagingActor, session: SessionDep
) -> ContactRequestPayload:
    request, channel = await _owned_contact_request(session, actor, request_id)
    request.status = payload.status
    await session.commit()
    await session.refresh(request)
    return _payload(request, channel)


@router.delete("/contact-requests/{request_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_contact_request(
    request_id: str, actor: ManagingActor, session: SessionDep
) -> Response:
    request, _ = await _owned_contact_request(session, actor, request_id)
    await session.delete(request)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
