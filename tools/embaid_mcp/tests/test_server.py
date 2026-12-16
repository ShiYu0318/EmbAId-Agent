import asyncio
import os
import secrets
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from server import build_server

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def api(tmp_path):
    binary = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    python = ROOT.parents[1] / "apps/api/.venv" / binary
    process = subprocess.Popen(
        [python, ROOT / "tests/local_api.py"],
        cwd=tmp_path,
        env={k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP") if k in os.environ},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        port = int(process.stdout.readline())
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            for _ in range(100):
                try:
                    client.get("/health").raise_for_status()
                    break
                except httpx.ConnectError:
                    time.sleep(0.05)
            signup = (
                client.post(
                    "/auth/signup",
                    json={"email": "owner@example.com", "password": secrets.token_hex(16)},
                )
                .raise_for_status()
                .json()
            )
            client.headers["Authorization"] = f"Bearer {signup['access_token']}"
            project = client.post("/v1/projects", json={"name": "MCP"}).raise_for_status().json()
            yield {
                "EMBAID_API_URL": str(client.base_url),
                "EMBAID_ACCESS_TOKEN": signup["access_token"],
                "EMBAID_PROJECT_ID": project["id"],
            }
    finally:
        process.terminate()
        process.wait(timeout=10)


@asynccontextmanager
async def connect(env, callback=None):
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "server.py")], env=env)
    async with (
        stdio_client(params) as streams,
        ClientSession(*streams, elicitation_callback=callback) as session,
    ):
        await session.initialize()
        yield session


@pytest.mark.parametrize(
    "origin", ["http://example.org", "https://user:pass@host", "https://host/path"]
)
def test_reject_invalid_origin(origin):
    with pytest.raises(ValueError):
        build_server(origin, "proj_demo", "a.b.c", False)


def test_reject_unscoped_configuration():
    with pytest.raises(ValueError):
        build_server("http://127.0.0.1", "proj_demo/../other", "a.b.c", True)
    with pytest.raises(ValueError):
        build_server("http://127.0.0.1", "proj_demo", "sk_example", True)


@pytest.mark.anyio
async def test_stdio(api, tmp_path):
    args = {"title": "系辦公告", "text": "Office hours 9–5"}
    async with asyncio.timeout(40):
        async with connect(api) as client:
            tools = await client.list_tools()
            assert {t.name for t in tools.tools} == {"list_documents", "list_tags"}
            assert all(t.annotations.readOnlyHint for t in tools.tools)
            tags = await client.call_tool("list_tags")
            assert not tags.isError, tags.content
            assert tags.structuredContent["tags"] == []
            assert (await client.call_tool("upload_note", args)).isError
            assert (await client.call_tool("list_documents", {"limit": 51})).isError

        writable = {**api, "EMBAID_ALLOW_UPLOAD": "1"}
        async with connect(writable) as client:
            assert (await client.call_tool("upload_note", args)).isError

        replies = iter(
            [
                types.ElicitResult(action="decline"),
                types.ElicitResult(action="accept", content={"approve": False}),
                types.ElicitResult(action="accept", content={"approve": True}),
            ]
        )

        async def approval(ctx, params):
            assert api["EMBAID_PROJECT_ID"] in params.message
            assert args["text"] in params.message and args["title"] in params.message
            assert api["EMBAID_ACCESS_TOKEN"] not in params.message
            return next(replies)

        async with connect(writable, approval) as client:
            for _ in range(2):
                result = await client.call_tool("upload_note", args)
                assert result.structuredContent == {"status": "cancelled"}
            assert (await client.call_tool("list_documents")).structuredContent["documents"] == []
            receipt = (await client.call_tool("upload_note", args)).structuredContent
            assert receipt["status"] == "queued"
            listing = await client.call_tool("list_documents")
            assert api["EMBAID_ACCESS_TOKEN"] not in str(listing)
            [doc] = listing.structuredContent["documents"]
            assert doc["id"] == receipt["document_id"] and doc["title"] == args["title"]
            [file] = list(tmp_path.rglob("*.txt"))
            assert file.read_text() == args["text"]
            assert (
                await client.call_tool("list_documents", {"stale_only": True})
            ).structuredContent["documents"] == []

        async with connect({**api, "EMBAID_PROJECT_ID": "proj_missing"}) as client:
            missing = await client.call_tool("list_documents")
            assert missing.isError and "404" in str(missing)

        async with connect({**api, "EMBAID_ACCESS_TOKEN": "bad.bad.bad"}) as client:
            error = await client.call_tool("list_documents")
            assert error.isError and "401" in str(error) and "bad.bad.bad" not in str(error)
