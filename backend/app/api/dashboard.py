import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.api.audio import latest_audio, stored_audio_path
from backend.app.config import settings
from backend.app.database.session import get_db
from backend.app.models import GeneratedScript, ResearchReport, Topic
from backend.app.services.scene_images import scene_image_path
from backend.app.services.video_render import rendered_video_path
from backend.auto_upload_youtube import PUBLICATION_DELAY
from backend.daily_workflow import WORKER_HEARTBEAT_INTERVAL, retry_queued_topic
from backend.run_workflow import WorkflowRun


ASSETS = Path(__file__).resolve().parents[1] / "dashboard"
router = APIRouter(tags=["dashboard"])
FAILURE_STAGE_LABELS = {
    "backend": "Backend",
    "research": "Research",
    "script": "Script",
    "narration": "Narration",
    "visuals": "Scene images",
    "render": "Video render",
    "youtube upload": "YouTube upload",
}


class RetryRequest(BaseModel):
    action: Literal["retry"]


def mount_dashboard(app) -> None:
    app.include_router(router)
    app.mount("/dashboard/assets", StaticFiles(directory=ASSETS), name="dashboard-assets")


@router.get("/dashboard", include_in_schema=False)
def dashboard_page() -> FileResponse:
    return FileResponse(ASSETS / "index.html", media_type="text/html")


def _queue_snapshot(root: Path, today: str) -> tuple[dict, dict | None, dict | None, bool]:
    path = root / "daily" / "queue.sqlite3"
    if not path.is_file():
        return {}, None, None, True
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            queue = {
                row["topic_id"]: dict(row)
                for row in db.execute("SELECT topic_id, status, updated_at, detail FROM queue ORDER BY updated_at DESC")
            }
            run = db.execute(
                "SELECT status, topic_id FROM daily_runs WHERE run_date = ?", (today,),
            ).fetchone()
            automatic = None
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'automatic_topics'",
            ).fetchone():
                automatic = db.execute(
                    "SELECT run_date, detail FROM automatic_topics ORDER BY run_date DESC LIMIT 1",
                ).fetchone()
                if run is None and automatic and automatic["run_date"] == today and automatic["detail"]:
                    run = {"status": "failed", "topic_error": automatic["detail"]}
            return queue, dict(run) if run else None, dict(automatic) if automatic else None, True
    except sqlite3.Error:
        return {}, None, None, False


def _schedule(now: datetime, queue: dict, run: dict | None, available: bool) -> dict:
    due = datetime.combine(now.date(), settings.daily_run_time, tzinfo=now.tzinfo)
    if not available:
        label, next_at = "Queue unavailable", None
    elif run and run.get("topic_error"):
        label, next_at = "Topic selection failed", due + timedelta(days=1)
    elif run:
        label, next_at = "Next daily slot", due + timedelta(days=1)
    elif now < due:
        label, next_at = "Next daily slot", due
    elif settings.daily_create_topics or "queued" in queue.values():
        label, next_at = "Daily window open", now
    else:
        label, next_at = "Queue empty", due + timedelta(days=1)
    return {
        "server_time": now.isoformat(),
        "next_at": next_at.isoformat() if next_at else None,
        "time": settings.daily_run_time.strftime("%H:%M"),
        "timezone": settings.daily_timezone,
        "label": label,
        "queue_available": available,
    }


def _stage(label: str, status: str, detail: str, href: str | None = None) -> dict:
    return {"label": label, "status": status, "detail": detail, "href": href}


def _workflow(root: Path, topic_id: UUID) -> WorkflowRun | None:
    try:
        run = WorkflowRun.model_validate_json(
            (root / "workflows" / f"{topic_id}.json").read_text(encoding="utf-8")
        )
    except (OSError, ValidationError, UnicodeError):
        return None
    return run if run.topic_id == topic_id else None


