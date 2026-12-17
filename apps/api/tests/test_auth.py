from httpx import AsyncClient


async def test_signup_returns_tokens_and_creates_organization(client: AsyncClient) -> None:
    response = await client.post(
        "/auth/signup",
        json={"email": "Founder@Example.com", "password": "sup3r-secret-pass"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["user"]["email"] == "founder@example.com"
    assert body["access_token"]
    assert body["refresh_token"]


async def test_signup_rejects_duplicate_email(client: AsyncClient) -> None:
    payload = {"email": "dupe@example.com", "password": "sup3r-secret-pass"}
    await client.post("/auth/signup", json=payload)
    response = await client.post("/auth/signup", json=payload)

    assert response.status_code == 409


async def test_signup_rejects_weak_password(client: AsyncClient) -> None:
    response = await client.post(
        "/auth/signup", json={"email": "weak@example.com", "password": "abcdefghijkl"}
    )

    assert response.status_code == 400


async def test_login_and_me_roundtrip(client: AsyncClient) -> None:
    await client.post(
        "/auth/signup", json={"email": "user@example.com", "password": "sup3r-secret-pass"}
    )

    login = await client.post(
        "/auth/login", json={"email": "user@example.com", "password": "sup3r-secret-pass"}
    )
    assert login.status_code == 200

    token = login.json()["access_token"]
    me = await client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "user@example.com"


async def test_login_rejects_bad_password(client: AsyncClient) -> None:
    await client.post(
        "/auth/signup", json={"email": "victim@example.com", "password": "sup3r-secret-pass"}
    )

    response = await client.post(
        "/auth/login", json={"email": "victim@example.com", "password": "wrong-password-1"}
    )
    assert response.status_code == 401


async def test_refresh_token_issues_new_access_token(client: AsyncClient) -> None:
    signup = await client.post(
        "/auth/signup", json={"email": "refresh@example.com", "password": "sup3r-secret-pass"}
    )
    refresh_token = signup.json()["refresh_token"]

    response = await client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert response.status_code == 200
    assert response.json()["access_token"]


async def test_access_token_rejected_as_refresh_token(client: AsyncClient) -> None:
    signup = await client.post(
        "/auth/signup", json={"email": "mixup@example.com", "password": "sup3r-secret-pass"}
    )

    response = await client.post(
        "/auth/refresh", json={"refresh_token": signup.json()["access_token"]}
    )
    assert response.status_code == 401


async def test_me_requires_authentication(client: AsyncClient) -> None:
    response = await client.get("/auth/me")
    assert response.status_code == 401


async def test_login_hashes_for_unknown_email(client: AsyncClient, monkeypatch: object) -> None:
    from src.security import passwords

    calls: list[str] = []
    monkeypatch.setattr(passwords, "verify_dummy", calls.append)  # type: ignore[attr-defined]

    response = await client.post(
        "/auth/login", json={"email": "nobody@example.com", "password": "whatever-123"}
    )

    assert response.status_code == 401
    assert calls == ["whatever-123"]


async def test_login_rejects_oversized_password(client: AsyncClient) -> None:
    response = await client.post(
        "/auth/login", json={"email": "nobody@example.com", "password": "x" * 5000}
    )
    assert response.status_code == 422


async def test_the_display_name_can_be_changed_and_cleared(authed_client: AsyncClient) -> None:
    renamed = await authed_client.patch("/auth/me", json={"display_name": "  王小明  "})
    assert renamed.status_code == 200
    assert renamed.json()["display_name"] == "王小明"

    cleared = await authed_client.patch("/auth/me", json={"display_name": ""})
    assert cleared.json()["display_name"] is None
    assert (await authed_client.get("/auth/me")).json()["display_name"] is None


async def test_changing_the_password_needs_the_current_one(authed_client: AsyncClient) -> None:
    wrong = await authed_client.post(
        "/auth/password",
        json={"current_password": "not-the-password", "new_password": "an0ther-long-pass"},
    )
    assert wrong.status_code == 400
    assert wrong.json()["detail"]["code"] == "wrong_password"

    changed = await authed_client.post(
        "/auth/password",
        json={"current_password": "sup3r-secret-pass", "new_password": "an0ther-long-pass"},
    )
    assert changed.status_code == 204

    old = await authed_client.post(
        "/auth/login", json={"email": "owner@example.com", "password": "sup3r-secret-pass"}
    )
    new = await authed_client.post(
        "/auth/login", json={"email": "owner@example.com", "password": "an0ther-long-pass"}
    )
    assert old.status_code == 401
    assert new.status_code == 200


async def test_a_new_password_must_be_strong(authed_client: AsyncClient) -> None:
    response = await authed_client.post(
        "/auth/password",
        json={"current_password": "sup3r-secret-pass", "new_password": "abcdefghijkl"},
    )
    assert response.status_code == 400


async def test_the_organization_name_can_be_changed(authed_client: AsyncClient) -> None:
    current = await authed_client.get("/auth/organization")
    assert current.status_code == 200
    assert current.json()["name"] == "owner workspace"

    renamed = await authed_client.patch("/auth/organization", json={"name": "中央大學資工系"})
    assert renamed.json() == {**current.json(), "name": "中央大學資工系"}
