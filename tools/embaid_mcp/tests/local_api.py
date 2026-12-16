"""Serve the real API against temporary local resources. Run under apps/api's venv."""

import asyncio
import secrets
import socket
import sys
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps/api"))

from src.config import Settings, get_settings

Settings.model_config["env_file"] = None
settings = get_settings()
settings.database_url = "sqlite+aiosqlite:///:memory:"
settings.jwt_secret = secrets.token_hex(32)

from src.db.session import migrate
from src.ingestion import jobs
from src.main import create_app


async def skip_indexing(document_id):
    pass


async def main():
    jobs.dispatch_document = skip_indexing
    await migrate()
    config = uvicorn.Config(create_app(), lifespan="off", log_level="error", access_log=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        print(sock.getsockname()[1], flush=True)
        await uvicorn.Server(config).serve(sockets=[sock])


asyncio.run(main())
