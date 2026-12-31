"""A secret key manages the project it was made for, as the SDK and the README promise."""

from typing import Any

import pytest
from httpx import AsyncClient

from tests.test_route_isolation import fill_project, sign_up


async def owner_and_key(client: AsyncClient) -> tuple[dict[str, str], dict[str, str], str]:
    """The account's headers, the headers of its secret key alone, and the project."""
    signed_up = await sign_up(client, "owner@example.com")
    project_id = signed_up["project_id"]
    return (
        {"Authorization": signed_up["Authorization"]},
        {"X-API-Key": signed_up["X-API-Key"]},
        project_id,
    )


async def test_a_secret_key_reads_everything_in_its_project(client: AsyncClient) -> None:
    _, key, project_id = await owner_and_key(client)
    ids = await fill_project(project_id)

    for path in (
        "/v1/project-templates",
        "/v1/webhook-events",
        *(
            f"/v1/projects/{project_id}{rest}"
            for rest in (
                "",
                "/widget-config",
                "/generated-questions",
                "/api-keys",
                "/sources",
                "/documents",
                "/tags",
                "/knowledge-gaps",
                "/analytics",
                "/webhooks",
            )
        ),
        f"/v1/documents/{ids['document_id']}",
        f"/v1/sources/{ids['source_id']}",
        f"/v1/webhooks/{ids['endpoint_id']}/deliveries",
        f"/v1/conversations/{ids['conversation_id']}",
        f"/v1/conversations?project_id={project_id}",
        f"/v1/conversations/export?project_id={project_id}",
    ):
        response = await client.get(path, headers=key)
        assert response.status_code == 200, f"{path}: {response.text}"


async def test_a_secret_key_changes_its_project(client: AsyncClient) -> None:
    _, key, project_id = await owner_and_key(client)
    ids = await fill_project(project_id)
    calls: list[tuple[str, str, Any, int]] = [
        ("PATCH", f"/v1/projects/{project_id}", {"name": "Renamed"}, 200),
        ("PUT", f"/v1/projects/{project_id}/widget-config", {"greeting": "Hi"}, 200),
        ("POST", f"/v1/projects/{project_id}/tags", {"name": "new"}, 201),
        ("PUT", f"/v1/documents/{ids['document_id']}/tags", {"tag_ids": [ids["tag_id"]]}, 200),
        ("POST", f"/v1/documents/{ids['document_id']}/verify", None, 200),
        ("PATCH", f"/v1/webhooks/{ids['endpoint_id']}", {"active": False}, 200),
        ("DELETE", f"/v1/knowledge-gaps/{ids['gap_id']}", None, 204),
        ("DELETE", f"/v1/conversations/{ids['conversation_id']}", None, 204),
        ("DELETE", f"/v1/documents/{ids['document_id']}", None, 204),
    ]
    for method, path, body, expected in calls:
        response = await client.request(method, path, json=body, headers=key)
        assert response.status_code == expected, f"{method} {path}: {response.text}"


async def test_a_secret_key_lists_only_its_own_project(client: AsyncClient) -> None:
    owner, key, project_id = await owner_and_key(client)
    # Another project of the same account: a key does not reach it either.
    other = await client.post("/v1/projects", json={"name": "Other"}, headers=owner)
    other_id = other.json()["id"]

    assert [row["id"] for row in (await client.get("/v1/projects", headers=key)).json()] == [
        project_id
    ]
    assert len((await client.get("/v1/projects", headers=owner)).json()) == 2
    assert (await client.get(f"/v1/projects/{other_id}", headers=key)).status_code == 404
    ids = await fill_project_without_key(other_id)
    assert (await client.get(f"/v1/documents/{ids}", headers=key)).status_code == 404


async def fill_project_without_key(project_id: str) -> str:
    from src.db.models import Document
    from src.db.session import session_scope

    async with session_scope() as session:
        document = Document(project_id=project_id, title="Private")
        session.add(document)
        await session.flush()
        return document.id


async def test_a_secret_key_cannot_make_keys_or_touch_the_account(client: AsyncClient) -> None:
    owner, key, project_id = await owner_and_key(client)
    keys = (await client.get(f"/v1/projects/{project_id}/api-keys", headers=owner)).json()

    for method, path, body in (
        ("POST", "/v1/projects", {"name": "New"}),
        ("DELETE", f"/v1/projects/{project_id}", None),
        ("POST", f"/v1/projects/{project_id}/api-keys", {"type": "secret"}),
        (
            "PATCH",
            f"/v1/projects/{project_id}/api-keys/{keys[0]['id']}",
            {"rate_limit_per_minute": 9999},
        ),
        ("GET", "/auth/me", None),
        ("GET", "/auth/organization", None),
        ("GET", "/v1/system/status", None),
    ):
        response = await client.request(method, path, json=body, headers=key)
        assert response.status_code == 403, f"{method} {path}: {response.text}"
        assert response.json()["detail"]["code"] == "forbidden"

    assert (
        await client.get(f"/v1/projects/{project_id}/api-keys", headers=owner)
    ).json() == keys


async def test_a_revoked_or_unknown_secret_key_is_refused(client: AsyncClient) -> None:
    owner, key, project_id = await owner_and_key(client)
    keys = (await client.get(f"/v1/projects/{project_id}/api-keys", headers=key)).json()
    # A key may retire itself, for a deployment that rotates its own keys.
    path = f"/v1/projects/{project_id}/api-keys/{keys[0]['id']}"
    assert (await client.delete(path, headers=key)).status_code == 204

    for headers in (key, {"X-API-Key": "sk_" + "a" * 43}):
        response = await client.get(f"/v1/projects/{project_id}/documents", headers=headers)
        assert response.status_code == 401


@pytest.mark.parametrize("key_type", ["publishable", "sandbox"])
async def test_browser_keys_do_not_manage(client: AsyncClient, key_type: str) -> None:
    owner, _, project_id = await owner_and_key(client)
    created = await client.post(
        f"/v1/projects/{project_id}/api-keys", json={"type": key_type}, headers=owner
    )
    key = {"X-API-Key": created.json()["key"]}

    response = await client.get(f"/v1/projects/{project_id}/documents", headers=key)
    assert response.status_code == 403


async def test_a_bad_token_is_not_replaced_by_the_key_beside_it(client: AsyncClient) -> None:
    _, key, project_id = await owner_and_key(client)
    headers = {**key, "Authorization": "Bearer expired"}

    response = await client.get(f"/v1/projects/{project_id}/documents", headers=headers)
    assert response.status_code == 401
