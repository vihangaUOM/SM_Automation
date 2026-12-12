import json
import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from backend import auto_upload_youtube
from backend import publish_youtube as cli
from backend import upload_youtube


@pytest.fixture
def calendar(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.settings, "daily_timezone", "Asia/Colombo")
    client_file = tmp_path / "client.json"
    client_file.touch()
    monkeypatch.setattr(cli, "CLIENT_FILE", client_file)
    monkeypatch.setattr(cli, "_authorize", Mock())
    monkeypatch.setattr(upload_youtube, "thumbnail_upload", Mock())
    channel_id = "UC" + "A" * 22
    today = datetime.now(ZoneInfo("Asia/Colombo")).date()
    data = cli.Calendar(
        channel_id=channel_id,
        first_date=today + timedelta(days=1),
        episodes=[
            cli.Episode(
                script_id=uuid4(), title=f"History Short {day}", description=f"Sources for Short {day}",
                tags=["history"], made_for_kids=False,
            )
            for day in range(1, 31)
        ],
    )
    for episode in data.episodes:
        path = cli.rendered_video_path(tmp_path, episode.script_id)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"rendered video fixture")
    youtube = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = youtube
    monkeypatch.setattr(cli, "build", factory)
    youtube.channels().list.return_value.execute.return_value = {"items": [{"id": channel_id}]}
    return data, youtube


