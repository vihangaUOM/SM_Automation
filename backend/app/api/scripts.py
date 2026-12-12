import logging
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.config import settings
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
    VisualPlanRead,
    VisualPlanScene,
)
from backend.app.services.gemini import GeminiClient, GeminiError
from backend.app.services.gemini_dependencies import get_gemini_client
from backend.app.services.scene_images import MAX_IMAGE_BYTES, save_scene_image, scene_image_path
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


@router.get("/{script_id}/visual-plan", response_model=VisualPlanRead)
def get_visual_plan(
    script_id: UUID,
    db: Session = Depends(get_db),
) -> VisualPlanRead:
    statement = (
        select(GeneratedScript)
        .where(GeneratedScript.id == script_id)
        .options(selectinload(GeneratedScript.scenes))
    )
    script = db.scalars(statement).first()
    if script is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Script not found",
        )

    scenes = []
    start = 0
    for scene in script.scenes:
        end = start + scene.estimated_duration_seconds
        image_path = _scene_image_path(scene.id)
        scenes.append(
            VisualPlanScene(
                scene_order=scene.scene_order,
                visual_prompt=scene.visual_prompt,
                narration=scene.narration,
                estimated_start_seconds=start,
                estimated_end_seconds=end,
                image_url=(
                    f"/api/scripts/{script.id}/scenes/{scene.scene_order}/image"
                    if image_path.is_file()
                    else None
                ),
            )
        )
        start = end

    return VisualPlanRead(
        script_id=script.id,
        title=script.title,
        estimated_duration_seconds=start,
        scenes=scenes,
    )


def _scene_image_path(scene_id: UUID) -> Path:
    return scene_image_path(settings.storage_path.resolve(), scene_id)


def _get_scene_image_id(
    script_id: UUID,
    scene_order: int,
    db: Session = Depends(get_db),
) -> UUID:
    scene_id = db.scalar(
        select(GeneratedScriptScene.id).where(
            GeneratedScriptScene.script_id == script_id,
            GeneratedScriptScene.scene_order == scene_order,
        )
    )
    if scene_id is None:
        raise HTTPException(status_code=404, detail="Script scene not found.")
    return scene_id


@router.put(
    "/{script_id}/scenes/{scene_order}/image",
    status_code=status.HTTP_204_NO_CONTENT,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "image/png": {"schema": {"type": "string", "format": "binary"}},
                "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
            },
        },
    },
)
async def upload_scene_image(
    request: Request,
    scene_id: UUID = Depends(_get_scene_image_id),
) -> Response:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    formats = {"image/png": "PNG", "image/jpeg": "JPEG"}
    if content_type not in formats:
        raise HTTPException(status_code=415, detail="Upload a PNG or JPEG image.")

    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Image exceeds 10 MiB.")
        content.extend(chunk)

    try:
        await run_in_threadpool(
            save_scene_image, content, formats[content_type], _scene_image_path(scene_id)
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{script_id}/scenes/{scene_order}/image", response_class=FileResponse)
def get_scene_image(scene_id: UUID = Depends(_get_scene_image_id)) -> FileResponse:
    image_path = _scene_image_path(scene_id)
    if not image_path.is_file():
        raise HTTPException(status_code=404, detail="Scene image not found.")
    return FileResponse(image_path, media_type="image/png")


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
