import subprocess
import time
from io import BytesIO
from pathlib import Path

from googleapiclient.http import MediaIoBaseUpload
from PIL import Image

from backend.app.services.video_render import ffmpeg_executable


THUMBNAIL_LIMIT = 50 * 1024 * 1024


class YouTubeWorkflowError(RuntimeError):
    pass


def thumbnail_upload(video_path: Path, image_path: Path | None) -> MediaIoBaseUpload:
    if image_path is None:
        image = subprocess.run(
            [
                ffmpeg_executable(), "-nostdin", "-hide_banner", "-loglevel", "error",
                "-i", str(video_path), "-map", "0:v:0", "-frames:v", "1",
                "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "pipe:1",
            ],
            check=True, capture_output=True, timeout=30,
        ).stdout
    else:
        with image_path.open("rb") as file:
            image = file.read(THUMBNAIL_LIMIT + 1)
    if not image or len(image) > THUMBNAIL_LIMIT:
        raise ValueError("The thumbnail is empty or exceeds 50 MiB.")

    with Image.open(BytesIO(image), formats=["JPEG", "PNG"]) as decoded:
        mime_type = Image.MIME[decoded.format]
        decoded.verify()
    return MediaIoBaseUpload(BytesIO(image), mimetype=mime_type)


def wait_for_processing(youtube, video_id: str, timeout: int = 180) -> dict:
    deadline = time.monotonic() + timeout
    print("Checking YouTube video processing.", flush=True)
    while True:
        result = youtube.videos().list(
            part="snippet,status,processingDetails", id=video_id,
        ).execute(num_retries=2)
        videos = result.get("items", [])
        if not videos:
            raise YouTubeWorkflowError(
                "The current YouTube account cannot see this video. "
                "Use --reauthorize to choose its channel."
            )
        video = videos[0]
        processing_status = video.get("processingDetails", {}).get("processingStatus")
        upload_status = video.get("status", {}).get("uploadStatus")
        if (
            processing_status in {"succeeded", "failed", "terminated"}
            or upload_status in {"failed", "rejected", "deleted"}
            or time.monotonic() >= deadline
        ):
            return video
        time.sleep(5)
