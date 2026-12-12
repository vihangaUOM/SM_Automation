import logging
import subprocess
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.api.audio import latest_audio, stored_audio_path
from backend.app.config import settings
from backend.app.database.session import get_db
from backend.app.models import GeneratedScript
from backend.app.services.scene_images import scene_image_path
from backend.app.services.video_render import FPS, HEIGHT, WIDTH, render_short, rendered_video_path


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/scripts", tags=["video"])


class VideoRead(BaseModel):
    script_id: UUID
    audio_id: UUID
    width: int
    height: int
    fps: int
    duration_seconds: float
    size_bytes: int
    download_url: str


def _video_path(script_id: UUID) -> Path:
    return rendered_video_path(settings.storage_path.resolve(), script_id)


@router.post("/{script_id}/video", status_code=status.HTTP_201_CREATED)
def generate_video(script_id: UUID, db: Session = Depends(get_db)) -> VideoRead:
    script = db.scalar(
        select(GeneratedScript)
        .where(GeneratedScript.id == script_id)
        .options(selectinload(GeneratedScript.scenes))
    )
    if script is None:
        raise HTTPException(status_code=404, detail="Script not found.")
    if not script.scenes:
        raise HTTPException(status_code=409, detail="The script has no scenes.")

    root = settings.storage_path.resolve()
    images = [scene_image_path(root, scene.id) for scene in script.scenes]
    missing = [
        scene.scene_order
        for scene, image in zip(script.scenes, images, strict=True)
        if not image.is_file()
    ]
    if missing:
        raise HTTPException(
            status_code=409,
            detail={"message": "Upload the missing scene images.", "scene_orders": missing},
        )

    audio = latest_audio(script_id, db)
    audio_path = stored_audio_path(audio)
    audio_id, audio_duration = audio.id, audio.duration_seconds
    weights = [scene.estimated_duration_seconds for scene in script.scenes]
    db.close()

    try:
        duration, size = render_short(
            images, weights, audio_path, audio_duration, _video_path(script_id)
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        logger.exception("Could not render video for script %s", script_id)
        raise HTTPException(status_code=500, detail="Local FFmpeg rendering failed.") from exc

    return VideoRead(
        script_id=script_id,
        audio_id=audio_id,
        width=WIDTH,
        height=HEIGHT,
        fps=FPS,
        duration_seconds=duration,
        size_bytes=size,
        download_url=f"/api/scripts/{script_id}/video",
    )


@router.get("/{script_id}/video", response_class=FileResponse)
def download_video(script_id: UUID, db: Session = Depends(get_db)) -> FileResponse:
    if db.get(GeneratedScript, script_id) is None:
        raise HTTPException(status_code=404, detail="Script not found.")
    path = _video_path(script_id)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Video has not been rendered.")
    return FileResponse(path, media_type="video/mp4", filename=f"script-{script_id}.mp4")
