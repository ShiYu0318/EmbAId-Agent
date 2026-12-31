from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from src.search.base import IndexedChunk, SearchBackend
from src.search.factory import get_search_backend, set_search_backend
from src.search.sqlite_faiss import SqliteFaissBackend
from src.search.sqlite_vec import SqliteVecBackend

HOURS = "台北門市的營業時間是早上九點到晚上六點"
RETURNS = "退貨政策需要在七天內提出申請"
OTHER_PROJECT = "另一個專案的機密營業資料"


@pytest.fixture(params=["sqlite_faiss", "sqlite_vec"])
async def backend(tmp_path: Path, request: pytest.FixtureRequest) -> AsyncIterator[SearchBackend]:
    instance: SqliteFaissBackend | SqliteVecBackend
    if request.param == "sqlite_vec":
        pytest.importorskip("sqlite_vec")
        instance = SqliteVecBackend(tmp_path / "indices")
    else:
        instance = SqliteFaissBackend(tmp_path / "indices")
    yield instance
    await instance.aclose()


def chunk(
    chunk_id: str,
    project_id: str,
    document_id: str,
    text: str,
    embedding: list[float],
) -> IndexedChunk:
    return IndexedChunk(
        chunk_id=chunk_id,
        project_id=project_id,
        document_id=document_id,
        text=text,
        embedding=embedding,
    )


async def seed(backend: SearchBackend) -> None:
    await backend.upsert(
        [
            chunk("c1", "proj_a", "doc_1", HOURS, [1.0, 0.0, 0.0]),
            chunk("c2", "proj_a", "doc_1", RETURNS, [0.0, 1.0, 0.0]),
            chunk("c3", "proj_b", "doc_9", OTHER_PROJECT, [1.0, 0.0, 0.0]),
        ]
    )


async def test_vector_search_orders_by_similarity(backend: SearchBackend) -> None:
    await seed(backend)

    hits = await backend.vector_search("proj_a", [0.95, 0.31, 0.0], limit=5)

    assert [hit.chunk_id for hit in hits] == ["c1", "c2"]
    assert hits[0].score > hits[1].score
    assert [hit.rank for hit in hits] == [1, 2]
    assert hits[0].document_id == "doc_1"


async def test_vector_search_respects_limit(backend: SearchBackend) -> None:
    await seed(backend)

    hits = await backend.vector_search("proj_a", [1.0, 0.0, 0.0], limit=1)

    assert [hit.chunk_id for hit in hits] == ["c1"]


async def test_upsert_replaces_existing_chunk(backend: SearchBackend) -> None:
    await seed(backend)
    await backend.upsert([chunk("c1", "proj_a", "doc_1", HOURS, [0.0, 0.0, 1.0])])

    hits = await backend.vector_search("proj_a", [0.0, 0.0, 1.0], limit=5)

    assert hits[0].chunk_id == "c1"
    assert hits[0].score == pytest.approx(1.0, abs=1e-5)
    assert [hit.chunk_id for hit in hits].count("c1") == 1


async def test_lexical_search_finds_traditional_chinese_phrase(
    backend: SearchBackend,
) -> None:
    await seed(backend)

    hits = await backend.lexical_search("proj_a", "營業時間", limit=5)

    assert [hit.chunk_id for hit in hits] == ["c1"]
    assert hits[0].rank == 1


async def test_lexical_search_returns_nothing_for_unknown_terms(
    backend: SearchBackend,
) -> None:
    await seed(backend)

    assert await backend.lexical_search("proj_a", "宇宙飛船", limit=5) == []


async def test_vector_search_is_isolated_per_project(backend: SearchBackend) -> None:
    await seed(backend)

    hits = await backend.vector_search("proj_a", [1.0, 0.0, 0.0], limit=10)

    assert "c3" not in [hit.chunk_id for hit in hits]


async def test_lexical_search_is_isolated_per_project(backend: SearchBackend) -> None:
    await seed(backend)

    hits = await backend.lexical_search("proj_a", "營業", limit=10)

    assert [hit.chunk_id for hit in hits] == ["c1"]
    assert await backend.lexical_search("proj_b", "營業", limit=10) != []


async def test_unknown_project_sees_nothing(backend: SearchBackend) -> None:
    await seed(backend)

    assert await backend.vector_search("proj_c", [1.0, 0.0, 0.0], limit=10) == []
    assert await backend.lexical_search("proj_c", "營業時間", limit=10) == []


async def test_delete_document_removes_only_that_document(backend: SearchBackend) -> None:
    await seed(backend)
    await backend.upsert([chunk("c4", "proj_a", "doc_2", HOURS, [0.0, 0.0, 1.0])])

    await backend.delete_document("proj_a", "doc_1")

    remaining = await backend.vector_search("proj_a", [0.0, 0.0, 1.0], limit=10)
    assert [hit.chunk_id for hit in remaining] == ["c4"]
    assert await backend.lexical_search("proj_a", "退貨政策", limit=10) == []
    assert [hit.chunk_id for hit in await backend.vector_search("proj_b", [1.0, 0.0, 0.0], 10)] == [
        "c3"
    ]


async def test_delete_project_removes_all_project_data(backend: SearchBackend) -> None:
    await seed(backend)

    await backend.delete_project("proj_a")

    assert await backend.vector_search("proj_a", [1.0, 0.0, 0.0], limit=10) == []
    assert await backend.lexical_search("proj_a", "營業時間", limit=10) == []
    assert [hit.chunk_id for hit in await backend.vector_search("proj_b", [1.0, 0.0, 0.0], 10)] == [
        "c3"
    ]