def _upload_stage(root: Path, script_id: UUID, rendered: bool) -> dict:
    try:
        record = json.loads((root / "youtube" / f"{script_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    if isinstance(record, dict):
        video_id = record.get("video_id")
        if (
            record.get("status") == "uploaded"
            and isinstance(video_id, str)
            and re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id)
        ):
            visibility = record.get("privacy")
            detail = f"{visibility.capitalize()} upload recorded." if isinstance(visibility, str) and visibility in {
                "private", "public", "unlisted"
            } else "YouTube upload recorded."
            if visibility != "public" and isinstance(record.get("publish_at"), str):
                try:
                    release = datetime.fromisoformat(record["publish_at"])
                    local = release.astimezone(ZoneInfo(settings.daily_timezone))
                    detail = f"Public release scheduled for {local:%Y-%m-%d %H:%M} ({local.tzinfo})."
                except ValueError:
                    pass
            return _stage("YouTube upload", "complete", detail, f"https://www.youtube.com/watch?v={video_id}")
        if record.get("status") == "pending":
            return _stage("YouTube upload", "waiting", "Upload confirmation is pending.")
    if rendered:
        detail = (
            "Waiting for the daily worker to upload this video." if settings.daily_youtube_public
            else "Private upload follows video review."
        )
        return _stage("YouTube upload", "waiting", detail)
    return _stage("YouTube upload", "pending", "Waiting for the render.")


def _topic_progress(db: Session, root: Path, topic: Topic) -> dict:
    run = _workflow(root, topic.id)
    script_query = (
        select(GeneratedScript)
        .where(GeneratedScript.topic_id == topic.id)
        .options(selectinload(GeneratedScript.scenes))
        .order_by(GeneratedScript.created_at.desc(), GeneratedScript.id.desc())
        .limit(1)
    )
    script = None
    if run and run.script_id:
        script = db.scalar(script_query.where(GeneratedScript.id == run.script_id))
    if script is None:
        script = db.scalar(script_query)
    report_id = script.research_report_id if script else db.scalar(
        select(ResearchReport.id).where(ResearchReport.topic_id == topic.id).limit(1)
    )
    stages = {
        "topic": _stage("Topic", "complete", "Topic saved."),
        "research": _stage("Research", "complete", "Source report saved.") if report_id
        else _stage("Research", "pending", "Waiting for research."),
        "script": _stage("Script", "pending", "Waiting for the script."),
        "narration": _stage("Narration", "pending", "Waiting for the script."),
        "visuals": _stage("Scene images", "pending", "Waiting for scene prompts."),
        "render": _stage("Video render", "pending", "Waiting for production assets."),
        "upload": _stage("YouTube upload", "pending", "Waiting for the render."),
    }
    if not report_id and topic.research_status == "research_failed":
        stages["research"] = _stage("Research", "failed", "The research request failed.")
    if script:
        stages["script"] = _stage("Script", "complete", f"{script.estimated_duration_seconds}-second script saved.")
        try:
            audio = latest_audio(script.id, db)
            stored_audio_path(audio)
        except HTTPException as exc:
            stages["narration"] = _stage(
                "Narration", "pending" if exc.status_code == 404 else "waiting",
                "Waiting for narration." if exc.status_code == 404 else "Narration file is unavailable.",
            )
        else:
            stages["narration"] = _stage("Narration", "complete", f"{audio.duration_seconds:.1f} seconds of audio.")
        count = len(script.scenes)
        ready = sum(scene_image_path(root, scene.id).is_file() for scene in script.scenes)
        stages["visuals"] = _stage(
            "Scene images", "complete" if count and ready == count else "waiting",
            f"{ready} of {count} images attached.",
        )
        rendered = rendered_video_path(root, script.id).is_file()
        if rendered:
            stages["render"] = _stage(
                "Video render", "complete", "MP4 ready to download.", f"/api/scripts/{script.id}/video",
            )
        stages["upload"] = _upload_stage(root, script.id, rendered)
    if run and run.stage in stages and run.status in {"running", "failed"}:
        stage = stages[run.stage]
        if stage["status"] != "complete" or run.stage == "render":
            stage["status"] = run.status
            stage["detail"] = run.error or "Processing."
    workflow_error = run.error if run and stages.get(run.stage, {}).get("detail") != run.error else None
    return {
        "id": str(topic.id), "title": topic.title, "category": topic.category,
        "stages": list(stages.values()), "workflow_error": workflow_error,
    }


def _failures(root: Path, now: datetime, queue: dict, topics: dict, automatic: dict | None, available: bool) -> list[dict]:
    if not available:
        return [{
            "title": "Daily queue unavailable", "stage": "Scheduler",
            "detail": "The dashboard could not read the daily queue.",
        }]
    failures = []
    heartbeat = root / "daily" / "worker-heartbeat"
    try:
        last_seen = datetime.fromtimestamp(heartbeat.stat().st_mtime, tz=UTC)
    except OSError:
        last_seen = None
    if (settings.daily_create_topics or last_seen) and (
        last_seen is None or now - last_seen > timedelta(seconds=4 * WORKER_HEARTBEAT_INTERVAL)
    ):
        failures.append({
            "title": "Daily worker unavailable", "stage": "Scheduler",
            "detail": "The dashboard is waiting for a recent heartbeat from the daily worker.",
            "occurred_at": last_seen.isoformat() if last_seen else None,
        })
    if automatic and automatic["detail"]:
        failures.append({
            "title": "Automatic topic selection failed", "stage": "Topic",
            "detail": automatic["detail"], "occurred_on": automatic["run_date"],
        })
    for topic_id, row in queue.items():
        status = row["status"]
        if status not in {"failed", "needs_images"}:
            continue
        detail = row["detail"] or "The workflow needs attention."
        prefix, separator, message = detail.partition(":")
        stage = FAILURE_STAGE_LABELS.get(prefix.casefold()) if separator else None
        if stage:
            detail = message.strip()
        stage = stage or ("Scene images" if status == "needs_images" else "Production")
        topic = topics.get(topic_id)
        failures.append({
            "title": topic.title if topic else "Removed topic",
            "stage": stage, "detail": detail, "occurred_at": row["updated_at"],
            "topic_id": topic_id if topic else None,
        })
    return failures


@router.post("/api/dashboard/topics/{topic_id}/retry", status_code=202)
def dashboard_retry_topic(topic_id: UUID, request: RetryRequest, db: Session = Depends(get_db)) -> dict:
    if db.get(Topic, topic_id) is None:
        raise HTTPException(status_code=404, detail="Topic not found.")
    path = settings.storage_path.resolve() / "daily" / "queue.sqlite3"
    try:
        queued = retry_queued_topic(path, topic_id)
    except (OSError, sqlite3.Error) as exc:
        raise HTTPException(status_code=503, detail="The daily queue is unavailable.") from exc
    if not queued:
        raise HTTPException(status_code=409, detail="This topic no longer has a job that can be retried.")
    return {"status": "queued"}


@router.get("/api/dashboard")
def dashboard_data(topic_id: UUID | None = None, db: Session = Depends(get_db)) -> JSONResponse:
    now = datetime.now(ZoneInfo(settings.daily_timezone))
    root = settings.storage_path.resolve()
    rows, today_run, automatic, available = _queue_snapshot(root, now.date().isoformat())
    queue = {topic_id: row["status"] for topic_id, row in rows.items()}
    topics = list(db.scalars(select(Topic).order_by(Topic.created_at.desc(), Topic.id.desc())))
    failures = _failures(root, now, rows, {str(topic.id): topic for topic in topics}, automatic, available)
    selected = next((topic for topic in topics if topic.id == topic_id), None)
    if topic_id is not None and selected is None:
        raise HTTPException(status_code=404, detail="Topic not found.")
    if selected is None and topics:
        selected = next((topic for topic in topics if queue.get(str(topic.id)) == "running"), topics[0])
    progress = _topic_progress(db, root, selected) if selected else None
    if progress:
        failure = next((item for item in failures if item.get("topic_id") == progress["id"]), None)
        if failure:
            for stage in progress["stages"]:
                if stage["label"] == failure["stage"]:
                    stage.update(status="failed", detail=failure["detail"])
                    if progress["workflow_error"] == failure["detail"]:
                        progress["workflow_error"] = None
                    break
    return JSONResponse({
        "schedule": _schedule(now, queue, today_run, available),
        "upload": {
            "automatic": settings.daily_youtube_public,
            "delay_minutes": int(PUBLICATION_DELAY.total_seconds() // 60),
        },
        "counts": {
            "queued": sum(status == "queued" for status in queue.values()),
            "ready": sum(status in {"ready_for_review", "scheduled"} for status in queue.values()),
            "attention": len(failures),
        } if available else None,
        "failures": failures,
        "topics": [
            {"id": str(topic.id), "title": topic.title, "category": topic.category,
             "queue_status": queue.get(str(topic.id))}
            for topic in topics
        ],
        "selected": progress,
    }, headers={"Cache-Control": "no-store"})
