"""YouTube authorization and upload for the continuous worker."""

import argparse
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import google_auth_httplib2
import httplib2
from google.auth.exceptions import GoogleAuthError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from requests.exceptions import RequestException

from backend.app.config import settings
from backend.app.services.video_render import rendered_video_path
from backend.app.services.youtube_thumbnail import YouTubeWorkflowError
from backend.publish_youtube import Episode, _schedule
from backend.upload_youtube import (
    CLIENT_FILE,
    EDIT_SCOPE,
    _authorize,
    _check_video,
    _finish_upload,
    _keyword_tags,
    _upload_video,
    verify_channel,
)


PUBLICATION_DELAY = timedelta(hours=1)


class UploadProcessingPending(YouTubeWorkflowError):
    pass


def automatic_episode(
    script_id: UUID, script: dict, report: dict, *, museum_visuals: bool, description: str | None = None,
) -> Episode:
    title = " ".join(str(script["title"]).replace("<", "").replace(">", "").split()[:18])
    if len(title) > 100:
        title = title[:100].rsplit(" ", 1)[0] or title[:100]
    if description is None:
        description = str(report["summary"]).replace("<", "").replace(">", "")[:800].strip()
        if museum_visuals:
            description += "\n\nImages from The Metropolitan Museum of Art's Open Access collection."
        description += "\n\nSource"
        for source in report["sources"]:
            line = "\n" + f"{source['publisher']} — {source['url']}".replace("<", "").replace(">", "")
            if len((description + line).encode("utf-8")) <= 5000:
                description += line
    return Episode(
        script_id=script_id,
        title=title,
        description=description,
        tags=_keyword_tags([title, "history shorts"]),
        made_for_kids=settings.daily_youtube_made_for_kids,
    )


def _publication_record(receipt: Path, episode: Episode, channel_id: str) -> dict:
    if receipt.is_file():
        record = json.loads(receipt.read_text(encoding="utf-8"))
        intent = record.get("publication", {}) if isinstance(record, dict) else {}
        if intent.get("mode") != "automatic" or intent.get("channel_id") != channel_id:
            raise YouTubeWorkflowError("An existing YouTube receipt belongs to a different upload.")
        if intent.get("episode") != episode.model_dump(mode="json"):
            raise YouTubeWorkflowError("The episode metadata changed after upload. Review it in YouTube Studio.")
        if not record.get("video_id"):
            raise YouTubeWorkflowError("An earlier upload may have started. Check the receipt and YouTube Studio.")
        return record
    return {
        "script_id": str(episode.script_id), "status": "pending", "privacy": "private",
        "publication": {
            "mode": "automatic",
            "channel_id": channel_id,
            "episode": episode.model_dump(mode="json"),
        },
    }


def upload_and_schedule(root: Path, episode: Episode) -> None:
    channel_id = settings.daily_youtube_channel_id
    credential_file = settings.daily_youtube_credentials_file
    if not channel_id or credential_file is None:
        raise YouTubeWorkflowError("Set the YouTube channel and the server credential file.")

    video_path = rendered_video_path(root, episode.script_id)
    receipt = root / "youtube" / f"{episode.script_id}.json"
    try:
        record = _publication_record(receipt, episode, channel_id)
        if record.get("publish_at"):
            return
        if not _check_video(video_path):
            raise YouTubeWorkflowError("The MP4 is unavailable for the YouTube upload.")
        credentials = Credentials.from_authorized_user_file(str(credential_file))
        if not credentials.has_scopes([EDIT_SCOPE]):
            raise YouTubeWorkflowError("Authorize the server with YouTube edit permission.")
        http = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=60))
        with build("youtube", "v3", http=http, static_discovery=True) as youtube:
            verify_channel(youtube, channel_id)
            if "video_id" not in record:
                _upload_video(
                    youtube,
                    {
                        "snippet": {
                            "title": episode.title, "description": episode.description,
                            "tags": episode.tags, "categoryId": "27",
                        },
                        "status": {
                            "privacyStatus": "private",
                            "selfDeclaredMadeForKids": episode.made_for_kids,
                        },
                    },
                    video_path, receipt, record,
                )
            if _finish_upload(youtube, video_path, None, receipt, record, {}):
                if record.get("processing_status") in {"processing", "unknown"}:
                    raise UploadProcessingPending("YouTube is still processing the uploaded video.")
                raise YouTubeWorkflowError("The upload is recorded. It needs processing or thumbnail completion.")
            timestamp = record.get("uploaded_at")
            if not isinstance(timestamp, str):
                raise YouTubeWorkflowError("The recorded upload has no acceptance time.")
            uploaded_at = datetime.fromisoformat(timestamp)
            if uploaded_at.utcoffset() is None:
                raise YouTubeWorkflowError("The recorded upload time has no time zone.")
            # YouTube can report publication times at whole-second precision.
            release = uploaded_at.astimezone(UTC) + PUBLICATION_DELAY
            if release.microsecond:
                release = release.replace(microsecond=0) + timedelta(seconds=1)
            _schedule(youtube, receipt, record, release, allow_late_publication=True)
    except HttpError as exc:
        raise YouTubeWorkflowError(f"YouTube returned HTTP {exc.resp.status}.") from exc
    except (GoogleAuthError, RequestException, httplib2.HttpLib2Error) as exc:
        raise YouTubeWorkflowError(f"YouTube authorization or connection failed ({type(exc).__name__}).") from exc
    except (OSError, ValueError) as exc:
        raise YouTubeWorkflowError(f"The YouTube credential or upload record is unavailable ({type(exc).__name__}).") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description="Export offline YouTube authorization for your server.")
    parser.add_argument("credential_file", type=Path, help="Write a new credential file at this private path.")
    parser.add_argument("--client-file", type=Path, default=CLIENT_FILE, help="Downloaded Desktop OAuth client JSON.")
    args = parser.parse_args()
    if args.credential_file.exists():
        parser.error("Choose a new credential file.")
    if not args.client_file.is_file():
        parser.error(f"Desktop OAuth client file is missing at {args.client_file}.")
    credentials = _authorize(reauthorize=True, editing=True, client_file=args.client_file)
    if credentials is None or not credentials.refresh_token or not credentials.has_scopes([EDIT_SCOPE]):
        print("Google did not issue reusable YouTube edit authorization.", file=sys.stderr)
        return 1
    try:
        with os.fdopen(
            os.open(args.credential_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
            "w",
            encoding="utf-8",
        ) as file:
            file.write(credentials.to_json(strip=["token", "expiry"]))
    except OSError as exc:
        print(f"Could not save server authorization ({type(exc).__name__}).", file=sys.stderr)
        return 1
    print(f"Saved the server authorization to {args.credential_file}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
