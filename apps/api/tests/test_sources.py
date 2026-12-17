import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from io import BytesIO
from zipfile import ZipFile

import pytest
from httpx import AsyncClient

from src.db.models import Document
from src.db.session import session_scope
from src.ingestion import jobs, runtime, status
from src.providers.registry import ProviderNotConfiguredError
from src.search.factory import set_search_backend
from tests.fakes import FakeEmbeddings, FakeSearchBackend


@pytest.fixture
def ingestion_env() -> Iterator[FakeSearchBackend]:
    backend = FakeSearchBackend()
    set_search_backend(backend)
    runtime.set_overrides(
        search_backend=backend, embeddings=FakeEmbeddings(), chat_model=None, storage=None
    )
    yield backend
    runtime.clear_overrides()
    set_search_backend(None)


async def _project(client: AsyncClient) -> str:
    response = await client.post("/v1/projects", json={"name": "KB"})
    return response.json()["id"]


async def test_upload_indexes_document_and_chunks(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)

    response = await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={
            "file": (
                "policy.txt",
                "本公司提供三十天內免費退貨。退貨需保持商品完整。".encode(),
                "text/plain",
            )
        },
    )

    assert response.status_code == 201
    document_id = response.json()["document_id"]

    detail = await authed_client.get(f"/v1/documents/{document_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "ready"
    assert body["chunk_count"] > 0
    assert len(ingestion_env.chunks) == body["chunk_count"]


async def test_upload_indexes_each_passage_under_its_page_title(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)
    embedded: list[str] = []
    embeddings = FakeEmbeddings()
    original = embeddings.aembed_documents

    async def record(texts: list[str]) -> list[list[float]]:
        embedded.extend(texts)
        return await original(texts)

    embeddings.aembed_documents = record  # type: ignore[method-assign]
    runtime.set_overrides(embeddings=embeddings)

    response = await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={
            "file": ("notice.txt", "申請期限為一月十五日，請送交生輔組。".encode(), "text/plain")
        },
        data={"title": "健鼎獎學金公告"},
    )
    document_id = response.json()["document_id"]

    # Search and embedding see the title, so a question naming the scholarship finds a
    # passage that never repeats its name; the stored passage stays as written.
    [indexed] = ingestion_env.chunks.values()
    assert indexed.text == "健鼎獎學金公告\n申請期限為一月十五日，請送交生輔組。"
    assert embedded == [indexed.text]
    detail = await authed_client.get(f"/v1/documents/{document_id}")
    assert [chunk["content"] for chunk in detail.json()["chunks"]] == [
        "申請期限為一月十五日，請送交生輔組。"
    ]


async def test_upload_rejects_empty_file(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)

    response = await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={"file": ("empty.txt", b"", "text/plain")},
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "empty_file"


@pytest.mark.parametrize(
    ("filename", "content_type"), [("image.png", "image/png"), ("page.html", "text/html")]
)
async def test_upload_rejects_unsupported_format_without_creating_document(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend, filename: str, content_type: str
) -> None:
    project_id = await _project(authed_client)
    documents_url = f"/v1/projects/{project_id}/documents"
    response = await authed_client.post(
        f"{documents_url}/upload",
        files={"file": (filename, b"content", content_type)},
    )

    assert response.status_code == 415
    assert response.json()["detail"]["code"] == "unsupported_document_format"
    assert (await authed_client.get(documents_url)).json() == []
    assert not ingestion_env.chunks


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [
        ("policy.docx", "application/octet-stream"),
        ("policy", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ],
)
async def test_upload_indexes_docx_using_extension_or_mime_type(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend, filename: str, content_type: str
) -> None:
    project_id = await _project(authed_client)
    content = BytesIO()
    with ZipFile(content, "w") as document:
        document.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Plain Docx policy text.</w:t></w:r></w:p></w:body>"
            "</w:document>",
        )
    response = await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={"file": (filename, content.getvalue(), content_type)},
    )

    assert response.status_code == 201
    detail = await authed_client.get(f"/v1/documents/{response.json()['document_id']}")
    assert detail.json()["status"] == "ready"
    assert detail.json()["title"] == filename
    assert ingestion_env.chunks


async def test_freshly_indexed_document_is_not_stale(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)
    await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={"file": ("a.txt", "內容測試段落。".encode(), "text/plain")},
    )

    listing = await authed_client.get(f"/v1/projects/{project_id}/documents")

    assert listing.json()[0]["is_stale"] is False


async def test_aged_document_is_stale_until_verified(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    from datetime import UTC, datetime, timedelta

    from src.db.models import Document
    from src.db.session import session_scope

    project_id = await _project(authed_client)
    upload = await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={"file": ("a.txt", "內容測試段落。".encode(), "text/plain")},
    )
    document_id = upload.json()["document_id"]

    async with session_scope() as session:
        document = await session.get(Document, document_id)
        assert document is not None
        document.last_verified_at = datetime.now(UTC) - timedelta(days=400)

    listing = await authed_client.get(f"/v1/projects/{project_id}/documents")
    assert listing.json()[0]["is_stale"] is True

    stale_only = await authed_client.get(
        f"/v1/projects/{project_id}/documents", params={"stale_only": True}
    )
    assert len(stale_only.json()) == 1

    verified = await authed_client.post(f"/v1/documents/{document_id}/verify")
    assert verified.status_code == 200
    assert verified.json()["is_stale"] is False


