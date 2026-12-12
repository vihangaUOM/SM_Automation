import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import google_auth_httplib2
import httplib2
import keyring
from google.auth.exceptions import GoogleAuthError, RefreshError
from google.auth.transport.requests import Request as AuthRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow, WSGITimeoutError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload
from keyring.errors import KeyringError
from oauthlib.oauth2 import OAuth2Error
from PIL import Image
from requests.exceptions import RequestException

from backend.app.config import settings
from backend.app.services.video_render import rendered_video_path
from backend.app.services.youtube_thumbnail import (
    YouTubeWorkflowError,
    thumbnail_upload,
    wait_for_processing,
)


SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
EDIT_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
CLIENT_FILE = Path("credentials/youtube-client.json")
KEYRING_SERVICE = "History Mystery Shorts YouTube"


def _save_authorization(client_id: str, credentials: Credentials) -> None:
    if not credentials.refresh_token:
        print("Google did not issue a reusable authorization.", file=sys.stderr)
        return
    try:
        keyring.set_password(KEYRING_SERVICE, client_id, credentials.to_json())
    except (KeyringError, OSError):
        print("Authorization could not be saved to the system credential store.", file=sys.stderr)


def _cached_authorization(client_id: str, scopes: list[str]) -> Credentials | None:
    try:
        stored = keyring.get_password(KEYRING_SERVICE, client_id)
        if stored:
            credentials = Credentials.from_authorized_user_info(json.loads(stored))
            if credentials.client_id == client_id and (
                credentials.has_scopes(scopes) or credentials.has_scopes([EDIT_SCOPE])
            ):
                return credentials
    except (KeyringError, OSError, ValueError):
        print("Saved authorization could not be loaded.", file=sys.stderr)
    return None


