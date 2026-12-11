import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.database.session import get_db
from backend.app.models import (
    GeneratedScript,
    GeneratedScriptScene,
    ResearchClaim,
    ResearchReport,
    Topic,
)
from backend.app.schemas.research import ClaimClassification, ResearchSourceRead
from backend.app.schemas.script import (
    GeneratedScriptRead,
    GeneratedScriptSceneRead,
    ScriptFactClaimRead,
    ScriptResearchClaim,
    ScriptResearchSource,
)
from backend.app.services.gemini import GeminiClient, GeminiError
from backend.app.services.gemini_dependencies import get_gemini_client
from backend.app.services.script_validation import (
    ScriptValidationError,
    validate_script_sources,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/scripts", tags=["scripts"])


@router.post(
    "/topics/{topic_id}",
    response_model=GeneratedScriptRead,
    status_code=status.HTTP_201_CREATED,
)
def generate_topic_script(
    topic_id: UUID,
    db: Session = Depends(get_db),
    gemini: GeminiClient = Depends(get_gemini_client),
) -> GeneratedScriptRead:
    topic = db.get(Topic, topic_id)
    if topic is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Topic not found",
        )

    report_statement = (
        select(ResearchReport)
        .where(ResearchReport.topic_id == topic_id)
        .options(
            selectinload(ResearchReport.claims).selectinload(ResearchClaim.sources)
        )
        .order_by(ResearchReport.created_at.desc(), ResearchReport.id.desc())
        .limit(1)
    )
    report = db.scalars(report_statement).first()
    if report is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Research the topic before generating a script.",
        )

    source_claims = [
        ScriptResearchClaim(
            id=claim.id,
            statement=claim.statement,
            classification=_claim_classification(claim.classification),
            sources=[
                ScriptResearchSource(
                    title=source.title,
                    url=source.url,
                    publisher=source.publisher,
                )
                for source in claim.sources
            ],
        )
        for claim in report.claims
    ]
    try:
        draft = gemini.generate_script(
            topic_title=topic.title,
            research_summary=report.summary,
            research_claims=source_claims,
        )
        validate_script_sources(draft, report)
    except (GeminiError, ScriptValidationError) as exc:
        logger.exception("Script generation failed for topic %s", topic_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    claims_by_id = {claim.id: claim for claim in report.claims}
    script = GeneratedScript(
        topic_id=topic_id,
        research_report_id=report.id,
        title=draft.title,
        hook=draft.hook,
        estimated_duration_seconds=draft.estimated_duration_seconds,
        hook_claims=[claims_by_id[claim_id] for claim_id in draft.hook_claim_ids],
        scenes=[
            GeneratedScriptScene(
                scene_order=scene.scene_order,
                narration=scene.narration,
                estimated_duration_seconds=scene.estimated_duration_seconds,
                visual_prompt=scene.visual_prompt,
                claims=[claims_by_id[claim_id] for claim_id in scene.claim_ids],
            )
            for scene in draft.scenes
        ],
    )
    db.add(script)
    db.commit()
    return _script_response(script)


@router.get(
    "/topics/{topic_id}",
    response_model=GeneratedScriptRead,
)
def get_topic_script(
    topic_id: UUID,
    db: Session = Depends(get_db),
) -> GeneratedScriptRead:
    if db.get(Topic, topic_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Topic not found",
        )

    statement = (
        select(GeneratedScript)
        .where(GeneratedScript.topic_id == topic_id)
        .options(
            selectinload(GeneratedScript.hook_claims).selectinload(
                ResearchClaim.sources
            ),
            selectinload(GeneratedScript.scenes)
            .selectinload(GeneratedScriptScene.claims)
            .selectinload(ResearchClaim.sources),
        )
        .order_by(GeneratedScript.created_at.desc(), GeneratedScript.id.desc())
        .limit(1)
    )
    script = db.scalars(statement).first()
    if script is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Script not found",
        )
    return _script_response(script)


def _claim_response(claim: ResearchClaim) -> ScriptFactClaimRead:
    return ScriptFactClaimRead(
        id=claim.id,
        statement=claim.statement,
        classification=_claim_classification(claim.classification),
        sources=[
            ResearchSourceRead.model_validate(source)
            for source in sorted(claim.sources, key=lambda item: item.url)
        ],
    )


def _claim_classification(value: str) -> ClaimClassification:
    if value == "established_fact":
        return "established_fact"
    if value == "scholarly_hypothesis":
        return "scholarly_hypothesis"
    if value == "legend":
        return "legend"
    raise ValueError(f"Unsupported research claim classification: {value}")


def _script_response(script: GeneratedScript) -> GeneratedScriptRead:
    scenes = sorted(script.scenes, key=lambda item: item.scene_order)
    return GeneratedScriptRead(
        id=script.id,
        topic_id=script.topic_id,
        research_report_id=script.research_report_id,
        title=script.title,
        hook=script.hook,
        narration="\n".join(scene.narration for scene in scenes),
        estimated_duration_seconds=script.estimated_duration_seconds,
        created_at=script.created_at,
        hook_claims=[
            _claim_response(claim)
            for claim in sorted(script.hook_claims, key=lambda item: str(item.id))
        ],
        scenes=[
            GeneratedScriptSceneRead(
                scene_order=scene.scene_order,
                narration=scene.narration,
                estimated_duration_seconds=scene.estimated_duration_seconds,
                visual_prompt=scene.visual_prompt,
                claims=[
                    _claim_response(claim)
                    for claim in sorted(scene.claims, key=lambda item: str(item.id))
                ],
            )
            for scene in scenes
        ],
    )
