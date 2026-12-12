import logging
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from backend.app.config import settings
from backend.app.database.session import get_db
from backend.app.models import GeneratedAudio, GeneratedScript
from backend.app.schemas.audio import GeneratedAudioRead
from backend.app.services.piper_tts import (
    PiperConfigurationError,
    PiperSynthesisError,
    PiperUnavailableError,
    synthesize_narration,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/scripts", tags=["audio"])


@router.post(
    "/{script_id}/audio",
    response_model=GeneratedAudioRead,
    status_code=status.HTTP_201_CREATED,
)
def generate_script_audio(
    script_id: UUID,
    db: Session = Depends(get_db),
) -> GeneratedAudioRead:
    script = db.scalars(
        select(GeneratedScript)
        .where(GeneratedScript.id == script_id)
        .options(selectinload(GeneratedScript.scenes))
    ).first()
    if script is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Script not found",
        )

    voice_id = settings.piper_voice_id
    if not voice_id:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Configure an approved Piper voice before generating audio.",
        )

    narration = "\n".join(
        scene.narration
        for scene in sorted(script.scenes, key=lambda item: item.scene_order)
    )
    audio_id = uuid4()
    try:
        generated = synthesize_narration(
            narration=narration,
            piper_url=settings.piper_tts_url,
            voice_id=voice_id,
            model_path=settings.piper_model_path,
            model_card_path=settings.piper_model_card_path,
            output_directory=settings.storage_path.resolve() / "audio",
            audio_id=audio_id,
            sentence_silence=settings.piper_sentence_silence,
        )
    except PiperConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except PiperUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except PiperSynthesisError as exc:
        logger.exception("Piper audio generation failed for script %s", script_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    audio = GeneratedAudio(
        id=audio_id,
        script_id=script_id,
        voice_id=voice_id,
        model_sha256=generated.model_sha256,
        file_path=generated.path.relative_to(settings.storage_path.resolve()).as_posix(),
        duration_seconds=generated.duration_seconds,
        sample_rate=generated.sample_rate,
        channels=generated.channels,
        sample_width_bytes=generated.sample_width_bytes,
    )
    db.add(audio)
    try:
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        generated.path.unlink(missing_ok=True)
        logger.exception("Could not save generated audio metadata for script %s", script_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Audio was generated but its metadata could not be saved.",
        ) from exc
    db.refresh(audio)
    return _audio_response(audio)


@router.get(
    "/{script_id}/audio/metadata",
    response_model=GeneratedAudioRead,
)
def get_script_audio_metadata(
    script_id: UUID,
    db: Session = Depends(get_db),
) -> GeneratedAudioRead:
    audio = latest_audio(script_id, db)
    return _audio_response(audio)


@router.get("/{script_id}/audio")
def download_script_audio(
    script_id: UUID,
    db: Session = Depends(get_db),
) -> FileResponse:
    audio = latest_audio(script_id, db)
    return FileResponse(
        path=stored_audio_path(audio),
        media_type="audio/wav",
        filename=f"script-{script_id}-narration.wav",
    )


def stored_audio_path(audio: GeneratedAudio) -> Path:
    storage_root = settings.storage_path.resolve()
    audio_path = (storage_root / audio.file_path).resolve()
    if not audio_path.is_relative_to(storage_root):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Generated audio path is invalid.",
        )
    if not audio_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Generated audio file is no longer available.",
        )
    return audio_path


def latest_audio(script_id: UUID, db: Session) -> GeneratedAudio:
    if db.get(GeneratedScript, script_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Script not found",
        )
    statement = (
        select(GeneratedAudio)
        .where(GeneratedAudio.script_id == script_id)
        .order_by(GeneratedAudio.created_at.desc(), GeneratedAudio.id.desc())
        .limit(1)
    )
    audio = db.scalars(statement).first()
    if audio is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Audio has not been generated for this script.",
        )
    return audio


def _audio_response(audio: GeneratedAudio) -> GeneratedAudioRead:
    return GeneratedAudioRead(
        id=audio.id,
        script_id=audio.script_id,
        voice_id=audio.voice_id,
        model_sha256=audio.model_sha256,
        duration_seconds=audio.duration_seconds,
        sample_rate=audio.sample_rate,
        channels=audio.channels,
        sample_width_bytes=audio.sample_width_bytes,
        created_at=audio.created_at,
        download_url=f"/api/scripts/{audio.script_id}/audio",
    )