def _authorize(*, reauthorize: bool, editing: bool, client_file: Path | None = None) -> Credentials | None:
    try:
        scopes = [EDIT_SCOPE] if editing else SCOPES
        flow = InstalledAppFlow.from_client_secrets_file(str(client_file or CLIENT_FILE), scopes)
        client_id = flow.client_config["client_id"]
        cached = None if reauthorize else _cached_authorization(client_id, scopes)
        if cached is not None:
            if cached.valid:
                return cached
            try:
                cached.refresh(AuthRequest())
            except RefreshError as exc:
                response = exc.args[1] if len(exc.args) > 1 else None
                if not isinstance(response, dict) or response.get("error") != "invalid_grant":
                    raise
                print("Saved authorization expired or was revoked. Sign in again.")
            else:
                _save_authorization(client_id, cached)
                return cached

        if editing:
            print("Editing existing video metadata requires YouTube edit permission.")
        credentials = flow.run_local_server(
            host="127.0.0.1",
            port=0,
            timeout_seconds=180,
            prompt="consent select_account",
            success_message=(
                "Browser response received. Return to PowerShell for authorization "
                "and upload results."
            ),
        )
        _save_authorization(client_id, credentials)
        return credentials
    except WSGITimeoutError:
        print("Google sign-in timed out. Run the command again and use the new browser tab.",
              file=sys.stderr)
    except OAuth2Error as exc:
        # Exception descriptions can include data from the OAuth response.
        hints = {
            "access_denied": "Sign in with the channel's test account and grant upload access.",
            "invalid_client": "Check that the downloaded Desktop OAuth client is still active.",
            "invalid_grant": "Run the command again and complete sign-in in the new browser tab.",
            "mismatching_state": "Close older sign-in tabs and use the new browser tab.",
            "missing_code": "Complete the Google consent prompt in the new browser tab.",
        }
        hint = hints.get(exc.error, "Check the browser's Google consent result.")
        print(f"Google OAuth failed ({type(exc).__name__}). {hint}", file=sys.stderr)
    except RequestException as exc:
        print(f"Google's token server request failed ({type(exc).__name__}).", file=sys.stderr)
    except Warning:
        print("Google returned different OAuth permissions than the uploader requested.",
              file=sys.stderr)
    except KeyboardInterrupt:
        print("Google sign-in canceled.", file=sys.stderr)
    except (GoogleAuthError, OSError, ValueError) as exc:
        print(f"Could not complete Google sign-in ({type(exc).__name__}).", file=sys.stderr)
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload a rendered Short as private.")
    parser.add_argument("script_id", type=UUID)
    parser.add_argument("--title")
    parser.add_argument("--description")
    parser.add_argument("--tag", action="append", help="Keyword tag. Repeat for each tag.")
    parser.add_argument("--made-for-kids", choices=["yes", "no"])
    parser.add_argument("--thumbnail", type=Path, help="PNG or JPEG. Defaults to the opening frame.")
    parser.add_argument("--finish", action="store_true",
                        help="Check an existing upload and apply metadata or a thumbnail.")
    parser.add_argument("--reauthorize", action="store_true", help="Sign in with a different YouTube account.")
    args = parser.parse_args()

    edits = {}
    if args.title is not None:
        title = args.title.strip()
        if not title or len(title) > 100 or any(char in title for char in "<>"):
            parser.error("title must contain 1 to 100 characters and no angle brackets")
        edits["title"] = title
    if args.description is not None:
        if len(args.description.encode("utf-8")) > 5000 or any(
            char in args.description for char in "<>"
        ):
            parser.error("description must be at most 5000 UTF-8 bytes with no angle brackets")
        edits["description"] = args.description
    if args.tag:
        tags = _keyword_tags(args.tag)
        if not tags:
            parser.error("tags must each contain 2 to 100 characters and fit YouTube's 500-character limit")
        edits["tags"] = tags

    root = settings.storage_path.resolve()
    video_path = rendered_video_path(root, args.script_id)
    receipt = root / "youtube" / f"{args.script_id}.json"
    if args.finish:
        if args.made_for_kids is not None:
            parser.error("--made-for-kids applies only to a new upload")
        try:
            record = json.loads(receipt.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            print(f"No readable upload record at {receipt}.", file=sys.stderr)
            return 1
        if not isinstance(record, dict) or not isinstance(record.get("video_id"), str):
            print(f"The upload record has no YouTube video ID. Check {receipt}.", file=sys.stderr)
            return 1
    else:
        if receipt.exists():
            print(f"An upload record already exists. Use --finish to check it. Record: {receipt}",
                  file=sys.stderr)
            return 1
        if args.title is None or args.made_for_kids is None:
            parser.error("--title and --made-for-kids are required for a new upload")
        title = edits["title"]
        tags = ["history shorts", "history and mystery"]
        if len(title) > 1:
            tags.insert(0, title)
        snippet = {
            "description": f"{title}\n\nA short from History & Mystery Shorts.",
            "tags": _keyword_tags(tags),
            "categoryId": "27",
            **edits,
        }
        body = {
            "snippet": snippet,
            "status": {
                "privacyStatus": "private",
                "selfDeclaredMadeForKids": args.made_for_kids == "yes",
            },
        }
        record = {"script_id": str(args.script_id), "status": "pending", "privacy": "private"}
        if not _check_video(video_path):
            return 1

    if not CLIENT_FILE.is_file():
        print(f"Save the Desktop OAuth client JSON at {CLIENT_FILE}.", file=sys.stderr)
        return 1
    credentials = _authorize(reauthorize=args.reauthorize, editing=args.finish and bool(edits))
    if credentials is None:
        return 1

    try:
        http = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=60))
        with build("youtube", "v3", http=http, static_discovery=True) as youtube:
            if not args.finish:
                _upload_video(youtube, body, video_path, receipt, record)
            return _finish_upload(
                youtube, video_path, args.thumbnail, receipt, record, edits if args.finish else {},
            )
    except FileExistsError:
        print(f"An upload record already exists. Check {receipt}.", file=sys.stderr)
    except HttpError as exc:
        print(f"YouTube rejected the request (HTTP {exc.resp.status}).", file=sys.stderr)
    except YouTubeWorkflowError as exc:
        print(str(exc), file=sys.stderr)
    except (GoogleAuthError, RequestException, httplib2.HttpLib2Error,
            OSError, ValueError, KeyboardInterrupt) as exc:
        print(f"YouTube operation could not complete ({type(exc).__name__}).", file=sys.stderr)
    if record.get("video_id"):
        url = f"https://www.youtube.com/watch?v={record['video_id']}"
        print(f"Video URL: {url}. Use --finish to continue without re-uploading.",
              file=sys.stderr)
    else:
        _pending_message(receipt)
    return 1


def _keyword_tags(values: list[str]) -> list[str]:
    tags = {}
    for value in values:
        tag = value.strip()
        if not 2 <= len(tag) <= 100 or any(char in tag for char in "<>"):
            return []
        tags.setdefault(tag.casefold(), tag)
    length = sum(len(tag) + (2 if " " in tag else 0) for tag in tags.values())
    return list(tags.values()) if length + len(tags) - 1 <= 500 else []


