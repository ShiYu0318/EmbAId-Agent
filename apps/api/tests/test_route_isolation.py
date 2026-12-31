"""No account can read or change what another one owns, whichever route it uses (#278).

The routes are read from the application, so a new route that takes an id is covered from the day
it is added, and fails here until its body is listed in BODIES or it is declared PUBLIC.
"""

import re
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select

from src.db import session as session_module
from src.db.models import (
    ApiKey,
    Base,
    ContactRequest,
    Conversation,
    Document,
    FlaggedQuestion,
    IngestionSource,
    Message,
    QualityCase,
    QualityRun,
    Tag,
    WebhookEndpoint,
)

# Routes whose path names something that is meant to be readable by anyone.
PUBLIC = {("GET", "/v1/assets/{name}")}

# Valid bodies, so that a request can only fail on ownership and not on validation.
UPLOAD = {"files": {"file": ("logo.png", b"\x89PNG\r\n\x1a\n" + b"0" * 32, "image/png")}}
BODIES: dict[tuple[str, str], dict[str, Any]] = {
    ("PATCH", "/v1/projects/{project_id}"): {"json": {"name": "Taken"}},
    ("PUT", "/v1/projects/{project_id}/widget-config"): {"json": {"greeting": "Taken"}},
    ("POST", "/v1/projects/{project_id}/api-keys"): {"json": {"type": "secret"}},
    ("PATCH", "/v1/projects/{project_id}/api-keys/{key_id}"): {"json": {"name": "Taken"}},
    ("POST", "/v1/projects/{project_id}/assets"): UPLOAD,
    ("POST", "/v1/projects/{project_id}/sources"): {
        "json": {"type": "url_crawl", "config": {"url": "https://example.com"}}
    },
    ("PATCH", "/v1/sources/{source_id}"): {"json": {"schedule": "daily"}},
    ("POST", "/v1/projects/{project_id}/documents/upload"): {
        "files": {"file": ("notes.txt", b"Taken", "text/plain")}
    },
    ("POST", "/v1/projects/{project_id}/tags"): {"json": {"name": "Taken"}},
    ("PATCH", "/v1/tags/{tag_id}"): {"json": {"name": "Taken"}},
    ("PATCH", "/v1/documents/{document_id}"): {"json": {"title": "Taken"}},
    ("PUT", "/v1/documents/{document_id}/tags"): {"json": {"tag_ids": []}},
    ("POST", "/v1/messages/{message_id}/feedback"): {"json": {"value": "up"}},
    ("POST", "/v1/messages/{message_id}/contact-request"): {"json": {"contact": "a@b.example"}},
    ("PATCH", "/v1/contact-requests/{request_id}"): {"json": {"status": "handled"}},
    ("POST", "/v1/knowledge-gaps/{gap_id}/approve"): {"json": {"answer": "Taken"}},
    ("POST", "/v1/projects/{project_id}/quality-cases"): {"json": {"question": "Taken?"}},
    ("POST", "/v1/projects/{project_id}/webhooks"): {"json": {"url": "https://example.com/hook"}},
    ("PATCH", "/v1/webhooks/{endpoint_id}"): {"json": {"active": False}},
}


# What a secret key may not do, even in its own project.
SIGNED_IN_ONLY = {
    ("DELETE", "/v1/projects/{project_id}"),
    ("POST", "/v1/projects/{project_id}/api-keys"),
    ("PATCH", "/v1/projects/{project_id}/api-keys/{key_id}"),
}
# Reads a publishable key from the header a secret key would use, so it needs a session.
READS_CANDIDATE_KEY = ("POST", "/v1/projects/{project_id}/api-keys/verify-publishable")


def id_routes(app: FastAPI) -> list[tuple[str, str]]:
    return [
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
        if "{" in path and (method.upper(), path) not in PUBLIC
    ]


async def sign_up(client: AsyncClient, email: str) -> dict[str, str]:
    """An account with a project and a secret key; the headers authenticate as either."""
    signed_up = await client.post(
        "/auth/signup", json={"email": email, "password": "sup3r-secret-pass"}
    )
    headers = {"Authorization": f"Bearer {signed_up.json()['access_token']}"}
    project = await client.post("/v1/projects", json={"name": email}, headers=headers)
    project_id = project.json()["id"]
    key = await client.post(
        f"/v1/projects/{project_id}/api-keys", json={"type": "secret"}, headers=headers
    )
    return {**headers, "X-API-Key": key.json()["key"], "project_id": project_id}


