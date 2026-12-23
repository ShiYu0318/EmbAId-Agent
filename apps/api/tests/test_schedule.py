"""Scheduled sources are read again when they are due (#273)."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from src.db.models import IngestionSource
from src.db.session import session_scope
from src.ingestion import jobs, schedule

NOW = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    started: list[str] = []

    async def dispatch(source_id: str, ctx: object = None) -> str | None:
        started.append(source_id)
        return "job"

    monkeypatch.setattr(jobs, "dispatch_source", dispatch)
    return started


async def _project(client: AsyncClient) -> str:
    return (await client.post("/v1/projects", json={"name": "Docs"})).json()["id"]


async def _source(project_id: str, **values: object) -> str:
    async with session_scope() as session:
        source = IngestionSource(
            **{
                "project_id": project_id,
                "type": "url_crawl",
                "config": {"url": "https://example.com"},
                "status": "ready",
                "schedule": "daily",
                "last_run_at": NOW - timedelta(days=2),
                **values,
            }
        )
        session.add(source)
        await session.flush()
        return source.id


async def test_only_due_sources_run(authed_client: AsyncClient, runs: list[str]) -> None:
    project_id = await _project(authed_client)
    due = [
        await _source(project_id),
        await _source(project_id, last_run_at=NOW - timedelta(days=1)),
        await _source(project_id, status="failed"),
        await _source(project_id, schedule="weekly", last_run_at=NOW - timedelta(days=8)),
        # Claimed by a process that stopped before it could run.
        await _source(project_id, status="pending"),
        await _source(project_id, last_run_at=None, created_at=NOW - timedelta(days=3)),
    ]
    await _source(project_id, last_run_at=NOW - timedelta(hours=23))
    await _source(project_id, schedule="weekly")
    await _source(project_id, schedule=None)
    await _source(project_id, schedule="hourly")  # accepted by older versions, never meant anything
    await _source(project_id, status="processing")

    assert sorted(await schedule.run_due_sources(NOW)) == sorted(due)
    assert sorted(runs) == sorted(due)


async def test_a_source_runs_once_per_interval(authed_client: AsyncClient, runs: list[str]) -> None:
    source_id = await _source(await _project(authed_client))

    # Two API processes that check at the same moment.
    await asyncio.gather(schedule.run_due_sources(NOW), schedule.run_due_sources(NOW))
    await schedule.run_due_sources(NOW + timedelta(minutes=1))
    assert runs == [source_id]
    await schedule.run_due_sources(NOW + timedelta(days=1))
    assert runs == [source_id, source_id]


async def test_one_failing_source_does_not_stop_the_others(
    authed_client: AsyncClient, runs: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project_id = await _project(authed_client)
    broken, healthy = await _source(project_id), await _source(project_id)

    async def dispatch(source_id: str, ctx: object = None) -> None:
        if source_id == broken:
            raise RuntimeError("no")
        runs.append(source_id)

    monkeypatch.setattr(jobs, "dispatch_source", dispatch)
    await schedule.run_due_sources(NOW)
    assert runs == [healthy]


async def test_the_schedule_can_be_changed_and_is_checked(
    authed_client: AsyncClient, runs: list[str]
) -> None:
    source_id = await _source(await _project(authed_client), schedule=None)
    url = f"/v1/sources/{source_id}"

    assert (await authed_client.patch(url, json={"schedule": "weekly"})).json()[
        "schedule"
    ] == "weekly"
    assert (await authed_client.patch(url, json={"schedule": "hourly"})).status_code == 422
    assert (await authed_client.patch(url, json={})).status_code == 422
    assert (await authed_client.patch(url, json={"schedule": None})).json()["schedule"] is None

    other = await authed_client.post(
        "/auth/signup", json={"email": "other@example.com", "password": "sup3r-secret-pass"}
    )
    headers = {"Authorization": f"Bearer {other.json()['access_token']}"}
    refused = await authed_client.patch(url, json={"schedule": "daily"}, headers=headers)
    assert refused.status_code == 404
