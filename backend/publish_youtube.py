"""Send an approved calendar of rendered Shorts to YouTube."""

import argparse
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import google_auth_httplib2
import httplib2
from filelock import FileLock, Timeout
from google.auth.exceptions import GoogleAuthError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from requests.exceptions import RequestException

from backend.app.config import settings
from backend.app.services.video_render import rendered_video_path
from backend.app.services.youtube_thumbnail import YouTubeWorkflowError
from backend.upload_youtube import (
    CLIENT_FILE,
    _authorize,
    _check_video,
    _finish_upload,
    _keyword_tags,
    _save_record,
    _upload_video,
    verify_channel,
)


class Episode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script_id: UUID
    title: str = Field(min_length=1, max_length=100)
    description: str
    tags: list[str]
    made_for_kids: bool

    @field_validator("title", "description")
    @classmethod
    def check_text(cls, value: str) -> str:
        if not value.strip() or len(value.encode("utf-8")) > 5000 or any(c in value for c in "<>"):
            raise ValueError("Enter text within YouTube's limits and without angle brackets.")
        return value

    @field_validator("tags")
    @classmethod
    def check_tags(cls, value: list[str]) -> list[str]:
        if value and _keyword_tags(value) != value:
            raise ValueError("Use distinct tags with no extra whitespace within YouTube's limits.")
        return value


class Calendar(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel_id: str = Field(pattern=r"^UC[A-Za-z0-9_-]{22}$")
    first_date: date
    episodes: list[Episode] = Field(min_length=1)

    @field_validator("episodes")
    @classmethod
    def check_unique_episodes(cls, episodes: list[Episode]) -> list[Episode]:
        if len({episode.script_id for episode in episodes}) != len(episodes):
            raise ValueError("Each script can appear once in the calendar.")
        return episodes


def _status_matches(status: dict, publish_at: datetime, *, allow_late_publication: bool) -> bool:
    if status.get("privacyStatus") == "public" and allow_late_publication:
        return publish_at <= datetime.now(UTC)
    value = status.get("publishAt")
    if status.get("privacyStatus") != "private" or not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value) == publish_at
    except ValueError:
        return False


def _schedule(
    youtube, receipt: Path, record: dict, publish_at: datetime, *, allow_late_publication: bool = False,
) -> None:
    video_id = record["video_id"]
    result = youtube.videos().list(part="status", id=video_id).execute(num_retries=2)
    items = result.get("items", [])
    status = items[0].get("status", {}) if items else {}
    if not _status_matches(status, publish_at, allow_late_publication=allow_late_publication):
        if status.get("privacyStatus") != "private":
            raise YouTubeWorkflowError("Only a private video can be scheduled.")
        if publish_at <= datetime.now(UTC) and not allow_late_publication:
            raise YouTubeWorkflowError("The scheduled time has passed. Check YouTube Studio.")
        if status.get("publishAt"):
            raise YouTubeWorkflowError("This video's schedule changed in YouTube Studio. Check it there.")
        # Preserve the writable settings returned by YouTube when updating the status part.
        kept_fields = ("license", "embeddable", "publicStatsViewable", "selfDeclaredMadeForKids")
        update = {key: status[key] for key in kept_fields if key in status}
        update.update(
            privacyStatus="private",
            publishAt=publish_at.isoformat(),
            selfDeclaredMadeForKids=record["publication"]["episode"]["made_for_kids"],
        )
        result = youtube.videos().update(
            part="status", body={"id": video_id, "status": update},
        ).execute(num_retries=0)
        status = result.get("status", {})
        if not _status_matches(status, publish_at, allow_late_publication=allow_late_publication):
            raise YouTubeWorkflowError("YouTube did not confirm the scheduled time. Check YouTube Studio.")
    record["publish_at"] = publish_at.isoformat()
    record["privacy"] = status["privacyStatus"]
    _save_record(receipt, record)
    if record["privacy"] == "public":
        print(f"Public on YouTube. {record['url']}", flush=True)
    else:
        print(f"Scheduled to go public at {publish_at.isoformat()}. {record['url']}", flush=True)


