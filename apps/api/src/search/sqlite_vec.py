"""Transactional single-file search for small local projects, using sqlite-vec and FTS5."""

import asyncio
import json
from collections.abc import Collection
from pathlib import Path

import aiosqlite
import numpy as np

from ..config import get_settings
from ..rag.text import lexical_query
from .base import IndexedChunk, SearchHit
from .sqlite_faiss import _FTS_SCHEMA, _match_expression

_SCHEMA = """
CREATE TABLE IF NOT EXISTS vectors(
    project_id TEXT NOT NULL, chunk_id TEXT NOT NULL, document_id TEXT NOT NULL,
    embedding BLOB NOT NULL, tokens TEXT NOT NULL, UNIQUE(project_id, chunk_id)
);
CREATE INDEX IF NOT EXISTS by_document ON vectors(project_id, document_id);
CREATE TRIGGER IF NOT EXISTS insert_tokens AFTER INSERT ON vectors BEGIN
    INSERT INTO chunk_fts(rowid, chunk_id, project_id, document_id, tokens)
    VALUES(new.rowid, new.chunk_id, new.project_id, new.document_id, new.tokens);
END;
CREATE TRIGGER IF NOT EXISTS delete_tokens AFTER DELETE ON vectors BEGIN
    DELETE FROM chunk_fts WHERE rowid=old.rowid;
END;
CREATE TRIGGER IF NOT EXISTS update_tokens AFTER UPDATE ON vectors BEGIN
    UPDATE chunk_fts SET tokens=new.tokens, document_id=new.document_id WHERE rowid=new.rowid;
END;
"""


def _encode(embedding: list[float]) -> bytes:
    vector = np.asarray(embedding, dtype=np.float32)
    if vector.ndim != 1 or not np.isfinite(vector).all() or not vector.any():
        raise ValueError("Expected a finite nonzero vector")
    return vector.tobytes()


class SqliteVecBackend:
    def __init__(self, index_dir: str | Path | None = None) -> None:
        try:
            import sqlite_vec
        except ImportError as exc:
            raise RuntimeError(
                "SEARCH_BACKEND=sqlite_vec requires uv sync --extra sqlite-vec"
            ) from exc
        self._extension = sqlite_vec.loadable_path()
        self._dir = Path(index_dir or get_settings().faiss_index_dir)
        self._lock = asyncio.Lock()
        self._connection: aiosqlite.Connection | None = None

    async def _db(self) -> aiosqlite.Connection:
        if self._connection is None:
            self._dir.mkdir(parents=True, exist_ok=True)
            db = await aiosqlite.connect(self._dir / "search-vec.sqlite")
            try:
                await db.enable_load_extension(True)
                await db.load_extension(self._extension)
                await db.enable_load_extension(False)
                await db.execute(_FTS_SCHEMA)
                await db.executescript(_SCHEMA)
            except BaseException:
                await db.close()
                raise
            self._connection = db
        return self._connection

    async def aclose(self) -> None:
        async with self._lock:
            if self._connection is not None:
                await self._connection.close()
                self._connection = None

    async def upsert(self, chunks: list[IndexedChunk]) -> None:
        if not chunks:
            return
        dimensions: dict[str, int] = {}
        rows = []
        for c in chunks:
            size = len(c.embedding)
            if dimensions.setdefault(c.project_id, size) != size:
                raise ValueError("Mixed embedding dimensions")
            rows.append(
                (
                    c.project_id,
                    c.chunk_id,
                    c.document_id,
                    _encode(c.embedding),
                    lexical_query(c.text),
                )
            )
        async with self._lock:
            db = await self._db()
            try:
                await db.execute("BEGIN IMMEDIATE")
                for project, size in dimensions.items():
                    current = await db.execute_fetchall(
                        "SELECT length(embedding) FROM vectors WHERE project_id=? LIMIT 1",
                        (project,),
                    )
                    if any(row[0] != size * 4 for row in current):
                        raise ValueError("Embedding dimension changed, rebuild the project index")
                await db.executemany(
                    "INSERT INTO vectors VALUES (?,?,?,?,?) ON CONFLICT(project_id,chunk_id)"
                    " DO UPDATE SET document_id=excluded.document_id,embedding=excluded.embedding,"
                    " tokens=excluded.tokens",
                    rows,
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def delete_document(self, project_id: str, document_id: str) -> None:
        await self._delete(project_id, document_id)

    async def delete_project(self, project_id: str) -> None:
        await self._delete(project_id, None)

    async def _delete(self, project: str, document: str | None) -> None:
        async with self._lock:
            db = await self._db()
            try:
                await db.execute(
                    "DELETE FROM vectors WHERE project_id=? AND (? IS NULL OR document_id=?)",
                    (project, document, document),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def _search(self, sql: str, params: tuple[object, ...]) -> list[SearchHit]:
        async with self._lock:
            db = await self._db()
            rows = await db.execute_fetchall(sql, params)
        return [SearchHit(r[0], r[1], float(r[2]), i) for i, r in enumerate(rows, 1)]

    async def vector_search(
        self, project_id: str, embedding: list[float], limit: int, *, skip: Collection[str] = ()
    ) -> list[SearchHit]:
        if limit <= 0 or not embedding:
            return []
        return await self._search(
            "SELECT chunk_id,document_id,1-vec_distance_cosine(embedding,?) AS score"
            " FROM vectors WHERE project_id=? AND length(embedding)=?"
            " AND document_id NOT IN (SELECT value FROM json_each(?)) ORDER BY score DESC LIMIT ?",
            (_encode(embedding), project_id, len(embedding) * 4, json.dumps([*skip]), limit),
        )

    async def lexical_search(
        self, project_id: str, query: str, limit: int, *, skip: Collection[str] = ()
    ) -> list[SearchHit]:
        expression = _match_expression(query)
        if not expression or limit <= 0:
            return []
        return await self._search(
            "SELECT chunk_id,document_id,-bm25(chunk_fts) AS score FROM chunk_fts"
            " WHERE chunk_fts MATCH ? AND project_id=?"
            " AND document_id NOT IN (SELECT value FROM json_each(?)) ORDER BY score DESC LIMIT ?",
            (expression, project_id, json.dumps([*skip]), limit),
        )