async def fill_project(project_id: str) -> dict[str, str]:
    """One row of everything a path can name."""
    async with session_module.get_session_factory()() as session:
        conversation = Conversation(project_id=project_id, visitor_id="visitor")
        session.add(conversation)
        await session.flush()
        rows: dict[str, Any] = {
            "source_id": IngestionSource(
                project_id=project_id, type="url_crawl", config={"url": "https://example.com"}
            ),
            "document_id": Document(project_id=project_id, title="Private"),
            "tag_id": Tag(project_id=project_id, name="private"),
            "message_id": Message(
                conversation_id=conversation.id, role="assistant", content="Private"
            ),
            "gap_id": FlaggedQuestion(
                project_id=project_id,
                question_text="Private?",
                normalized_text="private",
                draft_answer="Private",
            ),
            "case_id": QualityCase(project_id=project_id, question="Private?"),
            "run_id": QualityRun(project_id=project_id),
            "endpoint_id": WebhookEndpoint(
                project_id=project_id, url="https://example.com/private", secret="private"
            ),
        }
        session.add_all(rows.values())
        await session.flush()
        rows["request_id"] = ContactRequest(
            project_id=project_id,
            conversation_id=conversation.id,
            message_id=rows["message_id"].id,
            question_text="Private?",
            contact="private@example.com",
        )
        session.add(rows["request_id"])
        await session.commit()
        key_id = await session.scalar(select(ApiKey.id).where(ApiKey.project_id == project_id))
        assert key_id
        return {
            "project_id": project_id,
            "key_id": key_id,
            "conversation_id": conversation.id,
            "visitor_id": "visitor",
            **{name: row.id for name, row in rows.items()},
        }


async def database() -> dict[str, list[Any]]:
    async with session_module.get_session_factory()() as session:
        return {
            table.name: sorted(map(repr, (await session.execute(select(table))).all()))
            for table in Base.metadata.sorted_tables
        }


def answer(response: Response) -> tuple[int, Any]:
    return response.status_code, response.json()


@pytest.mark.parametrize("credentials", ["account and key", "key"])
async def test_another_accounts_ids_look_like_ids_that_do_not_exist(
    app: FastAPI, client: AsyncClient, credentials: str
) -> None:
    owner = await sign_up(client, "owner@example.com")
    ids = await fill_project(owner["project_id"])
    outsider = await sign_up(client, "outsider@example.com")
    outsider.pop("project_id")
    if credentials == "key":
        outsider.pop("Authorization")
    before = await database()

    routes = id_routes(app)
    assert len(routes) > 40
    failures = []
    for method, path in routes:
        names = re.findall(r"{(\w+)}", path)
        assert set(names) <= ids.keys(), f"{path} names an id that fill_project() does not create"
        unknown = {name: re.sub(r"[^_]+$", "0" * 24, ids[name]) for name in names}
        body = BODIES.get((method, path), {})
        theirs = await client.request(method, path.format(**ids), headers=outsider, **body)
        missing = await client.request(method, path.format(**unknown), headers=outsider, **body)
        signed_in_only = (method, path) in SIGNED_IN_ONLY or (method, path) == READS_CANDIDATE_KEY
        expected = 403 if credentials == "key" and signed_in_only else 404
        if theirs.status_code != expected or answer(theirs) != answer(missing):
            failures.append(f"{method} {path}: {answer(theirs)}, unknown id: {answer(missing)}")

    assert failures == []
    assert await database() == before


@pytest.mark.parametrize("path", ["/v1/conversations", "/v1/conversations/export"])
async def test_another_accounts_project_cannot_be_chosen_in_a_filter(
    client: AsyncClient, path: str
) -> None:
    owner = await sign_up(client, "owner@example.com")
    await fill_project(owner["project_id"])
    outsider = await sign_up(client, "outsider@example.com")
    outsider.pop("project_id")

    chosen = await client.get(path, params={"project_id": owner["project_id"]}, headers=outsider)
    missing = await client.get(path, params={"project_id": "proj_" + "0" * 24}, headers=outsider)
    theirs = await client.get(path, params={"project_id": owner["project_id"]}, headers=owner)

    assert chosen.status_code == 404
    assert answer(chosen) == answer(missing)
    assert theirs.status_code == 200
