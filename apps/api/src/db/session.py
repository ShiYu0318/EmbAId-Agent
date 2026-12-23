from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from ..config import get_settings

MIGRATIONS_DIR = Path(__file__).with_name("migrations")

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _ensure_sqlite_dir(url: str) -> None:
    if not url.startswith("sqlite"):
        return
    path = url.split("///")[-1]
    if path and path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)


def _enforce_foreign_keys(connection: Any, _record: Any) -> None:
    """SQLite ignores ON DELETE CASCADE unless every connection asks for foreign keys."""
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        url = get_settings().database_url
        _ensure_sqlite_dir(url)
        kwargs: dict[str, object] = {"pool_pre_ping": True, "future": True}
        if ":memory:" in url:
            kwargs["poolclass"] = StaticPool
            kwargs["connect_args"] = {"check_same_thread": False}
            kwargs.pop("pool_pre_ping")
        _engine = create_async_engine(url, **kwargs)
        if _engine.dialect.name == "sqlite":
            event.listen(_engine.sync_engine, "connect", _enforce_foreign_keys)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(), expire_on_commit=False, class_=AsyncSession
        )
    return _session_factory


async def get_session() -> AsyncIterator[AsyncSession]:
    async with get_session_factory()() as session:
        yield session


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    async with get_session_factory()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def migrate(engine: AsyncEngine | None = None) -> None:
    """Bring the database schema to the latest migration.

    Databases created by ``create_all`` before versioned migrations have no
    ``alembic_version`` table; the baseline revision adopts them in place.
    """
    engine = engine or get_engine()
    if engine.dialect.name == "sqlite":
        await _migrate_sqlite(engine)
        return
    async with engine.begin() as conn:
        # API and worker can start concurrently against the same database.
        await conn.exec_driver_sql("SELECT pg_advisory_xact_lock(703290)")
        await conn.run_sync(_upgrade_to_head)


async def _migrate_sqlite(engine: AsyncEngine) -> None:
    """Migrate with foreign keys off.

    Alembic changes some SQLite columns by copying the table and dropping the old one. With
    foreign keys on, that drop deletes every row that refers to it. The setting cannot change
    inside a transaction, so it is set before and restored after.
    """
    async with engine.connect() as conn:
        enforced = (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar()
        await conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            await conn.run_sync(_upgrade_to_head)
            await conn.commit()
        finally:
            await conn.rollback()
            if enforced:
                await conn.exec_driver_sql("PRAGMA foreign_keys=ON")


def _upgrade_to_head(conn: Connection) -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    # env.py runs on this connection, inside the transaction that holds the startup lock.
    config.attributes["connection"] = conn
    command.upgrade(config, "head")


async def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None
