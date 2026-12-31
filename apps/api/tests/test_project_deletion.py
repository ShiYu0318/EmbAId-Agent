from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.engine import Connection

from src.db import session as session_module
from src.db.models import (
    ApiKey,
    Base,
    ContactRequest,
    Conversation,
    CrawlIndexJob,
    CrawlProgress,
    Document,
    DocumentChunk,
    DocumentTag,
    FlaggedQuestion,
    IngestionSource,
    Message,
    QualityCase,
    QualityResult,
    QualityRun,
    Tag,
    TokenUsage,
    WebhookDelivery,
    WebhookEndpoint,
)
from src.search.base import IndexedChunk
from src.search.factory import set_search_backend
from src.storage import LocalStorage, S3Storage, StorageKeyError
from tests.fakes import FakeSearchBackend

OWNED = (
    ApiKey,
    ContactRequest,
    Conversation,
    CrawlIndexJob,
    CrawlProgress,
    Document,
    DocumentChunk,
    DocumentTag,
    FlaggedQuestion,
    IngestionSource,
    Message,
    QualityCase,
    QualityResult,
    QualityRun,
    Tag,
    TokenUsage,
    WebhookDelivery,
    WebhookEndpoint,
)


@pytest.fixture
def backend() -> Any:
    fake = FakeSearchBackend()
    set_search_backend(fake)
    yield fake
    set_search_backend(None)


@pytest.fixture
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LocalStorage:
    local = LocalStorage(str(tmp_path / "objects"))
    monkeypatch.setattr("src.api.routers.projects.get_storage", lambda: local)
    return local


async def _fill(project_id: str, backend: FakeSearchBackend, storage: LocalStorage) -> str:
    """Give the project one row in every table that hangs off it, an index entry and a file."""
    async with session_module.session_scope() as session:
        source = IngestionSource(project_id=project_id, type="url_crawl")
        tag = Tag(project_id=project_id, name="t")
        conversation = Conversation(project_id=project_id)
        endpoint = WebhookEndpoint(project_id=project_id, url="https://example.com", secret="s")
        case = QualityCase(project_id=project_id, question="q")
        run = QualityRun(project_id=project_id)
        session.add_all([source, tag, conversation, endpoint, case, run])
        await session.flush()
        document = Document(project_id=project_id, source_id=source.id, title="Guide")
        message = Message(conversation_id=conversation.id, role="assistant", content="private")
        session.add_all([document, message])
        await session.flush()
        key = f"{project_id}/{document.id}/guide.txt"
        document.storage_key = key
        session.add_all(
            [
                ApiKey(project_id=project_id, type="public", key_hash=project_id, key_prefix="p"),
                CrawlProgress(source_id=source.id, run_id=source.id[:36]),
                CrawlIndexJob(
                    source_id=source.id, run_id=source.id[:36], document_id=document.id
                ),
                DocumentChunk(document_id=document.id, project_id=project_id, content="text"),
                DocumentTag(document_id=document.id, tag_id=tag.id),
                FlaggedQuestion(project_id=project_id, question_text="q", normalized_text="q"),
                message,
                WebhookDelivery(endpoint_id=endpoint.id, event="e"),
                TokenUsage(project_id=project_id, month="2026-12"),
                QualityResult(run_id=run.id, case_id=case.id, question="q", expected="answer"),
                ContactRequest(
                    project_id=project_id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    question_text="q",
                    contact="visitor@example.com",
                ),
            ]
        )
        document_id = document.id
    await backend.upsert(
        [
            IndexedChunk(
                chunk_id=f"chunk_{project_id}",
                project_id=project_id,
                document_id=document_id,
                text="text",
                embedding=[1.0],
            )
        ]
    )
    await storage.put(key, b"text", "text/plain")
    return key


async def _counts() -> dict[str, int]:
    async with session_module.session_scope() as session:
        return {
            model.__tablename__: await session.scalar(select(func.count()).select_from(model)) or 0
            for model in OWNED
        }


def test_every_table_below_a_project_is_checked() -> None:
    outside = {"users", "organizations", "projects"}

    assert {model.__tablename__ for model in OWNED} == set(Base.metadata.tables) - outside


async def test_deleting_a_project_removes_its_rows_index_and_files_only(
    authed_client: AsyncClient, backend: FakeSearchBackend, storage: LocalStorage
) -> None:
    doomed, kept = [
        (await authed_client.post("/v1/projects", json={"name": name})).json()["id"]
        for name in ("doomed", "kept")
    ]
    await _fill(doomed, backend, storage)
    kept_key = await _fill(kept, backend, storage)
    assert set((await _counts()).values()) == {2}

    assert (await authed_client.delete(f"/v1/projects/{doomed}")).status_code == 204

    assert await _counts() == {model.__tablename__: 1 for model in OWNED}
    assert not await backend.vector_search(doomed, [1.0], 5)
    assert await backend.vector_search(kept, [1.0], 5)
    assert [path.name for path in storage.root.iterdir()] == [kept]
    assert await storage.get(kept_key) == b"text"