async def test_empty_index_returns_empty_results(backend: SearchBackend) -> None:
    assert await backend.vector_search("proj_a", [1.0, 0.0, 0.0], limit=5) == []
    assert await backend.lexical_search("proj_a", "營業時間", limit=5) == []
    await backend.delete_document("proj_a", "doc_1")
    await backend.delete_project("proj_a")
    await backend.upsert([])


async def test_search_with_mismatched_dimensions_returns_empty(
    backend: SearchBackend,
) -> None:
    await seed(backend)

    assert await backend.vector_search("proj_a", [1.0, 0.0], limit=5) == []


async def test_index_is_persisted_across_instances(tmp_path: Path) -> None:
    index_dir = tmp_path / "indices"
    writer = SqliteFaissBackend(index_dir=index_dir)
    await seed(writer)
    await writer.aclose()

    reader = SqliteFaissBackend(index_dir=index_dir)
    try:
        vector_hits = await reader.vector_search("proj_a", [1.0, 0.0, 0.0], limit=5)
        lexical_hits = await reader.lexical_search("proj_a", "營業時間", limit=5)
    finally:
        await reader.aclose()

    assert vector_hits[0].chunk_id == "c1"
    assert [hit.chunk_id for hit in lexical_hits] == ["c1"]


async def test_backend_satisfies_protocol(backend: SearchBackend) -> None:
    assert isinstance(backend, SearchBackend)


async def test_factory_returns_injected_backend(backend: SearchBackend) -> None:
    set_search_backend(backend)
    try:
        assert get_search_backend() is backend
    finally:
        set_search_backend(None)


async def test_factory_defaults_to_sqlite_backend_and_caches() -> None:
    set_search_backend(None)
    try:
        first = get_search_backend()
        assert isinstance(first, SqliteFaissBackend)
        assert get_search_backend() is first
    finally:
        set_search_backend(None)


async def test_replace_same_local_id_keeps_other_project_searchable(backend):
    await backend.upsert([chunk("shared", "a", "d", "apple", [1.0])])
    await backend.upsert([chunk("shared", "b", "e", "banana", [1.0])])
    await backend.upsert([chunk("shared", "a", "f", "pear", [1.0])])
    assert not await backend.lexical_search("a", "apple", 1)
    assert (await backend.lexical_search("b", "banana", 1))[0].document_id == "e"
    assert (await backend.lexical_search("a", "pear", 1))[0].document_id == "f"


async def test_id_map_after_reload_replacement_and_deletion(tmp_path):
    backend = SqliteFaissBackend(tmp_path)
    try:
        await seed(backend)
    finally:
        await backend.aclose()
    backend = SqliteFaissBackend(tmp_path)
    try:
        await backend.upsert([chunk("c1", "proj_a", "new", "new", [0.0, 0.0, 1.0])])
        await backend.delete_document("proj_a", "doc_1")
        hits = await backend.vector_search("proj_a", [0.0, 0.0, 1.0], 3)
        assert [(h.chunk_id, h.document_id) for h in hits] == [("c1", "new")]
        await backend.delete_project("proj_a")
        await backend.upsert([chunk("fresh", "proj_a", "next", "new", [1.0])])
        assert (await backend.vector_search("proj_a", [1.0], 1))[0].chunk_id == "fresh"
    finally:
        await backend.aclose()


async def test_sqlite_vec_rolls_back_all_projects_and_persists(tmp_path):
    pytest.importorskip("sqlite_vec")
    backend = SqliteVecBackend(tmp_path)
    try:
        await backend.upsert([chunk("a", "one", "d", "original", [1.0])])
        with pytest.raises(ValueError, match="dimension"):
            await backend.upsert(
                [
                    chunk("b", "two", "d", "other", [1.0]),
                    chunk("a", "one", "d", "changed", [1.0, 0.0]),
                ]
            )
        await backend.upsert([chunk("b", "two", "d", "new", [1.0, 0.0])])
    finally:
        await backend.aclose()
    backend = SqliteVecBackend(tmp_path)
    try:
        assert (await backend.lexical_search("one", "original", 1))[0].chunk_id == "a"
        assert not await backend.lexical_search("two", "other", 1)
        assert (await backend.vector_search("two", [1.0, 0.0], 1))[0].chunk_id == "b"
    finally:
        await backend.aclose()


async def test_skipped_documents_leave_their_places_to_others(backend: SearchBackend) -> None:
    old = [chunk(f"old{n}", "proj_a", f"doc_old{n}", HOURS, [1.0, 0.0, 0.0]) for n in range(5)]
    await backend.upsert([*old, chunk("now", "proj_a", "doc_now", HOURS, [0.9, 0.4, 0.0])])
    skip = frozenset(item.document_id for item in old)

    vector = await backend.vector_search("proj_a", [1.0, 0.0, 0.0], limit=2)
    assert "now" not in {hit.chunk_id for hit in vector}
    vector = await backend.vector_search("proj_a", [1.0, 0.0, 0.0], limit=2, skip=skip)
    lexical = await backend.lexical_search("proj_a", "營業時間", limit=2, skip=skip)
    assert [hit.chunk_id for hit in vector] == ["now"]
    assert [hit.chunk_id for hit in lexical] == ["now"]

    everything = skip | {"doc_now"}
    assert await backend.vector_search("proj_a", [1.0, 0.0, 0.0], limit=2, skip=everything) == []
    assert await backend.lexical_search("proj_a", "營業時間", limit=2, skip=everything) == []
