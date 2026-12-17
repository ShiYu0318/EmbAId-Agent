"""Run the shared retrieval evaluation against a new disposable PostgreSQL database.

From apps/api, set TEST_DATABASE_URL to a local postgresql+asyncpg test cluster
with CREATEDB and permission to create the vector extension. Then run

    PYTHONPATH=. python ../../tools/retrieval_eval/postgres.py DATASET VECTOR_CACHE

The benchmark creates a unique database for this run and drops it on exit.
No tables in the supplied database are read or changed.
"""

import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

from embed import vectors
from evaluate import run
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from src.search.postgres import PostgresBackend


async def main():
    url = make_url(os.environ["TEST_DATABASE_URL"])
    if url.drivername != "postgresql+asyncpg":
        raise ValueError("Use a PostgreSQL test cluster with asyncpg")
    if set(url.query) - {"host", "port"}:
        raise ValueError("Only host and port query parameters are supported")
    host = url.query.get("host", url.host)
    if not isinstance(host, str) or not (
        host in {"127.0.0.1", "localhost", "::1"} or host.startswith("/")
    ):
        raise ValueError("Use an explicit loopback host or a local Unix socket")
    data = vectors(Path(sys.argv[1]), Path(sys.argv[2]))
    dimensions = len(next(iter(data[3].values())))
    name = f"embaid_eval_{uuid4().hex}"
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as control:
            await control.execute(text(f"CREATE DATABASE {name}"))
            try:
                engine = create_async_engine(url.set(database=name))
                try:
                    backend = PostgresBackend(engine=engine, dimensions=dimensions)
                    async with engine.connect() as conn:
                        if await conn.scalar(text("SELECT current_database()")) != name:
                            raise RuntimeError("Unexpected benchmark database")
                    await backend.ensure_schema()
                    result = await run(backend, data)
                    async with engine.connect() as conn:
                        result["postgres_version"] = await conn.scalar(text("SHOW server_version"))
                        result["pgvector_version"] = await conn.scalar(
                            text("SELECT extversion FROM pg_extension WHERE extname='vector'")
                        )
                        result["vector_index"] = await conn.scalar(
                            text(
                                "SELECT indexdef FROM pg_indexes "
                                "WHERE indexname='search_chunks_embedding_idx'"
                            )
                        )
                finally:
                    await engine.dispose()
            finally:
                await control.execute(text(f"DROP DATABASE {name}"))
    finally:
        await admin.dispose()
    print(json.dumps({"postgres": result}))


if __name__ == "__main__":
    asyncio.run(main())