async def test_another_owner_cannot_remove_the_index_or_files(
    authed_client: AsyncClient, backend: FakeSearchBackend, storage: LocalStorage
) -> None:
    project = (await authed_client.post("/v1/projects", json={"name": "mine"})).json()["id"]
    key = await _fill(project, backend, storage)
    other = await authed_client.post(
        "/auth/signup", json={"email": "intruder@example.com", "password": "an0ther-secret-pass"}
    )
    headers = {"Authorization": f"Bearer {other.json()['access_token']}"}

    response = await authed_client.delete(f"/v1/projects/{project}", headers=headers)

    assert response.status_code == 404
    assert await backend.vector_search(project, [1.0], 5)
    assert await storage.get(key) == b"text"


async def test_a_failed_cleanup_keeps_the_project_so_it_can_be_deleted_again(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,
    storage: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = (await authed_client.post("/v1/projects", json={"name": "retry"})).json()["id"]
    await _fill(project, backend, storage)

    async def unavailable(prefix: str) -> None:
        raise OSError("storage is down")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "delete_prefix", unavailable)
        with pytest.raises(OSError, match="storage is down"):
            await authed_client.delete(f"/v1/projects/{project}")
    assert (await authed_client.get(f"/v1/projects/{project}")).status_code == 200

    assert (await authed_client.delete(f"/v1/projects/{project}")).status_code == 204
    assert set((await _counts()).values()) == {0}


@pytest.fixture
async def file_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    from src.config import get_settings

    await session_module.dispose_engine()
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
    get_settings.cache_clear()
    yield session_module.get_engine()
    await session_module.dispose_engine()


async def test_migrations_run_without_foreign_keys_and_connections_with_them(
    file_engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Rebuilding a table drops the old one, and with foreign keys on that deletes its children.
    seen: list[Any] = []
    upgrade = session_module._upgrade_to_head

    def record(conn: Connection) -> None:
        seen.append(conn.exec_driver_sql("PRAGMA foreign_keys").scalar())
        upgrade(conn)

    monkeypatch.setattr(session_module, "_upgrade_to_head", record)
    await session_module.migrate()

    assert seen == [0]
    async with file_engine.connect() as first, file_engine.connect() as second:
        for connection in (first, second):
            assert (await connection.exec_driver_sql("PRAGMA foreign_keys")).scalar() == 1


async def test_a_failed_migration_is_rolled_back_and_turns_foreign_keys_on_again(
    file_engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(conn: Connection) -> None:
        conn.exec_driver_sql("CREATE TABLE half_done (id INTEGER)")
        raise RuntimeError("broken migration")

    monkeypatch.setattr(session_module, "_upgrade_to_head", fail)
    with pytest.raises(RuntimeError, match="broken migration"):
        await session_module.migrate()

    async with file_engine.connect() as connection:
        assert (await connection.exec_driver_sql("PRAGMA foreign_keys")).scalar() == 1
        tables = await connection.exec_driver_sql("SELECT name FROM sqlite_master")
        assert "half_done" not in tables.scalars().all()


async def test_local_storage_removes_one_folder_and_never_the_root(tmp_path: Path) -> None:
    storage = LocalStorage(str(tmp_path / "objects"))
    await storage.put("proj_1/doc/a.txt", b"a", "text/plain")
    await storage.put("proj_12/doc/b.txt", b"b", "text/plain")

    await storage.delete_prefix("proj_1/")
    await storage.delete_prefix("proj_1/")

    assert await storage.get("proj_12/doc/b.txt") == b"b"
    assert not (storage.root / "proj_1").exists()
    for unsafe in ("", "/", ".", "../", "proj_1/../"):
        with pytest.raises(StorageKeyError):
            await storage.delete_prefix(unsafe)
    assert storage.root.exists()


async def test_s3_storage_removes_every_page_below_the_prefix() -> None:
    removed: list[str] = []
    prefixes: list[str] = []

    def paginate(*, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        prefixes.append(Prefix)
        return [{"Contents": [{"Key": "proj_1/a"}]}, {"Contents": [{"Key": "proj_1/b"}]}, {}]

    storage = S3Storage.__new__(S3Storage)
    storage.bucket = "bucket"
    storage.client = SimpleNamespace(
        get_paginator=lambda name: SimpleNamespace(paginate=paginate),
        delete_object=lambda *, Bucket, Key: removed.append(Key),
    )

    await storage.delete_prefix("proj_1/")
    assert prefixes == ["proj_1/"]
    assert removed == ["proj_1/a", "proj_1/b"]

    with pytest.raises(StorageKeyError):
        await storage.delete_prefix("")
