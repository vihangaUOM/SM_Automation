from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.database.session import get_db
from backend.app.models import Topic
from backend.app.schemas.topic import TopicCreate, TopicRead, TopicUpdate
from backend.app.services.topic_utils import normalize_topic_title, topic_title_exists

router = APIRouter(prefix="/api/topics", tags=["topics"])


@router.post("/", response_model=TopicRead, status_code=status.HTTP_201_CREATED)
def create_topic(payload: TopicCreate, db: Session = Depends(get_db)) -> Topic:
    normalized_title = normalize_topic_title(payload.title)
    if topic_title_exists(db, normalized_title):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A topic with this title already exists.",
        )
    topic = Topic(
        **payload.model_dump(),
        normalized_title=normalized_title,
    )
    db.add(topic)
    db.commit()
    db.refresh(topic)
    return topic


@router.get("/", response_model=list[TopicRead])
def list_topics(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[Topic]:
    statement = (
        select(Topic)
        .order_by(Topic.created_at.desc(), Topic.id)
        .offset(offset)
        .limit(limit)
    )
    return list(db.scalars(statement).all())


@router.get("/{topic_id}", response_model=TopicRead)
def get_topic(topic_id: UUID, db: Session = Depends(get_db)) -> Topic:
    topic = db.get(Topic, topic_id)
    if topic is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Topic not found",
        )
    return topic


@router.patch("/{topic_id}", response_model=TopicRead)
def update_topic(
    topic_id: UUID,
    payload: TopicUpdate,
    db: Session = Depends(get_db),
) -> Topic:
    topic = db.get(Topic, topic_id)
    if topic is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Topic not found",
        )

    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one field must be provided",
        )
    if "title" in changes:
        normalized_title = normalize_topic_title(changes["title"])
        if topic_title_exists(db, normalized_title, exclude_topic_id=topic_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A topic with this title already exists.",
            )
        changes["normalized_title"] = normalized_title
    for field, value in changes.items():
        setattr(topic, field, value)

    db.commit()
    db.refresh(topic)
    return topic


@router.delete("/{topic_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_topic(topic_id: UUID, db: Session = Depends(get_db)) -> Response:
    topic = db.get(Topic, topic_id)
    if topic is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Topic not found",
        )
    db.delete(topic)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