async def test_document_that_never_indexed_is_not_counted_as_stale(
    authed_client: AsyncClient,
) -> None:
    from src.db.models import Document
    from src.db.session import session_scope

    project_id = await _project(authed_client)
    async with session_scope() as session:
        session.add(Document(project_id=project_id, title="scanned.pdf", status="failed"))

    listing = await authed_client.get(f"/v1/projects/{project_id}/documents")
    stale_only = await authed_client.get(
        f"/v1/projects/{project_id}/documents", params={"stale_only": True}
    )
    analytics = await authed_client.get(f"/v1/projects/{project_id}/analytics")

    assert listing.json()[0]["is_stale"] is False
    assert stale_only.json() == []
    assert analytics.json()["stale_documents"] == 0


async def test_delete_document_removes_index_entries(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)
    upload = await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={"file": ("b.txt", "另一份文件的內容。".encode(), "text/plain")},
    )
    document_id = upload.json()["document_id"]
    assert ingestion_env.chunks

    response = await authed_client.delete(f"/v1/documents/{document_id}")

    assert response.status_code == 204
    assert ingestion_env.chunks == {}


async def test_create_url_source_requires_url(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)

    response = await authed_client.post(
        f"/v1/projects/{project_id}/sources", json={"type": "url_crawl", "config": {}}
    )

    assert response.status_code == 400


async def test_source_config_secrets_are_redacted(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)

    response = await authed_client.post(
        f"/v1/projects/{project_id}/sources",
        json={"type": "notion", "config": {"token": "secret-token-value"}},
    )

    assert response.status_code == 201
    assert response.json()["config"]["token"] == "***"


async def test_delete_source_cascades_to_documents_and_vectors(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    from src.db.models import Document, DocumentChunk, IngestionSource
    from src.db.session import session_scope
    from src.search.base import IndexedChunk

    project_id = await _project(authed_client)

    async with session_scope() as session:
        source = IngestionSource(
            project_id=project_id,
            type="url_crawl",
            config={"url": "https://example.com"},
            status="ready",
        )
        session.add(source)
        await session.flush()
        source_id = source.id

        document = Document(
            project_id=project_id,
            source_id=source.id,
            title="page",
            url="https://example.com/a",
            status="ready",
        )
        session.add(document)
        await session.flush()
        document_id = document.id

        chunk = DocumentChunk(
            document_id=document.id,
            project_id=project_id,
            content="爬取到的子頁內容。",
            ordinal=0,
        )
        session.add(chunk)
        await session.flush()
        await ingestion_env.upsert(
            [
                IndexedChunk(
                    chunk_id=chunk.id,
                    project_id=project_id,
                    document_id=document.id,
                    text=chunk.content,
                    embedding=FakeEmbeddings().embed_query(chunk.content),
                )
            ]
        )

    assert ingestion_env.chunks

    response = await authed_client.delete(f"/v1/sources/{source_id}")
    assert response.status_code == 204

    async with session_scope() as session:
        assert await session.get(Document, document_id) is None
    assert ingestion_env.chunks == {}


async def test_documents_are_scoped_to_owner(
    authed_client: AsyncClient, client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)
    upload = await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={"file": ("c.txt", "私密內容。".encode(), "text/plain")},
    )
    document_id = upload.json()["document_id"]

    other = await client.post(
        "/auth/signup", json={"email": "intruder@example.com", "password": "sup3r-secret-pass"}
    )
    headers = {"Authorization": f"Bearer {other.json()['access_token']}"}

    response = await client.get(f"/v1/documents/{document_id}", headers=headers)
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ("fetch", "Could not read the source"),
        ("parse", "Could not extract text"),
        ("embed", "Check the API key"),
        ("store", "Check the database and vector store"),
    ],
)
async def test_upload_failure_is_persisted_and_serialized(
    authed_client: AsyncClient,
    ingestion_env: FakeSearchBackend,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    expected: str,
) -> None:
    class RejectedRequest(RuntimeError):
        status_code = 401

    async def fail(*args, **kwargs):
        raise RejectedRequest("private-provider-token")

    if step == "fetch":
        monkeypatch.setattr(runtime.storage({}), "get", fail)
    elif step == "embed":
        monkeypatch.setattr(runtime.embeddings({}, None), "aembed_documents", fail)
    elif step == "store":
        monkeypatch.setattr(ingestion_env, "upsert", fail)

    project_id = await _project(authed_client)
    upload = await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={"file": ("broken.pdf", b"%PDF-1.4\ninvalid", "application/pdf")}
        if step == "parse"
        else {"file": ("guide.txt", b"Readable source", "text/plain")},
    )
    assert upload.status_code == 201
    document_id = upload.json()["document_id"]
    detail = (await authed_client.get(f"/v1/documents/{document_id}")).json()
    assert detail["status"] == "failed"
    assert detail["current_step"] is None
    assert detail["failed_step"] == step
    assert expected in detail["error"]
    assert "private-provider-token" not in detail["error"]
    assert detail["chunk_count"] == 0