def _calendar_entries(calendar: Calendar, root: Path):
    zone = ZoneInfo(settings.daily_timezone)
    for index, episode in enumerate(calendar.episodes):
        local_time = datetime.combine(
            calendar.first_date + timedelta(days=index), settings.daily_run_time, tzinfo=zone,
        )
        publish_at = local_time.astimezone(UTC)
        receipt = root / "youtube" / f"{episode.script_id}.json"
        approval = {
            "channel_id": calendar.channel_id, "publish_at": publish_at.isoformat(),
            "episode": episode.model_dump(mode="json"),
        }
        if receipt.exists():
            record = json.loads(receipt.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or record.get("publication") != approval:
                raise YouTubeWorkflowError(f"Existing receipt conflicts with this entry: {receipt}")
            if not record.get("video_id"):
                raise YouTubeWorkflowError(f"An earlier upload may have started. Check Studio for {receipt}.")
        else:
            record = {
                "script_id": str(episode.script_id), "status": "pending", "privacy": "private",
                "publication": approval,
            }
        confirmed = record.get("publish_at") == approval["publish_at"]
        video_path = rendered_video_path(root, episode.script_id)
        if not confirmed:
            if publish_at <= datetime.now(UTC):
                raise YouTubeWorkflowError(f"Publication time has passed for {episode.title}.")
            if not _check_video(video_path):
                raise YouTubeWorkflowError(f"The rendered MP4 for {episode.title} is unavailable.")
        print(f"{local_time.isoformat()}  {episode.title}  ({'previously scheduled' if confirmed else 'to schedule'})")
        print(episode.description)
        print(f"Tags: {', '.join(episode.tags)}")
        print(f"Made for kids: {'yes' if episode.made_for_kids else 'no'}")
        if not confirmed:
            yield episode, video_path, receipt, record, publish_at


def _publish(calendar: Calendar, root: Path, *, submit: bool, reauthorize: bool) -> int:
    print(f"YouTube channel: {calendar.channel_id}. Videos go public at the listed times.", flush=True)
    entries = list(_calendar_entries(calendar, root))
    if not submit or not entries:
        return 0
    if not CLIENT_FILE.is_file():
        raise YouTubeWorkflowError(f"Save the Desktop OAuth client JSON at {CLIENT_FILE}.")
    credentials = _authorize(reauthorize=reauthorize, editing=True)
    if credentials is None:
        return 1
    http = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=60))
    with build("youtube", "v3", http=http, static_discovery=True) as youtube:
        verify_channel(youtube, calendar.channel_id)
        for episode, video_path, receipt, record, publish_at in entries:
            if publish_at <= datetime.now(UTC):
                raise YouTubeWorkflowError(f"Publication time has passed for {episode.title}.")
            if "video_id" not in record:
                body = {
                    "snippet": {
                        "title": episode.title, "description": episode.description,
                        "tags": episode.tags, "categoryId": "27",
                    },
                    "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": episode.made_for_kids},
                }
                _upload_video(youtube, body, video_path, receipt, record)
            if _finish_upload(youtube, video_path, None, receipt, record, {}):
                print("Run the same calendar again after checking the video's status.", file=sys.stderr)
                return 1
            _schedule(youtube, receipt, record, publish_at)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Preview a YouTube calendar with one public Short per day.")
    parser.add_argument("calendar", type=Path, help="JSON calendar of reviewed video files and metadata.")
    parser.add_argument(
        "--upload-and-schedule", action="store_true",
        help="Upload the listed videos to the named channel and schedule them to go public. "
             "By submitting, you certify that they comply with YouTube's terms and Community Guidelines.",
    )
    parser.add_argument("--reauthorize", action="store_true", help="Sign in with a different YouTube account.")
    args = parser.parse_args()
    try:
        calendar = Calendar.model_validate_json(args.calendar.read_text(encoding="utf-8-sig"))
        root = settings.storage_path.resolve()
        if not args.upload_and_schedule:
            return _publish(calendar, root, submit=False, reauthorize=False)
        folder = root / "youtube"
        folder.mkdir(parents=True, exist_ok=True)
        with FileLock(str(folder / "calendar.lock"), timeout=0):
            return _publish(calendar, root, submit=True, reauthorize=args.reauthorize)
    except Timeout:
        print("A YouTube calendar is already being submitted.", file=sys.stderr)
    except HttpError as exc:
        print(f"YouTube rejected the calendar operation (HTTP {exc.resp.status}). Check its receipts.", file=sys.stderr)
    except YouTubeWorkflowError as exc:
        print(str(exc), file=sys.stderr)
    except (GoogleAuthError, RequestException, httplib2.HttpLib2Error) as exc:
        print(f"YouTube authorization or connection failed ({type(exc).__name__}).", file=sys.stderr)
    except (OSError, ValueError, ZoneInfoNotFoundError) as exc:
        print(f"Could not read or save the YouTube calendar: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
