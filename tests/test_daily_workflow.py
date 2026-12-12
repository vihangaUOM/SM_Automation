from contextlib import closing
from datetime import datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from backend import daily_workflow
from backend.auto_upload_youtube import UploadProcessingPending
from backend.run_workflow import WorkflowRun


def test_daily_queue_resumes_waiting_topics_without_reusing_the_daily_slot(tmp_path, monkeypatch):
    first, second = uuid4(), uuid4()
    queue = tmp_path / "daily" / "queue.sqlite3"
    assert daily_workflow.enqueue(queue, first) == "queued"
    assert daily_workflow.enqueue(queue, second) == "queued"
    assert daily_workflow.enqueue(queue, first) == "queued"
    calls = []

    def run_topic(topic_id, *, images_dir):
        calls.append((topic_id, images_dir))
        if topic_id == first and images_dir is None:
            return WorkflowRun(topic_id=topic_id, status="needs_images", missing_scene_orders=[1])
        return WorkflowRun(topic_id=topic_id, status="ready_for_review")

    monkeypatch.setattr(daily_workflow, "run_topic", run_topic)
    first_day = datetime(2026, 12, 11, 9, tzinfo=ZoneInfo("Asia/Colombo"))
    assert daily_workflow.run_due(tmp_path, first_day - timedelta(minutes=1), time(9)) is None
    assert daily_workflow.run_due(tmp_path, first_day, time(9)) == "needs_images"
    assert daily_workflow.run_due(tmp_path, first_day + timedelta(hours=1), time(9)) is None
    assert daily_workflow.run_due(tmp_path, first_day + timedelta(days=1), time(9)) == "ready_for_review"
    images = tmp_path / "incoming" / str(first)
    images.mkdir(parents=True)
    assert daily_workflow.enqueue(queue, first) == "queued"
    assert daily_workflow.run_due(tmp_path, first_day + timedelta(days=2), time(9)) == "ready_for_review"
    assert calls == [(first, None), (second, None), (first, images)]
    with closing(daily_workflow._open_queue(queue)) as db:
        rows = db.execute("SELECT status FROM daily_runs ORDER BY run_date").fetchall()
    assert [row["status"] for row in rows] == ["needs_images", "ready_for_review", "ready_for_review"]


@pytest.mark.parametrize("days_elapsed", [0, 1])
def test_interrupted_daily_workflow_resumes_the_same_topic(tmp_path, monkeypatch, days_elapsed):
    topic = uuid4()
    queue = tmp_path / "daily" / "queue.sqlite3"
    daily_workflow.enqueue(queue, topic)
    first_day = datetime(2026, 12, 11, 9, tzinfo=ZoneInfo("Asia/Colombo"))

    def interrupt(topic_id, *, images_dir):
        raise KeyboardInterrupt()

    monkeypatch.setattr(daily_workflow, "run_topic", interrupt)
    with pytest.raises(KeyboardInterrupt):
        daily_workflow.run_due(tmp_path, first_day, time(9))

    def resume(topic_id, *, images_dir):
        assert topic_id == topic
        return WorkflowRun(topic_id=topic_id, status="ready_for_review")

    monkeypatch.setattr(daily_workflow, "run_topic", resume)
    today = first_day + timedelta(days=days_elapsed)
    assert daily_workflow.run_due(tmp_path, today, time(9)) == "ready_for_review"
    assert daily_workflow.run_due(tmp_path, today, time(9)) is None
    with closing(daily_workflow._open_queue(queue)) as db:
        rows = db.execute("SELECT status FROM daily_runs ORDER BY run_date").fetchall()
    previous = ["interrupted"] if days_elapsed else []
    assert [row["status"] for row in rows] == previous + ["ready_for_review"]