async def test_upload_timeout_and_orphan_recovery(
    authed_client: AsyncClient,
    ingestion_env: FakeSearchBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = await _project(authed_client)
    entered = asyncio.Event()

    async def hang(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime.storage({}), "get", hang)
    # The timeout also covers the job's first queries. Firing during one on a slow runner cancels
    # the only in-memory SQLite connection, and its replacement is an empty database.
    monkeypatch.setattr(status, "JOB_TIMEOUT_SECONDS", 1.5)
    upload = await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={"file": ("guide.txt", b"Readable source", "text/plain")},
    )
    assert entered.is_set()
    document_id = upload.json()["document_id"]
    detail = (await authed_client.get(f"/v1/documents/{document_id}")).json()
    assert detail["failed_step"] == "fetch"
    assert "timed out" in detail["error"]

    async with session_scope() as session:
        document = await session.get(Document, document_id)
        assert document is not None
        document.status = "processing"
        document.ingestion_step = "embed"
        document.ingestion_deadline = datetime.now(UTC) - timedelta(minutes=1)
    await status.recover_stale_jobs()
    detail = (await authed_client.get(f"/v1/documents/{document_id}")).json()
    assert detail["status"] == "failed"
    assert detail["failed_step"] == "embed"
    assert detail["error"] == status.EXPIRED

    async with session_scope() as session:
        document = await session.get(Document, document_id)
        assert document is not None
        document.ingestion_step = None
        document.error = "RuntimeError: private-provider-token"
    detail = (await authed_client.get(f"/v1/documents/{document_id}")).json()
    assert detail["failed_step"] is None
    assert "Retry ingestion" in detail["error"]
    assert "private-provider-token" not in detail["error"]


async def test_stale_job_cannot_write_after_its_claim_is_taken_over(
    authed_client: AsyncClient,
    ingestion_env: FakeSearchBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = await _project(authed_client)
    upload = await authed_client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={"file": ("guide.txt", b"Readable source", "text/plain")},
    )
    document_id = upload.json()["document_id"]

    storage = runtime.storage({})
    read = storage.get
    gates = [asyncio.Event(), asyncio.Event()]
    entered = [asyncio.Event(), asyncio.Event()]
    calls = 0

    async def gated_get(key: str) -> bytes:
        nonlocal calls
        index = calls
        calls += 1
        entered[index].set()
        await gates[index].wait()
        return await read(key)

    monkeypatch.setattr(storage, "get", gated_get)
    # Both claims land on the same deadline, which a timestamp-based lease cannot tell apart.
    same_tick = datetime.now(UTC) + timedelta(minutes=5)
    monkeypatch.setattr(status, "deadline", lambda: same_tick)

    stale = asyncio.create_task(jobs.ingest_document({}, document_id, True))
    current: asyncio.Task[dict[str, object]] | None = None
    try:
        async with asyncio.timeout(10):
            await entered[0].wait()
            async with session_scope() as session:
                document = await session.get(Document, document_id)
                assert document is not None
                stale_lease = document.ingestion_lease
                document.ingestion_deadline = datetime.now(UTC) - timedelta(minutes=1)
            await status.recover_stale_jobs()

            current = asyncio.create_task(jobs.ingest_document({}, document_id, True))
            await entered[1].wait()
            async with session_scope() as session:
                document = await session.get(Document, document_id)
                assert document is not None
                assert document.status == "processing"
                assert document.ingestion_lease not in (None, stale_lease)
                # SQLite returns naive datetimes; both claims still share the same deadline.
                assert document.ingestion_deadline.replace(tzinfo=UTC) == same_tick

            gates[0].set()
            outcome = await stale
            assert outcome["status"] == "failed"
            async with session_scope() as session:
                document = await session.get(Document, document_id)
                assert document is not None
                assert (document.status, document.ingestion_step, document.error) == (
                    "processing",
                    "fetch",
                    None,
                )

            gates[1].set()
            assert (await current)["status"] == "ready"
            async with session_scope() as session:
                document = await session.get(Document, document_id)
                assert document is not None
                assert document.status == "ready"
                assert (document.ingestion_lease, document.ingestion_deadline) == (None, None)
    finally:
        for gate in gates:
            gate.set()
        await asyncio.gather(stale, *([current] if current else []), return_exceptions=True)


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (ProviderNotConfiguredError("secret-value"), "provider is not configured"),
        (TimeoutError("secret-value"), "timed out"),
        (ConnectionError("secret-value"), "network connection"),
    ],
)
def test_embedding_errors_share_only_safe_guidance(exc: Exception, expected: str) -> None:
    message = status.failure_message("embed", exc)
    assert expected in message
    assert "secret-value" not in message
