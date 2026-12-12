import json
from contextlib import closing
from datetime import datetime, time, timedelta
from os import utime
from uuid import UUID
from zoneinfo import ZoneInfo

from backend.app.api.dashboard import _schedule
from backend.app.config import settings
from backend.app.database.session import get_db
from backend.app.main import app
from backend.app.models import GeneratedScript, GeneratedScriptScene, ResearchReport, Topic
from backend.app.services.scene_images import scene_image_path
from backend.app.services.video_render import rendered_video_path
from backend.daily_workflow import _open_queue, enqueue
from backend.run_workflow import WorkflowRun


def test_countdown_tracks_the_local_day_and_the_daily_slot(monkeypatch):
    monkeypatch.setattr(settings, "daily_run_time", time(9))
    monkeypatch.setattr(settings, "daily_timezone", "Asia/Colombo")
    now = datetime(2026, 12, 11, 12, tzinfo=ZoneInfo("Asia/Colombo"))
    queued = {"topic": "queued"}
    assert _schedule(now.replace(hour=7), queued, None, True)["next_at"] == "2026-12-11T09:00:00+05:30"
    assert _schedule(now, queued, None, True)["label"] == "Daily window open"
    assert _schedule(now, queued, {"status": "running"}, True)["next_at"] == "2026-12-12T09:00:00+05:30"
    assert _schedule(now, {}, None, True)["next_at"] == "2026-12-12T09:00:00+05:30"
    assert _schedule(now, {}, None, False)["next_at"] is None


def test_dashboard_reads_stage_assets_and_recorded_upload(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_path", tmp_path)
    assert client.get("/dashboard").status_code == 200
    assert client.get("/dashboard/assets/dashboard.js").status_code == 200
    assert client.get("/api/dashboard").json()["selected"] is None
    topic_id = UUID(client.post("/api/topics/", json={"title": "The Mary Celeste"}).json()["id"])
    provider = app.dependency_overrides[get_db]()
    db = next(provider)
    try:
        report = ResearchReport(topic=db.get(Topic, topic_id), summary="Saved research report for the pilot.")
        db.add(report)
        db.flush()
        script = GeneratedScript(
            topic_id=topic_id, research_report_id=report.id, title="The Mary Celeste",
            hook="This is a short test.", estimated_duration_seconds=48,
            scenes=[
                GeneratedScriptScene(scene_order=1, narration="Test narration.", estimated_duration_seconds=48,
                                     visual_prompt="A test scene image for the dashboard."),
            ],
        )
        db.add(script)
        db.commit()
        script_id, scene_id = script.id, script.scenes[0].id
    finally:
        provider.close()

    enqueue(tmp_path / "daily" / "queue.sqlite3", topic_id)
    image = scene_image_path(tmp_path, scene_id)
    image.parent.mkdir()
    image.touch()
    video = rendered_video_path(tmp_path, script_id)
    video.parent.mkdir()
    video.touch()
    receipts = tmp_path / "youtube"
    receipts.mkdir()
    (receipts / f"{script_id}.json").write_text(
        json.dumps({"status": "uploaded", "video_id": "TGPpN11yPg4", "privacy": "private"}),
        encoding="utf-8",
    )
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / f"{topic_id}.json").write_text(WorkflowRun(
        topic_id=topic_id, script_id=script_id, stage="narration", status="failed", error="Piper is unavailable.",
    ).model_dump_json(), encoding="utf-8")

    response = client.get(f"/api/dashboard?topic_id={topic_id}")
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["counts"]["queued"] == 1
    stages = {stage["label"]: stage for stage in data["selected"]["stages"]}
    assert stages["Research"]["status"] == "complete"
    assert stages["Narration"]["status"] == "failed"
    assert stages["Narration"]["detail"] == "Piper is unavailable."
    assert stages["Scene images"]["detail"] == "1 of 1 images attached."
    assert stages["Video render"]["href"] == f"/api/scripts/{script_id}/video"
    assert stages["YouTube upload"]["status"] == "complete"
    assert stages["YouTube upload"]["href"] == "https://www.youtube.com/watch?v=TGPpN11yPg4"


def test_failed_upload_can_be_requeued_from_dashboard(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_path", tmp_path)
    topic = client.post("/api/topics/", json={"title": "An interrupted upload"}).json()
    complete = client.post("/api/topics/", json={"title": "An already completed topic"}).json()
    path = tmp_path / "daily" / "queue.sqlite3"
    enqueue(path, UUID(topic["id"]))
    enqueue(path, UUID(complete["id"]))
    now = datetime.now(ZoneInfo(settings.daily_timezone))
    with closing(_open_queue(path)) as db, db:
        db.execute(
            "UPDATE queue SET status = 'failed', detail = ? WHERE topic_id = ?",
            ("YouTube upload: Authorization expired.", topic["id"]),
        )
        db.execute("UPDATE queue SET status = 'scheduled' WHERE topic_id = ?", (complete["id"],))
        db.execute(
            "INSERT INTO daily_runs (run_date, topic_id, status, started_at) VALUES (?, ?, 'failed', ?)",
            (now.date().isoformat(), topic["id"], now.isoformat()),
        )

    response = client.get("/api/dashboard", params={"topic_id": topic["id"]}).json()
    failure = response["failures"][0]
    assert response["counts"]["attention"] == response["counts"]["ready"] == 1
    assert failure["topic_id"] == topic["id"] and failure["detail"] == "Authorization expired."
    stages = {stage["label"]: stage for stage in response["selected"]["stages"]}
    assert stages["YouTube upload"]["status"] == "failed"
    retry_path = f"/api/dashboard/topics/{topic['id']}/retry"
    assert client.post(retry_path, data={"action": "retry"}).status_code == 422
    assert client.post(
        f"/api/dashboard/topics/{complete['id']}/retry", json={"action": "retry"},
    ).status_code == 409
    assert client.post(retry_path, json={"action": "retry"}).status_code == 202
    after = client.get("/api/dashboard").json()
    assert after["failures"] == [] and after["counts"]["queued"] == 1
    assert after["schedule"]["next_at"] == response["schedule"]["next_at"]


def test_dashboard_reports_stale_heartbeat_and_failed_topic_selection(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_path", tmp_path)
    monkeypatch.setattr(settings, "daily_create_topics", True)
    monkeypatch.setattr(settings, "daily_youtube_public", True)
    root = tmp_path / "daily"
    today = datetime.now(ZoneInfo(settings.daily_timezone))
    with closing(_open_queue(root / "queue.sqlite3")) as db, db:
        db.execute(
            "INSERT INTO automatic_topics (run_date, detail) VALUES (?, ?)",
            (today.date().isoformat(), "Collection service unavailable."),
        )
    heartbeat = root / "worker-heartbeat"
    heartbeat.touch()
    stale = (today - timedelta(minutes=5)).timestamp()
    utime(heartbeat, (stale, stale))
    status = client.get("/api/dashboard").json()
    assert status["counts"]["attention"] == 2
    assert [item["title"] for item in status["failures"]] == [
        "Daily worker unavailable", "Automatic topic selection failed",
    ]
    assert status["upload"] == {"automatic": True, "delay_minutes": 60}
    heartbeat.touch()
    status = client.get("/api/dashboard").json()
    assert [item["stage"] for item in status["failures"]] == ["Topic"]
