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
# A file in the test's own folder: requests to an in-memory database share one connection, so one
# that ends while a crawl is saving can undo what the crawl wrote.
settings.database_url = "sqlite+aiosqlite:///./mcp.db"
settings.jwt_secret = secrets.token_hex(32)

from src.db.session import migrate
from src.ingestion import runtime, web
from src.main import create_app
from tests.fakes import FakeEmbeddings, FakeSearchBackend


class OfflinePages:
    async def fetch(self, url):
        if url == "https://docs.example.org/robots.txt":
            return "User-agent: *\nDisallow: /private"
        if url == "https://docs.example.org/help":
            return "<main>" + "Public instructions. " * 20 + '<a href="/more">More</a></main>'
        raise AssertionError("Unexpected URL")


async def no_browser(*args, **kwargs):
    raise AssertionError("No browser access in offline tests")


async def main():
    settings.queue_enabled = False
    settings.contextual_embedding_enabled = False
    web.render_with_playwright = no_browser
    runtime.set_overrides(
        page_fetcher=OfflinePages(), embeddings=FakeEmbeddings(), search_backend=FakeSearchBackend()
    )
    await migrate()
    config = uvicorn.Config(create_app(), lifespan="off", log_level="error", access_log=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        print(sock.getsockname()[1], flush=True)
        await uvicorn.Server(config).serve(sockets=[sock])


asyncio.run(main())
