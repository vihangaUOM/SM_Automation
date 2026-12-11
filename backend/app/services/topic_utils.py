import re
import unicodedata
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models import Topic


def normalize_topic_title(title: str) -> str:
    normalized = unicodedata.normalize("NFKC", title)
    return re.sub(r"\s+", " ", normalized).strip().casefold()


def topic_title_exists(
    db: Session,
    normalized_title: str,
    exclude_topic_id: UUID | None = None,
) -> bool:
    statement = select(Topic.id).where(Topic.normalized_title == normalized_title)
    if exclude_topic_id is not None:
        statement = statement.where(Topic.id != exclude_topic_id)
    return db.scalar(statement) is not None
