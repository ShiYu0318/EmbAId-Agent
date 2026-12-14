"""Alembic environment.

The API and worker run migrations through ``src.db.session.migrate`` and pass their own
connection, which already holds the startup lock. The ``alembic`` CLI (see ``alembic.ini``)
connects with ``DATABASE_URL`` instead, for example to autogenerate a new revision.
"""

import asyncio

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from src.config import get_settings
from src.db.models import Base


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        # SQLite cannot alter most column properties in place.
        render_as_batch=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_from_settings() -> None:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(_run)
    finally:
        await engine.dispose()


connection = context.config.attributes.get("connection")
if connection is not None:
    _run(connection)
elif context.is_offline_mode():
    raise RuntimeError("Offline SQL generation is not supported.")
else:
    asyncio.run(_run_from_settings())