def test_automatic_worker_continues_past_a_month_and_resumes_processing(tmp_path, monkeypatch):
    key_file = tmp_path / "youtube.json"
    key_file.touch()
    for key, value in {
        "daily_create_topics": True,
        "daily_youtube_public": True, "daily_youtube_channel_id": "fixture-channel",
        "daily_youtube_credentials_file": key_file, "daily_youtube_made_for_kids": False,
    }.items():
        monkeypatch.setattr(daily_workflow.settings, key, value)
    topics = []
    scheduled = []

    def choose(storage, day):
        assert storage == tmp_path
        topics.append(uuid4())
        return topics[-1]

    def render(topic_id, *, images_dir):
        assert images_dir is None
        return WorkflowRun(topic_id=topic_id, script_id=topic_id, status="ready_for_review")

    def upload(storage, topic_id, script_id, *, museum_visuals):
        assert storage == tmp_path and topic_id == script_id
        assert museum_visuals
        if not scheduled:
            scheduled.append(None)
            raise UploadProcessingPending()
        scheduled.append(topic_id)

    monkeypatch.setattr(daily_workflow, "create_museum_episode", choose)
    monkeypatch.setattr(daily_workflow, "run_topic", render)
    monkeypatch.setattr(daily_workflow, "upload_episode", upload)
    first_day = datetime(2026, 12, 11, 9, tzinfo=ZoneInfo("Asia/Colombo"))
    assert daily_workflow.run_due(tmp_path, first_day - timedelta(minutes=1), time(9)) is None
    assert daily_workflow.run_due(tmp_path, first_day, time(9)) == "running"
    for elapsed in range(35):
        today = first_day + timedelta(days=elapsed, minutes=1)
        assert daily_workflow.run_due(tmp_path, today, time(9)) == "scheduled"
        assert daily_workflow.run_due(tmp_path, today + timedelta(hours=1), time(9)) is None
    assert len(set(topics)) == 35
    assert scheduled[1:] == topics


def test_publishing_resumes_todays_render_and_uploads_queued_topics_once(tmp_path, monkeypatch):
    monkeypatch.setattr(daily_workflow.settings, "daily_create_topics", False)
    monkeypatch.setattr(daily_workflow.settings, "daily_youtube_public", False)
    first, second = uuid4(), uuid4()
    queue = tmp_path / "daily" / "queue.sqlite3"
    daily_workflow.enqueue(queue, first)
    daily_workflow.enqueue(queue, second)

    def finish_render(topic_id, *, images_dir):
        return WorkflowRun(topic_id=topic_id, script_id=topic_id, status="ready_for_review")

    uploaded = []

    def publish(storage, topic_id, script_id, *, museum_visuals):
        assert storage == tmp_path and topic_id == script_id
        assert not museum_visuals
        uploaded.append(topic_id)

    monkeypatch.setattr(daily_workflow, "run_topic", finish_render)
    monkeypatch.setattr(daily_workflow, "upload_episode", publish)
    today = datetime(2026, 12, 12, 9, tzinfo=ZoneInfo("Asia/Colombo"))
    assert daily_workflow.run_due(tmp_path, today, time(9)) == "ready_for_review"
    monkeypatch.setattr(daily_workflow.settings, "daily_youtube_public", True)
    assert daily_workflow.run_due(tmp_path, today + timedelta(minutes=10), time(9)) == "scheduled"
    assert daily_workflow.run_due(tmp_path, today + timedelta(minutes=11), time(9)) is None
    assert uploaded == [first]
    assert daily_workflow.run_due(tmp_path, today + timedelta(days=1), time(9)) == "scheduled"
    assert uploaded == [first, second]


def test_topic_generation_failure_waits_for_the_next_daily_slot(tmp_path, monkeypatch):
    for key, value in {
        "daily_create_topics": True,
        "daily_youtube_public": False,
    }.items():
        monkeypatch.setattr(daily_workflow.settings, key, value)
    calls = []

    def fail(storage, day):
        calls.append(True)
        raise daily_workflow.WorkflowError("The museum collection service returned HTTP 429.")

    monkeypatch.setattr(daily_workflow, "create_museum_episode", fail)
    first_day = datetime(2026, 12, 11, 9, tzinfo=ZoneInfo("Asia/Colombo"))
    assert daily_workflow.run_due(tmp_path, first_day, time(9)) == "failed"
    assert daily_workflow.run_due(tmp_path, first_day + timedelta(seconds=30), time(9)) is None
    assert daily_workflow.run_due(tmp_path, first_day + timedelta(days=1), time(9)) == "failed"
    assert len(calls) == 2