def _check_video(video_path: Path) -> bool:
    try:
        with video_path.open("rb") as video_file:
            has_video = bool(video_file.read(1))
    except FileNotFoundError:
        has_video = False
    except OSError as exc:
        print(f"Could not read the local MP4 ({type(exc).__name__}): {video_path}",
              file=sys.stderr)
        return False
    if not has_video:
        print(f"Render the script first. MP4 is missing or empty at {video_path}.", file=sys.stderr)
    return has_video


def verify_channel(youtube, channel_id: str) -> None:
    result = youtube.channels().list(part="id", mine=True).execute(num_retries=2)
    channels = [item["id"] for item in result.get("items", [])]
    if channels != [channel_id] or result.get("nextPageToken"):
        raise YouTubeWorkflowError("Google authorized a different YouTube channel.")


def _upload_video(youtube, body: dict, video_path: Path, receipt: Path, record: dict) -> None:
    with video_path.open("rb") as video_file:
        request = youtube.videos().insert(
            part="snippet,status",
            body=body,
            media_body=MediaIoBaseUpload(
                video_file, mimetype="video/mp4", chunksize=8 * 1024 * 1024,
                resumable=True,
            ),
        )
        receipt.parent.mkdir(parents=True, exist_ok=True)
        with receipt.open("x", encoding="utf-8") as file:
            json.dump(record, file)
        print("Google authorization succeeded. Starting the private upload.", flush=True)
        response = None
        while response is None:
            _, response = request.next_chunk(num_retries=2)
    video_id = response.get("id") if isinstance(response, dict) else None
    if not isinstance(video_id, str) or not video_id:
        raise YouTubeWorkflowError("YouTube returned no video ID.")

    url = f"https://www.youtube.com/watch?v={video_id}"
    record.update(
        status="uploaded",
        video_id=video_id,
        url=url,
        uploaded_at=datetime.now(timezone.utc).isoformat(),
    )
    print(f"Private upload accepted by YouTube: {url}", flush=True)
    _save_record(receipt, record)


def _save_record(receipt: Path, record: dict) -> None:
    temporary = receipt.with_name(f".{uuid4()}.json")
    try:
        temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        temporary.replace(receipt)
    finally:
        temporary.unlink(missing_ok=True)


def _finish_upload(
    youtube, video_path: Path, image_path: Path | None, receipt: Path, record: dict, edits: dict,
) -> int:
    video_id = record["video_id"]
    video = wait_for_processing(youtube, video_id)
    snippet = video.get("snippet", {})
    status = video.get("status", {})
    processing = video.get("processingDetails", {}).get("processingStatus", "unknown")
    if edits:
        fields = ("title", "description", "tags", "categoryId", "defaultLanguage", "defaultAudioLanguage")
        updated_snippet = {field: snippet[field] for field in fields if field in snippet}
        updated_snippet.update(edits)
        updated = youtube.videos().update(
            part="snippet", body={"id": video_id, "snippet": updated_snippet},
        ).execute(num_retries=2)
        snippet = updated["snippet"]
    record.update(
        title=snippet.get("title"),
        description=snippet.get("description", ""),
        tags=snippet.get("tags", []),
        privacy=status.get("privacyStatus", "unknown"),
        processing_status=processing,
    )
    _save_record(receipt, record)
    print(f"YouTube processing: {processing}. Visibility: {record['privacy']}.")
    print(f"Description: {record['description'] or '(empty)'}")
    print(f"Tags: {', '.join(record['tags']) or '(none)'}")
    if processing in {"failed", "terminated"} or status.get("uploadStatus") in {
        "failed", "rejected", "deleted",
    }:
        print(f"YouTube upload status: {status.get('uploadStatus', 'unknown')}.", file=sys.stderr)
        return 1
    if processing != "succeeded":
        print("The thumbnail can be set once processing succeeds. Use --finish to check again.")
        return 1
    if image_path is None and record.get("thumbnail_status") == "set":
        print("Custom thumbnail was already accepted by YouTube.")
        return 0
    try:
        media = thumbnail_upload(video_path, image_path)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError,
            Image.DecompressionBombError) as exc:
        print(f"Could not prepare the thumbnail ({type(exc).__name__}). Use --finish with a PNG or JPEG.",
              file=sys.stderr)
        return 1
    youtube.thumbnails().set(videoId=video_id, media_body=media).execute(num_retries=2)
    record["thumbnail_status"] = "set"
    _save_record(receipt, record)
    print("Custom thumbnail accepted by YouTube.")
    return 0


def _pending_message(receipt: Path) -> None:
    if receipt.exists():
        print(f"Check YouTube Studio before retrying. Local record: {receipt}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