def test_calendar_preview_is_read_only(calendar, tmp_path, monkeypatch):
    data, youtube = calendar
    source = tmp_path / "calendar.json"
    source.write_text(data.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(cli.settings, "storage_path", tmp_path)
    monkeypatch.setattr(sys, "argv", ["publish_youtube", str(source)])
    assert cli.main() == 0
    cli._authorize.assert_not_called()
    youtube.videos.assert_not_called()
    assert not (tmp_path / "youtube").exists()


def test_submits_30_consecutive_publication_times_without_reuploading(calendar, tmp_path):
    data, youtube = calendar
    videos = youtube.videos.return_value
    videos.insert.return_value.next_chunk.side_effect = [
        (None, {"id": f"episode-{day:03}"}) for day in range(1, 31)
    ]
    videos.list.return_value.execute.return_value = {
        "items": [{
            "snippet": {"title": "History Short", "tags": ["history"]},
            "status": {"privacyStatus": "private", "uploadStatus": "processed", "embeddable": True},
            "processingDetails": {"processingStatus": "succeeded"},
        }],
    }
    videos.update.side_effect = lambda *, part, body: Mock(
        execute=Mock(return_value={"status": body["status"]}),
    )
    assert cli._publish(data, tmp_path, submit=True, reauthorize=False) == 0
    assert videos.insert.call_count == videos.update.call_count == youtube.thumbnails().set.call_count == 30
    for day, (episode, call) in enumerate(zip(data.episodes, videos.update.call_args_list, strict=True)):
        record = json.loads((tmp_path / "youtube" / f"{episode.script_id}.json").read_text(encoding="utf-8"))
        status = call.kwargs["body"]["status"]
        scheduled = datetime.fromisoformat(record["publish_at"]).astimezone(ZoneInfo("Asia/Colombo"))
        assert scheduled.date() == data.first_date + timedelta(days=day)
        assert scheduled.time() == cli.settings.daily_run_time
        assert status["publishAt"] == record["publish_at"]
        assert status["privacyStatus"] == "private" and status["embeddable"]
        assert record["thumbnail_status"] == "set"
    assert cli._publish(data, tmp_path, submit=True, reauthorize=False) == 0
    assert videos.insert.call_count == videos.update.call_count == 30


def test_wrong_channel_cannot_upload(calendar, tmp_path):
    data, youtube = calendar
    youtube.channels().list.return_value.execute.return_value = {"items": [{"id": "another-channel"}]}
    with pytest.raises(cli.YouTubeWorkflowError, match="different YouTube channel"):
        cli._publish(data, tmp_path, submit=True, reauthorize=False)
    youtube.videos.assert_not_called()


def test_resume_after_lost_schedule_response_does_not_update_or_upload_twice(calendar, tmp_path):
    data, youtube = calendar
    data.episodes = data.episodes[:1]
    video = {
        "snippet": {"title": data.episodes[0].title},
        "status": {"privacyStatus": "private"},
        "processingDetails": {"processingStatus": "succeeded"},
    }
    videos = youtube.videos.return_value
    videos.insert.return_value.next_chunk.return_value = (None, {"id": "existing-video"})
    videos.list.return_value.execute.return_value = {"items": [video]}

    def schedule_then_disconnect(*, part, body):
        video["status"] = body["status"]
        return Mock(execute=Mock(side_effect=OSError("connection lost")))

    videos.update.side_effect = schedule_then_disconnect
    with pytest.raises(OSError, match="connection lost"):
        cli._publish(data, tmp_path, submit=True, reauthorize=False)
    assert cli._publish(data, tmp_path, submit=True, reauthorize=False) == 0
    assert videos.insert.call_count == videos.update.call_count == 1
    assert youtube.thumbnails().set.call_count == 1


def test_passed_release_date_never_turns_into_an_immediate_publication(calendar, tmp_path):
    data, youtube = calendar
    data.first_date = datetime.now(UTC).date() - timedelta(days=1)
    with pytest.raises(cli.YouTubeWorkflowError, match="Publication time has passed"):
        cli._publish(data, tmp_path, submit=True, reauthorize=False)
    cli._authorize.assert_not_called()
    youtube.videos.assert_not_called()


def test_queued_episode_keeps_supplied_credits_and_omits_unrelated_museum_attribution(monkeypatch):
    monkeypatch.setattr(auto_upload_youtube.settings, "daily_youtube_made_for_kids", False)
    script_id = uuid4()
    script = {"title": "The Antikythera Mechanism"}
    report = {"summary": "A device recovered from a shipwreck.", "sources": []}
    credits = "The Antikythera Mechanism.\n\nVisual credits\nPhotograph by a named archive."
    episode = auto_upload_youtube.automatic_episode(
        script_id, script, report, museum_visuals=False, description=credits,
    )
    assert episode.description == credits
    episode = auto_upload_youtube.automatic_episode(script_id, script, report, museum_visuals=False)
    assert "Metropolitan Museum" not in episode.description
    episode = auto_upload_youtube.automatic_episode(script_id, script, report, museum_visuals=True)
    assert "Metropolitan Museum" in episode.description


@pytest.mark.parametrize("processing_over_an_hour", [False, True])
def test_automatic_release_uses_upload_acceptance_time_and_resumes_without_reuploading(
    calendar, tmp_path, monkeypatch, processing_over_an_hour,
):
    data, youtube = calendar
    episode = data.episodes[0]
    monkeypatch.setattr(auto_upload_youtube.settings, "daily_youtube_channel_id", data.channel_id)
    monkeypatch.setattr(auto_upload_youtube.settings, "daily_youtube_credentials_file", tmp_path / "offline.json")
    monkeypatch.setattr(auto_upload_youtube.Credentials, "from_authorized_user_file", Mock())
    monkeypatch.setattr(auto_upload_youtube, "build", cli.build)
    videos = youtube.videos.return_value
    videos.insert.return_value.next_chunk.return_value = (None, {"id": "automatic-video"})
    videos.list.return_value.execute.return_value = {"items": [{"status": {"privacyStatus": "private"}}]}

    def processing_pending(youtube, video_path, image_path, receipt, record, edits):
        record["processing_status"] = "processing"
        return 1

    monkeypatch.setattr(auto_upload_youtube, "_finish_upload", processing_pending)
    with pytest.raises(auto_upload_youtube.UploadProcessingPending):
        auto_upload_youtube.upload_and_schedule(tmp_path, episode)
    videos.update.assert_not_called()
    receipt = tmp_path / "youtube" / f"{episode.script_id}.json"
    record = json.loads(receipt.read_text(encoding="utf-8"))
    upload_time = datetime.fromisoformat(record["uploaded_at"])

    if processing_over_an_hour:
        upload_time -= timedelta(hours=2)
        record["uploaded_at"] = upload_time.isoformat()
        receipt.write_text(json.dumps(record), encoding="utf-8")

    expected_privacy = "public" if processing_over_an_hour else "private"

    def publish(*, part, body):
        status = {"privacyStatus": "public"} if processing_over_an_hour else body["status"]
        return Mock(execute=Mock(return_value={"status": status}))

    videos.update.side_effect = publish
    monkeypatch.setattr(auto_upload_youtube, "_finish_upload", Mock(return_value=0))
    auto_upload_youtube.upload_and_schedule(tmp_path, episode)
    actual = datetime.fromisoformat(videos.update.call_args.kwargs["body"]["status"]["publishAt"])
    assert upload_time + timedelta(hours=1) <= actual < upload_time + timedelta(hours=1, seconds=1)
    assert json.loads(receipt.read_text(encoding="utf-8"))["privacy"] == expected_privacy

    auto_upload_youtube.upload_and_schedule(tmp_path, episode)
    assert videos.insert.call_count == videos.update.call_count == 1
