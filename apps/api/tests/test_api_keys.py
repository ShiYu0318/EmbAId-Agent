from fastapi import FastAPI
from httpx import AsyncClient

from src.api.deps import KeyDep


def _mount_key_probe(app: FastAPI) -> str:
    path = "/test-key-probe"

    @app.get(path)
    async def probe(context: KeyDep) -> dict[str, str]:
        return {"project_id": context.project.id}

    return path


async def _create_project(client: AsyncClient, name: str = "keys") -> str:
    response = await client.post("/v1/projects", json={"name": name})
    return response.json()["id"]


async def _second_owner_headers(client: AsyncClient) -> dict[str, str]:
    response = await client.post(
        "/auth/signup",
        json={"email": "outsider@example.com", "password": "an0ther-secret-pass"},
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_create_key_returns_raw_key_once(authed_client: AsyncClient) -> None:
    project_id = await _create_project(authed_client)

    created = await authed_client.post(
        f"/v1/projects/{project_id}/api-keys", json={"type": "secret", "name": "server"}
    )

    assert created.status_code == 201
    body = created.json()
    raw = body["key"]
    assert raw.startswith("sk_")
    assert body["key_prefix"]
    assert raw.startswith(body["key_prefix"])
    assert "key_hash" not in body

    listed = await authed_client.get(f"/v1/projects/{project_id}/api-keys")
    assert listed.status_code == 200
    entry = listed.json()[0]
    assert "key" not in entry
    assert "key_hash" not in entry
    assert entry["key_prefix"] == body["key_prefix"]
    assert raw not in listed.text

    fetched = await authed_client.get(f"/v1/projects/{project_id}/api-keys")
    assert raw not in fetched.text


async def test_default_rate_limits_per_key_type(authed_client: AsyncClient) -> None:
    project_id = await _create_project(authed_client)

    secret = await authed_client.post(
        f"/v1/projects/{project_id}/api-keys", json={"type": "secret"}
    )
    publishable = await authed_client.post(
        f"/v1/projects/{project_id}/api-keys", json={"type": "publishable"}
    )
    sandbox = await authed_client.post(
        f"/v1/projects/{project_id}/api-keys", json={"type": "sandbox"}
    )

    assert secret.json()["rate_limit_per_minute"] == 200
    assert publishable.json()["rate_limit_per_minute"] == 20
    assert sandbox.json()["rate_limit_per_minute"] == 20


async def test_create_key_honours_explicit_rate_limit(authed_client: AsyncClient) -> None:
    project_id = await _create_project(authed_client)

    created = await authed_client.post(
        f"/v1/projects/{project_id}/api-keys",
        json={"type": "publishable", "rate_limit_per_minute": 5},
    )

    assert created.json()["rate_limit_per_minute"] == 5


async def test_create_key_rejects_unknown_type(authed_client: AsyncClient) -> None:
    project_id = await _create_project(authed_client)

    response = await authed_client.post(
        f"/v1/projects/{project_id}/api-keys", json={"type": "master"}
    )

    assert response.status_code == 422


async def test_key_authenticates_until_revoked(app: FastAPI, authed_client: AsyncClient) -> None:
    path = _mount_key_probe(app)
    project_id = await _create_project(authed_client)
    created = await authed_client.post(
        f"/v1/projects/{project_id}/api-keys", json={"type": "secret"}
    )
    raw = created.json()["key"]
    key_id = created.json()["id"]

    ok = await authed_client.get(path, headers={"X-API-Key": raw})
    assert ok.status_code == 200
    assert ok.json()["project_id"] == project_id

    revoked = await authed_client.delete(f"/v1/projects/{project_id}/api-keys/{key_id}")
    assert revoked.status_code == 204

    denied = await authed_client.get(path, headers={"X-API-Key": raw})
    assert denied.status_code == 401


async def test_revoked_key_is_kept_for_audit(authed_client: AsyncClient) -> None:
    project_id = await _create_project(authed_client)
    key_id = (
        await authed_client.post(f"/v1/projects/{project_id}/api-keys", json={"type": "sandbox"})
    ).json()["id"]

    await authed_client.delete(f"/v1/projects/{project_id}/api-keys/{key_id}")

    listed = await authed_client.get(f"/v1/projects/{project_id}/api-keys")
    entries = listed.json()
    assert len(entries) == 1
    assert entries[0]["id"] == key_id
    assert entries[0]["revoked_at"] is not None


async def test_update_key_metadata(authed_client: AsyncClient) -> None:
    project_id = await _create_project(authed_client)
    key_id = (
        await authed_client.post(
            f"/v1/projects/{project_id}/api-keys", json={"type": "publishable"}
        )
    ).json()["id"]

    response = await authed_client.patch(
        f"/v1/projects/{project_id}/api-keys/{key_id}",
        json={
            "name": "widget",
            "allowed_origins": ["https://example.com"],
            "rate_limit_per_minute": 60,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "widget"
    assert body["allowed_origins"] == ["https://example.com"]
    assert body["rate_limit_per_minute"] == 60
    assert "key" not in body


async def test_keys_are_scoped_to_project_owner(authed_client: AsyncClient) -> None:
    project_id = await _create_project(authed_client)
    key_id = (
        await authed_client.post(f"/v1/projects/{project_id}/api-keys", json={"type": "secret"})
    ).json()["id"]
    headers = await _second_owner_headers(authed_client)

    assert (
        await authed_client.get(f"/v1/projects/{project_id}/api-keys", headers=headers)
    ).status_code == 404
    assert (
        await authed_client.post(
            f"/v1/projects/{project_id}/api-keys", json={"type": "secret"}, headers=headers
        )
    ).status_code == 404
    assert (
        await authed_client.patch(
            f"/v1/projects/{project_id}/api-keys/{key_id}", json={"name": "x"}, headers=headers
        )
    ).status_code == 404
    assert (
        await authed_client.delete(f"/v1/projects/{project_id}/api-keys/{key_id}", headers=headers)
    ).status_code == 404


async def test_key_from_another_project_is_not_addressable(authed_client: AsyncClient) -> None:
    first_id = await _create_project(authed_client, "first")
    second_id = await _create_project(authed_client, "second")
    key_id = (
        await authed_client.post(f"/v1/projects/{first_id}/api-keys", json={"type": "secret"})
    ).json()["id"]

    response = await authed_client.patch(
        f"/v1/projects/{second_id}/api-keys/{key_id}", json={"name": "x"}
    )

    assert response.status_code == 404


async def test_unknown_key_is_rejected(app: FastAPI, authed_client: AsyncClient) -> None:
    path = _mount_key_probe(app)

    assert (await authed_client.get(path)).status_code == 401
    assert (await authed_client.get(path, headers={"X-API-Key": "nope"})).status_code == 401
    assert (
        await authed_client.get(path, headers={"X-API-Key": "sk_does_not_exist"})
    ).status_code == 401


async def test_verify_widget_key_accepts_only_active_publishable_key_for_owned_project(
    client: AsyncClient, authed_client: AsyncClient
) -> None:
    project_id = await _create_project(authed_client)
    other_project_id = await _create_project(authed_client, "other")
    path = f"/v1/projects/{project_id}/api-keys/verify-publishable"

    async def make_key(project: str, kind: str) -> dict:
        response = await authed_client.post(
            f"/v1/projects/{project}/api-keys",
            json={"type": kind, "allowed_origins": ["https://shop.example"]},
        )
        assert response.status_code == 201
        return response.json()

    valid = await make_key(project_id, "publishable")
    other = await make_key(other_project_id, "publishable")
    sandbox = await make_key(project_id, "sandbox")
    secret = await make_key(project_id, "secret")
    headers = {"X-API-Key": valid["key"]}

    response = await authed_client.post(path, headers=headers)
    assert response.status_code == 200
    assert response.json()["id"] == valid["id"]
    assert response.json()["allowed_origins"] == ["https://shop.example"]
    assert "key" not in response.json() and "key_hash" not in response.json()
    assert valid["key"] not in response.text

    for raw in (valid["key"] + "wrong", other["key"], sandbox["key"], secret["key"]):
        response = await authed_client.post(path, headers={"X-API-Key": raw})
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "invalid_publishable_key"
        assert raw not in response.text

    outsider = await _second_owner_headers(client)
    response = await client.post(path, headers={**outsider, **headers})
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"

    revoked = await authed_client.delete(f"/v1/projects/{project_id}/api-keys/{valid['id']}")
    assert revoked.status_code == 204
    response = await authed_client.post(path, headers=headers)
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "invalid_publishable_key"


async def test_publishable_key_origin_check_accepts_allowed_native_app_id(
    app: FastAPI, authed_client: AsyncClient
) -> None:
    path = _mount_key_probe(app)
    project_id = await _create_project(authed_client)
    created = await authed_client.post(
        f"/v1/projects/{project_id}/api-keys",
        json={
            "type": "publishable",
            "allowed_origins": [
                {"type": "website", "value": "https://shop.example"},
                {"type": "app", "value": "com.example.app"},
            ],
        },
    )
    assert created.status_code == 201
    key = {"X-API-Key": created.json()["key"]}

    allowed = await authed_client.get(path, headers={**key, "X-App-Id": "com.example.app"})
    assert allowed.status_code == 200
    assert allowed.json()["project_id"] == project_id

    for headers in ({}, {"X-App-Id": "com.example.other"}, {"Origin": "https://evil.example"}):
        response = await authed_client.get(path, headers={**key, **headers})
        assert response.status_code == 403
