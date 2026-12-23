import json
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.db.models import Base, Message
from src.db.session import MIGRATIONS_DIR, migrate

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
SCRIPTS = ScriptDirectory(str(MIGRATIONS_DIR))
HEAD = SCRIPTS.get_current_head()
# The #135 schema exactly as create_all built it, frozen in the baseline revision.
LEGACY_METADATA = SCRIPTS.get_revision("0001").module.metadata
INGESTION_TABLES = ("documents", "ingestion_sources")

# Raw SQL so the legacy row does not depend on the current model's columns.
LEGACY_ROWS = (
    "INSERT INTO users (id, email, locale) VALUES ('usr_1', 'a@example.com', 'en')",
    "INSERT INTO organizations (id, name, owner_user_id) VALUES ('org_1', 'Org', 'usr_1')",
    "INSERT INTO projects (id, org_id, name, chat_provider, chat_model, embedding_provider,"
    " embedding_model, default_locale, widget_config, confidence_threshold, staleness_days)"
    " VALUES ('prj_1', 'org_1', 'KB', 'a', 'b', 'c', 'd', 'en', '{}', 0.35, 180)",
    "INSERT INTO documents (id, project_id, title, status, enabled)"
    " VALUES ('doc_1', 'prj_1', 'Guide', 'ready', true)",
)


@pytest.fixture(params=["sqlite", "postgresql"])
async def engine(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "sqlite":
        instance = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
        yield instance
        await instance.dispose()
        return
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    # A private schema keeps the shared integration database untouched.
    schema = f"migrations_{uuid4().hex[:12]}"
    admin = create_async_engine(TEST_DATABASE_URL)
    async with admin.begin() as conn:
        await conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    instance = create_async_engine(
        TEST_DATABASE_URL, connect_args={"server_settings": {"search_path": schema}}
    )
    try:
        yield instance
    finally:
        await instance.dispose()
        async with admin.begin() as conn:
            await conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        await admin.dispose()


async def _run(engine: AsyncEngine, fn: Callable[[Connection], object]) -> object:
    async with engine.begin() as conn:
        return await conn.run_sync(fn)


def _schema_diff(conn: Connection) -> list[object]:
    return compare_metadata(MigrationContext.configure(conn), Base.metadata)


def _revision(conn: Connection) -> str | None:
    return MigrationContext.configure(conn).get_current_revision()


def _columns(conn: Connection, table: str) -> set[str]:
    return {column["name"] for column in inspect(conn).get_columns(table)}


async def _create_legacy_schema(engine: AsyncEngine, *, before_135: bool) -> None:
    """Build a database the way startup did before migrations: create_all, no version table."""

    def build(conn: Connection) -> None:
        LEGACY_METADATA.create_all(conn)
        if before_135:
            # Older installs also predate some tables; the baseline creates the missing ones.
            conn.exec_driver_sql("DROP TABLE crawl_index_jobs")
            for table in INGESTION_TABLES:
                for column in ("ingestion_step", "ingestion_deadline"):
                    conn.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN {column}")
        for statement in LEGACY_ROWS:
            conn.exec_driver_sql(statement)

    await _run(engine, build)


async def test_fresh_database_migrates_to_models(engine: AsyncEngine) -> None:
    await migrate(engine)
    await migrate(engine)

    assert await _run(engine, _revision) == HEAD
    assert await _run(engine, _schema_diff) == []


@pytest.mark.parametrize("before_135", [False, True])
async def test_create_all_database_is_adopted(engine: AsyncEngine, before_135: bool) -> None:
    await _create_legacy_schema(engine, before_135=before_135)
    assert await _run(engine, _revision) is None

    await migrate(engine)

    assert await _run(engine, _revision) == HEAD
    assert await _run(engine, _schema_diff) == []
    for table in INGESTION_TABLES:
        columns = await _run(engine, lambda conn, table=table: _columns(conn, table))
        assert {"ingestion_step", "ingestion_deadline"} <= columns
    async with engine.connect() as conn:
        row = (
            await conn.exec_driver_sql(
                "SELECT title, status, ingestion_lease FROM documents WHERE id = 'doc_1'"
            )
        ).one()
    assert tuple(row) == ("Guide", "ready", None)


async def test_scores_that_were_model_verdicts_are_cleared(engine: AsyncEngine) -> None:
    """Refusals without a score used to be stored as confidence 0 (#284, #294)."""
    await _create_legacy_schema(engine, before_135=False)

    def seed(conn: Connection) -> None:
        conn.exec_driver_sql(
            "INSERT INTO conversations (id, project_id, channel, is_sandbox, locale)"
            " VALUES ('conv_1', 'prj_1', 'widget', false, 'en')"
        )
        rows = {
            "msg_model": (0.0, {"evidence_check": "model", "confidence_score": 0.0, "k": "猫"}),
            "msg_reranker": (0.0, {"evidence_check": "reranker", "confidence_score": 0.0}),
            "msg_older": (0.2, {"confidence_score": 0.2}),
            "msg_empty": (None, {}),
            "msg_nothing_found": (
                0.0,
                {"fused_hits": [], "reranked_hits": [], "confidence_score": 0.0},
            ),
            "msg_fused": (0.0, {"fused_hits": [{"score": 0}], "reranked_hits": []}),
        }
        for message_id, (score, trace) in rows.items():
            conn.execute(
                text(
                    "INSERT INTO messages (id, conversation_id, role, content, citations,"
                    " confidence_score, retrieval_trace, prompt_tokens, completion_tokens)"
                    " VALUES (:id, 'conv_1', 'assistant', 'x', '{}', :score, :trace, 0, 0)"
                ),
                {"id": message_id, "score": score, "trace": json.dumps(trace)},
            )

    await _run(engine, seed)
    await migrate(engine)

    async with engine.connect() as conn:
        columns = (Message.id, Message.confidence_score, Message.retrieval_trace)
        rows = (await conn.execute(select(*columns))).all()
    stored = {row[0]: (row[1], row[2]) for row in rows}
    assert stored["msg_model"] == (
        None,
        {"evidence_check": "model", "confidence_score": None, "k": "猫"},
    )
    assert stored["msg_reranker"][0] == 0.0
    assert stored["msg_reranker"][1]["confidence_score"] == 0.0
    assert stored["msg_older"] == (0.2, {"confidence_score": 0.2})
    assert stored["msg_empty"] == (None, {})
    assert stored["msg_nothing_found"] == (
        None,
        {"fused_hits": [], "reranked_hits": [], "confidence_score": None},
    )
    assert stored["msg_fused"][0] == 0.0
