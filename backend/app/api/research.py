import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.database.session import get_db
from backend.app.models import ResearchClaim, ResearchReport, ResearchSource, Topic
from backend.app.schemas.research import (
    ResearchClaimRead,
    ResearchReportRead,
    ResearchSourceRead,
    TopicCandidateGenerationResult,
    TopicCandidateRequest,
)
from backend.app.schemas.topic import TopicRead
from backend.app.services.gemini import GeminiClient, GeminiError
from backend.app.services.gemini_dependencies import (
    get_gemini_client,
    get_research_gemini_client,
)
from backend.app.services.research_validation import (
    ResearchValidationError,
    validate_grounded_research,
)
from backend.app.services.topic_utils import normalize_topic_title

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/research", tags=["research"])


@router.post(
    "/candidates",
    response_model=TopicCandidateGenerationResult,
    status_code=status.HTTP_201_CREATED,
)
def generate_topic_candidates(
    payload: TopicCandidateRequest,
    db: Session = Depends(get_db),
    gemini: GeminiClient = Depends(get_gemini_client),
) -> TopicCandidateGenerationResult:
    try:
        candidates = gemini.generate_topic_candidates(
            count=payload.count,
            category=payload.category,
            focus=payload.focus,
        )
    except GeminiError as exc:
        logger.exception("Gemini topic candidate generation failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    normalized_candidates = {
        normalize_topic_title(candidate.title) for candidate in candidates
    }
    existing_titles = set(
        db.scalars(
            select(Topic.normalized_title).where(
                Topic.normalized_title.in_(normalized_candidates)
            )
        ).all()
    )
    seen_titles: set[str] = set()
    created: list[Topic] = []
    skipped_duplicates: list[str] = []

    for candidate in candidates:
        normalized_title = normalize_topic_title(candidate.title)
        if normalized_title in existing_titles or normalized_title in seen_titles:
            skipped_duplicates.append(candidate.title)
            continue
        seen_titles.add(normalized_title)
        created.append(
            Topic(
                title=candidate.title,
                normalized_title=normalized_title,
                category=candidate.category,
                description=candidate.description,
            )
        )

    db.add_all(created)
    db.commit()
    for topic in created:
        db.refresh(topic)

    return TopicCandidateGenerationResult(
        created=[TopicRead.model_validate(topic) for topic in created],
        skipped_duplicate_titles=skipped_duplicates,
    )


@router.post(
    "/topics/{topic_id}",
    response_model=ResearchReportRead,
    status_code=status.HTTP_201_CREATED,
)
def research_topic(
    topic_id: UUID,
    db: Session = Depends(get_db),
    gemini: GeminiClient = Depends(get_research_gemini_client),
) -> ResearchReportRead:
    topic = db.get(Topic, topic_id)
    if topic is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Topic not found",
        )

    topic.research_status = "researching"
    db.commit()
    try:
        draft, citations = gemini.research_topic(
            title=topic.title,
            category=topic.category,
            description=topic.description,
        )
        validated = validate_grounded_research(draft, citations)
    except (GeminiError, ResearchValidationError) as exc:
        topic.research_status = "research_failed"
        db.commit()
        logger.exception("Grounded research failed for topic %s", topic_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    report = ResearchReport(topic=topic, summary=validated.summary)
    source_by_url: dict[str, ResearchSource] = {}
    for source in validated.sources:
        source_record = ResearchSource(
            title=source.title,
            url=source.url,
            publisher=source.publisher,
        )
        report.sources.append(source_record)
        source_by_url[source.url] = source_record

    for claim in validated.claims:
        report.claims.append(
            ResearchClaim(
                statement=claim.statement,
                classification=claim.classification,
                sources=[source_by_url[url] for url in claim.source_urls],
            )
        )

    topic.research_status = "researched"
    db.add(report)
    db.commit()
    db.refresh(report)
    return _report_response(report)


@router.get(
    "/topics/{topic_id}",
    response_model=ResearchReportRead,
)
def get_topic_research(
    topic_id: UUID,
    db: Session = Depends(get_db),
) -> ResearchReportRead:
    if db.get(Topic, topic_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Topic not found",
        )
    statement = (
        select(ResearchReport)
        .where(ResearchReport.topic_id == topic_id)
        .options(
            selectinload(ResearchReport.sources),
            selectinload(ResearchReport.claims).selectinload(ResearchClaim.sources),
        )
        .order_by(ResearchReport.created_at.desc(), ResearchReport.id.desc())
        .limit(1)
    )
    report = db.scalars(statement).first()
    if report is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Research report not found",
        )
    return _report_response(report)


def _report_response(report: ResearchReport) -> ResearchReportRead:
    return ResearchReportRead(
        id=report.id,
        topic_id=report.topic_id,
        summary=report.summary,
        created_at=report.created_at,
        sources=[
            ResearchSourceRead.model_validate(source)
            for source in sorted(report.sources, key=lambda item: item.url)
        ],
        claims=[
            ResearchClaimRead(
                id=claim.id,
                statement=claim.statement,
                classification=claim.classification,
                source_ids=sorted(source.id for source in claim.sources),
            )
            for claim in report.claims
        ],
    )
