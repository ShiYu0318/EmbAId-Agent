"""Which documents may be used in an answer right now."""

from collections.abc import Collection
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, and_, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Document, DocumentTag, Tag


def usable(now: datetime | None = None, tags: Collection[str] = ()) -> ColumnElement[bool]:
    """Enabled, inside its validity period, which includes its start and not its end, and
    carrying every one of the tags."""
    now = now or datetime.now(UTC)
    return and_(
        Document.enabled.isnot(False),
        or_(Document.valid_from.is_(None), Document.valid_from <= now),
        or_(Document.valid_until.is_(None), Document.valid_until > now),
        *(
            select(DocumentTag.document_id)
            .join(Tag, Tag.id == DocumentTag.tag_id)
            .where(DocumentTag.document_id == Document.id, Tag.name == tag)
            .exists()
            for tag in tags
        ),
    )


async def unusable_documents(
    session: AsyncSession, project_id: str, tags: Collection[str] = ()
) -> frozenset[str]:
    """Documents a search must leave out, so that they do not take the places of usable ones."""
    found = await session.scalars(
        select(Document.id).where(Document.project_id == project_id, not_(usable(tags=tags)))
    )
    return frozenset(found)
