import threading
from pathlib import Path

import pytest

from src.config import get_settings
from src.main import create_app, lifespan
from src.search.factory import get_search_backend
from src.tasks import worker


@pytest.fixture
def index_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FAISS_INDEX_DIR", str(tmp_path / "indices"))
    get_settings.cache_clear()


async def test_the_api_leaves_no_thread_behind_after_a_search(index_dir: None) -> None:
    before = set(threading.enumerate())
    async with lifespan(create_app()):
        await get_search_backend().delete_project("proj_unknown")
        assert waiting(before)

    # A thread that is not a daemon keeps the process running after Ctrl+C.
    assert waiting(before) == set()


async def test_the_worker_leaves_no_thread_behind_after_a_search(index_dir: None) -> None:
    before = set(threading.enumerate())
    await worker.startup({})
    await get_search_backend().delete_project("proj_unknown")
    assert waiting(before)

    await worker.shutdown({})
    assert waiting(before) == set()


def waiting(before: set[threading.Thread]) -> set[threading.Thread]:
    """Threads started since, except asyncio's executor, which its loop stops."""
    return {
        thread
        for thread in set(threading.enumerate()) - before
        if not thread.daemon and not thread.name.startswith("asyncio_")
    }
