"""Which documents may be used in an answer right now."""

from datetime import UTC, datetime

from sqlalchemy import ColumnElement, and_, or_

from ..db.models import Document


def usable(now: datetime | None = None) -> ColumnElement[bool]:
    """Enabled and inside its validity period, which includes its start and not its end."""
    now = now or datetime.now(UTC)
    return and_(
        Document.enabled.isnot(False),
        or_(Document.valid_from.is_(None), Document.valid_from <= now),
        or_(Document.valid_until.is_(None), Document.valid_until > now),
    )
