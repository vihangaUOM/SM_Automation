import json
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from google.oauth2.credentials import Credentials

from backend import upload_youtube as cli


@pytest.fixture
def uploader(tmp_path, monkeypatch):
    script_id = uuid4()
    video = cli.rendered_video_path(tmp_path, script_id)
    video.parent.mkdir()
    video.write_bytes(b"local MP4 fixture")
    client_file = tmp_path / "client.json"
    client_file.touch()
    monkeypatch.setattr(cli.settings, "storage_path", tmp_path)
    monkeypatch.setattr(cli, "CLIENT_FILE", client_file)
    monkeypatch.setattr(cli, "_authorize", Mock())
    monkeypatch.setattr(cli, "thumbnail_upload", Mock())
    youtube = MagicMock()
    build = MagicMock()
    build.return_value.__enter__.return_value = youtube
    monkeypatch.setattr(cli, "build", build)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["upload_youtube", str(script_id), *args])
        return cli.main()

    return run, youtube, tmp_path / "youtube" / f"{script_id}.json"


def test_upload_records_video_id_even_if_thumbnail_fails(uploader):
    run, youtube, receipt = uploader
    youtube.videos().insert.return_value.next_chunk.return_value = (None, {"id": "test-id"})
    video = {
        "snippet": {"title": "Ancient Rome", "description": "A short", "tags": ["history"]},
        "status": {"privacyStatus": "private", "uploadStatus": "processed"},
        "processingDetails": {"processingStatus": "succeeded"},
    }
    youtube.videos().list.return_value.execute.return_value = {"items": [video]}
    youtube.thumbnails().set.return_value.execute.side_effect = OSError("test failure")

    assert run("--title", "Ancient Rome", "--made-for-kids", "no") == 1
    body = youtube.videos().insert.call_args.kwargs["body"]
    assert body["snippet"]["description"]
    assert "Ancient Rome" in body["snippet"]["tags"]
    assert body["status"]["privacyStatus"] == "private"
    assert json.loads(receipt.read_text())["video_id"] == "test-id"

    youtube.videos().insert.reset_mock()
    youtube.thumbnails().set.return_value.execute.side_effect = None
    assert run("--finish") == 0
    youtube.videos().insert.assert_not_called()
    assert json.loads(receipt.read_text())["thumbnail_status"] == "set"


def test_finish_updates_metadata_without_uploading_video_or_thumbnail_early(
    uploader, monkeypatch,
):
    run, youtube, receipt = uploader
    receipt.parent.mkdir()
    receipt.write_text(json.dumps({"status": "uploaded", "video_id": "test-id"}))
    video = {
        "snippet": {"title": "Saved title", "categoryId": "27", "defaultAudioLanguage": "en-GB"},
        "status": {"privacyStatus": "private"},
        "processingDetails": {"processingStatus": "processing"},
    }
    youtube.videos().list.return_value.execute.return_value = {"items": [video]}
    youtube.videos().update.return_value.execute.return_value = {
        "snippet": {**video["snippet"], "description": "New description", "tags": ["new tag"]},
    }

    original_wait = cli.wait_for_processing
    monkeypatch.setattr(
        cli, "wait_for_processing", lambda client, video_id: original_wait(client, video_id, timeout=0),
    )
    assert run("--finish", "--description", "New description", "--tag", "new tag") == 1
    youtube.videos().insert.assert_not_called()
    youtube.thumbnails().set.assert_not_called()
    cli._authorize.assert_called_once_with(reauthorize=False, editing=True)
    update = youtube.videos().update.call_args.kwargs
    assert update == {
        "part": "snippet",
        "body": {
            "id": "test-id",
            "snippet": {**video["snippet"], "description": "New description", "tags": ["new tag"]},
        },
    }
    assert json.loads(receipt.read_text())["privacy"] == "private"


def test_valid_cached_credentials_skip_browser(monkeypatch):
    flow = MagicMock()
    flow.client_config = {"client_id": "local-client"}
    oauth_factory = Mock(return_value=flow)
    monkeypatch.setattr(cli.InstalledAppFlow, "from_client_secrets_file", oauth_factory)
    credentials = Credentials(
        token="test-token",
        refresh_token="test-refresh-token",
        token_uri="https://oauth2.googleapis.com/token",
        client_id="local-client",
        client_secret="test-secret",
        scopes=[cli.EDIT_SCOPE],
        expiry=(datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None),
    )
    monkeypatch.setattr(cli.keyring, "get_password", Mock(return_value=credentials.to_json()))

    assert cli._authorize(reauthorize=False, editing=False).token == "test-token"
    flow.run_local_server.assert_not_called()
