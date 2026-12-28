import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@pytest.fixture(autouse=True)
def no_follow_up_suggestions(monkeypatch: pytest.MonkeyPatch) -> None:
    # The extra model call after each answer would shift what fake models record as their
    # last prompt. Tests of follow-up suggestions patch this again with their own fake.
    async def none(*args: object, **kwargs: object) -> list[str]:
        return []

    monkeypatch.setattr("src.api.routers.chat.suggest_follow_ups", none)


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    # One folder per run: the search backend is kept between tests and holds its files open.
    return tmp_path_factory.mktemp("data")


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> Iterator[None]:
    from src import storage
    from src.config import Settings, get_settings

    # Developer credentials and persistent databases must never configure unit tests.
    # Explicit _env_file fixtures and TEST_DATABASE_URL integration tests still work.
    setting_names = {name.casefold() for name in Settings.model_fields}
    for name in list(os.environ):
        if name.casefold() in setting_names:
            monkeypatch.delenv(name)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("JWT_SECRET", "test-secret-" + "0" * 48)
    monkeypatch.setenv("QUEUE_ENABLED", "false")
    monkeypatch.setenv("SEARCH_BACKEND", "sqlite_faiss")
    monkeypatch.setenv("RERANK_ENABLED", "false")
    # Tests of the evidence check turn it on; elsewhere it would add a model call per question.
    monkeypatch.setenv("EVIDENCE_CHECK_ENABLED", "false")
    monkeypatch.setenv("CONTEXTUAL_EMBEDDING_ENABLED", "false")
    # Uploads and indexes of tests must not land in the developer's ./data either.
    monkeypatch.setenv("FAISS_INDEX_DIR", str(data_dir / "indices"))
    monkeypatch.setattr(
        storage.LocalStorage.__init__, "__defaults__", (str(data_dir / "objects"),)
    )
    storage.get_storage.cache_clear()
    get_settings.cache_clear()
    from src.security.rate_limit import limiter

    limiter.reset()
    yield
    get_settings.cache_clear()
    storage.get_storage.cache_clear()


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    from src import events
    from src.db import session as session_module
    from src.main import create_app
    from src.search.factory import close_search_backend

    await session_module.dispose_engine()
    application = create_app()
    await session_module.migrate()
    yield application
    await events.finish()
    await close_search_backend()
    await session_module.dispose_engine()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


@pytest.fixture
async def authed_client(client: AsyncClient) -> AsyncClient:
    response = await client.post(
        "/auth/signup",
        json={"email": "owner@example.com", "password": "sup3r-secret-pass"},
    )
    client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
    return client
