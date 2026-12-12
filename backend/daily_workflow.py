import argparse
import json
import signal
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, time, timezone
from pathlib import Path
from threading import Event, Thread
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from filelock import FileLock, Timeout
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config import settings
from backend.app.services.youtube_thumbnail import YouTubeWorkflowError
from backend.auto_upload_youtube import UploadProcessingPending
from backend.continuous_production import upload_episode
from backend.museum_production import create_museum_episode
from backend.run_workflow import WorkflowError, run_topic


WORKER_HEARTBEAT_INTERVAL = 30


def _open_queue(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=15)
    connection.row_factory = sqlite3.Row
    try:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS queue (
                topic_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                queued_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                detail TEXT
            );
            CREATE TABLE IF NOT EXISTS daily_runs (
                run_date TEXT PRIMARY KEY,
                topic_id TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                detail TEXT
            );
            CREATE TABLE IF NOT EXISTS automatic_topics (
                run_date TEXT PRIMARY KEY,
                topic_id TEXT UNIQUE,
                detail TEXT
            );
        """)
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def enqueue(path: Path, topic_id: UUID, *, automatic_date: str | None = None) -> str:
    timestamp = datetime.now(timezone.utc).isoformat()
    with closing(_open_queue(path)) as db, db:
        db.execute(
            """
            INSERT INTO queue (topic_id, status, queued_at, updated_at) VALUES (?, 'queued', ?, ?)
            ON CONFLICT(topic_id) DO UPDATE SET status = 'queued',
                queued_at = excluded.queued_at, updated_at = excluded.updated_at, detail = NULL
            WHERE queue.status IN ('failed', 'needs_images')
            """,
            (str(topic_id), timestamp, timestamp),
        )
        if automatic_date is not None:
            db.execute(
                "INSERT INTO automatic_topics (run_date, topic_id) VALUES (?, ?)",
                (automatic_date, str(topic_id)),
            )
        return db.execute("SELECT status FROM queue WHERE topic_id = ?", (str(topic_id),)).fetchone()["status"]


def retry_queued_topic(path: Path, topic_id: UUID) -> bool:
    """Queue an existing failed job without creating a job or consuming a new slot."""
    if not path.is_file():
        return False
    timestamp = datetime.now(timezone.utc).isoformat()
    with closing(_open_queue(path)) as db, db:
        db.execute(
            """
            UPDATE queue SET status = 'queued', queued_at = ?, updated_at = ?, detail = NULL
            WHERE topic_id = ? AND status IN ('failed', 'needs_images')
            """,
            (timestamp, timestamp, str(topic_id)),
        )
        row = db.execute("SELECT status FROM queue WHERE topic_id = ?", (str(topic_id),)).fetchone()
        return bool(row and row["status"] == "queued")


def _write_heartbeat(path: Path, stop: Event) -> None:
    while not stop.is_set():
        try:
            path.touch()
        except OSError as exc:
            print(f"Could not update the daily worker heartbeat ({type(exc).__name__}).", file=sys.stderr)
        stop.wait(WORKER_HEARTBEAT_INTERVAL)


def _claim(path: Path, run_date: str) -> UUID | None:
    timestamp = datetime.now(timezone.utc).isoformat()
    with closing(_open_queue(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        # The worker lock is held, so earlier running records came from an interrupted process.
        db.execute(
            """
            UPDATE queue SET status = 'queued', updated_at = ?, detail = NULL
            WHERE status = 'running' AND topic_id IN (
                SELECT topic_id FROM daily_runs WHERE status = 'running' AND run_date < ?
            )
            """,
            (timestamp, run_date),
        )
        db.execute(
            """
            UPDATE daily_runs SET status = 'interrupted', finished_at = ?
            WHERE status = 'running' AND run_date < ?
            """,
            (timestamp, run_date),
        )
        today = db.execute(
            "SELECT topic_id, status FROM daily_runs WHERE run_date = ?", (run_date,),
        ).fetchone()
        if today:
            if today["status"] == "ready_for_review" and settings.daily_youtube_public:
                topic_id = today["topic_id"]
                db.execute(
                    "UPDATE daily_runs SET status = 'running', finished_at = NULL, detail = NULL WHERE run_date = ?",
                    (run_date,),
                )
                db.execute(
                    "UPDATE queue SET status = 'running', updated_at = ?, detail = NULL WHERE topic_id = ?",
                    (timestamp, topic_id),
                )
                return UUID(topic_id)
            return UUID(today["topic_id"]) if today["status"] == "running" else None
        job = db.execute(
            "SELECT topic_id FROM queue WHERE status = 'queued' ORDER BY queued_at, topic_id LIMIT 1"
        ).fetchone()
        if not job:
            return None
        topic_id = job["topic_id"]
        db.execute(
            "INSERT INTO daily_runs (run_date, topic_id, status, started_at) VALUES (?, ?, 'running', ?)",
            (run_date, topic_id, timestamp),
        )
        db.execute(
            "UPDATE queue SET status = 'running', updated_at = ? WHERE topic_id = ?",
            (timestamp, topic_id),
        )
    return UUID(topic_id)


def _start_automatic_topic(storage: Path, path: Path, run_date: str) -> str | None:
    with closing(_open_queue(path)) as db:
        already_attempted = db.execute(
            "SELECT 1 FROM automatic_topics WHERE run_date = ? UNION ALL "
            "SELECT 1 FROM daily_runs WHERE run_date = ?", (run_date, run_date),
        ).fetchone()
    if already_attempted:
        return None
    try:
        if settings.daily_youtube_public and (
            not settings.daily_youtube_channel_id or settings.daily_youtube_credentials_file is None
            or not settings.daily_youtube_credentials_file.is_file()
            or settings.daily_youtube_made_for_kids is None
        ):
            raise WorkflowError("Set the YouTube channel, OAuth credential file and audience for public uploads.")
        enqueue(path, create_museum_episode(storage, date.fromisoformat(run_date)), automatic_date=run_date)
        return "queued"
    except (WorkflowError, httpx.HTTPError, ValueError, KeyError, OSError, SQLAlchemyError) as exc:
        detail = str(exc) if isinstance(exc, WorkflowError) else f"Museum episode setup failed ({type(exc).__name__})."
        with closing(_open_queue(path)) as db, db:
            db.execute(
                "INSERT INTO automatic_topics (run_date, detail) VALUES (?, ?)",
                (run_date, detail),
            )
        print(f"{run_date} automatic topic failed: {detail}", file=sys.stderr, flush=True)
        return "failed"


def run_due(storage: Path, local_now: datetime, scheduled_time: time) -> str | None:
    if local_now.time() < scheduled_time:
        return None
    path = storage / "daily" / "queue.sqlite3"
    run_date = local_now.date().isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(str(path.with_suffix(".worker.lock")), timeout=0):
            topic_id = _claim(path, run_date)
            if topic_id is None and settings.daily_create_topics:
                result = _start_automatic_topic(storage, path, run_date)
                if result == "failed":
                    return result
                if result == "queued":
                    topic_id = _claim(path, run_date)
            if topic_id is None:
                return None
            with closing(_open_queue(path)) as db:
                automatic = db.execute(
                    "SELECT 1 FROM automatic_topics WHERE topic_id = ?", (str(topic_id),),
                ).fetchone() is not None
            print(f"{run_date} daily workflow: {topic_id}", flush=True)
            images = storage / "incoming" / str(topic_id)
            try:
                run = run_topic(topic_id, images_dir=images if images.is_dir() else None)
                status = run.status
                detail = None
                if status == "needs_images":
                    detail = f"Missing scenes: {', '.join(map(str, run.missing_scene_orders))}"
                elif status == "failed":
                    detail = f"{run.stage}: {run.error}"
                elif status == "ready_for_review" and settings.daily_youtube_public:
                    if run.script_id is None:
                        raise WorkflowError("The finished workflow is missing its script.")
                    upload_episode(storage, topic_id, run.script_id, museum_visuals=automatic)
                    status = "scheduled"
            except UploadProcessingPending as exc:
                print(f"{run_date} {exc}", flush=True)
                return "running"
            except YouTubeWorkflowError as exc:
                status, detail = "failed", f"YouTube upload: {exc}"
            except (WorkflowError, httpx.RequestError, ValueError, KeyError) as exc:
                status, detail = "failed", str(exc)
            timestamp = datetime.now(timezone.utc).isoformat()
            with closing(_open_queue(path)) as db, db:
                db.execute(
                    "UPDATE daily_runs SET status = ?, detail = ?, finished_at = ? WHERE run_date = ?",
                    (status, detail, timestamp, run_date),
                )
                db.execute(
                    "UPDATE queue SET status = ?, detail = ?, updated_at = ? WHERE topic_id = ?",
                    (status, detail, timestamp, str(topic_id)),
                )
            print(f"{run_date} daily workflow: {status}", flush=True)
            return status
    except Timeout:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Schedule one queued Shorts workflow per local day.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("enqueue", help="Queue a saved topic or resume a job waiting for input.")
    commands.choices["enqueue"].add_argument("topic_id", type=UUID)
    commands.add_parser("status", help="Show the queue and recent runs.")
    commands.add_parser("run-due", help="Run the scheduled job if the daily time has passed.")
    commands.add_parser("serve", help="Keep checking for the daily job.")
    args = parser.parse_args()
    storage = settings.storage_path.resolve()
    path = storage / "daily" / "queue.sqlite3"
    try:
        if args.command == "enqueue":
            print(f"{args.topic_id}: {enqueue(path, args.topic_id)}")
            return 0
        if args.command == "status":
            with closing(_open_queue(path)) as db:
                queue = db.execute("SELECT * FROM queue ORDER BY queued_at, topic_id")
                recent = db.execute("SELECT * FROM daily_runs ORDER BY run_date DESC LIMIT 7")
                automatic = db.execute(
                    "SELECT * FROM automatic_topics ORDER BY run_date DESC LIMIT 7",
                )
                print(json.dumps({"queue": [dict(row) for row in queue],
                                  "recent_runs": [dict(row) for row in recent],
                                  "automatic_topics": [dict(row) for row in automatic]}, indent=2))
            return 0

        zone = ZoneInfo(settings.daily_timezone)
        scheduled_time = settings.daily_run_time
        if scheduled_time.tzinfo is not None:
            parser.error("DAILY_RUN_TIME must be a local time such as 09:00")
        if args.command == "run-due":
            status = run_due(storage, datetime.now(zone), scheduled_time)
            if status is None:
                print("No queued job is due.")
            return int(status == "failed")

        stop = Event()

        def stop_worker(signum, frame):
            stop.set()

        signal.signal(signal.SIGTERM, stop_worker)
        signal.signal(signal.SIGINT, stop_worker)
        path.parent.mkdir(parents=True, exist_ok=True)
        heartbeat = Thread(target=_write_heartbeat, args=(path.parent / "worker-heartbeat", stop), daemon=True)
        heartbeat.start()
        print(f"Daily workflow scheduled for {scheduled_time:%H:%M} {zone.key}.", flush=True)
        while not stop.is_set():
            run_due(storage, datetime.now(zone), scheduled_time)
            stop.wait(30)
    except (OSError, sqlite3.Error, ZoneInfoNotFoundError) as exc:
        print(f"Daily workflow failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
