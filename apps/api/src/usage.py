"""Count the tokens a project's answers use in a calendar month (UTC), and keep to its limit.

The limit is checked before an answer starts, so answers already under way are finished and a
month can end slightly above it.
"""

from datetime import UTC, datetime

from sqlalchemy import insert, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from . import events
from .api.errors import UsageLimitReached
from .db.models import Project, TokenUsage


def current_month(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y-%m")


def next_month(now: datetime | None = None) -> datetime:
    """When counting starts again."""
    now = now or datetime.now(UTC)
    year, month = divmod(now.year * 12 + now.month, 12)
    return datetime(year, month + 1, 1, tzinfo=UTC)


async def this_month(session: AsyncSession, project_id: str) -> tuple[int, int]:
    """Prompt and completion tokens."""
    row = await session.get(TokenUsage, (project_id, current_month()), populate_existing=True)
    return (row.prompt_tokens, row.completion_tokens) if row else (0, 0)


async def ensure_available(session: AsyncSession, project: Project) -> None:
    limit = project.monthly_token_limit
    if limit is not None and sum(await this_month(session, project.id)) >= limit:
        raise UsageLimitReached


async def record(
    session: AsyncSession, project_id: str, limit: int | None, prompt: int, completion: int
) -> bool:
    """Add to this month's count. True when these tokens are the ones that reach the limit."""
    if prompt + completion <= 0:
        return False
    key = {"project_id": project_id, "month": current_month()}
    add = (
        update(TokenUsage)
        .filter_by(**key)
        .values(
            prompt_tokens=TokenUsage.prompt_tokens + prompt,
            completion_tokens=TokenUsage.completion_tokens + completion,
        )
        .returning(TokenUsage.prompt_tokens + TokenUsage.completion_tokens)
        .execution_options(synchronize_session=False)
    )
    total = await session.scalar(add)
    if total is None:
        try:
            async with session.begin_nested():
                await session.execute(
                    insert(TokenUsage).values(
                        **key, prompt_tokens=prompt, completion_tokens=completion
                    )
                )
            total = prompt + completion
        except IntegrityError:  # another answer created the row first
            total = await session.scalar(add)
    if limit is None or total is None:
        return False
    return total - prompt - completion < limit <= total


async def announce_limit(project_id: str, limit: int | None) -> None:
    await events.publish(
        project_id,
        "usage.limit_reached",
        {"project_id": project_id, "month": current_month(), "monthly_token_limit": limit},
    )
